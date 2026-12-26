"""Media delivery and billing for a single inventory pool."""
from collections import defaultdict

from .auction import clear_bid_pool
from .sampling import apportion, draw, stream


def _select_inventory(pool, capacity, sold, source, seed):
    """Select the pool's sold layer mix before distributing it across advertisers."""
    priority = dict.fromkeys(capacity, 0)
    for layer, limit in pool.priority_limits.items():
        # Given the realized capacity, available slots are a uniform subset of
        # this layer's slots, including its priority and ordinary inventory.
        total = pool.layers[layer][0]
        if capacity[layer] == total:
            priority[layer] = limit
        elif limit == total:
            priority[layer] = capacity[layer]
        elif limit and capacity[layer]:
            rng = stream(seed, *source, "priority-available", layer)
            priority[layer] = int(rng.hypergeometric(limit, total - limit, capacity[layer]))

    priority_size = sum(priority.values())
    if sold <= priority_size:
        return draw(priority, sold, stream(seed, *source, "priority-sold"))
    regular = {layer: count - priority[layer] for layer, count in capacity.items()}
    extra = draw(regular, sold - priority_size, stream(seed, *source, "regular-sold"))
    return {layer: count + extra[layer] for layer, count in priority.items()}


def allocate_pool(slot_id, pool, requests, *, seed, availability=1., search=None,
                  bids=None, units_per_lot=1):
    """Allocate requests and return deliveries, billing rows and the pool audit.

    Fixed-price requests arrive with funds reserved per requested unit. For a
    bid pool, pass each actor's (maximum lot price, budget) in tie-break order.
    pool.price is the common clearing price per lot. Bids commit only the
    actual charge at clearing, rounded once per actor.
    """
    deliveries, rows = {}, []
    search_by_layer = {}
    group, channel, price = pool.audience, pool.channel, pool.price
    source = (slot_id, group, channel)
    capacity = {}
    for layer, (limit, prob) in sorted(pool.layers.items()):
        prob *= availability
        capacity[layer] = limit if prob == 1 else int(
            stream(seed, *source, "capacity", layer).binomial(limit, prob))
        if search is not None:
            physical = capacity[layer]
            capacity[layer] = min(physical, search[layer]["queries"])
            search_by_layer[layer] = dict(search[layer], physical_capacity=physical,
                                          capacity=capacity[layer], delivered=0)
    available = sum(capacity.values())
    per_actor = defaultdict(dict)
    for (actor, brand, creative), demand in requests.items():
        per_actor[actor][brand, creative] = demand
    totals = {actor: sum(contents.values()) for actor, contents in per_actor.items()}
    if bids is None:
        if units_per_lot != 1:
            raise ValueError("fixed-price requests use per-unit prices")
        sold = min(available, sum(totals.values()))
        shares = apportion(totals, sold, stream(seed, *source, "actors"))
    else:
        if bids.keys() != totals.keys():
            raise ValueError("bids must match the actors submitting requests")
        awards = clear_bid_pool(available, price, list(bids.values()), units_per_lot=units_per_lot,
                                quantity_limits=[totals[actor] for actor in bids])
        shares = {actor: units for actor, (units, _) in zip(bids, awards)}
        charges = {actor: charge for actor, (_, charge) in zip(bids, awards)}
        sold = sum(shares.values())
    if pool.priority_limits and any(pool.priority_limits.values()) and 0 < sold < available:
        capacity = _select_inventory(pool, capacity, sold, source, seed)
    for actor, amount in sorted(shares.items()):
        contents = per_actor[actor]
        assigned = apportion(contents, amount, stream(seed, *source, "contents", actor))
        allocated_units = posted = 0
        for (brand, creative), x in sorted(assigned.items()):
            chosen = draw(capacity, x, stream(seed, *source, "layers", actor, brand, creative))
            for layer, k in chosen.items():
                if k:
                    deliveries[group, layer, channel, actor, brand, creative, pool.duration] = k
                    capacity[layer] -= k
                    if search is not None:
                        search_by_layer[layer]["delivered"] += k
            if bids is None:
                reserved = price * contents[brand, creative]
                paid = price * x
            else:
                # Split the single charge across creatives in proportion to delivered units.
                allocated_units += x
                accrued = charges[actor] * allocated_units // amount if amount else 0
                paid = reserved = accrued - posted
                posted = accrued
            rows.append(dict(slot=slot_id, audience=group, channel=channel,
                             actor=actor, provider=pool.provider, brand=brand, creative=creative,
                             reserved=reserved, delivered=x, paid=paid, released=reserved-paid))
    audit = dict(slot=slot_id, audience=group, channel=channel, capacity=available,
                 delivered=sold, idle=available-sold)
    if search is not None:
        audit["search_by_layer"] = search_by_layer
    return deliveries, rows, audit
