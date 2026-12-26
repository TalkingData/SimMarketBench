"""Journaled operating conditions for one market opening."""
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from json import dumps, loads
from math import isfinite
from numbers import Integral, Real

from .demand import DemandRules
from .shelf import OrganicChannel, ShelfCompetition


def _rule_value(value):
    if isinstance(value, (DemandRules, ShelfCompetition, OrganicChannel)):
        return {field.name: getattr(value, field.name) for field in fields(value)}
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, Integral):
        return int(value)
    if isinstance(value, Real):
        return float(value)
    raise ValueError("unsupported value in opening demand rule")


def _read_rule(encoded):
    """Rebuild typed demand and shelf rules from an immutable journal entry."""
    if not isinstance(encoded, str):
        raise ValueError("demand rule must be encoded as JSON")
    try:
        data = loads(encoded)
        data["recall"] = tuple(data["recall"])
        shelf = data["shelf"]
        if shelf is not None:
            shelf["channels"] = {ch: OrganicChannel(**row) for ch, row in shelf["channels"].items()}
            data["shelf"] = ShelfCompetition(**shelf)
        return DemandRules(**data)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid opening demand rule") from exc


@dataclass(frozen=True)
class PeriodTerms:
    """Absolute overrides for one opening. Existing contracts retain their terms."""
    shelf_weights: tuple[tuple[str, str, str, str, float], ...] = ()
    transfer_leads: tuple[tuple[str, int], ...] = ()
    processing_thresholds: tuple[tuple[str, str, float], ...] = ()
    demand_rules: tuple[tuple[str, str, str], ...] = ()

    @classmethod
    def from_conditions(cls, *, processing_thresholds=None, demand_rules=None):
        """Freeze brand/creative thresholds and audience/layer demand rules at submission."""
        thresholds = tuple((*key, value) for key, value in (processing_thresholds or {}).items())
        rules = []
        for (audience, layer), rule in (demand_rules or {}).items():
            if not isinstance(rule, DemandRules):
                raise ValueError("each layer requires DemandRules")
            encoded = dumps(rule, default=_rule_value, sort_keys=True, allow_nan=False, separators=(",", ":"))
            rules.append((audience, layer, encoded))
        return cls(processing_thresholds=thresholds, demand_rules=tuple(rules))

    def __post_init__(self):
        for field, size in (("shelf_weights", 5), ("transfer_leads", 2),
                            ("processing_thresholds", 3), ("demand_rules", 3)):
            rows = getattr(self, field)
            keys = set()
            if type(rows) is not tuple:
                raise ValueError(f"{field} must be an immutable tuple")
            for row in rows:
                if (type(row) is not tuple or len(row) != size
                        or any(not isinstance(key, str) or not key for key in row[:-1])):
                    raise ValueError(f"invalid identifier in {field}")
                if row[:-1] in keys:
                    raise ValueError(f"duplicate term in {field}")
                keys.add(row[:-1])
                value = row[-1]
                if field in ("shelf_weights", "processing_thresholds"):
                    if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value) or value < 0:
                        raise ValueError(f"{field} must be finite and nonnegative")
                elif field == "demand_rules":
                    _read_rule(value)
                elif type(value) is not int or value < 1:
                    raise ValueError("transfer lead must be a positive integer")
            object.__setattr__(self, field, tuple(sorted(rows)))

    def with_demand_rules(self, rules):
        updated = dict(rules)
        for audience, layer, encoded in self.demand_rules:
            if (audience, layer) not in updated:
                raise ValueError("opening demand rule requires a configured population layer")
            updated[audience, layer] = _read_rule(encoded)
        return self.with_shelf_weights(updated) if self.shelf_weights else updated

    def with_processing_thresholds(self, thresholds):
        if not self.processing_thresholds:
            return thresholds
        updated = dict(thresholds)
        for brand, creative, value in self.processing_thresholds:
            updated[brand, creative] = value
        return updated

    def with_shelf_weights(self, rules):
        """Return new layer rules without changing the underlying seasonal schedule."""
        changes = defaultdict(lambda: defaultdict(dict))
        for audience, layer, channel, sku, weight in self.shelf_weights:
            changes[audience, layer][channel][sku] = weight
        updated = dict(rules)
        for key, entries in changes.items():
            rule = rules.get(key)
            if rule is None or rule.shelf is None:
                raise ValueError("shelf terms require a configured shopping layer")
            channels = dict(rule.shelf.channels)
            for channel, weights in entries.items():
                previous = channels.get(channel)
                if previous is None or weights.keys() - previous.weights.keys():
                    raise ValueError("shelf terms require configured channels and SKUs")
                channels[channel] = replace(previous, weights={**previous.weights, **weights})
            updated[key] = replace(rule, shelf=replace(rule.shelf, channels=channels))
        return updated

    def with_transfer_leads(self, products):
        updated = dict(products or {})
        for stock, lead in self.transfer_leads:
            if stock not in updated:
                raise ValueError("transfer terms require a configured stock pool")
            updated[stock] = replace(updated[stock], transfer_lead=lead)
        return updated
