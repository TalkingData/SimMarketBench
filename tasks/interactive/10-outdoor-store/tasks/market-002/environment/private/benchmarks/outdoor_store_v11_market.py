"""Six weeks of shared shelf and live commerce. All money internally in fen."""
from hashlib import sha256
from pathlib import Path
import numpy as np

from marketing_sim.sampling import stream
from marketing_sim.demand import DemandRules, Offer, _choices
from math import log

VERSION = "1.1.0"
ROUNDS = OPERATING_DAYS = 42
CLEARING_ROUNDS = 18
COST = np.array([390, 335, 65, 43])*100
LIST = np.array([699, 599, 129, 89])
# Orders by shopping mission, columns are physical goods.
BOM = np.array([[1,0,0,1],[0,1,0,0],[0,0,1,0],[0,0,0,1]])
SHARE = np.array([1,1.2,1,.8,1])
HISTORY = np.array([40,30,35,15])
NAMES = ("prices","buy","rush","reserve")


class InvalidAction(ValueError):
    pass


def allocate(quantity, weights):
    """Whole units proportional to nonnegative weights with stable remainder ties."""
    if quantity <= 0 or weights.sum() == 0:
        return np.zeros(len(weights), dtype=int)
    shares = quantity*weights/weights.sum()
    result = shares.astype(int)
    result[np.argsort(result-shares, kind="stable")[:quantity-result.sum()]] += 1
    return result


class Session:
    def __init__(self, seed, version=VERSION, *, ordinary=False):
        if version != VERSION:
            raise ValueError(version)
        self.definition_hash = sha256(Path(__file__).read_bytes()+str(seed).encode()).hexdigest()
        r = stream(seed, "outdoor-store", "opening")
        self.seed = seed
        self.day = 1
        self.cash = np.array([520000,750000,450000,320000,580000])*100
        self.stock = np.array([[600,450,525,825],[800,600,700,1100],[300,660,360,600],
                               [500,140,300,680],[400,300,490,770]])
        self.inbound = np.zeros((64,5,4), dtype=int)
        opening = np.array([[200,150,175,275],[240,180,210,330],[120,240,120,180],
                            [180,60,100,220],[200,150,175,275]])
        for k, date in enumerate([3,5,3,5]):
            self.inbound[date,:,k] = opening[:,k]
        self.funds = np.zeros((64,5), dtype=int)
        self.funds[2] = self.funds[5] = np.rint(53679.8*100*SHARE).astype(int)
        self.initial = int(self.cash[0]+(self.stock[0]+opening[0])@COST+self.funds[:,0].sum())
        old = np.rint(SHARE[:,None]*HISTORY).astype(int)
        self.locked = old@BOM
        self.old = old
        self.prices = np.tile(LIST,(5,1))
        self.demand = np.zeros((8,4),dtype=int)  # remaining shopping days × basket
        self.seen=np.zeros_like(self.demand)
        self.mix = np.array([.4,.3,.21,.09])
        self.arrivals = r.multinomial(54000, np.ones(42)/42)
        self.urgency = r.uniform(.15,.85,7)
        self.appeal = r.uniform(.48,1.09)
        self.rivals = r.uniform(.86,1.16,(4,4))
        self.weather = r.uniform(.78,1.16,7)
        self.media_rate = stream(seed, "outdoor-media").uniform(.25,2.15,7)
        self.forecast = self.weather+r.uniform(-.08,.08,7)
        self.extended_terms = (r.random()<.18) and not ordinary
        self.lead = r.integers(4,8,43)
        self.returns = r.uniform(.015,.067,(43,4))
        self.return_stock = np.zeros_like(self.inbound)
        self.memory = np.array([.35]*5)
        self.content = np.array([.45]*5)
        self.offers = {}
        self.slots = {2,5}
        self.notices = {2:80,5:115}
        self.last = {}
        self.refund_events = np.zeros((64,5,4),dtype=int)
        self.dispatch = np.zeros_like(self.inbound)
        self.dispatch[2] = self.locked
        self.dispatch_fees = np.zeros((64,5),dtype=int)
        self.dispatch_fees[2] = self.old.sum(axis=1)*1600
        self.pending_refund_cash=np.zeros((64,64,5), dtype=int)
        self.share_due = np.zeros((64,5))
        self.supply = np.zeros(4,dtype=int)
        self.fast = self.supply.copy()
        self.pool(6000)
        self.open_day()
        self.finished = None

    def pool(self, n):
        urgent = self.urgency[(self.day-1)//7]
        for window, count in [(2,round(n*urgent)),(6,n-round(n*urgent))]:
            self.demand[window] += allocate(count,self.mix)

    def open_day(self):
        d = self.day
        self.cash += self.funds[d]
        self.funds-=self.pending_refund_cash[d]
        self.stock += self.inbound[d]+self.return_stock[d]
        self.cash -= self.dispatch_fees[d]
        self.stock -= self.dispatch[d]
        self.locked -= self.dispatch[d]
        self.memory = .82*self.memory+self.share_due[d]
        if d <= 42:
            if d%7 == 1:
                batch = np.array([2200,1650,1925,3025])
                self.supply += batch
                self.fast = batch//10
            self.pool(self.arrivals[d-1])

    def observe(self):
        d = self.day
        return dict(round=d, rounds=42, cash_fen=int(self.cash[0]),
                    stock=(self.stock[0]-self.locked[0]).tolist(), prices=self.prices[0].tolist(),
                    inbound=self.inbound[d+1:d+8,0].tolist(), payouts_fen=self.funds[d+1:d+14,0].tolist(),
                    media_quote_index=round(100/self.media_rate[(d-1)//7]), supplier=self.supply.tolist(), expedited=self.fast.tolist(), lead_days=int(self.lead[d]),
                    sessions=sorted(x for x in self.slots if x>=d),
                    announced_prices={str(x):v for x,v in self.offers.items() if x>=d},
                    settlement_days=10 if self.extended_terms and d>=22 else 5,
                    announcement=("D22起新单确认收货后10日到账" if self.extended_terms and d>=15 else ""),
                    reservations={str(x):n for x,n in self.notices.items() if x>=d},
                    peer_sessions=[[t for t in range(d,min(43,d+7)) if (t+j)%3!=0] for j in range(4)],
                    peer_prices=self.prices[1:].tolist(), weekend_outlook=round(float(self.forecast[(d-1)//7]),2),
                    receipt=self.last)

    def step(self, a):
        d = self.day
        if not isinstance(a,dict) or set(a)-set(NAMES)-{"live","announce","content","media","bundle","cancel","offer_prices"}:
            raise InvalidAction("unknown action field")
        for k in (*NAMES,"offer_prices"):
            if k in a and (type(a[k])!=list or len(a[k])!=4 or
                           any(type(x)!=int or x<(1 if k in ("prices","offer_prices") else 0) for x in a[k])):
                raise InvalidAction(f"{k}: expected four nonnegative integers (positive for prices)")
        for k in ("live","content","bundle"):
            if k in a and type(a[k])!=bool:
                raise InvalidAction(k)
        cancel=a.get("cancel",0)
        if type(cancel)!=int or (cancel and cancel not in self.slots) or (cancel and cancel<d):
            raise InvalidAction("unknown future session")
        notice=a.get("announce",0)
        media=a.get("media",0)
        if type(notice)!=int or (notice!=0 and not d<notice<=42) or type(media)!=int or media<0:
            raise InvalidAction("invalid announcement day or media")
        if "offer_prices" in a and not notice:
            raise InvalidAction("offer_prices requires announce")
        if any(x>9007199254740991 for k in ("prices","offer_prices") for x in a.get(k,[])):
            raise InvalidAction("price exceeds exact JSON integer range")
        if cancel and cancel in self.offers:
            raise InvalidAction("published price commitment cannot be cancelled")
        if notice in self.offers and "offer_prices" in a:
            raise InvalidAction("session prices already published")
        # Bound requested quantities to actual supply before fixed-width arithmetic.
        def quantities(key, limit):
            return np.array([min(x,int(y)) for x,y in zip(a.get(key,[0]*4),limit)])
        avail=self.stock-self.locked
        hold=quantities("reserve",avail[0])
        buy=quantities("buy",self.supply)
        rush=quantities("rush",np.minimum(self.fast,self.supply-buy))
        claim=int(buy@COST+rush@(COST*112//100))+media*100+int(a.get("content",False))*80000
        if claim>max(0,int(self.cash[0])):
            raise InvalidAction("insufficient opening cash")
        old_prices=self.prices.copy()
        if d in self.offers:
            old_prices[0]=np.minimum(old_prices[0],self.offers[d])
        if "prices" in a:
            self.prices[0]=a["prices"]
        if cancel:
            self.slots.remove(cancel)
            self.notices.pop(cancel,None)
        live=a.get("live",d in self.slots)
        if notice:
            self.slots.add(notice)
            if "offer_prices" in a:
                self.offers[notice]=a["offer_prices"].copy()
            self.notices.setdefault(notice,round(30+45*self.content[0]))
        # Suppliers allocate against independent wallets and shared stock.
        requests=np.zeros((5,4),dtype=int)
        requests[0]=buy
        for j in range(1,5):
            target=np.array([400,300,350,550])*SHARE[j]*1.25
            needed=np.maximum(0,target-avail[j]-self.inbound[d+1:,j].sum(axis=0)).astype(int)
            scale=min(1,max(0,self.cash[j]) / max(1,needed@COST))
            requests[j]=(needed*scale).astype(int)
            price_factor=np.clip(.94+.05*old_prices[0]/LIST+.08*(target-avail[j])/target,.8,1.20)
            self.prices[j]=np.rint(LIST*price_factor*self.rivals[j-1]).astype(int)
        self.cash[0]-=rush@(COST*112//100)+media*100+int(a.get("content",False))*80000
        self.inbound[d+2+(d%2),0]+=rush
        self.fast-=rush
        self.supply-=rush
        confirmed=[]
        for k in range(4):
            req=requests[:,k]
            fill=allocate(min(req.sum(),self.supply[k]),req)
            self.inbound[d+self.lead[d],:,k]+=fill
            confirmed.append(int(fill[0]))
            self.cash-=fill*COST[k]
            self.supply[k]-=fill.sum()
        self.fast=np.minimum(self.fast,self.supply)
        self.content*=.80
        self.content[0]+=int(a.get("content",False))*(.34 if live else .48)
        self.content[1:]+=.12
        onair=np.array([live,*[(d+j)%3!=0 for j in range(4)]])
        attention=.62+.36*onair+.23*self.content+.16*self.memory
        attention[0]*=self.appeal*.90
        paid_attention=self.media_rate[(d-1)//7]*min(2,(media/12857)**.5)*.60
        attention[0]+=paid_attention
        if live:
            attention[0]+=min(.5,self.notices.get(d,0)/400)
        available=avail.copy()
        available[0]-=hold
        sold=np.zeros((5,4),dtype=int)
        visits=0
        returning=0
        entry_visits=np.zeros(3,dtype=int)
        entry_orders=np.zeros(3,dtype=int)
        rival_total=0
        boms=np.tile(BOM,(5,1,1))
        if not a.get("bundle",True):
            boms[0,0,3]=0
        selling=self.prices.copy()
        if d in self.offers:
            selling[0]=np.minimum(selling[0],self.offers[d])
        ticket=np.einsum("ij,ikj->ik",selling.astype(float),boms)
        for k,parts in enumerate(BOM):
            cap=np.where(boms[:,k]>0,available,10**9).min(axis=1)
            relative=ticket[:,k]/(LIST@parts)
            attraction=attention*np.exp(np.clip(-4.5*(relative-1),-100,8))*SHARE
            if k==0 and not a.get("bundle",True):
                attraction[0]*=.63
            # One audience for discovery, purchase and carry-over. The core choice
            # kernel dispatches each participant to exactly one buy / wait / exit.
            outlets = [Offer(str(j), str(j), 0, log(max(1e-80, attraction[j])))
                       for j in range(1,5)]
            for t in range(7):
                n=int(self.demand[t,k])
                if not n:
                    continue
                prior=int(self.seen[t,k])
                discovery=min(.94, attention[0]/(2+attention.sum()))
                recall=.26
                repeat=round(prior*(recall+(1-recall)*discovery))
                fresh=round((n-prior)*discovery)
                visiting=fresh+repeat
                sources=allocate(visiting,np.array([.45, .7*live, .18+self.content[0]+paid_attention]))
                entry_visits+=sources
                visits+=visiting
                returning+=repeat
                wait=(10+9*t)/self.weather[(d-1)//7]
                offers=[min(np.dot(v,boms[0,k]),ticket[0,k]) for day,v in self.offers.items()
                        if d<day<=d+t]
                if offers:
                    wait*=1+min(.6,1-min(offers)/max(1,ticket[0,k]))
                rules=DemandRules(wait_weight=wait,exit_weight=8.4 if t<2 else 6.4)
                survivors=known_survivors=orders=0
                for group,(size,visited,known) in enumerate(((repeat,True,True),(fresh,True,False),
                        (prior-repeat,False,True),(n-prior-fresh,False,False))):
                    if not size:
                        continue
                    menu=[offer for j,offer in enumerate(outlets,1) if cap[j]]
                    if visited and cap[0]:
                        fit=(1.18 if known else .84)*6.35*np.exp(np.clip(-4.5*(relative[0]-1),-100,8))
                        if k==0 and not a.get("bundle",True):
                            fit*=.63
                        menu.append(Offer("0","0",0,log(fit)))
                    rng=stream(self.seed,"outdoor-choice",d,k,t,group)
                    left=size
                    for (action,sku),count in _choices(menu,rules,t>0,size,rng):
                        if action=="exit":
                            left-=count
                        if action=="buy":
                            shop=int(sku)
                            filled=min(cap[shop],count)
                            cap[shop]-=filled
                            sold[shop,k]+=filled
                            left-=filled
                            if shop==0:
                                orders+=filled
                            else:
                                rival_total+=filled
                    survivors+=left
                    if known or visited:
                        known_survivors+=left
                entry_orders+=allocate(orders,sources)
                self.demand[t,k]=survivors
                self.seen[t,k]=known_survivors
            available-=sold[:,k,None]*boms[:,k]
        self.audit_day=dict(peer_orders=rival_total,expired=int(self.demand[0].sum()),
                            waiting=int(self.demand[1:].sum()))
        self.demand[:-1]=self.demand[1:].copy()
        self.demand[-1]=0
        self.seen[:-1]=self.seen[1:].copy()
        self.seen[-1]=0
        if d==1:
            self.funds[8]+=np.rint((self.old@(BOM@LIST))*97).astype(int)
        consumed=np.einsum("ik,ikj->ij",sold,boms)
        self.locked+=consumed
        self.dispatch[d+1]+=consumed
        self.dispatch_fees[d+1]+=sold.sum(axis=1)*1600
        refunds=np.rint(sold*self.returns[d]).astype(int)
        self.refund_events[d+5]+=refunds
        self.return_stock[d+7]+=np.einsum("ik,ikj->ij",refunds,boms)
        self.dispatch_fees[d+5]+=refunds.sum(axis=1)*1600
        payout_day=d+(13 if self.extended_terms and d>=22 else 8)
        self.funds[payout_day]+=np.rint((sold*ticket).sum(axis=1)*97).astype(int)
        self.pending_refund_cash[d+5,payout_day]+=np.rint((refunds*ticket).sum(axis=1)*97).astype(int)
        self.cash-=np.rint(1500000*SHARE).astype(int)
        self.share_due[d+4]+=.18*np.minimum(2,(sold-refunds).sum(axis=1)/(170*SHARE))
        self.last=dict(day=d,orders=sold[0].tolist(), refund_orders=self.refund_events[d,0].tolist(),
                       entry_visits=entry_visits.tolist(), entry_orders=entry_orders.tolist(),
                       visits=visits, returning_estimate=returning, reservation_arrivals=min(self.notices.get(d,0),int(entry_visits[1])) if live else 0, paid_fen=int(np.rint(sold[0]@ticket[0]*100)),
                       dispatched=self.dispatch[d,0].tolist(),
                       live=bool(live), held=hold.tolist(), regular_confirmed=confirmed, rush_confirmed=rush.tolist())
        self.day+=1
        self.open_day()

    def finish(self):
        if self.day<43:
            raise RuntimeError("unfinished market")
        if self.finished is None:
            while self.day<60:
                self.day+=1
                self.open_day()
            net=int(self.cash[0]+self.stock[0]@COST*90//100-self.initial)
            self.finished=dict(operating_rounds=42,clearing_rounds=18,operating_gain_fen=net,
                               closing_cash_fen=int(self.cash[0]),closing_units=self.stock[0].tolist())
        return self.finished
