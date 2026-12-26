"""Recover phones from private owners, inspect, honour quotes and sell to merchants."""

from base64 import b64decode, b64encode
from collections import defaultdict
from copy import deepcopy
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np

from marketing_sim import (
    adstock,
    auction,
    calendar_market,
    contact_history,
    macro,
    operating_account,
    pay_as_bid,
    pooled_reservations,
    ranked_checkout,
    receivables,
    reservations,
    sampling,
    supply,
    world,
)

VERSION = "1.0.0"
ROUNDS = OPERATING_DAYS = 28
CLEARING_ROUNDS = 10
END = ROUNDS + CLEARING_ROUNDS
KEYS = ("desk1", "desk2", "visit1", "visit2", "mail1", "mail2")
TAGS = ("direct", "clear", "review", "missing")
HANDOFF = np.array([12, 12, 32, 32, 20, 20])
PRICES = np.array([[1270, 970, 400], [2490, 1880, 810]])
COUNTS = np.array([540, 360, 660, 440, 960, 640])
FUNDS = (6200000, 4800000, 7200000)
FIXED = 460000
LIMIT = 2**53 - 1
SKU = [str(i) for i in range(18)]
PRODUCTS = {k: supply.SupplySKU("lab", delivery_resource="merchant") for k in SKU}
PLAN = supply.SupplyPeriod({"merchant": 1000000})
# Per-owner identity and stable traits. Claims and indicative checks can be wrong.
(
    ID,
    CELL,
    GRADE,
    LOSS,
    CLAIM,
    BELIEF,
    SIGN,
    PATIENCE,
    BASE,
    CONTACT,
    TAG,
    REST,
    ORDER,
    EST,
    PRICE,
    FIRM,
    PURCHASED,
) = range(17)


class InvalidAction(ValueError):
    pass


def valid_amount(x):
    return type(x) is int and 0 <= x <= LIMIT


def plan(action, cash):
    if type(action) is not dict or action.keys() - set(KEYS):
        raise InvalidAction("unknown source")
    offers = np.zeros((6, 4, 3), dtype=np.int64)
    limits = np.full(6, LIMIT)
    spend, samples = [], []
    for i, key in enumerate(KEYS):
        row = action.get(key, {})
        if type(row) is not dict or row.keys() - set(TAGS) - {"budget", "checks", "limit"}:
            raise InvalidAction("unknown instruction")
        numbers = [row.get(k, d) for k, d in (("budget", 0), ("checks", 0), ("limit", LIMIT))]
        if not all(map(valid_amount, numbers)):
            raise InvalidAction("expected nonnegative integer")
        spend.append(numbers[0])
        samples.append(numbers[1])
        limits[i] = numbers[2]
        for t, k in enumerate(TAGS):
            price = row.get(k, row.get("direct"))
            if price is None:
                continue
            if type(price) is not list or len(price) != 3 or not all(map(valid_amount, price)):
                raise InvalidAction("expected floor, A extra, B extra")
            floor, a, b = price
            if floor + max(a, b) > LIMIT:
                raise InvalidAction("quote exceeds integer precision")
            offers[i, t] = floor + a, floor + b, floor
    if (sum(spend) + 9 * sum(samples)) * 100 > cash:
        raise InvalidAction("marketing authorization exceeds available funds")
    return offers, limits, spend, samples


def calendar(seed):
    r = sampling.stream(seed, "sourcing")
    changes = macro.BusinessCycle.markov(
        seed, range(2, END + 1), stay_normal=0.87, stay_weak=0.73
    ).changes
    scale = r.uniform(0.96, 1.04, 2)
    coverage = r.uniform(0.28, 0.48, 6)
    quality = r.uniform(0.055, 0.5, 6)
    interest = r.uniform(0.9, 1.15, 6)
    days = []
    event = int(r.integers(6, 20))
    for d in range(1, END + 1):
        reset = r.random(6) < 0.17
        quality[reset] = r.uniform(0.02, 0.68, 6)[reset]
        interest[reset] = r.uniform(0.64, 1.39, 6)[reset]
        scale = np.clip(0.79 * scale + 0.21 + r.normal(0, 0.033, 2), 0.84, 1.14)
        n = r.poisson(COUNTS * interest * (1.21 if d % 7 in (0, 6) else 0.94))
        days.append(
            dict(
                count=n.tolist(),
                scale=scale.tolist(),
                risk=quality.tolist(),
                price=r.integers(5, 12, 6).tolist(),
                seats=(np.array([900, 740, 1050]) * r.uniform(0.80, 1.12, 3)).astype(int).tolist(),
                demand=r.uniform(0.66, 1.26, (2, 3)).tolist(),
                buyers=r.uniform(0.96, 1.05, (2, 3)).tolist(),
            )
        )
    return dict(cycle=changes, days=days, coverage=coverage.tolist(), event=event)


class Rules:
    calendar_conditions = None

    def __init__(self, seed):
        self.seed = seed
        self.day = 1
        self.accounts = [operating_account.OperatingAccount(c * 100) for c in FUNDS]
        self.account = self.accounts[0]
        self.account.spend(FIXED * 100, "fixed")
        self.queues = {"confirmation": defaultdict(list)}
        self.trust = adstock.Adstock(np.zeros(6), 0.76)
        self.flow = np.zeros((3, 6), dtype=int)
        self.holdings = np.zeros((3, 6), dtype=int)
        self.peer_price = np.zeros((2, 6, 3), dtype=int)
        self.waiting = np.empty((0, 17), dtype=np.int64)
        self.stock = self.waiting.copy()
        self.inventory = supply.SupplyState({"lab": 0}, {}, {}, next_period=1)
        self.totals = np.zeros((6, 13), dtype=np.int64)
        self.batch = np.zeros(((ROUNDS + 1) * 24, 13), dtype=np.int64)
        self.previous = np.zeros_like(self.batch)
        self.arrivals = []
        self.gross = self.fee = 0
        self.last = {}
        self.finished = None

    def initialize_calendar(self, opening):
        self.data = opening.get("phone/calendar", lambda: calendar(self.seed))
        self.cycle = macro.BusinessCycle(tuple((d, v) for d, v in self.data["cycle"]))
        self.days = self.data["days"]
        self.book = pooled_reservations.PooledReservationBook(
            {(j, d): row["seats"][j] for d, row in enumerate(self.days, 1) for j in range(3)}
        )
        self.queues["inspection"] = self.book.pending
        self.peer_price[:] = self.index(1)[np.arange(6) % 2] * 0.86
        self.cursor = 0
        n = sum(sum(row["count"]) for row in self.days[:ROUNDS])
        self.contact = contact_history.ContactHistory(
            np.zeros(n),
            np.zeros(n, dtype=int),
            np.full((3, n), -1, dtype=np.int8),
            np.full((2, n), -1, dtype=np.int8),
        )

    def index(self, d):
        row = self.days[d - 1]
        weak = self.cycle.state_at(d) == "weak"
        return np.rint(PRICES * np.array(row["scale"])[:, None] * (0.956 if weak else 1)).astype(int)

    def lag(self, d):
        return 3 if self.data["event"] <= d < self.data["event"] + 6 else 2

    def view(self, actor):
        if actor != "operator" or self.day > ROUNDS:
            raise ValueError("no opening")
        d = self.day
        row = self.days[d - 1]
        a = self.account
        return dict(
            round=d,
            rounds=ROUNDS,
            available_yuan=a.available // 100,
            held_fen=a.held,
            receivable_fen=a.receivable,
            stock=self.holdings[0].tolist(),
            inspection_slots=[self.book.available((0, d + n)) for n in (1, 2, 3)],
            wholesale=self.index(d).tolist(),
            remittance_days=[self.lag(t) for t in range(d, d + 3)],
            channels={
                k: dict(
                    contact_yuan=row["price"][i],
                    positions=row["count"][i] * 6 // 10,
                    peer_yuan=self.peer_price[:, i].tolist(),
                )
                for i, k in enumerate(KEYS)
            },
            receipt=deepcopy(self.last),
            remitted_fen=a.remitted,
        )

    def begin(self, action):
        self.offer, self.limit, self.spend, self.samples = plan(action, self.account.available)

    def draw(self, key, fn):
        return self.calendar_conditions.get(key, fn)

    def peers(self):
        # Closed purchases and the firm's own stock, not future arrival quality.
        prices = []
        mark = self.index(self.day)[np.arange(6) % 2]
        for j in (1, 2):
            pressure = np.clip((90 - self.flow[j]) / 180 - self.holdings[j] / 395, -1.0, 1.0)
            premium = (np.arange(6) // 2 == (0 if j == 1 else 2)) * 0.035
            funds = min(1, self.accounts[j].available / 90000000)
            ratio = 0.84 + premium + 0.052 * pressure - 0.08 * (1 - funds)
            prices.append(
                np.rint(mark * ratio[:, None] * (1 if j == 1 else [1, 0.993, 1.06])).astype(int).tolist()
            )
        return prices

    def new_owners(self, day, row):
        cells = np.repeat(np.arange(6), row["count"])
        n = len(cells)
        # Store the entire draw, not a seed. Byte columns preserve paired potential outcomes.
        raw = self.draw(
            "owners", lambda: b64encode(sampling.stream(self.seed, "owners", day).bytes(n * 16)).decode()
        )
        x = np.frombuffer(b64decode(raw), dtype=np.uint8).reshape(n, 16).astype(np.int64)
        risk = np.array(row["risk"])[cells]
        age = (x[:, 0] + x[:, 1]) // 2
        repair = x[:, 2] < risk * 256
        wear = age + repair * 28 + (x[:, 3] - 128) // 4
        g = (wear > 114).astype(int) + (wear > 183)
        loss = repair | (x[:, 4] < 14)
        belief = np.maximum(0, g - ((x[:, 5] < 51) & (g > 0)))
        claim = np.maximum(0, belief - ((x[:, 6] < 78) & (belief > 0)))
        uncertain = x[:, 7] < np.where(loss, 209, 38)
        signal = np.where(x[:, 8] < 22, 3, 1 + uncertain)
        p = np.zeros((n, 17), dtype=np.int64)
        p[:, ID] = np.arange(self.cursor, self.cursor + n)
        self.cursor += n
        p[:, CELL], p[:, GRADE], p[:, LOSS], p[:, CLAIM], p[:, BELIEF] = cells, g, loss, claim, belief
        p[:, SIGN], p[:, PATIENCE], p[:, BASE], p[:, REST] = signal, x[:, 9], x[:, 10], x[:, 11]
        # Exposure, promotion rank, sampling consent and independent quote tastes.
        return p, x[:, 12:]

    def acquire(self, d, row):
        p, u = self.new_owners(d, row)
        c = p[:, CELL]
        n = len(p)
        visible = np.zeros((n, 3), dtype=bool)
        sampled = np.zeros(n, dtype=bool)
        remaining = 600 if d < ROUNDS else 0
        start = 0
        for i, size in enumerate(row["count"]):
            price = row["price"][i]
            budget = [self.spend[i]] + [
                min(int(size * price * (0.28 if j == 1 else 0.33)), a.available // 100)
                for j, a in enumerate(self.accounts[1:], 1)
            ]
            awards = auction.clear_bid_pool(size * 6 // 10, price, [(price, b) for b in budget])
            ids = np.arange(start, start + size)
            order = ids[np.argsort(u[ids, 0], kind="stable")]
            cursor = 0
            for j, (count, cost) in enumerate(awards):
                if not self.accounts[j].spend(cost * 100, "promotion"):
                    raise RuntimeError("unfunded campaign")
                organic = self.data["coverage"][i] if j == 0 else 0.38
                visible[ids, j] = u[ids, j + 1] < organic * 256
                visible[order[cursor : cursor + count], j] = True
                cursor += count
            own = ids[visible[ids, 0]]
            self.contact.record(d, i // 2, i % 2, p[own, ID], np.ones(len(own)))
            eligible = own[p[own, PATIENCE] > 35]
            selected = eligible[np.argsort(p[eligible, REST], kind="stable")][
                : min(remaining, self.samples[i])
            ]
            sampled[selected] = True
            remaining -= len(selected)
            self.panel[i, :5] = awards[0][0], len(own), len(eligible), len(selected), 0
            start += size
        if not self.account.spend(int(sampled.sum()) * 900, "checks"):
            raise RuntimeError("unfunded checks")
        visible[sampled, 0] = False
        p[sampled, TAG] = p[sampled, SIGN]
        p[:, CONTACT] = visible @ np.array([1, 2, 4])
        if len(self.waiting):
            old = self.waiting
            previous = self.contact.recent_topic(
                d, 0, old[:, ID], lookback=1
            ) | self.contact.recent_topic(d, 1, old[:, ID], lookback=1)
            old[previous, CONTACT] |= 1
            p = np.vstack((p, old))
        return p, sampled

    def choose(self, p, d, sampled):
        c = p[:, CELL]
        tags = p[:, TAG]
        n = len(p)
        mask = (p[:, CONTACT, None] & np.array([1, 2, 4])) != 0
        # Day-specific idiosyncratic tastes. Slot zero belongs to the independent operator.
        raw = self.draw(
            "preferences",
            lambda: b64encode(sampling.stream(self.seed, "offers", d).bytes(n * 4)).decode(),
        )
        tastes = np.frombuffer(b64decode(raw), dtype=np.uint8).reshape(n, 4)
        idx = np.arange(n)
        quotes = np.empty((n, 3, 3), dtype=np.int64)
        quotes[:, 0] = self.offer[c, tags]
        quotes[:, 1:] = self.peer_price[:, c].transpose(1, 0, 2)
        visible = mask & (quotes.max(axis=2) > 0)
        belief = p[:, BELIEF]
        pivot = self.index(d)[c % 2, belief].astype(float)
        perceived = quotes[idx, :, belief]
        safety = 0.025 + 0.10 * (p[:, PATIENCE] / 255)
        expected = perceived * (1 - safety[:, None]) + quotes[:, :, 2] * safety[:, None]
        # The owner sees the actual estimate for the declaration before agreeing.
        expected = np.minimum(expected, quotes[idx, :, p[:, CLAIM]])
        worry = 0.062 * p[:, LOSS] + 0.043 * (p[:, CLAIM] != belief)
        outside = (0.825 + 0.21 * (p[:, BASE] / 255 - 0.5) - worry) * pivot
        preference = expected / pivot[:, None] + 0.17 * (tastes[:, :3].astype(float) / 255 - 0.5)
        preference[:, 0] -= 0.09 * self.trust.values[c]
        preference[:, 1] += 0.029 * (c < 2)
        preference[:, 2] += 0.022 * (c >= 4)
        preference[~visible] = -10.0
        scores = np.column_stack((preference, outside / pivot))
        scores[: len(sampled), 3] += sampled * 0.048
        # One attempt per buyer and room. Keep the same ranked alternatives on fallback.
        priority = np.argsort(tastes[:, 3], kind="stable")
        selected = np.full(n, -1)
        for attempt_number in range(3):
            if not len(priority):
                break
            ranked = ranked_checkout.RankedCheckout(scores[priority], np.arange(len(priority)))
            want = ranked.choices.copy()
            active = c[priority]
            constrained = np.flatnonzero(self.limit < len(priority))
            if len(constrained):
                ranked.clear(
                    [(int(self.limit[i]), (want == 0) & (active == i)) for i in constrained], [3]
                )
                self.panel[:, 12] += np.bincount(
                    active[(want == 0) & (ranked.choices == 3)], minlength=6
                )
            requests = []
            for j in range(3):
                rooms = [self.book.available((j, t)) for t in (d + 1, d + 2, d + 3)]
                attempt = ranked.choices == j
                requests.extend([(sum(rooms[1:]), attempt & (active >= 4)), (sum(rooms), attempt)])
            accepted = ranked.choices == 0
            ranked.clear(requests, [3])
            self.panel[:, 13] += np.bincount(active[accepted & (ranked.choices == 3)], minlength=6)
            # Only an infeasible request weight is saturated. No transaction price changes.
            requirements = []
            for j in range(3):
                cash = self.accounts[j].available // 100
                held = np.where(
                    ranked.choices == j, quotes[priority, j].max(axis=1) + HANDOFF[active] + 33, 0
                )
                requirements.append((cash, np.minimum(held, cash + 1)))
            accepted = ranked.choices == 0
            ranked.clear(requirements, [3])
            self.panel[:, 14] += np.bincount(active[accepted & (ranked.choices == 3)], minlength=6)
            refused = ranked.choices != want
            for j in range(3):
                won = priority[ranked.choices == j]
                if not len(won):
                    continue
                selected[won] = j
                p[won, FIRM] = j
                p[won, ORDER] = d
                p[won, PRICE] = quotes[won, j, p[won, GRADE]]
                p[won, EST] = quotes[won, j, p[won, CLAIM]]
                if not j:
                    self.limit -= np.bincount(c[won], minlength=6)
                self.book_jobs(j, d, p[won], quotes[won, j].max(axis=1))
            if attempt_number == 0:
                self.requests = np.bincount(active[want == 0], minlength=6)
            scores[priority[refused], want[refused]] = -10.0
            priority = priority[refused]
        fresh = selected[: len(sampled)] < 0
        wait = fresh & (
            sampled | ((p[: len(sampled), PATIENCE] > 164) & (p[: len(sampled), CONTACT] > 0))
        )
        self.waiting = p[: len(sampled)][wait].copy()
        self.panel[:, 4] = self.requests
        for tag in (1, 2, 3):
            was = p[: len(sampled), TAG] == tag
            self.panel[:, 4 + tag] = np.bincount(c[: len(sampled)][was], minlength=6)
            self.panel[:, 7 + tag] = np.bincount(c[: len(sampled)][was & wait], minlength=6)
        self.panel[:, 11] = np.bincount(c[selected == 0], minlength=6)
        self.lost = int(np.sum(sampled & ~fresh))
        self.assigned = np.bincount(selected + 1, minlength=4).tolist()

    def book_jobs(self, j, d, owners, maxima):
        c = owners[:, CELL]
        for posted in (True, False):
            idx = np.flatnonzero((c >= 4) == posted)
            for t in range(d + 1 + int(posted), d + 4):
                if not len(idx):
                    break
                n = min(len(idx), self.book.available((j, t)))
                if not n:
                    continue
                head, idx = idx[:n], idx[n:]
                cost = int((maxima[head] + HANDOFF[c[head]] + 33).sum()) * 100
                slot = self.book.select((j, t), n)
                ref = f"{d}-{j}-{len(self.book.assignments)}"
                payload = (ref, j, owners[head])
                if not self.book.reserve(
                    ref,
                    ref,
                    t,
                    slot,
                    payload,
                    authorize=lambda: self.accounts[j].reserve(ref, cost, settlement_lag=0),
                ):
                    raise RuntimeError("unfunded reservation")
            if len(idx):
                raise RuntimeError("appointment overflow")

    def post(self, p, column, amount=1):
        """Only public checks and payments booked to our original contract."""
        if len(p):
            offset = (p[:, ORDER] * 6 + p[:, CELL]) * 4 + p[:, TAG]
            self.batch[:, column] += np.bincount(
                offset, weights=np.broadcast_to(amount, len(p)), minlength=len(self.batch)
            ).astype(np.int64)

    def resolve(self, queue, job, d):
        ref, j, p = job
        account = self.accounts[j]
        account.release(ref)
        c = p[:, CELL]
        if queue == "inspection":
            fee = HANDOFF[c] + 15
            if not account.spend(int(fee.sum()) * 100, "intake"):
                raise RuntimeError("missing inspection funds")
            same = p[:, EST] == p[:, PRICE]
            if j == 0:
                for g in range(3):
                    self.post(p[p[:, GRADE] == g], g)
                self.post(p, 3, (~same).astype(int))
                self.post(p, 7, fee)
                self.post(p, 12, p[:, EST])
            if not same.all():
                changed = p[~same]
                hold = int(np.maximum(changed[:, PRICE] + 14, 18).sum()) * 100
                if not account.reserve(ref, hold, settlement_lag=0):
                    raise RuntimeError("confirmation is not funded")
                self.queues["confirmation"][d + 1].append((ref, j, changed))
            p = p[same]
        elif queue == "confirmation":
            current = self.index(d)[c % 2, p[:, GRADE]]
            minimum = current * (0.69 + 0.22 * p[:, BASE] / 255 - 0.1 * p[:, LOSS])
            accepts = (p[:, PRICE] >= p[:, EST]) | (p[:, PRICE] >= minimum)
            if not account.spend(int((~accepts).sum()) * 1800, "returned"):
                raise RuntimeError("missing return fee")
            if not j:
                self.post(p[~accepts], 4)
            p = p[accepts]
        if not len(p):
            return
        if not account.spend(int(p[:, PRICE].sum()) * 100, "purchase") or not account.spend(
            1400 * len(p), "shipping"
        ):
            raise RuntimeError("missing acquisition funds")
        self.flow[j] += np.bincount(p[:, CELL], minlength=6)
        p[:, PURCHASED] = d
        self.arrivals.append(p)
        if not j:
            self.post(p, 5)
            self.post(p, 6, p[:, PRICE])

    def resale(self, d):
        """Sum supply before allocating one pool of downstream buyers per resale class."""
        prepared = supply.prepare_supply(self.inventory, PRODUCTS, PLAN, period=d)
        p = self.stock
        delivered = {}
        row = self.days[d - 1]
        if len(p):
            current = self.index(d)
            c = p[:, CELL]
            owners = p[:, FIRM]
            age = d - p[:, PURCHASED]
            prices = np.zeros(len(p), dtype=np.int64)
            labels = (c % 2 * 3 + p[:, GRADE]) * 2 + p[:, LOSS]
            priority = self.draw(
                "order/wholesale",
                lambda: b64encode(sampling.stream(self.seed, "wholesale", d).bytes(len(p))).decode(),
            )
            order = np.frombuffer(b64decode(priority), dtype=np.uint8)
            weak = self.cycle.state_at(d) == "weak"
            for label in range(12):
                m, g = divmod(label // 2, 3)
                expired = (labels == label) & (age == 3)
                prices[expired] = (current[m, g] * (65 if label % 2 else 85) + 50) // 100
                ids = np.flatnonzero((labels == label) & (age < 3))
                if not len(ids):
                    continue
                liquid = current[m, g] * row["buyers"][m][g] * (0.76 if label % 2 else 1.08)
                demand = (
                    (365, 460, 238, 228, 315, 152)[label // 2]
                    * row["demand"][m][g]
                    * (0.84 if weak else 1)
                )
                if label % 2:
                    demand *= 0.47
                bids = [
                    (round(liquid * rate), round(demand * part), 1000000)
                    for rate, part in ((1.025, 0.41), (0.97, 0.43), (0.91, 0.23))
                ]
                ids = ids[np.lexsort((order[ids], -age[ids]))]
                start = 0
                for won, amount in pay_as_bid.clear_pay_as_bid(len(ids), 1, bids):
                    if won:
                        prices[ids[start : start + won]] = amount // won
                        start += won
            booked = prices > 0
            sku = owners * 6 + (c % 2) * 3 + p[:, GRADE]
            delivered = {SKU[i]: n for i, n in enumerate(np.bincount(sku[booked]).tolist()) if n}
            for j, a in enumerate(self.accounts):
                for closed in (True, False):
                    take = booked & (owners == j) & ((age == 3) == closed)
                    if not take.any():
                        continue
                    gross = int(prices[take].sum()) * 100
                    fee = (gross * 15 + 500) // 1000
                    ref = f"sale/{j}/{d}/{closed}"
                    if not a.reserve(ref, 0, settlement_lag=3 if closed else self.lag(d)):
                        raise RuntimeError("failed to record sale")
                    a.invoice(ref, amount=gross - fee, expense=0, category="sale")
                    if not j:
                        self.gross += gross
                        self.fee += fee
                        sold = p[take]
                        self.post(sold, 8)
                        self.post(sold, 9, prices[take])
                        self.post(sold, 10, sold[:, LOSS])
                        if closed:
                            self.post(sold, 11)
            self.stock = p[~booked]
        self.inventory, _ = supply.settle_supply(prepared, intents=delivered, delivered=delivered)
        if sum(self.inventory.on_hand.values()) != len(self.stock):
            raise RuntimeError("resale inventory mismatch")

    def trade(self, venue, period):
        if venue == "intake":
            quoted = self.draw("competition/quotes", self.peers)
            self.peer_price = np.array(quoted)
            self.flow.fill(0)
            self.panel = np.zeros((6, 15), dtype=np.int64)
            p, sampled = self.acquire(period, self.days[period - 1])
            self.choose(p, period, sampled)
        if venue == "resale":
            self.resale(period)

    def end_day(self, d):
        if self.arrivals:
            new = np.vstack(self.arrivals)
            sku = new[:, FIRM] * 6 + (new[:, CELL] % 2) * 3 + new[:, GRADE]
            self.inventory = replace(
                self.inventory,
                transit=tuple((d + 1, SKU[k], n) for k, n in enumerate(np.bincount(sku).tolist()) if n),
            )
            self.stock = np.vstack((self.stock, new))
            self.arrivals = []
        self.holdings = np.bincount(self.stock[:, FIRM] * 6 + self.stock[:, CELL], minlength=18).reshape(
            3, 6
        )
        totals = self.batch.reshape(-1, 6, 4, 13).sum(axis=(0, 2))
        delta = totals - self.totals
        self.totals = totals
        # Validate reconstructed state against a compact end-of-day receipt.
        audit = dict(
            orders=self.flow.tolist(),
            inventory=self.holdings.tolist(),
            exposure=[[a.available, a.held, a.receivable] for a in self.accounts],
            competitors=self.peer_price.tolist(),
            batches=sha256(self.batch.astype("<i8", copy=False).tobytes()).hexdigest(),
        )
        if self.draw("audit/daily", lambda: audit) != audit:
            raise RuntimeError("inconsistent closing receipt")
        self.trust.decay()
        self.trust.add((delta[:, 4] + 0.12 * delta[:, 3]) / (delta[:, 5] + delta[:, 4] + 25))
        if d <= ROUNDS:
            changed = self.batch - self.previous
            self.last = dict(
                day=d,
                panel=self.panel.tolist(),
                flow=delta.tolist(),
                lots=lines(changed),
                spent_fen={k: v for k, v in self.account.costs.items() if v},
            )
            self.previous[:] = self.batch
        self.day += 1
        if d == END:
            a = self.account
            gain = a.cash - FUNDS[0] * 100
            if (
                len(self.stock)
                or self.inventory.transit
                or any(self.queues.values())
                or any(v.held or v.receivable for v in self.accounts)
                or gain != self.gross - self.fee - sum(a.costs.values())
            ):
                raise RuntimeError("market has outstanding commitments")
            self.finished = dict(
                operating_rounds=ROUNDS,
                clearing_rounds=CLEARING_ROUNDS,
                operating_gain_fen=gain,
                gross_fen=self.gross,
                fee_fen=self.fee,
                spent_fen={k: v for k, v in a.costs.items() if v},
                remitted_fen=a.remitted,
                cash_fen=a.cash,
                flow=totals.tolist(),
                lots=lines(self.batch),
            )

    def close_window(self):
        pass


def lines(matrix):
    return [
        [int(i // 24), int(i // 4 % 6), int(i % 4), *matrix[i].tolist()]
        for i in np.flatnonzero(matrix.any(axis=1))
    ]


@lru_cache(maxsize=1)
def definition():
    digest = sha256(Path(__file__).read_bytes())
    for module in (
        adstock,
        auction,
        calendar_market,
        contact_history,
        macro,
        operating_account,
        pay_as_bid,
        pooled_reservations,
        ranked_checkout,
        receivables,
        reservations,
        sampling,
        supply,
        world,
    ):
        digest.update(Path(module.__file__).read_bytes())
    return calendar_market.CalendarDefinition(
        "phone-buyback",
        VERSION,
        (1,) * ROUNDS,
        CLEARING_ROUNDS,
        ("intake", "resale"),
        ("inspection", "confirmation"),
        digest.hexdigest(),
        phases=(("intake", ROUNDS), ("inspection", END), ("confirmation", END), ("resale", END)),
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
                raise InvalidAction("closed")
            plan(action, self.world.market.rules.account.available)
            self.world.step(self.world.next_slot, inputs=action)

    def finish(self):
        with self.world.market._lock:
            if self.world.market.period < ROUNDS:
                raise RuntimeError("unfinished")
            self.world.run()
            return dict(self.world.market.rules.finished)
