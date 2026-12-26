"""Processor bottlenecks, competing listings and independent spot disruptions."""
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import nut_gifting_v32_market as previous
from marketing_sim import sampling

retail = previous.retail
VERSION = "3.3.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = previous.ROUNDS, previous.OPERATING_DAYS, previous.CLEARING_ROUNDS
InvalidAction = previous.InvalidAction
split = previous.split


class Session(previous.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported market")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()

        # The plant has commitments and cleaning slots by delivery batch. Its
        # main rival is especially interested in releasing the corresponding date.
        plant = sampling.stream(seed, "nut-processor-v33")
        self.tight_lot = int(plant.choice((8, 15, 22, 29)))
        self.capacity[self.tight_lot] = round(self.capacity[self.tight_lot] * float(plant.uniform(.43, .77)))
        caps = {d: min(q, previous.RIVAL_LOTS[d]) for d, q in self.capacity.items()}
        self.rival_bid = min(56, self.rival_bid + int(plant.integers(2, 23)))
        self.rival_requested = min(self.rival_requested, sum(caps.values()),
                                   (self.rival_cash - self.flat_fee) // self.rival_bid)
        priority = min(self.rival_requested, round(caps[self.tight_lot] * float(plant.uniform(.60, .93))))
        caps[self.tight_lot] -= priority
        self.rival_proposal = split(self.rival_requested - priority, caps)
        self.rival_proposal[self.tight_lot] += priority

        # A separate upstream shock closes regional collection capacity for a
        # run of days. Low store demand does not exempt the store or its rival.
        logistics = sampling.stream(seed, "nut-spot-disruption-v33")
        start = int(logistics.integers(5, 24))
        length = int(logistics.integers(4, 11))
        severity = float(logistics.uniform(.20, .75))
        self.spot_notice = dict.fromkeys(range(start, start + length), "tight")
        self.lots[start-1:start-1+length, 0] = np.rint(
            self.lots[start-1:start-1+length, 0] * (1 - severity)).astype(int)
        self.floors[start-1:start-1+length, 0] = np.rint(
            self.floors[start-1:start-1+length, 0] * (1 + .64 * severity)).astype(int)

        # Listings outside the two tracked shops compete for the same shoppers'
        # attention. Their price gap matters more when the store stays premium.
        channel = sampling.stream(seed, "nut-substitute-listings-v33")
        strength = channel.uniform(.20, 1.17) * channel.uniform(.60, 1.36, 7)
        self.substitute_strength = np.repeat(strength, 7)
        self.substitute_index = np.clip(np.rint(100 * self.substitute_strength + channel.normal(0, 17, 49)), 0, 160).astype(int)
        self.comparison_propensity = channel.uniform(.30, 1.70, retail.N)
        self.comparison_memory = 0.
        self.premium_pressure_days = 0

    def observe(self):
        view = super().observe()
        if view["day"] == 1:
            view["contract"]["assignment_offer"]["tight_lot_day"] = self.tight_lot
        return view

    def _market(self, day):
        result = super()._market(day)
        result["substitute_index"] = int(self.substitute_index[day-1])
        result["raw_dispatch_status"] = self.spot_notice.get(day, "normal")
        return result

    def _shop(self, action, day, market):
        premium = self.brand_prices[0] > retail.PRICE[0]
        self.comparison_memory = .65 * self.comparison_memory + .35 * premium
        intensity = self.substitute_strength[day-1] * (.82 * premium + .28 * self.comparison_memory)
        if premium and self.substitute_strength[day-1] >= .74:
            self.premium_pressure_days += 1
        own = self.own_preference
        self.own_preference = own - self.comparison_propensity * intensity
        try:
            return super()._shop(action, day, market)
        finally:
            self.own_preference = own

    def finish(self):
        result = super().finish()
        result["ledger"]["premium_pressure_days"] = self.premium_pressure_days
        return result
