"""Expose lagged market conditions and propagate the category cycle."""

from marketing_sim.sampling import stream
from benchmarks import nut_gifting_v34_market as prior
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
        rng = stream(seed, "nut-gifting-exposure")
        for index, date in enumerate(self.gift_date):
            if date < prior.retail.HOLIDAY and rng.random() > self.economy.scale(int(date) - 1, .19):
                self.gift_date[index] = 1000
        for index, floors in enumerate(self.floors):
            floors[2] = round(floors[2] * self.economy.scale(index, .12))
        self.definition_hash = market_fingerprint(self, __file__)

    def observe(self):
        view = super().observe()
        view["category_cycle"] = self.economy.observation((view["round"] - 1))
        return view
