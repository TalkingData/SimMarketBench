"""Dated goods orders against shared physical stock, service capacity and cash."""
from collections import Counter, defaultdict
from dataclasses import KW_ONLY, dataclass, field, replace
from math import isfinite

from .macro import PolicyTerms
from .returns import ReturnPolicy, open_returns, schedule_return, settle_refunds
from .sampling import apportion, stream


def _name(value):
    if not isinstance(value, str) or not value:
        raise ValueError("expected a nonempty identifier")


def _units(value, label):
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} must be a nonnegative integer")


def _balances(values, label):
    for key, amount in values.items():
        _name(key)
        _units(amount, label)
    return dict(values)


@dataclass(frozen=True)
class Quote:
    id: str
    seller: str
    channel: str
    sku: str
    brand: str
    stock: str  # the supply product key for this (pool, economic SKU)
    resource: str
    price: int
    due: int
    latest: int
    _: KW_ONLY
    first: int = 0
    last: int = 0
    fee: int = 0
    settlement_lag: int = 0
    fit: float = 0.
    convenience: float = 0.
    layers: frozenset | None = None
    agreement_id: str | None = None
    return_policy: ReturnPolicy | None = None
    coupon_value: int = 0  # seller-funded discount per signed unit; price is the amount paid

    @property
    def list_price(self):
        return self.price + self.coupon_value

    def __post_init__(self):
        for key in (self.id, self.seller, self.channel, self.sku, self.brand, self.stock, self.resource):
            _name(key)
        if self.agreement_id is not None:
            _name(self.agreement_id)
        if self.return_policy is not None and not isinstance(self.return_policy, ReturnPolicy):
            raise ValueError("expected a ReturnPolicy for the quote")
        for value in (self.price, self.due, self.latest, self.first, self.last, self.fee,
                      self.settlement_lag, self.coupon_value):
            _units(value, "quote terms")
        if not self.first <= self.last <= self.due <= self.latest or self.fee > self.price:
            raise ValueError("invalid quote dates or fee")
        for value in (self.fit, self.convenience):
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not isfinite(value):
                raise ValueError("invalid quote utility")
        if self.layers is not None:
            layers = frozenset(self.layers)
            for layer in layers:
                if not isinstance(layer, tuple) or len(layer) != 2:
                    raise ValueError("quote reach must contain (audience, layer) pairs")
                for key in layer:
                    _name(key)
            object.__setattr__(self, "layers", layers)


@dataclass(frozen=True)
class Intent:
    id: str
    quote_id: str
    buyer: str
    units: int
    after_sales_key: str | None = None  # stable identity for a single matched unit across scenarios

    def __post_init__(self):
        for name in (self.id, self.quote_id, self.buyer):
            _name(name)
        _units(self.units, "intent units")
        if self.after_sales_key is not None:
            _name(self.after_sales_key)
            if self.units != 1:
                raise ValueError("a matched after-sales draw must identify one unit")


@dataclass(frozen=True)
class Order:
    quote_id: str
    buyer: str
    booked: int
    locks: tuple  # (arrival period, units), with -1 for stock already on hand
    service_provider: str | None = None
    service_fee: int = 0
    settlement_version: str | None = None
    settlement_lag: int | None = None  # None in older snapshots that used the immutable quote
    after_sales_key: str | None = None

    @property
    def pending(self):
        return sum(n for _, n in self.locks)


@dataclass(frozen=True)
class _Payout:
    due: int
    order_id: str
    units: int


@dataclass(frozen=True)
class TradeState:
    next_period: int = 0
    quotes: dict = field(default_factory=dict)  # immutable versions, including withdrawn offers
    orders: dict = field(default_factory=dict)
    payables: tuple = ()
    clearing: int = 0
    rejected_ids: frozenset = frozenset()  # used intent IDs that never became orders
    return_lots: tuple = ()  # outstanding returns, keyed by order and actual signing period


def held_cash(state):
    held = Counter()
    for order in state.orders.values():
        if order.pending:
            q = state.quotes[order.quote_id]
            held[order.buyer] += order.pending * q.price
            if order.service_fee:
                held[q.seller] += order.pending * order.service_fee
    return {account: amount for account, amount in held.items() if amount}


def clear_trade(state, *, period, quotes, intents, on_hand, transit, capacity, planned,
                cash, cancelled=None, other_holds=None, seed=0, transfers=(), rights=None,
                settlement_terms=None, on_hand_dispatches=None, retry_orders=None, outlet_limits=None):
    """Return successor, cash balances and period receipts without mutating any input.

    'quotes' is the published menu for new business. Earlier versions remain binding
    on existing orders. 'settlement_terms' maps managed channels to the policy
    effective for newly accepted orders. 'cash' is the world's wallet snapshot; third-party holds
    can restrict its free balance. Numeric inputs use physical units and smallest
    currency units. The world commits these results with the supply and demand receipts.
    """
    _units(period, "period")
    _units(seed, "seed")
    if period != state.next_period:
        raise ValueError("trade periods must advance one at a time")
    settlement_terms = settlement_terms or {}
    for channel, policy in settlement_terms.items():
        if policy is None:
            continue
        if (not isinstance(policy, PolicyTerms) or channel != policy.channel
                or policy.effective_period > period):
            raise ValueError("settlement policy must apply to this channel and booking period")
    balances = _balances(cash, "cash")
    external = _balances(other_holds or {}, "external cash hold")
    stock = _balances(on_hand, "physical stock")
    outlet_left = _balances(outlet_limits or {}, "outlet weekly booking limit")
    if outlet_left.keys() - stock.keys():
        raise ValueError("outlet limits require an existing stock pool")
    actual = _balances(capacity, "capacity")
    service_left = actual.copy()
    for (resource, due), amount in planned.items():
        if resource not in actual:
            raise ValueError("unknown planned resource")
        _units(due, "planned period")
        _units(amount, "planned capacity")
        if rights is not None and resource in rights.owners and amount != rights.planned(resource, due):
            raise ValueError("resource plan conflicts with the signed capacity calendar")

    def terms(q):
        if rights is not None:
            provider, fee = rights.terms(q.seller, q.resource, q.agreement_id)
            if provider is not None and provider not in balances:
                raise ValueError("capacity provider needs a settlement account")
            return provider, fee
        if q.agreement_id is not None:
            raise ValueError("quote requires its signed capacity agreement")
        return None, 0

    catalog = state.quotes.copy()
    menu = {}
    physical_skus = {quote.stock: quote.sku for quote in catalog.values()}
    sku_brands = {quote.sku: quote.brand for quote in catalog.values()}
    for q in quotes:
        if not isinstance(q, Quote) or catalog.get(q.id, q) != q:
            raise ValueError("expected an immutable quote version")
        if q.stock not in stock or q.resource not in actual:
            raise ValueError("a quote needs a supply key and a delivery resource")
        if q.seller not in balances or q.channel not in balances:
            raise ValueError("unknown seller or channel wallet")
        terms(q)
        if physical_skus.setdefault(q.stock, q.sku) != q.sku or sku_brands.setdefault(q.sku, q.brand) != q.brand:
            raise ValueError("a stock pool key must identify one SKU and a SKU one brand")
        catalog[q.id] = q
        if q.first <= period <= q.last:
            menu[q.id] = q
    new = {}

    def group_intents(attempts):
        by_quote = defaultdict(lambda: defaultdict(dict))
        for intent in attempts:
            if not isinstance(intent, Intent) or intent.quote_id not in menu:
                raise ValueError("intent requires an active published quote")
            if intent.buyer not in balances:
                raise ValueError("unknown buyer wallet")
            if (intent.id in state.orders or intent.id in state.rejected_ids
                    or new.setdefault(intent.id, intent) != intent):
                raise ValueError("conflicting intent or reused order identifier")
            by_quote[intent.quote_id][intent.buyer][intent.id] = intent.units
        return by_quote

    first_choices = group_intents(intents)

    # Available lots originate only in supply. Once a previously confirmed batch
    # matures, its locks follow it into the physical stock registered at opening.
    returns = open_returns(state.return_lots, catalog, state.orders, period, seed)
    for key, n in returns["restocked_by_stock"].items():
        stock[key] += n
    free = {key: Counter({-1: amount}) for key, amount in stock.items()}
    for due, key, amount in transit:
        _units(due, "arrival period")
        _units(amount, "arrival units")
        if due <= period or key not in free:
            raise ValueError("expected a confirmed future arrival to this market")
        free[key][due] += amount
    orders = state.orders.copy()
    rejected_ids = set()
    reservations = Counter()
    grant_holds = Counter()  # part of the parent reservation, never additional capacity
    grant_used = Counter()

    def reserve_capacity(q, units):
        reservations[q.resource, q.due] += units
        if rights is not None and q.resource in rights.owners:
            grant_holds[q.resource, q.agreement_id, q.due] += units
    held = Counter(held_cash(state))
    rows = {}
    opening_pending = 0
    clearing = state.clearing
    payouts = []
    payables = []
    new_returns = []
    delivered_by_stock = Counter()
    delivered_by_resource = Counter()

    def row(q, buyer, booked, opening, provider, service_fee):
        return dict(quote_id=q.id, buyer=buyer, seller=q.seller, channel=q.channel,
                    sku=q.sku, stock=q.stock, resource=q.resource, price=q.price, fee=q.fee,
                    booked=booked, due=q.due, latest=q.latest, opening=opening,
                    requested=0, accepted=0, rejected=0, early_cancelled=0, expired=0,
                    cancelled=0, delivered=0, pending=opening,
                    agreement_id=q.agreement_id, service_provider=provider,
                    service_fee=service_fee, service_paid=0)

    for oid, order in sorted(state.orders.items()):
        q = catalog[order.quote_id]
        if order.settlement_lag is None:
            order = orders[oid] = replace(order, settlement_lag=q.settlement_lag)
        if not order.pending:
            continue
        if terms(q) != (order.service_provider, order.service_fee):
            raise ValueError("outstanding order has different capacity terms")
        locks = Counter()
        for due, amount in order.locks:
            locks[-1 if due <= period else due] += amount
        orders[oid] = replace(order, locks=tuple(sorted(locks.items())))
        free[q.stock].subtract(locks)
        if q.due >= period:
            reserve_capacity(q, order.pending)
        rows[oid] = row(q, order.buyer, order.booked, order.pending, order.service_provider, order.service_fee)
        opening_pending += order.pending
    if any(count < 0 for lots in free.values() for count in lots.values()):
        raise ValueError("supply no longer covers previously locked stock or confirmed arrivals")

    def pay(payable):
        nonlocal clearing
        order = orders[payable.order_id]
        q = catalog[order.quote_id]
        fee = q.fee * payable.units
        seller_amount = payable.units * q.price - fee
        clearing -= seller_amount + fee
        balances[q.seller] += seller_amount
        balances[q.channel] += fee
        payouts.append(dict(period=period, order_id=payable.order_id, quote_id=q.id,
                            buyer=order.buyer, seller=q.seller, channel=q.channel,
                            signed_period=payable.due - order.settlement_lag, units=payable.units,
                            settlement_version=order.settlement_version,
                            seller_amount=seller_amount, channel_amount=fee))

    for payable in state.payables:
        if payable.due == period:
            pay(payable)
        else:
            payables.append(payable)
    if external.keys() - balances.keys() or any(held[a] > balance for a, balance in balances.items()):
        raise ValueError("wallet does not cover existing order holds")

    def cancel(oid, amount, kind):
        if not amount:
            return
        order = orders[oid]
        q = catalog[order.quote_id]
        # Release the earliest goods first. Later confirmed lots stay with the order.
        left = amount
        locks = []
        for due, n in order.locks:
            freed = min(left, n)
            free[q.stock][due] += freed
            left -= freed
            if n > freed:
                locks.append((due, n - freed))
        orders[oid] = replace(order, locks=tuple(locks))
        if q.due >= period:
            reserve_capacity(q, -amount)
        held[order.buyer] -= q.price * amount
        held[q.seller] -= order.service_fee * amount
        rows[oid][kind] += amount
        rows[oid]["cancelled"] += amount

    for oid, amount in sorted(_balances(cancelled or {}, "early cancellations").items()):
        if oid not in rows or amount > orders[oid].pending:
            raise ValueError("early cancellation exceeds outstanding old order")
        cancel(oid, amount, "early_cancelled")

    def deliver(oid, n):
        nonlocal clearing
        if not n:
            return
        order = orders[oid]
        q = catalog[order.quote_id]
        locks = dict(order.locks)
        if locks.get(-1, 0) < n:
            raise ValueError("delivery lacks locked physical stock")
        locks[-1] -= n
        orders[oid] = replace(order, locks=tuple((d, x) for d, x in locks.items() if x))
        if q.due == period:
            reserve_capacity(q, -n)
        service_left[q.resource] -= n
        if rights is not None and q.resource in rights.owners:
            grant_used[q.resource, q.agreement_id] += n
        delivered_by_stock[q.stock] += n
        delivered_by_resource[q.resource] += n
        cost = n * q.price
        balances[order.buyer] -= cost
        held[order.buyer] -= cost
        if order.service_fee:
            fee = n * order.service_fee
            held[q.seller] -= fee
            balances[q.seller] -= fee
            balances[order.service_provider] += fee
            rows[oid]["service_paid"] += fee
        clearing += cost
        rows[oid]["delivered"] += n
        if q.return_policy is not None and q.return_policy.probability:
            policy = q.return_policy
            rows[oid]["return_window_end"] = period + policy.request_lag + policy.inspection_lag + policy.refund_lag
            lot = schedule_return(seed, period, oid, n, policy, order.after_sales_key)
            if lot is not None:
                new_returns.append(lot)
        payout = _Payout(period + order.settlement_lag, oid, n)
        if payout.due == period:
            pay(payout)
        elif cost:
            payables.append(payout)

    # All old orders due now have their own stock locks. Dispatch rations the
    # remaining shared resource, including any carved-out bilateral quotas.
    priorities = defaultdict(lambda: defaultdict(dict))
    for oid in sorted(rows):
        order = orders[oid]
        q = catalog[order.quote_id]
        if q.due <= period and order.pending:
            priority = (int(q.due < period), q.due, order.booked)
            priorities[priority][q.resource][oid] = order.pending
    for priority, resources in sorted(priorities.items()):
        for resource, bids in sorted(resources.items()):
            eligible = bids
            if rights is not None and resource in rights.owners:
                by_grant = defaultdict(dict)
                for oid, n in bids.items():
                    grant = catalog[orders[oid].quote_id].agreement_id
                    by_grant[grant][oid] = n
                eligible = {}
                for grant, counts in by_grant.items():
                    quota = rights.quota(resource, grant, period, actual[resource])
                    rng = stream(seed, "trade-old-grant", period, *priority, resource, grant or "")
                    eligible.update(apportion(counts, quota - grant_used[resource, grant], rng))
            rng = stream(seed, "trade-old-resource", period, *priority, resource)
            for oid, n in apportion(eligible, service_left[resource], rng).items():
                deliver(oid, n)
    for oid in sorted(rows):
        order = orders[oid]
        if catalog[order.quote_id].latest == period:
            cancel(oid, order.pending, "expired")

    # A reseller may ship only goods left after prior retail obligations.
    # New retail orders later in this clearing see the remaining physical stock.
    for key, units in _balances(on_hand_dispatches or {}, "onward wholesale units").items():
        if key not in free or units > free[key][-1]:
            raise ValueError("onward wholesale exceeds free on-hand stock")
        free[key][-1] -= units
        stock[key] -= units

    transfers = tuple(transfers)
    spending = Counter(external)
    for payer, payee, amount in transfers:
        if payer not in balances or payee not in balances:
            raise ValueError("unknown transfer account")
        _units(amount, "operating expense")
        spending[payer] += amount
    pending_returns = []
    if state.return_lots:
        opening_cash = balances.copy()
        pending_returns, remaining_payables, escrow_refunded = settle_refunds(
            state.return_lots, catalog, orders, period, opening_cash, held, Counter(external),
            payables, returns)
        if any(opening_cash[a] < held[a] + n for a, n in spending.items()):
            # An earlier commitment may come due in a later slot of the same decision.
            # Preserve it if the independent opening refund projection would spend it.
            returns["refunds"].clear()
            pending_returns, remaining_payables, escrow_refunded = settle_refunds(
                state.return_lots, catalog, orders, period, balances, held, spending, payables, returns)
        else:
            balances = opening_cash
        payables = remaining_payables
        clearing -= escrow_refunded
    for payer, amount in spending.items():
        if held[payer] + amount > balances[payer]:
            raise ValueError("wallet cannot cover operating expenses and all holds")
    for payer, payee, amount in transfers:
        balances[payer] -= amount
        balances[payee] += amount

    def quote_rank(qid):
        q = menu[qid]
        identity = (q.seller, q.channel, q.sku, q.stock, q.resource)
        return int(stream(seed, "trade-quote", period, *identity).bit_generator.random_raw()), identity, qid

    immediate = []
    new_slots = Counter()
    def book_quote(qid, bids, shortages=None):
        q = menu[qid]
        draw_key = (qid,) if retry_orders is None else (q.seller, q.channel, q.sku)
        affordable = {}
        for buyer, requests in bids.items():
            amount = sum(requests.values())
            if q.price:
                spendable = balances[buyer] - held[buyer] - external.get(buyer, 0)
                amount = min(amount, spendable // q.price)
            affordable[buyer] = amount
        available_lots = sorted((due for due, amount in free[q.stock].items()
                                 if due <= q.due and amount), reverse=True)
        supply = sum(free[q.stock][due] for due in available_lots)
        if q.due == period:
            slots = service_left[q.resource] - new_slots[q.resource]
        else:
            parent = (rights.planned(q.resource, q.due) if rights is not None and q.resource in rights.owners
                      else planned.get((q.resource, q.due), 0))
            slots = max(0, parent - reservations[q.resource, q.due])
        if rights is not None and q.resource in rights.owners:
            parent = actual[q.resource] if q.due == period else rights.planned(q.resource, q.due)
            quota = rights.quota(q.resource, q.agreement_id, q.due, parent)
            used = grant_used[q.resource, q.agreement_id] if q.due == period else 0
            free_quota = quota - used - grant_holds[q.resource, q.agreement_id, q.due]
            slots = min(slots, max(0, free_quota))
        if q.stock in outlet_left:
            slots = min(slots, outlet_left[q.stock])
        provider, service_fee = terms(q)
        policy = settlement_terms.get(q.channel)
        financial_limit = sum(affordable.values())
        if service_fee:
            funds = balances[q.seller] - held[q.seller] - external.get(q.seller, 0)
            financial_limit = min(financial_limit, funds // service_fee)
            if q.seller in affordable and q.price:
                # A seller buying its own goods must cover both holds from one wallet.
                others = sum(affordable.values()) - affordable[q.seller]
                financial_limit = min(financial_limit,
                                      others + max(0, funds - others * service_fee) // (service_fee + q.price))
        limit = min(slots, supply, financial_limit)
        if service_fee and q.seller in affordable and q.price:
            affordable[q.seller] = min(affordable[q.seller], (funds - limit * service_fee) // q.price)
        buyer_fills = apportion(affordable, limit,
                                stream(seed, "trade-accept", period, *draw_key))
        if q.stock in outlet_left:
            outlet_left[q.stock] -= sum(buyer_fills.values())
        retryable = {}
        if shortages is not None and financial_limit > limit:
            remaining = {buyer: affordable[buyer] - n for buyer, n in buyer_fills.items()}
            retryable = apportion(remaining, financial_limit - limit,
                                  stream(seed, "trade-stockout-buyers", period, *draw_key))
        for buyer, quantity in buyer_fills.items():
            fills = apportion(bids[buyer], quantity, stream(seed, "trade-batches", period, *draw_key, buyer))
            if retryable.get(buyer, 0):
                # Only customers who could pay for their first choice can retry a stock/capacity refusal.
                unfilled = {oid: bids[buyer][oid] - n for oid, n in fills.items()}
                shortages.update(apportion(unfilled, retryable[buyer],
                                           stream(seed, "trade-stockout", period, *draw_key, buyer)))
            for oid, accepted in fills.items():
                requested = bids[buyer][oid]
                receipt = row(q, buyer, period if accepted else None, 0, provider, service_fee)
                receipt.update(requested=requested, accepted=accepted, rejected=requested - accepted)
                rows[oid] = receipt
                if not accepted:
                    rejected_ids.add(oid)
                    continue
                locks = []
                left = accepted
                for due in available_lots:
                    n = min(left, free[q.stock][due])
                    if n:
                        locks.append((due, n))
                        free[q.stock][due] -= n
                        left -= n
                    if not left:
                        break
                orders[oid] = Order(qid, buyer, period, tuple(sorted(locks)), provider, service_fee,
                                    settlement_version=policy.version if policy else None,
                                    settlement_lag=policy.settlement_lag if policy else q.settlement_lag,
                                    after_sales_key=new[oid].after_sales_key)
                reserve_capacity(q, accepted)
                held[buyer] += accepted * q.price
                held[q.seller] += accepted * service_fee
                if q.due == period:
                    new_slots[q.resource] += accepted
                    immediate.append((oid, accepted))

    shortages = {} if retry_orders is not None else None
    for qid in sorted(first_choices, key=quote_rank):
        book_quote(qid, first_choices[qid], shortages)
    if shortages:
        attempts, parents = [], {}
        remaining = shortages.copy()
        for parent, intent in retry_orders(shortages):
            if (not isinstance(intent, Intent) or parent not in remaining or intent.id in new
                    or intent.id in parents or intent.quote_id not in menu or intent.units > remaining[parent]):
                raise ValueError("invalid second attempt after a physical rejection")
            primary = new[parent]
            first, second = menu[primary.quote_id], menu[intent.quote_id]
            if (intent.buyer != primary.buyer or second.sku != first.sku or
                    (first.seller, first.channel) == (second.seller, second.channel)):
                raise ValueError("a channel retry must use the same buyer and SKU at a different storefront")
            remaining[parent] -= intent.units
            parents[intent.id] = parent
            attempts.append(intent)
        second_choices = group_intents(attempts)
        for qid in sorted(second_choices, key=quote_rank):
            book_quote(qid, second_choices[qid])
        for oid, parent in parents.items():
            rows[oid]["retry_of"] = parent

    # The entire shopping round books before any new same-day sale can fund
    # another purchase. Only money settled on old orders is available at opening.
    for oid, accepted in immediate:
        deliver(oid, accepted)

    successor = TradeState(period+1, catalog, orders, tuple(payables), clearing,
                           state.rejected_ids.union(rejected_ids), tuple(pending_returns + new_returns))
    due_units = on_time = 0
    for oid, event in rows.items():
        order = orders.get(oid)
        quote = catalog[event["quote_id"]]
        event.update(list_price=quote.list_price, coupon_value=quote.coupon_value,
                     coupon_redeemed=quote.coupon_value * event["delivered"])
        event["settlement_version"] = order.settlement_version if order else None
        event["settlement_lag"] = order.settlement_lag if order else None
        event["settlement_due"] = period + order.settlement_lag if event["delivered"] else None
        if order:
            event["pending"] = order.pending
        if event["opening"] + event["accepted"] != event["delivered"] + event["cancelled"] + event["pending"]:
            raise ValueError("order units failed to reconcile")
        if event["due"] == period:
            due_units += event["opening"] + event["accepted"] - event["early_cancelled"]
            on_time += event["delivered"]
    escrow = sum(p.units * catalog[orders[p.order_id].quote_id].price for p in payables)
    if (clearing != escrow or sum(balances.values()) + clearing != sum(cash.values()) + state.clearing
            or held != Counter(held_cash(successor))
            or any(balance < held[a] + external.get(a, 0) for a, balance in balances.items())):
        raise ValueError("order cash, clearing or payable balances failed to reconcile")
    stock_holds = Counter()
    future_slots = Counter()
    for order in orders.values():
        q = catalog[order.quote_id]
        if order.pending and q.due > period:
            future_slots[q.resource, q.due] += order.pending
        for due, n in order.locks:
            stock_holds[q.stock, due] += n
    for key, amount in stock.items():
        if free[key][-1] + stock_holds[key, -1] + delivered_by_stock[key] != amount:
            raise ValueError("on-hand stock failed to reconcile")
    capacity_holds = {key: n for key, n in reservations.items() if key[1] > period and n}
    if future_slots != capacity_holds or any(
            actual[r] != service_left[r] + delivered_by_resource[r] for r in actual):
        raise ValueError("service capacity or future reservations failed to reconcile")
    future_grants = {key: n for key, n in grant_holds.items() if key[2] > period and n}
    if rights is not None:
        for (resource, grant, due), n in future_grants.items():
            if n > rights.quota(resource, grant, due, rights.planned(resource, due)):
                raise ValueError("booked units exceed the dated capacity right")
        for (resource, grant), n in grant_used.items():
            if n > rights.quota(resource, grant, period, actual[resource]):
                raise ValueError("delivered units exceed the current capacity right")
    totals = {key: sum(r[key] for r in rows.values()) for key in
              ("requested", "accepted", "rejected", "delivered", "cancelled", "pending")}
    report = dict(period=period, orders=rows, payouts=payouts, transfers=transfers, opening_pending=opening_pending,
                  totals=totals, accepted_rate=(totals["accepted"] / totals["requested"]
                                               if totals["requested"] else None),
                  due_units=due_units, on_time=on_time, on_time_rate=on_time/due_units if due_units else None,
                  clearing=clearing, held_cash={a: n for a, n in held.items() if n},
                  stock_holds=dict(stock_holds), free_on_hand={k: lots[-1] for k, lots in free.items()},
                  capacity_holds=capacity_holds,
                  grant_holds=future_grants, grant_used={k: n for k, n in grant_used.items() if n},
                  delivered_by_stock=dict(delivered_by_stock),
                  delivered_by_resource=dict(delivered_by_resource),
                  capacity=dict(actual), unused_capacity=service_left, returns=returns)
    return successor, balances, report
