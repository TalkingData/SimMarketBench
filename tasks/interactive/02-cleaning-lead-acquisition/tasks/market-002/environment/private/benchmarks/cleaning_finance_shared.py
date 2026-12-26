"""Cleaning contract terms and the existing operator reports on a shared receivables account."""

from operator import attrgetter

from benchmarks import cleaning_finance_v32 as legacy
from marketing_sim.receivables import ReceivablesAccount


class Finance:
    def __init__(self, platform):
        self.platform = platform
        self.account = ReceivablesAccount(legacy.OPENING_CASH_FEN)

    # All amounts used in the operator view and final reconciliation come from the same account.
    day = property(attrgetter("account.period"))
    cash_fen = property(attrgetter("account.cash"))
    available_fen = property(attrgetter("account.available"))
    held_fen = property(attrgetter("account.held"))
    receivable_fen = property(attrgetter("account.receivable"))
    gross_fen = property(attrgetter("account.billed"))
    refund_fen = property(attrgetter("account.reversed"))
    paid_out_fen = property(attrgetter("account.remitted"))
    costs = property(attrgetter("account.costs"))
    holds = property(attrgetter("account.holds"))
    payouts = property(attrgetter("account.payouts"))
    refunds = property(attrgetter("account.refunds"))

    @property
    def order_journal(self):
        return [
            dict(order=row.reference, signed_day=row.signed, completed_day=row.issued,
                 due_day=row.due, price_fen=row.amount, cost_fen=row.expense, refund_day=row.reversed_at)
            for row in self.account.invoices.values()
        ]

    def open_day(self, day):
        self.account.advance(day)

    def spend(self, amount, kind):
        return self.account.spend(amount, kind)

    def hold(self, order_key, amount):
        terms = self.platform.terms("platform", self.day)
        return self.account.reserve(str(order_key), amount, settlement_lag=terms.settlement_lag)

    def cancel(self, order_key):
        self.account.release(str(order_key))

    def complete(self, order_key, day, price_fen, cost_fen, refund_bool):
        if day != self.day:
            raise ValueError("completion has the wrong date")
        self.account.invoice(
            str(order_key), amount=price_fen, expense=cost_fen, category="fulfillment",
            reverse_at=day + legacy.AFTERSALES_DAYS if refund_bool else None,
        )

    # Keep the original notice presentation, serialized journal and reconciliation checks.
    view = legacy.Finance.view
    finish = legacy.Finance.finish
