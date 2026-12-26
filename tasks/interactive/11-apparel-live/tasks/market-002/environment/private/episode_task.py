"""Task 11: viewers compare rooms, seek evidence and switch when a size runs out."""

from dataclasses import replace
from functools import cached_property, lru_cache
from hashlib import sha256
from math import log
from pathlib import Path

import numpy as np

from benchmarks import apparel_live_v2_market as prior
from benchmarks.apparel_live_v1_market import (
    CLEARING_ROUNDS,
    COST,
    InvalidAction,
    ITEMS,
    LIST,
    OPERATING_DAYS,
    ROUNDS,
    RecordedDraw,
    SIZE,
    TASTE,
)
from marketing_sim import adstock, macro, sampling, supply, world
from marketing_sim.demand import DemandRules, Offer
from marketing_sim.stock_limited_choice import StockLimitedChoice

VERSION = "3.0.0"
DEMONSTRATIONS = ("overview", "fit", "fabric", "styling")
# Need for the particular demonstration, by everyday, workwear and outfit audience.
INTEREST = np.array([[1.15, 1.15, 1.15], [1.40, 0.94, 0.88], [0.54, 1.95, 0.56], [0.65, 0.58, 1.92]])


class Rules(prior.Rules):
    def __init__(self, seed):
        super().__init__(seed)
        self.peer_rooms = np.zeros((2, 3, 3), dtype=int)
        self.peer_orders = np.zeros((2, 3), dtype=int)
        self.short = np.zeros((3, 3), dtype=int)
        self.topics = adstock.Adstock(np.zeros(12), 0.54)

    @cached_property
    def opening_conditions(self):
        base = super().opening_conditions
        rng = sampling.stream(self.seed, "apparel-timing")
        # Visitor mix changes before or after the hour, independently of the host.
        first = int(rng.integers(4, 8))
        second = int(rng.integers(10, 15))
        mix = rng.dirichlet([0.70, 0.70, 0.70], 3)
        sizes = rng.dirichlet([2.2, 3.0, 1.9], (3, 3))
        needs = rng.beta(0.7, 0.7, 3)
        base["terms"]["uncertainty"] = []
        for t in range(ROUNDS):
            wave = int(t >= first) + int(t >= second)
            base["terms"]["uncertainty"].append(float(needs[wave]))
            weights = (mix[wave, :, None] * sizes[wave]).ravel()
            for rows in (base["arrivals"], base["terms"]["feed"]):
                n = sum(map(sum, rows[t]))
                rows[t] = rng.multinomial(n, weights).reshape(3, 3).tolist()
        return base

    def initialize_calendar(self, opening):
        data = opening.get("studio/market", lambda: self.opening_conditions)
        self.terms, self.arrivals = data["terms"], data["arrivals"]
        self.cycle = macro.BusinessCycle(((0.0, self.terms["cycle"]),))
        self.room = self.opening_arrivals = np.asarray(self.arrivals[0])

    def begin(self, action):
        i, self.pair, self.price, self.coupon = self.validate(action)
        self.repeats = self.repeats + 1 if self.period > 1 and i == self.feature else 0
        self.feature, self.demo = i, action.get("demo", "overview")

    def peer_proposals(self):
        # Rivals see their own attributed orders and the previous public offer.
        plans = []
        for j, account in enumerate(self.peers):
            group = (self.period // (3 + j) + j) % 3
            demand = self.peer_orders[j]
            if demand.sum() and demand.max() >= 0.47 * demand.sum():
                group = int(demand.argmax())
            pressure = bool(
                self.last
                and self.last["orders"] > 26
                and TASTE[group, ITEMS.index(self.last["item"])] > 1
            )
            regular = (119, 209)[j]
            campaign = pressure or demand.sum() < 22 or (self.period + j) % 5 == 0
            fee = round((230 + 90 * pressure) * self.terms["rival_style"][j]) * 100
            active = campaign and account.available >= fee and sum(self.quantities(f"peer{j}")) > 90
            plans.append((group, regular - (30 if active else 0), fee if active else 0))
        return plans

    def _dispatch(self, units, group, size, fit, rel, items):
        risk = self.terms["fit_risk"] * (1.25 if size != 1 else 0.88)
        risk *= (0.68 + 0.68 * self.uncertain) * (0.5 if self.demo == "fit" else 1.0)
        risk += 0.13 * max(0, 1 - fit) + 0.17 * max(0, 1 - rel) + 0.055 * bool(self.pair)
        returns = self.condition(
            f"returns/{size}/{group}",
            lambda: int(
                sampling.stream(self.seed, "apparel-returns", self.period, size, group).binomial(
                    units, min(0.87, risk)
                )
            ),
        )
        net = self.price - self.coupon
        ref = self.sales.next_reference
        self.sales.dispatch(
            np.arange(units),
            np.arange(units) < returns,
            due=ROUNDS + 3 + (self.period + size + group) % 8,
            unit_price=100 * net,
            unit_fee=net * 3,
            unit_cost=800,
            return_cost=1400,
        )
        self.cost_by_lot[ref] = sum(COST[x] for x in items) * 100

    def _sell(self, period, interest, carry):
        items = [self.feature, *self.pair]
        tag = sum(LIST[x] for x in items)
        net = self.price - self.coupon
        relative = net / tag
        weak = self.cycle.state_at(0) == "weak"
        sensitivity = 0.008 if weak else 0.0015
        prepared = supply.prepare_supply(self.inventory, self.products, self.plan, period=period)
        own = np.zeros(3, dtype=int)
        stays = np.zeros_like(self.room)
        self.peer_orders.fill(0)
        self.off_room = np.zeros(2, dtype=int)
        shipped = {}
        for z, size in enumerate(SIZE):
            cap = {f"peer{j}": prepared.limits[f"peer{j}/{size}"] for j in range(2)}
            stock = min(prepared.limits[f"{ITEMS[x]}/{size}"] for x in items)
            shelf = StockLimitedChoice(dict(cap, own=stock))
            for g in range(3):
                pivot = (145, 195, 162)[g]
                rivals = []
                for j in range(2):
                    active = self.peer_price[j] < (119, 209)[j]
                    strength = (2.2 if self.peer_group[j] == g else 0.64) * (1.65 if active else 1.0)
                    value = log(0.115 * strength * self.terms["rival_style"][j]) + sensitivity * (
                        pivot - self.peer_price[j]
                    )
                    rivals.append(Offer(f"peer{j}", f"peer{j}", 0, value))
                    # A shopper referred directly to a rival cannot also be in our room.
                    n = int(self.peer_rooms[j, g, z])
                    if n:
                        sold, _ = shelf.clear(
                            [rivals[j]],
                            DemandRules(),
                            size=n,
                            can_wait=False,
                            rng=RecordedDraw(self, f"outside/{j}/{z}/{g}"),
                        )
                        self.off_room[j] += sold.get(f"peer{j}", 0)
                        self.peer_orders[j, g] += sold.get(f"peer{j}", 0)
                n = int(self.room[g, z])
                if not n:
                    continue
                fit = TASTE[g, self.feature] * self.terms["theme"][self.feature]
                if self.pair:
                    fit *= (0.40 + 0.55 * TASTE[g, self.pair[0]]) * (
                        1.5 if self.demo == "styling" else 0.80
                    )
                # Only the unserved portion of this audience is looking for an
                # alternative. It can take a compatible product or go elsewhere.
                intent = self.short[g, z] / n
                replacement = 1 + intent * (TASTE[g, self.feature] - 1)
                weight = (
                    0.15 * self.terms["appeal"] * fit * interest[g] * replacement * (1 + 0.18 * carry)
                )
                utility = (
                    log(weight)
                    - (4.5, 2.5, 3.3)[g] * (relative - 1)
                    + sensitivity * (pivot - net)
                    - 0.0031 * (tag - 99)
                    - self.expect_discount * max(0, relative - 0.75)
                )
                offer = Offer("own", "own", 0, utility)
                rules = DemandRules(
                    wait_weight=1.05 + 0.48 * min(1.8, fit) + self.expect_discount,
                    exit_weight=0.96 + 0.18 * self.repeats + 0.30 * intent,
                )
                sold, left = shelf.clear(
                    [offer, *rivals],
                    rules,
                    size=n,
                    can_wait=period < ROUNDS,
                    rng=RecordedDraw(self, f"choice/{z}/{g}"),
                )
                stays[g, z] = left
                for j in range(2):
                    self.peer_orders[j, g] += sold.get(f"peer{j}", 0)
                units = sold.get("own", 0)
                if units:
                    own[z] += units
                    self._dispatch(units, g, z, fit, relative, items)
            for k, n in cap.items():
                shipped[f"{k}/{size}"] = n - shelf.remaining[k]
            for x in items:
                shipped[f"{ITEMS[x]}/{size}"] = int(own[z])
        self.inventory, _ = supply.settle_supply(prepared, intents=shipped, delivered=shipped)
        return own, stays, relative

    def _next(self, period, stays, sold, relative, interest):
        # The common feed is finite by both audience and size. Every assigned
        # visitor reaches exactly one room in the following segment.
        slots = self.terms["feed"][period]
        own = np.zeros_like(stays)
        offsets = self.condition(
            "feed/offsets", lambda: sampling.stream(self.seed, "feed", period).random((3, 3)).tolist()
        )
        current = np.min([self.quantities(ITEMS[i]) for i in (self.feature, *self.pair)], axis=0)
        stock = [current, self.quantities("peer0"), self.quantities("peer1")]
        engagement = stays.sum(axis=1) / np.maximum(1, self.room.sum(axis=1))
        self.attention.decay()
        self.attention.add(interest * (0.46 + engagement))
        self.feed = []
        for g, row in enumerate(slots):
            relevance = [0.14 + 0.58 * self.attention.values[g]]
            for j in range(2):
                focus = 1.8 if self.peer_group[j] == g else 0.65
                campaign = self.peer_price[j] < (119, 209)[j]
                relevance.append(focus * (1.5 if campaign else 1.0))
            assigned = [0, 0, 0]
            for z, n in enumerate(row):
                requests = {i: round(10000 * w) if stock[i][z] else 0 for i, w in enumerate(relevance)}
                awards = sampling.apportion(requests, n, offset=offsets[g][z])
                own[g, z], self.peer_rooms[0, g, z], self.peer_rooms[1, g, z] = (
                    awards[i] for i in range(3)
                )
                for i in range(3):
                    assigned[i] += awards[i]
            self.feed.append(assigned)
        discount = max(0, 1 - relative)
        extra = min(180, round(stays.sum() * 0.04 + sold.sum() * 0.19))
        source = np.array([0.25 + self.terms["discount_pull"] * discount, 0.45, 0.30])
        bonus = self.condition(
            "distribution/referrals",
            lambda: sampling.stream(self.seed, "referral", period)
            .multinomial(extra, np.outer(source / source.sum(), [0.28, 0.44, 0.28]).ravel())
            .reshape(3, 3)
            .tolist(),
        )
        self.opening_arrivals = np.asarray(self.arrivals[period]) + own + np.asarray(bonus)
        self.room = stays + self.opening_arrivals
        self.expect_discount = min(2.0, 0.64 * self.expect_discount + 2.9 * discount)

    def trade(self, venue, period):
        for j, (g, price, fee) in enumerate(self.condition("peers/actions", self.peer_proposals)):
            if fee and not self.peers[j].spend(fee, "campaign"):
                raise RuntimeError("unfunded promotion")
            self.peer_price[j], self.peer_group[j] = price, g
        self.explained.decay()
        carry = min(2.0, self.explained.values[self.feature])
        self.explained.add(0.48, group=self.feature)
        self.topics.decay()
        topic = DEMONSTRATIONS.index(self.demo)
        exposure = self.topics.values.reshape(4, 3)[topic]
        self.uncertain = self.terms["uncertainty"][period - 1]
        sizing = 0.30 + 1.46 * self.uncertain
        other = 1.28 - 0.94 * self.uncertain
        evidence = (1.0, sizing, other, other)[topic]
        interest = INTEREST[topic] * evidence / (1 + 0.25 * exposure + 0.30 * self.repeats)
        match = TASTE[:, self.feature]
        if self.pair:
            match = 0.5 * (match + TASTE[:, self.pair[0]])
        sold, waiting, relative = self._sell(period, interest, carry)
        stock = [self.quantities(ITEMS[i]) for i in [self.feature, *self.pair]]
        available = np.min(stock, axis=0) > 0
        loss = np.where(available, 0.03, 0.43) / np.maximum(0.62, (interest * match)[:, None])
        self.departed = np.asarray(
            self.condition(
                "studio/departures",
                lambda: sampling.stream(self.seed, "leave", period).binomial(waiting, loss).tolist(),
            )
        )
        if period == ROUNDS:
            # Unfilled attempts expire when the room closes.
            self.departed = waiting.copy()
        waiting -= self.departed
        self.short = waiting * (~available)
        q = self.condition(
            "desk/questions",
            lambda: sampling.stream(self.seed, "questions", period)
            .binomial(self.room.sum(axis=1), 0.098 - 0.047 * self.uncertain)
            .tolist(),
        )
        sizes = self.condition(
            "desk/sizes",
            lambda: sampling.stream(self.seed, "sizes", period)
            .binomial(self.room.sum(axis=0), 0.02 + 0.136 * self.uncertain + 0.035 * (~available))
            .tolist(),
        )
        self.last = dict(
            item=ITEMS[self.feature],
            pair=ITEMS[self.pair[0]] if self.pair else None,
            demo=self.demo,
            paid_price_yuan=self.price - self.coupon,
            coupon_yuan=self.coupon,
            orders=int(sold.sum()),
            orders_by_size=sold.tolist(),
            paid_fen=int(sold.sum()) * (self.price - self.coupon) * 100,
            stayed=int(waiting.sum()),
            questions=q,
            size_questions=sizes,
        )
        if period < ROUNDS:
            seen = np.zeros((4, 3))
            seen[topic] = waiting.sum(axis=1) / np.maximum(self.room.sum(axis=1), 1)
            self.topics.add(seen.ravel())
            self._next(period, waiting, sold, relative, interest * match)


@lru_cache(maxsize=1)
def definition():
    base = prior.definition()
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(
            definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint
        )
        self.definition_hash = sha256(
            bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()
        ).hexdigest()
