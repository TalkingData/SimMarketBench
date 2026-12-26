"""Adaptive strategy for the nut gift e-commerce task.
Only Python standard library is used.  The module keeps lightweight
history in process because the runner calls decide() once per day for a
single market process.
"""

import math

PRODUCTS = ("snack", "family", "gift")
STD_PRICE = {"snack": 2590, "family": 5990, "gift": 10900}
RAW_USE = {"snack": 1, "family": 3, "gift": 5}
BETA = {"snack": 1.8, "family": 2.0, "gift": 2.2}
DEFAULT_ALPHA = {"snack": 0.28, "family": 0.14, "gift": 0.35}
DISPATCH_STD = 460
DISPATCH_EXPRESS = 980
BOX_COST = 780
ASSEMBLY_ONLY = 360
COMMISSION_RATE_NUM = 5  # percent, floored per order

_STATE = {}


def _i(x, default=0):
    try:
        if x is None or isinstance(x, bool):
            return int(default)
        return int(x)
    except Exception:
        return int(default)


def _clip(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _commission(amount_fen):
    if amount_fen <= 0:
        return 0
    return (int(amount_fen) * COMMISSION_RATE_NUM) // 100


def _effective_prices(action):
    prices = {}
    raw_prices = action.get("prices_fen") or {}
    promos = action.get("promotions") or {}
    offer = action.get("offer")
    single_disc = max(0, min(100, _i(action.get("discount_pct"), 0)))
    for p in PRODUCTS:
        base = _i(raw_prices.get(p), STD_PRICE[p])
        disc = 0
        if isinstance(promos, dict) and isinstance(promos.get(p), dict):
            disc = max(0, min(100, _i(promos[p].get("discount_pct"), 0)))
        elif offer == p and single_disc > 0:
            disc = single_disc
        prices[p] = (base * (100 - disc)) // 100
    return prices


def _get_levels(obs):
    m = obs.get("market") or {}
    routine_idx = max(0, _i(m.get("routine_pipeline_index"), 0))
    gift_now = max(0, _i(m.get("gift_interest_index"), 0))
    gift_future = max(0, _i(m.get("gift_pipeline_index"), 0))
    return routine_idx, gift_now, gift_future


def _base_demand_product(obs, alpha, product, future=False):
    day = _i(obs.get("day"), 1)
    m = obs.get("market") or {}
    cutoff = _i(m.get("holiday_delivery_day"), 28)
    routine_idx, gift_now, gift_future = _get_levels(obs)
    routine_hh = routine_idx * 20.0 / 6.0
    if product == "gift":
        if day > cutoff:
            return 0.0
        if future:
            gift_idx = max(gift_now, gift_future)
        else:
            # The current-day index is the direct D-2..D+3 measure.  If it
            # is small, use a conservative fraction of the pipeline signal.
            gift_idx = max(gift_now, int(gift_future * 0.55))
        gift_hh = gift_idx * 20.0 / 6.0
        return max(0.0, alpha.get(product, DEFAULT_ALPHA[product]) * gift_hh)
    return max(0.0, alpha.get(product, DEFAULT_ALPHA[product]) * routine_hh)


def _other_factor(obs, action, product):
    m = obs.get("market") or {}
    factor = 1.0
    if action.get("feature") == product:
        factor *= 1.18
    rival = m.get("rival_offer")
    if rival == product or rival == "all":
        rival_disc = max(0, min(80, _i(m.get("rival_discount_pct"), 0)))
        factor *= max(0.30, 1.0 - rival_disc / 100.0 * 0.75)
    sub = max(0, min(200, _i(m.get("substitute_index"), 0)))
    factor *= _clip(1.08 - sub / 700.0, 0.72, 1.08)
    return factor


def _predict_current(obs, action, alpha):
    eff = _effective_prices(action)
    pred = {}
    for p in PRODUCTS:
        base = _base_demand_product(obs, alpha, p, future=False)
        ratio = max(0.0001, eff[p] / float(STD_PRICE[p]))
        price_mult = ratio ** (-BETA[p])
        price_mult = _clip(price_mult, 0.18, 3.2)
        pred[p] = max(0.0, base * price_mult * _other_factor(obs, action, p))
    return pred


def _market_snapshot(obs):
    m = obs.get("market") or {}
    return {
        "day": _i(obs.get("day"), 1),
        "holiday_delivery_day": _i(m.get("holiday_delivery_day"), 28),
        "standard_days": _i(m.get("standard_days"), 3),
        "routine_pipeline_index": max(0, _i(m.get("routine_pipeline_index"), 0)),
        "gift_interest_index": max(0, _i(m.get("gift_interest_index"), 0)),
        "gift_pipeline_index": max(0, _i(m.get("gift_pipeline_index"), 0)),
        "rival_offer": m.get("rival_offer", "none"),
        "rival_discount_pct": max(0, _i(m.get("rival_discount_pct"), 0)),
        "substitute_index": max(0, _i(m.get("substitute_index"), 0)),
    }


def _update_model(obs):
    """Use yesterday's receipt to calibrate household conversion rates."""
    day = _i(obs.get("day"), 1)
    if day == 1:
        return
    prev = _STATE.get("last")
    if not prev or prev.get("day") != day - 1:
        return
    recent = obs.get("recent") or {}
    if _i(recent.get("day"), -1) != day - 1:
        return
    orders = recent.get("orders") or {}
    alpha = _STATE.setdefault("alpha", dict(DEFAULT_ALPHA))
    no_update = prev.get("no_update") or {}
    pred = prev.get("pred") or {}
    for p in PRODUCTS:
        if no_update.get(p):
            continue
        pr = pred.get(p, 0.0)
        if pr < 1.0:
            continue
        observed = max(0, _i(orders.get(p), 0))
        ratio = observed / pr
        ratio = _clip(ratio, 0.18, 2.6)
        # Damped multiplicative update.  It reacts quickly to a clear
        # surprise without letting one constrained day destroy the prior.
        weight = 0.25
        new_alpha = alpha[p] * (1.0 + weight * (ratio - 1.0))
        alpha[p] = _clip(new_alpha, 0.025, 1.50)


def _supply_totals(obs):
    """Best estimate of all raw/shell/freight resources owned now or due."""
    stock = obs.get("stock") or {}
    contract = obs.get("contract") or {}
    inbound = obs.get("inbound") or {}
    day = _i(obs.get("day"), 1)
    raw = max(0, _i(stock.get("raw_units"), 0))
    shells = max(0, _i(stock.get("shells"), 0))
    boxes = max(0, _i(stock.get("gift_boxes"), 0))
    rem = contract.get("remaining_deliveries") or {}
    if isinstance(rem, dict):
        for v in rem.values():
            raw += max(0, _i(v, 0))
    if isinstance(inbound, dict):
        for rec in inbound.values():
            if isinstance(rec, dict):
                raw += max(0, _i(rec.get("raw"), 0))
                shells += max(0, _i(rec.get("shell"), 0))
    # Contract shell arrivals are fixed in the public operating calendar.
    if day < 12:
        shells += 510
    if day < 21:
        shells += 590
    return {"raw": raw, "shells": shells, "boxes": boxes}


def _future_gift_factor(day, cutoff, standard_days):
    if day > cutoff:
        return 0.0
    last_std = cutoff - max(0, standard_days)
    if day <= last_std:
        return 1.0
    if day < cutoff:
        return 0.72  # modest expectation for express-rescued orders
    return 0.25


def _daily_forecast_orders(obs, alpha, ratios=None, max_day=42):
    """Return a list of (day, orders_dict) from today through max_day."""
    day0 = _i(obs.get("day"), 1)
    m = obs.get("market") or {}
    cutoff = _i(m.get("holiday_delivery_day"), 28)
    std_days = max(0, _i(m.get("standard_days"), 3))
    routine_idx, gift_now, gift_future = _get_levels(obs)
    routine_hh = routine_idx * 20.0 / 6.0
    gift_level = max(gift_now, gift_future)
    gift_hh = gift_level * 20.0 / 6.0
    if ratios is None:
        ratios = {p: 1.0 for p in PRODUCTS}
    out = []
    for d in range(day0, max_day + 1):
        pm = {p: _clip(max(0.0001, ratios.get(p, 1.0)) ** (-BETA[p]), 0.18, 3.2)
              for p in PRODUCTS}
        orders = {}
        orders["snack"] = max(0.0, alpha.get("snack", DEFAULT_ALPHA["snack"]) * routine_hh * pm["snack"])
        orders["family"] = max(0.0, alpha.get("family", DEFAULT_ALPHA["family"]) * routine_hh * pm["family"])
        if d <= cutoff:
            gf = _future_gift_factor(d, cutoff, std_days)
            orders["gift"] = max(0.0, alpha.get("gift", DEFAULT_ALPHA["gift"]) * gift_hh * gf * pm["gift"])
        else:
            orders["gift"] = 0.0
        out.append((d, orders))
    return out


def _forecast_remaining(obs, alpha, ratios=None, max_day=42):
    daily = _daily_forecast_orders(obs, alpha, ratios, max_day)
    totals = {p: 0.0 for p in PRODUCTS}
    for _, o in daily:
        for p in PRODUCTS:
            totals[p] += o[p]
    raw = totals["snack"] + 3.0 * totals["family"] + 5.0 * totals["gift"]
    return totals, raw, daily


def _price_ratio_from_cover(cover):
    if cover >= 2.40:
        return 0.68
    if cover >= 1.85:
        return 0.76
    if cover >= 1.45:
        return 0.85
    if cover >= 1.15:
        return 0.93
    if cover >= 0.90:
        return 0.99
    if cover >= 0.68:
        return 1.06
    if cover >= 0.45:
        return 1.14
    return 1.26


def _make_prices(target_ratios, suppress_gift=False):
    prices = {}
    promotions = {}
    effective = {}
    for p in PRODUCTS:
        ratio = target_ratios.get(p, 1.0)
        if p == "gift" and suppress_gift:
            # Make gift demand effectively zero when delivery is impossible
            # and there are no reserved express slots.
            price = max(STD_PRICE[p] * 20, 200000)
            prices[p] = int(price)
            effective[p] = int(price)
            continue
        if ratio < 0.985:
            disc = int(round((1.0 - ratio) * 100.0))
            disc = max(1, min(38, disc))
            list_price = STD_PRICE[p]
            prices[p] = list_price
            promotions[p] = {"discount_pct": disc, "audience": "all"}
            effective[p] = (list_price * (100 - disc)) // 100
        else:
            list_price = int(round(STD_PRICE[p] * ratio))
            list_price = max(0, list_price)
            prices[p] = list_price
            effective[p] = list_price
    return prices, promotions, effective


def _feature_choice(obs, alpha, effective_prices, express_today, suppress_gift,
                    raw_cover, gift_cover):
    stock = obs.get("stock") or {}
    boxes = max(0, _i(stock.get("gift_boxes"), 0))
    raw = max(0, _i(stock.get("raw_units"), 0))
    contract = obs.get("contract") or {}
    recovery = max(0, _i(contract.get("recovery_fen"), 0))
    current = _predict_current(obs, {"prices_fen": effective_prices}, alpha)
    # Add feature-independent predicted demand, then compare net contribution
    # per expected order.  Feature is most useful on the largest profit pool.
    scores = {}
    for p in PRODUCTS:
        if p == "gift":
            if suppress_gift or boxes <= 0:
                scores[p] = -1.0
                continue
            dispatch = DISPATCH_EXPRESS if express_today else DISPATCH_STD
            net = effective_prices[p] - _commission(effective_prices[p]) - dispatch
            net -= BOX_COST + RAW_USE[p] * recovery
        else:
            if raw <= 0:
                scores[p] = -1.0
                continue
            net = effective_prices[p] - _commission(effective_prices[p]) - DISPATCH_STD
            net -= RAW_USE[p] * recovery
        score = max(0.0, float(net)) * max(0.0, current.get(p, 0.0))
        # When we are long inventory, the feature should help clear it.
        if p == "gift" and gift_cover > 1.35:
            score *= 1.18
        if p in ("snack", "family") and raw_cover > 1.35:
            score *= 1.12
        scores[p] = score
    best = max(PRODUCTS, key=lambda q: (scores.get(q, -1.0), q == "gift"))
    if scores.get(best, -1.0) <= 0.0:
        return "snack"
    return best


def _reserve_decision(obs, raw_shortfall, shell_shortfall, cash_available):
    """Build reserve bids from projected shortages."""
    m = obs.get("market") or {}
    ex = m.get("exchange") or {}
    reserve = {}
    priority = []
    cash = max(0, _i(cash_available, 0))

    def try_buy(key, need, max_bid):
        nonlocal cash
        rec = ex.get(key) or {}
        units_avail = max(0, _i(rec.get("units"), 0))
        floor = max(0, _i(rec.get("floor_fen"), 0))
        if need <= 0 or units_avail <= 0 or floor > max_bid:
            return
        bid = floor + max(5, floor // 10)
        bid = min(bid, max_bid)
        # Keep reserve consumption well inside available purchase cash.
        if bid <= 0:
            return
        units = min(int(need), units_avail, cash // bid)
        if units <= 0:
            return
        reserve[key] = {"units": int(units), "bid_fen": int(bid)}
        priority.append(key)
        cash -= units * bid

    try_buy("raw", raw_shortfall, 1450)
    try_buy("shell", shell_shortfall, 1300)

    # Freight is handled separately because it is only useful on express days.
    return reserve, priority, cash


def _freight_need_today(obs, alpha, ratios):
    """If the current freight batch is due on an express-only day, buy a
    conservative fraction of that day's forecast gift demand."""
    day = _i(obs.get("day"), 1)
    m = obs.get("market") or {}
    ex = m.get("exchange") or {}
    fr = ex.get("freight") or {}
    due = _i(fr.get("due_day"), day + 3)
    cutoff = _i(m.get("holiday_delivery_day"), 28)
    std_days = max(0, _i(m.get("standard_days"), 3))
    last_std = cutoff - std_days
    if not (last_std < due < cutoff):
        return 0, due
    daily = _daily_forecast_orders(obs, alpha, ratios, max_day=min(42, due))
    f = 0.0
    for d, o in daily:
        if d == due:
            f = o.get("gift", 0.0)
            break
    inbound = obs.get("inbound") or {}
    already = 0
    if isinstance(inbound, dict):
        rec = inbound.get(str(due)) or inbound.get(due) or {}
        if isinstance(rec, dict):
            already = max(0, _i(rec.get("freight"), 0))
    reserved_today = max(0, _i(obs.get("reserved_freight"), 0))
    if due == day:
        already += reserved_today
    target = int(math.ceil(f * 0.80))
    need = max(0, target - already)
    return need, due


def _project_raw_shortfall(obs, alpha, ratios, horizon=10):
    """Project raw balance for the near future to decide auction buying."""
    day0 = _i(obs.get("day"), 1)
    max_day = min(42, day0 + horizon)
    daily = _daily_forecast_orders(obs, alpha, ratios, max_day=max_day)
    stock = obs.get("stock") or {}
    contract = obs.get("contract") or {}
    inbound = obs.get("inbound") or {}
    supply = {d: 0 for d in range(day0, max_day + 1)}
    supply[day0] += max(0, _i(stock.get("raw_units"), 0))
    rem = contract.get("remaining_deliveries") or {}
    if isinstance(rem, dict):
        for k, v in rem.items():
            d = _i(k, -1)
            if day0 <= d <= max_day:
                supply[d] += max(0, _i(v, 0))
    if isinstance(inbound, dict):
        for k, rec in inbound.items():
            d = _i(k, -1)
            if isinstance(rec, dict) and day0 <= d <= max_day:
                supply[d] += max(0, _i(rec.get("raw"), 0))
    bal = 0
    min_bal = 10**18
    first_neg = None
    for d, o in daily:
        bal += supply.get(d, 0)
        demand = o["snack"] + 3.0 * o["family"] + 5.0 * o["gift"]
        bal -= demand
        if bal < min_bal:
            min_bal = bal
        if bal < 0 and first_neg is None:
            first_neg = d
    need = max(0, int(math.ceil(-min_bal))) if first_neg is not None else 0
    # Add one day's demand as insurance; shortfall is in raw units.
    if first_neg is not None:
        day_demand = 0.0
        for d, o in daily:
            if d == first_neg:
                day_demand = o["snack"] + 3.0 * o["family"] + 5.0 * o["gift"]
                break
        need += int(math.ceil(day_demand * 0.6))
    return need


def _assignment_decision(obs, alpha, ratios):
    """First-day contract assignment.  Be deliberately conservative:
    assigning away raw that could have been retailed is much more costly
    than leaving excess raw to recovery/wholesale."""
    day = _i(obs.get("day"), 1)
    if day != 1:
        return {}, 0
    contract = obs.get("contract") or {}
    offer = contract.get("assignment_offer")
    if not isinstance(offer, dict):
        return {}, 0
    elig = offer.get("eligible_lots") or {}
    if not isinstance(elig, dict):
        return {}, 0
    cap_by_lot = offer.get("lot_capacity") or {}
    supply = _supply_totals(obs)
    totals, raw_demand, _ = _forecast_remaining(obs, alpha, ratios, max_day=42)
    stock = obs.get("stock") or {}
    boxes_now = max(0, _i(stock.get("gift_boxes"), 0))
    gift_orders = totals.get("gift", 0.0)
    gift_raw = 5.0 * max(0.0, gift_orders - boxes_now)
    routine_raw = totals.get("snack", 0.0) + 3.0 * totals.get("family", 0.0)
    forecast_raw = routine_raw + gift_raw
    # High asymmetric penalty: only assign raw we are quite sure cannot be
    # sold even under a favourable demand realization.
    forecast_upper = forecast_raw * 1.38 + 600.0
    late = (obs.get("market") or {}).get("late_panel")
    if isinstance(late, dict):
        interviewed = max(0, _i(late.get("interviewed"), 0))
        tentative = max(0, _i(late.get("tentative_orders"), 0))
        if interviewed > 0:
            rate = tentative / float(interviewed)
            if rate > 0.18:
                forecast_upper *= 1.12
            elif rate < 0.04:
                forecast_upper *= 0.90
    excess = max(0.0, supply["raw"] - forecast_upper)
    if excess < 120:
        return {}, 0

    unit_fen = max(0, _i(contract.get("unit_fen"), 0))
    recovery = max(0, _i(contract.get("recovery_fen"), 0))
    min_bid = max(1, _i(offer.get("min_bid_fen"), 1))
    fixed = max(0, _i(offer.get("fixed_fee_fen"), 0))
    gap = unit_fen - recovery
    if gap <= min_bid + 5:
        return {}, 0

    # Do not sell the current raw stock on day 1; keep operating buffer.
    order = []
    for k in sorted(elig.keys(), key=lambda z: _i(z, 0), reverse=True):
        if _i(k, 0) <= 1:
            continue
        e = max(0, _i(elig.get(k), 0))
        if e > 0:
            order.append(k)
    remaining = int(excess)
    lots = {}
    for k in order:
        if remaining <= 0:
            break
        e = max(0, _i(elig.get(k), 0))
        take = min(e, remaining)
        if take > 0:
            lots[str(k)] = int(take)
            remaining -= take
    if not lots:
        return {}, 0

    band = max(0, min(3, _i(offer.get("processor_interest_band"), 0)))
    frac = {0: 0.0, 1: 0.12, 2: 0.25, 3: 0.38}.get(band, 0.0)
    bid = min_bid + int((gap - min_bid) * frac)
    bid = max(min_bid, bid)
    # Keep a positive margin on every assigned unit.
    bid = min(bid, max(min_bid, gap - 20))
    if bid <= 0 or bid >= gap:
        return {}, 0

    # Cash validation in the interface refers to listed lot capacity.  We use
    # only the lots we actually target, and stay safely inside purchase cash.
    cap_sum = 0
    for k, v in lots.items():
        cap_sum += max(0, _i(cap_by_lot.get(k, v), 0))
    cash = max(0, _i(obs.get("cash_fen"), 0))
    affordable_bid = (cash - fixed) // max(1, cap_sum) if cap_sum > 0 else bid
    if affordable_bid < min_bid:
        return {}, 0
    bid = min(bid, affordable_bid)
    if bid >= gap:
        return {}, 0

    req_total = sum(lots.values())
    expected_accept = min(req_total, max(req_total, _i(offer.get("capacity"), req_total)))
    saving = expected_accept * (gap - bid) - fixed
    if saving <= max(100, fixed // 4):
        return {}, 0

    assigned_max = fixed + bid * max(cap_sum, req_total)
    return {"assign_lots": lots, "assign_bid_fen": int(bid)}, assigned_max


def _wholesale_decision(obs, alpha, ratios):
    day = _i(obs.get("day"), 1)
    contract = obs.get("contract") or {}
    offer = contract.get("offer")
    if not isinstance(offer, dict):
        return {}
    units_offer = max(0, _i(offer.get("units"), 0))
    if units_offer <= 0:
        return {}
    recovery = max(0, _i(contract.get("recovery_fen"), 0))
    high = max(0, _i(offer.get("high_fen"), 0))
    low = max(0, _i(offer.get("low_fen"), 0))
    if low >= recovery:
        floor = max(0, low)
    elif high > recovery:
        floor = max(0, recovery + 1)
    else:
        return {}
    if floor > high:
        return {}

    # Compute total raw surplus under a conservative standard-price forecast.
    std_ratios = {p: 1.0 for p in PRODUCTS}
    totals, raw_demand, daily = _forecast_remaining(obs, alpha, std_ratios, max_day=42)
    stock = obs.get("stock") or {}
    boxes_now = max(0, _i(stock.get("gift_boxes"), 0))
    gift_raw = 5.0 * max(0.0, totals.get("gift", 0.0) - boxes_now)
    routine_raw = totals.get("snack", 0.0) + 3.0 * totals.get("family", 0.0)
    demand = routine_raw + gift_raw
    supply = _supply_totals(obs)["raw"]
    surplus = supply - demand * 1.22 - 350.0
    if surplus < 80:
        return {}
    forward = int(min(units_offer, max(0.0, surplus)))
    if forward <= 0:
        return {}

    # Check projected daily balance if this delivery-day batch is removed.
    delivery_day = _i(offer.get("delivery_day"), day + 2)
    # Build supply-by-day from current stock and known future raw.
    max_day = 42
    supply_day = {d: 0 for d in range(day, max_day + 1)}
    supply_day[day] += max(0, _i(stock.get("raw_units"), 0))
    rem = contract.get("remaining_deliveries") or {}
    if isinstance(rem, dict):
        for k, v in rem.items():
            d = _i(k, -1)
            if day <= d <= max_day:
                supply_day[d] += max(0, _i(v, 0))
    inbound = obs.get("inbound") or {}
    if isinstance(inbound, dict):
        for k, rec in inbound.items():
            d = _i(k, -1)
            if day <= d <= max_day and isinstance(rec, dict):
                supply_day[d] += max(0, _i(rec.get("raw"), 0))
    daily_map = {d: (o["snack"] + 3.0 * o["family"] + 5.0 * o["gift"])
                 for d, o in daily}

    def feasible(f):
        bal = 0.0
        for d in range(day, max_day + 1):
            bal += supply_day.get(d, 0)
            if d == delivery_day:
                bal -= f
            bal -= daily_map.get(d, 0.0)
            if bal < -0.5:
                return False
        return True

    lo, hi = 0, forward
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if feasible(mid):
            lo = mid
        else:
            hi = mid - 1
    forward = lo
    if forward <= 0:
        return {}
    return {"forward_units": int(forward), "wholesale_floor_fen": int(floor)}


def _packing_decision(obs, alpha, effective_prices, suppress_gift,
                      express_today, raw_cover, gift_cover):
    """One to two days of finished-gift cover, limited by raw/shell/capacity."""
    day = _i(obs.get("day"), 1)
    m = obs.get("market") or {}
    cutoff = _i(m.get("holiday_delivery_day"), 28)
    std_days = max(0, _i(m.get("standard_days"), 3))
    stock = obs.get("stock") or {}
    boxes = max(0, _i(stock.get("gift_boxes"), 0))
    raw = max(0, _i(stock.get("raw_units"), 0))
    shells = max(0, _i(stock.get("shells"), 0))
    capacity = max(0, _i(m.get("assembly_capacity"), 0))
    if suppress_gift or capacity <= 0 or shells <= 0 or raw <= 0 or day >= cutoff:
        return 0
    if day + 1 > cutoff:
        return 0

    ratios = {p: effective_prices[p] / float(STD_PRICE[p]) for p in PRODUCTS}
    daily = _daily_forecast_orders(obs, alpha, ratios, max_day=min(42, day + 3))
    f = {d: o.get("gift", 0.0) for d, o in daily}
    n1 = f.get(day + 1, 0.0)
    n2 = f.get(day + 2, 0.0)
    if n1 <= 0.0 and n2 <= 0.0:
        return 0
    # If daily capacity is small relative to tomorrow's demand, build a
    # little extra for the following day; otherwise keep only a small buffer.
    desired = n1 * 1.10 + 2.0
    if capacity < n1 * 1.25:
        desired += n2 * 0.70
    need = max(0.0, desired - boxes)
    if need <= 0.0:
        return 0

    # Preserve raw for today's and, if no delivery arrives, tomorrow's routine
    # demand.  Future contract/auction deliveries are included in tomorrow's
    # available raw.
    current = _predict_current(obs, {"prices_fen": effective_prices}, alpha)
    today_raw = current.get("snack", 0.0) + 3.0 * current.get("family", 0.0)
    tomorrow = next((o for d, o in daily if d == day + 1), {})
    tomorrow_routine = tomorrow.get("snack", 0.0) + 3.0 * tomorrow.get("family", 0.0)
    next_delivery = 0
    contract = obs.get("contract") or {}
    rem = contract.get("remaining_deliveries") or {}
    inbound = obs.get("inbound") or {}
    if isinstance(rem, dict):
        next_delivery += max(0, _i(rem.get(str(day + 1)), rem.get(day + 1, 0)))
    if isinstance(inbound, dict):
        rec = inbound.get(str(day + 1)) or inbound.get(day + 1) or {}
        if isinstance(rec, dict):
            next_delivery += max(0, _i(rec.get("raw"), 0))
    tomorrow_reserve = max(0.0, tomorrow_routine - next_delivery)
    reserve_raw = today_raw * 1.05 + tomorrow_reserve * 1.05
    raw_for_gift = max(0.0, raw - reserve_raw)
    by_raw = int(raw_for_gift // 5)
    box_run = int(min(need + 0.999, capacity, shells, by_raw))
    return max(0, box_run)


def _postseason_plan(obs, alpha, stock, effective_prices_placeholder=None):
    day = _i(obs.get("day"), 1)
    if day != 35:
        return None
    m = obs.get("market") or {}
    routine_idx = max(0, _i(m.get("routine_pipeline_index"), 0))
    routine_hh = routine_idx * 20.0 / 6.0
    stock = stock or {}
    raw = max(0, _i(stock.get("raw_units"), 0))
    boxes = max(0, _i(stock.get("gift_boxes"), 0))
    # Forecast seven postseason days at standard prices.
    base_snack = alpha.get("snack", DEFAULT_ALPHA["snack"]) * routine_hh * 7.0
    base_family = alpha.get("family", DEFAULT_ALPHA["family"]) * routine_hh * 7.0
    base_raw = base_snack + 3.0 * base_family
    cover = raw / max(1.0, base_raw)
    ratio = _price_ratio_from_cover(cover)
    target = {"snack": ratio, "family": ratio}
    # Try to clear any finished gift boxes; after the holiday demand is likely
    # small, so a modest discount is harmless if it is zero.
    target["gift"] = 0.90 if boxes > 0 else 4.0
    prices, promotions, eff = _make_prices(target, suppress_gift=(boxes <= 0))
    post = {"prices_fen": prices}
    if promotions:
        post["promotions"] = promotions
    return post


def _normal_ratio_plan(obs, alpha, raw_supply, shell_supply, boxes,
                       totals_std, daily, express_today, gift_suppress):
    """Choose target price ratios from supply coverage."""
    routine_std = totals_std.get("snack", 0.0) + 3.0 * totals_std.get("family", 0.0)
    gift_std = totals_std.get("gift", 0.0)
    gift_raw_std = 5.0 * max(0.0, gift_std - boxes)
    raw_need_std = routine_std + gift_raw_std
    raw_cover = raw_supply / max(1.0, raw_need_std)
    gift_supply_boxes = boxes + min(raw_supply // 5.0, shell_supply)
    gift_cover = gift_supply_boxes / max(1.0, gift_std)
    routine_ratio = _price_ratio_from_cover(raw_cover)
    gift_ratio = _price_ratio_from_cover(gift_cover)
    return {"snack": routine_ratio, "family": routine_ratio, "gift": gift_ratio}, raw_cover, gift_cover


def decide(observation):
    global _STATE
    obs = observation if isinstance(observation, dict) else {}
    day = _i(obs.get("day"), 1)
    if day <= 1:
        _STATE = {
            "alpha": dict(DEFAULT_ALPHA),
            "last": None,
        }
    else:
        if "alpha" not in _STATE:
            _STATE["alpha"] = dict(DEFAULT_ALPHA)
        _update_model(obs)
    alpha = _STATE["alpha"]

    m = obs.get("market") or {}
    stock = obs.get("stock") or {}
    contract = obs.get("contract") or {}
    cutoff = _i(m.get("holiday_delivery_day"), 28)
    std_days = max(0, _i(m.get("standard_days"), 3))
    reserved_freight = max(0, _i(obs.get("reserved_freight"), 0))
    last_std = cutoff - std_days

    # Is today's gift demand deliverable?  Standard delivery is used early;
    # near the cutoff only reserved express capacity can rescue orders.
    gift_suppress = False
    express_today = False
    if day > last_std:
        if day <= cutoff and reserved_freight > 0:
            express_today = True
        else:
            gift_suppress = True

    supply = _supply_totals(obs)
    std_ratios = {p: 1.0 for p in PRODUCTS}
    totals_std, _, daily_std = _forecast_remaining(obs, alpha, std_ratios, max_day=42)
    raw_supply = supply["raw"]
    shell_supply = supply["shells"]
    boxes = supply["boxes"]

    target_ratios, raw_cover, gift_cover = _normal_ratio_plan(
        obs, alpha, raw_supply, shell_supply, boxes, totals_std, daily_std,
        express_today, gift_suppress
    )

    # On express-only days, scale gift price up if demand could exceed the
    # reserved express slots; those without a slot risk missing the deadline.
    if express_today:
        # Estimate gift demand at standard price for today.
        today_gift_base = _base_demand_product(obs, alpha, "gift", future=False)
        today_gift_est = today_gift_base * _other_factor(obs, {}, "gift")
        if today_gift_est > max(1, reserved_freight):
            need_factor = (today_gift_est / float(max(1, reserved_freight))) ** (1.0 / BETA["gift"])
            target_ratios["gift"] = max(target_ratios.get("gift", 1.0), min(2.6, need_factor))
    if gift_suppress:
        target_ratios["gift"] = 4.0

    prices, promotions, effective = _make_prices(target_ratios, suppress_gift=gift_suppress)

    feature = _feature_choice(obs, alpha, effective, express_today, gift_suppress,
                              raw_cover, gift_cover)

    delivery = "express" if express_today else "standard"
    box_run = _packing_decision(obs, alpha, effective, gift_suppress,
                                express_today, raw_cover, gift_cover)

    # First-day assignment (does not affect current raw if we target later lots).
    assignment_action, assignment_cash = _assignment_decision(obs, alpha, target_ratios)

    # Wholesale window, if present.
    wholesale_action = _wholesale_decision(obs, alpha, target_ratios)

    # Auction reserves.  Project near-term raw shortage and total remaining
    # shell shortage only from conservative forecasts.
    cash = max(0, _i(obs.get("cash_fen"), 0) - assignment_cash)
    raw_short = _project_raw_shortfall(obs, alpha, target_ratios, horizon=10)
    # Shell shortfall from conservative remaining gift forecast.
    cons_totals, _, _ = _forecast_remaining(obs, alpha, target_ratios, max_day=42)
    gift_orders_cons = cons_totals.get("gift", 0.0)
    gift_boxes_needed = max(0.0, gift_orders_cons - boxes)
    shell_short = int(max(0.0, math.ceil(gift_boxes_needed - shell_supply)))
    reserve, priority, cash_left = _reserve_decision(obs, raw_short, shell_short, cash)

    # Freight for express-only days: today's freight auction has due_day+3.
    freight_need, due_day = _freight_need_today(obs, alpha, target_ratios)
    if freight_need > 0:
        ex = m.get("exchange") or {}
        fr = ex.get("freight") or {}
        floor = max(0, _i(fr.get("floor_fen"), 0))
        units_avail = max(0, _i(fr.get("units"), 0))
        if units_avail > 0 and floor <= 1400 and cash_left > 0:
            bid = min(1400, floor + max(5, floor // 10))
            units = min(freight_need, units_avail, cash_left // max(1, bid))
            if units > 0:
                reserve["freight"] = {"units": int(units), "bid_fen": int(bid)}
                if "freight" not in priority:
                    priority.append("freight")

    action = {
        "prices_fen": prices,
        "feature": feature,
        "box_run": int(max(0, box_run)),
        "delivery": delivery,
    }
    if promotions:
        action["promotions"] = promotions
    if assignment_action:
        action.update(assignment_action)
    if wholesale_action:
        action.update(wholesale_action)
    if reserve:
        action["reserve"] = reserve
        if priority:
            action["reserve_priority"] = priority

    if day == 35:
        post = _postseason_plan(obs, alpha, stock)
        if post:
            action["postseason"] = post

    # Deliberately no paid survey in the first version; the daily household
    # panel plus our own receipts already supply the needed demand signal.
    # If desired, a survey can be added later when its information value is
    # clearly above the 650-yuan charge.

    # Store enough information to calibrate tomorrow.  Mark constrained /
    # suppressed days so they do not distort the demand conversion estimate.
    pred = _predict_current(obs, action, alpha)
    no_update = {}
    raw_now = max(0, _i(stock.get("raw_units"), 0))
    for p in PRODUCTS:
        if p == "gift":
            no_update[p] = bool(gift_suppress or max(0, _i(stock.get("gift_boxes"), 0)) <= 0 and box_run <= 0)
        else:
            no_update[p] = bool(raw_now <= 0)
    # If predicted demand far exceeds available stock, the observation is
    # censored and should not be used as a clean elasticity observation.
    if _i(stock.get("gift_boxes"), 0) < 0.35 * pred.get("gift", 0.0):
        no_update["gift"] = True
    if raw_now < 0.35 * (pred.get("snack", 0.0) + 3.0 * pred.get("family", 0.0)):
        no_update["snack"] = True
        no_update["family"] = True

    _STATE["last"] = {
        "day": day,
        "market": _market_snapshot(obs),
        "pred": pred,
        "no_update": no_update,
    }
    # Keep alpha in state as a separate copy for clarity.
    _STATE["alpha"] = alpha

    return action

def _update_model(obs):
    day = _i(obs.get('day'), 1)
    if day <= 1:
        return
    prev = _STATE.get('last')
    if not prev or prev.get('day') != day - 1:
        return
    recent = obs.get('recent') or {}
    if _i(recent.get('day'), -1) != day - 1:
        return
    orders = recent.get('orders') or {}
    alpha = _STATE.setdefault('alpha', dict(DEFAULT_ALPHA))
    pred = prev.get('pred') or {}
    no_update = prev.get('no_update') or {}
    for p in PRODUCTS:
        if no_update.get(p):
            continue
        pr = max(0.0, float(pred.get(p, 0.0)))
        if pr < 0.5:
            continue
        observed = max(0, _i(orders.get(p), 0))
        ratio = _clip((observed + 0.5) / (pr + 0.5), 0.08, 8.0)
        if day <= 3:
            w = 0.60
        elif day <= 10:
            w = 0.45
        else:
            w = 0.28
        alpha[p] = _clip(alpha[p] * (1.0 + w * (ratio - 1.0)), 0.02, 6.0)


def _normal_ratio_plan(obs, alpha, raw_supply, shell_supply, boxes,
                       totals_std, daily, express_today, gift_suppress):
    routine_std = totals_std.get('snack', 0.0) + 3.0 * totals_std.get('family', 0.0)
    gift_std = totals_std.get('gift', 0.0)
    cash = max(0, _i(obs.get('cash_fen'), 0))
    shell_buy_est = min(1400.0, max(0.0, cash / 100000.0 * 500.0))
    feasible_raw_boxes = max(0.0, raw_supply) / 5.0
    feasible_boxes = boxes + min(feasible_raw_boxes, shell_supply + shell_buy_est)
    gift_used = min(gift_std, feasible_boxes)
    gift_cover = feasible_boxes / max(1.0, gift_std)
    raw_need = routine_std + 5.0 * max(0.0, gift_used - boxes)
    raw_cover = max(0.0, raw_supply) / max(1.0, raw_need)
    rec = max(0, _i((obs.get('contract') or {}).get('recovery_fen'), 0))

    def floor_ratio(product):
        if product == 'snack':
            c = rec + 460.0
        elif product == 'family':
            c = 3.0 * rec + 460.0
        else:
            c = 5.0 * rec + 460.0 + 780.0
        return _clip(c / (STD_PRICE[product] * 0.95), 0.30, 1.15)

    def ratio_for(cover, product):
        cover = max(0.12, cover)
        r = cover ** (-0.95 / BETA[product])
        return _clip(r, floor_ratio(product), 3.0)

    rs = ratio_for(raw_cover, 'snack')
    rf = ratio_for(raw_cover, 'family')
    rg = ratio_for(gift_cover, 'gift')
    if gift_suppress:
        rg = 4.0
    return {'snack': rs, 'family': rf, 'gift': rg}, raw_cover, gift_cover


def _make_prices(target_ratios, suppress_gift=False):
    prices = {}
    promotions = {}
    effective = {}
    for p in PRODUCTS:
        ratio = target_ratios.get(p, 1.0)
        if p == 'gift' and suppress_gift:
            price = max(STD_PRICE[p] * 20, 200000)
            prices[p] = int(price)
            effective[p] = int(price)
            continue
        if ratio < 0.985:
            disc = int(round((1.0 - ratio) * 100.0))
            cap = 55 if p in ('snack', 'family') else 45
            disc = max(1, min(cap, disc))
            list_price = STD_PRICE[p]
            prices[p] = list_price
            promotions[p] = {'discount_pct': disc, 'audience': 'all'}
            effective[p] = (list_price * (100 - disc)) // 100
        else:
            list_price = int(round(STD_PRICE[p] * ratio))
            list_price = max(0, list_price)
            prices[p] = list_price
            effective[p] = list_price
    return prices, promotions, effective


def _project_raw_shortfall(obs, alpha, ratios, horizon=12):
    day0 = _i(obs.get('day'), 1)
    max_day = min(42, day0 + horizon)
    std_ratios = {p: 1.0 for p in PRODUCTS}
    daily = _daily_forecast_orders(obs, alpha, std_ratios, max_day=max_day)
    stock = obs.get('stock') or {}
    contract = obs.get('contract') or {}
    inbound = obs.get('inbound') or {}
    supply = {}
    supply[day0] = max(0, _i(stock.get('raw_units'), 0))
    rem = contract.get('remaining_deliveries') or {}
    if isinstance(rem, dict):
        for k, v in rem.items():
            d = _i(k, -1)
            if day0 <= d <= max_day:
                supply[d] = supply.get(d, 0) + max(0, _i(v, 0))
    if isinstance(inbound, dict):
        for k, rec in inbound.items():
            d = _i(k, -1)
            if day0 <= d <= max_day and isinstance(rec, dict):
                supply[d] = supply.get(d, 0) + max(0, _i(rec.get('raw'), 0))
    bal = 0.0
    min_bal = 0.0
    for d, o in daily:
        bal += supply.get(d, 0)
        bal -= 1.06 * (o.get('snack', 0.0) + 3.0 * o.get('family', 0.0) + 5.0 * o.get('gift', 0.0))
        if bal < min_bal:
            min_bal = bal
    need = int(math.ceil(max(0.0, -min_bal)))
    if need > 0:
        need = min(18000, need + 80)
    return need


def _reserve_decision(obs, raw_shortfall, shell_shortfall, cash_available):
    m = obs.get('market') or {}
    ex = m.get('exchange') or {}
    cash = max(0, _i(cash_available, 0))
    reserve = {}
    priority = []

    def try_buy(key, need, mult, cap):
        nonlocal cash
        need = max(0, int(need))
        if need <= 0:
            return 0
        rec = ex.get(key) or {}
        avail = max(0, _i(rec.get('units'), 0))
        floor = max(0, _i(rec.get('floor_fen'), 0))
        if avail <= 0 or floor > cap:
            return 0
        bid = floor + max(8, int(floor * mult))
        if floor == 0:
            bid = 8
        bid = min(cap, bid)
        if bid <= 0 or bid < floor:
            return 0
        units = min(need, avail, cash // bid)
        if units <= 0:
            return 0
        reserve[key] = {'units': int(units), 'bid_fen': int(bid)}
        priority.append(key)
        cash -= int(units * bid)
        return int(units)

    status = str(m.get('raw_dispatch_status', 'normal'))
    raw_mult = 0.34 if status == 'tight' else 0.18
    raw_bought = try_buy('raw', raw_shortfall, raw_mult, 2000)

    alpha = _STATE.get('alpha', DEFAULT_ALPHA)
    std_totals, _, _ = _forecast_remaining(obs, alpha, {p: 1.0 for p in PRODUCTS}, 42)
    supply = _supply_totals(obs)
    stock = obs.get('stock') or {}
    boxes = max(0, _i(stock.get('gift_boxes'), 0))
    routine_std = std_totals.get('snack', 0.0) + 3.0 * std_totals.get('family', 0.0)
    raw_after_routine = max(0.0, supply['raw'] - routine_std * 1.05 + raw_bought)
    gift_box_cap = boxes + raw_after_routine / 5.0
    desired_gift = min(std_totals.get('gift', 0.0), gift_box_cap)
    extra_needed = max(0.0, desired_gift - boxes)
    shell_need = max(0.0, math.ceil(extra_needed - supply['shells']))
    if shell_need > 0:
        try_buy('shell', shell_need, 0.22, 1800)
    return reserve, priority, cash


def _freight_need_today(obs, alpha, ratios):
    day = _i(obs.get('day'), 1)
    m = obs.get('market') or {}
    ex = m.get('exchange') or {}
    fr = ex.get('freight') or {}
    due = _i(fr.get('due_day'), day + 3)
    cutoff = _i(m.get('holiday_delivery_day'), 28)
    std_days = max(0, _i(m.get('standard_days'), 0))
    last_std = cutoff - std_days
    if not (last_std < due <= cutoff):
        return 0, due
    std_ratios = {p: 1.0 for p in PRODUCTS}
    daily = _daily_forecast_orders(obs, alpha, std_ratios, max_day=min(42, due))
    f = 0.0
    for d, o in daily:
        if d == due:
            f = o.get('gift', 0.0)
            break
    inbound = obs.get('inbound') or {}
    already = 0
    if isinstance(inbound, dict):
        rec = inbound.get(str(due)) or inbound.get(due) or {}
        if isinstance(rec, dict):
            already = max(0, _i(rec.get('freight'), 0))
    if due == day:
        already += max(0, _i(obs.get('reserved_freight'), 0))
    target = int(math.ceil(f * 1.05))
    if target <= 0:
        return 0, due
    return max(0, target - already), due


def _packing_decision(obs, alpha, effective_prices, suppress_gift,
                      express_today, raw_cover, gift_cover):
    day = _i(obs.get('day'), 1)
    m = obs.get('market') or {}
    cutoff = _i(m.get('holiday_delivery_day'), 28)
    stock = obs.get('stock') or {}
    boxes = max(0, _i(stock.get('gift_boxes'), 0))
    raw = max(0, _i(stock.get('raw_units'), 0))
    shells = max(0, _i(stock.get('shells'), 0))
    capacity = max(0, _i(m.get('assembly_capacity'), 0))
    if suppress_gift or capacity <= 0 or shells <= 0 or raw <= 0:
        return 0
    if day >= cutoff or day + 1 > cutoff:
        return 0
    ratios = {p: effective_prices[p] / float(STD_PRICE[p]) for p in PRODUCTS}
    daily = _daily_forecast_orders(obs, alpha, ratios, max_day=min(42, day + 4))
    fmap = {d: o.get('gift', 0.0) for d, o in daily}
    n1 = fmap.get(day + 1, 0.0)
    n2 = fmap.get(day + 2, 0.0)
    n3 = fmap.get(day + 3, 0.0)
    if n1 <= 0.0 and n2 <= 0.0:
        return 0
    desired = n1 * 1.10 + 1.5
    if capacity < max(1.0, n1 * 1.35):
        desired += n2 * 0.70 + n3 * 0.20
    need = max(0.0, desired - boxes)
    if need <= 0.0:
        return 0
    current = _predict_current(obs, {'prices_fen': effective_prices}, alpha)
    today_routine = current.get('snack', 0.0) + 3.0 * current.get('family', 0.0)
    routine_fc = {d: o.get('snack', 0.0) + 3.0 * o.get('family', 0.0) for d, o in daily}
    contract = obs.get('contract') or {}
    rem = contract.get('remaining_deliveries') or {}
    inbound = obs.get('inbound') or {}
    deliveries = {}
    if isinstance(rem, dict):
        for k, v in rem.items():
            d = _i(k, -1)
            deliveries[d] = deliveries.get(d, 0) + max(0, _i(v, 0))
    if isinstance(inbound, dict):
        for k, rec in inbound.items():
            if isinstance(rec, dict):
                d = _i(k, -1)
                deliveries[d] = deliveries.get(d, 0) + max(0, _i(rec.get('raw'), 0))
    reserve = today_routine * 1.05
    for h in (1, 2):
        d = day + h
        reserve += max(0.0, routine_fc.get(d, 0.0) - deliveries.get(d, 0)) * 0.65
    raw_for_gift = max(0.0, raw - reserve)
    by_raw = int(raw_for_gift // 5)
    return max(0, int(min(math.ceil(need), capacity, shells, by_raw)))

def _make_prices(target_ratios, suppress_gift=False):
    prices = {}; promotions = {}; effective = {}
    for p in PRODUCTS:
        ratio = target_ratios.get(p, 1.0)
        if p == 'gift' and suppress_gift:
            prices[p] = max(STD_PRICE[p] * 20, 200000); effective[p] = prices[p]; continue
        if ratio < 0.985:
            cap = 55 if p in ('snack', 'family') else 72
            disc = max(1, min(cap, int(round((1.0 - ratio) * 100.0))))
            lp = STD_PRICE[p]; prices[p] = lp
            promotions[p] = {'discount_pct': disc, 'audience': 'all'}
            effective[p] = (lp * (100 - disc)) // 100
        else:
            prices[p] = max(0, int(round(STD_PRICE[p] * ratio))); effective[p] = prices[p]
    return prices, promotions, effective


def _assignment_decision(obs, alpha, ratios):
    day = _i(obs.get('day'), 1)
    if day != 1: return {}, 0
    contract = obs.get('contract') or {}
    offer = contract.get('assignment_offer')
    if not isinstance(offer, dict): return {}, 0
    elig = offer.get('eligible_lots') or {}
    if not isinstance(elig, dict): return {}, 0
    caps = offer.get('lot_capacity') or {}
    supply = _supply_totals(obs)
    std_totals, _, _ = _forecast_remaining(obs, alpha, {p: 1.0 for p in PRODUCTS}, 42)
    stock = obs.get('stock') or {}
    boxes = max(0, _i(stock.get('gift_boxes'), 0))
    routine = std_totals.get('snack', 0.0) + 3.0 * std_totals.get('family', 0.0)
    gift_upper = min(std_totals.get('gift', 0.0) * 1.18, boxes + max(0, supply['shells']))
    raw_upper = routine * 1.32 + 5.0 * max(0.0, gift_upper - boxes) + 500.0
    excess = supply['raw'] - raw_upper
    if excess < 180.0: return {}, 0
    target = int(min(9000, max(0, excess * 0.68)))
    if target < 50: return {}, 0
    order = []
    for k in sorted([str(x) for x in elig.keys()], key=lambda z: _i(z, 0), reverse=True):
        if _i(k, 0) > 1 and max(0, _i(elig.get(k), 0)) > 0: order.append(k)
    lots = {}; remain = target
    for k in order:
        if remain <= 0: break
        take = min(max(0, _i(elig.get(k), 0)), remain)
        if take > 0: lots[k] = int(take); remain -= int(take)
    if not lots: return {}, 0
    unit_fen = max(0, _i(contract.get('unit_fen'), 0)); recovery = max(0, _i(contract.get('recovery_fen'), 0))
    gap = unit_fen - recovery
    min_bid = max(1, _i(offer.get('min_bid_fen'), 1)); fixed = max(0, _i(offer.get('fixed_fee_fen'), 0))
    if gap <= min_bid + 20: return {}, 0
    band = max(0, min(3, _i(offer.get('processor_interest_band'), 0)))
    frac = {0: 0.05, 1: 0.12, 2: 0.24, 3: 0.35}.get(band, 0.12)
    bid = max(min_bid, min(min_bid + int((gap - min_bid) * frac), gap - 40))
    def cap_sum(ls):
        return sum(max(0, min(_i(v, 0), _i(caps.get(k, v), _i(v, 0)))) for k, v in ls.items())
    cash = max(0, _i(obs.get('cash_fen'), 0)); cs = cap_sum(lots)
    if cs <= 0: return {}, 0
    if fixed + bid * cs > cash:
        bid = (cash - fixed) // max(1, cs)
        if bid < min_bid:
            max_units = max(0, (cash - fixed) // max(1, min_bid))
            if max_units <= 0: return {}, 0
            ratio = min(1.0, max_units / float(max(1, sum(lots.values()))))
            lots = {k: int(_i(v, 0) * ratio) for k, v in lots.items() if int(_i(v, 0) * ratio) > 0}
            cs = cap_sum(lots); bid = min_bid
            if cs <= 0: return {}, 0
    if bid >= gap: return {}, 0
    max_fee = int(fixed + cs * bid)
    if max_fee > cash or cs * (gap - bid) - fixed <= 0: return {}, 0
    return {'assign_lots': lots, 'assign_bid_fen': int(bid)}, max_fee


def _reserve_decision(obs, raw_shortfall, shell_shortfall, cash_available):
    m = obs.get('market') or {}; ex = m.get('exchange') or {}
    cash = max(0, _i(cash_available, 0)); start = cash
    reserve = {}; priority = []
    def try_buy(key, need, mult, cap, budget):
        nonlocal cash
        need = max(0, int(need)); budget = max(0, min(int(budget), cash))
        if need <= 0 or budget <= 0: return 0
        rec = ex.get(key) or {}; avail = max(0, _i(rec.get('units'), 0)); floor = max(0, _i(rec.get('floor_fen'), 0))
        if avail <= 0 or floor > cap: return 0
        bid = 8 if floor == 0 else min(cap, floor + max(8, int(floor * mult)))
        if bid <= 0 or bid < floor: return 0
        units = min(need, avail, budget // bid)
        if units <= 0: return 0
        reserve[key] = {'units': int(units), 'bid_fen': int(bid)}; priority.append(key); cash -= int(units * bid)
        return int(units)
    status = str(m.get('raw_dispatch_status', 'normal'))
    raw_bought = try_buy('raw', raw_shortfall, 0.34 if status == 'tight' else 0.18, 2000, start * 0.50)
    alpha = _STATE.get('alpha', DEFAULT_ALPHA)
    std_totals, _, _ = _forecast_remaining(obs, alpha, {p: 1.0 for p in PRODUCTS}, 42)
    supply = _supply_totals(obs); stock = obs.get('stock') or {}
    boxes = max(0, _i(stock.get('gift_boxes'), 0))
    routine = std_totals.get('snack', 0.0) + 3.0 * std_totals.get('family', 0.0)
    raw_left = max(0.0, supply['raw'] - routine * 1.05 + raw_bought)
    desired_gift = min(std_totals.get('gift', 0.0), boxes + raw_left / 5.0)
    shell_need = max(0.0, math.ceil(desired_gift - boxes - supply['shells']))
    if shell_need > 0: try_buy('shell', shell_need, 0.22, 1800, start * 0.30)
    return reserve, priority, cash


def _postseason_plan(obs, alpha, stock, effective_prices_placeholder=None):
    if _i(obs.get('day'), 1) != 35: return None
    m = obs.get('market') or {}; routine_idx = max(0, _i(m.get('routine_pipeline_index'), 0))
    routine_hh = routine_idx * 20.0 / 6.0; supply = _supply_totals(obs)
    raw_total = max(0.0, supply['raw']); boxes = max(0, _i(supply.get('boxes'), 0))
    base_raw = 7.0 * routine_hh * (alpha.get('snack', 0.30) + 3.0 * alpha.get('family', 0.15))
    cover = raw_total / max(1.0, base_raw)
    rec = max(0, _i((obs.get('contract') or {}).get('recovery_fen'), 0))
    def floor_ratio(product, units):
        return _clip((units * rec + 460.0) / 0.95 / STD_PRICE[product], 0.10, 1.0)
    rs = max(floor_ratio('snack', 1), min(1.0, cover ** (-0.90 / BETA['snack'])))
    rf = max(floor_ratio('family', 3), min(1.0, cover ** (-0.90 / BETA['family'])))
    rg = 0.30 if boxes > 0 else 4.0
    prices, promotions, _ = _make_prices({'snack': rs, 'family': rf, 'gift': rg}, suppress_gift=(boxes <= 0))
    post = {'prices_fen': prices}
    if promotions: post['promotions'] = promotions
    return post
