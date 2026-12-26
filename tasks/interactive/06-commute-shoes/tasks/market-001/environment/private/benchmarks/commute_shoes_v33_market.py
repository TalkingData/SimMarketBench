"""Expose lagged market conditions and propagate the category cycle."""

import numpy as np
from marketing_sim.sampling import stream
from benchmarks import commute_shoes_v32_market as prior
from benchmarks.episode_economic_cycle import CategoryCycle, market_fingerprint

VERSION = "3.2.0"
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
        rng = stream(seed, "footwear-exposure")
        for index, day in enumerate(self.arrived):
            exposure = (.10, .19, .28)[self.group[index]]
            if rng.random() > self.economy.scale(int(day) - 1, exposure):
                self.arrived[index] += 4
                self.ready[index] += 4
        for week in range(len(self.reserve_price)):
            self.reserve_price[week] = np.rint(self.reserve_price[week]
                                               * self.economy.scale(week * 7, .10)).astype(int)
        self.definition_hash = market_fingerprint(self, __file__)

    def observe(self):
        view = super().observe()
        view["category_cycle"] = self.economy.observation((view["round"] - 1))
        return view
