"""Rental-appliance content campaigns and their paired no-campaign retail market."""
from copy import deepcopy
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path
import sys

from benchmarks import episode_economic_cycle, rental_cleaning_market as terms
from benchmarks import rental_cleaning_v14_market as frozen
from benchmarks import rental_cleaning_content_shared as content, rental_cleaning_commerce_shared as commerce
from marketing_sim import adstock, auction, calendar_execution, calendar_market, macro, receivables
from marketing_sim import reservations, retail_orders, sampling, supply, world

VERSION = "1.5.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = frozen.ROUNDS, frozen.OPERATING_DAYS, frozen.CLEARING_ROUNDS
InvalidAction = frozen.InvalidAction
LAST_DAY = ROUNDS + CLEARING_ROUNDS
PATHS = ("actual", "organic")
PHASES = (
    ("campaign", ROUNDS),
    *((f"{path}.{stage}", LAST_DAY) for path in PATHS for stage in ("orders", "stock", "decay", "copy", "shop")),
    ("retail_report", LAST_DAY), ("production", LAST_DAY), ("reports", LAST_DAY), ("research", LAST_DAY),
)
QUEUES = ("actual.orders", "actual.copy", "organic.orders", "organic.copy", "production", "reports", "research")


class OperatingRules(frozen.Session):
    """Use the frozen assortment, market draws, menu validation and public observation contract."""

    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        self.paths = {"actual": self.actual, "organic": self.organic}
        self.returns_at_open = self.actual.returns
        self.content = content.RentalContent(self)
        self.commerce = {name: commerce.RentalCommerce(path) for name, path in self.paths.items()}
        self.accounts = self.content.accounts
        self.queues = {**self.content.queues,
                       **{f"{name}.orders": shop.orders_due for name, shop in self.commerce.items()}}

    def view(self, actor):
        if actor != "operator":
            raise ValueError("unknown campaign operator")
        return deepcopy(super().observe())

    def begin(self, action):
        self.action = self._validate(action)

    @calendar_execution.after_validation
    def resolve(self, queue, item, day):
        if queue.endswith(".orders"):
            self.commerce[queue.split(".")[0]].mature(day, item)
        else:
            self.content.resolve(queue, item, day)

    @calendar_execution.after_validation
    def trade(self, venue, day):
        if venue == "campaign":
            posts = self.content.commit(day, self.action)
            self.receipt = dict(day=day, posts=posts, remaining_yuan=self.actual.funds)
        elif venue == "retail_report":
            self.retail.append(dict(day=day, orders=sum(self.scene_orders),
                                    refunds=self.actual.returns - self.returns_at_open,
                                    scene_orders=dict(zip(terms.SCENES, self.scene_orders))))
            self.content.open_reports()
        else:
            name, stage = venue.split(".")
            shop = self.commerce[name]
            if stage == "stock":
                shop.open_day(day)
            elif stage == "decay":
                self.content.decay(self.paths[name])
            elif stage == "shop":
                orders = shop.sell(self, day)
                if name == "actual":
                    self.scene_orders = orders

    @calendar_execution.after_validation
    def end_day(self, day):
        self.returns_at_open = self.actual.returns
        self.day = day + 1
        if day == LAST_DAY:
            if any(self.queues.values()):
                raise RuntimeError("outstanding obligations at campaign close")
            self.content.reconcile()
            actual, organic = (self.commerce[name].ledger() for name in PATHS)
            self.finished = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS,
                                 operating_gain_fen=100 * (actual["contribution_yuan"] - organic["contribution_yuan"]),
                                 actual=actual, organic=organic, closing_day=day)

    def close_window(self):
        del self.action


@lru_cache(maxsize=None)
def definition(scenario):
    digest = sha256(scenario.encode())
    modules = [sys.modules[cls.__module__] for cls in OperatingRules.__mro__ if cls is not object]
    for module in (*modules, episode_economic_cycle, content, commerce, adstock, auction, macro, receivables,
                   reservations, retail_orders, sampling, supply, calendar_execution, calendar_market, world):
        digest.update(Path(module.__file__).read_bytes())
    venues = tuple(name for name, _ in PHASES if name not in QUEUES)
    return calendar_market.CalendarDefinition("rental-cleaning", VERSION, (1,) * ROUNDS, CLEARING_ROUNDS,
                                             venues, QUEUES, digest.hexdigest(), phases=PHASES)


class Session:
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported rental cleaning market version")
        self.world = world.build_world(definition(scenario), seed=seed, checkpoint=checkpoint,
                                       calendar_factory=partial(OperatingRules, scenario=scenario))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()

    @property
    def day(self):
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
            if self.day > ROUNDS:
                raise InvalidAction("operating period ended")
            self.world.market.rules._validate(action)
            self.world.step(self.world.next_slot, inputs=action)
            return deepcopy(self.world.market.rules.receipt)

    def clear_day(self):
        with self.world.market._lock:
            if not ROUNDS < self.day <= LAST_DAY:
                raise RuntimeError("expected an open clearing day")
            self.world.step(self.world.next_slot)

    def finish(self):
        with self.world.market._lock:
            if self.day <= ROUNDS:
                raise RuntimeError("operating rounds incomplete")
            self.world.run()
            return deepcopy(self.world.market.rules.finished)
