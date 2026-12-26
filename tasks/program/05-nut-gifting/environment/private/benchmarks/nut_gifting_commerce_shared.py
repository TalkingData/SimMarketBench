"""Household offers and checkout terms for the seasonal gift storefront."""

from collections.abc import Mapping

import numpy as np

from benchmarks.nut_gifting_v2_market import HOLIDAY, N, PRICE, RAW_COST, SKU
from marketing_sim import sampling
from marketing_sim.adstock import Adstock
from marketing_sim.ranked_checkout import RankedCheckout
from marketing_sim.receivables import ReceivablesAccount
from marketing_sim.retail_orders import RetailSales


class DueSales(Mapping):
    """Daily after-sales totals derived from the unsettled retail lots."""

    def __init__(self, sales, sku_by_reference):
        self.sales = sales
        self.sku_by_reference = sku_by_reference

    def __len__(self):
        return len(self.sales.due)

    def __iter__(self):
        return iter(self.sales.due)

    def __getitem__(self, day):
        if day not in self.sales.due:
            raise KeyError(day)
        counts = np.zeros(len(SKU), dtype=int)
        refund = commission = 0
        for reference in self.sales.due[day]:
            lot = self.sales.pending[reference]
            returned = int(lot.returned.sum())
            counts[self.sku_by_reference[reference]] += returned
            refund += lot.unit_price * returned
            commission += lot.unit_fee * (len(lot.buyers) - returned)
        return counts, refund, commission


class ShopCommerce:
    def __init__(self, session, supply):
        self.session = session
        self.supply = supply
        self.price_gap = Adstock(session.price_gap_memory, .65)
        self.promotion_memory = Adstock(session.remembered, .83)
        self.sales = RetailSales()
        self.sku_by_reference = {}
        self.due = self.sales.due
        session.pending = DueSales(self.sales, self.sku_by_reference)
        self.promotion_wallet = ReceivablesAccount(session.rival_budget)
        self.repeat = getattr(session, "repeat_customers", False)

    def resolve(self, day, reference):
        session = self.session
        lot = self.sales.pending[reference]
        sku = self.sku_by_reference[reference]
        kept = self.sales.settle(day, reference)
        if self.repeat:
            session.kept[kept] = True
            session.loyalty.add(np.bincount(kept, minlength=N))
        returned = len(lot.buyers) - len(kept)
        del self.sku_by_reference[reference]
        session.refunds[sku] += returned
        session.book["refund_fen"] += returned * lot.unit_price
        session.book["commission_fen"] = self.sales.fees
        session.book["reverse_fen"] = self.sales.reverse_cost

    def shop(self, action, day, market):
        session = self.session
        # Compare each product's actual advertised price to its own reference.
        # A high family or gift price cannot hide behind a cheap snack.
        list_prices = getattr(session, "brand_prices", PRICE)
        public_prices = list_prices
        if self.repeat:
            public_prices = session.public_prices(action, list_prices)
        gap = np.clip((np.asarray(public_prices) / PRICE - 1) / .24, 0., 3.)
        self.price_gap.decay()
        self.price_gap.add(.35 * gap)
        strength = session.condition("substitute_strength", lambda: float(session.substitute_strength[day - 1]))
        if not self.repeat:
            pressure = strength * (.82 * gap + .28 * session.price_gap_memory)
            session.competing_price_pressure = session.comparison_propensity[:, None] * pressure
        if np.any(gap > 0) and strength >= .74:
            session.premium_pressure_days += 1

        terms = session.condition("household_offers", lambda: self.household_offers(action, day, market, list_prices, strength))
        ids = np.asarray(terms["buyers"], dtype=int)
        scene = np.asarray(terms["scene"], dtype=int)
        fast = np.asarray(terms["express"], dtype=bool)
        voucher = np.asarray(terms["voucher"], dtype=bool)
        prices = np.asarray(terms["prices"], dtype=int).reshape(-1, len(SKU))
        order = np.asarray(terms["offer_order"], dtype=int).reshape(-1, 5)
        scores = -np.argsort(order, axis=1)
        checkout = RankedCheckout(scores, np.asarray(terms["priority"], dtype=int))
        chosen = checkout.choices
        brand_units = np.choose(chosen, (1, 3, 0, 0, 0))
        checkout.clear(((session.raw, brand_units), (session.boxes, chosen == 2)), (3, 4))
        rival_intent = chosen == 3
        rival_units = np.array([1, 3, 5])[scene]
        checkout.clear(((session.rival_shell, rival_intent & (scene == 2)),
                        (session.rival_raw, rival_intent * rival_units)), (4,))
        rival_orders = chosen == 3
        raw_used = int(rival_units[rival_orders].sum())
        shells_used = int(np.count_nonzero(rival_orders & (scene == 2)))
        session.rival_raw_sales = .76*session.rival_raw_sales + .24*raw_used
        session.rival_gift_sales = .76*session.rival_gift_sales + .24*shells_used

        bought = chosen < 3
        settled = chosen < 4
        # A late regular customer eventually leaves even without purchasing.
        expired = (chosen == 4) & (scene != 2) & (session.routine[ids] <= day-3)
        done_regular = (settled | expired) & (scene != 2)
        own_size = np.choose(chosen, (0, 3, 6, 0, 0))
        returning_ids = ids[done_regular]
        early_count = int(np.sum(done_regular & bought & np.asarray(terms["early"], dtype=bool)))
        session.routine[returning_ids] = day + session.cycle[returning_ids] + own_size[done_regular]
        session.gift_date[ids[settled & (scene == 2)]] = 1000

        sold = np.bincount(chosen[bought], minlength=3)
        brand_raw = int(sold[0] + 3*sold[1])
        self.supply.consume_retail(brand_raw, int(sold[2]), raw_used, shells_used)
        session.orders += sold
        np.add.at(session.by_scene, (scene[bought], chosen[bought]), 1)
        selection = chosen[bought]
        customers = ids[bought]
        if self.repeat:
            session.returning_orders = int(session.kept[customers].sum())
            session.rival_loyalty.add(np.bincount(ids[rival_orders], minlength=N))
            session.rival_filled = np.bincount(scene[rival_orders], minlength=3)
        paid = prices[bought, selection]
        refunded = np.asarray(terms["refund"], dtype=bool)[bought]
        self._dispatch(day, selection, customers, paid, refunded, fast[bought])
        session.book["ingredient_fen"] += brand_raw * RAW_COST
        session.allocated += int(fast.sum())
        voucher_cost = int(np.count_nonzero(rival_orders & voucher)) * terms["subsidy"]
        if not self.promotion_wallet.spend(voucher_cost, "coupon"):
            raise RuntimeError("issued coupons exceed the promotion balance")
        session.rival_budget = self.promotion_wallet.available
        session.early_orders += early_count
        return sold

    def household_offers(self, action, day, market, list_prices, strength):
        session = self.session
        rng = sampling.stream(session.seed, "nut-choice", day)
        # The same household gets the same exogenous draws across policy replays.
        shocks = rng.gumbel(size=(5, N))
        refund_draw = rng.random(N)
        priority_draw = rng.random(N)
        late_draw = rng.random(N)
        gift = (day >= session.gift_date) & (day <= HOLIDAY-1)
        routine = session.routine <= day
        scene = np.where(gift, 2, session.family)
        targets = {}
        early_target = np.zeros(N, dtype=bool)
        promotions = session._active_promotions(action)
        for sku, promotion in promotions.items():
            audience = promotion["audience"]
            target = np.ones(N, dtype=bool) if audience == "all" else scene == SKU.index(audience)
            targets[sku] = target
            saving = promotion["discount_pct"]
            if self.repeat:
                saving = session.saving(sku, list_prices, promotion)
                if session.raw < (1 if sku == "snack" else 3):
                    continue
            if sku in ("snack", "family") and saving >= 20:
                early_target |= target
        early = (session.routine > day) & (session.routine <= day+2) & early_target
        ids = np.flatnonzero(gift | routine | early)
        scene = scene[ids]

        taste = np.array([[.82, -.22, -1.65], [-.23, .86, -.67], [-1.35, .05, 1.10]])
        values = taste[scene] + session.taste[:, ids].T + session.own_preference[ids, None] + session.shift[(day-1)//7]
        values[:, 2] += session.gift_appeal * (scene == 2)
        prices = np.tile(list_prices, (len(ids), 1))
        if not self.repeat:
            if list_prices != PRICE:
                values -= .00065 * session.sensitivity[ids, None] * (np.asarray(list_prices) - PRICE)
            values -= session.competing_price_pressure[ids]
        featured = SKU.index(action["feature"])
        values[:, featured] += .46
        for sku, promotion in promotions.items():
            promoted = SKU.index(sku)
            eligible = targets[sku][ids]
            depth = promotion["discount_pct"]
            prices[eligible, promoted] = list_prices[promoted] * (100-depth) // 100
            if self.repeat:
                continue
            if list_prices[promoted] > PRICE[promoted]:
                net = list_prices[promoted] * (100 - depth) // 100
                depth = max(0, 100 * (PRICE[promoted] - net) / PRICE[promoted])
            values[eligible, promoted] += session.sensitivity[ids[eligible]] * depth / 17
        if self.repeat:
            values += session.store_preference(ids, prices, strength)

        # Recent category coupons create an incentive to come back later.
        wait_strength = session.remembered[scene] * session.sensitivity[ids]
        wait_strength -= (session.routine[ids] <= day-2) & (scene != 2)
        wait_strength += (session.routine[ids] > day) & (scene != 2)
        # Warranted express slots are assigned first to gifting inquiries, before checkout.
        eta = np.full(len(ids), market["standard_days"])
        fast = np.zeros(len(ids),dtype=bool)
        if action["delivery"] == "express" and session.express:
            candidates = np.flatnonzero(scene==2)
            fast[candidates[np.argsort(priority_draw[ids[candidates]])[:session.express]]] = True
            eta[fast] = 1
        values[(scene == 2) & (day+eta>HOLIDAY)] -= 1.8
        values[:, 0] -= .04

        rival = np.full(len(ids), .86)
        if self.repeat:
            rival += 1.45 * session.rival_loyalty.values[ids]
        subsidy = 0
        voucher = np.zeros(len(ids), dtype=bool)
        if session.rival_offer in SKU:
            group = SKU.index(session.rival_offer)
            subsidy = PRICE[group] * session.rival_depth // 100
            qualified = np.flatnonzero(scene == group)
            # Rival cannot promise more cash-backed coupons than it can honour.
            slots = min(len(qualified), self.promotion_wallet.available // max(1, subsidy))
            issued = qualified if slots == len(qualified) else rng.choice(qualified, slots, replace=False)
            voucher[issued] = True
            rival[voucher] += session.rival_depth / 17 * session.sensitivity[ids[voucher]]
        rival_gifts = np.flatnonzero(scene==2)
        if session.rival_express and day+market["standard_days"]>HOLIDAY:
            ids_fast = rival_gifts[np.argsort(priority_draw[ids[rival_gifts]])[:session.rival_express]]
            rival[ids_fast] += .9
        if not session.rival_shell:
            rival[scene==2] = -100.
        if not session.rival_raw:
            rival[:] = -100.

        scores = np.column_stack((values, rival, wait_strength)) + shocks[:, ids].T
        early_without_audience = early
        if not self.repeat:
            if any(sku in ("snack", "family") and row["discount_pct"] >= 20 for sku, row in promotions.items()):
                early_without_audience = (session.routine > day) & (session.routine <= day+2)
            scores[early_without_audience[ids] & ~gift[ids], 3] = -100
        if session.raw < 1:
            scores[:, 0] = -100
        if session.raw < 3:
            scores[:, 1] = -100
        if session.boxes < 1:
            scores[:, 2] = -100

        priority = rng.permutation(len(ids))
        late = (scene == 2) & (day + eta + (late_draw[ids] < .18) > HOLIDAY)
        refund = refund_draw[ids] < (.021 + .54 * late)
        # The allocator uses only the best offer and the ordering of its fallbacks.
        # Stable ordering gives ties to the same leftmost column as argmax.
        order = np.argsort(-scores, axis=1, kind="stable")
        return dict(buyers=ids.tolist(), scene=scene.tolist(), offer_order=order.tolist(),
                    priority=priority.tolist(), prices=prices.tolist(), express=fast.tolist(),
                    refund=refund.tolist(), early=early_without_audience[ids].tolist(),
                    voucher=voucher.tolist(), subsidy=subsidy)

    def _dispatch(self, day, selection, customers, paid, refunded, fast_orders):
        session = self.session
        # An order keeps the exact transaction price, unit fee and shipping charge
        # agreed at checkout, including when a coupon applies only to part of a SKU.
        self.due.setdefault(day + 6, [])
        for sku in np.unique(selection):
            same_sku = selection == sku
            for unit_price in np.unique(paid[same_sku]):
                same_price = same_sku & (paid == unit_price)
                for express in (False, True):
                    group = same_price & (fast_orders == express)
                    if not group.any():
                        continue
                    self.sku_by_reference[self.sales.next_reference] = int(sku)
                    price = int(unit_price)
                    self.sales.dispatch(customers[group], refunded[group], due=day + 6,
                                        unit_price=price, unit_cost=460 + 520 * express,
                                        unit_fee=price // 20, return_cost=300)
        session.book["gross_fen"] += int(paid.sum())
        session.book["dispatch_fen"] = self.sales.fulfillment_cost
        session.taken += int(fast_orders.sum())

    def react(self, action, day, sold):
        session = self.session
        promotions = session._active_promotions(action)
        self.promotion_memory.decay()
        for sku, promotion in promotions.items():
            depth = session.saving(sku, session.brand_prices, promotion) if self.repeat else promotion["discount_pct"]
            exposure = .32 * (depth / 30) * (1 if promotion["audience"] == "all" else .62)
            self.promotion_memory.add(exposure, group=SKU.index(sku))
        if self.repeat:
            session.rival_offer, session.rival_depth = session.condition(
                "rival_promotion", lambda: session.counter_offer(action, day))
            return
        depths = {sku: promotion["discount_pct"] for sku, promotion in promotions.items()}
        session.rival_history.append((action["feature"], depths, sold.tolist()))
        session.rival_offer, session.rival_depth = session.condition("rival_promotion", lambda: self.next_promotion(day))

    def next_promotion(self, day):
        session = self.session
        offer, depth = session.rival_offer, session.rival_depth
        if day % 3 == 0 and day < HOLIDAY:
            recent = session.rival_history[-3:]
            pressure = np.array([sum(r[2][i] / (650 if i == 0 else 400) +
                                  .70*(r[0] == sku) + r[1].get(sku, 0)/20 for r in recent)
                                 for i,sku in enumerate(SKU)])
            group = int(np.argmax(pressure))
            offer = SKU[group]
            depth = min(25, int(5*round(session.rival_response * pressure[group])))
        # The remaining coupon budget limits the next advertised discount.
        if offer in SKU:
            price = PRICE[SKU.index(offer)]
            depth = min(depth, (session.rival_budget*100)//(price*2500))
        if not depth or day >= HOLIDAY:
            return "none", 0
        return offer, depth
