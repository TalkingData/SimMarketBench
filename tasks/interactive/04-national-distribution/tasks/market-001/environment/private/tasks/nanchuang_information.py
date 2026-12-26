"""Dated samples of consumer preferences, channel visits and brand recognition."""
from math import exp

from marketing_sim.sampling import stream


def research_wave(spec, market, seed, period, *, terms=None):
    """Measure after close. Publish at the following decision opening.

    Preference responses compare otherwise identical unbranded fans, with one
    extra unit of the public quietness attribute for a 60-yuan premium. The
    same utility weights used for shopping generate the stated-choice sample.
    Channel responses are a separate hypothetical category-shopping sample.
    """
    week = period + 1
    rules = spec.demand_periods[spec.slots[period].id].rules
    if terms and terms.demand_rules:
        rules = terms.with_demand_rules(rules)
    provinces = {}
    for province, layers in spec.populations.items():
        responses = {}
        for layer in layers:
            rule = rules[province, layer]
            rng = stream(seed, "nanchuang-survey-v1", week, province, layer)
            utility = rule.shelf.attribute_weights["静音"] - rule.price_sensitivity * 6000
            choices = int(rng.binomial(400, 1 / (1 + exp(-utility))))
            channels = sorted(rule.shelf.channels)
            rates = [rule.shelf.channels[c].visit_probability for c in channels]
            counts = rng.multinomial(400, [*rates, max(0., 1 - sum(rates))])
            responses[layer] = dict(sample_size=400, quiet_premium_chosen=choices,
                                   channel_visits=dict(zip([*channels, "未访问"], map(int, counts))))
        awareness = market.awareness_survey(
            f"nanchuang-{week}-{province}", scope=province, sample_size=600,
            layers=[(province, layer) for layer in layers])
        provinces[province] = dict(layers=responses, brand_awareness=awareness)
    return dict(measured_week=week, published_week=week + 1,
                quietness_difference=1., premium_fen=6000, by_province=provinces)


def published_research(wave, mode):
    """Controlled experiments alter auxiliary samples, never operational receipts."""
    from copy import deepcopy

    if wave is None or mode == "none":
        return None
    result = deepcopy(wave)
    if mode == "mismatched":
        provinces = sorted(wave["by_province"])
        for position, province in enumerate(provinces):
            source = provinces[(position + 11) % len(provinces)]
            result["by_province"][province]["layers"] = deepcopy(wave["by_province"][source]["layers"])
    return result
