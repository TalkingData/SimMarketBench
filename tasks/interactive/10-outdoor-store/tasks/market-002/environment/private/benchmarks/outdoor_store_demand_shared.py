"""Cross-session store traffic and buyer choice among outdoor shops."""
from math import log

import numpy as np

from benchmarks.outdoor_store_v11_market import BOM, LIST, SHARE, allocate
from marketing_sim.adstock import Adstock
from marketing_sim.demand import DemandRules, Offer
from marketing_sim.sampling import stream
from marketing_sim.stock_limited_choice import StockLimitedChoice


class OutdoorDemand:
    def __init__(self, market):
        self.market = market
        self.content = Adstock(market.content, .80)
        self.recall = Adstock(market.memory, .82)
        self.reviews_due = {}

    def choice_rng(self, day, basket, time_left, group):
        return stream(self.market.seed, "outdoor-choice", day, basket, time_left, group)

    def condition(self, name, compute):
        return compute()

    def arriving_cohorts(self, count):
        market = self.market
        urgent = round(count * market.urgency[(market.day - 1) // 7])
        return [allocate(n, market.mix).tolist() for n in (urgent, count - urgent)]

    def pool(self, count):
        groups = self.condition("audience/arrivals", lambda: self.arriving_cohorts(count))
        for days_left, shoppers in zip((2, 6), groups, strict=True):
            self.market.demand[days_left] += shoppers

    def open_day(self):
        market = self.market
        self.recall.decay()
        if market.day <= len(market.arrivals):
            self.pool(market.arrivals[market.day - 1])

    def record_sales(self, sold, refunds):
        exposure = .18 * np.minimum(2, (sold - refunds).sum(axis=1) / (170 * SHARE))
        if exposure.any():
            # The close of D+3 publishes the D+4 opening, after its daily decay.
            self.reviews_due.setdefault(self.market.day + 3, []).append(exposure)

    def deliver_review(self, exposure):
        self.recall.add(exposure)

    def production(self, action, live):
        return int(action.get("content", False)) * (.34 if live else .48)

    def _attention(self, action, live):
        self.content.decay()
        production = np.full(len(SHARE), .12)
        production[0] = self.production(action, live)
        self.content.add(production)
        weights = self.condition("audience/attention", lambda: self.attention_weights(action, live))
        return np.asarray(weights[0]), np.asarray(weights[1])

    def attention_weights(self, action, live):
        market = self.market
        day = market.day
        on_air = np.array([live, *[(day + rival) % 3 != 0 for rival in range(len(SHARE) - 1)]])
        attention = .62 + .36 * on_air + .23 * self.content.values + .16 * self.recall.values
        attention[0] *= market.appeal * .90
        paid = market.media_rate[(day - 1) // 7] * min(2, (action.get("media", 0) / 12857) ** .5) * .60
        attention[0] += paid
        if live:
            attention[0] += min(.5, market.notices.get(day, 0) / 400)
        return [attention.tolist(), [.45, .7 * live, float(.18 + self.content.values[0] + paid)]]

    def _wait_rules(self, days_left, ticket, components):
        market = self.market
        day = market.day
        wait = (10 + 9 * days_left) / market.weather[(day - 1) // 7]
        announced = [min(np.dot(prices, components), ticket) for date, prices in market.offers.items()
                     if day < date <= day + days_left]
        if announced:
            wait *= 1 + min(.6, 1 - min(announced) / max(1, ticket))
        return DemandRules(wait_weight=wait, exit_weight=8.4 if days_left < 2 else 6.4)

    def demonstration_fit(self, basket):
        return 1.0

    def attendance(self, time_left, basket):
        return 0

    def record_attendee_orders(self, attending, visits, orders):
        pass

    def reported_arrivals(self, live, entry_visits):
        market = self.market
        return min(market.notices.get(market.day, 0), int(entry_visits[1])) if live else 0

    def trade(self, action, live, hold):
        market = self.market
        day = market.day
        attention, channels = self._attention(action, live)
        discovery = min(.94, attention[0] / (2 + attention.sum()))
        available = market.stock - market.locked
        available[0] -= hold

        boms = np.tile(BOM, (len(SHARE), 1, 1))
        bundled = action.get("bundle", True)
        if not bundled:
            boms[0, 0, 3] = 0
        selling = market.prices.copy()
        if day in market.offers:
            selling[0] = np.minimum(selling[0], market.offers[day])
        ticket = np.einsum("ij,ikj->ik", selling.astype(float), boms)

        sold = np.zeros_like(market.prices)
        entry_visits = np.zeros(3, dtype=int)
        entry_orders = np.zeros_like(entry_visits)
        visits = returning = 0
        for basket, parts in enumerate(BOM):
            components = boms[:, basket]
            capacity = np.where(components > 0, available, 10**9).min(axis=1)
            shelf = StockLimitedChoice({str(i): n for i, n in enumerate(capacity)})
            relative = ticket[:, basket] / (LIST @ parts)
            price_fit = np.exp(np.clip(-4.5 * (relative - 1), -100, 8))
            attraction = attention * price_fit * SHARE
            rivals = [Offer(str(i), str(i), 0, log(max(1e-80, attraction[i])))
                      for i in range(1, len(SHARE))]
            own = []
            for recognition in (.84, 1.18):
                fit = recognition * 6.35 * price_fit[0] * self.demonstration_fit(basket)
                if basket == 0 and not bundled:
                    fit *= .63
                own.append(Offer("0", "0", 0, log(fit)))
            for time_left in range(market.demand.shape[0] - 1):
                size = int(market.demand[time_left, basket])
                if not size:
                    continue
                known = int(market.seen[time_left, basket])
                attending = self.attendance(time_left, basket)
                repeat = attending + round((known - attending) * (.26 + (1 - .26) * discovery))
                fresh = round((size - known) * discovery)
                visits += repeat + fresh
                returning += repeat
                sources = allocate(repeat + fresh - attending, channels)
                sources[1] += attending
                entry_visits += sources
                rules = self._wait_rules(time_left, ticket[0, basket], components[0])

                cohorts = ((repeat, True, True), (fresh, True, False),
                           (known - repeat, False, True), (size - known - fresh, False, False))
                survivors = known_survivors = orders = 0
                for group, (count, visited, recognized) in enumerate(cohorts):
                    if not count:
                        continue
                    menu = [*rivals, own[recognized]] if visited else rivals
                    rng = self.choice_rng(day, basket, time_left, group)
                    purchases, left = shelf.clear(menu, rules, size=count, can_wait=time_left > 0, rng=rng)
                    for shop, filled in purchases.items():
                        sold[int(shop), basket] += filled
                    if group == 0 and attending:
                        self.record_attendee_orders(attending, count, purchases.get("0", 0))
                    orders += purchases.get("0", 0)
                    survivors += left
                    if recognized or visited:
                        known_survivors += left
                entry_orders += allocate(orders, sources)
                market.demand[time_left, basket] = survivors
                market.seen[time_left, basket] = known_survivors
            available -= sold[:, basket, None] * components

        market.audit_day = dict(peer_orders=int(sold[1:].sum()), expired=int(market.demand[0].sum()),
                                waiting=int(market.demand[1:].sum()))
        for counts in (market.demand, market.seen):
            counts[:-1] = counts[1:].copy()
            counts[-1] = 0
        receipt = dict(entry_visits=entry_visits.tolist(), entry_orders=entry_orders.tolist(),
                       visits=visits, returning_estimate=returning,
                       reservation_arrivals=self.reported_arrivals(live, entry_visits))
        return sold, boms, ticket, receipt
