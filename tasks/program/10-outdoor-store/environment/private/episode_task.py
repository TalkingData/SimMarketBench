"""Dated appointments, public sessions and category-level service history."""
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import outdoor_store_v20_market as prior
from benchmarks.outdoor_store_v11_market import LIST, SHARE, allocate
from benchmarks.outdoor_store_v12_market import OperatingRules as Shop
from benchmarks.outdoor_store_v20_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim.adstock import Adstock
from marketing_sim.sampling import stream
from marketing_sim.world import build_world

VERSION = "3.0.0"


class SessionAudience(prior.SessionAudience):
    def attention_weights(self, action, live):
        # Price paid traffic once, after observing how crowded the window is.
        weights, channels = super().attention_weights({}, live)
        r = self.market
        # Short clips and on-air demonstrations compete for the same audience.
        studio = channels[1]
        reach = r.organic_reach
        experience = np.average(r.service, weights=r.category_mix[(r.day - 1)//7])
        weights[0] += reach * (studio * (r.availability[r.day] - 1) - .10 * self.content.values[0] * r.appeal)
        # Paid placements share the viewing window with other shops on air.
        rivals = sum(r.day in dates for dates in r.peer_diaries)
        paid = r.media_rate[(r.day-1)//7] * min(2., (action.get("media", 0) / 12857)**.5) * .67
        fit = .29 + r.availability[r.day] * (1.08 + 1.85*studio) / (1 + .32*rivals)
        weights[0] = weights[0] * (1 + .24*experience) + paid*fit
        channels[2] += paid * fit
        channels[1] *= r.availability[r.day]
        for j, dates in enumerate(r.peer_diaries):
            if r.day in dates:
                weights[j+1] *= .76 + .24 * r.availability[r.day]
        return [weights, channels]

    def demonstration_fit(self, basket):
        r = self.market
        fit = super().demonstration_fit(basket) * (1 + .18 * r.service[basket])
        if r.live_hours and basket < 2:
            fit *= .84 + .17 * r.availability[r.day] * r.live_hours / 5
        return fit


class OperatingRules(prior.OperatingRules):
    audience_type = SessionAudience

    def __init__(self, seed, *, ordinary):
        # The inherited opening enrols two pre-existing sessions.
        self.known_bookings = {}
        super().__init__(seed, ordinary=ordinary)
        rng = stream(seed, "outdoor-viewing-hours")
        self.availability = .18 + 3.28*rng.random(ROUNDS + 1)**3
        # Within each week more shoppers enter on days they can watch.
        # Keep the already-open first day and each week's total unchanged.
        for start in range(0, ROUNDS, 7):
            days = slice(max(start, 1), start+7)
            volume = self.arrivals[days]
            volume[:] = allocate(int(volume.sum()), volume * (.36 + .64 * self.availability[1:][days]))
        self.fulfilled = Adstock(np.zeros(4), .90)
        self.disappointed = Adstock(np.zeros(4), .90)
        self.public_gaps = Adstock(np.zeros(4), .87)
        self.service = np.zeros(4)

    def opening_arrays(self, names):
        super().opening_arrays((*names, "availability"))

    def begin(self, action):
        if self.day == 1:
            for date in (2, 5):
                self.known_bookings[date] = np.array(self.condition(
                    f"opening/known/{date}", lambda d=date: self.known_bookings[d].tolist()), dtype=int)
        super().begin(action)

    def enrol(self, date, requested):
        before = self.seen.copy()
        n, returning = super().enrol(date, requested)
        known = self.known_bookings.setdefault(date, np.zeros_like(self.appointments[date]))
        known[self.day:self.day + len(before)] += before - self.seen
        return n, returning

    def peer_plans(self):
        # A rival can observe public listings, missed broadcasts and empty shelves,
        # but not the shop's sign-ups, retained inventory or private conversion data.
        day = self.day
        proposals = []
        inventory = self.stock - self.locked
        cash = self.commerce.cash
        for j, diary in enumerate(self.peer_diaries):
            shop = j + 1
            dates = [d for d in range(day+1, min(day+3, ROUNDS)+1)
                     if d not in diary and self.crew.available((shop, (d-1)//7)) >= 5]
            if not dates:
                continue
            fit, crowd, cost = self.peer_style[j]
            ready = np.minimum(1., inventory[shop] / (np.array([200, 150, 175, 275]) * SHARE[shop]))
            opening = float(ready @ self.public_gaps.values / (4 + self.public_gaps.values.sum()))

            def value(d):
                overlap = sum(d in other for other in self.peer_diaries)
                price = np.minimum(self.offers.get(d, self.prior_prices), self.prior_prices)
                relative = np.clip(np.mean(price / LIST), .65, 1.25)
                return (.65*self.slots_profile[d, j] + .35*self.availability[d] + .47*ready.mean()
                        + fit * (relative * (d in self.slots) + .76*opening)
                        - .28*crowd*overlap - .27*(d-day-1))
            date = max(dates, key=value)
            fee = round((1100 + 650 * sum(date in other for other in self.peer_diaries)) * cost)
            if value(date) > 1.04 and cash[shop] >= fee * 100:
                proposals.append([j, date, fee])
        return proposals

    def release(self, day):
        self.checked_in.fill(0)
        self.unhosted = np.zeros(4, dtype=int)
        self.cancelled_today = 0
        week = (day-1)//7
        for date, groups in list(self.appointments.items()):
            known = self.known_bookings[date]
            competing = sum(date in diary for diary in self.peer_diaries)
            closes = date == day or date not in self.slots
            released = groups.copy() if closes else np.rint(groups * (.045 + .035*competing)).astype(int)
            recognized = np.rint(known * released / np.maximum(1, groups)).astype(int)
            window = slice(day, day + len(self.demand))
            self.demand += released[window]
            self.seen += recognized[window]
            self.cancelled_today += int(released.sum())
            if closes:
                if date == day and date in self.slots and self.live_hours:
                    turnout = self.week_terms[week, 1] * (.56 + .09*self.prepared_today) / (1 + .16*competing)
                    turnout *= self.live_hours / 5 * (.65 + .35*self.availability[day])
                    rate = np.clip(turnout * (1 + .38*self.service), 0, .97)
                    attendees = np.rint(released[window] * rate).astype(int)
                    familiar = np.rint(recognized[window] * attendees / np.maximum(1, released[window])).astype(int)
                    self.seen += attendees - familiar
                    self.checked_in[:] = attendees
                    self.cancelled_today -= int(attendees.sum())
                else:
                    self.unhosted += released.sum(axis=0)
                del self.appointments[date], self.known_bookings[date]
                self.notices.pop(date, None)
            else:
                groups -= released
                known -= recognized
                self.notices[date] = int(groups.sum())

    def publish(self, day):
        a = self.action
        previous = set(self.slots)
        # Only post the listing here. V2 would also release every booking as a known visitor.
        Shop.publish(self, day)
        self.prepared_today = self.prep
        self.live_hours = self.team_hours(0, day, 5) if self.live else 0
        self.content_hours = self.team_hours(0, day, 3) if a.get("content") else 0
        spare = self.team_hours(0, day, min(3, max(0, 6 - self.live_hours - self.content_hours)))
        self.prep = min(10, (0 if self.live_hours else self.prep) + spare)
        self.booking_orders = self.booked_today = self.booked_returning = 0
        self.release(day)
        week = (day-1)//7
        announcement = a.get("announce", 0)
        for date in sorted(d for d in self.slots if day < d <= day + 6):
            launch = date == announcement and date not in previous
            pool = self.demand[date-day:]
            accessible = pool.sum(axis=0) @ (1 + .74*self.service)
            request = (accessible * self.week_terms[week, 0] * self.availability[date]
                       * (.24 + .13*self.content_hours + .075*self.prepared_today) * self.organic_reach)
            added, returning = self.enrol(date, round(request if launch else .18*request))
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
        orders, boms, _, _ = self.sales
        remaining = self.stock[0] - self.locked[0] - self.hold
        empty = ((boms[0] > 0) & (remaining == 0)).any(axis=1)
        arrivals = self.checked_in.sum(axis=0)
        # Service is an opportunity to see and buy, not an inference that
        # everybody who left without ordering was refused a sale.
        access = np.where(empty, np.minimum(1., orders[0] / np.maximum(1, arrivals)), 1.)
        hosted = arrivals * access * min(1., (.46 + .09*self.prepared_today) * self.live_hours/5)
        for history in (self.fulfilled, self.disappointed, self.public_gaps):
            history.decay()
        self.fulfilled.add(hosted)
        self.disappointed.add(self.unhosted + arrivals - hosted)
        cancelled = self.action.get("cancel", 0)
        missed = (cancelled and cancelled not in self.slots) or (day in self.slots and not self.live_hours)
        self.public_gaps.add(np.ones(4) if missed else empty.astype(float))
        good, lost = self.fulfilled.values, self.disappointed.values
        self.service = (good - lost) / (np.array([240, 180, 126, 60]) + good + lost)
        self.last.update(reservation_checkins=arrivals.tolist(), session_sellout=empty.tolist(),
                         unhosted_reservations=int(self.unhosted.sum()))


@lru_cache(maxsize=None)
def definition(ordinary):
    base = prior.definition(ordinary)
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, ordinary=False, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = build_world(definition(bool(ordinary)), seed=seed, checkpoint=checkpoint,
                                 calendar_factory=partial(OperatingRules, ordinary=ordinary))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()).hexdigest()
