"""A footwear store sharing scarce sizing staff and style/size stock with a changing market."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_shoes_market as v1
from marketing_sim import sampling

VERSION = "2.0.0"
ROUNDS = OPERATING_DAYS = v1.ROUNDS
CLEARING_ROUNDS, LAST_SALE, N = v1.CLEARING_ROUNDS, v1.LAST_SALE, v1.N
GROUP, SHOES, SIZES, PRICE, COST = v1.GROUP, v1.SHOES, v1.SIZES, v1.PRICE, v1.COST
BASE, InvalidAction = v1.BASE, v1.InvalidAction
FEES = (*v1.FEES, "agency_fen")
SERVICE = ("permanent_slots", "temp_slots", "exchange_slots", "consult_slots", "checkout_slots", "unused_slots")
DUTY = {"exchange_reserve_pct":50, "agency_slots":0, "agency_bid_yuan":0}


def validated(action, *, open_terms=False):
    if type(action) is not dict:
        raise InvalidAction("expected an action object")
    base = v1.validated({k:v for k,v in action.items() if k not in DUTY}, open_terms=open_terms)
    extra = {k:action.get(k,v) for k,v in DUTY.items()}
    for key, maximum in (("exchange_reserve_pct",100),("agency_slots",80),("agency_bid_yuan",45)):
        if type(extra[key]) is not int or (extra[key] < 0 or (key == "exchange_reserve_pct" or not open_terms) and extra[key] > maximum):
            raise InvalidAction(f"{key} must be an integer from 0 to {maximum}")
    return {**base, **extra}


class Session(v1.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported market version")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes()+bytes.fromhex(self.definition_hash)).hexdigest()
        r = sampling.stream(seed, "footwear-city")
        # Six overlapping local demand waves. Store traffic is a subset of this shared category.
        cities = r.dirichlet([1.65, 1.65, 1.65])
        self.mix = []
        for _ in range(6):
            peak = r.choice(3,p=.46*cities+.54/3)
            shares = .34*cities + .66*np.eye(3)[peak]
            self.mix.append(.88*shares+.12/3)
        for w,p in enumerate(self.mix):
            ids = np.flatnonzero((self.arrived-1)//7 == w)
            self.group[ids] = r.choice(3,len(ids),p=p)
            self.group[ids+N] = r.choice(3,len(ids),p=.68*p+.32/3)
        self.wide = r.random(2*N) < self.width_rate[self.group]
        self.long_walk = r.random(2*N) < np.array([.62,.85,.21])[self.group]
        self.uncertain = r.random(2*N) < (.17+.49*self.wide+.16*self.long_walk)
        self.organic_entry = r.random(2*N) < .28
        self.source_draw = r.random(2*N)
        self.help_draw = r.random(2*N)
        self.base_staff = r.integers(23,64,71)
        self.agency = r.integers(22,83,71)
        self.floor = r.integers(10,24,71)
        self.rival_wage = int(r.integers(17,30))
        self.rival_labor_open = int(r.integers(2_100_000,4_600_000))
        self.rival_labor = self.rival_labor_open
        self.rival_paid = 0
        self.brand_temps, self.rival_temps = 0,0
        self.rival_recent_sales = 65
        self.rival_stock = np.outer([910,990],v1.SIZE_WEIGHT).astype(int)
        self.rival_received = self.rival_stock.copy()
        self.rival_sold = np.zeros_like(self.rival_stock)
        self.rival_regular = np.array([np.outer(r.integers(280,490,2),v1.SIZE_WEIGHT).astype(int) for _ in range(7)])
        self.allocation = {}
        self.book.update({k:0 for k in (*SERVICE,"agency_fen","lost_exchange_slots","assisted_checkout",
                                         "category_visitors","store_entries","rival_advice","agency_won","rival_agency_won")})

    def _next_shift(self, d):
        return dict(pool_slots=int(self.agency[d+1]), min_yuan_per_slot=int(self.floor[d+1]))

    def _enquiry_sample(self, day):
        ids = np.flatnonzero((self.arrived >= day - 2) & (self.arrived <= day))
        return sampling.stream(self.seed, "shoe-inquiry-sample", day).choice(ids, min(110, len(ids)), replace=False)

    def observe(self):
        view = super().observe()
        d = view["day"]
        sampled = self._enquiry_sample(d)
        counts = np.bincount(self.group[sampled],minlength=3)
        due = self.decisions.get(d,())
        view["channel"] = dict(inquiry_sample=len(sampled), enquiries=dict(zip(GROUP,counts.tolist())),
                               aftercare_due=len(due), permanent_slots=int(self.base_staff[d]),temp_slots=self.brand_temps,
                               tomorrow_agency=self._next_shift(d) if d<=ROUNDS else {})
        return view

    def _coupon_returns(self, coupon):
        return coupon == 60

    def _award(self, d, a):
        tomorrow = self._next_shift(d)
        floor,pool = tomorrow["min_yuan_per_slot"],tomorrow["pool_slots"]
        wage = min(45,int(self.rival_wage + min(13,self.rival_recent_sales//18)))
        opponent = min(pool, 9+self.rival_recent_sales//3, self.rival_labor//(100*wage)) if wage>=floor else 0
        bid = a.get("agency_bid_yuan",0)
        want = a.get("agency_slots",0) if bid>=floor else 0
        own = min(want, pool if bid>wage else pool-opponent)
        other = min(opponent,pool-own)
        self.book.update(agency_fen=own*bid*100,agency_won=own,rival_agency_won=other)
        self.rival_labor -= other*wage*100
        self.rival_paid += other*wage*100
        self.allocation = dict(turn=d, for_day=d+1, capacity=pool, requested=want, own=own, rival=other,
                               paid_fen=own*bid*100)
        return own,other

    def _aftercare(self, d, action):
        self.slots = int(self.base_staff[d])+self.brand_temps
        self.remaining_slots = self.slots
        self.book.update(permanent_slots=int(self.base_staff[d]),temp_slots=self.brand_temps)
        quota = self.slots*action.get("exchange_reserve_pct",50)//100
        reasons = v1.Counter()
        for order in self.decisions.pop(d, ()):
            h,j,size,price,reason,attempt = order
            if not reason:
                self._retained(d,order)
                continue
            reasons[reason] += 1
            self.book["reverse_fen"] += 1100
            good = self.draws[h,4 if attempt==0 else 8] > (.20 if reason=="use" else .09)
            self.inspect[d+2].append((j,size,good))
            new_size = int(self.foot[h])
            willing = (reason=="size" and attempt==0 and new_size!=size and self.stock[j,new_size]>0
                       and self.draws[h,5] < (.86 if action["service"]=="exchange" else .24))
            if willing and quota:
                self.stock[j,new_size] -= 1
                quota -= 1
                self.remaining_slots -= 1
                self.book.update(exchange_slots=1,exchanges=1,outbound_pairs=1,outbound_fen=850)
                still_wrong = "width" if self.wide[h] and j==0 and self.draws[h,8]<.52 else ""
                self.decisions[d+6].append((h,j,new_size,price,still_wrong,1))
            else:
                self.book.update(refunds=1,refund_fen=price,referred_refunds=int(h>=N),lost_exchange_slots=int(willing))
                self._review(d,h,2 if reason in ("width","use") else 3)
        return dict.fromkeys(("size","width","use","change"),0) | dict(reasons)

    def _sell(self, d, a):
        first = np.flatnonzero(self.ready==d)
        ids = np.concatenate((first,np.array(self.invites.pop(d,()),dtype=int)))
        r = sampling.stream(self.seed,"shoe-close",d)
        r.shuffle(ids)
        group,draws=self.group[ids],self.draws[ids]
        target,featured=GROUP.index(a["audience"]),SHOES.index(a["shoe"])
        # A fashion editorial, a measured-fit demonstration and a walk/shift test attract
        # different search occasions. A visitor can still shop organically or go elsewhere.
        evidence = {"fit":self.uncertain[ids], "test":self.long_walk[ids], "look":group==2}[a["page"]]
        referred = ids>=N
        landed = self.organic_entry[ids] | referred | ((group==target)&(self.source_draw[ids] < .47+.47*evidence))
        self.book.update(category_visitors=len(ids),store_entries=int(landed.sum()))
        fit=np.array([[.17,.93],[.93,.35],[.84,.29]])[group]
        wrong=self.wide[ids,None] & (np.arange(2)==0)
        quality=fit + self.pref[ids] - .70*wrong
        perceived=.24*quality
        if a["page"]=="fit":
            perceived += .85*quality + (.52*self.uncertain[ids]-.30)[:,None]
        elif a["page"]=="test":
            perceived += .78*fit + (.72*self.long_walk[ids]-.25)[:,None]
        else:
            perceived += (.28 + .72*(group==2))[:,None] * self.look_affinity*np.array([1.,.68])
        perceived[:,featured] += .40 + .73*(group==target)
        perceived += ((self._rating()-430)/100 + referred*.75 + self.sensitivity[group]*a["coupon_yuan"]/63)[:,None]
        # People whose fit is difficult cannot solve it with an automatic size chart alone.
        consult=np.zeros(len(ids),bool)
        if a["guide"]=="consult":
            cases=np.flatnonzero(landed & (group==target) & (self.uncertain[ids] | (draws[:,1]<.27)))
            consult[cases[:self.remaining_slots]]=True
            n=int(consult.sum())
            self.remaining_slots-=n
            self.book.update(consult_slots=n,consultations=n,consult_fen=700*n)
        chart=(draws[:,0] < np.where(self.uncertain[ids],.23,.78)) if a["guide"]=="chart" else False
        guided = landed & (chart|consult)
        perceived += consult[:,None]*(.60+.30*quality-.42*wrong)
        requested=np.where(guided & (draws[:,2]<np.where(consult,.96,.81)),self.foot[ids],self.estimate[ids])
        if a["page"]=="fit":
            requested=np.where(draws[:,1]<np.where(self.uncertain[ids],.16,.40),self.foot[ids],requested)
        # These independent enquiries require a real reply to enter the store checkout.
        needs_help=landed & ~consult & self.uncertain[ids] & (self.help_draw[ids]<.73)
        replied=np.flatnonzero(needs_help)[:self.remaining_slots]
        self.remaining_slots-=len(replied)
        self.book.update(checkout_slots=len(replied),assisted_checkout=len(replied))
        landed[needs_help]=False
        landed[replied]=True
        outside=np.full(len(ids),self.outside_strength)
        audience=np.flatnonzero(self.wide[ids]==bool(self.rival_focus))
        staffed=audience[:12+self.rival_temps]
        outside[staffed] += .84
        self.book["rival_advice"] += len(staffed)
        coupons=audience[:self.rival_budget//(self.rival_offer*100)] if self.rival_offer else []
        outside[coupons]+=self.rival_offer/58
        entitled=np.zeros(len(ids),bool)
        entitled[coupons]=True
        scores=np.column_stack((perceived,outside,np.full(len(ids),1.1)))+self.shocks[ids]
        scores[~landed,:2]=-np.inf
        priority=np.argsort(-scores,axis=1)
        for k,h in enumerate(ids):
            size=int(requested[k])
            for ch in priority[k]:
                if ch==3:
                    break
                if ch==2:
                    rival_style=int(self.wide[h])
                    if self.rival_stock[rival_style,size]==0:
                        continue
                    self.rival_stock[rival_style,size]-=1
                    self.rival_sold[rival_style,size]+=1
                    self.rival_takes[rival_style]+=1
                    self.book["rival_orders"]+=1
                    if entitled[k]:
                        self.rival_budget-=self.rival_offer*100
                    break
                if not landed[k] or self.stock[ch,size]==0:
                    continue
                self.stock[ch,size]-=1
                price=PRICE[ch]-a["coupon_yuan"]*100
                self.book.update(gross_orders=1,gross_fen=price,outbound_pairs=1,outbound_fen=850,
                                 referred_orders=int(h>=N))
                reason=""
                if size!=self.foot[h] and draws[k,3]<.82: reason="size"
                elif wrong[k,ch] and self.shape_gap[h]<.72: reason="width"
                elif self.long_walk[h] and fit[k,ch]<.50 and draws[k,3]<(.45 if a["page"]=="look" else .24): reason="use"
                elif draws[k,3]<.035+.045*self._coupon_returns(a["coupon_yuan"]): reason="change"
                self.decisions[d+6].append((int(h),int(ch),size,price,reason,0))
                break

    def _advance(self, d, a):
        before=self.book.copy()
        if d in (8,15,22,29,36):
            load=self.rival_regular[(d-1)//7]
            self.rival_stock+=load
            self.rival_received+=load
        if d<=ROUNDS:
            offer=self._offer(d)
            if "restock" in a:
                line=a["restock"]
                j,k=SHOES.index(line["shoe"]),line["size"]-36
                offer[j,k]-=min(line["pairs"],int(offer[j,k]))
            next_own,next_other=self._award(d,a)
        else:
            next_own=next_other=0
            self.allocation={}
        super()._advance(d,a)
        if d<=ROUNDS:
            acquired=offer-self.shelf
            self.rival_stock+=acquired
            self.rival_received+=acquired
            self.rival_recent_sales=self.book["rival_orders"]-before["rival_orders"]
            self.recent["agency_award"]=dict(self.allocation)
        self.book["unused_slots"]+=self.remaining_slots
        self.recent["service_slots"]={k:self.book[k]-before[k] for k in SERVICE}
        self.recent["finance_fen"]["agency_fen"]=self.book["agency_fen"]-before["agency_fen"]
        self.recent["store_entries"]=self.book["store_entries"]-before["store_entries"]
        self.brand_temps,self.rival_temps=next_own,next_other

    def step(self, action):
        if self.day>=ROUNDS: raise RuntimeError("operating rounds completed")
        self._advance(self.day+1,validated(action))
        return deepcopy(self.recent)

    def finish(self):
        if self.closed is not None:
            return deepcopy(self.closed)
        result=super().finish()
        b=result["ledger"]
        if (b["permanent_slots"]+b["temp_slots"] != sum(b[k] for k in SERVICE[2:])
                or b["exchange_slots"]!=b["exchanges"] or b["temp_slots"]!=b["agency_won"]
                or self.rival_labor<0 or self.rival_labor+self.rival_paid!=self.rival_labor_open
                or not np.array_equal(self.rival_stock+self.rival_sold,self.rival_received)
                or self.rival_sold.sum()!=b["rival_orders"]):
            raise RuntimeError("shoe service or competitor stock ledger does not reconcile")
        b.update(rival_labor_fen=self.rival_paid,rival_closing_stock=v1.grid(self.rival_stock))
        b["net_fen"]-=b["agency_fen"]
        result["operating_gain_fen"]=b["net_fen"]
        self.closed=result
        return deepcopy(result)
