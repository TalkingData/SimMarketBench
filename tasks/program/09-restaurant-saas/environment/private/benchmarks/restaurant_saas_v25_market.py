"""Private market conditions replayed on the shared world calendar."""
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

from benchmarks import restaurant_saas_v24_market as prior
from benchmarks import episode_market_conditions
from benchmarks.restaurant_saas_v24_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim.world import build_world

VERSION = "2.5.0"


class OperatingRules(episode_market_conditions.RecordedConditions, prior.OperatingRules):
    def begin(self, action):
        if self.week == 1:
            self.opening_arrays(("segments", "shops", "project", "entry", "deadline", "integration", "sponsor",
                                 "incumbent", "compatibility", "arrival", "role", "base_fit", "interest", "reach",
                                 "reserve", "noise", "rival_offer", "rebid_cost", "procurement_pressure",
                                 "partner_fit", "pipeline_pulse", "draws", "links", "link_lag", "sensitivity",
                                 "roles_required", "migration_test", "requirement", "cannot_wait", "pilot_floor",
                                 "launch_capacity", "existing_buyers", "reply_threshold", "reply_reserve", "scheduling_reply"))
            self.rival_cash, self.rival_sales_cash = self.condition(
                "opening/rival_funds", lambda: [self.rival_cash, self.rival_sales_cash])
            for name, m in self.demand.paths.items():
                m.media_wallet.cash = self.rival_cash
                m.retention_wallet.cash = self.rival_sales_cash
                service = self.contracts[name]
                service.open_launch_calendar()
                self.queues[f"{name}.starts"] = service.starts
        super().begin(action)



@lru_cache(maxsize=None)
def definition(scenario):
    base = prior.definition(scenario)
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()
                    + Path(episode_market_conditions.__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported restaurant software market version")
        self.world = build_world(definition(scenario), seed=seed, checkpoint=checkpoint,
                                       calendar_factory=partial(OperatingRules, scenario=scenario))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()
