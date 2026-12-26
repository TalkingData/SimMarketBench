"""Seasonal shop contracts, storefront and settlement on the shared World calendar."""
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import sys

import numpy as np

from benchmarks import episode_economic_cycle, nut_gifting_v361_market as frozen
from benchmarks import nut_gifting_commerce_shared, nut_gifting_supply_shared
from benchmarks.nut_gifting_v3_market import CONTRACT_UNITS
from benchmarks.nut_gifting_v31_market import LOTS
from benchmarks.nut_gifting_v32_market import split
from marketing_sim import calendar_market, macro, materials, pay_as_bid, ranked_checkout, receivables
from marketing_sim import retail_orders, sampling, supply, world as worlds

VERSION = "3.7.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = frozen.ROUNDS, frozen.OPERATING_DAYS, frozen.CLEARING_ROUNDS
LAST_DAY = ROUNDS + CLEARING_ROUNDS
retail, InvalidAction = frozen.retail, frozen.InvalidAction


class DatedBatch:
    """Expose a whole dated delivery or report as one calendar obligation."""
    def __init__(self, records, delay=0):
        self.records = records
        self.delay = delay

    def pop(self, day, default):
        date = day - self.delay
        return (self.records.pop(date),) if date in self.records else default

    def items(self):
        return ((date + self.delay, (batch,)) for date, batch in self.records.items())


class OperatingRules(frozen.Session):
    def __init__(self, seed):
        super().__init__(seed)
        self.supply = nut_gifting_supply_shared.NutSupply(self)
        self.commerce = nut_gifting_commerce_shared.ShopCommerce(self, self.supply)
        self.accounts = (*self.supply.accounts, self.commerce.promotion_wallet)
        self.queues = {"aftersales": self.commerce.due, "deliveries": DatedBatch(self.delivery_book),
                       "research": DatedBatch(self.reports, delay=1)}

    def condition(self, name, compute):
        return compute()

    def view(self, actor):
        if actor != "operator":
            raise ValueError("unknown shop operator")
        return self.observe()

    def validate(self, raw):
        if type(raw) is not dict:
            raise InvalidAction("expected an action object")
        a = dict(raw)
        order = a.pop("reserve_priority", [])
        if type(order) is not list or any(r not in retail.RESOURCES for r in order) or len(set(order)) != len(order):
            raise InvalidAction("reserve_priority must list distinct resource names")
        promotions = None
        if "promotions" in a:
            if a.keys() & {"offer", "discount_pct", "audience"}:
                raise InvalidAction("use either promotions or the single-offer fields")
            promotions = frozen.validate_promotions(a.pop("promotions"))
        tail = None
        if "postseason" in a:
            plan = a.pop("postseason")
            if self.day != ROUNDS - 1 or type(plan) is not dict or plan.keys() - {"prices_fen", "promotions"}:
                raise InvalidAction("postseason is a price and promotion plan submitted on day 35")
            tail = (self._prices({k: v for k, v in plan.items() if k == "prices_fen"}),
                    frozen.validate_promotions(plan.get("promotions", {})))
        prices = self._prices(a)
        amount = a.pop("assign_units", 0)
        lots = a.pop("assign_lots", None)
        if lots is not None:
            limits = {str(d): q for d, q in LOTS.items()}
            if ("assign_units" in raw or type(lots) is not dict or lots.keys() - limits.keys()
                    or any(type(q) is not int or not 0 <= q <= limits[d] for d, q in lots.items())):
                raise InvalidAction("invalid per-lot assignment quantity")
            amount = sum(lots.values())
        bid = a.pop("assign_bid_fen", 0)
        if (type(amount) is not int or type(bid) is not int or not 0 <= amount <= sum(LOTS.values())
                or ((amount or bid) and self.day != 0) or (not amount and bid) or (amount and bid < self.bid_floor)):
            raise InvalidAction(f"首日改签总量须为 0–{sum(LOTS.values())} 的整数，正申报量的 "
                                f"assign_bid_fen 须为至少 {self.bid_floor} 的整数。无申报时出价为 0，首日后两项均为 0")
        units, floor = a.pop("forward_units", 0), a.pop("wholesale_floor_fen", 0)
        due = self.day + 3
        offer = self._offer(due) if due in retail.RAW_IN else None
        if self.day == 0 and any(type(n) is not int or n != 0 for n in (units, floor)):
            raise InvalidAction("no wholesale round on day one")
        if type(units) is not int or not 0 <= units <= retail.RAW_IN.get(due, 0) - self.assigned.get(due, 0):
            raise InvalidAction("cannot forward shares already assigned to the processor")
        if type(floor) is not int or floor < 0 or (floor and offer is None):
            raise InvalidAction("invalid wholesale price floor for today's market")
        action = retail.validated(a, flexible=True)
        proposal = None
        if self.day == 0:
            proposal = (split(amount, self.capacity) if lots is None else
                        {d: lots.get(str(d), 0) for d in self.capacity})
            maximum = sum(min(q, self.capacity[d]) for d, q in proposal.items())
            if maximum and self.flat_fee + maximum * bid > self.cash:
                raise InvalidAction("assignment proposal is not funded")
        return (action, prices, promotions,
                (*order, *(r for r in retail.RESOURCES if r not in order)), tail,
                proposal, amount, bid, offer, units, floor)

    def begin(self, raw):
        (self.action, self.brand_prices, self.explicit_promotions, self.reserve_order, tail,
         proposal, amount, bid, offer, units, floor) = self.validate(raw)
        if proposal is not None:
            self.supply.award_assignment(proposal, amount, bid)
        if offer is not None:
            self.supply.clear_wholesale(offer, units, floor)
        if tail is not None:
            self.tail = tail

    def resolve(self, queue, item, day):
        if queue == "aftersales":
            self.commerce.resolve(day, item)
        elif queue == "deliveries":
            self.arrivals = item
        else:
            self.latest = item

    def survey_report(self, day):
        rng = sampling.stream(self.seed, "nut-survey", day)
        sample = rng.choice(retail.N, 300, replace=False)
        return dict(field_day=day, available_day=day + 2, sample=300,
            gift_within_week=int(np.sum((self.gift_date[sample] >= day - 2) & (self.gift_date[sample] <= day + 6))),
            deal_waiters=int(np.sum(rng.random(300) < np.minimum(.85,
                .10 + self.remembered[self.family[sample]] * self.sensitivity[sample] / 3))))

    def collect_survey(self, day):
        self.reports[day + 1] = self.condition("survey_report", lambda: self.survey_report(day))
        self.book["research_fen"] += retail.SURVEY_COST

    def trade(self, venue, day):
        if venue == "opening":
            self.supply.open_lots(day)
            self.before = self.book.copy()
            self.arrivals = None
            if day > ROUNDS:
                self.action = retail.DEFAULT
                if self.tail is not None and day <= retail.SHOP_END:
                    self.brand_prices, self.explicit_promotions = self.tail
        elif venue == "production":
            self.supply.receive(day, self.arrivals)
            if day <= ROUNDS:
                self.supply.exchange(day, self.action.get("reserve", {}))
            self.supply.assemble(day, self.action["box_run"])
        elif venue == "shop":
            if self.action["survey"] and not self.reports:
                self.collect_survey(day)
            sold = self.commerce.shop(self.action, day, self._market(day))
            self.supply.close(day)
            self.commerce.react(self.action, day, sold)
            self.write_receipt(day, sold)
        else:
            self.supply.sell_through(day)

    def write_receipt(self, day, sold):
        finance = {k: self.book[k] - self.before[k] for k in self.book}
        finance["ingredient_fen"] = 0
        finance["wholesale_fen"] = self.trades.get(day, {}).get("brand_receivable_fen", 0)
        if day == 1:
            finance["ingredient_fen"] = (CONTRACT_UNITS - sum(self.assigned.values())) * self.contract_price
            finance["assignment_fee_fen"] = self.book["assignment_fee_fen"] = self.assignment_fee
        self.recent = dict(day=day, auction=deepcopy(self.last_awards), orders=retail.per_sku(sold),
                           packed=self.next_boxes, finance_fen=finance)
        if day <= ROUNDS:
            self.recent.update(list_prices_fen=dict(zip(retail.SKU, self.brand_prices)),
                               promotion={k: self.action[k] for k in ("offer", "discount_pct", "audience")},
                               promotions=deepcopy(self._active_promotions(self.action)))
        elif self.tail is not None:
            self.tail_sales.append(dict(day=day, list_prices_fen=dict(zip(retail.SKU, self.brand_prices)),
                                        promotions=deepcopy(self.explicit_promotions), gross_fen=finance["gross_fen"]))

    def end_day(self, day):
        self.day = day
        self.brand_prices = retail.PRICE
        self.explicit_promotions = None
        self.reserve_order = retail.RESOURCES
        del self.action, self.before, self.arrivals

    def close_window(self):
        pass

    def closing_report(self):
        if self.day != LAST_DAY or any(any(q.items()) for q in self.queues.values()):
            raise RuntimeError("incomplete settlement")
        # Reuse the contract and inventory proofs on the already settled ledger.
        return super().finish()


@lru_cache(maxsize=1)
def definition():
    digest = sha256()
    modules = [sys.modules[cls.__module__] for cls in OperatingRules.__mro__ if cls != object]
    for mod in (*modules, episode_economic_cycle, nut_gifting_supply_shared, nut_gifting_commerce_shared,
                pay_as_bid, materials, supply, ranked_checkout, retail_orders, receivables, macro, sampling, calendar_market, worlds):
        digest.update(Path(mod.__file__).read_bytes())
    venues = ("opening", "production", "shop", "buyer")
    queues = ("aftersales", "deliveries", "research")
    phases = (("opening", LAST_DAY), ("aftersales", LAST_DAY), ("deliveries", retail.SHOP_END),
              ("production", retail.SHOP_END), ("research", retail.SHOP_END), ("shop", retail.SHOP_END),
              ("buyer", LAST_DAY))
    return calendar_market.CalendarDefinition("nut-gifting", VERSION, (1,) * ROUNDS, CLEARING_ROUNDS,
                                             venues, queues, digest.hexdigest(), phases=phases)


class Session:
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported seasonal shop version")
        self.world = worlds.build_world(definition(), seed=seed, checkpoint=checkpoint, calendar_factory=OperatingRules)
        self.definition_hash = sha256(bytes.fromhex(self.world.checkpoint().definition_hash)
                                      + bytes.fromhex(self.world.market.rules.definition_hash)).hexdigest()

    @property
    def day(self):
        return self.world.market.period

    @property
    def t(self):
        return min(self.day, ROUNDS)

    def observe(self):
        with self.world.market._lock:
            if self.day >= ROUNDS:
                raise RuntimeError("operating rounds completed")
            return self.world.view("operator")

    def step(self, action):
        with self.world.market._lock:
            if self.day >= ROUNDS:
                raise RuntimeError("operating rounds completed")
            self.world.market.rules.validate(action)
            self.world.step(self.world.next_slot, inputs=action)
            return deepcopy(self.world.market.rules.recent)

    def clear_day(self):
        with self.world.market._lock:
            if not ROUNDS <= self.day < LAST_DAY:
                raise RuntimeError("expected an open clearing day")
            self.world.step(self.world.next_slot)

    def finish(self):
        with self.world.market._lock:
            if self.day < ROUNDS:
                raise RuntimeError("incomplete market")
            self.world.run()
            return self.world.market.rules.closing_report()
