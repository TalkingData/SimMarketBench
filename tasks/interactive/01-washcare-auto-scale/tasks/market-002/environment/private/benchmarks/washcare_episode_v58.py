"""Journal the effective advertising and shopping conditions of each opening."""
from benchmarks import washcare_episode_v57 as previous
from benchmarks.episode_economic_cycle import market_fingerprint
from marketing_sim.period_terms import PeriodTerms

VERSION = "5.8.0"
ROUNDS, CLEARING_ROUNDS = previous.ROUNDS, previous.CLEARING_ROUNDS
OPERATING_DAYS = previous.OPERATING_DAYS
InvalidAction = previous.InvalidAction
prior = previous.prior
organic_action = previous.organic_action


class Session(previous.Session):
    world_version = VERSION

    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported washcare version")
        self.rules_revision = f"washcare/{VERSION}/{scenario}"
        super().__init__(seed, scenario=scenario)
        self.definition_hash = market_fingerprint(self, __file__)

    def _platform(self, plans):
        return self._media_requests(plans, {})

    def _opening_inputs(self, thresholds, shopping, action):
        if shopping is None:
            # Clearing uses the demand and creative terms in the initial definition.
            return {}
        terms = PeriodTerms.from_conditions(processing_thresholds=thresholds, demand_rules=shopping.rules)
        return {"terms": terms, "inputs": action}
