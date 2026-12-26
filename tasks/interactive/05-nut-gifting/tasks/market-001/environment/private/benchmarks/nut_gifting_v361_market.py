"""Independent SKU promotions and procurement priorities for the nut shop."""
from copy import deepcopy

from benchmarks import nut_gifting_v36_market as prior
from benchmarks.episode_economic_cycle import market_fingerprint


VERSION = "3.6.1"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = prior.ROUNDS, prior.OPERATING_DAYS, prior.CLEARING_ROUNDS
InvalidAction = prior.InvalidAction
retail = prior.retail


def validate_promotions(promotions):
    if type(promotions) is not dict or promotions.keys() - set(retail.SKU):
        raise InvalidAction("promotions must be keyed by product")
    for sku, row in promotions.items():
        if (type(row) is not dict or row.keys() - {"discount_pct", "audience"}
                or type(row.get("discount_pct")) is not int or not 1 <= row["discount_pct"] <= 100
                or row.get("audience", "all") not in ("all", *retail.SKU)):
            raise InvalidAction(f"promotions.{sku} 仅可填写 discount_pct（1–100 的整数）"
                                f"和 audience（all 或 {retail.SKU} 中的商品）")
    return {sku: {"audience": "all", **row} for sku, row in promotions.items()}


class Session(prior.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported market")
        super().__init__(seed)
        self.explicit_promotions = None
        self.reserve_order = retail.RESOURCES
        self.tail = None
        self.tail_sales = []
        self.definition_hash = market_fingerprint(self, __file__)

    def _active_promotions(self, action):
        if self.explicit_promotions is not None:
            return self.explicit_promotions
        return super()._active_promotions(action)

    def step(self, action):
        if type(action) is not dict:
            raise InvalidAction("expected an action object")
        submission = dict(action)
        order = submission.pop("reserve_priority", [])
        if (type(order) is not list or any(resource not in retail.RESOURCES for resource in order)
                or len(set(order)) != len(order)):
            raise InvalidAction("reserve_priority must list distinct resource names")
        if "promotions" in submission:
            if submission.keys() & {"offer", "discount_pct", "audience"}:
                raise InvalidAction("use either promotions or the single-offer fields")
            promotions = validate_promotions(submission.pop("promotions"))
        else:
            promotions = None
        tail = None
        if "postseason" in submission:
            plan = submission.pop("postseason")
            if self.day != ROUNDS - 1 or type(plan) is not dict or plan.keys() - {"prices_fen", "promotions"}:
                raise InvalidAction("postseason is a price and promotion plan submitted on day 35")
            prices = self._prices({key: value for key, value in plan.items() if key == "prices_fen"})
            tail = prices, validate_promotions(plan.get("promotions", {}))
        self.explicit_promotions = promotions
        self.reserve_order = (*order, *(name for name in retail.RESOURCES if name not in order))
        try:
            super().step(submission)
            applied = self._active_promotions({**retail.DEFAULT, **submission})
        finally:
            self.explicit_promotions = None
            self.reserve_order = retail.RESOURCES
        if tail is not None:
            self.tail = tail
        self.recent["promotions"] = deepcopy(applied)
        return deepcopy(self.recent)

    def _advance(self, action, day):
        if self.tail is None or not ROUNDS < day <= retail.SHOP_END:
            super()._advance(action, day)
            return
        self.brand_prices, self.explicit_promotions = self.tail
        starting_gross = self.book["gross_fen"]
        try:
            super()._advance(action, day)
            self.tail_sales.append(dict(day=day, list_prices_fen=dict(zip(retail.SKU, self.brand_prices)),
                                        promotions=deepcopy(self.explicit_promotions),
                                        gross_fen=self.book["gross_fen"]-starting_gross))
        finally:
            self.brand_prices = retail.PRICE
            self.explicit_promotions = None

    def finish(self):
        result = super().finish()
        result["ledger"]["postseason_sales"] = deepcopy(self.tail_sales)
        return result
