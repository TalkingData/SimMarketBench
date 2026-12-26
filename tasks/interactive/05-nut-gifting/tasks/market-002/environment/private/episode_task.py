"""Seasonal shop with competing forward releases, dated spot supply and repeat customers."""
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import nut_gifting_v38_market as prior
from benchmarks.nut_gifting_v2_market import N, SKU, PRICE, HOLIDAY, RAW_IN
from benchmarks.nut_gifting_v38_market import CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, ROUNDS
from marketing_sim.adstock import Adstock
from marketing_sim.sampling import stream
from marketing_sim.world import build_world

VERSION = "4.0.0"


class OperatingRules(prior.OperatingRules):
    repeat_customers = True

    def __init__(self, seed):
        super().__init__(seed)
        self.kept = np.zeros(N, dtype=bool)
        self.loyalty = Adstock(np.zeros(N), .963)
        self.rival_loyalty = Adstock(np.zeros(N), .963)

    def origin(self):
        # Harvest and collection conditions persist across nearby consignments.
        # The processor's cash offer and the regional spot exchange are separate.
        rng = stream(self.seed, "nut-origin-v4")
        harvest = rng.uniform(.69, 1.32)
        weekly = harvest * rng.uniform(.66, 1.40, 5)
        panel = np.maximum(0, np.rint(weekly * 100 + rng.normal(0, 17, 5))).astype(int)
        flow = np.repeat(weekly, 7) * rng.uniform(.84, 1.14, ROUNDS)
        lots = np.rint(self.lots[:ROUNDS, 0] * .67 * flow).astype(int)
        # Sort and packing costs are shared with the seasonal contract. An
        # independent spot harvest can still deliver a discount or a premium.
        costs = self.floors[:ROUNDS, 0] * self.contract_price / (self.contract_price - 390)
        prices = np.maximum(1, np.rint((.57 * costs + .43 * self.contract_price) / np.sqrt(flow))).astype(int)
        leads = np.clip(np.rint(2.8 + 1.35 * (1 - flow) + rng.uniform(-.9, 1.3, ROUNDS)
                               + (lots < 650) * 1.45), 2, 6).astype(int)
        # Rival has a separate estimate of avoidable cost. High expected
        # turnover and poor spot availability make it less inclined to release.
        # The rival samples its own customers before committing a batch.
        # Near-term household orders and later gifting needs are different signals.
        sample = rng.choice(N, 480, replace=False)
        home = np.count_nonzero(self.routine[sample] <= 22)
        gift = np.count_nonzero(self.gift_date[sample] < HOLIDAY)
        cover = min(.83, (home + 1.4 * gift) / 350)
        proposal = {str(d): round(q * (1 - cover)) for d, q in self.rival_proposal.items()}
        slack = sum(proposal.values()) / 10500
        avoidable = self.contract_price - self.recovery_price
        bid = max(self.bid_floor, round(avoidable * slack * rng.uniform(.018, .105) * harvest))
        interest = min(3, max(0, round(sum(proposal.values()) / 5400 + rng.uniform(-.65, .65))))
        return dict(panel={str(1 + 7*i): int(v) for i, v in enumerate(panel)}, leads=leads.tolist(),
                    prices=prices.tolist(), lots=lots.tolist(), rival_bid=bid, proposal=proposal, interest=interest)

    def initialize_calendar(self, conditions):
        terms = conditions.get("origin", self.origin)
        self.origin_panel, self.raw_leads = terms["panel"], terms["leads"]
        self.lots[:ROUNDS, 0], self.floors[:ROUNDS, 0] = terms["lots"], terms["prices"]
        self.rival_bid = terms["rival_bid"]
        self.market_pressure = terms["interest"]
        self.rival_proposal = {int(d): q for d, q in terms["proposal"].items()}
        self.rival_requested = sum(self.rival_proposal.values())
        self.rival_cover_days += 3
        assert self.flat_fee + self.rival_bid * self.rival_requested <= self.rival_cash

    def _market(self, day):
        market = super()._market(day)
        if day == 1:
            market["origin_panel"] = dict(self.origin_panel)
        if day <= ROUNDS:
            market["exchange"]["raw"]["due_day"] = day + self.raw_leads[day - 1]
        return market

    def prepare_bids(self, rows, day):
        raw = rows["raw"]
        due = raw["due"] = day + self.raw_leads[day - 1]
        upcoming = sum(q - self.rival_assigned[d] - self.trades.get(d, {}).get("rival_units", 0)
                       for d, q in RAW_IN.items() if day < d <= due)
        arriving = sum(pair[1]["raw"] for d, pair in self.delivery_book.items() if d <= due)
        need = (due - day + 3) * self.rival_raw_sales - self.rival_raw - arriving - upcoming
        if day < HOLIDAY:
            need += min(5 * self.rival_shell, 4 * self._future_gift(day))
        raw["rival_units"] = max(0, round(need))
        if need > 0:
            raw["rival_bid"] = round(min(raw["floor"] * self.willingness[day-1, 0] +
                                         120 * min(3, need / max(1, raw["units"])), self.contract_price * 1.34))
        # Fund the rival's own basket before seeing the brand's priorities.
        funds = self.rival_cash
        for row in rows.values():
            price = row["rival_bid"]
            row["rival_units"] = min(row["rival_units"], row["units"], funds // price) if price >= row["floor"] else 0
            funds -= row["rival_units"] * price

    @staticmethod
    def saving(sku, prices, promotion):
        i = SKU.index(sku)
        net = prices[i] * (100 - promotion["discount_pct"]) // 100
        return max(0, (PRICE[i] - net) * 100 / PRICE[i])

    def public_prices(self, action, prices):
        public = list(prices)
        for sku, promo in self._active_promotions(action).items():
            if promo["audience"] == "all":
                i = SKU.index(sku)
                public[i] = public[i] * (100 - promo["discount_pct"]) // 100
        return public

    def store_preference(self, ids, prices, strength):
        delta = prices - PRICE
        gap = np.clip(delta / PRICE / .24, 0., 3.)
        comparison = strength * self.comparison_propensity[ids, None]
        # Households compare eligible offers; a nominal markdown cannot
        # create a discount on a price that still exceeds the shelf price.
        return (1.45 * self.loyalty.values[ids, None] - .00065 * self.sensitivity[ids, None] * delta
                - comparison * (.82 * gap + .58 * self.price_gap_memory))

    def counter_offer(self, action, day):
        if day % 3:
            return self.rival_offer, self.rival_depth
        # Respond to public prices and own sell-through subject to stock and
        # the remaining promotion wallet. Coupons are funded on real orders.
        gap = np.asarray(self.public_prices(action, self.brand_prices)) / PRICE - 1
        stocked = np.minimum(1., self.rival_raw / np.array([900, 2200, 3000]))
        stocked[2] *= min(1., self.rival_shell / 300) if day + 1 < HOLIDAY else 0
        pressure = (.35 + np.clip(gap, -.25, .4) * 2 + self.rival_filled / 350) * stocked
        k = int(np.argmax(pressure))
        depth = min(25, max(0, round(16 * pressure[k] * self.rival_response)),
                    self.rival_budget * 100 // (PRICE[k] * 650))
        return (SKU[k], depth) if depth else ("none", 0)

    def write_receipt(self, day, sold):
        super().write_receipt(day, sold)
        self.recent["returning_orders"] = self.returning_orders

    def end_day(self, day):
        super().end_day(day)
        self.loyalty.decay()
        self.rival_loyalty.decay()


@lru_cache(maxsize=1)
def definition():
    base = prior.definition()
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported seasonal shop version")
        self.world = build_world(definition(), seed=seed, checkpoint=checkpoint, calendar_factory=OperatingRules)
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()
