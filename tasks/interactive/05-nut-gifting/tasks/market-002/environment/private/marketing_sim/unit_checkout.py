"""Single-unit checkout with ordered substitutes and shared fulfillment limits."""
from collections import Counter


class UnitCheckout:
    """Admit customers in arrival order and post their issues to the open supply ledger."""

    def __init__(self, issues):
        self.issues = issues
        self.stock = issues.state.on_hand.copy()
        self.resources = issues.prepared.resources
        self.capacity = {resource: issues.prepared._report["skus"][key]["delivery_limit"]
                         for key, resource in self.resources.items()}
        for key, used in issues.issued.items():
            self.capacity[self.resources[key]] -= used
        self.sold = Counter()

    def available(self, stock):
        return min(self.stock[stock], self.capacity[self.resources[stock]])

    def take(self, preferences):
        """Select the first feasible stock, stopping when the buyer would leave."""
        for key in preferences:
            if key is None:
                break
            if self.available(key):
                self.stock[key] -= 1
                self.capacity[self.resources[key]] -= 1
                self.sold[key] += 1
                return key
        return None

    def post(self):
        self.issues.issue(self.sold)
        self.sold.clear()
