"""Versioned project correspondence on the shared calendar and routed-message queue."""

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
    routed_messages,
    sampling,
    world,
)
from benchmarks import team_invites_v2_market as previous, team_project_history

VERSION = "3.0.0"
ROUNDS, CLEARING_ROUNDS, OPERATING_DAYS = 8, 4, 56
CLEARING_PERIOD_UNIT = "week"
TEAMS, SLOTS, GUEST = previous.TEAMS, previous.SLOTS, previous.GUEST
OPENING, CONTRACT = previous.OPENING, previous.CONTRACT
InvalidAction = previous.InvalidAction


class Rules(previous.Rules):
    def __init__(self, seed):
        super().__init__(seed)
        self.post = routed_messages.RoutedMessages()
        self.queues = {"delivery": self.post.pending}
        self.audit = []

    def load(self, data):
        super().load(data)
        self.version = np.array(
            [1 + sum(row[2] == "更新" for row in p["history"]) for p in self.projects]
        )
        self.stage = ["待接手"] * TEAMS
        self.inbox = [[] for _ in self.projects]

    def project_view(self, i):
        return dict(
            **self.projects[i],
            version=int(self.version[i]),
            stage=self.stage[i],
            edited=bool(self.edited[i]),
            complete=bool(self.completed[i]),
            review_access=np.flatnonzero(self.permissions[i]).tolist(),
            events=list(self.logs[i]),
            seats=int(self.project_seats[i]),
            ledger=self.project_cash[i].tolist(),
        )

    def view(self, actor):
        view = super().view(actor)
        for i, p in enumerate(view["projects"]):
            p.update(version=int(self.version[i]), stage=self.stage[i])
        return view

    def log(self, i, week, member, kind, version, source):
        self.logs[i].append([week, int(member), kind, int(version), int(source)])

    def send(self, i, week, sender, receiver, kind):
        version = int(self.version[i])
        token = (kind, version)
        if week >= 12:
            self.log(i, week, receiver, "活动截止", version, sender)
            return
        if self.post.send(
            i,
            sender,
            receiver,
            token,
            {sender},
            0,
            period=week,
            due=week + 1,
            deadline=12,
        ):
            self.log(i, week, receiver, kind + "发出", version, sender)

    def resolve(self, queue, item, week):
        i, sender, receiver, _, (kind, version), _ = item
        self.log(i, week, receiver, kind + "送达", version, sender)
        self.inbox[i].append((sender, receiver, kind, version))

    def advance_files(self, week, draws):
        for i, p in enumerate(self.projects):
            editor, reviewer = p["editor"], p["reviewer"]
            # A project lead sometimes forwards work organically, including after a return.
            if self.stage[i] in ("待接手", "待重新接手") and draws[i, 0] < 0.12:
                self.send(i, week, 0, editor, "交接")
            remaining = []
            for sender, member, kind, v in self.inbox[i]:
                if v != self.version[i] or self.completed[i]:
                    self.log(i, week, member, "归档旧件", v, sender)
                    continue
                if not self.active[i, member]:
                    remaining.append((sender, member, kind, v))
                    continue
                self.log(i, week, member, kind + "签收", v, sender)
                if kind == "退件" and member == 0:
                    self.stage[i] = "待重新接手"
                elif (
                    kind == "交接"
                    and member == editor
                    and self.stage[i] in ("待接手", "待重新接手")
                ):
                    self.version[i] += 1
                    self.edited[i] = True
                    self.log(i, week, member, "提交修订", self.version[i], sender)
                    if reviewer is None:
                        self.completed[i] = True
                        self.stage[i] = "已交付"
                        self.log(i, week, member, "内部交付", self.version[i], sender)
                    else:
                        self.stage[i] = "待评审"
                        for recipient in np.flatnonzero(self.permissions[i]):
                            self.send(i, week, editor, int(recipient), "评审")
                elif (
                    kind == "评审" and member == reviewer and self.stage[i] == "待评审"
                ):
                    if draws[i, member] < 0.33:
                        self.stage[i] = "退回在途"
                        self.edited[i] = False
                        self.log(i, week, member, "退回待修", v, sender)
                        self.send(i, week, member, 0, "退件")
                    else:
                        self.completed[i] = True
                        self.stage[i] = "已交付"
                        self.log(i, week, member, "评审通过", v, sender)
            self.inbox[i] = remaining

    def trade(self, venue, week):
        cond = self.calendar_conditions
        if week == 1:
            self.load(
                cond.get(
                    "handover",
                    lambda: self.data if hasattr(self, "data") else self.opening(),
                )
            )

        self.run_week(week)

    def run_week(self, week):
        cond = self.calendar_conditions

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
        for team, kind, member in self.action.get("work", []) if week <= ROUNDS else []:
            i = team - 1
            work_fees[i] += 500
            if self.completed[i]:
                self.log(i, week, member, "已结项", self.version[i], 0)
            elif kind == "review":
                self.permissions[i, member] = True
                self.log(i, week, member, "授权评审", self.version[i], 0)
                if self.stage[i] == "待评审":
                    self.send(i, week, self.projects[i]["editor"], member, "评审")
            elif self.stage[i] in ("待接手", "待重新接手"):
                self.send(i, week, 0, member, "交接")
            else:
                self.log(i, week, member, "暂无待交接件", self.version[i], 0)
        neighbors = (self.edges & self.active[:, None, :]).sum(2)
        near = np.exp(-abs(self.deadline - week) / 2)
        bonus = np.log1p(reward)[:, None]
        demand = self.demand[:, None]
        current_offer = self.offer()
        sign, confidence = self.registration(mail, joint, bonus, neighbors, demand, u[0])
        self.exposures += mail
        self.joined |= sign
        work = (
            0.35 + 0.54 * neighbors + 0.82 * near[:, None] + self.coaching(week, workshop)
        ) * demand
        work *= np.where(
            GUEST,
            0.24 + 1.7 * self.external[:, None],
            1.28 - 0.5 * self.external[:, None],
        )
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
        self.advance_files(week, u[3])
        approved = self.purchase(week, both, near, u[2])
        both = self.seat_order(paired, both)
        seats = int(both[approved].sum())
        self.purchased |= approved
        wins = mail & sign & (~joint[:, None] | paired)
        payouts = int((wins.sum(1) * reward).sum()) * 100
        per_team_fee = mail.sum(1) * 35 + workshop * 1200 + work_fees
        fees = int(per_team_fee.sum())
        self.project_cash[:, 0] += approved * both * 5900
        self.project_cash[:, 1] += per_team_fee
        self.project_cash[:, 2] += wins.sum(1) * reward * 100
        for i in np.flatnonzero(approved):
            self.log(i, week, 0, f"签约 {int(both[i])} 席", self.version[i], 0)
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

        self.audit.append(
            dict(
                active=sha256(np.packbits(self.active).tobytes()).hexdigest(),
                invite=sha256(np.packbits(mail).tobytes()).hexdigest(),
                service_fen=fees,
                reward_fen=payouts,
            )
        )

    def registration(self, mail, joint, bonus, neighbors, demand, draws):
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
        contingent = joint[:, None] & (bonus > 0)
        directed *= np.where(contingent, confidence, 1.0)
        sign = (
            (draws < np.clip(opportunity + directed, 0, 0.94))
            & ~self.joined
            & self.present
        )
        return sign, confidence

    def purchase(self, week, both, near, draws):
        approved = (
            (self.repeat >= 2)
            & ~self.purchased
            & (both >= 2)
            & (
                draws[:, 0]
                < (0.23 + 0.23 * near)
                * (0.82 + 1.72 * self.completed)
                * self.data["pay"]
                * (0.77 if self.cycle.state_at(0) == "weak" else 1.0)
            )
        )
        return approved

    def coaching(self, week, workshop):
        return workshop[:, None] * 1.45

    def seat_order(self, paired, both):
        return both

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
        previous,
        routed_messages,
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
        ("delivery",),
        fp.hexdigest(),
        phases=(("delivery", 12), ("workspace", 12)),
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
