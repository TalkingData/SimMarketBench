"""The sport-earphone launch on the shared operating and settlement calendar."""
from copy import deepcopy
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path
import sys

import numpy as np

from benchmarks import episode_economic_cycle, sport_earphones_market_v26 as frozen
from benchmarks import sport_earphones_media, sport_earphones_transactions
from benchmarks.sport_earphones_market_v2 import CHANNEL_AUDIENCE, SEGMENTS, STUDY_FEE
from benchmarks.sport_earphones_market_v26 import (
    BUDGET, CHANNELS, CLEARING_ROUNDS, INBOUND, InvalidAction, OPERATING_DAYS, ORGANIC, ROUNDS, STOCK,
)
from marketing_sim import auction, calendar_market, macro, receivables, retail_orders, sampling, supply, world as worlds

VERSION = "2.7.0"
LAST_CHECKOUT = OPERATING_DAYS + 7
LAST_DAY = OPERATING_DAYS + CLEARING_ROUNDS
PATHS = ("actual", "organic")


class OperatingRules(frozen.Session):
    transaction_type = sport_earphones_transactions.EarphoneTransactions

    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        self.transactions = {name: self.transaction_type(self, getattr(self, name))
                             for name in PATHS}
        self.wallets = {name: (receivables.ReceivablesAccount(tx.brand.available),
                               receivables.ReceivablesAccount(tx.brand.industry.remaining))
                        for name, tx in self.transactions.items()}
        self.accounts = tuple(account for wallets in self.wallets.values() for account in wallets)
        self.queues = {"study": {}}
        for name, tx in self.transactions.items():
            self.queues[f"{name}.orders"] = tx.orders_due
            self.queues[f"{name}.reviews"] = tx.brand.review_pipeline

    def view(self, actor):
        if actor != "operator":
            raise ValueError("unknown operator")
        return self.observe()

    def begin(self, action):
        self.plan = self.validate(action)
        self.submission = action
        brand = self.actual
        self.before = brand.book.copy()
        self.channel_before = {ch: stats.copy() for ch, stats in brand.by_channel.items()}
        channel = self.plan["study"]
        wallet, _ = self.wallets["actual"]
        if channel == "none" or brand.study is not None or wallet.available < STUDY_FEE:
            return
        day = self.day + 1
        focus = self.plan.get("channel_focus", {}).get(channel, self.plan["focus"])
        eligible = np.flatnonzero((brand.order_day == 0) & (self.segment == SEGMENTS.index(focus)))
        n = min(1800, len(eligible) // 2)
        if not n:
            return
        sample = sampling.stream(self.seed, "earphones-study", day).choice(eligible, 2 * n, replace=False)
        arm = np.full(len(self.segment), -1, dtype=np.int8)
        arm[sample[:n]], arm[sample[n:]] = 0, 1
        if not wallet.spend(STUDY_FEE, "study"):
            raise RuntimeError("accepted study exceeds available funds")
        brand.available = wallet.available
        brand.book["study_fen"] = wallet.costs["study"]
        brand.study = dict(start_day=day, end_day=day + 5, published_day=day + 11, focus=focus,
                           channel=channel, control_n=n, treatment_n=n, arm=arm)
        self.queues["study"][brand.study["published_day"] - 1] = [day]

    def resolve(self, queue, item, day):
        if queue == "study":
            self.transactions["actual"].publish_study(day)
        else:
            name, kind = queue.split(".")
            tx = self.transactions[name]
            if kind == "orders":
                tx.process_order(day, item)
            else:
                tx.brand.last_mature_review[item] = day

    def placement_quote(self, brand, week, channel, competing_budget):
        return self._quote(week, channel, competing_budget)

    def trade(self, venue, day):
        name, stage = venue.split(".")
        tx = self.transactions[name]
        b = tx.brand
        industry = b.industry
        if stage == "open":
            if name == "actual":
                # Both paths use identical buyer IDs and exogenous draws even when orders diverge.
                self.ids = np.flatnonzero((self.checkout >= day - 3) & (self.entry <= day + 9))
                self.noise = sampling.stream(self.seed, "earphones-day", day).random((9, len(self.ids)))
            self.shelf = tx.open_shelf(day)
            shares, self.bids = self._allocation(b, day)
            if (day - 1) % 7 == 0 and day <= OPERATING_DAYS:
                industry.shares = shares
                industry.weekly_shares.append(dict(day=day, shares=dict(zip(CHANNELS, shares.tolist()))))
            return

        action = self.plan if name == "actual" and day <= OPERATING_DAYS else ORGANIC
        activity = np.zeros(3)
        if day <= OPERATING_DAYS:
            activity = sport_earphones_media.deliver_media(self, b, action, day, self.ids, self.noise, self.bids,
                                                          *self.wallets[name])
        category = tx.sell(action, day, self.ids, self.noise, *self.shelf)
        industry.category = .80 * industry.category + .20 * category / (1 + category.mean())
        visible_interest = CHANNEL_AUDIENCE @ (self.heat[(day - 1) // 7] / 100)
        industry.attention = .80 * industry.attention + .20 * visible_interest
        industry.last_activity = .80 * industry.last_activity + .20 * (1 + activity)

    def end_day(self, day):
        self.day = day
        if day <= LAST_CHECKOUT:
            del self.ids, self.noise, self.shelf, self.bids
        if day > OPERATING_DAYS:
            return
        self.t += 1
        brand, raw = self.actual, self.submission
        self.recent = {key: brand.book[key] - self.before[key] for key in
                       ("orders", "returns", "kept_new", "revenue_fen", "media_fen", "study_fen")}
        self.recent["by_channel"] = {
            ch: {key: value - self.channel_before[ch][key] for key, value in stats.items()}
            for ch, stats in brand.by_channel.items()
        }
        self.recent["coupon_yuan"] = raw.get("coupon_yuan", 0)
        for ch, row in self.recent["by_channel"].items():
            row.update(authorized_fen=raw.get("spend_fen", {}).get(ch, 0),
                       max_touch_bid_fen=raw.get("max_touch_bid_fen", {}).get(ch),
                       focus=raw.get("channel_focus", {}).get(ch, raw.get("focus")))

    def close_window(self):
        del self.plan, self.submission, self.before, self.channel_before

    def closing_report(self):
        if self.day != LAST_DAY or any(self.queues.values()):
            raise RuntimeError("incomplete settlement")
        actual, organic = self.actual.ledger(), self.organic.ledger()
        for path, ledger in zip(PATHS, (actual, organic)):
            tx = self.transactions[path]
            if (tx.sales.pending or ledger["orders"] != ledger["kept_new"] + ledger["returns"]
                    or ledger["stock_units"] + ledger["orders"] != STOCK + sum(INBOUND.values())
                    or tx.brand.available + ledger["media_fen"] + ledger["study_fen"] != BUDGET):
                raise RuntimeError("brand ledger does not reconcile")
            industry = ledger["industry"]
            if (any(stock < 0 or stock + sold != received for stock, sold, received in zip(
                    industry["stock_units"], industry["sold_units"], industry["received_units"]))
                    or industry["remaining_fen"] < 0
                    or industry["remaining_fen"] + sum(industry["media_spend_fen"].values()) != industry["budget_fen"]):
                raise RuntimeError("industry ledger does not reconcile")
        return dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS, closing_day=self.day,
                    actual=actual, organic=organic, operating_gain_fen=actual["net_fen"] - organic["net_fen"],
                    incremental_kept_new=actual["kept_new"] - organic["kept_new"], studies=deepcopy(self.actual.studies))


@lru_cache(maxsize=None)
def definition(scenario):
    digest = sha256(scenario.encode())
    modules = [sys.modules[cls.__module__] for cls in OperatingRules.__mro__ if cls != object]
    for module in (*modules, episode_economic_cycle, sport_earphones_media, sport_earphones_transactions,
                   sampling, macro, auction, supply, retail_orders, receivables, calendar_market, worlds):
        digest.update(Path(module.__file__).read_bytes())
    venues = tuple(f"{p}.{s}" for p in PATHS for s in ("open", "checkout"))
    queues = ("actual.orders", "study", "actual.reviews", "organic.orders", "organic.reviews")
    phases = (("actual.orders", LAST_DAY), ("study", LAST_DAY),
              ("actual.open", LAST_CHECKOUT), ("actual.reviews", LAST_CHECKOUT), ("actual.checkout", LAST_CHECKOUT),
              ("organic.orders", LAST_DAY), ("organic.open", LAST_CHECKOUT), ("organic.reviews", LAST_CHECKOUT),
              ("organic.checkout", LAST_CHECKOUT))
    return calendar_market.CalendarDefinition("sport-earphones", VERSION, (1,) * ROUNDS, CLEARING_ROUNDS,
                                            venues, queues, digest.hexdigest(), phases=phases)


class Session:
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported sport-earphone launch version")
        self._initialize(definition(scenario), partial(OperatingRules, scenario=scenario), seed, checkpoint)

    def _initialize(self, market_definition, rules_factory, seed, checkpoint):
        self.world = worlds.build_world(market_definition, seed=seed, checkpoint=checkpoint,
                                        calendar_factory=rules_factory)
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()

    @property
    def day(self):
        return self.world.market.period

    @property
    def t(self):
        return self.world.market.rules.t

    @property
    def actual(self):
        return self.world.market.rules.actual

    @property
    def organic(self):
        return self.world.market.rules.organic

    def observe(self):
        with self.world.market._lock:
            if self.t == ROUNDS:
                raise RuntimeError("operating rounds completed")
            return self.world.view("operator")

    def step(self, action):
        with self.world.market._lock:
            if self.t == ROUNDS:
                raise RuntimeError("operating rounds completed")
            # Give callers the contractual validation error before admitting inputs to the world journal.
            self.world.market.rules.validate(action)
            self.world.step(self.world.next_slot, inputs=action)
            return deepcopy(self.world.market.rules.recent)

    def finish(self):
        with self.world.market._lock:
            if self.t != ROUNDS:
                raise RuntimeError("incomplete episode")
            self.world.run()
            return self.world.market.rules.closing_report()
