"""Receivables and contractual expenses that remain due when cash is exhausted."""
from dataclasses import replace

from .receivables import ReceivablesAccount, _nonnegative


class OperatingAccount(ReceivablesAccount):
    @property
    def available(self):
        """Funds available for new orders, after commitments and outstanding charges."""
        return max(0, self.cash - self.held)

    def charge_due(self, amount, category):
        """Post an existing obligation in full. A deficit reduces future spending power."""
        _nonnegative(amount)
        if not isinstance(category, str) or not category:
            raise ValueError("expected an expense category")
        self.cash -= amount
        self.costs[category] += amount

    def invoice(self, reference, *, amount, expense, category, reverse_at=None):
        # A signed expense remains payable even if an intervening obligation has
        # exhausted its original cash cover. Let the receivables ledger validate
        # and issue the invoice, then capture that pre-authorised expense in full.
        _nonnegative(expense)
        if expense > self.holds[reference][0]:
            raise ValueError("expense exceeds reserved funds")
        super().invoice(reference, amount=amount, expense=0, category=category, reverse_at=reverse_at)
        if expense:
            self.charge_due(expense, category)
            self.invoices[reference] = replace(self.invoices[reference], expense=expense)
