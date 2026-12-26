"""Return batches keyed by the original order and signing period."""
from collections import Counter
from dataclasses import dataclass, replace
from math import isfinite

from .sampling import stream


@dataclass(frozen=True)
class ReturnPolicy:
    probability: float
    request_lag: int = 1
    inspection_lag: int = 1
    refund_lag: int = 0
    restock_probability: float = 1.

    def __post_init__(self):
        for value in (self.probability, self.restock_probability):
            if type(value) not in (float, int) or not isfinite(value) or not 0 <= value <= 1:
                raise ValueError("return probabilities must be finite and in [0,1]")
        for lag, minimum in ((self.request_lag, 1), (self.inspection_lag, 0), (self.refund_lag, 0)):
            if type(lag) is not int or lag < minimum:
                raise ValueError("returns must start after signing and have nonnegative subsequent lags")


@dataclass(frozen=True)
class ReturnLot:
    order_id: str
    signed_period: int
    units: int
    unpaid: int


def _return_stream(seed, label, period, order_id, after_sales_key):
    if after_sales_key is None:
        return stream(seed, label, period, order_id)
    return stream(seed, label, "matched-unit", after_sales_key)


def schedule_return(seed, period, order_id, delivered, policy, after_sales_key=None):
    if policy is None or policy.probability == 0:
        return None
    rng = _return_stream(seed, "trade-return", period, order_id, after_sales_key)
    units = int(rng.binomial(delivered, policy.probability))
    return ReturnLot(order_id, period, units, units) if units else None


def _event(lot, quote, order, units):
    return dict(order_id=lot.order_id, quote_id=quote.id, signed_period=lot.signed_period,
                buyer=order.buyer, seller=quote.seller, channel=quote.channel, stock=quote.stock,
                sku=quote.sku, units=units)


def open_returns(lots, quotes, orders, period, seed):
    """Publish requests only when lodged. Inspect goods before the period's sales."""
    requested, inspected = [], []
    restocked, written_off = Counter(), Counter()
    in_transit = 0
    for lot in lots:
        order = orders[lot.order_id]
        quote = quotes[order.quote_id]
        policy = quote.return_policy
        requested_at = lot.signed_period + policy.request_lag
        inspection = requested_at + policy.inspection_lag
        if period == requested_at:
            requested.append(_event(lot, quote, order, lot.units))
        if requested_at <= period < inspection:
            in_transit += lot.units
        if period == inspection:
            rng = _return_stream(seed, "trade-return-inspection", lot.signed_period,
                                 lot.order_id, order.after_sales_key)
            reusable = int(rng.binomial(lot.units, policy.restock_probability))
            unusable = lot.units - reusable
            restocked[quote.stock] += reusable
            written_off[quote.stock] += unusable
            inspected.append(dict(_event(lot, quote, order, lot.units), restocked=reusable,
                                  written_off=unusable))
    return dict(requested=requested, inspected=inspected, refunds=[], restocked_by_stock=dict(restocked),
                written_off_by_stock=dict(written_off), in_transit=in_transit,
                unpaid_by_order={}, refund_due=0)


def settle_refunds(lots, quotes, orders, period, balances, holds, commitments, payables, report):
    """Discharge due returns from matching clearing funds, else from original recipients.

    The capacity provider earned its fee on delivery. An unfunded refund remains payable,
    in whole physical units, with its original amount and priority at later openings.
    """
    if not lots:
        return [], payables, 0

    def dates(lot):
        policy = quotes[orders[lot.order_id].quote_id].return_policy
        inspection = lot.signed_period + policy.request_lag + policy.inspection_lag
        return inspection + policy.refund_lag, inspection, lot.signed_period, lot.order_id

    pending = []
    by_batch = {(p.order_id, p.due): p for p in payables}
    escrow_refunded = 0
    debts = Counter()
    for lot in sorted(lots, key=dates):
        due, inspection, _, _ = dates(lot)
        order = orders[lot.order_id]
        quote = quotes[order.quote_id]
        n = lot.unpaid
        if due <= period:
            batch = (lot.order_id, lot.signed_period + order.settlement_lag)
            original = by_batch.get(batch)
            refund = n
            from_clearing = 0
            if original is not None:
                if original.units < n:
                    raise ValueError("original receipt no longer covers its pending refund")
                by_batch[batch] = replace(original, units=original.units - n)
                from_clearing = n * quote.price
                balances[order.buyer] += from_clearing
                escrow_refunded += from_clearing
            else:
                # A wallet may fill more than one role. Only its net debit requires cash.
                debit = Counter()
                debit[quote.seller] += quote.price - quote.fee
                debit[quote.channel] += quote.fee
                debit[order.buyer] -= quote.price
                for actor, price in debit.items():
                    if price > 0:
                        available = balances[actor] - holds[actor] - commitments[actor]
                        refund = min(refund, max(0, available) // price)
                for actor, price in debit.items():
                    balances[actor] -= refund * price
            if refund:
                report["refunds"].append(dict(
                    _event(lot, quote, order, refund), amount=refund * quote.price,
                    seller_amount=refund * (quote.price - quote.fee), channel_amount=refund * quote.fee,
                    from_clearing=from_clearing, coupon_reversed=refund * quote.coupon_value))
            n -= refund
        if n:
            pending.append(replace(lot, unpaid=n))
            if inspection <= period:
                debts[lot.order_id] += n * quote.price
    report["unpaid_by_order"] = dict(debts)
    report["refund_due"] = sum(debts.values())
    return pending, [p for p in by_batch.values() if p.units], escrow_refunded
