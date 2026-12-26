"""Retelling of one tracked brand across public audiences at declared period ends.

A source draws senders once per period, then assigns each sender at most one
destination. The market holds the resulting dated messages until they arrive.
Dedicated organic inventory expires in the period; it shares the slot's
population ceiling with paid inventory.
"""

from collections import defaultdict
from dataclasses import dataclass
from math import fsum, isfinite

from .sampling import apportion, draw, stream


@dataclass(frozen=True)
class SocialMessage:
    source: str
    destination: str
    sent_period: int
    due_period: int
    count: int


@dataclass(frozen=True)
class SocialSpread:
    """Organic contacts are allocated only at the specified end-of-period slots."""

    period_slots: tuple[str, ...]
    routes: dict[str, dict[str, float]]
    share_probability: float
    capacities: dict[str, dict[str, dict[str, int]]]
    delay_periods: int = 1
    channel: str = "word-of-mouth"
    creative: str = "recommendation"
    duration: float = 1.0

    def validate(self, slot_ids, sizes):
        indices = {slot: i for i, slot in enumerate(slot_ids)}
        if not self.period_slots or any(slot not in indices for slot in self.period_slots):
            raise ValueError("social period ends must be existing slots")
        order = [indices[slot] for slot in self.period_slots]
        if any(a >= b for a, b in zip(order, order[1:])):
            raise ValueError("social period ends must be distinct and chronological")
        if type(self.delay_periods) is not int or self.delay_periods < 1:
            raise ValueError("retelling delay must be at least one whole social period")
        if not all(isinstance(name, str) and name for name in (self.channel, self.creative)):
            raise ValueError("organic channel and creative must have names")
        if (type(self.duration) not in (int, float) or not isfinite(self.duration)
                or self.duration <= 0):
            raise ValueError("organic contact duration must be positive and finite")
        _probability(self.share_probability)
        groups = {group for group, _ in sizes}
        for source, routes in self.routes.items():
            if source not in groups or not routes.keys() <= groups:
                raise ValueError("retelling route uses an unknown audience")
            for probability in routes.values():
                _probability(probability)
            if fsum(routes.values()) > 1:
                raise ValueError("outgoing route probabilities must sum to at most one")

        for slot, destinations in self.capacities.items():
            if slot not in self.period_slots:
                raise ValueError("organic inventory must belong to a social period end")
            for destination, layers in destinations.items():
                if destination not in groups:
                    raise ValueError("organic capacity uses an unknown audience")
                for layer, capacity in layers.items():
                    if ((destination, layer) not in sizes or type(capacity) is not int
                            or not 0 <= capacity <= sizes[destination, layer]):
                        raise ValueError("organic capacity must fit its population layer")
                if sum(layers.values()) >= 10**9:
                    raise ValueError("organic capacity per audience and slot must be below 10**9")

    def emit(self, strong_by_group, period_index, seed):
        """Draw routed messages from a snapshot of consolidated brand memories."""
        slot = self.period_slots[period_index]
        messages = []
        for source, routes in sorted(self.routes.items()):
            destinations = sorted(dest for dest, weight in routes.items() if weight)
            count = strong_by_group.get(source, 0)
            if not destinations or not count or not self.share_probability:
                continue
            senders = stream(seed, "social", slot, "senders", source).binomial(
                count, self.share_probability
            )
            weights = [routes[dest] for dest in destinations]
            allocations = stream(seed, "social", slot, "destinations", source).multinomial(
                senders, [*weights, 1.0 - fsum(weights)]
            )
            for dest, number in zip(destinations, allocations):
                if number:
                    messages.append(SocialMessage(
                        source, dest, period_index, period_index + self.delay_periods, int(number)
                    ))
        return tuple(messages)

    def allocate(self, messages_due, period_index, seed):
        """Ration arriving messages, then sample dedicated slots by receiver layer."""
        slot = self.period_slots[period_index]
        by_destination = defaultdict(dict)
        for msg in messages_due:
            if (msg.due_period != period_index or msg.sent_period + self.delay_periods != period_index
                    or msg.sent_period < 0 or type(msg.count) is not int or msg.count < 1):
                raise ValueError("invalid arriving social message")
            requests = by_destination[msg.destination]
            if msg.source in requests or not self.routes.get(msg.source, {}).get(msg.destination):
                raise ValueError("duplicate or unroutable social message")
            requests[msg.source] = msg.count

        layer_counts, receipts = {}, []
        for destination, requests in sorted(by_destination.items()):
            remaining = self.capacities.get(slot, {}).get(destination, {}).copy()
            shares = apportion(
                requests, sum(remaining.values()), stream(seed, "social", slot, "capacity", destination)
            )
            for source, amount in sorted(shares.items()):
                chosen = draw(
                    remaining, amount, stream(seed, "social", slot, "layers", destination, source)
                )
                for layer, number in chosen.items():
                    if number:
                        layer_counts[source, destination, layer] = number
                        remaining[layer] -= number
                receipts.append(dict(
                    source=source, destination=destination,
                    sent_period=period_index - self.delay_periods, due_period=period_index,
                    requested=requests[source], delivered=amount, expired=requests[source] - amount,
                ))
        return layer_counts, receipts


def _probability(value):
    if type(value) not in (int, float) or not isfinite(value) or not 0 <= value <= 1:
        raise ValueError("social probabilities must be finite and in [0, 1]")
