"""Private shopper profiles and applied competitive offers in the shared world journal."""
from base64 import b64decode, b64encode
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_shoes_v35_market as prior
from benchmarks.commute_shoes_v35_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim.world import build_world

VERSION = "3.6.0"
# One row per shopper (including potential referrals). Preserve float precision,
# shape and byte order without copying millions of decimal digits into every replay.
PROFILES = ("arrived", "ready", "group", "wide", "long_walk", "foot", "estimate", "uncertain",
            "shape_gap", "pref", "shocks", "draws", "direct", "organic_entry", "source_draw",
            "help_draw", "quality_draw", "pool_draw")
TERMS = ("week_demand", "sensitivity", "pool_share", "reserve_price", "competitor_rate", "campaign", "intent_drag",
         "creative_need", "creative_hint", "intent_signal", "base_staff", "agency", "floor",
         "tradein", "outlet_capacity", "outlet_soft", "scheduled", "rival_regular", "fast_pool")


class OperatingRules(prior.OperatingRules):
    calendar_conditions = None

    def condition(self, name, compute):
        return self.calendar_conditions.get(name, compute)

    def _enquiry_sample(self, day):
        if hasattr(self, "enquiry_panel"):
            return np.asarray(self.enquiry_panel[day - 1][0], dtype=int)
        return super()._enquiry_sample(day)

    def _enquiry_responses(self, day, size):
        if hasattr(self, "enquiry_panel"):
            return np.asarray(self.enquiry_panel[day - 1][1], dtype=float)
        return super()._enquiry_responses(day, size)

    def begin(self, action):
        if self.day == 0:
            def profiles():
                rows = {}
                for name in PROFILES:
                    a = getattr(self, name)
                    raw = a.astype(a.dtype.newbyteorder("<"), copy=False).tobytes()
                    rows[name] = b64encode(raw).decode("ascii")
                return rows

            rows = self.condition("customers/opening_profiles", profiles)
            for name in PROFILES:
                a = getattr(self, name)
                a[:] = np.frombuffer(b64decode(rows[name], validate=True),
                                     dtype=a.dtype.newbyteorder("<")).reshape(a.shape)
            terms = self.condition("market/opening_terms", lambda: dict(
                arrays={name: getattr(self, name).tolist() for name in TERMS},
                late_days=sorted(map(int, self.late_days)), rival_wage=self.rival_wage,
                media_cap=self.rival_daily_cap, focus=self.competitor_focus,
                look_affinity=self.look_affinity, outside=self.outside_strength))
            for name in TERMS:
                getattr(self, name)[:] = terms["arrays"][name]
            # These are the signed opening balances and already-booked deliveries.
            # Later debits, reservations and stock issues go through their usual accounts.
            def contracts():
                stock = self.commerce.state
                return dict(on_hand=stock.on_hand, transit=stock.transit,
                            staff_width=self.commerce.staff.width, cash=[a.available for a in self.accounts])

            opening = self.condition("contracts/opening_balances", contracts)
            self.commerce.state = replace(self.commerce.state, on_hand=opening["on_hand"],
                                          transit=tuple(tuple(row) for row in opening["transit"]))
            self.commerce._publish_stock(self.commerce.state)
            self.received[:] = self.stock
            self.rival_received[:] = self.rival_stock
            self.commerce._open_spot(0)
            self.commerce.staff.width = opening["staff_width"]
            for wallet, cash in zip(self.accounts, opening["cash"], strict=True):
                wallet.cash = cash
            self.media_cash, self.rival_media, self.rival_labor, self.rival_budget, self.rival_supply_cash = opening["cash"]
            self.rival_media_open, self.rival_labor_open = self.rival_media, self.rival_labor
            self.rival_budget_open, self.rival_supply_open = self.rival_budget, self.rival_supply_cash

            def enquiry_samples():
                samples = []
                for day in range(1, ROUNDS + 1):
                    ids = self._enquiry_sample(day)
                    samples.append([ids.tolist(), self._enquiry_responses(day, len(ids)).tolist()])
                return samples

            self.enquiry_panel = self.condition("discovery/enquiry_panel", enquiry_samples)
            self.late_days = set(terms["late_days"])
            self.rival_wage, self.rival_daily_cap = terms["rival_wage"], terms["media_cap"]
            self.competitor_focus = terms["focus"]
            self.look_affinity, self.outside_strength = terms["look_affinity"], terms["outside"]
        super().begin(action)


@lru_cache(maxsize=None)
def definition(scenario):
    base = prior.definition(scenario)
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported footwear market version")
        self.world = build_world(definition(scenario), seed=seed, checkpoint=checkpoint,
                                 calendar_factory=partial(OperatingRules, scenario=scenario))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()
