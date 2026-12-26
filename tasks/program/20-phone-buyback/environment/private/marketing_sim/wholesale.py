"""Buyout supplies from a central owner or a reseller's local stock.

Title and payment pass on dispatch. Physical arrivals follow the stock's
existing transport lead. Nothing in this module commits a wallet or a stock
balance separately from the market's supply and trade settlement.
"""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace

from .supply import _name, _quantity


@dataclass(frozen=True)
class WholesaleContract:
    id: str
    supplier: str
    buyer: str
    stock: str
    unit_price: int
    source_stock: str | None = None  # a resale debits the supplier's local, unreserved goods

    def __post_init__(self):
        for value in (self.id, self.supplier, self.buyer, self.stock):
            _name(value, "wholesale contract identifier")
        if self.source_stock is not None:
            _name(self.source_stock, "wholesale source stock")
        if self.supplier == self.buyer:
            raise ValueError("a buyout requires distinct supplier and buyer")
        _quantity(self.unit_price, "wholesale unit price")


@dataclass(frozen=True)
class ReplenishmentGrant:
    """Buyer-signed dispatch and debit authority, with aggregate period caps."""

    contract: str
    grantor: str
    actor: str
    first: int
    last: int
    max_units: int
    max_spend: int
    sales_lag: int = 1

    def __post_init__(self):
        for value in (self.contract, self.grantor, self.actor):
            _name(value, "replenishment authority identifier")
        _quantity(self.first, "grant opening")
        _quantity(self.last, "grant closing", minimum=self.first)
        _quantity(self.max_units, "authorized units")
        _quantity(self.max_spend, "authorized spend")
        _quantity(self.sales_lag, "sales receipt lag", minimum=1)


@dataclass(frozen=True)
class ReplenishmentOrder:
    id: str
    contract: str
    actor: str
    period: int
    units: int

    def __post_init__(self):
        for value in (self.id, self.contract, self.actor):
            _name(value, "replenishment order identifier")
        _quantity(self.period, "replenishment order period")
        _quantity(self.units, "replenishment quantity", minimum=1)


@dataclass(frozen=True)
class WholesaleShipment:
    """The same ID identifies the instruction, paid dispatch and its dated lot."""

    id: str
    contract: str
    actor: str
    stock: str
    supplier: str
    buyer: str
    period: int
    due: int
    units: int
    amount: int
    source_stock: str | None = None

    def record(self):
        row = asdict(self)
        if self.source_stock is None:
            del row["source_stock"]
        return row


def validate_wholesale(contracts, grants, *, products, wallets):
    catalog = {}
    owners = {}
    sources = {}
    for c in contracts:
        if not isinstance(c, WholesaleContract) or c.id in catalog:
            raise ValueError("expected distinct wholesale contract versions")
        if c.stock not in products or c.supplier not in wallets or c.buyer not in wallets:
            raise ValueError("wholesale contract refers to unknown stock or wallet")
        pair = (c.supplier, c.buyer)
        if (owners.setdefault(c.stock, pair) != pair
                or sources.setdefault(c.stock, c.source_stock) != c.source_stock):
            raise ValueError("physical stock cannot have conflicting wholesale owners")
        catalog[c.id] = c

    # A pool always has one local title holder. A new buyer receives a distinct
    # destination pool; multiple buyers can draw from the same supplier pool.
    families = {}
    for stock, source in sources.items():
        if source is None:
            continue
        if source not in owners or owners[source][1] != owners[stock][0]:
            raise ValueError("onward wholesale supplier must own its source stock")
        path = set()
        root = stock
        while sources[root] is not None and root not in families:
            if root in path:
                raise ValueError("wholesale source stocks form a cycle")
            path.add(root)
            root = sources[root]
            if root not in sources:
                raise ValueError("unknown wholesale source stock")
        root = families.get(root, root)
        families.update((key, root) for key in path)
        families[root] = root

    windows = defaultdict(list)
    for grant in grants:
        if not isinstance(grant, ReplenishmentGrant) or grant.contract not in catalog:
            raise ValueError("expected a grant for a known wholesale contract")
        if grant.grantor != catalog[grant.contract].buyer or grant.actor not in wallets:
            raise ValueError("only the buyer can authorize a registered replenishment actor")
        windows[grant.contract].append((grant.first, grant.last))
    for periods in windows.values():
        periods.sort()
        for (_, last), (first, _) in zip(periods, periods[1:]):
            if first <= last:
                raise ValueError("overlapping replenishment authorities on one contract")
    return families


def prepare_wholesale(contracts, grants, orders, *, period, products, plan, previous=()):
    """Return supply plan, wallet transfers and new receipts for an atomic commit.

    Contracts and grants have already passed build-time validation. Physical
    availability is checked by prepare_supply. clear_trade checks the transfers
    against opening funds, holds and other operating expenses using one wallet.
    """
    catalog = {c.id: c for c in contracts}
    amounts = Counter(plan.transfers)
    if plan.onward_shipments or any(amounts[c.stock] for c in catalog.values()):
        raise ValueError("a contracted stock cannot also have scheduled transfers")
    authority = {g.contract: g for g in grants if g.first <= period <= g.last}
    seen = {s.id: s for s in previous}
    used = Counter()
    for s in seen.values():
        if s.period == period:
            used[s.contract] += s.units
    payments, receipts = [], []
    for order in orders:
        if not isinstance(order, ReplenishmentOrder) or order.period != period:
            raise ValueError("replenishment order must belong to the current period")
        c = catalog.get(order.contract)
        grant = authority.get(order.contract)
        if not c or not grant or grant.actor != order.actor or grant.grantor != c.buyer:
            raise ValueError("no current authority for this replenishment order")
        receipt = WholesaleShipment(order.id, c.id, order.actor, c.stock, c.supplier, c.buyer,
                                    period, period + products[c.stock].transfer_lead,
                                    order.units, order.units * c.unit_price, c.source_stock)
        if order.id in seen:
            if receipt != seen[order.id]:
                raise ValueError("conflicting reuse of replenishment order identifier")
            continue
        used[c.id] += order.units
        if used[c.id] > grant.max_units or used[c.id] * c.unit_price > grant.max_spend:
            raise ValueError("replenishment exceeds authorized quantity or spend")
        if c.source_stock is None:
            amounts[c.stock] += order.units
        if receipt.amount:
            payments.append((c.buyer, c.supplier, receipt.amount))
        receipts.append(receipt)
        seen[order.id] = receipt
    onward = tuple((s.source_stock, s.stock, s.units) for s in receipts if s.source_stock is not None)
    return replace(plan, transfers=dict(amounts), onward_shipments=onward), tuple(payments), tuple(receipts)


def stock_ownership(contracts, supply_state):
    """Value-free title ledger for contracted pools at the supplied point in time."""
    transit = defaultdict(Counter)
    for due, stock, units in supply_state.transit:
        transit[stock][due] += units
    return {
        c.stock: {
            "central_owner": c.supplier if c.source_stock is None else None,
            "central": supply_state.central.get(c.stock, 0),
            "transit_owner": c.buyer, "transit": tuple(sorted(transit[c.stock].items())),
            "on_hand_owner": c.buyer, "on_hand": supply_state.on_hand.get(c.stock, 0),
        }
        for c in contracts
    }
