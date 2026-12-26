"""Seasonal shop's lot terms, recipes and cash flows on shared market infrastructure."""
from collections import Counter
from dataclasses import replace

from benchmarks import nut_gifting_v2_market as retail
from benchmarks.nut_gifting_v3_market import allocate_band
from benchmarks.nut_gifting_v32_market import RIVAL_LOTS
from marketing_sim.pay_as_bid import clear_pay_as_bid
from marketing_sim.materials import MaterialIssues
from marketing_sim.receivables import ReceivablesAccount
from marketing_sim.supply import SupplyPeriod, SupplySKU, SupplyState, prepare_supply


OWNERS = ("brand", "rival")
STOCK_FIELDS = {
    "brand/raw": "raw", "brand/shell": "shells", "brand/box": "boxes",
    "rival/raw": "rival_raw", "rival/shell": "rival_shell", "buyer/raw": "buyer_stock",
}
PRODUCTS = {key: SupplySKU("warehouse") for key in (*STOCK_FIELDS, "brand/freight", "rival/freight")}


class NutSupply:
    def __init__(self, session):
        self.s = session
        self.accounts = (ReceivablesAccount(session.cash), ReceivablesAccount(session.rival_cash))
        for owner, account in zip(OWNERS, self.accounts):
            account.costs.update(session.resource_paid[owner])
            session.resource_paid[owner] = account.costs
        opening = dict.fromkeys(PRODUCTS, 0)
        opening.update({stock: getattr(session, field) for stock, field in STOCK_FIELDS.items()})
        contracts = [(day, f"{owner}/{key}", units) for owner in OWNERS
                     for key, deliveries in (("raw", retail.RAW_IN), ("shell", retail.SHELL_IN))
                     for day, units in deliveries.items()]
        self.state = SupplyState({"warehouse": 0}, dict.fromkeys(PRODUCTS, 0), opening,
                                 next_period=1, transit=tuple(sorted(contracts)))
        self.issues = None

    def _show_stock(self):
        for stock, field in STOCK_FIELDS.items():
            setattr(self.s, field, self.issues.state.on_hand[stock])

    def _spend(self, owner, amount, category):
        if not self.accounts[owner].spend(amount, category):
            raise RuntimeError("confirmed purchase exceeds available procurement cash")
        self.s.cash, self.s.rival_cash = (account.available for account in self.accounts)

    def award_assignment(self, proposal, amount, price):
        s = self.s
        for day, capacity in s.capacity.items():
            # Ties go to the incumbent. Both parties have already funded their submitted lots.
            other, own = clear_pay_as_bid(capacity, s.bid_floor, (
                (s.rival_bid, s.rival_proposal[day], self.accounts[1].available - s.flat_fee),
                (price, proposal[day], self.accounts[0].available - s.flat_fee)))
            s.assigned[day], s.rival_assigned[day] = own[0], other[0]
        own_units, rival_units = sum(s.assigned.values()), sum(s.rival_assigned.values())
        s.assignment_fee = s.flat_fee + own_units * price if own_units else 0
        s.rival_assignment_fee = s.flat_fee + rival_units * s.rival_bid if rival_units else 0
        self._spend(0, s.assignment_fee, "assignment")
        self._spend(1, s.rival_assignment_fee, "assignment")
        s.assignment_result = dict(requested_units=amount, accepted_units=own_units, own_bid_fen=price,
                                   fee_fen=s.assignment_fee, market_units=own_units + rival_units)

    def clear_wholesale(self, offer, units, floor):
        s = self.s
        due = offer["delivery_day"]
        available = RIVAL_LOTS[due] - s.rival_assigned[due]
        def rival_offer():
            excess = s.rival_raw + available - s.rival_cover_days * s.rival_raw_sales
            rival_units = max(0, min(available, round(excess)))
            rival_floor = s.recovery_price if excess > available else offer["high_fen"]
            return rival_units, rival_floor
        rival_units, rival_floor = s.condition("wholesale_rival_offer", rival_offer)
        high, low = offer["high_fen"], offer["low_fen"]
        own_high, other_high = allocate_band(units if floor <= high else 0, rival_units, offer["high_capacity"])
        own_low, other_low = allocate_band(units - own_high if floor <= low else 0,
                                           rival_units - other_high if rival_floor <= low else 0,
                                           offer["low_capacity"])
        s.trades[due] = dict(
            **offer, decision_day=due - 2, brand_submitted=units, rival_submitted=rival_units,
            brand_high=own_high, brand_low=own_low, market_high=own_high + other_high,
            market_low=own_low + other_low, brand_units=own_high + own_low, rival_units=other_high + other_low,
            brand_receivable_fen=own_high * high + own_low * low,
            rival_receivable_fen=other_high * high + other_low * low,
        )

    def open_lots(self, day):
        s = self.s
        trade = s.trades.get(day, {})
        own_sold = trade.get("brand_units", 0)
        other_sold = trade.get("rival_units", 0)
        own_process = s.assigned.get(day, 0)
        other_process = s.rival_assigned.get(day, 0)
        # At title transfer the supplier ships each wholesale portion directly to the buyer.
        # Rewrite the destinations of that day's arriving contract portions before receipt.
        state = self.state
        if own_sold or other_sold:
            redirect = {"brand/raw": own_sold, "rival/raw": other_sold}
            inbound = []
            for due, key, qty in state.transit:
                redirected = min(redirect.get(key, 0), qty) if due == day else 0
                if redirected:
                    redirect[key] -= redirected
                if qty > redirected:
                    inbound.append((due, key, qty - redirected))
            if any(redirect.values()):
                raise RuntimeError("wholesale delivery exceeds the available incoming lot")
            inbound.append((day, "buyer/raw", own_sold + other_sold))
            state = replace(state, transit=tuple(inbound))
        limits = Counter(state.on_hand)
        for due, key, units in state.transit:
            if due == day:
                limits[key] += units
        self.issues = MaterialIssues(prepare_supply(state, PRODUCTS, SupplyPeriod(limits), period=day))
        self.issues.issue({"brand/raw": own_process, "rival/raw": other_process})
        s.raw_sold += own_process + own_sold
        s.rival_raw_used += other_process + other_sold
        s.processor_received += own_process
        s.rival_processor_received += other_process
        s.wholesale_fen += trade.get("brand_receivable_fen", 0)
        s.rival_wholesale_fen += trade.get("rival_receivable_fen", 0)
        self._show_stock()

    def receive(self, day, won=None):
        s = self.s
        due = won[0] if won else {}
        s.express = self.issues.state.on_hand["brand/freight"]
        s.rival_express = self.issues.state.on_hand["rival/freight"]
        for key in s.paid_stock:
            s.paid_stock[key] += due.get(key, 0)

    def spot_offers(self, day):
        s = self.s
        needs = {k: sum(pair[1][k] for pair in s.delivery_book.values()) for k in retail.RESOURCES}
        gap = max(0, 5 * s.rival_raw_sales - s.rival_raw - needs["raw"])
        gift_gap = max(0, 4 * s.rival_gift_sales - s.rival_shell - needs["shell"])
        ahead = s._future_gift(day)
        wanted = (int(.82 * s.rival_raw_sales + .5 * gap),
                  int(.65 * s.rival_gift_sales + .42 * gift_gap),
                  int(.7 * s.rival_gift_sales + .44 * ahead) if day + 3 <= 27 else 0)
        rows = {}
        for i, key in enumerate(retail.RESOURCES):
            floor, lot = int(s.floors[day - 1, i]), int(s.lots[day - 1, i])
            bid = round(floor * s.willingness[day - 1, i] * (1 + min(.45, wanted[i] / max(lot, 1) * .22)))
            rows[key] = dict(units=lot, floor=floor, rival_bid=bid, rival_units=wanted[i])
        if hasattr(s, "prepare_bids"):
            s.prepare_bids(rows, day)
        return rows

    def exchange(self, day, offers):
        s = self.s
        market = s.condition("spot_market", lambda: self.spot_offers(day))
        receipt = {}
        for key in s.reserve_order:
            row = market[key]
            due = row.get("due", day + 3)
            won = s.delivery_book.setdefault(due, [dict.fromkeys(retail.RESOURCES, 0) for _ in OWNERS])
            floor, lot = row["floor"], row["units"]
            offer = offers.get(key, {})
            bid = offer.get("bid_fen", 0)
            other, own = clear_pay_as_bid(lot, floor, (
                (row["rival_bid"], row["rival_units"], self.accounts[1].available),
                (bid, offer.get("units", 0), self.accounts[0].available)))
            for idx, (quantity, paid) in enumerate((own, other)):
                owner = OWNERS[idx]
                self._spend(idx, paid, key)
                won[idx][key] += quantity
                s.awarded[owner][key] += quantity
                self.issues.schedule(due, f"{owner}/{key}", quantity)
            s.book["procurement_fen"] += own[1]
            receipt[key] = dict(won=own[0], paid_fen=own[1], market_taken=own[0] + other[0])
        s.last_awards = receipt

    def assemble(self, day, quantity):
        s = self.s
        s.next_boxes = self.issues.assemble("brand/box", {"brand/raw": 5, "brand/shell": 1},
                                            requested=quantity, capacity=650, due=day + 1)
        s.made += s.next_boxes
        s.book["ingredient_fen"] += s.next_boxes * 5 * retail.RAW_COST
        s.book["box_fen"] += s.next_boxes * retail.BOX_COST
        self._show_stock()
        return s.next_boxes

    def consume_retail(self, brand_raw, brand_boxes, rival_raw, rival_shells):
        self.issues.issue({"brand/raw": brand_raw, "brand/box": brand_boxes,
                           "rival/raw": rival_raw, "rival/shell": rival_shells})
        self.s.raw_sold += brand_raw
        self.s.rival_raw_used += rival_raw
        self.s.rival_shell_used += rival_shells
        self._show_stock()

    def close(self, day):
        s = self.s
        # Purchased goods have already been expensed; standard stock is consumed first.
        for key, available, unit_cost, expense in (
                ("raw", s.raw, retail.RAW_COST, "ingredient_fen"),
                ("shell", s.shells, retail.SHELL_VALUE, "box_fen")):
            used = max(0, s.paid_stock[key] - available)
            s.paid_stock[key] -= used
            s.paid_used[key] += used
            s.book[expense] -= used * unit_cost

    def sell_through(self, day):
        s = self.s
        on_hand = self.issues.state.on_hand
        quantity = min(on_hand["buyer/raw"], int(s.buyer_demand[day]))
        # Freight rights are valid on the due day only, including unused rights.
        self.issues.issue({"buyer/raw": quantity, "brand/freight": on_hand["brand/freight"],
                           "rival/freight": on_hand["rival/freight"]})
        s.sell_through += quantity
        self._show_stock()
        self.state = self.issues.close()
