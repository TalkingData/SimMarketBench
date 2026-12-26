"""Dated economy-wide conditions and lagged public survey for standalone markets."""
from hashlib import sha256
from pathlib import Path

from marketing_sim.macro import BusinessCycle
from marketing_sim.sampling import stream


class CategoryCycle:
    def __init__(self, seed, rounds, period, *, scenario="seeded"):
        rng = stream(seed, "episode-category-cycle")
        if scenario not in ("seeded", "flat", "weak"):
            raise ValueError("unknown economic scenario")
        first = int(rng.integers(1, max(2, rounds // period // 2 + 1))) * period
        end = first + int(rng.integers(1, 3)) * period
        shock = scenario == "weak" or (scenario == "seeded" and rng.random() < .66)
        changes = ((0, "normal"), (first, "weak"), (end, "normal")) if shock else ((0, "normal"),)
        self.cycle = BusinessCycle(changes)
        self.seed, self.period = seed, period
        self.severity = float(rng.uniform(.77, 1.12))

    def scale(self, index, exposure):
        return 1 - exposure * self.severity if self.cycle.state_at(index) == "weak" else 1

    def observation(self, index):
        end = (index - 1) // self.period * self.period
        if end < self.period:
            return None
        start = end - self.period
        signal = 100 * self.scale(start, .25)
        index_value = round(signal + stream(self.seed, "episode-category-survey", start).normal(0, 6))
        return dict(window_start=start + 1, window_end=end, published_period=end + 2, index=index_value)


def market_fingerprint(world, path):
    digest = sha256(bytes.fromhex(world.definition_hash))
    for source in (__file__, path):
        digest.update(Path(source).read_bytes())
    digest.update(repr((world.economy.cycle.changes, world.economy.severity)).encode())
    return digest.hexdigest()
