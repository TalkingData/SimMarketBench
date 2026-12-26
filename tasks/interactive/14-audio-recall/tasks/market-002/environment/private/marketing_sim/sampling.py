"""Replayable aggregate sampling; no population or opportunity expansion.

Replay assumes the same NumPy version as well as the same stream version.
Keys in a counts dictionary must be homogeneous and sortable.
"""

from __future__ import annotations

import hashlib
import json
from numbers import Integral, Real
from typing import TypeVar

import numpy as np


STREAM_VERSION = "marketing-sim-sampling-v1"
_HYPERGEOMETRIC_LIMIT = 10**9
Key = TypeVar("Key")


def _integer(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, Integral):
        raise TypeError(f"{name} must be an integer")
    value = int(value)
    if value < 0:
        raise ValueError(f"{name} must be nonnegative")
    return value


def _counts(counts: dict[Key, int]) -> dict[Key, int]:
    return {key: _integer(counts[key], "count") for key in sorted(counts)}


def stream(seed: int, *keys: str | int) -> np.random.Generator:
    """Create a fresh stream identified by seed and an ordered source path.

    Creating or consuming other streams does not change this stream. Typed,
    length-preserving JSON encoding distinguishes e.g. ``1`` from ``"1"``.
    The explicit PCG64 generator and version tag are part of the replay format.
    """
    seed = _integer(seed, "seed")
    path = []
    for key in keys:
        if isinstance(key, str):
            path.append(["str", key])
        elif isinstance(key, Integral) and not isinstance(key, bool):
            path.append(["int", int(key)])
        else:
            raise TypeError("stream keys must be strings or integers")
    payload = json.dumps(
        [STREAM_VERSION, seed, path], ensure_ascii=True, separators=(",", ":")
    ).encode("ascii")
    entropy = int.from_bytes(hashlib.sha256(payload).digest(), "big")
    return np.random.Generator(np.random.PCG64(entropy))


def _randbelow(rng: np.random.Generator, upper: int) -> int:
    """Uniform integer without NumPy's fixed-width integer bound."""
    bits = (upper - 1).bit_length()
    if bits == 0:
        return 0
    mask = (1 << bits) - 1
    byte_count = (bits + 7) // 8
    while True:
        value = int.from_bytes(rng.bytes(byte_count), "little") & mask
        if value < upper:
            return value


def apportion(
    counts: dict[Key, int], maximum: int, rng: np.random.Generator | None = None,
    *, offset: float | None = None,
) -> dict[Key, int]:
    """Allocate min(maximum, total) by random-shift systematic rounding.

    Each count is an integer request cap. Totals are exact, no cap is exceeded,
    and marginal expected allocations are proportional to requests. Joint
    allocations are correlated and depend on the fixed sorted key order.
    Python integer arithmetic also supports totals above int64's range.
    Supply either an RNG or a recorded unit-interval offset for matched
    allocations. Integer position keys preserve a caller's chosen order.
    """
    if (rng is None) == (offset is None):
        raise ValueError("supply either an RNG or a recorded offset")
    if offset is not None and (
        isinstance(offset, bool) or not isinstance(offset, Real) or not 0 <= offset < 1
    ):
        raise ValueError("offset must be a real number in [0, 1)")
    counts = _counts(counts)
    maximum = _integer(maximum, "maximum")
    total = sum(counts.values())
    amount = min(maximum, total)
    if amount == total:
        return counts
    if amount == 0:
        return dict.fromkeys(counts, 0)

    if offset is None:
        shift = _randbelow(rng, total)
    else:
        # floor(x + offset) depends only on floor(total * offset) when
        # x is an integer multiple of 1/total. Keep the product exact.
        numerator, denominator = offset.as_integer_ratio() if offset else (0, 1)
        shift = total * numerator // denominator
    cumulative = 0
    previous = 0
    result = {}
    for key, count in counts.items():
        cumulative += count
        boundary = (amount * cumulative + shift) // total
        result[key] = boundary - previous
        previous = boundary
    return result


def draw(counts: dict[Key, int], size: int, rng: np.random.Generator) -> dict[Key, int]:
    """Draw a fixed-size uniform sample without replacement, returning counts.

    NumPy's aggregate ``marginals`` algorithm requires total population < 1e9.
    Larger nondegenerate draws fail explicitly; they are never approximated or
    expanded into people. Deterministic draws do not have this restriction.
    """
    counts = _counts(counts)
    size = _integer(size, "size")
    total = sum(counts.values())
    if size > total:
        raise ValueError("size must not exceed total population")
    result = dict.fromkeys(counts, 0)
    if size == 0:
        return result
    if size == total:
        return counts
    positive_keys = [key for key, count in counts.items() if count]
    if len(positive_keys) == 1:
        result[positive_keys[0]] = size
        return result
    if total >= _HYPERGEOMETRIC_LIMIT:
        raise ValueError(
            "non-deterministic draw requires total population < 10**9; "
            "define smaller, genuinely disjoint population strata"
        )

    sampled = rng.multivariate_hypergeometric(
        [counts[key] for key in positive_keys], size, method="marginals"
    )
    for key, count in zip(positive_keys, sampled):
        result[key] = int(count)
    return result
