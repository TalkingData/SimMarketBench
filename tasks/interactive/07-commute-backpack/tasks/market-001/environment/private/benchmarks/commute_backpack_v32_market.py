"""Creator presales with firm production costs and uncertain sponsored distribution."""
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_backpack_v31_market as previous
from marketing_sim import sampling

VERSION = "3.2.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = previous.ROUNDS, previous.OPERATING_DAYS, previous.CLEARING_ROUNDS
CREATORS, BRIEFS, InvalidAction = previous.CREATORS, previous.BRIEFS, previous.InvalidAction


class Session(previous.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported backpack market")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
        orders = sampling.stream(seed, "backpack-v32-shoot")
        # Studio and sample production must be paid before a post performs.
        self.studio_cost = orders.integers(10600, 13700, (7, len(CREATORS)))
        self.slot_crowding = orders.uniform(.75, 1.29, 7)
        # Launch calendars compete for the same pre-production studios.
        self.slot_crowding[:2] += .25
        distribution = sampling.stream(seed, "backpack-v32-sponsored-feed")
        self.sponsored_reach = distribution.uniform(.32, 1.41, (7, len(BRIEFS)))
        self.sponsored_signal = np.clip(np.rint(100*self.sponsored_reach + distribution.normal(
            0, 22, self.sponsored_reach.shape)), 0, 170).astype(int)

    def _terms(self, p, i, day, card):
        offer = super()._terms(p, i, day, card)
        if offer is None:
            return None
        week = (offer["day"]-1)//7
        production = round(self.studio_cost[week,i] * self.slot_crowding[week])
        offer["production_yuan"] = production
        offer["guarantee_yuan"] += production
        return offer

    def observe(self):
        view = super().observe()
        week = (view["day"]-1)//7
        view["market"]["sponsored_index"] = dict(zip(BRIEFS, self.sponsored_signal[week].tolist()))
        return view

    def _publish(self, p, day, creator, owner, brief):
        # Paid placements share the same sponsored feed and have no delivery guarantee.
        # The independently varying feed capacity also affects rival placements.
        week, angle = (day-1)//7, BRIEFS.index(brief)
        original = self.topic_buzz[week, angle]
        self.topic_buzz[week, angle] *= self.sponsored_reach[week, angle]
        try:
            return super()._publish(p, day, creator, owner, brief)
        finally:
            self.topic_buzz[week, angle] = original
