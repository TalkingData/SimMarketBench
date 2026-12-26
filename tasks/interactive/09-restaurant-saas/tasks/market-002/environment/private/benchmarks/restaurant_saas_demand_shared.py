"""Content distribution, customer evidence and competitive decisions in restaurant software."""
import numpy as np

from benchmarks import restaurant_saas_market as terms
from marketing_sim.adstock import Adstock
from marketing_sim.auction import clear_bid_pool
from marketing_sim.receivables import ReceivablesAccount
from marketing_sim.routed_messages import RoutedMessages


class CopyOpportunities(dict):
    def pop(self, week, default=()):
        return sorted(super().pop(week, default), key=lambda offer: -offer[-1])


class RenewalOpportunities(dict):
    def __init__(self, sizes):
        super().__init__()
        self.sizes = sizes

    def pop(self, week, default=()):
        return sorted(super().pop(week, default), key=lambda i: -self.sizes[i])[:2]


class BuyerMarket:
    def __init__(self, session, path):
        self.path = path
        self.media_wallet = ReceivablesAccount(session.rival_cash)
        self.retention_wallet = ReceivablesAccount(session.rival_sales_cash)
        self.repeat = Adstock(path.repeat.reshape(-1), .66)
        self.competition = Adstock(path.competition.reshape(-1), .74)
        self.media_pressure = Adstock(path.media_pressure, .72)
        self.forwarding = RoutedMessages()
        path.forwarding = self.forwarding.pending
        path.forwarded = self.forwarding.recipients
        path.copies = CopyOpportunities()
        path.quote_due = RenewalOpportunities(session.shops)
        self.interests = {}

    def interest(self, i):
        if i not in self.interests:
            self.interests[i] = Adstock(self.path.account(i)["interest"], .91)
        return self.interests[i]

    def see(self, i, source, value, week):
        a = self.path.account(i)
        if a["seen"] is None:
            a["first_week"], a["source"] = week, source
        a["seen"] = max(a["seen"] or 0, int(value))
        return a


class SalesDemand:
    def __init__(self, session):
        self.s = session
        self.paths = {name: BuyerMarket(session, getattr(session, name)) for name in ("actual", "organic")}
        self.accounts = tuple(account for path in self.paths.values()
                              for account in (path.media_wallet, path.retention_wallet))

    def _share(self, market, i, source, quality, token, seen, week):
        s = self.s
        def eligible_routes():
            routes = []
            if s.project[i] and s.entry[i]-1 <= week < s.deadline[i] and quality >= .22:
                for receiver in ((0, 2) if source == 1 else (1,)):
                    strength = s.links[i, source, receiver] * (.34 + .78*s.sponsor[i])
                    if strength >= .39:
                        routes.append([receiver, float(quality*strength*.66), week + int(s.link_lag[i, source, receiver])])
            return routes

        path = "actual" if market.path is s.actual else "organic"
        for receiver, value, due in s.condition(f"{path}/routes/{i}/{source}/{token}", eligible_routes):
            market.forwarding.send(i, source, receiver, token, seen, value,
                                   period=week, due=due, deadline=int(s.deadline[i]))

    def campaign(self, request, week, brand_wallet):
        s = self.s
        m = self.paths["actual"]
        p = m.path
        sg, r, c, e = (labels.index(request[key]) for labels, key in (
            (terms.SEGMENTS, "segment"), (terms.ROLES, "role"), (terms.CHANNELS, "channel"), (terms.EVIDENCE, "evidence")))
        fee = terms.FEES[c]
        floor = s.condition("campaign/floor", lambda: int(s._reserve()[c]))
        (won, charge), = clear_bid_pool(1, floor, [(request["bid_yuan"], brand_wallet.available-fee)])
        cost = fee + charge
        if not brand_wallet.spend(cost, "content"):
            raise RuntimeError("confirmed campaign exceeds the acquisition budget")
        p.content = brand_wallet.costs["content"]
        freshness = 1/(1+.83*p.repeat[sg,r]+.07*p.repeat[sg].sum()+.65*p.competition[sg,r]+.19*p.media_pressure[c])
        prestige = s.reach[week,c] * (1+.60*won) * freshness
        depth = (1., 1.58 if e!=0 else 1.18, 1.16 if r==2 else 1.)[c]
        strength = prestige * terms.MATCH[r,e] * s.interest[week,sg,r] * depth
        m.repeat.add(1, group=sg*len(terms.ROLES) + r)
        def contact_terms():
            rows = []
            for raw in np.flatnonzero(s.segments == sg):
                i = int(raw)
                if i in p.closed:
                    continue
                active = s.entry[i]-2 <= week <= s.deadline[i]
                accessible = (.31, .20, .34*s.partner_fit[week,sg])[c]
                factor = (1.22 if s.role[i]==r else .88) * (.39 if not active else 1.17)
                if c==2 and active and s.project[i]:
                    factor *= 1.24 if s.integration[i]>.43 else 1.07
                if s.draws[week,i,0] >= min(.85, accessible*prestige*factor):
                    continue
                rows.append([i, int(min(100, 41+29*strength+22*s.draws[week,i,1])),
                             bool(active), float(strength), float(s.base_fit[i])])
            return rows

        contacts, lifts = 0, {}
        for i, seen, active, contact_strength, fit in s.condition("campaign/contacts", contact_terms):
            a = p.account(i)
            preexisting = a["seen"] is not None
            contacts += not preexisting
            m.see(i, terms.CHANNELS[c], seen, week)
            # Preserve the original floating-point multiplication order.
            evidence = contact_strength*(.56 if preexisting else 1.)*fit
            previous = a["interest"][r]
            m.interest(i).add(evidence*(.63 if not active else 1.), group=r)
            lifts[i] = a["interest"][r] - previous
        # CRM contacts are traversed in their first-observed order when they forward evidence.
        for i, account in p.pipeline.items():
            if lifts.get(i, 0.) > 0:
                account["reported_roles"].add(r)
                self._share(m, i, r, lifts[i], ("campaign", week), {r}, week)
        if prestige >= .78:
            p.copies.setdefault(week+2, []).append((sg, r, c, prestige))
        reach = round((6800,1900,3200)[c]*prestige)
        s.report_queue.setdefault(week+1, []).append(dict(week=week, **request, paid_yuan=cost,
            won_boost=bool(won), views=reach, form_fills=contacts+round(reach*(.006,.013,.004)[c]),
            new_crm_accounts=contacts))
        return cost

    def followup(self, f, week):
        p = self.s.actual
        i = int(f["id"][1:])
        a = p.account(i)
        kind = f["action"]
        if kind == "brief":
            a["touch"]["brief_" + f["role"]] = week
            item = terms.ROLES.index(f["role"]), terms.EVIDENCE.index(f["evidence"])
        else:
            a["touch"][kind] = week
            if kind == "reserve":
                return
            item = kind
        due = week + (2 if kind == "pilot" else 1)
        if kind == "pilot":
            a["waiting"] = due
        p.callbacks.setdefault(due, []).append((i, item))

    def decay(self, name):
        market = self.paths[name]
        for stock in (market.repeat, market.competition, market.media_pressure):
            stock.decay()

    def imitate(self, name, item):
        market = self.paths[name]
        sg, r, c, prestige = item
        if market.media_wallet.spend(round(4200+3900*prestige), "imitation"):
            market.path.competitor_spend = market.media_wallet.costs["imitation"]
            market.competition.add(min(1.35, .53*prestige), group=sg*len(terms.ROLES)+r)
            market.media_pressure.add(min(.95, .44*prestige), group=c)

    def renew(self, name, i):
        m, s = self.paths[name], self.s
        p = m.path
        if i in p.closed:
            return
        cost, concession, disclosed = s.condition(f"{name}/renewal/{i}", lambda: [
            int(s.rebid_cost[i]), .62 + .46*s.incumbent[i], bool(s.sponsor[i] > .56)])
        if m.retention_wallet.spend(cost, "concession"):
            p.rival_concessions = m.retention_wallet.costs["concession"]
            p.concessions[i] = concession
            p.counts["retention_quotes"] += 1
            if disclosed:
                p.account(i)["replied_quote"] = True

    def review(self, name, week, onboard):
        m, s = self.paths[name], self.s
        p = m.path
        for i in range(terms.N_ACCOUNTS):
            if i in p.closed:
                continue
            a = p.pipeline.get(i)
            if a is not None:
                m.interest(i).decay()
                a["technical"] *= .97
            if s.project[i] and week==s.entry[i]+s.arrival[i] and s.draws[week,i,1]<.34:
                a = m.see(i, "inbound", 55+40*s.sponsor[i], week)
                role = int(s.role[i])
                m.interest(i).add(.23, group=role)
                a["reported_roles"].add(role)
            if week < s.deadline[i]:
                continue
            p.closed.add(i)
            if not s.project[i]:
                continue
            a = p.account(i)
            def buying_terms():
                score = s.offer(i, a["interest"], a["technical"])
                draw = s.draws[week,i,3]
                rival = s.rival_strength(p,i,week)
                bar = s.barrier(i,rival,week) + .15*(draw-.5)
                no_retention = bar - .14*p.concessions.get(i,0.)
                vetoes = [role for r,role in enumerate(terms.ROLES) if s._veto(i,a,r)]
                return [score, draw, rival, bar, no_retention, vetoes]
            score, draw, rival, bar, no_retention, vetoes = s.condition(f"{name}/buying/{i}", buying_terms)
            if score >= bar:
                reason = "veto" if vetoes else ("won" if onboard(i,week) else "capacity")
            elif not vetoes and score >= no_retention and i in p.concessions:
                reason = "retention"
            else:
                reason = "value"
            if reason != "won" and draw < min(.94,rival):
                p.competitor_wins += 1
            p.counts[reason] += 1
            if a["seen"] is None:
                continue
            p.adjudication.append(dict(id=f"r{i:02}", week=week, outcome=reason, vetoes=vetoes,
                                       pilot=a["trial_result"], retention=i in p.concessions))
            if name == "actual" and reason != "won" and a["touch"]:
                detail = (vetoes[0]+"_concern" if reason=="veto" else
                          {"capacity":"start_date","retention":"renewal","value":"unconfirmed"}[reason])
                s.delivery_events.append(dict(id=f"r{i:02}", week=week, status="lost", reported_reason=detail))

    def deliver(self, name, item, week):
        s, m = self.s, self.paths[name]
        i, source, r, value, token, seen = item
        if i in m.path.closed:
            return
        a = m.path.account(i)
        m.interest(i).add(value, group=r)
        m.path.counts["forwards"] += 1
        if s.sponsor[i] > .43:
            a["reported_roles"].add(r)
            a["handoffs"].append(dict(week=week, sender=terms.ROLES[source], receiver=terms.ROLES[r]))
        self._share(m, i, r, value, token, seen, week)

    def callback(self, name, item, week):
        s, m = self.s, self.paths[name]
        p = m.path
        i, kind = item
        if i in p.closed:
            return
        a = p.account(i)
        interest = m.interest(i)
        active = s.project[i] and week >= s.entry[i]-1
        if isinstance(kind, tuple):
            r, e = kind
            score = terms.MATCH[r,e] * (.57 if active else .25)
            interest.add(score, group=r)
            a["reported_roles"].add(r)
            self._share(m,i,r,score,("brief",week,r),{r},week)
            return
        if kind == "pilot":
            a["waiting"] = 0
            fit = s.sponsor[i]*.34 + a["technical"]*.43 + .31*a["interest"][0] + .25*a["interest"][2]
            passed = s.condition(f"{name}/pilot/{i}", lambda: bool(
                active and fit+.10*(s.draws[week,i,2]-.5) >= s.pilot_floor[i]))
            a["trial_result"] = "passed" if passed else "blocked"
            a["reported_roles"].update((0,2))
            p.counts[a["trial_result"]+"_pilots"] += 1
            if passed:
                a["technical"] += .21+.76*s.integration[i]
                interest.add(.36, group=0)
                interest.add(.45, group=2)
            else:
                a["interest"][2] *= .71
            return
        draw = s.draws[min(week,terms.LAST_WEEK),i,2]
        if kind == "triage":
            stage = "unclear"
            if (active and draw<.83) or (not active and draw<.19):
                stage = "evaluation" if s.deadline[i]-week<=4 else "scoping"
            role = int(s.role[i])
            a["diagnostic"] = dict(stage=stage,
                decision_in_weeks=max(1,int(s.deadline[i]-week+(draw>.5)-1)) if stage!="unclear" else None,
                integration="heavy" if s.integration[i]+.19*(draw-.5)>.59 else "standard")
            interest.add(.25*active, group=role)
            a["reported_roles"].add(role)
        elif kind == "workshop":
            a["verified"] = True
            a["technical"] += (.32+.38*s.sponsor[i])*(.62 if not active else 1.)
            interest.add(.30, group=1)
            if active and s.incumbent[i]>.46 and draw<.66:
                p.quote_due.setdefault(week+1,[]).append(i)
            a["reported_roles"].update((0,1,2) if s.sponsor[i]>.42 else (0,1))
            self._share(m,i,1,.30,("workshop",week),{1},week)
        else:
            raise RuntimeError("unknown scheduled sales follow-up")
        if i in p.concessions:
            a["replied_quote"] = True

    def report(self, item):
        self.s.report.append(item)
