"""Expose lagged market conditions and propagate the category cycle."""

import numpy as np
from benchmarks import rental_cleaning_v12_market as prior
from benchmarks.episode_economic_cycle import CategoryCycle, market_fingerprint

VERSION = "1.3.0"
ROUNDS, CLEARING_ROUNDS = prior.ROUNDS, prior.CLEARING_ROUNDS
OPERATING_DAYS = getattr(prior, "OPERATING_DAYS", ROUNDS)
InvalidAction = prior.InvalidAction


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported economic-cycle market version")
        super().__init__(seed)
        self.scenario = scenario
        self.economy = CategoryCycle(seed, ROUNDS, 7, scenario=scenario)
        for day in range(1, len(self.demand)):
            for scene, exposure in enumerate((.24, .19, .12, .16)):
                factor = self.economy.scale(day - 1, exposure)
                self.demand[day, scene] *= factor
                self.cohorts[day, scene] = round(self.cohorts[day, scene] * factor)
            self.auction[day] = np.rint(self.auction[day] * self.economy.scale(day - 1, .09)).astype(int)
        self.definition_hash = market_fingerprint(self, __file__)

    def observe(self):
        view = super().observe()
        view["category_cycle"] = self.economy.observation((view["round"] - 1))
        return view
