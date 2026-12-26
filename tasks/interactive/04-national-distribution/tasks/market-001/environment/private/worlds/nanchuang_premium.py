"""Exclusive seasonal placements and their funded reservation auctions."""
from collections import Counter
from dataclasses import replace

from marketing_sim.pay_as_bid import clear_pay_as_bid
from marketing_sim.sampling import stream
from .nanchuang import BRAND


ESCROW = "核心档期结算中心"
CHANNEL = "核心连锁专区"
BID_WEEKS = (8, 16, 24)
LEAD_WEEKS = 4
TERM_WEEKS = 8


def circuit(seed, province, week):
    # A regional chain runs multiple shows with persistent local appeal.
    rng = stream(seed, "chain-circuit", province)
    base = float(rng.uniform(.08, .92))
    event = stream(seed, "chain-week", province, week)
    return .6 * base + .4 * float(event.random())


def attendance(seed, week, awards):
    result = {}
    for (province, start), _ in awards.items():
        if start <= week < start + TERM_WEEKS:
            draw = circuit(seed, province, start - LEAD_WEEKS)
            variation = stream(seed, "counter-visits", province, week).uniform(-.23, .23)
            result[province] = min(1., max(.04, draw + float(variation)))
    return result


def redirect(rule, share):
    """The event and ordinary routes draw from the same set of category visits."""
    channels = dict(rule.shelf.channels)
    if "家电连锁" not in channels:
        return rule
    guests = 0.
    for name, channel in channels.items():
        if name in ("家电连锁", "同城到家"):
            rate = .92 * share
        elif name in ("综合商城旗舰店", "家电商城品牌店", "品牌内容店"):
            rate = .38 * share
        else:
            continue
        moved = channel.visit_probability * rate
        guests += moved
        channels[name] = replace(channel, visit_probability=channel.visit_probability - moved)
    channels[CHANNEL] = replace(channels["家电连锁"], visit_probability=guests)
    return replace(rule, shelf=replace(rule.shelf, channels=channels))


def open_auctions(seed, week, populations, *, history=False):
    if week not in BID_WEEKS:
        return {}
    result = {}
    for province, layers in populations.items():
        demand_base = layers.get("城市", 0) + layers.get("镇", 0)
        scale = max(.28, demand_base / 40_000_000)
        rng = stream(seed, "core-listing-terms", province, week)
        floor = round(25_000 * scale * float(rng.uniform(.8, 1.3))) * 100
        deposit = round(115_000 * scale * float(rng.uniform(.8, 1.25))) * 100
        result[province] = dict(floor_fen=floor, deposit_fen=deposit,
                                opens_week=week + LEAD_WEEKS,
                                last_week=week + LEAD_WEEKS + TERM_WEEKS - 1)
        if history:
            noise = float(rng.uniform(-.21, .21))
            result[province]["last_event_index"] = max(1, round(200 * (circuit(seed, province, week) + noise)))
    return result


def bidder(seed, week, offers, view, budget, forecast):
    """The rival values exclusivity with its own sales, stock and liquid budget."""
    offers_ranked = []
    provincial = view["last_receipt"]["sold_units"]
    for province, offer in offers.items():
        stock = view["stocks"][province + "/远岚电器"]
        sold = provincial.get(province + "/远岚电器", 0)
        rng = stream(seed, "rival-core-bid", province, week)
        private_demand = float(rng.uniform(.48, 1.48))
        outlook = forecast[province]
        price = view["public_prices"][province]
        reserve, deposit = offer["floor_fen"], offer["deposit_fen"]
        willingness = int(reserve * (.55 + .9 * outlook) * private_demand
                          + min(stock["free_units"], sold * 2) * 1300
                          + max(0, 29900 - price) * min(200, sold // 3))
        if "last_event_index" in offer:
            traffic = offer["last_event_index"] / 100
            # The rival cannot see the current bid, only earlier published outcomes.
            defence = .25 if view["previous_winners"].get(province) == BRAND else 0.
            willingness = int(willingness * (.57 + .38 * traffic + defence))
        if willingness >= reserve:
            offers_ranked.append((willingness / (reserve + deposit), province, willingness))
    bids = {}
    for _, province, willingness in sorted(offers_ranked, reverse=True):
        offer = offers[province]
        bid = min(willingness, budget - offer["deposit_fen"])
        if bid >= offer["floor_fen"]:
            bids[province] = bid
            budget -= bid + offer["deposit_fen"]
    return bids


def settle(week, offers, participant, competitor, rival, awards, refunds):
    """Return provisional results. The caller commits only after money clears."""
    transfers = [row for due, row in refunds if due == week]
    future = [(due, row) for due, row in refunds if due > week]
    updated = dict(awards)
    receipts = {}
    for province in sorted(participant.keys() | competitor.keys()):
        offer = offers[province]
        own_bid = participant.get(province, 0)
        rival_bid = competitor.get(province, 0)
        # Both bids are already funded including the deposit. The incumbent wins ties.
        _, own = clear_pay_as_bid(1, offer["floor_fen"], ((rival_bid, 1, rival_bid), (own_bid, 1, own_bid)))
        winner = BRAND if own[0] else rival
        deposit = offer["deposit_fen"]
        updated[province, offer["opens_week"]] = winner
        for payer, bid in ((BRAND, own_bid), (rival, rival_bid)):
            if not bid:
                continue
            transfers.append((province, payer, ESCROW, bid + deposit))
            release = offer["last_week"] + 2 if payer == winner else week + 1
            refundable = deposit if payer == winner else bid + deposit
            future.append((release, (province, ESCROW, payer, refundable)))
            if payer == BRAND:
                receipts[province] = dict(won=payer == winner, prepaid_fen=bid + deposit,
                                          fee_fen=bid if payer == winner else 0,
                                          refund_fen=refundable, refund_close_week=release)
    return updated, future, transfers, receipts


def placements(week, awards):
    return {province: winner for (province, first), winner in awards.items()
            if first <= week < first + TERM_WEEKS}


def scheduled_return(week, refunds, actor):
    amounts = Counter()
    for due, (_, _, payee, value) in refunds:
        if due >= week and payee == actor:
            amounts[str(due + 1)] += value
    return dict(amounts)
