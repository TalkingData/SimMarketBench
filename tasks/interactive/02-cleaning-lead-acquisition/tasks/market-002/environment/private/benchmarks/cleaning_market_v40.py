"""Cleaning contracts, multi-estate recruiting and competing service calendars."""
from collections import Counter, defaultdict
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path
from random import Random

from benchmarks import cleaning_market_v392 as prior
from benchmarks.cleaning_market_v33 import HOURS, RATE
from benchmarks.cleaning_market_v392 import CHANNELS, CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, REGIONS, ROUNDS
from marketing_sim import reservations

VERSION = "4.0.0"


def sites(main):
    return [(main + offset) % 75 for offset in (0, -1, 1)]


class OperatingRules(prior.OperatingRules):
    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        self.settling = {}
        self.shortage = Counter()
        self.recent_work = Counter()
        self.flex_terms = {}
        # Parent-business campaigns commit half-day shifts before either
        # cleaning operator bids. Outside dispatchers draw from the same local pool.
        self.busy = {}
        for r in REGIONS:
            for period in range(8):
                rng = Random(f"{seed}/{r}/{period}/maintenance")
                pressure = rng.random()**1.5
                self.busy[r, period] = pressure
                for date in range(28*period+1, min(28*period+29, OPERATING_DAYS+36)):
                    for owner in (0, 1):
                        for worker in range(3):
                            if rng.random() < pressure*(.54 if date % 7 in (0, 6) else .27):
                                self.external[owner, r, date, worker] = 255
        # A local placement can remain cheap or expensive through several windows.
        # The publisher's inventory quote does not reveal its lead quality.
        for key, offers in self.publisher.items():
            r, period = key
            rng = Random(f"{seed}/{r}/{period}/audience")
            for ch, (floor, count, quality) in offers.items():
                offers[ch] = floor, count, min(.98, max(.08, .66 + (quality-.67)*1.48 + rng.uniform(-.12, .12)))
        # Adjacent compounds share a registration office. Only include actual
        # households whose purchase window is open when the notice is sent.
        households = defaultdict(dict)
        for (region, h, device), (first, last) in self.windows.items():
            for day in range(first + (1-first) % 14, min(last, OPERATING_DAYS)+1, 14):
                households[region, day, h % 75].setdefault(h, []).append(device)
        for (region, day), (main, _, _) in self.route.items():
            rng = Random(f"{seed}/{region}/{day}/estate-group")
            leads = [item for site in sites(main) for item in households[region, day, site].items()]
            rng.shuffle(leads)
            self.route[region, day] = main, leads, rng.uniform(.32, .95)

    def begin(self, action):
        if self.day == 0:
            # Restore the actual blocked masks as well as the outside labor pressure.
            keys = tuple(self.external)
            background = self.calendar_conditions.get("opening/dispatch", lambda: [
                list(self.busy.values()), bytes(self.external.values()).hex()])
            self.busy.update(zip(self.busy, background[0], strict=True))
            self.external.update(zip(keys, bytes.fromhex(background[1]), strict=True))
        super().begin(action)

    def can_hood(self, region, worker):
        return (worker + self.seed + REGIONS.index(region)) % 4 != 0

    def observe(self):
        view = super().observe()
        day = view["day"]
        for r, local in view["regions"].items():
            local["property_recruiting"]["sites"] = sites(local["tender_site"])
            for date in range(day, day + 14):
                rows = []
                for worker in range(3):
                    key = 0, r, date, worker
                    external, occupied = self.external[key], self.shared_clean[key]
                    rows.append(dict(other_units=external.bit_count(), cleaning_units=occupied.bit_count(),
                                     free_slots=format(~(external | occupied) & 255, "08b")[::-1],
                                     can_hood=self.can_hood(r, worker)))
                local["shared_roster"][str(date)] = rows
        return view

    def peer(self, region, day):
        plan = super().peer(region, day)
        if self.calendar_conditions is None:
            return plan
        def adjust():
            # The competing shop only reacts to its own queue and local prospects.
            backlog = self.shortage[region]
            load = self.recent_work[region]
            pressure = min(2, int(backlog >= 2) + int(backlog >= 6 or load > 18))
            if (day-1) % 14 == 0 and day <= OPERATING_DAYS:
                _, leads, response = self.route[region, day]
                sample = Random(f"{self.seed}/{region}/{day}/tender").uniform(.5, 1.5)
                plan["property_bid_fen"] = int(.55*plan["property_bid_fen"] +
                                              1750*min(14, len(leads)*response)*sample)
            plan["pay"] = max(pressure, plan["pay"])
            plan["staff"] = [int(load > 16 and backlog > 3),
                             int(load > 6 or backlog > 1 or plan["property_bid_fen"] >= 39000),
                             min(2, pressure + int(load > 10))]
            return plan
        return self.calendar_conditions.get(f"dispatch/{region}/{day}", adjust)

    def contract(self, region, day, own, peer):
        wants = own["staff"], peer["staff"]
        counts = [[0, 0], [0, 0]]
        for i, (source, maximum) in enumerate((("core", 3), ("partner", 2))):
            dates = [d for d in range(day, day+28) if not i or d % 7 == 6]
            rng = Random(f"{self.seed}/{region}/{day}/{source}/applicants")
            key = f"labor/{region}/{source}"
            supply = self.calendar_conditions.get(key + "/count", lambda: rng.randint(1, maximum))
            for w in range(supply):
                previous = self.district.get((region, day-(2 if i else 1), source, w))
                scores = self.calendar_conditions.get(f"{key}/{w}/preferences",
                                                      lambda: [rng.uniform(0, 1.8) for _ in wants])
                bids = []
                for owner, request in enumerate(wants):
                    rate = (14000 + 4000*request[2]) if i else (16500 + 2200*request[2])
                    fee = len(dates)*rate
                    if counts[owner][i] < request[i] and self.wallet[owner].available_fen >= fee:
                        fit = .65*(previous == owner) + .15*self.trust[owner, region]
                        bids.append((owner, request[2] + fit + scores[owner], fee))
                winner = reservations.award_exclusive_term(
                    self.district, ((region, d, source, w) for d in dates), bids,
                    lambda owner, amount: self.wallet[owner].spend(amount, source+"_guarantee"))
                if winner is not None:
                    counts[winner][i] += 1
                    if winner == 0:
                        self.current_report[region][source+"_guarantee_fen"] += next(b[2] for b in bids if b[0] == 0)
        for owner, numbers in enumerate(counts):
            self.staff[owner, region] = numbers

    def tender(self, r, day, plans):
        super().tender(r, day, plans)
        contract = self.property.get(r)
        if not contract:
            return
        owner = contract["owner"]
        if owner == 0:
            self.current_report[r]["property_entry_fen"] += plans[0]["property_bid_fen"]
            self.current_report[r]["property_won"] += 1

    def available_flex(self, r, date):
        key = (r, date)
        if key not in self.flex_terms:
            rng = Random(f"{self.seed}/{r}/{date}/outside-jobs")
            self.flex_terms[key] = self.calendar_conditions.get(
                f"flex/{r}/{date}", lambda: [rng.random() for _ in range(3)])
        return self.flex_terms[key]

    def _placement(self, owner, region, date, service, channel, block, plan, peer):
        # Compare actual incremental labor costs. Already-paid retainers are sunk.
        pay = plan["pay"]
        choices = []
        for source, size in (("core", 3), ("partner", 2), ("shared", 3), ("flex", 3)):
            for worker in range(size):
                if service != "ac" and not self.can_hood(region, worker):
                    continue
                shared = source == "shared"
                if shared:
                    site = self.reserved.get((owner, region, date))
                    if worker == 0 and site is not None and (channel != "community" or block not in sites(site)):
                        continue
                    key = owner, region, date, worker
                    previous = self.shared_last.get(key)
                    rate = 1600 + 180*pay
                    if owner == 0:
                        premium = self.transfer[region, (date-1)//28]
                        rate += premium//3 if channel == "community" else premium
                else:
                    key = region, date, source, worker
                    incumbent = self.district.get(key)
                    if incumbent != owner:
                        if source != "flex" or incumbent is not None:
                            continue
                        outside = self.available_flex(region, date)[worker]
                        reserve = .42 + .20*self.busy[region, (date-1)//28]
                        if outside + .30*(pay-peer["pay"]) + .09*(channel == "community") < reserve:
                            continue
                    previous = self.district.get(("block", key))
                    rate = {"core": 550 + 180*pay, "partner": 800, "flex": RATE[pay]}[source]
                slot = self.reservations.first_available(
                    key, HOURS[service], start_at=self.reservations.occupied[key].bit_length(),
                    setup=int(previous is not None and previous != block), interrupted_setup=int(shared))
                if slot:
                    choices.append((source, slot, rate*slot.length))
        return min(choices, key=lambda c: (c[2], c[1].length, c[1].start), default=None)

    def schedule(self, a, r, h, s, ch, price, d, earliest, latest, p, other, rng, report, window="any"):
        booked = super().schedule(a, r, h, s, ch, price, d, earliest, latest, p, other, rng, report, window)
        if a == 1:
            if booked:
                self.recent_work[r] += 1
            else:
                self.shortage[r] += 1
        return booked

    def day_market(self, r, d, plans, stats):
        if (d-1) % 14 == 0:
            self.route[r, d] = self.calendar_conditions.get(
                f"roster/{r}/{d}", lambda: self.route[r, d])
            key = r, (d-1)//14
            self.publisher[key] = self.calendar_conditions.get(
                f"media/{r}/{d}", lambda: self.publisher[key])
        self.shortage[r] *= .88
        self.recent_work[r] *= .92
        before = [len(orders) for orders in self.recruiting_orders]
        super().day_market(r, d, plans, stats)
        if (d-1) % 14 == 0:
            own, rival = [len(orders)-n for orders, n in zip(self.recruiting_orders, before)]
            self.share_gap[r] += .25*(own-rival)
            self.rival_load[r] += .45*rival

    def _visit(self, item, day):
        owner, r, h, service, ch, price, order, cost, source, wage, fee, draw = item
        slot = self.reservations.assignments[order]
        travel = slot.length - HOURS[service]
        # Longer waits and interrupted routes make the visit less reliable.
        wait = day - self.wallet[owner].holds[order][1]
        failure = .014 + .019*travel + .004*min(wait, 10) + .012*(source == "flex")
        draw = max(0., draw - failure + .035)
        contract = self.property.get(r)
        completed = contract["completed"] if contract else 0
        super()._visit((*item[:-1], draw), day)
        recruited = order in self.recruiting_orders[owner]
        if draw >= .035:
            if contract and owner == contract["owner"] and ch == "community":
                covered = (contract["until"]-13 <= day-wait and day <= contract["until"]
                           and h % 75 in sites(contract["site"]))
                contract["completed"] = completed + int(covered)
            self.settling[day+3, owner, r, h] = price, recruited
        if owner == 0:
            row = self.current_report[r]
            expense = cost
            if draw < .035:
                row["no_show_"+ch] += 1
                expense = min(cost, 1600 if source == "shared" else 1500)
            else:
                row["travel_units_"+ch] += travel
            row["cost_fen_"+ch] += expense
            if recruited:
                row["property_cost_fen"] += expense

    def resolve(self, queue, item, day):
        super().resolve(queue, item, day)
        if queue == "aftersales":
            owner, r, _, channel, refunded = item
            price, recruited = self.settling.pop((day, owner, r, item[2]))
            if not owner and not refunded:
                row = self.current_report[r]
                row["receipts_fen_"+channel] += price
                if recruited:
                    row["property_receipts_fen"] += price
                    row["property_kept"] += 1

    def closing_report(self):
        report = super().closing_report()
        account = report["accounts"][0]
        channels = report["channels"]
        if (self.settling or sum(channels.get("receipts_fen_"+ch, 0) for ch in CHANNELS) != account["net_receipts_fen"]
                or sum(channels.get("cost_fen_"+ch, 0) for ch in CHANNELS) != sum(
                    account["costs_fen"].get(k, 0) for k in ("fulfillment", "no_show"))):
            raise RuntimeError("unreconciled service receipts")
        return report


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
