"""Creator relationships, overlapping readers and exclusive follow-up dates."""
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_backpack_v37_market as prior
from benchmarks.commute_backpack_content_shared import BackpackContent
from benchmarks.commute_backpack_v37_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim.sampling import stream
from marketing_sim.world import build_world

VERSION = "4.0.0"


class Collaboration(BackpackContent):
    def delivery(self, day, creator, angle, history):
        post = super().delivery(day, creator, angle, history)
        readers = post["buyers"]
        # Multiple creators reaching the same person over a week compete for attention.
        crowded = (history.source_days[:, readers] >= day-7).sum(axis=0)
        returning = history.source_days[creator, readers] >= day-15
        same = history.recent_topic(day, angle, readers, lookback=12)
        # Readers following a series can learn something new from a second use case.
        series = returning & ~same & self.s.followers[creator, readers]
        post["quality"] *= .2 + 1.45 * self.s.creator_intent[creator]
        post["quality"] *= np.where(series, 2.4, 1 / (1 + crowded))
        return post

    def publish(self, day, creator, owner, brief):
        angle, views = super().publish(day, creator, owner, brief)
        # Industry demand for a creator reacts to the observed size of a delivery.
        relative = views / max(1, self.s.prior_views[creator])
        self.p.heat[creator] = max(.55, min(4., self.p.heat[creator] + .45 * (relative - .7)))
        return angle, views


class OperatingRules(prior.OperatingRules):
    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        for name, path in self.paths.items():
            path.content = Collaboration(self, path)
            self.queues[f"{name}.panels"] = path.content.panels_due
        # A creator may have high reach but only a small share of active shoppers.
        jobs = stream(seed, "series-production")
        self.fee *= jobs.uniform(.43, .90, len(self.fee))
        self.creator_intent[:] = jobs.beta(.53, .56, len(self.fee))
        self.rival_pref *= 1.40

    def _offer(self, p, i, day):
        offer = super()._offer(p, i, day)
        # Two shoots can share sample preparation and production work. The cost
        # of blocking another buyer's date rises when current demand is strong.
        ask = offer["ask_yuan"]
        offer.update(option_fee_yuan=round(ask * min(.32, .09 + .05*p.heat[i])),
                     option_strike_yuan=round(ask * .54))
        return offer


@lru_cache(maxsize=None)
def definition(scenario):
    base = prior.definition(scenario)
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported creator market version")
        self.world = build_world(definition(scenario), seed=seed, checkpoint=checkpoint,
                                 calendar_factory=partial(OperatingRules, scenario=scenario))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()
