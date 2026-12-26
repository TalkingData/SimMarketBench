"""Cleaning market with flexible prices and authorizations."""
from benchmarks import cleaning_market_v37 as prior
from benchmarks.cleaning_market_v36 import CHANNELS, REGIONS
from benchmarks.cleaning_market_v37 import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from benchmarks.episode_economic_cycle import market_fingerprint

VERSION = "3.8.0"


class Session(prior.Session):
    flexible_actions = True

    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported cleaning market version")
        super().__init__(seed, scenario=scenario)
        self.definition_hash = market_fingerprint(self, __file__)
