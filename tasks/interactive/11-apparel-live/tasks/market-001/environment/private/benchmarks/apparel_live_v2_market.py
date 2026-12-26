"""Question mix, stockouts and limited recommendation traffic in a single broadcast."""
from dataclasses import replace
from functools import cached_property, lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import apparel_live_v1_market as prior
from benchmarks.apparel_live_v1_market import CLEARING_ROUNDS, ITEMS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim import adstock, sampling, world

VERSION = "2.0.0"


class Rules(prior.Rules):
    def __init__(self, seed):
        super().__init__(seed)
        self.attention = adstock.Adstock(np.zeros(3), .46)
        self.peer_sales = [0, 0]

    @cached_property
    def opening_conditions(self):
        opening = super().opening_conditions
        audience = sampling.stream(self.seed, "apparel-groups")
        # Body-size mix varies by shopping purpose and by hour.
        sizes = audience.dirichlet([2.4, 3.4, 1.9], (3, 3))
        feed = []
        for t, counts in enumerate(opening["arrivals"]):
            direct, prospects = [], []
            for g, row in enumerate(counts):
                n = sum(row)
                share = sizes[t//6, g]
                direct.append(audience.multinomial(round(.71*n) if t else n, share).tolist())
                prospects.append(audience.multinomial(round(.88*n) if t else 0, share).tolist())
            opening["arrivals"][t] = direct
            feed.append(prospects)
        opening["terms"]["feed"] = feed
        return opening

    def peer_proposals(self):
        offers = super().peer_proposals()
        for j, proposal in enumerate(offers):
            if self.peer_sales[j] >= 42:
                proposal[0] = self.peer_group[j]
        return offers

    def trade(self, venue, period):
        styles = {
            "overview": (1., 1., 1.),
            "fabric": (.78, 1.24, .68),
            "fit": (1.32, .92, 1.05),
            "styling": (.85, .74, 1.44),
        }
        interest = prior.TASTE[:, self.feature] * styles[self.demo]
        if self.pair:
            interest = .5*(interest + prior.TASTE[:, self.pair[0]] * styles[self.demo])
        before = [sum(self.quantities(f"peer{j}")) for j in range(2)]
        # A crowded room reacts to how well the host speaks to its current audience.
        base = self.terms["appeal"]
        mix = self.room.sum(axis=1)
        self.terms["appeal"] = base*(.43 + .57*float(interest @ mix)/max(1, int(mix.sum())))
        super().trade(venue, period)
        self.terms["appeal"] = base
        self.peer_sales = [n - sum(self.quantities(f"peer{j}")) for j, n in enumerate(before)]
        if period == ROUNDS:
            return
        waiting = self.room - self.opening_arrivals
        stock = [self.quantities(ITEMS[i]) for i in [self.feature, *self.pair]]
        available = np.min(stock, axis=0) > 0
        # A missing size can prompt a switch or departure. Only undecided
        # viewers who actually stayed are carried to the next segment.
        loss = np.where(available, .035, .43) / np.maximum(.62, interest[:, None])
        loss += .045*min(3, self.repeats)
        self.departed = np.asarray(self.condition("studio/departures", lambda:
            sampling.stream(self.seed, "leave", period).binomial(waiting, loss).tolist()))
        waiting -= self.departed
        self.last["stayed"] = int(waiting.sum())

        # Referrals are separate from the finite feed shared by all three rooms.
        covered = (waiting @ available + available.mean()) / (waiting.sum(axis=1) + 1)
        self.attention.decay()
        retained = waiting.sum(axis=1) / np.maximum(mix, 1)
        self.attention.add(interest * covered * (.53 + retained) / (1 + .32*self.repeats))
        offsets = self.condition("feed/offsets", lambda:
            sampling.stream(self.seed, "feed", period).random((3, 2)).tolist())
        self.feed = []
        for g, row in enumerate(self.terms["feed"][period]):
            relevance = [.15 + .53*self.attention.values[g] if available.any() else 0.]
            for j in range(2):
                focus = 1.7 if self.peer_group[j] == g else .75
                campaign = self.peer_price[j] < (119, 209)[j]
                relevance.append(focus*(1.3 if campaign else 1.) if sum(self.quantities(f"peer{j}")) else 0.)
            n = sum(row)
            requests = {i: round(10000*w) for i, w in enumerate(relevance)}
            awarded = sampling.apportion(requests, n, offset=offsets[g][0])
            own = sampling.apportion(dict(enumerate(row)), awarded[0], offset=offsets[g][1])
            self.feed.append([awarded[i] for i in range(3)])
            self.opening_arrivals[g] += list(own.values())
        self.room = waiting + self.opening_arrivals


@lru_cache(maxsize=1)
def definition():
    base = prior.definition()
    digest = sha256(bytes.fromhex(base.rules_hash)+Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint)
        self.definition_hash = sha256(
            bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()).hexdigest()
