"""Dated customer appointments and store production schedules on the common market calendar."""
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import outdoor_store_v13_market as prior
from benchmarks.outdoor_store_demand_shared import OutdoorDemand
from benchmarks.outdoor_store_v11_market import SHARE, allocate
from benchmarks.outdoor_store_v13_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim import pooled_reservations, reservation_options, reservations
from marketing_sim.pooled_reservations import PooledReservationBook
from marketing_sim.sampling import stream
from marketing_sim.world import build_world

VERSION = "2.0.0"


class SessionAudience(OutdoorDemand):
    def arriving_cohorts(self, count):
        r = self.market
        if not hasattr(r, "category_mix"):
            return super().arriving_cohorts(count)
        week = (r.day - 1) // 7
        urgent = round(count * r.urgency[week])
        return [allocate(n, r.category_mix[week]).tolist() for n in (urgent, count - urgent)]

    def production(self, action, live):
        return super().production(action, live) * self.market.content_hours / 3

    def demonstration_fit(self, basket):
        if basket > 1:
            return 1.
        r = self.market
        return .92 + (.065 * r.prepared_today * r.live_hours / 5 if r.live else 0.)

    def attendance(self, time_left, basket):
        return int(self.market.checked_in[time_left, basket])

    def record_attendee_orders(self, attending, visits, orders):
        self.market.booking_orders += round(orders * attending / visits)

    def reported_arrivals(self, live, entry_visits):
        return int(self.market.checked_in.sum())

    def attention_weights(self, action, live):
        r = self.market
        week = (r.day - 1) // 7
        peer_live = np.array([r.day in diary for diary in r.peer_diaries])
        base = .48 + .15 * self.recall.values
        attention = base + .20 * self.content.values
        attention[1:] += peer_live * (.42 + r.week_terms[week, 2])
        attention[0] *= r.appeal * r.organic_reach
        studio = (r.live_hours / 5) * (.12 + .095 * r.prepared_today) if live else 0.
        production = r.content_hours / 3
        paid = r.media_rate[week] * min(2., (action.get("media", 0) / 12857) ** .5) * .67
        attention[0] += studio * r.organic_reach + paid
        # A prepared session can reach new viewers. People who booked are accounted for separately.
        return [attention.tolist(), [.45, studio, .18 + production * self.content.values[0] + paid]]


class OperatingRules(prior.OperatingRules):
    audience_type = SessionAudience

    def __init__(self, seed, *, ordinary):
        super().__init__(seed, ordinary=ordinary)
        rng = stream(seed, "outdoor-store-production")
        self.organic_reach = float(rng.uniform(.20, 1.20))
        # Booking propensity, turnout in uncontested sessions, rival campaign reach.
        self.week_terms = rng.uniform([.06, .38, .07], [.24, .94, .58], (6, 3))
        self.category_mix = rng.dirichlet(self.mix * 22, 6)
        weekday = np.arange(1, ROUNDS + 1) % 7
        traffic = np.repeat(rng.uniform(.68, 1.30, 6), 7) * np.where(weekday >= 5, 1.4, .90)
        self.arrivals[1:] = rng.multinomial(int(self.arrivals[1:].sum()), traffic[1:] / traffic[1:].sum())
        self.peer_style = rng.uniform(.45, 1.55, (4, 3))
        self.slots_profile = rng.uniform(.2, 1., (ROUNDS + 1, 4))
        self.crew = PooledReservationBook({(shop, week): cap for week in range(6)
                                           for shop, cap in enumerate((40, 30, 26, 25, 29))})
        self.prep = 4
        self.peer_diaries = [{d for d in (1, 2, 3) if (d + j) % 3} for j in range(4)]
        for j, diary in enumerate(self.peer_diaries):
            for date in diary:
                self.team_hours(j+1, date, 5)
        # Rows represent absolute shopping deadlines; bookings are removed from the open pool.
        self.appointments = {}
        self.checked_in = np.zeros_like(self.demand)
        self.booked_today = self.cancelled_today = self.booked_returning = 0
        for date, quantity in self.notices.copy().items():
            self.enrol(date, quantity)

    def opening_arrays(self, names):
        super().opening_arrays((*names, "week_terms", "peer_style", "slots_profile", "category_mix"))

    def begin(self, action):
        if self.day == 1:
            self.organic_reach = self.condition("opening/local_reach", lambda: self.organic_reach)
            for date in (2, 5):
                self.appointments[date] = np.asarray(self.condition(
                    f"opening/bookings/{date}", lambda d=date: self.appointments[d].tolist()), dtype=int)
        super().begin(action)

    def enrol(self, date, requested):
        offset = date - self.day
        weights = self.demand - self.checked_in
        weights[:offset] = 0
        n = min(int(weights.sum()), requested)
        enrolled = allocate(n, weights.flatten()).reshape(weights.shape)
        # Largest-remainder rounding cannot exceed integer cohort sizes.
        known = np.minimum(enrolled, np.rint(enrolled * (self.seen - self.checked_in) / np.maximum(1, self.demand - self.checked_in)).astype(int))
        self.demand -= enrolled
        self.seen -= known
        self.seen[:] = np.minimum(self.seen, self.demand)
        due = self.appointments.setdefault(date, np.zeros((ROUNDS + 8, 4), dtype=int))
        due[self.day:self.day + len(enrolled)] += enrolled
        self.notices[date] = int(due.sum())
        return int(enrolled.sum()), int(known.sum())

    def team_hours(self, shop, day, request):
        resource = (shop, (day - 1) // 7)
        count = min(request, self.crew.available(resource))
        if count and not self.crew.reserve_interval(self.crew.select(resource, count)):
            raise RuntimeError("crew calendar conflict")
        return count

    def peer_plans(self):
        day = self.day
        proposals = []
        inventory = self.stock - self.locked
        cash = self.commerce.cash
        for j, diary in enumerate(self.peer_diaries):
            shop = j + 1
            dates = [d for d in range(day + 1, min(day + 3, ROUNDS) + 1)
                     if d not in diary and self.crew.available((shop, (d-1)//7)) >= 5]
            if not dates:
                continue
            fit, crowd, cost = self.peer_style[j]
            def value(d):
                # Only announced sessions and previously posted prices are public to a rival.
                overlap = sum(d in other for other in self.peer_diaries)
                promoted = d in self.slots
                price = self.offers.get(d, self.prior_prices)[0] / 699
                stock_fit = min(1.8, (inventory[shop, 0] + inventory[shop, 1]) / (430 * SHARE[shop]))
                return (self.slots_profile[d, j] + .42 * stock_fit + fit * promoted * price
                        - crowd * overlap * .28 - .35 * (d - day - 1))
            date = max(dates, key=value)
            fee = round((1100 + 650 * sum(date in other for other in self.peer_diaries)) * cost)
            if value(date) > 1.04 and cash[shop] >= fee * 100:
                proposals.append([j, date, fee])
        return proposals

    def publish(self, day):
        a = self.action
        previous = set(self.slots)
        super().publish(day)
        self.prepared_today = self.prep
        self.live_hours = self.team_hours(0, day, 5) if self.live else 0
        self.content_hours = self.team_hours(0, day, 3) if a.get("content") else 0
        spare = self.team_hours(0, day, min(3, max(0, 6 - self.live_hours - self.content_hours)))
        self.prep = min(10, (0 if self.live else self.prep) + spare)
        week = (day - 1) // 7
        self.checked_in.fill(0)
        self.booking_orders = 0
        self.cancelled_today = self.booked_today = self.booked_returning = 0
        for date, groups in list(self.appointments.items()):
            competing = sum(date in diary for diary in self.peer_diaries)
            due = date == day
            cancelled = date not in self.slots
            release = groups.copy() if due or cancelled else np.rint(groups * (.045 + .035 * competing)).astype(int)
            due_groups = release[day:day + len(self.demand)]
            self.demand += due_groups
            self.seen += due_groups
            if due and self.live and not cancelled:
                turnout = min(.97, self.week_terms[week, 1] * (.77 + .055*self.prepared_today) / (1 + .16*competing))
                self.checked_in[:] = np.rint(due_groups * turnout).astype(int)
            self.cancelled_today += int(release.sum()) - (int(self.checked_in.sum()) if due else 0)
            groups -= release
            if due or cancelled:
                del self.appointments[date]
            if not cancelled:
                self.notices[date] = int(groups.sum())
        announcement = a.get("announce", 0)
        for date in sorted(d for d in self.slots if day < d <= day + 6):
            launch = date == announcement and date not in previous
            eligible = int(self.demand[date-day:].sum())
            requested = round(eligible * self.week_terms[week, 0] *
                              (.16 + .09*self.content_hours + .06*self.prepared_today) * self.organic_reach)
            added, returning = self.enrol(date, requested if launch else round(.12 * requested))
            self.booked_today += added
            self.booked_returning += returning
        if announcement > day + 6:
            self.notices[announcement] = 0
        for j, date, fee in self.condition("peers/session_offers", self.peer_plans):
            if self.team_hours(j+1, date, 5) != 5:
                raise RuntimeError("peer booking lacks crew")
            self.commerce._spend(j+1, fee*100, "session promotion")
            self.peer_diaries[j].add(date)

    def book(self, day):
        super().book(day)
        self.last.update(reservation_orders_estimate=self.booking_orders, new_reservations=self.booked_today,
                         returning_reservations=self.booked_returning,
                         released_reservations=self.cancelled_today, live_hours=self.live_hours,
                         content_hours=self.content_hours)

    def view(self, actor):
        v = super().view(actor)
        v.update(reservation_interest={str(d): groups.sum(axis=0).tolist() for d, groups in self.appointments.items()
                                       if d >= self.day},
                 peer_sessions=[sorted(d for d in diary if d >= self.day) for diary in self.peer_diaries],
                 crew_hours=self.crew.available((0, (self.day - 1)//7)), prepared_hours=self.prep)
        return v


@lru_cache(maxsize=None)
def definition(ordinary):
    base = prior.definition(ordinary)
    fingerprint = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes())
    for component in (pooled_reservations, reservation_options, reservations):
        fingerprint.update(Path(component.__file__).read_bytes())
    return replace(base, version=VERSION, rules_hash=fingerprint.hexdigest())


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, ordinary=False, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = build_world(definition(bool(ordinary)), seed=seed, checkpoint=checkpoint,
                                 calendar_factory=partial(OperatingRules, ordinary=ordinary))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()).hexdigest()
