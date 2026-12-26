"""Private market conditions replayed on the shared world calendar."""
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

from benchmarks import rental_cleaning_v15_market as prior
from benchmarks import episode_market_conditions
from benchmarks.rental_cleaning_v15_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim.world import build_world

VERSION = "1.6.0"


class OperatingRules(episode_market_conditions.RecordedConditions, prior.OperatingRules):
    def begin(self, action):
        if self.day == 1:
            self.opening_arrays(("demand", "fit", "delivery", "auction", "price", "cohorts", "feedback",
                                 "auction_noise", "proof_noise", "buyers", "delivery_estimate",
                                 "copy_measurement_error", "preference"))
            self.rival_budget = self.condition("imitation/budget", lambda: self.rival_budget)
            for campaign in self.content.paths.values():
                campaign.rival.cash = self.rival_budget
        super().begin(action)



@lru_cache(maxsize=None)
def definition(scenario):
    base = prior.definition(scenario)
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()
                    + Path(episode_market_conditions.__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported rental cleaning market version")
        self.world = build_world(definition(scenario), seed=seed, checkpoint=checkpoint,
                                       calendar_factory=partial(OperatingRules, scenario=scenario))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()
