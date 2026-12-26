"""One category query per active purchase opportunity and shopping period."""
from collections import defaultdict
from dataclasses import replace
from math import fsum

from . import demand_cohorts
from .demand import ELIGIBLE, INACTIVE_THIS_PERIOD, _groups, _move
from .sampling import draw, stream


def search_pools(slot):
    """Platform probabilities are exclusive within each audience layer."""
    layers = defaultdict(dict)
    for pool in slot.pools:
        if pool.search_probability is not None:
            for layer in pool.layers:
                layers[pool.audience, layer][pool.channel] = pool.search_probability
    for probabilities in layers.values():
        if fsum(probabilities.values()) > 1:
            raise ValueError("search probabilities across platforms must sum to at most one per layer")
    return dict(layers)


def prepare_search(joint, rules, platforms, *, period, seed, repeat_purchase):
    """Draw incidence before ads, then route the actual opportunity population to platforms.

    For ordinary purchases, untriggered eligible people are temporarily parked.
    The remaining eligible people all shop after delivery, with their updated memories.
    For repeat purchases, a due, uncommitted household can search before deciding
    whether to visit a shop. Coupon-driven early visits are handled by retail choice.
    """
    states = demand_cohorts.by_layer(joint)
    by_layer = dict(_groups(states, rules))
    flows = {layer: {} for layer in platforms}
    inventory = defaultdict(dict)
    for layer, probabilities in sorted(platforms.items()):
        stages = states[layer]
        if repeat_purchase:
            active_stages = {stage: counts for stage, counts in stages.items()
                             if stage[0] == "R" and stage[1] <= period}
        else:
            counts = stages.get(ELIGIBLE, (0, 0, 0))
            path = ("demand-v1", period, *layer, *ELIGIBLE)
            rule = by_layer[layer]
            new = int(stream(seed, *path, "trigger").binomial(sum(counts), rule.trigger_probability))
            activated = draw(dict(enumerate(counts)), new, stream(seed, *path, "incidence"))
            for m, n in enumerate(counts):
                _move(flows, layer, ELIGIBLE, INACTIVE_THIS_PERIOD, m, n - activated[m])
            by_layer[layer] = replace(rule, trigger_probability=1.)
            active_stages = {stage: counts for stage, counts in stages.items() if stage[0] == "O"}
            active_stages[ELIGIBLE] = tuple(activated[m] for m in range(3))
        remaining = {(stage, m): n for stage, counts in active_stages.items()
                     for m, n in enumerate(counts) if n}
        active = sum(remaining.values())
        channels = sorted(probabilities)
        weights = [probabilities[name] for name in channels]
        # The last outcome represents an opportunity with no platform search.
        queries = stream(seed, "category-search", period, *layer).multinomial(
            active, weights + [1. - fsum(weights)])
        for channel, count in zip(channels, queries):
            # Assign the actual searchers before seeing bids. Their stage labels
            # travel with them through forgetting, ordinary media, and search ads.
            selected = draw(remaining, int(count), stream(seed, "query-people", period, *layer, channel))
            for (stage, m), n in selected.items():
                _move(flows, layer, stage, ("Q", channel, *stage), m, n)
                remaining[stage, m] -= n
            inventory[layer[0], channel][layer[1]] = dict(opportunities=active, queries=int(count))
    if any(flows.values()):
        joint = demand_cohorts.apply_flows(joint, flows, seed=seed, period=period)
    return joint, by_layer, dict(inventory)


def finish_search(joint, layers):
    """Remove query labels from this slot's newly produced joint population."""
    for layer in layers:
        for stages in joint[layer].values():
            for stage in tuple(stages):
                if stage[0] == "Q":
                    stages[stage[2:]] += stages.pop(stage)
