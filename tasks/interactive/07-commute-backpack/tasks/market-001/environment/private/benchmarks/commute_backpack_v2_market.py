"""Creator contracting with topic-dependent recommendations and delayed audience panels."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_backpack_market as base
from marketing_sim import sampling

VERSION = "2.0.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = base.ROUNDS, base.OPERATING_DAYS, base.CLEARING_ROUNDS
CREATORS, BRIEFS, CATEGORY = base.CREATORS, base.BRIEFS, base.CATEGORY
InvalidAction = base.InvalidAction


class Session(base.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported backpack market")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
        rng = sampling.stream(seed, "bag-v2-recommendations")
        self.second_interest = rng.integers(0, len(BRIEFS), base.N)
        # The shopper panel also includes people who browse bags without shopping this season.
        group_active = np.clip(rng.uniform(.35, .95) * rng.uniform(.5, 1.6, len(BRIEFS)), .15, .98)
        self.season_shopper = rng.random(base.N) < group_active[self.group]
        self.enter[~self.season_shopper] = base.LAST_SALE + 1
        self.topic_buzz = np.empty((8, len(BRIEFS)))
        self.retail_demand = np.empty_like(self.topic_buzz)
        self.topic_buzz[0] = rng.uniform(.45, 1.85, 5)
        self.retail_demand[0] = rng.uniform(.35, 1.7, 5) * group_active
        for week in range(1, len(self.topic_buzz)):
            self.topic_buzz[week] = .38*self.topic_buzz[week-1] + .62*rng.uniform(.20, 2.3, 5)
            self.retail_demand[week] = .42*self.retail_demand[week-1] + .58*rng.uniform(.2, 2.0, 5)*group_active
        self.feed_interest = rng.beta(1.7, 2.6, (5, base.N))
        self.topic_quality = rng.uniform(.57, 1.6, (len(CREATORS), 5))
        self.creator_intent = rng.uniform(.10, .92, len(CREATORS))
        self.shop_signal = self.retail_demand*rng.uniform(.70, 1.32, self.retail_demand.shape)
        self.feed_signal = self.topic_buzz*rng.uniform(.85, 1.16, self.topic_buzz.shape)
        for p in (self.actual, self.organic):
            p.last_brief = np.full((2, len(BRIEFS), base.N), -100, dtype=np.int16)
            p.category_interest = np.ones(len(BRIEFS))
            p.panels = []

    def _offer(self, p, i, day):
        offer = super()._offer(p, i, day)
        ask = round(offer["ask_yuan"]*(.77 + .23*p.category_interest[CATEGORY[i]]))
        strike = round(ask*1.02)
        offer.update(ask_yuan=ask, option_fee_yuan=round(strike*.18), option_strike_yuan=strike)
        return offer

    def observe(self):
        result = super().observe()
        day = result["day"]
        week = (day-1)//7
        result["market"]["feed_index"] = dict(zip(BRIEFS, np.rint(100*self.feed_signal[week]).astype(int).tolist()))
        result["market"]["shopping_index"] = dict(zip(BRIEFS, np.rint(100*self.shop_signal[week]).astype(int).tolist()))
        result["post_panels"] = [deepcopy(row) for row in self.actual.panels if day-14 < row["available_day"] <= day]
        return result

    def _publish(self, p, day, creator, owner, brief):
        angle = BRIEFS.index(brief)
        category = CATEGORY[creator]
        week = (day-1)//7
        # A post competes for feed delivery outside the creator's subscribers.
        # Product browsing intent and feed engagement vary independently.
        main = self.group == angle
        affinity = .32 + .78*main + .38*(self.second_interest == angle)
        affinity *= .55 + self.feed_interest[angle]
        subscribers = self.followers[creator]
        scale = self.fan_counts[creator]/base.N
        probability = (.34*subscribers + scale*.62*affinity) * self.topic_buzz[week, angle]
        intent_mix = self.creator_intent[creator]
        probability *= np.where(self.season_shopper, .22+1.4*intent_mix, 1.75-1.3*intent_mix)
        stream = sampling.stream(self.seed, "bag-v2-post", day, creator)
        ids = np.flatnonzero(stream.random(base.N) < np.clip(probability, 0, .93))
        owner_row = int(owner == "rival")
        repeated = day-p.last_brief[owner_row, angle, ids] <= 12
        scene_fit = .37 + .94*main[ids] + .40*(self.second_interest[ids] == angle)
        credibility = self.topic_quality[creator, angle]*(1.07 if angle == category else .93)
        quality = (.97*self.creator_skill[creator]*credibility*self.category_return[angle]*scene_fit
                   * (.35+.95*self.retail_demand[week, angle]) * np.where(repeated, .30, 1.))
        if owner == "rival":
            p.rival_memory[ids] += quality
            p.book["rival_fulfilled"] += 1
        else:
            # Independent sample of actual viewers, measured before this post changes memory.
            panel_rng = sampling.stream(self.seed, "bag-v2-post-panel", day, creator)
            sample = panel_rng.choice(ids, min(140, len(ids)), replace=False)
            shopping = (self.enter[sample] <= day+12) & (self.leave[sample] >= day) & (p.bought[sample] == 0)
            intent = panel_rng.random(len(sample)) < (.09 + .70*shopping)
            familiar = panel_rng.random(len(sample)) < (.11 + .76*(p.views[sample] > 0))
            # Only some interviewees click the product details; responses are noisy proxies.
            local_quality = quality[np.searchsorted(ids, sample)]
            detail = panel_rng.random(len(sample)) < np.clip(.035 + .42*(1-np.exp(-local_quality))*shopping, 0, .9)
            p.panels.append(dict(creator=CREATORS[creator], brief=brief, post_day=day, available_day=day+2,
                                 surveyed=len(sample), intending=int(intent.sum()), familiar=int(familiar.sum()),
                                 opened_details=int(detail.sum()), gross_views=len(ids)))
            p.memory[ids] += quality/(1 + .32*p.views[ids])
            p.views[ids] += 1
            p.last_touch[creator, ids] = day
            name = CREATORS[creator]
            p.book.update(gross_views=len(ids), fulfilled=1)
            p.by_creator[name].update(gross_views=len(ids), publications=1)
            p.history[-1][name] += len(ids)
            p.recent["by_creator"][name]["gross_views"] += len(ids)
            p.recent["by_creator"][name]["publications"] += 1
        p.last_brief[owner_row, angle, ids] = day
        return angle, len(ids)

    def _day(self, p, day, book, survey, noise):
        # All newly signed contracts post at least two days later. The retail, cash,
        # attribution and auction clocks can run unchanged before today's publications.
        scheduled = p.posts.pop(day, ())
        super()._day(p, day, book, survey, noise)
        attention = np.zeros(len(BRIEFS))
        for creator, owner, brief in scheduled:
            angle, views = self._publish(p, day, creator, owner, brief)
            attention[angle] += views
        if day <= ROUNDS:
            # Rival buyers see popularity and earlier retail transactions. Actual
            # clearing still requires an unoccupied slot and pre-funded cash.
            p.category_interest = .76*p.category_interest + .24*(.72+np.minimum(4., attention/1800))
            p.momentum = np.clip(.68*p.momentum + .32*p.category_interest, .35, 3.4)

    def _ledger(self, p):
        result = super()._ledger(p)
        panels = p.panels
        if len(panels) != result["fulfilled"] or sum(r["gross_views"] for r in panels) != result["gross_views"]:
            raise RuntimeError("post receipts do not reconcile")
        return result
