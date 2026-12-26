"""Renters' checkout terms, physical stock and dated first-party sales."""
from collections.abc import Mapping

import numpy as np

from benchmarks import rental_cleaning_market as terms
from marketing_sim import retail_orders, supply


PRODUCT = "cleaner"
PRODUCTS = {PRODUCT: supply.SupplySKU("warehouse")}


class DueRefunds(Mapping):
    """Project each order day's refund count from the unsettled retail lots."""
    def __init__(self, sales):
        self.sales = sales

    def __iter__(self):
        return iter(self.sales.due)

    def __len__(self):
        return len(self.sales.due)

    def __getitem__(self, day):
        if day not in self.sales.due:
            raise KeyError(day)
        return sum(int(self.sales.pending[ref].returned.sum()) for ref in self.sales.due[day])


class RentalCommerce:
    def __init__(self, path):
        self.path = path
        self.sales = retail_orders.RetailSales()
        self.orders_due = self.sales.due
        path.due = DueRefunds(self.sales)
        self.state = supply.SupplyState(
            {"warehouse": 0}, {PRODUCT: 0}, {PRODUCT: path.stock},
            transit=((15, PRODUCT, terms.INBOUND),), next_period=1)
        self.total_stock = path.stock + terms.INBOUND
        self.plan = supply.SupplyPeriod({PRODUCT: self.total_stock})
        self.prepared = None

    def mature(self, day, reference):
        self.sales.settle(day, reference)
        self.path.returns = self.sales.returns

    def open_day(self, day):
        self.prepared = supply.prepare_supply(self.state, PRODUCTS, self.plan, period=day)
        self.path.stock = self.prepared.on_hand[PRODUCT]

    def sell(self, session, day):
        p = self.path
        if day > terms.SALES_DAYS:
            self.state, _ = supply.settle_supply(self.prepared, intents={})
            self.prepared = None
            return [0] * len(terms.SCENES)

        name = "actual" if p is session.actual else "organic"
        row = session.condition(f"{name}/retail_requests", lambda: self.requests(session, day))
        scenes, positions, order = (np.asarray(row[k], dtype=int) for k in ("scenes", "positions", "order"))
        returned = np.asarray(row["returned"], dtype=bool)
        p.substitute_orders += row["rivals"]
        indices = np.arange(len(order))
        rank = np.empty_like(indices)
        rank[order] = indices
        self.state, report, filled = retail_orders.fulfill_unit_orders(
            self.prepared, {PRODUCT: indices}, rank)
        self.prepared = None
        sold = filled[PRODUCT]
        p.lost_stock += report["skus"][PRODUCT]["inventory_shortfall"]
        p.stock = self.state.on_hand[PRODUCT]
        buyers = ((day - 1) * len(terms.SCENES) + scenes[sold]) * session.buyers.shape[-1] + positions[sold]
        due = day + 7
        self.sales.dispatch(buyers, returned[sold], due=due, unit_price=terms.UNIT_PRICE,
                            unit_cost=terms.FORWARD, unit_fee=0, return_cost=terms.REVERSAL)
        # A day without any dispatch still has a zero-refund cohort report.
        self.orders_due.setdefault(due, [])
        p.orders = self.sales.units
        return np.bincount(scenes[sold], minlength=len(terms.SCENES)).tolist()

    def requests(self, session, day):
        p = self.path
        substitute = np.clip(1 + (699 - session.price[day]) / 180, .48, 2.7) + .48 * p.copies
        brand = .51 + .034 * np.log1p(3.9 * p.memory) + .014 * np.minimum(p.memory, 2.7)
        total = 11 + brand + substitute
        brand_share = brand / total
        substitute_cutoff = brand_share + substitute / total
        risk = .09 + np.minimum(.38, .24 * p.mismatch) + .035 * (np.arange(len(terms.SCENES)) == 1)

        # Each day's cohort receives one common draw on both paths. The shelf's
        # intervals are brand, substitute, then leaving without an order.
        choices, priority, reversals = session.buyers[day].transpose(1, 0, 2)
        eligible = np.arange(choices.shape[1]) < session.cohorts[day, :, None]
        wants_brand = choices < brand_share[:, None]
        rivals = int(np.count_nonzero(eligible & ~wants_brand & (choices < substitute_cutoff[:, None])))
        scenes, positions = np.nonzero(eligible & wants_brand)
        returned = reversals[scenes, positions] < risk[scenes]
        # Tied priority draws clear in scene order, then non-refunds first.
        order = np.lexsort((returned, scenes, priority[scenes, positions]))
        return dict(rivals=rivals, scenes=scenes.tolist(), positions=positions.tolist(),
                    returned=returned.tolist(), order=order.tolist())

    def ledger(self):
        p, sales = self.path, self.sales
        if (self.prepared is not None or self.state.transit or self.orders_due or sales.pending
                or self.state.next_period != terms.ROUNDS + terms.CLEARING_ROUNDS + 1
                or self.state.on_hand[PRODUCT] + sales.units != self.total_stock
                or sales.retained + sales.returns != sales.units
                or (p.orders, p.returns, p.stock) != (sales.units, sales.returns, self.state.on_hand[PRODUCT])):
            raise RuntimeError("unsettled rental retail obligations")
        goods = terms.UNIT_COST * sales.retained
        return dict(orders=sales.units, returns=sales.returns, kept=sales.retained, stock=p.stock,
                    gross_yuan=terms.UNIT_PRICE * sales.units, refund_yuan=terms.UNIT_PRICE * sales.returns,
                    goods_yuan=goods, forward_yuan=sales.fulfillment_cost, reverse_yuan=sales.reverse_cost,
                    media_yuan=p.media, production_yuan=p.production, research_yuan=p.research,
                    substitute_orders=p.substitute_orders, rival_media_yuan=p.rival_spend,
                    stockout_orders=p.lost_stock, contribution_yuan=sales.revenue - goods - sales.fulfillment_cost
                    - sales.reverse_cost - p.media - p.production - p.research)
