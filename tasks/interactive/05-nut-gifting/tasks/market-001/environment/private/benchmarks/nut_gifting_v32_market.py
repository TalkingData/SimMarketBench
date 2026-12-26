"""Sealed bids for the processor and uncertain late-season retail demand."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import nut_gifting_v31_market as previous
from marketing_sim import sampling

retail = previous.retail
prior = previous.prior
VERSION = "3.2.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = previous.ROUNDS, previous.OPERATING_DAYS, previous.CLEARING_ROUNDS
InvalidAction = previous.InvalidAction
RIVAL_LOTS = {1: 10500, **retail.RAW_IN}
MAX_BID = 56
PRICE_OFFSETS = {"value": -.08, "standard": 0, "premium": .24}


def split(units, capacity):
    total = sum(capacity.values())
    amounts = {d: units * q // total for d, q in capacity.items()}
    order = sorted(capacity, key=lambda d: (-(units * capacity[d] % total), d))
    for d in order[:units - sum(amounts.values())]:
        amounts[d] += 1
    return amounts


class Session(previous.Session):
    minimum_store_reach = .28

    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported market")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
        # The seasonal take-or-pay contract includes certified lot selection and
        # staggered delivery. Those terms do not increase the value of spot resale.
        self.contract_price += 390
        # The clearing buyer pays less for seasonal stock once the sorting window closes.
        self.recovery_price = round(self.recovery_price * .60)
        # Day-one store enquiries describe the early wave. Independent platform
        # sourcing determines how much of the late wave reaches these shops.
        demand = sampling.stream(seed, "nut-late-channel-v32")
        self.late_take_up = float(demand.uniform(.32, .94))
        # Weaker local turnover softens spot raw bids. The locked purchase still pays for
        # batch sorting and delivery, and the exchange has its own weekly capacity shocks.
        raw_market_pressure = .72 + .50 * self.store_reach + .12 * self.late_take_up
        self.floors[:, 0] = np.rint(self.floors[:, 0] * raw_market_pressure).astype(int)
        for actual, first in ((self.routine, 16), (self.gift_date, 14)):
            late = (actual >= first) & (actual < 1000)
            passed = demand.random(retail.N) < self.late_take_up
            actual[late & ~passed] = 1000
        panel = sampling.stream(seed, "nut-late-panel-v32")
        # A small corporate buyer panel reports tentative, rather than confirmed, orders.
        self.panel_count = int(panel.binomial(24, .20 + .57 * self.late_take_up))
        rng = sampling.stream(seed, "nut-processor-tender-v32")
        self.capacity = {d: round(q * float(rng.uniform(.992, 1.0))) for d, q in previous.LOTS.items()}
        self.transfer_rate = self.bid_floor = int(rng.integers(9, 21))
        rival_outlook = float(rng.uniform(.06, .95)) * .55 + self.late_take_up * .45
        cost_pressure = (self.contract_price - self.recovery_price) / 1000
        quantity = max(0, round(15000 - 9000 * rival_outlook
                                + 4700 * (cost_pressure - .6) + float(rng.normal(0, 1800))))
        self.rival_bid = self.bid_floor + max(0, min(25, round(23 * (1 - rival_outlook) + rng.normal(0, 4))))
        caps = {d: min(self.capacity[d], q) for d, q in RIVAL_LOTS.items()}
        self.rival_requested = min(sum(caps.values()), quantity,
                                   (self.rival_cash - self.flat_fee) // self.rival_bid)
        self.rival_proposal = split(self.rival_requested, caps)
        self.rival_assigned = dict.fromkeys(RIVAL_LOTS, 0)
        self.rival_processor_received = 0
        self.rival_assignment_fee = 0
        self.assignment_result = None
        self.market_pressure = min(3, max(0, round(self.rival_requested / 8500 + rng.uniform(-.65, .65))))

    def observe(self):
        view = super().observe()
        view["market"]["list_price_fen"] = {
            band: dict(zip(retail.SKU, (round(p * (1 + offset)) for p in retail.PRICE)))
            for band, offset in PRICE_OFFSETS.items()
        }
        contract = view["contract"]
        if view["day"] == 1:
            offer = contract["assignment_offer"]
            del offer["per_unit_fee_fen"]
            offer.update(min_bid_fen=self.bid_floor, max_bid_fen=MAX_BID,
                         processor_interest_band=self.market_pressure)
            view["market"]["late_panel"] = dict(interviewed=24, tentative_orders=self.panel_count)
        if self.assignment_result is not None:
            contract["assignment_result"] = deepcopy(self.assignment_result)
        return view

    def _clear_wholesale(self, offer, units, floor):
        due = offer["delivery_day"]
        available = RIVAL_LOTS[due] - self.rival_assigned[due]
        excess = self.rival_raw + available - self.rival_cover_days * self.rival_raw_sales
        rival_units = max(0, min(available, round(excess)))
        rival_floor = self.recovery_price if excess > available else offer["high_fen"]
        own_high, other_high = prior.allocate_band(units if floor <= offer["high_fen"] else 0,
                                                  rival_units, offer["high_capacity"])
        own_low, other_low = prior.allocate_band(units - own_high if floor <= offer["low_fen"] else 0,
                                                rival_units - other_high if rival_floor <= offer["low_fen"] else 0,
                                                offer["low_capacity"])
        self.trades[due] = dict(
            **offer, decision_day=due-2, brand_submitted=units, rival_submitted=rival_units,
            brand_high=own_high, brand_low=own_low, market_high=own_high+other_high, market_low=own_low+other_low,
            brand_units=own_high+own_low, rival_units=other_high+other_low,
            brand_receivable_fen=own_high*offer["high_fen"]+own_low*offer["low_fen"],
            rival_receivable_fen=other_high*offer["high_fen"]+other_low*offer["low_fen"])

    def _prices(self, action):
        band = action.pop("price_band", "standard")
        if type(band) is not str or band not in PRICE_OFFSETS:
            raise InvalidAction("unknown retail price band")
        return tuple(round(p * (1 + PRICE_OFFSETS[band])) for p in retail.PRICE)

    def step(self, action):
        if self.day >= ROUNDS:
            raise RuntimeError("operating rounds completed")
        if type(action) is not dict:
            raise InvalidAction("expected an action object")
        a = dict(action)
        prices = self._prices(a)
        amount = a.pop("assign_units", 0)
        lots = a.pop("assign_lots", None)
        if lots is not None:
            limits = {str(d): q for d, q in (previous.LOTS if self.flexible else self.capacity).items()}
            if ("assign_units" in action or type(lots) is not dict or set(lots) - limits.keys()
                    or any(type(q) is not int or not 0 <= q <= limits[d] for d, q in lots.items())):
                raise InvalidAction("invalid per-lot assignment quantity")
            amount = sum(lots.values())
        price = a.pop("assign_bid_fen", 0)
        cap = sum(previous.LOTS.values() if self.flexible else self.capacity.values())
        if (type(amount) is not int or type(price) is not int or not 0 <= amount <= cap
                or ((amount or price) and self.day != 0) or (not amount and price)
                or (amount and (price < self.bid_floor or (not self.flexible and price > MAX_BID)))):
            raise InvalidAction("invalid first-day assignment quantity or bid")
        if self.day == 0:
            for key in ("forward_units", "wholesale_floor_fen"):
                value = a.get(key, 0)
                if type(value) is not int or value != 0:
                    raise InvalidAction("no wholesale round on day one")
            retail.validated({k: v for k, v in a.items() if k not in ("forward_units", "wholesale_floor_fen")},
                             flexible=self.flexible)
            proposal = (split(amount, self.capacity) if lots is None else
                        {d: lots.get(str(d), 0) for d in self.capacity})
            maximum_award = sum(min(q, self.capacity[d]) for d, q in proposal.items())
            if maximum_award and self.flat_fee + maximum_award * price > self.cash:
                raise InvalidAction("assignment proposal is not funded")
            for day, capacity in self.capacity.items():
                own = min(proposal[day], capacity)
                rival = self.rival_proposal[day]
                if price > self.rival_bid:
                    rival = min(rival, capacity - own)
                else:
                    own = min(own, capacity - rival)
                self.assigned[day], self.rival_assigned[day] = own, rival
            own_units = sum(self.assigned.values())
            rival_units = sum(self.rival_assigned.values())
            self.assignment_fee = self.flat_fee + own_units * price if own_units else 0
            self.rival_assignment_fee = self.flat_fee + rival_units * self.rival_bid if rival_units else 0
            self.cash -= self.assignment_fee
            self.rival_cash -= self.rival_assignment_fee
            self.resource_paid["brand"]["assignment"] = self.assignment_fee
            self.resource_paid["rival"]["assignment"] = self.rival_assignment_fee
            self.assignment_result = dict(requested_units=amount, accepted_units=own_units, own_bid_fen=price,
                fee_fen=self.assignment_fee, market_units=own_units + rival_units)
        self.brand_prices = prices
        try:
            return super().step(a)
        finally:
            self.brand_prices = retail.PRICE

    def _advance(self, action, day):
        shipped = self.rival_assigned.get(day, 0)
        self.rival_raw -= shipped
        self.rival_raw_used += shipped
        self.rival_processor_received += shipped
        super()._advance(action, day)

    def finish(self):
        result = super().finish()
        ledger = result["ledger"]
        for day, rival in self.rival_assigned.items():
            if not 0 <= rival <= RIVAL_LOTS[day] or rival + self.assigned[day] > self.capacity[day]:
                raise RuntimeError("processor shared lot exceeds the contract")
        rival = sum(self.rival_assigned.values())
        if rival != self.rival_processor_received:
            raise RuntimeError("rival assignments did not reach the processor")
        if any(t["rival_submitted"] > RIVAL_LOTS[d] - self.rival_assigned[d] for d,t in self.trades.items()):
            raise RuntimeError("rival sold material already assigned to the processor")
        ledger.update(rival_raw_consumed=ledger["rival_raw_consumed"]-rival,
                      rival_assigned_units=rival, rival_assignment_fee_fen=self.rival_assignment_fee,
                      processor_total_units=rival+self.processor_received,
                      processor_market_capacity=sum(self.capacity.values()),
                      assignment_result=deepcopy(self.assignment_result))
        return result
