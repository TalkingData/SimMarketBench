"""Daily operating decisions in the aggregate sport-earphone market."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import sport_earphones_market_v2 as market

VERSION = "2.1.0"
OPERATING_DAYS = ROUNDS = 28
CLEARING_ROUNDS = market.CLEARING_ROUNDS
InvalidAction = market.InvalidAction
CHANNELS, SEGMENTS = market.CHANNELS, market.SEGMENTS
BUDGET = market.BUDGET
DAILY_LIMIT = 2_400_000
STOCK = market.STOCK
INBOUND = {15: 3000, 22: 2000}
POPULATION, STUDY_FEE = market.POPULATION, market.STUDY_FEE
ATTRIBUTION_DAYS = market.ATTRIBUTION_DAYS
ORGANIC, INDUSTRY_BUDGET = market.ORGANIC, market.INDUSTRY_BUDGET


class Session(market.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported daily sport-earphone market")
        super().__init__(seed)
        # Fit the launch calendar into four weeks. Keep the time from entry to checkout
        # and each individual's other characteristics on their original natural-day scale.
        checkout_lag = self.checkout - self.entry
        self.entry = (self.entry + 1) // 2
        self.checkout = self.entry + checkout_lag
        self.deal_days = [(day + 1) // 2 for day in self.deal_days]
        self.definition_hash = sha256(Path(__file__).read_bytes()
                                      + bytes.fromhex(self.definition_hash)).hexdigest()

    def validate(self, action):
        if not isinstance(action, dict):
            raise InvalidAction("action must be a JSON object")
        if not action:
            return deepcopy(market.ORGANIC)
        required = {"spend_fen", "focus", "landing", "coupon_yuan"}
        if not required <= action.keys() or action.keys() - required - {"study", "max_touch_bid_fen"}:
            raise InvalidAction("expected a complete campaign plan")
        budget = action["spend_fen"]
        if (type(budget) is not dict or set(budget) != set(CHANNELS)
                or any(type(value) is not int or value < 0 for value in budget.values())
                or sum(budget.values()) > DAILY_LIMIT):
            raise InvalidAction("three nonnegative integer daily budgets, at most 2400000 fen in total")
        study = action.get("study", "none")
        if (action["focus"] not in SEGMENTS or action["landing"] not in ("fit", "proof", "deal")
                or type(action["coupon_yuan"]) is not int or action["coupon_yuan"] not in (0, 40, 80)
                or study not in ("none", *CHANNELS)):
            raise InvalidAction("unknown audience, landing, coupon or study channel")
        if "max_touch_bid_fen" in action:
            bids = action["max_touch_bid_fen"]
            if (type(bids) is not dict or set(bids) - set(CHANNELS)
                    or any(type(value) is not int or not 0 <= value <= 5000 for value in bids.values())):
                raise InvalidAction("expected channel bid limits in integer fen per touch (0..5000)")
        return {**action, "study": study}

    def observe(self):
        if self.t >= ROUNDS:
            raise RuntimeError("operating rounds completed")
        day = self.day + 1
        brand = self.actual
        return dict(round=day, rounds=ROUNDS, day=day, remaining_fen=brand.available,
                    stock_units=brand.stock,
                    inbound=[dict(day=d, units=n) for d, n in INBOUND.items() if d >= day],
                    market=self._market(brand, day), recent=deepcopy(self.recent),
                    study_busy=brand.study is not None, studies=deepcopy(brand.studies))

    def _allocation(self, b, d):
        industry = b.industry
        if d > OPERATING_DAYS:
            return industry.shares, np.zeros(len(CHANNELS), dtype=int)
        shares, _ = super()._allocation(b, d)
        week = (d - 1) // 7
        festival = any(abs(d - start) < 3 for start in self.deal_days)
        pace = self.industry_pace[week] * (1.18 if festival else 1)
        remaining_days = OPERATING_DAYS - d + 1
        daily = min(industry.remaining, round(industry.remaining / remaining_days * pace))
        return shares, (daily * shares).astype(int)

    @staticmethod
    def _coupon_effects(coupon_yuan):
        return (.57, 0.) if coupon_yuan < 80 else (1., .035)

    def _day(self, b, act, d, idx, noise):
        self._settle(b,d)
        if d > OPERATING_DAYS + 7:
            return
        week = (d-1)//7
        industry = b.industry
        stock, availability, prices, fit = self._shelf(b,d)
        refreshed = stock-industry.supply
        industry.received += refreshed
        industry.supply = stock.copy()
        if d in INBOUND:
            b.stock += INBOUND[d]
        shares, budgets = self._allocation(b,d)
        if (d - 1) % 7 == 0 and d <= OPERATING_DAYS:
            industry.shares = shares
            industry.weekly_shares.append(dict(day=d,shares=dict(zip(CHANNELS,shares.tolist()))))
        mature = b.review_pipeline.pop(d,None)
        if mature is not None:
            b.last_mature_review[mature] = d
        activity = np.zeros(3)
        if d <= OPERATING_DAYS:
            activity = self._deliver(b,act,d,idx,noise,budgets)
        wait_sensitivity, coupon_return_risk = self._coupon_effects(act["coupon_yuan"])
        check = (self.checkout[idx]==d) | (b.deferred[idx]==d)
        for start in self.deal_days:
            if 1 <= start-d <= 3:
                wait = check & (self.price_sensitive[idx] > wait_sensitivity)
                b.deferred[idx[wait]] = start
                check &= ~wait
        loc = np.flatnonzero(check & (b.order_day[idx]==0))
        h = idx[loc]
        segment = self.segment[h]
        heat = self.heat[week,segment]
        price = (699-act["coupon_yuan"])*100
        strength = np.maximum(0.,1-(d-b.last_mature_review[h])/12)
        video = np.maximum(0.,1-(d-b.last_touch[1,h])/6)
        search = np.maximum(0.,1-(d-b.last_touch[2,h])/3)
        exposed = (strength+video+search)>0
        response = self.response[week]
        persuasion = response[0,segment]*(.13+.14*(segment==0))*strength
        persuasion += response[1,segment]*(.08+.21*(segment==2))*video
        persuasion += response[2,segment]*(.035+.13*(segment==1))*search + .12*strength*np.maximum(video,search)
        tailored = ((act["landing"]=="fit") & (segment==0) | (act["landing"]=="proof") & (segment==2)
                    | (act["landing"]=="deal") & (segment==1))
        own = (.048+.33*self.loyalty[h]**1.6 + persuasion + .045*exposed*tailored
               + act["coupon_yuan"]*.00145*self.price_sensitive[h])
        festival = any(start<=d<start+3 for start in self.deal_days)
        own *= (.70+.30*heat/100)*(1.12 if festival else 1)
        if not b.stock:
            own *= 0
        # Aggregate choice weights scale with available offer mass. All three segments draw
        # from the same finite pool in each band. Adding labels without supply has no effect.
        substitute = (.10+.22*self.band_taste[:,h].T)*fit[segment]*availability
        relative_price = (699-prices)/300
        substitute *= np.exp(relative_price*(.23+.82*self.price_sensitive[h,None]))
        total = 1+own+substitute.sum(axis=1)
        draw = noise[6,loc]*total
        pick = np.flatnonzero(draw<own)
        if len(pick)>b.stock:
            pick=pick[np.argsort(noise[7,loc[pick]])[:b.stock]]
        threshold = np.ones(len(h))+own
        other_segments = np.zeros(3)
        for band in range(3):
            upper = threshold+substitute[:,band]
            other = np.flatnonzero((draw>=threshold)&(draw<upper))
            if len(other)>industry.supply[band]:
                other = other[np.argsort(noise[7,loc[other]])[:industry.supply[band]]]
            b.order_day[h[other]] = -d
            industry.sold[band] += len(other)
            industry.supply[band] -= len(other)
            other_segments += np.bincount(segment[other],minlength=3)
            threshold = upper
        bought=h[pick]
        b.stock-=len(bought)
        b.order_day[bought]=d
        b.book.update(orders=len(bought),fulfillment_fen=len(bought)*31200)
        for i,ch in enumerate(CHANNELS):
            b.by_channel[ch]["attributed_orders"]+=int(np.sum(d-b.last_touch[i,bought]<ATTRIBUTION_DAYS[i]))
        bad_rate=.055 + .055*video[pick] + coupon_return_risk - .025*strength[pick]
        if len(bought):
            b.after[d+5]=(bought,noise[8,loc[pick]]<bad_rate,price)
        # An industry-wide category signal moves gradually. A brand's exposure affects
        # the narrow placement today, but only a fraction of next week's broad allocation.
        category = np.bincount(segment[pick],minlength=3)+other_segments
        industry.category = .80*industry.category + .20*category/(1+category.mean())
        visible_interest = market.CHANNEL_AUDIENCE @ (self.heat[week]/100)
        industry.attention = .80*industry.attention+.20*visible_interest
        industry.last_activity = .80*industry.last_activity+.20*(1+activity)

    def step(self, action):
        if self.t >= ROUNDS:
            raise RuntimeError("operating rounds completed")
        plan = self.validate(action)
        brand = self.actual
        before = brand.book.copy()
        channels_before = {ch: stats.copy() for ch, stats in brand.by_channel.items()}
        self._study(brand, plan, self.day + 1)
        self._advance(plan)
        self.t += 1
        self.recent = {key: brand.book[key] - before[key] for key in
                       ("orders", "returns", "kept_new", "revenue_fen", "media_fen", "study_fen")}
        self.recent["by_channel"] = {
            ch: {key: value - channels_before[ch][key] for key, value in stats.items()}
            for ch, stats in brand.by_channel.items()
        }
        return deepcopy(self.recent)

    def finish(self):
        if self.t != ROUNDS:
            raise RuntimeError("incomplete episode")
        if self.closed is None:
            for _ in range(CLEARING_ROUNDS):
                self._advance(market.ORGANIC)
            actual, organic = self.actual.ledger(), self.organic.ledger()
            for ledger in (actual, organic):
                if (ledger["orders"] != ledger["kept_new"] + ledger["returns"]
                        or ledger["stock_units"] + ledger["orders"] != STOCK + sum(INBOUND.values())):
                    raise RuntimeError("incomplete settlement")
                industry = ledger["industry"]
                if (any(stock < 0 or stock + sold != received for stock, sold, received in zip(
                        industry["stock_units"], industry["sold_units"], industry["received_units"]))
                        or industry["remaining_fen"] < 0
                        or industry["remaining_fen"] + sum(industry["media_spend_fen"].values())
                        != industry["budget_fen"]):
                    raise RuntimeError("aggregate market ledger does not reconcile")
            self.closed = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS,
                               closing_day=self.day, actual=actual, organic=organic,
                               operating_gain_fen=actual["net_fen"] - organic["net_fen"],
                               incremental_kept_new=actual["kept_new"] - organic["kept_new"],
                               studies=deepcopy(self.actual.studies))
        return deepcopy(self.closed)
