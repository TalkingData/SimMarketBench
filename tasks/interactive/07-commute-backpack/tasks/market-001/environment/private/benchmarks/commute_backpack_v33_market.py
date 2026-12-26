"""Public platform indices and store receipts for the V3.2 backpack economy."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_backpack_v32_market as previous
from marketing_sim import sampling

VERSION = "3.3.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = previous.ROUNDS, previous.OPERATING_DAYS, previous.CLEARING_ROUNDS
CREATORS, BRIEFS = previous.CREATORS, previous.BRIEFS
InvalidAction = previous.InvalidAction


class Session(previous.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported backpack market version")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
        monitor = sampling.stream(seed, "backpack-v33-platform-monitor")
        self.scene_estimate = np.clip(np.rint(100*self.demand + monitor.normal(0, 12, self.demand.shape)),
                                      0, None).astype(int)
        self.presale_receipt = None
        self._presale_orders = []

    def observe(self):
        view = super().observe()
        week = (view["day"]-1)//7
        view["market"]["scene_index"] = dict(zip(BRIEFS, self.scene_estimate[week].tolist()))
        view["presale_receipt"] = deepcopy(self.presale_receipt)
        return view

    def _buy(self, path, day, noise):
        if path is self.actual:
            open_units = {key: event["left"] for key, event in path.events.items()}
        super()._buy(path, day, noise)
        if path is self.actual:
            for key, units in open_units.items():
                sold = units - path.events[key]["left"]
                if sold:
                    creator, slot = key
                    self._presale_orders.append(dict(creator=CREATORS[creator], slot_day=slot, units=sold))

    def _day(self, path, day, book, survey, noise):
        if path is not self.actual:
            return super()._day(path, day, book, survey, noise)
        opening_events = dict(path.events)
        due = tuple(path.custom_due.get(day, ()))
        self._presale_orders = []
        super()._day(path, day, book, survey, noise)
        signed = [dict(creator=CREATORS[creator], slot_day=slot, units=event["left"])
                  for (creator, slot), event in path.events.items() if (creator, slot) not in opening_events]
        released = [dict(creator=CREATORS[creator], slot_day=slot, units=event["left"])
                    for (creator, slot), event in opening_events.items()
                    if (creator, slot) not in path.events and event["left"]]
        matured = (dict(order_day=day-9, kept=sum(kept for kept, _ in due),
                        refunds=sum(refunds for _, refunds in due)) if due else None)
        self.presale_receipt = dict(day=day, signed=signed, orders=self._presale_orders,
                                    released=released, matured=matured)
