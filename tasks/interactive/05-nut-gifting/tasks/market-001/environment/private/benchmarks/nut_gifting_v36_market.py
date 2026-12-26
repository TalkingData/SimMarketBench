"""Contract-backed action space for the seasonal nut shop."""
import numpy as np

from benchmarks import nut_gifting_v35_market as prior
from benchmarks.episode_economic_cycle import market_fingerprint
from benchmarks.nut_gifting_v31_market import LOTS

VERSION = "3.6.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = prior.ROUNDS, prior.OPERATING_DAYS, prior.CLEARING_ROUNDS
InvalidAction = prior.InvalidAction
retail = prior.prior.retail
MAX_JSON_FEN = (1 << 53) - 1


class Session(prior.Session):
    flexible = True

    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported market")
        super().__init__(seed)
        self.price_gap_memory = np.zeros(len(retail.SKU))
        self.definition_hash = market_fingerprint(self, __file__)

    def observe(self):
        view = super().observe()
        view["market"]["assembly_capacity"] = 650
        if "assignment_offer" in view["contract"]:
            offer = view["contract"]["assignment_offer"]
            del offer["max_bid_fen"]
            offer["eligible_lots"] = {str(day): units for day, units in LOTS.items()}
        return view

    def _prices(self, action):
        if "prices_fen" not in action:
            return super()._prices(action)
        prices = action.pop("prices_fen")
        if ("price_band" in action or type(prices) is not dict or prices.keys() - set(retail.SKU)
                or any(type(value) is not int or not 0 <= value <= MAX_JSON_FEN for value in prices.values())):
            raise InvalidAction("invalid prices_fen or simultaneous price_band")
        return tuple(prices.get(sku, price) for sku, price in zip(retail.SKU, retail.PRICE))

    def _shop(self, action, day, market):
        # Compare each product's actual advertised price to its own reference.
        # A high family or gift price cannot hide behind a cheap snack.
        prices = np.asarray(getattr(self, "brand_prices", retail.PRICE))
        gap = np.clip((prices / retail.PRICE - 1) / .24, 0., 3.)
        self.price_gap_memory = .65 * self.price_gap_memory + .35 * gap
        pressure = self.substitute_strength[day - 1] * (.82 * gap + .28 * self.price_gap_memory)
        self.competing_price_pressure = self.comparison_propensity[:, None] * pressure
        if np.any(gap > 0) and self.substitute_strength[day - 1] >= .74:
            self.premium_pressure_days += 1
        return retail.Session._shop(self, action, day, market)

    def step(self, action):
        receipt = super().step(action)
        prices = self._prices(dict(action))
        self.recent["list_prices_fen"] = dict(zip(retail.SKU, prices))
        self.recent["promotion"] = {key: action.get(key, retail.DEFAULT[key])
                                    for key in ("offer", "discount_pct", "audience")}
        return {**receipt, "list_prices_fen": dict(self.recent["list_prices_fen"]),
                "promotion": dict(self.recent["promotion"])}
