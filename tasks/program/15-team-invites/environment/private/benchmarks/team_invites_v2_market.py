"""Weekly team invitations, work on shared projects and seat billing."""

import base64
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np
from marketing_sim import (
    calendar_market,
    macro,
    operating_account,
    retail_orders,
    sampling,
    world,
)

from benchmarks import team_project_history

VERSION = "2.0.0"
ROUNDS, CLEARING_ROUNDS, OPERATING_DAYS = 8, 4, 56
CLEARING_PERIOD_UNIT = "week"
TEAMS, SLOTS = 480, 9
OPENING, CONTRACT = 18_000_000, 3_300_000
ROLE = np.arange(SLOTS)
GUEST = ROLE >= 6
MAX = 2**53 - 1


class InvalidAction(ValueError):
    pass


class Rules:
    calendar_conditions = None

    def __init__(self, seed):
        self.seed, self.week = seed, 1
        self.account = operating_account.OperatingAccount(OPENING - CONTRACT)
        self.accounts = [self.account]
        self.queues = {}
        self.action = {}
        self.receipt = {}
        self.last_share = 0.0
        self.registered = self.seats = self.rewards = self.service = self.income = 0

    def opening(self):
        r = sampling.stream(self.seed, "teams")
        # Within-team ties are partly role dependent, and differ across workspaces.
        external = r.beta(1.4, 1.6, TEAMS)
        tie = r.random((TEAMS, SLOTS, SLOTS)) < np.where(
            GUEST[None, None, :],
            0.10 + 0.60 * external[:, None, None],
            0.28 + 0.22 * (1 - external[:, None, None]),
        )
        adj = np.triu(tie, 1)
        adj |= adj.transpose(0, 2, 1).copy()
        size = r.integers(5, 10, TEAMS)
        present = ROLE < size[:, None]
        adj &= present[:, :, None] & present[:, None, :]
        deadlines = r.integers(3, 10, TEAMS).tolist()
        return dict(
            projects=team_project_history.generate(self.seed, size.tolist(), deadlines),
            edges=base64.b64encode(np.packbits(adj).tobytes()).decode(),
            size=size.tolist(),
            deadline=deadlines,
            demand=r.uniform(0.55, 1.55, TEAMS).tolist(),
            policy=r.uniform(0.45, 1.55, TEAMS).tolist(),
            external=external.tolist(),
            pay=float(r.uniform(0.52, 1.52)),
            week_flags=(r.random(12) < 0.37).tolist(),
            cycle="weak" if r.random() < 0.35 else "normal",
            claim_confidence=float(r.beta(0.55, 0.70)),
        )

    def load(self, data):
        self.data = data
        self.projects = data["projects"]
        self.logs = [[] for _ in self.projects]
        self.completed = np.zeros(TEAMS, bool)
        self.edited = np.zeros(TEAMS, bool)
        self.permissions = np.zeros((TEAMS, SLOTS), bool)
        self.project_cash = np.zeros((TEAMS, 3), int)
        self.project_seats = np.zeros(TEAMS, int)
        self.edges = (
            np.unpackbits(
                np.frombuffer(base64.b64decode(data["edges"]), dtype=np.uint8)
            )[: TEAMS * SLOTS * SLOTS]
            .reshape(TEAMS, SLOTS, SLOTS)
            .astype(bool)
        )
        self.size = np.array(data["size"])
        self.present = ROLE < self.size[:, None]
        self.joined = np.zeros_like(self.present)
        self.joined[:, 0] = True
        self.active = self.joined.copy()
        self.exposures = np.zeros_like(self.present, dtype=int)
        self.peer = np.zeros_like(self.present)
        self.pair = np.zeros(TEAMS, int)
        self.repeat = np.zeros(TEAMS, int)
        self.purchased = np.zeros(TEAMS, bool)
        self.new = np.zeros(TEAMS, int)
        self.deadline = np.array(data["deadline"])
        self.external = np.array(data["external"])
        self.demand = np.array(data["demand"])
        self.policy = np.array(data["policy"])
        self.cycle = macro.BusinessCycle(((0.0, data["cycle"]),))

    def ensure_open(self):
        if not hasattr(self, "data"):
            self.load(self.opening())

    def offer(self):
        return self.data["week_flags"][self.week - 1] or self.last_share > 0.32

    def view(self, actor):
        if actor != "operator" or self.week > ROUNDS:
            raise ValueError("closed")
        self.ensure_open()
        teams = np.column_stack(
            [
                np.arange(1, TEAMS + 1),
                self.size,
                self.deadline,
                self.joined.sum(1),
                self.active[:, ~GUEST].sum(1),
                self.active[:, GUEST].sum(1),
                self.new,
                self.pair,
                self.repeat,
                self.purchased,
                np.maximum(0, self.size - 6),
            ]
        )
        return dict(
            round=self.week,
            rounds=ROUNDS,
            cash_fen=self.account.available,
            competitor_offer=bool(self.offer()),
            teams=teams.astype(int).tolist(),
            receipt=self.receipt.copy(),
            projects=[
                dict(
                    **p,
                    edited=bool(self.edited[i]),
                    complete=bool(self.completed[i]),
                    review_access=np.flatnonzero(self.permissions[i]).tolist(),
                    events=list(self.logs[i]),
                    seats=int(self.project_seats[i]),
                    ledger=self.project_cash[i].tolist(),
                )
                for i, p in enumerate(self.projects)
            ],
        )

    def validate(self, a):
        if (
            type(a) != dict
            or a.keys() - {"batches", "work"}
            or type(a.get("batches", [])) != list
        ):
            raise InvalidAction("batches")
        self.ensure_open()
        seen = set()
        commitment = 0
        for b in a.get("batches", []):
            if type(b) != dict or b.keys() - {
                "teams",
                "audience",
                "reward_yuan",
                "trigger",
                "workshop",
            }:
                raise InvalidAction("batch fields")
            ids = b.get("teams")
            if (
                type(ids) != list
                or any(type(i) != int or not 1 <= i <= TEAMS or i in seen for i in ids)
                or len(set(ids)) != len(ids)
            ):
                raise InvalidAction("team IDs")
            seen.update(ids)
            if b.get("audience", "staff") not in ("staff", "guest", "all") or b.get(
                "trigger", "join"
            ) not in ("join", "joint"):
                raise InvalidAction("terms")
            reward = b.get("reward_yuan", 0)
            if (
                type(reward) != int
                or not 0 <= reward <= MAX
                or type(b.get("workshop", False)) != bool
            ):
                raise InvalidAction("reward or workshop")
            ix = np.asarray(ids, dtype=int) - 1
            audience = self.targets(b)
            count = int((self.present[ix] & ~self.joined[ix] & audience).sum())
            commitment += count * (35 + 100 * reward) + len(ids) * 1200 * b.get(
                "workshop", False
            )
        work = a.get("work", [])
        if type(work) != list:
            raise InvalidAction("work")
        assigned = set()
        for row in work:
            if type(row) != list or len(row) != 3:
                raise InvalidAction("work row")
            team, kind, person = row
            if (
                type(team) != int
                or not 1 <= team <= TEAMS
                or kind not in ("handoff", "review")
            ):
                raise InvalidAction("work action")
            if (
                type(person) != int
                or not 1 <= person < self.size[team - 1]
                or ((person >= 6) != (kind == "review"))
                or (team, kind) in assigned
            ):
                raise InvalidAction("work recipient or duplicate")
            assigned.add((team, kind))
        commitment += 500 * len(work)
        if commitment > self.account.available:
            raise InvalidAction("campaign cover")

    def targets(self, b):
        role = b.get("audience", "staff")
        return (ROLE > 0) & ((role == "all") | ((role == "guest") == GUEST))

    def begin(self, a):
        # Validate before the live step; the journal has already validated replay inputs.
        self.action = a

    def trade(self, venue, week):
        cond = self.calendar_conditions
        if week == 1:
            self.load(
                cond.get(
                    "handover",
                    lambda: self.data if hasattr(self, "data") else self.opening(),
                )
            )

        def tape():
            r = sampling.stream(self.seed, "team-week", week)
            return base64.b64encode(
                r.integers(65536, size=(4, TEAMS, SLOTS), dtype=np.uint16)
                .astype("<u2")
                .tobytes()
            ).decode()

        u = (
            np.frombuffer(
                base64.b64decode(cond.get("choices", tape)), dtype="<u2"
            ).reshape(4, TEAMS, SLOTS)
            / 65536.0
        )
        mail = np.zeros_like(self.present)
        reward = np.zeros(TEAMS, int)
        joint = np.zeros(TEAMS, bool)
        workshop = np.zeros(TEAMS, bool)
        for b in (self.action if week <= ROUNDS else {}).get("batches", []):
            ix = np.asarray(b["teams"], dtype=int) - 1
            mail[ix] = self.present[ix] & ~self.joined[ix] & self.targets(b)
            if len(ix) and mail[ix].any():
                reward[ix] = b.get("reward_yuan", 0)
            joint[ix] = b.get("trigger") == "joint"
            workshop[ix] = b.get("workshop", False)
        work_fees = np.zeros(TEAMS, int)
        assigned = np.zeros((TEAMS, SLOTS), bool)
        for team, kind, member in self.action.get("work", []) if week <= ROUNDS else []:
            i = team - 1
            work_fees[i] += 500
            assigned[i, member] = True
            if kind == "review":
                self.permissions[i, member] = True
            self.logs[i].append([week, member, kind])
        neighbors = (self.edges & self.active[:, None, :]).sum(2)
        near = np.exp(-abs(self.deadline - week) / 2)
        bonus = np.log1p(reward)[:, None]
        demand = self.demand[:, None]
        current_offer = self.offer()
        opportunity = (0.04 + 0.13 * neighbors) * demand
        directed = (
            mail
            * (0.27 + 0.22 * bonus * np.where(joint[:, None], 0.43, 1))
            / (1 + 0.6 * self.exposures)
        )
        # A contingent offer needs a second person to work and confirm the claim.
        # Known working partners can coordinate even when the campaign terms are unfamiliar.
        confidence = np.clip(
            self.data["claim_confidence"] ** 2 + 0.07 * neighbors, 0.015, 1.0
        )
        contingent = joint[:, None] & (reward[:, None] > 0)
        directed *= np.where(contingent, confidence, 1.0)
        sign = (
            (u[0] < np.clip(opportunity + directed, 0, 0.94))
            & ~self.joined
            & self.present
        )
        self.exposures += mail
        self.joined |= sign
        work = (
            0.35 + 0.54 * neighbors + 0.82 * near[:, None] + workshop[:, None] * 1.45
        ) * demand
        work *= np.where(
            GUEST,
            0.24 + 1.7 * self.external[:, None],
            1.28 - 0.5 * self.external[:, None],
        )
        work += assigned * 2.2
        work += sign * (joint[:, None] * bonus * 0.38 * confidence)
        rivals = (0.43 + 0.78 * current_offer + 0.60 * self.peer) * self.policy[:, None]
        mine, other = retail_orders.matched_unit_choices(
            work.ravel(), rivals.reshape(-1, 1), outside_weight=1.0, draws=u[1].ravel()
        )
        self.active[:] = False
        self.active.flat[mine] = True
        self.active &= self.joined
        self.peer[:] = False
        self.peer.flat[other] = True
        paired = self.active & (self.edges & self.active[:, None, :]).any(2)
        pairs = paired.sum(1)
        both = (paired & ~GUEST).sum(1)
        sustainable = (pairs >= 2) & (both >= 1)
        self.repeat = np.where(sustainable, self.repeat + 1, 0)
        self.pair = pairs
        for i, p in enumerate(self.projects):
            if self.completed[i]:
                continue
            editor, reviewer = p["editor"], p["reviewer"]
            if not self.edited[i] and self.active[i, editor]:
                self.edited[i] = True
                self.logs[i].append([week, editor, "修订完成"])
            if self.edited[i] and (
                reviewer is None
                or (self.permissions[i, reviewer] and self.active[i, reviewer])
            ):
                self.completed[i] = True
                self.logs[i].append(
                    [
                        week,
                        editor if reviewer is None else reviewer,
                        "交付完成" if reviewer is None else "评审通过",
                    ]
                )
        approved = (
            (self.repeat >= 2)
            & ~self.purchased
            & (both >= 2)
            & (
                u[2, :, 0]
                < (0.23 + 0.23 * near)
                * (0.86 + 0.44 * self.completed)
                * self.data["pay"]
                * (0.77 if self.cycle.state_at(0) == "weak" else 1.0)
            )
        )
        seats = int(both[approved].sum())
        self.purchased |= approved
        wins = mail & sign & (~joint[:, None] | paired)
        payouts = int((wins.sum(1) * reward).sum()) * 100
        per_team_fee = mail.sum(1) * 35 + workshop * 1200 + work_fees
        fees = int(per_team_fee.sum())
        self.project_cash[:, 0] += approved * both * 5900
        self.project_cash[:, 1] += per_team_fee
        self.project_cash[:, 2] += wins.sum(1) * reward * 100
        self.project_seats += approved * both
        income = seats * 5900
        self.account.charge_due(payouts, "reward")
        self.account.charge_due(fees, "delivery")
        self.account.reserve(str(week), 0, settlement_lag=0)
        self.account.invoice(str(week), amount=income, expense=0, category="seats")
        self.registered += int(sign.sum())
        self.seats += seats
        self.rewards += payouts
        self.service += fees
        self.income += income
        self.new = sign.sum(1)
        self.last_share = float(mail.sum() / self.present.sum())
        self.receipt = dict(
            completed_projects=int(self.completed.sum()),
            messages=int(mail.sum()),
            joins=int(sign.sum()),
            joint_people=int(pairs.sum()),
            repeat_teams=int((self.repeat >= 2).sum()),
            contracts=int(approved.sum()),
            seats=seats,
            rewards_fen=payouts,
            service_fen=fees,
            income_fen=income,
        )

    def close_window(self):
        pass

    def end_day(self, week):
        self.week += 1
        if week == 12:
            gain = self.account.cash - OPENING
            assert gain == self.income - self.rewards - self.service - CONTRACT
            self.finished = dict(
                operating_rounds=8,
                clearing_rounds=4,
                operating_gain_fen=gain,
                registrations=self.registered,
                paid_teams=int(self.purchased.sum()),
                seats=self.seats,
                income_fen=self.income,
                rewards_fen=self.rewards,
                service_fen=self.service,
                contract_fen=CONTRACT,
                completed_projects=int(self.completed.sum()),
            )


@lru_cache(maxsize=1)
def definition():
    fp = sha256(Path(__file__).read_bytes())
    for component in (
        team_project_history,
        world,
        calendar_market,
        operating_account,
        retail_orders,
        sampling,
        macro,
    ):
        fp.update(Path(component.__file__).read_bytes())
    return calendar_market.CalendarDefinition(
        "team-invites",
        VERSION,
        (1,) * 8,
        4,
        ("workspace",),
        (),
        fp.hexdigest(),
        phases=(("workspace", 12),),
    )


class Session:
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(
            definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint
        )
        self.definition_hash = sha256(
            bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()
        ).hexdigest()

    def observe(self):
        return self.world.view("operator")

    def step(self, action):
        with self.world.market._lock:
            if self.world.market.period >= ROUNDS:
                raise InvalidAction("operations closed")
            self.world.market.rules.validate(action)
            self.world.step(self.world.next_slot, inputs=action)

    def finish(self):
        with self.world.market._lock:
            if self.world.market.period < ROUNDS:
                raise RuntimeError("unfinished operations")
            self.world.run()
            return dict(self.world.market.rules.finished)
