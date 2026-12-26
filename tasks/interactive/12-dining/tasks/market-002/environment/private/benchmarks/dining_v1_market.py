"""Regional restaurant voucher sales, dated service and settlement on World.step."""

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
ROUNDS, CLEARING_ROUNDS = 21, 10
STORES = ("office", "mall", "street")
MEALS = ("lunch", "dinner", "party")
PRICE = (49, 109, 189)
COST = (21, 48, 88)
SEATS = (1, 2, 4)
OPENING = 12000000
CONTRACT = 6100000


class InvalidAction(ValueError):
    pass


class Rules:
    calendar_conditions = None

    def __init__(self, seed):
        self.seed = seed
        self.day = 1
        self.account = operating_account.OperatingAccount(OPENING - CONTRACT)
        self.accounts = [self.account]
        self.queues = {"visits": defaultdict(list), "repeat": defaultdict(list)}
        self.memory = adstock.Adstock(np.zeros(3), 0.66)
        self.sold = self.used = self.refunds = self.again = self.media = self.payout = (
            self.food
        ) = 0
        self.backlog = [0] * 3
        self.peers = [p for p in PRICE]
        self.competitors = [operating_account.OperatingAccount(450000) for _ in STORES]
        self.accounts.extend(self.competitors)
        self.peer_sales = [0] * 3
        self.last = {}
        self.finished = None

    def validate(self, a):
        if not isinstance(a, dict) or a.keys() - {
            "store",
            "meal",
            "content",
            "price_yuan",
            "media_yuan",
            "limit",
            "network",
        }:
            raise InvalidAction("unknown field")
        if (
            a.get("store", "office") not in STORES
            or a.get("meal", "lunch") not in MEALS
            or a.get("content", "menu") not in ("menu", "visit", "occasion")
        ):
            raise InvalidAction(f"store 可选 {STORES}，meal 可选 {MEALS}，content 可选 menu、visit、occasion")
        meal = MEALS.index(a.get("meal", "lunch"))
        for k, v, minimum in (
            ("price_yuan", PRICE[meal], 1),
            ("media_yuan", 0, 0),
            ("limit", 2**53 - 1, 0),
        ):
            n = a.get(k, v)
            if type(n) != int or not minimum <= n <= 2**53 - 1:
                raise InvalidAction(k)
        if (
            type(a.get("network", False)) != bool
            or a.get("media_yuan", 0) * 100 > self.account.available
        ):
            raise InvalidAction("budget or scope")

    def begin(self, a):
        self.validate(a)
        self.store = STORES.index(a.get("store", "office"))
        self.meal = MEALS.index(a.get("meal", "lunch"))
        self.price = a.get("price_yuan", PRICE[self.meal])
        self.spend = a.get("media_yuan", 0)
        self.limit = a.get("limit", 2**53 - 1)
        self.network = a.get("network", False)
        self.content = a.get("content", "menu")
        if not self.account.spend(100 * self.spend, "media"):
            raise RuntimeError("authorized transaction could not be committed")
        self.media += 100 * self.spend

    def draw(self, key, fn):
        return self.calendar_conditions.get(
            key, lambda: fn(sampling.stream(self.seed, key, self.day))
        )

    def view(self, actor):
        if actor != "operator" or self.day > ROUNDS:
            raise ValueError("no opening")
        return dict(
            round=self.day,
            rounds=ROUNDS,
            cash_fen=self.account.available,
            outstanding=self.backlog.copy(),
            peer_prices_yuan=self.peers.copy(),
            receipt=deepcopy(self.last),
        )

    def trade(self, venue, day):
        if venue == "opening":
            if day == 1:
                self.terms = self.draw(
                    "opening",
                    lambda r: [
                        float(r.uniform(0.60, 1.45)),
                        r.dirichlet([2, 2, 2]).tolist(),
                        bool(r.random() < 0.40),
                    ],
                )
                self.cycle = macro.BusinessCycle(
                    ((0.0, "weak" if self.terms[2] else "normal"),)
                )
            weekend = day % 7 in (6, 0)
            caps = self.draw(
                "free_seats",
                lambda r: [
                    int(r.integers(35, 81) * (1.3 if weekend == (j == 0) else 0.85))
                    for j in range(3)
                ],
            )
            self.book = pooled_reservations.PooledReservationBook(dict(enumerate(caps)))
            self.report = dict(
                free_seats=caps,
                visits=[0] * 3,
                refunds=0,
                repeat_orders=0,
                sold=0,
                payout_fen=0,
                kitchen_fen=0,
                cross_store_fen=0,
            )
            return
        j, m = self.store, self.meal
        price = self.price
        self.memory.decay()
        self.memory.add(1 + log(1 + self.spend / 120), group=j)
        visits = self.draw(
            "attention",
            lambda r: int(
                r.poisson(
                    (85 + 38 * self.memory.values[j] + 80 * log(1 + self.spend / 120))
                    * self.terms[0]
                )
            ),
        )
        pressure = self.last.get("sold", 0) > 45 and self.peer_sales[m] < 60
        promo = self.competitors[m].available >= 18000 and (
            pressure or (day + m) % 4 == 0
        )
        self.peers[m] = PRICE[m] - (8 + 6 * m if promo else 0)
        if promo:
            if not self.competitors[m].spend(18000, "promotion"):
                raise RuntimeError("authorized transaction could not be committed")
        affinity = (0.60 + 2.3 * self.terms[1][m]) * (1.35 if m == j else 0.82)
        if m == 2:
            affinity *= (1.24 if day % 7 in (5, 6, 0) else 0.68) * (
                0.73 if self.cycle.state_at(0) == "weak" else 1
            )
        interest = log(
            0.56
            * affinity
            * (1.17 if self.content == "menu" else 1)
            * (1.28 if self.network else 1)
        ) + (1 - price / PRICE[m]) * (4.2 if self.cycle.state_at(0) == "weak" else 3.1)
        table = stock_limited_choice.StockLimitedChoice(
            {"us": self.limit, "peer": 80 + 25 * promo}
        )
        offers = [
            demand.Offer("us", "us", 0, interest),
            demand.Offer("peer", "peer", 0, log(0.68 * PRICE[m] / self.peers[m])),
        ]

        def choices(r):
            sold, _ = table.clear(
                offers, demand.DemandRules(), size=visits, can_wait=False, rng=r
            )
            return [sold.get("us", 0), sold.get("peer", 0)]

        n, other = self.draw("orders", choices)
        self.report["sold"] = n
        self.peer_sales[m] = other
        self.sold += n
        self.backlog[j] += n
        arrival = min(
            0.96,
            0.51
            + 0.21 * (m == j)
            + 0.10 * (self.content == "visit")
            + 0.10 * self.terms[1][m],
        )
        if m == 2:
            arrival *= min(
                1.0, 0.47 + 0.85 * self.terms[1][m] + 0.13 * (day % 7 in (5, 6, 0))
            )
        split = self.draw(
            "visit_dates",
            lambda r: r.multinomial(
                n, [arrival * 0.44, arrival * 0.56, 1 - arrival]
            ).tolist(),
        )
        for lag, count in zip((1, 3, 5), split):
            self.queues["visits"][day + lag].append(
                (j, m, price, count, self.network, lag == 5, self.content)
            )

    def resolve(self, queue, lot, day):
        if queue == "repeat":
            j, count = lot
            n = self.serve(j, count, 1)
            self.again += n
            self.report["repeat_orders"] += n
            self.settle(n, 3900, 1700)
            return
        j, m, price, count, network, expired, content = lot
        self.backlog[j] -= count
        used = 0
        if not expired:
            for store in [j, (j + 1) % 3, (j + 2) % 3] if network else [j]:
                n = self.serve(store, count - used, SEATS[m])
                self.report["visits"][store] += n
                used += n
                if store != j:
                    self.account.charge_due(n * 1600, "cross_store")
                    self.report["cross_store_fen"] += n * 1600
                ref = f"return/{j}/{store}/{m}/{self.serial}"
                repeat = self.draw(
                    ref,
                    lambda r: int(
                        r.binomial(
                            n,
                            0.12 + 0.18 * (content == "occasion") + 0.09 * (m == store),
                        )
                    ),
                )
                self.serial += 1
                self.queues["repeat"][day + 3].append((store, repeat))
                if used == count:
                    break
        self.used += used
        self.refunds += count - used
        self.report["refunds"] += count - used
        self.settle(used, price * 96, COST[m] * 100)

    serial = 0

    def serve(self, j, count, seats):
        n = min(count, self.book.available(j) // seats)
        if n:
            if not self.book.reserve_interval(self.book.select(j, n * seats)):
                raise RuntimeError("authorized transaction could not be committed")
        return n

    def settle(self, n, net, cost):
        if not n:
            return
        ref = f"{self.day}/{self.payout}/{self.food}"
        if not self.account.reserve(ref, 0, settlement_lag=2):
            raise RuntimeError("authorized transaction could not be committed")
        self.account.invoice(ref, amount=n * net, expense=0, category="receipts")
        self.account.charge_due(n * cost, "kitchen")
        self.report["payout_fen"] += n * net
        self.report["kitchen_fen"] += n * cost
        self.payout += n * net
        self.food += n * cost

    def close_window(self):
        pass

    def end_day(self, day):
        self.day = day + 1
        self.last = self.report
        if day == ROUNDS + CLEARING_ROUNDS:
            gain = self.account.cash - OPENING
            assert self.sold == self.used + self.refunds and not any(self.backlog)
            assert (
                gain
                == self.payout
                - self.food
                - self.media
                - CONTRACT
                - self.account.costs.get("cross_store", 0)
                - self.account.costs.get("displacement", 0)
            )
            self.finished = dict(
                operating_rounds=ROUNDS,
                clearing_rounds=CLEARING_ROUNDS,
                operating_gain_fen=gain,
                sold=self.sold,
                redeemed=self.used,
                refunds=self.refunds,
                repeat=self.again,
                payout_fen=self.payout,
                cross_store_fen=self.account.costs.get("cross_store", 0),
                food_fen=self.food,
                media_fen=self.media,
                contract_fen=CONTRACT,
            )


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
        "dining",
        VERSION,
        (1,) * ROUNDS,
        CLEARING_ROUNDS,
        ("opening", "sell"),
        ("visits", "repeat"),
        fp.hexdigest(),
        phases=(
            ("opening", last),
            ("visits", last),
            ("repeat", last),
            ("sell", ROUNDS),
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
