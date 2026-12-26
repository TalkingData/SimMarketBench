"""Version 4: asynchronous demand, shared attention tiers, shared attention/search inventories and retail market."""
from dataclasses import dataclass, replace
from random import Random

import benchmarks.washcare_episode as v1
from marketing_sim.attention import Pool, Slot
from marketing_sim.demand import DemandPeriod, DemandRules
from marketing_sim.shelf import OrganicChannel, ShelfCompetition
from marketing_sim.supply import SupplyPeriod, SupplyState
from marketing_sim.trade_market import TradePeriod


PEOPLE_SCALE = 900
FEED_SCALE = 1300
SEEKER_CAPACITY_SCALE = 900
BUDGET_FEN = 300_000_000
RIVAL_BUDGET_FEN = 400_000_000
OPENING_CASH = {"wash": 600_000_000, "rival": 800_000_000, "buyers": 250_000_000_000,
                "store": 0, "media": 0}
INITIAL_UNITS = {"basic": 2_000_000, "travel": 2_000_000, "premium": 2_000_000, v1.RIVAL_SKU: 12_000_000}
DISPATCH_LIMIT = 1_500_000


@dataclass(frozen=True)
class Day:
    prices: dict
    depth: dict
    preference: dict
    incidence: dict
    supply: dict


def calendar(seed):
    rng = Random(f"washcare-v4-calendar/{seed}")
    depth = {s: rng.randint(28, 169) for s in v1.SCENES}
    intensity = {s: rng.uniform(.4, 1.8) for s in v1.SCENES}
    next_shift = {s: rng.randint(1, 6) for s in v1.SCENES}
    targets = dict(intensity)
    preferences = {s: rng.uniform(-.45, .45) for s in v1.SCENES}
    days = []
    for t in range(v1.ROUNDS):
        if t % 5 == 0:
            common = rng.uniform(.85, 1.15)
        for scene in v1.SCENES:
            if t == next_shift[scene]:
                targets[scene] = rng.choice((.34, 1.05, 2.25)) * rng.uniform(.88, 1.15)
                next_shift[scene] = t + rng.randint(4, 10)
            intensity[scene] = max(.16, .52*intensity[scene] + .48*targets[scene] + rng.uniform(-.10, .10))
            preferences[scene] = .77*preferences[scene] + .23*(targets[scene]-1.) + rng.uniform(-.12, .12)
        incidence = {s: intensity[s]*common for s in v1.SCENES}
        prices = {"feed": {s: rng.randint(14, 22) + int(3*incidence[s]) for s in v1.SCENES},
                  "intent": {s: rng.randint(85, 112) + int(13*incidence[s]) for s in v1.SCENES}}
        days.append(Day(prices, {s: min(190, round(depth[s]*rng.uniform(.84, 1.16))) for s in v1.SCENES},
                        dict(preferences), incidence, {s: min(.98, common*rng.uniform(.73, .95)) for s in v1.SCENES}))
    return days


def public_channel(channel):
    return "feed" if channel in ("feed_core", "feed_open") else channel


def populations():
    portions = {"care": {"new_match": 1650, "new_broad": 3100, "existing": 1050},
            "portable": {"new_match": 1250, "new_broad": 2700, "existing": 1700},
            "ritual": {"new_match": 1950, "new_broad": 3450, "existing": 720}}
    return {scene: {layer: units*PEOPLE_SCALE for layer, units in sizes.items()}
            for scene, sizes in portions.items()}


def shopping(day, rival_recall, remaining_days, announced=None):
    rules = {}
    for scene in v1.SCENES:
        for layer in v1.LAYERS:
            key = scene, layer
            organic = OrganicChannel(.96, 1, {"basic": .12, "travel": .095, "premium": .07,
                                               v1.RIVAL_SKU: 3.2})
            shelf = ShelfCompetition({"store": organic},
                                     brand_recall={"wash": .11 if layer == "existing" else .018,
                                                  "rival": rival_recall.get(key, .13)})
            incidence = {"new_match": .054, "new_broad": .024, "existing": .050}[layer]
            # A shopper can postpone this same open category need. Only a published
            # future discount can increase its option value, with a larger effect
            # among contexts that favor the item; nobody sees the next demand shock.
            wait = .45 if layer == "new_match" else .60
            for sku, discount_bps in (announced or {}).items():
                relevance = 1.0 if v1.PRODUCT_SCENE[sku] == scene else .18
                wait += 8. * discount_bps/10000 * relevance
            rules[key] = DemandRules(trigger_probability=incidence*day.incidence[scene] if day else 0,
                                     lifetime=max(1, min(3, remaining_days)), recall=(0., .70, .97),
                                     shelf=shelf, wait_weight=wait,
                                     exit_weight=1.35, price_sensitivity=.00015)
    return DemandPeriod((), rules)


def definition(days, seed):
    # Retain the base product terms and creative processing thresholds. Each unit
    # below is a real market participant, physical item or impression, never a weight.
    base = v1._definition([v1._Day(d.prices["feed"], d.supply, d.depth, d.preference, 1.) for d in days])
    slots, shopping_periods = [], {}
    for t in range(v1.ROUNDS + v1.CLEARING_ROUNDS):
        day = days[t] if t < len(days) else None
        pools = []
        if day:
            for scene in v1.SCENES:
                # The two paid feed placements partition the original physical inventory.
                # A broad placement can be valuable when the current audience mix fits.
                physical = {"new_match": 190*FEED_SCALE, "new_broad": 365*FEED_SCALE, "existing": 165*FEED_SCALE}
                core = {"new_match": day.depth[scene]*PEOPLE_SCALE,
                        "new_broad": round(44_000*(1 + .24*day.preference[scene])),
                        "existing": PEOPLE_SCALE*(105 if scene == "portable" else 40)}
                for name, counts in (("feed_core", core),
                                     ("feed_open", {k: physical[k]-core[k] for k in physical})):
                    pools.append(Pool(scene, name, "media", day.prices["feed"][scene], 1,
                                      {k: (n, day.supply[scene]) for k, n in counts.items()}))
                pools.append(Pool(scene, "intent", "media", day.prices["intent"][scene], 1,
                                  {"new_match": (105*SEEKER_CAPACITY_SCALE, .91),
                                   "new_broad": (115*SEEKER_CAPACITY_SCALE, .92),
                                   "existing": (92*SEEKER_CAPACITY_SCALE, .95)},
                                  search_probability=.34))
        slot = Slot(f"d{t+1}", t, t+1, tuple(pools))
        slots.append(slot)
        shopping_periods[slot.id] = shopping(day, {}, v1.ROUNDS-t)
    stocks = dict(INITIAL_UNITS)
    return replace(base, version="4.0.0", populations=populations(), slots=tuple(slots),
                   balances=dict(OPENING_CASH), budgets={"wash": BUDGET_FEN, "rival": RIVAL_BUDGET_FEN},
                   initial_supply=SupplyState({"line": 0}, dict.fromkeys(stocks, 0), stocks),
                   sensitivities={"feed_core": .12, "feed_open": .12, "intent": .09}, demand_periods=shopping_periods,
                   supply_periods={s.id: SupplyPeriod({"ship": DISPATCH_LIMIT}, disclose_stockouts=True) for s in slots},
                   trade_periods={s.id: TradePeriod() for s in slots})


def quotes(t, day, rival_price, discounts):
    for offer in v1._quotes(t, v1._Day(day.prices["feed"], day.supply, day.depth, day.preference, 1.),
                            rival_price):
        _, scene, layer, _ = offer.id.split(".")
        if offer.seller == "wash":
            preference = day.preference[v1.PRODUCT_SCENE[offer.sku]]
            shifted = -.04*preference + .025*(day.incidence[scene]-1.)*(layer == "new_broad")
            rate = min(.60, max(.025, offer.return_policy.probability+shifted))
            offer = replace(offer, return_policy=replace(offer.return_policy, probability=rate))
        if offer.sku in discounts:
            discount = (offer.price * discounts[offer.sku] + 5000) // 10000
            yield replace(offer, price=offer.price-discount, fee=min(offer.fee, offer.price-discount), coupon_value=discount)
        else:
            yield offer
