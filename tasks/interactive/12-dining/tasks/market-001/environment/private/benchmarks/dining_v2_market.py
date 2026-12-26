"""Voucher contracts and dining parties on a shared calendar of store/meal-period seats."""

from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
from math import log
from pathlib import Path

import numpy as np
from benchmarks import dining_v1_market as prior
from marketing_sim import (
    adstock,
    calendar_market,
    demand,
    macro,
    operating_account,
    pooled_reservations,
    ranked_checkout,
    sampling,
    stock_limited_choice,
    world,
)

VERSION = "2.0.0"
ROUNDS, CLEARING_ROUNDS = prior.ROUNDS, prior.CLEARING_ROUNDS
STORES, MEALS, SEATS = prior.STORES, prior.MEALS, prior.SEATS
PRICE, COST, OPENING, CONTRACT = prior.PRICE, prior.COST, prior.OPENING, prior.CONTRACT
InvalidAction = prior.InvalidAction


class Rules(prior.Rules):
    def __init__(self, seed):
        super().__init__(seed)
        self.queues.update(expiry=defaultdict(list), deposits=defaultdict(list))
        self.ends = [0] * 3
        self.discounts = [0] * 3
        self.heat = adstock.Adstock(np.zeros(3), 0.55)
        self.batches = {}
        self.campaigns = []
        self.rosters = []
        self.layouts = []

    def view(self, actor):
        obs = super().view(actor)
        obs["peer_through_day"] = self.ends.copy()
        return obs

    def seat_distribution(self, rng, total, day):
        weekend = day % 7 in (0, 6)
        shares = np.asarray(self.terms["neighborhood"]) * (
            [0.8, 1.15, 1.1] if weekend else [1.15, 1, 0.95]
        )
        site = rng.multinomial(total, shares / shares.sum())
        lunch = np.clip(
            np.array([0.68, 0.45, 0.38])
            + self.terms["shift"]
            + rng.uniform(-0.13, 0.13, 3),
            0.12,
            0.88,
        )
        midday = rng.binomial(site, lunch)
        return np.column_stack((midday, site - midday)).tolist()

    def open_day(self, day):
        if day == 1:
            self.terms = self.draw(
                "market",
                lambda r: dict(
                    scale=float(r.uniform(0.60, 1.45)),
                    mix=r.dirichlet([2] * 3).tolist(),
                    weak=bool(r.random() < 0.4),
                    neighborhood=r.dirichlet([6] * 3).tolist(),
                    shift=r.uniform(-0.13, 0.13, 3).tolist(),
                    mobility=float(r.uniform(0.24, 0.82)),
                ),
            )
            self.cycle = macro.BusinessCycle(
                ((0, "weak" if self.terms["weak"] else "normal"),)
            )
        total = self.draw("daily-seats", lambda r: int(r.integers(107, 189)))
        layout = self.draw(
            "service-capacity", lambda r: self.seat_distribution(r, total, day)
        )
        self.layouts.append(layout)
        self.book = pooled_reservations.PooledReservationBook(
            {(j, t): n for j, row in enumerate(layout) for t, n in enumerate(row)}
        )
        self.report = dict(
            free_seats=[sum(v) for v in layout],
            seat_sessions=layout,
            visits=[0] * 3,
            refunds=0,
            repeat_orders=0,
            sold=0,
            payout_fen=0,
            kitchen_fen=0,
            cross_store_fen=0,
            batches=[],
        )
        self.changed = set()
        self.operate_peers(day)

    def operate_peers(self, day):
        if day <= ROUNDS:
            signals, starts, durations, fees, discounts = self.draw(
                "peer-board",
                lambda r: (
                    r.uniform(8, 55, 3).tolist(),
                    r.random(3).tolist(),
                    r.integers(2, 6, 3).tolist(),
                    r.integers(55000, 135001, 3).tolist(),
                    r.uniform(0.07, 0.22, 3).tolist(),
                ),
            )
            # All three competitors see category activity, including other merchants' sales.
            if day > 1:
                category = MEALS.index(self.batches[day - 1]["meal"])
                signals[category] += 0.35 * self.last["sold"]
            self.heat.decay()
            self.heat.add(np.asarray(signals))
            for m, account in enumerate(self.competitors):
                if (
                    self.ends[m] < day
                    and starts[m] < min(0.9, 0.12 + self.heat.values[m] / 160)
                    and account.spend(fees[m], "campaign")
                ):
                    self.ends[m] = day + durations[m] - 1
                    self.discounts[m] = round(PRICE[m] * discounts[m])
                    self.campaigns.append([day, m, self.ends[m], fees[m]])
        self.peers = [
            p - (self.discounts[m] if self.ends[m] >= day else 0)
            for m, p in enumerate(PRICE)
        ]

    def trade(self, venue, day):
        if venue == "opening":
            self.open_day(day)
            return
        j, m = self.store, self.meal
        self.memory.decay()
        self.memory.add(1 + log(1 + self.spend / 120), group=j)
        visits = self.draw(
            "attention",
            lambda r: int(
                r.poisson(
                    (85 + 38 * self.memory.values[j] + 80 * log(1 + self.spend / 120))
                    * self.terms["scale"]
                )
            ),
        )
        fit = (0.60 + 2.3 * self.terms["mix"][m]) * (1.35 if m == j else 0.82)
        if m == 2:
            fit *= (1.24 if day % 7 in (5, 6, 0) else 0.68) * (
                0.73 if self.terms["weak"] else 1
            )
        interest = log(
            0.56
            * fit
            * (1.17 if self.content == "menu" else 1)
            * (1.18 if self.network else 1)
        ) + (1 - self.price / PRICE[m]) * (
            4.2 if self.cycle.state_at(0) == "weak" else 3.1
        )
        promo = self.ends[m] >= day

        def sales(r):
            book = stock_limited_choice.StockLimitedChoice(
                {"us": self.limit, "peer": 105 if promo else 80}
            )
            menu = [
                demand.Offer("us", "us", 0, interest),
                demand.Offer(
                    "peer",
                    "peer",
                    0,
                    log((0.85 if promo else 0.68) * PRICE[m] / self.peers[m]),
                ),
            ]
            return book.clear(
                menu, demand.DemandRules(), size=visits, can_wait=False, rng=r
            )[0].get("us", 0)

        self.issue(day, self.draw("orders", sales))

    def issue(self, day, n):
        j, m = self.store, self.meal
        self.report["sold"] = n
        self.sold += n
        self.backlog[j] += n
        self.batches[day] = dict(
            issue_day=day,
            store=STORES[j],
            meal=MEALS[m],
            network=self.network,
            price_yuan=self.price,
            content=self.content,
            media_fen=self.spend * 100,
            sold=n,
            requests=0,
            redeemed=0,
            by_store=[0] * 3,
            requested_sessions=[[0, 0] for _ in STORES],
            served_sessions=[[0, 0] for _ in STORES],
            full_refunds=0,
            expired_refunds=0,
            cross_store_fen=0,
            repeat_orders=0,
            invoiced_fen=0,
            received_fen=0,
            kitchen_fen=0,
        )
        self.changed.add(day)
        key = self.draw("diner-roster", lambda r: int(r.integers(2**53)))
        self.rosters.append([day, n, key])
        u = np.random.Generator(np.random.PCG64(key)).random((n, 8))
        arrival = (
            0.51
            + 0.21 * (m == j)
            + 0.10 * (self.content == "visit")
            + 0.10 * self.terms["mix"][m]
        )
        if m == 2:
            arrival *= min(
                1, 0.47 + 0.85 * self.terms["mix"][m] + 0.13 * (day % 7 in (5, 6, 0))
            )
        parties = defaultdict(list)
        expired = 0
        lags = 1 + np.searchsorted((0.34, 0.56, 0.86), u[:, 1])
        for lag, (
            attend,
            _,
            shift,
            nearby,
            neighbor,
            travel,
            loyal,
            repeat_shift,
        ) in zip(lags, u):
            if attend >= arrival:
                expired += 1
                continue
            lag = int(lag)
            t = int(shift > (0.82, 0.36, 0.20)[m])
            other = (j + (1 if neighbor < 0.5 else 2)) % 3
            # Every buyer accepts the named outlet; mobile parties can also use a second site.
            mobile = travel < self.terms["mobility"] * (0.72 if m == 2 else 1)
            choices = ((other, j) if nearby < 0.47 else (j, other)) if mobile else (j,)
            parties[lag].append((t, choices, loyal, int(repeat_shift > 0.60)))
        for lag, group in parties.items():
            self.queues["visits"][day + lag].append((day, group))
        self.queues["expiry"][day + 5].append((day, expired))

    def book_party(self, store, shift, seats):
        key = (store, shift)
        return self.book.available(key) >= seats and self.book.reserve_interval(
            self.book.select(key, seats)
        )

    def resolve(self, queue, lot, day):
        start, data = lot
        row = self.batches[start]
        self.changed.add(start)
        j = STORES.index(row["store"])
        m = MEALS.index(row["meal"])
        if queue == "deposits":
            invoice = self.account.invoices[data]
            assert invoice.due == day
            row["received_fen"] += invoice.amount
            return
        if queue == "expiry":
            row["expired_refunds"] += data
            self.backlog[j] -= data
            self.refunds += data
            self.report["refunds"] += data
            return
        if queue == "repeat":
            n = 0
            for (site, t), count in data.items():
                n += self.serve((site, t), count, 1)
            self.again += n
            self.report["repeat_orders"] += n
            row["repeat_orders"] += n
            self.bill(start, day, queue, n, 3900, 1700)
            return
        count = len(data)
        self.backlog[j] -= count
        row["requests"] += count
        used = cross = 0
        follow = defaultdict(int)
        for t, preferences, loyal, return_time in data:
            choices = preferences if row["network"] else (j,)
            # clear_ranked_offers tries only outlets accepted by this party at this sitting.
            row["requested_sessions"][choices[0]][t] += 1
            hit = ranked_checkout.clear_ranked_offers(
                [(len(choices) - i, site) for i, site in enumerate(choices)],
                lambda offer: self.book_party(offer[1], t, SEATS[m]),
            )
            if hit is None:
                continue
            site = hit[1]
            used += 1
            cross += int(site != j)
            self.report["visits"][site] += 1
            row["by_store"][site] += 1
            row["served_sessions"][site][t] += 1
            if loyal < 0.12 + 0.18 * (row["content"] == "occasion") + 0.09 * (
                m == site
            ):
                follow[site, return_time] += 1
        if follow:
            self.queues["repeat"][day + 3].append((start, follow))
        fee = cross * 1600
        self.account.charge_due(fee, "cross_store")
        row["cross_store_fen"] += fee
        self.report["cross_store_fen"] += fee
        row["redeemed"] += used
        row["full_refunds"] += count - used
        self.used += used
        self.refunds += count - used
        self.report["refunds"] += count - used
        self.bill(start, day, queue, used, row["price_yuan"] * 96, COST[m] * 100)

    def bill(self, start, day, kind, n, net, cost):
        if not n:
            return
        ref = f"{start}/{day}/{kind}"
        if not self.account.reserve(ref, 0, settlement_lag=2):
            raise RuntimeError("invalid batch invoice")
        self.account.invoice(ref, amount=n * net, expense=0, category="receipts")
        self.account.charge_due(n * cost, "kitchen")
        self.queues["deposits"][self.account.invoices[ref].due].append((start, ref))
        self.payout += n * net
        self.food += n * cost
        self.report["payout_fen"] += n * net
        self.report["kitchen_fen"] += n * cost
        self.batches[start]["invoiced_fen"] += n * net
        self.batches[start]["kitchen_fen"] += n * cost

    def end_day(self, day):
        self.report["batches"] = [self.batches[i] for i in sorted(self.changed)]
        super().end_day(day)
        if day == ROUNDS + CLEARING_ROUNDS:
            rows = list(self.batches.values())
            assert (
                sum(r["received_fen"] for r in rows)
                == self.account.remitted
                == self.payout
            )
            self.finished["batches"] = rows


@lru_cache(maxsize=1)
def definition():
    digest = sha256(Path(__file__).read_bytes())
    for mod in (
        prior,
        adstock,
        calendar_market,
        demand,
        macro,
        operating_account,
        pooled_reservations,
        ranked_checkout,
        sampling,
        stock_limited_choice,
        world,
    ):
        digest.update(Path(mod.__file__).read_bytes())
    end = ROUNDS + CLEARING_ROUNDS
    return calendar_market.CalendarDefinition(
        "dining",
        VERSION,
        (1,) * ROUNDS,
        CLEARING_ROUNDS,
        ("opening", "sell"),
        ("visits", "repeat", "expiry", "deposits"),
        digest.hexdigest(),
        phases=(
            ("opening", end),
            ("visits", end),
            ("repeat", end),
            ("expiry", end),
            ("deposits", end),
            ("sell", ROUNDS),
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
