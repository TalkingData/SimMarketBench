"""One brand's joint memory counts inside the attention engine's existing cells.

Each cell contains (unknown, weak, strong) person counts. Forgetting is a
continuous-time S -> W -> U chain, with one rate shared by both transitions.
"""

from collections.abc import Mapping
from math import exp, expm1, isfinite, isinf, log
from numbers import Integral, Real

from .sampling import draw, stream


_EMPTY = (0, 0, 0)


def _add(left, right):
    return (left[0] + right[0], left[1] + right[1], left[2] + right[2])


def _subtract(left, right):
    return (left[0] - right[0], left[1] - right[1], left[2] - right[2])


def initialize(cohorts, initial_memory=None):
    """Validate a full joint snapshot, or initialize all cohort members unknown."""
    if initial_memory is not None and (
        not isinstance(initial_memory, Mapping) or initial_memory.keys() != cohorts.keys()
    ):
        raise ValueError("memory and attention population layers must match")
    result = {}
    for key, cells in cohorts.items():
        memory_cells = None if initial_memory is None else initial_memory[key]
        if initial_memory is not None:
            if not isinstance(memory_cells, Mapping) or memory_cells.keys() - cells.keys():
                raise ValueError("memory and attention cells must match")
        layer = {}
        for cell, count in cells.items():
            states = (count, 0, 0) if memory_cells is None else memory_cells.get(cell, _EMPTY)
            if not isinstance(states, (tuple, list)) or len(states) != 3 or any(
                isinstance(n, bool) or not isinstance(n, Integral) or n < 0 for n in states
            ):
                raise ValueError("memory cell must have three nonnegative integer counts")
            states = tuple(int(n) for n in states)
            if sum(states) != count:
                raise ValueError("memory counts must sum to the attention cell population")
            if count:
                layer[cell] = states
        result[key] = layer
    return result


def half_lives(cohorts, half_life_days):
    """Resolve positive half-lives in days; positive infinity disables forgetting."""
    if isinstance(half_life_days, Mapping):
        if half_life_days.keys() != cohorts.keys():
            raise ValueError("memory half-lives must cover each population layer")
        values = dict(half_life_days)
    else:
        values = dict.fromkeys(cohorts, half_life_days)
    for value in values.values():
        if isinstance(value, bool) or not isinstance(value, Real) or not value > 0:
            raise ValueError("memory half-life must be positive, in days")
    return {key: float(value) for key, value in values.items()}


def by_layer(memory):
    """Aggregate (unknown, weak, strong) counts per (audience, media layer)."""
    result = {}
    for key, cells in memory.items():
        total = _EMPTY
        for states in cells.values():
            total = _add(total, states)
        result[key] = total
    return result


def reset_window(memory):
    """Merge cells that differ only by their old reporting frequency and flags."""
    result = {}
    for key, cells in memory.items():
        merged = {}
        for (_, load, _), states in cells.items():
            cell = (0, load, 0)
            merged[cell] = _add(merged.get(cell, _EMPTY), states)
        result[key] = merged
    return result


def _forgetting_moves(states, elapsed_days, half_life, seed, keys):
    """Realized W -> U, S -> U, S -> W counts, all from the pre-slot population."""
    _, weak, strong = states
    if elapsed_days == 0 or isinf(half_life) or weak + strong == 0:
        return (0, 0, 0)
    u = log(2) * elapsed_days / half_life
    keep = exp(-u)
    if keep == 0:
        return (weak, strong, 0)
    leave = -expm1(-u)
    if leave == 0:
        return (0, 0, 0)
    rng = stream(seed, "memory-forgetting", *keys)
    weak_lost = int(rng.binomial(weak, leave))
    strong_left = int(rng.binomial(strong, leave))
    # P(S -> W | S did not remain S) = u * exp(-u) / (1 - exp(-u)).
    weakened = int(rng.binomial(strong_left, min(1.0, u * keep / leave)))
    return (weak_lost, strong_left - weakened, weakened)


def _take(states, count, seed, keys):
    """Split actual people from one cell; only ambiguous splits require a draw."""
    if count == 0:
        return _EMPTY
    if count == sum(states):
        return states
    if max(states) == sum(states):
        return tuple(count if n else 0 for n in states)
    split = draw(dict(enumerate(states)), count, stream(seed, *keys))
    return (split[0], split[1], split[2])


class MemorySlot:
    """Temporary bookkeeping for one atomic attention settlement."""

    def __init__(self, cohorts, memory, half_life_days, elapsed_days, seed, slot_id, demand_slot=None):
        if (isinstance(elapsed_days, bool) or not isinstance(elapsed_days, Real)
                or not isfinite(elapsed_days) or elapsed_days < 0):
            raise ValueError("elapsed_days must be finite and nonnegative")
        self.seed = seed
        self.slot = slot_id
        self.demand_slot = demand_slot
        self.before = initialize(cohorts, memory)
        self.days = float(elapsed_days)
        self.half_life = half_lives(cohorts, half_life_days)
        self.remaining = {key: {} for key in cohorts}
        self.delivered = {key: {} for key in cohorts}
        self.layers = {key: dict(before=states, forgotten=0, learned=0, reinforced=0)
                       for key, states in by_layer(self.before).items()}
        self.events = {}

    def recover_cell(self, key, cell, allocations):
        """Condition the new memory split on the exact old load-recovery margins."""
        states = self.before[key][cell]
        weak_lost, strong_lost, weakened = _forgetting_moves(
            states, self.days, self.half_life[key], self.seed, (self.slot, *key, *cell))
        remaining = (states[0] + weak_lost + strong_lost, states[1] - weak_lost + weakened,
                     states[2] - strong_lost - weakened)
        if self.demand_slot is not None:
            stages = self.demand_slot.forget(key, cell, weak_lost, strong_lost, weakened)
        self.layers[key]["forgotten"] += remaining[0] - states[0]
        row = self.remaining[key]
        for load, count in allocations:
            target = (cell[0], load, cell[2])
            chosen = _take(remaining, count, self.seed,
                           ("memory-load", self.slot, *key, *cell, load))
            if self.demand_slot is not None:
                self.demand_slot.recover(key, cell, target, stages, chosen)
            row[target] = _add(row.get(target, _EMPTY), chosen)
            remaining = _subtract(remaining, chosen)

    def contact(self, key, identity, cell, target, number, successes, *, search=False):
        cohort = key[:2]
        cells = self.remaining[cohort]
        candidates = self.demand_slot.search_memory(cohort, cell, key[2]) if search else cells[cell]
        chosen = _take(candidates, number, self.seed,
                       ("memory-delivery", self.slot, *identity, *cell))
        cells[cell] = _subtract(cells[cell], chosen)
        before_processing = chosen
        learned = reinforced = 0
        if successes is not None:  # Only brand contacts can advance memory.
            learned, reinforced, _ = _take(chosen, successes, self.seed,
                                          ("memory-processing", self.slot, *identity, *cell))
            chosen = (chosen[0] - learned, chosen[1] + learned - reinforced,
                      chosen[2] + reinforced)
            event = self.events.setdefault(key, {"learned": 0, "reinforced": 0})
            event["learned"] += learned
            event["reinforced"] += reinforced
            self.layers[cohort]["learned"] += learned
            self.layers[cohort]["reinforced"] += reinforced
        if self.demand_slot is not None:
            self.demand_slot.contact(cohort, identity, cell, target, before_processing,
                                     learned, reinforced, search=search)
        row = self.delivered[cohort]
        row[target] = _add(row.get(target, _EMPTY), chosen)

    def finish(self):
        for key, cells in self.remaining.items():
            row = self.delivered[key]
            for cell, states in cells.items():
                if any(states):
                    row[cell] = _add(row.get(cell, _EMPTY), states)
        for key, states in by_layer(self.delivered).items():
            self.layers[key]["after"] = states
        return self.delivered, {"layers": self.layers, "deliveries": self.events}
