"""09: account-based content marketing for restaurant operations software."""
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

import numpy as np

from marketing_sim.sampling import stream


VERSION = "1.0.0"
ROUNDS = 18
OPERATING_DAYS = 126
CLEARING_ROUNDS = 84
LAST_WEEK = 30
SEGMENTS = ("fast", "dining", "franchise")
ROLES = ("store", "hq", "finance")
EVIDENCE = ("case", "demo", "worksheet")
CHANNELS = ("trade", "clinic", "partner")
MATCH = np.array([[.83, 1.51, .47], [1.46, .72, .84], [.66, .61, 1.65]])
FEES = (7800, 11500, 9800)
ENGAGEMENT = (0, 3500, 7500)
WORK = {"triage": (1100, 1), "workshop": (5200, 2), "pilot": (13500, 3)}
BUDGET = 260000
TECH_HOURS = 5
ONBOARDING = 5
N_ACCOUNTS = 81


class InvalidAction(ValueError):
    pass


@dataclass
class PathState:
    content: int = 0
    nurture: int = 0
    competitor_spend: int = 0
    rival_concessions: int = 0
    competitor_wins: int = 0
    won: list = field(default_factory=list)
    closed: set = field(default_factory=set)
    pipeline: dict = field(default_factory=dict)
    reservations: dict = field(default_factory=dict)
    commitments: dict = field(default_factory=dict)
    callbacks: dict = field(default_factory=dict)
    copies: dict = field(default_factory=dict)
    quote_due: dict = field(default_factory=dict)
    concessions: dict = field(default_factory=dict)
    repeat: np.ndarray = field(default_factory=lambda: np.zeros((3, 3)))
    competition: np.ndarray = field(default_factory=lambda: np.zeros((3, 3)))
    media_pressure: np.ndarray = field(default_factory=lambda: np.zeros(3))

    def account(self, i):
        return self.pipeline.setdefault(i, dict(interest=np.zeros(3), touch={}, diagnostic=None,
                                                waiting=0, technical=0., seen=None, source=None,
                                                first_week=None, verified=False))

    @property
    def funds(self):
        return BUDGET - self.content - self.nurture


class Session:
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported restaurant software market")
        self.seed = seed
        self.definition_hash = sha256(Path(__file__).read_bytes() + str(seed).encode()).hexdigest()
        self.week = 1
        self.actual, self.organic = PathState(), PathState()
        rnd = stream(seed, "restaurant-saas", "market")
        self.segments = np.repeat(np.arange(3), N_ACCOUNTS//3)
        self.shops = rnd.integers(8, 23, N_ACCOUNTS) + self.segments*8
        self.project = rnd.random(N_ACCOUNTS) < rnd.uniform(.32, .70, (3,))[self.segments]
        self.entry = rnd.integers(1, 17, N_ACCOUNTS)
        self.deadline = self.entry + rnd.integers(5, 11, N_ACCOUNTS)
        self.integration = rnd.uniform(.05, .93, N_ACCOUNTS)
        self.sponsor = rnd.uniform(.08, .93, N_ACCOUNTS)
        self.incumbent = rnd.uniform(.15, .95, N_ACCOUNTS)
        self.compatibility = rnd.uniform(0, 1, N_ACCOUNTS)
        self.arrival = rnd.integers(0, 5, N_ACCOUNTS)
        self.role = rnd.integers(0, 3, N_ACCOUNTS)
        self.base_fit = rnd.uniform(.72, 1.30, N_ACCOUNTS)
        phases = (np.arange(LAST_WEEK+1).clip(1)-1)//4
        self.interest = (rnd.uniform(.58, 1.58, (8, 3, 3))[phases]
                         * rnd.uniform(.69, 1.31, (1, 3, 3)))
        self.reach = rnd.uniform(.64, 1.40, (8, 3))[phases]
        self.reserve = rnd.integers(1300, 6900, (8, 3))[phases] + rnd.integers(-680, 1100, (LAST_WEEK+1, 3))
        self.noise = rnd.normal(0, 1, (LAST_WEEK+1, 3, 3))
        self.rival_offer = rnd.uniform(.69, 1.39, (8, 3))[phases]
        self.rival_cash = int(rnd.integers(55000, 110001))
        self.rival_sales_cash = int(rnd.integers(24000, 60001))
        self.rebid_cost = rnd.integers(4500, 12001, N_ACCOUNTS)
        self.procurement_pressure = rnd.uniform(-.075, .115, (8,3))[phases]
        self.partner_fit = rnd.uniform(.38, 1.38, (8,3))[phases]
        self.pipeline_pulse = np.array([[np.count_nonzero((self.segments==s) & self.project
                                  & (self.entry<=w) & (self.deadline>=w)) for s in range(3)]
                                        for w in range(LAST_WEEK+1)])
        self.draws = stream(seed, "restaurant-saas", "buyer").random((LAST_WEEK+1, N_ACCOUNTS, 5))
        self.report_queue = {}
        self.report = []
        self.delivery_events = []
        self.finished = None

    def _reserve(self):
        return self.reserve[self.week] + np.rint(2050*self.actual.media_pressure).astype(int)

    def observe(self):
        w = self.week
        p = self.actual
        hint = self._reserve()
        leads = {}
        for i, a in p.pipeline.items():
            if a["seen"] is None or i in p.closed:
                continue
            leads[f"r{i:02}"] = dict(segment=SEGMENTS[self.segments[i]], stores=int(self.shops[i]),
                source=a["source"], first_week=a["first_week"], declared_role=ROLES[self.role[i]],
                engagement=a["seen"], diagnostic=a["diagnostic"], workshop_verified=a["verified"],
                pilot_pending_until=a["waiting"], touches=dict(a["touch"]))
        return dict(round=w, rounds=ROUNDS, week=w, remaining_yuan=p.funds,
                    available_sales_hours=TECH_HOURS-p.reservations.get(w, 0),
                    next_week_sales_hours=TECH_HOURS-p.reservations.get(w+1, 0),
                    market={seg: {role: round(max(5, 64*self.interest[w, s, r]+20*self.noise[w, s, r]
                                                  +17*p.competition[s, r]))
                                  for r, role in enumerate(ROLES)} for s, seg in enumerate(SEGMENTS)},
                    media={c: dict(reference_yuan=round(max(300, hint[i]+540*self.noise[w, i, 0])),
                                   attention_index=round(100*self.reach[w, i]))
                           for i, c in enumerate(CHANNELS)},
                    pipeline_pulse={seg: round(max(0, 9*self.pipeline_pulse[w,s]
                                                   -240*self.procurement_pressure[w,s]+17*self.noise[w,s,2]))
                                    for s,seg in enumerate(SEGMENTS)},
                    partner_coverage={seg: round(max(0, 100*self.partner_fit[w,s]+24*self.noise[w,s,1]))
                                      for s,seg in enumerate(SEGMENTS)},
                    competitor={seg: dict(bundle_index=round(100*self.rival_offer[w, s]),
                                            copy_index=round(100*p.competition[s].max()))
                                for s, seg in enumerate(SEGMENTS)},
                    leads=leads, reports=self.report, deliveries=self.delivery_events[-6:])

    open_terms = False

    def _validate(self, action):
        if self.week > ROUNDS or type(action) is not dict or action.keys()-{"campaign", "nurture"}:
            raise InvalidAction("allowed fields during operating weeks: campaign, nurture")
        campaign = action.get("campaign")
        if "campaign" in action:
            if (type(campaign) is not dict or campaign.keys() != {"segment","role","evidence","channel","bid_yuan"}
                    or campaign["segment"] not in SEGMENTS or campaign["role"] not in ROLES
                    or campaign["evidence"] not in EVIDENCE or campaign["channel"] not in CHANNELS
                    or type(campaign["bid_yuan"]) is not int or campaign["bid_yuan"] < 0
                    or (not self.open_terms and campaign["bid_yuan"] not in ENGAGEMENT)):
                raise InvalidAction("invalid campaign")
        followups = action.get("nurture", [])
        if type(followups) is not list or len(followups)>3:
            raise InvalidAction("nurture must be a list of up to three actions")
        p, w = self.actual, self.week
        leads = self.observe()["leads"]
        used = set()
        cost = FEES[CHANNELS.index(campaign["channel"])]+campaign["bid_yuan"] if campaign else 0
        this_week = p.reservations.get(w, 0)
        next_week = p.reservations.get(w+1, 0)
        for follow in followups:
            if (type(follow) is not dict or follow.keys() != {"id", "action"}
                    or type(follow["id"]) is not str or type(follow["action"]) is not str
                    or follow["action"] not in WORK or follow["id"] not in leads or follow["id"] in used):
                raise InvalidAction("nurture requires a unique visible account and a valid action")
            name, kind = follow["id"], follow["action"]
            lead = leads[name]
            if kind in lead["touches"] or lead["pilot_pending_until"] >= w:
                raise InvalidAction("action already used or pilot still running")
            if kind=="pilot" and not lead["workshop_verified"]:
                raise InvalidAction("pilot requires a completed workshop")
            fee, slots = WORK[kind]
            used.add(name)
            cost += fee
            this_week += slots
            next_week += 2*(kind=="pilot")
        if this_week>TECH_HOURS or next_week>TECH_HOURS or cost>p.funds:
            raise InvalidAction("sales capacity or maximum payment exceeded")
        return campaign, followups

    def _see(self, p, i, source, value):
        a = p.account(i)
        if a["seen"] is None:
            a["first_week"], a["source"] = self.week, source
        a["seen"] = max(a["seen"] or 0, int(value))

    def _campaign(self, request):
        w, p = self.week, self.actual
        s, r, c, e = (arr.index(request[key]) for arr, key in (
            (SEGMENTS,"segment"), (ROLES,"role"), (CHANNELS,"channel"), (EVIDENCE,"evidence")))
        bid = request["bid_yuan"]
        price = int(self._reserve()[c])
        won = bid >= price
        cost = FEES[c]+price*won
        p.content += cost
        freshness = 1/(1+.83*p.repeat[s,r]+.07*p.repeat[s].sum()+.65*p.competition[s,r]+.19*p.media_pressure[c])
        prestige = self.reach[w,c]*(1+.60*won)*freshness
        depth = (1., 1.58 if e!=0 else 1.18, 1.16 if r==2 else 1.)[c]
        strength = prestige*MATCH[r,e]*self.interest[w,s,r]*depth
        p.repeat[s,r] += 1
        ids = np.flatnonzero(self.segments==s)
        contacts = 0
        for raw in ids:
            i = int(raw)
            if i in p.closed:
                continue
            active = self.entry[i]-2<=w<=self.deadline[i]
            accessible = (.31, .20, .34*self.partner_fit[w,s])[c]
            factor = (1.22 if self.role[i]==r else .88)*(.39 if not active else 1.17)
            if c==2 and active and self.project[i]:
                factor *= 1.24 if self.integration[i]>.43 else 1.07
            if self.draws[w,i,0] >= min(.85, accessible*prestige*factor):
                continue
            a = p.account(i)
            preexisting = a["seen"] is not None
            contacts += not preexisting
            self._see(p,i,CHANNELS[c], min(100, 41+29*strength+22*self.draws[w,i,1]))
            evidence = strength*(.56 if preexisting else 1.)*self.base_fit[i]
            a["interest"][r] += evidence*(.63 if not active else 1.)
        if prestige >= .78:
            p.copies.setdefault(w+2, []).append((s,r,c,prestige))
        reach = round((6800,1900,3200)[c]*prestige)
        self.report_queue.setdefault(w+1, []).append(dict(week=w, **request, paid_yuan=cost, won_boost=bool(won),
            views=reach, form_fills=contacts+round(reach*(.006,.013,.004)[c]), new_crm_accounts=contacts))
        return cost

    def _followup(self, follow):
        p, w = self.actual, self.week
        i = int(follow["id"][1:])
        a = p.account(i)
        action = follow["action"]
        fee, _ = WORK[action]
        p.nurture += fee
        a["touch"][action] = w
        done = w + (2 if action=="pilot" else 1)
        if action=="pilot":
            p.reservations[w+1] = p.reservations.get(w+1,0)+2
            a["waiting"] = done
        p.callbacks.setdefault(done, []).append((i,action))

    def step(self, action):
        campaign, followups = self._validate(action)
        receipts = dict(week=self.week, campaign_paid_yuan=self._campaign(campaign) if campaign else 0,
                        nurture_paid_yuan=sum(WORK[f["action"]][0] for f in followups))
        for followup in followups:
            self._followup(followup)
        self._advance()
        return receipts

    def _advance(self):
        self._trade(self.actual)
        self._trade(self.organic)
        self.week += 1
        self.report = self.report_queue.pop(self.week, [])
        for p in (self.actual, self.organic):
            self._open(p)
        for deal in self.actual.won:
            if deal["acceptance_week"]==self.week:
                self.delivery_events.append(dict(id=deal["id"], week=self.week,
                    status="accepted" if deal["accepted"] else "terminated",
                    collected_yuan=deal["collected_yuan"], delivery_yuan=deal["delivery_yuan"]))

    def _open(self, p):
        w = self.week
        for i, action in p.callbacks.pop(w, []):
            if i in p.closed:
                continue
            a = p.account(i)
            active = bool(self.project[i] and w>=self.entry[i]-1)
            fit = self.draws[min(w,LAST_WEEK),i,2]
            if action=="triage":
                if (active and fit<.83) or (not active and fit<.19):
                    stage = "evaluation" if self.deadline[i]-w<=4 else "scoping"
                else:
                    stage = "unclear"
                a["diagnostic"] = dict(stage=stage, decision_in_weeks=max(1,int(self.deadline[i]-w+(fit>.5)-1))
                                         if stage!="unclear" else None,
                                      integration="heavy" if self.integration[i]+.19*(fit-.5)>.59 else "standard")
                a["interest"][self.role[i]] += .25*active
            elif action=="workshop":
                a["verified"] = True
                a["technical"] += (.32+.38*self.sponsor[i])*(.62 if not active else 1.)
                a["interest"][1] += .30
                # Buyers who publicly re-open their comparison can draw a retention offer.
                if active and self.incumbent[i]>.46 and fit<.66:
                    p.quote_due.setdefault(w+1,[]).append(i)
            else:
                a["waiting"] = 0
                a["technical"] += (.46+1.06*self.integration[i])*(.48 if not active else 1.)
                a["interest"][2] += .58

    def _trade(self, p):
        w = self.week
        if w>LAST_WEEK:
            return
        p.repeat *= .66
        p.competition *= .74
        p.media_pressure *= .72
        for s,r,c,v in sorted(p.copies.pop(w,[]), key=lambda a:-a[-1]):
            fee = round(4200+3900*v)
            if p.competitor_spend+fee<=self.rival_cash:
                p.competitor_spend += fee
                p.competition[s,r] += min(1.35,.53*v)
                p.media_pressure[c] += min(.95,.44*v)
        shortlisted = sorted(p.quote_due.pop(w,[]),key=lambda i: -self.shops[i])
        for i in shortlisted[:2]:
            if i in p.closed or p.rival_concessions+self.rebid_cost[i]>self.rival_sales_cash:
                continue
            p.rival_concessions += int(self.rebid_cost[i])
            p.concessions[i] = .55+.38*self.incumbent[i]
        for raw in range(N_ACCOUNTS):
            if raw in p.closed:
                continue
            i = raw
            a = p.pipeline.get(i)
            if a is not None:
                a["interest"] *= .91
                a["technical"] *= .97
            if self.project[i] and w==self.entry[i]+self.arrival[i] and self.draws[w,i,1]<.34:
                self._see(p,i,"inbound",55+40*self.sponsor[i])
                a = p.account(i)
                a["interest"][self.role[i]] += .23
            if w<self.deadline[i]:
                continue
            p.closed.add(i)
            if not self.project[i]:
                continue
            rival = self.rival_strength(p,i,w)
            interests = a["interest"] if a is not None else np.zeros(3)
            support = a["technical"] if a is not None else 0.
            ours = self.offer(i, interests, support)
            decision = self.draws[w,i,3]
            if ours >= self.barrier(i,rival,w)+.15*(decision-.5) and self._onboard(p,i,w):
                continue
            if decision < min(.94, rival):
                p.competitor_wins += 1

    def offer(self, i, interests, support):
        # The largest role score alone cannot represent committee approval.
        second_role = np.sort(interests)[1]
        sponsor_ready = support>.47 and second_role>.16
        return (.035+.040*self.sponsor[i]+.117*np.log1p(interests.sum())
                +.17*np.log1p(second_role+.24*interests[2])+.19*np.log1p(support)
                +.13*self.sponsor[i]*sponsor_ready-.044*self.integration[i])

    def rival_strength(self,p,i,w):
        s = self.segments[i]
        return (.24+.32*self.incumbent[i]+.11*self.rival_offer[w,s]+.08*p.competition[s].max()
                +p.concessions.get(i,0.))

    def barrier(self, i, rival, w):
        # Installed hardware, franchise migration permissions and prior vendor fit
        # are structural account conditions. The final committee has its own noise.
        return (.64*(1-self.compatibility[i])-.026+.14*(rival-.57)+.047*self.integration[i]
                +self.procurement_pressure[w,self.segments[i]])

    def _onboard(self, p, i, w):
        # Late procurement competes for implementation. Delayed handover costs margin.
        slots = 1 + int(self.segments[i]==2) + int(self.integration[i]>.68)
        begin = next((date for date in range(w,w+3) if p.commitments.get(date,0)+slots<=ONBOARDING), None)
        if begin is None:
            return False
        p.commitments[begin] = p.commitments.get(begin,0)+slots
        s = int(self.segments[i])
        booked = (22000, 34000, 48500)[s] + int(self.shops[i])*900
        delivery = (8500, 12800, 17300)[s] + int(5300*self.integration[i]) + (begin-w)*2700
        # Signed work is paid only after acceptance or contractual termination.
        risk = .14+.20*self.integration[i]-.053*(p.pipeline.get(i,{}).get("technical",0.))
        accepted = self.draws[w,i,4] >= risk
        p.won.append(dict(id=f"r{i:02}", segment=SEGMENTS[s], committee_week=w, onboard_week=begin,
                          acceptance_week=begin+2, accepted=bool(accepted), contract_yuan=booked,
                          collected_yuan=booked if accepted else 0,
                          delivery_yuan=delivery if accepted else round(.57*delivery)))
        if p is self.actual:
            self.delivery_events.append(dict(id=f"r{i:02}", week=w, status="signed"))
        return True

    def _ledger(self,p):
        assert all(r["acceptance_week"]<=LAST_WEEK for r in p.won)
        receipts = sum(r["collected_yuan"] for r in p.won)
        delivery = sum(r["delivery_yuan"] for r in p.won)
        verified = sum(bool(a["verified"] and self.project[i]) for i,a in p.pipeline.items())
        return dict(signings=len(p.won), accepted=sum(r["accepted"] for r in p.won),
                    content_yuan=p.content, nurture_yuan=p.nurture, collected_yuan=receipts,
                    delivery_yuan=delivery, contribution_yuan=receipts-delivery-p.content-p.nurture,
                    rival_wins=p.competitor_wins, rival_media_yuan=p.competitor_spend,
                    rival_concessions_yuan=p.rival_concessions,
                    verified_opportunities=verified, contracts=p.won)

    def finish(self):
        if self.week<=ROUNDS:
            raise RuntimeError("operating rounds incomplete")
        if self.finished is None:
            while self.week<=LAST_WEEK:
                self._advance()
            actual, organic = self._ledger(self.actual), self._ledger(self.organic)
            self.finished = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS,
                closing_day=OPERATING_DAYS+CLEARING_ROUNDS, closing_week=LAST_WEEK, actual=actual, organic=organic,
                operating_gain_fen=100*(actual["contribution_yuan"]-organic["contribution_yuan"]))
        return self.finished
