"""Internal technician transfer prices for the calibrated cleaning scenario."""
from hashlib import sha256
from pathlib import Path

from benchmarks import cleaning_market_v34 as v34
from benchmarks.cleaning_market_v34 import (
    CHANNELS, CLEARING_DAYS, CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, PRICE, REGIONS, ROUNDS,
)

VERSION = "3.5.0"


class Session(v34.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported cleaning version")
        super().__init__(seed)
        # Reproduces a higher internal hourly quote for technician time reserved
        # from the parent business. Charge only hours that actually serve cleaning.
        self.transfer = {key: (122*price + 50)//100 for key, price in self.transfer.items()}
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
