"""Same retail contract, with competing replenishment routes and local service queues."""
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import merchant_recruit_v3_market as prior
from benchmarks.merchant_recruit_v3_market import (
    BOOK_FEE, BORROW, CATEGORIES, CELLS, CLEARING_PERIOD_UNIT, CLEARING_ROUNDS, CONTRACT,
    DISTRICTS, FIELD_HOURS, GROUPS, HOUSEHOLDS_PER_PANEL, INCUMBENTS, InvalidAction,
    MAX_SAFE_INTEGER, MOVE, OPENING, OPERATING_DAYS, PANELS, RIDER_FEE, ROUNDS, SERVICE,
    SERVICE_FEE, SETUP, SHIFTS, SHIFT_COST, SHIFT_ORDERS, SHOPS, SLOTS, STATUS, SUPPORT,
    VISIT, expand, read_tape, record,
)
from marketing_sim import adstock, macro, sampling, world

VERSION = "4.0.0"


class Books(prior.Books):
    def __init__(self, data, accounts):
        self.integration = data["integration"]
        self.catalog = np.array(data["catalog"])
        self.delays = adstock.Adstock(np.zeros(3 * CELLS), retention=.58)
        self.shortage = adstock.Adstock(np.zeros(GROUPS), retention=.48)
        self.local_share = np.ones(3)
        self.experience = adstock.Adstock(np.zeros(SHOPS), retention=.42)
        super().__init__(data, accounts)

    def schedule(self, week):
        super().schedule(week)
        # A replenishment run is not a new store. Existing sellers can recover
        # part of the gap and compete with later launches on the same shelf.
        self.plan[0] += np.minimum(self.shortage.values, 235)
        recent = self.sales[1:].sum(0) / self.capacity
        outside = np.rint(180 * np.maximum(0, recent - .42))
        friction = self.catalog[(week - 1) // 3, self.group // 72]
        self.ask = np.maximum(0, self.ask + outside + friction)
        self.ask_report = np.maximum(0, self.ask_report + (outside + friction).astype(int))

    def rival_offer(self, tape):
        # Each rival reallocates its next bids to locations with spare couriers.
        # Neither desk sees today's projects, dispatches or the other desk's bids.
        priorities = self.priority
        delay = self.delays.values.reshape(3, CELLS)
        self.priority = priorities * np.maximum(.4, 1 - 1.45 * delay[1:])
        try:
            return super().rival_offer(tape)
        finally:
            self.priority = priorities

    def clear(self, week, tape, rates, shifts, weak):
        # Slow delivery harms the next shopping occasion for all three platforms.
        demand = self.demand
        delay = self.delays.values.reshape(3, CELLS)
        self.demand = demand * np.exp(-.88 * delay.repeat(6, axis=1))
        hub = self.catalog[max(0, (week - 1) // 3)]
        self.demand[0] *= np.repeat(np.where(hub < 0, 1.55, np.where(hub>0,.48,1)), 72)
        try:
            result = super().clear(week, tape, rates, shifts, weak)
        finally:
            self.demand = demand
        self.delays.decay()
        self.delays.add((self.rider_misses.reshape(-1, 6).sum(1) /
                         (200 + self.requests.reshape(-1, 6).sum(1))))
        self.shortage.decay()
        self.shortage.add((.40 - .36 * self.integration) * self.stockouts[0])
        return result

    def split_stock(self, rates, week):
        # A resident team can resolve its local picking or assortment queue.
        # Temporary cover still handles a call, but the local specialist pool is finite.
        coverage = self.local_share[self.group // 72]
        self.experience.decay()
        self.experience.add((self.staffed == self.need) * coverage**2)
        quality = np.minimum(1., self.experience.values)
        # Merchants give more shelf space to reliable channels after the introductory
        # period. Competing platforms still have to fund and honour any dated locks.
        delay = self.delays.values.reshape(3, CELLS)[:, self.group // 6]
        utility = rates - 270 * delay
        utility[0] += (550 * quality - 145) * (1 - .66 * self.independent)
        utility[0] -= .80 * self.catalog[max(0, (week - 1) // 3), self.group // 72]
        return super().split_stock(utility, week)

    def ledger(self):
        row = super().ledger()
        # Keep dated post-dispatch conditions with the six platform accounts.
        # The next week is calculated from business events, never from this copy.
        row["regional"] = {
            "local_coverage_bps": np.rint(10000 * self.local_share).astype(int).tolist(),
            "miss_pressure_bps": np.rint(10000 * self.delays.values).astype(int).reshape(3, CELLS).tolist(),
            "extra_refill_units": np.rint(np.minimum(235, self.shortage.values)).astype(int).tolist(),
            "service_memory_bps": {str(i + 1): round(10000 * self.experience.values[i])
                                   for i in np.flatnonzero(self.experience.values > .00005)},
        }
        return row


class Rules(prior.Rules):
    def opening(self):
        data = super().opening()
        routes = sampling.stream(self.seed, "merchant-routes-v4")
        # Base fleet rotations are drawn separately from the planned route transfers.
        riders = np.array(data["riders"])
        for phase in range(4):
            area = routes.permutation([.61, .84, 1.06])
            riders[phase, 0] *= np.repeat(area, 12)
        # Demand growth and city-wide integration open additional routes, but
        # contracted couriers can only be added after the first service period.
        growth = np.mean(np.array(data["trend"])[1:, 0])
        integration = float(np.clip((growth - 1.20) * 2.75, 0, 1))
        riders[1:, 0] *= 1 + .44 * integration
        data["network"] = (np.array(data["network"]) + np.array([0, 1, 1, 1]) * 190 * integration).tolist()
        # A contracted seller network changes districts once during the campaign.
        # New listings, traffic and courier coverage shift alongside this route.
        hub = routes.permutation([-1, 0, 1])
        route = np.repeat([hub, np.roll(hub, routes.integers(1, 3))], 2, axis=0)
        data["catalog"] = (route * 110).tolist()
        # Larger stores need more field hours and handle a larger weekly shelf.
        scale = routes.permutation([.56, .82, 1.62])
        blocks = np.repeat(scale, 72)
        population = np.rint(1000 * blocks * data["panels"]).astype(int)
        data["panels"] = prior.allocate(population, PANELS, .5)
        stock = np.array(data["base_stock"])
        delivery = np.repeat(route, 72, axis=1)
        stock[:, 0] *= np.where(delivery < 0, .42, 1.)
        stock[:, 0] += np.where(delivery > 0, 215., 0.) * (1 - integration)
        riders[:, 0] *= np.repeat(1 - .26 * route, 12, axis=1)
        data["base_stock"] = (stock * blocks).tolist()
        riders *= np.repeat(scale, 12)
        size = scale[np.array(data["group"]) // 72]
        data["capacity"] = np.rint(data["capacity"] * size).astype(int).tolist()
        for key in ("visit_hours", "support_hours"):
            data[key] = np.rint(data[key] * (.7 + .3 * size)).astype(int).tolist()
        data["integration"] = integration
        data["riders"] = riders.tolist()
        return data

    def initialize_calendar(self, conditions):
        self.data = data = conditions.get("handover", self.opening)
        self.cycle = macro.BusinessCycle(data["cycle"])
        self.live = Books(data, self.accounts[:3])
        self.control = Books(data, self.accounts[3:])
        tape = read_tape(data["history"])
        for book in (self.live, self.control):
            rates = np.vstack((np.zeros(SHOPS, int), book.rival_offer(tape)))
            book.clear(0, tape, rates, np.zeros(CELLS, int), False)
        record(conditions, "handover_book", self.live.ledger())
        for book in (self.live, self.control):
            book.schedule(1)
        obs = prior.dumps(self.view("operator"), separators=(",", ":")).encode()
        record(conditions, "opening_observation", prior.b64encode(prior.compress(obs, 1)).decode())

    def sign(self, week, tape, rivals):
        b = self.live
        hours = np.zeros(SHOPS, int)
        for offer in self.action.get("recruit", []):
            i = offer["merchant"] - 1
            if not b.signed[i]:
                hours[i] = self.data["visit_hours"][i]
        super().sign(week, tape, rivals)
        hours += (b.staffed > 0) * self.data["support_hours"]
        required = np.bincount(b.group // 72, weights=hours, minlength=3)
        b.local_share = np.minimum(1, self.staffing / np.maximum(1, required))


@lru_cache(maxsize=1)
def definition():
    previous = prior.definition()
    digest = sha256(bytes.fromhex(previous.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(previous, id="merchant_recruit_v4", version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint)
        self.definition_hash = sha256(
            bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()
        ).hexdigest()
