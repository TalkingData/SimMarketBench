"""County desks compete for agency hours, merchant readiness and durable local business."""

from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import county_partners_market as prior
from benchmarks.county_partners_market import (
    CELLS, CLEARING_PERIOD_UNIT, CLEARING_ROUNDS, COACH, COST, DAYS, FEE, FIELDS, GROUP,
    InvalidAction, OFFICE, OPENING, OPERATING_DAYS, ROUNDS, SECTORS, SEGMENT, SHOPS,
    TEAMS, VISITS, counts, expand, pair, totals,
)
from marketing_sim import ranked_checkout, sampling, world

VERSION = "3.0.0"


class Market(prior.Market):
    rival_retention = 0  # Rival contracts pay on signing only.

    def __init__(self, data):
        super().__init__(data)
        self.advance = np.array(data["advance"])
        self.continuity = np.array(data["continuity"])
        self.fragile = np.array(data["fragile"])
        self.rival_listed = np.zeros(8, int)

    def budget(self, data, week):
        # The rival has its own cash and phased authorisations, including unspent funds.
        return min(self.purse, data["authorised"][week] - (data["purse"] - self.purse))

    def quote(self, data, week):
        if week > ROUNDS:
            return np.zeros(CELLS, int)
        offered = np.array(data["street"][week]) + self.pressure.values * self.priority
        return np.minimum(self.budget(data, week), np.rint(100 * offered).astype(int))

    def case_value(self, terms, cell, mature, easy, loyal):
        start, first, stay = terms[cell, 1:4].T / 100.
        # Existing catalogues are easy milestone claims. New relationships
        # require more setup, and payment delays matter to cash-poor agencies.
        urgency = self.advance[cell]
        setup = 1 - self.readiness
        claim = np.minimum(.98, easy + .17 * mature)
        repeat = np.minimum(.96, loyal * (.75 + .35 * self.continuity[cell]) +
                            .12 * self.track_record.values[cell])
        return (start * (1 + .23 * urgency) + first * claim +
                stay * claim * repeat * (1.15 - .40 * urgency) -
                setup * (18 + 17 * urgency) + 9 * mature * urgency)

    def engage(self, data, week, terms, quotes, free, draws):
        fresh = super().engage(data, week, terms, quotes, free, draws)
        merchant = np.flatnonzero(fresh[0] >= 0)
        cells = fresh[0, merchant]
        start, first, stay = terms[cells, 1:4].T / 100.
        # Splitting staff time between paperwork, activation and ongoing care
        # changes actual setup quality, even when all offers have the same face.
        incentive = (first + .55 * stay) / (45 + start + first + stay)
        self.effort[0, merchant] *= .59 + .78 * incentive + .24 * self.continuity[cells]
        self.rival_listed = np.bincount(GROUP[fresh[1] >= 0], minlength=8)
        return fresh

    def visits(self, care):
        return super().visits(care) + totals(self.owner[1], care[1])

    def follow(self, week, capacity, draws):
        age = week - self.since
        ids = np.flatnonzero(((age >= 1) & (age <= 2) & (self.streak >= age)).ravel())
        cell = self.owner.ravel()[ids]
        # A day spent pursuing a deferred commission cannot be sold to a new client.
        opportunity = np.maximum(self.bids, self.contracts) / 100.
        cost = 29 + .28 * np.maximum(0., opportunity[cell] - 90) + 8 * self.load.values[cell]
        residual = self.retain.ravel()[ids] * (.36 + .19 * (age.ravel()[ids] == 2))
        # Follow-up on a rival case preserves the client relationship, with no extra cash.
        relationship = (ids >= SHOPS) * (9 + 16 * self.continuity[cell] * self.quality[ids % SHOPS])
        gain = (residual + relationship
                + 20 * self.effort.ravel()[ids] + 35 * (draws[:2].ravel()[ids] - .5) - cost)
        desk = cell // 2
        queue = ranked_checkout.RankedCheckout(np.column_stack((np.zeros(len(ids)), gain)),
                                               np.argsort(-gain, kind="stable"))
        queue.clear([(int(n), (desk == team) & (gain > 0)) for team, n in enumerate(capacity)], (0,))
        care = np.zeros(2 * SHOPS, int)
        care[ids] = queue.choices
        used = np.bincount(desk[queue.choices > 0], minlength=TEAMS)
        self.followed = care[:SHOPS].astype(bool)
        return care.reshape(2, SHOPS), capacity - used

    def service(self, terms, draws):
        ids = np.flatnonzero(self.pending)
        cell = self.owner[0, ids]
        # The agency assigns its own appointments; a submitted case is not a
        # guaranteed incremental sale or even a guarantee of returning to trade.
        priority = (self.quality[ids] + self.paused[ids] + draws[10, ids] +
                    np.minimum(self.retain[0, ids] / 200, 1))
        queue = ranked_checkout.RankedCheckout(np.column_stack((np.zeros(len(ids)), priority)),
                                               np.argsort(-priority, kind="stable"))
        queue.clear([(int(n) * 14, cell == i) for i, n in enumerate(terms[:, 4])], (0,))
        self.helped = np.zeros(SHOPS, bool)
        self.helped[ids] = queue.choices > 0
        owner = self.owner[0]
        risk = self.fragile**3 * (.77 - .40 * self.readiness) + .028 * self.poaching.values[owner]
        exposed = self.pending & (draws[8] < risk)
        recovered = self.helped & (draws[9] < .11 + .76 * self.continuity[owner] + .19 * self.readiness)
        self.restored = self.paused & recovered
        self.paused |= exposed
        self.paused[recovered] = False
        self.support.decay()
        self.support.add(recovered.astype(float))

    def renewal_effect(self, weights, mature, live, ordinary, week, draws):
        # No orders for a closed shop. Mentoring can reopen its project listing.
        supported = np.minimum(self.support.values, 1.) * mature * ~self.paused
        resumed = ~live[0] & (draws[6] < supported * .92)
        live[0] |= resumed
        weights[0] += self.quality * supported * live[0] * (
            .02 + .32 * self.fragile + .22 * self.continuity[self.owner[0]])
        # An open catalogue already reaches some of the same customers.
        weights[ordinary] -= .36 * (weights - .32 * self.quality)[ordinary]
        assert np.all(weights[~live] == 0)

    def run(self, data, week, terms, draws, demand):
        self.bids = self.quote(data, week)
        volume = np.minimum(1, terms[:, 0] / np.array(data["declared"][week]))
        self.contracts = volume * np.minimum(20000, terms[:, 1] + .65 * terms[:, 2] + .36 * terms[:, 3])
        book = super().run(data, week, terms, draws, demand)
        # Renewal lists mix healthy routine reviews with interrupted businesses.
        owner = self.owner[0]
        due = (owner >= 0) & (week - self.since[0] >= 2) & (week < ROUNDS)
        self.pending |= due & self.paused & (draws[10] < .49)
        book["service"]["pending"] = np.flatnonzero(self.pending).tolist()
        book["followed"] = np.flatnonzero(self.followed).tolist()
        book["authorised_fen"] = data["authorised"][week]
        return book


class Rules(prior.Rules):
    market_type = Market

    def opening(self):
        data = super().opening()
        rng = sampling.stream(self.seed, "county-portfolios")
        funding = rng.uniform(.45, 1.6, ROUNDS)
        allocation = np.rint(np.cumsum(funding) / funding.sum() * data["purse"]).astype(int)
        pressure = rng.uniform(.1, .94, (5, 8))[np.arange(15) // 3]
        availability = np.asarray(data["join_week"])
        data.update(
            authorised=[0, *allocation.tolist(), int(data["purse"]), int(data["purse"])],
            advance=rng.random(CELLS).tolist(),
            continuity=rng.uniform(.12, 1., CELLS).tolist(),
            fragile=np.clip(pressure[availability, GROUP] + rng.uniform(-.2, .2, SHOPS), 0, 1).tolist(),
            street=rng.integers(62, 145, (7, CELLS))[np.arange(15) // 3].tolist(),
        )
        return data

    def view(self, actor):
        result = super().view(actor)
        for row, g in zip(result["board"], SEGMENT):
            row["rival_listed"] = int(self.live.rival_listed[g])
        return result

    def settle(self, week):
        super().settle(week)
        live = self.live
        pending, owner = live.pending, live.owner[0]
        for name, values in (
            ("pending_existing", pending & live.existing[0]),
            ("pending_active", pending & (live.sales[0] > 0)),
            ("pending_orders", pending * live.sales[0]),
            ("pending_paused", pending & live.paused),
            ("followed", live.followed),
        ):
            for cell, n in zip(self.receipt["cells"], totals(owner, values)):
                cell[name] = int(n)


@lru_cache(maxsize=1)
def definition():
    base = prior.definition()
    fp = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, id="county_partners_v3", version=VERSION, rules_hash=fp)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint)
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + str(seed).encode()).hexdigest()
