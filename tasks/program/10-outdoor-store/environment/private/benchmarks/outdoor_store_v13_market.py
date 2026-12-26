"""Private market conditions replayed on the shared world calendar."""
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

from benchmarks import outdoor_store_v12_market as prior
from benchmarks import episode_market_conditions
from benchmarks.outdoor_store_v12_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim.world import build_world

VERSION = "1.3.0"


class CohortDraw:
    """Supply the committed menu requests; shared choice clearing still allocates the stock."""
    def __init__(self, rules, key, rng):
        self.rules, self.key, self.rng = rules, key, rng

    def multinomial(self, size, probabilities):
        counts = self.rules.condition(self.key, lambda: self.rng().multinomial(size, probabilities).tolist())
        if len(counts) != len(probabilities) or any(type(n) is not int or n < 0 for n in counts) or sum(counts) != size:
            raise ValueError("committed buyer requests do not match the market cohort")
        return counts


class OperatingRules(episode_market_conditions.RecordedConditions, prior.OperatingRules):
    def __init__(self, seed, *, ordinary):
        super().__init__(seed, ordinary=ordinary)
        self.audience.condition = self.condition
        original_rng = self.audience.choice_rng

        def choice_rng(day, basket, time_left, group):
            key = f"shopping/{basket}/{time_left}/{group}"
            return CohortDraw(self, key, lambda: original_rng(day, basket, time_left, group))

        self.audience.choice_rng = choice_rng

    def begin(self, action):
        if self.day == 1:
            # Day one's view includes the opening pool, the first arrivals and the
            # retained attention after opening decay. Restore those applied balances.
            self.opening_arrays(("arrivals", "urgency", "rivals", "weather", "media_rate", "forecast", "lead", "returns",
                                 "prices", "demand", "seen", "mix", "memory", "content"))
            self.appeal, self.extended_terms = self.condition(
                "opening/contracts", lambda: [float(self.appeal), bool(self.extended_terms)])
        super().begin(action)


@lru_cache(maxsize=None)
def definition(ordinary):
    base = prior.definition(ordinary)
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()
                    + Path(episode_market_conditions.__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, ordinary=False, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = build_world(definition(bool(ordinary)), seed=seed, checkpoint=checkpoint,
                                 calendar_factory=partial(OperatingRules, ordinary=ordinary))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()).hexdigest()
