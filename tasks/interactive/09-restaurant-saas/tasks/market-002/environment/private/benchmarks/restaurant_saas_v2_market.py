"""09 V2: internal evidence sharing, committee vetoes, and constrained onboarding."""
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import restaurant_saas_market as base
from marketing_sim.sampling import stream


VERSION = "2.0.0"
ROUNDS = base.ROUNDS
OPERATING_DAYS = base.OPERATING_DAYS
CLEARING_ROUNDS = base.CLEARING_ROUNDS
LAST_WEEK = base.LAST_WEEK
SEGMENTS, ROLES, EVIDENCE, CHANNELS = base.SEGMENTS, base.ROLES, base.EVIDENCE, base.CHANNELS
WORK = {**base.WORK, "brief": (2800, 1), "reserve": (3800, 1)}
InvalidAction = base.InvalidAction


@dataclass
class PathState(base.PathState):
    forwarding: dict = field(default_factory=dict)
    forwarded: set = field(default_factory=set)
    holds: dict = field(default_factory=dict)
    adjudication: list = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)

    def account(self, i):
        account = super().account(i)
        if "reported_roles" not in account:
            account.update(reported_roles=set(), handoffs=[], trial_result=None, replied_quote=False)
        return account


class Session(base.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported committee market")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
        self.actual, self.organic = PathState(), PathState()
        rnd = stream(seed, "restaurant-saas", "committee")
        n = base.N_ACCOUNTS
        self.links = rnd.uniform(.22, 1., (n, 3, 3))
        self.link_lag = rnd.integers(1, 3, (n, 3, 3))
        self.sensitivity = rnd.random((n, 3))
        self.roles_required = self.sensitivity < np.array([.24, .23, .26])
        self.roles_required[:, 2] |= (self.integration > .66) & (self.segments>0)
        self.migration_test = (self.integration>.68) & (self.segments>0) & (self.sensitivity[:,2]<.68)
        self.requirement = rnd.uniform((.13,.16,.25), (.31,.33,.53), (n,3))
        self.cannot_wait = rnd.random(n) < (.31 + .16*(self.segments==2))
        self.pilot_floor = rnd.uniform(.17, .66, n)
        self.launch_capacity = rnd.integers(1, 6, LAST_WEEK+1)
        self.launch_capacity[10:14] = np.maximum(1,self.launch_capacity[10:14]-1)
        self.launch_capacity[19:24] = np.maximum(1,self.launch_capacity[19:24]-1)
        self.existing_buyers = self.compatibility>.91

    def observe(self):
        view = super().observe()
        w, p = self.week, self.actual
        view["implementation_open"] = {str(date): self._free(p,date)
                                       for date in range(w+1,min(w+5,LAST_WEEK-1))}
        for name, card in view["leads"].items():
            i = int(name[1:])
            a = p.account(i)
            card["committee"] = {ROLES[r]: self._signal(i,a,r) for r in sorted(a["reported_roles"])}
            card["internal_handoffs"] = a["handoffs"][-3:]
            card["pilot_result"] = a["trial_result"]
            card["renewal_signal"] = "reported_offer" if a["replied_quote"] else "unconfirmed"
            card["reserved_start_week"] = p.holds.get(i, (None,0))[0]
            card["implementation_units"] = self._units(i) if a["verified"] else None
            card["launch_preference"] = ("tight" if self.cannot_wait[i] else "flexible") if a["verified"] else None
        return view

    def _veto(self, i, a, role):
        if not self.roles_required[i,role] or self.existing_buyers[i]:
            return False
        support = a["technical"]
        role_evidence = a["interest"][role]
        if role==1:
            role_evidence += .22*support
        if role==2:
            if self.migration_test[i] and a["trial_result"]!="passed":
                return True
            role_evidence += .16*support + .42*(a["trial_result"]=="passed")
        return bool(role_evidence < self.requirement[i,role])

    def offer(self, i, interests, support):
        # A champion can get a hearing, but an uncorroborated pitch carries less
        # weight in the final committee even where no role has a formal veto.
        evidence = interests.copy()
        runner_up, lead = np.argsort(evidence)[-2:]
        corroboration = min(1., evidence[runner_up]/.36)
        evidence[lead] *= .57+.43*corroboration
        return super().offer(i,evidence,support)

    def _signal(self,i,a,r):
        if self._veto(i,a,r):
            return "concern"
        return "support" if a["interest"][r]>.18 or a["trial_result"]=="passed" and r==2 else "unconfirmed"

    def _validate(self, action):
        if self.week>ROUNDS or type(action) is not dict or action.keys()-{"campaign","nurture"}:
            raise InvalidAction("allowed fields during operating weeks: campaign, nurture")
        campaign, _ = super()._validate({k:v for k,v in action.items() if k=="campaign"})
        follows = action.get("nurture", [])
        if type(follows) is not list or (not self.open_terms and len(follows)>3):
            raise InvalidAction("nurture must be a list of up to three distinct accounts")
        view, p, w = self.observe(), self.actual, self.week
        cost = (base.FEES[CHANNELS.index(campaign["channel"])]+campaign["bid_yuan"]) if campaign else 0
        now, later = p.reservations.get(w,0), p.reservations.get(w+1,0)
        selected, reserved = set(), Counter()
        for f in follows:
            if type(f) is not dict or type(f.get("id")) is not str or type(f.get("action")) is not str:
                raise InvalidAction("nurture requires a visible account and a valid action")
            kind, name = f["action"], f["id"]
            if name not in view["leads"] or name in selected or kind not in WORK:
                raise InvalidAction("invalid or duplicate visible account")
            keys = {"id","action"} | {"role","evidence"} if kind=="brief" else (
                {"id","action","start_week"} if kind=="reserve" else {"id","action"})
            if f.keys()!=keys:
                raise InvalidAction("unexpected nurture fields")
            card = view["leads"][name]
            key = f"brief_{f['role']}" if kind=="brief" else kind
            if key in card["touches"] or (card["pilot_pending_until"]>=w and kind!="reserve"):
                raise InvalidAction("touch already used or pilot still pending")
            if kind=="brief" and (f["role"] not in ROLES or f["evidence"] not in EVIDENCE):
                raise InvalidAction("invalid brief role or evidence")
            if kind in ("reserve","pilot") and not card["workshop_verified"]:
                raise InvalidAction("pilot and reservation require a completed workshop")
            if kind=="reserve":
                date, units = f["start_week"], card["implementation_units"]
                if type(date) is not int or not w+1<=date<=min(w+4,LAST_WEEK-2):
                    raise InvalidAction("invalid implementation start week")
                if reserved[date]+units>self._free(p,date):
                    raise InvalidAction(f"nurture 中 {name} 预留的 start_week={date} 实施容量不足，"
                                        f"需要 {units}，本轮前序预留后剩余 {self._free(p,date)-reserved[date]}")
                reserved[date] += units
            fee, slots = WORK[kind]
            cost += fee
            now += slots
            later += 2*(kind=="pilot")
            selected.add(name)
        if now>base.TECH_HOURS or later>base.TECH_HOURS or cost>p.funds:
            raise InvalidAction("sales capacity or maximum payment exceeded")
        return campaign,follows

    def step(self, action):
        campaign, follows = self._validate(action)
        receipts = dict(week=self.week,campaign_paid_yuan=self._campaign(campaign) if campaign else 0,
                        nurture_paid_yuan=sum(WORK[f["action"]][0] for f in follows))
        for follow in follows:
            self._followup(follow)
        self._advance()
        return receipts

    def _share(self, p, i, source, quality, token, seen):
        if not self.project[i] or not self.entry[i]-1<=self.week<self.deadline[i] or quality<.22:
            return
        receivers = (0,2) if source==1 else (1,)
        for r in receivers:
            if r in seen or (i,token,r) in p.forwarded:
                continue
            strength = self.links[i,source,r]*(.34+.78*self.sponsor[i])
            date = self.week+int(self.link_lag[i,source,r])
            if strength<.39 or date>self.deadline[i]:
                continue
            p.forwarded.add((i,token,r))
            p.forwarding.setdefault(date,[]).append((i,source,r,float(quality*strength*.66),token,seen|{r}))

    def _campaign(self, request):
        p, r = self.actual, ROLES.index(request["role"])
        old = {i:a["interest"][r] for i,a in p.pipeline.items()}
        cost = super()._campaign(request)
        for i,a in p.pipeline.items():
            signal = a["interest"][r]-old.get(i,0.)
            if signal<=0:
                continue
            a["reported_roles"].add(r)
            self._share(p,i,r,signal,("campaign",self.week),{r})
        return cost

    def _followup(self, f):
        w, p, kind = self.week, self.actual, f["action"]
        i = int(f["id"][1:])
        a = p.account(i)
        if kind not in ("brief","reserve"):
            super()._followup(f)
            return
        p.nurture += WORK[kind][0]
        if kind=="reserve":
            a["touch"][kind] = w
            p.holds[i] = (f["start_week"],self._units(i))
            p.counts["reservations"] += 1
        else:
            r = ROLES.index(f["role"])
            a["touch"][f"brief_{f['role']}"] = w
            p.callbacks.setdefault(w+1,[]).append((i,(r,EVIDENCE.index(f["evidence"]))))

    def _open(self, p):
        w = self.week
        for i,source,r,value,token,seen in p.forwarding.pop(w,[]):
            if i in p.closed:
                continue
            a = p.account(i)
            a["interest"][r] += value
            p.counts["forwards"] += 1
            if self.sponsor[i]>.43:
                a["reported_roles"].add(r)
                a["handoffs"].append(dict(week=w, sender=ROLES[source], receiver=ROLES[r]))
            self._share(p,i,r,value,token,seen)
        callbacks = p.callbacks.pop(w,[])
        for i,kind in callbacks:
            if i in p.closed:
                continue
            a = p.account(i)
            active = self.project[i] and w>=self.entry[i]-1
            if isinstance(kind,tuple):
                r,e = kind
                score = base.MATCH[r,e]*(.57 if active else .25)
                a["interest"][r] += score
                a["reported_roles"].add(r)
                self._share(p,i,r,score,("brief",w,r),{r})
                continue
            if kind=="pilot":
                a["waiting"] = 0
                fit = self.sponsor[i]*.34 + a["technical"]*.43 + .31*a["interest"][0]+.25*a["interest"][2]
                passed = bool(active and fit+.10*(self.draws[w,i,2]-.5)>=self.pilot_floor[i])
                a["trial_result"] = "passed" if passed else "blocked"
                a["reported_roles"].update((0,2))
                p.counts[a["trial_result"]+"_pilots"] += 1
                if passed:
                    a["technical"] += .21+.76*self.integration[i]
                    a["interest"][0] += .36
                    a["interest"][2] += .45
                else:
                    a["interest"][2] *= .71
                continue
            # Reuse the first release's callback timing, diagnosis and workshop notes.
            p.callbacks[w] = [(i,kind)]
            super()._open(p)
            if kind=="workshop":
                a["reported_roles"].update((0,1,2) if self.sponsor[i]>.42 else (0,1))
                self._share(p,i,1,.30,("workshop",w),{1})
            else:
                a["reported_roles"].add(int(self.role[i]))
            if i in p.concessions:
                a["replied_quote"] = True

    def _trade(self,p):
        w = self.week
        if w>LAST_WEEK:
            return
        p.repeat *= .66
        p.competition *= .74
        p.media_pressure *= .72
        for s,r,c,v in sorted(p.copies.pop(w,[]),key=lambda item:-item[-1]):
            fee = round(4200+3900*v)
            if p.competitor_spend+fee<=self.rival_cash:
                p.competitor_spend += fee
                p.competition[s,r] += min(1.35,.53*v)
                p.media_pressure[c] += min(.95,.44*v)
        # Renewal offers are account-specific, capacity-limited, and may be disclosed late.
        for i in sorted(p.quote_due.pop(w,[]),key=lambda i:-self.shops[i])[:2]:
            if i not in p.closed and p.rival_concessions+self.rebid_cost[i]<=self.rival_sales_cash:
                p.rival_concessions += int(self.rebid_cost[i])
                p.concessions[i] = .62+.46*self.incumbent[i]
                p.counts["retention_quotes"] += 1
                if self.sponsor[i]>.56:
                    p.account(i)["replied_quote"] = True
        for i in range(base.N_ACCOUNTS):
            if i in p.closed:
                continue
            a = p.pipeline.get(i)
            if a is not None:
                a["interest"] *= .91
                a["technical"] *= .97
            if self.project[i] and w==self.entry[i]+self.arrival[i] and self.draws[w,i,1]<.34:
                self._see(p,i,"inbound",55+40*self.sponsor[i])
                a = p.account(i)
                a["interest"][self.role[i]] += .23
                a["reported_roles"].add(int(self.role[i]))
            if w<self.deadline[i]:
                continue
            p.closed.add(i)
            if not self.project[i]:
                continue
            a = p.account(i)
            score = self.offer(i,a["interest"],a["technical"])
            draw = self.draws[w,i,3]
            rival = self.rival_strength(p,i,w)
            actual_bar = self.barrier(i,rival,w)+.15*(draw-.5)
            no_retention = actual_bar - .14*p.concessions.get(i,0.)
            vetoes = [ROLES[r] for r in range(3) if self._veto(i,a,r)]
            if score>=actual_bar and not vetoes:
                won = self._onboard(p,i,w)
                reason = "won" if won else "capacity"
            elif score>=actual_bar:
                reason = "veto"
            elif not vetoes and score>=no_retention and i in p.concessions:
                reason = "retention"
            else:
                reason = "value"
            if reason!="won" and draw<min(.94,rival):
                p.competitor_wins += 1
            p.counts[reason] += 1
            if a["seen"] is not None:
                p.adjudication.append(dict(id=f"r{i:02}",week=w,outcome=reason,vetoes=vetoes,
                                           pilot=a["trial_result"],retention=bool(i in p.concessions)))
                if p is self.actual and reason!="won" and a["touch"]:
                    # Share a coarse debrief, with only one concern volunteered by the account.
                    self.delivery_events.append(dict(id=f"r{i:02}",week=w,status="lost",
                        reported_reason=(vetoes[0]+"_concern" if reason=="veto" else
                                         {"capacity":"start_date","retention":"renewal","value":"unconfirmed"}[reason])))

    def _units(self,i):
        return 1+int(self.segments[i]==2)+int(self.integration[i]>.68)

    def _free(self,p,date,except_id=None):
        held = sum(units for i,(hold,units) in p.holds.items() if hold==date and i!=except_id)
        return max(0,int(self.launch_capacity[date])-p.commitments.get(date,0)-held)

    def _onboard(self,p,i,w):
        units = self._units(i)
        latest = w+(0 if self.cannot_wait[i] else 2)
        hold = p.holds.pop(i,None)
        if hold and w<=hold[0]<=w+2:
            begin = hold[0]
            p.counts["reserved_wins"] += 1
        else:
            begin = next((date for date in range(w,latest+1) if self._free(p,date)>=units),None)
        if begin is None:
            return False
        p.commitments[begin] = p.commitments.get(begin,0)+units
        s = int(self.segments[i])
        booked = (22000,34000,48500)[s]+int(self.shops[i])*900
        delivery = (8500,12800,17300)[s]+int(5300*self.integration[i])+(begin-w)*2700
        a = p.account(i)
        risk = .14+.20*self.integration[i]-.053*a["technical"]-.09*(a["trial_result"]=="passed")
        accepted = bool(self.draws[w,i,4]>=risk)
        p.won.append(dict(id=f"r{i:02}",segment=SEGMENTS[s],committee_week=w,onboard_week=begin,
                          acceptance_week=begin+2,accepted=accepted,contract_yuan=booked,
                          collected_yuan=booked if accepted else 0,
                          delivery_yuan=delivery if accepted else round(.57*delivery)))
        if p is self.actual:
            self.delivery_events.append(dict(id=f"r{i:02}",week=w,status="signed"))
        return True

    def _ledger(self,p):
        return {**super()._ledger(p),"committee_events":p.adjudication,"mechanisms":dict(p.counts)}
