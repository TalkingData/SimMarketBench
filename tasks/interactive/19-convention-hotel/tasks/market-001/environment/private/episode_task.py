"""Exhibition district. Each binding offer and each sale draws on dated room pools."""

from collections import Counter
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np

from marketing_sim import (
    adstock,
    calendar_market,
    dated_demand,
    demand,
    macro,
    operating_account,
    pooled_reservations,
    receivables,
    reservation_options,
    reservations,
    routed_messages,
    sampling,
    stock_limited_choice,
    world,
)

VERSION = "1.0.0"
ROUNDS = OPERATING_DAYS = 24
CLEARING_ROUNDS = 3
NIGHTS = range(15, 25)
HOTELS = range(3)
ROOMS = (500, 440, 390)
LEASE = (325, 277, 358)
SERVICE = (95, 82, 108)
POSTED = (648, 568, 718)
EXISTING = (80, 80, 120, 100, 60, 50, 80, 110, 70, 50)
PROJECTS = 42
MAX_YUAN = 2**53 - 1


class InvalidAction(ValueError):
    pass


def opening(seed):
    rng = sampling.stream(seed, "exhibition-neighbourhood")
    cycle = macro.BusinessCycle.markov(
        seed,
        (5, 9, 13, 17, 21),
        initial="weak" if rng.random() < 0.28 else "normal",
        stay_normal=0.83,
        stay_weak=0.61,
    )
    reports, projects = {}, []
    for d in (1, 5, 9, 13, 17, 21):
        reports[str(d)] = round(rng.normal(86 if cycle.state_at(d - 1) == "weak" else 100, 6))
    fair = rng.uniform(0.76, 1.24, 2)
    pace = np.array([0.68, 0.91, 1.30, 1.26, 0.82, 0.60, 0.95, 1.37, 1.27, 0.84])
    heat = pace * fair.repeat(5) * rng.uniform(0.86, 1.14, 10)
    # Each room shopper seeks a single night. They enter the common market once.
    arrivals = np.zeros((ROUNDS, 10), dtype=int)
    for i, night in enumerate(NIGHTS):
        delay = night - np.arange(1, night + 1)
        w = 0.48 + np.exp(-delay / 4) * rng.uniform(0.7, 3.0)
        arrivals[:night, i] = rng.multinomial(round(760 * heat[i]), w / w.sum())
    for i in range(PROJECTS):
        length = int(rng.choice([2, 3, 4], p=[0.45, 0.4, 0.15]))
        first = int(rng.integers(15, 26 - length))
        start = max(1, first - int(rng.integers(5, 18)))
        close = min(first - 1, start + int(rng.integers(4, 8)))
        ready = min(close, start + int(rng.integers(1, 5)))
        quantity = int(rng.integers(34, 117))
        rooms = rng.uniform(0.64, 1.0, length) * quantity
        rooms[0] *= 0.84
        interest = rng.uniform(0.62, 1.04)
        cap = int(rng.integers(412, 736))
        requests = list(map(round, rooms))
        projects.append(
            {
                "id": f"G{i + 1:02d}",
                "start": start,
                "close": close,
                "first": first,
                "rooms": requests,
                "kind": str(rng.choice(["organizer", "exhibitor", "training"])),
                "target": round(cap * rng.uniform(0.62, 0.97)),
                "cap": cap,
                "ready": ready,
                "review": int(rng.choice([1, 1, 1, 2])),
                "deposit": int(rng.choice([35, 58, 93, 140, 194, 320])),
                "interested": float(interest),
                "registrations": rng.random(ROUNDS).tolist(),
                "travel": rng.uniform(-56, 74, 3).tolist(),
                "split": int(rng.integers(55, 307)),
                "other": int(rng.integers(604, 867)),
                "list_day": first - int(rng.integers(1, 6)),
                "bluff": int(rng.integers(0, 80)),
                "slack": int(rng.integers(5, 36)),
                "peer_spread": rng.integers(-85, 88, 2).tolist(),
            }
        )

    for p in projects:
        p.update(
            requested_deposit=round(p["deposit"] * rng.uniform(0.55, 1.07)),
            estimate=p["ready"] + int(rng.choice([-1, 0, 0, 0, 1])),
            requires_hold=bool(rng.random() < 0.47),
        )

    # Some delegates can arrange their own stay outside the three hotels once
    # their dates are confirmed. The organiser must still pay the release charge.
    for p in projects:
        p.update(
            alternate=round(0.50 * p["cap"] + rng.uniform(125, 235)),
            opens=p["first"] - int(rng.integers(1, 6)),
        )
        if p["kind"] == "organizer":
            p["list_day"] = p["first"] - int(rng.integers(1, 3))
        if p["kind"] == "training":
            p["split"] += 116
    return {
        "projects": projects,
        "arrivals": arrivals.tolist(),
        "heat": heat.tolist(),
        "cycle": cycle.changes,
        "reports": reports,
        "rivals": rng.integers(-45, 46, (2, 10)).tolist(),
    }


def valid_int(n, lo=0, hi=MAX_YUAN):
    return type(n) is int and lo <= n <= hi


class Rules:
    calendar_conditions = None

    def __init__(self, seed):
        self.seed, self.day = seed, 1
        self.hotels = [operating_account.OperatingAccount(250_000_000) for _ in HOTELS]
        self.accounts = self.hotels.copy()
        self.book = pooled_reservations.PooledReservationBook(
            {(j, n): ROOMS[j] for n in NIGHTS for j in HOTELS}
        )
        self.messages = routed_messages.RoutedMessages()
        self.queues = {"arrivals": self.book.pending, "review": self.messages.pending}
        self.offers, self.signed, self.reviewed = {}, {}, set()
        self.authorized = set()
        self.rates = [[rate] * 10 for rate in POSTED]
        self.pickup = [[0] * 10 for _ in HOTELS]
        self.replies, self.last, self.anchors = {}, {}, {}
        self.registration = adstock.Adstock(np.zeros(PROJECTS), 0.64)
        self.lost = adstock.Adstock(np.zeros(3), 0.69)
        self.ledger = [
            Counter(
                dict.fromkeys(
                    (
                        "retail",
                        "group",
                        "retail_fen",
                        "group_fen",
                        "prepaid_fen",
                        "credit_fen",
                        "refund_fen",
                        "fee_fen",
                        "signed",
                        "released",
                        "pickup",
                        "channel_fen",
                        "service_fen",
                    ),
                    0,
                )
            )
            for _ in HOTELS
        ]
        self.used = [[0] * 10 for _ in HOTELS]
        self.final = None

    def initialize_calendar(self, initial):
        self.city = initial.get("hotels/opening", lambda: opening(self.seed))
        self.cycle = macro.BusinessCycle(tuple(map(tuple, self.city["cycle"])))
        self.cases = {p["id"]: p for p in self.city["projects"]}
        self.demand = dated_demand.DatedDemand(
            {k: (p["start"], p["close"]) for k, p in self.cases.items()}
        )
        self.wallets = {}
        for k, p in self.cases.items():
            self.wallets[k] = operating_account.OperatingAccount(
                sum(p["rooms"]) * p["deposit"] * 100
            )
            self.wallets[k].advance(1)
            self.accounts.append(self.wallets[k])
        for j in HOTELS:
            for n, count in zip(NIGHTS, EXISTING):
                q = round(count * (1.0, 0.875, 0.775)[j])
                self._reserve(j, n, q, "prior", (540, 498, 637)[j])

    def view(self, actor):
        if actor != "operator" or self.day > ROUNDS:
            raise ValueError("no open sales day")
        d = self.day
        requests = []
        for k, p in self.cases.items():
            if not self.demand.eligible(k, d):
                continue
            public = {key: p[key] for key in ("id", "kind", "first", "rooms", "target", "close")}
            public.update(
                opened=p["start"], held=self.offers.get((0, k)), reply=self.replies.get(k)
            )
            requests.append(public)
        board = []
        for n in NIGHTS:
            if n < d:
                continue
            held = signed = 0
            for (j, k), offer in self.offers.items():
                i = n - self.cases[k]["first"]
                if j == 0 and 0 <= i < len(offer["rooms"]):
                    if k in self.signed:
                        signed += offer["rooms"][i]
                    else:
                        held += offer["rooms"][i]
            free = self.book.available((0, n))
            board.append(
                {
                    "night": n,
                    "free": free,
                    "quoted": held,
                    "signed": signed,
                    "sold": ROOMS[0] - free - held - signed,
                    "rate": self.rates[0][n - 15],
                    "peers": [v[n - 15] for v in self.rates[1:]],
                }
            )
        issued = 1 + 4 * ((d - 1) // 4)
        return deepcopy(
            {
                "round": d,
                "rounds": ROUNDS,
                "board": board,
                "inquiries": requests,
                "bulletin": {"issued": issued, "index": self.city["reports"][str(issued)]},
                "receipt": self.last,
            }
        )

    def validate(self, a):
        if type(a) is not dict or a.keys() - {"offers", "rates"}:
            raise InvalidAction("expected only offers and rates")
        rates, quotes = a.get("rates", {}), a.get("offers", [])
        if type(rates) is not dict or type(quotes) is not list:
            raise InvalidAction("expected rates object and offers array")
        if any(k not in {str(n) for n in NIGHTS} or not valid_int(v, 1) for k, v in rates.items()):
            raise InvalidAction("night outside the stay calendar or invalid price")
        seen = set()
        for q in quotes:
            if type(q) is not dict or q.keys() != {
                "id",
                "firm",
                "rooms",
                "rate",
                "until",
                "release",
                "deposit",
                "fee",
            }:
                raise InvalidAction("incomplete or unknown quote field")
            k = q["id"]
            if (
                type(k) is not str
                or k not in self.cases
                or k in seen
                or type(q["firm"]) is not bool
            ):
                raise InvalidAction("invalid buyer, duplicate offer or invalid firm flag")
            seen.add(k)
            p = self.cases[k]
            rooms = q["rooms"]
            if (
                type(rooms) is not list
                or len(rooms) != len(p["rooms"])
                or any(not valid_int(x, 0, y) for x, y in zip(rooms, p["rooms"]))
                or not any(rooms)
            ):
                raise InvalidAction("room quantities do not match the inquiry")
            if not (
                valid_int(q["rate"], 1)
                and valid_int(q["deposit"], 0, q["rate"])
                and valid_int(q["fee"], 0, q["deposit"])
            ):
                raise InvalidAction("expected fee <= deposit <= rate")
            if not (
                valid_int(q["until"], p["start"], p["close"])
                and valid_int(q["release"], q["until"], p["first"] - 1)
            ):
                raise InvalidAction(
                    f"offers[{k}] 的 until 须为 {p['start']}–{p['close']} 的整数，"
                    f"release 须为整数且满足 until ≤ release < {p['first']}"
                )

    def begin(self, a):
        self.validate(a)
        self.action = a
        self.events, self.incoming = [], {}
        self.before = self.ledger[0].copy()

    def event(self, project, status, **extra):
        self.events.append(dict(id=project, status=status, **extra))

    def _reserve(self, j, night, count, key, rate, credit=0, *, option=None):
        order = j, night, key
        payload = (j, night, count, key, rate, credit)
        if option is None:
            section = self.book.select((j, night), count)
            ok = self.book.reserve(order, order, night, section, payload, authorize=lambda: True)
        else:
            ok = self.book.exercise(option, order, order, night, payload, authorize=lambda: True)
        if not ok:
            raise RuntimeError("duplicate room claim")

    def _send(self, j, q):
        k = q["id"]
        d = self.day
        p = self.cases[k]
        if not self.demand.eligible(k, d) or d > q["until"]:
            if j:
                raise RuntimeError("rival bidding outside the procurement window")
            self.event(k, "closed")
            return
        if (j, k) in self.offers:
            if j:
                raise RuntimeError("duplicate competing quote")
            self.event(k, "binding")
            return
        if q["firm"]:
            slots = {}
            for i, u in enumerate(q["rooms"]):
                if u:
                    n = p["first"] + i
                    slots[n] = self.book.select((j, n), u)
                    if slots[n] is None:
                        if j:
                            raise RuntimeError("infeasible competitor commitment")
                        self.event(k, "unavailable", night=n)
                        return
            for n, slot in slots.items():
                if not self.book.hold((j, k, n), slot, q):
                    raise RuntimeError("overlapping room holds")
            self.offers[j, k] = q
            # Some procurement mandates require a signature on the actual
            # rates and dates. Vendor eligibility alone cannot renew a lapsed offer.
            if p["requires_hold"]:
                self.messages.send(
                    k, j, "sign", (j, d), {j}, q["rate"], period=d, due=d + 1, deadline=q["until"]
                )
            else:
                self.authorized.add((j, k))
        self.incoming[j, k] = q
        # Procurement reviews a supplier once. A comparison number is only usable
        # when the hotel can cover a substantial part of the group's dates.
        feasible = (
            sum(q["rooms"]) >= 0.55 * sum(p["rooms"])
            and q["rate"] <= p["cap"] + 95
            and q["deposit"] * sum(q["rooms"]) <= 1.65 * p["deposit"] * sum(p["rooms"])
        )
        if feasible:
            self.anchors[j, k] = min(q["rate"], self.anchors.get((j, k), q["rate"]))
        if (j, k) not in self.reviewed and feasible:
            self.messages.send(
                k, j, "desk", j, {j}, q["rate"], period=d, due=d + p["review"], deadline=p["close"]
            )
        if not j:
            self.event(k, "held" if q["firm"] else "sent")

    def _drop(self, j, k):
        q = self.offers.pop((j, k))
        self.authorized.discard((j, k))
        for i, u in enumerate(q["rooms"]):
            if u:
                self.book.release((j, k, self.cases[k]["first"] + i))

    def peers(self):
        d = self.day
        plans = []
        for j in (1, 2):
            rates = self.rates[j].copy()
            for n in NIGHTS:
                if n < d:
                    continue
                i = n - 15
                fill = 1 - self.book.available((j, n)) / ROOMS[j]
                level = self.city["heat"][i] - 1
                rates[i] = round(
                    POSTED[j]
                    + self.city["rivals"][j - 1][i]
                    + 170 * level
                    + 220 * (fill - 0.42)
                    + min(65, self.pickup[j][i] * 2)
                    + 0.13 * (min(920, self.rates[0][i]) - 648)
                    - 12 * min(5, self.lost.values[j])
                )
            quotes = []
            free = {n: self.book.available((j, n)) for n in NIGHTS}
            for k, p in self.cases.items():
                if (
                    not self.demand.eligible(k, d)
                    or (j, k) in self.offers
                    or (d == p["start"] and p["peer_spread"][j - 1] > 10)
                ):
                    continue
                n = p["first"]
                qty = [min(u, free[n + i]) for i, u in enumerate(p["rooms"])]
                if sum(qty) < 0.58 * sum(p["rooms"]):
                    continue
                price = round(
                    0.68 * np.mean(rates[n - 15 : n - 15 + len(qty)])
                    + (79, 63)[j - 1]
                    + p["peer_spread"][j - 1]
                    - 8 * min(5, d - p["start"])
                )
                until = min(d + 2, p["close"])
                price = max((108, 65)[j - 1], price)
                q = {
                    "id": k,
                    "rooms": qty,
                    "rate": price,
                    "firm": True,
                    "until": until,
                    "release": max(until, n - (2 if j == 1 else 4)),
                    "deposit": (108, 65)[j - 1],
                    "fee": (42, 21)[j - 1],
                }
                quotes.append(q)
                for i, u in enumerate(qty):
                    free[n + i] -= u
            plans.append([rates, quotes])
        return plans

    def _cost(self, p, j, q):
        k = p["id"]
        total = sum(p["rooms"])
        covered = sum(q["rooms"])
        if covered * q["deposit"] * 100 > self.wallets[k].available:
            return float("inf")
        margin = max(0, p["list_day"] - q["release"])
        flexible = 0.48 - 0.35 * p["interested"]
        per = q["rate"] + p["travel"][j] + 0.08 * q["deposit"] + flexible * q["fee"] + 23 * margin
        prior = self.anchors.get((j, k), q["rate"])
        per += 0.74 * max(0, q["rate"] - prior)
        return (covered * per + (total - covered) * (p["other"] + p["split"])) / total

    def negotiate(self):
        d = self.day
        weak = self.cycle.state_at(d) == "weak"
        self.lost.decay()
        self.registration.decay()
        for k, p in self.cases.items():
            if p["start"] > d or d >= p["first"]:
                continue
            progress = p["registrations"][d - 1] * p["interested"] * (0.72 if weak else 1.0)
            self.registration.add(progress, group=int(k[1:]) - 1)
            if not self.demand.eligible(k, d):
                continue
            approved = {
                j: self._cost(p, j, self.offers[j, k])
                for j in HOTELS
                if (j, k) in self.authorized and (j, k) in self.reviewed
            }
            cap = p["cap"] - (38 if weak else 0)
            best = min(approved, key=approved.get, default=None)
            if best is not None and d >= p["ready"] and approved[best] <= cap:
                self.sign(k, best)
                continue
            proposal = self.incoming.get((0, k), self.offers.get((0, k)))
            if proposal and d < p["close"]:
                rival = min([cost for j, cost in approved.items() if j] + [cap])
                # A reported comparison may omit non-price terms or refer to a tentative supplier.
                anchor = round(min(cap, rival) - p["travel"][0] - p["slack"])
                if (0, k) not in self.anchors:
                    reply = {"status": "terms"}
                elif p["requires_hold"] and not proposal["firm"]:
                    reply = {"status": "firm"}
                else:
                    reply = {
                        "status": "counter",
                        "rate": max(1, anchor - p["bluff"]),
                        "deposit": p["requested_deposit"],
                        "list_day": p["list_day"],
                        "review_by": min(p["close"], max(d + 1, p["estimate"])),
                    }
                self.replies[k] = reply
                revise = (
                    proposal["firm"] and self._cost(p, 0, proposal) > min(cap, rival) + p["slack"]
                )
                if revise:
                    self._drop(0, k)
                self.event(k, "revise" if revise else "reply", reply=reply)
            if d >= p["close"]:
                self.event(k, "expired")
                self.demand.fulfill((k,))

    def expire_quotes(self):
        for j, k in list(self.offers):
            if k not in self.signed and self.offers[j, k]["until"] <= self.day:
                self._drop(j, k)
                if not j:
                    self.event(k, "released")

    def sign(self, k, j):
        q = self.offers[j, k]
        self.demand.fulfill((k,))
        self.signed[k] = j
        self.authorized.remove((j, k))
        total = sum(q["rooms"])
        deposit = q["deposit"] * total * 100
        if not self.wallets[k].reserve(k, deposit, settlement_lag=0):
            raise RuntimeError("unfunded contract")
        self.ledger[j].update(signed=total, prepaid_fen=deposit)
        for h in HOTELS:
            if h != j and (h, k) in self.offers:
                self._drop(h, k)
                self.lost.add(1.0, group=h)
        if not j:
            self.event(k, "signed", offer=q)
        else:
            self.event(k, "elsewhere")

    def settle_lists(self):
        for k, j in list(self.signed.items()):
            p, q = self.cases[k], self.offers[j, k]
            if q["release"] != self.day:
                continue
            pulse = self.registration.values[int(k[1:]) - 1]
            fraction = min(
                1.0,
                max(
                    0.28,
                    0.68 * p["interested"]
                    + 0.21 * pulse
                    + 0.11
                    - 0.05 * max(0, p["list_day"] - self.day),
                ),
            )
            if self.day >= p["opens"]:
                # A confirmed delegate compares the total cost of switching:
                # an outside room plus the release charge on the unused bed.
                n = p["first"] - 15
                index = sum(self.rates[1][n : n + len(q["rooms"])]) / len(q["rooms"])
                outside = p["alternate"] + 0.24 * (index - 585)
                gain = q["rate"] - q["fee"] - outside
                switch = max(0, min(0.58, gain / 165))
                fraction *= 1 - switch
            final = [min(u, round(x * fraction)) for u, x in zip(q["rooms"], p["rooms"])]
            for i, (u, actual) in enumerate(zip(q["rooms"], final)):
                if not u:
                    continue
                n = p["first"] + i
                right = (j, k, n)
                if actual != u:
                    self.book.release(right)
                if actual:
                    self._reserve(
                        j,
                        n,
                        actual,
                        k,
                        q["rate"],
                        q["deposit"],
                        option=right if u == actual else None,
                    )
            credit = sum(final) * q["deposit"] * 100
            unused = sum(q["rooms"]) - sum(final)
            fee = unused * q["fee"] * 100
            refund = unused * (q["deposit"] - q["fee"]) * 100
            self.wallets[k].invoice(k, amount=0, expense=credit + fee, category="deposit")
            self.income(j, "advance/" + k, credit + fee, 0)
            self.ledger[j].update(
                released=unused, credit_fen=credit, refund_fen=refund, fee_fen=fee
            )
            if not j:
                self.event(
                    k, "confirmed", rooms=final, credit_fen=credit, refund_fen=refund, fee_fen=fee
                )
            del self.signed[k], self.offers[j, k]

    def income(self, j, ref, amount, lag):
        wallet = self.hotels[j]
        wallet.reserve(ref, 0, settlement_lag=lag)
        wallet.invoice(ref, amount=amount, expense=0, category="stay")

    def resolve(self, queue, item, day):
        if queue == "review":
            k, j, receiver, *_ = item
            if receiver == "sign":
                if (j, k) in self.offers and self.demand.eligible(k, day):
                    self.authorized.add((j, k))
                return
            self.reviewed.add((j, k))
            if j == 0 and self.demand.eligible(k, day):
                self.event(k, "reviewed")
            return
        j, n, qty, key, rate, credit = item
        group = key.startswith("G")
        label = "group" if group else "retail"
        gross = rate * qty * 100
        charge = (2 if group else 11) * rate * qty
        cost = qty * SERVICE[j] * 100
        self.hotels[j].charge_due(charge, "channel")
        self.hotels[j].charge_due(cost, "service")
        self.income(j, f"{key}/{n}", gross - credit * qty * 100, 3 if group else 2)
        self.ledger[j].update(
            {label: qty, label + "_fen": gross, "channel_fen": charge, "service_fen": cost}
        )
        self.used[j][n - 15] += qty

    def retail(self):
        d = self.day
        self.pickup = [[0] * 10 for _ in HOTELS]
        for i, n in enumerate(NIGHTS):
            if n < d:
                continue
            count = self.city["arrivals"][d - 1][i]
            weak = self.cycle.state_at(d) == "weak"
            if weak:
                count = round(count * 0.79)
            cap = {str(j): self.book.available((j, n)) for j in HOTELS}
            options = [
                demand.Offer(
                    str(j),
                    str(j),
                    self.rates[j][i],
                    fit=(1.22, 1.24, 2.18)[j]
                    + (self.city["heat"][i] - 1) * 0.87
                    + (660 if not weak else 553) * 0.0064,
                )
                for j in HOTELS
            ]

            def purchases(cap=cap, options=options, count=count, n=n):
                sold, _ = stock_limited_choice.StockLimitedChoice(cap).clear(
                    options,
                    demand.DemandRules(price_sensitivity=0.0064, exit_weight=3.2),
                    size=count,
                    can_wait=False,
                    rng=sampling.stream(self.seed, "single", d, n),
                )
                return sold

            sold = self.calendar_conditions.get(f"retail/{n}", purchases)
            if (
                sold.keys() - cap.keys()
                or any(not valid_int(v, 0, cap[k]) for k, v in sold.items())
                or sum(sold.values()) > count
            ):
                raise RuntimeError("invalid single-night allocation")
            for j in HOTELS:
                amount = sold.get(str(j), 0)
                if amount:
                    self._reserve(j, n, amount, f"cash{d}", self.rates[j][i])
                    self.pickup[j][i] = amount
                    self.ledger[j]["pickup"] += amount

    def trade(self, venue, d):
        if venue == "offers":
            rivals = self.calendar_conditions.get("peers/offers", self.peers)
            if len(rivals) != 2:
                raise RuntimeError("incomplete rival plans")
            for j, (rates, quotes) in enumerate(rivals, 1):
                if (
                    len(rates) != 10
                    or not all(valid_int(v, 1) for v in rates)
                    or any(not q["firm"] for q in quotes)
                ):
                    raise RuntimeError("invalid rival plan")
                self.validate({"offers": quotes})
                self.rates[j] = rates
                for q in quotes:
                    self._send(j, q)
            for n, price in self.action.get("rates", {}).items():
                if int(n) >= d:
                    self.rates[0][int(n) - 15] = price
            for q in self.action.get("offers", []):
                self._send(0, q)
            self.negotiate()
        elif venue == "sales":
            self.retail()
            self.expire_quotes()
            self.settle_lists()
        else:
            for j in HOTELS:
                cost = ROOMS[j] * LEASE[j] * 1000
                self.hotels[j].charge_due(cost, "lease")
                self.ledger[j]["lease_fen"] = cost

    def end_day(self, d):
        self.day = d + 1
        if d <= ROUNDS:
            self.last = {
                "day": d,
                "actions": self.events,
                "pickup": self.pickup[0],
                "stayed": self.used[0][d - 15] if d >= 15 else 0,
                "booked_fen": self.ledger[0]["retail_fen"]
                - self.before["retail_fen"]
                + self.ledger[0]["group_fen"]
                - self.before["group_fen"],
                "cash_fen": self.hotels[0].cash,
                "receivable_fen": self.hotels[0].receivable,
            }
        if d == ROUNDS + CLEARING_ROUNDS:
            if (
                self.book.options
                or self.authorized
                or self.signed
                or self.offers
                or any(self.queues.values())
                or any(a.held for a in self.accounts)
                or len(self.demand.completed) != len(self.cases)
            ):
                raise RuntimeError("unresolved room commitments")
            for j, h in enumerate(self.hotels):
                row = self.ledger[j]
                net = (
                    row["group_fen"]
                    + row["retail_fen"]
                    + row["fee_fen"]
                    - row["channel_fen"]
                    - row["service_fen"]
                    - row["lease_fen"]
                )
                if (
                    h.receivable
                    or h.cash - 250_000_000 != net
                    or row["signed"] != row["released"] + row["group"]
                    or row["prepaid_fen"] != row["credit_fen"] + row["refund_fen"] + row["fee_fen"]
                    or any(
                        q + self.book.available((j, n)) != ROOMS[j]
                        for n, q in zip(NIGHTS, self.used[j])
                    )
                ):
                    raise RuntimeError("unbalanced hotel ledger")
                row["operating_gain_fen"] = net
            self.final = dict(
                self.ledger[0],
                occupied=self.used[0],
                operating_rounds=ROUNDS,
                clearing_rounds=CLEARING_ROUNDS,
            )

    def close_window(self):
        pass


@lru_cache(maxsize=1)
def definition():
    digest = sha256(Path(__file__).read_bytes())
    for module in (
        adstock,
        calendar_market,
        dated_demand,
        demand,
        macro,
        operating_account,
        pooled_reservations,
        receivables,
        reservation_options,
        reservations,
        routed_messages,
        sampling,
        stock_limited_choice,
        world,
    ):
        digest.update(Path(module.__file__).read_bytes())
    return calendar_market.CalendarDefinition(
        "convention-hotel",
        VERSION,
        (1,) * ROUNDS,
        CLEARING_ROUNDS,
        ("offers", "sales", "lease"),
        ("arrivals", "review"),
        digest.hexdigest(),
        phases=(
            ("review", ROUNDS),
            ("offers", ROUNDS),
            ("sales", ROUNDS),
            ("arrivals", ROUNDS),
            ("lease", 1),
        ),
    )


class Session:
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported version")
        self.world = world.build_world(
            definition(), seed=seed, checkpoint=checkpoint, calendar_factory=Rules
        )
        self.definition_hash = sha256(
            bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()
        ).hexdigest()

    def observe(self):
        return self.world.view("operator")

    def step(self, action):
        with self.world.market._lock:
            if self.world.market.period >= ROUNDS:
                raise InvalidAction("sales closed")
            self.world.market.rules.validate(action)
            self.world.step(self.world.next_slot, inputs=action)

    def finish(self):
        with self.world.market._lock:
            if self.world.market.period < ROUNDS:
                raise RuntimeError("unfinished sales")
            self.world.run()
            return deepcopy(self.world.market.rules.final)
