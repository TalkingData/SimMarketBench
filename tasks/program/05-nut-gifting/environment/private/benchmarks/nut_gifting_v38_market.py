"""Record the seasonal shop's tender, spot market and actionable retail offers."""
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from benchmarks import nut_gifting_v37_market as prior
from benchmarks.nut_gifting_v37_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim import adstock
from marketing_sim.world import build_world

VERSION = "3.8.0"


class OperatingRules(prior.OperatingRules):
    calendar_conditions = None

    def condition(self, name, compute):
        return self.calendar_conditions.get(name, compute)

    def begin(self, action):
        if self.day == 0:
            # The tender includes future contract lots. The supply and listing calendars
            # also determine what will be visible immediately after a mid-season restore.
            tender = self.condition("processor_tender", lambda: dict(
                tight_lot=self.tight_lot, flat_fee=self.flat_fee, bid_floor=self.bid_floor,
                rival_bid=self.rival_bid, rival_requested=self.rival_requested, interest=self.market_pressure,
                lots=[[d, q, self.rival_proposal[d]] for d, q in self.capacity.items()]))
            self.tight_lot, self.flat_fee, self.bid_floor = tender["tight_lot"], tender["flat_fee"], tender["bid_floor"]
            self.rival_bid, self.rival_requested = tender["rival_bid"], tender["rival_requested"]
            self.market_pressure = tender["interest"]
            self.capacity = {d: q for d, q, _ in tender["lots"]}
            self.rival_proposal = {d: q for d, _, q in tender["lots"]}
            def supply_contract():
                return dict(price=self.contract_price, recovery=self.recovery_price, cover_days=self.rival_cover_days,
                            grades=[[d, self.high_prices[d], self.low_prices[d], self.targets[d], self.premium_share[d]]
                                    for d in self.targets])
            contract = self.condition("supply_contract", supply_contract)
            self.contract_price, self.recovery_price = contract["price"], contract["recovery"]
            self.rival_cover_days = contract["cover_days"]
            for d, high, low, target, share in contract["grades"]:
                self.high_prices[d], self.low_prices[d] = high, low
                self.targets[d], self.premium_share[d] = target, share
            notice = self.condition("dispatch_notices", lambda: list(self.spot_notice.items()))
            self.spot_notice = dict(notice)
            schedules = ("lots", "floors", "willingness", "substitute_strength", "substitute_index",
                         "comparison_propensity", "buyer_demand")
            rows = self.condition("season_terms", lambda: {k: getattr(self, k).tolist() for k in schedules})
            for k in schedules:
                getattr(self, k)[:] = rows[k]
        super().begin(action)


@lru_cache(maxsize=1)
def definition():
    base = prior.definition()
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()
                    + Path(adstock.__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported seasonal shop version")
        self.world = build_world(definition(), seed=seed, checkpoint=checkpoint, calendar_factory=OperatingRules)
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()
