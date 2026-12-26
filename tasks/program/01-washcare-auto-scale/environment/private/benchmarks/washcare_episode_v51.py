"""Estimate acquisition increment in a category with existing shortlists and competing preferences."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from benchmarks import washcare_episode_v4 as v4
from marketing_sim.sampling import stream

VERSION = "5.1.0"
ROUNDS, CLEARING_ROUNDS = v4.ROUNDS, v4.CLEARING_ROUNDS
TOTAL_BUDGET_FEN, DAILY_CAP_FEN = v4.TOTAL_BUDGET_FEN, v4.DAILY_CAP_FEN
InvalidAction = v4.InvalidAction


def organic_action():
    return dict(campaigns=[], promotion=None, refresh=None, research=None)


class ConsumerMarket(v4.Session):
    """Each scene has unaided brand shoppers, shoppers intent on substitutes, and open demand."""
    def __init__(self, seed):
        super().__init__(seed)
        rng = stream(seed, "washcare-v51-entry-mix")
        market = rng.dirichlet([.75, .85, .85])
        self.entry_mix = {}
        for scene in v4.v1.SCENES:
            local = .77*market + .23*rng.dirichlet([.75, .85, .85])
            current = local
            for week in range(4):
                current = .70*local + .10*current + .20*rng.dirichlet([.65,.65,.65])
                self.entry_mix[week, scene] = current
        self.definition_hash = sha256(bytes.fromhex(self.definition_hash) + Path(__file__).read_bytes()).hexdigest()

    def observe(self):
        observation = super().observe()
        panels = {}
        for scene in v4.v1.SCENES:
            # Entrance interviews ask for preference before today's placements; respondents
            # occasionally choose an adjacent/indeterminate answer. Equal calls reuse a sample.
            mix = self.entry_mix[self.t//7, scene]
            counts = stream(self.seed, "washcare-v51-entry-interview", self.t, scene).multinomial(
                40, .84*mix + .16/3)
            panels[scene] = dict(sample=40, brand_shortlisted=int(counts[0]),
                                 other_preferred=int(counts[1]), comparing=int(counts[2]))
        observation["entry_interviews"] = panels
        return observation

    def _advance(self, requests, quotes, action, *, thresholds=None, shopping=None):
        if self.t < ROUNDS:
            rules = {}
            for (scene, layer), rule in shopping.rules.items():
                if layer == "existing":
                    rules[scene, layer] = rule
                    continue
                brand, rival, comparing = self.entry_mix[self.t//7, scene]
                base_recall = dict(rule.shelf.brand_recall)
                # Unaided consideration of the brand includes new-to-brand shoppers.
                # A shopper already committed to a substitute sees and can process our ad
                # but the receipt does not add our brand to that shopper's shortlist.
                base_recall["wash"] = float(brand)
                base_recall["rival"] += (1 - base_recall["rival"])*float(rival)
                susceptible = float(comparing / (1 - brand))
                recall = tuple(strength*susceptible for strength in rule.recall)
                shelf = replace(rule.shelf, brand_recall=base_recall)
                rules[scene,layer] = replace(rule, shelf=shelf, recall=recall)
            shopping = replace(shopping, rules=rules)
        return super()._advance(requests, quotes, action, thresholds=thresholds, shopping=shopping)


class Session(ConsumerMarket):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported washcare version")
        super().__init__(seed)
        self.paired_result = None

    def finish(self):
        if self.paired_result is None:
            actual = super().finish()
            natural = ConsumerMarket(self.seed)
            if natural.definition_hash != self.definition_hash:
                raise RuntimeError("mismatched organic market definition")
            for _ in range(ROUNDS):
                natural.step(organic_action())
            organic = natural.finish()
            if organic["reconciliation"]["marketing_spend_fen"]:
                raise RuntimeError("organic market incurred marketing costs")
            self.paired_result = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS,
                                      closing_day=ROUNDS + CLEARING_ROUNDS,
                                      operating_gain_fen=actual["operating_gain_fen"]-organic["operating_gain_fen"],
                                      actual=actual, organic=organic)
        return deepcopy(self.paired_result)
