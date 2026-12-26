"""Sport-earphone launch with aggregate product supply and competing media buyers."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import sport_earphones_market as v1
from marketing_sim import sampling

VERSION = "2.0.0"
CHANNELS, SEGMENTS = v1.CHANNELS, v1.SEGMENTS
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = v1.ROUNDS, v1.OPERATING_DAYS, v1.CLEARING_ROUNDS
BUDGET, DAILY_LIMIT, STOCK, INBOUND = v1.BUDGET, v1.DAILY_LIMIT, v1.STOCK, v1.INBOUND
POPULATION, STUDY_FEE, ATTRIBUTION_DAYS = v1.POPULATION, v1.STUDY_FEE, v1.ATTRIBUTION_DAYS
InvalidAction = v1.InvalidAction
ORGANIC = v1.ORGANIC

# Three inventory bands, shared across usage segments. No brand or SKU identifiers.
BAND_PRICES = np.array([369, 639, 849])
BAND_STOCK = np.array([3900, 3000, 2300])
NORMAL_SHELF = np.array([3200., 2800., 1900.])
# Relative relevance of each price/feature band to each buying occasion.
RELEVANCE = np.array([[.62, 1.04, 1.38], [.90, 1.30, .80], [1.36, 1.01, .66]])
INDUSTRY_BUDGET = 90_000_000  # fen for the competing media-buying pool
CHANNEL_AUDIENCE = np.array([[.62, .16, .22], [.17, .28, .55], [.15, .61, .24]])


class Industry:
    def __init__(self):
        self.remaining = INDUSTRY_BUDGET
        self.channel_spend = np.zeros(3, dtype=np.int64)
        self.supply = BAND_STOCK.copy()
        self.received = BAND_STOCK.copy()
        self.sold = np.zeros(3, dtype=np.int64)
        self.shares = np.array([.36, .39, .25])
        self.attention = np.ones(3)
        self.category = np.ones(3)
        self.last_activity = np.ones(3)
        self.weekly_shares = []

    def ledger(self):
        return dict(budget_fen=INDUSTRY_BUDGET, remaining_fen=int(self.remaining),
                    media_spend_fen=dict(zip(CHANNELS, self.channel_spend.tolist())),
                    received_units=self.received.tolist(), sold_units=self.sold.tolist(),
                    stock_units=self.supply.tolist(), weekly_media_shares=deepcopy(self.weekly_shares))


class MarketPath(v1.Brand):
    def __init__(self):
        super().__init__()
        self.industry = Industry()
        for stats in self.by_channel.values():
            stats.update(first_touches=0, repeat_touches=0)

    def ledger(self):
        row = super().ledger()
        row.pop("rival_orders")
        row["substitute_orders"] = int(self.industry.sold.sum())
        row["industry"] = self.industry.ledger()
        return row


class Session(v1.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported aggregate market")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + Path(v1.__file__).read_bytes()
                                      + Path(sampling.__file__).read_bytes()).hexdigest()
        self.actual, self.organic = MarketPath(), MarketPath()
        rng = sampling.stream(seed, "earphones-category")
        # Launch calendars and weekly shipment lots are drawn before the first action.
        self.shipments = rng.integers(850, 3200, (9, 3))
        self.discounts = rng.integers(0, 130, (9, 3))
        self.assortment_fit = rng.uniform(.72, 1.26, (9, 3, 3))
        # Long-lived campaign / inventory conditions plus shorter platform events.
        self.media_volume = np.maximum(100, np.rint(
            np.array([2900, 5900, 3500]) * rng.uniform(.53, 1.55, 3)
            * rng.uniform(.70, 1.35, (9, 3)))).astype(int)
        self.reserve_fen = np.maximum(1, np.rint(
            np.array([160, 83, 118]) * rng.uniform(.53, 1.60, 3)
            * rng.uniform(.74, 1.38, (9, 3)))).astype(int)
        self.industry_pace = rng.uniform(.77, 1.17, 9)
        self.media_habit = rng.random((3, POPULATION))
        self.band_taste = rng.random((3, POPULATION))

    def validate(self, action):
        if not isinstance(action, dict) or "max_touch_bid_fen" not in action:
            return super().validate(action)
        bids = action["max_touch_bid_fen"]
        if (type(bids) is not dict or set(bids)-set(CHANNELS)
                or any(type(n) is not int or not 0<=n<=5000 for n in bids.values())):
            raise InvalidAction("expected channel bid limits in integer fen per touch (0..5000)")
        if len(action) == 1:
            raise InvalidAction("a bid ceiling requires a complete campaign plan")
        plan = super().validate({k:v for k,v in action.items() if k!="max_touch_bid_fen"})
        return {**plan, "max_touch_bid_fen":dict(bids)}

    def _shelf(self, b, d):
        week = (d-1)//7
        industry = b.industry
        incoming = self.shipments[week] if d>1 and (d-1)%7==0 else 0
        stock = industry.supply + incoming
        return stock, *self._shelf_terms(stock, d)

    def _shelf_terms(self, stock, d):
        week = (d-1)//7
        availability = stock / (stock + NORMAL_SHELF*.70)
        festival = any(start <= d < start+3 for start in self.deal_days)
        prices = np.maximum(199, BAND_PRICES - self.discounts[week]
                            - 35*festival - np.minimum(90, (stock/NORMAL_SHELF*23).astype(int)))
        fit = RELEVANCE * self.assortment_fit[week]
        return availability, prices, fit

    def _allocation(self, b, d):
        """Weekly media commitments use information collected through the preceding day."""
        week = (d-1)//7
        industry = b.industry
        shares = industry.shares
        if d>1 and (d-1)%7==0:
            # Recent category transactions and visible attention attract competing advertisers.
            # Own-brand activity is a minority influence on this large industry.
            sales_signal = CHANNEL_AUDIENCE @ industry.category
            signal = (.55*sales_signal + .35*industry.attention + .10*industry.last_activity)
            relative_price = self.reserve_fen[week] / np.array([160.,83.,118.])
            preferences = signal**1.5 / np.sqrt(relative_price)
            shares = .44*shares + .56*preferences/preferences.sum()
        if d>OPERATING_DAYS:
            return shares, np.zeros(3,dtype=int)
        seasonal = self.industry_pace[week] * (1.18 if any(abs(d-s)<3 for s in self.deal_days) else 1)
        daily = min(industry.remaining, round(INDUSTRY_BUDGET/OPERATING_DAYS * seasonal))
        envelopes = (daily*shares).astype(int)
        return shares, envelopes

    def _quote(self, week, i, competition):
        volume, floor = int(self.media_volume[week,i]), int(self.reserve_fen[week,i])
        quote = floor + (competition + volume-1)//volume
        return volume, floor, int(quote)

    def _market(self, b, d):
        week = (d-1)//7
        stock, availability, prices, fit = self._shelf(b,d)
        market = dict(segment_heat=dict(zip(SEGMENTS, self.heat[week].tolist())),
                      festival=any(start<=d<start+3 for start in self.deal_days),
                      announced_deal_days=[x for x in self.deal_days if d-2<=x<=d+5])
        market["substitutes"] = {}
        for s,name in enumerate(SEGMENTS):
            weights = availability*fit[s]
            # Median weighted by visible offer mass; supply is recorded across shared bands.
            if weights.sum():
                order = np.argsort(prices)
                median = int(prices[order[np.searchsorted(np.cumsum(weights[order]), weights.sum()/2)]])
                fit_index = round(100*np.average(fit[s],weights=weights))
            else:
                median, fit_index = 0, 0
            market["substitutes"][name] = dict(median_price_yuan=median, fit_index=fit_index,
                availability_index=round(100*np.average(availability,weights=fit[s])/.59))
        market["media"] = {}
        _, budgets = self._allocation(b,d)
        for i,ch in enumerate(CHANNELS):
            volume, floor, quote = self._quote(week,i,int(budgets[i]))
            market["media"][ch] = dict(quote_fen_per_touch=quote,
                available_touches=volume-int(budgets[i])//quote,
                industry_pressure_index=round(int(budgets[i])*100/(volume*floor)))
        return market

    @staticmethod
    def _channel_focus(action, channel):
        return SEGMENTS.index(action.get("channel_focus", {}).get(channel, action["focus"]))

    def _deliver(self, b, act, d, idx, noise, competition):
        week = (d-1)//7
        segment = self.segment[idx]
        eligible = (b.order_day[idx]==0) & ((self.checkout[idx]>=d) | (b.deferred[idx]>=d))
        actual_pressure = np.zeros(3)
        for i,ch in enumerate(CHANNELS):
            focus = self._channel_focus(act, ch)
            supply, floor, small_quote = self._quote(week, i, int(competition[i]))
            candidate = eligible.copy()
            if ch=="search":
                candidate &= (self.entry[idx]<=d+1) & ((self.loyalty[idx]>.25)
                             | (d-b.last_touch[0,idx]<9) | (d-b.last_touch[1,idx]<6))
            elif ch=="review":
                candidate &= (self.checkout[idx]>d) & (self.curious[idx]>.17)
            study = b.study
            if study and d<=study["end_day"] and study["channel"]==ch:
                candidate &= study["arm"][idx]!=0
            # Persistent channel visitors create repeat reach. Today's eligible pool is limited.
            affinity = .24 + .54*(segment==focus)
            candidate &= self.media_habit[i,idx] < affinity + .08*(noise[i]-.5)
            offers = np.flatnonzero(candidate)
            cap = min(act["spend_fen"][ch],b.available)
            max_bid = act.get("max_touch_bid_fen",{}).get(ch,5000)
            # Uniform clearing price floor + funded demand / slots. A bid ceiling
            # bounds affordable demand. Narrow audience capacity also caps market impact.
            cap = min(cap, max(0,(max_bid-floor)*supply-int(competition[i])),
                      len(offers)*max_bid)
            # A small targeted audience cannot raise the price by bidding for unreachable users.
            if len(offers)<supply:
                cap = min(cap, len(offers)*(small_quote+1)*supply//(supply-len(offers)))
            price = floor+(int(competition[i])+cap+supply-1)//supply
            count = min(len(offers),cap//price)
            if count < len(offers):
                ranks = noise[i+3,offers]
                offers = offers[np.argpartition(ranks,count)[:count]]
            ids = idx[offers]
            new_count = int(np.count_nonzero(b.last_touch[i,ids]<0))
            b.last_touch[i,ids] = d
            if ch=="review":
                b.review_pipeline[d+2] = ids
            spent = int(len(ids)*price)
            b.available -= spent
            b.book["media_fen"] += spent
            b.by_channel[ch].update(spend_fen=spent,touches=count,
                                    first_touches=new_count,repeat_touches=count-new_count)
            others = min(supply-count,int(competition[i])//price)
            paid = others*price
            b.industry.remaining -= paid
            b.industry.channel_spend[i] += paid
            actual_pressure[i] = count / supply
        return actual_pressure

    def _day(self, b, act, d, idx, noise):
        self._settle(b,d)
        if d>OPERATING_DAYS+7:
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
        if (d-1)%7==0 and d<=OPERATING_DAYS:
            industry.shares = shares
            industry.weekly_shares.append(dict(day=d,shares=dict(zip(CHANNELS,shares.tolist()))))
        mature = b.review_pipeline.pop(d,None)
        if mature is not None:
            b.last_mature_review[mature] = d
        activity = np.zeros(3)
        if d<=OPERATING_DAYS:
            activity = self._deliver(b,act,d,idx,noise,budgets)
        check = (self.checkout[idx]==d) | (b.deferred[idx]==d)
        for start in self.deal_days:
            if 1 <= start-d <= 3:
                wait = check & (self.price_sensitive[idx]>.57) & (act["coupon_yuan"]<80)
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
        bad_rate=.055 + .055*video[pick] + .035*(act["coupon_yuan"]==80) - .025*strength[pick]
        if len(bought):
            b.after[d+5]=(bought,noise[8,loc[pick]]<bad_rate,price)
        # An industry-wide category signal moves gradually. A brand's exposure affects
        # the narrow placement today, but only a fraction of next week's broad allocation.
        category = np.bincount(segment[pick],minlength=3)+other_segments
        industry.category = .80*industry.category + .20*category/(1+category.mean())
        visible_interest = CHANNEL_AUDIENCE @ (self.heat[week]/100)
        industry.attention = .80*industry.attention+.20*visible_interest
        industry.last_activity = .80*industry.last_activity+.20*(1+activity)

    def finish(self):
        result = super().finish()
        for path in (self.actual,self.organic):
            i = path.industry
            if (np.any(i.supply<0) or not np.array_equal(i.supply+i.sold,i.received)
                    or i.remaining<0 or int(i.channel_spend.sum())+i.remaining!=INDUSTRY_BUDGET):
                raise RuntimeError("aggregate market ledger does not reconcile")
        return result
