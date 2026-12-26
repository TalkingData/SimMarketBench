"""Shared discovery visits and the cash value of a seasonal footwear assortment."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_shoes_v2_market as previous
from marketing_sim import sampling

VERSION = "3.0.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = previous.ROUNDS, previous.OPERATING_DAYS, previous.CLEARING_ROUNDS
GROUP, SHOES, N = previous.GROUP, previous.SHOES, previous.N
InvalidAction = previous.InvalidAction
MEDIA_WALLET_FEN = 28_000_000


def validated(action, *, open_terms=False):
    if type(action) is not dict:
        raise InvalidAction("expected an action object")
    base = previous.validated({k: v for k, v in action.items() if k not in ("visit_bid_yuan", "visit_cap_yuan")}, open_terms=open_terms)
    for key, limit in (("visit_bid_yuan", 65), ("visit_cap_yuan", 10000)):
        value = action.get(key, 0)
        if type(value) is not int or (value < 0 or not open_terms and value > limit):
            raise InvalidAction(f"{key} must be an integer from 0 to {limit}")
        base[key] = value
    return base


def segments(values):
    return {group: int(v) for group, v in zip(GROUP, values)}


class Session(previous.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported footwear market version")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
        r = sampling.stream(seed, "footwear-discovery-v3")
        self.direct = r.random(N) < r.uniform(.07, .23)
        self.organic_entry[:N] = self.direct
        # The legacy shelf still handles on-site purchase and fit. Only people admitted
        # here (or referred by a retained buyer) may use its brand checkout options.
        self.source_draw.fill(1.)
        self.quality_draw = r.uniform(.63, 1.29, N)
        self.pool_draw = r.random(N)
        self.pool_share = r.uniform(.43, .83, (7,3))
        self.reserve_price = r.integers(6, 20, (7,3))
        self.competitor_rate = r.uniform(14, 32, (7,3))
        self.competitor_focus = int(r.integers(3))
        self.rival_media_open = int(r.integers(15_000_000, 32_000_001))
        self.rival_media = self.rival_media_open
        self.rival_daily_cap = int(r.integers(4100, 7201))*100
        self.rival_switch_day = 0
        self.media_cash = MEDIA_WALLET_FEN
        self.recent_demand = []
        self.placement = {}
        # A supplier buys back saleable pairs after all returns, at contract rates
        # disclosed on day one. Size-specific rates are net of reverse freight.
        center = r.uniform(.45, .80, (2,1))
        self.return_rate = np.rint(100*np.clip(center*r.uniform(.79,1.10,(2,8)), .30,.90)).astype(int)
        self.tradein = np.array(previous.COST)[:,None]*self.return_rate//100
        self.book.update({k: 0 for k in ("visit_fen", "rival_visit_fen", "search_pool", "paid_first",
                                           "rival_first", "unfilled_first","direct_entries","referral_entries")})

    def observe(self):
        view = super().observe()
        week = self.day//7
        view["discovery"] = dict(floor_yuan=segments(self.reserve_price[week]), wallet_fen=self.media_cash,
                                 last_market=deepcopy(self.placement))
        view["season"] = dict(tradein_fen=previous.v1.grid(self.tradein),
                              committed_regular=previous.v1.grid(self.scheduled[1:6].sum(axis=0)),
                              standard_cost_fen=dict(zip(SHOES,previous.COST)))
        return view

    def _first_visits(self, d, a, ids):
        week = (d-1)//7
        target = GROUP.index(a["audience"])
        if d <= ROUNDS and d>1 and (d-1)%3==0:
            enquiries, orders = np.sum(self.recent_demand[-3:], axis=0)
            # Only category enquiry volumes and our publicly visible sales sample
            # have arrived. Rebuilding the rival campaign halves today's media cap.
            new_focus = int(np.argmax(enquiries + 4*orders))
            if new_focus != self.competitor_focus:
                self.rival_switch_day = d
                self.competitor_focus = new_focus
        eligible = ids[(~self.direct[ids]) & (self.pool_draw[ids] < self.pool_share[week,self.group[ids]])]
        # Stable independent arrival order for both sides, unaffected by the winning bid.
        r = sampling.stream(self.seed, "footwear-first-visits",d)
        r.shuffle(eligible)
        own_bid = a.get("visit_bid_yuan",0) if d<=ROUNDS else 0
        own_limit = min(self.media_cash, 100*a.get("visit_cap_yuan",0))
        rival_limit = min(self.rival_media, self.rival_daily_cap//(2 if d==self.rival_switch_day else 1))
        if d>ROUNDS:
            rival_limit=0
        own_count=np.zeros(3,dtype=int)
        other_count=np.zeros(3,dtype=int)
        pool=np.bincount(self.group[eligible],minlength=3)
        own_spend=other_spend=0
        for h in eligible:
            g=int(self.group[h])
            floor = self.reserve_price[week,g]
            relevant = {"look": g==2, "fit": self.uncertain[h], "test": self.long_walk[h]}[a["page"]]
            own_score = 0.
            if g==target and own_bid>=floor and own_spend+100*own_bid<=own_limit:
                own_score=own_bid*(.84+.36*relevant)*self.quality_draw[h]
            rival_bid = round(self.competitor_rate[week,g]*(1.42 if g==self.competitor_focus else .62))
            other_score = 0.
            if rival_bid>=floor and other_spend+100*rival_bid<=rival_limit:
                other_score=rival_bid*(2-self.quality_draw[h])
            if own_score>0 and own_score>other_score:
                own_count[g]+=1
                own_spend+=own_bid*100
                self.organic_entry[h]=True
            elif other_score>0:
                other_count[g]+=1
                other_spend+=rival_bid*100
                self.shocks[h,2]+=.8
        self.media_cash-=own_spend
        self.rival_media-=other_spend
        self.book.update(visit_fen=own_spend,rival_visit_fen=other_spend,search_pool=int(pool.sum()),
                         paid_first=int(own_count.sum()),rival_first=int(other_count.sum()),
                         unfilled_first=int(pool.sum()-own_count.sum()-other_count.sum()),
                         direct_entries=int(self.direct[ids].sum()))
        self.placement=dict(day=d,pool=segments(pool),brand=segments(own_count),other=segments(other_count),
                            paid_fen=own_spend)
        return pool

    def _sell(self, d, a):
        ids=np.flatnonzero(self.ready==d)
        paid_pool=self._first_visits(d,a,ids)
        self.book["referral_entries"]+=len(self.invites.get(d,()))
        super()._sell(d,a)
        ordered=[row[0] for row in self.decisions.get(d+6,()) if row[-1]==0]
        groups=self.group[np.array(ordered,dtype=int)]
        current=np.bincount(groups,minlength=3)
        self.placement["store_orders"]=segments(current)
        self.recent_demand.append((paid_pool,current))

    def _advance(self,d,a):
        before=self.book["visit_fen"]
        super()._advance(d,a)
        self.recent["finance_fen"]["visit_fen"]=self.book["visit_fen"]-before

    open_terms = False

    def step(self, action):
        if self.day>=ROUNDS:
            raise RuntimeError("operating rounds completed")
        self._advance(self.day+1,validated(action, open_terms=self.open_terms))
        return deepcopy(self.recent)

    def finish(self):
        if self.closed is not None:
            return deepcopy(self.closed)
        result=super().finish()
        b=result["ledger"]
        if (b["paid_first"]+b["rival_first"]+b["unfilled_first"]!=b["search_pool"]
                or b["store_entries"]!=b["direct_entries"]+b["referral_entries"]+b["paid_first"]
                or self.media_cash+b["visit_fen"]!=MEDIA_WALLET_FEN
                or self.rival_media+b["rival_visit_fen"]!=self.rival_media_open):
            raise RuntimeError("first visits or campaign spending do not reconcile")
        costs=np.array(previous.COST)[:,None]
        purchased=int((self.received*costs).sum())
        closing_cost=int((self.stock*costs).sum())
        recovery=int((self.stock*self.tradein).sum())
        if b["goods_fen"]+closing_cost!=purchased:
            raise RuntimeError("season inventory cost does not reconcile")
        b.update(season_purchased_fen=purchased, clearance_stock_cost_fen=closing_cost,
                 clearance_receipt_fen=recovery, clearance_loss_fen=closing_cost-recovery)
        b["net_fen"]-=b["visit_fen"]+b["clearance_loss_fen"]
        result["operating_gain_fen"]=b["net_fen"]
        self.closed=result
        return deepcopy(result)
