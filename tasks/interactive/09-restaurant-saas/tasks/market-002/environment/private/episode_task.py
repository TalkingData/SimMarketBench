"""Dated buying decisions, field verification and competition for deployment teams."""
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

from benchmarks import restaurant_saas_v25_market as prior
from benchmarks.restaurant_saas_v25_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim.calendar_execution import after_validation
from marketing_sim.sampling import stream
from marketing_sim.world import build_world

VERSION = "3.0.0"


class OperatingRules(prior.OperatingRules):
    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        # Headquarters with delegated stores have different migration and approval scopes.
        self.migration_test = (self.segments > 0) & (
            self.integration + .19*(self.segments == 2) + .24*(.5-self.sensitivity[:, 2]) > .59)
        self.roles_required[:, 2] |= self.migration_test
        self.roles_required[:, 0] |= (self.segments == 2) & (self.sensitivity[:, 0] < .54)
        self.roles_required[:, 1] |= (self.segments > 0) & (self.sensitivity[:, 1] < .48)
        # Advertised materials travel further where local systems are compatible
        # and the internal sponsor is willing to distribute a supplier's documents.
        business = self.segments > 0
        self.links[business] *= 1.05 + .48*self.sponsor[business, None, None]
        self.base_fit[business] *= .72 + 1.08*self.compatibility[business]
        self.pilot_floor += .12*(self.incumbent-.5)
        self.rollouts = stream(seed, "restaurant-saas", "existing-rollouts").integers(0, 4, len(self.launch_capacity))

    def begin(self, action):
        super().begin(action)
        if self.week == 1:
            self.original_deadline = self.deadline.copy()
            self.rollouts[:] = self.condition("opening/other_projects", self.rollouts.tolist)

    def observe(self):
        view = super().observe()
        for name, card in view["leads"].items():
            i = int(name[1:])
            a = self.actual.account(i)
            card["selection_week"] = a.get("selection_week")
            card["migration_request"] = a.get("migration_request")
        return view

    def offer(self, i, interests, support):
        score = super().offer(i, interests, support)
        if self.segments[i] == 0:
            return score
        # Multi-store buyers assess consistency across the three functions,
        # and the extent of integration proven by technical work.
        evidence = min(interests)
        return score + .23*min(1., evidence/.35) + .23*self.integration[i]*min(1., support)

    @after_validation
    def resolve(self, queue, item, week):
        super().resolve(queue, item, week)
        if queue == "actual.callbacks" and item[1] == "workshop":
            i = item[0]
            if i in self.actual.closed:
                return
            a = self.actual.account(i)
            # An evaluation meeting may include a planned date and a request
            # from procurement. Neither is a guarantee of internal approval.
            active = self.project[i] and self.week >= self.entry[i]-1
            disclosed = self.draws[week, i, 4]
            if active and disclosed > .10:
                a["selection_week"] = int(self.deadline[i])
            if 2 in a["reported_roles"] or self.sponsor[i] > .23:
                field_test = self.integration[i] + .17*(self.segments[i] == 2) + .35*(self.draws[week, i, 3]-.5) > .60
                a["migration_request"] = "store_trial" if field_test else "documents"
        elif queue == "actual.quotes" and item in self.actual.concessions:
            # An expiring retention offer can bring the decision forward.
            # An already running field test can buy time for its readout.
            i, a = item, self.actual.account(item)
            deadline = int(self.deadline[i])
            close = self.condition(f"renewal_close/{i}", lambda: min(
                deadline, max(week + (1 if self.cannot_wait[i] else 2), a["waiting"])))
            if close < deadline:
                self.actual.counts["earlier_decisions"] += 1
                self.deadline[i] = close
                if a["replied_quote"]:
                    a["selection_week"] = close

    @after_validation
    def trade(self, venue, week):
        if venue not in ("actual.decide", "organic.decide"):
            super().trade(venue, week)
            return
        name = venue.split(".")[0]
        book = self.contracts[name].launch
        units = min(book.available(week), int(self.rollouts[week]))
        if units:
            # Existing customers claim unprotected units as the launch week opens.
            if not book.hold("existing", book.select(week, units), None):
                raise RuntimeError("existing roll-out could not occupy the free slots")
            self.paths[name].counts["outside_units"] += units
        deadlines = self.deadline
        if name == "organic":
            # Retention bids triggered by the operator never change organic deadlines.
            self.deadline = self.original_deadline
        try:
            super().trade(venue, week)
        finally:
            self.deadline = deadlines
            if units:
                book.release("existing")


@lru_cache(maxsize=None)
def definition(scenario):
    base = prior.definition(scenario)
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported restaurant software market version")
        self.world = build_world(definition(scenario), seed=seed, checkpoint=checkpoint,
                                 calendar_factory=partial(OperatingRules, scenario=scenario))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()
