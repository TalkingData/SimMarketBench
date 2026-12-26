"""Matched listeners in two arms of a shared calendar: campaign and organic."""

import base64
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np
from marketing_sim import (
    calendar_market,
    contact_history,
    macro,
    operating_account,
    retail_orders,
    sampling,
    world,
)

from benchmarks import audio_listener_history as history

VERSION = "2.0.0"
ROUNDS, CLEARING_ROUNDS, OPERATING_DAYS = 8, 4, 56
CLEARING_PERIOD_UNIT = "week"
N = history.N
ID = np.arange(N)
OPENING = 25_000_000
SEND_FEN = 38


class InvalidAction(ValueError):
    pass


class Arm:
    def __init__(self):
        self.account = operating_account.OperatingAccount(OPENING)
        self.history = contact_history.ContactHistory(
            np.zeros(N),
            np.zeros(N, dtype=int),
            np.full((1, N), -1),
            np.full((2, N), -1),
        )
        self.events = []
        self.spent = self.income = self.royalty = self.trials = self.listens = (
            self.renewals
        ) = self.refunds = self.sent = 0
        self.recent = {}

    def load(self, rows):
        (
            series,
            last,
            episode,
            until,
            consent,
            frequency,
            contact,
            paid,
            visits,
            affinity,
            thrift,
            available,
        ) = rows.T.astype(int)
        self.series = series
        self.last = last.copy()
        self.episode = episode.copy()
        self.until = until.copy()
        self.consent = consent.astype(bool)
        self.wait_deal = (29 - paid) / 29
        self.annoyance = 0.25 * np.exp(contact / 6) * np.minimum(frequency, 3)
        self.history.frequency[:] = frequency
        self.peer_last = np.full(N, -99)
        self.recency = np.exp(last / 5)
        self.completion = episode / np.asarray(self.opening_episodes)[series]
        self.paid = (until >= 1).astype(int)
        self.affinity = (0.10 + 2.8 * (affinity / 1000) ** 2) * (
            1.32 - 0.5 * self.completion
        )
        self.thrift = thrift / 1000
        self.available = np.tanh(available / 120)

    def eligible(self, week):
        return self.consent & (week - self.last >= 2)

    def run(self, week, action, u, terms, updates, rival, latest):
        eligible = self.eligible(week)
        sent = np.zeros(N, dtype=bool)
        follow = np.zeros(N, dtype=bool)
        rebate = np.zeros(N, dtype=int)
        sample = np.zeros(N, dtype=bool)
        for batch in action.get("batches", []):
            ids = np.asarray(batch["ids"], dtype=int) - 1
            ids = ids[eligible[ids]]
            sent[ids] = True
            follow[ids] = batch.get("message") == "release"
            rebate[ids] = batch.get("discount_yuan", 0)
            sample[ids] = batch.get("trial", False)
        count = int(sent.sum())
        trial = sent & sample & (self.until < week)
        contact = count * SEND_FEN
        trial_fee = int(trial.sum()) * 165
        if not self.account.spend(contact + trial_fee, "campaign"):
            raise RuntimeError("unfunded delivery")
        self.sent += count
        self.spent += contact
        self.trials += trial_fee
        update = np.array(updates)[self.series]
        self.history.decay(0.50)
        ids = ID[sent]

        effect = (
            terms["lift"]
            * self.affinity
            * (
                0.08
                + 0.11 * np.where(follow, update, 1)
                + 0.10 * trial
                + 0.012 * rebate * self.thrift
            )
        )
        for topic in (0, 1):
            target = ids[follow[ids] == topic]
            self.history.record(week, 0, topic, target, effect[target], fatigue=0.58)
        dormant = week - self.last >= 2
        natural = (
            0.033
            + 0.085 * np.exp(-np.maximum(0, week - self.last - 1) / 5)
            + 0.08 * (self.until >= week)
            + 0.18 * update * self.episode / np.asarray(latest)[self.series]
            + 0.13 * (self.last == week - 1)
        ) * terms["organic"]
        # Repeat listening cools between updates.
        natural *= np.where((self.last == week - 1) & ~update.astype(bool), 0.57, 1.0)
        self.annoyance = (
            0.74 * self.annoyance
            + sent
            * (0.06 + 0.20 * self.paid + 0.10 * self.recency)
            * terms["sensitivity"]
        )
        prob = np.clip(
            (
                natural * (1 + 0.18 * self.available * np.exp(-week / 4))
                + self.history.strength
            )
            / (1 + self.annoyance),
            0.001,
            0.96,
        )
        competitor = (
            0.18
            + 0.67 * np.array(rival)[self.series]
            + 0.30 * (self.peer_last == week - 1)
        )
        own_ids, peer_ids = retail_orders.matched_unit_choices(
            prob / (1 - prob), competitor[:, None], outside_weight=1.0, draws=u[1]
        )
        listen = np.zeros(N, dtype=bool)
        listen[own_ids] = True
        self.peer_last[peer_ids] = week
        lost = sent & (
            u[2]
            < 0.018
            + 0.06 * self.history.frequency
            + 0.045 * (~update.astype(bool) & follow)
        )
        self.consent[lost] = False
        self.wait_deal *= 0.77
        # Remember a discounted offer even if this week's invitation was ignored.
        self.wait_deal += sent * (rebate / 29) * 0.85
        price = 29 - np.where(sent, rebate, 0)
        p = (
            0.26 + 0.15 * update + 0.12 * self.paid + 0.021 * self.thrift * (29 - price)
        ) * terms["pay"]
        p *= np.where(sent & (rebate > 0), 1, 1 / (1 + self.wait_deal))
        orders = listen & (self.until < week) & ~trial & (u[3] < np.clip(p, 0, 0.95))
        refunds = orders & (u[4] < 0.055 + 0.055 * sent)
        kept = orders & ~refunds
        self.until[kept] = week + 3
        income = int(price[kept].sum()) * 96
        royalty = int(listen.sum()) * 45
        self.account.charge_due(royalty, "content")
        if not self.account.reserve(str(week), 0, settlement_lag=0):
            raise RuntimeError("settlement failed")
        self.account.invoice(
            str(week), amount=income, expense=0, category="subscription"
        )
        self.royalty += royalty
        self.income += income
        self.listens += int(listen.sum())
        self.renewals += int(kept.sum())
        self.refunds += int(refunds.sum())
        returned = listen & dormant
        self.episode[listen] = np.minimum(
            np.asarray(latest)[self.series[listen]], self.episode[listen] + 1
        )
        # Rows only for listeners with activity. Full refunds have zero net receipt.
        active = sent | listen
        self.events = (
            np.column_stack(
                [
                    ID[active] + 1,
                    sent[active],
                    follow[active],
                    trial[active],
                    rebate[active],
                    listen[active],
                    self.episode[active],
                    orders[active] * price[active],
                    refunds[active],
                    lost[active],
                ]
            )
            .astype(int)
            .tolist()
        )
        self.recent = dict(
            sent=count,
            returns=int(returned.sum()),
            contact_returns=int((returned & sent).sum()),
            disabled=int(lost.sum()),
            full_price=int((kept & (price == 29)).sum()),
            discounted=int((kept & (price < 29)).sum()),
            refunds=int(refunds.sum()),
            income_fen=income,
            royalty_fen=royalty,
            trial_fen=trial_fee,
            send_fen=contact,
        )
        self.last[listen] = week

    def ledger(self):
        gain = self.income - self.royalty - self.trials - self.spent
        if gain != self.account.cash - OPENING:
            raise RuntimeError("unbalanced account")
        return dict(
            contribution_fen=gain,
            net_receipts_fen=self.income,
            content_fen=self.royalty,
            trial_fen=self.trials,
            send_fen=self.spent,
            sends=self.sent,
            effective_listens=self.listens,
            retained_orders=self.renewals,
            refunds=self.refunds,
        )


class Rules:
    calendar_conditions = None

    def __init__(self, seed):
        self.seed = seed
        self.week = 1
        self.actual, self.organic = Arm(), Arm()
        self.accounts = [self.actual.account, self.organic.account]
        self.queues = {}
        self.action = {}
        self.finished = None
        self.calendar = None

    def schedule(self):
        r = sampling.stream(self.seed, "releases")
        own = r.random((12, 2)) < 0.34
        own[2, 0] = True
        own[3, 0] = False
        # Rival publishers time premieres around public updates, subject to their editorial slate.
        peer = r.random((12, 2)) < (0.19 + 0.32 * own)
        return [own.tolist(), peer.tolist()]

    def board(self):
        c = self.calendar if self.calendar is not None else self.schedule()
        return c[0][self.week - 1], c[1][self.week - 1]

    def initialize(self, packed):
        self.handover = packed
        self.rows = history.unpack(packed["rows"], 12)
        self.opening_history = history.unpack(packed["events"], 7).tolist()
        self.opening_episodes = packed["calendar"][-1][1:3]
        for arm in (self.actual, self.organic):
            arm.opening_episodes = self.opening_episodes
            arm.load(self.rows)

    def validate(self, a):
        if (
            type(a) != dict
            or a.keys() - {"batches"}
            or type(a.get("batches", [])) != list
        ):
            raise InvalidAction("batches")
        seen = set()
        for batch in a.get("batches", []):
            if type(batch) != dict or batch.keys() - {
                "ids",
                "message",
                "trial",
                "discount_yuan",
            }:
                raise InvalidAction("batch fields")
            ids = batch.get("ids")
            if type(ids) != list or any(type(i) != int or not 1 <= i <= N for i in ids):
                raise InvalidAction("listener id")
            if len(set(ids)) != len(ids) or seen.intersection(ids):
                raise InvalidAction("duplicate listener")
            seen.update(ids)
            if batch.get("message", "continue") not in ("continue", "release"):
                raise InvalidAction("message")
            rebate = batch.get("discount_yuan", 0)
            if (
                type(batch.get("trial", False)) != bool
                or type(rebate) != int
                or not 0 <= rebate < 29
            ):
                raise InvalidAction("benefit")

    def begin(self, a):
        self.validate(a)
        self.action = a

    def view(self, actor):
        if self.week > 8 or actor != "operator":
            raise ValueError("closed")
        own, peer = self.board()
        if not hasattr(self, "rows"):
            self.initialize(history.generate(self.seed))
        arm = self.actual
        roster = (
            np.column_stack(
                [
                    ID + 1,
                    arm.series,
                    arm.last,
                    arm.episode,
                    arm.until,
                    arm.consent,
                    arm.eligible(self.week),
                ]
            )
            .astype(int)
            .tolist()
        )
        return dict(
            round=self.week,
            rounds=8,
            updates=list(own),
            rival_releases=list(peer),
            latest=self.latest(),
            listeners=roster,
            history=self.opening_history if self.week == 1 else [],
            past_calendar=self.handover["calendar"] if self.week == 1 else [],
            events=arm.events,
            receipt=dict(arm.recent),
        )

    def latest(self):
        cal = self.calendar if self.calendar is not None else self.schedule()
        return (
            (np.asarray(self.opening_episodes) + np.sum(cal[0][: self.week], axis=0))
            .astype(int)
            .tolist()
        )

    def trade(self, venue, week):
        cond = self.calendar_conditions
        if week == 1:
            packed = cond.get(
                "handover",
                lambda: (
                    self.handover
                    if hasattr(self, "handover")
                    else history.generate(self.seed)
                ),
            )
            self.initialize(packed)
            self.calendar = cond.get("calendar", self.schedule)

            def market():
                r = sampling.stream(self.seed, "market")
                return dict(
                    organic=float(r.uniform(0.55, 1.52)),
                    sensitivity=float(r.uniform(0.55, 2.5)),
                    lift=float(r.uniform(0.25, 1.87)),
                    weak=bool(r.random() < 0.4),
                )

            self.terms = cond.get("market", market)
            self.cycle = macro.BusinessCycle(
                ((0.0, "weak" if self.terms["weak"] else "normal"),)
            )
            self.terms["pay"] = 0.83 if self.cycle.state_at(0) == "weak" else 1.12

        def tape():
            r = sampling.stream(self.seed, "listener", week)
            return base64.b64encode(
                r.integers(0, 65536, (5, N), dtype=np.uint16).astype("<u2").tobytes()
            ).decode()

        u = (
            np.frombuffer(
                base64.b64decode(cond.get("listener_draws", tape)), dtype="<u2"
            ).reshape(5, N)
            / 65536.0
        )
        attention = cond.get(
            "channel_attention",
            lambda: float(
                sampling.stream(self.seed, "delivery-week", week).uniform(0.46, 1.54)
            ),
        )
        weekly_terms = {**self.terms, "lift": self.terms["lift"] * attention}
        own, peer = self.board()
        self.actual.run(
            week,
            self.action if week <= 8 else {},
            u,
            weekly_terms,
            own,
            peer,
            self.latest(),
        )
        self.organic.run(week, {}, u, weekly_terms, own, peer, self.latest())

    def close_window(self):
        pass

    def end_day(self, week):
        self.week += 1
        if week == 12:
            a, b = self.actual.ledger(), self.organic.ledger()
            self.finished = dict(
                operating_rounds=8,
                clearing_rounds=4,
                operating_gain_fen=a["contribution_fen"] - b["contribution_fen"],
                actual=a,
                organic=b,
            )


@lru_cache(maxsize=1)
def definition():
    fp = sha256(Path(__file__).read_bytes())
    for component in (
        history,
        world,
        calendar_market,
        contact_history,
        operating_account,
        retail_orders,
        sampling,
        macro,
    ):
        fp.update(Path(component.__file__).read_bytes())
    return calendar_market.CalendarDefinition(
        "audio-recall",
        VERSION,
        (1,) * 8,
        4,
        ("listen",),
        (),
        fp.hexdigest(),
        phases=(("listen", 12),),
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
                raise InvalidAction("campaign closed")
            self.world.market.rules.validate(action)
            self.world.step(self.world.next_slot, inputs=action)

    def finish(self):
        with self.world.market._lock:
            if self.world.market.period < ROUNDS:
                raise RuntimeError("unfinished campaign")
            self.world.run()
            return dict(self.world.market.rules.finished)
