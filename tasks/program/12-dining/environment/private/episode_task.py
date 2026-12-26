"""Dining vouchers competing for finite purchase occasions and shared restaurant seats."""

from dataclasses import asdict, replace
from functools import lru_cache
from hashlib import sha256
from math import log
from pathlib import Path

import numpy as np

from benchmarks import dining_v2_market as prior
from benchmarks.dining_v2_market import (
    CLEARING_ROUNDS, CONTRACT, COST, InvalidAction, MEALS, OPENING, PRICE, ROUNDS, SEATS, STORES,
)
from marketing_sim import adstock, demand, sampling, world

VERSION = "3.0.0"
WALK_IN_FEN = 1200


class Rules(prior.Rules):
    def __init__(self, seed):
        super().__init__(seed)
        self.queues["return_to_market"] = {}
        self.turnaways = adstock.Adstock(np.zeros(3), .72)

    def initialize_calendar(self, opening):
        def plan():
            rng = sampling.stream(self.seed, "dining-districts")
            days = ROUNDS + CLEARING_ROUNDS
            weekend = np.isin(np.arange(1, days + 1) % 7, [0, 6])
            # Local events drive browsing, prior bookings and unreserved dining.
            flow = rng.lognormal(-.08, .42, (days, 3))
            for i in range(1, days):
                flow[i] = flow[i - 1] ** .68 * flow[i]
            flow[weekend] *= [.60, 1.32, 1.21]
            flow = np.clip(flow, .35, 2.)
            index = np.rint(100 * flow * rng.uniform(.80, 1.20, flow.shape)).astype(int)
            places = rng.lognormal(-.08, .38, (3, 2)) * [[62, 34], [36, 52], [33, 56]]
            events = rng.uniform(.4, 1.65, ((days + 2) // 3, 3, 2)).repeat(3, axis=0)[:days]
            events *= rng.uniform(.7, 1.3, (days, 3, 2))
            forecast = np.maximum(4, np.rint(places * events / flow[:, :, None] ** .45)).astype(int)
            walk = rng.poisson(flow[:, :, None] * places * rng.uniform(.22, .60, (days, 3, 2)))
            return [v.tolist() for v in (flow, index, forecast, walk)]

        self.flow, self.index, self.forecast, self.walk = opening.get("districts", plan)

    def view(self, actor):
        obs = super().view(actor)
        obs["district_index"] = self.index[self.day - 1].copy()
        obs["seat_forecast"] = [[pair.copy() for pair in day]
                                for day in self.forecast[self.day:self.day + 4]]
        return obs

    def seat_distribution(self, rng, total, day):
        # The base calendar's daily staffing draw is common across sittings.
        return rng.poisson(np.array(self.forecast[day - 1]) * (total / 148)).tolist()

    def open_day(self, day):
        super().open_day(day)
        if day == 1:
            self.population = [round(self.terms["scale"] * (0.66 + 1.02 * w) * n)
                               for w, n in zip(self.terms["mix"], (3320, 1910, 2010))]
            self.eligible = self.population.copy()
        self.turnaways.decay()

    def resolve(self, queue, lot, day):
        if queue == "return_to_market":
            m, n = lot
            self.eligible[m] += n
            return
        before = self.used
        super().resolve(queue, lot, day)
        if queue == "visits":
            row = self.batches[lot[0]]
            missed = len(lot[1]) - (self.used - before)
            self.turnaways.add(missed, group=STORES.index(row["store"]))

    def clear_meal(self, m, day):
        j = self.store
        active = m == self.meal and self.limit > 0
        promo = self.ends[m] >= day
        elasticity = 4.5 if self.cycle.state_at(0) == "weak" else 3.8
        flow = self.flow[day - 1]
        dining = (1.22 if day % 7 in (5, 6, 0) else .76) if m == 2 else 1.
        hazard = (.24, .25, .19)[m] * dining * (.5 + .5 * flow[m])
        offers = [demand.Offer("peer", "peer", self.peers[m],
                               elasticity + log(.95 if promo else .58))]
        limits = {"peer": 105 if promo else 55}
        reach = 0.
        if active:
            exposure = .42 + .20 * self.memory.values[j] + .45 * log(1 + self.spend / 120)
            reach = demand.opportunity_probability(exposure * flow[j], 1)
            fit = (1.28 if m == j else .77) * (1.20 if self.content == "menu" else 1.)
            if self.network:
                fit *= 1. + .13 * self.terms["mobility"]
            fit /= 1 + self.turnaways.values[j] / 65
            offers.append(demand.Offer("chain", "chain", self.price, elasticity + log(fit)))
            limits["chain"] = self.limit
        rule = demand.DemandRules(lifetime=1, trigger_probability=demand.opportunity_probability(hazard, 1),
                                  shelf_discovery=reach, price_sensitivity=elasticity / PRICE[m])

        def orders():
            key = ("city", MEALS[m])
            flows, ledger = demand.advance_demand(
                {key: {demand.ELIGIBLE: (self.eligible[m], 0, 0)}}, seed=self.seed, period=day,
                tracked_brand="chain", offers=offers, rules=rule, fulfillment_limits=limits)
            counts = flows[key]
            return dict(ledger["layers"][key],
                        available=sum(counts.get((demand.ELIGIBLE, demand.ELIGIBLE), ())),
                        held=sum(counts.get((demand.ELIGIBLE, demand.HELD), ())))

        result = self.calendar_conditions.get("market/" + MEALS[m], orders)
        sold = result["fulfilled"].get("chain", 0)
        self.peer_sales[m] = result["fulfilled"]["peer"]
        assert result["held"] == sold + self.peer_sales[m] == self.eligible[m] - result["available"]
        self.eligible[m] = result["available"]
        self.queues["return_to_market"].setdefault(day + (5, 8, 10)[m], []).append((m, result["held"]))
        return sold

    def trade(self, venue, day):
        if venue == "opening":
            self.open_day(day)
            return
        self.memory.decay()
        if self.limit:
            self.memory.add(1 + log(1 + self.spend / 120), group=self.store)
        sales = [self.clear_meal(m, day) for m in range(3)]
        self.issue(day, sales[self.meal])

    def end_day(self, day):
        requests = self.walk[day - 1]
        missed = []
        for j, pair in enumerate(requests):
            counts = []
            for t, n in enumerate(pair):
                baseline = min(n, self.layouts[-1][j][t])
                counts.append(baseline - self.serve((j, t), n, 1))
            missed.append(counts)
        charge = sum(map(sum, missed)) * WALK_IN_FEN
        self.account.charge_due(charge, "displacement")
        self.report.update(walk_in_requests=requests, displaced=missed, displacement_fen=charge)
        super().end_day(day)
        if day == ROUNDS + CLEARING_ROUNDS:
            assert self.eligible == self.population
            self.finished["displacement_fen"] = self.account.costs["displacement"]


@lru_cache(maxsize=1)
def definition():
    base = prior.definition()
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest,
                   queues=(*base.queues, "return_to_market"),
                   phases=(("return_to_market", ROUNDS + CLEARING_ROUNDS), *base.phases))


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint)
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + str(seed).encode()).hexdigest()

    def judge_records(self):
        return asdict(self.world.checkpoint())
