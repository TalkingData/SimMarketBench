"""Business-controlled actions for the commute_backpack market."""
from benchmarks import commute_backpack_v34_market as prior
from benchmarks.episode_economic_cycle import market_fingerprint

VERSION = "3.5.0"
ROUNDS, CLEARING_ROUNDS = prior.ROUNDS, prior.CLEARING_ROUNDS
OPERATING_DAYS, InvalidAction = prior.OPERATING_DAYS, prior.InvalidAction


class Session(prior.Session):
    invitation_limit = len(prior.prior.CREATORS)

    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported market version")
        super().__init__(seed, scenario=scenario)
        self.definition_hash = market_fingerprint(self, __file__)
