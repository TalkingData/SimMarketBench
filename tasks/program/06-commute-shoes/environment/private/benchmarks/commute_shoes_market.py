"""Commuter footwear storefront with size-level fulfillment, exchanges and delayed customer evidence."""
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from marketing_sim import sampling

VERSION = "1.0.0"
ROUNDS = OPERATING_DAYS = 42
CLEARING_ROUNDS = 28
LAST_SALE = 49
N = 19_000
GROUP = ("stand", "walk", "office")
SHOES = ("flex", "support")
SIZES = range(36, 44)
PRICE = (29900, 36900)
COST = (12600, 16800)
SIZE_WEIGHT = np.array([.055, .102, .165, .178, .178, .148, .109, .065])
BASE = dict(audience="office", shoe="flex", page="look", guide="none", coupon_yuan=0,
            service="refund", research=False)
FEES = ("goods_fen", "outbound_fen", "reverse_fen", "commission_fen", "consult_fen",
        "expedite_fen", "research_fen")
METRICS = ("gross_orders", "kept", "refunds", "exchanges", "referred_orders", "referred_kept",
           "return_restock", "damaged", "outbound_pairs", "consultations")


class InvalidAction(ValueError):
    pass


def validated(action, *, open_terms=False):
    if type(action) is not dict or set(action) - set(BASE) - {"restock"}:
        raise InvalidAction("unknown field or invalid action object")
    a = {**BASE, **action}
    for field, values in (("shoe", SHOES), ("audience", GROUP), ("page", ("look","fit","test")),
                          ("guide", ("none","chart","consult")), ("service", ("refund","exchange"))):
        if a[field] not in values:
            raise InvalidAction("invalid " + field)
    if type(a["coupon_yuan"]) is not int or (not 0 <= a["coupon_yuan"] <= 299 if open_terms else a["coupon_yuan"] not in (0, 30, 60)) or type(a["research"]) is not bool:
        raise InvalidAction("invalid coupon or research")
    if "restock" in a:
        order = a["restock"]
        if (type(order) is not dict or set(order) != {"shoe", "size", "pairs"}
                or order["shoe"] not in SHOES or type(order["size"]) is not int or order["size"] not in SIZES
                or type(order["pairs"]) is not int or (order["pairs"] < 1 or (not open_terms and order["pairs"] > 80))):
            raise InvalidAction("invalid size-specific restock")
    return a


def grid(stock):
    return {s:{str(size):int(stock[j, i]) for i,size in enumerate(SIZES)} for j,s in enumerate(SHOES)}


class Session:
    def __init__(self, seed, version=VERSION):
        if version != VERSION or type(seed) is not int or seed < 0:
            raise ValueError("unsupported market")
        self.seed = seed
        self.definition_hash = sha256(Path(__file__).read_bytes()+Path(sampling.__file__).read_bytes()).hexdigest()
        r = sampling.stream(seed, "commute-shoes")
        # Each shopper and each potential referred friend has a persistent fitting profile.
        self.group = r.choice(3, 2*N, p=r.dirichlet([5, 6, 6]))
        self.arrived = r.integers(1, ROUNDS+1, N)
        self.ready = self.arrived + r.integers(0, 8, N)
        self.width_rate = r.uniform(.12, .74, 3)
        self.wide = r.random(2*N) < self.width_rate[self.group]
        self.long_walk = r.random(2*N) < np.array([.65,.83,.26])[self.group]
        self.foot = r.choice(8, 2*N, p=SIZE_WEIGHT)
        self.estimate = np.clip(self.foot + r.choice([-1,0,1], 2*N, p=[.22,.54,.24]), 0, 7)
        self.shape_gap = r.random(2*N)
        self.pref = r.normal(0, .35, (2*N,2))
        self.shocks = r.gumbel(size=(2*N,4))
        self.draws = r.random((2*N, 9))
        self.look_affinity = r.uniform(.2, 1.2)
        self.sensitivity = r.uniform(.55, 1.85, 3)
        self.week_demand = r.normal(0, .3, (8, 3))
        self.outside_strength = r.uniform(.75, 1.48)
        self.rival_budget_open = int(r.integers(2_000_000, 6_500_000))
        self.rival_budget = self.rival_budget_open
        self.rival_supply_open = int(r.integers(8_000_000, 16_000_000))
        self.rival_supply_cash = self.rival_supply_open
        self.rival_focus = 0
        self.rival_offer = 0
        self.rival_takes = np.zeros(2, dtype=int)
        self.stock = np.outer([1140, 1000], SIZE_WEIGHT).astype(int)
        self.scheduled = np.array([np.outer(r.integers(310,520,2), SIZE_WEIGHT * r.uniform(.80,1.2,8)).astype(int)
                                   for _ in range(8)])
        self.fast_pool = np.array([np.floor(r.uniform(.5,1.5,(2,8)) * SIZE_WEIGHT * 920).astype(int)
                                   for _ in range(7)])
        self.shelf = self.fast_pool[0].copy()
        self.received = self.stock.copy()
        self.inbound, self.decisions, self.inspect = defaultdict(list), defaultdict(list), defaultdict(list)
        self.reviews, self.invites, self.reports = defaultdict(list), defaultdict(list), {}
        self.latest, self.recent = {}, {}
        self.kept_grid = np.zeros((2,8), dtype=int)
        self.written_off = self.kept_grid.copy()
        self.rating_sum, self.rating_n = 440, 100
        self.book = Counter({k:0 for k in (*FEES, *METRICS, "gross_fen", "refund_fen", "rival_orders",
                                             "referred_refunds", "rival_fast_pairs")})
        self.day = 0
        self.closed = None

    def _opening(self, d):
        stock = self.stock.copy()
        if d in (8, 15, 22, 29, 36):
            stock += self.scheduled[(d-1)//7]
        for j, size, pairs in self.inbound.get(d, ()):
            stock[j,size] += pairs
        for j, size, good in self.inspect.get(d, ()):
            if good:
                stock[j,size] += 1
        return stock

    def _offer(self, d):
        return self.fast_pool[(d-1)//7].copy() if (d-1)%7 == 0 else self.shelf.copy()

    def _rating(self, opening_day=None):
        new = self.reviews.get(opening_day, ())
        return round(100*(self.rating_sum+sum(new))/(self.rating_n+len(new)))

    def observe(self):
        if self.day >= ROUNDS:
            raise RuntimeError("operating rounds completed")
        day = self.day+1
        visitors = self.group[:N][(self.arrived <= day) & (self.arrived >= day-2)]
        heats = np.bincount(visitors, minlength=3) * np.exp(self.week_demand[(day-1)//7]) / min(3, day)
        return dict(round=day, rounds=ROUNDS, day=day, stock=grid(self._opening(day)), supply=grid(self._offer(day)),
                    market=dict(segment_heat=dict(zip(GROUP, np.rint(heats*100/(N/ROUNDS/3)).astype(int).tolist())),
                                store_rating_x100=self._rating(day), rating_count=self.rating_n+len(self.reviews.get(day, ())),
                                rival_offer_yuan=self.rival_offer, rival_focus=SHOES[self.rival_focus]),
                    recent=deepcopy(self.recent), research=deepcopy(self.reports.get(day, self.latest)),
                    research_busy=any(k > day for k in self.reports))

    def _review(self, d, h, stars):
        if self.draws[h,7] < (.34 if stars < 4 else .17):
            self.reviews[d+2].append(stars)

    def _retained(self, d, order):
        h,j,size,price,reason,attempt = order
        self.kept_grid[j,size] += 1
        self.book.update(kept=1, goods_fen=COST[j], commission_fen=price//20,
                         referred_kept=int(h >= N))
        stars = 5 if not reason and not attempt else 4
        self._review(d,h,stars)
        if h < N and stars == 5 and self.draws[h,6] < .16 and d+5 <= LAST_SALE:
            self.invites[d+5].append(h+N)

    def _aftercare(self, d, action):
        reasons = Counter()
        for order in self.decisions.pop(d, ()):
            h,j,size,price,reason,attempt = order
            if not reason:
                self._retained(d, order)
                continue
            reasons[reason] += 1
            self.book["reverse_fen"] += 1100
            good = self.draws[h,4 if attempt == 0 else 8] > (.20 if reason == "use" else .09)
            self.inspect[d+2].append((j, size, good))
            new_size = int(self.foot[h])
            accept = (reason == "size" and attempt == 0 and new_size != size and self.stock[j,new_size] > 0
                      and self.draws[h,5] < (.85 if action["service"] == "exchange" else .24))
            if accept:
                self.stock[j,new_size] -= 1
                self.book.update(exchanges=1, outbound_pairs=1, outbound_fen=850)
                # Correcting the length can still expose an incompatible last on the second trial.
                second_reason = "width" if self.wide[h] and j == 0 and self.draws[h,8] < .52 else ""
                self.decisions[d+6].append((h,j,new_size,price,second_reason,1))
            else:
                self.book.update(refunds=1, refund_fen=price, referred_refunds=int(h >= N))
                self._review(d,h,2 if reason in ("width","use") else 3)
        return dict.fromkeys(("size","width","use","change"), 0) | dict(reasons)

    def _sell(self, d, a):
        first = np.flatnonzero(self.ready == d)
        ids = np.concatenate((first, np.array(self.invites.pop(d, ()), dtype=int)))
        if not len(ids):
            return
        r = sampling.stream(self.seed, "shoe-close", d)
        r.shuffle(ids)
        group, draws = self.group[ids], self.draws[ids]
        target = GROUP.index(a["audience"])
        featured = SHOES.index(a["shoe"])
        fit = np.array([[.17,.93], [.78,.41], [.65,.40]])[group]
        wrong_width = self.wide[ids,None] & (np.arange(2) == 0)
        qualities = fit + self.pref[ids] - .65 * wrong_width
        perceived = .24 * qualities
        if a["page"] == "fit":
            perceived += .76 * qualities - .16
        elif a["page"] == "test":
            perceived += .76*fit + .32*((group == target) & self.long_walk[ids])[:,None] - .17
        else:
            perceived += self.look_affinity * np.where(np.arange(2) == 0, .9, .65)
        perceived[:,featured] += .49 + .67 * (group == target)
        perceived += .18 * self.week_demand[(d-1)//7,group,None] + (self._rating()-430)/100
        perceived += (ids >= N)[:,None]*.75 + self.sensitivity[group,None] * a["coupon_yuan"]/63
        consult = np.zeros(len(ids), dtype=bool)
        if a["guide"] == "consult":
            wanted = np.flatnonzero((group == target) & (draws[:,1] < .53))
            consult[wanted[:55]] = True
            self.book.update(consultations=int(consult.sum()), consult_fen=int(consult.sum())*700)
        guided = (draws[:,0] < .66) if a["guide"] == "chart" else consult
        perceived += guided[:,None] * (.29*qualities - .30 - .45*wrong_width)
        requested = np.where(guided & (draws[:,2] < np.where(consult,.95,.83)), self.foot[ids], self.estimate[ids])
        # Fit table on the product page independently helps some shoppers choose their true size.
        if a["page"] == "fit":
            requested = np.where(draws[:,1] < .35, self.foot[ids], requested)
        outside = np.full(len(ids), self.outside_strength)
        eligible = np.flatnonzero(self.wide[ids] == bool(self.rival_focus))
        if self.rival_offer:
            vouchers = eligible[:self.rival_budget//(self.rival_offer*100)]
            outside[vouchers] += self.rival_offer/58
        else:
            vouchers = []
        scores = np.column_stack((perceived, outside, np.full(len(ids),1.1))) + self.shocks[ids]
        order_priority = np.argsort(-scores, axis=1)
        rival_mask = np.zeros(len(ids), dtype=bool)
        for k, h in enumerate(ids):
            size = int(requested[k])
            for ch in order_priority[k]:
                if ch < 2 and self.stock[ch,size] == 0:
                    continue
                if ch == 2:
                    self.book["rival_orders"] += 1
                    self.rival_takes[int(self.wide[h])] += 1
                    rival_mask[k] = True
                if ch >= 2:
                    break
                j = int(ch)
                self.stock[j,size] -= 1
                price = PRICE[j]-a["coupon_yuan"]*100
                self.book.update(gross_orders=1, gross_fen=price, outbound_pairs=1, outbound_fen=850,
                                 referred_orders=int(h >= N))
                if size != self.foot[h] and draws[k,3] < .79:
                    reason = "size"
                elif wrong_width[k,j] and self.shape_gap[h] < .66:
                    reason = "width"
                elif self.long_walk[h] and fit[k,j] < .50 and draws[k,3] < (.39 if a["page"] == "look" else .20):
                    reason = "use"
                elif draws[k,3] < .035 + .045*(a["coupon_yuan"] == 60):
                    reason = "change"
                else:
                    reason = ""
                self.decisions[d+6].append((int(h),j,size,price,reason,0))
                break
        self.rival_budget -= int(rival_mask[vouchers].sum()) * self.rival_offer * 100

    def _advance(self, d, a):
        before = self.book.copy()
        earlier_rival_sales = self.rival_takes.copy()
        if d in (8,15,22,29,36):
            addition = self.scheduled[(d-1)//7]
            self.stock += addition
            self.received += addition
        for j,size,pairs in self.inbound.pop(d, ()):
            self.stock[j,size] += pairs
            self.received[j,size] += pairs
        for j,size,good in self.inspect.pop(d, ()):
            if good:
                self.stock[j,size] += 1
                self.book["return_restock"] += 1
            else:
                self.written_off[j,size] += 1
                self.book.update(damaged=1, goods_fen=COST[j])
        stars = self.reviews.pop(d, ())
        self.rating_sum += sum(stars)
        self.rating_n += len(stars)
        if d in self.reports:
            self.latest = self.reports.pop(d)
        if d <= ROUNDS:
            self.shelf = self._offer(d)
            if "restock" in a:
                line = a["restock"]
                j,k = SHOES.index(line["shoe"]), line["size"]-36
                pairs = min(line["pairs"], int(self.shelf[j,k]))
                self.shelf[j,k] -= pairs
                self.inbound[d+3].append((j,k,pairs))
                self.book["expedite_fen"] += 650*pairs
            if a["research"] and not self.reports:
                r = sampling.stream(self.seed,"shoe-panel",d)
                sample = r.choice(N, 150, replace=False)
                views = {}
                for i,g in enumerate(GROUP):
                    group = sample[self.group[sample] == i]
                    views[g] = dict(sample=len(group), wide_foot=int(self.wide[group].sum()),
                                    long_walk=int(self.long_walk[group].sum()))
                self.reports[d+3] = dict(field_day=d,available_day=d+3,by_segment=views)
                self.book["research_fen"] += 75000
        reasons = self._aftercare(d,a)
        if d <= LAST_SALE:
            self._sell(d,a)
        if d <= ROUNDS:
            today_rival_sales = self.rival_takes - earlier_rival_sales
            if d % 4 == 0:
                self.rival_focus = int(self.rival_takes.argmax())
                self.rival_offer = min(45, int(self.rival_takes[self.rival_focus]//8), self.rival_budget//25_000)
                self.rival_takes[:] = 0
            # Competing stores also replenish the best-selling last from this same supplier.
            group = self.rival_focus
            grab = np.minimum(self.shelf[group], (today_rival_sales[group] * SIZE_WEIGHT * .25).astype(int))
            available = self.rival_supply_cash // COST[group]
            for k in np.argsort(-SIZE_WEIGHT):
                pairs = min(int(grab[k]), available)
                self.shelf[group,k] -= pairs
                available -= pairs
                self.rival_supply_cash -= pairs*COST[group]
                self.book["rival_fast_pairs"] += pairs
        else:
            self.rival_offer = 0
        self.recent = {k:int(self.book[k]-before[k]) for k in METRICS}
        self.recent.update(day=d, reasons=reasons,
            finance_fen={k:int(self.book[k]-before[k]) for k in ("gross_fen","refund_fen",*FEES)})
        self.day = d

    def step(self, action):
        if self.day >= ROUNDS:
            raise RuntimeError("operating rounds completed")
        self._advance(self.day+1,validated(action))
        return deepcopy(self.recent)

    def finish(self):
        if self.day < ROUNDS:
            raise RuntimeError("incomplete episode")
        if self.closed is None:
            for d in range(self.day + 1, ROUNDS + CLEARING_ROUNDS + 1):
                self._advance(d,BASE)
            b = self.book
            if (self.decisions or self.inspect or self.inbound or self.invites or self.reviews or self.reports
                    or b["kept"] + b["refunds"] != b["gross_orders"]
                    or b["referred_kept"] + b["referred_refunds"] != b["referred_orders"]
                    or b["outbound_pairs"] != b["gross_orders"] + b["exchanges"]
                    or b["return_restock"] + b["damaged"] != b["refunds"] + b["exchanges"]
                    or not np.array_equal(self.received, self.kept_grid+self.written_off+self.stock)):
                raise RuntimeError("shoe order or inventory ledger does not reconcile")
            ledger = dict(b)
            ledger.update(net_fen=b["gross_fen"]-b["refund_fen"]-sum(b[k] for k in FEES),
                          rating_x100=self._rating(), rating_count=self.rating_n,
                          closing_stock=grid(self.stock), received=grid(self.received),
                          kept_size=grid(self.kept_grid), damaged_size=grid(self.written_off),
                          rival_spend_fen=self.rival_budget_open-self.rival_budget,
                          rival_procurement_fen=self.rival_supply_open-self.rival_supply_cash)
            self.closed = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS,
                               closing_day=self.day, operating_gain_fen=ledger["net_fen"], ledger=ledger)
        return deepcopy(self.closed)
