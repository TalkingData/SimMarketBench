"""Expose lagged market conditions and propagate the category cycle."""

import numpy as np
from marketing_sim.sampling import stream
from benchmarks import commute_backpack_v33_market as prior
from benchmarks.episode_economic_cycle import CategoryCycle, market_fingerprint

VERSION = "3.4.0"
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
        for week, demand in enumerate(self.demand):
            for scene, exposure in enumerate((.17, .24, .12, .22, .15)):
                factor = self.economy.scale(week * 7, exposure)
                demand[scene] *= factor
                self.scene_estimate[week, scene] = round(self.scene_estimate[week, scene] * factor)
        rng = stream(seed, "backpack-exposure")
        self.enter += np.array([3 if draw > self.economy.scale(int(day) - 1, .15) else 0
                                for day, draw in zip(self.enter, rng.random(len(self.enter)), strict=True)])
        self.definition_hash = market_fingerprint(self, __file__)

    def observe(self):
        view = super().observe()
        view["category_cycle"] = self.economy.observation((view["round"] - 1))
        return view
