"""Regional cleaning market with competing household offers and named technician shifts."""

from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from random import Random

from benchmarks import cleaning_finance_v32 as finance
from marketing_sim.ranked_checkout import clear_ranked_offers

VERSION = "3.3.0"
ROUNDS, OPERATING_DAYS, CLEARING_DAYS = 52, 182, 35
CLEARING_ROUNDS = CLEARING_DAYS
REGIONS = ("north", "east", "south", "west")
CHANNELS = ("platform", "voucher", "community", "crm")
SERVICES = ("ac", "hood", "home")
PRICE = {"ac": 18900, "hood": 24900, "home": 54900}
MATERIAL = {"ac": 1800, "hood": 2400, "home": 4500}
HOURS = {"ac": 3, "hood": 4, "home": 7}
RATE = (1800, 2500, 3500)  # freelance piece rate per half-hour
DAILY_CAP = 600_000
AD_CAP = 48_000_000


class InvalidAction(ValueError):
    pass


def integer(value, lo, hi):
    if type(value) is not int or value < lo or (hi is not None and value > hi):
        raise InvalidAction(f"expected integer {lo}..{hi}")


class Session:
    flexible_actions = False
    separate_recruitment = False

    def __init__(self, seed, version=VERSION):
        if type(seed) is not int or seed < 0 or version != VERSION:
            raise ValueError("unsupported market")
        self.seed = seed
        self.definition_hash = sha256(
            Path(__file__).read_bytes() + Path(finance.__file__).read_bytes()
        ).hexdigest()
        self.wallet = [finance.Finance(seed), finance.Finance(seed)]
        self.t = self.day = 0
        self.ad_left = [AD_CAP, AD_CAP]
        self.staff = {}
        self.load = Counter()
        self.district = {}
        self.wallet[0].open_day(1)
        self.wallet[1].open_day(1)
        self.external = {}
        self.shared_clean = Counter()
        self.shared_last = {}
        self.homes = {}
        for region in REGIONS:
            rng = Random(f"{seed}/{region}/homes")
            self.homes[region] = [
                (rng.random(), rng.random(), rng.random(), h % 75) for h in range(45000)
            ]
        # Existing business bookings are made before campaign actions and are never displaced.
        for a in (0,1):
            for r in REGIONS:
                rng = Random(f"{seed}/{r}/{a}/other-business")
                for date in range(1, OPERATING_DAYS+CLEARING_DAYS+1):
                    for worker in range(3):
                        length = rng.choices((0,2,3,4,6,8), weights=(10,12,15,27,22,14))[0]
                        start = rng.randint(0,8-length)
                        self.external[a,r,date,worker] = ((1<<length)-1)<<start
        # A household's willingness, device need and calendar exist before any advertisement.
        self.windows = {}
        self.completed_devices = set()
        self.paid_clients = set()
        self.completed_jobs = Counter()
        self.retained_jobs = Counter()
        self.participants = Counter()
        for region in REGIONS:
            rng = Random(f"{seed}/{region}/paid-cleaning")
            incidence = rng.uniform(.04,.10)
            for h in range(len(self.homes[region])):
                if rng.random() >= incidence:
                    continue
                start = rng.randint(1,OPERATING_DAYS)
                end = start + rng.randint(21,56)-1
                devices = ("ac","hood") if rng.random()<.18 else (rng.choice(("ac","hood")),)
                self.participants[region] += 1
                for device in devices:
                    self.windows[region,h,device]=(start,end)
        self.known = set()
        self.client_count = Counter()
        self.active = set()
        self.pending = defaultdict(list)
        self.quotes = {}
        self.losses = {r: [] for r in REGIONS}
        self.audits = []
        self.orders = defaultdict(list)
        self.after = defaultdict(list)
        self.reports = []
        self.trust = Counter()
        self.rival_load = Counter()
        self.share_gap = Counter()
        self.property = {}
        self.reserved = {}
        self.publisher = {}
        for r in REGIONS:
            for period in range(16):
                rng = Random(f"{seed}/{r}/{period}/inventory")
                self.publisher[r, period] = {
                    ch: (rng.choice((2400, 4600, 8500, 12500)), rng.randint(680, 1650),
                         rng.uniform(.40, .94)) for ch in ("platform", "voucher")
                }
        self.total = Counter()
        self.finished = None

    def due(self, region, household, device, day):
        key = region, household, device
        window = self.windows.get(key)
        return window is not None and window[0] <= day <= window[1] and key not in self.completed_devices

    def validate(self, action):
        if type(action) is not dict or set(action) != set(REGIONS):
            raise InvalidAction("supply four district plans")
        daily = 0
        optional = {"property_recruitment"} if self.separate_recruitment else set()
        flexible = self.flexible_actions
        for p in action.values():
            if type(p) is not dict or set(p) - {
                "audit",
                "products", "max_cpm_fen", "audience", "property_bid_fen",
                "community_event",
                "voucher_days",
            } - optional != {
                "budget",
                "service",
                "quote",
                "cap",
                "early",
                "pay",
                "staff",
                "voucher_quote",
                "valid_days",
            }:
                raise InvalidAction("invalid district plan")
            if (
                p["service"] not in SERVICES
                or type(p["quote"]) is not int
                or (p["quote"] < 0 if flexible else p["quote"] not in (8500, 10000, 11500))
            ):
                raise InvalidAction("invalid service/price")
            if type(p["budget"]) is not dict or set(p["budget"]) != set(CHANNELS):
                raise InvalidAction("supply four channel budgets")
            for amount in p["budget"].values():
                integer(amount, 0, None if flexible else DAILY_CAP)
                daily += amount
            for k, hi in (("cap", None if flexible else 100), ("early", 100), ("pay", 2)):
                integer(p[k], 0, hi)
            if (
                type(p["voucher_quote"]) is not int
                or (p["voucher_quote"] < 0 if flexible else p["voucher_quote"] not in (8500, 10000, 11500))
                or type(p["valid_days"]) is not int
                or p["valid_days"] not in (7, 14, 21)
            ):
                raise InvalidAction("invalid voucher terms")
            if self.separate_recruitment and type(p.get("property_recruitment", False)) is not bool:
                raise InvalidAction("property_recruitment must be boolean")
            if type(p.get("audit", False)) is not bool:
                raise InvalidAction("audit must be boolean")
            if "products" in p and (
                type(p["products"]) is not dict
                or set(p["products"]) - set(CHANNELS)
                or any(s not in SERVICES for s in p["products"].values())
            ):
                raise InvalidAction("unknown channel/service override")
            if p.get("voucher_days", "any") not in ("any", "weekday", "weekend"):
                raise InvalidAction("unknown voucher service window")
            if "community_event" in p:
                event = p["community_event"]
                if type(event) is not dict or set(event) != {"site", "lead_days", "minimum", "slots"}:
                    raise InvalidAction("invalid property event")
                for key, lo, hi in (
                    ("site", 0, 74),
                    ("lead_days", 1, 7),
                    ("minimum", 0, None if flexible else 24),
                    ("slots", 0, None if flexible else 60),
                ):
                    integer(event[key], lo, hi)
            bids = p.get("max_cpm_fen", {})
            if type(bids) is not dict or set(bids) - {"platform", "voucher"}:
                raise InvalidAction("invalid CPM limits")
            for bid in bids.values():
                integer(bid, 0, None if flexible else 50000)
            if p.get("audience", "broad") not in ("broad", "intent"):
                raise InvalidAction("invalid audience")
            integer(p.get("property_bid_fen", 0), 0, (None if flexible else 100000) if self.day % 14 == 0 else 0)
            staff = p["staff"]
            if self.day % 28 == 0:
                if type(staff) is not list or len(staff) != 3:
                    raise InvalidAction("monthly [core,partner,offer] required")
                for x, hi in zip(staff, (None, None, 2) if flexible else (10, 12, 2)):
                    integer(x, 0, hi)
            elif staff is not None:
                raise InvalidAction("staff is locked until next monthly opening")
        if sum(p.get("audit", False) for p in action.values()) * 18000 > self.wallet[0].available_fen:
            raise InvalidAction("insufficient available cash for audit")
        if not flexible and daily > DAILY_CAP:
            raise InvalidAction("daily authorization limit")

    def signal(self, r, d):
        wave = Random(f"{self.seed}/{r}/{(d-1)//17}/weather")
        return wave.randrange(65, 151)

    def peer(self, r, d):
        load = self.rival_load[r]
        rng = Random(f"{self.seed}/{r}/{(d-1)//14}/peer")
        platform_led = rng.random() < .55
        pressure = min(2.0, max(0.0, self.share_gap[r]))
        scale = (1 + pressure * .55) * (.60 if load > 4 else 1)
        return dict(
            property_bid_fen=int((11000 if platform_led else 35000) * scale),
            audience="intent" if load > 3 else "broad",
            max_cpm_fen={ch: int(scale * (16000 if platform_led else 8500))
                         for ch in ("platform", "voucher")},
            service=rng.choice(SERVICES),
            quote=11500 if load > 3 else 8500 if pressure > 1 else 10000,
            pay=2 if load > 1.5 else rng.randrange(2),
            early=85,
            cap=35,
            voucher_quote=8500,
            valid_days=14,
            budget=dict(
                platform=int((11500 if platform_led else 4500) * scale),
                voucher=int((7000 if platform_led else 3000) * scale),
                community=1800 if platform_led else 8000, crm=400
            ),
        )

    def tender_site(self, r, day):
        return Random(f"{self.seed}/{r}/{(day-1)//14}/estate").randrange(75)

    def tender(self, r, day, plans):
        site = self.tender_site(r, day)
        previous = self.property.pop(r, {})
        candidates = []
        for a, plan in enumerate(plans):
            bid = plan.get("property_bid_fen", 0)
            if bid and bid <= min(self.ad_left[a], self.wallet[a].available_fen):
                retention = 1.2 if previous.get("owner") == a and previous.get("completed", 0) >= 2 else 1
                candidates.append((bid * retention * (1 + .25 * self.trust[a, r]), a, bid))
        if not candidates:
            return
        _, owner, fee = max(candidates)
        self.wallet[owner].spend(fee, "property_entry")
        self.ad_left[owner] -= fee
        self.property[r] = dict(owner=owner, site=site, until=day+13, completed=0)
        for date in (day + 5, day + 12):
            self.reserved[owner, r, date] = site

    def impressions(self, r, d, plans, ch, stats):
        floor, inventory, quality = self.publisher[r, (d-1)//14][ch]
        bids = []
        for a, plan in enumerate(plans):
            budget = min(plan["budget"][ch], self.ad_left[a], self.wallet[a].available_fen)
            limit = plan.get("max_cpm_fen", {}).get(ch, 18000)
            if budget > 0 and limit >= floor:
                bids.append((limit, a, budget))
        # One finite pool per placement. Competing affordable demand raises clearing CPM.
        price = floor
        if len(bids) == 2:
            overlap = min(1, min(b[2] for b in bids)*1000/(inventory*floor))
            price += int((min(b[0] for b in bids)-floor)*.7*overlap)
        units = [0, 0]
        demand = [(a, min(inventory, budget*1000//price), limit) for limit,a,budget in bids]
        # Split congested inventory by bid, returning any unused quota to the other shop.
        left = inventory
        for a, wanted, limit in demand:
            units[a] = min(wanted, inventory*limit//sum(b[0] for b in bids))
            left -= units[a]
        for a, wanted, _ in sorted(demand, key=lambda x: -x[2]):
            extra = min(left, wanted-units[a])
            units[a] += extra
            left -= extra
        placements = []
        slots = Random(f"{self.seed}/{r}/{d}/{ch}/delivery").sample(range(1700), sum(units))
        cursor = 0
        for a, count in enumerate(units):
            fee = (count*price+999)//1000
            self.wallet[a].spend(fee, "channel_"+ch)
            self.ad_left[a] -= fee
            targeted = plans[a].get("audience") == "intent"
            # Focused delivery buys fewer impressions at the same spend and screens more enquiries.
            delivered = count * 2 // 3 if targeted else count
            ids = slots[cursor:cursor+delivered]
            cursor += count
            placements.append((set(ids), min(.99, quality*(1.65 if targeted else 1))))
            if a == 0:
                stats["spend_fen_"+ch] += fee
                stats["impressions_"+ch] += delivered
        return placements

    def contract(self, r, day, own, peer):
        rng = Random(f"{self.seed}/{r}/{day}/supply")
        days = min(28, OPERATING_DAYS + 14 - day + 1)
        wants = [own["staff"], [int(self.rival_load[r] > 1.5), int(self.rival_load[r] > 0.8), peer["pay"]]]
        counts = [[0, 0], [0, 0]]
        # Local employed technicians renew for the period. Incumbency and the
        # new guaranteed rate both matter when two shops offer the same worker a shift.
        for i in range(rng.randint(1, 3)):
            previous = self.district.get((r, day - 1, "core", i))
            available = [
                a
                for a in (0, 1)
                if counts[a][0] < wants[a][0]
                and self.wallet[a].available_fen >= (16500 + 2200 * wants[a][2]) * days
            ]
            if available:
                a = max(
                    available, key=lambda a: 0.8 * (previous == a) + wants[a][2] + rng.uniform(0, 1.8)
                )
                self.wallet[a].spend((16500 + 2200 * wants[a][2]) * days, "core_guarantee")
                counts[a][0] += 1
                for date in range(day, day + days):
                    self.district[r, date, "core", i] = a
        for i in range(rng.randint(1, 2)):
            eligible = [
                a
                for a in (0, 1)
                if counts[a][1] < wants[a][1]
                and self.wallet[a].available_fen >= (14000 + 4000 * wants[a][2]) * days
            ]
            if eligible:
                a = max(eligible, key=lambda a: wants[a][2] + rng.random() * 2 + self.trust[a, r] * 0.15)
                self.wallet[a].spend((14000 + 4000 * wants[a][2]) * days, "partner_guarantee")
                counts[a][1] += 1
                for date in range(day, day + days):
                    self.district[r, date, "partner", i] = a
        for a in (0, 1):
            self.staff[a, r] = counts[a]

    def technician(self, a, r, date, service, ch, block, p, peer, book=False):
        units = HOURS[service]
        # Each worker has a single continuous eight-unit shift. Travel uses time between neighbourhoods.
        # Shared permanent employees; their four-hour service-line shifts may already be fragmented.
        for i in range(3):
            if service!="ac" and (i+self.seed+REGIONS.index(r))%4==0:
                continue
            reserved = self.reserved.get((a,r,date))
            if i == 0 and reserved is not None and (ch != "community" or block != reserved):
                continue
            key=a,r,date,i
            occupied=self.external[key] | self.shared_clean[key]
            last_end=self.shared_clean[key].bit_length()
            for start in range(last_end,9-units):
                gap=((1<<start)-1) ^ ((1<<last_end)-1)
                travel=int(bool(occupied) and (self.shared_last.get(key)!=block or bool(self.external[key]&gap)))
                length=units+travel
                if start+length>8:
                    continue
                mask=((1<<length)-1)<<start
                if mask & occupied:
                    continue
                if book:
                    self.shared_clean[key] |= mask
                    self.shared_last[key]=block
                return "shared", length*(1600+p["pay"]*180)
        for source, count in (("core", 18), ("partner", 12), ("flex", 3)):
            for i in range(count):
                key = r, date, source, i
                if source != "flex" and self.district.get(key) != a:
                    continue
                if source == "flex":
                    owner = self.district.get(key)
                    if owner is not None and owner != a:
                        continue
                    if owner is None:
                        # A dense property route pays better per hour than scattered calls.
                        outside = (date * 17 + i * 13 + REGIONS.index(r) * 7 + self.seed) % 11
                        if p["pay"] + (ch == "community") + outside / 9 < peer["pay"] + 0.42:
                            continue
                if service in ("home", "hood") and (i + self.seed + REGIONS.index(r)) % 4 == 0:
                    continue
                used = self.load[key]
                travel = int(used > 0 and self.district.get(("block", key)) != block)
                if used + travel + units > 8:
                    continue
                if book:
                    self.load[key] += travel + units
                    self.district["block", key] = block
                    self.district[key] = a
                wage = (
                    RATE[p["pay"]] * (units + travel)
                    if source == "flex"
                    else (550 + p["pay"] * 180 if source == "core" else 800) * (units + travel)
                )
                return source, wage
        return None

    def observe(self):
        if self.t >= ROUNDS:
            raise RuntimeError("finished")
        d = self.day + 1
        regions = {}
        for r in REGIONS:
            regions[r] = dict(
                tender_site=self.tender_site(r, d),
                property_contract=dict(self.property[r]) if r in self.property and self.property[r]["until"]>=d else {},
                reserved_saturdays={str(date): site for (a,rr,date),site in self.reserved.items()
                                    if a==0 and rr==r and d <= date < d+14},
                shared_roster={str(date):[
                    dict(other_units=self.external[0,r,date,i].bit_count(),
                         cleaning_units=self.shared_clean[0,r,date,i].bit_count(),
                         free_slots=format((~(self.external[0,r,date,i]|self.shared_clean[0,r,date,i]))&255,"08b")[::-1])
                    for i in range(3)] for date in range(d,d+7)},
                heat=self.signal(r, d),
                rival_quote=self.peer(r, d)["quote"],
                staff=self.staff.get((0, r), [0, 0])[:],
                reputation=round(self.trust[0, r], 2),
                customers=self.client_count[0, r],
                vouchers=sum(
                    1 for rows in self.pending.values() for a, rr, *_ in rows if a == 0 and rr == r
                ),
                free_weekend_units=sum(
                    8 - self.load[key]
                    for key, owner in self.district.items()
                    if len(key) == 4
                    and owner == 0
                    and key[0] == r
                    and d <= key[1] < d + 14
                    and key[1] % 7 in (0, 6)
                ),
                recent=dict(self.reports[-1].get(r, {})) if self.reports else {},
            )
        return dict(
            round=self.t + 1,
            rounds=ROUNDS,
            day=d,
            monthly=self.day % 28 == 0,
            audits=[x for x in self.audits if x["published_day"] <= d][-6:],
            finance=self.wallet[0].view(d),
            media_remaining_fen=self.ad_left[0],
            regions=regions,
        )

    def schedule(self, a, r, h, s, ch, price, d, earliest, latest, p, other, rng, report, window="any"):
        block = self.homes[r][h][3]
        for date in range(earliest, latest + 1):
            if (window == "weekday" and date % 7 in (0, 6)) or (
                window == "weekend" and date % 7 not in (0, 6)
            ):
                continue
            if date % 7 in (6, 0) and date > d + 1 and h % 100 >= p["early"]:
                continue
            tech = self.technician(a, r, date, s, ch, block, p, other)
            if not tech:
                continue
            source, wage = tech
            fee = price * {"platform": 10, "voucher": 8, "community": 4, "crm": 0}[ch] // 100
            cost = MATERIAL[s] + wage + fee
            key = f"{a}/{r}/{h}/{d}/{date}"
            if not self.wallet[a].hold(key, cost):
                return False
            self.technician(a, r, date, s, ch, block, p, other, True)
            self.orders[date].append(
                (
                    a,
                    r,
                    h,
                    s,
                    ch,
                    price,
                    key,
                    cost,
                    source,
                    wage,
                    fee,
                    ((h * 31 + d * 71 + date * 17 + self.seed) % 999) / 999,
                )
            )
            self.active.add((r, h))
            if a == 0:
                report["booked_" + ch] += 1
                report["booked_" + s] += 1
            return True
        if a == 0:
            report["no_slot_" + ch] += 1
        return False

    def settle(self, d, stats):
        for a, r, h, s, ch, price, key, cost, source, wage, fee, draw in self.orders.pop(d, []):
            self.active.remove((r, h))
            if draw < 0.035:
                self.wallet[a].cancel(key)
                dispatch = min(cost,1600 if source=="shared" else 1500)
                self.wallet[a].spend(dispatch,"no_show")
                if a==0: self.total["dispatch_"+source]+=dispatch
                continue
            refund = draw < (0.09 if source == "flex" else 0.065)
            self.wallet[a].complete(key, d, price, cost, refund)
            self.after[d + 3].append((a, r, h, ch, refund))
            for device in (("ac", "hood") if s == "home" else (s,)):
                key_device = r,h,device
                if key_device in self.completed_devices or key_device not in self.windows:
                    raise RuntimeError("duplicate service or device outside demand pool")
                self.completed_devices.add(key_device)
            estate = self.property.get(r)
            if (not refund and ch == "community" and estate and estate["owner"] == a
                    and d <= estate["until"] and self.homes[r][h][3] == estate["site"]):
                estate["completed"] += 1
            self.completed_jobs[a]+=1
            if not refund:
                self.retained_jobs[a]+=1
                self.paid_clients.add((a,r,h))
            if (a, r, h) not in self.known:
                self.known.add((a, r, h))
                self.client_count[a, r] += 1
            if a == 0:
                stats[r]["completed_" + ch] += 1
                stats[r]["service_" + s] += 1
                stats[r]["jobs_" + source] += 1
                self.total["material_fen"]+=MATERIAL[s]
                self.total["jobs_" + source] += 1
                self.total["piece_pay_" + source] += wage
                self.total["fees_" + ch] += fee
        for a, r, h, ch, refund in self.after.pop(d, []):
            self.trust[a, r] = min(1, max(-1, self.trust[a, r] * 0.995 + (-0.07 if refund else 0.006)))
            if a == 0:
                stats[r][("refund_" if refund else "kept_") + ch] += 1

    def local_channel_spend(self, owner, region, day, channel, authorization):
        share, limit = {"community": (9, 23000), "crm": (6, 6500)}[channel]
        if channel == "crm":
            limit = min(limit, 150 * self.client_count[owner, region])
        return min(authorization * share // 100, self.ad_left[owner],
                   self.wallet[owner].available_fen, limit)

    def day_market(self, r, d, plans, stats):
        rng = Random(f"{self.seed}/{r}/{d}/market")
        p, q = plans
        heat = self.signal(r, d) / 100
        if (d - 1) % 28 == 0 and d <= OPERATING_DAYS:
            self.contract(r, d, p, q)
        if (d-1)%14 == 0:
            self.tender(r, d, plans)
        placements = {ch:self.impressions(r,d,plans,ch,stats) for ch in ("platform","voucher")}
        stats["rival_pay_signal"] = q["pay"]
        sold = [0, 0]
        bookings = [0, 0]
        # Sell-through pressure in each channel is shared by both advertisers.
        budgets = []
        for a, plan in enumerate(plans):
            amounts = {}
            for ch in ("community", "crm"):
                amount = self.local_channel_spend(a, r, d, ch, plan["budget"][ch])
                if self.wallet[a].spend(amount, "channel_" + ch):
                    self.ad_left[a] -= amount
                    amounts[ch] = amount
                    if a == 0:
                        stats["spend_fen_" + ch] += amount
            budgets.append(amounts)
        # One neighbourhood host chooses one service provider for today's local event.
        site = (d // 4 + REGIONS.index(r)) % 75
        host = max(
            (0, 1),
            key=lambda a: budgets[a]["community"]
            * (1 + self.trust[a, r] * 0.2)
            * (1 + 0.03 * sum(self.staff.get((a, r), [0, 0])))
            * rng.uniform(0.82, 1.18),
        )
        events = [plan.get("community_event", {}) for plan in plans]
        sites = [e.get("site", site) for e in events]
        contract = self.property.get(r)
        if contract:
            sites[contract["owner"]] = contract["site"]
            host = contract["owner"]
        allocated = [0, 0]
        # Registrations are sampled from households with an outstanding device in the host neighbourhood.
        attendees = [0, 0]
        for a, event in enumerate(events):
            if event.get("minimum", 0):
                roster = Random(f"{self.seed}/{r}/{sites[a]}/{d}/registration")
                for offset in roster.sample(range(600), 120):
                    h=sites[a]+75*offset
                    if (
                        self.homes[r][h][3] == sites[a]
                        and (r, h) not in self.active
                        and (
                            (self.due(r,h,"ac",d))
                            or (self.due(r,h,"hood",d))
                        )
                    ):
                        attendees[a] += 1
        # Citywide contacts by both shops; a property event additionally reaches its local residents.
        reach_rng=Random(f"{self.seed}/{r}/{d}/reach")
        general=reach_rng.choices(range(len(self.homes[r])),k=1700)
        event_sites=sorted(set(sites))
        local=[site_id+75*reach_rng.randrange(600) for site_id in event_sites for _ in range(110)]
        for pos,h in enumerate(general+local):
            buyer, urgency, loyal, block = self.homes[r][h]
            ac = self.due(r,h,"ac",d) and urgency * heat > 0.21
            hood = self.due(r,h,"hood",d) and buyer > 0.22
            # Common exogenous draws, consumed before branching.
            if (r,h) in self.active or not (ac or hood):
                continue
            draws = [[rng.random() for _ in CHANNELS] for a in (0, 1)]
            noise = rng.random()
            if (r, h) in self.active or not (ac or hood):
                continue
            offers = []
            own_touch = False
            for a, plan in enumerate(plans):
                for k, ch in enumerate(CHANNELS):
                    if pos>=len(general) and ch!="community":
                        continue
                    paid = ch in placements
                    amount = budgets[a].get(ch, 0)
                    if paid:
                        ids, quality = placements[ch][a]
                        if pos not in ids:
                            continue
                    if (not paid and not amount) or (
                        ch == "community"
                        and (
                            (sites[0] == sites[1] and a != host)
                            or block != sites[a]
                            or attendees[a] < events[a].get("minimum", 0)
                            or allocated[a] >= events[a].get("slots", 145)
                        )
                    ):
                        continue
                    if (
                        ch == "crm"
                        and (a, r, h) not in self.known
                        and (a, r, (h + 1) % 45000) not in self.known
                    ):
                        continue
                    if ch == "voucher" and sold[a] >= plan["cap"]:
                        continue
                    reach = 1 if paid else amount / (amount + budgets[1 - a][ch] + 250)
                    affinity = {
                        "platform": 0.13 + 0.72 * urgency,
                        "voucher": 0.75 - 0.58 * urgency,
                        "community": 0.96,
                        "crm": 0.45 + 0.48 * loyal,
                    }[ch]
                    if draws[a][k] >= reach * affinity:
                        continue
                    if a == 0:
                        own_touch = True
                        stats["contacts_" + ch] += 1
                    if paid and (h*37 + d*11 + a*13 + k*19) % 101 >= quality*101:
                        continue
                    wanted = plan.get("products", {}).get(ch, plan["service"])
                    bps = plan["voucher_quote"] if ch == "voucher" else plan["quote"]
                    if ch == "platform":
                        token = (a, r, h)
                        if self.quotes.get(token, (0,))[0] >= d:
                            _, wanted, bps = self.quotes[token]
                        else:
                            self.quotes[token] = (d + 6, wanted, bps)
                    if wanted == "home" and not (ac and hood):
                        # A single-device household must accept a second quote after a bundle advert.
                        if (h*29 + d*7 + k*17) % 100 >= (65 if ch=="crm" else 34):
                            continue
                        wanted = "ac" if ac else "hood"
                    if (wanted == "ac" and not ac) or (wanted == "hood" and not hood):
                        continue
                    if a == 0:
                        stats["qualified_"+ch] += 1
                    # A double-device household may trade down to the more urgent device.
                    options = [wanted]
                    if wanted == "home":
                        options.append("ac" if urgency > 0.55 else "hood")
                    for s in options:
                        price = PRICE[s] * bps // 10000
                        utility = (
                            75 + 230 * urgency * heat + 95 * buyer
                            if s == "ac"
                            else (
                                105 + 255 * buyer + 70 * loyal
                                if s == "hood"
                                else 160 + 365 * urgency * heat + 300 * buyer + 200 * loyal
                            )
                        )
                        utility += self.trust[a, r] * 23 + (25 * loyal if ch == "community" else 0)
                        utility += 25 if ch == "crm" and (a, r, h) in self.known else 0
                        if price > utility * 100:
                            continue
                        utility -= price / 100 + (40 * urgency if ch == "voucher" else 0)
                        if utility > noise * 36:
                            offers.append((utility + draws[a][k], a, s, ch, price))
            if not offers:
                if own_touch:
                    self.losses[r].append((d, h, "offer"))
                continue
            def fulfill(offer):
                _, a, s, ch, price = offer
                if ch == "voucher":
                    delay = 2 + (h + d) % 10
                    self.pending[d + min(delay, plans[a]["valid_days"])].append(
                        (
                            a,
                            r,
                            h,
                            s,
                            ch,
                            price,
                            d + plans[a]["valid_days"],
                            plans[a].get("voucher_days", "any"),
                        )
                    )
                    self.active.add((r, h))
                    sold[a] += 1
                    if a == 0:
                        stats["issued_voucher"] += 1
                    return True
                first = (
                    d + 1
                    if ch != "community"
                    else (d + 1 + (5-d)%7) if contract and contract["owner"]==a
                    else d + events[a].get("lead_days", 1 + ((sites[a] + 2 - d) % 4))
                )
                if ch == "community" and contract and contract["owner"] == a and first > contract["until"]:
                    return False
                last = first if ch == "community" else first + (h % 3)
                if self.schedule(
                    a, r, h, s, ch, price, d, first, last, plans[a], plans[1 - a], rng, stats
                ):
                    bookings[a] += 1
                    allocated[a] += int(ch == "community")
                    return True
                return False

            winner = clear_ranked_offers(offers, fulfill)
            chosen = winner[1] if winner else None
            if own_touch and chosen != 0:
                self.losses[r].append((d, h, "rival" if chosen == 1 else "slots"))
        self.share_gap[r] = .75*self.share_gap[r] + .25*(bookings[0]+sold[0]-bookings[1]-sold[1])
        self.rival_load[r] = 0.55 * self.rival_load[r] + 0.45 * (bookings[1] + sold[1])

    def step(self, action):
        if self.t >= ROUNDS:
            raise RuntimeError("finished")
        self.validate(action)
        for r, p in action.items():
            if p.get("audit", False):
                if not self.wallet[0].spend(18000, "research"):
                    raise RuntimeError("validated research charge failed")
                rng = Random(f"{self.seed}/{r}/{self.day}/audit")
                unique = {
                    h: cause for when, h, cause in self.losses[r] if self.day - 6 <= when <= self.day
                }
                sample = rng.sample(sorted(unique), min(80, len(unique)))
                replies = Counter(
                    unique[h] for h in sample if rng.random() < (0.48 if unique[h] == "rival" else 0.68)
                )
                self.audits.append(
                    dict(
                        region=r, published_day=self.day + 3, sampled=len(sample), reasons=dict(replies)
                    )
                )
        self.last = deepcopy(action)
        reports = {r: Counter() for r in REGIONS}
        for _ in range(3 if self.t % 2 == 0 else 4):
            self.advance(reports, True)
        self.reports.append(reports)
        self.t += 1
        if self.t < ROUNDS:
            for f in self.wallet:
                f.open_day(self.day + 1)
        return deepcopy(reports)

    def advance(self, reports, operating):
        d = self.day + 1
        for f in self.wallet:
            f.open_day(d)
        self.settle(d, reports)
        for a, r, h, s, ch, price, expires, window in self.pending.pop(d, []):
            self.active.remove((r, h))
            plans = (self.last[r], self.peer(r, d))
            ok = self.schedule(
                a,
                r,
                h,
                s,
                ch,
                price,
                d,
                d + 1,
                d + 3,
                plans[a],
                plans[1 - a],
                Random(f"{self.seed}/{r}/{h}/{d}/redeem"),
                reports[r],
                window,
            )
            if not ok and d < expires:
                self.pending[d + 1].append((a, r, h, s, ch, price, expires, window))
                self.active.add((r, h))
            elif not ok:
                self.trust[a,r] = max(-1, self.trust[a,r]-.035)
                if a == 0:
                    reports[r]["expired_voucher"] += 1
        if operating:
            for r in REGIONS:
                self.day_market(r, d, (self.last[r], self.peer(r, d)), reports[r])
        self.day = d

    def finish(self):
        if self.t != ROUNDS:
            raise RuntimeError("incomplete season")
        if self.finished is None:
            stats = {r: Counter() for r in REGIONS}
            for _ in range(CLEARING_DAYS):
                self.advance(stats, False)
            assert not (self.active or self.orders or self.pending or self.after)
            accounts = [f.finish() for f in self.wallet]
            totals = Counter()
            for report in [*self.reports, stats]:
                for row in report.values():
                    totals.update({k: v for k, v in row.items() if k != "rival_pay_signal"})
            if any(mask & self.external[key] for key,mask in self.shared_clean.items()):
                raise RuntimeError("double-booked shared technician")
            allocated = self.total["material_fen"] + sum(v for k,v in self.total.items() if k.startswith(("piece_pay_", "fees_")))
            if allocated != accounts[0]["costs_fen"].get("fulfillment",0):
                raise RuntimeError("service-line cost allocation mismatch")
            self.finished = dict(
                operating_rounds=ROUNDS,
                clearing_rounds=CLEARING_DAYS,
                operating_gain_fen=accounts[0]["operating_gain_fen"],
                demand=dict(resident_households=sum(map(len,self.homes.values())),
                            eligible_households=sum(self.participants.values()),
                            eligible_devices=len(self.windows),completed_devices=len(self.completed_devices),
                            completed_jobs=[self.completed_jobs[a] for a in (0,1)],
                            paid_jobs=[self.retained_jobs[a] for a in (0,1)],
                            paid_households=[sum(a==brand for a,r,h in self.paid_clients) for brand in (0,1)],
                            market_paid_households=len({(r,h) for a,r,h in self.paid_clients}),
                            same_device_repeats=0),
                accounts=accounts,
                channels=dict(totals),
                technicians=dict(self.total),
                shared_hours=dict(
                    total_halfhours=4*3*8*OPERATING_DAYS,
                    other_halfhours=sum(mask.bit_count() for (a,r,d,i),mask in self.external.items() if a==0 and d<=OPERATING_DAYS),
                    cleaning_halfhours=sum(mask.bit_count() for (a,r,d,i),mask in self.shared_clean.items() if a==0 and d<=OPERATING_DAYS),
                    tail_cleaning_halfhours=sum(mask.bit_count() for (a,r,d,i),mask in self.shared_clean.items() if a==0 and d>OPERATING_DAYS)),

                closing_day=self.day,
            )
        return deepcopy(self.finished)
