"""Single-unit customer orders against physical inventory and dated retail proceeds."""
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from .supply import settle_supply


def matched_unit_choices(primary, alternatives, *, outside_weight, draws):
    """Return intent positions for the primary offer and each alternative, in column order.

    Each checkout supplies one uniform draw. Its intervals cover the primary
    offer, the option to leave without buying, then the alternative offers.
    """
    primary = np.asarray(primary, dtype=float)
    alternatives = np.asarray(alternatives, dtype=float)
    draws = np.asarray(draws, dtype=float)
    if (primary.ndim != 1 or alternatives.ndim != 2 or alternatives.shape[0] != len(primary)
            or draws.shape != primary.shape):
        raise ValueError("each checkout needs a primary weight, an offer row and a draw")
    if (not np.isscalar(outside_weight) or not np.isfinite(outside_weight) or outside_weight < 0
            or not np.all(np.isfinite(primary) & (primary >= 0))
            or not np.all(np.isfinite(alternatives) & (alternatives >= 0))):
        raise ValueError("choice weights must be finite and nonnegative")
    if not np.all((draws >= 0) & (draws < 1)):
        raise ValueError("choice draws must be in [0, 1)")
    threshold = outside_weight + primary
    total = threshold + alternatives.sum(axis=1)
    if not np.all(np.isfinite(total) & (total > 0)):
        raise ValueError("each checkout needs positive finite total weight")
    draw = draws * total
    chosen = [np.flatnonzero(draw < primary)]
    for weights in alternatives.T:
        upper = threshold + weights
        chosen.append(np.flatnonzero((draw >= threshold) & (draw < upper)))
        threshold = upper
    return chosen


def fulfill_unit_orders(prepared, intents, priorities):
    """Clear independent stock pools, then match their receipts to individual buyers.

    Each position in priorities denotes one checkout. Each intent is its position
    in that vector. An unconstrained pool retains submission order. When stock is
    scarce the lowest priority draws win, in draw order. The caller supplies
    matched draws, so counterfactual markets need no new randomness.
    """
    if intents.keys() != prepared.limits.keys():
        raise ValueError("expected intents for each stock pool")
    priorities = np.asarray(priorities)
    if priorities.ndim != 1 or priorities.dtype.kind not in "fiu" or not np.isfinite(priorities).all():
        raise ValueError("expected a finite priority for each checkout")
    positions = {}
    for key, values in intents.items():
        indices = np.asarray(values)
        if indices.ndim != 1 or (indices.size and (indices.dtype.kind not in "iu"
                or indices.min() < 0 or indices.max() >= len(priorities))):
            raise ValueError("expected checkout positions inside the priority vector")
        positions[key] = indices.astype(np.intp, copy=False)
    if positions and np.any(np.bincount(np.concatenate(list(positions.values()))) > 1):
        raise ValueError("a checkout may submit only one unit intent")
    counts = {stock: len(indices) for stock, indices in positions.items()}
    state, report = settle_supply(prepared, intents=counts)
    filled = {}
    for stock, indices in positions.items():
        n = report["skus"][stock]["delivered"]
        if len(indices) > n:
            indices = indices[np.argsort(priorities[indices])[:n]]
        filled[stock] = indices
    return state, report, filled


@dataclass(frozen=True)
class SaleLot:
    due: int
    buyers: np.ndarray
    returned: np.ndarray
    unit_price: int
    unit_fee: int
    return_cost: int


class RetailSales:
    """Recognize dispatch costs now and retained sales at the end of the return window.

    The daily calendar consumes due references. Settlement uses the price and
    fee bound at dispatch. A reversal incurs its handling cost and creates no
    saleable inventory.
    """
    def __init__(self):
        self.due = defaultdict(list)
        self.pending = {}
        self.next_reference = 0
        self.units = self.fulfillment_cost = 0
        self.returns = self.retained = self.revenue = self.fees = self.reverse_cost = 0

    def dispatch(self, buyers, returned, *, due, unit_price, unit_cost, unit_fee, return_cost):
        for value in (due, unit_price, unit_cost, unit_fee, return_cost):
            if type(value) is not int or value < 0:
                raise ValueError("dates and unit amounts must be nonnegative integers")
        buyers = np.array(buyers, copy=True)
        returned = np.array(returned, copy=True)
        if buyers.ndim != 1 or returned.shape != buyers.shape or returned.dtype != np.bool_:
            raise ValueError("expected one matched return outcome for each buyer")
        if not len(buyers):
            return
        buyers.setflags(write=False)
        returned.setflags(write=False)
        reference = self.next_reference
        self.next_reference += 1
        self.pending[reference] = SaleLot(due, buyers, returned, unit_price, unit_fee, return_cost)
        self.due[due].append(reference)
        self.units += len(buyers)
        self.fulfillment_cost += len(buyers) * unit_cost

    def settle(self, period, reference):
        lot = self.pending[reference]
        if period != lot.due:
            raise ValueError("sale must settle on its contractual due date")
        kept = lot.buyers[~lot.returned]
        returned = len(lot.buyers) - len(kept)
        self.returns += returned
        self.retained += len(kept)
        self.revenue += len(kept) * lot.unit_price
        self.fees += len(kept) * lot.unit_fee
        self.reverse_cost += returned * lot.return_cost
        del self.pending[reference]
        return kept
