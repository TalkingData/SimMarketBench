"""Business-controlled actions for the commute_shoes market."""
from marketing_sim.sampling import stream
from benchmarks import commute_shoes_v33_market as prior
from benchmarks.episode_economic_cycle import market_fingerprint

VERSION = "3.4.0"
ROUNDS, CLEARING_ROUNDS = prior.ROUNDS, prior.CLEARING_ROUNDS
OPERATING_DAYS, InvalidAction = prior.OPERATING_DAYS, prior.InvalidAction


class Session(prior.Session):
    open_terms = True

    def _coupon_returns(self, coupon):
        return min(1., max(0., (coupon - 30) / 30))

    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported market version")
        super().__init__(seed, scenario=scenario)
        roster = stream(seed, "footwear-service-handover")
        # Local collection routes have recurring afternoon handover days.
        self.late_days = set(roster.choice(7, size=int(roster.integers(1, 7)), replace=False))
        self.definition_hash = market_fingerprint(self, __file__)

    def observe(self):
        view = super().observe()
        view["channel"]["late_handover"] = self.day % 7 in self.late_days
        return view

    def _aftercare(self, day, action):
        reasons = super()._aftercare(day, action)
        if (day - 1) % 7 in self.late_days:
            reserved = self.slots * action.get("exchange_reserve_pct", 50) // 100
            used = self.slots - self.remaining_slots
            expired = max(0, reserved - used)
            self.remaining_slots -= expired
            self.book["unused_slots"] += expired
        return reasons
