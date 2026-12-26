"""Seller actions and realized outcomes attributed to the originating decision."""
from collections import defaultdict
from dataclasses import dataclass, replace
from json import dumps

from .actors import ActorReceipt
from .attention import Request
from .trade import Quote


def quote_menu(quotes):
    versions = {}
    for quote in quotes:
        if not isinstance(quote, Quote) or versions.get(quote.id, quote) != quote:
            raise ValueError("expected one immutable version per quote ID")
        versions[quote.id] = quote
    return tuple(versions[key] for key in sorted(versions))


@dataclass(frozen=True)
class SalesPlan:
    """One authorized menu entry: publish these quotes for this shopping period."""

    quotes: tuple[Quote, ...]
    requests: tuple[Request, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "quotes", quote_menu(self.quotes))
        requests = tuple(self.requests)
        if any(not isinstance(r, Request) for r in requests):
            raise ValueError("expected advertising requests")
        object.__setattr__(self, "requests", tuple(sorted(requests)))


@dataclass(frozen=True)
class _Sale:
    actor: str
    slot: str
    period: int
    plan: str
    orders: tuple[str, ...]
    spend: int
    last_settled: int
    receivable: int = 0   # gross payment still in clearing for this decision
    proceeds: int = 0     # cash paid to the seller, net of cash clawbacks
    returns_through: int = -1


def settle_sales(pending_sales, decisions, selected, ad_rows, trade, slot, period, lag):
    """Publish one outcome only when every order and payment from the action is closed."""
    book_period = trade["period"]
    if any(batch.last_settled != book_period - 1 for batch in pending_sales):
        raise ValueError("advance outstanding seller decisions through the same actor runner")
    rows = trade["orders"]
    new_orders = defaultdict(list)
    for order_id, row in rows.items():
        if row["accepted"]:
            new_orders[row["quote_id"]].append(order_id)
    payouts = defaultdict(list)
    for payout in trade["payouts"]:
        payouts[payout["order_id"]].append(payout)
    returns = trade.get("returns", {})
    refunds = defaultdict(list)
    for refund in returns.get("refunds", ()):
        refunds[refund["order_id"]].append(refund)
    unpaid = returns.get("unpaid_by_order", {})

    batches = list(pending_sales)
    for actor, sales_plan in selected.items():
        orders = tuple(order_id for q in sales_plan.quotes for order_id in new_orders[q.id])
        ad_spend = sum(row["paid"] for row in ad_rows.get(actor, ()))
        batches.append(_Sale(actor, slot, period, decisions[actor].plan, orders, ad_spend, book_period))

    pending, receipts = [], []
    for batch in batches:
        spend, due, proceeds = batch.spend, batch.receivable, batch.proceeds
        returns_through = batch.returns_through
        units_open = 0
        for order_id in batch.orders:
            row = rows.get(order_id)
            if row is not None:
                units_open += row["pending"]
                due += row["price"] * row["delivered"]
                spend += row.get("service_paid", 0)
                returns_through = max(returns_through, row.get("return_window_end", -1))
            for payment in payouts[order_id]:
                due -= payment["seller_amount"] + payment["channel_amount"]
                proceeds += payment["seller_amount"]
                if payment["channel"] == batch.actor:
                    proceeds += payment["channel_amount"]
            for refund in refunds[order_id]:
                # A refund out of clearing reduces the unpaid capture. A refund
                # after remittance reverses what the seller actually received.
                due -= refund["from_clearing"]
                if not refund["from_clearing"]:
                    proceeds -= refund["seller_amount"]
                    if refund["channel"] == batch.actor:
                        proceeds -= refund["channel_amount"]
        if due < 0:
            raise ValueError("sales payouts exceed captured payments")
        if (units_open or due or book_period < returns_through
                or any(unpaid.get(order_id, 0) for order_id in batch.orders)):
            pending.append(replace(batch, spend=spend, last_settled=book_period,
                                   receivable=due, proceeds=proceeds, returns_through=returns_through))
        else:
            receipts.append(ActorReceipt(
                dumps([batch.slot, batch.actor, "sales"]), batch.actor, batch.slot, batch.plan,
                batch.period, period, period + lag, proceeds - spend, spend=spend))
    return tuple(pending), tuple(receipts)
