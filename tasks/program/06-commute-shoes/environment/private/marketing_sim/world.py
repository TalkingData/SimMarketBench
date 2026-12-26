"""Build a configured market and advance its authorized decisions one opening at a time."""
from collections.abc import Mapping
from dataclasses import KW_ONLY, asdict, dataclass, fields, is_dataclass
from hashlib import sha256
from json import dumps, loads
from numbers import Integral, Real

from .agreements import TradeRights
from .calendar_market import CalendarDefinition, CalendarMarket, freeze_inputs
from .market_engine import MarketEngine, Pool, Request, Slot
from .demand import DemandPeriod, DemandRules
from .macro import MacroEnvironment, MarketFactor
from .outlets import OutletAction, OutletNetwork
from .period_terms import PeriodTerms
from .repeat_purchase import RepeatPurchase
from .social import SocialSpread
from .supply import SupplyPeriod, SupplySKU, SupplyState, prepare_supply
from .trade import Quote
from .trade_market import TradePeriod, check_quote_resources
from .wholesale import ReplenishmentGrant, ReplenishmentOrder, WholesaleContract


@dataclass(frozen=True)
class ReplenishmentPolicy:
    """A background controller's decision rule. Authority comes from a separate grant."""

    contract: str
    actor: str
    rule: str
    quantity: int  # fixed order, or the first order before a sales receipt is available

    def __post_init__(self):
        if self.rule not in ("fixed", "last_sales", "cash_limited_last_sales"):
            raise ValueError("unknown replenishment rule")
        if type(self.quantity) is not int or self.quantity < 0:
            raise ValueError("policy quantity must be a nonnegative integer")


@dataclass(frozen=True)
class WorldDefinition:
    """Initial conditions, relations, calendars and controls. Times are in calendar units."""

    id: str
    version: str
    populations: Mapping
    slots: tuple[Slot, ...]
    balances: Mapping[str, int]
    tracked_brand: str
    thresholds: Mapping
    _: KW_ONLY
    budgets: Mapping | None = None
    initial_time: float = 0.0
    days_per_time_unit: float = 1.0
    initial_cohorts: Mapping | None = None
    decay: float = 0.0
    scale: float = 1.0
    sensitivities: Mapping | None = None
    marked_channels: tuple[str, ...] = ()
    memory_half_life_days: float | Mapping | None = None
    initial_memory: Mapping | None = None
    social: SocialSpread | None = None
    demand_periods: Mapping[str, DemandPeriod] | None = None
    initial_demand: Mapping | None = None
    supply_products: Mapping[str, SupplySKU] | None = None
    initial_supply: SupplyState | None = None
    supply_periods: Mapping[str, SupplyPeriod] | None = None
    trade_periods: Mapping[str, TradePeriod] | None = None
    buyer_accounts: Mapping | None = None
    trade_rights: TradeRights | None = None
    macro: MacroEnvironment | None = None
    wholesale_contracts: tuple[WholesaleContract, ...] = ()
    replenishment_grants: tuple[ReplenishmentGrant, ...] = ()
    replenishment_policies: tuple[ReplenishmentPolicy, ...] = ()
    repeat_purchase: RepeatPurchase | None = None
    outlet_networks: tuple[OutletNetwork, ...] = ()
    market_factors: tuple[MarketFactor, ...] = ()
    rules_revision: str | None = None  # External scenario logic version for checkpoint compatibility.


@dataclass(frozen=True)
class WorldDecision:
    id: str
    slot: str
    requests: tuple[Request, ...]
    quotes: tuple[Quote, ...] | None
    # None uses the world's policies. An explicitly empty tuple requests no replenishment.
    orders: tuple[tuple[str, ReplenishmentOrder], ...] | None
    outlet_actions: tuple[tuple[str, OutletAction], ...] = ()
    payments: tuple[tuple[str, str, int], ...] = ()
    inputs: str | None = None  # Frozen scenario submission. Retail execution uses the typed instructions.
    terms: PeriodTerms | None = None


@dataclass(frozen=True)
class WorldEvent:
    decision: WorldDecision
    accepted: bool
    replenishments: tuple[ReplenishmentOrder, ...] = ()
    reason: str = ""
    conditions: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class WorldCheckpoint:
    """Replay against the same versioned definition, including all outstanding obligations."""

    world_id: str
    version: str
    seed: int
    definition_hash: str
    events: tuple[WorldEvent, ...]
    initial_conditions: tuple[tuple[str, str], ...] = ()


# Older definitions were fingerprinted before these optional fields existed.
_OMIT_DEFAULTS = {
    CalendarDefinition: ("phases",),
    Quote: ("return_policy", "coupon_value"),
    WorldDefinition: ("repeat_purchase", "outlet_networks", "market_factors", "rules_revision"),
    DemandRules: ("channel_choice_scale", "stockout_retry_probability", "shelf"),
    Pool: ("search_probability",),
    SupplyPeriod: ("onward_shipments",),
    WholesaleContract: ("source_stock",),
}


def _definition_value(value):
    """Canonical values for the supported configuration types, including tuple-keyed maps."""
    if isinstance(value, MacroEnvironment):
        return ["macro", _definition_value(vars(value))]
    if is_dataclass(value):
        omit_defaults = _OMIT_DEFAULTS.get(type(value), ())
        return [type(value).__qualname__, [[f.name, _definition_value(getattr(value, f.name))]
                                          for f in fields(value)
                                          if f.name not in omit_defaults or getattr(value, f.name) != f.default]]
    if isinstance(value, Mapping):
        pairs = [(_definition_value(k), _definition_value(v)) for k, v in value.items()]
        return ["map", sorted(pairs, key=lambda pair: dumps(pair[0]))]
    if isinstance(value, (tuple, list)):
        return ["sequence", [_definition_value(v) for v in value]]
    if isinstance(value, (frozenset, set)):
        return ["set", sorted((_definition_value(v) for v in value), key=dumps)]
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, Integral):
        return int(value)
    if isinstance(value, Real):
        return ["float", float(value).hex()]
    raise ValueError(f"unsupported world configuration type {type(value).__name__}")


class World:
    """Trusted runner. Give a participant its view and bind its actions to its actor ID."""

    def __init__(self, definition, seed, *, calendar_factory=None, initial_conditions=None):
        for name in (definition.id, definition.version):
            if not isinstance(name, str) or not name:
                raise ValueError("world ID and version must be nonempty strings")
        self.id, self.version, self.seed = definition.id, definition.version, seed
        if isinstance(definition, CalendarDefinition):
            self.market = CalendarMarket(definition, calendar_factory, seed, initial_conditions=initial_conditions)
            self._slots = self.market.slots
        else:
            if initial_conditions:
                raise ValueError("opening records require a calendar definition")
            if calendar_factory is not None:
                raise ValueError("a calendar rules factory requires a calendar definition")
            if definition.rules_revision is not None and (not isinstance(definition.rules_revision, str)
                                                         or not definition.rules_revision):
                raise ValueError("expected a nonempty scenario rules revision")
            self._init_retail(definition, seed)
        encoded = dumps(_definition_value(definition), separators=(",", ":")).encode("utf-8")
        self._definition_hash = sha256(encoded).hexdigest()
        self._decisions = {}
        self._events = []

    def _init_retail(self, definition, seed):
        self._slots = tuple(s.id for s in sorted(definition.slots, key=lambda s: s.start))
        self.market = MarketEngine(
            definition.populations, definition.slots, definition.balances,
            tracked_brand=definition.tracked_brand, thresholds=definition.thresholds, seed=seed,
            budgets=definition.budgets, initial_time=definition.initial_time,
            days_per_time_unit=definition.days_per_time_unit, initial_cohorts=definition.initial_cohorts,
            decay=definition.decay, scale=definition.scale, sensitivities=definition.sensitivities,
            marked_channels=definition.marked_channels, memory_half_life_days=definition.memory_half_life_days,
            initial_memory=definition.initial_memory, social=definition.social,
            demand_periods=definition.demand_periods, initial_demand=definition.initial_demand,
            supply_products=definition.supply_products, initial_supply=definition.initial_supply,
            supply_periods=definition.supply_periods, trade_periods=definition.trade_periods,
            buyer_accounts=definition.buyer_accounts, trade_rights=definition.trade_rights,
            macro=definition.macro, wholesale_contracts=definition.wholesale_contracts,
            replenishment_grants=definition.replenishment_grants, repeat_purchase=definition.repeat_purchase,
            outlet_networks=definition.outlet_networks, market_factors=definition.market_factors)
        if definition.initial_supply is not None:
            first = next(s for s in self._slots if s in definition.supply_periods)
            limits = definition.supply_periods[first].delivery_limits
            opening = prepare_supply(definition.initial_supply, definition.supply_products,
                                     SupplyPeriod(limits), period=0)
            for trade in (definition.trade_periods or {}).values():
                check_quote_resources(trade.quotes, opening.resources)
        self._contracts = {c.id: c for c in definition.wholesale_contracts}
        self._grants = tuple(definition.replenishment_grants)
        self._policies = {}
        for policy in definition.replenishment_policies:
            if not isinstance(policy, ReplenishmentPolicy):
                raise ValueError("expected a replenishment policy")
            key = policy.contract, policy.actor
            if key in self._policies or not any((g.contract, g.actor) == key for g in self._grants):
                raise ValueError("each policy requires a distinct authorized contract and actor")
            if policy.rule == "cash_limited_last_sales" and self._contracts[policy.contract].buyer != policy.actor:
                raise ValueError("a cash-limited replenishment policy must act on its own wallet")
            self._policies[key] = policy
        budgets = definition.budgets if definition.budgets is not None else definition.balances
        self._advertisers = frozenset(budgets)

    @property
    def next_slot(self):
        with self.market._lock:
            index = len(self._decisions)
            return self._slots[index] if index < len(self._slots) else None

    def view(self, actor, contract_id=None, *, through=None):
        """Information at the current opening. A contract view contains only its released sales."""
        with self.market._lock:
            slot = self.next_slot
            if slot is None or (through is not None and through != slot):
                raise ValueError("a world view requires the current decision opening")
            if isinstance(self.market, CalendarMarket):
                if contract_id is not None:
                    raise ValueError("calendar actor views do not address wholesale contracts")
                return self.market.rules.view(actor)
            if contract_id is not None:
                return self.market.wholesale_view(actor, contract_id, through=slot)
            result = dict(macro=self.market.macro_view(actor),
                          available_cash=self.market.opening_available_cash(actor, through=slot))
            if actor in self._advertisers:
                result["media"] = self.market.report(actor)
            if self.market.is_trade_slot(slot):
                result["trade"] = self.market.trade_report(actor)
                outlets = self.market.outlet_view(actor, through=slot)
                if outlets:
                    result["outlets"] = outlets
            return result

    def _background_orders(self, decision):
        period = self.market.current_shopping_period()
        if period is None:
            return ()
        orders, cash_limited = [], []
        committed = {}
        for grant in self._grants:
            policy = self._policies.get((grant.contract, grant.actor))
            if policy is None or not grant.first <= period <= grant.last:
                continue
            quantity = policy.quantity
            contract = self._contracts[grant.contract]
            price = contract.unit_price
            if policy.rule != "fixed":
                view = self.view(grant.actor, grant.contract, through=decision.slot)
                sales = view["sales"]
                if sales:
                    quantity = sales[-1][1]
                quantity = min(quantity, grant.max_units)
                if price:
                    quantity = min(quantity, grant.max_spend // price)
            if quantity:
                order_id = dumps([decision.id, grant.contract, grant.actor], separators=(",", ":"))
                if policy.rule == "cash_limited_last_sales" and price:
                    cash_limited.append((order_id, grant, price, quantity, view["available_cash"]))
                else:
                    orders.append(ReplenishmentOrder(order_id, grant.contract, grant.actor, period, quantity))
                    buyer = contract.buyer
                    committed[buyer] = committed.get(buyer, 0) + price * quantity
        if cash_limited:
            # Size discretionary purchases after this opening's other commitments.
            stop = self.market._stop(decision.slot)
            thresholds = self.market._thresholds
            if decision.terms is not None:
                thresholds = decision.terms.with_processing_thresholds(thresholds)
            for request in decision.requests:
                _, _, amount = self.market._order_terms(request, stop, thresholds)
                actor = request.actor
                committed[actor] = committed.get(actor, 0) + amount
            for payer, _, fee in self.market.outlet_payments(decision.outlet_actions):
                committed[payer] = committed.get(payer, 0) + fee
        for order_id, grant, price, quantity, available in cash_limited:
            remaining = max(0, available - committed.get(grant.actor, 0))
            units = min(quantity, remaining // price)
            if units:
                orders.append(ReplenishmentOrder(order_id, grant.contract, grant.actor, period, units))
                committed[grant.actor] = committed.get(grant.actor, 0) + units * price
        return tuple(orders)

    def step(self, slot, *, orders=None, requests=(), quotes=None, outlet_actions=None, decision_id=None,
             payments=(), inputs=None, terms=None):
        """Submit one atomic batch. Explicit orders are keyed by the authenticated caller's role."""
        batch_id = slot if decision_id is None else decision_id
        if not isinstance(batch_id, str) or not batch_id:
            raise ValueError("expected a nonempty decision ID")
        if isinstance(self.market, CalendarMarket):
            if (orders is not None or tuple(requests) or quotes is not None or outlet_actions
                    or tuple(payments) or terms is not None):
                raise ValueError("calendar decisions accept only opening inputs")
            self._apply(WorldDecision(batch_id, slot, (), None, None, inputs=freeze_inputs(inputs)))
            return
        if terms is not None and not isinstance(terms, PeriodTerms):
            raise ValueError("expected retail period terms")
        submitted = None
        if orders is not None:
            if not isinstance(orders, Mapping):
                raise ValueError("supply orders by actor")
            pairs = [(actor, order) for actor, entries in orders.items() for order in entries]
            if any(not isinstance(actor, str) or not isinstance(order, ReplenishmentOrder)
                   for actor, order in pairs):
                raise ValueError("expected an actor and its replenishment order")
            submitted = tuple(sorted(pairs, key=lambda pair: (pair[0], pair[1].id)))
        requests = tuple(requests)
        if any(not isinstance(request, Request) for request in requests):
            raise ValueError("expected advertising requests")
        menu = None
        if quotes is not None:
            menu = tuple(quotes)
            if any(not isinstance(q, Quote) for q in menu):
                raise ValueError("expected retail quotes")
            menu = tuple(sorted(menu, key=lambda q: q.id))
        actions = []
        if outlet_actions is not None:
            if not isinstance(outlet_actions, Mapping):
                raise ValueError("supply outlet actions by actor")
            for actor, entries in outlet_actions.items():
                if not isinstance(actor, str) or not actor:
                    raise ValueError("expected an outlet operator identifier")
                for action in entries:
                    if not isinstance(action, OutletAction):
                        raise ValueError("expected an OutletAction")
                    actions.append((actor, action))
            actions.sort(key=lambda pair: (pair[0], pair[1].network))
        self._apply(WorldDecision(batch_id, slot, tuple(sorted(requests)), menu, submitted, tuple(actions),
                                  tuple(payments), freeze_inputs(inputs), terms))

    def _apply(self, decision, *, recorded=None):
        with self.market._lock:
            previous = self._decisions.get(decision.id)
            if previous == decision:
                return
            replenishments = ()
            conditions = ()
            try:
                if previous is not None:
                    raise ValueError("completed decision ID reused with different inputs")
                if decision.slot is None or decision.slot != self.next_slot:
                    raise ValueError("step must name the next world slot")
                if isinstance(self.market, CalendarMarket):
                    if (decision.orders is not None or decision.requests or decision.quotes is not None
                            or decision.outlet_actions or decision.payments or decision.terms is not None):
                        raise ValueError("calendar decisions accept only opening inputs")
                    conditions = self.market.apply(decision.inputs, self._events, recorded)
                else:
                    if decision.inputs is not None and (not isinstance(decision.inputs, str)
                            or freeze_inputs(loads(decision.inputs)) != decision.inputs):
                        raise ValueError("retail inputs must contain a frozen JSON object")
                    if decision.orders is None:
                        replenishments = self._background_orders(decision)
                    else:
                        if any(order.actor != actor for actor, order in decision.orders):
                            raise ValueError("order actor must match the submitting actor")
                        replenishments = tuple(order for _, order in decision.orders)
                    self.market.decide(decision.id, decision.requests, through=decision.slot,
                                       quotes=decision.quotes, replenishments=replenishments,
                                       outlet_actions=decision.outlet_actions, payments=decision.payments,
                                       terms=decision.terms)
            except ValueError as error:
                self._events.append(WorldEvent(decision, False, replenishments, str(error)))
                raise
            self._decisions[decision.id] = decision
            self._events.append(WorldEvent(decision, True, replenishments, conditions=conditions))

    def run(self):
        """Apply configured background decisions through the remaining calendar."""
        with self.market._lock:
            while (slot := self.next_slot) is not None:
                if isinstance(self.market, CalendarMarket) and self.market.needs_inputs(self.market.period + 1):
                    self.step(slot, inputs={})
                else:
                    self.step(slot)

    def audit(self):
        with self.market._lock:
            result = self.market.audit()
            events = [asdict(event) for event in self._events]
            for event in events:
                if not event["conditions"]:
                    del event["conditions"]
                terms = event["decision"]["terms"]
                if terms is None:
                    del event["decision"]["terms"]
                else:
                    # Keep earlier retail journals stable when no opening conditions were supplied.
                    for name in ("processing_thresholds", "demand_rules"):
                        if not terms[name]:
                            del terms[name]
                if event["decision"]["inputs"] is None:
                    del event["decision"]["inputs"]
                if not event["decision"]["outlet_actions"]:
                    del event["decision"]["outlet_actions"]
                if not event["decision"]["payments"]:
                    del event["decision"]["payments"]
            result["world"] = dict(id=self.id, version=self.version, seed=self.seed,
                                   definition_hash=self._definition_hash,
                                   decisions=events)
            if isinstance(self.market, CalendarMarket) and self.market.initial_conditions:
                result["world"]["initial_conditions"] = self.market.initial_conditions
            return result

    def checkpoint(self):
        with self.market._lock:
            return WorldCheckpoint(self.id, self.version, self.seed, self._definition_hash, tuple(self._events),
                                   self.market.initial_conditions if isinstance(self.market, CalendarMarket) else ())


def build_world(definition: WorldDefinition | CalendarDefinition, *, seed=None,
                checkpoint: WorldCheckpoint | None = None, calendar_factory=None):
    """Construct a fresh world or replay its decision journal before continuing the calendar."""
    if not isinstance(definition, (WorldDefinition, CalendarDefinition)):
        raise ValueError("expected a world definition")
    if checkpoint is not None:
        if (not isinstance(checkpoint, WorldCheckpoint)
                or (checkpoint.world_id, checkpoint.version) != (definition.id, definition.version)
                or (seed is not None and seed != checkpoint.seed)):
            raise ValueError("checkpoint belongs to a different world version or seed")
        seed = checkpoint.seed
    world = World(definition, 0 if seed is None else seed, calendar_factory=calendar_factory,
                  initial_conditions=checkpoint.initial_conditions if checkpoint is not None else None)
    if checkpoint is not None:
        if world._definition_hash != checkpoint.definition_hash:
            raise ValueError("checkpoint belongs to a different world configuration")
        for event in checkpoint.events:
            previous_count = len(world._events)
            try:
                world._apply(event.decision, recorded=event.conditions if event.accepted else None)
            except ValueError:
                if event.accepted:
                    raise
            if len(world._events) != previous_count + 1 or world._events[-1] != event:
                raise ValueError("checkpoint decisions differ from the replay")
    return world
