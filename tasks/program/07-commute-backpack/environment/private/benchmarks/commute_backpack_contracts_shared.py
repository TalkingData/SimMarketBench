"""Daily creator offers, dated publishing rights and commission commitments."""
from collections.abc import Mapping

import numpy as np

from benchmarks import commute_backpack_market as terms
from benchmarks.commute_backpack_v31_market import COMMISSION
from marketing_sim import sampling
from marketing_sim.pay_as_bid import clear_pay_as_bid
from marketing_sim.receivables import ReceivablesAccount
from marketing_sim.reservation_options import OptionReservationBook
from marketing_sim.reservations import Interval


class SignedSlots(Mapping):
    """Published and upcoming contracts, in the order the market accepted them."""

    def __init__(self, calendar):
        self.calendar = calendar

    def __len__(self):
        return len(self.calendar.assignments)

    def __iter__(self):
        return (key for key, _ in self.items())

    def __contains__(self, key):
        return key in self.calendar.claims

    def items(self):
        return (((i, day), (owner, brief)) for i, day, owner, brief in self.calendar.assignments)

    def __getitem__(self, key):
        for claim, terms in self.items():
            if claim == key:
                return terms
        raise KeyError(key)


class Options(Mapping):
    def __init__(self, calendar):
        self.calendar = calendar

    def __len__(self):
        return len(self.calendar.options)

    def __iter__(self):
        return iter(self.calendar.options)

    def __getitem__(self, creator):
        return self.calendar.options[creator][1]


class BackpackContracts:
    def __init__(self, session, path):
        self.s, self.p = session, path
        self.brand = ReceivablesAccount(path.balance)
        self.rival = ReceivablesAccount(path.rival_balance)
        self.accounts = self.brand, self.rival
        self.calendar = OptionReservationBook(1, {})
        path.used = SignedSlots(self.calendar)
        path.options = Options(self.calendar)
        path.posts = self.calendar.pending

    def _cash(self):
        p, costs = self.p, self.brand.costs
        p.balance, p.rival_balance = self.brand.available, self.rival.available
        p.book["creator_fen"] = costs["placement"] + costs["guarantee"] + costs["commission"]
        p.book["presale_guarantee_fen"] = costs["guarantee"]
        p.book["presale_commission_fen"] = costs["commission"]
        p.book["option_fen"] = costs["option"]
        p.book["scout_fen"] = costs["scout"]

    def _sign(self, i, slot, owner, brief, *, authorize, exercise=False):
        key = i, slot
        order = i, slot, owner, brief
        payload = i, owner, brief
        if exercise:
            accepted = self.calendar.exercise(i, order, key, slot, payload, authorize=authorize)
        else:
            accepted = self.calendar.reserve(order, key, slot, Interval(key, 0, 1), payload, authorize=authorize)
        if not accepted:
            raise RuntimeError("confirmed creator contract exceeds its capacity or funding")
        self.p.book["signed" if owner == "brand" else "rival_signed"] += 1

    def _survey(self, day, survey):
        p, s = self.p, self.s
        if not survey or p.reports or not self.brand.spend(terms.SURVEY_COST, "scout"):
            return
        p.reports[day + 3] = s.condition(p, "survey", lambda: self.survey_report(day, survey))

    def survey_report(self, day, survey):
        p, s = self.p, self.s
        i, j = [terms.CREATORS.index(c) for c in survey]
        first, second = s.followers[[i, j]]
        rng = sampling.stream(s.seed, "bag-panel", day, *sorted((i, j)))
        sample = rng.choice(np.flatnonzero(first | second), 400, replace=False)
        return dict(
            field_day=day, available_day=day + 3, creators=survey[:], sample=400,
            both_follow=int((first[sample] & second[sample]).sum()),
            brand_recall=int((rng.random(400) < (.08 + .68*(1 - np.exp(-p.memory[sample])))).sum()),
        )

    def rival_proposals(self, day, offers):
        s, p = self.s, self.p
        rng = sampling.stream(s.seed, "bag-industry", day)
        interest = rng.random(len(offers))
        willingness = rng.uniform(.95, 1.45, len(offers))
        bids = []
        for i, card in enumerate(offers):
            group = terms.CATEGORY[i]
            intent = .12 * s.rival_pref[(day - 1)//7, group] * p.momentum[group] * p.heat[i]
            ask = card["ask_yuan"]
            bid = round(ask * willingness[i]) if card["slot_day"] and interest[i] < min(.78, intent) else 0
            bids.append(bid if bid >= ask else 0)
        return bids

    def _ordinary(self, day, i, proposal, card, rival_bid):
        kind, bid, brief = proposal["deal"], proposal["bid_yuan"], proposal["brief"]
        if kind == "renew":
            right = self.p.options.get(i)
            if right is None or not right["open_day"] <= day <= right["expires"]:
                return "unavailable"
            strike = right["strike_yuan"]
            if bid < strike or self.brand.available < strike * 100:
                return "insufficient_budget_or_bid"
            self._sign(i, right["day"], "brand", brief, exercise=True,
                       authorize=lambda: self.brand.spend(strike * 100, "placement"))
            self.p.book["renewed"] += 1
            return "renewed"

        slot, ask = card["slot_day"], card["ask_yuan"]
        if not slot or (kind == "option" and not card["option_day"]):
            return "unavailable"
        premium = card["option_fee_yuan"] if kind == "option" else 0
        # The held rival bid was funded in creator order before the brand's submissions.
        own, _ = clear_pay_as_bid(1, ask, (
            (bid, 1, max(0, self.brand.available // 100 - premium)),
            (rival_bid, 1, rival_bid),
        ))
        if not own[0]:
            return "outbid" if bid < max(ask, rival_bid) else "budget"
        self._sign(i, slot, "brand", brief, authorize=lambda: self.brand.spend(own[1] * 100, "placement"))
        if premium:
            second = card["option_day"]
            right = dict(day=second, open_day=slot + 1, expires=min(terms.ROUNDS, second - 2),
                         strike_yuan=card["option_strike_yuan"])
            if (not self.calendar.hold(i, Interval((i, second), 0, 1), right)
                    or not self.brand.spend(premium * 100, "option")):
                raise RuntimeError("confirmed option lacks its slot or option fee")
        return "signed"

    def _presale(self, i, offer, brief, commerce):
        p = self.p
        if offer is None or (i, offer["day"]) in p.used:
            return "presale_unavailable"
        slot, units = offer["day"], offer["units"]
        guarantee = offer["guarantee_yuan"] * 100
        if guarantee + units * COMMISSION > self.brand.available:
            return "budget"
        self._sign(i, slot, "brand", brief, authorize=lambda: self.brand.spend(guarantee, "guarantee"))
        if not self.brand.reserve(self._event_ref((i, slot)), units * COMMISSION, settlement_lag=0):
            raise RuntimeError("confirmed presale lacks its commission guarantee")
        p.events[i, slot] = dict(slot=slot, angle=terms.BRIEFS.index(brief), left=units, viewers=None)
        commerce.reserve_event((i, slot), units)
        p.book["presale_signed"] += 1
        return "presale_signed"

    def clear(self, day, book, survey, event, commerce):
        p, s = self.p, self.s
        offers = s.condition(p, "creator_offers", lambda: [s._offer(p, i, day) for i in range(len(terms.CREATORS))])
        if event:
            creator = terms.CREATORS.index(event["creator"])
            presale_terms = s.condition(p, "presale_offer", lambda: s._terms(p, creator, day, offers[creator]))
        self._survey(day, survey)
        bids = s.condition(p, "rival_proposals", lambda: self.rival_proposals(day, offers))
        for i, bid in enumerate(bids):
            if bid and not self.rival.reserve(f"bid/{day}/{i}", bid * 100, settlement_lag=0):
                bids[i] = 0
        results = {}
        for proposal in book:
            name = proposal["creator"]
            i = terms.CREATORS.index(name)
            results[name] = self._ordinary(day, i, proposal, offers[i], bids[i])

        for i, (card, bid) in enumerate(zip(offers, bids)):
            own = results.get(terms.CREATORS[i]) == "signed"
            if bid:
                ref = f"bid/{day}/{i}"
                if own:
                    self.rival.release(ref)
                else:
                    def pay():
                        self.rival.invoice(ref, amount=0, expense=bid * 100, category="placement")
                        return True
                    self._sign(i, card["slot_day"], "rival", terms.BRIEFS[terms.CATEGORY[i]], authorize=pay)
            p.heat[i] = .87 * p.heat[i] + .13 * (1 + 2.1 * int(own or bid > 0))

        for i, right in list(p.options.items()):
            if right["expires"] == day:
                self.calendar.release(i)
                p.book["expired"] += 1
        if event:
            results[event["creator"]] = self._presale(creator, presale_terms, event["brief"], commerce)
        self._cash()
        return results

    @staticmethod
    def _event_ref(key):
        return f"presale/{key[0]}/{key[1]}"

    def allocate_commission(self, key, sale_day, units):
        if not units:
            return
        ref = self._event_ref(key)
        remaining = self.brand.holds[ref][0] - units * COMMISSION
        if remaining < 0:
            raise RuntimeError("orders exceed the event's funded commission")
        self.brand.release(ref)
        if ((remaining and not self.brand.reserve(ref, remaining, settlement_lag=0))
                or not self.brand.reserve(f"{ref}/{sale_day}", units * COMMISSION, settlement_lag=0)):
            raise RuntimeError("could not carry the contracted commission to the sold units")

    def settle_commission(self, key, sale_day, kept, returned):
        ref = f"{self._event_ref(key)}/{sale_day}"
        if self.brand.holds[ref][0] != (kept + returned) * COMMISSION:
            raise RuntimeError("commission settlement does not match the sold units")
        self.brand.invoice(ref, amount=0, expense=kept * COMMISSION, category="commission")
        self._cash()

    def release_commission(self, key):
        ref = self._event_ref(key)
        if ref in self.brand.holds:
            self.brand.release(ref)
        self._cash()

    def expire_events(self, day, commerce):
        for key, event in list(self.p.events.items()):
            if day == event["slot"] + 5:
                commerce.release_event(key)
                del self.p.events[key]

    def reconcile(self):
        p = self.p
        if (self.brand.holds or self.rival.holds or self.calendar.options or self.calendar.pending
                or p.balance != self.brand.available or p.rival_balance != self.rival.available
                or set(p.used) != {key for key, occupied in self.calendar.occupied.items() if occupied}
                or len(p.used) != p.book["signed"] + p.book["rival_signed"]
                or self.rival.costs["placement"] != self.s.rival_initial - p.rival_balance):
            raise RuntimeError("creator rights or media wallets did not settle")
