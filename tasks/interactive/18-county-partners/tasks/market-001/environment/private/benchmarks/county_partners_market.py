"""One county service desk, two competing platforms and shared local operator teams."""

from base64 import b64decode, b64encode
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
from json import loads
from pathlib import Path
from zlib import compress, decompress

import numpy as np

from marketing_sim import (
    adstock,
    calendar_market,
    macro,
    operating_account,
    ranked_checkout,
    receivables,
    retail_orders,
    sampling,
    world,
)

VERSION = "2.0.0"
ROUNDS, CLEARING_ROUNDS, OPERATING_DAYS = 12, 4, 84
CLEARING_PERIOD_UNIT = "week"
SECTORS = ("dining", "leisure")
SHOPS, TEAMS, CELLS = 2400, 8, 16
OPENING, OFFICE, COACH, DAYS = 200_000_000, 600_000, 80_000, 20
FEE, COST = 740, 100
FIELDS = ("places", "listing_fen", "first_fen", "retain_fen", "coach_days")
GROUP = np.arange(SHOPS) // 300
DISTRICT = np.arange(CELLS) // 4
SEGMENT = 2 * DISTRICT + np.arange(CELLS) % 2
LOCAL = np.stack([4 * (GROUP // 2) + GROUP % 2 + i for i in (0, 2)])
VISITS = 48


class InvalidAction(ValueError):
    pass


def pair(i):
    return {"partner_id": i // 2 + 1, "sector": SECTORS[i % 2]}


def record(conditions, key, row):
    if conditions.get(key, lambda: row) != row:
        raise ValueError(f"county book mismatch: {key}")


def tape(seed, week):
    # Absolute shop and visitor positions keep each draw paired across both books.
    rng = sampling.stream(seed, "county-traffic", week)
    raw = rng.integers(0, 65536, size=(11 + VISITS, SHOPS), dtype="<u2")
    return b64encode(raw.tobytes()).decode()


def counts(ids):
    return np.bincount(ids[ids >= 0], minlength=CELLS)


def totals(owner, values):
    ok = owner >= 0
    return np.bincount(owner[ok], weights=values[ok], minlength=CELLS).astype(int)


COLUMNS = ("orders", "rival_orders", "teams", "rival_teams", "care", "rival_care")


def expand(book):
    data = np.frombuffer(decompress(b64decode(book["shops"])), dtype="i1")
    return {**book, **dict(zip(COLUMNS, data.reshape(len(COLUMNS), SHOPS).tolist()))}


class Market:
    rival_retention = 45

    def __init__(self, data):
        self.existing = np.array([data["existing"], data["rival_existing"]], bool)
        self.ready = np.array(data["join_week"])
        self.quality = np.array(data["quality"])
        self.readiness = np.array(data["readiness"])
        self.fit = np.array(data["fit"])
        self.skill = np.array(data["skill"])
        self.orientation = np.array(data["orientation"])
        self.purse = data["purse"]
        self.priority = np.array(data["priority"])
        self.learning = np.array(data["learning"])
        self.track_record = adstock.Adstock(np.zeros(CELLS), 0.64)
        self.training = adstock.Adstock(np.zeros(CELLS), 0.84)
        self.pressure = adstock.Adstock(np.zeros(CELLS), 0.60)
        self.attention = adstock.Adstock(np.zeros(2 * SHOPS), 0.58)
        self.experience = adstock.Adstock(np.zeros(2 * SHOPS), 0.71)
        self.owner = np.full((2, SHOPS), -1)
        self.since = np.full((2, SHOPS), -10)
        self.effort = np.zeros((2, SHOPS))
        self.retain = np.zeros((2, SHOPS))
        self.streak = np.zeros((2, SHOPS), int)
        self.sales = np.zeros((2, SHOPS), int)

        self.load = adstock.Adstock(np.zeros(CELLS), 0.55)
        self.poaching = adstock.Adstock(np.zeros(CELLS), 0.65)
        self.pending = np.zeros(SHOPS, bool)
        self.support = adstock.Adstock(np.zeros(SHOPS), 0.68)
        self.paused = np.zeros(SHOPS, bool)

    def service(self, terms, draws):
        # Expiring operations reviews share local staff with new listings.
        ids = np.flatnonzero(self.pending)
        team = self.owner[0, ids]
        priority = self.quality[ids] + draws[10, ids] + self.retain[0, ids] / 200
        queue = ranked_checkout.RankedCheckout(
            np.column_stack((np.zeros(len(ids)), priority)),
            np.argsort(-priority, kind="stable"),
        )
        queue.clear([(int(n) * 14, team == i) for i, n in enumerate(terms[:, 4])], (0,))
        helped = np.zeros(SHOPS, bool)
        helped[ids] = queue.choices > 0
        self.support.decay()
        self.support.add(helped.astype(float))
        self.restored = self.paused & helped
        self.paused |= self.pending & ~helped & (draws[8] < 0.10)
        self.paused[helped] = False
        self.helped = helped

    def quote(self, data, week):
        if week > ROUNDS:
            return np.zeros(CELLS, int)
        # Public tender before the current applications. A competing operator
        # knows its own receipts and the volume of work lost to other desks.
        posted = np.array(data["street"][week])
        rate = posted + self.pressure.values * self.priority
        return np.minimum(self.purse, np.rint(100 * rate).astype(int))

    def follow(self, week, capacity, draws):
        # A team can use its desk for a follow-up or a new brief, never both.
        age = week - self.since
        eligible = (age >= 1) & (age <= 2) & (self.streak >= age)
        owner = self.owner.ravel()
        value = (
            self.retain * (0.34 + 0.19 * (age == 2))
            + 27 * self.effort
            + 45 * draws[0:2]
            - 64
        ).ravel()
        ids = np.flatnonzero(eligible.ravel())
        seats = ranked_checkout.RankedCheckout(
            np.column_stack((np.zeros(len(ids)), value[ids])),
            np.argsort(-value[ids], kind="stable"),
        )
        demand = owner[ids] // 2
        seats.clear(
            [
                (int(n), (demand == team) & (value[ids] > 0))
                for team, n in enumerate(capacity)
            ],
            (0,),
        )
        care = np.zeros(2 * SHOPS, int)
        care[ids] = seats.choices
        used = np.bincount(demand[seats.choices > 0], minlength=TEAMS)
        return care.reshape(2, SHOPS), capacity - used

    def quotas(self, data, week, terms, quotes, draws):
        cap = np.array(data["declared"][week])
        competitor = sampling.apportion(
            {i: int(cap[i] * quotes[i]) for i in range(CELLS)},
            self.budget(data, week),
            offset=float(draws[9, 0]),
        )
        return np.array(
            [
                np.minimum(cap, terms[:, 0]),
                [
                    competitor[i] // int(quotes[i]) if quotes[i] else 0
                    for i in range(CELLS)
                ],
            ]
        )

    def budget(self, data, week):
        return self.purse

    def case_value(self, terms, cell, mature, easy, loyal):
        start, first, stay = terms[cell, 1:4].T / 100.0
        # Recent delivery of milestones changes how teams value contingent pay.
        trust = np.clip(
            0.95 + self.track_record.values[cell] * 0.12, 0.95, 1.24
        )
        value = start + first * easy + stay * easy * loyal * trust
        value += 0.02 * (first - start) * mature - 0.05 * start * (
            1 - self.readiness
        )
        return value

    def engage(self, data, week, terms, quotes, free, draws):
        # Four mutually exclusive proposals per merchant: two agencies x two
        # desks. Existing retailers can commission a new package too.
        reduced = np.full((2, SHOPS), -1)
        if week > ROUNDS:
            return reduced
        quota = self.quotas(data, week, terms, quotes, draws)
        expertise = np.clip(
            self.skill
            + self.learning * (1 - np.exp(-self.training.values / 1.15))
            - 0.075 * self.load.values
            - 0.07 * self.poaching.values,
            0.06,
            1.45,
        )
        scores = [np.zeros(SHOPS)]
        unlocked = (week >= self.ready) & ((week - self.since.max(0)) >= 3)
        for side in range(2):
            for k, cell in enumerate(LOCAL):
                mature = self.existing[side]
                talent = expertise[cell]
                easy = 0.22 + 0.32 * self.readiness + 0.24 * mature + 0.20 * talent
                loyal = np.minimum(
                    0.96, 0.08 + self.quality * 0.32 + 0.39 * talent + 0.12 * mature
                )
                if side:
                    value = quotes[cell] / 100.0
                else:
                    value = self.case_value(terms, cell, mature, easy, loyal)
                # Local portfolios overlap. Setup effort and the value of a
                # longer merchant relationship differ by team and vertical.
                barrier = 106 + 42 * (1 - self.fit[k]) - 23 * talent
                margin = (
                    value
                    - barrier
                    + (draws[2 + 2 * side + k] - 0.50) * 52
                    + 40
                    * self.orientation[cell]
                    * (1 - mature.astype(int))
                    * self.quality
                )
                allowed = unlocked & (self.owner[side] < 0) & (quota[side, cell] > 0)
                scores.append(np.where(allowed & (value > 0), margin, -1))
        scores = np.column_stack(scores)
        # An unfunded prospect can still take the next-best offer. Remove
        # every saturated resource before clearing the remaining proposals.
        ids = np.flatnonzero(scores.max(1) > 0)
        left = quota.ravel().copy()
        appointed = np.zeros(SHOPS, int)
        for _ in range(4):
            if not len(ids):
                break
            menu = scores[ids]
            clearing = ranked_checkout.RankedCheckout(
                menu, np.argsort(-menu.max(1), kind="stable")
            )
            pick = clearing.choices.copy()
            local = LOCAL[(pick - 1) % 2, ids]
            requests = local + ((pick - 1) // 2) * CELLS
            constraints = [(int(n), requests == i) for i, n in enumerate(left) if n]
            constraints.extend(
                (int(n), local // 2 == team) for team, n in enumerate(free)
            )
            clearing.clear(constraints, (0,))
            won = clearing.choices > 0
            appointed[ids[won]] = pick[won]
            left -= np.bincount(requests[won], minlength=2 * CELLS)
            free -= np.bincount(local[won] // 2, minlength=TEAMS)
            ids = ids[~won]
            for col in range(4):
                cell = LOCAL[col % 2, ids]
                out = (left[cell + CELLS * (col // 2)] == 0) | (free[cell // 2] == 0)
                scores[ids[out], col + 1] = -1
            ids = ids[scores[ids].max(1) > 0]
        for side in range(2):
            pos = np.flatnonzero((appointed - 1) // 2 == side)
            cells = LOCAL[(appointed[pos] - 1) % 2, pos]
            reduced[side, pos] = self.owner[side, pos] = cells
            self.since[side, pos] = week
            self.retain[side, pos] = self.rival_retention if side else terms[cells, 3] / 100.0
            self.effort[side, pos] = expertise[cells] * (
                0.68 + 0.32 * self.fit[(cells // 2) % 2, pos]
            )
        return reduced

    def renewal_effect(self, weights, mature, live, ordinary, week, draws):
        assisted = np.minimum(self.support.values, 1) * mature
        weights[0] += assisted * self.quality * (0.14 + 0.04 * self.effort[0])

    def sell(self, week, draws, fresh, care, demand):
        age = week - self.since
        onboard = self.owner >= 0
        exp = self.experience.values.reshape(2, SHOPS)
        effect = self.attention.values.reshape(2, SHOPS)
        self.attention.decay()
        self.attention.add(((fresh >= 0) * (0.45 + self.effort) + 1.4 * care).ravel())
        # Existing catalogue sales continue without a mandate. Independent
        # opening attempts, outages and conversion are paired by shop.
        ordinary = self.existing & (draws[6:8] < 0.56 + self.readiness * 0.40)
        viable = (
            0.055
            + 0.28 * self.readiness
            + 0.23 * self.effort
            + 0.18 * np.minimum(exp, 1)
            + 0.42 * care
            + 0.15 * (age == 0)
        )
        live = ordinary | (onboard & (draws[6:8] < viable))
        appeal = 0.32 * self.existing + onboard * (0.075 + self.effort * 0.28)
        weights = (
            live * (appeal + 0.17 * effect + 0.14 * np.minimum(exp, 2)) * self.quality
        )
        # Mature campaigns can lapse without removing ordinary catalogue sales.
        mature = (age[0] >= 3) & onboard[0]
        live[0, self.paused] = ordinary[0, self.paused]
        weights[0, self.paused] = (
            ordinary[0, self.paused] * self.quality[self.paused] * 0.32
        )
        self.renewal_effect(weights, mature, live, ordinary, week, draws)
        # Each local enquiry chooses one listing or exits without redeeming.
        visitors = draws[11:]
        scale = np.minimum(1, demand[GROUP] * 0.71)
        potential = np.flatnonzero(visitors.ravel() < np.tile(scale, VISITS))
        shop = potential % SHOPS
        chosen = retail_orders.matched_unit_choices(
            weights[0, shop],
            weights[1, shop, None],
            outside_weight=1.0,
            draws=visitors.ravel()[potential] / scale[shop],
        )
        self.sales = np.array([np.bincount(shop[ix], minlength=SHOPS) for ix in chosen])
        self.streak = (self.streak + 1) * (self.sales > 0)
        self.experience.decay()
        self.experience.add(np.minimum(self.sales / 7, 1).ravel())

    def visits(self, care):
        return totals(self.owner[0], care[0])

    def run(self, data, week, terms, draws, demand):
        # In-person instruction draws on the same staff as delivery. Experienced
        # teams have less room for improvement and some lose staff mid-project.
        capacity = np.maximum(
            0,
            np.array(data["capacity"][week]) - 3 * terms[:, 4].reshape(TEAMS, 2).sum(1),
        )
        bids = self.quote(data, week)
        self.service(terms, draws)
        care, free = self.follow(week, capacity, draws)
        self.training.decay()
        self.training.values[np.array(data["rotation"][week], bool)] *= 0.18
        self.training.add(terms[:, 4])
        fresh = self.engage(data, week, terms, bids, free, draws)
        self.sell(week, draws, fresh, care, demand)
        won, other = map(counts, fresh)
        rival_cost = int(other @ bids)
        self.purse -= rival_cost
        assert self.purse >= 0
        traction = totals(fresh[1], self.sales[1]) / (1 + other)
        self.pressure.decay()
        self.pressure.add(np.minimum(35, 1.7 * won + 2.1 * traction))
        self.load.decay()
        self.load.add(
            np.maximum(0, (won + other + self.visits(care)) / 14 - 0.75)
        )
        self.poaching.decay()
        self.poaching.add(np.minimum(1, other / 14) * (bids > 10500))
        owner = self.owner[0]
        # Portfolio review dates cluster by agency, with earlier reviews after staff losses.
        review = (
            np.array(data["review"][week])
            | np.array(data["rotation"][week], bool)
            | (self.poaching.values > 0.95)
        )
        self.pending = (
            (owner >= 0)
            & (week - self.since[0] >= 2)
            & (week < ROUNDS)
            & (self.support.values < 0.4)
            & review[owner]
        )
        raw = np.vstack((self.sales, fresh, care)).astype("i1").tobytes()
        return {
            "service": {
                key: np.flatnonzero(getattr(self, key)).tolist()
                for key in ("helped", "restored", "paused", "pending")
            },
            "load": self.load.values.tolist(),
            "poaching": self.poaching.values.tolist(),
            "shops": b64encode(compress(raw, 1)).decode(),
            "rival_offer_fen": bids.tolist(),
            "rival_cost_fen": rival_cost,
            "rival_balance_fen": int(self.purse),
            "capacity": capacity.tolist(),
        }


class Rules:
    market_type = Market
    calendar_conditions = None

    def __init__(self, seed):
        self.seed = seed
        self.accounts = [operating_account.OperatingAccount(OPENING) for _ in range(4)]
        self.queues = {"renewals": defaultdict(list)}
        self.week = 1
        self.receipt = None
        self.accumulated = defaultdict(int)

    def opening(self):
        rng = sampling.stream(self.seed, "county-opening")
        skill = rng.uniform(0.25, 0.96, CELLS)
        history = rng.integers(18, 65, CELLS)
        coverage = rng.uniform(0.28, 0.64, 8)
        capacity = rng.integers(23, 41, TEAMS) + rng.integers(-5, 6, (15, TEAMS))
        declared = (
            np.repeat(capacity, 2, axis=1) * rng.uniform(0.39, 0.85, (15, CELLS))
        ).astype(int)
        phase = np.arange(15) // 3
        depth = rng.uniform(0.66, 1.44) * rng.uniform(0.67, 1.36, 8)
        demand = (
            depth
            * rng.uniform(0.56, 1.42, (5, 8))[phase]
            * rng.uniform(0.83, 1.17, (15, 8))
        )
        return {
            "skill": skill.round(6).tolist(),
            "history": history.tolist(),
            "successes": rng.binomial(history, 0.23 + 0.48 * skill).tolist(),
            "orientation": rng.uniform(0.13, 1.18, CELLS).round(6).tolist(),
            "priority": rng.uniform(0.52, 1.61, CELLS).round(6).tolist(),
            "capacity": capacity.tolist(),
            "declared": declared.tolist(),
            "existing": (rng.random(SHOPS) < coverage[GROUP]).astype(int).tolist(),
            "rival_existing": (rng.random(SHOPS) < 0.49).astype(int).tolist(),
            "quality": rng.uniform(0.38, 1.61, SHOPS).round(6).tolist(),
            "readiness": rng.random(SHOPS).round(6).tolist(),
            "fit": rng.random((2, SHOPS)).round(6).tolist(),
            "purse": int(rng.integers(8_000_000, 19_000_000)),
            "street": rng.integers(61, 118, (5, CELLS))[phase].tolist(),
            "strength": demand.round(6).tolist(),
            "index": np.rint(100 * demand * rng.uniform(0.74, 1.26, (15, 8)))
            .astype(int)
            .tolist(),
            "cycle": macro.BusinessCycle.markov(
                self.seed, range(1, 15), stay_normal=0.84, stay_weak=0.63
            ).changes,
            "join_week": np.maximum(1, rng.integers(-4, 10, SHOPS)).tolist(),
            "learning": (rng.uniform(0.08, 1.0, CELLS) * (1.32 - skill))
            .round(6)
            .tolist(),
            "rotation": (rng.random((15, CELLS)) < 0.11).tolist(),
            "review": (rng.random((15, CELLS)) < 0.23).tolist(),
            "traffic": tape(self.seed, 0),
        }

    def initialize_calendar(self, conditions):
        self.data = data = conditions.get("county", self.opening)
        self.cycle = macro.BusinessCycle(data["cycle"])
        self.live, self.natural = self.market_type(data), self.market_type(data)
        for book in (self.live, self.natural):
            book.sell(
                0,
                self.read(data["traffic"]),
                book.owner,
                np.zeros((2, SHOPS)),
                np.array(data["strength"][0]),
            )
        record(conditions, "opening_observation", self.view("operator"))

    @staticmethod
    def read(encoded):
        return np.frombuffer(b64decode(encoded), "<u2").reshape(-1, SHOPS) / 65536.0

    def view(self, actor):
        if actor != "operator" or self.week > ROUNDS:
            raise InvalidAction("desk closed")
        w, data = self.week, self.data
        a = self.accounts[0]
        orders = self.live.sales[0].reshape(8, -1)
        quotes = self.live.quote(data, w)
        board = [
            dict(
                **pair(i),
                county_id=i // 4 + 1,
                declared_capacity=data["declared"][w][i],
                historical_cases=data["history"][i],
                historical_retained=data["successes"][i],
                search_index=data["index"][w][g],
                rival_offer_fen=int(quotes[i]),
                recent_orders=int(orders[g].sum()),
                recent_active=int(np.count_nonzero(orders[g])),
            )
            for i, g in enumerate(SEGMENT)
        ]
        return {
            "round": w,
            "rounds": ROUNDS,
            "available_fen": a.available,
            "held_fen": a.held,
            "receivable_fen": a.receivable,
            "coach_days": DAYS,
            "coach_day_fen": COACH,
            "weekly_cost_fen": OFFICE,
            "service_fee_fen": FEE,
            "order_cost_fen": COST,
            "board": board,
            "last_receipt": self.receipt,
        }

    def validate(self, action):
        if type(action) is not dict or action.keys() - {"offers"}:
            raise InvalidAction("unknown action")
        offers = action.get("offers", [])
        if type(offers) is not list or len(offers) > CELLS:
            raise InvalidAction("expected offers list")
        terms = np.zeros((CELLS, 5), int)
        seen = set()
        cover = days = 0
        for row in offers:
            if type(row) is not dict or row.keys() - {"partner_id", "sector", *FIELDS}:
                raise InvalidAction("invalid offer fields")
            p, s = row.get("partner_id"), row.get("sector")
            if type(p) is not int or not 1 <= p <= TEAMS or s not in SECTORS:
                raise InvalidAction("unknown partner or sector")
            i = 2 * (p - 1) + SECTORS.index(s)
            if i in seen:
                raise InvalidAction("duplicate agreement")
            seen.add(i)
            values = [row.get(f, 0) for f in FIELDS]
            if any(type(v) is not int or not 0 <= v < 2**53 for v in values):
                raise InvalidAction("expected nonnegative safe integers")
            cover += values[0] * sum(values[1:4]) + values[4] * COACH
            days += values[4]
            terms[i] = values
        if cover > self.accounts[0].available or days > DAYS:
            raise InvalidAction("insufficient cash or mentor days")
        return terms, cover

    def begin(self, action):
        self.terms, cover = self.validate(action)
        if not self.accounts[0].reserve("new", cover, settlement_lag=0):
            raise InvalidAction("application exceeds available funds")

    def resolve(self, name, item, week):
        self.due = item

    def trade(self, venue, week):
        if venue == "partners":
            raw = self.calendar_conditions.get("traffic", lambda: tape(self.seed, week))
            demand = np.array(self.data["strength"][week])
            if self.cycle.state_at(week) == "weak":
                demand *= 0.72
            none = np.zeros((CELLS, 5), int)
            self.terms = self.terms if week <= ROUNDS else none
            draws = self.read(raw)
            self.books = [
                market.run(self.data, week, terms, draws, demand)
                for market, terms in ((self.live, self.terms), (self.natural, none))
            ]
        else:
            self.settle(week)

    def settle(self, week):
        a = self.accounts[0]
        own = self.live
        sales = own.sales[0]
        fresh = np.where(own.since[0] == week, own.owner[0], -1)
        active = sales > 0
        first = np.where(active, fresh, -1)
        listed, started = counts(fresh), counts(first)
        due = np.zeros(CELLS, int)
        retained = due.copy()
        paid = due.copy()
        if week <= ROUNDS:
            a.release("new")

        if week > 2:
            group, rates = self.due
            due = counts(group)
            retained = counts(np.where(own.streak[0] >= 3, group, -1))
            paid = retained * rates
            a.release(f"retain-{week - 2}")
        own.track_record.decay()
        own.track_record.add(retained / (due + 3))
        _, launch, stay, renew, coach = self.terms.T
        expenses = {
            "listing": listed * launch,
            "first": started * stay,
            "retain": paid,
            "coach": coach * COACH,
        }
        for key, amount in expenses.items():
            a.charge_due(int(amount.sum()), key)
        if week <= ROUNDS:
            # The reserve belongs to the original cohort even if its desk
            # receives no subsequent mandate.
            hold = int(started @ renew)
            if not a.reserve(f"retain-{week}", hold, settlement_lag=2):
                raise RuntimeError("unfunded retention commitment")
            self.queues["renewals"][week + 2].append((first, renew))
            a.charge_due(OFFICE, "office")
        for index, book in enumerate(self.books):
            self.accounts[index + 2].charge_due(book["rival_cost_fen"], "commission")
        completed = [
            int(m.sales[s].sum()) for s in range(2) for m in (own, self.natural)
        ]
        for account, n in zip(self.accounts, completed):
            bill = f"sales-{week}"
            if not account.reserve(bill, 0, settlement_lag=2):
                raise RuntimeError("could not issue weekly invoice")
            account.invoice(bill, amount=FEE * n, expense=0, category="service")
            account.charge_due(COST * n, "fulfilment")
        details = {
            "listed": listed,
            "existing": totals(fresh, own.existing[0]),
            "first": started,
            "first_orders": totals(fresh, sales),
            "due": due,
            "retained": retained,
            **{
                k: totals(own.owner[0], getattr(own, k))
                for k in ("pending", "helped", "restored", "paused")
            },
            "managed_active": totals(own.owner[0], active),
            "managed_orders": totals(own.owner[0], sales),
        }
        details.update({f"{k}_cost_fen": v for k, v in expenses.items()})
        cells = [
            dict(**pair(i), **{k: int(v[i]) for k, v in details.items()})
            for i in range(CELLS)
        ]
        summary = {
            k: int(details[k].sum())
            for k in (
                "listed",
                "first",
                "retained",
                "listing_cost_fen",
                "first_cost_fen",
                "retain_cost_fen",
                "coach_cost_fen",
            )
        }
        self.receipt = dict(
            week=week,
            orders=completed[0],
            active=int(active.sum()),
            **summary,
            office_cost_fen=OFFICE if week <= ROUNDS else 0,
            cells=cells,
            service_income_fen=completed[0] * FEE,
            order_cost_fen=completed[0] * COST,
        )
        for k in (*summary, "office_cost_fen", "orders"):
            self.accumulated[k] += self.receipt[k]
        self.accumulated["baseline_orders"] += completed[1]

    def close_window(self):
        pass

    def end_day(self, week):
        accounts = {
            name: {
                "cash_fen": a.cash,
                "held_fen": a.held,
                "receivable_fen": a.receivable,
                "remitted_fen": a.remitted,
            }
            for name, a in zip(
                ("project", "natural", "rival", "natural_rival"), self.accounts
            )
        }
        row = {"week": week, "accounts": accounts}
        if week <= ROUNDS + 2:
            row.update(
                receipt=self.receipt,
                natural_orders=int(self.natural.sales[0].sum()),
                project=self.books[0],
                natural=self.books[1],
            )
            record(self.calendar_conditions, "case_book", row)
        else:
            record(self.calendar_conditions, "clearing", row)
        self.week += 1
        if week == ROUNDS + CLEARING_ROUNDS:
            assert all(not a.held and not a.receivable for a in self.accounts)
            self.finished = dict(
                operating_rounds=ROUNDS,
                clearing_rounds=CLEARING_ROUNDS,
                operating_gain_fen=self.accounts[0].cash - self.accounts[1].cash,
                **self.accumulated,
            )


@lru_cache(maxsize=1)
def definition():
    h = sha256(Path(__file__).read_bytes())
    for module in (
        adstock,
        calendar_market,
        macro,
        operating_account,
        ranked_checkout,
        receivables,
        retail_orders,
        sampling,
        world,
    ):
        h.update(Path(module.__file__).read_bytes())
    return calendar_market.CalendarDefinition(
        "county_partners_v1",
        VERSION,
        (1,) * ROUNDS,
        CLEARING_ROUNDS,
        ("partners", "settlement"),
        ("renewals",),
        h.hexdigest(),
        (("partners", 14), ("renewals", 14), ("settlement", 14)),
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

    def judge_records(self, *, detail=False):
        cp = self.world.checkpoint()
        opening = loads(dict(cp.initial_conditions)["county"])
        opening.pop("traffic")
        weeks, clearing = [], []
        for event in cp.events:
            if event.accepted:
                for key, payload in event.conditions:
                    if key == "case_book":
                        row = loads(payload)
                        if detail:
                            for k in ("project", "natural"):
                                row[k] = expand(row[k])
                        weeks.append(row)
                    elif key == "clearing":
                        clearing.append(loads(payload))
        return {"opening": opening, "weeks": weeks, "clearing": clearing}
