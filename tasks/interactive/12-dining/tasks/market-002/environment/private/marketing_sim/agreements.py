"""Bilateral rights to dated fulfillment capacity; quantities and fees are integers."""
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import wraps
from threading import RLock

from .sampling import apportion, stream


def _integer(value, label, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{label} must be an integer >= {minimum}")


def _name(value):
    if not isinstance(value, str) or not value:
        raise ValueError("expected a nonempty identifier")


def _counts(amounts):
    result = dict(amounts)
    for key, value in result.items():
        _name(key)
        _integer(value, "units")
    return result


def _locked(method):
    @wraps(method)
    def synchronized(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return synchronized


@dataclass(frozen=True)
class CapacityOffer:
    agreement_id: str
    resource: str
    recipient: str
    first_period: int
    quotas: tuple[int, ...]
    fee_per_unit: int
    accept_by: int

    def __post_init__(self):
        for name in (self.agreement_id, self.resource, self.recipient):
            _name(name)
        _integer(self.first_period, "first effective period", 1)
        _integer(self.accept_by, "acceptance deadline")
        _integer(self.fee_per_unit, "fee")
        if self.accept_by >= self.first_period:
            raise ValueError("acceptance must precede the first effective period")
        if not isinstance(self.quotas, tuple) or not self.quotas:
            raise ValueError("quotas must cover one or more consecutive periods")
        for amount in self.quotas:
            _integer(amount, "period quota")

    def quota(self, period):
        index = period - self.first_period
        return self.quotas[index] if 0 <= index < len(self.quotas) else 0


@dataclass(frozen=True)
class _Order:
    actor: str
    resource: str
    due: int
    latest: int
    units: int
    agreement_id: str | None
    servicing_grant: str | None
    booked: int
    fee: int
    pending: int


@dataclass(frozen=True)
class TradeRights:
    """Opening contractual rights for a goods market, relative to its first period."""

    origin: int
    owners: dict
    calendar: dict
    grants: dict

    def __post_init__(self):
        _integer(self.origin, "contract calendar origin")
        if self.owners.keys() != self.calendar.keys():
            raise ValueError("every contracted resource needs an owner and a calendar")
        for resource, owner in self.owners.items():
            _name(resource)
            _name(owner)
            for date, capacity in self.calendar[resource].items():
                _integer(date, "contract date")
                _integer(capacity, "planned capacity")
        assigned = defaultdict(int)
        for key, grant in self.grants.items():
            if (not isinstance(grant, CapacityOffer) or key != grant.agreement_id
                    or grant.resource not in self.owners or self.owners[grant.resource] == grant.recipient):
                raise ValueError("invalid bilateral capacity grant")
            for date, quota in enumerate(grant.quotas, start=grant.first_period):
                assigned[grant.resource, date] += quota
                if assigned[grant.resource, date] > self.calendar[grant.resource].get(date, 0):
                    raise ValueError("signed grants exceed the capacity calendar")

    def planned(self, resource, period):
        return self.calendar[resource].get(self.origin + period, 0)

    def quota(self, resource, grant_id, period, parent):
        date = self.origin + period
        if grant_id is not None:
            return self.grants[grant_id].quota(date)
        granted = sum(g.quota(date) for g in self.grants.values() if g.resource == resource)
        return max(self.planned(resource, period), parent) - granted

    def terms(self, seller, resource, grant_id):
        if grant_id is None:
            if resource in self.owners and seller != self.owners[resource]:
                raise ValueError("only the owner can sell against unassigned capacity")
            return None, 0
        grant = self.grants.get(grant_id)
        if grant is None or (grant.resource, grant.recipient) != (resource, seller):
            raise ValueError("quote requires an accepted grant for this seller and resource")
        return self.owners[resource], grant.fee_per_unit


class CapacityAgreements:
    """One calendar and fee ledger for every participating pool and party.

    planned_capacity[resource][period] is the parent resource's bookable quota.
    Methods take authenticated actor IDs from the trusted runner. A period's
    proposed terms reach the counterparty at the next decision opening.
    """

    def __init__(self, owners, planned_capacity, balances, *, seed=0):
        _integer(seed, "seed")
        if owners.keys() != planned_capacity.keys():
            raise ValueError("expected one capacity calendar per resource")
        for actor, balance in balances.items():
            _name(actor)
            _integer(balance, "cash balance")
        for resource, owner in owners.items():
            _name(resource)
            if owner not in balances:
                raise ValueError("resource owner needs an account")
            for period, quota in planned_capacity[resource].items():
                _integer(period, "planned period")
                _integer(quota, "planned capacity")
        self._lock = RLock()
        self._seed = seed
        self._owners = dict(owners)
        self._plan = {resource: dict(plan) for resource, plan in planned_capacity.items()}
        self._cash = dict(balances)
        self._period = 0
        self._offers = {}
        self._published = {}
        self._accepted = set()
        self._withdrawn = set()
        self._orders = {}
        self._history = {}

    @property
    @_locked
    def period(self):
        return self._period

    @_locked
    def trade_rights(self):
        """Start a goods-market branch with these signed rights and no opening order locks.

        Trading period zero corresponds to this book's current decision boundary.
        The goods branch manages all subsequent bookings and fees in its market wallets.
        """
        if any(order.pending for order in self._orders.values()):
            raise ValueError("cannot import rights while standalone orders still use them")
        return TradeRights(self._period, self._owners.copy(), deepcopy(self._plan),
                           {key: self._offers[key] for key in self._accepted})

    @_locked
    def propose(self, actor, offer):
        if (not isinstance(offer, CapacityOffer) or offer.resource not in self._owners
                or self._owners[offer.resource] != actor):
            raise ValueError("only the owner can propose a grant on its resource")
        if offer.recipient not in self._cash or offer.recipient == actor:
            raise ValueError("expected a distinct recipient with an account")
        ident = offer.agreement_id
        if ident in self._offers:
            if self._offers[ident] != offer:
                raise ValueError("agreement ID already has different terms")
            return
        if offer.accept_by <= self._period:
            raise ValueError("the proposal must still be open when published")
        self._offers[ident] = offer
        self._published[ident] = self._period + 1

    @_locked
    def withdraw(self, actor, agreement_id):
        offer = self._offers.get(agreement_id)
        if offer is None or self._owners[offer.resource] != actor or agreement_id in self._accepted:
            raise ValueError("only the owner can withdraw an unaccepted proposal")
        self._withdrawn.add(agreement_id)

    def _owner_quota(self, resource, period):
        return self._plan[resource].get(period, 0) - sum(
            self._offers[key].quota(period) for key in self._accepted
            if self._offers[key].resource == resource)

    def _booked(self, resource, due, agreement_id):
        return sum(order.pending for order in self._orders.values()
                   if (order.resource, order.due, order.agreement_id) == (resource, due, agreement_id))

    @_locked
    def accept(self, actor, agreement_id):
        offer = self._offers.get(agreement_id)
        if (offer is None or offer.recipient != actor
                or self._published[agreement_id] > self._period):
            raise ValueError("no published proposal for this recipient")
        if agreement_id in self._accepted:
            return
        if agreement_id in self._withdrawn or self._period > offer.accept_by:
            raise ValueError("proposal is not open for acceptance")
        for due, quota in enumerate(offer.quotas, start=offer.first_period):
            free = self._owner_quota(offer.resource, due) - self._booked(offer.resource, due, None)
            if quota > free:
                raise ValueError("capacity already promised in the agreement window")
        self._accepted.add(agreement_id)

    def _held(self, actor):
        return sum(order.pending * order.fee for order in self._orders.values()
                   if order.actor == actor)

    def _terms(self, actor, resource, due, agreement_id):
        if agreement_id is None:
            if resource not in self._owners or actor != self._owners[resource]:
                raise ValueError("own-use booking requires control of the resource")
            return self._owner_quota(resource, due), 0
        if agreement_id not in self._accepted:
            raise ValueError("booking requires an accepted agreement")
        offer = self._offers[agreement_id]
        if offer.resource != resource or offer.recipient != actor:
            raise ValueError("booking falls outside the grant")
        return offer.quota(due), offer.fee_per_unit

    @_locked
    def available_units(self, actor, resource, due, *, agreement_id=None):
        """Maximum bookable units after existing capacity reservations and fee holds."""
        _integer(due, "promised period", self._period)
        quota, fee = self._terms(actor, resource, due, agreement_id)
        available = quota - self._booked(resource, due, agreement_id)
        if fee:
            available = min(available, (self._cash[actor] - self._held(actor)) // fee)
        return available

    @_locked
    def reserve(self, actor, order_id, resource, due, latest, units, *, agreement_id=None):
        """Atomically commit an exact already stock-backed order and its service fee."""
        _name(order_id)
        _integer(due, "promised period")
        _integer(latest, "last delivery period", due)
        _integer(units, "units", 1)
        previous = self._orders.get(order_id)
        if previous is not None:
            if (actor, resource, due, latest, units, agreement_id) != (
                    previous.actor, previous.resource, previous.due, previous.latest,
                    previous.units, previous.agreement_id):
                raise ValueError("order ID already has different terms")
            return
        if units > self.available_units(actor, resource, due, agreement_id=agreement_id):
            raise ValueError("order exceeds available capacity or cash")
        fee = self._offers[agreement_id].fee_per_unit if agreement_id is not None else 0
        self._orders[order_id] = _Order(actor, resource, due, latest, units, agreement_id,
                                        agreement_id, self._period, fee, units)

    @_locked
    def authorize_late(self, actor, order_id, agreement_id):
        """Back an overdue order with a subsequent grant, keeping its original promise.

        Its client and resource must match. Its remaining fee hold is repriced as
        one operation. Dated commitments take precedence at actual fulfillment.
        """
        order = self._orders.get(order_id)
        if order is None or order.actor != actor or order.agreement_id is None:
            raise ValueError("only the borrowing party can authorize its outstanding order")
        if agreement_id == order.servicing_grant:
            return
        old = self._offers[order.servicing_grant]
        if (not order.pending or self._period < old.first_period + len(old.quotas)
                or not order.due < self._period <= order.latest):
            raise ValueError("later authorization requires an overdue order on an ended grant")
        if agreement_id is None:
            raise ValueError("a subsequent accepted grant must be named")
        quota, fee = self._terms(actor, order.resource, self._period, agreement_id)
        if not quota:
            raise ValueError("subsequent grant gives no capacity in this period")
        if (fee - order.fee) * order.pending > self._cash[actor] - self._held(actor):
            raise ValueError("insufficient cash for the subsequent fee commitment")
        self._orders[order_id] = replace(order, servicing_grant=agreement_id, fee=fee)

    def _allocate(self, resource, actual, ready):
        """Serve dated, then overdue, then newly booked orders, under both caps."""
        period = self._period
        quotas = {key: self._offers[key].quota(period) for key in self._accepted
                  if self._offers[key].resource == resource}
        quotas[None] = self._owner_quota(resource, period) + max(
            0, actual - self._plan[resource].get(period, 0))
        groups = defaultdict(lambda: defaultdict(dict))
        for key, count in ready.items():
            order = self._orders[key]
            if count and order.resource == resource and order.due <= period:
                tier = 2 if order.booked == period else int(order.due < period)
                groups[tier, order.due, order.booked][order.servicing_grant][key] = count
        result = {}
        for priority, buckets in sorted(groups.items()):
            bids = {}
            for grant, orders in buckets.items():
                rng = stream(self._seed, "agreement-quota", resource, period,
                             "self" if grant is None else "grant", grant or "", *priority)
                bids.update(apportion(orders, quotas[grant], rng))
            rng = stream(self._seed, "agreement-parent", resource, period, *priority)
            for key, amount in apportion(bids, actual, rng).items():
                result[key] = amount
                quotas[self._orders[key].servicing_grant] -= amount
                actual -= amount
        return result

    def _allocation(self, period, actual_capacity, ready, cancelled):
        if period != self._period or actual_capacity.keys() != self._owners.keys():
            raise ValueError("expected the current period and every resource's actual capacity")
        submitted = ready.keys() | cancelled.keys()
        if submitted - self._orders.keys():
            raise ValueError("input references an unknown order")
        for key in submitted:
            order = self._orders[key]
            if ready.get(key, 0) + cancelled.get(key, 0) > order.pending:
                raise ValueError("ready and early cancellation exceed pending units")
            if ready.get(key, 0) and order.due > period:
                raise ValueError("order is not due")
        allocated = dict.fromkeys(ready, 0)
        for resource, capacity in actual_capacity.items():
            allocated.update(self._allocate(resource, capacity, ready))
        return allocated

    @_locked
    def preview_fulfillment(self, period, actual_capacity, ready, *, cancelled=None):
        """Trusted runner's read-only dispatch allocation before collecting signed receipts."""
        _integer(period, "period")
        return self._allocation(period, _counts(actual_capacity), _counts(ready),
                                {} if cancelled is None else _counts(cancelled))

    @_locked
    def close_period(self, period, actual_capacity, ready, *, delivered=None, cancelled=None):
        """Trusted batch close. ready is stock-backed demand after early cancellations.

        Omitted delivery receipts confirm all allocated units. When supplied, only
        explicit signed quantities are charged. Missing order IDs mean zero.
        Settlement of all resources is committed together, or none is committed.
        """
        _integer(period, "period")
        actual_capacity, ready = _counts(actual_capacity), _counts(ready)
        cancelled = {} if cancelled is None else _counts(cancelled)
        delivered = None if delivered is None else _counts(delivered)
        inputs = (actual_capacity, ready, delivered, cancelled)
        if period in self._history:
            saved_inputs, audit = self._history[period]
            if inputs != saved_inputs:
                raise ValueError("conflicting close for an already settled period")
            return deepcopy(audit)
        if delivered is not None and delivered.keys() - self._orders.keys():
            raise ValueError("receipt references an unknown order")
        allocated = self._allocation(period, actual_capacity, ready, cancelled)
        signed = allocated if delivered is None else delivered
        if any(value > allocated.get(key, 0) for key, value in signed.items()):
            raise ValueError("delivery receipt exceeds allocated capacity")

        next_orders = self._orders.copy()
        cash = self._cash.copy()
        rows = {}
        for key, order in self._orders.items():
            if not order.pending:
                continue
            used = signed.get(key, 0)
            early = cancelled.get(key, 0)
            pending = order.pending - used - early
            expired = pending if order.latest == period else 0
            pending -= expired
            fee = used * order.fee
            cash[order.actor] -= fee
            cash[self._owners[order.resource]] += fee
            next_orders[key] = replace(order, pending=pending)
            rows[key] = dict(ready=ready.get(key, 0), allocated=allocated.get(key, 0),
                             delivered=used, early_cancelled=early, expired=expired,
                             pending=pending, fee=fee, servicing_grant=order.servicing_grant)
        pools = {resource: dict(actual=amount, used=0) for resource, amount in actual_capacity.items()}
        grants = {key: dict(quota=self._offers[key].quota(period), ready=0, allocated=0,
                            delivered=0, fee=0) for key in sorted(self._accepted)}
        for key, row in rows.items():
            order = self._orders[key]
            pools[order.resource]["used"] += row["delivered"]
            if order.servicing_grant is not None:
                grant = grants[order.servicing_grant]
                for field in ("ready", "allocated", "delivered", "fee"):
                    grant[field] += row[field]
        audit = dict(period=period, resources=pools, agreements=grants, orders=rows)
        self._orders, self._cash = next_orders, cash
        self._history[period] = (inputs, audit)
        self._period += 1
        return deepcopy(audit)

    @_locked
    def report(self, actor):
        """Published bilateral records and the actor's spendable balance, copied."""
        if actor not in self._cash:
            raise ValueError("unknown actor")
        offers = {}
        for key, offer in self._offers.items():
            if not (actor == self._owners[offer.resource] or
                    (actor == offer.recipient and self._published[key] <= self._period)):
                continue
            if key in self._accepted:
                status = "accepted" if self._period < offer.first_period + len(offer.quotas) else "ended"
            elif key in self._withdrawn:
                status = "withdrawn"
            else:
                status = "open" if self._period <= offer.accept_by else "expired"
            offers[key] = dict(terms=offer, provider=self._owners[offer.resource], status=status,
                               published=self._published[key])
        orders = {key: order for key, order in self._orders.items()
                  if actor in (order.actor, self._owners[order.resource])}
        records = []
        for _, audit in self._history.values():
            records.append(dict(period=audit["period"],
                                agreements={k: v for k, v in audit["agreements"].items() if k in offers},
                                orders={k: v for k, v in audit["orders"].items() if k in orders}))
        held = self._held(actor)
        return deepcopy(dict(period=self._period, balance=self._cash[actor], held=held,
                             available=self._cash[actor] - held, offers=offers, orders=orders,
                             history=records))
