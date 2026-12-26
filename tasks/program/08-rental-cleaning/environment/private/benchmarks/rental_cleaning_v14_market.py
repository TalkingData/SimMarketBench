"""Business-controlled actions for the rental_cleaning market."""
from benchmarks import rental_cleaning_v13_market as prior
from benchmarks.episode_economic_cycle import market_fingerprint
from marketing_sim.sampling import stream

VERSION = "1.4.0"
ROUNDS, CLEARING_ROUNDS = prior.ROUNDS, prior.CLEARING_ROUNDS
OPERATING_DAYS, InvalidAction = prior.OPERATING_DAYS, prior.InvalidAction


class Session(prior.Session):
    open_terms = True

    def condition(self, name, compute):
        return compute()

    def _distribution_bonus(self, bid):
        return 0.

    def _evidence_fit(self, day, scene, evidence):
        # Different cohorts can value different evidence for the same concern.
        return super()._evidence_fit(day, scene, evidence) * self.preference[(day-1)//7, scene, evidence]

    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported market version")
        super().__init__(seed, scenario=scenario)
        self.preference = stream(seed, "evidence-preference").uniform(.55, 1.45, (4, 4, 3))
        self.definition_hash = market_fingerprint(self, __file__)
