"""Record the launch's effective market conditions in the shared daily journal."""
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import sport_earphones_market_v27 as prior
from benchmarks.sport_earphones_market_v27 import (
    BUDGET, CHANNELS, CLEARING_ROUNDS, INBOUND, InvalidAction, OPERATING_DAYS, ORGANIC, ROUNDS, STOCK,
)
from benchmarks.sport_earphones_transactions import BANDS, OWN

VERSION = "2.8.0"


class OperatingRules(prior.OperatingRules):
    calendar_conditions = None

    def begin(self, action):
        if self.day == 0:
            # Both paths start with the same signed supply schedule, then sell independently.
            # Preserve pre-season terms too: a checkpoint immediately before a new
            # week must reproduce its next public opening, including verifier stress runs.
            schedules = ("shipments", "discounts", "assortment_fit", "industry_pace", "heat",
                         "response", "audience_quality", "media_volume", "reserve_fen")
            opening = self.calendar_conditions.get(
                "opening_terms", lambda: {k: getattr(self, k).tolist() for k in schedules})
            for key in schedules:
                getattr(self, key)[:] = opening[key]
            initial = self.transactions["actual"].stock
            on_hand, transit = self.calendar_conditions.get(
                "opening_supply", lambda: [initial.on_hand, initial.transit])
            for tx in self.transactions.values():
                tx.configure_supply(dict(on_hand), [tuple(row) for row in transit])
                tx.brand.stock = on_hand[OWN]
                tx.brand.industry.supply = np.array([on_hand[k] for k in BANDS])
                tx.brand.industry.received = tx.brand.industry.supply.copy()
        super().begin(action)

    def _path(self, brand):
        return "actual" if brand is self.actual else "organic"

    def _shelf(self, brand, day):
        # Use the same physical balance and due shipments for the preview and execution.
        path = self._path(brand)
        ledger = self.transactions[path].stock
        stock = np.array([ledger.on_hand[k] for k in BANDS])
        for due, sku, amount in ledger.transit:
            if due == day and sku in BANDS:
                stock[BANDS.index(sku)] += amount
        if self.calendar_conditions is None:
            return stock, *self._shelf_terms(stock, day)
        rows = self.calendar_conditions.get(
            path + "/shelf", lambda: [a.tolist() for a in self._shelf_terms(stock, day)])
        return stock, *(np.asarray(row) for row in rows)

    def _allocation(self, brand, day):
        allocation = super()._allocation
        if self.calendar_conditions is None:
            return allocation(brand, day)
        rows = self.calendar_conditions.get(
            self._path(brand) + "/industry_budget", lambda: [a.tolist() for a in allocation(brand, day)])
        return np.asarray(rows[0]), np.asarray(rows[1], dtype=int)

    def placement_quote(self, brand, week, channel, competing_budget):
        return self.calendar_conditions.get(
            self._path(brand) + "/quote/" + CHANNELS[channel],
            lambda: self._quote(week, channel, competing_budget))

    def trade(self, venue, day):
        if venue == "actual.open":
            week = (day - 1) // 7
            # Both branches see the same external market. The last buying week has
            # conversion effects from earlier media, but no new advertising can run.
            names = ["heat", "response"]
            if day <= OPERATING_DAYS:
                names.extend(("audience_quality", "media_volume", "reserve_fen"))
            for name in names:
                values = getattr(self, name)
                values[week] = self.calendar_conditions.get(name, lambda: values[week].tolist())
        super().trade(venue, day)


@lru_cache(maxsize=None)
def definition(scenario):
    base = prior.definition(scenario)
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported sport-earphone launch version")
        self._initialize(definition(scenario), partial(OperatingRules, scenario=scenario), seed, checkpoint)
