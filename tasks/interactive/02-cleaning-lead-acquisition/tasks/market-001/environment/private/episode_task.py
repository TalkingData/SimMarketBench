"""Local lead markets with shared campaign inventory and capacity-aware rival bids."""
from collections import Counter
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path
from random import Random

from benchmarks import cleaning_market_v40 as prior
from benchmarks.cleaning_market_v40 import CHANNELS, CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, REGIONS, ROUNDS
from marketing_sim import media_allocation, sampling
from marketing_sim.market_engine import Pool

VERSION = "4.1.0"


class OperatingRules(prior.OperatingRules):
    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        self.orders_by_source = Counter()
        self.spend_by_source = Counter()

    def initialize_calendar(self, opening):
        campaigns, self.outside = opening.get("opening/publishers-and-staff", self._sources)
        for region, period, channel, floor, units, share in campaigns:
            self.publisher[region, period][channel] = floor, units, share

    def _sources(self):
        seed = self.seed
        campaigns = []
        # A local publisher may syndicate its placements. Source mix persists
        # beyond an opening. Quoted inventory is known, actual referral quality is not.
        network = Random(f"{seed}/distribution").uniform(-.34, .34)
        for channel in ("platform", "voucher"):
            city = network + Random(f"{seed}/{channel}/distribution").uniform(-.13, .13)
            for region in REGIONS:
                source = Random(f"{seed}/{region}/{channel}/sourcing")
                quote = Random(f"{seed}/{region}/{channel}/rates")
                for period in range(13):
                    offers = self.publisher[region, period]
                    _, units, _ = offers[channel]
                    if not period or source.random() < .69:
                        district = source.random()
                    local = source.random() < .12 + .78*district + city
                    share = source.uniform(.83, .98) if local else source.uniform(.04, .18)
                    floor = round(quote.uniform(3350, 9150) + 1750*district)
                    campaigns.append([region, period, channel, floor, units, share])

        # Other employers sometimes sign the same contracted workforce.
        # Both shops face the same local list before piece rates are compared.
        hiring = Random(f"{seed}/outside-contracts")
        city = hiring.uniform(0, .64)
        return campaigns, [city * hiring.uniform(.52, 1.30) for _ in range(8)]

    def available_flex(self, r, date):
        key = r, date
        if key not in self.flex_terms:
            def market():
                rng = Random(f"{self.seed}/{r}/{date}/outside-jobs")
                month = (date-1)//28
                away = self.outside[month] + .27*self.busy[r, month]
                if date % 7 in (0, 6):
                    away += .14
                return [rng.random() if rng.random() >= away else -1 for _ in range(3)]
            self.flex_terms[key] = self.calendar_conditions.get(f"flex/{r}/{date}", market)
        return self.flex_terms[key]

    def peer(self, region, day):
        plan = super().peer(region, day)
        if self.calendar_conditions is None:
            return plan

        def rebid():
            # Respond to the shop's own appointments, prepaid inventory and
            # unavailable slots. The shop never sees this morning's competing bid.
            room = 1 / (1 + .30*self.shortage[region])
            for channel in ("platform", "voucher"):
                key = region, channel
                cost = self.spend_by_source[key]
                value = 8800*self.orders_by_source[key]
                gain = min(1.6, (12000 + value) / (12000 + cost))
                plan["budget"][channel] = round(plan["budget"][channel] * gain * room)
                plan["max_cpm_fen"][channel] = round(plan["max_cpm_fen"][channel] * gain)
            return plan

        return self.calendar_conditions.get(f"buy/{region}/{day}", rebid)

    def schedule(self, a, r, h, s, ch, price, d, earliest, latest, p, other, rng, report, window="any"):
        booked = super().schedule(a, r, h, s, ch, price, d, earliest, latest, p, other, rng, report, window)
        if a and booked and ch in ("platform", "voucher"):
            self.orders_by_source[r, ch] += 1
        return booked

    def impressions(self, region, day, plans, channel, stats):
        floor, units, share = self.publisher[region, (day-1)//14][channel]
        key = region, channel
        self.orders_by_source[key] *= .90
        self.spend_by_source[key] *= .90

        bids = {}
        for owner, plan in enumerate(plans):
            limit = plan.get("max_cpm_fen", {}).get(channel, 18000)
            budget = min(plan["budget"][channel], self.ad_left[owner], self.wallet[owner].available_fen)
            bids[owner] = (limit, budget)
        price = floor
        if all(budget and limit >= floor for limit, budget in bids.values()):
            overlap = min(1, min(b[1] for b in bids.values()) * 1000 / (units * floor))
            price += int((min(b[0] for b in bids.values()) - floor) * .7 * overlap)

        def auction():
            local = round(units * share)
            pool = Pool(region, channel, channel, price, 1, {"local": (local, 1.), "network": (units-local, 1.)})
            requests = {(a, a, channel): units for a in bids}
            inventory, rows, audit = media_allocation.allocate_pool(
                str(day), pool, requests, seed=self.seed, bids=bids, units_per_lot=1000)
            awards = []
            for row in rows:
                owner, count = row["actor"], row["delivered"]
                local_count = inventory.get((region, "local", channel, owner, owner, channel, 1), 0)
                # Intent pack filtering happens within this advertiser's own award.
                intent = plans[owner].get("audience") == "intent"
                delivered = count*2//3 if intent else count
                local_reach = min(local_count, delivered)
                awards.append([owner, count, row["paid"], delivered, local_reach])
            _, _, _, delivered, local_reach = awards[0]
            rng = sampling.stream(self.seed, region, day, channel, "service-area")
            views = int(rng.binomial(local_reach, .046) + rng.binomial(delivered-local_reach, .018))
            rng = Random(f"{self.seed}/{region}/{day}/{channel}/delivery")
            positions = rng.sample(range(1700), audit["delivered"])
            return dict(cpm=price, awards=awards, area_views=views, positions=positions)

        result = self.calendar_conditions.get(f"auction/{region}/{channel}", auction)
        awards = result["awards"]
        positions = result["positions"]
        placements = []
        cursor = 0
        for owner, count, fee, delivered, local_reach in awards:
            if not self.wallet[owner].spend(fee, "channel_" + channel):
                raise RuntimeError("media award exceeded available cash")
            self.ad_left[owner] -= fee
            network_fit = .21 if plans[owner].get("audience") == "intent" else .09
            quality = network_fit + (.99 - network_fit) * local_reach / max(1, delivered)
            placements.append((set(positions[cursor:cursor+delivered]), quality))
            cursor += count
            if owner:
                self.spend_by_source[key] += fee
            else:
                stats["spend_fen_" + channel] += fee
                stats["impressions_" + channel] += delivered
                stats["area_views_" + channel] += result["area_views"]
        return placements


@lru_cache(maxsize=None)
def definition(scenario):
    base = prior.definition(scenario)
    digest = sha256(bytes.fromhex(base.rules_hash) + Path(__file__).read_bytes()).hexdigest()
    return replace(base, version=VERSION, rules_hash=digest)


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self._initialize(seed, definition(scenario), partial(OperatingRules, scenario=scenario), checkpoint)
