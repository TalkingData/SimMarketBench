"""南窗循环扇的 2026 年经营世界。所有金额均按分，期限按购物周。"""
from dataclasses import dataclass, replace

from marketing_sim.agreements import CapacityOffer, TradeRights
from marketing_sim.attention import Pool
from marketing_sim.demand import DemandPeriod, DemandRules
from marketing_sim.macro import BusinessCycle, ChannelPolicy, MacroEnvironment, MarketFactor
from marketing_sim.outlets import OutletNetwork
from marketing_sim.returns import ReturnPolicy
from marketing_sim.shelf import OrganicChannel, ShelfCompetition
from marketing_sim.supply import SupplyPeriod, SupplySKU, SupplyState
from marketing_sim.trade import Quote
from marketing_sim.trade_market import TradePeriod
from marketing_sim.wholesale import ReplenishmentGrant, WholesaleContract

from .china import china_base
from .nanchuang_regions import PILOT_PROVINCES, REGIONS, _allocate


BRAND = "南窗事业部"
FACTORY = "南窗工厂"
SKU = "南窗循环扇"
CREATIVE = "循环扇演示"
OPERATING_WEEKS = 53
CLEARING_WEEKS = 3
RETAIL_FEN = 29_900
SALVAGE_FEN = 10_500
LAYER_NAMES = ("城市", "镇", "乡村")
COMPETITION_VERSION = "competition-1"
DYNAMIC_VERSION = "dynamic-1"
RISK_VERSION = "dynamic-2"
CHANNEL_VERSION = "dynamic-3"
FLEX_PRICE_VERSION = "dynamic-4"
CHANNEL_RISK_VERSION = "dynamic-5"
COMMITMENT_VERSION = "dynamic-6"


def stock_key(province, kind):
    return f"{province}/{kind}"


def dealer(province):
    return f"{province}经销商"


@dataclass(frozen=True)
class RetailTerms:
    name: str
    kind: str
    layers: tuple
    fee: int
    payout_lag: int
    return_rate: float
    fit: float


# Each consumer compares the same SKU across listings. The last quote belongs to
# the independent dealer, so its retail receipts never credit the brand wallet.
RETAIL_CHANNELS = (
    RetailTerms("综合商城旗舰店", "电商", LAYER_NAMES, 2900, 1, .06, .75),
    RetailTerms("家电商城品牌店", "电商", ("城市", "镇"), 3200, 2, .05, .6),
    RetailTerms("品牌内容店", "电商", LAYER_NAMES, 3700, 2, .09, .35),
    RetailTerms("家电连锁", "连锁", ("城市", "镇"), 3900, 3, .035, 1.0),
    RetailTerms("县域合作店", "县域", ("镇", "乡村"), 3500, 2, .03, 1.15),
    RetailTerms("同城到家", "连锁", ("城市",), 4600, 1, .045, .8),
    RetailTerms("经销商零售", "经销", ("镇", "乡村"), 2300, 1, .04, .38),
)


@dataclass(frozen=True)
class Rival:
    brand: str
    sku: str
    price: int
    cost: int
    opening_units: int
    shelf_weight: float
    quietness: float


# Scenario assumptions. Each incumbent owns these finished units before week one.
RIVALS = (
    Rival("禾简电器", "禾简基础扇", 19_900, 10_000, 2_000_000, 2., .15),
    Rival("远岚电器", "远岚循环扇", 29_900, 15_000, 2_000_000, 3., .60),
)


def _shopping_preferences():
    # Visit shares follow the order of RETAIL_CHANNELS. The unassigned share
    # has no organic shelf visit this week. Attributes and utilities have no units.
    # Price penalties convert fen to utility (e.g. .40 for an extra 100 yuan).
    layers = (
        ("城市", (.17, .09, .06, .10, 0., .03, 0.), (.14, .28), (.10, .48), .80, .40),
        ("镇",   (.14, .07, .05, .09, .07, .02, .04), (.18, .25), (.14, .42), .55, .62),
        ("乡村", (.11, 0., .05, 0., .12, 0., .07), (.21, .20), (.18, .34), .30, .85),
    )
    weights = {SKU: 1., **{r.sku: r.shelf_weight for r in RIVALS}}
    attributes = {SKU: {"静音": .85}, **{r.sku: {"静音": r.quietness} for r in RIVALS}}
    preferences = {}
    for layer, visits, recall, trust, quiet_weight, price_per_100_yuan in layers:
        channels = {
            terms.name: OrganicChannel(visit_probability=chance, positions=1, weights=weights)
            for terms, chance in zip(RETAIL_CHANNELS, visits) if chance
        }
        shelf = ShelfCompetition(
            channels=channels, brand_recall={r.brand: p for r, p in zip(RIVALS, recall)},
            brand_trust={BRAND: 0., **{r.brand: u for r, u in zip(RIVALS, trust)}},
            product_attributes=attributes, attribute_weights={"静音": quiet_weight})
        preferences[layer] = dict(shelf=shelf, price_sensitivity=price_per_100_yuan / 10_000)
    return preferences

# Per delivered contact (fen) and per-thousand population inventory ceilings.
_MEDIA = (
    ("品类搜索", 12, (7, 5, 3)),
    ("家电频道", 6, (14, 10, 6)),
    ("短视频信息流", 4, (35, 32, 28)),
    ("家居图文", 7, (20, 12, 6)),
    ("家电测评", 9, (8, 6, 3)),
    ("达人直播", 11, (7, 6, 4)),
    ("卖场屏", 5, (8, 6, 0)),
    ("门店体验", 16, (3, 2, 0)),
    ("城市通勤屏", 3, (15, 0, 0)),
)
MEDIA_NAMES = tuple(row[0] for row in _MEDIA)


def _media(slot, province, layers, index):
    result = []
    for name, price, rates in _MEDIA:
        provider = name + "服务方"
        if name in ("家电测评", "达人直播"):
            # One team's region bundle per week. All the provinces in the
            # bundle share its published calendar, not a single person's identity.
            teams, cycle = (4, 2) if name == "家电测评" else (2, 3)
            if (slot + index) % cycle:
                continue
            provider = f"{name}团队{1 + (index + slot // cycle) % teams}"
        caps = {layer: layers[layer] * rate // 1000
                for layer, rate in zip(LAYER_NAMES, rates) if rate}
        if name in ("卖场屏", "门店体验"):
            listed = REGIONS[province].chain.initial_listed
            if not listed or (name == "门店体验" and slot % 4):
                continue
            # These prepaid spaces belong to the original demonstration stores.
            contacts = 350 if name == "卖场屏" else 80
            caps = {key: min(n, listed * contacts) for key, n in caps.items()}
        result.append(Pool(province, name, provider, price, 1,
                           {key: (n, .8) for key, n in caps.items()},
                           search_probability=.24 if name == "品类搜索" else None))
    return result


def _season(week):
    # Synthetic category opportunity factors. At the two event weeks the
    # shopping multiplier applies to the underlying summer/winter level.
    if week <= 12:
        level = .35
    elif week <= 18:
        level = .9
    elif week <= 36:
        level = 2.3
    elif week <= 42:
        level = .85
    else:
        level = .4
    return level * (1.35 if week in (25, 46) else 1.)


def _supply_and_channels(people, slot_count, competitive):
    provinces = list(people)
    factory_lots = {
        "电商": _allocate(1_200_000, {p: REGIONS[p].population for p in provinces}),
        "连锁": _allocate(300_000, {p: REGIONS[p].chain.max_outlets for p in provinces}),
        "县域": _allocate(300_000, {p: REGIONS[p].county.max_outlets for p in provinces}),
    }
    products, central, local, capacities = {}, {}, {}, {}
    networks, contracts, grants, listings = [], [], [], []
    owners, calendar, rights = {}, {}, {}
    rivals = RIVALS if competitive else ()
    regional_units = {r.brand: _allocate(r.opening_units, {p: REGIONS[p].population for p in provinces})
                      for r in rivals}
    for p in provinces:
        area = REGIONS[p]
        for kind in ("电商", "连锁", "县域", "经销"):
            stock = stock_key(p, kind)
            products[stock] = SupplySKU(FACTORY)
            if kind == "经销":
                supplier, buyer, price, source = BRAND, dealer(p), 19_000, stock_key(p, "电商")
                max_units = 1000
            else:
                supplier, buyer, price, source = FACTORY, BRAND, 15_000, None
                central[stock] = factory_lots[kind][p]
                max_units = central[stock]
            contracts.append(WholesaleContract(stock, supplier, buyer, stock, price, source))
            grants.append(ReplenishmentGrant(stock, buyer, buyer, 0, OPERATING_WEEKS - 1,
                                              max_units, max_units * price))

        for kind, terms, throughput in (("连锁", area.chain, 36), ("县域", area.county, 20)):
            stock = stock_key(p, kind)
            networks.append(OutletNetwork(
                stock, p, BRAND, stock, terms.max_outlets, initial_signed=terms.initial_signed,
                initial_listed=terms.initial_listed, sign_lag=terms.sign_lag,
                listing_lag=terms.listing_lag, weekly_units_per_outlet=throughput,
                listing_fee=terms.listing_fee_fen, fee_recipient=kind + "上架服务方"))

        # Retail handling quotas are signed service grants over the same stock.
        # Same-city service is limited by the 72 pre-enabled outlets; opening
        # further counters does not automatically create a courier contract.
        web_capacity = max(200, area.population // 2500)
        quotas = (web_capacity * 5 // 10, web_capacity * 3 // 10, web_capacity * 2 // 10,
                  area.chain.max_outlets * 36, area.county.max_outlets * 20,
                  area.instant_outlets * 8, max(80, area.population // 15000))
        offers = [(terms, limit, stock_key(p, terms.kind), dealer(p) if terms.kind == "经销" else BRAND,
                   SKU, BRAND, RETAIL_FEN, f"{p}/{terms.name}")
                  for terms, limit in zip(RETAIL_CHANNELS, quotas) if limit]
        for rival in rivals:
            stock = stock_key(p, rival.brand)
            factory = rival.brand + "工厂"
            products[stock] = SupplySKU(factory)
            central[stock] = 0
            local[stock] = regional_units[rival.brand][p]
            # A title contract records pre-owned goods. No party is authorized
            # to place new rival purchase orders in this fixed-assortment world.
            contracts.append(WholesaleContract(stock, factory, rival.brand, stock, rival.cost))
            for terms, limit in zip(RETAIL_CHANNELS[:5], quotas):
                if limit:
                    offers.append((terms, limit, stock, rival.brand, rival.sku, rival.brand,
                                   rival.price, f"{p}/{rival.brand}/{terms.name}"))
        for terms, limit, stock, seller, sku, brand, retail_price, grant_id in offers:
            layers = frozenset((p, layer) for layer in terms.layers)
            owners[stock] = "区域履约网络"
            capacities[stock] = capacities.get(stock, 0) + limit
            rights[grant_id] = CapacityOffer(grant_id, stock, seller, 1,
                                              (limit,) * OPERATING_WEEKS, 0, 0)
            listings.append(Quote(grant_id, seller, terms.name, sku, brand, stock, stock,
                                  retail_price, 0, 0, fee=terms.fee, settlement_lag=terms.payout_lag,
                                  fit=terms.fit, layers=layers, agreement_id=grant_id,
                                  return_policy=ReturnPolicy(terms.return_rate, request_lag=1,
                                                             inspection_lag=1, refund_lag=1,
                                                             restock_probability=.88)))
    for key, limit in capacities.items():
        calendar[key] = dict.fromkeys(range(1, slot_count + 1), limit)
    lines = {FACTORY: 0, **{r.brand + "工厂": 0 for r in rivals}}
    return (products, SupplyState(lines, central, local), capacities, tuple(networks),
            tuple(contracts), tuple(grants), listings, TradeRights(1, owners, calendar, rights))


def nanchuang_world(*, cycle_seed=None, version=None):
    """Versioned annual market. Explicit cycle_seed alone replays legacy cycle-2."""
    if version is None:
        version = COMPETITION_VERSION if cycle_seed is None else "cycle-2"
    if version in (DYNAMIC_VERSION, RISK_VERSION, CHANNEL_VERSION, FLEX_PRICE_VERSION, CHANNEL_RISK_VERSION, COMMITMENT_VERSION):
        from .nanchuang_dynamic import dynamic_world
        return dynamic_world(0 if cycle_seed is None else cycle_seed, version=version)
    if version not in ("1", "cycle-2", COMPETITION_VERSION):
        raise ValueError(f"unknown Nanchuang world version {version!r}")
    if (version == "1" and cycle_seed is not None) or (version == "cycle-2" and cycle_seed is None):
        raise ValueError("version 1 has no cycle seed; cycle-2 requires an explicit cycle seed")
    competitive = version == COMPETITION_VERSION
    base = china_base(weeks=OPERATING_WEEKS + CLEARING_WEEKS, tracked_brand=BRAND)
    people = base.populations
    products, supply, limits, networks, contracts, grants, quotes, rights = _supply_and_channels(
        people, len(base.slots), competitive)
    accounts = {(p, layer): p + "消费者" for p, layers in people.items() for layer in layers}
    balances = {BRAND: 3_000_000_000, FACTORY: 0, "区域履约网络": 0,
                "连锁上架服务方": 0, "县域上架服务方": 0}
    balances.update({channel.name: 0 for channel in RETAIL_CHANNELS})
    if competitive:
        for rival in RIVALS:
            balances[rival.brand] = 200_000_000
            balances[rival.brand + "工厂"] = 0
    starting_memory = {}
    for p, layers in people.items():
        balances[p + "消费者"] = REGIONS[p].population * 1000  # 10 yuan per resident in the category pool
        balances[dealer(p)] = 50_000_000
        for layer, n in layers.items():
            weak, strong = (n // 20, n // 100) if p in PILOT_PROVINCES else (0, 0)
            starting_memory[p, layer] = {(0, 0, 0): (n - weak - strong, weak, strong)}

    cycle, factors = BusinessCycle(), ()
    if cycle_seed is not None or competitive:
        ticks = tuple(range(1, OPERATING_WEEKS))
        path = dict(ticks=ticks, stay_normal=.92, stay_weak=.86)
        if cycle_seed is not None:
            cycle = BusinessCycle.markov(cycle_seed, **path)
            path = dict(fixed_cycle=cycle)
        factors = (MarketFactor(
            name="全国品类景气", **path,
            demand_exposure={(p, layer): multiplier for p in people
                             for layer, multiplier in zip(LAYER_NAMES, (.72, .62, .55))}),)
    preferences = _shopping_preferences() if competitive else {}
    slots, demand, retail = [], {}, {}
    for t, original in enumerate(base.slots):
        operating = t < OPERATING_WEEKS
        pools = tuple(pool for index, (p, layers) in enumerate(people.items())
                      for pool in _media(t, p, layers, index)) if operating else ()
        slots.append(replace(original, pools=pools))
        for pool in pools:
            balances.setdefault(pool.provider, 0)
        rules = {}
        for p in people:
            for layer, rate in zip(LAYER_NAMES, (.00010, .000085, .000065)):
                baseline = rate * _season(t + 1) if operating else 0
                rules[p, layer] = DemandRules(
                    trigger_probability=baseline,
                    lifetime=1, shelf_discovery=0. if competitive else .12, channel_choice_scale=.9,
                    stockout_retry_probability=.45, wait_weight=0, **preferences.get(layer, {}))
        demand[original.id] = DemandPeriod((), rules)
        retail[original.id] = TradePeriod(tuple(
            replace(q, id=f"{q.id}/{t}", first=t, last=t, due=t, latest=t) for q in quotes
        ) if operating else ())

    policies = tuple(ChannelPolicy(c.name, "南窗首年合同", 0, c.payout_lag,
                                   announced_at=0, public_at=0) for c in RETAIL_CHANNELS)
    return replace(base, id="nanchuang-2026", version=version,
                   slots=tuple(slots), balances=balances,
                   budgets={BRAND: 10_000_000_000}, thresholds={(BRAND, CREATIVE): .5},
                   initial_memory=starting_memory, demand_periods=demand, buyer_accounts=accounts,
                   macro=MacroEnvironment(cycle=cycle, policies=policies), market_factors=factors,
                   supply_products=products, initial_supply=supply,
                   supply_periods={s.id: SupplyPeriod(limits, disclose_stockouts=True) for s in slots},
                   trade_periods=retail, trade_rights=rights, outlet_networks=networks,
                   wholesale_contracts=contracts, replenishment_grants=grants)
