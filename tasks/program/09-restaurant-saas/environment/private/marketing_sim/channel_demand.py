"""Channel quotes and dated order receipts on the existing demand/memory cohorts."""
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
import hmac
from json import dumps
from math import exp

from . import demand_cohorts
from .demand import (ELIGIBLE, HELD, Offer, _count, _finish_flows, _form_choices, _groups,
                     _move, _name, _validate_stage)
from .sampling import draw, stream
from .shelf import channel_menus
from .trade import Intent, Quote


def intent_id(period, layer, source, memory, quote_id, *, seed):
    """Reproducible batch identifier scoped to the trusted world's seed."""
    key = ["marketing-sim-channel-intent-v1", int(period), *layer, source[0],
           int(source[1]), int(source[2]), int(memory), quote_id]
    payload = dumps(key, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    world_key = str(_count(seed, "seed")).encode("ascii")
    return hmac.digest(world_key, payload, "sha256").hex()


def _listings(quotes, period):
    versions, brands = {}, {}
    for quote in quotes:
        if not isinstance(quote, Quote):
            raise ValueError("channel shopping requires Quote instances")
        if quote.id in versions and versions[quote.id] != quote:
            raise ValueError("conflicting terms for the same quote version")
        if quote.sku in brands and brands[quote.sku] != quote.brand:
            raise ValueError("each SKU must belong to a single brand")
        versions[quote.id] = quote
        brands[quote.sku] = quote.brand
    return [q for q in versions.values() if q.first <= period <= q.last and period <= q.due]


def _shop(layer, listings, rule, period):
    """Count each SKU once; retain one visible quote per seller and storefront."""
    stores = defaultdict(dict)
    for q in listings:
        if q.layers is not None and layer not in q.layers:
            continue
        if rule.max_price is not None and q.price > rule.max_price:
            continue
        fit = q.fit + q.convenience - rule.delivery_sensitivity * (q.due - period)
        utility = fit - rule.price_sensitivity * q.price
        rank = (-utility, q.seller, q.channel, q.stock, q.resource, q.id)
        key = q.seller, q.channel
        if key not in stores[q.sku] or rank < stores[q.sku][key][0]:
            stores[q.sku][key] = rank, q, fit
    offers, routes = {}, {}
    for sku, options in sorted(stores.items()):
        ranked = sorted(options.values(), key=lambda option: option[0])
        _, best, fit = ranked[0]
        offers[sku] = Offer(sku, best.brand, best.price, fit)
        routes[sku] = tuple((quote, -rank[0]) for rank, quote, _ in ranked)
    return offers, routes


def _split_channels(routes, scale, units, rng):
    if len(routes) == 1 or not scale:
        return [(routes[0][0], units)]
    peak = routes[0][1]
    weights = [exp((utility - peak) / scale) for _, utility in routes]
    total = sum(weights)
    shares = rng.multinomial(units, [weight / total for weight in weights])
    return [(q, int(n)) for (q, _), n in zip(routes, shares) if n]


def route_intents(routes, rule, *, units, seed, period, layer, source, memory,
                  buyer, alternatives, after_sales_key=None):
    """Split an existing product choice. Only distinct storefronts can receive demand."""
    rng = (stream(seed, "channel-choice", period, *layer, *source, memory, routes[0][0].sku)
           if rule.channel_choice_scale and len(routes) > 1 else None)
    for quote, count in _split_channels(routes, rule.channel_choice_scale, units, rng):
        store_key = dumps([quote.sku, quote.seller, quote.channel]) if (
            rule.stockout_retry_probability or rule.channel_choice_scale) else quote.id
        oid = intent_id(period, layer, source, memory, store_key, seed=seed)
        if rule.stockout_retry_probability or rule.channel_choice_scale:
            alternatives[oid] = (routes, rule, after_sales_key)
        yield quote, Intent(oid, quote.id, buyer, count, after_sales_key=after_sales_key)


def retry_channel_orders(prepared, shortages):
    """One alternative attempt for the same people, only after a physical refusal."""
    for parent, count in sorted(shortages.items()):
        if parent not in prepared.alternatives or not count:
            continue
        batch = prepared.batches[parent]
        routes, rule, after_sales_key = prepared.alternatives[parent]
        if len(routes) < 2 or not rule.stockout_retry_probability:
            continue
        rng = stream(prepared.seed, "channel-stockout", prepared.period, parent)
        attempts = int(rng.binomial(count, rule.stockout_retry_probability))
        if not attempts:
            continue
        others = [item for item in routes if item[0].id != batch["quote_id"]]
        for quote, units in _split_channels(others, rule.channel_choice_scale, attempts, rng):
            store_key = dumps([quote.sku, quote.seller, quote.channel])
            oid = intent_id(prepared.period, batch["layer"], (parent, 0, 0),
                            batch["memory"], store_key, seed=prepared.seed)
            yield parent, Intent(oid, quote.id, batch["buyer"], units, after_sales_key=after_sales_key)


def final_channel_attempts(prepared, order_rows):
    """Partition each original cohort across its final attempts before applying receipts."""
    retries = {oid: row["retry_of"] for oid, row in order_rows.items() if "retry_of" in row}
    if not retries:
        return prepared.batches, order_rows
    batches, rows = prepared.batches.copy(), order_rows.copy()
    rerouted = Counter()
    for oid, parent in retries.items():
        row = rows[oid]
        if oid in prepared.batches or parent not in rows or parent not in prepared.alternatives:
            raise ValueError("channel retry must reference an original eligible attempt")
        original = batches[parent]
        options = prepared.alternatives[parent][0]
        quote = next((q for q, _ in options if q.id == row["quote_id"] and q.id != original["quote_id"]), None)
        if quote is None or row["buyer"] != original["buyer"] or row["sku"] != original["sku"]:
            raise ValueError("channel retry must match the original buyer, SKU and an alternate storefront")
        store_key = dumps([quote.sku, quote.seller, quote.channel])
        expected = intent_id(prepared.period, original["layer"], (parent, 0, 0), original["memory"],
                             store_key, seed=prepared.seed)
        if oid != expected:
            raise ValueError("channel retry identifier does not match the original cohort")
        followup = dict(original, quote_id=quote.id, order_id=oid, requested=row["requested"], retry_of=parent)
        if "request_lag" in followup:
            policy = quote.return_policy
            followup["request_lag"] = policy.request_lag if policy and policy.probability else 0
        batches[oid] = followup
        rerouted[parent] += row["requested"]
    for oid, count in rerouted.items():
        row = rows[oid]
        if count > row["rejected"] or row["requested"] != batches[oid]["requested"]:
            raise ValueError("channel retries exceed the original rejected cohort")
        batches[oid] = dict(batches[oid], requested=row["requested"] - count, rerouted=count)
        rows[oid] = dict(row, requested=row["requested"] - count, rejected=row["rejected"] - count)
    return batches, rows


@dataclass
class _PreparedDemand:
    period: int
    seed: int
    intents: tuple
    batches: dict
    outstanding: dict
    flows: dict
    reports: dict
    opportunities: list
    alternatives: dict


def prepare_channel_demand(joint, *, seed, period, tracked_brand, quotes, rules, accounts):
    """Select over the published quotes; outstanding orders cannot shop or reactivate."""
    period = _count(period, "period")
    seed = _count(seed, "seed")
    _name(tracked_brand, "tracked brand")
    states = demand_cohorts.by_layer(joint)
    if accounts.keys() != states.keys():
        raise ValueError("a purchasing account is required for each demand layer")
    by_group = _groups(states, rules)
    listings = _listings(quotes, period)
    catalogs, selected, outstanding, shelf_menus = {}, {}, {}, {}
    for layer, stages in states.items():
        _name(accounts[layer], "buyer's account")
        catalogs[layer], selected[layer] = _shop(layer, listings, by_group[layer], period)
        if by_group[layer].shelf is not None:
            shelf_menus[layer] = channel_menus(selected[layer], by_group[layer], period)
        for stage in list(stages):
            if not isinstance(stage, tuple) or not stage or stage[0] != "P":
                continue
            if len(stage) != 5:
                raise ValueError("pending stages need order ID, opportunity dates and SKU")
            _, order_id, birth, deadline, sku = stage
            _name(order_id, "pending order ID")
            _name(sku, "pending SKU")
            _validate_stage(("O", birth, deadline), min(period, _count(deadline, "deadline")))
            if order_id in outstanding:
                raise ValueError("pending order bound to more than one cohort")
            outstanding[order_id] = (layer, stage, stages.pop(stage))

    flows, reports, opportunities, pending = _form_choices(
        states, seed=seed, period=period, tracked_brand=tracked_brand,
        catalogs=catalogs, rules=rules, shelf_menus=shelf_menus)
    intents, batches, alternatives = [], {}, {}
    # Legacy worlds route a chosen SKU to any storefront. A shelf visit only
    # permits purchase (and a stockout retry) within the channel actually visited.
    for (sku, channel), requests in sorted(pending.items()):
        for (layer, source, opportunity, m), units in sorted(requests.items()):
            routes = selected[layer][sku]
            if channel:
                routes = tuple(item for item in routes if item[0].channel == channel)
            for quote, intent in route_intents(
                    routes, by_group[layer], units=units, seed=seed, period=period,
                    layer=layer, source=source, memory=m, buyer=accounts[layer], alternatives=alternatives):
                intents.append(intent)
                batches[intent.id] = dict(layer=layer, source=source, opportunity=opportunity,
                                          memory=m, sku=sku, quote_id=quote.id, order_id=intent.id,
                                          requested=intent.units, buyer=accounts[layer])
    return _PreparedDemand(period, seed, tuple(intents), batches, outstanding,
                           flows, reports, opportunities, alternatives)


def _return_to_choice(period, born, deadline):
    return ("O", born, deadline) if period < deadline else ELIGIBLE


def settle_channel_demand(joint, prepared, order_rows):
    """Apply this period's actual receipts to their original people, once, after choices."""
    batches, order_rows = final_channel_attempts(prepared, order_rows)
    if order_rows.keys() != batches.keys() | prepared.outstanding.keys():
        raise ValueError("trade receipts must cover exactly new intents and pending cohorts")
    period = prepared.period
    flows = deepcopy(prepared.flows)
    reports = deepcopy(prepared.reports)
    for event in reports.values():
        for field in ("accepted", "cancelled"):
            event[field] = dict.fromkeys(event["intents"], 0)
        event.update(pending_start=0, pending_end=0)
    intent_batches = []
    for order_id, row in order_rows.items():
        requested, accepted, rejected, delivered, cancelled, pending = (
            _count(row[field], field)
            for field in ("requested", "accepted", "rejected", "delivered", "cancelled", "pending"))
        if order_id in batches:
            batch = batches[order_id]
            layer, sku = batch["layer"], batch["sku"]
            source, m = batch["source"], batch["memory"]
            _, born, deadline = batch["opportunity"]
            if (row["buyer"] != batch["buyer"] or row["quote_id"] != batch["quote_id"] or row["sku"] != sku
                    or requested != batch["requested"] or requested != accepted + rejected
                    or accepted != delivered + cancelled + pending):
                raise ValueError("receipt does not reconcile to the new purchase intent")
            stage = ("P", order_id, born, deadline, sku)
            event = reports[layer]
            event["accepted"][sku] += accepted
            event["rejected"][sku] += rejected
            _move(flows, layer, source, HELD, m, delivered)
            _move(flows, layer, source, stage, m, pending)
            _move(flows, layer, source, _return_to_choice(period, born, deadline), m,
                  rejected + cancelled)
            intent_batches.append(dict(batch, accepted=accepted, rejected=rejected,
                                       delivered=delivered, cancelled=cancelled, pending=pending))
        else:
            layer, stage, counts = prepared.outstanding[order_id]
            _, _, born, deadline, sku = stage
            if (requested or accepted or rejected or row["sku"] != sku
                    or sum(counts) != delivered + cancelled + pending):
                raise ValueError("receipt does not reconcile to the outstanding cohort")
            event = reports[layer]
            event["pending_start"] += sum(counts)
            # Their memory may have changed since acceptance. Sample current states,
            # removing deliveries before drawing cancellations from the remainder.
            remaining = dict(enumerate(counts))
            for label, amount, destination in (
                    ("signed", delivered, HELD),
                    ("cancelled", cancelled, _return_to_choice(period, born, deadline))):
                parts = draw(remaining, amount,
                             stream(prepared.seed, "trade-receipts", period, order_id, label))
                for m, n in parts.items():
                    _move(flows, layer, stage, destination, m, n)
                    remaining[m] -= n
            for m, n in remaining.items():
                _move(flows, layer, stage, stage, m, n)

        # Old, withdrawn SKUs can still have deliveries and cancellations today.
        event["fulfilled"][sku] = event["fulfilled"].get(sku, 0) + delivered
        event["cancelled"][sku] = event["cancelled"].get(sku, 0) + cancelled
        event["pending_end"] += pending
        if period >= deadline:
            event["expired"] += cancelled + rejected

    _finish_flows(flows, reports)
    updated = demand_cohorts.apply_flows(joint, flows, seed=prepared.seed, period=period)
    return updated, dict(period=period, layers=reports,
                         opportunity_batches=prepared.opportunities,
                         intent_batches=sorted(intent_batches, key=lambda b: b["order_id"]))
