"""Aggregate shopping visits, finite organic positions, brand recall and retail choice."""
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from math import fsum

from .demand import Offer, _choices, _count, _name, _number
from .sampling import stream


def _values(values, label, *, nonnegative=False):
    if not isinstance(values, Mapping):
        raise ValueError(f"{label} must be a mapping")
    for key, value in values.items():
        _name(key, label)
        _number(value, label, nonnegative=nonnegative)


@dataclass(frozen=True)
class OrganicChannel:
    """Probability that an opportunity visits this channel, with positions per visitor."""
    visit_probability: float
    positions: int
    weights: Mapping[str, float]  # relative organic visibility by SKU; zero means unranked

    def __post_init__(self):
        if not 0 <= _number(self.visit_probability, "channel visit probability") <= 1:
            raise ValueError("channel visit probability must be in [0,1]")
        _count(self.positions, "organic positions")
        _values(self.weights, "organic weight", nonnegative=True)


@dataclass(frozen=True)
class ShelfCompetition:
    """A single layer/window with at most one channel visit per opportunity.

    All brands can be recalled without a display. The tracked brand may also be
    recalled from its live memory state. Trust and attribute fit affect choice
    only among available products actually noticed or deliberately sought.
    """
    channels: Mapping[str, OrganicChannel]
    brand_recall: Mapping[str, float] = field(default_factory=dict)
    brand_trust: Mapping[str, float] = field(default_factory=dict)
    product_attributes: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    attribute_weights: Mapping[str, float] = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.channels, Mapping):
            raise ValueError("shopping channels must be a mapping")
        for channel, config in self.channels.items():
            _name(channel, "shopping channel")
            if not isinstance(config, OrganicChannel):
                raise ValueError("shopping channels must have OrganicChannel definitions")
        if fsum(c.visit_probability for c in self.channels.values()) > 1:
            raise ValueError("shopping channel visit probabilities must sum to at most one")
        _values(self.brand_recall, "unaided brand recall", nonnegative=True)
        if any(p > 1 for p in self.brand_recall.values()):
            raise ValueError("brand recall probabilities must be in [0,1]")
        _values(self.brand_trust, "brand trust")
        _values(self.attribute_weights, "attribute preference")
        if not isinstance(self.product_attributes, Mapping):
            raise ValueError("product attributes must map SKUs to feature values")
        for sku, attrs in self.product_attributes.items():
            _name(sku, "shelf SKU")
            _values(attrs, "product attributes")


def channel_menus(routes, rule, period):
    """One eligible offer per SKU and channel. _shop has ranked and deduplicated listings."""
    config = rule.shelf
    menus = {channel: {} for channel in sorted(config.channels)}
    for sku, candidates in sorted(routes.items()):
        attributes = config.product_attributes.get(sku, {})
        product_fit = fsum(attributes.get(k, 0.) * v for k, v in config.attribute_weights.items())
        for quote, _ in candidates:
            if quote.channel not in menus or sku in menus[quote.channel]:
                continue
            fit = (quote.fit + quote.convenience - rule.delivery_sensitivity * (quote.due - period)
                   + config.brand_trust.get(quote.brand, 0.) + product_fit)
            menus[quote.channel][sku] = Offer(sku, quote.brand, quote.price, fit)
    return menus


def shelf_ledger(config, brands):
    channels = sorted(config.channels)
    return dict(no_visit=0, visits=dict.fromkeys(channels, 0), slots=dict.fromkeys(channels, 0),
                impressions=dict.fromkeys(brands, 0), considered=dict.fromkeys(brands, 0),
                intents=dict.fromkeys(brands, 0))


def _displays(menu, config, count, rng):
    """Split visitor counts by their unordered set of distinct displayed products."""
    candidates = [sku for sku in menu if config.weights.get(sku, 0) > 0]
    if config.positions >= len(candidates):
        return {frozenset(candidates): count}
    groups = {frozenset(): count}
    for _ in range(config.positions):
        following = Counter()
        for seen, visitors in groups.items():
            remaining = [sku for sku in candidates if sku not in seen]
            weights = [config.weights[sku] for sku in remaining]
            peak = max(weights)
            scaled = [w / peak for w in weights]
            total = fsum(scaled)
            for sku, n in zip(remaining, rng.multinomial(visitors, [v / total for v in scaled])):
                if n:
                    following[seen | {sku}] += int(n)
        groups = following
    return groups


def _recall_groups(displays, menu, config, tracked_brand, memory_recall, rng):
    # Knowing a brand lets the visitor seek its listed products in the visited channel.
    by_brand = {}
    for sku, offer in menu.items():
        by_brand.setdefault(offer.brand, set()).add(sku)
    groups = Counter(displays)
    for brand, products in sorted(by_brand.items()):
        recall = config.brand_recall.get(brand, 0.)
        if brand == tracked_brand:
            recall += (1 - recall) * memory_recall
        if not recall:
            continue
        following = Counter()
        for skus, n in groups.items():
            if products.issubset(skus):
                following[skus] += n
                continue
            recalled = n if recall == 1 else int(rng.binomial(n, recall))
            if recalled:
                following[skus | products] += recalled
            if n > recalled:
                following[skus] += n - recalled
        groups = following
    return groups


def shelf_choices(rule, menus, number, *, seed, path, tracked_brand, memory, can_wait, ledger):
    """Return channel-specific first choices; the ordinary trade path then allocates physical units."""
    config = rule.shelf
    channels = sorted(config.channels)
    visit_rates = [config.channels[ch].visit_probability for ch in channels]
    visibility_rng = stream(seed, "organic-shopping-v1", *path, "visits-and-displays")
    visits = visibility_rng.multinomial(number, visit_rates + [1 - fsum(visit_rates)])
    recall_rng = stream(seed, "organic-shopping-v1", *path, "recall")
    choice_rng = stream(seed, "organic-shopping-v1", *path, "choice")
    choices = Counter()
    considered = 0
    no_visit = int(visits[-1])
    ledger["no_visit"] += no_visit
    if no_visit:
        for (action, _), count in _choices((), rule, can_wait, no_visit, choice_rng):
            choices[action, "", ""] += count
    for channel, visitors in zip(channels, visits):
        if not visitors:
            continue
        ledger["visits"][channel] += int(visitors)
        menu = menus[channel]
        displays = _displays(menu, config.channels[channel], int(visitors), visibility_rng)
        for skus, n in displays.items():
            ledger["slots"][channel] += len(skus) * n
            for brand in {menu[sku].brand for sku in skus}:
                ledger["impressions"][brand] += n
        groups = _recall_groups(displays, menu, config, tracked_brand, rule.recall[memory], recall_rng)
        for skus, n in groups.items():
            offers = [menu[sku] for sku in sorted(skus)]
            for brand in {offer.brand for offer in offers}:
                ledger["considered"][brand] += n
                if brand == tracked_brand:
                    considered += n
            for (action, sku), count in _choices(offers, rule, can_wait, n, choice_rng):
                choices[action, sku, channel] += count
                if action == "buy":
                    ledger["intents"][menu[sku].brand] += count
    return considered, choices
