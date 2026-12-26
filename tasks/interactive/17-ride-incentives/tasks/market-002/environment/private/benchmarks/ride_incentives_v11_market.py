"""City ride market with persistent individual trip calendars and sparse window admission."""

from collections import defaultdict
from copy import deepcopy
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from json import loads
from pathlib import Path

import numpy as np

from benchmarks import ride_incentives_market as earlier
from marketing_sim import adstock, macro, ranked_checkout, retail_orders, sampling, world

VERSION = "1.1.0"
ROUNDS, CLEARING_ROUNDS, OPERATING_DAYS = (
    earlier.ROUNDS,
    earlier.CLEARING_ROUNDS,
    earlier.OPERATING_DAYS,
)
CLEARING_PERIOD_UNIT, ZONES, SLOTS = earlier.CLEARING_PERIOD_UNIT, earlier.ZONES, earlier.SLOTS
DRIVERS, PANEL = earlier.DRIVERS, 20_000
N = len(ZONES) * PANEL
OPENING, FARE, DRIVER_BASE, SERVICE = (
    earlier.OPENING,
    earlier.FARE,
    earlier.DRIVER_BASE,
    earlier.SERVICE,
)
PROJECT_FEE, LAG, TARIFF = earlier.PROJECT_FEE, earlier.LAG, earlier.TARIFF
InvalidAction = earlier.InvalidAction
packed, unpacked, tape = earlier.packed, earlier.unpacked, earlier.tape


def generator(state):
    bit_generator = np.random.PCG64(0)
    bit_generator.state = state
    return np.random.Generator(bit_generator)


class PassengerPanel:
    """One persistent identity is the (schedule window, local id) pair."""

    def __init__(self, state):
        rng = generator(state)
        shape = len(SLOTS), N
        self.loyal = np.exp(rng.uniform(-1.1, 1.1, shape))
        self.errands = rng.uniform(0.19, 0.67, shape)
        segment = rng.random(shape)
        regular_share = rng.uniform(0.12, 0.20, (3, 3)).repeat(PANEL, axis=1)
        flexible_share = rng.uniform(0.21, 0.31, (3, 3)).repeat(PANEL, axis=1)
        self.segment = np.where(
            segment < regular_share, 0, np.where(segment < regular_share + flexible_share, 1, 2)
        ).astype("u1")
        quantile = rng.random(shape)
        self.frequency = np.choose(
            self.segment, [0.54 + 0.36 * quantile, 0.12 + 0.30 * quantile, 0.003 + 0.045 * quantile]
        )
        self.flexibility = np.choose(self.segment, [0.045, 0.115, 0.030]) * (
            0.45 + rng.random(shape)
        )
        self.trigger = (65 + 420 * rng.random(shape)) * np.choose(self.segment, [1.06, 0.87, 1.14])
        self.weekday = rng.integers(0, 7, shape)
        self.work_days = rng.choice([3, 4, 5, 6], size=shape, p=[0.08, 0.20, 0.58, 0.14])
        self.leisure_day = rng.integers(0, 7, shape)
        self.alternate = rng.integers(0, 2, shape)
        self.zone = np.repeat(np.arange(3), PANEL)

    def window(self, day, slot, local_demand, notices, weak, state):
        # A stable weekly rota and an alternate-week errand make today's plans correlated
        # across dates. An occasional visitor can have a trip in any window of their panel.
        rng = generator(state)
        weekday = (day - 1) % 7
        week = (day - 1) // 7
        routine = (weekday - self.weekday[slot]) % 7 < self.work_days[slot]
        leisure = weekday == self.leisure_day[slot]
        alternate = week % 2 == self.alternate[slot]
        group = self.segment[slot]
        calendar = np.choose(
            group,
            [
                np.where(routine, 1.30, 0.20),
                0.56 + 0.60 * leisure + 0.42 * alternate,
                0.65 + 0.65 * leisure + 0.24 * alternate,
            ],
        )
        weekend = day % 7 in (6, 0)
        travel = (earlier.WEEKEND_TRAVEL if weekend else earlier.TRAVEL)[slot]
        shock = rng.random(6)
        factor = (
            local_demand
            * travel
            * (0.8 + 0.4 * shock[:3])
            * (0.81 if weak else 1.0)
            * (1 + 0.28 * (notices == 1) + 0.22 * (notices == 2))
        )
        need = np.minimum(0.91, self.frequency[slot] * calendar * factor[self.zone])
        flexible = np.minimum(
            0.96 - need, self.flexibility[slot] * (0.80 + 0.4 * leisure) * factor[self.zone]
        )
        # Browsers with neither a firm nor a discretionary trip can still receive a voucher.
        browse = 0.026 + 0.013 * leisure
        sample = rng.random(N)
        kind = np.select(
            (sample < need, sample < need + flexible, sample < need + flexible + browse),
            (1, 2, 3),
            default=0,
        ).astype("u1")
        # Draws are addressed by permanent passenger ID, even if a branch advances an errand.
        noise = rng.integers(65536, size=(11, N), dtype="<u2")
        drivers = rng.integers(65536, size=(7, DRIVERS), dtype="<u2") / 65536.0
        return kind, noise, drivers, shock


class Books(earlier.Books):
    def __init__(self, data, panel):
        super().__init__(dict(data, passenger_affinity=(), errands=()))
        self.panel = panel
        self.due = np.full((3, N), -1, dtype="i1")
        self.maturing = np.zeros((3, N), bool)
        self.retried = np.zeros((3, N), bool)
        self.experiences = [
            [
                (adstock.Adstock(np.zeros(N), 0.56), adstock.Adstock(np.zeros(N), 0.56))
                for _ in SLOTS
            ]
            for _ in range(2)
        ]

    def driver_weights(self, bonus, eligible, draws):
        # Taking a promotion can forgo a recently productive app/queue; that earning
        # opportunity differs by driver and changes after each completed or idle window.
        base = np.stack((self.affinity, 1 / self.affinity))
        attend = np.exp(np.clip(self.earning / 3000, -0.6, 0.8))
        forgone = np.maximum(self.earning[::-1] - self.earning, 0)
        threshold = 1.17 * self.switch_cost + 0.077 * forgone
        incentive = np.maximum(bonus[:, self.location] * eligible - threshold, 0)
        lift = self.driver_response[self.location] * -np.expm1(-incentive / 132.0)
        weights = (0.80 * base + lift) * attend
        weights[0, self.membership == 1] = 0
        weights[1, self.membership == 0] = 0
        return weights

    def clear(self, s, day, draws, terms, next_terms, weak):
        plans, noise, driver, shock = draws
        deadlines = self.due[s]
        mature = self.maturing[s]
        passengers = np.flatnonzero((plans != 0) | mature)
        kind = np.where(mature[passengers], 1, plans[passengers])
        rider = noise[:, passengers] / 65536.0
        origins = self.panel.zone[passengers]
        n = len(passengers)
        start = self.location.copy()
        prev = self.previous_app.copy()
        prior = self.prior[:, s].copy()
        req_last, online_last = prior[:, :, 0], prior[:, :, 1]
        # Reachable drivers and passengers receive funded offers in a common, logged order.
        coupons = np.stack(
            [earlier.invited(origins, rider[rank], terms[a, :, 1]) for a, rank in enumerate((0, 7))]
        )
        eligible = np.stack(
            [earlier.invited(start, driver[rank], terms[a, :, 3]) for a, rank in enumerate((0, 6))]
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
        od_weights = earlier.WEEKEND_OD if weekend else earlier.OD
        works = self.notices[day, s] == 3
        loyal = self.panel.loyal[s, passengers]
        base = np.stack((loyal, 1 / loyal)) * self.panel.errands[s, passengers]
        memory = np.exp(
            np.clip(
                [
                    kept.values[passengers] - failed.values[passengers]
                    for kept, failed in (app[s] for app in self.experiences)
                ],
                -1.0,
                1.0,
            )
        )
        wait = np.clip((req_last + 160) / (online_last + 160), 0.55, 2.4)
        offer = terms[:, :, 0][:, origins] * coupons
        # A passenger with a deferrable errand can choose to make the trip after seeing
        # either app's funded offer. Firm plans and a mere page visit remain distinct.
        threshold = self.panel.trigger[s, passengers] * (0.45 + 1.10 * rider[1])
        activation = (kind == 2) & (offer.max(axis=0) >= threshold)
        # Some discretionary errands have a real future deadline. Making that trip now
        # retires the obligation on this branch, including when the traveller takes another mode.
        new_deadline = (kind == 2) & (deadlines[passengers] < 0) & (rider[8] < 0.65)
        deadlines[passengers[new_deadline]] = day + 1 + (3 * rider[9, new_deadline]).astype(int)
        # Private event code: day-of-maturity when booked, and that date plus 32 if advanced.
        due_event = np.zeros(N, dtype="u1")
        due_event[passengers[new_deadline]] = deadlines[passengers[new_deadline]]
        self.retried[s, passengers[new_deadline]] = False
        due_event[mature] = 64 + day
        available = (kind == 1) | activation
        lift = self.response[s, origins] * (
            1 - np.exp(-np.maximum(offer - self.fare_threshold[s, origins], 0) / 108.0)
        )
        # Regular trips have a habitual app/payment choice; on-demand errands shop prices more.
        substitution = np.choose(self.panel.segment[s, passengers], [0.46, 1.04, 0.71])
        request_weights = (base + lift * substitution) * memory / wait[:, origins] ** 0.55
        intents = retail_orders.matched_unit_choices(
            request_weights[0] * available,
            (request_weights[1] * available)[:, None],
            outside_weight=1.0,
            draws=rider[2],
        )
        # Common priority pairs riders to idle cars within the same app and origin.
        assigned = np.zeros(n, dtype=int)
        for a, ids in enumerate(intents):
            assigned[ids] = a + 1
        scores = np.eye(3, dtype=int)[assigned]
        match = ranked_checkout.RankedCheckout(scores, np.argsort(rider[3], kind="stable"))
        match.clear(
            [
                (int(online[a, z]), (assigned == a + 1) & (origins == z))
                for a in range(2)
                for z in range(3)
            ],
            (0,),
        )
        ride = np.full(DRIVERS, -1)
        paired = np.zeros(DRIVERS, bool)
        destination = (
            (rider[5, None].T >= od_weights[s, origins].cumsum(axis=1)).sum(axis=1).clip(0, 2)
        )
        counts = np.zeros(
            (2, 3, 7), dtype=int
        )  # requests, online, completed, cancel, wait sum, coupons, bonuses
        credited = np.zeros((2, DRIVERS))
        od = np.zeros((2, 3, 3), dtype=int)
        matched_rider = np.full(DRIVERS, -1)
        redeemed_coupon = np.zeros(DRIVERS, bool)
        redeemed_award = np.zeros(DRIVERS, bool)
        completed_trips = np.zeros(n, bool)
        for a, requested in enumerate(intents):
            served = np.zeros(n, bool)
            for z in range(3):
                rids = match.priority[
                    (match.choices[match.priority] == a + 1) & (origins[match.priority] == z)
                ]
                ids = np.flatnonzero((app == a) & (start == z))
                ids = ids[np.argsort(driver[2, ids], kind="stable")[: len(rids)]]
                nreq = int(np.count_nonzero(origins[requested] == z))
                # Patience and approach times are separate from the physical capacity limit.
                eta = 2.0 + 4.5 * nreq / max(1, online[a, z]) + 3 * rider[6, rids] + 2.2 * works[z]
                keep = 4.0 + 18.0 * rider[4, rids] >= eta
                paired[ids] = True
                matched_rider[ids] = passengers[rids]
                ids, kept = ids[keep], rids[keep]
                ride[ids] = passengers[kept]
                self.location[ids] = destination[kept]
                served[kept] = True
                completed_trips[kept] = True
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
            # The common exposure store keeps the persistent full-panel identities.
            fulfilled = np.zeros(N)
            refused = np.zeros(N)
            fulfilled[passengers[served]] = 0.56
            refused[passengers[(assigned == a + 1) & ~served]] = 0.19
            good.add(fulfilled)
            bad.add(refused)
        # Release a due obligation only after transport is resolved. A refused ride
        # can switch to another mode; the people who keep waiting retain their deadlines.
        dated = mature[passengers] | activation
        failed = dated & (assigned > 0) & ~completed_trips
        other_mode = failed & (rider[10] < np.where(self.notices[day, s, origins] == 1, 0.23, 0.43))
        resolved = dated & ((assigned == 0) | completed_trips | other_mode)
        advanced = activation & resolved & (deadlines[passengers] > day)
        due_event[passengers[advanced]] = 32 + deadlines[passengers[advanced]]
        deadlines[passengers[resolved]] = -1
        waiting = failed & ~other_mode
        lost = mature[passengers] & waiting & self.retried[s, passengers]
        deadlines[passengers[lost]] = -1
        rebook = waiting & ~lost & (deadlines[passengers] <= day)
        deadlines[passengers[rebook]] = day + 1
        self.retried[s, passengers[rebook]] = True
        followup = np.zeros(N, dtype="u1")
        followup[passengers[other_mode]] = 32
        followup[passengers[lost]] = 64
        followup[passengers[waiting & ~lost]] = deadlines[passengers[waiting & ~lost]]
        post = new_deadline | rebook
        self.booked = [
            (d, passengers[post & (deadlines[passengers] == d)])
            for d in range(day + 1, min(ROUNDS, day + 3) + 1)
        ]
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
                    coupon_reached=int(np.count_nonzero((origins == z) & coupons[0]))
                    if terms[0, z, 0]
                    else 0,
                    bonus_reached=int(np.count_nonzero((start == z) & eligible[0]))
                    if bonus[0, z]
                    else 0,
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
        requests = np.full(N, -1, dtype="i1")
        requests[passengers] = assigned - 1
        visits = np.zeros(N, dtype="u1")
        visits[passengers] = np.where(activation, 4, kind)
        by_area = np.array(
            [np.bincount(origins[visits[passengers] == k], minlength=3) for k in (1, 2, 3, 4)],
            dtype=int,
        ).T
        ledger = dict(
            state_u16=packed(state.astype("<u2")),
            match_i32=packed(matched_rider.astype("<i4")),
            request_i8=packed(requests),
            visit_u8=packed(visits),
            due_u8=packed(due_event),
            followup_u8=packed(followup),
            panel_counts=by_area.tolist(),
            due_counts=[
                int(np.count_nonzero((due_event > 0) & (due_event < 32))),
                int(advanced.sum()),
                int(mature.sum()),
                int(np.count_nonzero(advanced & (due_event[passengers] - 32 > ROUNDS))),
            ],
            od=od.tolist(),
            counts=counts.tolist(),
            rival_terms=terms[1].tolist(),
            costs_fen=fees.tolist(),
            rival_purse_fen=self.rival_purse,
        )
        mature.fill(False)
        return cells, ledger


def decode_dispatch(row):
    """Keep passenger IDs local to their permanent 60,000-person time-window panel."""
    raw = dict(row)
    matched = unpacked(raw.pop("match_i32"), "<i4")
    visits = unpacked(raw.pop("visit_u8"), "u1")
    states = unpacked(raw.pop("state_u16"), "<u2")
    for k, shift in (("start", 0), ("end", 2), ("app", 4), ("previous_app", 6)):
        raw[k] = (((states >> shift) & 3).astype(int) - int(k.endswith("app"))).tolist()
    for k, shift in (("paired", 8), ("redeemed_coupon", 9), ("redeemed_award", 10)):
        raw[k] = ((states >> shift) & 1).tolist()
    raw["matched_rider"] = matched.tolist()
    raw["rider"] = np.where((states & (1 << 11)) != 0, matched, -1).tolist()
    raw["request_app"] = unpacked(raw.pop("request_i8"), "i1").tolist()
    raw["visit"] = visits.tolist()
    raw["due_event"] = unpacked(raw.pop("due_u8"), "u1").tolist()
    raw["followup"] = unpacked(raw.pop("followup_u8"), "u1").tolist()
    return raw


class Rules(earlier.Rules):
    def opening(self):
        handover = super().opening()
        handover.pop("errands")
        handover.pop("passenger_affinity")
        handover["passenger_panel_state"] = sampling.stream(
            self.seed, "ride-passenger-diaries-v11"
        ).bit_generator.state
        return handover

    def initialize_calendar(self, conditions):
        handover = conditions.get("handover", self.opening)
        self.queues = {"rider_deadlines": defaultdict(list)}
        self.cycle = macro.BusinessCycle(handover["cycle"])
        self.panel = PassengerPanel(handover["passenger_panel_state"])
        self.live = Books(handover, self.panel)
        terms = np.stack((np.zeros((3, 3, 4), int), self.live.rival_terms()))
        self.cells = []
        history = {}
        for s, slot in enumerate(SLOTS):
            opening = self.panel.window(
                0, s, self.live.demand[s], self.live.notices[0, s], False, handover["history"][s]
            )
            cells, history[slot] = self.live.clear(
                s, 0, opening, terms[:, s], terms[:, (s + 1) % 3], False
            )
            self.cells.append(cells)
            self.schedule(0, s, self.live.booked)
            self.schedule(1, s, self.live.booked)
        self.live.total = 0
        self.natural = deepcopy(self.live, {id(self.panel): self.panel})
        self.rival = [self.live.rival_terms(), self.natural.rival_terms()]
        earlier.verify_log(conditions, "handover_dispatch", history)
        earlier.verify_log(conditions, "opening_observation", self.view("operator"))

    def schedule(self, branch, slot, bookings):
        queue = self.queues["rider_deadlines"]
        for day, ids in bookings:
            if ids.size:
                queue[day].append((branch, slot, ids))

    def resolve(self, name, item, day):
        branch, slot, ids = item
        market = (self.live, self.natural)[branch]
        # A trip already advanced through a promotion has no unpaid trip left to mature.
        valid = ids[market.due[slot, ids] == day]
        market.maturing[slot, valid] = True

    def trade(self, venue, day):
        s = SLOTS.index(venue)
        state = self.calendar_conditions.get("draws_" + venue, lambda: tape(self.seed, day, s))
        weak = self.cycle.state_at(day) == "weak"
        draws = self.panel.window(
            day, s, self.live.demand[s], self.live.notices[day, s], weak, state
        )
        entry = {}
        for k, (market, name) in enumerate(((self.live, "project"), (self.natural, "natural"))):
            terms = np.stack((self.terms if k == 0 else np.zeros_like(self.terms), self.rival[k]))
            next_terms = terms[:, (s + 1) % 3] if s < 2 else np.zeros_like(terms[:, 0])
            cells, book = market.clear(s, day, draws, terms[:, s], next_terms, weak)
            self.schedule(k, s, market.booked)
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


@lru_cache(maxsize=1)
def definition():
    previous = earlier.definition()
    h = sha256(bytes.fromhex(previous.rules_hash) + Path(__file__).read_bytes())
    return replace(
        previous,
        id="ride_incentives_v11",
        version=VERSION,
        queues=("rider_deadlines",),
        rules_hash=h.hexdigest(),
    )


class Session(earlier.Session):
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(
            definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint
        )
        self.definition_hash = sha256(
            bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()
        ).hexdigest()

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
    for key in ("state_u16", "match_i32", "request_i8", "visit_u8", "due_u8", "followup_u8"):
        identity.update(row.pop(key).encode("ascii"))
    row["identity_sha256"] = identity.hexdigest()
    return row


def day_record(day, detail):
    day["slots"] = {
        slot: {name: dispatch_record(row, detail) for name, row in branches.items()}
        for slot, branches in day["slots"].items()
    }
    return day
