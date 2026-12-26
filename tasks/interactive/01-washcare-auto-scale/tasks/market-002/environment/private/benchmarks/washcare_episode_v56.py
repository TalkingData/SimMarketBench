"""Washcare with merchant-set discounts, plan authorizations and concurrent bookings."""
from benchmarks import washcare_episode_v54 as previous
from benchmarks.episode_economic_cycle import CategoryCycle, market_fingerprint

VERSION = "5.6.0"
ROUNDS, CLEARING_ROUNDS = previous.ROUNDS, previous.CLEARING_ROUNDS
OPERATING_DAYS = previous.OPERATING_DAYS
InvalidAction = previous.InvalidAction
prior = previous.prior  # The calibration tools use the original paired-market accounting.
organic_action = prior.organic_action


class Session(previous.Session):
    flexible_actions = True

    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported washcare version")
        super().__init__(seed, scenario=scenario)
        self.definition_hash = market_fingerprint(self, __file__)
