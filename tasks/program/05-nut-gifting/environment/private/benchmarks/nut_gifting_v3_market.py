"""Retail and wholesale compete for the same seasonal nuts under a take-or-pay contract."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import nut_gifting_v2_market as retail
from marketing_sim import sampling

VERSION = "3.0.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = retail.ROUNDS, retail.OPERATING_DAYS, retail.CLEARING_ROUNDS
InvalidAction = retail.InvalidAction
CONTRACT_UNITS = retail.RAW_OPEN + sum(retail.RAW_IN.values()) + 5 * retail.BOX_OPEN


def allocate_band(brand, rival, capacity):
    """Share an oversubscribed grade proportionally, with the final unit going to the rival."""
    offered = brand + rival
    if offered <= capacity:
        return brand, rival
    own = brand * capacity // offered
    return own, capacity - own


class Session(retail.Session):
    minimum_store_reach = .06

    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported market")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
        rng = sampling.stream(seed, "nut-seasonal-contract-pilot")
        self.contract_price = int(rng.integers(1060, 1411))
        # Two correlated channel-entry cohorts, observable through the original shop's enquiries/orders.
        uptake = max(self.minimum_store_reach, rng.uniform(.06, 1.))
        self.store_reach = uptake
        later_uptake = .55 * uptake + .45 * rng.uniform(.06, 1.)
        entry = rng.random(retail.N)
        for dates in (self.routine, self.gift_date):
            dates[entry > np.where(dates < 15, uptake, later_uptake)] = 1000
        self.floors[:, 0] = np.rint(self.floors[:, 0] * self.contract_price / retail.RAW_COST).astype(int)
        self.high_prices = {d: round(self.contract_price * rng.uniform(.65, .95)) for d in retail.RAW_IN}
        self.recovery_price = round(self.contract_price * rng.uniform(.24, .48))

        buyer = sampling.stream(seed, "nut-v3-wholesale-buyer")
        self.buyer_open = self.buyer_stock = int(buyer.integers(800, 2901))
        self.buyer_demand = buyer.integers(180, 771, 50)
        self.sell_through = 0
        self.targets = {d: int(buyer.integers(3500, 6701)) for d in retail.RAW_IN}
        self.premium_share = {d: buyer.uniform(.27, .68) for d in retail.RAW_IN}
        self.low_prices = {d: round(p * buyer.uniform(.68, .84)) for d, p in self.high_prices.items()}
        self.rival_cover_days = buyer.uniform(6., 15.)
        self.trades = {}
        self.wholesale_fen = self.rival_wholesale_fen = 0
        self.final_settlement = None

    def _offer(self, due):
        capacity = max(0, self.targets[due] - self.buyer_stock)
        high = round(capacity * self.premium_share[due])
        return dict(delivery_day=due, units=retail.RAW_IN[due], high_capacity=high, low_capacity=capacity-high,
                    high_fen=self.high_prices[due], low_fen=self.low_prices[due])

    def observe(self):
        view = super().observe()
        day = view["day"]
        trade = self.trades.get(day)
        if trade:
            view["stock"]["raw_units"] -= trade["brand_units"]
        view["contract"] = dict(
            units=CONTRACT_UNITS, unit_fen=self.contract_price, payable_fen=CONTRACT_UNITS*self.contract_price,
            recovery_fen=self.recovery_price, wholesale_received_fen=self.wholesale_fen,
            remaining_deliveries={str(d): q-self.trades.get(d, {}).get("brand_units", 0)
                                  for d, q in retail.RAW_IN.items() if d > day})
        if day + 2 in retail.RAW_IN:
            view["contract"]["offer"] = self._offer(day+2)
        if self.trades:
            t = self.trades[max(self.trades)]
            view["contract"]["last_trade"] = {k: t[k] for k in (
                "decision_day", "delivery_day", "high_capacity", "low_capacity", "high_fen", "low_fen",
                "brand_high", "brand_low", "brand_units", "brand_receivable_fen", "market_high", "market_low")}
        return view

    def _clear_wholesale(self, offer, units, floor):
        due = offer["delivery_day"]
        # Offers are simultaneous. The rival can resell only its own incoming ordinary contract lot.
        retail_cover = self.rival_cover_days * self.rival_raw_sales
        excess = self.rival_raw + retail.RAW_IN[due] - retail_cover
        rival_units = max(0, min(retail.RAW_IN[due], round(excess)))
        rival_floor = self.recovery_price if excess > retail.RAW_IN[due] else offer["high_fen"]
        own_high, other_high = allocate_band(units if floor <= offer["high_fen"] else 0,
                                             rival_units, offer["high_capacity"])
        own_low, other_low = allocate_band(units-own_high if floor <= offer["low_fen"] else 0,
                                           rival_units-other_high if rival_floor <= offer["low_fen"] else 0,
                                           offer["low_capacity"])
        self.trades[due] = dict(
            **offer, decision_day=due-2, brand_submitted=units, rival_submitted=rival_units,
            brand_high=own_high, brand_low=own_low, market_high=own_high+other_high, market_low=own_low+other_low,
            brand_units=own_high+own_low, rival_units=other_high+other_low,
            brand_receivable_fen=own_high*offer["high_fen"]+own_low*offer["low_fen"],
            rival_receivable_fen=other_high*offer["high_fen"]+other_low*offer["low_fen"])

    def step(self, action):
        if self.day >= ROUNDS:
            raise RuntimeError("operating rounds completed")
        if type(action) is not dict:
            raise InvalidAction("expected an action object")
        a = dict(action)
        units, floor = a.pop("forward_units", 0), a.pop("wholesale_floor_fen", 0)
        due = self.day + 3
        if type(units) is not int or not 0 <= units <= (self._offer(due)["units"] if due in retail.RAW_IN and self.flexible
                                                    else retail.RAW_IN.get(due, 0)):
            raise InvalidAction("forward_units exceeds today's contract lot")
        if type(floor) is not int or floor < 0 or (not self.flexible and floor > 2300) or (floor and due not in retail.RAW_IN):
            raise InvalidAction("invalid wholesale price floor for today's market")
        a = retail.validated(a, flexible=self.flexible)
        if due in retail.RAW_IN:
            self._clear_wholesale(self._offer(due), units, floor)
        self._advance(a, self.day+1)
        return deepcopy(self.recent)

    def _advance(self, action, day):
        trade = self.trades.get(day)
        if trade:
            # Supplier delivers the confirmed portion directly to the buyer. V2's inventory
            # reconciliation includes both retail use and these additional physical outflows.
            self.raw -= trade["brand_units"]
            self.raw_sold += trade["brand_units"]
            self.rival_raw -= trade["rival_units"]
            self.rival_raw_used += trade["rival_units"]
            self.buyer_stock += trade["brand_units"] + trade["rival_units"]
            self.wholesale_fen += trade["brand_receivable_fen"]
            self.rival_wholesale_fen += trade["rival_receivable_fen"]
        super()._advance(action, day)
        used = min(self.buyer_stock, int(self.buyer_demand[day]))
        self.buyer_stock -= used
        self.sell_through += used
        if day <= retail.SHOP_END:
            finance = self.recent["finance_fen"]
            finance["ingredient_fen"] = CONTRACT_UNITS*self.contract_price if day == 1 else 0
            finance["wholesale_fen"] = trade["brand_receivable_fen"] if trade else 0

    def finish(self):
        if self.final_settlement is None:
            outcome = super().finish()
            ledger = outcome["ledger"]
            wholesale_units = sum(t["brand_units"] for t in self.trades.values())
            rival_units = sum(t["rival_units"] for t in self.trades.values())
            unsold = self.raw - self.paid_stock["raw"]
            standard_used = ledger["ingredient_fen"] // retail.RAW_COST
            if (set(self.trades) != set(retail.RAW_IN) or unsold < 0
                    or ledger["ingredient_fen"] != standard_used * retail.RAW_COST
                    or CONTRACT_UNITS != standard_used + unsold + wholesale_units
                    or self.buyer_stock + self.sell_through != self.buyer_open + wholesale_units + rival_units
                    or self.wholesale_fen != sum(t["brand_receivable_fen"] for t in self.trades.values())
                    or self.rival_wholesale_fen != sum(t["rival_receivable_fen"] for t in self.trades.values())):
                raise RuntimeError("seasonal contracts or wholesale cash do not reconcile")
            for trade in self.trades.values():
                if (trade["market_high"] > trade["high_capacity"] or trade["market_low"] > trade["low_capacity"]
                        or not 0 <= trade["brand_units"] <= trade["brand_submitted"] <= trade["units"]
                        or not 0 <= trade["rival_units"] <= trade["rival_submitted"] <= trade["units"]
                        or trade["market_high"]+trade["market_low"] != trade["brand_units"]+trade["rival_units"]
                        or trade["brand_receivable_fen"]+trade["rival_receivable_fen"] !=
                        trade["market_high"]*trade["high_fen"]+trade["market_low"]*trade["low_fen"]):
                    raise RuntimeError("wholesale capacity, settlement or lot mismatch")
            ledger.update(ingredient_fen=CONTRACT_UNITS*self.contract_price, contract_units=CONTRACT_UNITS,
                          standard_consumed=standard_used, standard_unsold=unsold, recovery_fen=unsold*self.recovery_price,
                          wholesale_fen=self.wholesale_fen, wholesale_units=wholesale_units,
                          rival_raw_consumed=self.rival_raw_used-rival_units, rival_wholesale_units=rival_units,
                          rival_wholesale_fen=self.rival_wholesale_fen, buyer_closing_stock=self.buyer_stock,
                          buyer_opening_stock=self.buyer_open, buyer_sell_through=self.sell_through,
                          wholesale_trades={str(d): dict(t) for d, t in self.trades.items()})
            ledger["net_fen"] = (ledger["gross_fen"] - ledger["refund_fen"] + ledger["wholesale_fen"]
                                 + ledger["recovery_fen"] - sum(ledger[k] for k in retail.FEES))
            outcome["operating_gain_fen"] = ledger["net_fen"]
            self.final_settlement = outcome
        return deepcopy(self.final_settlement)
