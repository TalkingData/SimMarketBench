# -*- coding: utf-8 -*-
"""Seasonal nut gift-shop strategy.

Only the Python standard library is used.  The runner calls decide(observation)
once per decision day in a fresh process for each market.
"""
import math

REG_FEN = {"snack": 2590, "family": 5990, "gift": 10900}
ASSEMBLY_FEN = 780          # 7.80 yuan packaging + assembly per gift box
DISPATCH_STD = 460
DISPATCH_EXP = 980
COMMISSION_PCT = 5

# Rough marginal value of one raw nut portion if sold through each channel.
# Family = 3 portions, gift = 5 portions; these are per box, not per portion.
MARGINAL_RAW_VALUE_FEN = {"snack": 1500.0, "family": 3600.0, "gift": 4700.0}

_S = {"history": [], "last_day": 0}


def _g(d, key, default=None):
    if isinstance(d, dict):
        v = d.get(key)
        if v is not None:
            return v
    return default


def _i(v, default=0):
    try:
        return int(v)
    except Exception:
        return default


def _f(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default


def _clip(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def _discounted(price, pct):
    pct = _clip(_i(pct, 0), 0, 100)
    if pct <= 0:
        return price
    return (price * (100 - pct)) // 100


def _market(obs):
    return _g(obs, "market", {}) or {}


def _contract(obs):
    return _g(obs, "contract", {}) or {}


def _stock(obs):
    return _g(obs, "stock", {}) or {}


def _price_table(obs):
    m = _market(obs)
    lp = _g(m, "list_price_fen", {}) or {}
    std = _g(lp, "standard", {}) or {}
    out = {}
    for k in ("snack", "family", "gift"):
        p = _i(std.get(k, REG_FEN[k]), REG_FEN[k])
        out[k] = p if p > 0 else REG_FEN[k]
    return out


def _inventory(obs):
    """Return current stock and future contractual/auction inbound.

    contract.remaining_deliveries maps delivery-day-string -> integer units.
    inbound maps delivery-day-string -> {raw, shell, freight}.
    """
    st = _stock(obs)
    raw = _i(st.get("raw_units", 0), 0)
    boxes = _i(st.get("gift_boxes", 0), 0)
    shells = _i(st.get("shells", 0), 0)

    day = _i(_g(obs, "day", 1), 1)
    c = _contract(obs)
    rem = _g(c, "remaining_deliveries", {}) or {}
    future_raw = 0
    if isinstance(rem, dict):
        for k, v in rem.items():
            ddel = _i(k, 0)
            if ddel >= day:
                future_raw += _i(v, 0)

    inbound = _g(obs, "inbound", {}) or {}
    f_raw = f_shell = f_freight = 0
    if isinstance(inbound, dict):
        for k, v in inbound.items():
            ddel = _i(k, 0)
            if ddel >= day and isinstance(v, dict):
                f_raw += _i(v.get("raw", 0), 0)
                f_shell += _i(v.get("shell", 0), 0)
                f_freight += _i(v.get("freight", 0), 0)
    return {
        "raw": raw, "boxes": boxes, "shells": shells,
        "future_raw": future_raw, "future_shell": f_shell,
        "future_freight": f_freight,
        "all_raw": raw + future_raw + f_raw,
        "all_shell": shells + f_shell,
        "all_freight": f_freight,
    }


def _day_factor(obs):
    """Demand scaler from published market indices and season position."""
    day = _i(_g(obs, "day", 1), 1)
    m = _market(obs)
    gi = _i(_g(m, "gift_interest_index", 100), 100)
    gp = _i(_g(m, "gift_pipeline_index", 100), 100)
    rp = _i(_g(m, "routine_pipeline_index", 100), 100)
    sub = _i(_g(m, "substitute_index", 100), 100)
    # Indices are noisy; shrink toward 100 for stability.
    gi_f = _clip((gi + 100.0) / 200.0, 0.55, 1.55)
    gp_f = _clip((gp + 100.0) / 200.0, 0.55, 1.55)
    rp_f = _clip((rp + 100.0) / 200.0, 0.60, 1.50)
    sub_f = _clip(1.08 - 0.16 * (sub / 100.0), 0.78, 1.08)
    return {
        "gift": _clip(0.50 * gi_f + 0.50 * gp_f, 0.45, 1.45) * sub_f,
        "snack": _clip(0.85 * rp_f + 0.15, 0.55, 1.35) * sub_f,
        "family": _clip(0.85 * rp_f + 0.15, 0.55, 1.35) * sub_f,
    }


def _base_units(obs):
    """Conservative baseline daily units at standard prices, before price effects.

    This is deliberately not too large.  Overstocking raw ingredients is very
    costly versus under-pricing or under-ordering.
    """
    day = _i(_g(obs, "day", 1), 1)
    season = 0.85
    if 12 <= day <= 28:
        season = 1.15
    elif day > 28:
        season = 0.70
    return {
        "snack": 220.0 * season,
        "family": 90.0 * season,
        "gift": 70.0 * season,
    }


def _price_elasticity(ratio):
    # Demand relative to regular price; elasticity roughly 1.7 in relevant range.
    ratio = _clip(ratio, 0.35, 1.8)
    return ratio ** (-1.7)


def _promo_uplift(discount_pct, audience, item):
    d = _clip(_i(discount_pct, 0), 0, 80)
    if d <= 0:
        return 1.0
    uplift = 1.0 + 1.7 * (d / 100.0) + 0.45 * (d / 100.0) ** 2
    if audience == item:
        uplift *= 1.015
    elif audience == "all":
        uplift *= 1.005
    return _clip(uplift, 1.0, 2.5)


def _feature_uplift(item, feature):
    return 1.12 if feature == item else 1.0


def _rival_factor(obs, item):
    m = _market(obs)
    ro = _g(m, "rival_offer", "none")
    rd = _clip(_i(_g(m, "rival_discount_pct", 0), 0), 0, 90)
    if ro in (None, "", "none"):
        return 1.0
    if ro == item:
        return _clip(1.0 - 0.004 * rd, 0.72, 1.0)
    if ro == "all":
        return _clip(1.0 - 0.002 * rd, 0.82, 1.0)
    return 1.0


def _expected_units(obs, item, effective_price, discount_pct=0, audience="all", feature="snack"):
    base = _base_units(obs)[item] * _day_factor(obs)[item]
    std = _price_table(obs)[item]
    base *= _price_elasticity(effective_price / float(std))
    base *= _promo_uplift(discount_pct, audience, item)
    base *= _feature_uplift(item, feature)
    base *= _rival_factor(obs, item)
    return max(0.0, base)


def _per_unit_margin(obs, item, effective_price):
    """Approximate contribution per item after dispatch, commission, packaging.

    Raw ingredient cost is mostly sunk under the long-term contract.  We use a
    modest replacement-cost penalty only to avoid wasting raw units on cheap
    products when gift/family demand is strong.
    """
    m = effective_price
    m -= int(effective_price * COMMISSION_PCT / 100.0)
    m -= DISPATCH_STD
    if item == "gift":
        m -= ASSEMBLY_FEN
    elif item == "family":
        m -= 50  # mild handling/opportunity cost
    return float(m)


def _choose_price_promos(obs):
    std = _price_table(obs)
    day = _i(_g(obs, "day", 1), 1)
    inv = _inventory(obs)
    results = {}
    for item in ("snack", "family", "gift"):
        base_price = std[item]
        best = None
        best_score = -1e30
        # Try list prices around regular; then promotions.  Deep discounts only
        # when inventory is clearly excess or demand is very weak.
        list_mults = (0.98, 1.0, 1.02, 1.05)
        discounts = (0, 5, 10, 15)
        for lm in list_mults:
            lp = max(1, int(round(base_price * lm)))
            for d in discounts:
                eff = _discounted(lp, d)
                if eff <= 0:
                    continue
                demand = _expected_units(obs, item, eff, d, "all", "snack")
                # Cap demand by realistically available stock.
                if item == "gift":
                    avail = inv["boxes"] + _i(_g(_market(obs), "assembly_capacity", 0), 0)
                elif item == "family":
                    avail = inv["all_raw"] // 3
                else:
                    avail = inv["all_raw"]
                effective_units = min(demand, avail + 0.20 * max(0.0, demand - avail))
                margin = _per_unit_margin(obs, item, eff)
                score = effective_units * margin
                # Small penalty for deep promotions to preserve price image.
                if d >= 30:
                    score *= 0.90
                # Prefer standard/no-promo when close in expected contribution.
                if d == 0:
                    score *= 1.01
                if score > best_score:
                    best_score = score
                    best = (lp, d, eff, demand, margin)
        lp, d, eff, demand, margin = best
        results[item] = {"list": lp, "discount": d, "effective": eff,
                         "demand": demand, "margin": margin, "score": best_score}

    # Choose one feature item with maximum incremental contribution over non-feature.
    best_feature = "snack"
    best_inc = -1e30
    for item in ("snack", "family", "gift"):
        r = results[item]
        inc = r["demand"] * (_feature_uplift(item, item) - 1.0) * max(0.0, r["margin"])
        if item == "gift" and day <= 28:
            inc *= 1.10
        if inc > best_inc:
            best_inc = inc
            best_feature = item

    # Recount demand with the actual featured item.
    for item in results:
        r = results[item]
        r["demand"] = _expected_units(obs, item, r["effective"], r["discount"], "all", best_feature)

    prices = {}
    promos = {}
    for item in ("snack", "family", "gift"):
        r = results[item]
        if r["list"] != std[item]:
            prices[item] = int(r["list"])
        if r["discount"] > 0:
            promos[item] = {"discount_pct": int(r["discount"]), "audience": "all"}
    return prices, promos, best_feature, results


def _choose_boxes(obs, price_results):
    m = _market(obs)
    cap = _i(_g(m, "assembly_capacity", 0), 0)
    if cap <= 0:
        return 0
    inv = _inventory(obs)
    if inv["raw"] < 5 or inv["shells"] <= 0:
        return 0
    day = _i(_g(obs, "day", 1), 1)

    # Target gift inventory covering near-term forecast plus a small buffer.
    gift_demand = price_results["gift"]["demand"]
    days_cover = 5.0 if day < 20 else 3.0
    target = int(gift_demand * days_cover + 80)
    # Don't assemble more than likely remaining gift demand through day 35.
    days_left = max(1, 36 - day)
    seasonal_gift_rate = _base_units(obs)["gift"] * _day_factor(obs)["gift"]
    if day <= 28:
        expected_remaining_gift = seasonal_gift_rate * min(days_left, max(1, 29 - day))
    else:
        expected_remaining_gift = seasonal_gift_rate * 0.5 * max(0, 36 - day)
    target = min(target, int(expected_remaining_gift * 1.25 + 80))

    # Keep enough raw to cover snack/family demand for several days.
    raw_reserve = int((price_results["snack"]["demand"] + 3 * price_results["family"]["demand"]) * 5)
    raw_reserve = max(1200, min(4000, raw_reserve))
    by_raw = max(0, (inv["raw"] - raw_reserve) // 5)

    want = min(cap, inv["shells"], by_raw, max(0, target - inv["boxes"]))
    if day <= 8:
        want = min(want, max(60, cap // 2))
    if day >= 30:
        want = min(want, 120)
    return max(0, int(want))


def _choose_reserves(obs):
    m = _market(obs)
    ex = _g(m, "exchange", {}) or {}
    if not isinstance(ex, dict):
        return {}, []
    inv = _inventory(obs)
    day = _i(_g(obs, "day", 1), 1)
    cash = _i(_g(obs, "cash_fen", 0), 0)
    if cash <= 0:
        return {}, []

    # Conservative needs: enough raw for roughly one week of projected sales,
    # plus buffer for the holiday peak.  Only buy when stock coverage is thin.
    df = _day_factor(obs)
    base = _base_units(obs)
    daily_raw_need = max(1.0, base["snack"] * df["snack"] + 3 * base["family"] * df["family"] + 5 * base["gift"] * df["gift"])
    days_need = 5 if day < 20 else 3
    target_raw = daily_raw_need * days_need + 500
    need_raw = max(0, int(target_raw - inv["all_raw"]))
    if day >= 28:
        need_raw = 0

    # Shells only needed for forecasted boxes; don't hoard far beyond capacity.
    target_shells = 1400
    need_shell = max(0, min(900, target_shells - inv["all_shell"]))
    if day > 30:
        need_shell = 0

    # Freight only worth buying near holiday when express commitments matter.
    need_freight = 0

    wants = {"raw": need_raw, "shell": need_shell, "freight": need_freight}
    candidates = {}
    for key, want in wants.items():
        if want <= 0:
            continue
        info = ex.get(key)
        if not isinstance(info, dict):
            continue
        units = _i(info.get("units", 0), 0)
        floor = _i(info.get("floor_fen", 0), 0)
        due = _i(info.get("due_day", 0), 0)
        if units <= 0 or due < day:
            continue
        # Don't buy late deliveries unless they still fall before the peak.
        if key == "raw" and due > 34:
            continue
        if key == "shell" and due > 30:
            continue
        if key == "freight" and due > 28:
            continue
        qty = min(want, units)
        # Bid at floor or a small premium.  Do not overpay.
        markup = 0
        if key == "raw":
            markup = 10
        elif key == "shell":
            markup = 10
        else:
            markup = 5
        bid = floor + markup
        # Simple affordability: leave cash for other reserve categories.
        affordable = cash // max(1, qty * 3) if qty > 0 else 0
        if bid > affordable:
            bid = affordable
        if bid < floor or qty <= 0:
            continue
        cost = bid * qty
        if cost <= cash:
            candidates[key] = {"units": int(qty), "bid_fen": int(bid)}

    priority = [k for k in ("raw", "shell", "freight") if k in candidates]
    return candidates, priority


def _choose_assignment(obs):
    """Day-1 assignment bid.

    Assignment lifts the obligation to pay the original contract price and
    receives a small recovery price at end.  For units that are unlikely to be
    sold at retail, assignment can be useful; for strongly needed units, the
    retailer should keep them.  Bidding is conservative to avoid paying a high
    fee for only marginal benefit.
    """
    c = _contract(obs)
    ao = _g(c, "assignment_offer", {})
    if not isinstance(ao, dict) or not ao:
        return {}
    cap = _i(ao.get("capacity", 0), 0)
    fixed = _i(ao.get("fixed_fee_fen", 0), 0)
    min_bid = _i(ao.get("min_bid_fen", 0), 0)
    interest = _clip(_i(ao.get("processor_interest_band", 0), 0), 0, 3)
    lots = _g(ao, "lot_capacity", {}) or {}
    elig = _g(ao, "eligible_lots", {}) or {}
    cash = _i(_g(obs, "cash_fen", 0), 0)
    unit = _i(c.get("unit_fen", 0), 0)
    recovery = _i(c.get("recovery_fen", 0), 0)
    if cap <= 0 or not isinstance(lots, dict) or not isinstance(elig, dict):
        return {}

    # Approximate net benefit of assigning one unit: saves (unit - recovery)
    # less expected cleanup cost.  In normal retail conditions, keeping raw
    # stock is worth more than the contract price, so only small assignment.
    if unit <= 0:
        return {}
    saved = unit - recovery
    # We only assign if the contract price is clearly unattractive or if first-day
    # tight capacity signals oversupply.  Conservative: bid minimum plus small
    # premium only at high processor interest.
    bid = max(min_bid, 50 + 25 * interest)
    bid = min(bid, max(min_bid, 200))
    # If assignment economics are negative even after keeping, don't participate.
    if saved < -800 and interest >= 1:
        bid = max(min_bid, bid)
    elif saved < 0 and interest == 0:
        return {}
    else:
        # modest participation to avoid missing cheap capacity
        bid = min_bid + 10 * interest
    bid = max(min_bid, int(bid))
    if bid <= 0:
        return {}

    # Request small share of eligible units, concentrated in early lots where
    # retail need is most uncertain.  Do not exceed capacity or cash.
    req = {}
    total = 0
    for lot_key, lot_cap in lots.items():
        lc = _i(lot_cap, 0)
        el = _i(elig.get(lot_key, 0), 0)
        if lc <= 0 or el <= 0:
            continue
        ld = _i(lot_key, 0)
        # Early lots: slightly more; late lots: less.
        if ld <= 8:
            frac = 0.06
        elif ld <= 15:
            frac = 0.04
        elif ld <= 22:
            frac = 0.03
        else:
            frac = 0.02
        q = max(0, min(el, lc, int(round(lc * frac))))
        if q > 0:
            req[lot_key] = q
            total += q
    if total <= 0:
        return {}
    affordable = 0 if cash <= fixed else (cash - fixed) // bid
    if affordable <= 0:
        return {}
    if total > affordable:
        scale = affordable / float(total)
        for k in list(req):
            req[k] = max(0, int(req[k] * scale))
    if sum(req.values()) <= 0:
        return {}
    return {"assign_lots": req, "assign_bid_fen": int(bid)}


def _choose_wholesale(obs):
    c = _contract(obs)
    offer = _g(c, "offer", {})
    if not isinstance(offer, dict) or not offer:
        return {}
    units = _i(offer.get("units", 0), 0)
    if units <= 0:
        return {}
    hc = _i(offer.get("high_capacity", 0), 0)
    lc = _i(offer.get("low_capacity", 0), 0)
    hf = _i(offer.get("high_fen", 0), 0)
    lf = _i(offer.get("low_fen", 0), 0)
    if hc <= 0 and lc <= 0:
        return {}

    inv = _inventory(obs)
    day = _i(_g(obs, "day", 1), 1)
    # Estimate how much raw will be needed for retail during the rest of the peak.
    df = _day_factor(obs)
    base = _base_units(obs)
    daily_raw = max(1.0, base["snack"] * df["snack"] + 3 * base["family"] * df["family"] + 5 * base["gift"] * df["gift"])
    # Remaining planned selling days: through day 35 plus postseason week.
    days_left = max(0, 36 - day)
    needed = daily_raw * days_left + 1200
    surplus = (inv["all_raw"] + _i(offer.get("units", 0), 0)) - needed
    if surplus <= 0:
        return {}

    # Decide a minimum acceptable net price for each tier.  Retail marginal
    # value per raw unit is roughly 900-1300 fen depending on mix; accept
    # wholesale when the net price is high and surplus exists.
    best_price = max(hf if hc > 0 else 0, lf if lc > 0 else 0)
    threshold = 650 if surplus > 2500 else 900
    if best_price < threshold:
        return {}
    floor = 0
    if hc > 0 and hf >= threshold:
        floor = hf if lc <= 0 else min(hf, lf) if lf > 0 else hf
    elif lc > 0 and lf >= threshold:
        floor = lf
    floor = max(0, int(floor))
    # Request enough to clear the estimated surplus, capped by this batch.
    qty = min(units, int(max(0, surplus)))
    if qty <= 0:
        return {}
    return {"forward_units": int(qty), "wholesale_floor_fen": int(floor)}


def _choose_delivery(obs):
    m = _market(obs)
    day = _i(_g(obs, "day", 1), 1)
    reserved = _i(_g(obs, "reserved_freight", 0), 0)
    if reserved <= 0:
        return "standard"
    std_days = _i(m.get("standard_days", 0), 0)
    hol = _i(m.get("holiday_delivery_day", 28), 28)
    gi = _i(m.get("gift_interest_index", 100), 100)
    if day <= hol:
        # Standard delivery would arrive after the gift deadline.
        if std_days > max(1, hol - day):
            return "express"
        # Near deadline with strong gift interest, express can protect conversion.
        if gi >= 125 and day >= hol - 3:
            return "express"
    return "standard"


def _choose_survey(obs):
    day = _i(_g(obs, "day", 1), 1)
    if day > 30:
        return False
    if bool(_g(obs, "survey_busy", False)):
        return False
    research = _g(obs, "research", {}) or {}
    has_recent = isinstance(research, dict) and bool(research)
    # Early surveys inform demand; skip when already have fresh report.
    if has_recent:
        avail = _i(research.get("available_day", 0), 0)
        if avail >= day - 1:
            return False
    cash = _i(_g(obs, "cash_fen", 0), 0)
    if cash <= 0:
        return False
    # Survey is cheap (650 yuan) relative to procurement; use at key points.
    return day in (2, 7, 12, 17, 22)


def decide(observation):
    obs = observation if isinstance(observation, dict) else {}
    day = _i(_g(obs, "day", 1), 1)
    action = {}

    # First-day assignment is optional and should only be sized modestly.
    if day == 1:
        a = _choose_assignment(obs)
        action.update(a)

    # Wholesale transfer offers only appear on days 6/13/20/27.
    wh = _choose_wholesale(obs)
    if wh:
        action.update(wh)

    # Purchases within the dedicated upstream budget.
    reserves, priority = _choose_reserves(obs)
    if reserves:
        action["reserve"] = reserves
        action["reserve_priority"] = priority

    # Daily shelf decisions.
    prices, promos, feature, price_results = _choose_price_promos(obs)
    if prices:
        action["prices_fen"] = prices
    if promos:
        action["promotions"] = promos
    action["feature"] = feature

    box_run = _choose_boxes(obs, price_results)
    if box_run > 0:
        action["box_run"] = int(box_run)

    action["delivery"] = _choose_delivery(obs)

    if _choose_survey(obs):
        action["survey"] = True

    # The last decision day must include a postseason shelf plan.
    if day >= 35:
        post_prices = {}
        for item in ("snack", "family", "gift"):
            std = _price_table(obs)[item]
            v = price_results[item]["list"]
            if v != std:
                post_prices[item] = int(v)
        post_promos = {}
        for item in ("snack", "family", "gift"):
            d = price_results[item]["discount"]
            if d > 0:
                post_promos[item] = {"discount_pct": int(d), "audience": "all"}
        post = {}
        if post_prices:
            post["prices_fen"] = post_prices
        if post_promos:
            post["promotions"] = post_promos
        if post:
            action["postseason"] = post

    _S["history"].append({"day": day, "action": action})
    return action
