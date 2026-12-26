"""One apparel broadcast, followed by ten contractual settlement dates on the shared World."""

from copy import deepcopy
from functools import cached_property, lru_cache
from hashlib import sha256
from math import log
from pathlib import Path

import numpy as np

from marketing_sim import (
    adstock,
    macro,
    calendar_market,
    demand,
    operating_account,
    retail_orders,
    sampling,
    stock_limited_choice,
    supply,
    world,
)
from marketing_sim.demand import DemandRules, Offer
from marketing_sim.stock_limited_choice import StockLimitedChoice

VERSION = "1.0.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = 18, 1, 10
ITEMS = ("tee", "shirt", "jacket", "trousers", "skirt", "vest")
LIST = (99, 179, 329, 229, 169, 139)
COST = (37, 76, 158, 94, 62, 51)
SIZE = ("S", "M", "L")
STOCK = ((180, 250, 135), (112, 174, 94), (48, 85, 49), (105, 144, 75), (84, 125, 68), (65, 95, 52))
FIXED_FEN = 4400000
# Everyday, workwear and outfit shoppers have different product preferences.
TASTE = np.array(
    [
        [1.7, 0.8, 0.43, 0.88, 0.64, 0.98],
        [0.43, 1.4, 1.65, 1.35, 0.62, 0.55],
        [0.65, 0.88, 0.86, 0.55, 1.45, 1.55],
    ]
)
DETAILS = ("overview", "fit", "fabric", "styling")


class InvalidAction(ValueError):
    pass


class RecordedDraw:
    def __init__(self, rules, key):
        self.rules, self.key = rules, key

    def multinomial(self, size, probabilities):
        r = self.rules
        counts = r.condition(
            self.key,
            lambda: (
                sampling.stream(r.seed, self.key, r.period).multinomial(size, probabilities).tolist()
            ),
        )
        if sum(counts) != size or len(counts) != len(probabilities) or any(n < 0 for n in counts):
            raise ValueError("cohort does not match its recorded choice")
        return counts


class Rules:
    calendar_conditions = None

    def __init__(self, seed):
        self.seed = seed
        self.room = None
        peer_opening = ((530, 690, 440), (430, 650, 510))
        opening = {
            f"{item}/{size}": qty
            for item, row in zip((*ITEMS, "peer0", "peer1"), (*STOCK, *peer_opening))
            for size, qty in zip(SIZE, row)
        }
        self.products = {key: supply.SupplySKU("room", delivery_resource="pack") for key in opening}
        self.plan = supply.SupplyPeriod({"pack": sum(opening.values())})
        self.inventory = supply.SupplyState({"room": 0}, {}, opening, next_period=1)
        self.peers = [operating_account.OperatingAccount(n) for n in (650000, 850000)]
        self.accounts = self.peers
        self.peer_price = [119, 209]
        self.peer_group = [0, 1]
        self.sales = retail_orders.RetailSales()
        self.queues = {"returns": self.sales.due}
        self.cost_by_lot = {}
        self.goods_cost = 0
        self.period = 1
        self.feature = 0
        self.demo = "overview"
        self.repeats = 0
        self.explained = adstock.Adstock(np.zeros(len(ITEMS)), retention=0.78)
        self.expect_discount = 0.0
        self.last = {}
        self.finished = None

    @cached_property
    def opening_conditions(self):
        rng = sampling.stream(self.seed, "apparel-opening")
        terms = dict(
            appeal=float(rng.uniform(0.64, 1.44)),
            fit_risk=float(rng.uniform(0.13, 0.38)),
            discount_pull=float(rng.uniform(0.55, 1.55)),
            theme=rng.uniform(0.55, 1.55, 6).tolist(),
            rival_style=rng.uniform(0.6, 1.45, 2).tolist(),
        )
        terms["cycle"] = (
            "weak" if sampling.stream(self.seed, "consumption-cycle").random() < 0.42 else "normal"
        )
        # Each third of the evening draws a different mixture of viewers.
        waves = rng.dirichlet([1.3, 1.3, 1.3], 3)
        counts = rng.multinomial(int(rng.integers(6800, 10500)), rng.dirichlet(np.full(ROUNDS, 9.0)))
        sizes = rng.dirichlet([9, 14, 9])
        arrivals = [
            rng.multinomial(n, np.outer(waves[i // 6], sizes).ravel()).reshape(3, 3).tolist()
            for i, n in enumerate(counts)
        ]
        return {"terms": terms, "arrivals": arrivals}

    def condition(self, key, fn):
        return self.calendar_conditions.get(key, fn)

    def validate(self, a):
        if not isinstance(a, dict) or a.keys() - {"item", "pair", "demo", "price_yuan", "coupon_yuan"}:
            raise InvalidAction("unknown action field")
        item = a.get("item", ITEMS[self.feature])
        pair = a.get("pair")
        if item not in ITEMS or (pair is not None and (pair not in ITEMS or pair == item)):
            raise InvalidAction("unknown or duplicate merchandise")
        if a.get("demo", "overview") not in DETAILS:
            raise InvalidAction("unknown demonstration")
        price = a.get("price_yuan", sum(LIST[ITEMS.index(x)] for x in (item, pair) if x is not None))
        coupon = a.get("coupon_yuan", 0)
        if (
            type(price) is not int
            or type(coupon) is not int
            or not 1 <= price <= 2**53 - 1
            or not 0 <= coupon < price
        ):
            raise InvalidAction("invalid price or coupon")
        return ITEMS.index(item), ([] if pair is None else [ITEMS.index(pair)]), price, coupon

    def begin(self, a):
        i, self.pair, self.price, self.coupon = self.validate(a)
        if self.period == 1:
            opening = self.condition("opening/market", lambda: self.opening_conditions)
            self.terms = opening["terms"]
            self.cycle = macro.BusinessCycle(((0.0, self.terms["cycle"]),))
            self.arrivals = opening["arrivals"]
            self.room = self.opening_arrivals = np.asarray(self.arrivals[0])
        self.repeats = self.repeats + 1 if self.period > 1 and i == self.feature else 0
        self.feature, self.demo = i, a.get("demo", "overview")

    def quantities(self, item):
        return [self.inventory.on_hand[f"{item}/{size}"] for size in SIZE]

    def view(self, actor):
        if actor != "operator" or self.period > ROUNDS:
            raise ValueError("no open broadcast segment")
        if self.room is None:
            self.room = self.opening_arrivals = np.asarray(self.opening_conditions["arrivals"][0])
        return dict(
            round=self.period,
            rounds=ROUNDS,
            online=int(self.room.sum()),
            new_visitors=int(self.opening_arrivals.sum()),
            featured=ITEMS[self.feature],
            rack={k: self.quantities(k) for k in ITEMS},
            peer_prices_yuan=self.peer_price.copy(),
            receipt=deepcopy(self.last),
        )

    def peer_proposals(self):
        old = self.last
        proposals = []
        for j, account in enumerate(self.peers):
            group = (self.period // (3 + j) + j) % 3
            pressure = bool(
                old
                and old["orders"] > 15
                and old["paid_price_yuan"]
                < 0.92
                * (
                    LIST[ITEMS.index(old["item"])]
                    + (LIST[ITEMS.index(old["pair"])] if old["pair"] else 0)
                )
            )
            campaign = (pressure or (self.period + j) % 4 == 0) and sum(
                self.quantities(f"peer{j}")
            ) > 100
            amount = round((195 + 65 * pressure) * self.terms["rival_style"][j]) * 100
            campaign = campaign and account.cash >= amount
            proposals.append([group, (119, 209)[j] - (25 if campaign else 0), amount if campaign else 0])
        return proposals

    def trade(self, venue, period):
        i, demo = self.feature, self.demo
        own_items = [i, *self.pair]
        tag = sum(LIST[x] for x in own_items)
        net = self.price - self.coupon
        relative = net / tag
        prepared = supply.prepare_supply(self.inventory, self.products, self.plan, period=period)
        shipped = {}
        own_units = np.zeros(3, dtype=int)
        stays = np.zeros_like(self.room)
        offers = []
        for j, (group, price, fee) in enumerate(self.condition("peers/actions", self.peer_proposals)):
            if fee and not self.peers[j].spend(fee, "campaign"):
                raise RuntimeError("unfunded competing session")
            self.peer_price[j], self.peer_group[j] = price, group
            offers.append(fee > 0)
        self.explained.decay()
        carry = self.explained.values[i]
        self.explained.add(0.6 if demo in ("fit", "fabric") else 0.15, group=i)
        # The same disposable-income conditions affect purchases here and in both alternative rooms.
        # Different segments enter with different reservations about discretionary spending.
        weak = self.cycle.state_at(0) == "weak"

        def spending_adjustment(price, group):
            pivot = (145, 195, 162)[group]
            return (0.008 if weak else 0.0015) * (pivot - price)

        for size in range(3):
            capacity = min(prepared.limits[f"{ITEMS[x]}/{SIZE[size]}"] for x in own_items)
            shelf = StockLimitedChoice(
                {
                    "own": capacity,
                    "peer0": prepared.limits[f"peer0/{SIZE[size]}"],
                    "peer1": prepared.limits[f"peer1/{SIZE[size]}"],
                }
            )
            for g in range(3):
                n = int(self.room[g, size])
                if not n:
                    continue
                fit = TASTE[g, i] * self.terms["theme"][i]
                if self.pair:
                    fit *= (0.40 + 0.55 * TASTE[g, self.pair[0]]) * (1.48 if demo == "styling" else 0.80)
                presentation = 1.52 if demo == "fabric" and i in (1, 2, 3) else 1.0
                if demo == "fit":
                    presentation *= 1.12 if size != 1 else 0.77
                if demo == "styling":
                    presentation *= 1.45 if g == 2 else 0.88
                presentation *= 1 + 0.24 * min(2.0, carry)
                # Expensive items require a higher-intent audience even at their list price.
                weight = 0.14 * self.terms["appeal"] * fit * presentation / (1 + 0.30 * self.repeats)
                elasticity = (4.5, 2.5, 3.3)[g]
                menu = [
                    Offer(
                        "own",
                        "own",
                        0,
                        log(weight)
                        - elasticity * (relative - 1)
                        + spending_adjustment(net, g)
                        - 0.0031 * (tag - 99)
                        - self.expect_discount * max(0, relative - 0.75),
                    )
                ]
                for j in range(2):
                    rival_fit = (1.9 if g == self.peer_group[j] else 0.7) * (1.55 if offers[j] else 1.0)
                    menu.append(
                        Offer(
                            f"peer{j}",
                            f"peer{j}",
                            0,
                            log(0.11 * rival_fit * self.terms["rival_style"][j])
                            + spending_adjustment(self.peer_price[j], g),
                        )
                    )
                rules = DemandRules(
                    wait_weight=1.20 + (0.45 if fit > 1 else 0) + self.expect_discount,
                    exit_weight=0.94 + 0.18 * self.repeats,
                )
                sold, left = shelf.clear(
                    menu,
                    rules,
                    size=n,
                    can_wait=period < ROUNDS,
                    rng=RecordedDraw(self, f"choice/{size}/{g}"),
                )
                own = sold.get("own", 0)
                own_units[size] += own
                for j in range(2):
                    q = sold.get(f"peer{j}", 0)
                    key = f"peer{j}/{SIZE[size]}"
                    shipped[key] = shipped.get(key, 0) + q
                stays[g, size] = left
                if own:
                    mismatch = self.terms["fit_risk"] * (1.25 if size != 1 else 0.88)
                    rate = min(
                        0.87,
                        max(
                            0.025,
                            mismatch * (0.48 if demo == "fit" else 1.0)
                            + 0.13 * (1 - min(1, fit))
                            + 0.17 * max(0, 1 - relative)
                            + 0.055 * bool(self.pair),
                        ),
                    )
                    returns = self.condition(
                        f"returns/{size}/{g}",
                        lambda: int(
                            sampling.stream(self.seed, "apparel-returns", period, size, g).binomial(
                                own, rate
                            )
                        ),
                    )
                    due = ROUNDS + 3 + (period + size + g) % 8
                    ref = self.sales.next_reference
                    self.sales.dispatch(
                        np.arange(own),
                        np.arange(own) < returns,
                        due=due,
                        unit_price=100 * net,
                        unit_fee=net * 3,
                        unit_cost=800,
                        return_cost=1400,
                    )
                    self.cost_by_lot[ref] = sum(COST[x] for x in own_items) * 100
        for x in own_items:
            for size, qty in zip(SIZE, own_units):
                shipped[f"{ITEMS[x]}/{size}"] = int(qty)
        self.inventory, _ = supply.settle_supply(prepared, intents=shipped, delivered=shipped)
        questions = self.condition(
            "desk/questions",
            lambda: (
                sampling.stream(self.seed, "questions", period)
                .binomial(self.room.sum(axis=1), [0.065, 0.075, 0.07])
                .tolist()
            ),
        )
        size_questions = self.condition(
            "desk/sizes",
            lambda: (
                sampling.stream(self.seed, "sizes", period)
                .binomial(self.room.sum(axis=0), 0.07)
                .tolist()
            ),
        )
        self.last = dict(
            item=ITEMS[i],
            pair=ITEMS[self.pair[0]] if self.pair else None,
            demo=demo,
            paid_price_yuan=net,
            coupon_yuan=self.coupon,
            orders=int(own_units.sum()),
            orders_by_size=own_units.tolist(),
            paid_fen=int(own_units.sum()) * net * 100,
            stayed=int(stays.sum()),
            questions=questions,
            size_questions=size_questions,
        )
        if period < ROUNDS:
            inbound = np.asarray(self.arrivals[period])
            # Distribution has a limited responsive inflow. Each referral is a new shopper.
            discount = max(0, 1 - min(1, relative))
            extra = min(180, round(stays.sum() * 0.04 + own_units.sum() * 0.19))
            referral = np.array([0.25 + self.terms["discount_pull"] * discount, 0.45, 0.30])
            bonus = self.condition(
                "distribution/referrals",
                lambda: (
                    sampling.stream(self.seed, "referral", period)
                    .multinomial(extra, np.outer(referral / referral.sum(), [0.28, 0.44, 0.28]).ravel())
                    .reshape(3, 3)
                    .tolist()
                ),
            )
            self.opening_arrivals = inbound + np.asarray(bonus)
            self.room = stays + self.opening_arrivals
            self.expect_discount = min(2.0, 0.64 * self.expect_discount + 2.9 * discount)

    def resolve(self, queue, ref, period):
        kept = self.sales.settle(period, ref)
        self.goods_cost += len(kept) * self.cost_by_lot.pop(ref)

    def end_day(self, period):
        self.period = period + 1
        if period == ROUNDS + CLEARING_ROUNDS:
            s = self.sales
            if s.pending or self.cost_by_lot or s.units != s.returns + s.retained:
                raise RuntimeError("unsettled apparel orders")
            gain = s.revenue - self.goods_cost - s.fees - s.fulfillment_cost - s.reverse_cost - FIXED_FEN
            self.finished = dict(
                operating_rounds=ROUNDS,
                clearing_rounds=CLEARING_ROUNDS,
                operating_gain_fen=gain,
                orders=s.units,
                kept=s.retained,
                returns=s.returns,
                revenue_fen=s.revenue,
                goods_cost_fen=self.goods_cost,
                channel_fen=s.fees,
                dispatch_fen=s.fulfillment_cost,
                reverse_fen=s.reverse_cost,
                production_fen=FIXED_FEN,
            )

    def close_window(self):
        pass


@lru_cache(maxsize=1)
def definition():
    fingerprint = sha256(Path(__file__).read_bytes())
    for component in (
        adstock,
        macro,
        world,
        calendar_market,
        demand,
        stock_limited_choice,
        retail_orders,
        sampling,
        operating_account,
        supply,
    ):
        fingerprint.update(Path(component.__file__).read_bytes())
    return calendar_market.CalendarDefinition(
        "apparel-live",
        VERSION,
        (1,) * ROUNDS,
        CLEARING_ROUNDS,
        ("sell",),
        ("returns",),
        fingerprint.hexdigest(),
        phases=(("sell", ROUNDS), ("returns", ROUNDS + CLEARING_ROUNDS)),
    )


class Session:
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(
            definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint
        )
        self.definition_hash = sha256(
            bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()
        ).hexdigest()

    def observe(self):
        return self.world.view("operator")

    def step(self, action):
        with self.world.market._lock:
            if self.world.market.period >= ROUNDS:
                raise InvalidAction("broadcast closed")
            self.world.market.rules.validate(action)
            self.world.step(self.world.next_slot, inputs=action)

    def finish(self):
        with self.world.market._lock:
            if self.world.market.period < ROUNDS:
                raise RuntimeError("unfinished broadcast")
            self.world.run()
            return dict(self.world.market.rules.finished)
