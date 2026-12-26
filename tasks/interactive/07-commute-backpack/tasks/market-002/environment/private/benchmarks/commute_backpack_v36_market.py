"""Creator campaigns and their no-campaign counterfactual on one dated World calendar."""
from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path
import sys

import numpy as np

from benchmarks import commute_backpack_market as terms, commute_backpack_v35_market as frozen
from benchmarks import commute_backpack_commerce_shared, commute_backpack_content_shared
from benchmarks import commute_backpack_contracts_shared, episode_economic_cycle
from marketing_sim import calendar_market, contact_history, macro, materials, pay_as_bid, receivables
from marketing_sim import reservation_options, reservations, retail_orders, sampling, supply, unit_checkout, world

VERSION = "3.6.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = frozen.ROUNDS, frozen.OPERATING_DAYS, frozen.CLEARING_ROUNDS
InvalidAction = frozen.InvalidAction
LAST_DAY = ROUNDS + CLEARING_ROUNDS
PATHS = ("actual", "organic")
STAGES = (
    ("open", LAST_DAY), ("regular", LAST_DAY), ("reports", LAST_DAY), ("panels", LAST_DAY),
    ("contracts", ROUNDS), ("recall", LAST_DAY), ("shop", terms.LAST_SALE),
    ("receipt", LAST_DAY), ("posts", terms.LAST_POST), ("feedback", ROUNDS),
    ("custom", LAST_DAY), ("close", LAST_DAY),
)
QUEUES = ("regular", "reports", "panels", "posts", "custom")


@contextmanager
def executing_market_day():
    """After action validation, a broken posting is an engine fault, never a journalled rejection."""
    try:
        yield
    except ValueError as error:
        raise RuntimeError(f"campaign execution failed: {error}") from error


def validate(action):
    if type(action) is not dict:
        raise InvalidAction("invalid action object")
    regular = dict(action)
    event = regular.pop("presale", None)
    book, survey = terms.validated(regular, frozen.Session.invitation_limit)
    if "presale" in action and (type(event) is not dict or set(event) != {"creator", "brief"}
            or event["creator"] not in terms.CREATORS or event["brief"] not in terms.BRIEFS
            or len(book) >= frozen.Session.invitation_limit or any(q["creator"] == event["creator"] for q in book)):
        raise InvalidAction("choose one distinct creator and brief for the presale")
    return book, survey, event


class OperatingRules(frozen.Session):
    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        self.paths = {"actual": self.actual, "organic": self.organic}
        self.queues = {}
        wallets = []
        for name, path in self.paths.items():
            path.contracting = commute_backpack_contracts_shared.BackpackContracts(self, path)
            path.content = commute_backpack_content_shared.BackpackContent(self, path)
            path.commerce = commute_backpack_commerce_shared.BackpackCommerce(self, path, path.contracting)
            wallets.extend((path.contracting.brand, path.contracting.rival))
            self.queues.update({f"{name}.regular": path.commerce.regular_due, f"{name}.custom": path.commerce.custom_due,
                                f"{name}.posts": path.posts, f"{name}.reports": {},
                                f"{name}.panels": path.content.panels_due})
        self.accounts = tuple(wallets)

    def condition(self, path, key, compute):
        return compute()

    def array_conditions(self, path, key, compute):
        return compute()

    def shopping_draws(self, day):
        # Use the same day's draws for both independent retail paths.
        rng = sampling.stream(self.seed, "bag-v3-daily", day)
        common = sampling.stream(self.seed, "bag-shopping", day).random((6, terms.N))
        return np.vstack((common, rng.exponential(size=terms.N), rng.random(terms.N)))

    def content_for(self, path):
        return path.content

    def view(self, actor):
        if actor != "operator":
            raise ValueError("unknown campaign operator")
        view = super().observe()
        view["post_panels"] = self.actual.content.panels_at_open(view["day"])
        return view

    def begin(self, raw):
        self.action = validate(raw)

    @executing_market_day()
    def resolve(self, queue, item, day):
        name, stage = queue.split(".")
        p = self.paths[name]
        if stage == "regular":
            p.commerce.mature_regular(day, item)
        elif stage == "custom":
            p.commerce.mature_custom(day, item)
        elif stage == "reports":
            p.latest = p.reports.pop(item)
        elif stage == "panels":
            p.content.published_panels.append(item)
        elif stage == "posts":
            angle, count = p.content.publish(day, *item)
            self.attention[angle] += count

    @executing_market_day()
    def trade(self, venue, day):
        if venue == "opening":
            self.day = day
            self.noise = self.shopping_draws(day) if day <= terms.LAST_SALE else None
            return
        name, stage = venue.split(".")
        p = self.paths[name]
        if stage == "open":
            self.before = p.book.copy()
            self.stats = {creator: row.copy() for creator, row in p.by_creator.items()}
            self.contract_receipt = {}
            self.attention = np.zeros(len(terms.BRIEFS))
            if name == "actual":
                self.open_events = dict(p.events)
                self.due_custom = tuple(p.custom_due.get(day, ()))
                self._presale_orders = []
            p.commerce.open_day(day)
        elif stage == "contracts":
            book, survey, event = self.action if name == "actual" else ([], [], None)
            self.contract_receipt = p.contracting.clear(day, book, survey, event, p.commerce)
            if day + 3 in p.reports:
                self.queues[f"{name}.reports"][day + 3] = [day + 3]
        elif stage == "recall":
            p.content.brand.decay(.82)
            p.content.rival.decay(.82)
        elif stage == "shop":
            p.commerce.buy(day, self.noise)
        elif stage == "receipt":
            p.history.append({creator: row["gross_views"] - self.stats[creator]["gross_views"]
                              for creator, row in p.by_creator.items()})
            p.recent = dict(day=day, contracts=self.contract_receipt,
                            orders=p.book["orders"] - self.before["orders"],
                            returns=p.book["returns"] - self.before["returns"],
                            visits=p.book["visits"] - self.before["visits"],
                            searches=p.book["searches"] - self.before["searches"],
                            by_creator={c: {k: v - self.stats[c][k] for k, v in row.items()}
                                        for c, row in p.by_creator.items()})
        elif stage == "feedback":
            p.category_interest = .76 * p.category_interest + .24 * (.72 + np.minimum(4., self.attention / 1800))
            p.momentum = np.clip(.68 * p.momentum + .32 * p.category_interest, .35, 3.4)
        elif stage == "close":
            p.contracting.expire_events(day, p.commerce)
            p.commerce.close_day(day)
            if name == "actual":
                self.presale_receipt = self.presale_close(day)
                del self.open_events, self.due_custom

    def presale_close(self, day):
        events = self.actual.events
        def row(key, event):
            return dict(creator=terms.CREATORS[key[0]], slot_day=key[1], units=event["left"])
        signed = [row(k, event) for k, event in events.items() if k not in self.open_events]
        released = [row(k, event) for k, event in self.open_events.items() if k not in events and event["left"]]
        matured = (dict(order_day=day - 9, kept=sum(kept for kept, _ in self.due_custom),
                        refunds=sum(refunds for _, refunds in self.due_custom)) if self.due_custom else None)
        return dict(day=day, signed=signed, orders=self._presale_orders, released=released, matured=matured)

    @executing_market_day()
    def end_day(self, day):
        del self.before, self.stats, self.attention, self.contract_receipt, self.noise
        if day == LAST_DAY:
            self.settle_season()

    def close_window(self):
        del self.action

    def settle_season(self):
        if any(bool(q) for q in self.queues.values()):
            raise RuntimeError("outstanding campaign obligations")
        for path in self.paths.values():
            path.contracting.reconcile()
            path.commerce.check_closed()
        actual, organic = (self._ledger(self.paths[name]) for name in PATHS)
        self.closed = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS, closing_day=self.day,
                           operating_gain_fen=actual["net_fen"] - organic["net_fen"],
                           incremental_kept=actual["kept"] - organic["kept"], actual=actual, organic=organic)


@lru_cache(maxsize=None)
def definition(scenario):
    digest = sha256(scenario.encode())
    modules = [sys.modules[cls.__module__] for cls in OperatingRules.__mro__ if cls != object]
    for module in (*modules, episode_economic_cycle, commute_backpack_contracts_shared, commute_backpack_commerce_shared,
                   commute_backpack_content_shared, contact_history, reservation_options, reservations, pay_as_bid,
                   receivables, supply, materials, unit_checkout, retail_orders, sampling, macro, calendar_market, world):
        digest.update(Path(module.__file__).read_bytes())
    phases = (("opening", LAST_DAY), *((f"{name}.{stage}", last) for name in PATHS for stage, last in STAGES))
    queues = tuple(f"{name}.{queue}" for name in PATHS for queue in QUEUES)
    venues = tuple(name for name, _ in phases if name not in queues)
    return calendar_market.CalendarDefinition("commute-backpack", VERSION, (1,) * ROUNDS, CLEARING_ROUNDS,
                                             venues, queues, digest.hexdigest(), phases=phases)


class Session:
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported creator market version")
        self.world = world.build_world(definition(scenario), seed=seed, checkpoint=checkpoint,
                                       calendar_factory=partial(OperatingRules, scenario=scenario))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()

    @property
    def day(self):
        return self.world.market.period

    @property
    def t(self):
        return min(self.day, ROUNDS)

    @property
    def actual(self):
        return self.world.market.rules.actual

    @property
    def organic(self):
        return self.world.market.rules.organic

    def observe(self):
        with self.world.market._lock:
            if self.day >= ROUNDS:
                raise RuntimeError("operating rounds completed")
            return self.world.view("operator")

    def step(self, action):
        with self.world.market._lock:
            validate(action)
            if self.day >= ROUNDS:
                raise RuntimeError("operating rounds completed")
            self.world.step(self.world.next_slot, inputs=action)
            return deepcopy(self.actual.recent)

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
            return deepcopy(self.world.market.rules.closed)
