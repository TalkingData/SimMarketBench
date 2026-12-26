"""Depletion and repeat orders for one consumable SKU, on the existing demand population.

R stores the period when usable stock runs out, refill ordinal, taste stratum,
return retries and whether this need has already shopped.
RP preserves that need while its order is pending. RS holds a delivered, sealed
pack until the return request date. All clocks run in shopping periods.
"""
from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from json import dumps
from math import exp

from . import demand_cohorts
from .channel_demand import _listings, _shop, final_channel_attempts, route_intents
from .demand import ELIGIBLE, _count, _groups, _move, _name
from .sampling import draw, stream


@dataclass(frozen=True)
class RepeatPurchase:
    sku: str
    pack_periods: int
    initial_due: Mapping  # (audience, layer) -> opening when existing supply runs out
    advance_window: int = 0

    def __post_init__(self):
        _name(self.sku, "repeat purchase SKU")
        if not _count(self.pack_periods, "periods per pack"):
            raise ValueError("a pack must supply at least one period")
        _count(self.advance_window, "advance purchase window")
        if not isinstance(self.initial_due, Mapping):
            raise ValueError("initial depletion dates must be a layer mapping")
        for due in self.initial_due.values():
            _count(due, "initial depletion date")


# Each stratum retains one willingness-to-pay quantile for a whole need. A
# one-person layer is exact. Larger layers use at most 32 taste strata to keep
# population size independent of state size.
_TASTE_STRATA = 32


def initialize(joint, config):
    if not isinstance(config, RepeatPurchase) or joint.keys() != config.initial_due.keys():
        raise ValueError("repeat purchase needs an opening depletion date for each layer")
    flows = {layer: {} for layer in joint}
    for layer, stages in demand_cohorts.by_layer(joint).items():
        if set(stages) - {ELIGIBLE}:
            raise ValueError("repeat purchase requires a fresh initial demand population")
        counts = stages.get(ELIGIBLE, (0, 0, 0))
        size = sum(counts)
        bands = min(size, _TASTE_STRATA)
        remaining = dict(enumerate(counts))
        for band in range(bands):
            number = size // bands + (band < size % bands)
            picked = draw(remaining, number, stream(0, "repeat-initial-band", *layer, band))
            stage = ("R", config.initial_due[layer], 1, band, 0, 0)
            for m, n in picked.items():
                _move(flows, layer, ELIGIBLE, stage, m, n)
                remaining[m] -= n
    return demand_cohorts.apply_flows(joint, flows, seed=0, period=0)


def _kept(period, stage, config):
    _, due, cycle, band = stage[:4]
    return ("R", max(period, due) + config.pack_periods, cycle + 1, band, 0, 0)


def _resolve_sealed(joint, config, period, requested, seed):
    returns = Counter()
    for event in requested:
        returns[event["order_id"], event["signed_period"]] += event["units"]
    flows = {layer: {} for layer in joint}
    opened = sent_back = 0
    for layer, stages in demand_cohorts.by_layer(joint).items():
        for stage, counts in stages.items():
            if stage[0] != "RS" or stage[7] != period:
                continue
            oid, signed = stage[5:7]
            number = returns.pop((oid, signed), 0)
            returned = draw(dict(enumerate(counts)), number, stream(seed, "repeat-return", period, oid))
            previous = ("R", *stage[1:4], stage[4] + 1, 1)
            for m, n in enumerate(counts):
                _move(flows, layer, stage, previous, m, returned[m])
                _move(flows, layer, stage, _kept(period, stage, config), m, n - returned[m])
            opened += sum(counts) - number
            sent_back += number
    if returns:
        raise ValueError("return request lacks the original signed household pack")
    if opened or sent_back:
        joint = demand_cohorts.apply_flows(joint, flows, seed=seed, period=period)
    return joint, opened, sent_back


@dataclass
class _Prepared:
    seed: int
    period: int
    intents: tuple
    batches: dict
    pending: dict
    flows: dict
    reports: dict
    opportunities: list
    opened: int
    returned: int
    alternatives: dict


def _buys(seed, layer, cycle, band, bands, utility, outside):
    # Randomly rotate strata each cycle. The same need has the same taste
    # under every quote, coupon timing and failed shopping attempt.
    rng = stream(seed, "repeat-taste", *layer, cycle)
    rank = (band + int(rng.integers(bands))) % bands
    quantile = (rank + stream(seed, "repeat-quantile", *layer, cycle, band).random()) / bands
    if utility >= 0:
        chance = 1 / (1 + outside * exp(-utility))
    else:
        weight = exp(utility)
        chance = weight / (weight + outside)
    return quantile < chance


def prepare(joint, *, config, seed, period, quotes, rules, accounts, tracked_brand, requested_returns=()):
    joint, opened, returned = _resolve_sealed(joint, config, period, requested_returns, seed)
    states = demand_cohorts.by_layer(joint)
    listings = _listings(quotes, period)
    if any(q.sku != config.sku for q in listings):
        raise ValueError("repeat purchase quotes must name the configured consumable SKU")
    rules = _groups(states, rules)
    intents, batches, pending, reports, opportunities = [], {}, {}, {}, []
    alternatives = {}
    flows = {layer: {} for layer in states}
    for layer, stages in sorted(states.items()):
        rule = rules[layer]
        if rule.shelf is not None:
            raise ValueError("repeat purchase models a single replenishment SKU and cannot use a competitive shelf")
        population = sum(sum(counts) for counts in stages.values())
        bands = min(population, _TASTE_STRATA)
        event = dict(eligible=0, new=0, carried=0, considered=0, wait=0, exit=0,
                     expired=0, open_end=0, pending_start=0, pending_end=0)
        for field in ("intents", "accepted", "fulfilled", "rejected", "cancelled"):
            event[field] = {config.sku: 0}
        reports[layer] = event
        menus = {}
        for early in (False, True):
            visible = [q for q in listings if not early or q.coupon_value]
            catalog, selected = _shop(layer, visible, rule, period)
            if selected:
                offer = catalog[config.sku]
                menus[early] = (selected[config.sku], offer.fit - rule.price_sensitivity * offer.price)
        for stage, counts in sorted(stages.items()):
            kind, due, cycle, band, attempt = stage[:5]
            if kind == "RS":
                continue
            if kind == "RP":
                pending[stage[5]] = layer, stage, counts
                event["pending_start"] += sum(counts)
                continue
            if kind != "R":
                raise ValueError("unexpected repeat purchase stage")
            early = period < due
            if early and (due - period > config.advance_window or early not in menus):
                continue
            event["eligible"] += sum(counts)
            for m, number in enumerate(counts):
                if not number:
                    continue
                rng = stream(seed, "repeat-visit", period, *layer, due, cycle, band, attempt, m)
                active = int(rng.binomial(number, rule.trigger_probability))
                if not active:
                    continue
                event["carried" if stage[5] else "new"] += active
                seen = orders = 0
                if early in menus:
                    routes, utility = menus[early]
                    discovery = 1. if routes[0][0].brand != tracked_brand else (
                        rule.recall[m] + (1 - rule.recall[m]) * rule.shelf_discovery)
                    seen = int(rng.binomial(active, discovery))
                    if seen and _buys(seed, layer, cycle, band, bands, utility, rule.wait_weight + rule.exit_weight):
                        orders = seen
                        origin = (f"repeat-{band}-{attempt}-{stage[5]}", due, cycle)
                        paired_key = dumps([*layer, cycle, attempt]) if population == 1 else None
                        for quote, intent in route_intents(
                                routes, rule, units=orders, seed=seed, period=period, layer=layer,
                                source=origin, memory=m, buyer=accounts[layer], alternatives=alternatives,
                                after_sales_key=paired_key):
                            intents.append(intent)
                            policy = quote.return_policy
                            lag = policy.request_lag if policy and policy.probability else 0
                            batches[intent.id] = dict(layer=layer, source=stage, memory=m, sku=config.sku,
                                                      due=due, cycle=cycle, quote_id=quote.id, order_id=intent.id,
                                                      requested=intent.units, buyer=accounts[layer], request_lag=lag)
                        event["intents"][config.sku] += orders
                event["considered"] += seen
                outside = rule.wait_weight + rule.exit_weight
                wait = int(rng.binomial(active - orders, rule.wait_weight / outside))
                exits = active - orders - wait
                event["wait"] += wait
                event["exit"] += exits
                if not stage[5]:
                    _move(flows, layer, stage, (*stage[:5], 1), m, active - orders)
                opportunities.append(dict(layer=layer, source=stage, due=due, cycle=cycle,
                                          memory=m, active=active, considered=seen, wait=wait, exit=exits))
    return joint, _Prepared(seed, period, tuple(intents), batches, pending, flows, reports,
                            opportunities, opened, returned, alternatives)


def settle(joint, prepared, trade, config):
    period = prepared.period
    batches, rows = final_channel_attempts(prepared, trade["orders"])
    if rows.keys() != batches.keys() | prepared.pending.keys():
        raise ValueError("repeat purchase receipts must match the new and pending orders")
    flows = deepcopy(prepared.flows)
    reports = deepcopy(prepared.reports)
    signed_batches, intent_batches = [], []
    opened = prepared.opened
    for oid, row in rows.items():
        if oid in batches:
            batch = batches[oid]
            layer, stage, lag = batch["layer"], batch["source"], batch["request_lag"]
            counts = {batch["memory"]: row["requested"]}
            if (row["requested"] != batch["requested"] or row["quote_id"] != batch["quote_id"]
                    or row["buyer"] != batch["buyer"]):
                raise ValueError("repeat order does not match purchase intent")
            intent_batches.append(dict(batch, **{key: row[key] for key in
                                       ("accepted", "rejected", "cancelled", "delivered", "pending")}))
        else:
            layer, stage, triple = prepared.pending[oid]
            counts = dict(enumerate(triple))
            lag = stage[6]
        delivered, waiting = row["delivered"], row["pending"]
        lost = row["cancelled"] + row["rejected"]
        if sum(counts.values()) != delivered + waiting + lost or row["sku"] != config.sku:
            raise ValueError("repeat purchase quantities failed to reconcile")
        due, cycle, band, attempt = stage[1:5]
        if delivered:
            signed_batches.append(dict(layer=layer, cycle=cycle, due=due, order_id=oid, signed_period=period,
                                       units=delivered, early=period < due))
        signed_stage = (("RS", due, cycle, band, attempt, oid, period, period + lag)
                        if lag else _kept(period, stage, config))
        remaining = counts.copy()
        for label, units, dest in (("signed", delivered, signed_stage),
                                   ("pending", waiting, ("RP", due, cycle, band, attempt, oid, lag)),
                                   ("retry", lost, ("R", due, cycle, band, attempt, 1))):
            chosen = draw(remaining, units, stream(prepared.seed, "repeat-fill", oid, period, label))
            for m, n in chosen.items():
                _move(flows, layer, stage, dest, m, n)
                remaining[m] -= n
        if not lag:
            opened += delivered
        event = reports[layer]
        event["pending_end"] += waiting
        for key in ("accepted", "rejected", "cancelled"):
            event[key][config.sku] += row[key]
        event["fulfilled"][config.sku] += delivered
    joint = demand_cohorts.apply_flows(joint, flows, seed=prepared.seed, period=period)
    pantry = consumed = sealed = 0
    for stages in demand_cohorts.by_layer(joint).values():
        for stage, counts in stages.items():
            n = sum(counts)
            consumed += n * (stage[1] > period)
            pantry += n * max(0, stage[1] - (period + 1))
            if stage[0] == "RS":
                sealed += n
    repeat = dict(signed_batches=signed_batches, opened_packs=opened, returned_packs=prepared.returned,
                  consumed_periods=consumed, pantry_periods=pantry, sealed_packs=sealed)
    return joint, dict(period=period, layers=reports, opportunity_batches=prepared.opportunities,
                       intent_batches=intent_batches, repeat_purchase=repeat)
