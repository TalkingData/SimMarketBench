"""Exclusive options on intervals in the same calendar as confirmed orders."""
from .reservations import ReservationBook


class OptionReservationBook(ReservationBook):
    def __init__(self, width, blocked):
        super().__init__(width, blocked)
        self.options = {}

    def hold(self, right, interval, terms):
        """Protect an interval until its holder releases it or converts it to an order."""
        with self._lock:
            if right in self.options or not self.reserve_interval(interval):
                return False
            self.options[right] = interval, terms
            return True

    def release(self, right):
        with self._lock:
            interval, _ = self.options.pop(right)
            self.occupied[interval.resource] &= ~interval.mask

    def exercise(self, right, order_id, claim, due, payload, *, authorize):
        """Convert the held interval atomically. Refusal leaves the option exercisable."""
        with self._lock:
            held = self.options.get(right)
            if held is None:
                return False
            interval, _ = held
            self.occupied[interval.resource] &= ~interval.mask
            committed = False
            try:
                committed = self.reserve(order_id, claim, due, interval, payload, authorize=authorize)
                return committed
            finally:
                if committed:
                    del self.options[right]
                else:
                    self.occupied[interval.resource] |= interval.mask
