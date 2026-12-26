"""Book interchangeable units on a dated option and order calendar."""
from dataclasses import dataclass

from .reservation_options import OptionReservationBook


@dataclass(frozen=True)
class _Units:
    resource: object
    mask: int

    # The reservation book checks the enclosing span against the calendar width.
    # It checks individual occupied units using the mask.
    @property
    def start(self):
        return (self.mask & -self.mask).bit_length() - 1

    @property
    def length(self):
        return self.mask.bit_length() - self.start


class PooledReservationBook(OptionReservationBook):
    """Protect and book quantities that may use nonadjacent units in a resource pool."""

    def __init__(self, capacities):
        if not capacities or any(type(n) is not int or n < 0 for n in capacities.values()):
            raise ValueError("expected nonnegative capacity for each pool")
        width = max(1, max(capacities.values()))
        super().__init__(width, {resource: (1 << width) - (1 << n)
                                 for resource, n in capacities.items()})

    def _free_mask(self, resource):
        if resource not in self.blocked:
            raise ValueError("unknown capacity pool")
        return ((1 << self.width) - 1) & ~(self.blocked[resource] | self.occupied[resource])

    def available(self, resource):
        with self._lock:
            return self._free_mask(resource).bit_count()

    def first_available(self, resource, duration, *, start_at=0, setup=0, interrupted_setup=0):
        if resource not in self.blocked:
            raise ValueError("unknown capacity pool")
        return super().first_available(resource, duration, start_at=start_at, setup=setup,
                                       interrupted_setup=interrupted_setup)

    def reserve_interval(self, slot, *, authorize=None):
        if slot.resource not in self.blocked:
            raise ValueError("unknown capacity pool")
        return super().reserve_interval(slot, authorize=authorize)

    def select(self, resource, units):
        """Find a feasible set. A subsequent reserve or hold rechecks availability."""
        if type(units) is not int or units <= 0:
            raise ValueError("expected a positive number of units")
        with self._lock:
            free = self._free_mask(resource)
            if units > free.bit_count():
                return None
            selected = 0
            for _ in range(units):
                bit = free & -free
                selected |= bit
                free ^= bit
            return _Units(resource, selected)
