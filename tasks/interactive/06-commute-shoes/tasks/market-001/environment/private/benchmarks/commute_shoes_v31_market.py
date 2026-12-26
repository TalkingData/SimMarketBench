"""Competing footwear campaigns, traffic quality and finite outlet recovery."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_shoes_v3_market as previous
from marketing_sim import sampling

VERSION = "3.1.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = previous.ROUNDS, previous.OPERATING_DAYS, previous.CLEARING_ROUNDS
InvalidAction = previous.InvalidAction
GROUP = previous.GROUP
PAGES = ("fit", "test", "look")
shoe = previous.previous
grid = shoe.v1.grid


class Session(previous.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported footwear market version")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
        platform = sampling.stream(seed, "footwear-platform-v31")
        self.campaign = platform.uniform(.0, .82, (7, 3))
        self.intent_drag = platform.uniform(.16, 1.30, (7, 3))
        for week, segment in enumerate(platform.integers(0, 3, 7)):
            self.campaign[week, segment] += .62
            self.intent_drag[week, segment] += .39
        self.creative_need = platform.integers(0, 3, (7, 3))
        self.creative_hint = np.where(platform.random((7, 3)) < .71, self.creative_need,
                                      platform.integers(0, 3, (7, 3)))
        self.intent_signal = np.clip(np.rint(100 - 38*self.intent_drag + platform.normal(0, 14, (7, 3))), 0, 100)
        self.competitor_rate *= 1 + .57*self.campaign
        self.reserve_price = np.rint(self.reserve_price * (1 + .42*self.campaign)).astype(int)
        # Starting outlet commitments and other merchants' net returns determine
        # a finite set of grade-A slots. Low-grade pallets always have a buyer.
        outlet = sampling.stream(seed, "footwear-outlet-v31")
        self.outlet_capacity = np.rint(self.stock * outlet.uniform(.14, .58, (2,8))).astype(int)
        self.outlet_soft = np.rint(self.tradein * outlet.uniform(.38, .75, (2,8))).astype(int)
        self.book["low_intent_paid"] = 0

    def observe(self):
        view = super().observe()
        view["discovery"]["intent_index"] = previous.segments(self.intent_signal[self.day//7])
        view["discovery"]["creative_hint"] = {
            group: PAGES[int(index)] for group, index in zip(GROUP, self.creative_hint[self.day//7])
        }
        view["season"]["tradein_capacity"] = grid(self.outlet_capacity)
        view["season"]["excess_tradein_fen"] = grid(self.outlet_soft)
        return view

    def _first_visits(self, day, action, ids):
        pool = super()._first_visits(day, action, ids)
        week = (day-1)//7
        paid = ids[self.organic_entry[ids] & ~self.direct[ids]]
        penalty = self.intent_drag[week, self.group[paid]] * (1.75 - self.quality_draw[paid])
        matches = self.creative_need[week, self.group[paid]] == PAGES.index(action["page"])
        penalty = np.where(matches, .30*penalty - .35, penalty)
        self.shocks[paid, :2] -= penalty[:,None]
        self.book["low_intent_paid"] += int(np.count_nonzero(penalty > .7))
        return pool

    def _sell(self, day, action):
        outside = self.outside_strength
        # Advertised alternatives stay active even if the rival's paid slots are used up.
        self.outside_strength += .44*float(self.campaign[(day-1)//7, GROUP.index(action["audience"])])
        try:
            super()._sell(day, action)
        finally:
            self.outside_strength = outside

    def finish(self):
        if self.closed is not None:
            return deepcopy(self.closed)
        result = super().finish()
        ledger = result["ledger"]
        priority = np.minimum(self.stock, self.outlet_capacity)
        lower = self.stock - priority
        receipt = int((priority*self.tradein + lower*self.outlet_soft).sum())
        reduction = ledger["clearance_receipt_fen"] - receipt
        ledger.update(clearance_priority_pairs=int(priority.sum()), clearance_excess_pairs=int(lower.sum()),
                      clearance_receipt_fen=receipt, clearance_loss_fen=ledger["clearance_stock_cost_fen"]-receipt)
        ledger["net_fen"] -= reduction
        result["operating_gain_fen"] = ledger["net_fen"]
        self.closed = result
        return deepcopy(result)
