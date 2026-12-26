"""Track demand stages on the same recipients as attention and brand memory.

A layer contains cells keyed by (frequency, load, channel mask, memory index).
Each nonempty cell counts the people at each demand stage.
"""

from collections import Counter, defaultdict
from collections.abc import Mapping
from numbers import Integral

from .sampling import draw, stream


def _valid_count(number):
    return isinstance(number, Integral) and not isinstance(number, bool) and number >= 0


def initialize(memory, eligible_stage, initial=None):
    """Initialize everyone as eligible, or restore a joint population snapshot."""
    if initial is not None and (not isinstance(initial, Mapping) or initial.keys() != memory.keys()):
        raise ValueError("demand and memory layers must match")
    result = {}
    for layer, cells in memory.items():
        totals = {(*cell, m): n for cell, states in cells.items()
                  for m, n in enumerate(states) if n}
        if initial is None:
            result[layer] = {cell: Counter({eligible_stage: n}) for cell, n in totals.items()}
            continue
        given = initial[layer]
        if not isinstance(given, Mapping) or given.keys() != totals.keys():
            raise ValueError("initial demand must cover exactly the occupied memory cells")
        result[layer] = {}
        for cell, stages in given.items():
            if not isinstance(stages, Mapping) or not all(_valid_count(n) for n in stages.values()):
                raise ValueError("demand counts must be nonnegative integers")
            if sum(stages.values()) != totals[cell]:
                raise ValueError("demand stage counts must equal the original memory cell size")
            result[layer][cell] = Counter({stage: int(n) for stage, n in stages.items() if n})
    return result


def by_layer(joint):
    """Return each layer's stage -> (unknown, weak, strong) decision population."""
    result = {}
    for layer, cells in joint.items():
        rows = defaultdict(lambda: [0, 0, 0])
        for cell, stages in cells.items():
            memory_index = cell[3]
            for stage, n in stages.items():
                rows[stage][memory_index] += n
        result[layer] = {stage: tuple(counts) for stage, counts in rows.items()}
    return result


def reset_window(joint):
    result = {}
    for layer, cells in joint.items():
        merged = defaultdict(Counter)
        for (_, load, _, m), stages in cells.items():
            merged[0, load, 0, m].update(stages)
        result[layer] = dict(merged)
    return result


def _take(available, number, seed, *keys):
    """Remove a fixed marginal count without replacement, preserving stage IDs."""
    if number == 0:
        return {}
    if number == sum(available.values()):
        removed = dict(available)
        available.clear()
        return removed
    picked = draw(available, number, stream(seed, "demand-joint", *keys))
    result = {key: n for key, n in picked.items() if n}
    for key, n in result.items():
        available[key] -= n
        if not available[key]:
            del available[key]
    return result


def apply_flows(joint, flows, *, seed, period):
    """Distribute simultaneous stage transitions back to their original cells."""
    if flows.keys() - joint.keys():
        raise ValueError("demand flows reference an unknown layer")
    result = {}
    for layer, cells in joint.items():
        available = defaultdict(Counter)
        output = defaultdict(Counter)
        for cell, stages in cells.items():
            for stage, n in stages.items():
                available[stage, cell[3]][cell] = n
        for (source, destination), counts in sorted(flows.get(layer, {}).items()):
            if len(counts) != 3 or not all(_valid_count(n) for n in counts):
                raise ValueError("each demand flow requires three nonnegative integer counts")
            for m, n in enumerate(counts):
                picked = _take(available[source, m], n, seed, "stage", period,
                               *layer, *source, *destination, m)
                for cell, moved in picked.items():
                    output[cell][destination] += moved
        for (stage, _), remaining in available.items():
            for cell, n in remaining.items():
                output[cell][stage] += n
        result[layer] = dict(output)
    return result


class DemandSlot:
    """Follow the memory engine's realized forgetting, load, and contact margins."""

    def __init__(self, joint, seed, slot):
        self.joint = joint
        self.seed = seed
        self.slot = slot
        self.remaining = {layer: defaultdict(Counter) for layer in joint}
        self.result = {layer: defaultdict(Counter) for layer in joint}

    def forget(self, layer, cell, weak_lost, strong_lost, weakened):
        # Draw destinations from the old memory states before merging incoming people.
        states = [Counter(self.joint[layer].get((*cell, m), {})) for m in range(3)]
        key = ("forget", self.slot, *layer, *cell)
        states[0].update(_take(states[1], weak_lost, self.seed, *key, 1, 0))
        states[0].update(_take(states[2], strong_lost, self.seed, *key, 2, 0))
        states[1].update(_take(states[2], weakened, self.seed, *key, 2, 1))
        return states

    def recover(self, layer, cell, target, states, chosen):
        for m, n in enumerate(chosen):
            if n:
                moved = _take(states[m], n, self.seed, "load", self.slot, *layer, *cell, target[1], m)
                self.remaining[layer][(*target, m)].update(moved)

    @staticmethod
    def _searchers(bucket, channel):
        return {stage: n for stage, n in bucket.items() if stage[:2] == ("Q", channel)}

    def search_memory(self, layer, cell, channel):
        """This platform's actual searchers remaining in each memory state."""
        return tuple(sum(self._searchers(self.remaining[layer].get((*cell, m), {}), channel).values())
                     for m in range(3))

    def contact(self, layer, identity, cell, target, chosen, learned, reinforced, *, search=False):
        upgrades = (learned, reinforced, 0)
        for m, n in enumerate(chosen):
            if not n:
                continue
            key = (self.slot, *identity, *cell, m)
            bucket = self.remaining[layer][(*cell, m)]
            if search:
                selected = _take(self._searchers(bucket, identity[2]), n, self.seed, "delivery", *key)
                for stage, amount in selected.items():
                    bucket[stage] -= amount
                    if not bucket[stage]:
                        del bucket[stage]
            else:
                selected = _take(bucket, n, self.seed, "delivery", *key)
            if upgrades[m]:
                upgraded = _take(selected, upgrades[m], self.seed, "processing", *key)
                self.result[layer][(*target, m + 1)].update(upgraded)
            if selected:
                self.result[layer][(*target, m)].update(selected)

    def finish(self):
        for layer, cells in self.remaining.items():
            for cell, remaining in cells.items():
                if remaining:
                    self.result[layer][cell].update(remaining)
        return {layer: dict(cells) for layer, cells in self.result.items()}
