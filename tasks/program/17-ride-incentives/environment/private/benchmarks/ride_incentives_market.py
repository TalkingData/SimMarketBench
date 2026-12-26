"""Paired city ride markets. Driver IDs survive dispatch, cancellations and empty moves."""

import base64
import zlib
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from json import loads
from pathlib import Path

import numpy as np

from marketing_sim import adstock, calendar_market, macro, operating_account, ranked_checkout
from marketing_sim import receivables, retail_orders, sampling, world

VERSION = "1.0.0"
ROUNDS, CLEARING_ROUNDS, OPERATING_DAYS = 14, 2, 14
CLEARING_PERIOD_UNIT = "day"
ZONES = ("residential", "business", "hub")
SLOTS = ("morning", "midday", "evening")
DRIVERS, PANEL = 6000, 4000  # One dispatch opportunity per driver in each measured window.
OPENING, FARE, DRIVER_BASE, SERVICE = 30_000_000, 3200, 2400, 100
PROJECT_FEE, LAG = 88_000, 2
MAX_INT = 2**53 - 1
# Typical origin demand and trip destinations vary with the commute direction.
TRAVEL = np.array(((1.42, 0.72, 1.01), (0.74, 1.10, 0.94), (0.77, 1.45, 1.03)))
OD = np.array(
    (
        ((0.17, 0.64, 0.19), (0.38, 0.41, 0.21), (0.27, 0.49, 0.24)),
        ((0.37, 0.38, 0.25), (0.34, 0.44, 0.22), (0.35, 0.36, 0.29)),
        ((0.37, 0.36, 0.27), (0.63, 0.19, 0.18), (0.54, 0.24, 0.22)),
    )
)
WEEKEND_TRAVEL = np.array(((0.78, 0.60, 1.00), (1.10, 0.91, 1.35), (1.00, 0.95, 1.22)))
WEEKEND_OD = np.array(
    (
        ((0.25, 0.34, 0.41), (0.33, 0.27, 0.40), (0.47, 0.35, 0.18)),
        ((0.27, 0.38, 0.35), (0.36, 0.31, 0.33), (0.43, 0.33, 0.24)),
        ((0.31, 0.32, 0.37), (0.49, 0.24, 0.27), (0.55, 0.27, 0.18)),
    )
)

RIDER_ROWS = np.repeat(np.arange(3), PANEL)
N = len(RIDER_ROWS)
TARIFF = dict(
    fare_fen=FARE,
    driver_base_fen=DRIVER_BASE,
    service_cost_fen=SERVICE,
    daily_project_fee_fen=PROJECT_FEE,
    settlement_lag_days=LAG,
)


class InvalidAction(ValueError):
    pass


def tape(seed, day, slot):
    # The checkpoint contains the whole independent generator state. Recorded play never
    # needs the market seed or redraws a named stream, including the opening history.
    return sampling.stream(seed, "city-dispatch-v1", day, slot).bit_generator.state


def read_tape(payload):
    generator = np.random.PCG64(0)
    generator.state = payload
    rng = np.random.Generator(generator)
    values = rng.integers(65536, size=8 * N + 7 * DRIVERS + 6, dtype="<u2") / 65536.0
    return values[: 8 * N].reshape(8, N), values[8 * N : -6].reshape(7, DRIVERS), values[-6:]


def packed(array):
    return base64.b64encode(zlib.compress(array.tobytes(), 1)).decode("ascii")


def unpacked(encoded, dtype):
    return np.frombuffer(zlib.decompress(base64.b64decode(encoded)), dtype=dtype)


def decode_dispatch(row):
    """Expand a single trusted window (zero-based driver and local passenger IDs)."""
    result = dict(row)
    states = unpacked(result.pop("state_u16"), "<u2")
    for key, shift in (("start", 0), ("end", 2), ("app", 4), ("previous_app", 6)):
        result[key] = (((states >> shift) & 3).astype(int) - int(key.endswith("app"))).tolist()
    for key, shift in (("paired", 8), ("redeemed_coupon", 9), ("redeemed_award", 10)):
        result[key] = ((states >> shift) & 1).tolist()
    matched = unpacked(result.pop("match_i16"), "<i2")
    result["matched_rider"] = matched.tolist()
    result["rider"] = np.where((states & (1 << 11)) != 0, matched, -1).tolist()
    result["request_app"] = unpacked(result.pop("request_i8"), "i1").tolist()
    return result


def verify_log(conditions, key, value):
    if conditions.get(key, lambda: value) != value:
        raise ValueError(f"replayed {key} differs from executed dispatch")


def named(board):
    return [
        dict(zone=zone, slot=slot, **board[s][z])
        for s, slot in enumerate(SLOTS)
        for z, zone in enumerate(ZONES)
    ]


def invited(zones, priority, counts):
    # Each contact reaches one member in the funded area, in the app's delivery order.
    scores = np.broadcast_to([0, 1], (len(zones), 2))
    queue = ranked_checkout.RankedCheckout(scores, np.argsort(priority, kind="stable"))
    queue.clear([(int(count), zones == z) for z, count in enumerate(counts)], (0,))
    return queue.choices.astype(bool)


class Books:
    """An independent city with its own drivers, passengers, competitor and publicity budget."""

    def __init__(self, opening):
        self.home = np.array(opening["driver_home"])
        self.location = self.home.copy()
        self.affinity = np.array(opening["driver_affinity"])
        self.membership = np.array(opening["driver_membership"])  # 0/1 exclusive, 2 multi-app.
        self.loyal = np.array(opening["passenger_affinity"])
        self.mobility = np.array(opening["mobility"])
        self.response = np.array(opening["response"])
        self.driver_response = np.array(opening["driver_response"])
        self.switch_cost = np.array(opening["driver_switch_cost_fen"])
        self.demand = np.array(opening["demand"])
        self.fare_threshold = np.array(opening["fare_threshold_fen"])
        self.notices = np.array(opening["notices"])
        self.errands = np.array(opening["errands"])
        self.rival_focus = np.array(opening["rival_focus"])
        self.rival_purse = opening["rival_allowance_fen"]
        self.previous_app = np.full(DRIVERS, -1)
        self.earning = np.zeros((2, DRIVERS))
        self.experiences = [
            [
                (adstock.Adstock(np.zeros(N), 0.56), adstock.Adstock(np.zeros(N), 0.56))
                for _ in SLOTS
            ]
            for _ in range(2)
        ]
        self.prior = np.zeros((2, 3, 3, 3), dtype=int)  # app, shift, area, req/online/done.
        self.total = 0

    def rival_terms(self):
        terms = np.zeros((3, 3, 4), dtype=int)
        for s in range(3):
            for z in range(3):
                target = self.rival_focus[s, z]
                req, supply, done = self.prior[1, s, z]
                leakage = int(req - done > 160)
                terms[s, z] = (
                    100 + 80 * target + 100 * int(supply >= req) + 40 * leakage,
                    480 + 160 * target,
                    100 + 90 * target + 160 * int(req > supply) + 40 * leakage,
                    480 + 160 * target,
                )
        # The competing campaign reserves all nine announced tranches at opening.
        weights = {
            (s, z, i): int(terms[s, z, i] * terms[s, z, i + 1])
            for s in range(3)
            for z in range(3)
            for i in (0, 2)
        }
        if sum(weights.values()) > self.rival_purse:
            funded = sampling.apportion(weights, self.rival_purse, offset=0.5)
            for (s, z, i), cover in funded.items():
                terms[s, z, i + 1] = cover // terms[s, z, i]
                if terms[s, z, i + 1] == 0:
                    terms[s, z, i] = 0
        return terms

    def driver_weights(self, bonus, eligible, draws):
        # After an idle or lost shift drivers revise expected earnings on that app.
        base = np.stack((self.affinity, 1 / self.affinity))
        attend = np.exp(np.clip(self.earning / 3000, -0.6, 0.8))
        offers = bonus[:, self.location] * eligible
        lift = self.driver_response[self.location] * (
            1 - np.exp(-np.maximum(offers - self.switch_cost, 0) / 132.0)
        )
        weights = (base * 0.80 + lift) * attend
        weights[0, self.membership == 1] = 0
        weights[1, self.membership == 0] = 0
        return weights

    def reposition(self, s, day, next_terms, shock, driver, start, paired):
        """Choose the next zone for unoccupied drivers after loaded trips arrive."""
        # Next-window evidence and posted awards can attract idle cars across the city.
        # A matched cancellation has already consumed this window's dispatch opportunity.
        ns = (s + 1) % 3
        density = (self.prior[:, ns, :, 0] + 480) / (self.prior[:, ns, :, 1] + 480)
        # Drivers see approximate activity on the apps they use, with a shared local reporting error.
        heat = np.round(np.clip(density * (0.88 + 0.24 * shock[3:]), 0.5, 2.3) * 4) / 4
        promised = (
            1200
            * -np.expm1(-next_terms[:, :, 2] / 1200.0)
            * np.minimum(1, next_terms[:, :, 3] / 1400)
        )
        upcoming = WEEKEND_TRAVEL if (day + int(ns == 0)) % 7 in (6, 0) else TRAVEL
        by_app = heat + promised / 550 + upcoming[ns] * 0.30
        rating = np.vstack((by_app, np.maximum(by_app[0], by_app[1])))
        target = ((start + 1 + (driver[3] > 0.5)) % 3).astype(int)
        willing = (
            driver[4]
            < np.clip(
                0.14 + 0.33 * (rating[self.membership, target] - rating[self.membership, start]),
                0.02,
                0.85,
            )
            * self.mobility
        )
        desired = np.where(~paired & willing, target, self.location)
        if s == 2:
            desired = np.where(~paired & (driver[5] < 0.42), self.home, desired)
        return desired

    def clear(self, s, day, draws, terms, next_terms, weak):
        rider, driver, shock = draws
        start = self.location.copy()
        prev = self.previous_app.copy()
        prior = self.prior[:, s].copy()
        req_last, online_last = prior[:, :, 0], prior[:, :, 1]
        # Reachable drivers and passengers receive funded offers in a common, logged order.
        coupons = np.stack(
            [invited(RIDER_ROWS, rider[rank], terms[a, :, 1]) for a, rank in enumerate((0, 7))]
        )
        eligible = np.stack(
            [invited(start, driver[rank], terms[a, :, 3]) for a, rank in enumerate((0, 6))]
        )
        bonus = terms[:, :, 2]
        weights = self.driver_weights(bonus, eligible, driver)
        app = np.full(DRIVERS, -1)
        for a, ids in enumerate(
            retail_orders.matched_unit_choices(
                weights[0], weights[1, :, None], outside_weight=0.8, draws=driver[1]
            )
        ):
            app[ids] = a
        online = np.array([np.bincount(start[app == a], minlength=3) for a in range(2)])
        weekend = day % 7 in (6, 0)
        travel = WEEKEND_TRAVEL if weekend else TRAVEL
        od_weights = WEEKEND_OD if weekend else OD
        notice = self.notices[day, s]
        disrupted = notice == 1
        arrivals = notice == 2
        works = notice == 3
        available = rider[1] < np.minimum(
            0.96,
            self.demand[s, RIDER_ROWS]
            * travel[s, RIDER_ROWS]
            * (1 + 0.28 * disrupted + 0.22 * arrivals)[RIDER_ROWS]
            * (0.8 + 0.4 * shock[RIDER_ROWS])
            * (0.81 if weak else 1.0),
        )
        base = np.stack((self.loyal[s], 1 / self.loyal[s])) * self.errands[s]
        memory = np.exp(
            np.clip(
                [
                    kept.values - failed.values
                    for kept, failed in (app[s] for app in self.experiences)
                ],
                -1.0,
                1.0,
            )
        )
        wait = np.clip((req_last + 160) / (online_last + 160), 0.55, 2.4)
        offer = terms[:, :, 0][:, RIDER_ROWS] * coupons
        lift = self.response[s, RIDER_ROWS] * (
            1 - np.exp(-np.maximum(offer - self.fare_threshold[s, RIDER_ROWS], 0) / 108.0)
        )
        request_weights = (base + lift) * memory / wait[:, RIDER_ROWS] ** 0.55
        intents = retail_orders.matched_unit_choices(
            request_weights[0] * available,
            (request_weights[1] * available)[:, None],
            outside_weight=1.0,
            draws=rider[2],
        )
        # Common priority pairs riders to idle cars within the same app and origin.
        assigned = np.zeros(N, dtype=int)
        for a, ids in enumerate(intents):
            assigned[ids] = a + 1
        scores = np.eye(3, dtype=int)[assigned]
        match = ranked_checkout.RankedCheckout(scores, np.argsort(rider[3], kind="stable"))
        match.clear(
            [
                (int(online[a, z]), (assigned == a + 1) & (RIDER_ROWS == z))
                for a in range(2)
                for z in range(3)
            ],
            (0,),
        )
        ride = np.full(DRIVERS, -1)
        paired = np.zeros(DRIVERS, bool)
        destination = (
            (rider[5, None].T >= od_weights[s, RIDER_ROWS].cumsum(axis=1)).sum(axis=1).clip(0, 2)
        )
        counts = np.zeros(
            (2, 3, 7), dtype=int
        )  # requests, online, completed, cancel, wait sum, coupons, bonuses
        credited = np.zeros((2, DRIVERS))
        od = np.zeros((2, 3, 3), dtype=int)
        matched_rider = np.full(DRIVERS, -1)
        redeemed_coupon = np.zeros(DRIVERS, bool)
        redeemed_award = np.zeros(DRIVERS, bool)
        for a, requested in enumerate(intents):
            served = np.zeros(N, bool)
            for z in range(3):
                rids = match.priority[
                    (match.choices[match.priority] == a + 1) & (RIDER_ROWS[match.priority] == z)
                ]
                ids = np.flatnonzero((app == a) & (start == z))
                ids = ids[np.argsort(driver[2, ids], kind="stable")[: len(rids)]]
                nreq = int(np.count_nonzero(RIDER_ROWS[requested] == z))
                # Patience and approach times are separate from the physical capacity limit.
                eta = 2.0 + 4.5 * nreq / max(1, online[a, z]) + 3 * rider[6, rids] + 2.2 * works[z]
                keep = 4.0 + 18.0 * rider[4, rids] >= eta
                paired[ids] = True
                matched_rider[ids] = rids
                ids, kept = ids[keep], rids[keep]
                ride[ids] = kept
                self.location[ids] = destination[kept]
                served[kept] = True
                redeemed_coupon[ids] = offer[a, kept] > 0
                redeemed_award[ids] = eligible[a, ids] & (bonus[a, z] > 0)
                credited[a, ids] = DRIVER_BASE + bonus[a, z] * eligible[a, ids]
                od[a, z] = np.bincount(destination[kept], minlength=3)
                counts[a, z] = (
                    nreq,
                    online[a, z],
                    len(kept),
                    len(rids) - len(kept),
                    round(float(eta.sum())),
                    np.count_nonzero(coupons[a, kept] & (offer[a, kept] > 0)),
                    np.count_nonzero(eligible[a, ids]) if bonus[a, z] else 0,
                )
            good, bad = self.experiences[a][s]
            good.decay()
            bad.decay()
            good.add(0.56 * served)
            bad.add(0.19 * ((assigned == a + 1) & ~served))
        self.location = self.reposition(s, day, next_terms, shock, driver, start, paired)
        self.earning *= 0.55
        self.earning += np.where(app == np.arange(2)[:, None], (credited - 1250) * 0.55, 0.0)
        self.previous_app = np.where(app < 0, prev, app)
        self.prior[:, s] = counts[:, :, :3]
        self.total += int(counts[0, :, 2].sum())
        fees = counts[:, :, 5] * terms[:, :, 0] + counts[:, :, 6] * terms[:, :, 2]
        self.rival_purse -= int(fees[1].sum())
        assert self.rival_purse >= 0
        empty = (~paired) & (self.location != start)
        cells = []
        for z in range(3):
            req, on, done, canc, eta_sum, coupons_used, bonuses_used = map(int, counts[0, z])
            cells.append(
                dict(
                    requests=req,
                    online=on,
                    completed=done,
                    unmatched=req - done - canc,
                    cancelled=canc,
                    arrivals=int(od[0, :, z].sum()),
                    empty_departures=int(np.count_nonzero(empty & (start == z) & (app == 0))),
                    mean_pickup_minutes=round(eta_sum / (done + canc), 1) if done + canc else 0.0,
                    coupon_count=coupons_used,
                    bonus_count=bonuses_used,
                    coupon_cost_fen=coupons_used * int(terms[0, z, 0]),
                    bonus_cost_fen=bonuses_used * int(terms[0, z, 2]),
                )
            )
        # Indexed vectors refer to the same driver IDs across shifts; -1 means no app/rider.
        state = (
            start
            | (self.location << 2)
            | ((app + 1) << 4)
            | ((prev + 1) << 6)
            | (paired.astype(int) << 8)
            | (redeemed_coupon.astype(int) << 9)
            | (redeemed_award.astype(int) << 10)
            | ((ride >= 0).astype(int) << 11)
        )
        ledger = dict(
            state_u16=packed(state.astype("<u2")),
            match_i16=packed(matched_rider.astype("<i2")),
            request_i8=packed((assigned - 1).astype("i1")),
            od=od.tolist(),
            counts=counts.tolist(),
            rival_terms=terms[1].tolist(),
            costs_fen=fees.tolist(),
            rival_purse_fen=self.rival_purse,
        )
        return cells, ledger


NOTICE_NAMES = ("routine", "metro_service_change", "rail_arrivals", "roadworks")


def notice_calendar(seed):
    rng = sampling.stream(seed, "city-service-bulletins-v1")
    notices = np.zeros((ROUNDS + 1, 3, 3), int)
    for _ in range(10):
        day = int(rng.integers(1, ROUNDS + 1))
        s, z = rng.integers(0, 3, 2)
        notices[day : day + int(rng.integers(1, 4)), s, z] = int(rng.integers(1, 4))
    return notices.tolist()


class Rules:
    calendar_conditions = None

    def __init__(self, seed):
        self.seed = seed
        self.day = 1
        self.accounts = [operating_account.OperatingAccount(OPENING) for _ in range(4)]
        self.queues = {}
        self.receipt = None

    def opening(self):
        rng = sampling.stream(self.seed, "city-handover-v1")
        people = sampling.stream(self.seed, "city-passenger-panel-v1")
        return dict(
            fare_threshold_fen=(people.uniform(15, 130, (3, 3)) * people.uniform(0.42, 1.60))
            .astype(int)
            .tolist(),
            notices=notice_calendar(self.seed),
            driver_home=rng.choice(3, DRIVERS, p=(0.49, 0.30, 0.21)).tolist(),
            driver_membership=rng.choice(3, DRIVERS, p=(0.18, 0.20, 0.62)).tolist(),
            driver_affinity=np.exp(rng.uniform(-1.3, 1.3, DRIVERS)).round(4).tolist(),
            passenger_affinity=np.exp(people.uniform(-1.1, 1.1, (3, N))).round(4).tolist(),
            errands=people.uniform(0.19, 0.67, (3, N)).round(4).tolist(),
            mobility=rng.uniform(0.6, 1.0, DRIVERS).round(4).tolist(),
            demand=(rng.uniform(0.43, 0.99, (3, 3)) * people.uniform(0.42, 1.25)).round(4).tolist(),
            driver_switch_cost_fen=(people.uniform(14, 160, DRIVERS) * people.uniform(0.42, 1.55))
            .astype(int)
            .tolist(),
            response=(rng.uniform(2.3, 9.4, (3, 3)) * rng.uniform(0.39, 2.2)).round(4).tolist(),
            driver_response=(rng.uniform(3.2, 8.8, 3) * rng.uniform(0.47, 2.1)).round(4).tolist(),
            rival_focus=rng.integers(0, 3, (3, 3)).tolist(),
            rival_allowance_fen=int(rng.integers(11_600_000, 33_600_000)),
            cycle=[
                list(row)
                for row in macro.BusinessCycle.markov(
                    self.seed, range(1, ROUNDS + 1), stay_normal=0.83, stay_weak=0.59
                ).changes
            ],
            history=[tape(self.seed, 0, s) for s in range(3)],
        )

    def initialize_calendar(self, conditions):
        opening = conditions.get("handover", self.opening)
        self.cycle = macro.BusinessCycle(opening["cycle"])
        self.live = Books(opening)
        terms = np.stack((np.zeros((3, 3, 4), int), self.live.rival_terms()))
        self.cells = []
        history = {}
        for s, slot in enumerate(SLOTS):
            cells, history[slot] = self.live.clear(
                s, 0, read_tape(opening["history"][s]), terms[:, s], terms[:, (s + 1) % 3], False
            )
            self.cells.append(cells)
        self.live.total = 0
        self.natural = deepcopy(self.live)
        self.rival = [self.live.rival_terms(), self.natural.rival_terms()]
        verify_log(conditions, "handover_dispatch", history)
        verify_log(conditions, "opening_observation", self.view("operator"))

    def view(self, actor):
        if actor != "operator" or self.day > ROUNDS:
            raise ValueError("no open operating day")
        board = []
        for s, slot in enumerate(SLOTS):
            for z, zone in enumerate(ZONES):
                c, t = self.cells[s][z], self.rival[0][s, z]
                board.append(
                    dict(
                        zone=zone,
                        slot=slot,
                        notice=NOTICE_NAMES[self.live.notices[self.day, s, z]],
                        recent_requests=c["requests"],
                        recent_completed=c["completed"],
                        recent_online=c["online"],
                        recent_cancelled=c["cancelled"],
                        rival_coupon_fen=int(t[0]),
                        rival_bonus_fen=int(t[2]),
                    )
                )
        return dict(
            round=self.day,
            rounds=ROUNDS,
            available_fen=self.accounts[0].available,
            tariff=TARIFF.copy(),
            board=board,
            last_receipt=deepcopy(self.receipt),
        )

    def validate(self, action):
        if (
            type(action) != dict
            or action.keys() - {"offers"}
            or type(action.get("offers", [])) != list
        ):
            raise InvalidAction("expected an object with optional offers array")
        seen, cover = set(), 0
        for row in action.get("offers", []):
            if type(row) != dict or row.keys() - {
                "zone",
                "slot",
                "coupon_fen",
                "coupon_count",
                "bonus_fen",
                "bonus_count",
            }:
                raise InvalidAction("invalid offer fields")
            z, s = row.get("zone"), row.get("slot")
            if z not in ZONES or s not in SLOTS or (z, s) in seen:
                raise InvalidAction("unknown or duplicate zone/slot")
            seen.add((z, s))
            amounts = [
                row.get(k, 0) for k in ("coupon_fen", "coupon_count", "bonus_fen", "bonus_count")
            ]
            if any(type(v) != int or not 0 <= v <= MAX_INT for v in amounts) or amounts[0] > FARE:
                raise InvalidAction("invalid face amount or funded quantity")
            cover += amounts[0] * amounts[1] + amounts[2] * amounts[3]
        if cover > self.accounts[0].available:
            raise InvalidAction("published incentives exceed available cash")
        return cover

    def begin(self, action):
        cover = self.validate(action)
        self.terms = np.zeros((3, 3, 4), dtype=int)
        for row in action.get("offers", []):
            self.terms[SLOTS.index(row["slot"]), ZONES.index(row["zone"])] = [
                row.get(k, 0) for k in ("coupon_fen", "coupon_count", "bonus_fen", "bonus_count")
            ]
        self.slots = {}
        self.cells = []
        self.totals = np.zeros((4, 3), dtype=int)  # completed, coupon costs, driver awards
        for acct, hold in zip(self.accounts, (cover, 0, 0, 0)):
            assert acct.reserve(str(self.day), hold, settlement_lag=LAG)

    def trade(self, venue, day):
        s = SLOTS.index(venue)
        draws = read_tape(
            self.calendar_conditions.get("draws_" + venue, lambda: tape(self.seed, day, s))
        )
        weak = self.cycle.state_at(day) == "weak"
        entry = {}
        for k, (market, name) in enumerate(((self.live, "project"), (self.natural, "natural"))):
            terms = np.stack((self.terms if k == 0 else np.zeros_like(self.terms), self.rival[k]))
            next_terms = terms[:, (s + 1) % 3] if s < 2 else np.zeros_like(terms[:, 0])
            cells, book = market.clear(s, day, draws, terms[:, s], next_terms, weak)
            entry[name] = book
            if k == 0:
                self.cells.append(cells)
            counts = np.array(book["counts"])
            self.totals[[k, k + 2]] += np.stack(
                (
                    counts[:, :, 2].sum(axis=1),
                    (counts[:, :, 5] * terms[:, s, :, 0]).sum(axis=1),
                    (counts[:, :, 6] * terms[:, s, :, 2]).sum(axis=1),
                ),
                axis=1,
            )
        self.slots[venue] = entry

    def end_day(self, day):
        if day <= ROUNDS:
            for i, (account, (completed, coupons, bonuses)) in enumerate(
                zip(self.accounts, self.totals)
            ):
                # Passenger and driver payment clearing remits the platform's net fare T+2.
                account.invoice(
                    str(day),
                    amount=int(completed) * (FARE - DRIVER_BASE),
                    expense=0,
                    category="settlement",
                )
                account.charge_due(int(completed) * SERVICE, "service")
                account.charge_due(int(coupons), "coupon")
                account.charge_due(int(bonuses), "bonus")
                if i == 0:
                    account.charge_due(PROJECT_FEE, "project")
            self.rival = [self.live.rival_terms(), self.natural.rival_terms()]
            completed, coupons, bonuses = map(int, self.totals[0])
            self.receipt = dict(
                day=day,
                cells=named(self.cells),
                completed=completed,
                coupon_cost_fen=coupons,
                bonus_cost_fen=bonuses,
                service_cost_fen=completed * SERVICE,
                daily_project_fee_fen=PROJECT_FEE,
            )
        balances = {
            name: dict(
                cash_fen=a.cash,
                held_fen=a.held,
                receivable_fen=a.receivable,
                remitted_fen=a.remitted,
            )
            for name, a in zip(
                ("project", "natural", "project_rival", "natural_rival"), self.accounts
            )
        }
        if day <= ROUNDS:
            record = dict(day=day, slots=self.slots, accounts=balances, receipt=self.receipt)
            verify_log(self.calendar_conditions, "dispatch_book", record)
        else:
            verify_log(self.calendar_conditions, "clearing_book", dict(day=day, accounts=balances))
        self.day += 1
        if day == ROUNDS + CLEARING_ROUNDS:
            assert all(a.held == 0 and a.receivable == 0 for a in self.accounts)
            a, b = self.accounts[:2]
            self.finished = dict(
                operating_rounds=ROUNDS,
                clearing_rounds=CLEARING_ROUNDS,
                operating_gain_fen=a.cash - b.cash,
                completed=self.live.total,
                baseline_completed=self.natural.total,
                coupon_cost_fen=a.costs["coupon"],
                bonus_cost_fen=a.costs["bonus"],
                service_cost_fen=a.costs["service"],
                baseline_service_cost_fen=b.costs["service"],
                project_fee_fen=a.costs["project"],
                receipts_fen=a.remitted,
                baseline_receipts_fen=b.remitted,
            )

    def close_window(self):
        pass


@lru_cache(maxsize=1)
def definition():
    digest = sha256(Path(__file__).read_bytes())
    for module in (
        world,
        calendar_market,
        adstock,
        macro,
        operating_account,
        receivables,
        retail_orders,
        ranked_checkout,
        sampling,
    ):
        digest.update(Path(module.__file__).read_bytes())
    return calendar_market.CalendarDefinition(
        "ride_incentives_v1", VERSION, (1,) * ROUNDS, CLEARING_ROUNDS, SLOTS, (), digest.hexdigest()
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

    def judge_day(self, day, *, detail=False):
        """Expand only one committed operating day when an auditor needs individual trips."""
        if not 1 <= day <= ROUNDS:
            raise ValueError("expected an operating day")
        for event in self.world.checkpoint().events:
            if event.accepted and int(event.decision.slot) == day:
                return day_record(loads(dict(event.conditions)["dispatch_book"]), detail)
        raise ValueError("day has not settled yet")

    def judge_records(self, *, detail=False):
        checkpoint = self.world.checkpoint()
        opening = {key: loads(payload) for key, payload in checkpoint.initial_conditions}
        opening["handover_dispatch"] = {
            slot: dispatch_record(row, detail) for slot, row in opening["handover_dispatch"].items()
        }
        if not detail:
            opening["handover"] = {
                k: v
                for k, v in opening["handover"].items()
                if k
                not in (
                    "driver_home",
                    "driver_membership",
                    "driver_affinity",
                    "driver_switch_cost_fen",
                    "passenger_affinity",
                    "errands",
                    "mobility",
                )
            }
        days, clearing = [], []
        for event in checkpoint.events:
            if event.accepted:
                for key, payload in event.conditions:
                    if key == "dispatch_book":
                        days.append(day_record(loads(payload), detail))
                    elif key == "clearing_book":
                        clearing.append(loads(payload))
        return dict(opening=opening, days=days, clearing=clearing)


def dispatch_record(row, detail):
    if detail:
        return decode_dispatch(row)
    identity = sha256()
    for key in ("state_u16", "match_i16", "request_i8"):
        identity.update(row.pop(key).encode("ascii"))
    row["identity_sha256"] = identity.hexdigest()
    return row


def day_record(day, detail):
    day["slots"] = {
        slot: {name: dispatch_record(row, detail) for name, row in branches.items()}
        for slot, branches in day["slots"].items()
    }
    return day
