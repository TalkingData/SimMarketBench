"""Delivery and memory for campaigns that follow the same individual buyers over time."""
import numpy as np


def _index(value):
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


class ContactHistory:
    """Keep individual recall, exposure frequency and the last contact by source and topic.

    The supplied arrays belong to one advertiser. Negative dates represent an unseen
    source or topic. Buyer IDs refer to the same population throughout the episode.
    """

    def __init__(self, strength, frequency, source_days, topic_days):
        if (strength.ndim != 1 or frequency.shape != strength.shape
                or source_days.ndim != 2 or topic_days.ndim != 2
                or source_days.shape[1] != len(strength) or topic_days.shape[1] != len(strength)
                or strength.dtype.kind != "f" or frequency.dtype.kind not in "iu"
                or source_days.dtype.kind != "i" or topic_days.dtype.kind != "i"
                or not all(a.flags.writeable for a in (strength, frequency, source_days, topic_days))):
            raise ValueError("contact history requires matching buyer columns")
        self.strength, self.frequency = strength, frequency
        self.source_days, self.topic_days = source_days, topic_days

    def decay(self, retention):
        if not 0 <= retention <= 1:
            raise ValueError("retention must be between zero and one")
        self.strength *= retention

    def audience(self, probabilities, rng):
        p = np.asarray(probabilities)
        if p.shape != self.strength.shape or not np.all((p >= 0) & (p <= 1)):
            raise ValueError("each buyer needs a delivery probability between zero and one")
        return np.flatnonzero(rng.random(len(p)) < p)

    def _buyers(self, buyers):
        ids = np.asarray(buyers)
        if ids.ndim != 1 or (ids.size and (ids.dtype.kind not in "iu"
                or ids.min() < 0 or ids.max() >= len(self.strength))):
            raise ValueError("invalid buyer identifiers")
        return ids.astype(np.intp, copy=False)

    def recent_topic(self, day, topic, buyers, *, lookback):
        if not _index(topic) or not 0 <= topic < self.topic_days.shape[0]:
            raise ValueError("invalid topic")
        dates = self.topic_days[topic, self._buyers(buyers)]
        return (dates >= 0) & (dates <= day) & (dates >= day - lookback)

    def claims(self, day, buyers, *, lookback):
        dates = self.source_days[:, self._buyers(buyers)]
        return ((dates >= 0) & (dates <= day) & (dates >= day - lookback)).sum(axis=1)

    def record(self, day, source, topic, buyers, effect, *, fatigue=0.):
        effect = np.asarray(effect)
        ids = self._buyers(buyers)
        if (not _index(day) or not 0 <= day <= min(np.iinfo(a.dtype).max for a in (self.source_days, self.topic_days))
                or not np.isfinite(fatigue) or fatigue < 0
                or effect.shape != ids.shape
                or len(np.unique(ids)) != len(ids) or not np.all(np.isfinite(effect))
                or not _index(source) or not 0 <= source < self.source_days.shape[0]
                or not _index(topic) or not 0 <= topic < self.topic_days.shape[0]
                or np.any(self.frequency[ids] == np.iinfo(self.frequency.dtype).max)):
            raise ValueError("invalid dated contact or audience")
        if fatigue:
            effect = effect / (1 + fatigue * self.frequency[ids])
        self.strength[ids] += effect
        self.frequency[ids] += 1
        self.source_days[source, ids] = day
        self.topic_days[topic, ids] = day


class VisitHistory:
    """Dated search and subsequent store visits for a stable population of buyers."""

    def __init__(self, search_days, visit_days):
        if (search_days.ndim != 1 or search_days.shape != visit_days.shape
                or any(a.dtype.kind != "i" or not a.flags.writeable for a in (search_days, visit_days))):
            raise ValueError("searches and visits require matching signed date arrays")
        self.search_days, self.visit_days = search_days, visit_days

    @staticmethod
    def _recent(dates, day, lookback):
        return (dates >= 0) & (dates >= day - lookback) & (dates < day)

    def recent_visits(self, day, *, lookback):
        return self._recent(self.visit_days, day, lookback)

    def advance(self, day, eligible, searches, visits, *, lookback):
        masks = [np.asarray(mask) for mask in (eligible, searches, visits)]
        if (not _index(day) or not 0 <= day <= min(np.iinfo(a.dtype).max for a in (self.search_days, self.visit_days))
                or not _index(lookback) or lookback < 0
                or any(m.shape != self.search_days.shape or m.dtype.kind != "b" for m in masks)):
            raise ValueError("invalid journey date or buyer masks")
        eligible, searches, visits = masks
        searching = eligible & searches
        visiting = eligible & visits & self._recent(self.search_days, day, lookback)
        self.search_days[searching] = day
        self.visit_days[visiting] = day
        return int(searching.sum()), int(visiting.sum())
