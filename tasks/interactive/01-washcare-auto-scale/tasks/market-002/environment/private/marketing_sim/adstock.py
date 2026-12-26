"""Carry advertising effects forward in groups with continuous exposure levels."""
from math import isfinite

import numpy as np


class Adstock:
    """Each period retains a fixed fraction of each group's accumulated exposure."""

    def __init__(self, values, retention):
        if (not isinstance(values, np.ndarray) or values.ndim != 1 or values.dtype.kind != "f"
                or not values.flags.writeable or not np.all(np.isfinite(values)) or np.any(values < 0)):
            raise ValueError("expected a writable vector of nonnegative finite exposure levels")
        if not isfinite(retention) or not 0 <= retention <= 1:
            raise ValueError("retention must be between zero and one")
        self.values = values
        self.retention = retention

    def add(self, exposure, *, group=None):
        delta = np.asarray(exposure)
        if group is not None and (type(group) is not int or not 0 <= group < len(self.values)):
            raise ValueError("unknown exposure group")
        shape = self.values.shape if group is None else ()
        if (delta.shape != shape or delta.dtype.kind not in "iuf"
                or not np.all(np.isfinite(delta)) or np.any(delta < 0)):
            raise ValueError("expected nonnegative finite exposure for the selected groups")
        levels = self.values if group is None else self.values[group:group + 1]
        with np.errstate(over="ignore"):
            total = (levels + delta).astype(levels.dtype, copy=False)
        if not np.all(np.isfinite(total)):
            raise ValueError("accumulated exposure exceeds the representable range")
        levels[:] = total

    def decay(self):
        self.values *= self.retention
