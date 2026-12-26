"""Regional service market using shared media allocation, appointments and accounts."""
from hashlib import sha256
from pathlib import Path
from random import Random

from benchmarks import cleaning_finance_shared, cleaning_market_v381, cleaning_reservations
from benchmarks.cleaning_market_v381 import (
    CHANNELS, CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, REGIONS, ROUNDS,
)
from marketing_sim import auction, media_allocation, receivables, reservations
from marketing_sim.market_engine import Pool


VERSION = "3.9.0"


class Session(cleaning_reservations.CleaningReservations, cleaning_market_v381.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported cleaning market version")
        super().__init__(seed, scenario=scenario)
        # The inherited setup ends before any order, charge or receipt.
        self.wallet = [cleaning_finance_shared.Finance(old.platform) for old in self.wallet]
        for account in self.wallet:
            account.open_day(1)
        self.setup_reservations()
        digest = sha256(bytes.fromhex(self.definition_hash))
        for source in (__file__, cleaning_finance_shared.__file__, cleaning_reservations.__file__,
                       auction.__file__, media_allocation.__file__, receivables.__file__, reservations.__file__):
            digest.update(Path(source).read_bytes())
        self.definition_hash = digest.hexdigest()

    def impressions(self, region, day, plans, channel, stats):
        floor, inventory, quality = self.publisher[region, (day - 1) // 14][channel]
        bids = {}
        for owner, plan in enumerate(plans):
            limit = plan.get("max_cpm_fen", {}).get(channel, 18000)
            budget = min(plan["budget"][channel], self.ad_left[owner], self.wallet[owner].available_fen)
            bids[owner] = (limit, budget)

        # The publisher sets the common CPM. The shared pool allocates and bills the bids.
        price = floor
        eligible = [(limit, budget) for limit, budget in bids.values() if budget and limit >= floor]
        if len(eligible) == 2:
            low_limit = min(limit for limit, _ in eligible)
            low_budget = min(budget for _, budget in eligible)
            overlap = min(1, low_budget * 1000 / (inventory * floor))
            price += int((low_limit - floor) * .7 * overlap)

        pool = Pool(region, channel, channel, price, 1, {"local": (inventory, 1.0)})
        requests = {(owner, owner, channel): inventory for owner in bids}
        _, rows, audit = media_allocation.allocate_pool(
            str(day), pool, requests, seed=self.seed, bids=bids, units_per_lot=1000,
        )
        positions = Random(f"{self.seed}/{region}/{day}/{channel}/delivery").sample(range(1700), audit["delivered"])
        placements = []
        cursor = 0
        for row in rows:
            owner, count, fee = row["actor"], row["delivered"], row["paid"]
            if not self.wallet[owner].spend(fee, "channel_" + channel):
                raise RuntimeError("media award exceeded available cash")
            self.ad_left[owner] -= fee
            targeted = plans[owner].get("audience") == "intent"
            delivered = count * 2 // 3 if targeted else count
            placements.append((set(positions[cursor:cursor + delivered]),
                               min(.99, quality * (1.65 if targeted else 1))))
            cursor += count
            if owner == 0:
                stats["spend_fen_" + channel] += fee
                stats["impressions_" + channel] += delivered
        return placements
