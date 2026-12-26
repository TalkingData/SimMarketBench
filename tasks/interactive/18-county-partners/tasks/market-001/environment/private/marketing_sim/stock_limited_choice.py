"""Clear successive cohorts against a single shelf of unit-limited offers."""
from numbers import Integral

from .demand import _choices


class StockLimitedChoice:
    """Earlier cohorts consume available units before the next menu is opened."""

    def __init__(self, capacity):
        if any(isinstance(n, bool) or not isinstance(n, Integral) or n < 0
               for n in capacity.values()):
            raise ValueError("offer capacities must be nonnegative integers")
        self.remaining = {sku: int(n) for sku, n in capacity.items()}

    def clear(self, menu, rules, *, size, can_wait, rng):
        """Return actual purchases and undecided customers, including unfilled intents.

        A sale does not backfill another offer within the same cohort. At the
        deadline the caller expires those still undecided.
        """
        menu = [offer for offer in menu if self.remaining[offer.sku]]
        sold = {}
        undecided = size
        for (action, sku), quantity in _choices(menu, rules, can_wait, size, rng):
            if action == "exit":
                undecided -= quantity
            elif action == "buy":
                filled = min(self.remaining[sku], quantity)
                self.remaining[sku] -= filled
                sold[sku] = sold.get(sku, 0) + filled
                undecided -= filled
        return sold, undecided
