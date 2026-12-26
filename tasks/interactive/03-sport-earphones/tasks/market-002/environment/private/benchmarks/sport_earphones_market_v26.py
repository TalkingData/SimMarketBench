"""Daily channel authorizations, audience preferences, and store coupons."""
from copy import deepcopy

from benchmarks import sport_earphones_market_v25 as prior
from benchmarks.episode_economic_cycle import market_fingerprint
from benchmarks.sport_earphones_market_v21 import BUDGET, CHANNELS, INBOUND, ORGANIC, SEGMENTS, STOCK

VERSION = "2.6.0"
ROUNDS, CLEARING_ROUNDS, OPERATING_DAYS = prior.ROUNDS, prior.CLEARING_ROUNDS, prior.OPERATING_DAYS
InvalidAction = prior.InvalidAction


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported sport-earphone launch version")
        super().__init__(seed, scenario=scenario)
        self.definition_hash = market_fingerprint(self, __file__)

    def validate(self, action):
        if not isinstance(action, dict):
            raise InvalidAction("action must be a JSON object")
        if not action:
            return deepcopy(ORGANIC)

        required = {"spend_fen", "focus", "landing", "coupon_yuan"}
        optional = {"channel_focus", "max_touch_bid_fen", "study"}
        if not required <= action.keys() or action.keys() - required - optional:
            raise InvalidAction("expected a complete campaign plan")
        budget = action["spend_fen"]
        if (type(budget) is not dict or set(budget) != set(CHANNELS)
                or any(type(value) is not int or value < 0 for value in budget.values())):
            raise InvalidAction("expected three nonnegative integer authorizations in fen")

        focus = action.get("channel_focus", {})
        if (type(focus) is not dict or set(focus) - set(CHANNELS)
                or any(segment not in SEGMENTS for segment in focus.values())):
            raise InvalidAction("expected channel audience preferences")
        bids = action.get("max_touch_bid_fen", {})
        if (type(bids) is not dict or set(bids) - set(CHANNELS)
                or any(type(value) is not int or value < 0 for value in bids.values())):
            raise InvalidAction("expected nonnegative integer bids in fen per touch")
        study = action.get("study", "none")
        coupon = action["coupon_yuan"]
        if (action["focus"] not in SEGMENTS or action["landing"] not in ("fit", "proof", "deal")
                or type(coupon) is not int or not 0 <= coupon <= 699
                or study not in ("none", *CHANNELS)):
            raise InvalidAction("unknown audience, landing or study, or coupon above list price")
        return {**action, "study": study}

    def _deliver(self, brand, action, day, ids, noise, competition):
        bids = action.get("max_touch_bid_fen", {})
        # No single placement can cost more than the entire campaign wallet.
        limits = {channel: min(bids.get(channel, BUDGET), BUDGET) for channel in CHANNELS}
        return super()._deliver(brand, {**action, "max_touch_bid_fen": limits}, day, ids, noise, competition)

    def _study(self, brand, action, day):
        channel = action["study"]
        focus = action.get("channel_focus", {}).get(channel, action["focus"])
        super()._study(brand, {**action, "focus": focus}, day)

    @staticmethod
    def _coupon_effects(coupon_yuan):
        discount = min(coupon_yuan / 80, 1.)
        return .57 + .43 * discount, .035 * discount

    def step(self, action):
        receipt = super().step(action)
        receipt["coupon_yuan"] = action.get("coupon_yuan", 0)
        for channel, row in receipt["by_channel"].items():
            row["authorized_fen"] = action.get("spend_fen", {}).get(channel, 0)
            row["max_touch_bid_fen"] = action.get("max_touch_bid_fen", {}).get(channel)
            row["focus"] = action.get("channel_focus", {}).get(channel, action.get("focus"))
        self.recent = deepcopy(receipt)
        return receipt
