"""Project teams choose a workspace while files compete for contributor time."""

from dataclasses import asdict, replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import team_invites_v3_market as prior
from benchmarks.team_invites_v3_market import (
    CLEARING_PERIOD_UNIT, CLEARING_ROUNDS, CONTRACT, GUEST, InvalidAction,
    OPENING, OPERATING_DAYS, ROUNDS, SLOTS, TEAMS,
)
from marketing_sim import adstock, pooled_reservations, retail_orders, sampling, world

VERSION = "4.0.0"
END = ROUNDS + CLEARING_ROUNDS
AGENCIES = 12


class Rules(prior.Rules):
    def initialize_calendar(self, opening):
        self.load(opening.get("handover", self.opening))

        def staffing():
            rng = sampling.stream(self.seed, "project-resourcing")
            # Client organisations have different switching costs. Consultants
            # from one agency share a diary even across unrelated clients.
            cost = rng.lognormal(1.58, .33, TEAMS) * rng.uniform(.75, 1.35)
            experience = rng.integers(0, 8, (TEAMS, SLOTS))
            for i, p in enumerate(self.projects):
                experience[i, p["editor"]] += 2
                if p["reviewer"] is not None:
                    experience[i, p["reviewer"]] += 2
            agency = rng.integers(1, AGENCIES + 1, (TEAMS, SLOTS)) * GUEST
            capacities = rng.poisson(rng.uniform(.6, 3.0, AGENCIES), (END, AGENCIES))
            schedule = rng.random((END, TEAMS, SLOTS)) < rng.uniform(.20, .70, (TEAMS, SLOTS))
            for w in range(1, END):
                keep = rng.random((TEAMS, SLOTS)) < .36
                schedule[w][keep] = schedule[w - 1][keep]
            return [v.tolist() for v in (cost, experience, agency, capacities, schedule.astype(int))]

        self.cost, self.experience, self.agency, capacity, calendar = (
            np.asarray(value) for value in opening.get("staffing", staffing)
        )
        self.capacity = capacity.tolist()
        self.calendar = np.zeros((END + 2, TEAMS, SLOTS), int)
        self.calendar[:END] = calendar
        self.calendar[:END, :, GUEST] = capacity[:, self.agency[:, GUEST] - 1]
        self.rosters = []
        self.writer = np.zeros(TEAMS, int)
        self.renewed = np.zeros(TEAMS, bool)
        self.coached = adstock.Adstock(np.zeros(TEAMS), .65)
        self.incumbent = adstock.Adstock(np.zeros(TEAMS), .65)

    def member_rows(self):
        contacts = (self.edges & self.active[:, None, :]).sum(2) * self.active
        return np.stack((np.broadcast_to(np.arange(SLOTS), self.active.shape), self.joined, self.active,
                         contacts, self.experience, self.calendar[self.week - 1], self.calendar[self.week],
                         self.agency), axis=2)

    def project_view(self, i):
        return dict(super().project_view(i), members=self.member_rows()[i, :self.size[i]].tolist())

    def view(self, actor):
        view = super().view(actor)
        people = self.member_rows()
        for i, project in enumerate(view["projects"]):
            project["members"] = people[i, :self.size[i]].tolist()
        return view

    def trade(self, venue, week):
        self.run_week(week)

    def registration(self, mail, joint, bonus, neighbors, demand, draws):
        trust = np.clip(self.data["claim_confidence"] ** 2 + .07 * neighbors, .015, 1.)
        reward = np.expm1(bonus) * np.where(joint[:, None], trust, 1.)
        cost = self.cost[:, None] * (1 + .4 * self.peer)
        willingness = reward**3 / (reward**3 + cost**3)
        organic = (.035 + .11 * neighbors) * demand
        directed = mail * (.09 + .88 * willingness) / (1 + .7 * self.exposures)
        sign = (draws < np.minimum(.96, organic + directed)) & ~self.joined & self.present
        return sign, trust

    def coaching(self, week, workshop):
        self.coached.decay()
        available = self.calendar[week - 1].astype(bool) & self.joined & ~GUEST
        benefit = 1.45 * workshop / (1 + self.coached.values)
        self.coached.add((workshop & available.any(1)).astype(int))
        return benefit[:, None] * available

    def send(self, i, week, sender, receiver, kind):
        if kind == "评审":
            sender = int(self.writer[i])
        super().send(i, week, sender, receiver, kind)

    def advance_files(self, week, draws):
        book = pooled_reservations.PooledReservationBook(dict(enumerate(self.capacity[week - 1], 1)))
        # Earlier project deadlines have priority. Break ties independently of project IDs.
        priority = np.lexsort((draws[:, 0], self.deadline))
        for ix in priority:
            i = int(ix)
            p = self.projects[i]
            if self.stage[i] in ("待接手", "待重新接手") and draws[i, 0] < .12:
                self.send(i, week, 0, p["editor"], "交接")
            waiting = []
            for sender, member, kind, v in self.inbox[i]:
                if v != self.version[i] or self.completed[i] or (kind == "评审" and self.stage[i] != "待评审"):
                    self.log(i, week, member, "归档旧件", v, sender)
                    continue
                if not self.active[i, member]:
                    waiting.append((sender, member, kind, v))
                    continue
                if kind == "交接" and not self.calendar[week - 1, i, member]:
                    self.log(i, week, member, "排期冲突", v, sender)
                    waiting.append((sender, member, kind, v))
                    continue
                if kind == "交接":
                    familiarity = self.experience[i, member]
                    contacts = (self.edges[i, member] & self.active[i]).sum()
                    if draws[i, member] > .25 + .056 * familiarity + .12 * contacts:
                        self.log(i, week, member, "请求改派", v, sender)
                        continue
                if kind == "评审":
                    slot = book.select(int(self.agency[i, member]), 1)
                    if slot is None:
                        self.log(i, week, member, "评审排队", v, sender)
                        waiting.append((sender, member, kind, v))
                        continue
                    book.reserve_interval(slot)
                self.log(i, week, member, kind + "签收", v, sender)
                if kind == "退件":
                    self.stage[i] = "待重新接手"
                elif kind == "交接":
                    self.version[i] += 1
                    self.writer[i] = member
                    self.edited[i] = True
                    self.log(i, week, member, "提交修订", self.version[i], sender)
                    if p["reviewer"] is None:
                        self.completed[i] = True
                        self.stage[i] = "已交付"
                        self.log(i, week, member, "内部交付", self.version[i], sender)
                    else:
                        self.stage[i] = "待评审"
                        for reviewer in np.flatnonzero(self.permissions[i]):
                            self.send(i, week, member, int(reviewer), "评审")
                else:
                    experience = self.experience[i, sender] + self.experience[i, member]
                    if draws[i, member] < .67 - .033 * experience:
                        self.stage[i] = "退回在途"
                        self.edited[i] = False
                        self.log(i, week, member, "退回待修", v, sender)
                        self.send(i, week, member, 0, "退件")
                    else:
                        self.completed[i] = True
                        self.stage[i] = "已交付"
                        self.log(i, week, member, "评审通过", v, sender)
            self.inbox[i] = waiting

    def seat_order(self, paired, both):
        # A deployed file gives the buyer evidence of distinct contributing staff
        # across the rollout, even if some of them are not online at signature.
        self.rosters.append(paired & ~GUEST)
        recent = np.logical_or.reduce(self.rosters[-4:]).sum(1)
        return np.where(self.completed, recent, both)

    def purchase(self, week, both, near, draws):
        self.incumbent.decay()
        self.incumbent.add((self.peer & self.present).sum(1) / self.size)
        undecided = ~(self.purchased | self.renewed)
        ready = undecided & (self.repeat >= 2) & (both >= 2)
        evidence = .75 + .12 * self.edited + 2.2 * self.completed
        purchasing = self.data["pay"] * (.77 if self.cycle.state_at(0) == "weak" else 1.)
        ours = ready * evidence * (.45 + .78 * near) * purchasing
        renewal = (self.deadline <= week) * undecided * (.01 + .073 * self.incumbent.values)
        mine, other = retail_orders.matched_unit_choices(
            ours, renewal[:, None], outside_weight=1., draws=draws[:, 0])
        self.renewed[other] = True
        for i in other:
            self.log(i, week, 0, "沿用原工具", self.version[i], 0)
        approved = np.zeros(TEAMS, bool)
        approved[mine] = True
        return approved


@lru_cache(maxsize=1)
def definition():
    base = prior.definition()
    fp = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes())
    for module in (adstock, pooled_reservations):
        fp.update(Path(module.__file__).read_bytes())
    return replace(base, version=VERSION, rules_hash=fp.hexdigest())


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint)
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + str(seed).encode()).hexdigest()

    def judge_records(self):
        return asdict(self.world.checkpoint())
