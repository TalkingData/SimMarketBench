"""New customer acquisition across review, short video and commerce search touchpoints."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from marketing_sim import sampling

VERSION = "1.0.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = 28, 56, 14
CHANNELS = ("review", "video", "search")
SEGMENTS = ("run", "commute", "gym")
BUDGET = 36_000_000
DAILY_LIMIT = 1_200_000
STOCK = 10_000
INBOUND = {29:3000, 43:2000}
POPULATION = 112_000
STUDY_FEE = 60_000
ORGANIC = dict(spend_fen=dict.fromkeys(CHANNELS, 0), focus="run", landing="neutral",
               coupon_yuan=0, study="none")
ATTRIBUTION_DAYS = (10, 5, 2)


class InvalidAction(ValueError):
    pass


class Brand:
    def __init__(self):
        self.stock = self.rival_stock = STOCK
        self.available = BUDGET
        self.rival_budget = 18_000_000
        self.rival_share = .5
        self.rival_focus = 0
        self.rival_review = 1.
        # Positive purchase day: own order. Negative day: competing brand order.
        self.order_day = np.zeros(POPULATION, dtype=np.int16)
        self.deferred = np.zeros(POPULATION, dtype=np.int16)
        self.kept = np.zeros(POPULATION, dtype=bool)
        self.last_touch = np.full((3, POPULATION), -100, dtype=np.int16)
        self.last_mature_review = np.full(POPULATION, -100, dtype=np.int16)
        self.review_pipeline = {}
        self.after = {}
        self.book = Counter()
        self.by_channel = {c: Counter(spend_fen=0, touches=0, attributed_orders=0) for c in CHANNELS}
        self.study = None
        self.studies = []

    def ledger(self):
        row = {k: self.book[k] for k in ("orders", "returns", "kept_new", "revenue_fen",
              "fulfillment_fen", "commission_fen", "reverse_fen", "media_fen", "study_fen", "rival_orders")}
        row["net_fen"] = row["revenue_fen"] - sum(row[k] for k in (
            "fulfillment_fen", "commission_fen", "reverse_fen", "media_fen", "study_fen"))
        row["stock_units"] = self.stock
        row["by_channel"] = {c:dict(self.by_channel[c]) for c in CHANNELS}
        return row


class Session:
    def __init__(self, seed, version=VERSION):
        if version != VERSION or type(seed) is not int or seed < 0:
            raise ValueError("unsupported sport earphone world")
        self.seed = seed
        self.definition_hash = sha256(Path(__file__).read_bytes() +
                                      Path(sampling.__file__).read_bytes()).hexdigest()
        rng = sampling.stream(seed, "earphones-people")
        self.segment = rng.choice(3, POPULATION, p=(.32, .43, .25))
        self.entry = rng.integers(1, OPERATING_DAYS+1, POPULATION)
        self.checkout = self.entry + rng.integers(0, 8, POPULATION)
        self.loyalty = rng.beta(1.2, 4., POPULATION)
        self.curious = rng.random(POPULATION)
        self.price_sensitive = rng.random(POPULATION)
        self.appeal = rng.random(POPULATION)
        # Persistent shifts in audience and the prices of competing placements.
        self.heat = rng.integers(65, 146, size=(10,3))
        self.tariff = rng.uniform(.60, 1.7, size=(10,3))
        self.response = rng.uniform(.40, 1.50, size=(3,3))[None,:,:] * rng.uniform(.62,1.36, size=(10,3,3))
        self.deal_days = sorted([int(rng.integers(15,23)), int(rng.integers(35,46))])
        self.actual, self.organic = Brand(), Brand()
        self.t = self.day = 0
        self.recent = {}
        self.closed = None

    def _market(self, b, d):
        week = (d-1)//7
        festival = any(start <= d < start+3 for start in self.deal_days)
        chasing = b.rival_share < .46 and b.rival_stock > 200
        price = 699 - (70 if chasing or festival else 0)
        if b.rival_budget < 100_000 or b.rival_stock < 100:
            price = 699
        return dict(segment_heat=dict(zip(SEGMENTS, map(int, self.heat[week]))),
                    rival_price_yuan=price, rival_focus=SEGMENTS[b.rival_focus],
                    festival=festival, announced_deal_days=[x for x in self.deal_days if d-2 <= x <= d+5])

    def observe(self):
        if self.t >= ROUNDS:
            raise RuntimeError("operating rounds completed")
        b = self.actual
        return dict(round=self.t+1, rounds=ROUNDS, day=self.day+1, remaining_fen=b.available,
                    stock_units=b.stock, inbound=[{"day":d,"units":n} for d,n in INBOUND.items() if d>self.day],
                    market=self._market(b,self.day+1), recent=deepcopy(self.recent),
                    study_busy=b.study is not None, studies=deepcopy(b.studies))

    def validate(self, action):
        if not isinstance(action, dict):
            raise InvalidAction("action must be a JSON object")
        if not action:
            return deepcopy(ORGANIC)
        required = {"spend_fen", "focus", "landing", "coupon_yuan"}
        if not required <= action.keys() or action.keys()-required-{"study"}:
            raise InvalidAction("expected spend_fen, focus, landing, coupon_yuan and optional study")
        budget = action["spend_fen"]
        if (type(budget) is not dict or set(budget) != set(CHANNELS)
                or any(type(n) is not int or n<0 for n in budget.values()) or sum(budget.values())>DAILY_LIMIT):
            raise InvalidAction("three nonnegative integer daily budgets, at most 1200000 fen in total")
        if (action["focus"] not in SEGMENTS or action["landing"] not in ("fit","proof","deal")
                or type(action["coupon_yuan"]) is not int or action["coupon_yuan"] not in (0,40,80)
                or action.get("study","none") not in ("none",*CHANNELS)):
            raise InvalidAction("unknown audience, landing, coupon or study channel")
        return {**action, "study":action.get("study","none")}

    def _study(self, b, action, d):
        if action["study"] == "none" or b.study is not None or b.available < STUDY_FEE:
            return
        rng = sampling.stream(self.seed, "earphones-study", d)
        eligible = np.flatnonzero((b.order_day==0) & (self.segment==SEGMENTS.index(action["focus"])))
        n = min(1800, len(eligible)//2)
        if not n:
            return
        sample = rng.choice(eligible, 2*n, replace=False)
        arm = np.full(POPULATION,-1,dtype=np.int8)
        arm[sample[:n]] = 0
        arm[sample[n:]] = 1
        b.study = dict(start_day=d, end_day=d+5, published_day=d+11, focus=action["focus"],
                       channel=action["study"], control_n=n, treatment_n=n, arm=arm)
        b.available -= STUDY_FEE
        b.book["study_fen"] += STUDY_FEE

    def _settle(self, b, d):
        sales = b.after.pop(d,None)
        if sales:
            ids, bad, price = sales
            good = ids[~bad]
            b.kept[good] = True
            b.book.update(returns=int(bad.sum()), kept_new=len(good), revenue_fen=len(good)*price,
                          commission_fen=len(good)*(price//20), reverse_fen=int(bad.sum())*1800)
        study = b.study
        if study and d+1 == study["published_day"]:
            row = {k:v for k,v in study.items() if k!="arm"}
            converted = b.kept & (b.order_day>=study["start_day"]) & (b.order_day<=study["end_day"])
            for i,arm in enumerate(("control","treatment")):
                row[arm+"_kept"] = int(np.count_nonzero(converted & (study["arm"]==i)))
            b.studies.append(row)
            b.study = None

    def _buy_media(self, b, act, d, idx, noise, heat):
        focus = SEGMENTS.index(act["focus"])
        for i,c in enumerate(CHANNELS):
            cap = min(act["spend_fen"][c],b.available)
            if cap==0:
                continue
            seg = self.segment[idx]
            # Search is mostly already-interested traffic, including interest created by earlier posts.
            if c=="search":
                candidate = (self.entry[idx]<=d+1) & ((self.loyalty[idx]>.26) | (d-b.last_touch[0,idx]<8) | (d-b.last_touch[1,idx]<5))
                unit_cost = 195
            elif c=="review":
                candidate = (self.curious[idx]>.17) & (self.checkout[idx]>d)
                unit_cost = 100
            else:
                candidate = self.curious[idx]<.86
                unit_cost = 68
            candidate &= (b.order_day[idx]==0) & ((self.checkout[idx]>=d) | (b.deferred[idx]>=d))
            study=b.study
            if study and d<=study["end_day"] and study["channel"]==c:
                candidate &= study["arm"][idx]!=0
            # Only available placements can be purchased. An overlapping person's other platforms remain open.
            density = (.15 + .43*(seg==focus)) * np.clip(heat[seg]/100, .65, 1.45)
            impressions = np.flatnonzero(candidate & (noise[i] < density))
            rival = 1 + .50*(b.rival_focus==focus)*b.rival_review
            cost = max(1,int(unit_cost*self.tariff[(d-1)//7,i]*rival))
            count = min(len(impressions),cap//cost)
            if count < len(impressions):
                rank = noise[i+3,impressions]
                impressions = impressions[np.argpartition(rank,count)[:count]]
            ids = idx[impressions]
            b.last_touch[i,ids] = d
            if c=="review":
                b.review_pipeline[d+2] = ids
            spent = count*cost
            b.available -= spent
            b.book["media_fen"] += spent
            b.by_channel[c].update(spend_fen=spent,touches=count)

    def _day(self, b, act, d, idx, noise):
        self._settle(b,d)
        if d > OPERATING_DAYS+7:
            return
        if d in INBOUND:
            b.stock += INBOUND[d]
            b.rival_stock += INBOUND[d]
        market = self._market(b,d)
        heat = self.heat[(d-1)//7]
        # Competing review cooperation is renewed weekly against cash, segment opportunities and share loss.
        if (d-1)%7==0:
            own_focus = np.array([np.count_nonzero((b.order_day>d-8)&(b.order_day>0)&(self.segment==i)) for i in range(3)])
            b.rival_focus = int(np.argmax(heat + own_focus/10))
            commitment = min(b.rival_budget, int(1_250_000*(1.55-b.rival_share)), b.rival_stock*700)
            b.rival_budget -= commitment
            b.rival_review = commitment/1_250_000
        ids = b.review_pipeline.pop(d,None)
        if ids is not None:
            b.last_mature_review[ids] = d
        if d<=OPERATING_DAYS:
            self._buy_media(b,act,d,idx,noise,heat)
        check = (self.checkout[idx]==d) | (b.deferred[idx]==d)
        for start in self.deal_days:
            if 1 <= start-d <= 3:
                wait = check & (self.price_sensitive[idx]>.57) & (act["coupon_yuan"]<80)
                b.deferred[idx[wait]] = start
                check &= ~wait
        loc = np.flatnonzero(check & (b.order_day[idx]==0))
        h = idx[loc]
        seg = self.segment[h]
        rival_price = market["rival_price_yuan"]
        price = (699-act["coupon_yuan"])*100
        strength = np.maximum(0., 1-(d-b.last_mature_review[h])/12)
        video = np.maximum(0., 1-(d-b.last_touch[1,h])/6)
        search = np.maximum(0., 1-(d-b.last_touch[2,h])/3)
        exposed = (strength+video+search)>0
        # Public cue signals are useful but neither need nor true media effect per person is disclosed.
        interest = .048 + .33*self.loyalty[h]**1.6
        response = self.response[(d-1)//7]
        persuasion = response[0,seg]*(.13 + .14*(seg==0))*strength
        persuasion += response[1,seg]*(.08+.21*(seg==2))*video
        persuasion += response[2,seg]*(.035+.13*(seg==1))*search + .12*strength*np.maximum(video,search)
        tailored = (act["landing"]=="fit")*(seg==0) | (act["landing"]=="proof")*(seg==2) | (act["landing"]=="deal")*(seg==1)
        own = (interest + persuasion + .045*exposed*tailored + act["coupon_yuan"]*.00145*self.price_sensitive[h])
        own *= (.70 + .30*heat[seg]/100) * (1.12 if market["festival"] else 1.)
        rival = .14 + .13*self.appeal[h] + .065*(seg==b.rival_focus)*b.rival_review
        rival += (699-rival_price)*.0013*self.price_sensitive[h]
        # One checkout and one mutually exclusive choice. A common outcome draw preserves the paired baseline.
        u = noise[6,loc]
        rival_prob = rival/(1+own+rival) if b.rival_stock else np.zeros(len(h))
        own_prob = own/(1+own+rival) if b.stock else np.zeros(len(h))
        if not b.rival_stock and b.stock:
            own_prob=own/(1+own)
        if not b.stock and b.rival_stock:
            rival_prob=rival/(1+rival)
        pick = np.flatnonzero(u<own_prob)
        other = np.flatnonzero(u>=1-rival_prob)
        if len(pick)>b.stock:
            pick=pick[np.argsort(noise[7,loc[pick]])[:b.stock]]
        if len(other)>b.rival_stock:
            other=other[np.argsort(noise[7,loc[other]])[:b.rival_stock]]
        bought=h[pick]
        b.stock-=len(bought)
        # The quoted promotion is payable out of the same rival launch fund as creator cooperation.
        rival_subsidy = (699-rival_price)*100
        if rival_subsidy and len(other)*rival_subsidy>b.rival_budget:
            other = other[np.argsort(noise[7,loc[other]])[:b.rival_budget//rival_subsidy]]
        b.rival_budget -= len(other)*rival_subsidy
        b.rival_stock-=len(other)
        b.order_day[bought]=d
        b.order_day[h[other]]=-d
        b.book.update(orders=len(bought),rival_orders=len(other),fulfillment_fen=len(bought)*31200)
        for i,c in enumerate(CHANNELS):
            b.by_channel[c]["attributed_orders"]+=int(np.sum(d-b.last_touch[i,bought]<ATTRIBUTION_DAYS[i]))
        bad_rate=.055 + .055*video[pick] + .035*(act["coupon_yuan"]==80) - .025*strength[pick]
        bad=noise[8,loc[pick]]<bad_rate
        if len(bought):
            b.after[d+5]=(bought,bad,price)
        if len(bought)+len(other)>0:
            b.rival_share=.85*b.rival_share+.15*len(other)/(len(bought)+len(other))

    def _advance(self, act):
        self.day += 1
        d=self.day
        # Each counterfactual receives the same amount/order of exogenous draws, independent of actions.
        idx=np.flatnonzero((self.checkout>=d-3)&(self.entry<=d+9))
        noise=sampling.stream(self.seed,"earphones-day",d).random((9,len(idx)))
        self._day(self.actual,act,d,idx,noise)
        self._day(self.organic,ORGANIC,d,idx,noise)

    def step(self,action):
        if self.t>=ROUNDS:
            raise RuntimeError("operating rounds completed")
        act=self.validate(action)
        before=self.actual.ledger()
        self._study(self.actual,act,self.day+1)
        for _ in range(2):
            self._advance(act)
        self.t+=1
        after=self.actual.ledger()
        self.recent={k:after[k]-before[k] for k in ("orders","returns","kept_new","revenue_fen","media_fen","study_fen")}
        self.recent["by_channel"]={c:{k:v-before["by_channel"][c][k] for k,v in row.items()}
                                   for c,row in after["by_channel"].items()}
        return deepcopy(self.recent)

    def finish(self):
        if self.t!=ROUNDS:
            raise RuntimeError("incomplete episode")
        if self.closed is None:
            for _ in range(CLEARING_ROUNDS):
                self._advance(ORGANIC)
            a,b=self.actual.ledger(), self.organic.ledger()
            for x in (a,b):
                if x["orders"]!=x["kept_new"]+x["returns"] or x["stock_units"]+x["orders"]!=STOCK+sum(INBOUND.values()):
                    raise RuntimeError("incomplete settlement")
            self.closed=dict(operating_rounds=ROUNDS,clearing_rounds=CLEARING_ROUNDS,closing_day=self.day,
                             operating_gain_fen=a["net_fen"]-b["net_fen"],
                             incremental_kept_new=a["kept_new"]-b["kept_new"],actual=a,organic=b,
                             studies=deepcopy(self.actual.studies))
        return deepcopy(self.closed)
