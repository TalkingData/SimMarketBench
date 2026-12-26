"""Lossless numeric opening terms for episode adapters using CalendarConditions."""
from base64 import b64decode, b64encode

import numpy as np


class RecordedConditions:
    calendar_conditions = None

    def condition(self, name, compute):
        return self.calendar_conditions.get(name, compute)

    def opening_arrays(self, names):
        def encode():
            rows = {}
            for name in names:
                a = getattr(self, name)
                raw = a.astype(a.dtype.newbyteorder("<"), copy=False).tobytes()
                rows[name] = b64encode(raw).decode("ascii")
            return rows

        rows = self.condition("opening/arrays", encode)
        for name in names:
            a = getattr(self, name)
            a[:] = np.frombuffer(b64decode(rows[name], validate=True), dtype=a.dtype.newbyteorder("<")).reshape(a.shape)
