"""Commit creator availability, delivery and paired buyer conditions to the world journal."""
from base64 import b64decode, b64encode
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_backpack_v36_market as prior
from benchmarks.commute_backpack_v36_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim.world import build_world

VERSION = "3.7.0"

OPENING_ARRAYS = (
    "group", "followers", "fan_counts", "loyalty", "enter", "leave", "creator_skill", "category_return",
    "fee", "demand", "rival_pref", "prior_views", "saves_per_thousand", "second_interest",
    "season_shopper", "topic_buzz", "retail_demand", "feed_interest", "topic_quality", "creator_intent",
    "shop_signal", "feed_signal", "compare_day", "taste", "price_sensitivity", "rival_prices", "custom_fit",
    "event_capacity", "studio_cost", "slot_crowding", "sponsored_reach", "sponsored_signal", "scene_estimate",
)


class OperatingRules(prior.OperatingRules):
    calendar_conditions = None

    def condition(self, path, key, compute):
        if path is not None:
            branch = "actual" if path is self.actual else "organic"
            key = f"{branch}/{key}"
        return self.calendar_conditions.get(key, compute)

    def array_conditions(self, path, key, compute):
        # Private JSON stores numeric arrays losslessly, including float tie order.
        def encode():
            rows = {}
            for name, a in compute().items():
                dtype = a.dtype.newbyteorder("<")
                raw = a.astype(dtype, copy=False).tobytes()
                rows[name] = [dtype.str, a.shape, b64encode(raw).decode("ascii")]
            return rows

        rows = self.condition(path, key, encode)
        return {name: np.frombuffer(b64decode(raw, validate=True), dtype=dtype).reshape(shape)
                for name, (dtype, shape, raw) in rows.items()}

    def begin(self, raw):
        if self.day == 0:
            arrays = self.array_conditions(None, "market_profiles",
                                           lambda: {key: getattr(self, key) for key in OPENING_ARRAYS})
            for key in OPENING_ARRAYS:
                getattr(self, key)[:] = arrays[key]
            opening = self.condition(None, "season_contracts", lambda: dict(
                slots=self.dates, deliveries=[[d, qty.tolist()] for d, qty in self.rival_delivery.items()],
                rival_budget=self.rival_initial))
            self.dates = opening["slots"]
            self.rival_delivery = {day: np.array(qty, dtype=int) for day, qty in opening["deliveries"]}
            self.rival_initial = opening["rival_budget"]
            for path in self.paths.values():
                path.rival_balance = path.contracting.rival.cash = self.rival_initial
                path.commerce.opening_supply()
        super().begin(raw)

    def shopping_draws(self, day):
        generate = super().shopping_draws

        def paired_draws():
            # Keep the draws for everyone still in market on either path.
            active = (self.enter <= day) & (day <= self.leave)
            ids = np.flatnonzero(active & ((self.actual.bought == 0) | (self.organic.bought == 0)))
            return dict(buyers=ids, draws=generate(day)[:, ids])

        rows = self.array_conditions(None, "paired_shopping", paired_draws)
        noise = np.zeros((8, prior.terms.N))
        noise[:, rows["buyers"]] = rows["draws"]
        return noise


@lru_cache(maxsize=None)
def definition(scenario):
    base = prior.definition(scenario)
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported creator market version")
        self.world = build_world(definition(scenario), seed=seed, checkpoint=checkpoint,
                                 calendar_factory=partial(OperatingRules, scenario=scenario))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()
