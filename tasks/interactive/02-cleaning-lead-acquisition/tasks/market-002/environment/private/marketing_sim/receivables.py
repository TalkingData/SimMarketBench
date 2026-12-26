"""A seller's cash, reserved expenses and dated receivables. Amounts are integer minor units."""

from collections import Counter, defaultdict
from dataclasses import dataclass


def _nonnegative(value):
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative integer")


@dataclass(frozen=True)
class Invoice:
    reference: str
    signed: int
    issued: int
    due: int
    amount: int
    expense: int
    reversed_at: int | None


class ReceivablesAccount:
    """Reserve fulfillment expenses at signing and release net proceeds at maturity.

    Each invoice may be fully reversed before payment. Its expected reversal stays
    private until its posting period. Expenses already incurred remain charged.
    """

    def __init__(self, opening_cash):
        _nonnegative(opening_cash)
        self.period = 0
        self.cash = opening_cash
        self.held = 0
        self.holds = {}
        self.costs = Counter()
        self.receivable = 0
        self.payouts = Counter()
        self.refunds = defaultdict(Counter)
        self.billed = self.reversed = self.remitted = 0
        self.invoices = {}

    @property
    def available(self):
        return self.cash - self.held

    def spend(self, amount, category):
        _nonnegative(amount)
        if not isinstance(category, str) or not category:
            raise ValueError("expected an expense category")
        if amount > self.available:
            return False
        self.cash -= amount
        self.costs[category] += amount
        return True

    def reserve(self, reference, amount, *, settlement_lag):
        _nonnegative(amount)
        _nonnegative(settlement_lag)
        if not isinstance(reference, str) or not reference:
            raise ValueError("expected a nonempty transaction reference")
        if reference in self.holds or reference in self.invoices:
            raise ValueError("duplicate transaction reference")
        if amount > self.available:
            return False
        self.holds[reference] = (amount, self.period, settlement_lag)
        self.held += amount
        return True

    def release(self, reference):
        reserved, _, _ = self.holds.pop(reference)
        self.held -= reserved

    def invoice(self, reference, *, amount, expense, category, reverse_at=None):
        """Capture the actual expense against the hold and issue one dated receivable."""
        _nonnegative(amount)
        _nonnegative(expense)
        if not isinstance(category, str) or not category:
            raise ValueError("expected an expense category")
        reserved, signed, lag = self.holds[reference]
        due = self.period + lag
        if expense > reserved:
            raise ValueError("expense exceeds reserved funds")
        if reverse_at is not None:
            _nonnegative(reverse_at)
            if not self.period <= reverse_at <= due:
                raise ValueError("reversal must be posted between billing and remittance")

        self.release(reference)
        self.spend(expense, category)
        self.invoices[reference] = Invoice(reference, signed, self.period, due, amount, expense, reverse_at)
        self.billed += amount
        self.receivable += amount
        self.payouts[due] += amount
        if reverse_at is not None:
            self.refunds[reverse_at][due] += amount
        if reverse_at == self.period or due == self.period:
            self._clear_due()

    def _clear_due(self):
        for due, amount in self.refunds.pop(self.period, {}).items():
            self.reversed += amount
            self.receivable -= amount
            self.payouts[due] -= amount
        remittance = self.payouts.pop(self.period, 0)
        self.cash += remittance
        self.remitted += remittance
        self.receivable -= remittance

    def advance(self, period):
        _nonnegative(period)
        if period == self.period:
            return
        if period != self.period + 1:
            raise ValueError("advance one settlement period at a time")
        self.period = period
        self._clear_due()
