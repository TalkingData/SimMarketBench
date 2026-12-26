"""Five stores sharing a supplier, with separate physical stocks and settlement accounts."""
from dataclasses import replace

import numpy as np

from benchmarks import outdoor_store_v11_market as terms
from marketing_sim.operating_account import OperatingAccount
from marketing_sim import supply


STORES = range(5)
ITEMS = range(4)
SUPPLIER_KEYS = ("family_tent", "light_tent", "mat", "lamp")
STORE_KEYS = {(j, k): f"shop{j}/{sku}" for j in STORES for k, sku in enumerate(SUPPLIER_KEYS)}
DESTINATIONS = {key: position for position, key in STORE_KEYS.items()}
PRODUCTS = {key: supply.SupplySKU("warehouse") for key in DESTINATIONS}
SUPPLIER_PRODUCTS = {key: supply.SupplySKU("factory") for key in SUPPLIER_KEYS}
WEEKLY_SUPPLY = np.array([2200, 1650, 1925, 3025])


def stock_counts(amounts):
    return {key: int(amounts[j, k]) for (j, k), key in STORE_KEYS.items() if amounts[j, k]}


class OutdoorCommerce:
    def __init__(self):
        self.day = 0
        self.accounts = [OperatingAccount(n * 100) for n in (520000, 750000, 450000, 320000, 580000)]
        payouts = np.rint(53679.8 * 100 * terms.SHARE).astype(int)
        for j in STORES:
            for due in (2, 5):
                self._bill(j, f"opening/{due}", int(payouts[j]), due)

        physical = np.array([[600, 450, 525, 825], [800, 600, 700, 1100],
                             [300, 660, 360, 600], [500, 140, 300, 680], [400, 300, 490, 770]])
        opening = np.array([[200, 150, 175, 275], [240, 180, 210, 330],
                            [120, 240, 120, 180], [180, 60, 100, 220], [200, 150, 175, 275]])
        transit = tuple(((3, 5, 3, 5)[k], key, int(opening[j, k]))
                        for (j, k), key in STORE_KEYS.items())
        self.warehouse = supply.SupplyState({"warehouse": 0}, {}, stock_counts(physical),
                                            transit=transit, next_period=1)
        batches = tuple((day, key, int(WEEKLY_SUPPLY[k]))
                        for day in range(1, 43, 7) for k, key in enumerate(SUPPLIER_KEYS))
        self.supplier = supply.SupplyState({"factory": 0}, {}, {}, transit=batches, next_period=1)
        self.supplier_open = None
        self.fast = np.zeros(4, dtype=int)
        # The contracts impose no delivery capacity separate from available physical stock.
        # Even a store taking the entire six-week factory output fits within this bound.
        deliveries = physical.sum(axis=0) + opening.sum(axis=0) + 6 * WEEKLY_SUPPLY
        self.store_plan = supply.SupplyPeriod({key: int(deliveries[k])
                                               for (_, k), key in STORE_KEYS.items()})
        self.supplier_plan = supply.SupplyPeriod(dict(zip(SUPPLIER_KEYS, map(int, 6 * WEEKLY_SUPPLY))))

        self.return_stock = np.zeros((64, 5, 4), dtype=int)
        self.dispatch = np.zeros_like(self.return_stock)
        self.refund_events = np.zeros_like(self.return_stock)
        self.dispatch_fees = np.zeros((64, 5), dtype=int)
        self.old = np.rint(terms.SHARE[:, None] * terms.HISTORY).astype(int)
        self.dispatch[2] = self.old @ terms.BOM
        self.dispatch_fees[2] = self.old.sum(axis=1) * 1600
        self.initial = int(self.cash[0] + (physical[0] + opening[0]) @ terms.COST + 2 * payouts[0])

    @property
    def cash(self):
        return np.array([a.cash for a in self.accounts])

    @property
    def stock(self):
        return np.array([[self.warehouse.on_hand[STORE_KEYS[j, k]] for k in ITEMS] for j in STORES])

    @property
    def locked(self):
        return self.dispatch[self.day + 1:].sum(axis=0)

    @property
    def inbound(self):
        amounts = np.zeros((64, 5, 4), dtype=int)
        for due, key, count in self.warehouse.transit:
            j, k = DESTINATIONS[key]
            amounts[due, j, k] += count
        return amounts

    @property
    def supply(self):
        current = self.supplier_open if self.supplier_open is not None else self.supplier
        return np.array([current.on_hand.get(key, 0) for key in SUPPLIER_KEYS])

    def payouts(self, day, shop=0):
        return [self.accounts[shop].payouts[t] for t in range(day + 1, day + 14)]

    def _bill(self, shop, reference, amount, due, reverse_at=None):
        if not amount:
            return
        account = self.accounts[shop]
        if not account.reserve(reference, 0, settlement_lag=due - account.period):
            raise RuntimeError("cannot register a dated sale")
        account.invoice(reference, amount=amount, expense=0, category="platform",
                        reverse_at=reverse_at)

    def open_day(self, day):
        for j, account in enumerate(self.accounts):
            account.advance(day)
            account.charge_due(int(self.dispatch_fees[day, j]), "carriage")
        prepared = supply.prepare_supply(self.warehouse, PRODUCTS, self.store_plan, period=day)
        self.warehouse, _ = supply.settle_trade_supply(prepared, delivered=stock_counts(self.dispatch[day]),
                                                       restocked=stock_counts(self.return_stock[day]))
        self.supplier_open = supply.prepare_supply(self.supplier, SUPPLIER_PRODUCTS,
                                                   self.supplier_plan, period=day)
        if day > terms.ROUNDS:
            self.supplier, _ = supply.settle_supply(self.supplier_open, intents={})
            self.supplier_open = None
        elif day % 7 == 1:
            self.fast = WEEKLY_SUPPLY // 10
        self.day = day

    def condition(self, name, compute):
        return compute()

    def peer_requests(self, day):
        available = self.stock - self.locked
        inventory_due = self.inbound[day + 1:].sum(axis=0)
        cash = self.cash
        requests = np.zeros((5, 4), dtype=int)
        for j in range(1, 5):
            target = np.array([400, 300, 350, 550]) * terms.SHARE[j] * 1.25
            needed = np.maximum(0, target - available[j] - inventory_due[j]).astype(int)
            scale = min(1, max(0, cash[j]) / max(1, needed @ terms.COST))
            requests[j] = (needed * scale).astype(int)
        return requests[1:].tolist()

    def procure(self, day, buy, rush, media, content, lead):
        requests = np.zeros((5, 4), dtype=int)
        requests[0] = buy
        requests[1:] = self.condition("peers/supplier_requests", lambda: self.peer_requests(day))

        remaining = self.supply - rush
        confirmed = np.zeros_like(requests)
        for k in ITEMS:
            bids = requests[:, k]
            confirmed[:, k] = terms.allocate(min(bids.sum(), remaining[k]), bids)
        shipment = rush + confirmed.sum(axis=0)
        volumes = dict(zip(SUPPLIER_KEYS, map(int, shipment)))
        self.supplier, _ = supply.settle_supply(self.supplier_open, intents=volumes, delivered=volumes)
        self.supplier_open = None
        self.fast = np.minimum(self.fast - rush, self.supply)

        rush_cost = int(rush @ (terms.COST * 112 // 100))
        self._spend(0, rush_cost, "expedited procurement")
        self._spend(0, media * 100, "promotion")
        self._spend(0, int(content) * 80000, "production")
        for j in STORES:
            self._spend(j, int(confirmed[j] @ terms.COST), "regular procurement")
        rush_due = day + 2 + day % 2
        freight = tuple((rush_due, STORE_KEYS[0, k], int(rush[k])) for k in ITEMS if rush[k])
        regular = tuple((day + int(lead), key, count) for key, count in stock_counts(confirmed).items())
        self.warehouse = replace(self.warehouse, transit=self.warehouse.transit + freight + regular)
        return confirmed[0].tolist()

    def _spend(self, shop, amount, category):
        if amount and not self.accounts[shop].spend(amount, category):
            raise RuntimeError("confirmed procurement exceeds store funds")

    def checkout(self, day, sold, boms, ticket, return_rates, extended_terms):
        if day == 1:
            receipts = np.rint((self.old @ (terms.BOM @ terms.LIST)) * 97).astype(int)
            for j in STORES:
                self._bill(j, "opening-orders", int(receipts[j]), 8)
        units = np.einsum("ik,ikj->ij", sold, boms)
        self.dispatch[day + 1] += units
        self.dispatch_fees[day + 1] += sold.sum(axis=1) * 1600
        refunds = np.rint(sold * return_rates).astype(int)
        self.refund_events[day + 5] += refunds
        self.return_stock[day + 7] += np.einsum("ik,ikj->ij", refunds, boms)
        self.dispatch_fees[day + 5] += refunds.sum(axis=1) * 1600
        due = day + (13 if extended_terms and day >= 22 else 8)
        gross = np.rint((sold * ticket).sum(axis=1) * 97).astype(int)
        reversals = np.rint((refunds * ticket).sum(axis=1) * 97).astype(int)
        for j in STORES:
            self._bill(j, f"sales/{day}", int(gross[j] - reversals[j]), due)
            self._bill(j, f"returns/{day}", int(reversals[j]), due, reverse_at=day + 5)
        for j, expense in enumerate(np.rint(1500000 * terms.SHARE).astype(int)):
            self.accounts[j].charge_due(int(expense), "operating contract")
        return refunds

    def final_ledger(self):
        if (self.day != 60 or self.warehouse.transit or self.supplier.transit
                or any(tape[self.day + 1:].any() for tape in (
                    self.dispatch, self.return_stock, self.dispatch_fees, self.refund_events))
                or any(a.receivable or a.payouts or a.refunds or a.holds or a.billed != a.remitted + a.reversed
                       for a in self.accounts)):
            raise RuntimeError("unsettled inventory or receivables at close")
        net = int(self.cash[0] + self.stock[0] @ terms.COST * 90 // 100 - self.initial)
        return dict(operating_rounds=42, clearing_rounds=18, operating_gain_fen=net,
                    closing_cash_fen=int(self.cash[0]), closing_units=self.stock[0].tolist())
