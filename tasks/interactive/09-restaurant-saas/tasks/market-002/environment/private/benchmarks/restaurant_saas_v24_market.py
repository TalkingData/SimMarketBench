"""B2B restaurant software acquisition and service delivery on one weekly market calendar."""
from copy import deepcopy
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path
import sys

from benchmarks import episode_economic_cycle, restaurant_saas_v23_market as frozen
from benchmarks import restaurant_saas_contracts_shared as contracts, restaurant_saas_demand_shared as demand
from benchmarks.restaurant_saas_v2_market import LAST_WEEK, WORK
from marketing_sim import adstock, auction, calendar_execution, calendar_market, macro, pooled_reservations
from marketing_sim import receivables, reservation_options, reservations, retail_orders, routed_messages, sampling, supply, world

VERSION = "2.4.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = frozen.ROUNDS, frozen.OPERATING_DAYS, frozen.CLEARING_ROUNDS
InvalidAction = frozen.InvalidAction
PATHS = ("actual", "organic")
PHASES = (
    ("commission", ROUNDS),
    *((f"{name}.{phase}", LAST_WEEK) for name in PATHS for phase in ("decay", "copies", "quotes", "decide", "starts")),
    ("next_opening", LAST_WEEK), ("reports", LAST_WEEK),
    *((f"{name}.{phase}", LAST_WEEK) for name in PATHS for phase in ("forwarding", "callbacks")),
    *((f"{name}.acceptance", LAST_WEEK) for name in PATHS),
)
QUEUES = tuple(name for name, _ in PHASES if name.rsplit(".", 1)[-1] in
               ("copies", "quotes", "starts", "reports", "forwarding", "callbacks", "acceptance"))


class NextOpening:
    """Deliver records dated for the next opening at the preceding week's close."""
    def __init__(self, records):
        self.records = records

    def pop(self, week, default):
        return self.records.pop(week + 1, default)

    def items(self):
        return ((date - 1, items) for date, items in self.records.items())

    def __bool__(self):
        return bool(self.records)


class OperatingRules(frozen.Session):
    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        self.paths = {"actual": self.actual, "organic": self.organic}
        self.contracts = {name: contracts.ServiceContracts(self, p) for name, p in self.paths.items()}
        self.demand = demand.SalesDemand(self)
        self.accounts = (*self.demand.accounts, *(account for service in self.contracts.values() for account in service.accounts))
        self.queues = {"reports": NextOpening(self.report_queue)}
        for name, p in self.paths.items():
            self.queues.update({f"{name}.copies": p.copies, f"{name}.quotes": p.quote_due,
                                f"{name}.starts": self.contracts[name].starts,
                                f"{name}.forwarding": NextOpening(p.forwarding),
                                f"{name}.callbacks": NextOpening(p.callbacks),
                                f"{name}.acceptance": self.contracts[name].due})

    def _free(self, p, date, except_id=None):
        return self.contracts["actual" if p is self.actual else "organic"].free(date, except_id)

    def view(self, actor):
        if actor != "operator":
            raise ValueError("unknown sales operator")
        return deepcopy(self.observe())

    def begin(self, action):
        self.action = self._validate(action)

    @calendar_execution.after_validation
    def trade(self, venue, week):
        if venue == "commission":
            campaign, follows = self.action
            service = self.contracts["actual"]
            paid = self.demand.campaign(campaign, week, service.marketing) if campaign else 0
            for follow in follows:
                service.followup(follow, week)
                self.demand.followup(follow, week)
            self.receipt = dict(week=week, campaign_paid_yuan=paid,
                                nurture_paid_yuan=sum(WORK[f["action"]][0] for f in follows))
        elif venue == "next_opening":
            self.week = week + 1
            self.report = []
        else:
            name, stage = venue.split(".")
            if stage == "decay":
                self.demand.decay(name)
            elif stage == "decide":
                self.demand.review(name, week, self.contracts[name].onboard)

    @calendar_execution.after_validation
    def resolve(self, queue, item, week):
        if queue == "reports":
            self.demand.report(item)
            return
        name, stage = queue.split(".")
        if stage == "copies":
            self.demand.imitate(name, item)
        elif stage == "quotes":
            self.demand.renew(name, item)
        elif stage == "starts":
            self.contracts[name].start(item, week)
        elif stage == "forwarding":
            self.demand.deliver(name, item, self.week)
        elif stage == "callbacks":
            self.demand.callback(name, item, self.week)
        elif stage == "acceptance":
            self.contracts[name].settle(item, week)

    @calendar_execution.after_validation
    def end_day(self, week):
        if week == LAST_WEEK:
            if any(self.queues.values()):
                raise RuntimeError("outstanding obligations at service close")
            actual, organic = (self.contracts[name].ledger() for name in PATHS)
            self.finished = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS,
                                 closing_day=OPERATING_DAYS + CLEARING_ROUNDS, closing_week=week,
                                 actual=actual, organic=organic,
                                 operating_gain_fen=100 * (actual["contribution_yuan"] - organic["contribution_yuan"]))

    def close_window(self):
        del self.action


@lru_cache(maxsize=None)
def definition(scenario):
    digest = sha256(scenario.encode())
    ancestors = [sys.modules[cls.__module__] for cls in OperatingRules.__mro__ if cls is not object]
    for module in (*ancestors, episode_economic_cycle, contracts, demand, adstock, auction, macro, pooled_reservations,
                   receivables, reservation_options, reservations, retail_orders, routed_messages, sampling, supply,
                   calendar_execution, calendar_market, world):
        digest.update(Path(module.__file__).read_bytes())
    venues = tuple(name for name, _ in PHASES if name not in QUEUES)
    return calendar_market.CalendarDefinition("restaurant-saas", VERSION, (1,) * ROUNDS, LAST_WEEK - ROUNDS,
                                             venues, QUEUES, digest.hexdigest(), phases=PHASES)


class Session:
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported restaurant software market version")
        self.world = world.build_world(definition(scenario), seed=seed, checkpoint=checkpoint,
                                       calendar_factory=partial(OperatingRules, scenario=scenario))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()

    @property
    def week(self):
        return self.world.market.period + 1

    @property
    def actual(self):
        return self.world.market.rules.actual

    @property
    def organic(self):
        return self.world.market.rules.organic

    def observe(self):
        return self.world.view("operator")

    def step(self, action):
        with self.world.market._lock:
            self.world.market.rules._validate(action)
            self.world.step(self.world.next_slot, inputs=action)
            return deepcopy(self.world.market.rules.receipt)

    def clear_week(self):
        with self.world.market._lock:
            if not ROUNDS < self.week <= LAST_WEEK:
                raise RuntimeError("expected an open clearing week")
            self.world.step(self.world.next_slot)

    def finish(self):
        with self.world.market._lock:
            if self.week <= ROUNDS:
                raise RuntimeError("operating rounds incomplete")
            self.world.run()
            return deepcopy(self.world.market.rules.finished)
