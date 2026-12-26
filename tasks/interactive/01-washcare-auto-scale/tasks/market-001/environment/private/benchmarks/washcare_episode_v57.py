"""Authorize marketing commitments from the remaining project budget."""
from benchmarks import washcare_episode_v56 as previous
from benchmarks.episode_economic_cycle import CategoryCycle, market_fingerprint

VERSION = "5.7.0"
ROUNDS, CLEARING_ROUNDS = previous.ROUNDS, previous.CLEARING_ROUNDS
OPERATING_DAYS = previous.OPERATING_DAYS
InvalidAction = previous.InvalidAction
prior = previous.prior
organic_action = previous.organic_action


class Session(previous.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported washcare version")
        super().__init__(seed, scenario=scenario)
        self.definition_hash = market_fingerprint(self, __file__)

    def _authorization_limit(self):
        return self._budget()
