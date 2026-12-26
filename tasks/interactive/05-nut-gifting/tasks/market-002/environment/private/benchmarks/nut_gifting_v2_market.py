"""A regional nut brand selling through a shared storefront before a gifting deadline."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from marketing_sim import sampling

VERSION = "2.0.0"
ROUNDS = OPERATING_DAYS = 35
CLEARING_ROUNDS = 14
SHOP_END, HOLIDAY = 42, 28
N = 24_000
SKU = ("snack", "family", "gift")
PRICE = (2590, 5990, 10900)
RAW_COST, BOX_COST, SURVEY_COST = 790, 780, 65000
RAW_OPEN, BOX_OPEN, SHELL_OPEN = 14_800, 400, 540
RAW_IN = {8: 4800, 15: 5000, 22: 4300, 29: 3300}
SHELL_IN = {12: 510, 21: 590}
RESOURCES = ("raw", "shell", "freight")
MAX_UNITS = {"raw":2400, "shell":650, "freight":800}
MAX_BID = {"raw":2300, "shell":1800, "freight":1800}
FUND = 19_000_000
SHELL_VALUE = 420
DEFAULT = dict(feature="snack", offer="none", discount_pct=0, audience="all",
               box_run=0, delivery="standard", survey=False)
FEES = ("ingredient_fen", "box_fen", "dispatch_fen", "commission_fen", "reverse_fen", "research_fen", "procurement_fen")


class InvalidAction(ValueError):
    pass


def validated(action, *, flexible=False):
    if type(action) is not dict or set(action) - set(DEFAULT) - {"reserve"}:
        raise InvalidAction("unknown field or invalid action object")
    a = {**DEFAULT, **action}
    if (a["feature"] not in SKU or a["offer"] not in ("none", *SKU)
            or a["audience"] not in ("all", *SKU) or a["delivery"] not in ("standard", "express")):
        raise InvalidAction("unknown feature, offer, audience or delivery")
    if (type(a["discount_pct"]) is not int or (not 0 <= a["discount_pct"] <= 100 if flexible
                    else a["discount_pct"] not in (0, 10, 20, 30))
            or (a["offer"] == "none") != (a["discount_pct"] == 0)):
        raise InvalidAction("discount must be paired with a product and within the permitted percentage range")
    if type(a["box_run"]) is not int or a["box_run"] < 0 or (not flexible and a["box_run"] > 650) or type(a["survey"]) is not bool:
        raise InvalidAction("invalid box_run or survey")
    offers = a.get("reserve", {})
    if type(offers) is not dict or set(offers) - set(RESOURCES):
        raise InvalidAction("reserve must be a resource dictionary")
    for name, proposal in offers.items():
        if (type(proposal) is not dict or set(proposal) != {"units", "bid_fen"}
                or type(proposal["units"]) is not int or proposal["units"] < 0 or (not flexible and proposal["units"] > MAX_UNITS[name])
                or type(proposal["bid_fen"]) is not int or proposal["bid_fen"] < 0 or (not flexible and proposal["bid_fen"] > MAX_BID[name])):
            raise InvalidAction("invalid resource units or unit bid in fen")
    return a


def per_sku(counts):
    return dict(zip(SKU, map(int, counts)))


class Session:
    flexible = False

    def __init__(self, seed, version=VERSION):
        if version != VERSION or type(seed) is not int or seed < 0:
            raise ValueError("unsupported market")
        self.seed = seed
        self.definition_hash = sha256(Path(__file__).read_bytes() + Path(sampling.__file__).read_bytes()).hexdigest()
        rng = sampling.stream(seed, "nut-households")
        self.family = (rng.random(N) < rng.uniform(.35, .67)).astype(int)
        self.sensitivity = rng.uniform(.6, 1.65, N) * rng.uniform(.75, 1.35)
        self.own_preference = rng.normal(0, .44, N)
        self.cycle = rng.integers(10, 20, N)
        self.routine = rng.integers(1, 20, N)
        self.routine[rng.random(N) < rng.uniform(.28, .48)] = 1000
        center = rng.uniform(16, 24)
        self.gift_date = np.clip(np.rint(rng.normal(center, rng.uniform(3.0, 5.0), N)), 5, HOLIDAY-1).astype(int)
        self.gift_date[rng.random(N) > rng.uniform(.13, .66)] = 1000
        self.gift_appeal = rng.uniform(-.85, 1.15)
        self.taste = rng.normal(0, .28, (3, N))
        self.shift = rng.normal(0, .32, (7, 3))
        self.transit = rng.integers(2, 5, 7)
        self.signal_error = rng.normal(0, 9, SHOP_END + 1)
        self.rival_budget_open = int(rng.integers(2_500_000, 8_500_001))
        self.rival_budget = self.rival_budget_open
        self.rival_response = rng.uniform(.35, 1.35)
        self.rival_offer = "none"
        self.rival_depth = 0
        self.remembered = np.zeros(3)
        self.rival_history = []
        self.raw, self.shells, self.boxes = RAW_OPEN, SHELL_OPEN, BOX_OPEN
        self.made = self.next_boxes = self.raw_sold = 0
        self.book = dict(gross_fen=0, refund_fen=0, **dict.fromkeys(FEES, 0))
        self.book["ingredient_fen"] = 5 * RAW_COST * BOX_OPEN
        self.book["box_fen"] = BOX_COST * BOX_OPEN
        self.early_orders = 0
        self.orders = np.zeros(3, dtype=int)
        self.refunds = np.zeros(3, dtype=int)
        self.by_scene = np.zeros((3, 3), dtype=int)
        self.pending, self.reports = {}, {}
        self.latest = {}
        self.recent = {}
        self.day = 0
        self.closed = None

        r = sampling.stream(seed, "nut-forward-supply-v2")
        # Two gifting waves can rise and fall independently. Each household has one gifting occasion.
        pivot = int(r.integers(14, 20))
        early = r.uniform(.035, .33)
        late = r.uniform(.03, .48)
        draw = r.random(N)
        self.gift_date[:] = 1000
        first, second = draw < early, (draw >= early) & (draw < early+late)
        self.gift_date[first] = np.clip(np.rint(r.normal(pivot-5, 2.7, first.sum())), 3, pivot-1)
        self.gift_date[second] = np.clip(np.rint(r.normal(pivot+4, 2.7, second.sum())), pivot, 27)
        upstream = r.uniform(.42, 1.48, (7, 3))
        self.lots = np.rint(np.repeat(upstream,7,axis=0) * r.uniform(.78,1.22,(49,3))
                             * np.array([1650,330,400])).astype(int)
        self.floors = np.rint(np.array([780,410,205])*np.repeat(r.uniform(.76,1.32,(7,3)),7,axis=0)
                               /np.sqrt(np.repeat(upstream,7,axis=0))).astype(int)
        self.forecast_error = r.normal(0, 18, 49)
        # Household shopping can leak to offline channels or enter in a later replenishment wave.
        home = sampling.stream(seed, "nut-home-waves")
        wave = home.random(N)
        p_early = home.uniform(.06,.50)
        p_late = home.uniform(.05,.45)
        self.routine[:] = 1000
        early_home, late_home = wave < p_early, (wave >= p_early) & (wave < p_early+p_late)
        self.routine[early_home] = home.integers(1,15,int(early_home.sum()))
        self.routine[late_home] = home.integers(16,35,int(late_home.sum()))
        self.home_error = home.normal(0,9,49)
        self.transit = np.clip(np.rint(4/np.sqrt(upstream[:,2]) + r.normal(0,.55,7)),2,7).astype(int)
        self.willingness = r.uniform(.95,1.50,(49,3))
        self.rival_cash_open = self.rival_cash = int(r.integers(11_000_000, 24_000_000))
        self.cash = FUND
        self.rival_raw, self.rival_shell = 10500, 940
        self.rival_raw_used = self.rival_shell_used = 0
        self.rival_gift_sales = 110.
        self.rival_raw_sales = 560.
        self.delivery_book = {}
        self.paid_stock = {"raw":0,"shell":0}
        self.paid_used = dict(self.paid_stock)
        self.awarded = {who:dict.fromkeys(RESOURCES,0) for who in ("brand","rival")}
        self.resource_paid = {who:dict.fromkeys(RESOURCES,0) for who in self.awarded}
        self.express = self.rival_express = 0
        self.last_awards = {}
        self.allocated = self.taken = 0

    def _future_gift(self, d):
        count = np.count_nonzero((self.gift_date >= d+3) & (self.gift_date <= min(27,d+8)))
        return max(0, round(count/20 + self.forecast_error[d-1]))

    def _exchange(self, d, offers):
        index = d-1
        ahead = self._future_gift(d)
        # Rival reserves off its own sell-through, on-hand and already secured replenishment.
        needs = {key:sum(slot[1][key] for slot in self.delivery_book.values()) for key in RESOURCES}
        gap = max(0, 5*self.rival_raw_sales-self.rival_raw-needs["raw"])
        gift_gap = max(0, 4*self.rival_gift_sales-self.rival_shell-needs["shell"])
        wanted = (int(.82*self.rival_raw_sales + .5*gap),
                  int(.65*self.rival_gift_sales + .42*gift_gap),
                  int(.7*self.rival_gift_sales + .44*ahead) if d+3<=27 else 0)
        won = [dict.fromkeys(RESOURCES,0) for _ in range(2)]
        receipt = {}
        for k in getattr(self, "reserve_order", RESOURCES):
            i = RESOURCES.index(k)
            floor = int(self.floors[index,i])
            left = int(self.lots[index,i])
            ours = offers.get(k,{})
            bid = ours.get("bid_fen",0)
            rival_bid = round(floor*self.willingness[index,i]*(1+min(.45,wanted[i]/max(left,1)*.22)))
            if d>ROUNDS or (k=="freight" and d+3>SHOP_END):
                continue
            # A confirmed lot is paid in full. The rival wins a tied bid.
            for player in ((0,1) if bid>rival_bid else (1,0)):
                price = (bid,rival_bid)[player]
                if price<floor or not left:
                    continue
                cash = (self.cash,self.rival_cash)[player]
                units = min(left,(ours.get("units",0),wanted[i])[player],cash//price)
                who = ("brand","rival")[player]
                won[player][k] = units
                left -= units
                charge = units*price
                self.awarded[who][k] += units
                self.resource_paid[who][k] += charge
                if player:
                    self.rival_cash -= charge
                else:
                    self.cash -= charge
                    self.book["procurement_fen"] += charge
            receipt[k] = dict(won=won[0][k],paid_fen=won[0][k]*bid,
                              market_taken=int(self.lots[index,i])-left)
        self.delivery_book[d+3] = won
        self.last_awards = receipt

    def _market(self, d):
        active_gifts = int(np.count_nonzero((self.gift_date >= d-2) & (self.gift_date <= min(HOLIDAY-1, d+3))))
        return dict(gift_interest_index=max(0, round(active_gifts / 19 + self.signal_error[d])),
                    standard_days=int(self.transit[(d-1)//7] + (23 <= d <= 27)),
                    rival_offer=self.rival_offer, rival_discount_pct=self.rival_depth,
                    holiday_delivery_day=HOLIDAY, gift_pipeline_index=self._future_gift(d),
                    routine_pipeline_index=max(0, round(np.count_nonzero((self.routine>=d+3) &
                        (self.routine<=min(SHOP_END,d+8)))/20+self.home_error[d-1])),
                    exchange={k:dict(units=int(self.lots[d-1,i]), floor_fen=int(self.floors[d-1,i]),
                                     due_day=d+3) for i,k in enumerate(RESOURCES)})

    def observe(self):
        if self.day >= ROUNDS:
            raise RuntimeError("operating rounds completed")
        d = self.day + 1
        due = self.delivery_book.get(d, [dict.fromkeys(RESOURCES,0)])[0]
        return dict(round=d, rounds=ROUNDS, day=d, market=self._market(d),
                    stock=dict(raw_units=self.raw + RAW_IN.get(d, 0) + due["raw"], gift_boxes=self.boxes + self.next_boxes,
                               shells=self.shells + SHELL_IN.get(d, 0) + due["shell"]),
                    cash_fen=self.cash, reserved_freight=due["freight"],
                    inbound={str(date):dict(won[0]) for date,won in sorted(self.delivery_book.items()) if date>d},
                    recent=deepcopy(self.recent), research=deepcopy(self.reports.get(d-1, self.latest)),
                    survey_busy=any(k > d-1 for k in self.reports))

    def _active_promotions(self, action):
        if action["offer"] == "none":
            return {}
        return {action["offer"]: dict(discount_pct=action["discount_pct"], audience=action["audience"])}

    def _shop(self, a, d, market):
        rng = sampling.stream(self.seed, "nut-choice", d)
        # The same household gets the same exogenous draws across policy replays.
        shocks = rng.gumbel(size=(5, N))
        refund_draw = rng.random(N)
        priority_draw = rng.random(N)
        late_draw = rng.random(N)
        gift = (d >= self.gift_date) & (d <= HOLIDAY-1)
        routine = self.routine <= d
        scene = np.where(gift, 2, self.family)
        targets = {}
        early_target = np.zeros(N, dtype=bool)
        promotions = self._active_promotions(a)
        for sku, promotion in promotions.items():
            audience = promotion["audience"]
            target = np.ones(N, dtype=bool) if audience == "all" else scene == SKU.index(audience)
            targets[sku] = target
            if sku in ("snack", "family") and promotion["discount_pct"] >= 20:
                early_target |= target
        early = (self.routine > d) & (self.routine <= d+2) & early_target
        ids = np.flatnonzero(gift | routine | early)
        scene = scene[ids]
        taste = np.array([[.82, -.22, -1.65], [-.23, .86, -.67], [-1.35, .05, 1.10]])
        values = taste[scene] + self.taste[:, ids].T + self.own_preference[ids, None] + self.shift[(d-1)//7]
        values[:, 2] += self.gift_appeal * (scene == 2)
        list_prices = getattr(self, "brand_prices", PRICE)
        prices = np.tile(list_prices, (len(ids), 1))
        if list_prices != PRICE:
            values -= .00065 * self.sensitivity[ids, None] * (np.asarray(list_prices) - PRICE)
        if self.flexible and hasattr(self, "competing_price_pressure"):
            values -= self.competing_price_pressure[ids]
        featured = SKU.index(a["feature"])
        values[:, featured] += .46
        for sku, promotion in promotions.items():
            promoted = SKU.index(sku)
            eligible = targets[sku][ids]
            depth = promotion["discount_pct"]
            prices[eligible, promoted] = list_prices[promoted] * (100-depth) // 100
            if self.flexible and list_prices[promoted] > PRICE[promoted]:
                net = list_prices[promoted] * (100 - depth) // 100
                depth = max(0, 100 * (PRICE[promoted] - net) / PRICE[promoted])
            values[eligible, promoted] += self.sensitivity[ids[eligible]] * depth / 17
        # Recent category coupons create an incentive to come back later.
        wait_strength = self.remembered[scene] * self.sensitivity[ids]
        wait_strength -= (self.routine[ids] <= d-2) & (scene != 2)
        wait_strength += (self.routine[ids] > d) & (scene != 2)
        # Warranted express slots are assigned first to gifting inquiries, before checkout.
        eta = np.full(len(ids), market["standard_days"])
        fast = np.zeros(len(ids),dtype=bool)
        if a["delivery"] == "express" and self.express:
            candidates = np.flatnonzero(scene==2)
            fast[candidates[np.argsort(priority_draw[ids[candidates]])[:self.express]]] = True
            eta[fast] = 1
        values[(scene == 2) & (d+eta>HOLIDAY)] -= 1.8
        values[:, 0] -= .04
        rival = np.full(len(ids), .86)
        subsidy = 0
        voucher = np.zeros(len(ids), dtype=bool)
        if self.rival_offer in SKU:
            group = SKU.index(self.rival_offer)
            subsidy = PRICE[group] * self.rival_depth // 100
            qualified = np.flatnonzero(scene == group)
            # Rival cannot promise more cash-backed coupons than it can honour.
            slots = min(len(qualified), self.rival_budget // max(1, subsidy))
            voucher[qualified[:slots] if slots == len(qualified) else rng.choice(qualified, slots, replace=False)] = True
            rival[voucher] += self.rival_depth / 17 * self.sensitivity[ids[voucher]]
        rival_gifts = np.flatnonzero(scene==2)
        if self.rival_express and d+market["standard_days"]>HOLIDAY:
            ids_fast = rival_gifts[np.argsort(priority_draw[ids[rival_gifts]])[:self.rival_express]]
            rival[ids_fast] += .9
        if not self.rival_shell:
            rival[scene==2] = -100.
        if not self.rival_raw:
            rival[:] = -100.
        scores = np.column_stack((values, rival, wait_strength)) + shocks[:, ids].T
        early_without_audience = ((self.routine > d) & (self.routine <= d+2)
                                  if any(sku in ("snack", "family") and row["discount_pct"] >= 20
                                         for sku, row in promotions.items()) else early)
        scores[early_without_audience[ids] & ~gift[ids], 3] = -100
        if self.raw < 1:
            scores[:, 0] = -100
        if self.raw < 3:
            scores[:, 1] = -100
        if self.boxes < 1:
            scores[:, 2] = -100
        chosen = np.argmax(scores, axis=1)
        # Serve an unbiased lottery for scarce shared nuts; losing bids can wait or switch elsewhere.
        priority = rng.permutation(len(ids))
        raw_use = np.choose(chosen[priority], (1, 3, 0, 0, 0))
        raw_block = np.cumsum(raw_use) > self.raw
        box_block = np.cumsum(chosen[priority] == 2) > self.boxes
        rejected = priority[((raw_use > 0) & raw_block) | ((chosen[priority] == 2) & box_block)]
        chosen[rejected] = 3 + np.argmax(scores[rejected, 3:], axis=1)
        rival_choices = priority[chosen[priority]==3]
        raw_needed = np.array([1,3,5])[scene[rival_choices]]
        gift_needed = scene[rival_choices]==2
        eligible = ~gift_needed | (gift_needed.cumsum()<=self.rival_shell)
        accepted = eligible & (np.cumsum(raw_needed*eligible)<=self.rival_raw)
        chosen[rival_choices[~accepted]] = 4
        raw_used, shells_used = int(raw_needed[accepted].sum()), int(gift_needed[accepted].sum())
        self.rival_raw -= raw_used
        self.rival_shell -= shells_used
        self.rival_raw_used += raw_used
        self.rival_shell_used += shells_used
        self.rival_raw_sales = .76*self.rival_raw_sales + .24*raw_used
        self.rival_gift_sales = .76*self.rival_gift_sales + .24*shells_used
        bought = chosen < 3
        settled = chosen < 4
        # A late regular customer eventually leaves even without purchasing.
        expired = (chosen == 4) & (scene != 2) & (self.routine[ids] <= d-3)
        done_regular = (settled | expired) & (scene != 2)
        own_size = np.choose(chosen, (0, 3, 6, 0, 0))
        h = ids[done_regular]
        early_count = int(np.sum(done_regular & bought & early_without_audience[ids]))
        self.routine[h] = d + self.cycle[h] + own_size[done_regular]
        self.gift_date[ids[settled & (scene == 2)]] = 1000
        sold = np.bincount(chosen[bought], minlength=3)
        self.raw -= int(sold[0]+3*sold[1])
        self.raw_sold += int(sold[0]+3*sold[1])
        self.boxes -= int(sold[2])
        self.orders += sold
        np.add.at(self.by_scene, (scene[bought], chosen[bought]), 1)
        selection = chosen[bought]
        customers = ids[bought]
        paid = prices[bought, selection]
        late = (scene[bought] == 2) & (d + eta[bought] + (late_draw[customers] < .18) > HOLIDAY)
        refunded = refund_draw[customers] < (.021 + .54*late)
        self.book["gross_fen"] += int(paid.sum())
        self.book["ingredient_fen"] += int(sold[0]+3*sold[1]) * RAW_COST
        self.book["dispatch_fen"] += len(paid)*460 + int(fast[bought].sum())*520
        self.allocated += int(fast.sum())
        self.taken += int(fast[bought].sum())
        self.pending[d + 6] = (np.bincount(selection[refunded], minlength=3),
                               int(paid[refunded].sum()), int((paid[~refunded]//20).sum()))
        self.rival_budget -= int(np.count_nonzero((chosen == 3) & voucher)) * subsidy
        self.early_orders += early_count
        return sold

    def _advance(self, a, d):
        before = self.book.copy()
        if d in self.pending:
            counts, amount, commission = self.pending.pop(d)
            self.refunds += counts
            self.book["refund_fen"] += amount
            self.book["commission_fen"] += commission
            self.book["reverse_fen"] += int(counts.sum()) * 300
        if d <= SHOP_END:
            blank = dict.fromkeys(RESOURCES,0)
            due, other = self.delivery_book.pop(d, (blank,blank))
            self.express = due["freight"]
            self.rival_express = other["freight"]
            self.rival_raw += RAW_IN.get(d,0) + other["raw"]
            self.rival_shell += SHELL_IN.get(d,0) + other["shell"]
            for k in self.paid_stock:
                self.paid_stock[k] += due[k]
            self.raw += due["raw"]
            self.shells += due["shell"]
            if d<=ROUNDS:
                self._exchange(d,a.get("reserve",{}))
            self.raw += RAW_IN.get(d, 0)
            self.shells += SHELL_IN.get(d, 0)
            self.boxes += self.next_boxes
            self.next_boxes = min(a["box_run"], self.raw//5, self.shells)
            if self.flexible:
                self.next_boxes = min(self.next_boxes, 650)
            self.raw -= 5*self.next_boxes
            self.shells -= self.next_boxes
            self.made += self.next_boxes
            self.book["ingredient_fen"] += self.next_boxes*5*RAW_COST
            self.book["box_fen"] += self.next_boxes*BOX_COST
            market = self._market(d)
            if d-1 in self.reports:
                self.latest = self.reports.pop(d-1)
            if a["survey"] and not self.reports:
                rng = sampling.stream(self.seed, "nut-survey", d)
                sample = rng.choice(N, 300, replace=False)
                self.reports[d+1] = dict(field_day=d, available_day=d+2, sample=300,
                    gift_within_week=int(np.sum((self.gift_date[sample] >= d-2) & (self.gift_date[sample] <= d+6))),
                    deal_waiters=int(np.sum(rng.random(300) < np.minimum(.85,
                        .10 + self.remembered[self.family[sample]] * self.sensitivity[sample] / 3))))
                self.book["research_fen"] += SURVEY_COST
            sold = self._shop(a, d, market)
            # Use standard stock first. Purchased material was expensed at contract award;
            # offset its standard cost when it is physically consumed.
            for k,available,unit_cost,expense in (
                    ("raw",self.raw,RAW_COST,"ingredient_fen"),("shell",self.shells,SHELL_VALUE,"box_fen")):
                used = max(0,self.paid_stock[k]-available)
                self.paid_stock[k] -= used
                self.paid_used[k] += used
                self.book[expense] -= used*unit_cost
            promotions = self._active_promotions(a)
            self.remembered *= .83
            for sku, promotion in promotions.items():
                self.remembered[SKU.index(sku)] += (.32 * (promotion["discount_pct"] / 30)
                                                   * (1 if promotion["audience"] == "all" else .62))
            depths = {sku: promotion["discount_pct"] for sku, promotion in promotions.items()}
            self.rival_history.append((a["feature"], depths, sold.tolist()))
            if d % 3 == 0 and d < HOLIDAY:
                recent = self.rival_history[-3:]
                pressure = np.array([sum(r[2][i] / (650 if i == 0 else 400) +
                                      .70*(r[0] == s) + r[1].get(s, 0)/20 for r in recent)
                                     for i,s in enumerate(SKU)])
                group = int(np.argmax(pressure))
                self.rival_offer = SKU[group]
                self.rival_depth = min(25, int(5*round(self.rival_response * pressure[group])))
            # Fund the next day's featured deal up front. Low cash limits valid vouchers.
            if self.rival_offer in SKU:
                price = PRICE[SKU.index(self.rival_offer)]
                self.rival_depth = min(self.rival_depth, (self.rival_budget*100)//(price*2500))
            if not self.rival_depth or d >= HOLIDAY:
                self.rival_depth, self.rival_offer = 0, "none"
            self.recent = dict(day=d, auction=deepcopy(self.last_awards), orders=per_sku(sold), packed=self.next_boxes,
                               finance_fen={k:self.book[k]-before[k] for k in self.book})
        self.day = d

    def step(self, action):
        if self.day >= ROUNDS:
            raise RuntimeError("operating rounds completed")
        self._advance(validated(action), self.day+1)
        return deepcopy(self.recent)

    def finish(self):
        if self.day < ROUNDS:
            raise RuntimeError("incomplete market")
        if self.closed is None:
            for d in range(self.day + 1, ROUNDS + CLEARING_ROUNDS + 1):
                self._advance(DEFAULT, d)
            if (self.pending or self.raw + self.raw_sold + self.made*5 != RAW_OPEN + sum(RAW_IN.values()) + self.awarded["brand"]["raw"]
                    or self.boxes + self.orders[2] != BOX_OPEN + self.made
                    or self.shells + self.made != SHELL_OPEN + sum(SHELL_IN.values()) + self.awarded["brand"]["shell"]
                    or np.any(self.refunds > self.orders) or self.orders.sum() != self.by_scene.sum()):
                raise RuntimeError("nut market ledger does not reconcile")
            if (self.cash+sum(self.resource_paid["brand"].values()) != FUND
                    or self.rival_cash+sum(self.resource_paid["rival"].values()) != self.rival_cash_open
                    or self.rival_raw+self.rival_raw_used != 10500+sum(RAW_IN.values())+self.awarded["rival"]["raw"]
                    or self.rival_shell+self.rival_shell_used != 940+sum(SHELL_IN.values())+self.awarded["rival"]["shell"]
                    or self.delivery_book or not 0<=self.taken<=self.allocated<=self.awarded["brand"]["freight"]
                    or any(self.paid_used[k]+self.paid_stock[k]!=self.awarded["brand"][k] for k in self.paid_stock)):
                raise RuntimeError("forward resource ledger does not reconcile")
            ledger = dict(self.book)
            ledger["net_fen"] = ledger["gross_fen"]-ledger["refund_fen"]-sum(ledger[k] for k in FEES)
            ledger.update(orders=per_sku(self.orders), refunds=per_sku(self.refunds),
                          scene_orders={s:per_sku(self.by_scene[i]) for i,s in enumerate(SKU)},
                          raw_units=self.raw, gift_boxes=self.boxes, shells=self.shells, packed=self.made,
                          awards=deepcopy(self.awarded), purchase_cost=deepcopy(self.resource_paid),
                          procurement_balance_fen=self.cash, purchased_used=dict(self.paid_used),
                          fast_promises=self.allocated, fast_orders=self.taken,
                          rival_raw_consumed=self.rival_raw_used,rival_shell_consumed=self.rival_shell_used,
                          early_orders=self.early_orders, rival_spend_fen=self.rival_budget_open-self.rival_budget)
            self.closed = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS,
                               closing_day=self.day, operating_gain_fen=ledger["net_fen"], ledger=ledger)
        return deepcopy(self.closed)
