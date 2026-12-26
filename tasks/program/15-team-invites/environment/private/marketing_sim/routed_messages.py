"""Dated messages between identified recipients within the same account."""
from math import isfinite


class RoutedMessages:
    """Allow one delivery per account, message token and recipient, across all routes."""

    def __init__(self):
        self.pending = {}
        self.recipients = set()

    def send(self, account, sender, receiver, token, visited, value, *, period, due, deadline):
        if not all(type(date) is int for date in (period, due, deadline)) or not 0 <= period < due:
            raise ValueError("a delivery must follow its sending period")
        if sender not in visited or not isfinite(value) or value < 0:
            raise ValueError("a routed message needs a visited sender and a nonnegative value")
        key = account, token, receiver
        if due > deadline or receiver in visited or key in self.recipients:
            return False
        self.pending.setdefault(due, []).append((account, sender, receiver, value, token, visited | {receiver}))
        self.recipients.add(key)
        return True
