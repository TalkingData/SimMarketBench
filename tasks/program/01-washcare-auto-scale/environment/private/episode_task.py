"""Recurring recruitment sources and competing claims on finite advertising inventory."""
from dataclasses import replace
from random import Random

from benchmarks import washcare_episode_v58 as previous
from benchmarks.episode_economic_cycle import market_fingerprint
from benchmarks.washcare_episode_v58 import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS, organic_action
from marketing_sim.world import build_world

VERSION = "6.0.0"


class Session(previous.Session):
    world_version = VERSION

    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported washcare version")
        super().__init__(seed, scenario=scenario)
        # Members say whether they need the category. Suitability for this
        # product varies by the recruiting source, independently of the fee.
        self.relevance = {}
        self.directory = set()
        for scene in self.partner_days[0]:
            provider = Random(f"washcare/provider/{seed}/{scene}")
            rng = Random(f"washcare/source/{seed}/{scene}")
            next_members = next_media = 0
            for t, lanes in enumerate(self.partner_days):
                if t == next_members:
                    match = rng.choice((.05, .12, .86, .95, .98))
                    next_members += rng.randint(6, 11)
                    # Consent can come from a subscriber roster or a current
                    # purchase inquiry. A specialist handles more live inquiries.
                    roster = provider.random() < (.18 if scene == "ritual" else .56)
                if roster:
                    self.directory.add((t, scene))
                if t == next_media:
                    interest = rng.uniform(-.35, .90)
                    next_media += rng.randint(4, 9)
                lane = lanes[scene]
                lanes[scene] = replace(lane, fit=.45 * lane.fit + .55 * match)
                self.relevance[t, scene] = interest
        slots = []
        for t, slot in enumerate(self.world_definition.slots):
            pools = tuple(replace(pool, search_probability=None)
                          if pool.channel == "opt_in" and (t, pool.audience) in self.directory
                          else pool for pool in slot.pools)
            slots.append(replace(slot, pools=pools))
        self.rules_revision = f"washcare/{VERSION}/{scenario}"
        self.world_definition = replace(self.world_definition, slots=tuple(slots), rules_revision=self.rules_revision)
        self.world = build_world(self.world_definition, seed=seed)
        self.definition_hash = market_fingerprint(self, __file__)

    def _media_requests(self, plans, thresholds):
        requests = super()._media_requests(plans, thresholds)
        for (brand, wire), level in thresholds.items():
            sku, token, scene, _ = wire.split("/")
            if token.endswith("~opt_in"):
                # The same roster is offered on successive days. Repeat
                # exposures compete for attention across creatives and plans.
                lane = self.partner_days[self.t][scene]
                delivered = sum(row["partner_delivery"][sku]["impressions"] for row in self.rows[-5:])
                fatigue = delivered / self.world_definition.populations[scene]["partner_member"]
                shift = 1.18 * (.76 - lane.fit) + 2.4 * fatigue + .61 * ((self.t, scene) in self.directory)
            else:
                shift = self.relevance[self.t, scene]
            thresholds[brand, wire] = max(.01, level + shift)
        return requests

    def _opening(self):
        # Split the rival's remaining authority across days before bidding
        # on regular media and referrals. The core clears both brands together.
        if self.t + 1 in self.rival_openings:
            return self.rival_openings[self.t + 1]
        offer = super()._opening()
        wallet = self.world.market.report("rival")
        target = min(wallet["budget_remaining"], wallet["balance"]) / (ROUNDS - self.t)
        quotes = self.days[self.t].prices
        regular = sum(r["quantity"]*quotes[r["channel"]][r["scene"]] for r in offer["requests"])
        scale = min(1, .82 * target / max(1, regular))
        for request in offer["requests"]:
            request["quantity"] = int(request["quantity"] * scale)
        share = self.public_history[-1]["sponsored_share_by_scene"] if self.t else {}
        defend = self.rival.kind == "defend"
        lanes = self.partner_days[self.t]
        demand = {s: lane.competing * (1 + (2.5 if defend else -.65)*share.get(s, 0))
                  for s, lane in lanes.items()}
        spend = sum(lane.capacity * lane.unit * demand[s] for s, lane in lanes.items())
        scale = min(1, .40 * target / max(1, spend))
        for s, lane in lanes.items():
            lanes[s] = replace(lane, competing=demand[s] * scale)
        return offer
