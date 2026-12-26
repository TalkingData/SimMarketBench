"""Private competitor for washcare v3: own receipts, public history and realized reach.

The second brand has a separate marginal memory distribution. It is updated
from the shared market's actual deliveries, then affects next-day shelf recall.
This is not a joint identity-level multibrand consumer model.
"""
from collections import Counter
from copy import deepcopy
from math import tanh
import random

from marketing_sim.audience import advance_with_memory
from marketing_sim.memory import by_layer, initialize


SCENES = ("care", "portable", "ritual")
CHANNELS = ("feed", "intent")
MARKET_SCALE = 900
DAILY_AUTHORITY_FEN = 35_000_000
SKU_SCENE = {"basic": "care", "travel": "portable", "premium": "ritual"}


class Rival:
    def __init__(self, seed, populations):
        self.seed = seed
        rng = random.Random(f"washcare-v4-rival-{seed}")
        self.kind = rng.choice(("defend", "harvest"))
        self.base_volume = rng.randint(260, 420) * MARKET_SCALE
        self.home_scene = rng.choice(SCENES)
        self.cash_caution = rng.uniform(.75, 1.15)
        self.normal_price = rng.randint(5450, 6250)
        self.price_response = rng.uniform(.65, 1.20)
        self.cohorts = {(scene, layer): {(0, 0, 0): count}
                        for scene, layers in populations.items() for layer, count in layers.items()}
        self.memory = initialize(self.cohorts)
        self.history = []
        self.matured = []
        self._opening = {}
        self.last_day = 0

    def opening(self, day, public_history, budget_remaining, price_by_channel, stock, cash):
        if day in self._opening:
            return deepcopy(self._opening[day])
        if day != self.last_day + 1:
            raise ValueError("competitor decisions require consecutive days")
        if any(row["day"] >= day for row in public_history):
            raise ValueError("competitor cannot read current or future public actions")
        previous = public_history[-1] if public_history else {}
        share = previous.get("sponsored_share_by_scene", {})
        discounts = dict(previous.get("promotion", {}))
        for commitment in previous.get("announced_promotions", []):
            if commitment["from_day"] <= day <= commitment["through_day"]:
                discounts[commitment["sku"]] = commitment["discount_bps"]
        latest = self.matured[-3:]
        gains = {s: sum(row[s]["contribution_fen"] for row in latest) for s in SCENES}
        spend = {s: sum(row[s]["ad_spend_fen"] for row in latest) for s in SCENES}
        efficiency = {s: tanh(gains[s] / max(6000. * MARKET_SCALE, spend[s] * 2)) if latest else 0.
                      for s in SCENES}
        # Types share an initial public price. Different private objectives only
        # become inferable through subsequent public choices and imperfect outcomes.
        if not self.history:
            price = 5590
        elif self.kind == "defend":
            pressure = max(share.values(), default=0.)
            active_cut = max(discounts.values(), default=0) / 10000
            price = max(4390, min(6390, round(self.normal_price - self.price_response*(950*pressure + 1000*active_cut)
                                             + 110*tanh(sum(gains.values())/(160000 * MARKET_SCALE)))))
        else:
            # Margin preservation and competition tolerance are distinct from
            # a share defender's retaliation. Price does not encode all media choices.
            price = max(4990, min(6690, round(self.normal_price + 400*tanh(sum(gains.values())/(160000 * MARKET_SCALE))
                                             - 180*self.price_response*max(share.values(), default=0.))))
        # Forecast only from this merchant's actually signed units. Its remaining
        # inventory and wallet are private; it cannot use the buyer's current action.
        remaining_days = 29-day
        previous_units = [sum(stage["units"] for stage in r["sales"].values()) for r in self.history[-5:]]
        rate = sum(previous_units)/len(previous_units) if previous_units else 210_000.
        coverage = stock / max(1., rate * remaining_days)
        inventory_tight = max(-1., min(1., 1.-coverage))
        if self.history:
            price = max(4290, min(6790, price + round(510*inventory_tight)))
        weights = {}
        for scene in SCENES:
            competition = share.get(scene, 0.)
            home = .6 if scene == self.home_scene else 0.
            if self.kind == "defend":
                importance = 1 + home + 2.2*competition + .25*efficiency[scene]
                intent_share = .30 + .12*competition
            else:
                importance = max(.2, 1 + home + .8*efficiency[scene] - .65*competition)
                intent_share = .62 if efficiency[scene] >= 0 else .40
            weights[scene, "feed"] = importance*(1-intent_share)
            weights[scene, "intent"] = importance*intent_share
        activity = sum(share.values()) / len(SCENES)
        volume = self.base_volume * (1 + 1.15*activity if self.kind == "defend"
                                    else self.cash_caution*(1 + .35*sum(efficiency.values())/3))
        # An operating authority is bounded by remaining cash earmarked for ads.
        limit = min(budget_remaining, cash, DAILY_AUTHORITY_FEN)
        pace = budget_remaining / max(1, 400_000_000*remaining_days/28)
        volume *= min(1.30, max(.10, pace)) * min(1.25, max(.05, coverage))
        if not stock:
            volume = 0
        requests = []
        for (scene, channel), weight in sorted(weights.items()):
            quantity = max(0, round(volume*weight/sum(weights.values())))
            price_per_contact = price_by_channel[channel][scene]
            quantity = min(quantity, limit // price_per_contact)
            if quantity:
                requests.append(dict(scene=scene, channel=channel, quantity=quantity,
                                     creative="value" if self.kind == "defend" else "care"))
                limit -= quantity*price_per_contact
        public_activity = {}
        for scene in SCENES:
            delivered = (self.history[-1]["delivery_by_scene"].get(scene, 0) if self.history else 0)
            public_activity[scene] = "quiet" if delivered < 60 * MARKET_SCALE else "active" if delivered < 160 * MARKET_SCALE else "heavy"
        result = dict(price_fen=price, requests=requests, public_activity=public_activity)
        self._opening[day] = deepcopy(result)
        return result

    def record(self, day, deliveries, own_sales_by_scene, own_matured_by_scene):
        if day != self.last_day + 1:
            raise ValueError("competitor receipts require consecutive days")
        realized = Counter()
        own_delivery = Counter()
        for event in deliveries:
            channel = "feed" if event["channel"] in ("feed_core","feed_open") else event["channel"]
            key = (event["audience"], event["layer"], channel, event["actor"],
                   event.get("brand", event["actor"]), event["creative"], event.get("duration", 1.))
            realized[key] += event["delivered"]
            if event["actor"] == "rival":
                own_delivery[event["audience"]] += event["delivered"]
        thresholds = {("rival", event["creative"]): .55 if event["creative"] == "value" else .45
                      for event in deliveries if event["actor"] == "rival"}
        cohorts, processed, memory, _ = advance_with_memory(
            self.cohorts, realized, memory=self.memory, half_life_days=4., elapsed_days=1.,
            seed=self.seed, slot_id=f"rival-memory-{day}", delta=1., decay=.60,
            tracked_brand="rival", marked_channels=CHANNELS, scale=.25,
            thresholds=thresholds, sensitivities={"feed": .12, "intent": .07})
        self.cohorts, self.memory = cohorts, memory
        if own_matured_by_scene is not None:
            self.matured.append(deepcopy(own_matured_by_scene))
        self.history.append(dict(day=day, sales=deepcopy(own_sales_by_scene),
                                 matured=deepcopy(own_matured_by_scene),
                                 delivery_by_scene=dict(own_delivery), processed=sum(processed.values())))
        self.last_day = day

    def recall(self):
        result = {}
        for layer, (unknown, weak, strong) in by_layer(self.memory).items():
            # Only surviving, actually processed contacts create this stock.
            result[layer] = (.65*weak + .96*strong) / max(1, unknown+weak+strong)
        return result
