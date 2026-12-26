"""Rental appliance campaigns with delayed shopping interest and competing explanations."""
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import rental_cleaning_market as terms, rental_cleaning_v16_market as prior
from benchmarks.rental_cleaning_v16_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim.adstock import Adstock
from marketing_sim.sampling import stream
from marketing_sim.world import build_world

VERSION = "2.0.0"


class OperatingRules(prior.OperatingRules):
    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        self.queues["shopping"] = {}
        # Returning traffic is measured in hundreds of visits. These levels
        # affect the existing checkout pool and do not create orders.
        self.considering = Adstock(np.zeros(12), .91)
        self.searching = Adstock(np.zeros(4), .78)
        self.reviews = Adstock(np.zeros(4), .72)
        self.pending = self.considering.values.reshape(4, 3)
        # Some audiences compare several sources before shopping. Their
        # readiness to investigate a claim is persistent, with weekly shifts.
        panel = stream(seed, "rental-research")
        self.depth = panel.uniform(.10, 1.60, (1, 4)) * panel.uniform(.6, 1.4, (4, 4))
        self.depth *= [1., 1.65, 1.35, 1.55]
        self.ready = panel.uniform(.15, .85, (4, 4))

    def begin(self, action):
        if self.day == 1:
            self.depth[:], self.ready[:] = self.condition(
                "shopping/panel", lambda: [self.depth.tolist(), self.ready.tolist()])
        super().begin(action)

    def view(self, actor):
        opening = super().view(actor)
        for i, scene in enumerate(terms.SCENES):
            opening["market"][scene]["shopping_search_index"] += round(40 * self.searching.values[i])
            opening["market"][scene]["conversation_index"] += round(45 * self.pending[i].sum())
        return opening

    def _evidence_fit(self, day, scene, evidence):
        old = self.pending[scene, evidence]
        return super()._evidence_fit(day, scene, evidence) * .92 / (1 + .65*old)

    def _follow(self, day, report):
        asset = self.assets[report["id"]]
        i, e = asset["scene"], asset["evidence"]
        search = report["channel"] == "search"
        if search and not report["won"]:
            return
        # Only published material creates an audience. A shopper who comes
        # back through search or a second source leaves this pool.
        pressure = self.actual.copies[i] * terms.UNIT_PRICE / self.price[day, i]
        visits = report["search_visits"]
        share = report["views"] / (report["views"] + (4500 if search else 9600))
        share *= min(1., visits/120) / (1 + .55*pressure)
        if search:
            qualified = self.searching.values[i] * share
            self.searching.values[i] -= qualified
            self.content.paths["actual"].recall.add(qualified * 16., group=i)
        else:
            w = (day-1)//7
            intent = min(report["views"], max(0, visits - 55*self.demand[day, i]) * self.depth[w, i])
            shopping = self.ready[w, i]*intent
            comparing = intent - shopping
            report["search_visits"] = round(shopping + 55*self.demand[day, i])
            report["comments"] += round(comparing)
            self.queues["shopping"].setdefault(day+1, []).append((i, e, shopping/100, comparing/100))
            returning = self.pending[i] * share
            returning[e] = 0.
            self.pending[i] -= returning
            qualified = float(returning.sum())
            self.reviews.add(qualified * 16., group=i)
            self.actual.mismatch[i] /= 1 + qualified
        self.content.paths["actual"].mismatch.add(qualified * terms.MISMATCH[i, e], group=i)

    def trade(self, venue, day):
        super().trade(venue, day)
        if venue == "campaign":
            for report in self.queues["reports"].get(day+1, ()):
                self._follow(day, report)
        elif venue == "actual.decay":
            self.considering.decay()
            self.searching.decay()
            self.content.paths["actual"].recall.add(self.reviews.values)
            self.reviews.decay()

    def resolve(self, queue, item, day):
        if queue == "shopping":
            i, e, searching, comparing = item
            self.searching.add(searching, group=i)
            self.considering.add(comparing, group=3*i+e)
            return
        before = self.actual.rival_spend
        super().resolve(queue, item, day)
        if queue == "actual.copy" and self.actual.rival_spend > before:
            # Only financed rival campaigns can draw off shoppers. The opening
            # monitor still measures claims, not the number who switched.
            i, _, reach = item
            diversion = min(.52, .37*reach*terms.UNIT_PRICE/self.price[day, i])
            self.searching.values[i] *= 1 - diversion
            self.pending[i] *= 1 - diversion


@lru_cache(maxsize=None)
def definition(scenario):
    base = prior.definition(scenario)
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest, queues=(*base.queues, "shopping"),
                   phases=(*base.phases, ("shopping", ROUNDS+CLEARING_ROUNDS)))


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported rental cleaning market version")
        self.world = build_world(definition(scenario), seed=seed, checkpoint=checkpoint,
                                 calendar_factory=partial(OperatingRules, scenario=scenario))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()
