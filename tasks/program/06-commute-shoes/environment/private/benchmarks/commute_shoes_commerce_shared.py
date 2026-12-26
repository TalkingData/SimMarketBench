"""Model/size inventory, checkout and after-sales terms for the commuter footwear storefront."""
from collections import Counter
from collections.abc import Mapping

import numpy as np

from benchmarks import commute_shoes_market as terms
from marketing_sim.materials import MaterialIssues
from marketing_sim.receivables import ReceivablesAccount
from marketing_sim.reservations import ReservationBook
from marketing_sim.retail_orders import RetailSales
from marketing_sim.sampling import stream
from marketing_sim.supply import SupplyPeriod, SupplySKU, SupplyState, prepare_supply
from marketing_sim.unit_checkout import UnitCheckout


KEYS = tuple(tuple(tuple(f"{owner}/{shoe}/{size}" for size in terms.SIZES) for shoe in terms.SHOES)
             for owner in ("brand", "rival"))
PRODUCTS = {key: SupplySKU("warehouse") for styles in KEYS for sizes in styles for key in sizes}
SPOT_KEYS = tuple(tuple(f"supplier/{shoe}/{size}" for size in terms.SIZES) for shoe in terms.SHOES)
SPOT_PRODUCTS = {key: SupplySKU("supplier") for sizes in SPOT_KEYS for key in sizes}
DELIVERY_DAYS = (8, 15, 22, 29, 36)


class DueOrders(Mapping):
    """The storefront's view of the authoritative due queue, in dispatch order."""

    def __init__(self, sales, orders):
        self.sales, self.orders = sales, orders

    def __iter__(self):
        return iter(self.sales.due)

    def __len__(self):
        return len(self.sales.due)

    def __getitem__(self, day):
        if day not in self.sales.due:
            raise KeyError(day)
        return [self.orders[reference] for reference in self.sales.due[day]]


class ShoeCommerce:
    def __init__(self, session):
        self.s = session
        self.coupon_wallet = ReceivablesAccount(session.rival_budget)
        self.staff = ReservationBook(int(session.base_staff.max() + session.agency.max()), {})
        self._open_spot(0)
        self.sales = RetailSales()
        self.orders = {}
        self.due = self.sales.due
        session.decisions = DueOrders(self.sales, self.orders)

        opening = {}
        contracts = []
        for owner, (opening_grid, schedule) in enumerate(((session.stock, session.scheduled),
                                                          (session.rival_stock, session.rival_regular))):
            for j, size in np.ndindex(opening_grid.shape):
                key = KEYS[owner][j][size]
                opening[key] = int(opening_grid[j, size])
                for day in DELIVERY_DAYS:
                    units = int(schedule[(day - 1) // 7, j, size])
                    if units:
                        contracts.append((2 * day - 1, key, units))
        self.state = SupplyState({"warehouse": 0}, dict.fromkeys(PRODUCTS, 0), opening,
                                 next_period=1, transit=tuple(sorted(contracts)))

    def _prepare(self, period):
        limits = Counter(self.state.on_hand)
        for due, key, units in self.state.transit:
            if due == period:
                limits[key] += units
        prepared = prepare_supply(self.state, PRODUCTS, SupplyPeriod(limits), period=period)
        return MaterialIssues(prepared)

    def _publish_stock(self, state):
        for owner, grid in enumerate((self.s.stock, self.s.rival_stock)):
            for j, size in np.ndindex(grid.shape):
                grid[j, size] = state.on_hand[KEYS[owner][j][size]]

    def open_day(self, day):
        # The second stock opening of a day is after checkout: the competitor's
        # same-day spot purchases appear in its closing stock and cannot sell sooner.
        self.issues = self._prepare(2 * day - 1)
        self.checkout = UnitCheckout(self.issues)
        self._publish_stock(self.issues.state)
        if day in DELIVERY_DAYS:
            self.s.received += self.s.scheduled[(day - 1) // 7]
            self.s.rival_received += self.s.rival_regular[(day - 1) // 7]

    def inbound(self, day, item):
        j, size, units = item
        self.s.received[j, size] += units

    def inspection(self, day, item):
        j, size, reusable = item
        if reusable:
            self.s.book["return_restock"] += 1
        else:
            self.s.written_off[j, size] += 1
            self.s.book.update(damaged=1, goods_fen=terms.COST[j])

    def _open_spot(self, week):
        # Each supplier allotment expires at the end of its own week.
        pool = self.s.fast_pool[week]
        available = {SPOT_KEYS[j][size]: int(pool[j, size]) for j, size in np.ndindex(pool.shape)}
        state = SupplyState({"supplier": 0}, dict.fromkeys(available, 0), available, next_period=week)
        self.spot = MaterialIssues(prepare_supply(state, SPOT_PRODUCTS, SupplyPeriod(available), period=week))
        for j, size in np.ndindex(pool.shape):
            self.s.shelf[j, size] = self.spot.state.on_hand[SPOT_KEYS[j][size]]

    def take_spot(self, style, size, requested):
        key = SPOT_KEYS[style][size]
        units = min(requested, self.spot.state.on_hand[key])
        if units:
            self.spot.issue({key: units})
        self.s.shelf[style, size] = self.spot.state.on_hand[key]
        return units

    def restock(self, day, action):
        s = self.s
        if day > 1 and (day - 1) % 7 == 0:
            self._open_spot((day - 1) // 7)
        if "restock" in action:
            line = action["restock"]
            j, size = terms.SHOES.index(line["shoe"]), line["size"] - 36
            units = self.take_spot(j, size, line["pairs"])
            s.inbound[day + 3].append((j, size, units))
            s.book["expedite_fen"] += 650 * units
            self.issues.schedule(2 * (day + 3) - 1, KEYS[0][j][size], units)

    def begin_service(self, day, action):
        s = self.s
        permanent = int(s.base_staff[day])
        staffed = permanent + s.brand_temps
        self.staff.blocked[day] = (1 << self.staff.width) - (1 << staffed)
        s.slots = s.remaining_slots = self.staff.width - self.staff.blocked[day].bit_count()
        s.book.update(permanent_slots=permanent, temp_slots=s.brand_temps)
        self.quota = s.slots * action.get("exchange_reserve_pct", 50) // 100
        self.service = action["service"]
        self.reasons = dict.fromkeys(("size", "width", "use", "change"), 0)

    def _book_service(self, day, requested):
        occupied = self.staff.occupied[day]
        remaining = self.staff.width - (occupied | self.staff.blocked[day]).bit_count()
        count = min(requested, remaining)
        if count:
            slot = self.staff.first_available(day, count, start_at=occupied.bit_count())
            if slot is None or not self.staff.reserve_interval(slot):
                raise RuntimeError("staff time already committed")
        self.s.remaining_slots = self.staff.width - (self.staff.occupied[day] | self.staff.blocked[day]).bit_count()
        return count

    def _dispatch(self, day, order):
        buyer, _, _, price, reason, _ = order
        reference = self.sales.next_reference
        self.sales.dispatch([buyer], [bool(reason)], due=day + 6, unit_price=price, unit_cost=850,
                            unit_fee=price // 20, return_cost=1100)
        self.orders[reference] = order
        self.s.book["outbound_pairs"] = self.sales.units
        self.s.book["outbound_fen"] = self.sales.fulfillment_cost

    def aftercare(self, day, reference):
        s = self.s
        buyer, style, size, price, reason, attempt = self.orders.pop(reference)
        # Customer and inspection terms precede any constrained exchange or refund.
        # Keep stock availability, service reservations and cash settlement live.
        def customer_terms():
            d = s.draws[buyer]
            can_restock = d[8 if attempt else 4] > (.20 if reason == "use" else .09)
            return [bool(can_restock), int(s.foot[buyer]), bool(d[5] < (.86 if self.service == "exchange" else .24)),
                    bool(s.wide[buyer] and style == 0 and d[8] < .52), bool(d[6] < .16),
                    bool(d[7] < .17), bool(d[7] < .34)]

        reusable, new_size, accepts, replacement_width, refers, good_review, bad_review = s.condition(
            f"aftercare/{reference}", customer_terms)
        kept = self.sales.settle(day, reference)
        s.book["reverse_fen"] = self.sales.reverse_cost
        s.book["commission_fen"] = self.sales.fees
        if len(kept):
            s.kept_grid[style, size] += 1
            s.book.update(kept=1, goods_fen=terms.COST[style], referred_kept=int(buyer >= terms.N))
            stars = 4 if attempt else 5
            if good_review:
                s.reviews[day + 2].append(stars)
            if buyer < terms.N and stars == 5 and refers and day + 5 <= terms.LAST_SALE:
                s.invites[day + 5].append(buyer + terms.N)
            return
        self.reasons[reason] += 1
        s.inspect[day + 2].append((style, size, reusable))
        if reusable:
            self.issues.schedule(2 * (day + 2) - 1, KEYS[0][style][size], 1)
        replacement = KEYS[0][style][new_size]
        willing = (reason == "size" and attempt == 0 and new_size != size
                   and self.checkout.available(replacement) > 0
                   and accepts)
        if willing and self.quota and self._book_service(day, 1):
            self.checkout.take((replacement,))
            self.quota -= 1
            s.book.update(exchange_slots=1, exchanges=1)
            next_reason = "width" if replacement_width else ""
            self._dispatch(day, (buyer, style, new_size, price, next_reason, 1))
        else:
            s.book.update(refunds=1, refund_fen=price, referred_refunds=int(buyer >= terms.N),
                          lost_exchange_slots=int(willing))
            if bad_review:
                s.reviews[day + 2].append(2 if reason in ("width", "use") else 3)

    def handover(self, day):
        if (day - 1) % 7 in self.s.late_days:
            self.s.book["unused_slots"] += self._book_service(day, self.quota)

    def sell(self, day, action, referrals, outside_strength):
        s = self.s
        def purchase_queue():
            first = np.flatnonzero(s.ready == day)
            ids = np.concatenate((first, np.asarray(referrals, dtype=int)))
            stream(s.seed, "shoe-close", day).shuffle(ids)
            return ids.tolist()

        ids = np.asarray(s.condition("checkout/queue", purchase_queue), dtype=int)
        groups, draws = s.group[ids], s.draws[ids]
        target, featured = terms.GROUP.index(action["audience"]), terms.SHOES.index(action["shoe"])
        evidence = {"fit": s.uncertain[ids], "test": s.long_walk[ids], "look": groups == 2}[action["page"]]
        referred = ids >= terms.N
        landed = s.organic_entry[ids] | referred | ((groups == target) & (s.source_draw[ids] < .47 + .47 * evidence))
        s.book.update(category_visitors=len(ids), store_entries=int(landed.sum()))
        fit = np.array([[.17, .93], [.93, .35], [.84, .29]])[groups]
        wrong = s.wide[ids, None] & (np.arange(2) == 0)
        quality = fit + s.pref[ids] - .70 * wrong
        perceived = .24 * quality
        if action["page"] == "fit":
            perceived += .85 * quality + (.52 * s.uncertain[ids] - .30)[:, None]
        elif action["page"] == "test":
            perceived += .78 * fit + (.72 * s.long_walk[ids] - .25)[:, None]
        else:
            perceived += (.28 + .72 * (groups == 2))[:, None] * s.look_affinity * np.array([1., .68])
        perceived[:, featured] += .40 + .73 * (groups == target)
        perceived += ((s._rating() - 430) / 100 + referred * .75 + s.sensitivity[groups] * action["coupon_yuan"] / 63)[:, None]

        consult = np.zeros(len(ids), bool)
        if action["guide"] == "consult":
            cases = np.flatnonzero(landed & (groups == target) & (s.uncertain[ids] | (draws[:, 1] < .27)))
            count = self._book_service(day, len(cases))
            consult[cases[:count]] = True
            s.book.update(consult_slots=count, consultations=count, consult_fen=700 * count)
        chart = (draws[:, 0] < np.where(s.uncertain[ids], .23, .78)) if action["guide"] == "chart" else False
        guided = landed & (chart | consult)
        perceived += consult[:, None] * (.60 + .30 * quality - .42 * wrong)
        requested = np.where(guided & (draws[:, 2] < np.where(consult, .96, .81)), s.foot[ids], s.estimate[ids])
        if action["page"] == "fit":
            requested = np.where(draws[:, 1] < np.where(s.uncertain[ids], .16, .40), s.foot[ids], requested)
        needs_help = landed & ~consult & s.uncertain[ids] & (s.help_draw[ids] < .73)
        waiting = np.flatnonzero(needs_help)
        replied = waiting[:self._book_service(day, len(waiting))]
        s.book.update(checkout_slots=len(replied), assisted_checkout=len(replied))
        landed[needs_help] = False
        landed[replied] = True

        outside = np.full(len(ids), outside_strength)
        audience = np.flatnonzero(s.wide[ids] == bool(s.rival_focus))
        staffed = audience[:12 + s.rival_temps]
        outside[staffed] += .84
        s.book["rival_advice"] += len(staffed)
        subsidy = s.rival_offer * 100
        coupons = audience[:self.coupon_wallet.available // subsidy] if subsidy else []
        outside[coupons] += s.rival_offer / 58
        entitled = np.zeros(len(ids), bool)
        entitled[coupons] = True
        def purchase_terms():
            scores = np.column_stack((perceived, outside, np.full(len(ids), 1.1))) + s.shocks[ids]
            scores[~landed, :2] = -np.inf
            # The first applicable return reason takes precedence for each style.
            reasons = np.select([
                ((requested != s.foot[ids]) & (draws[:, 3] < .82))[:, None],
                wrong & (s.shape_gap[ids, None] < .72),
                s.long_walk[ids, None] & (fit < .50) & (draws[:, 3, None] < (.45 if action["page"] == "look" else .24)),
                draws[:, 3, None] < .035 + .045 * s._coupon_returns(action["coupon_yuan"]),
            ], ["size", "width", "use", "change"], default="")
            return [requested.tolist(), np.argsort(-scores, axis=1).tolist(), reasons.tolist()]

        requested, rankings, reasons = s.condition("checkout/purchase_terms", purchase_terms)
        coupon_cost = 0
        for k, buyer in enumerate(ids):
            size = int(requested[k])
            rival_style = int(s.wide[buyer])
            options = (KEYS[0][0][size], KEYS[0][1][size], KEYS[1][rival_style][size], None)
            chosen = self.checkout.take(options[i] for i in rankings[k])
            if chosen is None:
                continue
            if chosen == options[2]:
                s.rival_sold[rival_style, size] += 1
                s.rival_takes[rival_style] += 1
                s.book["rival_orders"] += 1
                if entitled[k]:
                    coupon_cost += subsidy
                continue
            style = 0 if chosen == options[0] else 1
            price = terms.PRICE[style] - action["coupon_yuan"] * 100
            s.book.update(gross_orders=1, gross_fen=price, referred_orders=int(buyer >= terms.N))
            self._dispatch(day, (int(buyer), style, size, price, reasons[k][style], 0))
        if not self.coupon_wallet.spend(coupon_cost, "coupon"):
            raise RuntimeError("issued rival vouchers exceed its wallet")
        s.rival_budget = self.coupon_wallet.available

    def finish_day(self, day, rival_acquired):
        self.checkout.post()
        if rival_acquired is not None:
            for j, size in zip(*np.nonzero(rival_acquired)):
                self.issues.schedule(2 * day, KEYS[1][j][size], int(rival_acquired[j, size]))
            self.s.rival_received += rival_acquired
        self.state = self.issues.close()
        self.state = self._prepare(2 * day).close()
        self._publish_stock(self.state)
