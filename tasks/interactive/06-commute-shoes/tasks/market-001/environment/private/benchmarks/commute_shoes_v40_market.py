"""Fit profiles of successive customer cohorts and posted, dated after-sales outcomes."""
from collections import Counter
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_shoes_v36_market as prior
from benchmarks.commute_shoes_market import GROUP, N, SHOES
from benchmarks.commute_shoes_v36_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim.sampling import stream
from marketing_sim.world import build_world

VERSION = "4.0.0"


class OperatingRules(prior.OperatingRules):
    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        # The mix of incoming traffic persists across weeks. A size selected from
        # a shopper's usual shoes can be off in either direction in this range.
        rng = stream(seed, "footwear-fit-cohorts")
        wave = np.tile((self.arrived - 1) // 14, 2)
        usual = self.estimate - self.foot
        offset = rng.choice([-1, 0, 1], size=(4, 3))
        shifted = rng.random(2*N) < .72
        self.foot[:] = np.clip(self.foot + shifted * offset[wave, self.group], 0, 7)
        width = .48*self.width_rate + .52*rng.beta(.7, 1., size=(4, 3))
        self.wide[:] = rng.random(2*N) < width[wave, self.group]
        confusion = rng.beta(.8, 1.2, (4, 3))[wave, self.group]
        self.uncertain[:] = rng.random(2*N) < .09 + .36*self.wide + .12*self.long_walk + .39*confusion
        wrong = rng.random(2*N) < (.13 + .67*confusion)
        direction = np.where(usual, usual, rng.choice([-1, 1], 2*N))
        self.estimate[:] = np.clip(self.foot + wrong*direction, 0, 7)
        # Some cohorts have pronounced requirements for room or heel hold.
        # Sales-page preferences are imperfect proxies for the later fit verdict.
        narrow = rng.beta(.42, 1.28, size=(4, 3))[wave, self.group]
        self.tight_heel = (~self.wide) & (rng.random(2*N) < narrow)
        self.pref[self.tight_heel, 0] += .9
        self.pref[self.wide, 1] += .45
        # All realised buyer profiles, including referred buyers, are saved
        # by the previous version's opening condition in the world journal.
        self.fittings = Counter()

    def begin(self, action):
        if self.day == 0:
            mask = self.condition("customers/heel_fit", lambda: np.packbits(self.tight_heel).tobytes().hex())
            self.tight_heel[:] = np.unpackbits(np.frombuffer(bytes.fromhex(mask), dtype=np.uint8))
        super().begin(action)

    def condition(self, name, compute):
        if name == "checkout/queue":
            self.queue = super().condition(name, compute)
            return self.queue
        if name != "checkout/purchase_terms":
            return super().condition(name, compute)

        def fit_results():
            sizes, ranking, reasons = compute()
            for buyer, pair in zip(self.queue, reasons, strict=True):
                if self.tight_heel[buyer] and not pair[1] and self.shape_gap[buyer] < .57:
                    pair[1] = "width"
            return [sizes, ranking, reasons]

        result = super().condition(name, fit_results)
        del self.queue
        return result

    def resolve(self, queue, item, day):
        if queue != "aftersales":
            return super().resolve(queue, item, day)
        buyer, style, size, price, reason, attempt = self.commerce.orders[item]
        before = self.book["exchanges"]
        super().resolve(queue, item, day)
        exchanged = self.book["exchanges"] > before
        outcome = "exchanged" if exchanged else "refunded" if reason else "kept"
        replacement = 36 + int(self.foot[buyer]) if exchanged else None
        self.fittings[(day - 6*(1+attempt), GROUP[self.group[buyer]], SHOES[style],
                       size + 36, attempt, outcome, reason, replacement)] += 1

    def end_day(self, day):
        super().end_day(day)
        self.recent["fittings"] = [
            dict(order_day=d, segment=g, shoe=shoe, size=size, attempt=a,
                 outcome=outcome, reason=reason, sent_size=sent, pairs=pairs)
            for (d, g, shoe, size, a, outcome, reason, sent), pairs in self.fittings.items()
        ]
        self.fittings.clear()


@lru_cache(maxsize=None)
def definition(scenario):
    base = prior.definition(scenario)
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported footwear market version")
        self.world = build_world(definition(scenario), seed=seed, checkpoint=checkpoint,
                                 calendar_factory=partial(OperatingRules, scenario=scenario))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()
