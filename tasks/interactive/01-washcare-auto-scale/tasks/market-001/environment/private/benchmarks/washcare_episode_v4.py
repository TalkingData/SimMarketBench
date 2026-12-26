"""Trusted V4 washcare market. Public observations are explicit projections of the ledger."""
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from marketing_sim.attention import Request
from marketing_sim.sampling import stream
from marketing_sim.world import build_world
import benchmarks.washcare_episode as v1
import benchmarks.washcare_market_v4 as market_v4
import benchmarks.washcare_v4_rival as rival_module


VERSION = "4.0.0"
ROUNDS, CLEARING_ROUNDS = v1.ROUNDS, v1.CLEARING_ROUNDS
TOTAL_BUDGET_FEN = market_v4.BUDGET_FEN
DAILY_CAP_FEN = 30_000_000
LEARNING_PRIOR_FEN = 1_440_000
FATIGUE_CONTACTS = 56_700
RESEARCH_FEN = 360_000
PRODUCTION = {"edit": (980_000, 2, 1), "reshoot": (2_880_000, 4, 2)}
SLOTS = tuple(f"p{i}" for i in range(1, 7))
GOALS = ("new_customer", "net_sales")
PRODUCTS, CREATIVES = v1.PRODUCTS, v1.CREATIVES
InvalidAction = v1.InvalidAction


def _fields(obj, fields, description):
    if type(obj) is not dict or set(obj) != set(fields):
        raise InvalidAction(description)


def _member(v, choices):
    return type(v) is str and v in choices


def _target_share(estimate, target):
    if not target:
        return 1.
    try:
        multiple = target / 10_000
    except OverflowError:
        # No finite inventory here can deliver even one unit at this target.
        return 0.
    return min(1., estimate / multiple)


def _bookings(value):
    if isinstance(value, list):
        return value
    return [] if value is None else [value]


class Session(v1.Session):
    flexible_actions = False

    def __init__(self, seed, version=VERSION):
        if version != VERSION or type(seed) is not int or seed < 0:
            raise ValueError("unsupported version or seed")
        self.days = market_v4.calendar(seed)
        definition = market_v4.definition(self.days, seed)
        self.opening_seller_cash = definition.balances["wash"]
        self.opening_units = dict(definition.initial_supply.on_hand)
        self.world = build_world(definition, seed=seed)
        self.seed = seed
        digest = sha256(self.world.checkpoint().definition_hash.encode())
        for path in (__file__, market_v4.__file__, rival_module.__file__, v1.__file__):
            digest.update(sha256(Path(path).read_bytes()).digest())
        self.definition_hash = digest.hexdigest()
        self.t, self.rows, self.debug = 0, [], []
        self.orders, self.rival_orders = {}, {}
        self.refunds, self.rival_refunds, self.fatigue = Counter(), Counter(), Counter()
        self.mature, self.rival_days = {}, []
        # The inherited V1 transaction recorder also computes its legacy response;
        # V4 never consults that response when choosing a rival move.
        self.rival_base, self.rival_pressure, self.rival_price = 0, 0, 0
        self.closed = None
        self.rival = rival_module.Rival(seed, definition.populations)
        self.rival_openings, self.public_history = {}, []
        self.promotions, self.refreshes, self.service_book = [], [], []
        self.learning = {}  # true matured SKU/scene outcomes; never plan-level order attribution
        self.assets, self.asset_quality = {}, {}
        self.plan_history = []
        self.plans = {}
        self._reservations = {}
        for sku in PRODUCTS:
            for direction in CREATIVES:
                for variant in ("a", "b"):
                    aid = f"{sku}-{direction}-{variant}"
                    self._install_asset(aid, sku, direction, variant, None, "initial", 1)

    def _budget(self):
        return super()._budget() - sum(item["fee_fen"] for item in self.service_book)

    def _authorization_limit(self):
        return DAILY_CAP_FEN

    def _discounts(self, d):
        return {p["sku"]: p["discount_bps"] for p in self.promotions if p["from_day"] <= d <= p["through_day"]}

    def _opening(self):
        d = self.t + 1
        if d not in self.rival_openings:
            wallet = self.world.market.report("rival")
            stock = self.world.market._supply.on_hand[v1.RIVAL_SKU]
            self.rival_openings[d] = self.rival.opening(d, self.public_history, wallet["budget_remaining"],
                                                       self.days[self.t].prices, stock, wallet["balance"])
        return self.rival_openings[d]

    def _action(self, action):
        if self.flexible_actions and type(action) is dict:
            action = {"campaigns": [], "promotion": None, "refresh": None, "research": None, **action}
        _fields(action, ("campaigns", "promotion", "refresh", "research"), "submit campaigns, promotion, refresh, research")
        plans = action["campaigns"]
        if type(plans) is not list or len(plans) > len(SLOTS):
            raise InvalidAction("choose 0–6 named plans")
        ids, cap = set(), 0
        for p in plans:
            _fields(p, ("id","sku","channel","asset_id","objective","budget_fen","target_net_roas_bps"),
                    "each plan requires id, sku, channel, asset_id, objective, budget_fen and target_net_roas_bps")
            if not (_member(p["id"], SLOTS) and p["id"] not in ids and _member(p["sku"], PRODUCTS)
                    and _member(p["channel"], ("feed","intent")) and _member(p["objective"], GOALS)):
                raise InvalidAction("invalid or repeated plan ID, product, channel or objective")
            if not self._available(p["asset_id"]) or self.assets[p["asset_id"]]["sku"] != p["sku"]:
                raise InvalidAction("use an available asset for the promoted SKU")
            if type(p["budget_fen"]) is not int or p["budget_fen"] < (0 if self.flexible_actions else 1):
                raise InvalidAction("invalid campaign budget")
            target = p["target_net_roas_bps"]
            if type(target) is not int or target < 0 or (not self.flexible_actions and not 10_000 <= target <= 60_000):
                raise InvalidAction("invalid target_net_roas_bps")
            ids.add(p["id"])
            cap += p["budget_fen"]
        d = self.t + 1
        promo = action["promotion"]
        if not self.flexible_actions and isinstance(promo, list):
            raise InvalidAction("expected a single promotion")
        booked = set()
        for item in _bookings(promo):
            _fields(item, ("sku", "discount_bps"), "promotion requires sku and discount_bps")
            discount = item["discount_bps"]
            if not (_member(item["sku"], PRODUCTS) and type(discount) is int and 0 <= discount <= 10_000
                    and (self.flexible_actions or discount in (1000, 2000)) and d + 3 <= ROUNDS):
                raise InvalidAction("invalid discount, SKU or three-day commitment")
            if item["sku"] in booked or any(p["sku"] == item["sku"] and p["through_day"] >= d+1 for p in self.promotions):
                raise InvalidAction("promotion overlaps an earlier same-SKU commitment")
            booked.add(item["sku"])
        refresh = action["refresh"]
        if not self.flexible_actions and isinstance(refresh, list):
            raise InvalidAction("expected a single production order")
        capacity = self._free_capacity()
        for item in _bookings(refresh):
            _fields(item, ("base_asset_id","route"), "refresh requires an available base_asset_id and a route")
            if not self._available(item["base_asset_id"]) or not _member(item["route"], PRODUCTION):
                raise InvalidAction("invalid production base asset or route")
            fee, lead, units = PRODUCTION[item["route"]]
            capacity -= units
            if capacity < 0 or d + lead > ROUNDS:
                raise InvalidAction("insufficient production capacity or delivery outside operating days")
            cap += fee
        research = action["research"]
        if research is not None:
            if not (_member(research, ("demand", "competition")) and d < ROUNDS):
                raise InvalidAction("research releases the following operating morning")
            cap += RESEARCH_FEN
        if cap > min(self._budget(), self._authorization_limit()):
            raise InvalidAction("campaign authorizations plus service fees exceed the available cap")
        return dict(campaigns=sorted((dict(p) for p in plans), key=lambda p: p["id"]),
                    promotion=deepcopy(promo), refresh=deepcopy(refresh), research=research)

    def observe(self):
        if self.t >= ROUNDS:
            raise RuntimeError("all operating days are complete")
        opening = self._opening()
        d = self.t+1
        # Published platform morning index: sample current category interest only;
        # independent of any later cohort outcomes and of the seller's own actions.
        pressure = sum(self.days[self.t].incidence.values())/len(v1.SCENES)
        index = round(100 * max(.05, pressure + stream(self.seed, "v4 morning poll", d).normal(0, .34)))
        return dict(round=d, rounds=ROUNDS, catalog=v1._catalog(), budget_remaining_fen=self._budget(),
                    max_daily_budget_fen=self._authorization_limit(), rival_price_fen=opening["price_fen"],
                    rival_activity=deepcopy(opening["public_activity"]), category_interest_index=index,
                    promotions=[dict(p) for p in self.promotions if p["through_day"] >= d],
                    asset_catalog={aid: dict(meta) for aid,meta in self.assets.items() if self._available(aid)},
                    production_queue=[dict(r) for r in self.refreshes if r["available_day"] > d],
                    production_capacity={"total":2, "available":self._free_capacity()},
                    plan_status={pid: dict(row, learning_stage=self._stage(row)) for pid,row in self.plans.items()},
                    active_discounts_bps=self._discounts(d), reports=deepcopy(self.rows))

    def _install_asset(self, aid, sku, direction, variant, parent, route, available):
        self.assets[aid] = dict(sku=sku, direction=direction, variant=variant, parent_asset_id=parent,
                                route=route, available_day=available)
        for scene in v1.SCENES:
            rng = stream(self.seed, "washcare-v4-production", aid, scene)
            source = self.asset_quality.get((parent,scene), 0.)
            if route == "edit":
                fit = .75*source + rng.normal(.015,.10)
            elif route == "reshoot":
                fit = .23*source + rng.normal(.04,.20)
            else:
                fit = rng.normal(0.,.14)
            self.asset_quality[aid,scene] = max(-.38,min(.38,float(fit)))

    def _available(self, aid):
        return type(aid) is str and aid in self.assets and self.assets[aid]["available_day"] <= self.t+1

    def _free_capacity(self):
        return 2-sum(j["capacity_units"] for j in self.refreshes if j["available_day"] > self.t+1)

    @staticmethod
    def _split(total, weights):
        """Integer allocation within remaining per-plan capacity, preserving every unit."""
        denom = sum(weights.values())
        if not denom:
            return dict.fromkeys(weights, 0)
        portions = {k: total*w//denom for k,w in weights.items()}
        ranking = sorted(weights, key=lambda k:(-(total*weights[k] % denom), k))
        for k in ranking[:total-sum(portions.values())]:
            portions[k] += 1
        return portions

    def _transfer(self, key, prior):
        sku, channel, aid, goal = key
        other_sku, other_channel, other_aid, other_goal = prior
        if sku != other_sku or channel != other_channel:
            return 0.
        if aid == other_aid:
            weight = 1.
        else:
            new, previous = self.assets[aid], self.assets[other_aid]
            if new["parent_asset_id"] == other_aid or previous["parent_asset_id"] == aid:
                child = new if new["parent_asset_id"] == other_aid else previous
                weight = .65 if child["route"] == "edit" else .25
            elif new["direction"] == previous["direction"]:
                weight = .40
            else:
                weight = .15
        return weight*(1. if goal == other_goal else .55)

    def _evidence(self, key):
        outcomes = {s: [0.,0.] for s in v1.SCENES}
        support = 0.
        for age, receipt in enumerate(reversed(self.plan_history[-7:])):
            spend_this_day = 0.
            for (prior, scene), cell in receipt.items():
                transfer = self._transfer(key, prior)*(.85**age)
                spend_this_day += transfer*cell["spend_fen"]
                outcomes[scene][0] += transfer*cell["sample"]
                outcomes[scene][1] += transfer*cell["engaged"]
            support = max(support,spend_this_day)
        return outcomes, support

    def _stage(self, public):
        key = (public["sku"],public["channel"],public["asset_id"],public["objective"])
        evidence, _ = self._evidence(key)
        samples = sum(v[0] for v in evidence.values())
        return "exploring" if samples < 300 else "developing" if samples < 1250 else "established"

    def _estimates(self, key, observations):
        sku, channel, aid, goal = key
        asset = self.assets[aid]
        direction = asset["direction"]
        new = goal == "new_customer"
        estimates = {}
        for scene in v1.SCENES:
            base = v1.PRIOR_ROAS[scene] * (1.20 if channel == "intent" else 1.)
            if new:
                base *= {"care":1.02,"portable":.61,"ritual":1.31}[scene]
            base *= 1+.20*(scene == v1.PRODUCT_SCENE[sku])
            total, cost = LEARNING_PRIOR_FEN*base, LEARNING_PRIOR_FEN
            sku_value = all_value = 0
            for t, matured in self.learning.items():
                if self.t-t <=14:
                    row = matured[scene]
                    net = row["new_associated_net_fen" if new else "associated_net_fen"]
                    total += net
                    cost += row["spend_fen"]
                    sku_value += row["sku_new_net" if new else "sku_net"][sku]
                    all_value += net
            observed_mix = (sku_value+1_000_000)/(all_value+3_000_000)
            samples, successes = observations[scene]
            estimated_engagement = (120*.50+successes)/(120+samples)
            match = 1+.48*(scene == v1.PRODUCT_SCENE[sku])+.26*(scene in v1.CREATIVE_SCENES[sku][direction])
            roas = total/cost
            estimates[scene] = (roas*match*(.68+estimated_engagement)*(.88+.36*observed_mix), roas)
        return estimates

    def _platform(self, plans):
        return self._media_requests(plans, self.world.market._thresholds)

    def _media_requests(self, plans, thresholds):
        groups = defaultdict(list)
        pair_budgets = Counter()
        setting_budgets = Counter()
        for p in plans:
            if p["budget_fen"] == 0:
                continue
            key = (p["sku"],p["channel"],p["asset_id"],p["objective"])
            groups[key, p["target_net_roas_bps"]].append(p)
            pair_budgets[key[:2]] += p["budget_fen"]
            setting_budgets[key] += p["budget_fen"]
        quantities, self._reservations = Counter(), {}
        for (key, target), members in sorted(groups.items()):
            sku, channel, aid, goal = key
            left = {p["id"]:p["budget_fen"] for p in members}
            init = sum(left.values())
            share = init/pair_budgets[sku,channel]
            evidence, support = self._evidence(key)
            estimates = self._estimates(key, evidence)
            samples = sum(v[0] for v in evidence.values())
            confidence = min(1.,samples/1250)
            excess = max(0., 1-1.25*support/setting_budgets[key])
            explore = .12+.40*(1-confidence)+.25*excess
            for scene in sorted(v1.SCENES, key=lambda s:(-estimates[s][0],s)):
                unit = self.days[self.t].prices[channel][scene]
                eligibility = _target_share(estimates[scene][1], target)**1.65
                # The cap is shared by all plans for the same product/channel. Creating
                # two IDs with identical settings changes neither the group nor this share.
                max_n = 120_000 if channel=="intent" else 450_000
                allowed = min(int(max_n*eligibility*share), sum(x//unit for x in left.values()))
                if not allowed:
                    continue
                if channel=="feed":
                    core = round(allowed*(1-explore))
                    lanes = (("feed_core",core),("feed_open",allowed-core))
                else:
                    lanes = (("intent",allowed),)
                band = min(3,int(self.fatigue[sku,aid,scene]/FATIGUE_CONTACTS))
                token = f"{aid}~{goal}"
                wire = v1._wire(sku,token,scene,band)
                direction = self.assets[aid]["direction"]
                threshold = (.75-.17*(scene==v1.PRODUCT_SCENE[sku])-.17*(scene in v1.CREATIVE_SCENES[sku][direction])
                             +.34*band - self.asset_quality[aid,scene])
                thresholds["wash",wire] = max(.01,threshold)
                for lane, qty in lanes:
                    if not qty:
                        continue
                    capacities = {pid:n//unit for pid,n in left.items()}
                    split = self._split(qty, capacities)
                    for pid,n in split.items():
                        left[pid] -= n*unit
                    request_key = (scene,lane,wire)
                    if request_key not in self._reservations:
                        self._reservations[request_key] = (key,Counter())
                    self._reservations[request_key][1].update(split)
                    quantities[request_key] += qty
        requests = []
        for (scene,lane,wire),qty in sorted(quantities.items()):
            unit = self.days[self.t].prices[market_v4.public_channel(lane)][scene]
            requests.append(Request("wash","wash",wire,scene,lane,self.world.next_slot,qty,qty*unit))
        return requests

    def _record_delivery(self, t, media, events, plans):
        columns = ("id","sku","channel","asset_id")
        public = {p["id"]: dict({name:p[name] for name in columns}, impressions=0, spend_fen=0,
                                engagement_sample=0, engaged=0) for p in plans}
        processed = Counter()
        for e in events:
            if e["actor"]=="wash":
                processed[e["audience"],e["channel"],e["creative"]] += e["processed"]
        history = {}
        for row in media:
            if row["actor"] != "wash":
                continue
            scene, lane, wire = row["audience"], row["channel"], row["creative"]
            key, reservations = self._reservations[scene,lane,wire]
            n = row["delivered"]
            successes = processed[scene,lane,wire]
            samples = min(220,n)
            engaged = int(stream(self.seed,"engagement-survey",t,scene,lane,wire).hypergeometric(
                successes,n-successes,samples)) if n else 0
            cell = history.setdefault((key,scene),dict(sample=0,engaged=0,spend_fen=0))
            cell["sample"] += samples
            cell["engaged"] += engaged
            cell["spend_fen"] += row["paid"]
            delivered = self._split(n,reservations)
            sampled = self._split(samples,delivered)
            observed = self._split(engaged,sampled)
            unit = self.days[t].prices[key[1]][scene]
            for pid,taken in delivered.items():
                r = public[pid]
                r["impressions"] += taken
                r["spend_fen"] += taken*unit
                r["engagement_sample"] += sampled[pid]
                r["engaged"] += observed[pid]
        for p in plans:
            pid = p["id"]
            self.plans[pid] = dict(last_active_day=t+1, sku=p["sku"], channel=p["channel"],
                                   asset_id=p["asset_id"], objective=p["objective"],
                                   last_budget_fen=p["budget_fen"],last_spend_fen=public[pid]["spend_fen"])
        # The base accounting observer tracks fatigue by the raw routed creative
        # token. Recombine it across objectives and targets for the physical asset.
        for sku, token, scene in list(self.fatigue):
            if "~" in token:
                aid = token.split("~",1)[0]
                self.fatigue[sku,aid,scene] += self.fatigue.pop((sku,token,scene))
        return [public[pid] for pid in sorted(public)], history

    def step(self, action):
        if self.t >= ROUNDS:
            raise RuntimeError("all operating days are complete")
        action = self._action(action)
        d, today = self.t+1, self.days[self.t]
        enemy = self._opening()
        thresholds = {}
        media = self._media_requests(action["campaigns"], thresholds)
        for p in enemy["requests"]:
            unit = today.prices[p["channel"]][p["scene"]]
            if p["channel"]=="feed":
                core = round(p["quantity"]*(.57 if self.rival.kind=="defend" else .74))
                lanes = (("feed_core",core),("feed_open",p["quantity"]-core))
            else:
                lanes = (("intent",p["quantity"]),)
            for lane,qty in lanes:
                if qty:
                    media.append(Request("rival","rival",p["creative"],p["scene"],lane,self.world.next_slot,qty,qty*unit))
        offers = tuple(market_v4.quotes(self.t,today,enemy["price_fen"],self._discounts(d)))
        promo = action["promotion"]
        announcement = {item["sku"]: item["discount_bps"] for item in _bookings(promo)}
        shopping = market_v4.shopping(today,self.rival.recall(),ROUNDS-self.t,announcement)
        self._advance(media,offers,action,thresholds=thresholds,shopping=shopping)
        return deepcopy(self.rows[-1])

    def _opening_inputs(self, thresholds, shopping, action):
        # Earlier revisions installed daily inputs on the live market.
        if shopping is not None:
            self.world.market._thresholds.update(thresholds)
            self.world.market._demand_periods[self.world.next_slot] = (self.t, shopping)
        return {}

    def _advance(self, requests, quotes, action, *, thresholds=None, shopping=None):
        t, d, slot = self.t, self.t+1, self.world.next_slot
        opening = self._opening_inputs(thresholds, shopping, action)
        super()._advance(requests, quotes, action, **opening)
        market = self.world.market
        media_rows = []
        for r in reversed(market._rows):
            if r["slot"] != slot:
                break
            media_rows.append(r)
        events = []
        for e in reversed(market._events):
            if e["slot"] != slot:
                break
            events.append(e)
        rivals = Counter()
        sponsor, exposure = Counter(), Counter()
        for r in media_rows:
            exposure[r["audience"]] += r["delivered"]
            if r["actor"]=="rival":
                rivals[r["audience"]] += r["paid"]
            else:
                sponsor[r["audience"]] += r["delivered"]
        self.debug[-1].update(rival_spend_by_scene=dict(rivals),
                              actual_brand_recall={f"{s}/{layer}": x for (s,layer), x in self.rival.recall().items()})
        self.debug[-1].pop("rival_pressure", None)
        completed, history = self._record_delivery(t, media_rows, events, action["campaigns"] if action else [])
        self.plan_history.append(history)
        assets = {}
        for row in completed:
            info = assets.setdefault(row["asset_id"], {"impressions":0, "spend_fen":0})
            info["impressions"] += row["impressions"]
            info["spend_fen"] += row["spend_fen"]
        self.rows[-1].update(campaign_delivery=completed, creative_delivery=assets, service_fee_fen=0,
                             refreshed_assets=[],research_result=None)
        if t < ROUNDS:
            discounts = self._discounts(d)
            promotion, refresh, research = action["promotion"], action["refresh"], action["research"]
            for item in _bookings(promotion):
                self.promotions.append(dict(**item, from_day=d+1, through_day=d+3))
            fee = 0
            for index, item in enumerate(_bookings(refresh), 1):
                base = item["base_asset_id"]
                route = item["route"]
                job_fee, lead, units = PRODUCTION[route]
                fee += job_fee
                aid = f"job-{d:02d}" if index == 1 else f"job-{d:02d}-{index}"
                self._install_asset(aid, self.assets[base]["sku"],self.assets[base]["direction"],
                                    "produced",base,route,d+lead)
                self.refreshes.append(dict(asset_id=aid,base_asset_id=base,route=route,booked_day=d,
                                           available_day=d+lead,capacity_units=units,fee_fen=job_fee))
                self.service_book.append(dict(day=d, service="refresh", route=route, fee_fen=job_fee))
            if research:
                self.service_book.append(dict(day=d, service="research", fee_fen=RESEARCH_FEN))
                fee += RESEARCH_FEN
            published = {}
            for s in v1.SCENES:
                n = min(30, exposure[s])
                share = sponsor[s]/exposure[s] if exposure[s] else 0.
                draw = int(stream(self.seed, "public ad library", d, s).binomial(n, share))
                # Empty slots provide no observed sponsored share; standing ad library convention reports zero.
                published[s] = round(draw/n, 2) if n else 0.
            public = dict(day=d, own_prices_fen={sku: price-(price*discounts.get(sku,0)+5000)//10000
                                                for sku, (price, _, _) in PRODUCTS.items()},
                          promotion=discounts,
                          announced_promotions=[dict(p) for p in self.promotions if p["from_day"] > d],
                          sponsored_share_by_scene=published,
                          channel_prices_fen=deepcopy(self.days[t].prices))
            self.public_history.append(public)
            self.rows[-1].update(service_fee_fen=fee, public_market=deepcopy(public),
                                 refreshed_assets=[dict(r) for r in self.refreshes if r["available_day"] == d])
            if research:
                self.rows[-1]["research_result"] = self._poll(research, d, market._demand_history[-1],
                                                             events)
            self.debug[-1]["rival_action"] = deepcopy(self.rival_openings[d])
            self.debug[-1]["rival_type"] = self.rival.kind
        old = t-v1.REFUND_AGE
        matured_rival = None
        if old >= 0 and old < ROUNDS:
            cohort = [(oid,o) for oid,o in self.orders.items() if o.day == old and o.associated]
            rivals_old = [(oid,o) for oid,o in self.rival_orders.items() if o.day == old]
            self.learning[old] = {}
            matured_rival = {}
            for s in v1.SCENES:
                self.learning[old][s] = dict(
                    associated_net_fen=sum((o.units-self.refunds[oid])*o.price for oid,o in cohort if o.scene == s),
                    new_associated_net_fen=sum((o.units-self.refunds[oid])*o.price for oid,o in cohort if o.scene == s and o.new),
                    spend_fen=self.debug[old]["spend"].get(s, 0),
                    sku_net={sku: sum((o.units-self.refunds[oid])*o.price for oid,o in cohort
                                      if o.scene==s and o.sku==sku) for sku in PRODUCTS},
                    sku_new_net={sku: sum((o.units-self.refunds[oid])*o.price for oid,o in cohort
                                          if o.scene==s and o.sku==sku and o.new) for sku in PRODUCTS})
                items = [(oid,o) for oid,o in rivals_old if o.scene == s]
                units = sum(o.units for _,o in items)
                kept = sum(o.units-self.rival_refunds[oid] for oid,o in items)
                net = sum((o.units-self.rival_refunds[oid])*(o.price-240) for oid,o in items)
                ad = self.debug[old]["rival_spend_by_scene"].get(s,0)
                matured_rival[s] = dict(units=units, kept=kept, gross_fen=sum(o.units*o.price for _,o in items),
                                        net_revenue_fen=net, cost_fen=2500*units, ad_spend_fen=ad,
                                        contribution_fen=net-2500*units-ad)
        if t < ROUNDS:
            current = [o for o in self.rival_orders.values() if o.day == t]
            sales = {s: dict(units=sum(o.units for o in current if o.scene == s),
                             gross_fen=sum(o.units*o.price for o in current if o.scene == s),
                             ad_spend_fen=rivals[s]) for s in v1.SCENES}
            self.rival.record(d, events, sales, matured_rival)
        if self.rows[-1]["matured"] is not None:
            self.rows[-1]["matured"]["associated_new_net_gmv_fen"] = sum(
                row["new_associated_net_fen"] for row in self.learning[old].values())

    def _poll(self, kind, d, demand, events):
        report = {}
        for s in v1.SCENES:
            if kind == "demand":
                # Fresh research samples currently eligible shoppers' category activity,
                # including organic shoppers. No future market, type or return is queried.
                group = [r for (scene,_), r in demand["layers"].items() if scene == s]
                # Search processing temporarily tags active people, but the published
                # 'eligible' total includes both active and inactive consumers.
                denominator = sum(r["eligible"] for r in group)
                num = sum(r["new"] for r in group)
                size = min(1000, denominator)
                observed = int(stream(self.seed, "panel demand", d, s).hypergeometric(num, denominator-num, size)
                               ) if size else 0
                report[s] = dict(sample=size, shopping_today=observed)
            else:
                by_channel = {}
                for channel in ("feed", "intent"):
                    rows = [e for e in events if e["audience"] == s and market_v4.public_channel(e["channel"]) == channel]
                    total = sum(e["delivered"] for e in rows)
                    competitor = sum(e["delivered"] for e in rows if e["actor"] == "rival")
                    size = min(300, total)
                    observed = int(stream(self.seed, "panel ads", d, s, channel).hypergeometric(
                        competitor, total-competitor, size)) if size else 0
                    by_channel[channel] = dict(sample=size, rival_impressions=observed)
                report[s] = by_channel
        return dict(kind=kind, measured_day=d, release_day=d+1, by_context=report)

    def finish(self):
        if self.t < ROUNDS:
            raise RuntimeError("all operating decisions are required")
        if self.closed is not None:
            return deepcopy(self.closed)
        while self.t < ROUNDS + CLEARING_ROUNDS:
            self._advance([], (), None)
        new = v1._account([(oid, o) for oid, o in self.orders.items() if o.new], self.refunds)
        existing = v1._account([(oid, o) for oid, o in self.orders.items() if not o.new], self.refunds)
        all_customers = v1._account(self.orders.items(), self.refunds)
        media = sum(row["media_spend_fen"] for row in self.rows)
        receipts = {kind: sum(item["fee_fen"] for item in self.service_book if item["service"] == kind)
                    for kind in ("research", "refresh")}
        fees = sum(receipts.values())
        marketing = media + fees
        audit = self.world.market.audit()
        last = audit["trade_history"][-1]
        cash_delta = audit["balances"]["wash"] - self.opening_seller_cash
        # Retained orders can owe more in channel fees than their entire selling price.
        # The merchant settles the remainder from operating cash outside the customer payout.
        channel_invoice = sum((PRODUCTS[o.sku][2] - o.price) * (o.units - self.refunds[oid])
                              for oid, o in self.orders.items() if o.price < PRODUCTS[o.sku][2])
        seller_cash_change = cash_delta - fees - channel_invoice
        stock_used = {sku: self.opening_units[sku] - audit["supply_state"]["on_hand"][sku] for sku in PRODUCTS}
        stock_cost = sum(n * PRODUCTS[sku][1] for sku, n in stock_used.items())
        closed = not (last["clearing"] or last["returns"]["refund_due"] or last["returns"]["in_transit"]
                      or last["totals"]["pending"] or audit["trade_state"]["payables"]
                      or audit["trade_state"]["return_lots"])
        total_gain = all_customers["contribution_fen"] - marketing
        if not (closed and stock_cost == all_customers["cost_fen"] and
                seller_cash_change - stock_cost == total_gain and
                fees == sum(row["service_fee_fen"] for row in self.rows) and
                TOTAL_BUDGET_FEN - marketing == self._budget() >= 0 and
                all(new[k] + existing[k] == all_customers[k] for k in v1._FIELDS) and len(self.mature) == ROUNDS):
            raise RuntimeError("V4 actual cash, goods, orders and marketing charges failed to reconcile")
        self.closed = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS,
                           operating_gain_fen=new["contribution_fen"]-marketing, reconciliation=dict(
                               new_customers=new, existing_customers=existing, all_customers=all_customers,
                               media_spend_fen=media, service_fees_fen=fees, marketing_spend_fen=marketing,
                               service_provider_receipts_fen=receipts, service_payments=deepcopy(self.service_book),
                               all_operating_gain_fen=total_gain, world_seller_cash_change_fen=cash_delta,
                               seller_cash_change_fen=seller_cash_change, consumed_stock=stock_used,
                               stock_cost_fen=stock_cost, clearing_fen=last["clearing"],
                               unpaid_refunds_fen=last["returns"]["refund_due"], all_settled=closed,
                               clearing_reports=self.rows[ROUNDS:]))
        if self.flexible_actions:
            self.closed["reconciliation"]["merchant_channel_invoice_fen"] = channel_invoice
        return deepcopy(self.closed)
