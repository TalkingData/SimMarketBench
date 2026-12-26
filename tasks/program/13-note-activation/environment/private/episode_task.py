"""The third-day reminder queue and the voluntary return to a saved workspace."""
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import note_activation_v2_market as prior
from benchmarks.note_activation_v2_market import CLEARING_ROUNDS, InvalidAction, ROUTES, ROUNDS, SOURCE
from marketing_sim import world

VERSION = "3.0.0"


class Rules(prior.Rules):
    def trade(self, venue, day):
        super().trade(venue, day)
        if venue == "desk" and day == 1:
            # Schedules vary by acquisition source and week. One contact never
            # carries fatigue over to unrelated sign-ups in a later cohort.
            self.routines = self.draw("return-routines", lambda r: (
                r.uniform(-.27, .28, 3) + r.uniform(-.08, .08, (3, 3))).tolist())

    def register(self, day, j, size):
        super().register(day, j, size)
        self.lots[day, j].receipt["reminded_reuses"] = None

    def resolve(self, queue, key, day):
        if queue != "resume":
            return super().resolve(queue, key, day)
        start, j = key
        lot = self.lots[key]
        row, u = lot.receipt, lot.draws
        self.report["cohorts"].append(row)
        ids = np.flatnonzero(lot.saved)
        sent = self.notify[j]
        called = ids[np.argsort(u[ids, 7])[:sent]]
        # More recent requests for follow-up tend to be more receptive. A
        # notification may also interrupt a self-directed return to the app.
        response = .20 + self.routines[(start-1)//7][j] - .36*u[called, 7]
        prob = np.where(lot.useful, .70, .07)
        prob[called] += np.where(lot.useful[called], response, .12*response)
        if self.sale_end[j] >= day:
            prob *= .80
        lot.reused = lot.saved & (u[:, 8] < prob.clip(0, 1))
        kept = int(lot.reused.sum())
        row.update(reminders=sent, reuses=kept, reminded_reuses=int(lot.reused[called].sum()))
        self.report["reuses"][j] = kept
        self.reused += kept
        self.sent += sent
        self.queues["checkout"][day+4].append(key)


@lru_cache(maxsize=1)
def definition():
    base = prior.definition()
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint)
        self.definition_hash = sha256(
            bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()
        ).hexdigest()
