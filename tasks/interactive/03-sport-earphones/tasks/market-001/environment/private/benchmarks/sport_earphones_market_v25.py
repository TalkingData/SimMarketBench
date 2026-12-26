"""Expose lagged market conditions and propagate the category cycle."""

import numpy as np
from benchmarks import sport_earphones_market_v24 as prior
from benchmarks.episode_economic_cycle import CategoryCycle, market_fingerprint

VERSION = "2.5.0"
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
        for week, heat in enumerate(self.heat):
            for segment, exposure in enumerate((.16, .28, .21)):
                heat[segment] = round(heat[segment] * self.economy.scale(week * 7, exposure))
        for week in range(4):
            self.reserve_fen[week] = np.rint(self.reserve_fen[week]
                                            * self.economy.scale(week * 7, .09)).astype(int)
        self.definition_hash = market_fingerprint(self, __file__)

    def observe(self):
        view = super().observe()
        view["category_cycle"] = self.economy.observation((view["round"] - 1))
        return view
