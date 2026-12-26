"""Expose lagged market conditions and propagate the category cycle."""

from benchmarks import restaurant_saas_v21_market as prior
from benchmarks.episode_economic_cycle import CategoryCycle, market_fingerprint

VERSION = "2.1.0"
ROUNDS, CLEARING_ROUNDS = prior.ROUNDS, prior.CLEARING_ROUNDS
OPERATING_DAYS = getattr(prior, "OPERATING_DAYS", ROUNDS)
InvalidAction = prior.InvalidAction


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported economic-cycle market version")
        super().__init__(seed)
        self.scenario = scenario
        self.economy = CategoryCycle(seed, ROUNDS, 4, scenario=scenario)
        for week in range(1, len(self.interest)):
            for segment, exposure in enumerate((.18, .20, .24)):
                change = 1 - self.economy.scale(week - 1, exposure)
                self.interest[week, segment] *= 1 - change
                self.procurement_pressure[week, segment] += .43 * change
        self.definition_hash = market_fingerprint(self, __file__)

    def observe(self):
        view = super().observe()
        view["category_cycle"] = self.economy.observation((view["round"] - 1))
        return view
