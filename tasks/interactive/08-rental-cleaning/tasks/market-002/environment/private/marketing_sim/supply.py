"""Periodic production, stock transfers and immediate fulfillment for physical goods."""
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field, replace


def _name(value, label):
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a nonempty identifier")


def _quantity(value, label, *, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{label} must be an integer at least {minimum}")


def _counts(values, label, keys=None):
    if not isinstance(values, Mapping):
        raise ValueError(f"{label} must be a mapping")
    for key, count in values.items():
        _name(key, label)
        if keys is not None and key not in keys:
            raise ValueError(f"unknown identifier {key!r} in {label}")
        _quantity(count, label)
    return dict(values) if keys is None else {key: values.get(key, 0) for key in keys}


@dataclass(frozen=True)
class SupplySKU:
    line: str
    hours_per_unit: int = 1
    production_lead: int = 1
    transfer_lead: int = 1
    delivery_resource: str | None = None  # defaults to the physical stock key

    def __post_init__(self):
        _name(self.line, "production line")
        if self.delivery_resource is not None:
            _name(self.delivery_resource, "fulfillment resource")
        _quantity(self.hours_per_unit, "hours per unit", minimum=1)
        _quantity(self.production_lead, "production lead time", minimum=1)
        _quantity(self.transfer_lead, "transfer lead time", minimum=1)


@dataclass(frozen=True)
class SupplyState:
    """Balances before the next period's receipts. Pending batches are (due, key, amount)."""

    capacity: dict
    central: dict
    on_hand: dict
    expansions: tuple = ()
    production: tuple = ()
    transit: tuple = ()
    next_period: int = 0


@dataclass(frozen=True)
class SupplyPeriod:
    delivery_limits: dict
    starts: dict = field(default_factory=dict)
    transfers: dict = field(default_factory=dict)
    expansions: tuple = ()  # (line, additional hours per period, lead time)
    available_hours: dict = field(default_factory=dict)
    disclose_stockouts: bool = False
    onward_shipments: tuple = ()  # authorized (local source, destination, units) from wholesale orders


@dataclass(frozen=True)
class _PreparedSupply:
    _state: SupplyState
    limits: dict
    _report: dict
    resources: dict
    on_hand_dispatches: dict

    @property
    def transit(self):
        return self._state.transit

    @property
    def on_hand(self):
        return self._state.on_hand

    @property
    def central(self):
        return self._state.central


def _read_pending(batches, keys, period, label):
    """Separate this period's receipts from future batches without changing either."""
    opening = Counter()
    arrivals = Counter()
    due, future = [], []
    for due_period, key, count in batches:
        _quantity(due_period, f"{label} due period", minimum=period)
        _quantity(count, f"{label} amount", minimum=1)
        if key not in keys:
            raise ValueError(f"unknown identifier {key!r} in {label} batch")
        opening[key] += count
        record = (due_period, key, count)
        if due_period == period:
            arrivals[key] += count
            due.append(record)
        else:
            future.append(record)
    return opening, arrivals, tuple(sorted(due)), tuple(sorted(future))


def prepare_supply(state, products, plan, *, period):
    """Receive due batches and apply the period plan on a fresh snapshot."""
    if not isinstance(state, SupplyState) or not isinstance(plan, SupplyPeriod):
        raise ValueError("expected a SupplyState and a SupplyPeriod")
    _quantity(period, "period")
    _quantity(state.next_period, "next supply period")
    if period != state.next_period:
        raise ValueError(f"expected supply period {state.next_period}, got {period}")
    if not isinstance(products, Mapping):
        raise ValueError("products must map SKU identifiers to SupplySKU instances")
    for sku, product in products.items():
        _name(sku, "SKU")
        if not isinstance(product, SupplySKU):
            raise ValueError("products must contain SupplySKU instances")
    skus = sorted(products)
    capacity = _counts(state.capacity, "production capacity")
    lines = sorted(capacity)
    if any(product.line not in capacity for product in products.values()):
        raise ValueError("each SKU must use a configured production line")
    opening_central = _counts(state.central, "central inventory", skus)
    opening_on_hand = _counts(state.on_hand, "sellable inventory", skus)
    _, added, expansions_due, future_expansions = _read_pending(
        state.expansions, capacity, period, "expansion")
    opening_production, completed, production_due, future_production = _read_pending(
        state.production, products, period, "production")
    opening_transit, arrived, transit_due, future_transit = _read_pending(
        state.transit, products, period, "transit")

    _counts(plan.available_hours, "available production hours", lines)
    starts = _counts(plan.starts, "production starts", skus)
    transfers = _counts(plan.transfers, "stock transfers", skus)
    forwarded, inbound = Counter(), Counter()
    for source, destination, units in plan.onward_shipments:
        if source not in products or destination not in products or source == destination:
            raise ValueError("onward shipment needs distinct known stock pools")
        _quantity(units, "onward shipment units", minimum=1)
        forwarded[source] += units
        inbound[destination] += units
    resources = {sku: products[sku].delivery_resource or sku for sku in skus}
    if plan.delivery_limits.keys() != set(resources.values()):
        raise ValueError("delivery limits must have one entry per fulfillment resource")
    delivery_limits = _counts(plan.delivery_limits, "delivery limits")
    if type(plan.disclose_stockouts) is not bool:
        raise ValueError("disclose_stockouts must be a boolean")

    scheduled_expansions = []
    for line, amount, lead in plan.expansions:
        if line not in capacity:
            raise ValueError(f"unknown production line {line!r} in expansion")
        _quantity(amount, "additional hours", minimum=1)
        _quantity(lead, "expansion lead time", minimum=1)
        scheduled_expansions.append((period + lead, line, amount))
    expansions_started = tuple(sorted(scheduled_expansions))
    production_started = tuple(sorted(
        (period + products[sku].production_lead, sku, starts[sku])
        for sku in skus if starts[sku]
    ))
    transit_started = tuple(sorted(
        (period + products[sku].transfer_lead, sku, transfers[sku] + inbound[sku])
        for sku in skus if transfers[sku] or inbound[sku]
    ))

    used = Counter()
    for sku, count in starts.items():
        product = products[sku]
        used[product.line] += product.hours_per_unit * count
    line_report = {}
    for line in lines:
        total = capacity[line] + added[line]
        available = plan.available_hours.get(line, total)
        if available > total:
            raise ValueError(f"available hours exceed installed capacity on line {line!r}")
        if used[line] > available:
            raise ValueError(f"production plan exceeds available hours on line {line!r}")
        line_report[line] = dict(
            opening_capacity=capacity[line], capacity_added=added[line], capacity=total,
            available_hours=available, used_hours=used[line], unused_hours=available-used[line])
        capacity[line] = total

    central, on_hand, limits, sku_report = {}, {}, {}, {}
    for sku in skus:
        central[sku] = opening_central[sku] + completed[sku] - transfers[sku]
        if central[sku] < 0:
            raise ValueError(f"transfers exceed central stock for SKU {sku!r}")
        on_hand[sku] = opening_on_hand[sku] + arrived[sku]
        limits[sku] = min(on_hand[sku], delivery_limits[resources[sku]])
        sku_report[sku] = dict(
            opening_central=opening_central[sku], opening_on_hand=opening_on_hand[sku],
            opening_production=opening_production[sku], opening_transit=opening_transit[sku],
            started=starts[sku], completed=completed[sku], shipped=transfers[sku],
            arrived=arrived[sku], central=central[sku],
            pending_production=opening_production[sku]+starts[sku]-completed[sku],
            in_transit=opening_transit[sku]+transfers[sku]+inbound[sku]-arrived[sku],
            on_hand_before_delivery=on_hand[sku], delivery_limit=delivery_limits[resources[sku]],
            limit=limits[sku])
        if forwarded[sku] or inbound[sku]:
            sku_report[sku].update(forwarded=forwarded[sku], inbound_from_reseller=inbound[sku])

    successor = SupplyState(
        capacity=capacity, central=central, on_hand=on_hand,
        expansions=tuple(sorted(future_expansions + expansions_started)),
        production=tuple(sorted(future_production + production_started)),
        transit=tuple(sorted(future_transit + transit_started)), next_period=period+1)
    batches = dict(
        expansions_due=expansions_due, production_due=production_due, transit_due=transit_due,
        expansions_started=expansions_started, production_started=production_started,
        transit_started=transit_started)
    return _PreparedSupply(successor, limits, dict(
        period=period, lines=line_report, skus=sku_report, batches=batches), resources, dict(forwarded))


def settle_supply(prepared, *, intents, delivered=None):
    """Consume demand's delivery receipts, or compute aggregate quantities when run alone."""
    if prepared.on_hand_dispatches:
        raise ValueError("onward wholesale shipments require trade settlement")
    requested = _counts(intents, "purchase intents", prepared.limits)
    expected = {sku: min(count, prepared.limits[sku]) for sku, count in requested.items()}
    actual = expected if delivered is None else _counts(delivered, "delivered quantities", expected)
    if actual != expected:
        raise ValueError("delivery receipts must match the feasible total for every SKU")
    return _apply_deliveries(prepared, actual, requested)


def settle_trade_supply(prepared, *, delivered, restocked=None):
    """Receive inspected, resellable returns before consuming this period's signed orders."""
    actual = _counts(delivered, "signed goods receipts", prepared.limits)
    returned = _counts(restocked or {}, "inspected saleable returns", prepared.limits)
    return _apply_deliveries(prepared, actual, None, returned)


def _apply_deliveries(prepared, actual, requested, restocked=None):
    on_hand, sku_report = {}, {}
    used = Counter()
    for sku, count in actual.items():
        available = prepared.on_hand[sku]
        resource = prepared.resources[sku]
        row = dict(prepared._report["skus"][sku])
        if restocked is not None:
            # The trade ledger released old holds and inspected returns before
            # debiting the reseller. The same dispatch leaves physical stock once.
            available += restocked[sku] - prepared.on_hand_dispatches.get(sku, 0)
            row.update(restocked=restocked[sku], on_hand_before_delivery=available,
                       limit=min(available, row["delivery_limit"]))
        if count > available:
            raise ValueError("signed receipts exceed stock or actual delivery capacity")
        on_hand[sku] = available - count
        used[resource] += count
        row.update(delivered=count, on_hand=on_hand[sku])
        if used[resource] > row["delivery_limit"]:
            raise ValueError("receipts exceed shared fulfillment capacity")
        if requested is not None:
            demand = requested[sku]
            row.update(intents=demand, rejected=demand-count,
                       inventory_shortfall=max(0, demand-available),
                       delivery_shortfall=min(demand, available)-count)
        sku_report[sku] = row
    next_state = prepared._state
    state = replace(next_state, capacity=dict(next_state.capacity),
                    central=dict(next_state.central), on_hand=on_hand)
    report = dict(prepared._report, skus=sku_report,
                  lines={line: dict(row) for line, row in prepared._report["lines"].items()},
                  batches=dict(prepared._report["batches"]))
    return state, report
