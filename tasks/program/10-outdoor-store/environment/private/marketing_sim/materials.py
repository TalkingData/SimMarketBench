"""Intraperiod issues and recipe-based assembly against the shared physical supply ledger."""
from collections import Counter
from dataclasses import replace

from .supply import settle_supply


class MaterialIssues:
    """Apply successive withdrawals to one open supply period, including production inputs."""

    def __init__(self, prepared):
        self.prepared = prepared
        self.issued = Counter()
        self.state, _ = settle_supply(prepared, intents={})
        self.scheduled = []

    def issue(self, quantities):
        """Issue the exact quantities together, or leave all balances unchanged."""
        if any(type(n) is not int or n < 0 for n in quantities.values()):
            raise ValueError("issues must be nonnegative integer quantities")
        issued = self.issued.copy()
        issued.update(quantities)
        state, _ = settle_supply(self.prepared, intents=issued, delivered=issued)
        self.issued, self.state = issued, state

    def schedule(self, due, stock, units):
        if (type(due) is not int or due < self.state.next_period or stock not in self.state.on_hand
                or type(units) is not int or units < 0):
            raise ValueError("expected a known stock, future date and nonnegative quantity")
        if units:
            self.scheduled.append((due, stock, units))

    def assemble(self, output, recipe, *, requested, capacity, due):
        """Consume a bill of materials now and place completed goods on their due date."""
        if (type(requested) is not int or requested < 0 or type(capacity) is not int or capacity < 0
                or not recipe or output not in self.state.on_hand
                or type(due) is not int or due < self.state.next_period):
            raise ValueError("invalid assembly order, capacity or delivery date")
        # Lines can share a fulfillment resource. Work out the remaining limit
        # for the entire recipe before issuing any of its components.
        required = Counter()
        limits = {}
        possible = min(requested, capacity)
        for key, n in recipe.items():
            if key not in self.prepared.resources or type(n) is not int or n <= 0:
                raise ValueError("a recipe requires positive counts of known components")
            possible = min(possible, self.state.on_hand[key] // n)
            resource = self.prepared.resources[key]
            required[resource] += n
            limits[resource] = self.prepared._report["skus"][key]["delivery_limit"]
        for key, issued in self.issued.items():
            resource = self.prepared.resources[key]
            if resource in limits:
                limits[resource] -= issued
        possible = min(possible, *(limits[key] // n for key, n in required.items()))
        self.issue({key: n * possible for key, n in recipe.items()})
        self.schedule(due, output, possible)
        return possible

    def close(self):
        return replace(self.state, transit=tuple(sorted((*self.state.transit, *self.scheduled))))
