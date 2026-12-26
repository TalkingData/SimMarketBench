"""Order reservations for named resources with contiguous, dated availability."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from threading import RLock


@dataclass(frozen=True)
class Interval:
    resource: object  # Identifies a single resource on a particular calendar date.
    start: int
    length: int

    def __post_init__(self):
        if type(self.start) is not int or type(self.length) is not int or self.start < 0 or self.length < 1:
            raise ValueError("expected a nonnegative start and positive interval length")

    @property
    def mask(self):
        return ((1 << self.length) - 1) << self.start


class ReservationBook:
    """One calendar for competing orders. Existing commitments keep their time slots."""

    def __init__(self, width, blocked):
        if type(width) is not int or width < 1:
            raise ValueError("expected a positive calendar width")
        self.width = width
        self.blocked = dict(blocked)
        if any(type(mask) is not int or mask < 0 or mask.bit_length() > width for mask in self.blocked.values()):
            raise ValueError("blocked time is outside the calendar")
        self.occupied = Counter()
        self.claims = set()
        self.pending = defaultdict(list)
        self.assignments = {}
        self._lock = RLock()

    def first_available(self, resource, duration, *, start_at=0, setup=0, interrupted_setup=0):
        """Find contiguous time at or after start_at, including setup after interruptions."""
        if type(duration) is not int or duration <= 0 or any(
            type(units) is not int or units < 0 for units in (start_at, setup, interrupted_setup)
        ):
            raise ValueError("invalid booking duration or setup time")
        with self._lock:
            booked = self.occupied[resource]
            blocked = self.blocked.get(resource, 0)
            for start in range(start_at, self.width - duration + 1):
                gap = ((1 << start) - 1) ^ ((1 << start_at) - 1)
                extra = max(setup, interrupted_setup) if blocked & gap else setup
                length = duration + extra
                if start + length <= self.width:
                    slot = Interval(resource, start, length)
                    if not slot.mask & (booked | blocked):
                        return slot
        return None

    def reserve_interval(self, slot, *, authorize=None):
        """Commit a single interval, optionally with a payment authorization."""
        with self._lock:
            occupied = self.occupied[slot.resource] | self.blocked.get(slot.resource, 0)
            if slot.start + slot.length > self.width or occupied & slot.mask:
                return False
            if authorize is not None and not authorize():
                return False
            self.occupied[slot.resource] |= slot.mask
            return True

    def reserve(self, order_id, claim, due, slot, payload, *, authorize):
        """Commit one order, claim and interval only when its funds are authorized."""
        with self._lock:
            if order_id in self.assignments:
                raise ValueError("duplicate order reservation")
            hash(due)
            if claim in self.claims or not self.reserve_interval(slot, authorize=authorize):
                return False
            self.claims.add(claim)
            self.assignments[order_id] = slot
            self.pending[due].append(payload)
            return True


def award_exclusive_term(assignments, slots, bids, authorize):
    """Award all dated slots together. Bids are (actor, score, charge), in tie order."""
    if not bids:
        return None
    slots = tuple(slots)
    if any(slot in assignments for slot in slots):
        raise ValueError("resource already assigned for this term")
    actor, _, charge = max(bids, key=lambda bid: bid[1])
    if not authorize(actor, charge):
        raise ValueError("award exceeds authorized funds")
    assignments.update(dict.fromkeys(slots, actor))
    return actor
