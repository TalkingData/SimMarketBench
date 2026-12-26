"""Audience, content and delayed measurement terms for the commuter-bag market."""
import numpy as np

from benchmarks import commute_backpack_market as terms
from marketing_sim.contact_history import ContactHistory, VisitHistory
from marketing_sim.sampling import stream


class BackpackContent:
    def __init__(self, session, path):
        self.s, self.p = session, path
        self.journey = VisitHistory(path.last_search, path.last_visit)
        self.brand = ContactHistory(path.memory, path.views, path.last_touch, path.last_brief[0])
        self.rival = ContactHistory(path.rival_memory, np.zeros_like(path.views),
                                    np.full_like(path.last_touch, -100), path.last_brief[1])
        self.panels_due = {}
        self.published_panels = []

    def panel_report(self, day, creator, brief, ids, quality):
        s, p = self.s, self.p
        rng = stream(s.seed, "bag-v2-post-panel", day, creator)
        sample = rng.choice(ids, min(140, len(ids)), replace=False)
        shopping = (s.enter[sample] <= day + 12) & (s.leave[sample] >= day) & (p.bought[sample] == 0)
        intent = rng.random(len(sample)) < (.09 + .70 * shopping)
        familiar = rng.random(len(sample)) < (.11 + .76 * (self.brand.frequency[sample] > 0))
        strength = quality[np.searchsorted(ids, sample)]
        opened = rng.random(len(sample)) < np.clip(.035 + .42 * (1 - np.exp(-strength)) * shopping, 0, .9)
        return dict(creator=terms.CREATORS[creator], brief=brief, post_day=day, available_day=day+2,
                   surveyed=len(sample), intending=int(intent.sum()), familiar=int(familiar.sum()),
                   opened_details=int(opened.sum()), gross_views=len(ids))

    def delivery(self, day, creator, angle, history):
        s = self.s
        week = (day - 1) // 7
        main = s.group == angle
        affinity = .32 + .78 * main + .38 * (s.second_interest == angle)
        affinity *= .55 + s.feed_interest[angle]
        delivery = s.topic_buzz[week, angle] * s.sponsored_reach[week, angle]
        probability = (.34 * s.followers[creator] + (s.fan_counts[creator] / terms.N) * .62 * affinity) * delivery
        mix = s.creator_intent[creator]
        probability *= np.where(s.season_shopper, .22 + 1.4 * mix, 1.75 - 1.3 * mix)
        ids = history.audience(np.clip(probability, 0, .93), stream(s.seed, "bag-v2-post", day, creator))
        repeated = history.recent_topic(day, angle, ids, lookback=12)
        fit = .37 + .94 * main[ids] + .40 * (s.second_interest[ids] == angle)
        credibility = s.topic_quality[creator, angle] * (1.07 if angle == terms.CATEGORY[creator] else .93)
        quality = (.97 * s.creator_skill[creator] * credibility * s.category_return[angle] * fit
                   * (.35 + .95 * s.retail_demand[week, angle]) * np.where(repeated, .30, 1.))
        return dict(buyers=ids, quality=quality)

    def publish(self, day, creator, owner, brief):
        s, p = self.s, self.p
        angle = terms.BRIEFS.index(brief)
        history = self.brand if owner == "brand" else self.rival
        delivery = s.array_conditions(p, f"post/{creator}/{owner}/{brief}",
                                      lambda: self.delivery(day, creator, angle, history))
        ids, quality = delivery["buyers"], delivery["quality"]
        if owner == "brand":
            # The panel observes familiarity before the new exposure changes recall.
            row = s.condition(p, f"panel/{creator}", lambda: self.panel_report(day, creator, brief, ids, quality))
            p.panels.append(row)
            self.panels_due.setdefault(day + 2, []).append(row)
            history.record(day, creator, angle, ids, quality, fatigue=.32)
            name = terms.CREATORS[creator]
            p.book.update(gross_views=len(ids), fulfilled=1)
            p.by_creator[name].update(gross_views=len(ids), publications=1)
            p.history[-1][name] += len(ids)
            p.recent["by_creator"][name]["gross_views"] += len(ids)
            p.recent["by_creator"][name]["publications"] += 1
            event = p.events.get((creator, day))
            if event is not None:
                event["viewers"] = np.zeros(terms.N, dtype=bool)
                event["viewers"][ids] = True
                p.book["presale_published"] += 1
        else:
            history.record(day, creator, angle, ids, quality)
            p.book["rival_fulfilled"] += 1
        return angle, len(ids)

    def panels_at_open(self, day):
        records = (*self.published_panels, *self.panels_due.get(day, ()))
        return [row.copy() for row in records if day - 14 < row["available_day"] <= day]
