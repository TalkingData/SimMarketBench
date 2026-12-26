"""Expose lagged market conditions and propagate the category cycle."""

from benchmarks import cleaning_market_v36 as prior
from benchmarks.episode_economic_cycle import CategoryCycle, market_fingerprint

VERSION = "3.7.0"
ROUNDS, CLEARING_ROUNDS = prior.ROUNDS, prior.CLEARING_ROUNDS
OPERATING_DAYS = getattr(prior, "OPERATING_DAYS", ROUNDS)
InvalidAction = prior.InvalidAction


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported economic-cycle market version")
        super().__init__(seed)
        self.scenario = scenario
        self.economy = CategoryCycle(seed, OPERATING_DAYS, 28, scenario=scenario)
        self.definition_hash = market_fingerprint(self, __file__)

    def observe(self):
        view = super().observe()
        view["category_cycle"] = self.economy.observation((view["day"] - 1))
        return view

    def signal(self, region, day):
        exposure = dict(zip(prior.REGIONS, (.14, .23, .16, .21), strict=True))[region]
        return round(super().signal(region, day) * self.economy.scale(day - 1, exposure))
