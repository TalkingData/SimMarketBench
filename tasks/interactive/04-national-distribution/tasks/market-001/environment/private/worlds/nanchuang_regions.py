"""Synthetic provincial channel contracts for the 2026 Nanchuang fan scenario.

Only the population inputs are observed. National envelope, listing costs and
activation times are scenario assumptions; see docs/南窗分省渠道校准.md.
"""
from dataclasses import dataclass

from .china_population_2026 import populations_2026


PILOT_PROVINCES = ("江苏", "安徽", "浙江", "广东", "湖北", "四川")


@dataclass(frozen=True)
class ChannelTerms:
    initial_signed: int
    initial_listed: int
    max_outlets: int  # includes already signed outlets
    listing_fee_fen: int
    sign_lag: int  # trading weeks from application to signing
    listing_lag: int  # trading weeks from listing application to activation


@dataclass(frozen=True)
class ProvinceChannels:
    population: int
    chain: ChannelTerms
    county: ChannelTerms
    instant_outlets: int  # subset of initially listed chain outlets


def _allocate(total, weights):
    """Largest remainder allocation with deterministic province-name tie breaks."""
    denominator = sum(weights.values())
    allocation = {p: total * w // denominator for p, w in weights.items()}
    order = sorted(weights, key=lambda p: (-(total * weights[p] % denominator), p))
    for p in order[:total - sum(allocation.values())]:
        allocation[p] += 1
    return allocation


def _regions():
    people = populations_2026()
    cities = {p: layers["城市"] for p, layers in people.items()}
    county_areas = {p: layers["镇"] + layers["乡村"] for p, layers in people.items()}
    chain_caps = _allocate(1800, cities)
    county_caps = _allocate(3200, county_areas)
    chain_signed = _allocate(180, {p: cities[p] for p in PILOT_PROVINCES})
    county_signed = _allocate(420, {p: county_areas[p] for p in PILOT_PROVINCES})
    chain_listed = _allocate(144, chain_signed)
    county_listed = _allocate(294, county_signed)
    instant = _allocate(72, chain_listed)

    result = {}
    for province, layers in people.items():
        total = sum(layers.values())
        urban = layers["城市"] + layers["镇"]
        fee_tier = int(100 * urban >= 60 * total) + int(100 * urban >= 75 * total)
        pilot = province in PILOT_PROVINCES
        chain_sign_lag = 1 if pilot else 2 + int(chain_caps[province] >= 100)
        county_sign_lag = 1 if pilot else 2 + int(100 * layers["乡村"] >= 35 * total)
        result[province] = ProvinceChannels(
            population=total,
            chain=ChannelTerms(
                initial_signed=chain_signed.get(province, 0), initial_listed=chain_listed.get(province, 0),
                max_outlets=chain_caps[province], listing_fee_fen=(990 + 220 * fee_tier) * 100,
                sign_lag=chain_sign_lag, listing_lag=1 if pilot else 2,
            ),
            county=ChannelTerms(
                initial_signed=county_signed.get(province, 0), initial_listed=county_listed.get(province, 0),
                max_outlets=county_caps[province], listing_fee_fen=(440 + 110 * fee_tier) * 100,
                sign_lag=county_sign_lag, listing_lag=1 if 100 * urban >= 70 * total else 2,
            ),
            instant_outlets=instant.get(province, 0),
        )
    return result


REGIONS = _regions()
