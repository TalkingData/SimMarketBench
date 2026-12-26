"""Finite ordinary shelf positions in the channel-risk market."""
from collections import Counter
from dataclasses import replace

import numpy as np

from marketing_sim.adstock import Adstock
from marketing_sim.sampling import stream
from marketing_sim.world import PeriodTerms
from worlds.nanchuang import BRAND, RIVALS, SKU
from worlds.nanchuang_dynamic import ONLINE_CHANNELS, ACTIVE_RIVAL
from worlds import nanchuang_premium as core


class ChannelAccess:
    def __init__(self, seed, provinces, *, restore=False):
        # Category assortment varies across national chains and their regional operations.
        self.organic = {}
        if not restore:
            strength = stream(seed, "ordinary-assortment").lognormal(-.1, 1.45)
            self.organic = {p: min(6., strength * stream(seed, "local-assortment", p).uniform(.65, 1.35))
                            for p in provinces}
        self.invoices = []
        self.reach = Counter()
        self.rival_reach = Counter()
        self.provinces = tuple(provinces)
        self.demos = Adstock(np.zeros(2 * len(provinces)), .72)

    def spend(self, session, opening, available):
        # Use the same budget across provinces. Cash left after inventory and
        # premium reservations bounds the competitor's category placements.
        payments = []
        for province, people in opening["provinces"].items():
            key = province + "/" + ACTIVE_RIVAL
            recent = session._rival_receipt["sold_units"].get(key, 0)
            amount = min(available, people // 500 + recent * 180)
            if amount:
                payments.append((province, ACTIVE_RIVAL, "家电频道服务方", amount))
                available -= amount
        return payments

    def update(self, receipt, payments):
        contacts = Counter()
        for key, count in receipt["media_contacts"].items():
            province, channel = key.split("/")
            if channel not in ("门店体验", "卖场屏", "城市通勤屏"):
                contacts[province] += count
        spend = {province: amount for province, _, _, amount in payments}
        for levels, increments in ((self.reach, contacts), (self.rival_reach, spend)):
            provinces = sorted(levels.keys() | increments.keys())
            stock = Adstock(np.array([levels[p] for p in provinces], dtype=float), .60)
            stock.decay()
            stock.add([increments.get(p, 0) for p in provinces])
            for province, value in zip(provinces, stock.values.tolist()):
                levels[province] = value

    def demonstrations(self, own, rival):
        self.demos.decay()
        self.demos.add(np.array([[receipt["signed_by_channel"].get(p + "/" + core.CHANNEL, 0)
                                  for p in self.provinces] for receipt in (own, rival)], float).ravel())

    def event_terms(self, spec, opening, rival, shifts, draws, terms):
        # An empty or withdrawn counter cannot divert prospective visitors.
        changed = {}
        rules = spec.demand_periods[opening["slot"]].rules
        for row in opening["premium_awards"]:
            p = row["province"]
            if not row["opens_week"] <= opening["week"] <= row["last_week"]:
                continue
            if row["winner"] == BRAND:
                key = p + "/连锁"
                outlet = opening["outlets"][key]
                listed = outlet["listed"] - shifts.get(key, {}).get("withdraw", 0)
                stocked = min(listed, outlet["free_on_hand"])
                scale = min(1., stocked / max(1., outlet["stocking_target"] * .12))
            else:
                stock = rival["stocks"][p + "/" + ACTIVE_RIVAL]["free_units"]
                scale = min(1., stock / max(1., opening["provinces"][p] / 500000))
            if scale > 0:
                for layer in ("城市", "镇"):
                    changed[p, layer] = core.redirect(rules[p, layer], scale * draws[p])
        return replace(terms, demand_rules=PeriodTerms.from_conditions(demand_rules=changed).demand_rules)

    def terms(self, spec, opening):
        """Effective display weights and binding delivery times for this opening."""
        shelf_weights = []
        demos = dict(zip(self.provinces, self.demos.values.reshape(2, -1).T))
        for (province, layer), rule in spec.demand_periods[opening["slot"]].rules.items():
            people = opening["provinces"][province]
            brand_weight = self.organic[province] + min(4., 350 * self.reach[province] / people)
            rival_weight = 1 + min(2., 110 * self.rival_reach[province] / people)
            # Customers who saw a working demonstration may return online.
            own, other = demos[province]
            brand_weight += min(3., 70000 * own / people)
            rival_weight += min(3., 70000 * other / people)
            channels = rule.shelf.channels
            for name in ONLINE_CHANNELS & channels.keys():
                weights = channels[name].weights
                for sku, multiplier in ((SKU, brand_weight), (RIVALS[1].sku, rival_weight)):
                    if multiplier != 1:
                        shelf_weights.append((province, layer, name, sku, weights[sku] * multiplier))
        leads = tuple((stock, row["lead_weeks"]) for stock, row in opening["stocks"].items()
                      if row["lead_weeks"] != spec.supply_products[stock].transfer_lead)
        return PeriodTerms(shelf_weights=tuple(shelf_weights), transfer_leads=leads)

    def collections(self, session, *, period=None):
        from marketing_sim.trade import held_cash
        from worlds.nanchuang import dealer

        if period is None:
            period = session.period
        if not self.invoices:
            return [], [], {}
        cash, trade, _, _ = session.market._opening_trade()
        held = held_cash(trade)
        payments, balances, receipt = [], [], {}
        available = {p: cash[dealer(p)] - held.get(dealer(p), 0) for p in session.provinces}
        for province, due, principal in self.invoices:
            if due > period:
                balances.append((province, due, principal))
                continue
            age = period - due
            # Buyer-specific liquidity regime persists across weekly invoices.
            liquidity = stream(session.seed, "dealer-liquidity", province, due // 8).random()
            fraction = (1 if liquidity > .45 else .35) if age == 0 else (.5 if liquidity > .18 else 0)
            paid = min(available[province], int(principal * fraction))
            available[province] -= paid
            row = receipt.setdefault(province, dict(received_fen=0, written_off_fen=0))
            row["received_fen"] += paid
            if paid:
                payments.append((province, dealer(province), BRAND, paid))
            residue = principal - paid
            if residue and age < 3:
                balances.append((province, due, residue))
            else:
                row["written_off_fen"] += residue
        return payments, balances, receipt
