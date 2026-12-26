"""Aggregate delivery histories and one brand's content-processing response."""

from collections import Counter
from math import exp, floor, isfinite
from numbers import Integral, Real

import numpy as np

from .sampling import draw, stream


Cell = tuple[int, int, int]  # window frequency, remaining load, channel mask
Cohorts = dict[tuple[str, str], dict[Cell, int]]
Delivery = tuple[str, str, str, str, str, str, float]


def _count(value, name):
    if isinstance(value, bool) or not isinstance(value, Integral) or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")
    return int(value)


def _finite(value, name, *, minimum=None, positive=False):
    if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value):
        raise ValueError(f"{name} must be finite")
    if positive and value <= 0 or minimum is not None and value < minimum:
        raise ValueError(f"invalid {name}")
    return float(value)


def _copy_cohorts(cohorts):
    copied = {}
    for key, cells in cohorts.items():
        if not isinstance(key, tuple) or len(key) != 2 or not all(
            isinstance(part, str) for part in key
        ):
            raise ValueError("cohort keys must be (audience, layer) strings")
        copied[key] = {}
        for cell, count in cells.items():
            if not isinstance(cell, tuple) or len(cell) != 3:
                raise ValueError("cells must be (frequency, load, mask)")
            f, h, mask = (_count(value, "cell value") for value in cell)
            if mask > 3 or mask.bit_count() > f:
                raise ValueError("channel mask must use at most two bits and agree with frequency")
            count = _count(count, "population")
            if count:
                copied[key][(f, h, mask)] = count
    return copied


def _survival_probabilities(load, retention):
    """Binomial probabilities built outward from the mode, avoiding underflow."""
    probabilities = np.zeros(load + 1, dtype=float)
    mode = min(load, floor((load + 1) * retention))
    probabilities[mode] = 1.0
    for h in range(mode, 0, -1):
        probabilities[h - 1] = (
            probabilities[h] * (h / (load - h + 1))
            * ((1.0 - retention) / retention)
        )
    for h in range(mode, load):
        probabilities[h + 1] = (
            probabilities[h] * ((load - h) / (h + 1))
            * (retention / (1.0 - retention))
        )
    probabilities /= probabilities.sum()
    return probabilities


def _recover(cells, retention, seed, slot_id, audience, layer, memory_slot=None):
    recovered = Counter()
    for (f, h, mask), count in sorted(cells.items()):
        if h == 0 or retention == 1.0:
            moves = [(h, count)]
        elif retention == 0.0:
            moves = [(0, count)]
        else:
            rng = stream(seed, slot_id, "recovery", audience, layer, f, h, mask)
            allocation = rng.multinomial(count, _survival_probabilities(h, retention))
            moves = [(load, int(n)) for load, n in enumerate(allocation) if n]
        for load, number in moves:
            recovered[f, load, mask] += number
        if memory_slot is not None:
            memory_slot.recover_cell((audience, layer), (f, h, mask), moves)
    return dict(recovered)


def _processing_probability(duration, threshold, scale, sensitivity, load):
    score = (duration - threshold) / scale - sensitivity * load
    if score >= 0:
        return 1.0 / (1.0 + exp(-score))
    exponent = exp(score)
    return exponent / (1.0 + exponent)


def advance(
    cohorts,
    deliveries,
    *,
    seed,
    slot_id,
    delta,
    decay,
    tracked_brand,
    marked_channels,
    scale,
    thresholds,
    sensitivities,
    _memory_slot=None,
    _search_pools=(),
):
    """Recover, deliver without replacement within one slot, and process content.

    All delivery quantities are already allocated. Other brands occupy people
    for this slot but do not change the tracked brand's history. Neither input
    is mutated; retrying with the same inputs and seed reproduces the result.
    """
    copied = _copy_cohorts(cohorts)
    delta = _finite(delta, "delta", minimum=0)
    decay = _finite(decay, "decay", minimum=0)
    scale = _finite(scale, "scale", positive=True)
    if not isinstance(tracked_brand, str):
        raise ValueError("tracked_brand must be a string")
    if len(marked_channels) > 2 or not all(
        isinstance(channel, str) for channel in marked_channels
    ) or len(set(marked_channels)) != len(marked_channels):
        raise ValueError("marked_channels must contain at most two distinct strings")
    channel_bits = {channel: 1 << i for i, channel in enumerate(marked_channels)}
    totals = Counter()
    for key, count in deliveries.items():
        if not isinstance(key, tuple) or len(key) != 7 or not all(
            isinstance(part, str) for part in key[:6]
        ):
            raise ValueError("invalid delivery key")
        audience, layer, channel, _, brand, creative, duration = key
        _finite(duration, "duration", minimum=0)
        count = _count(count, "delivery count")
        cohort = (audience, layer)
        if cohort not in copied:
            raise ValueError("delivery references an unknown cohort")
        totals[cohort] += count
        if brand == tracked_brand and count:
            _finite(thresholds[brand, creative], "threshold")
            _finite(sensitivities[channel], "sensitivity", minimum=0)
    for cohort, total in totals.items():
        if total > sum(copied[cohort].values()):
            raise ValueError("slot deliveries exceed the cohort population")

    retention = exp(-decay * delta)
    remaining = {
        (audience, layer): _recover(
            cells, retention, seed, slot_id, audience, layer, _memory_slot
        )
        for (audience, layer), cells in sorted(copied.items())
    }
    next_cohorts = {cohort: Counter() for cohort in remaining}
    processed = {}
    # Allocate identified searchers first; general audiences draw from everyone left.
    order = sorted(deliveries, key=lambda key: ((key[0], key[2]) not in _search_pools, key))
    for key in order:
        count = deliveries[key]
        audience, layer, channel, actor, brand, creative, duration = key
        cohort = (audience, layer)
        if brand == tracked_brand:
            processed[key] = 0
        if count == 0:
            continue
        identity = (audience, layer, channel, actor, brand, creative, float(duration).hex())
        search = (audience, channel) in _search_pools
        candidates = remaining[cohort]
        if search:
            candidates = {cell: sum(_memory_slot.demand_slot.search_memory(cohort, cell, channel))
                          for cell in candidates}
        selected = draw(
            candidates, count,
            stream(seed, slot_id, "delivery", *identity),
        )
        for cell, number in sorted(selected.items()):
            if not number:
                continue
            remaining[cohort][cell] -= number
            if brand != tracked_brand:
                next_cohorts[cohort][cell] += number
                if _memory_slot is not None:
                    _memory_slot.contact(key, identity, cell, cell, number, None, search=search)
                continue
            f, h, mask = cell
            probability = _processing_probability(
                duration, thresholds[brand, creative], scale, sensitivities[channel], h
            )
            rng = stream(seed, slot_id, "processing", *identity, f, h, mask)
            successes = int(rng.binomial(number, probability))
            processed[key] += successes
            next_cell = (f + 1, h + 1, mask | channel_bits.get(channel, 0))
            next_cohorts[cohort][next_cell] += number
            if _memory_slot is not None:
                _memory_slot.contact(key, identity, cell, next_cell, number, successes, search=search)
    for cohort, cells in remaining.items():
        next_cohorts[cohort].update(cells)
    return {
        cohort: dict(sorted((cell, int(count)) for cell, count in cells.items() if count))
        for cohort, cells in next_cohorts.items()
    }, processed


def advance_with_memory(cohorts, deliveries, *, memory, half_life_days, elapsed_days, joint=None,
                        search_pools=(), **kwargs):
    """Use the same recipients and processed counts to advance one brand's memory.

    Returns attention cohorts, processed counts, joint memory, and a per-slot
    change ledger. elapsed_days is the physical time since the last update;
    delta retains the attention engine's native clock units. Passing joint also
    transports demand stages, returned as changes["demand_joint"].
    """
    from .memory import MemorySlot

    demand_slot = None
    if joint is not None:
        from .demand_cohorts import DemandSlot
        demand_slot = DemandSlot(joint, kwargs["seed"], kwargs["slot_id"])
    slot = MemorySlot(cohorts, memory, half_life_days, elapsed_days,
                      kwargs["seed"], kwargs["slot_id"], demand_slot)
    updated, processed = advance(cohorts, deliveries, _memory_slot=slot, _search_pools=search_pools, **kwargs)
    memory, changes = slot.finish()
    if demand_slot is not None:
        changes["demand_joint"] = demand_slot.finish()
    return updated, processed, memory, changes


def reset_window(cohorts):
    """Start a new reporting window while retaining the brand's current load."""
    result = {}
    for cohort, cells in _copy_cohorts(cohorts).items():
        reset = Counter()
        for (_, h, _), count in cells.items():
            reset[0, h, 0] += count
        result[cohort] = dict(sorted(reset.items()))
    return result


def summarize(cohorts):
    """Return internal population, window reach/overlap, and integer histograms."""
    population = reach = overlap = 0
    frequency, load = Counter(), Counter()
    for cells in _copy_cohorts(cohorts).values():
        for (f, h, mask), count in cells.items():
            population += count
            reach += count if f else 0
            overlap += count if mask & 3 == 3 else 0
            frequency[f] += count
            load[h] += count
    return {
        "population": population,
        "reach": reach,
        "overlap": overlap,
        "frequency": dict(sorted(frequency.items())),
        "load": dict(sorted(load.items())),
    }
