"""Priority clearing for scored offers that draw on scarce, shared resources."""

import numpy as np


class RankedCheckout:
    """Choose the best scored offer, then reassign orders that cannot be filled.

    A resource admits a prefix of requests in the given priority order. Requests
    eliminated by an earlier resource no longer consume subsequent resources.
    Unserved buyers choose among the fallback offers using their original scores.
    """

    def __init__(self, scores, priority):
        self.scores = np.asarray(scores)
        priority = np.asarray(priority)
        if self.scores.ndim != 2 or self.scores.shape[1] == 0:
            raise ValueError("each checkout needs a row of offer scores")
        if (priority.shape != (len(self.scores),) or priority.dtype.kind not in "iu"
                or not np.array_equal(np.sort(priority), np.arange(len(priority)))):
            raise ValueError("priority must contain every checkout exactly once")
        self.priority = priority
        self.choices = np.argmax(self.scores, axis=1)

    def clear(self, requirements, fallbacks):
        columns = np.asarray(fallbacks)
        if (columns.ndim != 1 or not len(columns) or columns.dtype.kind not in "iu"
                or columns.min() < 0 or columns.max() >= self.scores.shape[1]):
            raise ValueError("expected fallback offer columns")
        admitted = np.ones(len(self.priority), dtype=bool)
        for capacity, units in requirements:
            units = np.asarray(units)
            if (not isinstance(capacity, (int, np.integer)) or capacity < 0
                    or units.shape != self.priority.shape or units.dtype.kind not in "iub"
                    or np.any(units < 0)):
                raise ValueError("expected nonnegative resource capacity and per-checkout units")
            requests = units[self.priority]
            used = np.cumsum(np.where(admitted, requests, 0))
            admitted &= (requests == 0) | (used <= capacity)
        rejected = self.priority[~admitted]
        self.choices[rejected] = columns[np.argmax(self.scores[rejected][:, columns], axis=1)]


def clear_ranked_offers(offers, fulfill):
    """Clear one buyer against live reservations. Each refused offer leaves the next eligible."""
    for offer in sorted(offers, reverse=True):
        if fulfill(offer):
            return offer
    return None
