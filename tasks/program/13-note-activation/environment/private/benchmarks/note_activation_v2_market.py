"""Dated onboarding cohorts, source-specific trial campaigns and retained subscriptions."""

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from math import exp
from pathlib import Path

import numpy as np
from benchmarks import note_activation_v1_market as prior
from marketing_sim import (
    adstock,
    calendar_market,
    macro,
    operating_account,
    pooled_reservations,
    retail_orders,
    sampling,
    world,
)

VERSION = "2.0.0"
ROUNDS, CLEARING_ROUNDS = prior.ROUNDS, prior.CLEARING_ROUNDS
SOURCE, ROUTES = prior.SOURCE, prior.ROUTES
OPENING, CONTRACT = prior.OPENING, prior.CONTRACT
InvalidAction = prior.InvalidAction


@dataclass
class Cohort:
    receipt: dict
    draws: np.ndarray
    saved: np.ndarray
    useful: np.ndarray
    reused: np.ndarray
    paid: np.ndarray


class Rules(prior.Rules):
    def __init__(self, seed):
        self.seed = seed
        self.day = 1
        self.sale_end = [0] * 3
        self.cash = operating_account.OperatingAccount(OPENING - CONTRACT)
        self.rival = operating_account.OperatingAccount(1800000)
        self.accounts = [self.cash, self.rival]
        self.queues = {
            q: defaultdict(list) for q in ("resume", "checkout", "clear", "deposit")
        }
        self.last = {}
        self.promotion = False
        self.heat = adstock.Adstock(np.zeros(3), 0.55)
        self.lots = {}
        self.population = {}
        self.campaigns = []
        self.sent = self.imported = self.saved = self.reused = self.paid = (
            self.refunded
        ) = self.net = 0

    def eligible(self):
        return (
            [self.lots[self.day - 3, j].receipt["saves"] for j in range(3)]
            if self.day - 3 >= 1
            else [0] * 3
        )

    def view(self, actor):
        o = super().view(actor)
        o["rival_through_day"] = self.sale_end.copy()
        return o

    def competitors(self, day):
        if day <= ROUNDS:
            # A rival sees a noisy sample of category activity and has one field team.
            demand, trigger, length, fee = self.draw(
                "trial-board",
                lambda r: (
                    r.uniform(5, 45, 3).tolist(),
                    float(r.random()),
                    int(r.integers(2, 6)),
                    int(r.integers(115000, 245001)),
                ),
            )
            self.heat.decay()
            self.heat.add(
                np.asarray(demand) + np.asarray(self.last.get("reuses", [0] * 3)) * 0.4
            )
            if (
                max(self.sale_end) < day
                and trigger < 0.72
                and fee <= self.rival.available
            ):
                target = int(np.argmax(self.heat.values * self.terms["rival_fit"]))
                self.rival.spend(fee, "trial")
                self.sale_end[target] = day + length - 1
                self.campaigns.append([day, target, self.sale_end[target], fee])
        self.promotion = any(end >= day for end in self.sale_end)

    def trade(self, venue, day):
        if venue == "desk":
            if day == 1:
                self.terms = self.draw(
                    "market",
                    lambda r: dict(
                        base=r.dirichlet([0.47] * 4, 3).tolist(),
                        week=r.dirichlet([0.55] * 4, (3, 3)).tolist(),
                        browse=r.dirichlet([0.30] * 4, 3).tolist(),
                        visibility=r.uniform(0.12, 0.86, 3).tolist(),
                        fit=float(r.uniform(0.72, 1.32)),
                        weak=bool(r.random() < 0.4),
                        rival_fit=r.uniform(0.85, 1.15, 3).tolist(),
                    ),
                )
                self.cycle = macro.BusinessCycle(
                    ((0.0, "weak" if self.terms["weak"] else "normal"),)
                )
            if day > ROUNDS:
                self.notify = [0] * 3
            self.competitors(day)
            self.report = dict(
                searches=[[0] * 4 for _ in SOURCE],
                saves=[0] * 3,
                reuses=[0] * 3,
                subscriptions=0,
                refunds=0,
                imports=self.slots.copy() if day <= ROUNDS else [0] * 3,
                reminders=self.notify.copy(),
                cohorts=[],
            )
            return
        for j, size in enumerate(self.board[0]):
            self.register(day, j, size)
        self.imported += sum(self.slots)

    def register(self, day, j, size):
        # Freeze one stream key per dated roster. All actions see the same person in each row.
        key = self.draw(f"roster-key/{j}", lambda r: int(r.integers(2**53)))
        self.population[day, j] = [size, key]
        u = np.random.Generator(np.random.PCG64(key)).random((size, 11))
        mix = 0.72 * np.asarray(self.terms["base"][j]) + 0.28 * np.asarray(
            self.terms["week"][(day - 1) // 7][j]
        )
        intent = np.searchsorted(mix.cumsum(), u[:, 0]).clip(0, 3)
        browsing = np.searchsorted(np.cumsum(self.terms["browse"][j]), u[:, 1]).clip(
            0, 3
        )
        query = np.where(u[:, 2] < self.terms["visibility"][j], intent, browsing)
        self.report["searches"][j] = np.bincount(
            query[u[:, 3] < 0.21], minlength=4
        ).tolist()
        idx = ROUTES.index(self.routes[j]) - 1
        helped = np.zeros(size, dtype=bool)
        helped[np.argsort(u[:, 4])[: self.slots[j]]] = True
        fit = self.terms["fit"]
        matches = intent == idx
        saved = u[:, 5] < (0.44 if idx < 0 else 0.57 + 0.035 * matches) + 0.06 * helped
        quality = (0.57 if idx < 0 else 0.27 + 0.58 * matches) * fit
        useful = saved & (
            u[:, 6] < quality + helped * np.where(intent == 2, 0.25, 0.06)
        )
        count = int(saved.sum())
        row = dict(
            registered_day=day,
            source=SOURCE[j],
            registrations=size,
            route=self.routes[j],
            price_yuan=self.price,
            imports=self.slots[j],
            saves=count,
            reminders=None,
            reuses=None,
            subscriptions=None,
            refunds=None,
            retained=None,
            payout_fen=None,
        )
        empty = np.zeros(size, dtype=bool)
        self.lots[day, j] = Cohort(row, u, saved, useful, empty, empty)
        self.report["cohorts"].append(row)
        self.report["saves"][j] = count
        self.saved += count
        self.queues["resume"][day + 3].append((day, j))

    def resolve(self, queue, key, day):
        start, j = key
        lot = self.lots[key]
        row, u = lot.receipt, lot.draws
        self.report["cohorts"].append(row)
        trial = self.sale_end[j] >= day
        if queue == "resume":
            sent = self.notify[j]
            ids = np.flatnonzero(lot.saved)
            reminded = np.zeros(len(u), dtype=bool)
            reminded[ids[np.argsort(u[ids, 7])[:sent]]] = True
            probability = np.where(lot.useful, 0.70, 0.07) + reminded * np.where(
                lot.useful, 0.15, 0.02
            )
            lot.reused = lot.saved & (u[:, 8] < probability * (0.80 if trial else 1))
            kept = int(lot.reused.sum())
            row.update(reminders=sent, reuses=kept)
            self.report["reuses"][j] = kept
            self.reused += kept
            self.sent += sent
            self.queues["checkout"][day + 4].append(key)
        elif queue == "checkout":
            ids = np.flatnonzero(lot.reused)
            price = row["price_yuan"]
            elasticity = 3.6 if self.terms["weak"] else 2.2
            weight = (
                0.51
                * self.terms["fit"]
                * exp(-(price / 99 - 1) * elasticity)
                * np.where(lot.useful[ids], 1.0, 0.35)
            )
            own, _ = retail_orders.matched_unit_choices(
                weight,
                np.full((len(ids), 1), 1.55 if trial else 0.65),
                outside_weight=1.0,
                draws=u[ids, 9],
            )
            lot.paid = np.zeros(len(u), dtype=bool)
            lot.paid[ids[own]] = True
            paid = len(own)
            row["subscriptions"] = paid
            self.paid += paid
            self.report["subscriptions"] += paid
            self.queues["clear"][day + 2].append(key)
        elif queue == "clear":
            rate = np.where(lot.useful, 0.07, 0.26) + (
                0.05 if self.cycle.state_at(0) == "weak" else 0
            )
            refunds = int((lot.paid & (u[:, 10] < rate)).sum())
            paid = row["subscriptions"]
            retained = paid - refunds
            row.update(retained=retained, refunds=refunds)
            payout = retained * row["price_yuan"] * 96
            ref = f"{start}/{j}"
            if not self.cash.reserve(ref, 0, settlement_lag=2):
                raise RuntimeError("unfunded settlement")
            self.cash.invoice(ref, amount=payout, expense=0, category="subscription")
            self.cash.charge_due(paid * 900, "service")
            self.net += payout
            self.refunded += refunds
            self.report["refunds"] += refunds
            self.queues["deposit"][day + 2].append(key)
        elif queue == "deposit":
            row["payout_fen"] = row["retained"] * row["price_yuan"] * 96

    def end_day(self, day):
        super().end_day(day)
        if day == ROUNDS + CLEARING_ROUNDS:
            rows = [lot.receipt.copy() for lot in self.lots.values()]
            assert sum(r["payout_fen"] for r in rows) == self.net
            self.finished.update(cohorts=rows)


@lru_cache(maxsize=1)
def definition():
    fp = sha256(Path(__file__).read_bytes())
    for module in (
        prior,
        adstock,
        calendar_market,
        macro,
        operating_account,
        pooled_reservations,
        retail_orders,
        sampling,
        world,
    ):
        fp.update(Path(module.__file__).read_bytes())
    end = ROUNDS + CLEARING_ROUNDS
    return calendar_market.CalendarDefinition(
        "note-activation",
        VERSION,
        (1,) * ROUNDS,
        CLEARING_ROUNDS,
        ("desk", "welcome"),
        ("resume", "checkout", "clear", "deposit"),
        fp.hexdigest(),
        phases=(
            ("desk", end),
            ("resume", end),
            ("checkout", end),
            ("clear", end),
            ("deposit", end),
            ("welcome", ROUNDS),
        ),
    )


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(
            definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint
        )
        self.definition_hash = sha256(
            bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()
        ).hexdigest()
