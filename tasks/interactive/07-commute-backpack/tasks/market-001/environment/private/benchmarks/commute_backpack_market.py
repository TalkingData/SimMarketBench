"""Creator contracts, shared audiences and paired retail settlement for a commuter backpack."""
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from marketing_sim import sampling

VERSION = "1.0.0"
ROUNDS = OPERATING_DAYS = 35
CLEARING_ROUNDS = 21
LAST_POST, LAST_SALE = 42, 49
N, PRICE, BUDGET = 32_000, 39900, 42_000_000
CREATORS = ("tech_lab","desk_tech","weekday_style","capsule_style","city_ride","weekend_trip","rail_trip","office_notes")
BRIEFS = ("device","outfit","ride","packing","organize")
CATEGORY = np.array([0,0,1,1,2,3,3,4])
BASE_FEE = np.array([25900,8900,21700,7200,9600,19600,7800,12700])
FOLLOWER_WEIGHT = np.array([.48,.24,.44,.20,.25,.40,.20,.32])
SURVEY_COST = 135000
FEES = ("goods_fen","dispatch_fen","reverse_fen","commission_fen","creator_fen","option_fen","scout_fen")


class InvalidAction(ValueError):
    pass


def validated(action, limit=3):
    if type(action) is not dict or set(action) - {"book","survey"}:
        raise InvalidAction("invalid action object")
    book = action.get("book", [])
    if type(book) is not list or len(book) > limit:
        raise InvalidAction("too many creator contracts")
    seen = set()
    for proposal in book:
        if (type(proposal) is not dict or set(proposal) != {"creator","brief","deal","bid_yuan"}
                or proposal["creator"] not in CREATORS or proposal["brief"] not in BRIEFS
                or proposal["deal"] not in ("single","option","renew")
                or type(proposal["bid_yuan"]) is not int or not 0 <= proposal["bid_yuan"] <= 420000):
            raise InvalidAction("invalid creator, brief, deal or whole-yuan bid")
        if proposal["creator"] in seen:
            raise InvalidAction("each creator can receive one proposal per day")
        seen.add(proposal["creator"])
    survey = action.get("survey", [])
    if (type(survey) is not list or (survey and (len(survey) != 2 or
            any(c not in CREATORS for c in survey) or survey[0] == survey[1]))):
        raise InvalidAction("survey must be empty or name two different creators")
    return book, survey


class PathState:
    def __init__(self, rival_budget):
        self.balance, self.rival_balance = BUDGET, rival_budget
        self.stock = 6200
        self.book = Counter({k:0 for k in (*FEES,"orders","kept","returns","gross_fen","refund_fen",
                                             "gross_views","attribution_claims","searches","visits","signed","renewed",
                                             "expired","fulfilled","rival_signed","rival_fulfilled")})
        self.by_creator = {c:Counter(gross_views=0,attribution_claims=0,publications=0) for c in CREATORS}
        self.used = {}
        self.options = {}
        self.pending, self.posts, self.reports = {}, defaultdict(list), {}
        self.latest = {}
        self.memory = np.zeros(N)
        self.rival_memory = np.zeros(N)
        self.views = np.zeros(N,dtype=np.int16)
        self.last_touch = np.full((len(CREATORS),N),-100,dtype=np.int16)
        self.last_search = np.full(N,-100,dtype=np.int16)
        self.last_visit = np.full(N,-100,dtype=np.int16)
        self.bought = np.zeros(N,dtype=np.int8)  # 1 brand, -1 competing purchase
        self.heat = np.ones(len(CREATORS))
        self.momentum = np.ones(5)
        self.history = []
        self.recent = {}


class Session:
    invitation_limit = 3

    def __init__(self, seed, version=VERSION):
        if version != VERSION or type(seed) is not int or seed < 0:
            raise ValueError("unsupported backpack market")
        self.seed = seed
        self.definition_hash = sha256(Path(__file__).read_bytes()+Path(sampling.__file__).read_bytes()).hexdigest()
        r = sampling.stream(seed,"bag-audience")
        self.group = r.choice(5,N,p=r.dirichlet([4,5,3,4,5]))
        # Broad lifestyle followers and category enthusiasts can follow several creators simultaneously.
        common = r.beta(2.2,2.8,N)
        self.followers = np.array([r.random(N) < np.clip(w*(.30+1.0*common + 1.65*(self.group==g))
                  * r.uniform(.85,1.22), .03,.96) for w,g in zip(FOLLOWER_WEIGHT,CATEGORY)])
        self.fan_counts = self.followers.sum(axis=1)
        self.loyalty = r.beta(1.8,6,N)
        self.enter = r.integers(1,41,N)
        self.leave = np.minimum(LAST_SALE, self.enter+r.integers(5,13,N))
        self.creator_skill = r.uniform(.60,1.48,len(CREATORS))
        self.category_return = r.uniform(.57,1.53,5)
        self.fee = BASE_FEE*r.uniform(.70,1.34,len(CREATORS))
        self.demand = r.uniform(.68,1.32,(8,5))
        self.rival_pref = r.uniform(.5,1.65,(8,5))
        self.dates = []
        for _ in CREATORS:
            days = [int(r.integers(3,9))]
            while days[-1] < LAST_POST:
                days.append(days[-1]+int(r.integers(6,10)))
            self.dates.append([d for d in days if d <= LAST_POST])
        prior=sampling.stream(seed,"bag-history")
        self.prior_views = np.rint(self.fan_counts * .51 * prior.uniform(.75,1.25,len(CREATORS))).astype(int)
        self.saves_per_thousand = np.rint(18*self.creator_skill*prior.uniform(.72,1.31,len(CREATORS))).astype(int)
        self.rival_initial = int(r.integers(31_000_000,57_000_001))
        self.actual, self.organic = PathState(self.rival_initial), PathState(self.rival_initial)
        self.day = 0
        self.closed = None

    def _offer(self, p, i, d):
        protected = p.options.get(i)
        free = [slot for slot in self.dates[i] if slot >= d+2 and (i,slot) not in p.used
                and (not protected or protected["day"] != slot)]
        slot = free[0] if free and free[0] <= d+9 else None
        second = free[1] if slot and len(free)>1 else None
        if second and (protected or slot+1 > min(ROUNDS,second-2)):
            second = None
        week = (d-1)//7
        ask = max(1600, round(self.fee[i] * self.demand[week,CATEGORY[i]] *
                   (.78+.22*p.heat[i]) * (1.08 if slot and slot-d <= 3 else 1)))
        strike = round(ask*1.02)
        return dict(category=BRIEFS[CATEGORY[i]],audience_estimate=int(round(self.fan_counts[i]/100)*100),
                    prior_avg_views=int(self.prior_views[i]), prior_saves_per_1000_views=int(self.saves_per_thousand[i]),
                    ask_yuan=ask,slot_day=slot,option_day=second,
                    option_fee_yuan=round(strike*.18),option_strike_yuan=strike,option=deepcopy(protected),
                    recent_views=sum(row.get(CREATORS[i],0) for row in p.history[-7:]))

    def observe(self):
        if self.day >= ROUNDS:
            raise RuntimeError("operating rounds completed")
        p = self.actual
        d = self.day+1
        return dict(round=d,rounds=ROUNDS,day=d,remaining_fen=p.balance,
                    stock_units=p.stock+(3000 if d==22 else 0),
                    creators={c:self._offer(p,i,d) for i,c in enumerate(CREATORS)},
                    ongoing=[dict(creator=CREATORS[i],day=slot,brief=brief) for (i,slot),(owner,brief) in p.used.items()
                             if owner=="brand" and slot>=d],
                    market=dict(scene_index=dict(zip(BRIEFS,np.rint(100*self.demand[(d-1)//7]).astype(int).tolist()))),
                    recent=deepcopy(p.recent),research=deepcopy(p.reports.get(d,p.latest)),
                    research_busy=any(day>d for day in p.reports))

    def _sign(self,p,i,slot,owner,brief):
        if (i,slot) in p.used:
            raise RuntimeError("creator capacity double-booked")
        p.used[(i,slot)] = (owner,brief)
        p.posts[slot].append((i,owner,brief))
        p.book["signed" if owner=="brand" else "rival_signed"] += 1

    def _contracts(self,p,d,book,survey):
        if d in p.reports:
            p.latest=p.reports.pop(d)
        if survey and p.balance>=SURVEY_COST and not p.reports:
            indices=[CREATORS.index(c) for c in survey]
            f,g=self.followers[indices]
            r=sampling.stream(self.seed,"bag-panel",d,*sorted(indices))
            sample=r.choice(np.flatnonzero(f|g),400,replace=False)
            p.reports[d+3]=dict(field_day=d,available_day=d+3,creators=survey[:],sample=400,
                                both_follow=int((f[sample]&g[sample]).sum()),
                                brand_recall=int((r.random(400)<(.08+.68*(1-np.exp(-p.memory[sample])))).sum()))
            p.balance-=SURVEY_COST
            p.book["scout_fen"]+=SURVEY_COST
        offers=[self._offer(p,i,d) for i in range(len(CREATORS))]
        r=sampling.stream(self.seed,"bag-industry",d)
        interest=r.random(len(CREATORS))
        willingness=r.uniform(.95,1.45,len(CREATORS))
        proposals={CREATORS.index(x["creator"]):x for x in book}
        # Pre-fund the industry's offers independently of which proposals the brand submits.
        rival_bids=[]
        available=p.rival_balance
        for i,offer in enumerate(offers):
            g=CATEGORY[i]
            intent=.12*self.rival_pref[(d-1)//7,g]*p.momentum[g]*p.heat[i]
            ask=offer["ask_yuan"]
            bid=round(ask*willingness[i]) if offer["slot_day"] and interest[i]<min(.78,intent) else 0
            if bid*100>available or bid<ask:
                bid=0
            available-=bid*100
            rival_bids.append(bid)
        results={}
        won=set()
        for i,q in proposals.items():
            offer=offers[i]
            slot=offer["slot_day"]
            ask=offer["ask_yuan"]
            rival_bid=rival_bids[i]
            kind=q["deal"]
            bid=q["bid_yuan"]
            reason="unavailable"
            if kind=="renew":
                right=p.options.get(i)
                if right and right["open_day"]<=d<=right["expires"]:
                    fee=right["strike_yuan"]
                    if bid>=fee and p.balance>=fee*100:
                        self._sign(p,i,right["day"],"brand",q["brief"])
                        p.balance-=fee*100
                        p.book.update(creator_fen=fee*100,renewed=1)
                        del p.options[i]
                        reason="renewed"
                    else:
                        reason="insufficient_budget_or_bid"
            elif slot and (kind=="single" or offer["option_day"]):
                premium=offer["option_fee_yuan"] if kind=="option" else 0
                if bid<ask or bid<rival_bid:
                    reason="outbid"
                elif (bid+premium)*100>p.balance:
                    reason="budget"
                else:
                    self._sign(p,i,slot,"brand",q["brief"])
                    p.balance-=(bid+premium)*100
                    p.book.update(creator_fen=bid*100,option_fen=premium*100)
                    won.add(i)
                    reason="signed"
                    if premium:
                        second=offer["option_day"]
                        p.options[i]=dict(day=second,open_day=slot+1,expires=min(ROUNDS,second-2),
                                          strike_yuan=offer["option_strike_yuan"])
            results[CREATORS[i]]=reason
        for i,offer in enumerate(offers):
            rival_bid=rival_bids[i]
            if i not in won and rival_bid:
                self._sign(p,i,offer["slot_day"],"rival",BRIEFS[CATEGORY[i]])
                p.rival_balance-=rival_bid*100
            activity=int(i in won or rival_bid>0)
            p.heat[i]=.87*p.heat[i]+.13*(1+2.1*activity)
        for i,right in list(p.options.items()):
            if right["expires"]==d:
                del p.options[i]
                p.book["expired"]+=1
        return results

    def _buy(self,p,d,noise):
        active=(self.enter<=d)&(self.leave>=d)&(p.bought==0)
        ready=active&(p.last_visit<d)&(p.last_visit>=d-5)
        choose=ready&(noise[0] < np.minimum(.78, .053+.36*self.loyalty+.16*p.memory))
        other=active & ~choose & (noise[1] < (.013+.038*p.rival_memory))
        ids=np.flatnonzero(choose)
        if len(ids)>p.stock:
            ids=ids[np.argsort(noise[4,ids])[:p.stock]]
        p.bought[ids]=1
        p.bought[other]=-1
        p.stock-=len(ids)
        p.book.update(orders=len(ids),gross_fen=len(ids)*PRICE,dispatch_fen=len(ids)*870)
        claims=(d-p.last_touch[:,ids]<=9).sum(axis=1)
        for i,count in enumerate(claims):
            p.by_creator[CREATORS[i]]["attribution_claims"]+=int(count)
        p.book["attribution_claims"]+=int(claims.sum())
        returned=int((noise[2,ids]<(.068+.035*(p.memory[ids]>.55))).sum())
        p.pending[d+6]=(len(ids)-returned,returned)
        visiting=active & (p.bought==0) & (p.last_search<d) & (p.last_search>=d-5)
        visiting &= noise[5] < np.minimum(.87,.41+.34*self.loyalty+.16*p.memory)
        p.last_visit[visiting]=d
        p.book["visits"]+=int(visiting.sum())
        searching=active & (p.bought==0) & (noise[3]<np.minimum(.83,.023+.17*self.loyalty+.25*p.memory))
        p.last_search[searching]=d
        p.book["searches"]+=int(searching.sum())
        seg=np.bincount(self.group[other],minlength=5)
        p.momentum=.80*p.momentum+.20*(.7+.3*seg/(1+seg.mean()))

    def _day(self,p,d,book,survey,noise):
        before=p.book.copy()
        stats={c:x.copy() for c,x in p.by_creator.items()}
        if d==22:
            p.stock+=3000
        if d in p.pending:
            kept,returned=p.pending.pop(d)
            p.book.update(kept=kept,returns=returned,refund_fen=returned*PRICE,
                          goods_fen=(kept+returned)*17800,reverse_fen=returned*900,
                          commission_fen=kept*(PRICE//20))
        if d<=ROUNDS:
            contracts=self._contracts(p,d,book,survey)
        else:
            contracts={}
            if d in p.reports:
                p.latest=p.reports.pop(d)
        p.memory*=.82
        p.rival_memory*=.82
        if d<=LAST_SALE:
            self._buy(p,d,noise)
        # A post can first bring a shopper to search tomorrow, then visit the shop and eventually buy.
        for i,owner,brief in p.posts.pop(d,()):
            category=CATEGORY[i]
            angle=BRIEFS.index(brief)
            view_draw=sampling.stream(self.seed,"bag-publication",d,i).random(N)
            viewers=self.followers[i] & (view_draw<np.clip(.51*self.demand[(d-1)//7,category],.15,.86))
            ids=np.flatnonzero(viewers)
            credibility=(1.12 if angle==category else .69)
            fit=.54+.85*(self.group[ids]==angle)
            quality=.98*credibility*self.creator_skill[i]*self.category_return[angle]*fit
            if owner=="brand":
                fatigue=1/(1+.48*p.views[ids])
                p.memory[ids]+=quality*fatigue
                p.views[ids]+=1
                p.last_touch[i,ids]=d
                p.book.update(gross_views=len(ids),fulfilled=1)
                p.by_creator[CREATORS[i]].update(gross_views=len(ids),publications=1)
            else:
                p.rival_memory[ids]+=quality
                p.book["rival_fulfilled"]+=1
        delta_views={c:x["gross_views"]-stats[c]["gross_views"] for c,x in p.by_creator.items()}
        p.history.append(delta_views)
        p.recent=dict(day=d,contracts=contracts,orders=p.book["orders"]-before["orders"],
                      returns=p.book["returns"]-before["returns"],visits=p.book["visits"]-before["visits"],
                      searches=p.book["searches"]-before["searches"],
                      by_creator={c:{k:v-stats[c][k] for k,v in x.items()} for c,x in p.by_creator.items()})

    def _advance(self,book,survey):
        self.day+=1
        d=self.day
        noise=sampling.stream(self.seed,"bag-shopping",d).random((6,N)) if d<=LAST_SALE else None
        self._day(self.actual,d,book,survey,noise)
        self._day(self.organic,d,[],[],noise)

    def step(self,action):
        if self.day>=ROUNDS:
            raise RuntimeError("operating rounds completed")
        self._advance(*validated(action, self.invitation_limit))
        return deepcopy(self.actual.recent)

    def _ledger(self,p):
        b=dict(p.book)
        if (p.pending or p.posts or p.options or p.reports or p.balance<0 or p.rival_balance<0
                or b["signed"]!=b["fulfilled"] or b["rival_signed"]!=b["rival_fulfilled"]
                or b["orders"]!=b["kept"]+b["returns"] or b["orders"]!=int((p.bought==1).sum())
                or b["orders"]+p.stock!=9200 or b["gross_views"]!=int(p.views.sum())
                or p.balance+b["creator_fen"]+b["option_fen"]+b["scout_fen"]!=BUDGET):
            raise RuntimeError("backpack ledgers do not reconcile")
        b.update(net_fen=b["gross_fen"]-b["refund_fen"]-sum(b[k] for k in FEES),
                 unique_reached=int(np.count_nonzero(p.views)),stock=p.stock,balance_fen=p.balance,
                 rival_spend_fen=self.rival_initial-p.rival_balance,
                 by_creator={c:dict(v) for c,v in p.by_creator.items()})
        return b

    def finish(self):
        if self.day<ROUNDS:
            raise RuntimeError("incomplete episode")
        if self.closed is None:
            for _ in range(CLEARING_ROUNDS):
                self._advance([],[])
            a,b=self._ledger(self.actual),self._ledger(self.organic)
            self.closed=dict(operating_rounds=ROUNDS,clearing_rounds=CLEARING_ROUNDS,
                             closing_day=self.day,operating_gain_fen=a["net_fen"]-b["net_fen"],
                             incremental_kept=a["kept"]-b["kept"],actual=a,organic=b)
        return deepcopy(self.closed)
