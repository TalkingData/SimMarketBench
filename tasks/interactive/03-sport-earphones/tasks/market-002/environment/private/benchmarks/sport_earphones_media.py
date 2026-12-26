"""Audience selection and channel terms for the sport-earphone launch."""

import numpy as np

from benchmarks.sport_earphones_market_v21 import BUDGET, CHANNELS
from marketing_sim.auction import clear_bid_pool
from marketing_sim.sampling import stream


def _clear_placement(supply, floor, quote, competing_budget, authorization, max_bid, reachable):
    # The funded part of the request can raise the quote only to its bid ceiling.
    funded = min(authorization, max(0, (max_bid - floor) * supply - competing_budget),
                 reachable * max_bid)
    if reachable < supply:
        funded = min(funded, reachable * (quote + 1) * supply // (supply - reachable))
    price = floor + (competing_budget + funded + supply - 1) // supply
    # This price covers combined funded demand. Both buyers can receive their
    # affordable units, subject to the advertiser's actual reachable audience.
    return clear_bid_pool(supply, price, [(max_bid, funded), (price, competing_budget)],
                          quantity_limits=[reachable, supply])


def deliver_media(session, brand, action, day, ids, noise, competition, wallet, industry_wallet):
    week = (day - 1) // 7
    segment = session.segment[ids]
    eligible = ((brand.order_day[ids] == 0)
                & ((session.checkout[ids] >= day) | (brand.deferred[ids] >= day)))
    activity = np.zeros(len(CHANNELS))
    bids = action.get("max_touch_bid_fen", {})
    for i, channel in enumerate(CHANNELS):
        focus = session._channel_focus(action, channel)
        candidate = eligible.copy()
        if channel == "search":
            candidate &= ((session.entry[ids] <= day + 1)
                          & ((session.loyalty[ids] > .25)
                             | (day - brand.last_touch[0, ids] < 9)
                             | (day - brand.last_touch[1, ids] < 6)))
        elif channel == "review":
            candidate &= (session.checkout[ids] > day) & (session.curious[ids] > .17)
        study = brand.study
        if study and day <= study["end_day"] and study["channel"] == channel:
            candidate &= study["arm"][ids] != 0
        affinity = .24 + .54 * (segment == focus)
        candidate &= session.media_habit[i, ids] < affinity + .08 * (noise[i] - .5)
        offers = np.flatnonzero(candidate)

        competing_budget = int(competition[i])
        supply, floor, quote = session.placement_quote(brand, week, i, competing_budget)
        authorization = min(action["spend_fen"][channel], wallet.available)
        max_bid = min(bids.get(channel, BUDGET), BUDGET)
        (count, spent), (_, industry_spent) = _clear_placement(
            supply, floor, quote, competing_budget, authorization, max_bid, len(offers))
        if not wallet.spend(spent, category="media") or not industry_wallet.spend(industry_spent, category="media"):
            raise RuntimeError("media charges exceed the funded buyer accounts")
        if count < len(offers):
            ranks = noise[i + 3, offers]
            offers = offers[np.argpartition(ranks, count)[:count]]
        reached = ids[offers]
        first = int(np.count_nonzero(brand.last_touch[i, reached] < 0))
        brand.last_touch[i, reached] = day
        if channel == "review":
            brand.review_pipeline[day + 2] = reached
        brand.available = wallet.available
        brand.book["media_fen"] = wallet.costs["media"]
        brand.by_channel[channel].update(spend_fen=spent, touches=count,
                                         first_touches=first, repeat_touches=count - first)
        brand.industry.remaining = industry_wallet.available
        brand.industry.channel_spend[i] += industry_spent
        activity[i] = count / supply

    draws = stream(session.seed, "earphones-v24-detail-visits", day).random((3, len(ids)))
    for i, channel in enumerate(CHANNELS):
        focus = session._channel_focus(action, channel)
        delivered = brand.last_touch[i, ids] == day
        affinity = .45 + .25 * (segment == focus) + .40 * session.curious[ids]
        visit_rate = .027 + .16 * session.audience_quality[week, i] * affinity
        visitors = ids[delivered & (draws[i] < visit_rate)]
        visits = len(visitors)
        if visits and hasattr(brand, "visits"):
            brand.visits.record(day, i, focus, visitors, np.ones(visits), fatigue=.5)
        brand.by_channel[channel]["detail_visits"] += int(visits)
    return activity
