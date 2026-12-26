"""Cleaning with internal dispatch prices and paid property recruitment."""
from hashlib import sha256
from pathlib import Path
from random import Random

from benchmarks import cleaning_market_v33 as v33
from benchmarks.cleaning_market_v33 import (
    CHANNELS, CLEARING_DAYS, CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, PRICE, REGIONS, ROUNDS,
)

VERSION = "3.4.0"
RECRUITING_FEE_FEN = 8500


class Session(v33.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported cleaning version")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
        labor = Random(f"{seed}/cleaning-v34/internal-dispatch")
        # The parent business quotes a region-specific charge for redeploying its
        # own technicians. Dense property routes need less between-order time.
        market_pressure = labor.triangular(0.15, 1.0, .65)
        districts = {region: labor.uniform(.68, 1.40) for region in REGIONS}
        self.transfer = {
            (region, period): round(1250 * market_pressure * districts[region] * labor.uniform(.60, 1.45))
            for region in REGIONS for period in range(8)
        }
        self.route = {}
        self.recruiting_orders = [set(), set()]
        self.recruiting_spend = [0, 0]
        populations = {}
        for (r, h, device), (opening, closing) in self.windows.items():
            site = self.homes[r][h][3]
            for day in range(1 + ((opening - 1 + 13) // 14) * 14, closing + 1, 14):
                if day <= OPERATING_DAYS:
                    populations.setdefault((r, day, site), {}).setdefault(h, []).append(device)
        for r in REGIONS:
            for day in range(1, OPERATING_DAYS + 1, 14):
                rng = Random(f"{seed}/{r}/{day}/property-recruiting")
                suitable = rng.sample(range(75), 12)
                site = max(suitable, key=lambda site: len(populations.get((r, day, site), {})))
                leads = list(populations.get((r, day, site), {}).items())
                rng.shuffle(leads)
                self.route[r, day] = site, leads, rng.uniform(.60, .96)

    def technician(self, a, r, date, service, ch, block, plan, peer, book=False):
        slot = super().technician(a, r, date, service, ch, block, plan, peer, book)
        if slot and slot[0] == "shared" and a == 0:
            source, wage = slot
            units = wage // (1600 + plan["pay"] * 180)
            addition = self.transfer[r, (date - 1)//28]
            return source, wage + units * (addition // 3 if ch == "community" else addition)
        return slot

    def tender_site(self, r, day):
        return self.route[r, 1 + (day - 1)//14*14][0]

    def observe(self):
        view = super().observe()
        day = view["day"]
        for region, local in view["regions"].items():
            _, leads, response = self.route[region, 1 + (day - 1)//14*14]
            noise = Random(f"{self.seed}/{region}/{day}/property-public")
            local["property_recruiting"] = dict(
                households_estimate=max(0, round(len(leads)*response + noise.randint(-5, 5))),
                ac_estimate=max(0, round(sum("ac" in devices for _, devices in leads)*response + noise.randint(-4, 4))),
                hood_estimate=max(0, round(sum("hood" in devices for _, devices in leads)*response + noise.randint(-4, 4))),
                recruiting_fee_fen=RECRUITING_FEE_FEN,
            )
            local["shared_dispatch_fen_per_halfhour"] = self.transfer[region, (day-1)//28]
        return view

    def day_market(self, r, d, plans, stats):
        super().day_market(r, d, plans, stats)
        if (d - 1) % 14:
            return
        contract = self.property.get(r)
        if not contract:
            return
        owner = contract["owner"]
        plan = plans[owner]
        recruit = plan["budget"]["community"] > 0
        if self.separate_recruitment:
            recruit = plan.get("property_recruitment", recruit)
        if not recruit:
            return
        if RECRUITING_FEE_FEN > self.ad_left[owner] or not self.wallet[owner].spend(RECRUITING_FEE_FEN, "channel_community"):
            return
        self.ad_left[owner] -= RECRUITING_FEE_FEN
        self.recruiting_spend[owner] += RECRUITING_FEE_FEN
        if owner == 0:
            stats["spend_fen_community"] += RECRUITING_FEE_FEN
            if self.separate_recruitment:
                stats["property_recruiting_fee_fen"] += RECRUITING_FEE_FEN
        _, leads, response = self.route[r, d]
        rng = Random(f"{self.seed}/{r}/{d}/property-response")
        wanted = plan.get("products", {}).get("community", plan["service"])
        for h, _ in leads:
            buyer, urgency, loyal, _ = self.homes[r][h]
            ac = self.due(r, h, "ac", d)
            hood = self.due(r, h, "hood", d)
            reachable = [service for service, due in (("ac", ac), ("hood", hood), ("home", ac and hood)) if due]
            if (r, h) in self.active or not reachable or rng.random() >= response:
                continue
            if wanted != "home":
                reachable = [service for service in reachable if service == wanted]
            heat = self.signal(r, d) / 100
            utilities = [(75 + 230*urgency*heat+95*buyer, "ac"),
                         (105+255*buyer+70*loyal, "hood"),
                         (160+365*urgency*heat+300*buyer+200*loyal, "home")]
            offers = []
            for value, service in utilities:
                price_numerator = PRICE[service] * plan["quote"]
                if (service in reachable
                        and price_numerator <= (value + 25*loyal + self.trust[owner, r]*23)*1_000_000):
                    offers.append((value - price_numerator / 1_000_000, service))
            if not offers:
                continue
            surplus, service = max(offers)
            if surplus + 25*loyal + self.trust[owner, r]*23 < 20:
                continue
            if owner == 0:
                stats["property_recruiting_qualified"] += 1
            price = PRICE[service]*plan["quote"]//10000
            for date in (d+5, d+12):
                if self.schedule(owner, r, h, service, "community", price, d, date, date, plan, plans[1-owner], rng, stats):
                    self.recruiting_orders[owner].add(f"{owner}/{r}/{h}/{d}/{date}")
                    if owner == 0:
                        stats["property_recruiting_booked"] += 1
                    break

    def finish(self):
        settled = super().finish()
        rows = []
        for owner, wallet in enumerate(self.wallet):
            orders = [r for r in wallet.order_journal if r["order"] in self.recruiting_orders[owner]]
            kept = [r for r in orders if not r["refund_day"]]
            rows.append(dict(
                booked=len(self.recruiting_orders[owner]), completed=len(orders), kept=len(kept),
                receipts_fen=sum(r["price_fen"] for r in kept), costs_fen=sum(r["cost_fen"] for r in orders),
                recruiting_fen=self.recruiting_spend[owner],
            ))
        settled["property_recruiting"] = rows
        return settled
