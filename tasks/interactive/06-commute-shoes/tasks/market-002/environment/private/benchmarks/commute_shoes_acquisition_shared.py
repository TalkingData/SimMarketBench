"""Discovery campaign and agency settlement terms for the footwear storefront."""
import numpy as np

from benchmarks.commute_shoes_v31_market import GROUP, PAGES, ROUNDS
from benchmarks.commute_shoes_v3_market import segments
from marketing_sim import sampling
from marketing_sim.pay_as_bid import clear_pay_as_bid
from marketing_sim.receivables import ReceivablesAccount
from marketing_sim.scored_placements import clear_scored_placements


class FootwearAcquisition:
    def __init__(self, session):
        self.s = session
        self.brand_media = ReceivablesAccount(session.media_cash)
        self.competitor_media = ReceivablesAccount(session.rival_media)
        self.competitor_labor = ReceivablesAccount(session.rival_labor)
        self.accounts = (self.brand_media, self.competitor_media, self.competitor_labor)

    def award_shift(self, day, action):
        s = self.s
        shift = s._next_shift(day)
        capacity, floor = shift["pool_slots"], shift["min_yuan_per_slot"]
        wage, opponent = s.condition("competitor/agency_bid", lambda: [
            min(45, int(s.rival_wage + min(13, s.rival_recent_sales // 18))),
            min(capacity, 9 + s.rival_recent_sales // 3)])
        bid = action.get("agency_bid_yuan", 0)
        requested = action.get("agency_slots", 0) if bid >= floor else 0
        # The brand settles confirmed agency expenses on its operating statement.
        # Its signed unit price and requested quantity set its maximum commitment.
        rival, own = clear_pay_as_bid(capacity, floor * 100, (
            (wage * 100, opponent, self.competitor_labor.available),
            (bid * 100, requested, min(requested, capacity) * bid * 100),
        ))
        own_units, own_cost = own
        rival_units, rival_cost = rival
        if not self.competitor_labor.spend(rival_cost, "agency"):
            raise RuntimeError("awarded agency slots exceed labor funds")
        s.book.update(agency_fen=own_cost, agency_won=own_units, rival_agency_won=rival_units)
        s.rival_labor = self.competitor_labor.available
        s.rival_paid = self.competitor_labor.costs["agency"]
        s.allocation = dict(turn=day, for_day=day + 1, capacity=capacity, requested=requested,
                            own=own_units, rival=rival_units, paid_fen=own_cost)
        return own_units, rival_units

    def open_store(self, day, action):
        s = self.s
        week = (day - 1) // 7
        target = GROUP.index(action["audience"])
        if 1 < day <= ROUNDS and (day - 1) % 3 == 0:
            def choose_focus():
                enquiries, orders = np.sum(s.recent_demand[-3:], axis=0)
                return int(np.argmax(enquiries + 4 * orders))

            focus = s.condition("competitor/target", choose_focus)
            if focus != s.competitor_focus:
                s.rival_switch_day = day
                s.competitor_focus = focus

        ids = np.flatnonzero(s.ready == day)
        def first_visits():
            eligible = ids[(~s.direct[ids]) & (s.pool_draw[ids] < s.pool_share[week, s.group[ids]])]
            sampling.stream(s.seed, "footwear-first-visits", day).shuffle(eligible)
            return eligible.tolist()

        eligible = np.asarray(s.condition("discovery/first_visits", first_visits), dtype=int)
        group = s.group[eligible]
        quality = s.quality_draw[eligible]
        brand_limit = min(self.brand_media.available, 100 * action.get("visit_cap_yuan", 0))
        brand_bid = action.get("visit_bid_yuan", 0) if day <= ROUNDS else 0
        if brand_bid > brand_limit // 100:
            brand_bid = 0
        def media_offer():
            cap = s.rival_daily_cap // (2 if day == s.rival_switch_day else 1) if day <= ROUNDS else 0
            rates = s.competitor_rate[week] * np.where(np.arange(3) == s.competitor_focus, 1.42, .62)
            return [cap, np.rint(rates).astype(int).tolist()]

        cap, bids = s.condition("competitor/media_bid", media_offer)
        rival_limit = min(self.competitor_media.available, cap)
        rival_bids = np.asarray(bids, dtype=int)[group]
        relevant = {"look": group == 2, "fit": s.uncertain[eligible], "test": s.long_walk[eligible]}[action["page"]]
        brand_scores = np.where(group == target, brand_bid * (.84 + .36 * relevant) * quality, 0.)
        scores = np.column_stack((rival_bids * (2 - quality), brand_scores))
        prices = np.column_stack((rival_bids, np.full(len(group), brand_bid, dtype=int))) * 100
        winners, (rival_paid, brand_paid) = clear_scored_placements(
            prices, scores, s.reserve_price[week, group] * 100, (rival_limit, brand_limit))
        if not self.brand_media.spend(brand_paid, "visits") or not self.competitor_media.spend(rival_paid, "visits"):
            raise RuntimeError("first visits exceeded campaign funds")
        s.media_cash, s.rival_media = self.brand_media.available, self.competitor_media.available
        s.organic_entry[eligible[winners == 1]] = True
        s.shocks[eligible[winners == 0], 2] += .8
        own = np.bincount(group[winners == 1], minlength=3)
        other = np.bincount(group[winners == 0], minlength=3)
        pool = np.bincount(group, minlength=3)
        s.book.update(visit_fen=brand_paid, rival_visit_fen=rival_paid, search_pool=len(eligible),
                      paid_first=int(own.sum()), rival_first=int(other.sum()),
                      unfilled_first=int(np.count_nonzero(winners < 0)), direct_entries=int(s.direct[ids].sum()),
                      referral_entries=len(s.invites.get(day, ())))
        s.placement = dict(day=day, pool=segments(pool), brand=segments(own), other=segments(other), paid_fen=brand_paid)

        paid = ids[s.organic_entry[ids] & ~s.direct[ids]]
        penalty = s.intent_drag[week, s.group[paid]] * (1.75 - s.quality_draw[paid])
        matches = s.creative_need[week, s.group[paid]] == PAGES.index(action["page"])
        penalty = np.where(matches, .30 * penalty - .35, penalty)
        s.shocks[paid, :2] -= penalty[:, None]
        s.book["low_intent_paid"] += int(np.count_nonzero(penalty > .7))
        self.daily_pool = pool
        return s.outside_strength + .44 * float(s.campaign[week, target])

    def record_orders(self, day):
        s = self.s
        ordered = [row[0] for row in s.decisions.get(day + 6, ()) if row[-1] == 0]
        current = np.bincount(s.group[np.array(ordered, dtype=int)], minlength=3)
        s.placement["store_orders"] = segments(current)
        s.recent_demand.append((self.daily_pool, current))
        del self.daily_pool
