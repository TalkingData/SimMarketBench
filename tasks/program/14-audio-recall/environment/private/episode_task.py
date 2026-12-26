"""Persistent interest in a series and fatigue in the campaign and natural-return calendars."""
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import audio_recall_v2_market as prior
from benchmarks.audio_recall_v2_market import CLEARING_PERIOD_UNIT, CLEARING_ROUNDS, InvalidAction, N, OPERATING_DAYS, ROUNDS
from marketing_sim import sampling, world

VERSION = "3.0.0"


class Arm(prior.Arm):
    def load(self, rows):
        super().load(rows)
        self.ignored = np.zeros(N)
        self.counter = np.zeros(2)
        self.overlap = np.zeros(2, dtype=bool)

    def run(self, week, action, u, terms, updates, rival, latest):
        release = np.asarray(updates)[self.series]
        buzz, delivery = self.outlook
        # Catch-up and re-listening have different demand from following a new chapter.
        gap = np.asarray(latest)[self.series] - self.episode
        caught_up = gap == 0
        waiting = (gap == 1) & release
        pull = buzz[self.series]
        natural = (.42 + 1.02*pull) * np.where(waiting, 1.28, np.where(caught_up, .58, 1.))
        # Already visible releases have fewer listeners left to draw in by message.
        lift = delivery[self.series] * np.where(caught_up, .16, .58 + .55*np.minimum(gap, 2))
        # An update is more visible to casual listeners if it already has traction.
        # On a crowded release day a competing premiere also delays discovery.
        lift *= (np.where(release, 1.00, .84) * np.where(np.asarray(rival)[self.series], .72, 1.00)
                 / (1 + 2.45*self.ignored + 1.1*pull))
        lift *= np.where(waiting, .58, 1.)
        # Listeners who waited out a competing premiere have time to catch up.
        lift *= 1 + 1.15*self.overlap[self.series]
        self.overlap = np.asarray(updates) & np.asarray(rival)
        terms = {**terms, "organic": terms["organic"]*natural, "lift": terms["lift"]*lift}
        competition = np.asarray(rival, dtype=float) + self.counter
        super().run(week, action, u, terms, updates, competition, latest)
        # Only delivered messages can go unanswered. A later listen clears that history.
        sent = self.history.source_days[0] == week
        self.ignored *= .67
        self.ignored[sent] += 1
        self.ignored[self.last == week] = 0
        # Competing channels reallocate limited recommendation space to the series
        # attracting more attention. They see listening, not the advertiser's actions.
        plays = np.bincount(self.series[self.last == week], minlength=2)
        self.counter = .55*self.counter + .45*(plays + 50)/(plays.sum() + 100)


class Rules(prior.Rules):
    def __init__(self, seed):
        super().__init__(seed)
        self.actual, self.organic = Arm(), Arm()
        self.accounts = [self.actual.account, self.organic.account]

    def trade(self, venue, week):
        def release_week():
            rng = sampling.stream(self.seed, "audio-interest", week)
            return rng.uniform(-1., 1., (2, 2)).tolist()

        shocks = np.asarray(self.calendar_conditions.get("series_attention", release_week))
        if week == 1:
            self.interest = shocks
        else:
            weights = np.where(self.board()[0], .83, .91)
            self.interest = weights*self.interest + (1.-weights**2)**.5 * shocks
        buzz = np.clip(.67 + .70*self.interest[0], .05, 1.65)
        delivery = np.clip(1.05 + 1.22*self.interest[1] - .88*self.interest[0], .03, 2.30)
        for arm in (self.actual, self.organic):
            arm.outlook = buzz, delivery
        super().trade(venue, week)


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
