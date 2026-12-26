"""The footwear shop's operating days and settlement tail on the shared World calendar."""
from copy import deepcopy
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path
import sys

import numpy as np

from benchmarks import commute_shoes_market as shoe
from benchmarks import commute_shoes_v2_market as service
from benchmarks import commute_shoes_v3_market as discovery
from benchmarks import commute_shoes_v34_market as frozen
from benchmarks import commute_shoes_acquisition_shared, commute_shoes_commerce_shared, episode_economic_cycle
from marketing_sim import calendar_market, macro, materials, pay_as_bid, receivables, retail_orders
from marketing_sim import reservations, sampling, scored_placements, supply, unit_checkout, world as worlds

VERSION = "3.5.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = frozen.ROUNDS, frozen.OPERATING_DAYS, frozen.CLEARING_ROUNDS
InvalidAction = frozen.InvalidAction
LAST_DAY = ROUNDS + CLEARING_ROUNDS

# Each closing day still handles exchanges, inspections, reviews and staffing after the last new sale.
PHASES = (
    ("open", LAST_DAY), ("deliveries", LAST_DAY), ("inspections", LAST_DAY),
    ("reviews", LAST_DAY), ("research", LAST_DAY), ("supplier", ROUNDS),
    ("service", LAST_DAY), ("aftersales", LAST_DAY), ("handover", LAST_DAY),
    ("discovery", shoe.LAST_SALE), ("referrals", shoe.LAST_SALE), ("checkout", shoe.LAST_SALE),
)


class OperatingRules(frozen.Session):
    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        self.acquisition = commute_shoes_acquisition_shared.FootwearAcquisition(self)
        self.commerce = commute_shoes_commerce_shared.ShoeCommerce(self)
        self.procurement = receivables.ReceivablesAccount(self.rival_supply_cash)
        self.accounts = (*self.acquisition.accounts, self.commerce.coupon_wallet, self.procurement)
        self.queues = dict(deliveries=self.inbound, inspections=self.inspect, reviews=self.reviews,
                           research={}, aftersales=self.commerce.due, referrals=self.invites)

    def condition(self, name, compute):
        return compute()

    def view(self, actor):
        if actor != "operator":
            raise ValueError("unknown store operator")
        return self.observe()

    def begin(self, action):
        self.action = discovery.validated(action, open_terms=self.open_terms)

    def trade(self, venue, day):
        if venue == "open":
            self.before = self.book.copy()
            self.earlier_takes = self.rival_takes.copy()
            self.commerce.open_day(day)
            if day <= ROUNDS:
                self.next_shift = self.acquisition.award_shift(day, self.action)
            else:
                self.next_shift = (0, 0)
                self.action = shoe.BASE
                self.allocation = {}
        elif venue == "supplier":
            self.commerce.restock(day, self.action)
            if self.action["research"] and not self.reports:
                self.start_survey(day)
        elif venue == "service":
            self.commerce.begin_service(day, self.action)
        elif venue == "handover":
            self.commerce.handover(day)
        elif venue == "discovery":
            self.outside = self.acquisition.open_store(day, self.action)
            self.referrals = []
        elif venue == "checkout":
            self.commerce.sell(day, self.action, self.referrals, self.outside)
            self.acquisition.record_orders(day)
            del self.referrals, self.outside

    def resolve(self, queue, item, day):
        if queue == "deliveries":
            self.commerce.inbound(day, item)
        elif queue == "inspections":
            self.commerce.inspection(day, item)
        elif queue == "reviews":
            self.rating_n += 1
            self.rating_sum += item
        elif queue == "research":
            self.latest = self.reports.pop(item)
        elif queue == "aftersales":
            self.commerce.aftercare(day, item)
        elif queue == "referrals":
            self.referrals.append(item)

    def start_survey(self, day):
        sample = np.asarray(self.condition("panel/sampled_buyers", lambda: sampling.stream(
            self.seed, "shoe-panel", day).choice(shoe.N, 150, replace=False).tolist()), dtype=int)
        views = {}
        for i, label in enumerate(shoe.GROUP):
            ids = sample[self.group[sample] == i]
            views[label] = dict(sample=len(ids), wide_foot=int(self.wide[ids].sum()),
                                long_walk=int(self.long_walk[ids].sum()))
        due = day + 3
        self.reports[due] = dict(field_day=day, available_day=due, by_segment=views)
        self.queues["research"][due] = [due]
        self.book["research_fen"] += 75000

    def rival_restock(self, day):
        def procurement_offer():
            today = self.rival_takes - self.earlier_takes
            if day % 4 == 0:
                style = int(self.rival_takes.argmax())
                offer = min(45, int(self.rival_takes[style] // 8), self.rival_budget // 25_000)
            else:
                style, offer = self.rival_focus, self.rival_offer
            wanted = (today[style] * shoe.SIZE_WEIGHT * .25).astype(int)
            return [style, offer, wanted.tolist()]

        style, self.rival_offer, wanted = self.condition("competitor/stock_and_voucher", procurement_offer)
        self.rival_focus = style
        if day % 4 == 0:
            self.rival_takes[:] = 0
        acquired = np.zeros_like(self.shelf)
        price = shoe.COST[style]
        for size in np.argsort(-shoe.SIZE_WEIGHT):
            requested = min(int(wanted[size]), self.procurement.available // price)
            units = self.commerce.take_spot(style, int(size), requested)
            self.procurement.spend(units * price, "stock")
            acquired[style, size] = units
        self.rival_supply_cash = self.procurement.available
        self.book["rival_fast_pairs"] += int(acquired.sum())
        return acquired

    def end_day(self, day):
        acquired = None
        if day <= ROUNDS:
            acquired = self.rival_restock(day)
            self.rival_recent_sales = self.book["rival_orders"] - self.before["rival_orders"]
        else:
            self.rival_offer = 0
        self.commerce.finish_day(day, acquired)
        self.book["unused_slots"] += self.remaining_slots
        self.recent = {k: int(self.book[k] - self.before[k]) for k in shoe.METRICS}
        fees = ("gross_fen", "refund_fen", *service.FEES, "visit_fen")
        self.recent.update(day=day, reasons=dict(self.commerce.reasons),
                           finance_fen={k: int(self.book[k] - self.before[k]) for k in fees})
        if day <= ROUNDS:
            self.recent["agency_award"] = dict(self.allocation)
        self.recent["service_slots"] = {k: self.book[k] - self.before[k] for k in service.SERVICE}
        self.recent["store_entries"] = self.book["store_entries"] - self.before["store_entries"]
        self.brand_temps, self.rival_temps = self.next_shift
        self.day = day
        del self.action, self.next_shift, self.before, self.earlier_takes
        if day == LAST_DAY:
            self.settle_season()

    def close_window(self):
        pass

    def settle_season(self):
        sales = self.commerce.sales
        b = self.book
        if (any(self.queues.values()) or self.commerce.state.transit or sales.pending or self.commerce.orders
                or sales.revenue != b["gross_fen"] - b["refund_fen"]
                or sales.retained != b["kept"] or sales.returns != b["refunds"] + b["exchanges"]
                or sales.units != b["outbound_pairs"]):
            raise RuntimeError("outstanding obligations or unmatched sales at season close")
        # The original contract values each remaining size at two outlet rates.
        # Close inside the last world decision so its checkpoint includes this result.
        super().finish()

    def closing_report(self):
        if self.closed is None:
            raise RuntimeError("incomplete settlement")
        return deepcopy(self.closed)


@lru_cache(maxsize=None)
def definition(scenario):
    digest = sha256(scenario.encode())
    modules = [sys.modules[cls.__module__] for cls in OperatingRules.__mro__ if cls != object]
    for module in (*modules, episode_economic_cycle, commute_shoes_acquisition_shared, commute_shoes_commerce_shared,
                   supply, materials, retail_orders, receivables, pay_as_bid, scored_placements, unit_checkout,
                   reservations, sampling, macro, calendar_market, worlds):
        digest.update(Path(module.__file__).read_bytes())
    queues = ("deliveries", "inspections", "reviews", "research", "aftersales", "referrals")
    venues = tuple(name for name, _ in PHASES if name not in queues)
    return calendar_market.CalendarDefinition("commute-shoes", VERSION, (1,) * ROUNDS, CLEARING_ROUNDS,
                                             venues, queues, digest.hexdigest(), phases=PHASES)


class Session:
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported footwear market version")
        self.world = worlds.build_world(definition(scenario), seed=seed, checkpoint=checkpoint,
                                        calendar_factory=partial(OperatingRules, scenario=scenario))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()

    @property
    def day(self):
        return self.world.market.period

    @property
    def t(self):
        return min(self.day, ROUNDS)

    def observe(self):
        with self.world.market._lock:
            if self.day >= ROUNDS:
                raise RuntimeError("operating rounds completed")
            return self.world.view("operator")

    def step(self, action):
        with self.world.market._lock:
            if self.day >= ROUNDS:
                raise RuntimeError("operating rounds completed")
            discovery.validated(action, open_terms=True)
            self.world.step(self.world.next_slot, inputs=action)
            return deepcopy(self.world.market.rules.recent)

    def clear_day(self):
        with self.world.market._lock:
            if not ROUNDS <= self.day < LAST_DAY:
                raise RuntimeError("expected an open clearing day")
            self.world.step(self.world.next_slot)

    def finish(self):
        with self.world.market._lock:
            if self.day < ROUNDS:
                raise RuntimeError("incomplete episode")
            self.world.run()
            return self.world.market.rules.closing_report()
