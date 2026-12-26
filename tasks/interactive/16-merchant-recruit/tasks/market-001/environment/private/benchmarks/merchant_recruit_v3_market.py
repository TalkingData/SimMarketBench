"""Regional instant retail. Two matched books, three platforms, one finite shop shelf."""

from base64 import b64decode, b64encode
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
from json import dumps, loads
from pathlib import Path
from zlib import compress, decompress

import numpy as np

from marketing_sim import (
    adstock,
    calendar_market,
    macro,
    operating_account,
    receivables,
    reservations,
    retail_orders,
    sampling,
    world,
)

VERSION = "3.0.0"
ROUNDS, CLEARING_ROUNDS, OPERATING_DAYS = 12, 2, 84
CLEARING_PERIOD_UNIT = "week"
DISTRICTS = tuple(f"D{i:02d}" for i in range(1, 19))
SLOTS = ("day", "night")
CATEGORIES = ("grocery", "fresh", "beverage", "care", "home", "pet")
CELLS, GROUPS, SHOPS, INCUMBENTS = 36, 216, 648, 864
PANELS, HOUSEHOLDS_PER_PANEL = 24_000, 10
# Synthetic campaign contract: 5,000 yuan per district for all twelve weeks.
OPENING, CONTRACT = 200_000_000, 9_000_000
FIELD_HOURS, VISIT, SETUP, SUPPORT = 960, 8000, 20000, 10000
SHIFTS, SHIFT_COST, SHIFT_ORDERS = 80, 6000, 20
SERVICE_FEE, RIDER_FEE = 800, 300
BOOK_FEE, BORROW, MOVE = 75, 2_000, 300
SERVICE = ("none", "assortment", "picking")
MAX_SAFE_INTEGER = 2**53 - 1
STATUS = ("prospect", "onboarding", "active", "dormant", "expired")


class InvalidAction(ValueError):
    pass


def weekly_tape(seed, week):
    rng = sampling.stream(seed, "merchant-week-v3", week)
    # Matched household choices, arrival priorities, signing, interruptions,
    # rival targeting, stock, courier availability and allocation offsets.
    n = 2 * PANELS + 6 * SHOPS + 10 * GROUPS + 6 * CELLS
    return b64encode(rng.integers(65536, size=n, dtype="<u2").tobytes()).decode()


def read_tape(encoded):
    p, q, r = 2 * PANELS, 6 * SHOPS, 10 * GROUPS
    draws = np.frombuffer(b64decode(encoded), dtype="<u2") / 65536
    return (
        draws[:PANELS],
        draws[PANELS:p],
        draws[p : p + q].reshape(6, SHOPS),
        draws[p + q : p + q + r].reshape(10, GROUPS),
        draws[p + q + r :].reshape(6, CELLS),
    )


def record(conditions, key, receipt):
    # Never use a historical receipt to determine a new allocation or payment.
    if conditions.get(key, lambda: receipt) != receipt:
        raise ValueError(f"replayed {key} differs from committed receipt")


def allocate(counts, maximum, offset):
    return list(
        sampling.apportion(dict(enumerate(counts.tolist())), int(maximum), offset=float(offset)).values()
    )


class Books:
    """The candidate stores already serve both rivals before our first visit."""

    def __init__(self, data, accounts):
        self.accounts = accounts
        self.group = np.array(data["group"])
        self.shops = np.argsort(self.group, kind="stable").reshape(GROUPS, 3)
        self.capacity = np.array(data["capacity"])
        self.margin = np.array(data["margin"])
        self.actual_margin = np.array(data["actual_margin"])
        self.households = np.repeat(np.arange(GROUPS), data["panels"])
        self.demand = np.array(data["demand"])
        self.base_stock = np.array(data["base_stock"])
        self.riders = np.array(data["riders"])
        self.last_riders = self.riders[0]
        self.allowance = np.array(data["allowance"])
        self.retarget = np.array(data["retarget"])
        self.regions = np.array(data["regions"])
        self.priority = np.array(data["priority"])
        self.willingness = np.array(data["willingness"]) + data["climate"]
        self.readiness = np.array(data["readiness"])
        self.pick_memory = adstock.Adstock(np.zeros(SHOPS), retention=0.50)
        self.specialty = np.array(data["specialty"])
        self.fee = np.array(data["fee"])
        self.independent = np.array(data["independent"])
        self.trend = np.array(data["trend"])
        self.network = np.array(data["network"])
        self.coupon_value = np.where(self.specialty == 0, 0.82, np.where(self.specialty == 1, 0.22, 1.72))
        self.noise = np.array(data["noise"])
        self.refusals = np.zeros(SHOPS, int)
        self.status = np.zeros(SHOPS, int)
        self.staffed = np.zeros(SHOPS, int)
        self.matched = np.zeros(SHOPS, int)
        self.rights = {}
        self.locked = np.zeros((2, SHOPS), int)
        self.booked = np.zeros_like(self.locked)
        self.booking_fee_fen = np.zeros(2, int)
        self.refill = adstock.Adstock(np.zeros(3 * GROUPS), retention=0.46)
        self.week = 0
        self.signed = np.zeros(SHOPS, int)
        self.activation = np.zeros(SHOPS, int)
        self.until = np.zeros(SHOPS, int)
        self.rate = np.zeros(SHOPS, int)
        self.last_support = np.zeros(SHOPS, int)
        self.ever = np.zeros(SHOPS, int)
        self.streak = np.zeros(SHOPS, int)
        self.presence = adstock.Adstock(np.zeros(SHOPS), retention=0.56)
        self.rival_campaign = adstock.Adstock(np.zeros(2 * CELLS), retention=0.55)
        self.posted = np.zeros((3, SHOPS), int)
        self.sales = np.zeros_like(self.posted)
        self.yield_fen = np.zeros_like(self.posted)
        self.requests = np.zeros((3, GROUPS), int)
        self.delivered = np.zeros_like(self.requests)
        self.stockouts = np.zeros_like(self.requests)
        self.rider_misses = np.zeros_like(self.requests)
        self.loyalty = np.zeros((3, PANELS))
        self.purchased = np.zeros_like(self.loyalty, dtype=int)
        self.orders = self.repeats = 0
        self.schedule(1)

    def schedule(self, week):
        # Dispatch rosters and supplier plans are posted before actual delivery.
        phase = (week - 1) // 3
        self.plan = self.base_stock[phase] + self.refill.values.reshape(3, GROUPS)
        self.roster = self.riders[phase]
        self.locked.fill(0)
        for shop in range(SHOPS):
            side = self.rights.get((week, shop))
            if side is not None:
                self.locked[side, shop] = self.capacity[shop] // 2
        alternatives = self.sales[1:].sum(0) / self.capacity
        appetite = 95 * (alternatives - 0.58) + 65 * self.noise[week - 1, 0]
        self.ask = np.maximum(
            0,
            appetite
            + self.fee
            + self.locked.sum(0) * 0.32
            - 105 * (self.trend[phase, 0] - 1.08)
            - self.network[phase]
            + np.minimum(2, self.refusals) * 7,
        )
        signals = self.noise[week - 1]
        self.ask_report = np.maximum(
            0, self.ask + np.rint(42 * signals[1] + 45 - self.coupon_value * 0.19 * self.capacity)
        ).astype(int)
        # A shop's declared bottleneck can differ from its day-of-delivery one.
        self.need = np.where(
            self.specialty > 0, self.specialty, np.where(self.posted[0] > self.sales[0] * 1.35, 1, 2)
        )
        self.need = np.where(signals[1] < -0.60, 3 - self.need, self.need)
        self.request = np.where(signals[2] < -0.6, 0, np.where(signals[2] > 0.73, 3 - self.need, self.need))

    def book_stock(self, week, rank):
        # One dedicated picking line per shop. A funded bid wins both dated
        # slots or neither. Unused stock does not generate a refund.
        duration = min(2, ROUNDS - week)
        dates = range(week + 1, week + duration + 1)
        quota = self.capacity // 2
        price = quota * duration * BOOK_FEE
        funds = self.rival_budget * 17 // 100
        floor = price.min()

        def authorize(side, amount):
            if funds[side] < amount:
                return False
            funds[side] -= amount
            self.booking_fee_fen[side] += amount
            return True

        for shop in np.argsort(-rank.max(0), kind="stable"):
            i = int(shop)
            if (week + 1, i) in self.rights:
                continue
            bids = [
                (side, rank[side, i], price[i])
                for side in range(2)
                if rank[side, i] > 32 and funds[side] >= price[i]
            ]
            winner = reservations.award_exclusive_term(
                self.rights, [(due, i) for due in dates], bids, authorize
            )
            if winner is not None:
                self.booked[winner, i] = quota[i]
            if funds.max() < floor:
                break

    def rival_offer(self, tape):
        # Each desk sees its own lost orders and changes in its own shelf. Neither
        # sees today's invitations or the competitor's sealed response.
        g, cell = self.group, self.group // 6
        spare = self.last_riders[1:] - self.delivered[1:].reshape(2, CELLS, 6).sum(2)
        shortage = self.stockouts[1:].reshape(2, CELLS, 6).sum(2)
        recoverable = np.minimum(spare, shortage)
        lost = np.maximum(0, 0.44 * self.capacity - self.posted[1:])
        sell = (self.sales[1:] + 8) / (self.posted[1:] + 12)
        urgency = (self.stockouts[1:, g] + lost * sell) * np.minimum(1, (spare[:, cell] + 10) / 70)
        # Existing high-throughput stores can earn a defence bid even when
        # a district is not yet recording stockouts.
        urgency += lost * self.retarget[:, None] * sell
        self.rival_campaign.decay()
        self.rival_campaign.add((recoverable / 250).ravel())
        reach = self.rival_campaign.values.reshape(2, CELLS)[:, cell]
        urgency += 0.12 * self.sales[1:]
        rank = (urgency * (0.4 + sell) + 55 * reach + 10) * self.priority[:, cell] * (0.6 + tape[2][4:6])
        bids = np.rint(np.minimum(355, 60 + 0.95 * rank)).astype(int)
        self.rival_budget = np.minimum(
            [a.available for a in self.accounts[1:]],
            self.allowance + self.delivered[1:].sum(1) * 35,
        )
        self.booked.fill(0)
        self.booking_fee_fen.fill(0)
        if 0 < self.week < ROUNDS:
            self.book_stock(self.week, rank)
        # Commit only fully funded bids, reserving for every sellable unit.
        result = np.zeros_like(bids)
        for side, order in enumerate(np.argsort(-rank, kind="stable")):
            funded = (
                np.cumsum(bids[side, order] * self.capacity[order])
                <= self.rival_budget[side] - self.booking_fee_fen[side]
            )
            selected = order[funded]
            result[side, selected] = bids[side, selected]
        return result

    def split_stock(self, rates, week):
        gap = self.stockouts[0, self.group] / np.maximum(1, self.requests[0, self.group])
        prior = self.actual_margin * np.vstack((0.5 + 0.40 * gap, np.full((2, SHOPS), 0.60)))
        # Last realised yield excludes expired subsidies. A shop can shift its
        # whole catalogue, but no unit may be promised to two platforms.
        earned = (self.yield_fen + 35 * prior) / (self.posted + 35)
        exposure = np.minimum(1, self.presence.values)
        utility = earned + rates
        picking = np.minimum(1, self.pick_memory.values)
        utility[0] += (260 * exposure + 40 * picking) * (1 - 0.6 * self.independent)
        utility[0] += (
            90 * self.independent + self.network[max(0, (week - 1) // 3)] - 55 * (week == self.activation)
        )
        utility[0] -= np.minimum(2, self.refusals) * 12
        shares = np.exp(np.clip(utility / 270, -12, 12))
        shares[0] *= self.status == 2
        online = np.floor(self.capacity * (0.65 + 0.18 * self.readiness + 0.17 * picking)).astype(int)
        free = online - self.locked.sum(0)
        cumulative = np.rint(shares.cumsum(0) * free / shares.sum(0)).astype(int)
        posted = np.diff(cumulative, axis=0, prepend=0)
        posted[1:] += self.locked
        return posted

    def clear(self, week, tape, rates, shifts, weak):
        choices, priority, _, local, cells = tape
        posted = self.split_stock(rates, week)
        self.last_rates = rates
        phase = max(0, (week - 1) // 3)
        wave = self.regions[phase]
        # Incumbent stock and courier capacity move separately from local demand.
        self.incumbent = np.rint(self.plan * (0.78 + 0.44 * local[:3])).astype(int)
        riders = np.rint(self.roster * (0.94 + 0.12 * cells[:3])).astype(int)
        riders[0] += shifts * SHIFT_ORDERS
        self.last_riders = riders
        stock = self.incumbent + posted[:, self.shops].sum(2)
        unmet = (self.stockouts + self.rider_misses) / np.maximum(1, self.requests)
        interest = self.demand * self.trend[phase, :, None] * np.repeat(wave, 6) * (0.77 if weak else 1)
        weights = interest * (0.68 + 0.0016 * np.minimum(stock, 420)) * (1 - 0.34 * unmet)
        weights *= 0.86 + 0.28 * local[3:6]
        scores = weights[:, self.households] + self.loyalty * 0.96
        requests = retail_orders.matched_unit_choices(
            scores[0], scores[1:].T, outside_weight=1.72, draws=choices
        )
        self.loyalty.fill(0)
        self.sales.fill(0)
        repeats = []
        for side, selected in enumerate(requests):
            # Each sampled basket represents ten households. Capacity can split
            # the panel: retain the actual number who received the order.
            groups = self.households[selected]
            wanted = np.bincount(groups, minlength=GROUPS) * HOUSEHOLDS_PER_PANEL
            self.requests[side] = wanted
            self.stockouts[side] = np.maximum(0, wanted - stock[side])
            served = np.minimum(wanted, stock[side]).reshape(CELLS, 6)
            for cell in np.flatnonzero(served.sum(1) > riders[side]):
                served[cell] = allocate(served[cell], riders[side, cell], cells[3 + side, cell])
            self.delivered[side] = served.ravel()
            self.rider_misses[side] = wanted - self.stockouts[side] - served.ravel()
            arrival = np.argsort(groups + priority[selected], kind="stable")
            served_before = np.cumsum(wanted) - wanted
            skip = HOUSEHOLDS_PER_PANEL * np.arange(len(selected)) - served_before[groups]
            filled = np.clip(served.ravel()[groups] - skip, 0, HOUSEHOLDS_PER_PANEL)
            buyers = selected[arrival]
            self.loyalty[side, buyers] = filled / HOUSEHOLDS_PER_PANEL
            previous = self.purchased[side, buyers]
            repeats.append(int(np.minimum(previous, filled).sum()))
            self.purchased[side, buyers] = np.maximum(previous, filled)
            # Common offset in the live and natural books, positional order
            # incumbent first, then the three stores in ascending application ID.
            pools = np.column_stack((self.incumbent[side], posted[side, self.shops]))
            for g in np.flatnonzero((stock[side] > self.delivered[side]) & (pools[:, 1:].sum(1) > 0)):
                pools[g] = allocate(pools[g], self.delivered[side, g], local[6 + side, g])
            self.sales[side, self.shops] = pools[:, 1:]
        # A prior shortage brings incumbent replenishment on the next route.
        # Orders transferred to entrants reduce the old shelf's refill signal.
        self.refill.decay()
        self.refill.add((0.095 * np.minimum(self.stockouts, 260)).ravel())
        self.posted = posted
        self.payouts = self.sales * rates
        self.yield_fen = self.sales * self.actual_margin - 40 * posted - 250 * (posted > 0)
        self.estimated_profit = (
            self.sales[0] * (self.margin + rates[0]) - 40 * posted[0] - 250 * (posted[0] > 0)
        )
        self.streak = (self.streak + 1) * (self.sales[0] > 0)
        self.ever += self.sales[0]
        orders = int(self.delivered[0].sum())
        if week:
            self.orders += orders
            self.repeats += repeats[0]
        return orders, repeats[0]

    def retention(self, week, tape):
        # A low return, repeated service trouble or a richer rival shelf may
        # idle a counter before its first renewal. Dormancy is reversible.
        active = self.status == 2
        support = np.minimum(1, self.pick_memory.values + 0.80 * self.presence.values)
        net = self.yield_fen + self.payouts
        advantage = net[0] - 0.42 * net[1:].sum(0)
        trouble = np.clip(
            0.15
            - 0.13 * self.independent
            - advantage / 165000
            + 0.18 * (self.sales[0] < 14)
            + 0.10 * (1 - self.readiness)
            - 0.32 * support,
            0.01,
            0.86,
        )
        paused = active & (tape[2][2] < trouble)
        self.status[paused] = 3
        renewal = (self.signed > 0) & (self.until <= week)
        ended = renewal & ((self.status == 3) | (tape[2][3] < trouble * 0.5))
        self.status[ended] = 4
        self.until[renewal] = week + 1
        self.signed[ended] = self.activation[ended] = self.until[ended] = 0
        return int(paused.sum()), int(ended.sum())

    def ledger(self):
        rows = {
            "rates_fen": self.last_rates,
            "listed": self.posted,
            "sales": self.sales,
            "incumbent": self.incumbent,
            "requests": self.requests,
            "delivered": self.delivered,
            "rider_misses": self.rider_misses,
            "stockouts": self.stockouts,
            "riders": self.last_riders,
            "status": self.status,
            "signed": self.signed,
            "contract_until": self.until,
            "activation": self.activation,
            "last_support": self.last_support,
            "lifetime_orders": self.ever,
            "streak": self.streak,
            "rival_budget_fen": self.rival_budget,
            "locked": self.locked,
            "booked": self.booked,
            "booking_fee_fen": self.booking_fee_fen,
            "matched": self.matched,
            "request": self.request,
            "need": self.need,
            "refusals": self.refusals,
            "staffed": self.staffed,
            "ask": self.ask.round(),
            "ask_report": self.ask_report,
            "scheduled_stock": self.plan.round(),
            "scheduled_riders": self.roster.round(),
        }
        packed = np.concatenate([x.ravel() for x in rows.values()]).astype("<i4")
        return dict(
            shapes=[[k, list(x.shape)] for k, x in rows.items()],
            rows=b64encode(compress(packed.tobytes(), 1)).decode(),
        )


def expand(ledger):
    rows = np.frombuffer(decompress(b64decode(ledger["rows"])), dtype="<i4")
    result, pos = {}, 0
    for key, shape in ledger["shapes"]:
        n = int(np.prod(shape))
        result[key] = rows[pos : pos + n].reshape(shape).tolist()
        pos += n
    return result


class Rules:
    calendar_conditions = None

    def __init__(self, seed):
        self.seed, self.week = seed, 1
        self.accounts = [operating_account.OperatingAccount(OPENING) for _ in range(6)]
        self.account, self.baseline = self.accounts[0], self.accounts[3]
        self.account.charge_due(CONTRACT, "contract")
        self.queues = {"opening": defaultdict(list)}
        self.receipt = {}
        self.staffing = [320, 320, 320]

    def opening(self):
        rng = sampling.stream(self.seed, "merchant-city-v3")
        # The market covers participating households, not a fresh population
        # for each store. Every household has one primary basket and time slot.
        size = np.repeat(rng.uniform(0.75, 1.25, CELLS), 6) * rng.uniform(0.62, 1.38, GROUPS)
        size *= np.repeat(np.tile([1.3, 0.7], 18), 6)
        panels = rng.multinomial(PANELS, size / size.sum())
        size = panels / panels.mean()
        # Supplier restocks follow independent district routes. A lasting shortage
        # in a thin catalogue and a temporary empty shelf can look alike.
        persistence = rng.uniform(0.01, 0.18)
        deficit = rng.uniform(0.48, 0.72, (4, 1))
        structural = rng.random(GROUPS) < persistence
        usual = rng.random(GROUPS) < deficit[0]
        gaps = np.where(structural, usual, rng.random((4, GROUPS)) < deficit)
        stock = rng.integers(300, 480, (4, GROUPS))
        stock[gaps] = rng.integers(18, 98, gaps.sum())
        base_stock = np.concatenate((stock[:, None], rng.integers(45, 160, (4, 2, GROUPS))), axis=1) * size
        riders = rng.integers(1220, 1930, (3, CELLS)) * size.reshape(CELLS, 6).mean(1)
        riders[0] *= rng.uniform(0.85, 1.48)
        # District roster changes last longer than a one-week dispatch.
        riders = riders * rng.uniform(0.85, 1.18, (4, 3, CELLS))
        group = rng.permutation(np.repeat(np.arange(GROUPS), 3))
        margin = rng.integers(420, 900, SHOPS)
        demand = rng.uniform(0.70, 1.45, (3, GROUPS))
        # Opening conditions precede the next procurement season.
        trend = np.ones((4, 3))
        trend[0, 0] = rng.uniform(0.96, 1.14)
        boom = rng.uniform(-1.0, 1.0)
        trend[1:, 0] = (1.18 + boom * 0.49) * rng.uniform(0.84, 1.16, 3)
        # Integration savings ease setup in yuan and the cost of picking
        # each stocked line in fen. Intensity varies across procurement cycles.
        network = np.array([0, *rng.uniform(0.70, 1.14, 3)]) * (52 + 142 * boom + rng.uniform(-68, 68))
        riders[0, 0] *= 1.08 / (riders[0, 0].mean() / 1600)
        riders[1:, 0] *= 1.03 + 0.10 * boom
        base_stock[1:, 0] *= 1.05 - 0.22 * boom
        independent = rng.random(SHOPS) < 0.5
        regions = rng.uniform(0.7, 1.38, (4, CELLS))
        # Phase-level variation at the distribution centre combines with
        # neighbourhood demand and standing dispatch rosters.
        for w in range(4):
            local = rng.permutation([0.55, 1, 1.7])
            regions[w] *= np.repeat(local, 12)
            base_stock[w, 0] *= np.repeat(1.82 - 0.78 * local, 72)
            riders[w, 0] *= np.repeat(0.60 + 0.4 * local, 12)
        noise = rng.uniform(-1, 1, (ROUNDS, 3, SHOPS)).round(3)
        return dict(
            panels=panels.tolist(),
            group=group.tolist(),
            capacity=np.rint(rng.integers(145, 395, SHOPS) * np.where(group // 6 % 2, 0.78, 1.22))
            .astype(int)
            .tolist(),
            margin=margin.tolist(),
            actual_margin=(margin + rng.integers(-170, 171, (3, SHOPS))).tolist(),
            riders=riders.tolist(),
            base_stock=base_stock.tolist(),
            demand=demand.tolist(),
            regions=regions.tolist(),
            noise=noise.tolist(),
            specialty=rng.integers(0, 3, SHOPS).tolist(),
            fee=np.where(independent, rng.integers(0, 112, SHOPS), rng.integers(190, 490, SHOPS)).tolist(),
            independent=independent.tolist(),
            trend=trend.tolist(),
            network=network.tolist(),
            priority=rng.uniform(0.45, 1.55, (2, CELLS)).tolist(),
            allowance=rng.integers(1500000, 9000000, 2).tolist(),
            retarget=rng.uniform(0.3, 2.4, 2).tolist(),
            willingness=rng.uniform(-0.35, 0.35, SHOPS).tolist(),
            readiness=rng.uniform(0.1, 0.95, SHOPS).tolist(),
            visit_hours=rng.integers(12, 25, SHOPS).tolist(),
            support_hours=rng.integers(6, 13, SHOPS).tolist(),
            report=(rng.random(SHOPS) < 0.6).tolist(),
            quote=(rng.random(SHOPS) < 0.8).tolist(),
            cycle=macro.BusinessCycle.markov(
                self.seed, range(1, ROUNDS + 1), stay_normal=0.82, stay_weak=0.62
            ).changes,
            history=weekly_tape(self.seed, 0),
            climate=float(rng.uniform(-0.42, 0.56)),
        )

    def initialize_calendar(self, conditions):
        self.data = data = conditions.get("handover", self.opening)
        self.cycle = macro.BusinessCycle(data["cycle"])
        self.live = Books(data, self.accounts[:3])
        self.control = Books(data, self.accounts[3:])
        tape = read_tape(data["history"])
        for book in (self.live, self.control):
            rates = np.vstack((np.zeros(SHOPS, int), book.rival_offer(tape)))
            book.clear(0, tape, rates, np.zeros(CELLS, int), False)
        record(conditions, "handover_book", self.live.ledger())
        for book in (self.live, self.control):
            book.schedule(1)
        observation = dumps(self.view("operator"), separators=(",", ":")).encode()
        record(conditions, "opening_observation", b64encode(compress(observation, 1)).decode())

    def view(self, actor):
        if actor != "operator" or self.week > ROUNDS:
            raise ValueError("no open merchant decision")
        book, data = self.live, self.data
        cells, merchants = [], []
        for cell in range(CELLS):
            rows = []
            for i, category in enumerate(CATEGORIES):
                g = 6 * cell + i
                rows.append(
                    dict(
                        category=category,
                        scheduled_stock=round(book.plan[0, g]),
                        requests=int(book.requests[0, g]),
                        delivered=int(book.delivered[0, g]),
                        stockouts=int(book.stockouts[0, g]),
                        rider_misses=int(book.rider_misses[0, g]),
                    )
                )
            cells.append(
                dict(
                    district=DISTRICTS[cell // 2],
                    slot=SLOTS[cell % 2],
                    rider_capacity=int(book.last_riders[0, cell]),
                    scheduled_riders=round(book.roster[0, cell]),
                    categories=rows,
                )
            )
        bands = book.sales[1:].sum(0) // 5 * 5
        reserved = book.locked.sum(0) // 5 * 5
        for i, g in enumerate(data["group"]):
            band = int(bands[i])
            merchants.append(
                dict(
                    id=i + 1,
                    district=DISTRICTS[g // 12],
                    slot=SLOTS[g // 6 % 2],
                    category=CATEGORIES[g % 6],
                    weekly_capacity=data["capacity"][i],
                    unit_margin_fen=data["margin"][i],
                    visit_hours=data["visit_hours"][i],
                    support_hours=data["support_hours"][i],
                    service_request=SERVICE[book.request[i]],
                    requested_bonus_yuan=int(book.ask_report[i])
                    if not book.signed[i] and data["quote"][i]
                    else None,
                    reserved_band=[int(reserved[i]), int(reserved[i]) + 4] if data["report"][i] else None,
                    joined=bool(book.signed[i]),
                    last_orders=int(book.sales[0, i]),
                    last_listed_units=int(book.posted[0, i]),
                    rival_orders_band=[band, band + 4] if data["report"][i] else None,
                    last_own_profit_fen=int(book.estimated_profit[i]),
                    consecutive_weeks=int(book.streak[i]),
                    status=STATUS[book.status[i]],
                    activation_week=int(book.activation[i]),
                    contract_until=int(book.until[i]),
                    lifetime_orders=int(book.ever[i]),
                    last_support_week=int(book.last_support[i]),
                )
            )
        return dict(
            round=self.week,
            rounds=ROUNDS,
            cash_fen=self.account.cash,
            available_cash_fen=self.account.available,
            held_fen=self.account.held,
            receivable_fen=self.account.receivable,
            field_hours=FIELD_HOURS,
            dispatch_shifts=SHIFTS,
            cells=cells,
            staffing=self.staffing.copy(),
            merchants=merchants,
            last_receipt=self.receipt.copy(),
        )

    def validate(self, action):
        keys = {"recruit", "support", "dispatch", "service", "staffing"}
        if type(action) != dict or action.keys() - keys or any(type(row) != list for row in action.values()):
            raise InvalidAction("unknown action or invalid list")
        plan = action.get("staffing", self.staffing)
        if len(plan) != 3 or any(type(h) is not int or h < 0 for h in plan) or sum(plan) != FIELD_HOURS:
            raise InvalidAction("invalid next week staffing")
        if self.week == ROUNDS:
            plan = self.staffing
        seen, cells = set(), set()
        hours = [0, 0, 0]
        cover = shifts = 0
        for row in action.get("recruit", []):
            if type(row) != dict or row.keys() - {"merchant", "bonus_yuan", "per_order_yuan"}:
                raise InvalidAction("invalid recruitment fields")
            merchant = row.get("merchant")
            if type(merchant) != int or not 1 <= merchant <= SHOPS or merchant in seen:
                raise InvalidAction("invalid or duplicate recruitment merchant")
            seen.add(merchant)
            bonus, rate = row.get("bonus_yuan", 0), row.get("per_order_yuan", 0)
            if any(type(x) != int or not 0 <= x <= MAX_SAFE_INTEGER for x in (bonus, rate)):
                raise InvalidAction("expected nonnegative safe integer terms")
            i = merchant - 1
            if not self.live.signed[i]:
                hours[self.data["group"][i] // 72] += self.data["visit_hours"][i]
                cover += (
                    VISIT + SETUP + 100 * (bonus + rate * self.data["capacity"][i] * min(2, ROUNDS - self.week))
                )
        support = list(action.get("support", []))
        for row in action.get("service", []):
            if type(row) != dict or row.keys() != {"merchant", "kind"} or row["kind"] not in SERVICE[1:]:
                raise InvalidAction("invalid service type")
            support.append(row["merchant"])
        if any(type(i) != int or not 1 <= i <= SHOPS for i in support) or len(set(support)) != len(support):
            raise InvalidAction("invalid or duplicate support merchant")
        for merchant in support:
            if self.live.signed[merchant - 1] or merchant in seen:
                hours[self.data["group"][merchant - 1] // 72] += self.data["support_hours"][merchant - 1]
                cover += SUPPORT
        cover += sum(max(0, h - s) for h, s in zip(hours, self.staffing, strict=True)) * BORROW
        cover += sum(max(0, h - s) for h, s in zip(plan, self.staffing, strict=True)) * MOVE
        for row in action.get("dispatch", []):
            if type(row) != dict or row.keys() != {"district", "slot", "shifts"}:
                raise InvalidAction("invalid dispatch fields")
            cell = row["district"], row["slot"]
            n = row["shifts"]
            if cell[0] not in DISTRICTS or cell[1] not in SLOTS or cell in cells or type(n) != int or n < 0:
                raise InvalidAction("invalid or duplicate dispatch assignment")
            cells.add(cell)
            shifts += n
        if sum(hours) > FIELD_HOURS or shifts > SHIFTS or cover + shifts * SHIFT_COST > self.account.available:
            raise InvalidAction("field hours, dispatch pool or available cash exceeded")

    def begin(self, action):
        self.validate(action)
        self.action = action
        self.activated = 0

    def resolve(self, name, item, week):
        if week <= ROUNDS:
            self.live.status[item] = 2
            self.activated += 1

    def sign(self, week, tape, rivals):
        book = self.live
        bonus, rate, visit = np.zeros((3, SHOPS), int)
        for row in self.action.get("recruit", []):
            i = row["merchant"] - 1
            if not book.signed[i]:
                visit[i] = 1
                bonus[i] = row.get("bonus_yuan", 0)
                rate[i] = row.get("per_order_yuan", 0)
        rival_income = np.maximum(0, book.yield_fen[1:]).sum(0) / book.capacity
        duty = visit * self.data["visit_hours"]
        used = np.bincount(book.group // 72, weights=duty, minlength=3)
        cover = np.minimum(1.0, np.array(self.staffing) / np.maximum(1, used))
        # Travelling agents need a longer handover to open new catalogues.
        onsite = book.readiness + 0.18 * book.independent - 0.90 * (1 - cover[book.group // 72])
        lag = 1 + (tape[2][1] > onsite).astype(int)
        eligible = np.maximum(0, min(2, ROUNDS - week) - lag + 1)
        offered = bonus + 0.17 * book.capacity * rate * eligible * book.coupon_value
        switching = book.ask + 0.045 * rival_income + 0.09 * rivals.max(0)
        p = 1 / (1 + np.exp(np.clip((switching - offered) / 34 - 2 * book.willingness, -24, 24)))
        signed = (visit > 0) & (tape[2][0] < p)
        book.refusals += (visit > 0) & ~signed
        book.signed[signed] = week
        book.status[signed] = 1
        book.activation[signed] = week + lag[signed]
        book.until[signed] = week + 4
        if week < ROUNDS:
            book.rate[signed] = 100 * rate[signed]
        for i in np.flatnonzero(signed):
            self.queues["opening"][int(book.activation[i])].append(int(i))
        book.staffed.fill(0)
        for merchant in self.action.get("support", []):
            book.staffed[merchant - 1] = 3
        for row in self.action.get("service", []):
            book.staffed[row["merchant"] - 1] = SERVICE.index(row["kind"])
        book.staffed[book.signed == 0] = 0
        supported = book.staffed > 0
        book.matched = (book.staffed == book.request) & supported
        duty = visit * self.data["visit_hours"] + supported * self.data["support_hours"]
        used = np.bincount(book.group // 72, weights=duty, minlength=3).astype(int)
        self.borrowed = int(np.maximum(0, used - self.staffing).sum())
        # Temporary teams can cover visits but command fewer specialist hours.
        coverage = np.minimum(1.0, np.array(self.staffing) / np.maximum(1, used))
        skill = 0.32 + 0.68 * coverage[book.group // 72]
        for kind, memory in ((1, book.presence), (2, book.pick_memory)):
            memory.decay()
            impact = np.where(book.need == kind, 1.6, 0.05)
            memory.add(skill * np.where(book.staffed == kind, impact, 0.12 * (book.staffed == 3)))
        self.next_staff = self.action.get("staffing", self.staffing).copy() if week < ROUNDS else self.staffing
        self.moved = sum(max(0, h - s) for h, s in zip(self.next_staff, self.staffing, strict=True))
        book.last_support[supported] = week
        recovered = (book.status == 3) & supported
        book.status[recovered] = 2
        self.activated += int(recovered.sum())
        self.visits = int(visit.sum())
        self.joined = int(signed.sum())
        self.bonus = int(bonus[signed].sum()) * 100
        self.supported = int(supported.sum())
        self.shifts = np.zeros(CELLS, int)
        for row in self.action.get("dispatch", []):
            cell = DISTRICTS.index(row["district"]) * 2 + SLOTS.index(row["slot"])
            self.shifts[cell] = row["shifts"]

    def trade(self, venue, week):
        if venue == "offers":
            self.tape = read_tape(self.calendar_conditions.get("week", lambda: weekly_tape(self.seed, week)))
            for book in (self.live, self.control):
                book.week = week
            self.bids = [book.rival_offer(self.tape) for book in (self.live, self.control)]
            self.sign(week, self.tape, self.bids[0])
            return
        weak = self.cycle.state_at(week) == "weak"
        market = self.live
        for book, rivals in zip((market, self.control), self.bids, strict=True):
            rates = np.vstack(
                (book.rate * (book.signed > 0) * (book.signed < week) * (week <= book.signed + 2), rivals)
            )
            shifts = self.shifts if book is market else np.zeros(CELLS, int)
            orders, repeats = book.clear(week, self.tape, rates, shifts, weak)
            if book is market:
                paused, ended = market.retention(week, self.tape)
                self.post_expenses(week, orders, repeats, paused, ended)
            for side, account in enumerate(book.accounts):
                if side:
                    account.charge_due(int(book.booking_fee_fen[side - 1]), "booking")
                    account.charge_due(int(book.payouts[side].sum()), "order_incentive")
                completed = int(book.delivered[side].sum())
                ref = f"shipping-{week}"
                account.reserve(ref, 0, settlement_lag=2)
                account.invoice(ref, amount=completed * SERVICE_FEE, expense=0, category="service")
                account.charge_due(completed * RIDER_FEE, "rider")

    def post_expenses(self, week, orders, repeats, paused, ended):
        book, account = self.live, self.account
        # Keep next week's guarantees intact even if compulsory rider charges
        # exhausted previously authorised working capital.
        for ref in tuple(account.holds):
            if ref.startswith(f"{week}-"):
                account.release(ref)
        commitments = book.rate * book.capacity * (book.signed == week)
        for due in range(week + 1, min(ROUNDS, week + 2) + 1):
            if int(commitments.sum()) and not account.reserve(
                f"{due}-{week}", int(commitments.sum()), settlement_lag=0
            ):
                raise RuntimeError("authorized subsidy cover unavailable")
        shifts = int(self.shifts.sum())
        charges = dict(
            visits=self.visits * VISIT,
            setup=self.joined * SETUP,
            bonus=self.bonus,
            order_incentive=int(book.payouts[0].sum()),
            support_cost=self.supported * SUPPORT,
            dispatch=shifts * SHIFT_COST,
            staffing=self.moved * MOVE + self.borrowed * BORROW,
        )
        for category, amount in charges.items():
            account.charge_due(amount, category)
        self.receipt = dict(
            week=week,
            visits=self.visits,
            joined=self.joined,
            supported=self.supported,
            activated=self.activated,
            dormant=paused,
            expired=ended,
            shifts=shifts,
            orders=orders,
            repeat_orders=repeats,
            platform_receipts_fen=orders * SERVICE_FEE,
            rider_cost_fen=orders * RIDER_FEE,
            recruit_cost_fen=charges["visits"],
            setup_cost_fen=charges["setup"],
            bonus_fen=self.bonus,
            order_incentive_fen=charges["order_incentive"],
            support_cost_fen=charges["support_cost"],
            dispatch_cost_fen=charges["dispatch"],
            staffing_cost_fen=charges["staffing"],
            borrowed_hours=self.borrowed,
            moved_hours=self.moved,
            matched_services=int(book.matched.sum()),
        )

    def close_window(self):
        pass

    def end_day(self, week):
        accounts = [
            dict(cash_fen=a.cash, held_fen=a.held, receivable_fen=a.receivable, remitted_fen=a.remitted)
            for a in self.accounts
        ]
        row = dict(week=week, accounts=accounts)
        if week <= ROUNDS:
            row.update(project=self.live.ledger(), natural=self.control.ledger(), receipt=self.receipt)
            row.update(staffing=self.staffing, next_staffing=self.next_staff)
            record(self.calendar_conditions, "merchant_ledger", row)
            self.staffing = self.next_staff
            if week < ROUNDS:
                for book in (self.live, self.control):
                    book.schedule(week + 1)
        else:
            record(self.calendar_conditions, "clearing_ledger", row)
        self.week += 1
        if week == ROUNDS + CLEARING_ROUNDS:
            a, b = self.account, self.baseline
            assert all(not (acct.held or acct.receivable) for acct in self.accounts)
            self.finished = dict(
                operating_rounds=ROUNDS,
                clearing_rounds=CLEARING_ROUNDS,
                operating_gain_fen=a.cash - b.cash,
                contract_fen=a.costs["contract"],
                platform_receipts_fen=a.remitted,
                baseline_receipts_fen=b.remitted,
                rider_cost_fen=a.costs["rider"],
                baseline_rider_cost_fen=b.costs["rider"],
                recruit_cost_fen=a.costs["visits"],
                setup_cost_fen=a.costs["setup"],
                bonus_fen=a.costs["bonus"],
                order_incentive_fen=a.costs["order_incentive"],
                support_cost_fen=a.costs["support_cost"],
                dispatch_cost_fen=a.costs["dispatch"],
                staffing_cost_fen=a.costs["staffing"],
                shifts=a.costs["dispatch"] // SHIFT_COST,
                orders=self.live.orders,
                baseline_orders=self.control.orders,
                repeat_orders=self.live.repeats,
                baseline_repeat_orders=self.control.repeats,
                effective_merchants=int(((self.live.status == 2) & (self.live.streak >= 2)).sum()),
                joined_merchants=int(np.count_nonzero(self.live.signed)),
                expired_merchants=int((self.live.status == 4).sum()),
                dormant_merchants=int((self.live.status == 3).sum()),
            )


@lru_cache(maxsize=1)
def definition():
    digest = sha256(Path(__file__).read_bytes())
    for module in (
        world,
        calendar_market,
        macro,
        operating_account,
        receivables,
        retail_orders,
        sampling,
        adstock,
        reservations,
    ):
        digest.update(Path(module.__file__).read_bytes())
    return calendar_market.CalendarDefinition(
        "merchant_recruit_v3",
        VERSION,
        (1,) * ROUNDS,
        CLEARING_ROUNDS,
        ("offers", "orders"),
        ("opening",),
        digest.hexdigest(),
    )


class Session:
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint)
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
        checkpoint = self.world.checkpoint()
        opening = {key: loads(payload) for key, payload in checkpoint.initial_conditions}
        if detail:
            opening["handover_book"] = expand(opening["handover_book"])
            opening["opening_observation"] = loads(decompress(b64decode(opening["opening_observation"])))
        weeks, clearing = [], []
        for event in checkpoint.events:
            if event.accepted:
                for key, payload in event.conditions:
                    if key == "merchant_ledger":
                        row = loads(payload)
                        if detail:
                            for book in ("project", "natural"):
                                row[book] = expand(row[book])
                        weeks.append(row)
                    elif key == "clearing_ledger":
                        clearing.append(loads(payload))
        return dict(opening=opening, weeks=weeks, clearing=clearing)
