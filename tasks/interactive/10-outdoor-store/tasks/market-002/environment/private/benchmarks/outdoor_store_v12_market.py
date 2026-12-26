"""Six weeks of shop operations and an eighteen-day settlement tail on the shared World."""
from copy import deepcopy
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import outdoor_store_commerce_shared as commerce, outdoor_store_demand_shared as demand
from benchmarks import outdoor_store_v11_market as frozen
from marketing_sim import adstock, calendar_execution, calendar_market, operating_account, receivables
from marketing_sim import sampling, stock_limited_choice, supply, world
from marketing_sim import demand as choice

VERSION = "1.2.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = frozen.ROUNDS, frozen.OPERATING_DAYS, frozen.CLEARING_ROUNDS
LAST_DAY = ROUNDS + CLEARING_ROUNDS
InvalidAction = frozen.InvalidAction
# Frozen reports include all obligations due at the next opening. D1 is opened at initialization.
PHASES = (("publish", ROUNDS), ("procure", ROUNDS), ("sell", ROUNDS), ("book", ROUNDS),
          ("open_balances", LAST_DAY - 1), ("open_audience", LAST_DAY - 1), ("word_of_mouth", LAST_DAY - 1))


class OperatingRules:
    audience_type = demand.OutdoorDemand

    def __init__(self, seed, *, ordinary):
        self.seed, self.day = seed, 1
        draws = sampling.stream(seed, "outdoor-store", "opening")
        self.arrivals = draws.multinomial(54000, np.ones(42) / 42)
        self.urgency = draws.uniform(.15, .85, 7)
        self.appeal = draws.uniform(.48, 1.09)
        self.rivals = draws.uniform(.86, 1.16, (4, 4))
        self.weather = draws.uniform(.78, 1.16, 7)
        self.media_rate = sampling.stream(seed, "outdoor-media").uniform(.25, 2.15, 7)
        self.forecast = self.weather + draws.uniform(-.08, .08, 7)
        self.extended_terms = (draws.random() < .18) and not ordinary
        self.lead = draws.integers(4, 8, ROUNDS + 1)
        self.returns = draws.uniform(.015, .067, (ROUNDS + 1, 4))

        self.prices = np.tile(frozen.LIST, (5, 1))
        self.slots, self.notices, self.offers = {2, 5}, {2: 80, 5: 115}, {}
        self.demand = np.zeros((8, 4), dtype=int)
        self.seen = np.zeros_like(self.demand)
        self.mix = np.array([.4, .3, .21, .09])
        self.memory, self.content = np.full(5, .35), np.full(5, .45)
        self.last, self.finished = {}, None
        self.commerce = commerce.OutdoorCommerce()
        self.commerce.condition = self.condition
        self.audience = self.audience_type(self)
        self.accounts = self.commerce.accounts
        self.queues = {"word_of_mouth": self.audience.reviews_due}
        self.audience.pool(6000)
        self.commerce.open_day(1)
        self.audience.open_day()

    @property
    def stock(self):
        return self.commerce.stock

    @property
    def locked(self):
        return self.commerce.locked

    def view(self, actor):
        if actor != "operator" or self.day > ROUNDS:
            raise ValueError("expected an operating-day shop opening")
        day, shop = self.day, self.commerce
        return dict(
            round=day, rounds=ROUNDS, cash_fen=int(shop.cash[0]), stock=(shop.stock[0] - shop.locked[0]).tolist(),
            prices=self.prices[0].tolist(), inbound=shop.inbound[day + 1:day + 8, 0].tolist(),
            payouts_fen=[int(n) for n in shop.payouts(day)], media_quote_index=round(100 / self.media_rate[(day - 1) // 7]),
            supplier=shop.supply.tolist(), expedited=shop.fast.tolist(), lead_days=int(self.lead[day]),
            sessions=sorted(date for date in self.slots if date >= day),
            announced_prices={str(date): prices.copy() for date, prices in self.offers.items() if date >= day},
            settlement_days=10 if self.extended_terms and day >= 22 else 5,
            announcement="D22起新单确认收货后10日到账" if self.extended_terms and day >= 15 else "",
            reservations={str(date): count for date, count in self.notices.items() if date >= day},
            peer_sessions=[[date for date in range(day, min(ROUNDS + 1, day + 7)) if (date + peer) % 3 != 0]
                           for peer in range(4)],
            peer_prices=self.prices[1:].tolist(), weekend_outlook=round(float(self.forecast[(day - 1) // 7]), 2),
            receipt=deepcopy(self.last),
        )

    def condition(self, name, compute):
        return compute()

    def validate(self, action):
        day, shop = self.day, self.commerce
        if not isinstance(action, dict) or action.keys() - {*frozen.NAMES, "offer_prices", "live", "announce", "content", "media", "bundle", "cancel"}:
            raise InvalidAction("unknown action field")
        for key in (*frozen.NAMES, "offer_prices"):
            if key in action:
                values = action[key]
                minimum = int(key in ("prices", "offer_prices"))
                if type(values) != list or len(values) != 4 or any(type(n) != int or n < minimum for n in values):
                    if key == "offer_prices":
                        raise InvalidAction("offer_prices 必须包含 4 个正整数，announce 为 0 时请省略该字段")
                    raise InvalidAction(f"{key}: expected four nonnegative integers (positive for prices)")
        for key in ("live", "content", "bundle"):
            if key in action and type(action[key]) != bool:
                raise InvalidAction(key)
        cancel, notice, media = (action.get(key, 0) for key in ("cancel", "announce", "media"))
        if type(cancel) != int or (cancel and (cancel not in self.slots or cancel < day)):
            raise InvalidAction("unknown future session")
        if type(notice) != int or (notice and not day < notice <= ROUNDS) or type(media) != int or media < 0:
            raise InvalidAction("invalid announcement day or media")
        if "offer_prices" in action and not notice:
            raise InvalidAction("offer_prices requires announce")
        if any(n > 9007199254740991 for key in ("prices", "offer_prices") for n in action.get(key, ())):
            raise InvalidAction("price exceeds exact JSON integer range")
        if cancel and cancel in self.offers:
            raise InvalidAction("published price commitment cannot be cancelled")
        if notice in self.offers and "offer_prices" in action:
            raise InvalidAction("session prices already published")

        def bounded(key, available):
            return np.array([min(n, int(limit)) for n, limit in zip(action.get(key, (0,) * 4), available)])
        hold = bounded("reserve", shop.stock[0] - shop.locked[0])
        buy = bounded("buy", shop.supply)
        rush = bounded("rush", np.minimum(shop.fast, shop.supply - buy))
        claim = int(buy @ frozen.COST + rush @ (frozen.COST * 112 // 100)) + media * 100 + action.get("content", False) * 80000
        if claim > max(0, int(shop.cash[0])):
            raise InvalidAction("insufficient opening cash")
        return hold, buy, rush

    def begin(self, action):
        self.hold, self.buy, self.rush = self.validate(action)
        self.action = action

    def publish(self, day):
        a = self.action
        self.prior_prices = self.prices[0].copy()
        if day in self.offers:
            self.prior_prices = np.minimum(self.prior_prices, self.offers[day])
        if "prices" in a:
            self.prices[0] = a["prices"]
        if cancel := a.get("cancel"):
            self.slots.remove(cancel)
            self.notices.pop(cancel, None)
        self.live = a.get("live", day in self.slots)
        if notice := a.get("announce"):
            self.slots.add(notice)
            if "offer_prices" in a:
                self.offers[notice] = a["offer_prices"].copy()
            self.notices.setdefault(notice, round(30 + 45 * self.content[0]))

    def peer_prices(self):
        prices = []
        available = self.stock - self.locked
        for peer in range(1, 5):
            target = np.array([400, 300, 350, 550]) * frozen.SHARE[peer] * 1.25
            factor = np.clip(.94 + .05 * self.prior_prices / frozen.LIST + .08 * (target - available[peer]) / target, .8, 1.20)
            prices.append(np.rint(frozen.LIST * factor * self.rivals[peer - 1]).astype(int).tolist())
        return prices

    def procure(self, day):
        self.prices[1:] = self.condition("peers/prices", self.peer_prices)
        lead = self.condition("supplier/lead", lambda: int(self.lead[day]))
        self.confirmed = self.commerce.procure(day, self.buy, self.rush, self.action.get("media", 0),
                                               self.action.get("content", False), lead)

    def book(self, day):
        sold, baskets, ticket, report = self.sales
        rates, extended = self.condition("settlement/terms", lambda: [self.returns[day].tolist(), bool(self.extended_terms)])
        refunds = self.commerce.checkout(day, sold, baskets, ticket, np.asarray(rates), extended)
        self.audience.record_sales(sold, refunds)
        self.last = dict(day=day, orders=sold[0].tolist(), refund_orders=self.commerce.refund_events[day, 0].tolist(),
                         **report, paid_fen=int(np.rint(sold[0] @ ticket[0] * 100)),
                         dispatched=self.commerce.dispatch[day, 0].tolist(), live=bool(self.live),
                         held=self.hold.tolist(), regular_confirmed=list(map(int, self.confirmed)),
                         rush_confirmed=self.rush.tolist())

    @calendar_execution.after_validation
    def trade(self, venue, day):
        if venue == "publish":
            self.publish(day)
        elif venue == "procure":
            self.procure(day)
        elif venue == "sell":
            self.sales = self.audience.trade(self.action, self.live, self.hold)
        elif venue == "book":
            self.book(day)
        elif venue == "open_balances":
            self.day = day + 1
            self.commerce.open_day(self.day)
        elif venue == "open_audience":
            self.audience.open_day()

    @calendar_execution.after_validation
    def resolve(self, queue, review, day):
        self.audience.deliver_review(review)

    @calendar_execution.after_validation
    def end_day(self, day):
        if day == LAST_DAY:
            if self.audience.reviews_due:
                raise RuntimeError("outstanding word of mouth at market close")
            self.finished = self.commerce.final_ledger()

    def close_window(self):
        del self.action, self.prior_prices, self.live, self.hold, self.buy, self.rush, self.confirmed, self.sales


@lru_cache(maxsize=None)
def definition(ordinary):
    fingerprint = sha256(Path(__file__).read_bytes())
    fingerprint.update(bytes([ordinary]))
    for module in (frozen, commerce, demand, choice, stock_limited_choice, adstock, operating_account, receivables, supply,
                   sampling, calendar_market, calendar_execution, world):
        fingerprint.update(Path(module.__file__).read_bytes())
    return calendar_market.CalendarDefinition("outdoor-store", VERSION, (1,) * ROUNDS, CLEARING_ROUNDS,
                                             tuple(name for name, _ in PHASES if name != "word_of_mouth"),
                                             ("word_of_mouth",), fingerprint.hexdigest(), phases=PHASES)


class Session:
    def __init__(self, seed, version=VERSION, *, ordinary=False, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(definition(bool(ordinary)), seed=seed, checkpoint=checkpoint,
                                       calendar_factory=partial(OperatingRules, ordinary=ordinary))
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()).hexdigest()

    @property
    def day(self):
        return self.world.market.rules.day

    @property
    def last(self):
        return deepcopy(self.world.market.rules.last)

    def observe(self):
        return self.world.view("operator")

    def step(self, action):
        with self.world.market._lock:
            if self.world.market.period >= ROUNDS:
                raise InvalidAction("operating period ended")
            self.world.market.rules.validate(action)
            self.world.step(self.world.next_slot, inputs=action)

    def clear_day(self):
        with self.world.market._lock:
            if not ROUNDS <= self.world.market.period < LAST_DAY:
                raise RuntimeError("expected a clearing day")
            self.world.step(self.world.next_slot)

    def finish(self):
        with self.world.market._lock:
            if self.world.market.period < ROUNDS:
                raise RuntimeError("unfinished market")
            self.world.run()
            return deepcopy(self.world.market.rules.finished)
