"""Accept the advertised no-new-action submission in the cleaning market."""
from hashlib import sha256
from pathlib import Path

from benchmarks import cleaning_market_v35 as prior
from benchmarks.cleaning_market_v35 import (
    CHANNELS,
    CLEARING_DAYS,
    CLEARING_ROUNDS,
    InvalidAction,
    OPERATING_DAYS,
    PRICE,
    REGIONS,
    ROUNDS,
)

VERSION = "3.6.0"


class Session(prior.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported cleaning version")
        super().__init__(seed)
        self.definition_hash = sha256(
            Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)
        ).hexdigest()

    def _empty_action(self):
        previous = self.last if self.t else {}
        plans = {}
        for region in REGIONS:
            settings = previous.get(region, {})
            plans[region] = dict(
                budget=dict.fromkeys(CHANNELS, 0),
                service=settings.get("service", "ac"),
                quote=settings.get("quote", 10000),
                voucher_quote=settings.get("voucher_quote", 10000),
                valid_days=settings.get("valid_days", 14),
                cap=0,
                early=settings.get("early", 0),
                pay=settings.get("pay", 0),
                staff=[0, 0, 0] if self.day % 28 == 0 else None,
            )
        return plans

    def validate(self, action):
        if type(action) is dict and not action:
            action = self._empty_action()
        super().validate(action)

    def step(self, action):
        if type(action) is dict and not action:
            action = self._empty_action()
        return super().step(action)
