"""Finite purchase opportunities, memory-based consideration, choice and fulfillment.

All population states are counts, stratified by (audience, layer), demand stage,
and the tracked brand's three memory states (unknown, weak, strong). A call is
one purchase decision period. No input state or receipt is mutated.
"""
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from math import exp, expm1, isfinite, log
from numbers import Integral, Real
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .shelf import ShelfCompetition

from .sampling import apportion, draw, stream


ELIGIBLE = ("E", -1, -1)
HELD = ("H", -1, -1)
# Transient within a shopping slot when incidence is drawn before search advertising.
INACTIVE_THIS_PERIOD = ("I", -1, -1)


def _number(value, label, *, nonnegative=False):
    if (isinstance(value, bool) or not isinstance(value, Real)
            or not isfinite(value) or (nonnegative and value < 0)):
        raise ValueError(f"invalid {label}")
    return float(value)


def _count(value, label):
    if isinstance(value, bool) or not isinstance(value, Integral) or value < 0:
        raise ValueError(f"{label} must be a nonnegative integer")
    return int(value)


def _name(value, label):
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a nonempty string")


def opportunity_probability(daily_hazard, elapsed_days):
    """Probability that an eligible unit opens one opportunity in this interval."""
    rate = _number(daily_hazard, "daily hazard", nonnegative=True)
    days = _number(elapsed_days, "elapsed days", nonnegative=True)
    return -expm1(-rate * days)


@dataclass(frozen=True)
class Offer:
    sku: str  # stable economic product identifier, shared by duplicate listings
    brand: str
    price: float
    fit: float = 0.0

    def __post_init__(self):
        _name(self.sku, "sku")
        _name(self.brand, "brand")
        _number(self.price, "price", nonnegative=True)
        _number(self.fit, "fit")


@dataclass(frozen=True)
class DemandRules:
    trigger_probability: float = 1.0
    lifetime: int = 2  # number of decision periods, including the opening period
    shelf_discovery: float = 0.0  # fallback discovery model when no competitive shelf is configured
    recall: tuple = (0.0, 0.5, 0.9)
    wait_weight: float = 1.0
    exit_weight: float = 1.0
    price_sensitivity: float = 0.0
    max_price: float | None = None
    delivery_sensitivity: float = 0.0  # disutility per period until promised receipt
    channel_choice_scale: float = 0.0  # zero selects the best storefront, positive uses a conditional logit
    stockout_retry_probability: float = 0.0  # one alternate storefront after a physical rejection
    shelf: "ShelfCompetition | None" = None  # channel visits and organic shelf competition

    def __post_init__(self):
        if self.shelf is not None:
            from .shelf import ShelfCompetition
            if not isinstance(self.shelf, ShelfCompetition):
                raise ValueError("shelf must be a ShelfCompetition definition")
        for probability in (self.trigger_probability, self.shelf_discovery,
                            self.stockout_retry_probability, *self.recall):
            if not 0 <= _number(probability, "probability") <= 1:
                raise ValueError("demand probabilities must be in [0,1]")
        if len(self.recall) != 3 or not 0 == self.recall[0] <= self.recall[1] <= self.recall[2]:
            raise ValueError("recall requires 0 = unknown <= weak <= strong")
        if not _count(self.lifetime, "lifetime"):
            raise ValueError("lifetime must include at least the opening period")
        _number(self.wait_weight, "wait weight", nonnegative=True)
        if _number(self.exit_weight, "exit weight") <= 0:
            raise ValueError("exit weight must be positive")
        _number(self.price_sensitivity, "price sensitivity", nonnegative=True)
        _number(self.delivery_sensitivity, "delivery sensitivity", nonnegative=True)
        _number(self.channel_choice_scale, "channel choice scale", nonnegative=True)
        if self.max_price is not None:
            _number(self.max_price, "max price", nonnegative=True)


@dataclass(frozen=True)
class DemandPeriod:
    offers: tuple
    rules: DemandRules | Mapping
    fulfillment_limits: Mapping | None = None


def _catalog(offers):
    catalog = {}
    for offer in offers:
        if not isinstance(offer, Offer):
            raise ValueError("offers must contain Offer instances")
        if offer.sku in catalog and catalog[offer.sku] != offer:
            raise ValueError(f"conflicting terms for sku {offer.sku}")
        catalog[offer.sku] = offer
    return dict(sorted(catalog.items()))


def _choices(offers, rules, can_wait, size, rng):
    """Allocate the cohort in one multinomial draw over goods, wait and exit."""
    labels = [("exit", "")]
    utilities = [log(rules.exit_weight)]
    if can_wait and rules.wait_weight:
        labels.append(("wait", ""))
        utilities.append(log(rules.wait_weight))
    for offer in offers:
        labels.append(("buy", offer.sku))
        utilities.append(offer.fit - rules.price_sensitivity * offer.price)
    peak = max(utilities)
    weights = [exp(value - peak) for value in utilities]
    total = sum(weights)
    counts = rng.multinomial(size, [weight / total for weight in weights])
    return [(label, int(n)) for label, n in zip(labels, counts) if n]


def _groups(states, rules):
    if isinstance(rules, DemandRules):
        return dict.fromkeys(states, rules)
    if not isinstance(rules, Mapping) or rules.keys() != states.keys():
        raise ValueError("demand rules must cover precisely the population layers")
    if any(not isinstance(rule, DemandRules) for rule in rules.values()):
        raise ValueError("each layer requires DemandRules")
    return rules


def _validate_stage(stage, period):
    if stage in (ELIGIBLE, HELD):
        return
    if not isinstance(stage, tuple) or len(stage) != 3 or stage[0] != "O":
        raise ValueError("invalid demand stage")
    born, deadline = stage[1:]
    if (isinstance(born, bool) or not isinstance(born, Integral)
            or not born <= period <= _count(deadline, "deadline")):
        raise ValueError("open opportunity outside its validity window")


def _move(flows, layer, origin, destination, memory, count):
    if count:
        triple = flows[layer].setdefault((origin, destination), [0, 0, 0])
        triple[memory] += count


def _finish_flows(flows, reports):
    for layer, movements in flows.items():
        flows[layer] = {key: tuple(counts) for key, counts in movements.items()}
        reports[layer]["open_end"] = sum(sum(counts) for (_, dst), counts in movements.items()
                                         if dst[0] == "O")


def _form_choices(states, *, seed, period, tracked_brand, catalogs, rules, shelf_menus=None):
    """Form choices and intent batches before any physical or financial settlement."""
    by_group = _groups(states, rules)
    flows = {layer: {} for layer in states}
    reports = {}
    opportunity_batches = []
    pending = defaultdict(Counter)

    for layer, stages in sorted(states.items()):
        if not isinstance(layer, tuple) or len(layer) != 2:
            raise ValueError("demand layer must be an (audience, layer) pair")
        for name in layer:
            _name(name, "layer identifier")
        rule = by_group[layer]
        catalog = catalogs[layer]
        affordable = [offer for offer in catalog.values()
                      if rule.max_price is None or offer.price <= rule.max_price]
        rivals = [offer for offer in affordable if offer.brand != tracked_brand]
        has_brand = len(affordable) > len(rivals)
        event = dict(eligible=0, new=0, carried=0, considered=0, wait=0, exit=0,
                     expired=0, open_end=0)
        if rule.shelf is not None:
            from .shelf import shelf_choices, shelf_ledger
            if shelf_menus is None:
                raise ValueError("shelf competition requires channel quotes")
            brands = sorted({o.brand for o in catalog.values()} | set(rule.shelf.brand_recall)
                            | set(rule.shelf.brand_trust) | {tracked_brand})
            event["shelf"] = shelf_ledger(rule.shelf, brands)
        for field in ("intents", "fulfilled", "rejected"):
            event[field] = dict.fromkeys(catalog, 0)
        reports[layer] = event
        for origin, counts in sorted(stages.items()):
            if origin == INACTIVE_THIS_PERIOD:
                event["eligible"] += sum(counts)
                for m, n in enumerate(counts):
                    _move(flows, layer, origin, ELIGIBLE, m, n)
                continue
            _validate_stage(origin, period)
            if len(counts) != 3:
                raise ValueError("each demand stage requires (unknown, weak, strong)")
            counts = tuple(_count(n, "population") for n in counts)
            if origin == HELD:
                for m, n in enumerate(counts):
                    _move(flows, layer, origin, HELD, m, n)
                continue
            path = ("demand-v1", period, *layer, *origin)
            if origin == ELIGIBLE:
                event["eligible"] += sum(counts)
                activated = int(stream(seed, *path, "trigger").binomial(
                    sum(counts), rule.trigger_probability))
                active = draw(dict(enumerate(counts)), activated, stream(seed, *path, "incidence"))
                event["new"] += activated
                opened = ("O", period, period + int(rule.lifetime) - 1)
                for m, n in enumerate(counts):
                    _move(flows, layer, origin, ELIGIBLE, m, n - active[m])
            else:
                active = dict(enumerate(counts))
                opened = origin
                event["carried"] += sum(counts)
            for m, number in active.items():
                if not number:
                    continue
                can_wait = period < opened[2]
                if rule.shelf is not None:
                    considered, choices = shelf_choices(
                        rule, shelf_menus[layer], number, seed=seed, path=(*path, m),
                        tracked_brand=tracked_brand, memory=m, can_wait=can_wait, ledger=event["shelf"])
                else:
                    recall = rule.recall[m]
                    discovery = recall + (1 - recall) * rule.shelf_discovery
                    considered = int(stream(seed, *path, m, "discovery").binomial(
                        number, discovery)) if has_brand else 0
                    choices = Counter()
                    for seen, n, options in ((0, number - considered, rivals), (1, considered, affordable)):
                        if n:
                            for (action, sku), amount in _choices(options, rule, can_wait, n,
                                    stream(seed, *path, m, seen, "choice")):
                                choices[action, sku, ""] += amount
                event["considered"] += considered
                batch = dict(layer=layer, source=origin, opportunity=opened, memory=m,
                             active=number, considered=considered, wait=0, exit=0)
                opportunity_batches.append(batch)
                for (action, sku, channel), amount in choices.items():
                    if action == "buy":
                        pending[sku, channel][layer, origin, opened, m] += amount
                        event["intents"][sku] += amount
                    else:
                        event[action] += amount
                        batch[action] += amount
                        _move(flows, layer, origin, opened if action == "wait" else ELIGIBLE, m, amount)

    return flows, reports, opportunity_batches, pending


def advance_demand(states, *, seed, period, tracked_brand, offers, rules,
                   fulfillment_limits=None):
    """Return same-memory source -> destination counts and the period ledger.

    Each layer maps ELIGIBLE, HELD and/or ('O', birth, deadline) to (U,W,S).
    Receipts are synchronous. A supplied limit per SKU is shared across all
    layers and prorated across intent batches. None delivers all intents.
    """
    period = _count(period, "period")
    seed = _count(seed, "seed")
    _name(tracked_brand, "tracked brand")
    catalog = _catalog(offers)
    if fulfillment_limits is not None:
        if not isinstance(fulfillment_limits, Mapping) or fulfillment_limits.keys() != catalog.keys():
            raise ValueError("fulfillment limits must have one entry per SKU")
        for limit in fulfillment_limits.values():
            _count(limit, "fulfillment limit")
    flows, reports, opportunity_batches, pending = _form_choices(
        states, seed=seed, period=period, tracked_brand=tracked_brand,
        catalogs=dict.fromkeys(states, catalog), rules=rules)

    batches = []
    for (sku, _), requests in sorted(pending.items()):
        capacity = sum(requests.values()) if fulfillment_limits is None else fulfillment_limits[sku]
        filled = apportion(requests, capacity, stream(seed, "demand-v1", period, "fulfill", sku))
        for key, requested in sorted(requests.items()):
            layer, origin, opened, m = key
            delivered = filled[key]
            rejected = requested - delivered
            event = reports[layer]
            event["fulfilled"][sku] += delivered
            event["rejected"][sku] += rejected
            _move(flows, layer, origin, HELD, m, delivered)
            if period == opened[2]:
                event["expired"] += rejected
                _move(flows, layer, origin, ELIGIBLE, m, rejected)
            else:
                _move(flows, layer, origin, opened, m, rejected)
            batches.append(dict(layer=layer, source=origin, opportunity=opened, memory=m,
                                sku=sku, requested=requested, delivered=delivered, rejected=rejected))
    _finish_flows(flows, reports)
    return flows, dict(period=period, layers=reports, opportunity_batches=opportunity_batches,
                       intent_batches=batches)
