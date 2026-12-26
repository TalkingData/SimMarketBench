"""Recurring customer groups and the fit of the same last after a size exchange."""
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_shoes_v40_market as prior
from benchmarks.commute_shoes_market import N
from benchmarks.commute_shoes_v40_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim.sampling import stream
from marketing_sim.world import build_world

VERSION = "4.1.0"


class OperatingRules(prior.OperatingRules):
    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        # Some visitors come from recurring sources within each use case. Others
        # retain the rotating fortnightly profiles, including the sizing errors.
        rng = stream(seed, "shoe-recurring-audiences")
        source = rng.dirichlet([.72, .38, 1.20], 3)
        recurring = rng.random(2*N) < .78
        draw = rng.random(2*N)
        broad, narrow = source[self.group, :2].T
        # Retain unrelated style preferences but reattach the comfort signals
        # from the previous edition to each shopper's actual requirements.
        self.pref[self.tight_heel, 0] -= .9
        self.pref[self.wide, 1] -= .45
        self.wide[recurring] = (draw < broad)[recurring]
        self.tight_heel[recurring] = ((broad <= draw) & (draw < broad + narrow))[recurring]
        self.pref[self.tight_heel, 0] += .9
        self.pref[self.wide, 1] += .45
        needs_help = (.18 + .30*self.wide + .16*self.tight_heel
                      + .12*self.long_walk + .16*(self.estimate != self.foot))
        self.uncertain[recurring] = (rng.random(2*N) < needs_help)[recurring]

    def resolve(self, queue, item, day):
        if queue != "aftersales":
            return super().resolve(queue, item, day)
        self.fitting_order = self.commerce.orders[item]
        try:
            super().resolve(queue, item, day)
        finally:
            del self.fitting_order

    def condition(self, name, compute):
        if not name.startswith("aftercare/"):
            return super().condition(name, compute)

        def customer_terms():
            terms = compute()
            buyer, style, _, _, reason, attempt = self.fitting_order
            if reason == "size" and attempt == 0:
                # A different length does not change the shape of the last.
                if style == 0:
                    terms[3] = bool(self.wide[buyer] and self.shape_gap[buyer] < .72)
                else:
                    terms[3] = bool(self.tight_heel[buyer] and self.shape_gap[buyer] < .57)
            return terms

        return super().condition(name, customer_terms)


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
