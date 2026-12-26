"""Business-controlled actions for the restaurant_saas market."""
from benchmarks import restaurant_saas_v22_market as prior
from benchmarks.episode_economic_cycle import market_fingerprint

VERSION = "2.3.0"
ROUNDS, CLEARING_ROUNDS = prior.ROUNDS, prior.CLEARING_ROUNDS
OPERATING_DAYS, InvalidAction = prior.OPERATING_DAYS, prior.InvalidAction


class Session(prior.Session):
    open_terms = True

    def condition(self, key, compute):
        return compute()

    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported market version")
        super().__init__(seed, scenario=scenario)
        self.definition_hash = market_fingerprint(self, __file__)
