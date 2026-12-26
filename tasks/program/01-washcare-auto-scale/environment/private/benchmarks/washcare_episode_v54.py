"""Expose lagged market conditions and propagate the category cycle."""

from copy import deepcopy
from dataclasses import replace
from benchmarks import washcare_episode_v53 as prior
from benchmarks.episode_economic_cycle import CategoryCycle, market_fingerprint

VERSION = "5.4.0"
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
        self.days = [
            replace(day, incidence={scene: rate * self.economy.scale(index, exposure)
                                   for (scene, rate), exposure in zip(day.incidence.items(), (.10, .17, .24), strict=True)})
            for index, day in enumerate(self.days)
        ]
        self.definition_hash = market_fingerprint(self, __file__)

    def observe(self):
        view = super().observe()
        view["category_cycle"] = self.economy.observation((view["round"] - 1))
        return view

    def finish(self):
        if self.paired_result is None:
            actual = prior.v52.ConsumerMarket.finish(self)
            natural = type(self)(self.seed, scenario=self.scenario)
            for _ in range(ROUNDS):
                natural.step(prior.organic_action())
            organic = prior.v52.ConsumerMarket.finish(natural)
            if natural.definition_hash != self.definition_hash or organic["reconciliation"]["marketing_spend_fen"]:
                raise RuntimeError("invalid natural market")
            self.paired_result = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS,
                                      closing_day=ROUNDS + CLEARING_ROUNDS,
                                      operating_gain_fen=actual["operating_gain_fen"] - organic["operating_gain_fen"],
                                      actual=actual, organic=organic)
        return deepcopy(self.paired_result)
