"""Report search placement losses with the base fee paid by the shop."""
from hashlib import sha256
from pathlib import Path

from benchmarks import rental_cleaning_v11_market as previous

VERSION = "1.2.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = previous.ROUNDS, previous.OPERATING_DAYS, previous.CLEARING_ROUNDS
SCENES, CHANNELS, PRODUCTION = previous.SCENES, previous.CHANNELS, previous.PRODUCTION
InvalidAction = previous.InvalidAction


class Session(previous.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported rental cleaning market version")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()

    def step(self, action):
        result = super().step(action)
        day = result["day"]
        for post in result["posts"]:
            if post["channel"] == "search" and not post["won"]:
                asset = self.assets[post["id"]]
                self.report_due.setdefault(day + 2, []).append(dict(
                    **post, post_day=day, scene=SCENES[asset["scene"]],
                    views=0, comments=0, search_visits=0,
                ))
        return result
