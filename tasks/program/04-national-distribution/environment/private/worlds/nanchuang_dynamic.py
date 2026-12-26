"""Dynamic Nanchuang scenario using the shared market primitives.

Population and public dates come from the China foundation. Regional paths,
preference amplitudes, capacity schedules and rival endowments below are explicit
synthetic scenario assumptions. They are fixed before any participant acts.
"""
from dataclasses import replace

from marketing_sim.demand import DemandPeriod
from marketing_sim.macro import BusinessCycle, ChannelPolicy, Indicator, MacroEnvironment, MarketFactor
from marketing_sim.sampling import stream
from marketing_sim.social import SocialSpread
from marketing_sim.supply import SupplyPeriod
from marketing_sim.trade_market import TradePeriod
from marketing_sim.wholesale import ReplenishmentGrant

from .china import china_base
from .nanchuang import (BRAND, CHANNEL_VERSION, COMPETITION_VERSION, CREATIVE, DYNAMIC_VERSION, FACTORY, FLEX_PRICE_VERSION, CHANNEL_RISK_VERSION, COMMITMENT_VERSION, RISK_VERSION,
                        LAYER_NAMES, OPERATING_WEEKS, RETAIL_CHANNELS, nanchuang_world)
from .nanchuang_premium import BID_WEEKS, CHANNEL, ESCROW, LEAD_WEEKS, TERM_WEEKS
from .nanchuang_regions import _allocate


DYNAMIC_CLEARING_WEEKS = 8
ACTIVE_RIVAL = "远岚电器"
REGIONAL_GROUPS = {
    "华北": ("北京", "天津", "河北", "山西", "内蒙古"),
    "东北": ("辽宁", "吉林", "黑龙江"),
    "华东": ("上海", "江苏", "浙江", "安徽", "福建", "江西", "山东"),
    "华中": ("河南", "湖北", "湖南"),
    "华南": ("广东", "广西", "海南"),
    "西南": ("重庆", "四川", "贵州", "云南", "西藏"),
    "西北": ("陕西", "甘肃", "青海", "宁夏", "新疆"),
}
PROVINCE_REGION = {p: area for area, provinces in REGIONAL_GROUPS.items() for p in provinces}
ONLINE_CHANNELS = frozenset(c.name for c in RETAIL_CHANNELS[:3])


def regional_paths(seed):
    """Private exogenous histories. Distinct mechanisms use independent named streams."""
    result = {}
    for region in REGIONAL_GROUPS:
        result[region] = {}
        for name in ("demand", "preference", "channel", "media", "supply"):
            rng = stream(seed, "nanchuang-dynamic-v1", region, name)
            child_seed = int(rng.integers(0, 2**63 - 1))
            result[region][name] = BusinessCycle.markov(
                child_seed, range(1, OPERATING_WEEKS),
                initial="weak" if rng.random() < .25 else "normal",
                stay_normal=.94, stay_weak=.86)
    return result


def _smoothed(path):
    level = float(path.state_at(0) == "weak")
    result = []
    for period in range(OPERATING_WEEKS):
        level = .65 * level + .35 * float(path.state_at(period) == "weak")
        result.append(level)
    return result


def _preferences(rule, preference, channel_shift):
    shelf = rule.shelf
    # A gradual taste movement raises quietness utility and reduces the weight
    # of price. It does not create additional purchase opportunities.
    shelf = replace(shelf, attribute_weights={
        "静音": shelf.attribute_weights["静音"] * (1 + 1.4 * preference)})
    online = {k: v for k, v in shelf.channels.items() if k in ONLINE_CHANNELS}
    offline = {k: v for k, v in shelf.channels.items() if k not in ONLINE_CHANNELS}
    online_total = sum(v.visit_probability for v in online.values())
    offline_total = sum(v.visit_probability for v in offline.values())
    # Transfer visits within the same opportunity population. The unassigned
    # no-visit probability and the sum of channel visit probabilities are fixed.
    moved = (online_total if channel_shift >= 0 else offline_total) * .45 * channel_shift if offline_total else 0.
    channels = {}
    for name, old in shelf.channels.items():
        multiplier = (1 - moved / online_total if name in online else 1 + moved / offline_total)
        channels[name] = replace(old, visit_probability=old.visit_probability * multiplier)
    shelf = replace(shelf, channels=channels)
    return replace(rule, shelf=shelf, price_sensitivity=rule.price_sensitivity * (1 - .25 * preference),
                   lifetime=3, wait_weight=.25)


def _social(slots, populations):
    routes = {}
    for region in REGIONAL_GROUPS.values():
        for province in region:
            others = [p for p in region if p != province]
            routes[province] = {province: .8, **{p: .2 / len(others) for p in others}}
    return SocialSpread(
        period_slots=tuple(slot.id for slot in slots), routes=routes,
        share_probability=.04, delay_periods=1, creative=CREATIVE,
        capacities={slot.id: {p: {layer: n // 1000 for layer, n in layers.items()}
                              for p, layers in populations.items()}
                    for slot in slots[:OPERATING_WEEKS]})


def _policies(seed):
    policies = [ChannelPolicy(c.name, "首年合同", 0, c.payout_lag,
                              announced_at=0, public_at=0) for c in RETAIL_CHANNELS]
    for channel in (RETAIL_CHANNELS[1], RETAIL_CHANNELS[3]):
        rng = stream(seed, "nanchuang-dynamic-v1", "settlement", channel.name)
        if rng.random() < .25:
            continue
        effective = int(rng.integers(12, 35))
        end = min(49, effective + int(rng.integers(6, 13)))
        slower = min(6, channel.payout_lag + int(rng.integers(2, 4)))
        policies.extend((
            ChannelPolicy(channel.name, "结算调整", effective, slower,
                          announced_at=effective-2, public_at=effective-2),
            ChannelPolicy(channel.name, "恢复结算", end, channel.payout_lag,
                          announced_at=end-2, public_at=end-2),
        ))
    return tuple(policies)


def regional_season(seed):
    """Season timing, length and demand strength are private; the outlook is noisy."""
    national = stream(seed, "nanchuang-season", "adoption")
    adoption = float(national.uniform(.85, 1.80))
    season = {}
    for index, (region, provinces) in enumerate(REGIONAL_GROUPS.items()):
        climate = (20, 23, 17, 16, 13, 17, 21)[index]
        regional = stream(seed, "nanchuang-season", region)
        onset = climate + int(regional.integers(-4, 5))
        end = onset + int(regional.integers(10, 19))
        for province in provinces:
            local = stream(seed, "nanchuang-season", province)
            shift = int(local.integers(-2, 3))
            season[province] = (onset + shift, min(44, end + shift),
                                adoption * float(local.uniform(.76, 1.24)))
    return season


def _dealer_contracts(contracts, grants, season, *, local_seed=None):
    """Regional buyers post funded bids for the selling season and tail stock."""
    revised = [c for c in contracts if c.supplier != BRAND]
    dealer_ids = {c.id for c in contracts if c.supplier == BRAND}
    authorities = [g for g in grants if g.contract not in dealer_ids]
    for contract in contracts:
        if contract.supplier != BRAND:
            continue
        onset, end, strength = season[contract.stock.split("/", 1)[0]]
        # Firm local buy-outs reflect seasonal sell-through, including weak regions.
        early, peak = 17100, 19600
        if local_seed is not None:
            buyer = stream(local_seed, "dealer-outside-option", contract.stock)
            early = min(17100, round(12800 + 1800 * strength + buyer.uniform(-1400, 1400)))
            peak = min(21100, round(12300 + 4250 * strength + buyer.uniform(-2000, 2000)))
        dates = ((0, onset - 2, early, 600), (onset - 1, end - 1, peak, 1000),
                 (end, 45, 14700, 470), (46, OPERATING_WEEKS - 1, 8600, 280))
        for first, last, price, quota in dates:
            key = f"{contract.id}@{first + 1}"
            revised.append(replace(contract, id=key, unit_price=price))
            authorities.append(ReplenishmentGrant(key, contract.buyer, contract.buyer,
                                                  first, last, quota, quota * price))
    return revised, authorities


def _premium_visits(rule):
    channels = dict(rule.shelf.channels)
    premium = 0.
    for name, share in (("家电连锁", .85), ("同城到家", .65)):
        if name in channels:
            original = channels[name]
            premium += original.visit_probability * share
            channels[name] = replace(original, visit_probability=original.visit_probability * (1 - share))
    if premium:
        channels[CHANNEL] = replace(channels["家电连锁"], visit_probability=premium)
    return replace(rule, shelf=replace(rule.shelf, channels=channels))


def dynamic_world(seed, *, version=DYNAMIC_VERSION):
    """Build the full 31-province market; no future path is a participant observation."""
    base = nanchuang_world(cycle_seed=seed, version=COMPETITION_VERSION)
    calendar = china_base(weeks=OPERATING_WEEKS + DYNAMIC_CLEARING_WEEKS, tracked_brand=BRAND)
    assert set(PROVINCE_REGION) == set(base.populations)
    paths = regional_paths(seed)
    premium = version in (CHANNEL_VERSION, FLEX_PRICE_VERSION, CHANNEL_RISK_VERSION, COMMITMENT_VERSION)
    risk = version in (RISK_VERSION, CHANNEL_VERSION, FLEX_PRICE_VERSION, CHANNEL_RISK_VERSION, COMMITMENT_VERSION)
    season = regional_season(seed) if risk else {}
    tastes = {r: _smoothed(p["preference"]) for r, p in paths.items()}
    migration = {r: _smoothed(p["channel"]) for r, p in paths.items()}
    factors = list(base.market_factors)
    for region, provinces in REGIONAL_GROUPS.items():
        factors.append(MarketFactor(
            region + "购买机会", fixed_cycle=paths[region]["demand"],
            demand_exposure={(p, layer): value for p in provinces
                             for layer, value in zip(LAYER_NAMES, (.78, .70, .65))}))
        factors.append(MarketFactor(
            region + "媒体供给", fixed_cycle=paths[region]["media"],
            media_exposure={(p, name): value for p in provinces
                            for name, value in (("品类搜索", .28), ("家电频道", .45),
                                                ("短视频信息流", .60))}))

    populations = {p: sum(v.values()) for p, v in base.populations.items()}
    rng = stream(seed, "nanchuang-dynamic-v1", "rival-endowment")
    opening_total = int(rng.integers(40_000, 80_001))
    opening_weights = {p: n * float(stream(seed, "rival-opening", p).uniform(.6, 1.4))
                       for p, n in populations.items()}
    # _allocate uses exact integer weights to make the endowment reproducible.
    rival_opening = _allocate(opening_total, {p: int(w) for p, w in opening_weights.items()})
    rival_central = _allocate(1_200_000, populations)
    balances = dict(base.balances)
    if premium:
        balances[ESCROW] = 0
        balances[CHANNEL] = 0
    balances[ACTIVE_RIVAL] = int(rng.integers(600_000_000, 1_800_000_001))
    central = dict(base.initial_supply.central)
    local = dict(base.initial_supply.on_hand)
    capacity = dict(base.initial_supply.capacity)
    capacity[FACTORY] = 30_000
    contracts, grants = list(base.wholesale_contracts), list(base.replenishment_grants)
    if risk:
        contracts, grants = _dealer_contracts(
            contracts, grants, season, local_seed=seed if version == COMMITMENT_VERSION else None)
    if version in (CHANNEL_RISK_VERSION, COMMITMENT_VERSION):
        by_contract = {g.contract: g for g in grants}
        for contract in tuple(contracts):
            if contract.supplier == BRAND:
                key = contract.id + "/账期"
                contracts.append(replace(contract, id=key, unit_price=0))
                grants.append(replace(by_contract[contract.id], contract=key, max_spend=0))
    if premium:
        # The regional delivery contract includes the factory price and trunk freight.
        brand_supply = {c.id for c in contracts if c.buyer == BRAND}
        contracts = [replace(c, unit_price=15400) if c.id in brand_supply else c for c in contracts]
        grants = [replace(g, max_spend=g.max_units * 15400) if g.contract in brand_supply else g
                  for g in grants]
    production_by_stock = {}
    for kind, weekly_total in (("电商", 16_000), ("连锁", 5_000), ("县域", 5_000)):
        weights = {p: central[p + "/" + kind] for p in populations}
        weekly = _allocate(weekly_total, weights)
        for p in populations:
            key = p + "/" + kind
            central[key] //= 10
            production_by_stock[key] = weekly[p]
    for p in populations:
        key = p + "/" + ACTIVE_RIVAL
        central[key], local[key] = rival_central[p], rival_opening[p]
        maximum = max(200, rival_opening[p] * 2)
        grants.append(ReplenishmentGrant(key, ACTIVE_RIVAL, ACTIVE_RIVAL, 0,
                                        OPERATING_WEEKS-1, maximum, maximum * 15_000))
    supply = replace(base.initial_supply, central=central, on_hand=local, capacity=capacity)

    slots, demand, retail, supply_plans = [], {}, {}, {}
    grants_by_channel = dict(base.trade_rights.grants)
    old_last = base.demand_periods[base.slots[-1].id]
    limits = base.supply_periods[base.slots[0].id].delivery_limits
    for t, empty_slot in enumerate(calendar.slots):
        operating = t < OPERATING_WEEKS
        placement_week = premium and any(first + LEAD_WEEKS <= t + 1 < first + LEAD_WEEKS + TERM_WEEKS
                                         for first in BID_WEEKS)
        if operating:
            original = base.slots[t]
            # Search capacity is calibrated to category search traffic. The v2
            # general-population cap was far above search demand even in a shortage.
            pools = tuple(replace(pool, layers={k: (max(1, n // 60), prob)
                                                for k, (n, prob) in pool.layers.items()})
                          if pool.channel == "品类搜索" else pool for pool in original.pools)
            slot = replace(original, pools=pools)
            rules = {}
            for (p, layer), rule in base.demand_periods[original.id].rules.items():
                region = PROVINCE_REGION[p]
                shift = migration[region][t]
                if risk:
                    onset, end, strength = season[p]
                    hot = onset <= t + 1 <= end
                    shift = shift if hot else shift - .85
                    rate = (.00010, .000085, .000065)[LAYER_NAMES.index(layer)]
                    level = 2.35 if hot else (.47 if t + 1 < onset else .37)
                    event = 1.24 if t + 1 in (25, 46) else 1.
                    rule = replace(rule, trigger_probability=rate * level * strength * event)
                rule = _preferences(rule, tastes[region][t], shift)
                # In the new contract, footfall moves only when the booked counter opens.
                rules[p, layer] = (_premium_visits(rule)
                                   if placement_week and version != COMMITMENT_VERSION else rule)
            if risk:
                pools = []
                for pool in slot.pools:
                    onset, end, _ = season[pool.audience]
                    peak = onset - 2 <= t + 1 <= end
                    constrained = paths[PROVINCE_REGION[pool.audience]]["media"].state_at(t) == "weak"
                    price_multiplier = 2 + 2 * peak + 2 * constrained
                    pools.append(replace(pool, price=pool.price * price_multiplier))
                slot = replace(slot, pools=tuple(pools))
            demand[slot.id] = DemandPeriod((), rules)
            retail[slot.id] = base.trade_periods[original.id]
            if placement_week:
                core = []
                for quote in retail[slot.id].quotes:
                    if quote.channel != "家电连锁" or quote.seller not in (BRAND, ACTIVE_RIVAL):
                        continue
                    source = grants_by_channel[quote.agreement_id]
                    key = quote.agreement_id + "/核心"
                    if key not in grants_by_channel:
                        reserved = tuple(
                            quota * 3 // 5 if any(first + LEAD_WEEKS <= week < first + LEAD_WEEKS + TERM_WEEKS
                                                 for first in BID_WEEKS) else 0
                            for week, quota in enumerate(source.quotas, start=source.first_period))
                        grants_by_channel[key] = replace(source, agreement_id=key, quotas=reserved)
                        grants_by_channel[quote.agreement_id] = replace(
                            source, quotas=tuple(n - held for n, held in zip(source.quotas, reserved)))
                    core.append(replace(quote, id=quote.id + "/核心", channel=CHANNEL,
                                        agreement_id=key, convenience=.8))
                retail[slot.id] = TradePeriod((*retail[slot.id].quotes, *core))
        else:
            slot = replace(empty_slot, pools=())
            demand[slot.id] = old_last
            retail[slot.id] = TradePeriod(())
        slots.append(slot)
        starts = {}
        delivery = {}
        for key, maximum in limits.items():
            p = key.split("/", 1)[0]
            constrained = operating and paths[PROVINCE_REGION[p]]["supply"].state_at(t) == "weak"
            delivery[key] = max(1, int(maximum * (.45 if constrained else 1)))
            if operating and key in production_by_stock:
                starts[key] = int(production_by_stock[key] * (.35 if constrained else 1))
        supply_plans[slot.id] = SupplyPeriod(delivery, starts=starts, disclose_stockouts=True)

    # Contracted capacity stays binding. Physical delivery can underperform a
    # signed grant, and the ordinary fulfillment path records that shortfall.
    rights = replace(base.trade_rights, grants=grants_by_channel, calendar={key: {
        t + 1: limits[key] for t in range(len(slots))}
        for key in base.trade_rights.calendar})
    indicators = tuple(Indicator(start, start + 4, f"全国月报-{start//4+1}", start+5, error_sd=.10)
                       for start in range(0, OPERATING_WEEKS-4, 4))
    products = dict(base.supply_products)
    if version in (CHANNEL_RISK_VERSION, COMMITMENT_VERSION):
        for contract in contracts:
            if contract.buyer == BRAND:
                province = contract.stock.split("/")[0]
                lead = int(stream(seed, "regional-delivery", province).integers(2, 6))
                products[contract.stock] = replace(products[contract.stock], transfer_lead=lead)
    return replace(base, version=version, supply_products=products, slots=tuple(slots), balances=balances,
                   rules_revision=("locked-season-1" if version == COMMITMENT_VERSION else
                                   "weekly-channel-journal-2" if version == CHANNEL_RISK_VERSION else None),
                   initial_supply=supply, wholesale_contracts=tuple(contracts), replenishment_grants=tuple(grants),
                   supply_periods=supply_plans, trade_periods=retail, trade_rights=rights,
                   demand_periods=demand, market_factors=tuple(factors),
                   macro=MacroEnvironment(cycle=base.macro.cycle, policies=_policies(seed),
                                          indicators=indicators, seed=seed),
                   social=_social(slots, base.populations),
                   outlet_networks=tuple(replace(n, listing_fee=n.listing_fee +
                                                 (500_000 if n.id.endswith("/连锁") else 365_000))
                                         for n in base.outlet_networks) if premium else base.outlet_networks)
