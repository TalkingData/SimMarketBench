"""Presales work, implementation rights, signed orders and acceptance settlements."""
from collections import Counter
from collections.abc import Mapping

import numpy as np

from benchmarks import restaurant_saas_market as base, restaurant_saas_v2_market as terms
from marketing_sim.pooled_reservations import PooledReservationBook
from marketing_sim.receivables import ReceivablesAccount
from marketing_sim.retail_orders import RetailSales


class Holds(Mapping):
    """CRM reservation dates and quantities from the implementation calendar."""
    def __init__(self, calendar):
        self.calendar = calendar

    def __len__(self):
        return len(self.calendar.options)

    def __iter__(self):
        return iter(self.calendar.options)

    def __getitem__(self, customer):
        slot, _ = self.calendar.options[customer]
        return slot.resource, slot.mask.bit_count()


class ServiceContracts:
    def __init__(self, session, path):
        self.s, self.p = session, path
        self.marketing = ReceivablesAccount(base.BUDGET)
        self.accounts = (self.marketing,)
        self.tech = PooledReservationBook(dict.fromkeys(range(1, base.LAST_WEEK + 1), base.TECH_HOURS))
        self.open_launch_calendar()
        self.billing = RetailSales()
        self.due = self.billing.due

    def open_launch_calendar(self):
        self.launch = PooledReservationBook({w: int(n) for w, n in enumerate(self.s.launch_capacity)})
        self.p.holds = Holds(self.launch)
        self.starts = self.launch.pending

    def free(self, date, except_id=None):
        free = self.launch.available(date)
        hold = self.p.holds.get(except_id)
        return free + (hold[1] if hold and hold[0] == date else 0)

    def followup(self, request, week):
        p, kind = self.p, request["action"]
        customer = int(request["id"][1:])
        fee, hours = terms.WORK[kind]
        slot = self.tech.select(week, hours)
        if slot is None or not self.tech.reserve_interval(slot, authorize=lambda: self.marketing.spend(fee, "nurture")):
            raise RuntimeError("validated follow-up lacks sales hours or funding")
        p.nurture = self.marketing.costs["nurture"]
        if kind == "pilot":
            slot = self.tech.select(week + 1, 2)
            if slot is None or not self.tech.reserve_interval(slot):
                raise RuntimeError("validated pilot lacks next week's technical hours")
            # Only a pilot can commit next week's sales team at this opening.
            p.reservations[week + 1] = self.tech.occupied[week + 1].bit_count()
        elif kind == "reserve":
            slot = self.launch.select(request["start_week"], self.s._units(customer))
            if slot is None or not self.launch.hold(customer, slot, None):
                raise RuntimeError("validated reservation exceeds implementation capacity")
            p.counts["reservations"] += 1

    def onboard(self, customer, week):
        s, p = self.s, self.p
        units = s._units(customer)
        hold = p.holds.get(customer)
        row = len(p.won)
        if hold and week <= hold[0] <= week + 2:
            start = hold[0]
            if not self.launch.exercise(customer, customer, customer, start, row, authorize=lambda: True):
                raise RuntimeError("confirmed start lost its protected capacity")
            p.counts["reserved_wins"] += 1
        else:
            if hold:
                self.launch.release(customer)
            latest = week + (0 if s.cannot_wait[customer] else 2)
            for start in range(week, latest + 1):
                slot = self.launch.select(start, units)
                if slot is not None:
                    break
            else:
                return False
            if not self.launch.reserve(customer, customer, start, slot, row, authorize=lambda: True):
                raise RuntimeError("available implementation capacity was already assigned")
        # Keep the legacy date totals as a projection of actual confirmed units.
        p.commitments[start] = sum(slot.mask.bit_count() for slot in self.launch.assignments.values()
                                   if slot.resource == start)
        segment = int(s.segments[customer])
        def contract_terms():
            booked = (22000, 34000, 48500)[segment] + int(s.shops[customer]) * 900
            delivery = (8500, 12800, 17300)[segment] + int(5300 * s.integration[customer]) + (start - week) * 2700
            a = p.account(customer)
            risk = .14 + .20 * s.integration[customer] - .053 * a["technical"] - .09 * (a["trial_result"] == "passed")
            accepted = bool(s.draws[week, customer, 4] >= risk)
            return [booked, delivery, accepted]

        path = "actual" if p is s.actual else "organic"
        booked, delivery, accepted = s.condition(f"{path}/service/{customer}", contract_terms)
        name = f"r{customer:02}"
        p.won.append(dict(id=name, segment=base.SEGMENTS[segment], committee_week=week, onboard_week=start,
                          acceptance_week=start + 2, accepted=accepted, contract_yuan=booked,
                          collected_yuan=booked if accepted else 0,
                          delivery_yuan=delivery if accepted else round(.57 * delivery)))
        if p is s.actual:
            s.delivery_events.append(dict(id=name, week=week, status="signed"))
        return True

    def start(self, row, week):
        deal = self.p.won[row]
        if deal["onboard_week"] != week:
            raise RuntimeError("implementation started outside its confirmed week")
        # One contract is one service order. Its fee on acceptance or loss on
        # termination becomes payable when the corresponding acceptance opens.
        expense = deal["delivery_yuan"]
        self.billing.dispatch([row], np.array([not deal["accepted"]]), due=deal["acceptance_week"] - 1,
                              unit_price=deal["contract_yuan"], unit_cost=0, unit_fee=expense, return_cost=expense)

    def settle(self, reference, week):
        row, = self.billing.pending[reference].buyers
        kept = self.billing.settle(week, reference)
        deal = self.p.won[row]
        if self.p is self.s.actual:
            self.s.delivery_events.append(dict(id=deal["id"], week=week + 1,
                status="accepted" if len(kept) else "terminated", collected_yuan=deal["collected_yuan"],
                delivery_yuan=deal["delivery_yuan"]))

    def ledger(self):
        p, bills = self.p, self.billing
        reserved, confirmed = Counter(), Counter()
        for date, units in p.holds.values():
            reserved[date] += units
        for slot in self.launch.assignments.values():
            confirmed[slot.resource] += slot.mask.bit_count()
        if (self.starts or self.due or bills.pending or bills.units != bills.retained + bills.returns
                or bills.units != len(p.won) or self.launch.claims != set(self.launch.assignments)
                or bills.revenue != sum(d["collected_yuan"] for d in p.won)
                or bills.fees + bills.reverse_cost != sum(d["delivery_yuan"] for d in p.won)
                or dict(confirmed) != p.commitments or set(p.holds) & self.launch.claims
                or any((reserved[date] + confirmed[date]) != mask.bit_count()
                       for date, mask in self.launch.occupied.items())
                or self.marketing.available != p.funds or self.marketing.costs["nurture"] != p.nurture
                or self.marketing.costs["content"] != p.content):
            raise RuntimeError("unreconciled service order, capacity or marketing expense")
        delivery = bills.fees + bills.reverse_cost
        return dict(signings=bills.units, accepted=bills.retained, content_yuan=p.content, nurture_yuan=p.nurture,
                    collected_yuan=bills.revenue, delivery_yuan=delivery,
                    contribution_yuan=bills.revenue - delivery - p.content - p.nurture,
                    rival_wins=p.competitor_wins, rival_media_yuan=p.competitor_spend,
                    rival_concessions_yuan=p.rival_concessions,
                    verified_opportunities=sum(bool(a["verified"] and self.s.project[i])
                                               for i, a in p.pipeline.items()),
                    contracts=p.won, committee_events=p.adjudication, mechanisms=dict(p.counts))
