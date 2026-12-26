"""Market execution, settlement and reporting across calendar slots."""
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from itertools import chain
from math import isfinite
from threading import RLock

from . import demand_cohorts, memory, repeat_purchase as replenishment_demand
from .audience import advance, advance_with_memory, reset_window, summarize
from .awareness_survey import sample_awareness
from .demand import ELIGIBLE, DemandPeriod, _catalog, _groups, advance_demand
from .macro import MacroEnvironment, MacroView, MarketFactors
from .period_terms import PeriodTerms
from .outlets import OutletAction, advance_outlets, initial_outlets, outlet_fees, outlet_status
from .media_allocation import allocate_pool
from .search_inventory import finish_search, prepare_search, search_pools
from .social import SocialSpread
from .trade import Quote, TradeState, held_cash
from .trade_market import TradePeriod, clear_slot, trade_slot
from .supply import SupplyPeriod, SupplySKU, SupplyState, _PreparedSupply, prepare_supply, settle_supply
from .wholesale import ReplenishmentOrder, prepare_wholesale, stock_ownership, validate_wholesale


@dataclass(frozen=True)
class Pool:
    audience: str
    channel: str
    provider: str
    price: int
    duration: float
    layers: dict[str, tuple[int, float]]  # upper capacity, availability probability
    priority_limits: dict[str, int] | None = None  # slots served first, within each layer's limit
    search_probability: float | None = None  # per active category opportunity in a shopping slot


@dataclass(frozen=True)
class Slot:
    id: str
    start: float
    end: float
    pools: tuple[Pool, ...]


@dataclass(frozen=True, order=True)
class Request:
    actor: str
    brand: str
    creative: str
    audience: str
    channel: str
    slot: str
    quantity: int
    budget: int


@dataclass
class _Round:
    id: str
    signature: tuple
    stop: int
    demands: dict
    held: Counter
    quotes: tuple | None
    opening_cash: dict
    opening_trade: TradeState | None
    wholesale_supply: _PreparedSupply | None
    operating_payments: tuple
    shipments: tuple
    purchase_holds: Counter
    outlet_states: dict | None
    outlet_actions: tuple
    supply_products: dict | None
    opening_rules: dict | None
    processing_thresholds: dict


def _name(value):
    if not isinstance(value, str) or not value:
        raise ValueError(f"expected a nonempty identifier, got {value!r}")


def _integer(value, label):
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} must be a nonnegative integer")


def _finite(value, label):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not isfinite(value):
        raise ValueError(f"{label} must be finite")


def _check_request(req):
    if not isinstance(req, Request):
        raise ValueError("expected a Request")
    for name in (req.actor, req.brand, req.creative, req.audience, req.channel, req.slot):
        _name(name)
    _integer(req.quantity, "requested contacts")
    _integer(req.budget, "request spending limit")


def _private_row(row):
    return {k: v for k, v in row.items() if k != "actor"}


def _private_returns(events, actor):
    history = {}
    for stage in ("requested", "inspected", "refunds"):
        rows = []
        for event in events[stage]:
            buyer, seller, channel = (actor == event[role] for role in ("buyer", "seller", "channel"))
            if not (buyer or seller or channel):
                continue
            row = {key: event[key] for key in ("order_id", "quote_id", "signed_period", "units")}
            if seller:
                row["stock"] = event["stock"]
                if stage == "inspected":
                    row.update(restocked=event["restocked"], written_off=event["written_off"])
            if stage == "refunds":
                if (buyer or seller) and event.get("coupon_reversed"):
                    row["coupon_reversed"] = event["coupon_reversed"]
                if buyer:
                    row["buyer_credit"] = event["amount"]
                if seller:
                    row["seller_reversal"] = event["seller_amount"]
                if channel:
                    row["channel_reversal"] = event["channel_amount"]
                if seller or channel:
                    row["wallet_debit"] = (0 if event["from_clearing"] else
                                          row.get("seller_reversal", 0) + row.get("channel_reversal", 0))
            rows.append(row)
        history[stage] = rows
    return history


class MarketEngine:
    """Trusted runner. Give participants their own report, never the audit view."""

    def __init__(self, populations, slots, balances, *, tracked_brand, thresholds,
                 seed=0, decay=0.0, scale=1.0, sensitivities=None, marked_channels=(),
                 budgets=None, initial_cohorts=None, initial_time=0.0,
                 memory_half_life_days=None, initial_memory=None, days_per_time_unit=1.0,
                 social: SocialSpread | None = None, demand_periods=None, initial_demand=None,
                 supply_products=None, initial_supply=None, supply_periods=None,
                 trade_periods=None, buyer_accounts=None, trade_rights=None, macro=None,
                 wholesale_contracts=(), replenishment_grants=(), repeat_purchase=None, outlet_networks=(),
                 market_factors=()):
        self._lock = RLock()
        _name(tracked_brand)
        _integer(seed, "seed")
        for label, value in (("decay", decay), ("scale", scale), ("initial_time", initial_time)):
            _finite(value, label)
        if decay < 0 or scale <= 0:
            raise ValueError("decay must be nonnegative and scale strictly positive")
        self._brand, self._seed, self._decay, self._scale = tracked_brand, seed, decay, scale
        self._marks = tuple(marked_channels)
        for channel in self._marks:
            _name(channel)
        if len(self._marks) > 2 or len(set(self._marks)) != len(self._marks):
            raise ValueError("mark at most two distinct channels")
        self._thresholds = dict(thresholds)
        for (brand, creative), tau in self._thresholds.items():
            _name(brand)
            _name(creative)
            _finite(tau, "creative threshold")
            if tau < 0:
                raise ValueError("creative threshold must be nonnegative")
        self._sensitivities = dict(sensitivities or {})
        for channel, beta in self._sensitivities.items():
            _name(channel)
            _finite(beta, "channel sensitivity")
            if beta < 0:
                raise ValueError("channel sensitivity must be nonnegative")

        self._cash = dict(balances)
        for actor, balance in self._cash.items():
            _name(actor)
            _integer(balance, "balance")
        self._budget = dict(self._cash if budgets is None else budgets)
        if self._budget.keys() - self._cash.keys():
            raise ValueError("each advertiser with a spending budget needs a cash account")
        for amount in self._budget.values():
            _integer(amount, "budget")

        sizes = {}
        for group, layers in populations.items():
            _name(group)
            for layer, size in layers.items():
                _name(layer)
                _integer(size, "population")
                if size >= 10**9:
                    raise ValueError("a media layer must contain fewer than 10**9 people")
                sizes[group, layer] = size
        self._cohorts = {key: {(0, 0, 0): size} if size else {} for key, size in sizes.items()}
        if initial_cohorts is not None:
            if initial_cohorts.keys() != sizes.keys():
                raise ValueError("snapshot and population layers must match")
            for key, cells in initial_cohorts.items():
                for (freq, load, mask), count in cells.items():
                    for v in (freq, load, mask, count):
                        _integer(v, "cohort state")
                    if mask >= 1 << len(self._marks) or mask.bit_count() > freq:
                        raise ValueError("channel flags inconsistent with observation window")
                if sum(cells.values()) != sizes[key]:
                    raise ValueError("snapshot must conserve layer population")
            self._cohorts = deepcopy(initial_cohorts)

        _finite(days_per_time_unit, "days per time unit")
        if days_per_time_unit <= 0:
            raise ValueError("days per time unit must be positive")
        self._days_per_unit = days_per_time_unit
        self._memory = None
        if memory_half_life_days is not None:
            self._half_lives = memory.half_lives(self._cohorts, memory_half_life_days)
            self._memory = memory.initialize(self._cohorts, initial_memory)
        elif initial_memory is not None or social is not None:
            raise ValueError("initial memory and social spread require memory_half_life_days")
        self._memory_history = []
        self._surveys = {}
        self._slots = sorted(deepcopy(list(slots)), key=lambda s: s.start)
        self._social = deepcopy(social)
        self._periods = {}
        self._messages = ()
        self._social_sent, self._social_receipts = [], []
        if self._social is not None:
            self._social.validate([slot.id for slot in self._slots], sizes)
            self._periods = {slot_id: i for i, slot_id in enumerate(self._social.period_slots)}
            if (self._brand, self._social.creative) not in self._thresholds:
                raise ValueError("missing processing threshold for social creative")
            self._sensitivities.setdefault(self._social.channel, 0.0)
        self._index, self._pools = {}, {}
        previous = initial_time
        for i, slot in enumerate(self._slots):
            _name(slot.id)
            _finite(slot.start, "slot start")
            _finite(slot.end, "slot end")
            if slot.id in self._index or slot.start < previous or slot.end <= slot.start:
                raise ValueError("slots require unique IDs and positive, disjoint intervals")
            self._index[slot.id] = i
            previous = slot.end
            ceilings = Counter()
            if slot.id in self._periods:
                natural = self._social.capacities.get(slot.id, {})
                if natural and self._social.duration > slot.end - slot.start:
                    raise ValueError("social contact duration must fit its slot")
                for group, layers in natural.items():
                    for layer, limit in layers.items():
                        ceilings[group, layer] += limit
            for pool in slot.pools:
                for name in (pool.audience, pool.channel, pool.provider):
                    _name(name)
                _integer(pool.price, "price")
                _finite(pool.duration, "display duration")
                key = (slot.id, pool.audience, pool.channel)
                if self._social is not None and pool.channel == self._social.channel:
                    raise ValueError("use a distinct channel for social contacts")
                if key in self._pools or pool.audience not in populations:
                    raise ValueError(f"duplicate pool or unknown audience: {key}")
                if not pool.price or not 0 < pool.duration <= slot.end-slot.start:
                    raise ValueError("require positive price and duration that fits in the slot")
                if pool.search_probability is not None:
                    _finite(pool.search_probability, "search probability")
                    if not 0 <= pool.search_probability <= 1:
                        raise ValueError("search probability must be between zero and one")
                self._pools[key] = pool
                self._cash.setdefault(pool.provider, 0)
                self._sensitivities.setdefault(pool.channel, 0.0)
                for layer, (limit, prob) in pool.layers.items():
                    _integer(limit, "capacity")
                    _finite(prob, "availability")
                    cell = pool.audience, layer
                    if cell not in sizes or not 0 <= prob <= 1:
                        raise ValueError("unknown media layer or invalid availability")
                    ceilings[cell] += limit
                    if ceilings[cell] > sizes[cell]:
                        raise ValueError(f"slot overbooks shared population {cell}")
                if sum(limit for limit, _ in pool.layers.values()) >= 10**9:
                    raise ValueError("a public pool must have fewer than 10**9 slots of capacity")
                if pool.priority_limits is not None:
                    if not isinstance(pool.priority_limits, dict):
                        raise ValueError("priority limits must map pool layers to slot counts")
                    for layer, priority in pool.priority_limits.items():
                        _integer(priority, "priority limit")
                        if layer not in pool.layers or priority > pool.layers[layer][0]:
                            raise ValueError("priority inventory must fit inside its pool layer")
        schedule = deepcopy(dict(demand_periods or {}))
        if schedule.keys() - self._index.keys():
            raise ValueError("demand periods must name existing slots")
        if not all(isinstance(config, DemandPeriod) for config in schedule.values()):
            raise ValueError("each demand period requires a DemandPeriod configuration")
        self._search_pools = {}
        for slot in self._slots:
            if any(pool.search_probability is not None for pool in slot.pools):
                if slot.id not in schedule:
                    raise ValueError("search advertising requires a shopping period in the same slot")
                self._search_pools[slot.id] = search_pools(slot)
        self._demand_periods = {
            slot: (period, schedule[slot])
            for period, slot in enumerate(sorted(schedule, key=self._index.__getitem__))
        }
        self._macro = deepcopy(macro)
        self._macro_history = []
        self._initial_time = initial_time
        self._market_factors = (MarketFactors(
            market_factors, seed=seed, start=initial_time, layers=sizes.keys(),
            pools={(group, channel) for _, group, channel in self._pools})
            if market_factors else None)
        shopping = [slot for slot in self._slots if slot.id in schedule]
        self._window_starts = (initial_time, *(slot.end for slot in shopping))
        if self._macro is not None:
            if not isinstance(self._macro, MacroEnvironment):
                raise ValueError("macro must be a MacroEnvironment")
            if self._macro.exposures and self._macro.exposures.keys() != sizes.keys():
                raise ValueError("macro exposures must cover precisely the population layers")
            if shopping:
                self._macro.cycle.state_at(initial_time)
            for policy in self._macro.policies:
                if (policy.effective_period < len(shopping)
                        and policy.announced_at > shopping[policy.effective_period].start):
                    raise ValueError("a channel policy must be announced by its effective shopping opening")
        self._joint = None
        self._demand_history = []
        if schedule:
            if self._memory is None:
                raise ValueError("demand periods require brand memory")
            self._joint = demand_cohorts.initialize(self._memory, ELIGIBLE, initial_demand)
        elif initial_demand is not None:
            raise ValueError("initial demand requires at least one demand period")
        self._supply = None
        self._supply_periods = {}
        self._supply_history = []
        if any(value is not None for value in (supply_products, initial_supply, supply_periods)):
            if not schedule or not isinstance(initial_supply, SupplyState):
                raise ValueError("supply needs demand periods and an initial SupplyState")
            self._supply_products = deepcopy(dict(supply_products or {}))
            if not self._supply_products or not all(isinstance(product, SupplySKU)
                                                    for product in self._supply_products.values()):
                raise ValueError("supply products must map SKUs to SupplySKU configurations")
            self._supply_periods = deepcopy(dict(supply_periods or {}))
            if self._supply_periods.keys() != schedule.keys() or not all(
                    isinstance(plan, SupplyPeriod) for plan in self._supply_periods.values()):
                raise ValueError("supply needs one SupplyPeriod for every demand slot")
            if any(plan.onward_shipments for plan in self._supply_periods.values()):
                raise ValueError("onward shipments must originate in authorized wholesale orders")
            for config in schedule.values():
                if config.fulfillment_limits is not None:
                    raise ValueError("supply replaces fixed demand fulfillment limits")
                if _catalog(config.offers).keys() - self._supply_products.keys():
                    raise ValueError("all offered SKUs must have supply configurations")
            self._supply = deepcopy(initial_supply)
        self._trade_periods = deepcopy(dict(trade_periods or {}))
        self._buyer_accounts = dict(buyer_accounts or {})
        self._trade_rights = deepcopy(trade_rights)
        self._trade = None
        self._trade_history = []
        if trade_periods is not None:
            if (self._supply is None or self._trade_periods.keys() != schedule.keys()
                    or not all(isinstance(p, TradePeriod) for p in self._trade_periods.values())):
                raise ValueError("trade requires physical supply and one TradePeriod per shopping slot")
            if self._buyer_accounts.keys() != sizes.keys() or set(self._buyer_accounts.values()) - self._cash.keys():
                raise ValueError("each consumer layer needs a configured buyer wallet")
            if any(p.offers for p in schedule.values()):
                raise ValueError("configure channel quotes in the trade menu")
            self._trade = TradeState()
        elif buyer_accounts is not None or trade_rights is not None:
            raise ValueError("trade wallets and capacity rights require trade periods")
        self._repeat_purchase = deepcopy(repeat_purchase)
        if repeat_purchase is not None:
            if (not isinstance(repeat_purchase, replenishment_demand.RepeatPurchase) or self._trade is None
                    or initial_demand is not None):
                raise ValueError("repeat purchases require a retail market initialized from its pantry configuration")
            self._joint = replenishment_demand.initialize(self._joint, self._repeat_purchase)
        self._contracts = tuple(wholesale_contracts)
        self._grants = tuple(replenishment_grants)
        self._shipments = {}
        self._retail_owners = {}
        self._stock_families = {}
        self._wholesale_skus = {}
        if self._contracts or self._grants:
            if self._trade is None:
                raise ValueError("wholesale contracts require physical supply and trade")
            self._stock_families = validate_wholesale(self._contracts, self._grants, products=self._supply_products,
                                                      wallets=self._cash)
            self._retail_owners = {c.stock: c.buyer for c in self._contracts}
            resale_pools = {c.stock for c in self._contracts if c.source_stock is not None}
            if (any(self._supply.central.get(stock, 0) for stock in resale_pools)
                    or any(stock in resale_pools for _, stock, _ in self._supply.production)):
                raise ValueError("a resale destination cannot have its own central production stock")
            for plan in self._supply_periods.values():
                if any(plan.transfers.get(stock, 0) for stock in self._retail_owners):
                    raise ValueError("a contracted stock cannot also have scheduled transfers")
                if any(plan.starts.get(stock, 0) for stock in resale_pools):
                    raise ValueError("a resale destination cannot start central production")
            self._wholesale_skus = self._check_retail_owners(
                q for config in self._trade_periods.values() for q in config.quotes)
        self._outlet_networks = tuple(outlet_networks)
        self._outlet_states = initial_outlets(self._outlet_networks)
        self._outlets_by_stock = {n.stock: n for n in self._outlet_networks}
        self._outlet_history = []
        for n in self._outlet_networks:
            if self._trade is None or n.stock not in self._supply_products:
                raise ValueError("outlet networks require a configured retail stock pool")
            if n.province not in populations or n.actor not in self._cash:
                raise ValueError("outlet networks require a market region and a controller wallet")
            if n.fee_recipient is not None and n.fee_recipient not in self._cash:
                raise ValueError("outlet listing fees require a recipient wallet")
        self._cursor, self._time = 0, initial_time
        self._pending = None
        self._completed = {}
        self._events, self._rows, self._pool_log = [], [], []

    def _stop(self, through):
        if through not in self._index or self._index[through] < self._cursor:
            raise ValueError("through must name a future slot")
        return self._index[through] + 1

    def _order_terms(self, req, stop, thresholds=None):
        key = req.slot, req.audience, req.channel
        if (req.actor not in self._budget or key not in self._pools
                or not self._cursor <= self._index[req.slot] < stop):
            raise ValueError("unknown advertiser, unknown pool, or slot outside this decision")
        thresholds = self._thresholds if thresholds is None else thresholds
        if req.brand == self._brand and (req.brand, req.creative) not in thresholds:
            raise ValueError(f"missing processing threshold for {req.creative}")
        price = self._pools[key].price
        quantity = min(req.quantity, req.budget // price)
        return key, quantity, price * quantity

    def is_trade_slot(self, slot):
        return slot in self._trade_periods

    @property
    def macro_enabled(self):
        """Whether this world uses a macro calendar, independent of its undisclosed contents."""
        return self._macro is not None

    def current_shopping_period(self):
        """Booking period at the next opening; ad-only slots do not advance contracts."""
        with self._lock:
            if self._cursor < len(self._slots):
                slot = self._slots[self._cursor].id
                if slot in self._trade_periods:
                    return self._demand_periods[slot][0]
            return None

    def outlet_view(self, actor, *, through):
        """The controller's networks after dated arrivals and before this opening's decisions."""
        with self._lock:
            if self._pending is not None or self._stop(through) != self._cursor + 1:
                raise ValueError("outlet observations require the current decision opening")
            owned = tuple(n for n in self._outlet_networks if n.actor == actor)
            if not owned or through not in self._trade_periods:
                return {}
            period = self._demand_periods[through][0]
            states = advance_outlets(owned, self._outlet_states, period)
            _, _, _, opening = self._opening_trade()
            return {n.id: outlet_status(n, states[n.id], opening["free_on_hand"][n.stock]) for n in owned}

    def outlet_payments(self, actions):
        """Opening cash needed for listing applications, independent of the media authorization."""
        return outlet_fees(self._outlet_networks, actions)

    def wholesale_view(self, actor, contract_id, *, through):
        """The actor's opening wallet, owned stock and published local sales."""
        with self._lock:
            stop = self._stop(through)
            if (self._pending is not None or stop != self._cursor + 1
                    or through not in self._trade_periods):
                raise ValueError("wholesale observations require the current decision opening")
            contract = next((c for c in self._contracts if c.id == contract_id), None)
            if contract is None:
                raise ValueError("unknown wholesale contract")
            period = self._demand_periods[through][0]
            grants = sorted((g for g in self._grants if g.contract == contract_id),
                            key=lambda g: g.first)
            party = actor in (contract.buyer, contract.supplier)
            if not party and not any(g.actor == actor and g.first <= period <= g.last for g in grants):
                raise ValueError("actor has no access to this wholesale contract")
            cash, state, supplied, opening = self._opening_trade()
            sales = []
            for row in self._trade_history:
                when = row["period"]
                # The release lag belongs to the sale's vintage. Contract parties keep
                # receiving receipts after the last dispatch opportunity.
                terms = next((g for g in reversed(grants) if g.first <= when), None)
                if (terms is None or when + terms.sales_lag > period
                        or not party and (terms.actor != actor or when > terms.last)):
                    continue
                units = sum(o["delivered"] for o in row["orders"].values()
                            if o["stock"] == contract.stock and o["seller"] == contract.buyer)
                sales.append((when, units))
            result = dict(period=period, sales=tuple(sales),
                          available_cash=cash[actor] - held_cash(state).get(actor, 0),
                          shipments=tuple(s for s, _, _ in self._shipments.values()
                                          if s.contract == contract_id and (party or s.actor == actor)))
            stock = contract.stock
            if actor == contract.supplier:
                if contract.source_stock is None:
                    result["central"] = supplied.central[stock]
                else:
                    result.update(source_stock=contract.source_stock,
                                  source_free_on_hand=opening["free_on_hand"][contract.source_stock])
            if actor == contract.buyer:
                locked = opening["stock_holds"].get((stock, -1), 0)
                free = opening["free_on_hand"][stock]
                transit = Counter()
                for due, key, units in supplied.transit:
                    if key == stock:
                        transit[due] += units
                locked_transit = tuple(sorted((due, units) for (key, due), units in opening["stock_holds"].items()
                                              if key == stock and due > period and units))
                result.update(on_hand=free+locked, free_on_hand=free, locked_units=locked,
                              transit=tuple(sorted(transit.items())), locked_transit=locked_transit)
            return result

    def macro_view(self, actor):
        """Released messages at the decision opening, or at final close after the last slot."""
        with self._lock:
            if actor not in self._cash:
                raise ValueError("unknown participant")
            if self._macro is None:
                return MacroView()
            now = self._slots[self._cursor].start if self._cursor < len(self._slots) else self._time
            return self._macro.view(actor, now)

    def applicable_terms(self, channel):
        """Trusted seller-menu lookup. Only the current shopping opening has new contracts."""
        with self._lock:
            period = self.current_shopping_period()
            return self._macro.terms(channel, period) if self._macro is not None and period is not None else None

    def _check_retail_owners(self, quotes):
        skus = self._wholesale_skus.copy()
        if self._stock_families:
            for q in self._trade.quotes.values():
                if q.stock in self._stock_families:
                    skus[self._stock_families[q.stock]] = q.sku
        for q in quotes:
            if q.seller != self._retail_owners.get(q.stock, q.seller):
                raise ValueError("only the retail stock owner may offer contracted stock")
            family = self._stock_families.get(q.stock)
            if family is not None and skus.setdefault(family, q.sku) != q.sku:
                raise ValueError("an onward wholesale chain must carry the same SKU")
        return skus

    def _opening_trade(self):
        """Project only dated receipts and existing orders, without committing them."""
        slot = self._slots[self._cursor].id
        state, cash = self._trade, self._cash
        supply, report = None, None
        if slot in self._trade_periods:
            period, _ = self._demand_periods[slot]
            plan = SupplyPeriod(self._supply_periods[slot].delivery_limits)
            supply = prepare_supply(self._supply, self._supply_products, plan, period=period)
            state, cash, report = clear_slot(state, period, self._trade_periods[slot], supply,
                                             plan.delivery_limits, cash, self._seed, rights=self._trade_rights)
        return cash, state, supply, report

    def opening_available_cash(self, actor, *, through):
        """Actor's spendable wallet at this opening, after dated receipts and goods holds."""
        with self._lock:
            self._stop(through)
            if actor not in self._cash or self._pending is not None:
                raise ValueError("opening cash requires a known wallet and a decision boundary")
            cash, state, _, _ = self._opening_trade()
            return cash[actor] - (held_cash(state).get(actor, 0) if state is not None else 0)

    def can_reserve(self, actor, requests, *, through):
        """Check an authorized plan against posted terms and its own available account only."""
        with self._lock:
            if actor not in self._cash or (actor not in self._budget and self._trade is None) or self._pending is not None:
                raise ValueError("plan quotes require a known advertiser and a decision boundary")
            stop = self._stop(through)
            total = 0
            for req in requests:
                _check_request(req)
                if req.actor != actor:
                    raise ValueError("a plan can only charge its own advertiser")
                _, _, hold = self._order_terms(req, stop)
                total += hold
            if not total:
                return True
            return total <= min(self.opening_available_cash(actor, through=through), self._budget[actor])

    def _prepare(self, decision_id, requests, through, quotes=None, replenishments=(), outlet_actions=(),
                 payments=(), terms=None):
        _name(decision_id)
        batch = list(requests)
        for req in batch:
            _check_request(req)
        if quotes is not None:
            menu = {}
            for quote in quotes:
                if not isinstance(quote, Quote) or menu.setdefault(quote.id, quote) != quote:
                    raise ValueError("expected distinct immutable quote versions")
            quotes = tuple(menu[key] for key in sorted(menu))
            self._check_retail_owners(quotes)
        orders = tuple(replenishments)
        if any(not isinstance(order, ReplenishmentOrder) for order in orders):
            raise ValueError("expected replenishment orders")
        orders = tuple(sorted(orders, key=lambda order: order.id))
        actions = []
        for entry in outlet_actions:
            if (not isinstance(entry, (tuple, list)) or len(entry) != 2
                    or not isinstance(entry[0], str) or not isinstance(entry[1], OutletAction)):
                raise ValueError("outlet actions require a submitting actor and an OutletAction")
            actions.append(tuple(entry))
        actions = tuple(sorted(actions, key=lambda pair: (pair[0], pair[1].network)))
        signature = through, tuple(sorted(batch)), quotes, orders
        if actions:
            signature += (actions,)
        payments = tuple(payments)
        for payer, payee, amount in payments:
            if (payer not in self._cash or payee not in self._cash or payer == payee
                    or type(amount) is not int or amount <= 0):
                raise ValueError("invalid operating payment")
        if payments:
            signature += (("payments", payments),)
        if terms is not None:
            if not isinstance(terms, PeriodTerms):
                raise ValueError("expected retail period terms")
            signature += (("terms", terms),)
        if decision_id in self._completed:
            if self._completed[decision_id] != signature:
                raise ValueError("completed decision ID reused with different inputs")
            return None
        if self._pending is not None:
            if (decision_id, signature) != (self._pending.id, self._pending.signature):
                raise ValueError("another decision is reserved or its inputs changed")
            return self._pending
        stop = self._stop(through)
        products = getattr(self, "_supply_products", None)
        opening_rules = None
        thresholds = self._thresholds
        if terms is not None:
            media_only = terms.processing_thresholds and not (
                terms.shelf_weights or terms.demand_rules or terms.transfer_leads)
            if stop != self._cursor + 1 or (not media_only and through not in self._demand_periods):
                raise ValueError("retail terms require one current shopping opening")
            thresholds = terms.with_processing_thresholds(thresholds)
            if terms.transfer_leads:
                products = terms.with_transfer_leads(products)
            if terms.shelf_weights or terms.demand_rules:
                _, config = self._demand_periods[through]
                opening_rules = terms.with_demand_rules(_groups(self._cohorts, config.rules))
        if payments and (stop != self._cursor + 1 or through not in self._trade_periods):
            raise ValueError("operating payments require a current trading slot")
        if quotes is not None:
            shopping = [s.id for s in self._slots[self._cursor:stop] if s.id in self._trade_periods]
            if shopping != [through]:
                raise ValueError("a choice of quotes belongs to exactly one current shopping slot")
        demands, held = defaultdict(Counter), Counter()
        for req in batch:
            key, d, cost = self._order_terms(req, stop, thresholds)
            demands[key][req.actor, req.brand, req.creative] += d
            held[req.actor] += cost
        opening_cash, opening_trade, _, opening_report = self._opening_trade()
        goods_holds = held_cash(opening_trade) if opening_trade is not None else {}
        wholesale_supply, shipments = None, ()
        purchase_holds = Counter()
        for payer, _, amount in payments:
            purchase_holds[payer] += amount
        if orders:
            if not self._contracts or stop != self._cursor + 1 or through not in self._trade_periods:
                raise ValueError("replenishment requires this opening's wholesale contract and trade slot")
            period = self._demand_periods[through][0]
            plan, wholesale_payments, shipments = prepare_wholesale(
                self._contracts, self._grants, orders, period=period, products=products,
                plan=self._supply_periods[through], previous=(s for s, _, _ in self._shipments.values()))
            wholesale_supply = prepare_supply(self._supply, products, plan, period=period)
            for stock, units in wholesale_supply.on_hand_dispatches.items():
                if units > opening_report["free_on_hand"][stock]:
                    raise ValueError("onward wholesale exceeds free on-hand stock")
            payments += wholesale_payments
            for payer, _, amount in wholesale_payments:
                purchase_holds[payer] += amount
        outlet_states = None
        if actions:
            if stop != self._cursor + 1 or through not in self._trade_periods:
                raise ValueError("outlet decisions require a current shopping opening")
            outlet_states = advance_outlets(self._outlet_networks, self._outlet_states,
                                           self._demand_periods[through][0], actions)
            fees = self.outlet_payments(actions)
            payments += fees
            for payer, _, amount in fees:
                purchase_holds[payer] += amount
        for actor in held.keys() | purchase_holds.keys():
            spendable = opening_cash[actor] - goods_holds.get(actor, 0)
            if held[actor] + purchase_holds[actor] > spendable or held[actor] > self._budget.get(actor, 0):
                raise ValueError(f"insufficient cash or spending budget for {actor}")
        return _Round(decision_id, signature, stop, demands, held, quotes, opening_cash, opening_trade,
                      wholesale_supply, payments, shipments, purchase_holds, outlet_states, actions,
                      products, opening_rules, thresholds)

    def submit(self, decision_id, requests, *, through, quotes=None, replenishments=(), outlet_actions=(),
               terms=None):
        """Reserve a decision batch. Its own reservation is now visible to each actor."""
        with self._lock:
            prepared = self._prepare(decision_id, requests, through, quotes, replenishments, outlet_actions,
                                     terms=terms)
            if prepared is not None:
                self._pending = prepared

    def settle(self, decision_id):
        """Deliver all slots in the reserved decision and publish their results together."""
        with self._lock:
            if decision_id in self._completed:
                return
            if self._pending is None or self._pending.id != decision_id:
                raise ValueError("no matching reservation")
            self._execute(self._pending)

    def decide(self, decision_id, requests, *, through, quotes=None, replenishments=(), outlet_actions=(),
               prepare_feedback=None, prepare_trade_feedback=None, payments=(), terms=None):
        """Settle atomically. An optional pure trusted callback prepares feedback before commit.

        The callback receives this batch's private settlement rows grouped by actor, in
        the same format as report(actor). It can also run on an idempotent replay.
        """
        with self._lock:
            if prepare_feedback is not None and prepare_trade_feedback is not None:
                raise ValueError("supply one feedback consumer for this batch")
            prepared = self._prepare(decision_id, requests, through, quotes, replenishments, outlet_actions,
                                     payments, terms)
            if prepared is not None:
                return self._execute(prepared, prepare_feedback, prepare_trade_feedback)
            if prepare_trade_feedback is not None:
                rows = self._group_reports(r for r in self._rows if r["decision_id"] == decision_id)
                reports = tuple(deepcopy(r) for r in self._trade_history if r["decision_id"] == decision_id)
                return prepare_trade_feedback(rows, reports)
            if prepare_feedback is not None:
                rows = (r for r in self._rows if r["decision_id"] == decision_id)
                return prepare_feedback(self._group_reports(rows))

    def _settle_demand(self, joint, slot, rules, supply=None):
        period, config = self._demand_periods[slot.id]
        offers, limits = config.offers, config.fulfillment_limits
        if supply is not None:
            if self._supply_periods[slot.id].disclose_stockouts:
                offers = tuple(offer for offer in offers if supply.on_hand[offer.sku] > 0)
            limits = {offer.sku: supply.limits[offer.sku] for offer in offers}
        flows, report = advance_demand(
            demand_cohorts.by_layer(joint), seed=self._seed, period=period,
            tracked_brand=self._brand, offers=offers, rules=rules, fulfillment_limits=limits)
        updated = demand_cohorts.apply_flows(joint, flows, seed=self._seed, period=period)
        return updated, dict(report, slot=slot.id, time=slot.end)

    @staticmethod
    def _group_reports(rows):
        private = defaultdict(list)
        for row in rows:
            private[row["actor"]].append(_private_row(row))
        return dict(private)

    def _execute(self, run, prepare_feedback=None, prepare_trade_feedback=None):
        # Work on local state. No delivery/payment is published if a later slot fails.
        cohorts, time = self._cohorts, self._time
        memories, messages = self._memory, self._messages
        rows, events, pool_log = [], [], []
        history, sent, receipts = [], [], []
        joint, demand_history = self._joint, []
        supply_state, supply_history = self._supply, []
        cash, budget = self._cash.copy(), self._budget.copy()
        trade_state, trade_history = self._trade, []
        outlet_states, outlet_history = self._outlet_states, []
        macro_history = []
        ad_holds = run.held.copy()
        for slot in self._slots[self._cursor:run.stop]:
            supply = None
            if slot.id in self._supply_periods:
                period, _ = self._demand_periods[slot.id]
                supply = run.wholesale_supply or prepare_supply(
                    supply_state, run.supply_products, self._supply_periods[slot.id], period=period)
            terms = None
            if slot.id in self._demand_periods:
                shopping_period, demand_config = self._demand_periods[slot.id]
                rules = demand_config.rules if run.opening_rules is None else run.opening_rules
                start = self._window_starts[shopping_period]
                if self._market_factors is not None:
                    by_layer = _groups(self._cohorts, rules)
                    baselines = {key: rule.trigger_probability for key, rule in by_layer.items()}
                    probabilities = self._market_factors.demand_probabilities(
                        baselines, start, slot.end, macro=self._macro, days_per_time_unit=self._days_per_unit)
                elif self._macro is not None:
                    probabilities = self._macro.probabilities(
                        start, slot.end, days_per_time_unit=self._days_per_unit)
                else:
                    probabilities = {}
                if probabilities:
                    rules = {key: replace(rule, trigger_probability=probabilities[key])
                             for key, rule in _groups(self._cohorts, rules).items()}
                if self._macro is not None:
                    terms = self._macro.settlement_terms(shopping_period)
                    macro_history.append(dict(
                        slot=slot.id, period=shopping_period, opening_time=slot.start,
                        from_time=start, time=slot.end, probabilities=probabilities,
                        segments=self._macro.cycle.segments(start, slot.end), settlement_terms=terms))
            search_inventory = {}
            if slot.id in self._search_pools:
                joint, rules, search_inventory = prepare_search(
                    joint, rules, self._search_pools[slot.id], period=shopping_period, seed=self._seed,
                    repeat_purchase=self._repeat_purchase is not None)
            first_row = len(rows)
            deliveries = {}
            availability = (self._market_factors.media_multipliers(slot.start, slot.end)
                            if self._market_factors is not None else {})
            for pool in sorted(slot.pools, key=lambda p: (p.audience, p.channel)):
                key = slot.id, pool.audience, pool.channel
                pool_deliveries, pool_rows, audit = allocate_pool(
                    slot.id, pool, run.demands.get(key, {}), seed=self._seed,
                    search=search_inventory.get((pool.audience, pool.channel)),
                    availability=availability.get((pool.audience, pool.channel), 1.))
                deliveries.update(pool_deliveries)
                rows.extend(pool_rows)
                pool_log.append(audit)
            period = self._periods.get(slot.id)
            if period is not None:
                due = [m for m in messages if m.due_period == period]
                messages = tuple(m for m in messages if m.due_period != period)
                amounts, arrivals = self._social.allocate(due, period, self._seed)
                for (source, group, layer), count in amounts.items():
                    key = (group, layer, self._social.channel, source, self._brand,
                           self._social.creative, self._social.duration)
                    deliveries[key] = count
                receipts.extend(dict(row, slot=slot.id, time=slot.end) for row in arrivals)
            settings = dict(seed=self._seed, slot_id=slot.id, delta=slot.end-time,
                decay=self._decay, tracked_brand=self._brand, marked_channels=self._marks,
                scale=self._scale, thresholds=run.processing_thresholds, sensitivities=self._sensitivities)
            if memories is None:
                cohorts, processed = advance(cohorts, deliveries, **settings)
            else:
                cohorts, processed, memories, changes = advance_with_memory(
                    cohorts, deliveries, memory=memories, half_life_days=self._half_lives,
                    elapsed_days=(slot.end-time)*self._days_per_unit, joint=joint,
                    search_pools=search_inventory, **settings)
                if joint is not None:
                    joint = changes.pop("demand_joint")
                    if search_inventory:
                        finish_search(joint, self._search_pools[slot.id])
                for (group, layer), row in changes["layers"].items():
                    history.append(dict(row, audience=group, layer=layer, slot=slot.id,
                                        from_time=time, time=slot.end))
            if period is not None:
                strong = Counter()
                for (group, _), row in changes["layers"].items():
                    strong[group] += row["after"][2]
                outgoing = self._social.emit(strong, period, self._seed)
                messages += outgoing
                sent.extend(dict(asdict(m), slot=slot.id, time=slot.end) for m in outgoing)
            transfers = list(run.operating_payments)
            for row in rows[first_row:]:
                ad_holds[row["actor"]] -= row["reserved"]
                budget[row["actor"]] -= row["paid"]
                transfers.append((row["actor"], row["provider"], row["paid"]))
            if slot.id in self._trade_periods:
                config = self._trade_periods[slot.id]
                if self._outlet_networks:
                    outlet_states = (run.outlet_states if run.outlet_states is not None else
                                     advance_outlets(self._outlet_networks, outlet_states, shopping_period))
                trade_state, cash, joint, demand_record, supply_state, supply_record, trade_record = trade_slot(
                    trade_state, joint=joint, period=shopping_period, config=config, supply=supply,
                    supply_plan=self._supply_periods[slot.id],
                    quotes=config.quotes if run.quotes is None else run.quotes,
                    rules=rules, accounts=self._buyer_accounts, tracked_brand=self._brand,
                    seed=self._seed, cash=cash, other_holds=ad_holds, transfers=transfers,
                    rights=self._trade_rights, settlement_terms=terms, repeat_purchase=self._repeat_purchase,
                    outlet_networks=self._outlets_by_stock, outlet_states=outlet_states)
                if self._outlet_networks:
                    network_rows = trade_record.pop("outlets")
                    for _, action in run.outlet_actions:
                        row = network_rows[action.network]
                        n = self._outlets_by_stock[row["opening"]["stock"]]
                        row.update(action=asdict(action), listing_fee_paid=n.listing_fee * action.list_outlets)
                    outlet_history.append(dict(period=shopping_period, slot=slot.id, time=slot.end,
                                               networks=network_rows))
                # New same-period sales can pay only after all new commitments were made.
                for payout in trade_record["payouts"]:
                    booked = trade_state.orders[payout["order_id"]].booked
                    at_opening = booked < shopping_period
                    payout.update(posting_phase="opening" if at_opening else "shopping",
                                  posted_at=slot.start if at_opening else slot.end)
                if self._contracts:
                    supply_record["ownership"] = stock_ownership(self._contracts, supply_state)
                    supply_record["wholesale_dispatched"] = tuple(s.id for s in run.shipments)
                    supply_record["wholesale_arrived"] = tuple(
                        s.id for s, _, _ in self._shipments.values() if s.due == shopping_period)
                trade_history.append(dict(trade_record, slot=slot.id, time=slot.end))
                supply_history.append(dict(supply_record, slot=slot.id, time=slot.end))
                demand_history.append(dict(demand_record, slot=slot.id, time=slot.end))
            else:
                for payer, payee, paid in transfers:
                    cash[payer] -= paid
                    cash[payee] += paid
            if slot.id in self._demand_periods and slot.id not in self._trade_periods:
                joint, demand_record = self._settle_demand(joint, slot, rules, supply)
                demand_history.append(demand_record)
                if supply is not None:
                    intents, delivered = Counter(), Counter()
                    for batch in demand_record["intent_batches"]:
                        intents[batch["sku"]] += batch["requested"]
                        delivered[batch["sku"]] += batch["delivered"]
                    supply_state, supply_record = settle_supply(
                        supply, intents=intents, delivered=delivered)
                    supply_history.append(dict(supply_record, slot=slot.id, time=slot.end))
            for key, count in sorted(deliveries.items()):
                group, layer, channel, actor, brand, creative, duration = key
                events.append(dict(id=(slot.id, *key[:-1]), slot=slot.id, time=slot.end,
                                   audience=group, layer=layer, channel=channel, actor=actor,
                                   brand=brand, creative=creative, duration=duration,
                                   delivered=count, processed=processed.get(key)))
                if memories is not None and key in changes["deliveries"]:
                    events[-1].update(changes["deliveries"][key])
                if self._social is not None and channel == self._social.channel:
                    events[-1].update(origin="word_of_mouth", source=actor)
            time = slot.end
        for record in chain(rows, pool_log, events, history, sent, receipts, demand_history,
                            supply_history, trade_history, macro_history, outlet_history):
            record["decision_id"] = run.id
        feedback = prepare_feedback(self._group_reports(rows)) if prepare_feedback is not None else None
        if prepare_trade_feedback is not None:
            feedback = prepare_trade_feedback(self._group_reports(rows), tuple(deepcopy(trade_history)))
        for shipment in run.shipments:
            self._shipments[shipment.id] = (shipment, self._slots[run.stop - 1].id, run.id)
        self._trade = trade_state
        self._trade_history.extend(trade_history)
        self._outlet_states = outlet_states
        self._outlet_history.extend(outlet_history)
        self._macro_history.extend(macro_history)
        self._events.extend(events)
        self._rows.extend(rows)
        self._pool_log.extend(pool_log)
        self._memory, self._messages = memories, messages
        self._memory_history.extend(history)
        self._social_sent.extend(sent)
        self._social_receipts.extend(receipts)
        self._joint = joint
        self._demand_history.extend(demand_history)
        self._supply = supply_state
        self._supply_history.extend(supply_history)
        self._cash, self._budget, self._cohorts = cash, budget, cohorts
        self._time, self._cursor = time, run.stop
        self._completed[run.id] = run.signature
        self._pending = None
        return feedback

    def report(self, actor):
        with self._lock:
            if actor not in self._budget:
                raise ValueError("unknown advertiser")
            held = self._pending.held[actor] if self._pending else 0
            cash, state = self._reported_wallet(actor)
            trade_hold = held_cash(state).get(actor, 0) if state is not None else 0
            purchase = self._pending.purchase_holds[actor] if self._pending else 0
            return dict(**self._report_times(), reserved=held + purchase + trade_hold,
                        balance=cash-held-purchase-trade_hold,
                        budget_remaining=self._budget[actor]-held,
                        rows=[_private_row(r) for r in self._rows if r["actor"] == actor])

    def _report_times(self):
        if self._trade is None:
            return {"as_of": self._time}
        # During submission the wallet includes dated opening business. Completed
        # receipts stay at the previous close until the whole batch commits.
        as_of = self._slots[self._cursor].start if self._pending is not None else self._time
        return {"as_of": as_of, "history_as_of": self._time}

    def _reported_wallet(self, actor):
        if self._pending is not None:
            # Media reservations can use receipts that settle at the opening of this slot.
            return self._pending.opening_cash[actor], self._pending.opening_trade
        return self._cash[actor], self._trade

    def trade_report(self, actor):
        """Participant's own goods orders, payouts and outstanding account claims."""
        with self._lock:
            if self._trade is None or actor not in self._cash:
                raise ValueError("trade reporting requires a participant wallet")
            history = []
            for record in self._trade_history:
                orders, services = {}, {}
                for oid, row in record["orders"].items():
                    if actor == row["service_provider"] and row["delivered"]:
                        services[oid] = dict(payer=row["seller"], delivered=row["delivered"],
                                             amount=row["service_paid"])
                    if actor == row["seller"]:
                        orders[oid] = {k: v for k, v in row.items() if k != "retry_of"}
                    elif actor in (row["buyer"], row["channel"]):
                        internal = {"service_provider", "service_paid", "service_fee", "agreement_id",
                                    "stock", "resource", "retry_of"}
                        if actor != row["channel"]:
                            internal.update(("fee", "settlement_lag", "settlement_version", "settlement_due"))
                        orders[oid] = {key: value for key, value in row.items() if key not in internal}
                payouts = []
                for row in record["payouts"]:
                    if actor in (row["seller"], row["channel"]):
                        amount = ((actor == row["seller"]) * row["seller_amount"]
                                  + (actor == row["channel"]) * row["channel_amount"])
                        payouts.append(dict(order_id=row["order_id"], quote_id=row["quote_id"],
                                            period=row["period"], amount=amount,
                                            posting_phase=row["posting_phase"], posted_at=row["posted_at"]))
                history.append(dict(slot=record["slot"], period=record["period"],
                                    orders=orders, payouts=payouts, services=services,
                                    returns=_private_returns(record["returns"], actor)))
            balance, account_state = self._reported_wallet(actor)
            payables = []
            for claim in account_state.payables:
                order = account_state.orders[claim.order_id]
                quote = account_state.quotes[order.quote_id]
                amount = ((quote.price - quote.fee) * (actor == quote.seller)
                          + quote.fee * (actor == quote.channel)) * claim.units
                if amount:
                    payables.append(dict(order_id=claim.order_id, due=claim.due, amount=amount))
            refund_claims = []
            for lot in account_state.return_lots:
                order = account_state.orders[lot.order_id]
                quote = account_state.quotes[order.quote_id]
                if actor not in (order.buyer, quote.seller, quote.channel):
                    continue
                policy = quote.return_policy
                inspected = lot.signed_period + policy.request_lag + policy.inspection_lag
                if inspected >= account_state.next_period:
                    continue
                claim = dict(order_id=lot.order_id, quote_id=quote.id, signed_period=lot.signed_period,
                             units=lot.unpaid, due=inspected + policy.refund_lag)
                if actor == order.buyer:
                    claim["buyer_credit"] = lot.unpaid * quote.price
                if actor == quote.seller:
                    claim["seller_reversal"] = lot.unpaid * (quote.price - quote.fee)
                if actor == quote.channel:
                    claim["channel_reversal"] = lot.unpaid * quote.fee
                refund_claims.append(claim)
            held = held_cash(account_state).get(actor, 0)
            if self._pending is not None:
                held += self._pending.held[actor] + self._pending.purchase_holds[actor]
            return deepcopy(dict(**self._report_times(), balance=balance, held=held,
                                 available=balance-held, history=history, payables=payables,
                                 refund_claims=refund_claims))

    def last_delivery_events(self):
        """Evaluator receipts for the latest settled slot, in delivery order."""
        with self._lock:
            if not self._cursor:
                return []
            slot = self._slots[self._cursor - 1].id
            recent = []
            for event in reversed(self._events):
                if event["slot"] != slot:
                    break
                recent.append(deepcopy(event))
            return recent[::-1]

    def last_delivery_by_channel_layer(self, actor):
        """Evaluator counts for sampling the latest settled slot."""
        with self._lock:
            totals = Counter()
            if self._cursor:
                slot = self._slots[self._cursor - 1].id
                for event in reversed(self._events):
                    if event["slot"] != slot:
                        break
                    if event["actor"] == actor and event.get("origin") != "word_of_mouth":
                        totals[event["channel"], event["layer"]] += event["delivered"]
            return totals

    def last_delivery_by_layer(self, actor):
        totals = Counter()
        for (_, layer), count in self.last_delivery_by_channel_layer(actor).items():
            totals[layer] += count
        return totals

    def reach_by_layer(self):
        with self._lock:
            # Cumulative unique people per (audience, media layer) in the current window.
            return {
                key: sum(count for (frequency, _, _), count in cells.items() if frequency > 0)
                for key, cells in self._cohorts.items()
            }

    def memory_by_layer(self):
        """Trusted current (unknown, weak, strong) counts by population layer."""
        with self._lock:
            if self._memory is None:
                raise ValueError("brand memory is disabled")
            return memory.by_layer(self._memory)

    def demand_by_layer(self):
        """Trusted purchase-stage counts split by current memory (unknown, weak, strong)."""
        with self._lock:
            if self._joint is None:
                raise ValueError("market demand is disabled")
            return demand_cohorts.by_layer(self._joint)

    def awareness_survey(self, wave_id, *, scope, sample_size, layers=None,
                         published_at=None, sensitivity=1.0, false_positive=0.0):
        """Measure a wave once. Return the report once its publication time arrives."""
        with self._lock:
            _name(wave_id)
            states = self.memory_by_layer()
            selected = tuple(sorted(states if layers is None else layers))
            if len(set(selected)) != len(selected) or any(key not in states for key in selected):
                raise ValueError("survey layers must be distinct existing population layers")
            settings = scope, sample_size, selected, published_at, sensitivity, false_positive
            if wave_id in self._surveys:
                original, report = self._surveys[wave_id]
                if original != settings:
                    raise ValueError("survey wave ID reused with different parameters")
            else:
                report = sample_awareness({key: states[key] for key in selected}, seed=self._seed,
                    wave_id=wave_id, brand=self._brand, scope=scope, sample_size=sample_size,
                    measured_at=self._time, published_at=self._time if published_at is None else published_at,
                    sensitivity=sensitivity, false_positive=false_positive)
                self._surveys[wave_id] = settings, report
            return report.copy() if report["published_at"] <= self._time else None

    def published_surveys(self):
        with self._lock:
            return {wave: report.copy() for wave, (_, report) in self._surveys.items()
                    if report["published_at"] <= self._time}

    def audit(self):
        with self._lock:
            data = dict(as_of=self._time, balances=self._cash, budgets=self._budget,
                        events=self._events, settlements=self._rows, pools=self._pool_log,
                        cohorts=self._cohorts, reach_by_layer=self.reach_by_layer(),
                        population=summarize(self._cohorts))
            if self._memory is not None:
                data.update(memory=self._memory, memory_by_layer=self.memory_by_layer(),
                            memory_history=self._memory_history)
            if self._social is not None:
                data.update(social_sent=self._social_sent, social_receipts=self._social_receipts,
                            social_pending=[asdict(m) for m in self._messages])
            if self._joint is not None:
                data.update(demand_joint=self._joint, demand_by_layer=self.demand_by_layer(),
                            demand_history=self._demand_history)
            if self._macro is not None:
                data.update(macro_history=self._macro_history)
            if self._market_factors is not None:
                data["market_factor_history"] = self._market_factors.history(self._initial_time, self._time)
            if self._supply is not None:
                data.update(supply_state=asdict(self._supply), supply_history=self._supply_history)
            if self._trade is not None:
                data.update(trade_state=asdict(self._trade), trade_history=self._trade_history)
            if self._contracts:
                data.update(stock_ownership=stock_ownership(self._contracts, self._supply),
                            wholesale_history=[dict(s.record(), slot=slot, decision_id=decision)
                                               for s, slot, decision in self._shipments.values()])
            if self._outlet_networks:
                data.update(outlet_history=self._outlet_history)
            return deepcopy(data)

    def new_window(self):
        """Start a fresh reach/frequency window at a decision boundary; load survives."""
        with self._lock:
            if self._pending is not None:
                raise ValueError("finish the pending decision before opening a new window")
            self._cohorts = reset_window(self._cohorts)
            if self._memory is not None:
                self._memory = memory.reset_window(self._memory)
            if self._joint is not None:
                self._joint = demand_cohorts.reset_window(self._joint)
