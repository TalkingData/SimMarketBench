# -*- coding: utf-8 -*-
"""Commuter shoe online-store strategy.

Pure standard-library implementation of decide(observation) -> action dict.
The policy is intentionally defensive: malformed or missing fields never raise,
and every action stays within the published action schema.
"""

import math

# ---------------------------------------------------------------------------
# Public economics (all amounts in yuan unless marked _fen)
# ---------------------------------------------------------------------------
PRICE = {"flex": 299, "support": 369}
GOODS_COST = {"flex": 126, "support": 168}
OUTBOUND = 8.5
REVERSE = 11.0
COMMISSION_RATE = 0.05
CONSULT_COST = 7.0
EXPEDITE_PER_PAIR = 6.5
RESEARCH_COST = 750.0

SEGMENTS = ("stand", "walk", "office")
SHOES = ("flex", "support")
SIZES = tuple(range(36, 44))

# Segment-shoe affinity.  Estimates are revised online from fittings and
# enquiry purposes, but these priors avoid learning from scratch.
SEG_SHOE_PRIOR = {
    "stand": {"flex": 0.40, "support": 0.60},
    "walk": {"flex": 0.68, "support": 0.32},
    "office": {"flex": 0.60, "support": 0.40},
}

# Prior page/guide fit by segment.  The page describes the product; a fit page
# is most useful when sizing uncertainty dominates, test-wear when use/comfort
# questions dominate, and look when style dominates.
PAGE_WEIGHT = {
    "fit": {"stand": 0.95, "walk": 0.95, "office": 0.85},
    "test": {"stand": 1.00, "walk": 1.00, "office": 0.72},
    "look": {"stand": 0.73, "walk": 0.76, "office": 1.00},
}


def _num(x, default=0.0):
    try:
        if x is None or isinstance(x, bool):
            return default
        return float(x)
    except Exception:
        return default


def _int(x, default=0):
    try:
        if x is None or isinstance(x, bool):
            return default
        return int(round(float(x)))
    except Exception:
        return default


def _dict(x):
    return x if isinstance(x, dict) else {}


def _list(x):
    return x if isinstance(x, list) else []


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _round_int(v, lo=0, hi=None):
    v = int(round(v))
    if hi is None:
        return max(lo, v)
    return max(lo, min(hi, v))


class StoreModel:
    """Online estimator for demand and conversion parameters."""

    def __init__(self):
        self.day = 0
        self.history = []
        self.segment_orders = {s: 0.0 for s in SEGMENTS}
        self.segment_kept = {s: 0.0 for s in SEGMENTS}
        self.segment_final_kept = {s: 0.0 for s in SEGMENTS}
        self.segment_refunds = {s: 0.0 for s in SEGMENTS}
        self.segment_fittings = {s: 0 for s in SEGMENTS}
        self.shoe_kept = {sh: 0.0 for sh in SHOES}
        self.shoe_fittings = {sh: 0 for sh in SHOES}
        self.reason_counts = {"size": 0, "width": 0, "use": 0, "change": 0}
        self.total_fittings = 0
        self.total_kept = 0.0
        self.total_refunded = 0.0
        self.observed_days = 0

    def observe(self, obs):
        """Update state from the observation for the current day."""
        day = _int(obs.get("day"), 0)
        self.day = day
        recent = _dict(obs.get("recent"))
        if recent:
            self.observed_days += 1
            self._update_from_recent(recent)
        self.history.append(obs)

    def _update_from_recent(self, recent):
        # Aggregate store-level outcomes.
        kept = _num(recent.get("kept"), 0.0)
        refunds = _num(recent.get("refunds"), 0.0)
        self.total_kept += kept
        self.total_refunded += refunds

        reasons = _dict(recent.get("reasons"))
        for k in self.reason_counts:
            self.reason_counts[k] += _int(reasons.get(k), 0)

        # Fitting detail gives exact segment / shoe outcomes.
        fittings = _list(recent.get("fittings"))
        for f in fittings:
            if not isinstance(f, dict):
                continue
            seg = f.get("segment")
            shoe = f.get("shoe")
            pairs = max(1, _int(f.get("pairs"), 1))
            outcome = f.get("outcome")
            if seg in self.segment_fittings:
                self.segment_fittings[seg] += pairs
            if shoe in self.shoe_fittings:
                self.shoe_fittings[shoe] += pairs
            self.total_fittings += pairs
            if seg in self.segment_final_kept and outcome == "kept":
                self.segment_final_kept[seg] += pairs
            if seg in self.segment_orders and outcome in ("kept", "refunded", "exchanged"):
                # Only the first attempt is a new order; attempt 1 is follow-up
                # on an already-counted order.  For gross order share, keep a
                # separate rough counter based on attempt 0.
                if _int(f.get("attempt"), 0) == 0:
                    self.segment_orders[seg] += pairs
                    if outcome == "kept":
                        self.segment_kept[seg] += pairs
                    elif outcome == "refunded":
                        self.segment_refunds[seg] += pairs
            if shoe in self.shoe_kept:
                # Only attempt-0 kept rows add a final kept pair baseline.
                if _int(f.get("attempt"), 0) == 0 and outcome == "kept":
                    self.shoe_kept[shoe] += pairs

    # ---- demand / conversion priors & estimates --------------------------
    def segment_quality(self, seg, obs):
        """0.5..1.5 multiplier for likely demand in this segment."""
        market = _dict(obs.get("market"))
        heat = _dict(market.get("segment_heat"))
        h = _num(heat.get(seg), 100.0)
        # A small part of the heat / intent signal is useful, but we should
        # not chase noisy daily readings exclusively.
        disc = _dict(obs.get("discovery"))
        intent = _dict(disc.get("intent_index"))
        it = _num(intent.get(seg), 100.0)
        base = 1.0 + (h - 100.0) / 500.0 + (it - 100.0) / 700.0
        return _clamp(base, 0.55, 1.55)

    def segment_fit_share(self, seg, obs):
        """Return estimated share of enquiries driven by fit/width."""
        ch = _dict(obs.get("channel"))
        ip = _dict(ch.get("inquiry_purpose"))
        x = _dict(ip.get(seg))
        sample = max(1.0, _num(x.get("sample"), 0.0))
        fit = _num(x.get("fit_questions"), 0.0)
        wear = _num(x.get("wear_questions"), 0.0)
        style = _num(x.get("style_questions"), 0.0)
        if sample <= 0:
            return 0.35, 0.35, 0.30
        return fit / sample, wear / sample, style / sample

    def segment_aftersale_rate(self, seg, default=0.55):
        # Denominator is first-attempt orders; numerator counts a final keep
        # after either first fitting or an exchange fitting.
        n = self.segment_orders.get(seg, 0.0)
        if n < 6:
            return default
        kept = self.segment_final_kept.get(seg, 0.0)
        return _clamp(kept / n, 0.25, 0.90)

    def size_refund_share(self):
        total = sum(max(0, v) for v in self.reason_counts.values())
        if total < 8:
            return 0.50
        return _clamp(self.reason_counts.get("size", 0) / total, 0.15, 0.80)

    def expected_keep_rate(self, seg, shoe, obs, page="look", guide="none"):
        """Rough probability that an order is ultimately kept."""
        base = self.segment_aftersale_rate(seg, 0.55)
        fit, wear, style = self.segment_fit_share(seg, obs)
        # Page and guide reduce some of the dominant uncertainty.
        bonus = 0.0
        if page == "fit":
            bonus += 0.14 * fit
        elif page == "test":
            bonus += 0.12 * wear
        elif page == "look":
            bonus += 0.06 * style
        if guide == "chart":
            bonus += 0.05 * fit
        elif guide == "consult":
            bonus += 0.10 * max(fit, wear * 0.7)
        # Shoe/segment affinity affects satisfaction slightly.
        affinity = SEG_SHOE_PRIOR.get(seg, {}).get(shoe, 0.5)
        bonus += (affinity - 0.5) * 0.05
        return _clamp(base + bonus, 0.20, 0.88)

    def expected_margin(self, seg, shoe, coupon, obs, page="look", guide="none"):
        """Expected net contribution of one gross order (before fixed costs)."""
        price = PRICE[shoe] - coupon
        kept = self.expected_keep_rate(seg, shoe, obs, page, guide)
        refunded = 1.0 - kept
        # Refund loses reverse handling but not the outbound/sale; exact net
        # contribution when kept is price - goods - outbound - commission.
        kept_contrib = (
            price
            - GOODS_COST[shoe]
            - OUTBOUND
            - price * COMMISSION_RATE
        )
        # Refunded order: no goods cost, but outbound+reverse and refund of
        # price.  Commission is not charged on refunds (kept-only).
        refund_contrib = -(OUTBOUND + REVERSE)
        return kept * kept_contrib + refunded * refund_contrib


def _stock_total(stock, shoe):
    d = _dict(_dict(stock).get(shoe))
    return sum(max(0, _int(v, 0)) for v in d.values())


def _size_stock(stock, shoe, size):
    d = _dict(_dict(stock).get(shoe))
    return max(0, _int(d.get(str(size), d.get(size, 0)), 0))


def _best_restock(stock, supply, season, day):
    """Pick at most one款码 to expedite only if it likely earns a contribution.

    Expected value = probability of selling one pair * expected order contribution
    plus fallback trade-in value, minus procurement and expedite cost.  The
    supplier's extra stock is not free, but buying it is profitable when the
    expected margin exceeds a safety buffer.
    """
    supply = _dict(supply)
    stock = _dict(stock)
    tradein = _dict(_dict(season).get("tradein_fen"))
    capacity = _dict(_dict(season).get("tradein_capacity"))
    excess = _dict(_dict(season).get("excess_tradein_fen"))
    best = None
    best_score = 0.0
    for shoe in SHOES:
        sup = _dict(supply.get(shoe))
        for s in SIZES:
            avail = _int(sup.get(str(s), sup.get(s, 0)), 0)
            if avail <= 0:
                continue
            on_hand = _size_stock(stock, shoe, s)
            ti_fen = _num(_dict(tradein.get(shoe)).get(str(s), _dict(tradein.get(shoe)).get(s, 0)), 0.0)
            ti = ti_fen / 100.0
            cap = _int(_dict(capacity.get(shoe)).get(str(s), _dict(capacity.get(shoe)).get(s, 0)), 999)
            ex = _num(_dict(excess.get(shoe)).get(str(s), _dict(excess.get(shoe)).get(s, 0)), ti_fen)
            ex = ex / 100.0
            cost = GOODS_COST[shoe] + EXPEDITE_PER_PAIR
            # Prefer sizes with less on-hand stock and higher trade-in recovery.
            fallback = ti if on_hand < cap else ex
            sale_prob = 0.55 if on_hand <= 1 else (0.35 if on_hand <= 3 else 0.18)
            # Approximate expected order contribution before coupons: price minus
            # goods, outbound, commission; refunded orders only cost reverse.
            price = PRICE[shoe]
            kept_contrib = price - GOODS_COST[shoe] - OUTBOUND - price * COMMISSION_RATE
            expected = sale_prob * kept_contrib + (1.0 - sale_prob) * fallback - cost
            if expected > 4.0 and on_hand <= 4:
                score = expected + 0.8 * (price / 100.0) - 0.5 * on_hand
                if score > best_score:
                    best_score = score
                    best = {"shoe": shoe, "size": int(s), "pairs": 1}
    return best


def _choose_audience_shoe_page_guide(obs, model, stock):
    """Return best (audience, shoe, page, guide) plus expected order value."""
    season = _dict(obs.get("season"))
    cost = _dict(season.get("standard_cost_fen"))
    best = None
    best_val = -1e18
    for seg in SEGMENTS:
        q = model.segment_quality(seg, obs)
        fit, wear, style = model.segment_fit_share(seg, obs)
        for shoe in SHOES:
            total_stock = _stock_total(stock, shoe)
            if total_stock <= 0:
                # Still allow promotion of the other shoe; this shoe cannot
                # produce a sale today.
                continue
            for page in ("fit", "test", "look"):
                page_mult = PAGE_WEIGHT.get(page, {}).get(seg, 1.0)
                for guide in ("none", "chart", "consult"):
                    keep = model.expected_keep_rate(seg, shoe, obs, page, guide)
                    # A guide costs a slot and consult_cents if consult, but
                    # raises conversion/keep quality.  Compare net value.
                    margin = model.expected_margin(seg, shoe, 0, obs, page, guide)
                    affinity_mult = 0.5 + SEG_SHOE_PRIOR.get(seg, {}).get(shoe, 0.5)
                    val = q * margin * page_mult * affinity_mult
                    if guide == "chart":
                        val += 1.5
                    elif guide == "consult":
                        # Each consult uses a scarce slot and costs 7 yuan.
                        val -= 7.0
                        val += 3.0 * keep
                    # Inventory scarcity penalty: don't over-promote a shoe
                    # whose sizes are nearly empty relative to expected sales.
                    if total_stock <= 2:
                        val -= 8.0
                    if val > best_val:
                        best_val = val
                        best = (seg, shoe, page, guide, val)
    if best is None:
        # No stock at all: promote the highest-prior package and rely on
        # regular replenishment / returns.
        seg = max(SEGMENTS, key=lambda s: model.segment_quality(s, obs))
        shoe = max(SHOES, key=lambda sh: SEG_SHOE_PRIOR[seg][sh])
        best = (seg, shoe, "fit", "chart", 0.0)
    return best


def _choose_coupon(obs, model, seg, shoe, page, guide):
    """Small coupon only when the marginal increase in demand is valuable."""
    # Coupons are deducted from every order, including refunded ones before
    # cash-back, so keep them very modest unless the segment is weak.
    base_margin = model.expected_margin(seg, shoe, 0, obs, page, guide)
    if base_margin <= 0:
        return 0
    # The public text says rival currently offers a coupon; matching a small
    # amount is sensible only if rival_offer is not zero and we are demand-
    # constrained.  Our model cannot observe elasticity directly, so use a
    # cautious static rule.
    rival = _num(_dict(obs.get("market")).get("rival_offer_yuan"), 0.0)
    coupon = 0
    if rival >= 10 and model.segment_quality(seg, obs) >= 1.0:
        coupon = int(min(20, max(0, round(rival * 0.5))))
    # Do not sacrifice >5% of final expected margin.
    if coupon > 0:
        new_margin = model.expected_margin(seg, shoe, coupon, obs, page, guide)
        if new_margin < base_margin * 0.94:
            coupon = 0
    return _clamp(coupon, 0, 299)


def _choose_exchange_reserve(obs, model):
    """Reserve slots for exchanges; early handover makes unused reserve fungible."""
    ch = _dict(obs.get("channel"))
    late = bool(ch.get("late_handover", False))
    aftercare = max(0, _int(ch.get("aftercare_due"), 0))
    perm = max(0, _int(ch.get("permanent_slots"), 0))
    temp = max(0, _int(ch.get("temp_slots"), 0))
    total = perm + temp
    if total <= 0:
        return 50
    if not late:
        # Early handover lets unused exchange capacity roll over to pre-sale,
        # so reserving the full day's capacity has no downside.
        return 100
    if aftercare <= 0:
        return 45
    # Size issues are the main exchange-eligible reason.  Keep a reserve that
    # covers a reasonable fraction of expected aftercare, but not too much
    # when handover is late (unused slots are lost).
    size_share = model.size_refund_share()
    desired = int(math.ceil(aftercare * size_share * (0.75 if late else 0.95)))
    pct = int(round(100.0 * desired / total))
    # On late handover days, be more conservative; exchanges that cannot be
    # handled fall back to refunds (which cost reverse shipping anyway).
    if late:
        pct = min(pct, 55)
    return _clamp(pct, 0, 85)


def _choose_agency(obs, model):
    """Bid modestly for next-day agency capacity when workload warrants."""
    ch = _dict(obs.get("channel"))
    ta = _dict(ch.get("tomorrow_agency"))
    pool = max(0, _int(ta.get("pool_slots"), 0))
    min_price = max(0, _int(ta.get("min_yuan_per_slot"), 0))
    if pool <= 0:
        return 0, 0
    # Estimate tomorrow's work: current due aftercare plus normal consult
    # demand.  Buy only a small number relative to capacity.
    due = max(0, _int(ch.get("aftercare_due"), 0))
    perm = max(0, _int(ch.get("permanent_slots"), 0))
    temp = max(0, _int(ch.get("temp_slots"), 0))
    if due <= perm + temp + 2:
        return 0, 0
    slots = min(pool, max(1, int(math.ceil((due - perm - temp) * 0.55))))
    # Bid just above the public minimum; agency is cheap compared with lost
    # orders, but avoid overpaying.
    bid = min_price + 2
    return slots, bid


def _choose_visit(obs, model, seg):
    """Bid for paid first visits only when their expected value covers cost.

    A paid visitor must generate enough expected order contribution to justify
    the bid.  Without a reliable per-visit conversion estimate we therefore
    cap the bid near the likely contribution of a fraction of an order and
    limit daily exposure.
    """
    disc = _dict(obs.get("discovery"))
    wallet_fen = max(0, _int(disc.get("wallet_fen"), 0))
    floor = _int(_dict(disc.get("floor_yuan")).get(seg), 0)
    if wallet_fen <= 0 or floor <= 0:
        return 0, 0
    intent = _num(_dict(disc.get("intent_index")).get(seg), 100.0)
    # Only enter low-floor auctions with normal-or-better intent.
    if floor > 12 or intent < 100:
        return 0, 0
    bid = min(14, floor + 2)
    d = max(1, _int(obs.get("day"), 1))
    remain = max(1, 42 - d + 1)
    wallet_yuan = max(0, wallet_fen // 100)
    cap = min(400, max(0, wallet_yuan // remain))
    if cap < bid:
        return 0, 0
    return bid, cap


def decide(observation):
    """Return an Action dictionary for the current observation."""
    # The runner persists this module for all 42 calls.
    global _MODEL
    try:
        _MODEL
    except NameError:
        _MODEL = StoreModel()
    obs = observation if isinstance(observation, dict) else {}
    day = _int(obs.get("day"), 1)
    if day <= 1 and getattr(_MODEL, "day", 0) != 0:
        _MODEL = StoreModel()
    _MODEL.observe(obs)
    stock = _dict(obs.get("stock"))
    supply = _dict(obs.get("supply"))
    season = _dict(obs.get("season"))

    seg, shoe, page, guide, _val = _choose_audience_shoe_page_guide(obs, _MODEL, stock)
    coupon = _choose_coupon(obs, _MODEL, seg, shoe, page, guide)
    reserve = _choose_exchange_reserve(obs, _MODEL)
    agency_slots, agency_bid = _choose_agency(obs, _MODEL)
    visit_bid, visit_cap = _choose_visit(obs, _MODEL, seg)

    # Aftercare / service posture: favour exchange while stock and reserve
    # exist, otherwise refunds.  Exchanges keep the sale and are usually more
    # valuable than a refund, but require another pair and a slot.
    service = "exchange" if _stock_total(stock, shoe) > 0 and reserve >= 10 else "refund"

    action = {
        "audience": seg,
        "shoe": shoe,
        "page": page,
        "guide": guide,
        "coupon_yuan": int(coupon),
        "service": service,
        "exchange_reserve_pct": int(reserve),
        "agency_slots": int(max(0, agency_slots)),
        "agency_bid_yuan": int(max(0, agency_bid)),
        "visit_bid_yuan": int(max(0, visit_bid)),
        "visit_cap_yuan": int(max(0, visit_cap)),
        "research": False,
    }

    # Research is cheap (750 yuan) relative to the season and gives useful
    # segment-level foot/long-walk information.  Start it immediately when no
    # report is available and nothing is in flight.
    channel = _dict(obs.get("channel"))
    research = _dict(obs.get("research"))
    busy = bool(obs.get("research_busy", False))
    if (not busy and not research and day <= 12):
        action["research"] = True

    # Restock: only one款码 per day.  Do this when expected sell-through is
    # strong and trade-in value is decent.
    restock = _best_restock(stock, supply, season, day)
    if restock is not None and day <= 37:
        action["restock"] = restock

    # Basic action sanitation.
    action["audience"] = action["audience"] if action["audience"] in SEGMENTS else "office"
    action["shoe"] = action["shoe"] if action["shoe"] in SHOES else "flex"
    action["page"] = action["page"] if action["page"] in ("look", "fit", "test") else "look"
    action["guide"] = action["guide"] if action["guide"] in ("none", "chart", "consult") else "none"
    action["service"] = action["service"] if action["service"] in ("refund", "exchange") else "refund"
    action["coupon_yuan"] = _round_int(action.get("coupon_yuan", 0), 0, 299)
    action["exchange_reserve_pct"] = _round_int(action.get("exchange_reserve_pct", 50), 0, 100)
    for k in ("agency_slots", "agency_bid_yuan", "visit_bid_yuan", "visit_cap_yuan"):
        action[k] = max(0, _int(action.get(k, 0), 0))
    return action
