"""Cohort onboarding and retained subscriptions on the shared market calendar."""

from collections import defaultdict
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from math import log
from pathlib import Path

import numpy as np
from marketing_sim import (
    adstock,
    calendar_market,
    demand,
    macro,
    operating_account,
    pooled_reservations,
    sampling,
    stock_limited_choice,
    world,
)

VERSION = "1.0.0"
ROUNDS, CLEARING_ROUNDS = 21, 12
SOURCE = ("campus", "office", "creator")
ROUTES = ("blank", "course", "project", "library", "draft")
OPENING = 25000000
CONTRACT = 7500000
MAX_INT = 2**53 - 1


class InvalidAction(ValueError):
    pass


class Rules:
    calendar_conditions = None

    def __init__(self, seed):
        self.seed = seed
        self.day = 1
        self.cash = operating_account.OperatingAccount(OPENING - CONTRACT)
        self.rival = operating_account.OperatingAccount(1800000)
        self.accounts = [self.cash, self.rival]
        self.queues = {k: defaultdict(list) for k in ("resume", "checkout", "clear")}
        self.fatigue = adstock.Adstock(np.zeros(3), 0.65)
        self.last = {}
        self.sent = self.imported = self.saved = self.reused = self.paid = (
            self.refunded
        ) = self.net = 0
        self.promotion = False

    def draw(self, key, fn):
        return self.calendar_conditions.get(
            key, lambda: fn(sampling.stream(self.seed, key, self.day))
        )

    def validate(self, a):
        if not isinstance(a, dict) or a.keys() - {
            "routes",
            "imports",
            "reminders",
            "price_yuan",
        }:
            raise InvalidAction("unknown action field")
        for field in ("routes", "imports", "reminders"):
            v = a.get(field, [])
            if field not in a:
                continue
            if type(v) != list or len(v) != 3:
                raise InvalidAction(field)
            if field == "routes":
                if any(x not in ROUTES for x in v):
                    raise InvalidAction(field)
            elif any(type(x) != int or not 0 <= x <= MAX_INT for x in v):
                raise InvalidAction(field)
        price = a.get("price_yuan", 99)
        if type(price) != int or not 1 <= price <= MAX_INT:
            raise InvalidAction("price_yuan")
        # Resource availability and consent restrict execution; reserve only realizable spend.
        if self.charge(a) > self.cash.available:
            raise InvalidAction("cash")

    def opening(self):
        # Predeclared vendor capacity and opt-in roster, observable before submission.
        r = sampling.stream(self.seed, "opening", self.day)
        return [int(x) for x in r.integers(170, 430, 3)], int(r.integers(160, 430))

    def limits(self):
        return self.opening() if self.board is None else self.board

    board = None

    def allocation(self, a):
        sizes, capacity = self.limits()
        book = pooled_reservations.PooledReservationBook({"import": capacity})
        assigned = []
        for size, requested in zip(sizes, a.get("imports", [0] * 3)):
            n = min(size, requested, book.available("import"))
            if n and not book.reserve_interval(book.select("import", n)):
                raise RuntimeError("import allocation failed")
            assigned.append(n)
        return assigned

    def eligible(self):
        counts = [0] * 3
        for j, good, casual, price in self.queues["resume"].get(self.day, []):
            counts[j] += good + casual
        return counts

    def messages(self, a):
        return [min(x, y) for x, y in zip(self.eligible(), a.get("reminders", [0] * 3))]

    def charge(self, a):
        return 160 * sum(self.allocation(a)) + 12 * sum(self.messages(a))

    def view(self, actor):
        if actor != "operator" or self.day > ROUNDS:
            raise ValueError("closed")
        sizes, cap = self.limits()
        return dict(
            round=self.day,
            rounds=ROUNDS,
            registrations=list(sizes),
            import_slots=cap,
            opted_in=self.eligible(),
            cash_fen=self.cash.available,
            rival_offer="trial" if self.promotion else "standard",
            receipt=deepcopy(self.last),
        )

    def begin(self, a):
        self.board = self.calendar_conditions.get("opening/roster", self.limits)
        self.validate(a)
        self.routes = a.get("routes", ["blank"] * 3)
        self.slots = self.allocation(a)
        self.notify = self.messages(a)
        self.price = a.get("price_yuan", 99)
        if not self.cash.spend(self.charge(a), "operations"):
            raise RuntimeError("unfunded operations")

    def trade(self, venue, day):
        if venue == "desk":
            self.report = dict(
                searches=[[0] * 4 for _ in SOURCE],
                saves=[0] * 3,
                reuses=[0] * 3,
                subscriptions=0,
                refunds=0,
                imports=list(self.slots) if day <= ROUNDS else [0] * 3,
                reminders=list(self.notify) if day <= ROUNDS else [0] * 3,
            )
            self.fatigue.decay()
            if day > ROUNDS:
                self.notify = [0] * 3
                self.promotion = False
            return
        if day == 1:
            self.terms = self.draw(
                "market",
                lambda r: dict(
                    mix=r.dirichlet([0.45] * 4, (3, 3)).tolist(),
                    fit=float(r.uniform(0.72, 1.32)),
                    weak=bool(r.random() < 0.4),
                ),
            )
            self.cycle = macro.BusinessCycle(
                ((0.0, "weak" if self.terms["weak"] else "normal"),)
            )
        self.promotion = self.calendar_conditions.get(
            "competitor",
            lambda: (
                (sum(self.last.get("reuses", [])) > 65 or day % 5 == 0)
                and self.rival.available >= 90000
            ),
        )
        if self.promotion and not self.rival.spend(90000, "trial"):
            raise RuntimeError("unfunded rival campaign")
        for j, n in enumerate(self.board[0]):
            mix = self.terms["mix"][(day - 1) // 7][j]

            def cohort(r):
                intents = r.multinomial(n, mix)
                signals = r.binomial(intents, 0.19) + r.poisson(2, 4)
                route = self.routes[j]
                idx = ROUTES.index(route) - 1
                good = casual = 0
                assisted = r.multivariate_hypergeometric(intents, self.slots[j])
                for k, count in enumerate(intents):
                    match = idx == k
                    rate = (0.66 if match else 0.15 if idx >= 0 else 0.29) * self.terms[
                        "fit"
                    ]
                    for batch, helped in (
                        (int(assisted[k]), True),
                        (int(count - assisted[k]), False),
                    ):
                        completed = int(
                            r.binomial(
                                batch,
                                min(0.95, rate + (0.20 if k == 2 else 0.06) * helped),
                            )
                        )
                        good += completed
                        casual += int(
                            r.binomial(batch - completed, 0.35 if idx >= 0 else 0.09)
                        )
                return signals.tolist(), good, casual

            signals, good, casual = self.draw(f"cohort/{j}", cohort)
            self.report["searches"][j] = signals
            self.report["saves"][j] = good + casual
            self.queues["resume"][day + 3].append((j, good, casual, self.price))
            self.saved += good + casual
        self.imported += sum(self.slots)

    def resolve(self, queue, lot, day):
        if queue == "resume":
            j, g, c, price = lot
            sent = self.notify[j]

            def retention(r):
                real = int(r.hypergeometric(g, c, sent)) if sent else 0
                fatigue = self.fatigue.values[j]
                baseline = 0.54 if self.promotion else 0.59
                uplift = 0.22 - 0.40 * min(1.0, fatigue)
                return sum(
                    int(r.binomial(n, max(0.01, min(0.95, p))))
                    for n, p in (
                        (real, baseline + uplift),
                        (g - real, baseline),
                        (sent - real, 0.055 + 0.22 * uplift),
                        (c - sent + real, 0.055),
                    )
                )

            kept = self.draw(f"reuse/{j}", retention)
            self.fatigue.add(sent / max(1, g + c), group=j)
            self.report["reuses"][j] = kept
            self.reused += kept
            self.sent += sent
            self.queues["checkout"][day + 4].append((j, kept, price))
        elif queue == "checkout":
            j, n, price = lot

            def checkout(r):
                interest = log(0.60 * self.terms["fit"]) - (price / 99 - 1) * (
                    3.6 if self.cycle.state_at(0) == "weak" else 2.2
                )
                menu = [
                    demand.Offer("own", "own", 0, interest),
                    demand.Offer(
                        "other", "other", 0, log(1.25 if self.promotion else 0.64)
                    ),
                ]
                shelf = stock_limited_choice.StockLimitedChoice({"own": n, "other": n})
                sold, _ = shelf.clear(
                    menu, demand.DemandRules(), size=n, can_wait=False, rng=r
                )
                return sold.get("own", 0)

            paid = self.draw(f"subscribe/{j}", checkout)
            self.paid += paid
            self.report["subscriptions"] += paid
            self.queues["clear"][day + 2].append((j, paid, price))
        else:
            j, paid, price = lot
            refunds = self.draw(
                f"refund/{j}",
                lambda r: int(
                    r.binomial(paid, 0.13 if self.cycle.state_at(0) == "weak" else 0.07)
                ),
            )
            self.refunded += refunds
            self.report["refunds"] += refunds
            payout = (paid - refunds) * price * 96
            ref = f"{day}/{j}"
            if not self.cash.reserve(ref, 0, settlement_lag=2):
                raise RuntimeError("settlement failed")
            self.cash.invoice(ref, amount=payout, expense=0, category="subscription")
            self.cash.charge_due(paid * 900, "service")
            self.net += payout

    def end_day(self, day):
        self.day = day + 1
        self.last = self.report
        self.board = (
            self.calendar_conditions.get("next/roster", self.opening)
            if day < ROUNDS
            else None
        )
        if day == ROUNDS + CLEARING_ROUNDS:
            gain = self.cash.cash - OPENING
            assert (
                gain
                == self.net
                - self.paid * 900
                - self.sent * 12
                - self.imported * 160
                - CONTRACT
            )
            self.finished = dict(
                operating_rounds=ROUNDS,
                clearing_rounds=CLEARING_ROUNDS,
                operating_gain_fen=gain,
                saves=self.saved,
                reuses=self.reused,
                subscriptions=self.paid,
                refunds=self.refunded,
                payout_fen=self.net,
                imports=self.imported,
                reminders=self.sent,
                contract_fen=CONTRACT,
            )

    def close_window(self):
        pass


@lru_cache(maxsize=1)
def definition():
    fp = sha256(Path(__file__).read_bytes())
    for component in (
        adstock,
        calendar_market,
        demand,
        macro,
        operating_account,
        pooled_reservations,
        sampling,
        stock_limited_choice,
        world,
    ):
        fp.update(Path(component.__file__).read_bytes())
    last = ROUNDS + CLEARING_ROUNDS
    return calendar_market.CalendarDefinition(
        "note-activation",
        VERSION,
        (1,) * ROUNDS,
        CLEARING_ROUNDS,
        ("desk", "welcome"),
        ("resume", "checkout", "clear"),
        fp.hexdigest(),
        phases=(
            ("desk", last),
            ("resume", last),
            ("checkout", last),
            ("clear", last),
            ("welcome", ROUNDS),
        ),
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
