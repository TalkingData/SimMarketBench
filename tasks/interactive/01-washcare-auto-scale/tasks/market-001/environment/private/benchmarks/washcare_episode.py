"""Private, versioned simulation for the washcare automatic-delivery task."""
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from math import tanh
from pathlib import Path
import random

from marketing_sim.attention import Pool, Request, Slot
from marketing_sim.demand import DemandPeriod, DemandRules
from marketing_sim.supply import SupplyPeriod, SupplySKU, SupplyState
from marketing_sim.trade import Quote, ReturnPolicy
from marketing_sim.trade_market import TradePeriod
from marketing_sim.world import WorldDefinition, build_world

VERSION = "1.0.0"
ROUNDS = 28
CLEARING_ROUNDS = 4
TOTAL_BUDGET_FEN = 360_000
DAILY_CAP_FEN = 20_000
CREATIVES = ("proof", "routine", "offer")
# Price, inventory carrying cost per nonrecoverable unit and retained channel fee.
PRODUCTS = {"basic": (5900, 2180, 295), "travel": (2990, 1190, 150),
            "premium": (9900, 4150, 495)}
SCENES = ("care", "portable", "ritual")
LAYERS = ("new_match", "new_broad", "existing")
PRODUCT_SCENE = {"basic": "care", "travel": "portable", "premium": "ritual"}
# The nine public assets have different content even when their format names match.
CREATIVE_SCENES = {"basic": {"proof": ("care",), "routine": ("care", "ritual"), "offer": ("portable",)},
                   "travel": {"proof": ("care",), "routine": ("portable",), "offer": ("portable",)},
                   "premium": {"proof": ("care", "ritual"), "routine": ("ritual",), "offer": ("ritual",)}}
PRIOR_ROAS = {"care": 2.6, "portable": 2.0, "ritual": 2.35}
RIVAL_SKU = "rival_set"
STOCK = 30_000
SELLER_CASH = 5_000_000
REFUND_AGE = 4


class InvalidAction(ValueError):
    """The participant's submitted campaign cannot be executed."""


def _catalog():
    return {sku: dict(price_fen=p, unit_cost_fen=c, retained_fee_fen=f,
                      creatives=list(CREATIVES)) for sku, (p, c, f) in PRODUCTS.items()}


def _wire(sku, creative, scene, fatigue):
    return f"{sku}/{creative}/{scene}/{fatigue}"


def _rng(seed, label):
    return random.Random(f"washcare-{VERSION}-{seed}-{label}")


@dataclass(frozen=True)
class _Day:
    media_prices: dict
    supply: dict
    depth: dict
    preference: dict
    incidence: float


def _calendar(seed):
    rng = _rng(seed, "market")
    depth = {scene: rng.randint(35, 170) for scene in SCENES}
    taste = {scene: rng.uniform(-.30, .30) for scene in SCENES}
    days = []
    for t in range(ROUNDS):
        if t % 5 == 0:
            favored = rng.choice(SCENES)
            demand = rng.uniform(.8, 1.25)
            supply = rng.uniform(.76, 1.12)
        taste = {s: .74 * taste[s] + (.22 if s == favored else -.10) + rng.uniform(-.12, .12)
                 for s in SCENES}
        days.append(_Day(
            {s: rng.randint(15, 24) + int(3 * demand) for s in SCENES},
            {s: min(.98, supply * rng.uniform(.76, .94)) for s in SCENES},
            {s: max(20, round(depth[s] * rng.uniform(.84, 1.16))) for s in SCENES},
            dict(taste), demand))
    return days


def _definition(days):
    people = {s: {"new_match": 1650, "new_broad": 3100, "existing": 1050} for s in SCENES}
    slots, shopping = [], {}
    for t in range(ROUNDS + CLEARING_ROUNDS):
        key = f"d{t+1}"
        day = days[t] if t < ROUNDS else None
        pools = tuple(Pool(s, "feed", "media", day.media_prices[s], 1,
                           {k: (v, day.supply[s]) for k, v in
                            {"new_match": 190, "new_broad": 365, "existing": 165}.items()},
                           priority_limits={"new_match": min(190, day.depth[s]), "existing": 65})
                      for s in SCENES) if day else ()
        slots.append(Slot(key, t, t+1, pools))
        rules = {}
        for s in SCENES:
            for layer in LAYERS:
                intensity = {"new_match": .052, "new_broad": .023, "existing": .048}[layer]
                rules[s, layer] = DemandRules(
                    trigger_probability=intensity * day.incidence if day else 0,
                    lifetime=1, shelf_discovery=.21 if layer == "existing" else .033,
                    recall=(0., .70, .97), exit_weight=2., price_sensitivity=.00011)
        shopping[key] = DemandPeriod((), rules)
    thresholds = {}
    for sku, preferred in PRODUCT_SCENE.items():
        for creative, relevant in CREATIVE_SCENES[sku].items():
            for s in SCENES:
                for fatigue in range(4):
                    thresholds["wash", _wire(sku, creative, s, fatigue)] = (
                        .75 - .17 * (s == preferred) - .17 * (s in relevant) + .34 * fatigue)
    accounts = {(s, layer): "buyers" for s in SCENES for layer in LAYERS}
    stock = {sku: STOCK for sku in (*PRODUCTS, RIVAL_SKU)}
    return WorldDefinition(
        id="washcare-auto", version=VERSION, populations=people, slots=tuple(slots),
        balances={"wash": SELLER_CASH, "rival": SELLER_CASH, "buyers": 1_000_000_000,
                  "store": 0, "media": 0}, budgets={"wash": TOTAL_BUDGET_FEN, "rival": 900_000},
        tracked_brand="wash", thresholds=thresholds, scale=.20, decay=.60,
        sensitivities={"feed": .12}, memory_half_life_days=3.,
        demand_periods=shopping, buyer_accounts=accounts,
        supply_products={sku: SupplySKU("line", delivery_resource="ship") for sku in stock},
        initial_supply=SupplyState({"line": 0}, dict.fromkeys(stock, 0), stock),
        supply_periods={slot.id: SupplyPeriod({"ship": STOCK}) for slot in slots},
        trade_periods={slot.id: TradePeriod() for slot in slots})


def _quotes(t, day, rival_price):
    for s in SCENES:
        for layer in LAYERS:
            for sku, (price, _, fee) in PRODUCTS.items():
                matched = PRODUCT_SCENE[sku] == s
                fit = (.30 + 1.45 * matched + day.preference[PRODUCT_SCENE[sku]]
                       + .40 * (layer == "existing") - .55 * (layer == "new_broad"))
                rate = (.07 + .12 * (not matched) + .13 * (layer == "new_broad")
                        + .08 * (sku == "premium") - .035 * (layer == "existing"))
                yield Quote(f"{t}.{s}.{layer}.{sku}", "wash", "store", sku, "wash", sku,
                            "ship", price, t, t, layers={(s, layer)}, first=t, last=t, fee=fee,
                            fit=fit, settlement_lag=2, return_policy=ReturnPolicy(rate, 2, 1, 1, 0.))
            yield Quote(f"{t}.{s}.{layer}.rival", "rival", "store", RIVAL_SKU, "rival",
                        RIVAL_SKU, "ship", rival_price, t, t, layers={(s, layer)}, first=t, last=t,
                        fee=240, fit=1.34, settlement_lag=2,
                        return_policy=ReturnPolicy(.13, 2, 1, 1, 0.))


@dataclass(frozen=True)
class _Order:
    day: int
    scene: str
    new: bool
    sku: str
    units: int
    associated: bool
    price: int


_FIELDS = ("signed_orders", "kept_orders", "refund_orders", "gross_fen", "refund_fen",
           "channel_fee_fen", "cost_fen", "contribution_fen")


def _account(orders, refunded):
    book = dict.fromkeys(_FIELDS, 0)
    for oid, order in orders:
        n = order.units
        r = refunded[oid]
        _, cost, fee = PRODUCTS[order.sku]
        book["signed_orders"] += n
        book["kept_orders"] += n-r
        book["refund_orders"] += r
        book["gross_fen"] += n * order.price
        book["refund_fen"] += r * order.price
        book["channel_fee_fen"] += (n-r) * fee
        book["cost_fen"] += n * cost  # opened washcare stock is written off on return
    book["contribution_fen"] = (book["gross_fen"] - book["refund_fen"]
                                - book["channel_fee_fen"] - book["cost_fen"])
    return book


class Session:
    def __init__(self, seed, version=VERSION):
        if version != VERSION or type(seed) is not int or seed < 0:
            raise ValueError("unsupported version or seed")
        self.days = _calendar(seed)
        self.world = build_world(_definition(self.days), seed=seed)
        self.definition_hash = sha256((self.world.checkpoint().definition_hash
                                       + sha256(Path(__file__).read_bytes()).hexdigest()).encode()).hexdigest()
        self.t = 0
        self.rows = []
        self.debug = []
        self.orders = {}
        self.refunds = Counter()
        self.fatigue = Counter()
        self.mature = {}
        self.rival_base = _rng(seed, "rival").randint(88, 190)
        self.rival_pressure = self.rival_base
        self.rival_price = 5590
        self.rival_orders = {}
        self.rival_refunds = Counter()
        self.rival_days = []
        self.closed = None

    def _budget(self):
        return self.world.market.report("wash")["budget_remaining"]

    def _action(self, action):
        if type(action) is not dict or action.keys() != {"sku", "creatives", "budget_fen", "target_net_roas_bps"}:
            raise InvalidAction("submit exactly sku, creatives, budget_fen, target_net_roas_bps")
        sku, chosen = action["sku"], action["creatives"]
        if type(sku) is not str or sku not in PRODUCTS:
            raise InvalidAction("unknown SKU")
        if (type(chosen) is not list or not 1 <= len(chosen) <= 3
                or any(type(a) is not str or a not in CREATIVES for a in chosen)
                or len(set(chosen)) != len(chosen)):
            raise InvalidAction("choose 1–3 distinct supported creatives")
        budget, target = action["budget_fen"], action["target_net_roas_bps"]
        if type(budget) is not int or not 0 <= budget <= min(self._budget(), DAILY_CAP_FEN):
            raise InvalidAction("budget_fen exceeds available campaign limits or is not an integer")
        if type(target) is not int or not 10_000 <= target <= 60_000:
            raise InvalidAction("target_net_roas_bps must be an integer in 10000..60000")
        return dict(sku=sku, creatives=sorted(chosen), budget_fen=budget, target_net_roas_bps=target)

    def _platform(self, action):
        day = self.days[self.t]
        sku, assets = action["sku"], action["creatives"]
        estimated = {}
        for s in SCENES:
            # Only released completed cohorts train this automatic allocator. A matured
            # association is a purchase with surviving ad memory, not causal increment.
            priors = PRIOR_ROAS[s] + .55 * (PRODUCT_SCENE[sku] == s)
            spend = value = 0
            for t in range(max(0, self.t-14), self.t):
                if t in self.mature:
                    row = self.mature[t][s]
                    spend += row["spend_fen"]
                    value += row["associated_net_gmv_fen"]
            roas = (2800 * priors + value) / (2800 + spend)
            match = 1 + .62 * (s == PRODUCT_SCENE[sku]) + .40 * sum(s in CREATIVE_SCENES[sku][a] for a in assets)/len(assets)
            estimated[s] = (roas, roas * match)
        ordered = sorted(SCENES, key=lambda s: (-estimated[s][1], s))
        remaining = action["budget_fen"]
        target = action["target_net_roas_bps"] / 10000
        requests = []
        for s in ordered:
            unit = day.media_prices[s]
            # A high target admits fewer opportunities. Cheap first inventory in each
            # scene is finite; the balance can be offered to a less compatible scene.
            confidence = min(1., (estimated[s][0] / target) ** 2)
            limit = round((185 + 175 * min(2., estimated[s][1] / 4)) * confidence)
            quantity = min(remaining // unit, limit)
            remaining -= quantity * unit
            bands = {a: min(3, int(self.fatigue[sku, a, s] / 63)) for a in assets}
            weights = {a: (1.6 if s in CREATIVE_SCENES[sku][a] else 1.) / (1 + .55*bands[a])
                       for a in assets}
            quotas = {a: quantity*w/sum(weights.values()) for a, w in weights.items()}
            counts = {a: int(q) for a, q in quotas.items()}
            for a in sorted(assets, key=lambda a: (counts[a]-quotas[a], a))[:quantity-sum(counts.values())]:
                counts[a] += 1
            for asset, n in counts.items():
                if n:
                    band = bands[asset]
                    requests.append(Request("wash", "wash", _wire(sku, asset, s, band),
                                            s, "feed", self.world.next_slot, n, n*unit))
        return requests

    def _rival(self):
        return [Request("rival", "rival", "campaign", s, "feed", self.world.next_slot,
                        self.rival_pressure, self.rival_pressure * self.days[self.t].media_prices[s])
                for s in SCENES]

    def observe(self):
        if self.t >= ROUNDS:
            raise RuntimeError("all operating days are complete")
        return dict(round=self.t+1, rounds=ROUNDS, catalog=_catalog(), budget_remaining_fen=self._budget(),
                    max_daily_budget_fen=DAILY_CAP_FEN, rival_price_fen=self.rival_price,
                    reports=deepcopy(self.rows))

    def step(self, action):
        if self.t >= ROUNDS:
            raise RuntimeError("all operating days are complete")
        clean = self._action(action)
        requests = self._platform(clean) + self._rival()
        self._advance(requests, tuple(_quotes(self.t, self.days[self.t], self.rival_price)), clean)
        return deepcopy(self.rows[-1])

    def _advance(self, requests, quotes, action, **opening):
        t, slot = self.t, self.world.next_slot
        self.world.step(slot, requests=requests, quotes=quotes, **opening)
        market = self.world.market
        # Trusted read of only the committed period. market.audit() copies the entire
        # episode and is reserved for final reconciliation; do not expose these records.
        trade = market._trade_history[-1]
        batches = market._demand_history[-1]["intent_batches"]
        events = []
        for event in reversed(market._events):
            if event["slot"] != slot:
                break
            if event["actor"] == "wash":
                events.append(event)
        costs = Counter()
        assets = {}
        for row in market.report("wash")["rows"]:
            if row["slot"] == slot:
                costs[row["audience"]] += row["paid"]
                asset = row["creative"].split("/")[1]
                item = assets.setdefault(asset, {"impressions": 0, "spend_fen": 0})
                item["impressions"] += row["delivered"]
                item["spend_fen"] += row["paid"]
        rival_spend = sum(row["paid"] for row in market.report("rival")["rows"] if row["slot"] == slot)
        for key in list(self.fatigue):
            self.fatigue[key] *= .64
        for e in events:
            sku, asset, scene, _ = e["creative"].split("/")
            self.fatigue[sku, asset, scene] += e["delivered"]
        for b in batches:
            oid = b["order_id"]
            row = trade["orders"][oid]
            if not row["delivered"]:
                continue
            scene, layer = b["layer"]
            order = _Order(t, scene, layer != "existing", b["sku"], row["delivered"],
                           b["memory"] > 0, row["price"])
            ledger = self.orders if row["seller"] == "wash" else self.rival_orders
            ledger[oid] = order
        for r in trade["returns"]["refunds"]:
            ledger = self.refunds if r["seller"] == "wash" else self.rival_refunds
            ledger[r["order_id"]] += r["units"]
        delivery = Counter()
        for e in events:
            delivery[e["layer"]] += e["delivered"]
        self.debug.append(dict(day=t+1, spend=dict(costs), delivery=dict(delivery),
                               processed=sum(e["processed"] for e in events),
                               reserve_by_scene={s: sum(r.quantity for r in requests
                                                         if r.actor == "wash" and r.audience == s)
                                                 for s in SCENES},
                               rival_pressure=self.rival_pressure, rival_spend_fen=rival_spend))
        self.rival_days.append(rival_spend)
        signed = [(oid, o) for oid, o in self.orders.items() if o.day == t]
        gross = _account(signed, self.refunds)
        own_refunds = [r for r in trade["returns"]["refunds"] if r["seller"] == "wash"]
        partial = {}
        for stage in ("requested", "inspected"):
            own = [r for r in trade["returns"][stage] if r["seller"] == "wash"]
            partial[stage + "_units"] = sum(r["units"] for r in own)
            partial[stage + "_fen"] = sum(r["units"] * self.orders[r["order_id"]].price for r in own)
        refund_fen = sum(r["amount"] for r in own_refunds)
        new_refund_fen = sum(r["amount"] for r in own_refunds if self.orders[r["order_id"]].new)
        closed_day = t - REFUND_AGE
        mature_report = None
        if closed_day >= 0 and closed_day < ROUNDS:
            cohort = [(oid, o) for oid, o in self.orders.items() if o.day == closed_day]
            self.mature[closed_day] = {}
            for s in SCENES:
                net = sum((o.units-self.refunds[oid])*o.price for oid, o in cohort
                          if o.scene == s and o.associated)
                self.mature[closed_day][s] = dict(associated_net_gmv_fen=net,
                                                  spend_fen=self.debug[closed_day]["spend"].get(s, 0))
            new_final = _account([(oid, o) for oid, o in cohort if o.new], self.refunds)
            mature_report = dict(order_day=closed_day+1, new_customers=new_final,
                                 all_customers=_account(cohort, self.refunds),
                                 by_sku={sku: {label: _account([(oid, o) for oid, o in cohort
                                                               if o.sku == sku and o.new == new], self.refunds)
                                                for label, new in (("new", True), ("existing", False))}
                                         for sku in PRODUCTS},
                                 ad_associated_net_gmv_fen=sum(row["associated_net_gmv_fen"]
                                                              for row in self.mature[closed_day].values()))
            rival = [(oid, o) for oid, o in self.rival_orders.items() if o.day == closed_day]
            rival_gain = sum((o.units-self.rival_refunds[oid])*(o.price-240) - o.units*2500
                             for oid, o in rival) - self.rival_days[closed_day]
            # A signed and fully matured own book is the only endogenous signal.
            magnitude = tanh((rival_gain - 530_000)/300_000)
            self.rival_pressure = round(self.rival_base*(1 + .75*magnitude))
            self.rival_price = 5590 + round(360*magnitude)
        new_signed = _account([(oid, o) for oid, o in signed if o.new], self.refunds)
        self.rows.append(dict(day=t+1, action=deepcopy(action), media_spend_fen=sum(costs.values()),
                              impressions=sum(delivery.values()), signed_orders=gross["signed_orders"],
                              gross_gmv_fen=gross["gross_fen"], new_orders=new_signed["signed_orders"],
                              new_gross_gmv_fen=new_signed["gross_fen"],
                              creative_delivery=assets, signed_by_sku={sku: sum(o.units for _, o in signed if o.sku == sku)
                                             for sku in PRODUCTS}, after_sales=partial,
                              posted_refund_fen=refund_fen, posted_new_refund_fen=new_refund_fen,
                              matured=mature_report))
        self.t += 1

    def finish(self):
        if self.t < ROUNDS:
            raise RuntimeError("all operating decisions are required")
        if self.closed is not None:
            return deepcopy(self.closed)
        while self.t < ROUNDS + CLEARING_ROUNDS:
            self._advance([], (), None)
        new = _account([(oid, o) for oid, o in self.orders.items() if o.new], self.refunds)
        existing = _account([(oid, o) for oid, o in self.orders.items() if not o.new], self.refunds)
        all_customers = _account(self.orders.items(), self.refunds)
        adcost = sum(row["media_spend_fen"] for row in self.rows)
        audit = self.world.market.audit()
        last = audit["trade_history"][-1]
        cash_delta = audit["balances"]["wash"] - SELLER_CASH
        pending_cash = last["clearing"]
        pending_refunds = last["returns"]["refund_due"]
        gain = new["contribution_fen"] - adcost
        goods_cost = all_customers["cost_fen"]
        closed = not (pending_cash or pending_refunds or last["returns"]["in_transit"]
                      or audit["trade_state"]["payables"] or audit["trade_state"]["return_lots"])
        stock_used = {sku: STOCK - audit["supply_state"]["on_hand"][sku] for sku in PRODUCTS}
        stock_cost = sum(n * PRODUCTS[sku][1] for sku, n in stock_used.items())
        total_gain = all_customers["contribution_fen"] - adcost
        if not (closed and goods_cost == stock_cost and cash_delta - stock_cost == total_gain
                and all(new[k] + existing[k] == all_customers[k] for k in _FIELDS)
                and len(self.mature) == ROUNDS):
            raise RuntimeError("washcare accounting did not reconcile")
        self.closed = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS,
                           operating_gain_fen=gain, reconciliation=dict(
                               new_customers=new, existing_customers=existing, all_customers=all_customers,
                               media_spend_fen=adcost, all_operating_gain_fen=total_gain,
                               seller_cash_change_fen=cash_delta, consumed_stock=stock_used,
                               stock_cost_fen=stock_cost, clearing_fen=pending_cash,
                               unpaid_refunds_fen=pending_refunds, all_settled=closed,
                               clearing_reports=self.rows[ROUNDS:]))
        return deepcopy(self.closed)
