"""Sport-earphone launch: storewide discounts, comparison shopping and competing offers."""
from dataclasses import asdict, replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import sport_earphones_market_v28 as prior
from benchmarks.sport_earphones_market_v2 import NORMAL_SHELF, SEGMENTS
from benchmarks.sport_earphones_market_v28 import (
    BUDGET, CHANNELS, CLEARING_ROUNDS, INBOUND, InvalidAction, OPERATING_DAYS, ORGANIC, ROUNDS, STOCK,
)
from benchmarks.sport_earphones_transactions import EarphoneTransactions
from marketing_sim import adstock, contact_history, sampling

VERSION = "3.0.0"


class LaunchOrders(EarphoneTransactions):
    def __init__(self, session, brand):
        super().__init__(session, brand)
        n = len(session.segment)
        brand.visits = contact_history.ContactHistory(
            np.zeros(n), np.zeros(n, dtype=int), np.full((3, n), -1), np.full((3, n), -1))
        self.promotions = adstock.Adstock(np.zeros(3), retention=.65)

    def pricing(self, day, idx, coupon, shelf):
        # A coupon costs margin on every order, including customers who only
        # discover it at payment. Only informed shoppers can change timing.
        if not coupon:
            return .57, np.zeros(len(idx))
        s = self.session
        comparing = s.appeal[idx] < s.comparison_rate(day)[s.segment[idx]]
        recall = np.minimum(1., self.brand.visits.strength[idx])
        informed = np.maximum(comparing, recall)
        # Small differences are less salient than the normal price spread
        # between offers. Above it, additional savings have diminishing value.
        value = 110 * -np.expm1(-coupon / 110) * (coupon / (coupon + 5))
        # Compare the net price with offers still on the shelf for this use.
        # The usual list price remains a fallback when alternatives sell out.
        availability, prices, fit = shelf
        weights = availability * fit
        benchmark = (weights @ prices + .4 * 699) / (weights.sum(axis=1) + .4)
        premium = np.maximum(0., 699 - coupon - benchmark)
        switch = 1.35 / (1 + (premium[s.segment[idx]] / 160) ** 2)
        lift = .002 * value * informed * switch * s.price_sensitive[idx] * (1 + .6 * recall)
        return .57 + .43 * min(1., coupon / 80) * informed, lift

    def response(self, week, buyers, segment):
        # Keep the audience mix of the placement even if checkout falls
        # after the next change in the channel's inventory.
        b = self.brand
        dates = np.vstack((b.last_mature_review[buyers] - 2, b.last_touch[1:, buyers]))
        weeks = np.maximum(0, (dates - 1) // 7)
        response = self.session.response[weeks, np.arange(3)[:, None], segment]
        # A qualified visit on this particular placement leaves a stronger
        # impression than a view without a visit.
        visited = (dates > 0) & (dates == b.visits.source_days[:, buyers])
        return response * np.where(visited, 1.32, .86)


class OperatingRules(prior.OperatingRules):
    transaction_type = LaunchOrders

    def initialize_calendar(self, opening):
        def terms():
            rng = sampling.stream(self.seed, "earphones-comparison")
            # Season, segment and week all affect natural comparison traffic.
            mix = (rng.beta(2, 2) + rng.normal(0, .13, 3) + rng.normal(0, .22, (5, 3)))
            matching = rng.uniform(.1, 1., 3) * [.45, 1., .65]
            return mix.tolist(), matching.tolist()

        mix, matching = opening.get("comparison_market", terms)
        self.mix = np.array(mix)
        self.matching = np.array(matching)

    def comparison_rate(self, day):
        event = any(start <= day < start + 3 for start in self.deal_days)
        return np.clip(self.mix[(day - 1) // 7] + .12 * event, .05, .95)

    def _market(self, b, d):
        market = super()._market(b, d)
        rng = sampling.stream(self.seed, "earphones-price-panel", d)
        for panel in market["purchase_panel"].values():
            for segment, rate in zip(SEGMENTS, self.comparison_rate(d), strict=True):
                panel[segment]["price_comparers"] = int(rng.binomial(panel[segment]["sample"], rate))
        return market

    def _shelf(self, brand, day):
        stock, supply, prices, fit = super()._shelf(brand, day)
        path = self._path(brand)
        history = self.transactions[path].promotions.values
        # Yesterday's advertised discount is public. Well-stocked substitutes
        # can match it more closely; the opening and the trade use one price.
        def response():
            cover = np.minimum(1., stock / NORMAL_SHELF)
            return np.rint(history * self.matching * cover).astype(int).tolist()

        markdown = (response() if self.calendar_conditions is None else
                    self.calendar_conditions.get(path + "/matching", response))
        return stock, supply, np.maximum(199, prices - markdown), fit

    def trade(self, venue, day):
        super().trade(venue, day)
        path, stage = venue.split(".")
        if stage == "checkout":
            tx = self.transactions[path]
            tx.brand.visits.decay(.8)
            tx.promotions.decay()
            if path == "actual" and day <= OPERATING_DAYS and self.before_stock:
                tx.promotions.add(np.full(3, .35 * self.plan["coupon_yuan"]))
        elif path == "actual":
            self.before_stock = self.actual.stock


@lru_cache(maxsize=None)
def definition(scenario):
    base = prior.definition(scenario)
    digest = sha256(bytes.fromhex(base.rules_hash))
    for path in (__file__, adstock.__file__, contact_history.__file__):
        digest.update(Path(path).read_bytes())
    return replace(base, version=VERSION, rules_hash=digest.hexdigest())


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported sport-earphone launch version")
        self._initialize(definition(scenario), partial(OperatingRules, scenario=scenario), seed, checkpoint)

    def judge_records(self):
        return asdict(self.world.checkpoint())
