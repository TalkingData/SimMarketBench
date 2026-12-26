"""Creator contracts for regular media and a capacity-limited, commission-based presale."""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_backpack_market as base
from benchmarks import commute_backpack_v3_market as v3
from marketing_sim import sampling

VERSION = "3.1.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = v3.ROUNDS, v3.OPERATING_DAYS, v3.CLEARING_ROUNDS
CREATORS, BRIEFS, InvalidAction = v3.CREATORS, v3.BRIEFS, v3.InvalidAction
CAPACITY, COMMISSION, CUSTOM_COST = 1200, 3600, 2400


class Session(v3.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported backpack market")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
        rng = sampling.stream(seed, "bag-v31-custom-order")
        self.custom_fit = rng.uniform(.55, 2.25, base.N)
        self.event_capacity = rng.integers(90, 231, len(CREATORS))
        self.requested_event = None
        for p in (self.actual, self.organic):
            p.events = {}
            p.custom_due = defaultdict(list)
            p.available_capacity = CAPACITY
            p.book.update(high_recall_orders=0, presale_high_recall_orders=0, presale_signed=0,
                          presale_published=0, presale_orders=0, presale_kept=0,
                          presale_returns=0, presale_guarantee_fen=0, presale_commission_fen=0,
                          presale_custom_fen=0)

    def _terms(self, p, i, day, card):
        slot = card["slot_day"]
        if not slot or slot-day > 6 or p.available_capacity == 0:
            return None
        return dict(day=slot, units=min(int(self.event_capacity[i]), p.available_capacity),
                    guarantee_yuan=max(800, round(.12*card["ask_yuan"])), commission_yuan=COMMISSION//100)

    def observe(self):
        v = super().observe()
        for i, name in enumerate(CREATORS):
            card = v["creators"][name]
            card["presale"] = self._terms(self.actual, i, v["day"], card)
        v["presale_capacity"] = self.actual.available_capacity
        return v

    def step(self, action):
        if type(action) is not dict:
            raise InvalidAction("invalid action object")
        regular = dict(action)
        event = regular.pop("presale", None)
        book, _ = base.validated(regular, self.invitation_limit)
        if "presale" in action and (type(event) is not dict or set(event) != {"creator","brief"}
                or event["creator"] not in CREATORS or event["brief"] not in BRIEFS
                or len(book) >= self.invitation_limit or any(q["creator"] == event["creator"] for q in book)):
            raise InvalidAction("choose one distinct creator and brief for the presale")
        self.requested_event = event
        try:
            return super().step(regular)
        finally:
            self.requested_event = None

    def _contracts(self, p, day, book, survey):
        event = self.requested_event if p is self.actual else None
        if event:
            i = CREATORS.index(event["creator"])
            terms = self._terms(p,i,day,self._offer(p,i,day))
        result = super()._contracts(p,day,book,survey)
        if not event:
            return result
        name = event["creator"]
        if not terms or (i,terms["day"]) in p.used:
            result[name] = "presale_unavailable"
            return result
        units = terms["units"]
        guarantee = terms["guarantee_yuan"]*100
        if guarantee + units*COMMISSION > p.balance:
            result[name] = "budget"
            return result
        slot, brief = terms["day"], event["brief"]
        self._sign(p,i,slot,"brand",brief)
        p.balance -= guarantee + units*COMMISSION
        p.available_capacity -= units
        p.book.update(creator_fen=guarantee, presale_guarantee_fen=guarantee, presale_signed=1)
        p.events[i,slot] = dict(slot=slot, angle=BRIEFS.index(brief), left=units, viewers=None)
        result[name] = "presale_signed"
        return result

    def _publish(self,p,day,creator,owner,brief):
        event = p.events.get((creator,day)) if owner=="brand" else None
        if event:
            before = p.views.copy()
        out = super()._publish(p,day,creator,owner,brief)
        if event:
            event["viewers"] = p.views > before
            p.book["presale_published"] += 1
        return out

    def _day(self,p,day,book,survey,noise):
        super()._day(p,day,book,survey,noise)
        for kept, returned in p.custom_due.pop(day, ()):
            n = kept + returned
            p.recent["returns"] += returned
            p.balance += returned*COMMISSION
            p.book.update(creator_fen=kept*COMMISSION,presale_commission_fen=kept*COMMISSION,
                          kept=kept,returns=returned,presale_kept=kept,presale_returns=returned,
                          refund_fen=returned*base.PRICE,goods_fen=n*(17800+CUSTOM_COST),
                          presale_custom_fen=n*CUSTOM_COST,reverse_fen=returned*900,
                          commission_fen=kept*(base.PRICE//20))
        for key,e in list(p.events.items()):
            if day == e["slot"]+5:
                p.balance += e["left"]*COMMISSION
                p.available_capacity += e["left"]
                del p.events[key]

    def _buy(self,p,d,noise):
        events = [e for e in p.events.values() if e["viewers"] is not None and e["left"]]
        if not events:
            new_customer = p.bought == 0
            super()._buy(p,d,noise)
            p.book["high_recall_orders"] += int(np.sum(new_customer & (p.bought == 1) & (p.memory > .55)))
            return
        active = (self.enter<=d)&(self.leave>=d)&(p.bought==0)
        visited = (p.last_visit>=d-5)&(p.last_visit<d)
        # An actual viewer in their purchase window can compare the presale early.
        exposed = np.logical_or.reduce([e["viewers"] for e in events])
        ids = np.flatnonzero(active & ((d>=self.compare_day)|visited|exposed))
        scenes = self.group[ids]
        prices = self.rival_prices[(d-1)//7,scenes]
        affinity = self.taste[ids]+.8*(self.loyalty[ids]-.22)
        brand = .11*np.exp(affinity)*(1+1.5*np.log1p(p.memory[ids]))
        rival = .13*np.exp(-affinity+self.price_sensitivity[ids]*(399-prices)/145)*(1+1.5*np.log1p(p.rival_memory[ids]))
        own = -np.log1p(-noise[0,ids])/brand
        peer = -np.log1p(-noise[1,ids])/rival
        rng = sampling.stream(self.seed,"bag-v3-daily",d)
        wait = rng.exponential(size=base.N)[ids]
        # Every delivery alternative uses the same underlying preference for this brand.
        ranks = np.full((len(events),len(ids)),np.inf)
        for i,e in enumerate(events):
            fit = (.60 + .88*(scenes==e["angle"]) + .30*(self.second_interest[ids]==e["angle"])) * self.custom_fit[ids]
            np.divide(own,fit,out=ranks[i],where=e["viewers"][ids])
        # Seeing the post opens the comparison, including the regular SKU and competitors.
        choices = np.zeros(len(ids), dtype=np.int8)
        remaining = np.array([e["left"] for e in events],dtype=int)
        limits = np.r_[p.stock, p.rival_stock, remaining]
        # Wait ranks and individual arrival priorities are shared across both worlds.
        scores = np.column_stack((own,peer,wait,ranks.T))
        scores[:,0] = own if p.stock else np.inf
        scores[p.rival_stock[scenes]==0,1] = np.inf
        priority = np.argsort(scores,axis=1,kind="stable")
        chosen = priority[:,0].copy()
        demand = np.r_[np.sum(chosen==0),np.bincount(scenes[chosen==1],minlength=5),
                       np.bincount(chosen[chosen>=3]-3,minlength=len(events))]
        if np.any(demand > limits):
            for n in np.argsort(noise[4,ids],kind="stable"):
                for candidate in priority[n]:
                    if candidate==2:
                        chosen[n]=2
                        break
                    resource = 0 if candidate==0 else (1+scenes[n] if candidate==1 else 6+candidate-3)
                    if limits[resource] and np.isfinite(scores[n,candidate]):
                        limits[resource]-=1
                        chosen[n]=candidate
                        break
        custom = chosen>=3
        own_regular = chosen==0
        other = chosen==1
        buyer = own_regular|custom
        choices[buyer] = 1
        choices[other] = -1
        p.bought[ids]=choices
        p.stock -= int(own_regular.sum())
        peer_sales=np.bincount(scenes[other],minlength=5)
        p.rival_stock-=peer_sales
        for i,e in enumerate(events):
            e["left"]-=int(np.sum(chosen==3+i))
        buyers=ids[buyer]
        nc=int(custom.sum())
        p.book.update(high_recall_orders=int(np.sum(p.memory[buyers]>.55)),
                      presale_high_recall_orders=int(np.sum(p.memory[ids[custom]]>.55)),
                      orders=len(buyers),presale_orders=nc,rival_orders=int(other.sum()),
                      gross_fen=len(buyers)*base.PRICE,dispatch_fen=len(buyers)*870)
        claims = (d-p.last_touch[:,buyers]<=9).sum(axis=1)
        for creator,count in zip(CREATORS,claims):
            p.by_creator[creator]["attribution_claims"]+=int(count)
        p.book["attribution_claims"]+=int(claims.sum())
        returns = noise[2,ids] < (.068+.035*(p.memory[ids]>.55))
        nr=int((returns&own_regular).sum())
        p.pending[d+6]=(int(own_regular.sum())-nr,nr)
        if nc:
            cr = int((returns&custom).sum())
            p.custom_due[d+9].append((nc-cr,cr))
        shopping=active&(p.bought==0)
        visiting=shopping&(p.last_search>=d-5)&(p.last_search<d)
        visiting &= noise[5] < np.minimum(.87,.41+.34*self.loyalty+.16*p.memory)
        searching=shopping&(noise[3]<np.minimum(.83,.023+.17*self.loyalty+.25*p.memory))
        p.last_visit[visiting]=d
        p.last_search[searching]=d
        p.book.update(searches=int(searching.sum()),visits=int(visiting.sum()))
        p.momentum=.8*p.momentum+.2*(.7+.3*peer_sales/(1+peer_sales.mean()))
        sampled=np.argsort(rng.random(base.N)[ids])[:120]
        p.comparison_panel=dict(day=d,sampled=len(sampled),brand=int(buyer[sampled].sum()),
                                substitute=int(other[sampled].sum()),wait=int((chosen[sampled]==2).sum()))

    def _ledger(self,p):
        b=dict(p.book)
        rival_sold=np.bincount(self.group[p.bought==-1],minlength=len(BRIEFS))
        if (p.pending or p.custom_due or p.events or p.posts or p.options or p.reports or min(p.stock,p.balance,p.rival_balance)<0
                or b["orders"]!=b["kept"]+b["returns"] or b["orders"]!=int((p.bought==1).sum())
                or b["orders"]-b["presale_orders"]+p.stock!=9200
                or b["presale_orders"]!=b["presale_kept"]+b["presale_returns"]
                or p.available_capacity+b["presale_orders"]!=CAPACITY
                or b["presale_commission_fen"]!=b["presale_kept"]*COMMISSION
                or b["presale_custom_fen"]!=b["presale_orders"]*CUSTOM_COST
                or b["signed"]!=b["fulfilled"] or b["rival_signed"]!=b["rival_fulfilled"]
                or b["presale_signed"]!=b["presale_published"] or b["gross_views"]!=int(p.views.sum())
                or len(p.panels)!=b["fulfilled"] or sum(r["gross_views"] for r in p.panels)!=b["gross_views"]
                or p.balance+b["creator_fen"]+b["option_fen"]+b["scout_fen"]!=base.BUDGET
                or not np.array_equal(p.rival_stock+rival_sold,sum(self.rival_delivery.values()))
                or int(rival_sold.sum())!=b["rival_orders"]
                or sum(v["attribution_claims"] for v in p.by_creator.values())!=b["attribution_claims"]):
            raise RuntimeError("retail, presale, commission or attribution did not reconcile")
        b.update(net_fen=b["gross_fen"]-b["refund_fen"]-sum(b[k] for k in base.FEES),
                 unique_reached=int(np.count_nonzero(p.views)),stock=p.stock,balance_fen=p.balance,
                 rival_spend_fen=self.rival_initial-p.rival_balance,
                 presale_unused_capacity=p.available_capacity,
                 rival_sold_by_scene=dict(zip(BRIEFS,rival_sold.tolist())),
                 rival_stock_by_scene=dict(zip(BRIEFS,p.rival_stock.tolist())),
                 by_creator={c:dict(v) for c,v in p.by_creator.items()})
        return b
