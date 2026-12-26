"""Public market monitoring and first-party sales cohort reports for 08."""
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import rental_cleaning_market as previous
from marketing_sim.sampling import stream

VERSION = "1.1.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = previous.ROUNDS, previous.OPERATING_DAYS, previous.CLEARING_ROUNDS
SCENES, CHANNELS, PRODUCTION = previous.SCENES, previous.CHANNELS, previous.PRODUCTION
InvalidAction = previous.InvalidAction


class Session(previous.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported rental cleaning market version")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
        monitoring = stream(seed, "rental-cleaning-v11-monitoring")
        self.delivery_estimate = np.clip(np.rint(100*self.delivery + monitoring.normal(
            0, 12, self.delivery.shape)), 0, None).astype(int)
        self.copy_measurement_error = monitoring.normal(0, 7, self.demand.shape)

    def observe(self):
        view = super().observe()
        for index, channel in enumerate(CHANNELS):
            view["media"][channel]["delivery_index"] = int(self.delivery_estimate[self.day, index])
        for index, scene in enumerate(SCENES):
            series = view["competitor"][scene]
            observed = series["repeated_claims"] + self.copy_measurement_error[self.day, index]
            series["repeated_claims"] = max(0, round(observed))
        view["retail_maturity"] = None
        order_day = self.day-8
        if order_day >= 1:
            placed = self.retail[order_day-1]
            refunds = self.retail[-1]["refunds"]
            view["retail_maturity"] = dict(order_day=order_day, settlement_day=self.day-1,
                                          orders=placed["orders"], refunds=refunds,
                                          kept=placed["orders"]-refunds)
        return view
