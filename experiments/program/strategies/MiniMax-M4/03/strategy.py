# -*- coding: utf-8 -*-
"""Adaptive launch policy for the sports-earphone marketing task.

The policy learns from channel receipts, mature store receipts and randomized
channel studies.  It is intentionally defensive: observations may be partial,
but every non-empty returned action is schema-valid and budget-bounded.
All monetary quantities in the model are fen.
"""
import copy
import math

CHANNELS = ("review", "video", "search")
SEGMENTS = ("run", "commute", "gym")
PAGES = ("fit", "proof", "deal")
LIST_PRICE = 69900
ORDER_COST = 31200
RETURN_COST = 33000
STUDY_COST = 60000

# Weak priors, used only until a channel has delivered meaningful traffic.
PRIOR_DETAIL_PER_TOUCH = {"review": 0.35, "video": 0.25, "search": 0.60}
PRIOR_ORDER_PER_VISIT = {"review": 0.12, "video": 0.08, "search": 0.15}
PRIOR_INCREMENTALITY = {"review": 0.65, "video": 0.55, "search": 0.40}

# Platform claim windows include the touch day.  A visit can convert on a
# later day, so channel conversion is estimated against a lagged exposure.
LAG_KERNEL = {
    "review": (0.30, 0.20, 0.14, 0.10, 0.08, 0.06, 0.04, 0.03, 0.03, 0.02),
    "video": (0.45, 0.25, 0.15, 0.09, 0.06),
    "search": (0.65, 0.35),
}

STATE = {}


def _reset():
    STATE.clear()
    STATE.update({
        "last_day": 0,
        "last_action": None,
        "cached_action": None,
        "actions": {},
        "daily": {},
        "channel": {
            c: {"spend": 0, "touches": 0, "detail": 0, "orders": 0,
                "orders_unique": 0, "lag_exposure": 0, "first": 0, "repeat": 0}
            for c in CHANNELS
        },
        "focus": {
            c: {s: {"spend": 0, "touches": 0, "detail": 0, "orders": 0,
                    "orders_unique": 0, "lag_exposure": 0}
                for s in SEGMENTS}
            for c in CHANNELS
        },
        "pages": {
            p: {"visits": 0, "orders": 0, "kept": 0, "returns": 0}
            for p in PAGES
        },
        "coupons": {},
        "response": {"visits": 0, "orders": 0},
        "global": {"orders": 0, "organic": 0, "baseline": 0,
                   "kept": 0, "returns": 0},
        "study": None,
        "study_rejected": False,
        "reports": {},
        "seen_reports": set(),
        "coupon_lock_until": 0,
        "coupon_lock_value": None,
        "current_focus": {},
    })


def _num(value, default=0.0):
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        value = float(value)
        if math.isfinite(value):
            return value
    return default


def _int(value, default=0):
    return int(round(_num(value, default)))


def _clamp(value, lo, hi):
    return max(lo, min(hi, value))


def _dict(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _coupon_bucket(coupon):
    return int(_clamp(round(_num(coupon) / 10.0) * 10, 0, 699))


def _coupon_stats(bucket):
    stats = STATE["coupons"]
    if bucket not in stats:
        stats[bucket] = {"visits": 0, "orders": 0, "kept": 0, "returns": 0}
    return stats[bucket]


def _margin(coupon):
    return 0.95 * (LIST_PRICE - 100.0 * _num(coupon)) - ORDER_COST


def _keep_rate():
    total = STATE["global"]
    return _clamp((total["kept"] + 17.0) /
                  (total["kept"] + total["returns"] + 20.0), 0.50, 0.98)


def _base_conversion():
    total = STATE["response"]
    return _clamp((total["orders"] + 16.0) /
                  (total["visits"] + 200.0), 0.01, 0.25)


def _net_per_kept(coupon, keep):
    return _margin(coupon) - (1.0 - keep) / max(keep, 0.05) * RETURN_COST


def _net_per_order(coupon, keep):
    return keep * _margin(coupon) - (1.0 - keep) * RETURN_COST


def _incrementality(channel):
    prior = PRIOR_INCREMENTALITY[channel]
    report = _dict(STATE["reports"].get(channel))
    if not report:
        return prior
    observed = _clamp(_num(report.get("raw_lift")) /
                      max(1.0, _num(report.get("treatment_kept"))), 0.0, 1.0)
    reliability = _clamp(_num(report.get("reliability")), 0.0, 1.0)
    return _clamp(prior * (1.0 - reliability) + observed * reliability, 0.0, 1.0)


def _reliably_negative(channel):
    report = _dict(STATE["reports"].get(channel))
    return bool(report and _num(report.get("raw_lift")) < 0 and
                _num(report.get("reliability")) >= 0.35)


def _overall_incrementality():
    weighted = 0.0
    total = 0.0
    for channel in CHANNELS:
        weight = max(0.0, _num(STATE["channel"][channel].get("orders_unique"))) + 1.0
        weighted += weight * _incrementality(channel)
        total += weight
    return weighted / total if total > 0 else 0.5


def _horizon_fraction(channel, day):
    # Purchases continue through day 35.  Only the part of a claim window
    # which falls inside that selling horizon can still be observed.
    selling_days = max(0, 36 - day)
    kernel = LAG_KERNEL[channel]
    return _clamp(sum(kernel[:min(len(kernel), selling_days)]), 0.0, 1.0)


def _panel_row(market, channel, segment):
    panel = _dict(market.get("purchase_panel"))
    row = _dict(_dict(panel.get(channel)).get(segment))
    sample = max(1.0, _num(row.get("sample"), 48.0))
    receptive = _clamp(_num(row.get("receptive"), 24.0) / sample, 0.0, 1.0)
    comparer = _clamp(_num(row.get("price_comparers"), 20.0) / sample, 0.0, 1.0)
    return receptive, comparer


def _market_factor(observation, market):
    factor = 1.0
    cycle = _dict(observation.get("category_cycle"))
    if cycle:
        index = _clamp(_num(cycle.get("index"), 100.0) / 100.0, 0.55, 1.60)
        day = _int(observation.get("day"), 1)
        age = max(0, day - _int(cycle.get("window_end"), day))
        weight = 1.0 / (1.0 + age / 7.0)
        factor *= 1.0 + weight * (math.sqrt(index) - 1.0)
    if market.get("festival"):
        factor *= 1.08
    return _clamp(factor, 0.72, 1.40)


def _segment_signal(market, channel, segment):
    receptive, comparer = _panel_row(market, channel, segment)
    heat = _dict(market.get("segment_heat"))
    substitutes = _dict(market.get("substitutes"))
    sub = _dict(substitutes.get(segment))
    heat_factor = _clamp(_num(heat.get(segment), 100.0) / 100.0, 0.5, 1.6)
    availability = _clamp(_num(sub.get("availability_index"), 100.0) / 100.0, 0.3, 2.0)
    fit = _clamp(_num(sub.get("fit_index"), 100.0) / 100.0, 0.3, 2.0)
    competition = _clamp(math.sqrt(availability * fit), 0.65, 1.6)
    return ((0.15 + receptive) * heat_factor / competition) * (1.0 + 0.25 * comparer)


def _recent_channel(channel, days=3):
    result = {"spend": 0, "touches": 0, "detail": 0, "orders": 0,
              "first": 0, "repeat": 0}
    for action_day in sorted(STATE["daily"], reverse=True)[:days]:
        rec = _dict(_dict(STATE["daily"].get(action_day)).get(channel))
        for key in result:
            result[key] += max(0, _int(rec.get(key)))
    return result


def _unit_cost(market, channel):
    media = _dict(_dict(market.get("media")).get(channel))
    quote = max(0.0, _num(media.get("quote_fen_per_touch"), 0.0))
    pressure = _clamp(_num(media.get("industry_pressure_index"), 100.0) / 100.0, 0.4, 3.0)
    reference = quote * max(1.0, pressure)
    actual = 0.0
    for action_day in sorted(STATE["daily"], reverse=True)[:2]:
        rec = _dict(_dict(STATE["daily"].get(action_day)).get(channel))
        touches = _int(rec.get("touches"))
        if touches > 0:
            actual = _int(rec.get("spend")) / float(touches)
            break
    if reference <= 0:
        return 0.0, 0.0
    unit = max(reference, min(actual, 1.5 * reference))
    return reference, unit


def _find_mature_action(day, recent):
    kept = max(0, _int(recent.get("kept_new")))
    revenue = max(0, _int(recent.get("revenue_fen")))
    candidates = []
    for action_day in (day - 5, day - 6, day - 7):
        action = STATE["actions"].get(action_day)
        if isinstance(action, dict):
            candidates.append((action_day, action))
    mature_count = kept + max(0, _int(recent.get("returns")))
    if candidates:
        observed = revenue / float(kept) if kept > 0 and revenue > 0 else None
        best = None
        best_error = 1e18
        for action_day, action in candidates:
            paid = LIST_PRICE - 100 * _int(action.get("coupon_yuan"))
            price_error = 0.0
            if observed is not None:
                price_error = abs(observed - paid) / max(1.0, observed)
            cohort = _dict(STATE["daily"].get(action_day))
            cohort_orders = _num(cohort.get("orders"))
            count_error = abs(mature_count - cohort_orders) / max(1.0, float(mature_count))
            # Cohort size is a stronger identifier; price disambiguates equal sizes.
            error = 4.0 * count_error + price_error
            if error < best_error:
                best_error = error
                best = action
        if best is not None and best_error <= 0.50:
            return best
    return STATE["actions"].get(day - 6)


def _record_observation(observation, day):
    recent = _dict(observation.get("recent"))
    if not recent:
        return
    action = STATE.get("last_action")
    action_day = STATE.get("last_day", day - 1)
    by_channel = _dict(recent.get("by_channel"))
    focus_action = _dict(action.get("channel_focus")) if isinstance(action, dict) else {}
    default_focus = action.get("focus", "run") if isinstance(action, dict) else "run"
    daily = {"orders": max(0, _int(recent.get("orders"))),
             "detail": 0, "attributed": 0, "organic": 0,
             "kept": max(0, _int(recent.get("kept_new"))),
             "returns": max(0, _int(recent.get("returns")))}

    for channel in CHANNELS:
        receipt = _dict(by_channel.get(channel))
        values = {
            "spend": max(0, _int(receipt.get("spend_fen"))),
            "touches": max(0, _int(receipt.get("touches"))),
            "detail": max(0, _int(receipt.get("detail_visits"))),
            "orders": max(0, _int(receipt.get("attributed_orders"))),
            "first": max(0, _int(receipt.get("first_touches"))),
            "repeat": max(0, _int(receipt.get("repeat_touches"))),
        }
        exposure = 0.0
        lag_by_focus = {segment: 0.0 for segment in SEGMENTS}
        for lag, weight in enumerate(LAG_KERNEL[channel]):
            old = _dict(_dict(STATE["daily"].get(action_day - lag)).get(channel))
            old_detail = max(0, _int(old.get("detail")))
            exposure += weight * old_detail
            old_focus = old.get("focus")
            if old_focus in SEGMENTS:
                lag_by_focus[old_focus] += weight * old_detail
        values["lag_exposure"] = exposure
        values["lag_by_focus"] = lag_by_focus
        daily[channel] = values
        daily["detail"] += values["detail"]
        daily["attributed"] += values["orders"]
        total = STATE["channel"][channel]
        for key, value in values.items():
            if key in total:
                total[key] += value

        focus = receipt.get("focus") or focus_action.get(channel) or default_focus
        values["focus"] = focus
        if focus in SEGMENTS and (values["spend"] > 0 or values["touches"] > 0):
            fstats = STATE["focus"][channel][focus]
            for key in ("spend", "touches", "detail"):
                fstats[key] += values[key]

    # Platform claims can overlap.  For store-wide response learning, remove
    # impossible duplicate mass while retaining channel-level raw claims.
    global_orders = daily["orders"]
    attributed = daily["attributed"]
    scale = 1.0
    if global_orders > 0 and attributed > global_orders:
        scale = global_orders / float(attributed)
    response_orders = attributed * scale
    daily["response_orders"] = response_orders
    daily["organic"] = max(0.0, global_orders - response_orders)
    incremental_claims = 0.0
    for channel in CHANNELS:
        unique_orders = daily[channel]["orders"] * scale
        daily[channel]["orders_unique"] = unique_orders
        STATE["channel"][channel]["orders_unique"] += unique_orders
        lag_by_focus = daily[channel].get("lag_by_focus", {})
        lag_total = sum(_num(v) for v in _dict(lag_by_focus).values())
        if lag_total > 0:
            for segment in SEGMENTS:
                share = _num(_dict(lag_by_focus).get(segment)) / lag_total
                fstats = STATE["focus"][channel][segment]
                fstats["orders_unique"] += unique_orders * share
                fstats["lag_exposure"] += _num(_dict(lag_by_focus).get(segment))
        else:
            focus = daily[channel].get("focus")
            if focus in SEGMENTS:
                fstats = STATE["focus"][channel][focus]
                fstats["orders_unique"] += unique_orders
                fstats["lag_exposure"] += daily[channel]["lag_exposure"]
        incremental_claims += unique_orders * _incrementality(channel)
    daily["baseline"] = max(0.0, global_orders - incremental_claims)
    STATE["daily"][action_day] = daily
    STATE["response"]["visits"] += daily["detail"]
    STATE["response"]["orders"] += response_orders
    STATE["global"]["orders"] += global_orders
    STATE["global"]["organic"] += daily["organic"]
    STATE["global"]["baseline"] += daily["baseline"]

    if isinstance(action, dict):
        page = action.get("landing") if action.get("landing") in PAGES else "proof"
        bucket = _coupon_bucket(action.get("coupon_yuan", 0))
        for stats in (STATE["pages"][page], _coupon_stats(bucket)):
            stats["visits"] += daily["detail"]
            stats["orders"] += response_orders

    # Mature kept/returned orders are assigned to the action cohort whenever
    # possible.  Revenue per kept order identifies the coupon cohort exactly.
    kept = daily["kept"]
    returned = daily["returns"]
    STATE["global"]["kept"] += kept
    STATE["global"]["returns"] += returned
    mature = _find_mature_action(day, recent)
    if isinstance(mature, dict):
        page = mature.get("landing") if mature.get("landing") in PAGES else "proof"
        bucket = _coupon_bucket(mature.get("coupon_yuan", 0))
        for stats in (STATE["pages"][page], _coupon_stats(bucket)):
            stats["kept"] += kept
            stats["returns"] += returned

    active = STATE.get("study")
    if isinstance(active, dict) and day > active.get("start", 0):
        if (_int(recent.get("study_fen")) == 0 and
                not observation.get("study_busy")):
            STATE["study_rejected"] = True


def _record_studies(observation, day):
    for report in _list(observation.get("studies")):
        if not isinstance(report, dict):
            continue
        channel = report.get("channel")
        if channel not in CHANNELS:
            continue
        start = _int(report.get("start_day"), 1)
        key = (channel, start, _int(report.get("published_day"), day))
        if key in STATE["seen_reports"]:
            continue
        STATE["seen_reports"].add(key)
        end = _int(report.get("end_day"), start + 5)
        spend = 0
        for action_day in range(start, end + 1):
            rec = _dict(_dict(STATE["daily"].get(action_day)).get(channel))
            spend += max(0, _int(rec.get("spend")))
        treatment_n = max(0.0, _num(report.get("treatment_n")))
        control_n = max(0.0, _num(report.get("control_n")))
        treatment_kept = max(0.0, _num(report.get("treatment_kept")))
        control_kept = max(0.0, _num(report.get("control_kept")))
        raw_lift = 0.0
        variance = 1e18
        if treatment_n > 0 and control_n > 0:
            raw_lift = treatment_kept - control_kept * treatment_n / control_n
            pt = (treatment_kept + 0.5) / (treatment_n + 1.0)
            pc = (control_kept + 0.5) / (control_n + 1.0)
            variance = (treatment_n * pt * (1.0 - pt) +
                        treatment_n * treatment_n / control_n * pc * (1.0 - pc))
        reliability = raw_lift * raw_lift / (raw_lift * raw_lift + variance + 4.0)
        lift = raw_lift * reliability
        STATE["reports"][channel] = {
            "spend": spend, "lift": lift, "raw_lift": raw_lift,
            "variance": variance, "reliability": reliability,
            "treatment_kept": treatment_kept, "control_kept": control_kept,
            "start": start, "end": end, "published": day,
        }

    active = STATE.get("study")
    if not isinstance(active, dict):
        return
    channel = active.get("channel")
    start = _int(active.get("start"), day)
    report = _dict(STATE["reports"].get(channel))
    report_ready = bool(report) and _int(report.get("start"), -1) == start
    if report_ready or STATE.get("study_rejected") or day > start + 12:
        STATE["study"] = None
        STATE["study_rejected"] = False


def _choose_focus(observation, market, channel, forced=None):
    if forced in SEGMENTS:
        return forced
    reference, _ = _unit_cost(market, channel)
    reference = max(1.0, reference)
    market_factor = _market_factor(observation, market)
    stats = STATE["focus"][channel]
    total_spend = sum(stats[s]["spend"] for s in SEGMENTS)
    keep = _keep_rate()
    net = max(1000.0, _net_per_kept(0, keep))
    best = "run"
    best_score = -1e30
    for segment in SEGMENTS:
        signal = _segment_signal(market, channel, segment)
        receptive, _ = _panel_row(market, channel, segment)
        prior_detail = 0.30 * signal * market_factor / reference
        st = stats[segment]
        detail_rate = (st["detail"] + 4000.0 * prior_detail) / (st["spend"] + 4000.0)
        prior_order = PRIOR_ORDER_PER_VISIT[channel] * (0.85 + 0.30 * receptive)
        order_rate = (st["orders"] + 20.0 * prior_order) / (st["detail"] + 20.0)
        value = detail_rate * order_rate * net
        bonus = value * 0.22 * math.sqrt(
            math.log(1.0 + total_spend / 4000.0) / (1.0 + st["spend"] / 4000.0))
        score = value + bonus
        if segment == STATE.get("current_focus", {}).get(channel):
            score *= 1.03
        if score > best_score:
            best_score = score
            best = segment
    return best


def _market_response_priors(market, focuses):
    receptive = 0.0
    comparer = 0.0
    medians = []
    fit_index = 0.0
    substitutes = _dict(market.get("substitutes"))
    for channel in CHANNELS:
        segment = focuses[channel]
        r, p = _panel_row(market, channel, segment)
        receptive += r / 3.0
        comparer += p / 3.0
        sub = _dict(substitutes.get(segment))
        median = _num(sub.get("median_price_yuan"), 0.0)
        if median > 0:
            medians.append(median)
        fit_index += _num(sub.get("fit_index"), 100.0) / 300.0
    median = 699.0
    if medians:
        medians.sort()
        median = medians[len(medians) // 2]
    gap_factor = _clamp((699.0 - median) / 300.0, 0.0, 1.5)
    elasticity = 0.08 + 0.35 * comparer + 0.20 * comparer * gap_factor
    return receptive, comparer, gap_factor, elasticity, fit_index


def _response_components(market, focuses, page, coupon):
    receptive, comparer, gap_factor, elasticity, fit_index = _market_response_priors(market, focuses)
    base = _base_conversion()
    page_prior = {
        "fit": 0.95 + 0.10 * _clamp(fit_index, 0.6, 1.5),
        "proof": 0.80 + 0.40 * receptive,
        "deal": 0.75 + 0.40 * comparer + 0.001 * coupon,
    }
    if market.get("festival"):
        page_prior["deal"] += 0.10
    coupon_prior = 1.0 + elasticity * coupon / 100.0

    pst = STATE["pages"][page]
    cst = _coupon_stats(_coupon_bucket(coupon))
    page_rate = (pst["orders"] + 250.0 * base * page_prior[page]) / (pst["visits"] + 250.0)
    coupon_rate = (cst["orders"] + 300.0 * base * coupon_prior) / (cst["visits"] + 300.0)
    page_factor = _clamp(page_rate / base, 0.35, 2.5)
    coupon_factor = _clamp(coupon_rate / base, 0.35, 2.5)
    conversion = base * math.sqrt(page_factor * coupon_factor)
    if page == "deal":
        conversion *= coupon_factor ** 0.20

    global_keep = _keep_rate()
    page_keep = (pst["kept"] + 20.0 * global_keep) / (pst["kept"] + pst["returns"] + 20.0)
    coupon_keep = (cst["kept"] + 20.0 * global_keep) / (cst["kept"] + cst["returns"] + 20.0)
    keep = _clamp(math.sqrt(page_keep * coupon_keep), 0.50, 0.98)
    return conversion, keep, page_factor, coupon_factor


def _organic_rates():
    days = sorted(STATE["daily"], reverse=True)[:5]
    organic = 0.0
    visits = 0.0
    for action_day in days:
        rec = _dict(STATE["daily"].get(action_day))
        organic += _num(rec.get("organic"))
        visits += _num(rec.get("detail"))
    return (organic + 1.0) / (visits + 200.0), (organic + 1.0) / (len(days) + 1.0)


def _detail_rate():
    days = sorted(STATE["daily"], reverse=True)[:3]
    visits = 0.0
    for action_day in days:
        visits += _num(_dict(STATE["daily"].get(action_day)).get("detail"))
    # Before delivery starts, use a deliberately modest launch prior.
    return (visits + 1200.0) / (len(days) + 1.0)


def _recent_response_conversion():
    days = sorted(STATE["daily"], reverse=True)[:5]
    orders = 0.0
    visits = 0.0
    for action_day in days:
        rec = _dict(STATE["daily"].get(action_day))
        orders += _num(rec.get("response_orders"))
        visits += _num(rec.get("detail"))
    return _clamp((orders + 16.0) / (visits + 200.0), 0.01, 0.25)


def _counterfactual_conversion(market, focuses):
    """Estimate paid-response conversion under the base page and zero coupon.

    Page and coupon posteriors are marginal, so estimate their counterfactual
    separately and combine the two groups equally to avoid counting the same
    receipts twice.
    """
    pooled = _base_conversion()
    receptive, comparer, gap_factor, elasticity, fit_index = _market_response_priors(
        market, focuses)
    page_prior = {
        "fit": 0.95 + 0.10 * _clamp(fit_index, 0.6, 1.5),
        "proof": 0.80 + 0.40 * receptive,
        "deal": 0.75 + 0.40 * comparer,
    }
    page_estimates = []
    page_weights = []
    for page in PAGES:
        stats = STATE["pages"][page]
        prior = pooled * page_prior[page]
        rate = (stats["orders"] + 250.0 * prior) / (stats["visits"] + 250.0)
        page_estimates.append(rate / page_prior[page])
        page_weights.append(stats["visits"] + 250.0)
    coupon_estimates = []
    coupon_weights = []
    for coupon in (0, 20, 40, 80, 120, 160, 200):
        stats = _coupon_stats(coupon)
        prior_factor = 1.0 + elasticity * coupon / 100.0
        prior = pooled * prior_factor
        rate = (stats["orders"] + 300.0 * prior) / (stats["visits"] + 300.0)
        coupon_estimates.append(rate / prior_factor)
        coupon_weights.append(stats["visits"] + 300.0)
    page_mean = sum(a * b for a, b in zip(page_estimates, page_weights)) / sum(page_weights)
    coupon_mean = (sum(a * b for a, b in zip(coupon_estimates, coupon_weights)) /
                   sum(coupon_weights))
    return _clamp(0.5 * page_mean + 0.5 * coupon_mean, 0.01, 0.25)


def _baseline_rate():
    days = sorted(STATE["daily"], reverse=True)[:5]
    baseline = 0.0
    for action_day in days:
        baseline += _num(_dict(STATE["daily"].get(action_day)).get("baseline"))
    # A modest natural-demand prior prevents early coupons from being treated
    # as free merely because no store receipt exists yet.
    return (baseline + 10.0) / (len(days) + 1.0)


def _choose_page_and_coupon(market, focuses, day):
    receptive, comparer, gap_factor, _, _ = _market_response_priors(market, focuses)
    anchor = 40.0 * comparer + 0.15 * max(0.0, 699.0 * gap_factor) * comparer
    if market.get("festival"):
        anchor += 15.0
    anchor = int(_clamp(round(anchor / 10.0) * 10, 0, 160))

    locked = None
    if (day < STATE.get("coupon_lock_until", 0) and
            STATE.get("coupon_lock_value") is not None and
            not market.get("festival")):
        locked = int(STATE["coupon_lock_value"])
    forced_page = None
    if day <= 2:
        forced_page = "proof"
    elif day <= 4:
        forced_page = "fit"
    elif day <= 6:
        forced_page = "deal"

    candidates = set(range(0, 201, 20))
    candidates.add(anchor)
    if day <= 6:
        candidates = {0, 20, 40}
    if locked is not None:
        candidates = {locked}
    baseline_orders = _baseline_rate()
    detail_orders = _detail_rate()
    media_incrementality = _overall_incrementality()
    base_conversion = _counterfactual_conversion(market, focuses)
    recent_conversion = _recent_response_conversion()
    total_page_visits = sum(v["visits"] for v in STATE["pages"].values())
    total_coupon_visits = sum(v["visits"] for v in STATE["coupons"].values())

    best_page = forced_page or "proof"
    best_coupon = anchor
    best_score = -1e30
    for coupon in sorted(candidates):
        pages = (forced_page,) if forced_page else PAGES
        for page in pages:
            conversion, keep, _, _ = _response_components(market, focuses, page, coupon)
            net = keep * _margin(coupon) - (1.0 - keep) * RETURN_COST
            # baseline_orders was observed under recent page/coupon conditions.
            # Move it to the candidate and to the base-page/list-price counterfactual
            # instead of applying the response multiplier twice.
            candidate_baseline = baseline_orders * conversion / max(recent_conversion, 1e-9)
            base_baseline = baseline_orders * base_conversion / max(recent_conversion, 1e-9)
            baseline_effect = (candidate_baseline * _net_per_order(coupon, keep) -
                               base_baseline * _net_per_order(0, keep))
            pst = STATE["pages"][page]
            cst = _coupon_stats(_coupon_bucket(coupon))
            media_orders = detail_orders * conversion * media_incrementality
            page_bonus = media_orders * max(net, 1000.0) * 0.05 * math.sqrt(
                math.log(1.0 + total_page_visits / 250.0) /
                (1.0 + pst["visits"] / 250.0))
            coupon_bonus = media_orders * max(net, 1000.0) * 0.05 * math.sqrt(
                math.log(1.0 + total_coupon_visits / 300.0) /
                (1.0 + cst["visits"] / 300.0))
            score = (media_orders * net + baseline_effect +
                     page_bonus + coupon_bonus)
            if score > best_score:
                best_score = score
                best_page = page
                best_coupon = coupon

    if locked is None:
        STATE["coupon_lock_value"] = int(best_coupon)
        # Hold price through the initial page block design, then use short
        # blocks so coupon and page effects are not changed every day.
        STATE["coupon_lock_until"] = 7 if day <= 1 else day + 2
    return best_page, int(_clamp(best_coupon, 0, 200))


def _channel_value(observation, market, channel, focus, page, coupon):
    reference, _ = _unit_cost(market, channel)
    reference = max(1.0, reference)
    market_factor = _market_factor(observation, market)
    receptive, _ = _panel_row(market, channel, focus)
    panel_factor = 0.60 + 0.80 * receptive
    prior_detail = PRIOR_DETAIL_PER_TOUCH[channel] * panel_factor * market_factor / reference

    st = STATE["channel"][channel]
    fstats = STATE["focus"][channel][focus]
    aggregate_rate = (st["detail"] + 5000.0 * prior_detail) / (st["spend"] + 5000.0)
    focus_rate = (fstats["detail"] + 3000.0 * prior_detail) / (fstats["spend"] + 3000.0)
    visit_rate = aggregate_rate
    if fstats["spend"] > 0:
        visit_rate = 0.50 * aggregate_rate + 0.50 * focus_rate
    recent = _recent_channel(channel, 3)
    if recent["spend"] >= 500:
        visit_rate = 0.60 * visit_rate + 0.40 * recent["detail"] / float(recent["spend"])

    prior_order = PRIOR_ORDER_PER_VISIT[channel]
    aggregate_order = ((st["orders_unique"] + 20.0 * prior_order) /
                       (st["lag_exposure"] + 20.0))
    focus_order = ((fstats["orders_unique"] + 20.0 * prior_order) /
                   (fstats["lag_exposure"] + 20.0))
    order_per_visit = aggregate_order
    if fstats["detail"] > 0:
        order_per_visit = 0.50 * aggregate_order + 0.50 * focus_order
    _, _, page_factor, coupon_factor = _response_components(market, {c: focus if c == channel else STATE.get("current_focus", {}).get(c, focus) for c in CHANNELS}, page, coupon)
    response_multiplier = _clamp(math.sqrt(page_factor * coupon_factor), 0.60, 1.80)
    gross_rate = max(0.0, visit_rate * order_per_visit * response_multiplier)

    keep = _keep_rate()
    net = _net_per_kept(coupon, keep)
    value = gross_rate * _incrementality(channel) * keep * net

    # Repeated traffic is generally less valuable at the margin than fresh reach.
    first_share = (st["first"] + 10.0) / (st["touches"] + 20.0)
    value *= 0.75 + 0.25 * min(1.0, first_share / 0.60)

    # A published randomized report has already calibrated _incrementality().
    # Its treatment lift is not proportional to spend outside the sampled group.
    # Every channel loses the unobservable tail of its claim window near the
    # end of the selling horizon, whether or not a study report exists.
    value *= _horizon_fraction(channel, _int(observation.get("day"), 1))
    return _clamp(value, -2.0, 20.0)


def _supply_cap(market, channel):
    if _reliably_negative(channel):
        return 0.0
    media = _dict(_dict(market.get("media")).get(channel))
    available = max(0.0, _num(media.get("available_touches")))
    reference, unit = _unit_cost(market, channel)
    if available <= 0 or reference <= 0 or unit <= 0:
        return 0.0
    return available * unit * 1.10


def _bid_cap(market, channel, authorized, value):
    if authorized <= 0 or value <= 0 or _reliably_negative(channel):
        return 0
    reference, unit = _unit_cost(market, channel)
    if reference <= 0 or unit <= 0:
        return 0
    multiplier = 1.15 if value < 0.8 else (1.35 if value < 1.5 else 1.60)
    return int(math.ceil(unit * multiplier))


def _allocate(target, values, floors, caps, active_channel=None):
    weights = {}
    for channel in CHANNELS:
        spend = STATE["channel"][channel]["spend"]
        explore = 0.30 / math.sqrt(1.0 + spend / 20000.0)
        weight = max(0.0, values[channel]) ** 1.20 + explore
        report = _dict(STATE["reports"].get(channel))
        if values[channel] < 0 and spend > 30000 and not report:
            weight *= 0.25
        if _reliably_negative(channel):
            weight = 0.0
        if active_channel == channel:
            weight += 0.50
        weights[channel] = weight
    total_weight = sum(weights.values())
    if total_weight <= 0:
        weights = {c: 1.0 for c in CHANNELS}
        total_weight = 3.0

    allocation = {}
    floor_budget = 0.0
    for channel in CHANNELS:
        amount = min(target * floors.get(channel, 0.0), caps.get(channel, 0.0))
        allocation[channel] = amount
        floor_budget += amount
    remaining = max(0.0, target - floor_budget)
    for channel in CHANNELS:
        allocation[channel] += remaining * weights[channel] / total_weight

    for _ in range(8):
        excess = 0.0
        free = []
        for channel in CHANNELS:
            cap = caps.get(channel, 0.0)
            if allocation[channel] > cap + 1e-9:
                excess += allocation[channel] - cap
                allocation[channel] = cap
            else:
                free.append(channel)
        if excess <= 1e-9 or not free:
            break
        free_weight = sum(weights[c] for c in free)
        if free_weight <= 0:
            break
        for channel in free:
            allocation[channel] += excess * weights[channel] / free_weight

    result = {c: max(0, int(math.floor(allocation[c]))) for c in CHANNELS}
    left = int(math.floor(target)) - sum(result.values())
    for channel in sorted(CHANNELS, key=lambda c: values[c], reverse=True):
        if left <= 0:
            break
        if values[channel] <= 0:
            continue
        room = max(0, int(math.floor(caps.get(channel, 0.0))) - result[channel])
        add = min(left, room)
        result[channel] += add
        left -= add
    return result


def _stock_scale(observation, day):
    stock = max(0.0, _num(observation.get("stock_units")))
    current = stock
    total = stock
    for item in _list(observation.get("inbound")):
        if not isinstance(item, dict):
            continue
        units = max(0.0, _num(item.get("units")))
        total += units
        if _int(item.get("day"), day + 1) <= day:
            current += units
    if current <= 0:
        return 0.0
    recent_orders = []
    for action_day in sorted(STATE["daily"], reverse=True)[:3]:
        recent_orders.append(_num(_dict(STATE["daily"].get(action_day)).get("orders")))
    if not recent_orders or sum(recent_orders) <= 0:
        return 1.0
    average_orders = sum(recent_orders) / len(recent_orders)
    baseline_orders = _baseline_rate()
    incremental_daily = max(1.0, average_orders - baseline_orders)
    selling_days = max(0.0, 36.0 - day)
    incremental_stock = total - baseline_orders * selling_days
    scale = 1.0
    if incremental_stock <= 0:
        scale = 0.0
    else:
        incremental_cover = incremental_stock / incremental_daily
        if incremental_cover < 2.0:
            scale = 0.0
        elif incremental_cover < 6.0:
            scale = incremental_cover / 6.0
    future_days = [_int(item.get("day"), day + 1) - day
                  for item in _list(observation.get("inbound"))
                  if isinstance(item, dict) and _int(item.get("day"), day + 1) > day]
    if future_days:
        gap = min(max(1.0, float(min(future_days))), max(1.0, selling_days))
        current_incremental = current - baseline_orders * gap
        if current_incremental <= 0:
            scale = 0.0
        else:
            gap_cover = current_incremental / (incremental_daily * gap)
            if gap_cover < 1.0:
                scale = min(scale, max(0.0, gap_cover))
    return scale


def _study_request(observation, market, day, remaining):
    if observation.get("study_busy") or STATE.get("study") is not None:
        return None
    if remaining < STUDY_COST or day > 16:
        return None
    for channel in ("search", "video", "review"):
        if channel in STATE["reports"]:
            continue
        media = _dict(_dict(market.get("media")).get(channel))
        if _num(media.get("available_touches")) > 0 and _num(media.get("quote_fen_per_touch")) > 0:
            return channel
    return None


def _empty_action(day):
    STATE["last_day"] = day
    STATE["last_action"] = None
    STATE["cached_action"] = {}
    STATE["actions"][day] = None
    return {}


def decide(observation):
    if not isinstance(observation, dict):
        observation = {}
    day = _int(observation.get("day"), _int(observation.get("round"), 1))
    if day < 1:
        day = 1

    if STATE and day == STATE.get("last_day", 0) and STATE.get("cached_action") is not None:
        return copy.deepcopy(STATE["cached_action"])
    if not STATE or day <= STATE.get("last_day", 0):
        _reset()

    _record_observation(observation, day)
    _record_studies(observation, day)

    market = _dict(observation.get("market"))
    remaining = max(0, _int(observation.get("remaining_fen")))
    rounds = max(day, _int(observation.get("rounds"), 28))
    days_left = max(1, rounds - day + 1)
    stock_scale = _stock_scale(observation, day)

    study_channel = None
    if stock_scale > 0:
        study_channel = _study_request(observation, market, day, remaining)
    active = _dict(STATE.get("study"))
    active_channel = active.get("channel") if active else None
    active_window = bool(active_channel and day <= _int(active.get("end"), day))

    focuses = {}
    for channel in CHANNELS:
        forced = active.get("focus") if active_window and active_channel == channel else None
        focuses[channel] = _choose_focus(observation, market, channel, forced)
    STATE["current_focus"] = dict(focuses)

    page, coupon = _choose_page_and_coupon(market, focuses, day)
    values = {c: _channel_value(observation, market, c, focuses[c], page, coupon)
              for c in CHANNELS}

    reserve = STUDY_COST if study_channel else 0
    budget = max(0, remaining - reserve)
    if budget <= 0 or stock_scale <= 0:
        return _empty_action(day)

    raw_weights = {}
    for channel in CHANNELS:
        spend = STATE["channel"][channel]["spend"]
        raw_weights[channel] = max(0.0, values[channel]) ** 1.2 + 0.30 / math.sqrt(1.0 + spend / 20000.0)
    weight_sum = sum(raw_weights.values()) or 1.0
    average_value = sum(values[c] * raw_weights[c] for c in CHANNELS) / weight_sum

    # A store-wide coupon also discounts orders which would have happened
    # without media.  Charge that fixed leakage to the pacing decision.
    daily_budget = budget / float(days_left)
    response_conversion, response_keep, _, _ = _response_components(
        market, focuses, page, coupon)
    recent_conversion = _recent_response_conversion()
    observed_baseline = _baseline_rate()
    candidate_baseline = observed_baseline * response_conversion / max(recent_conversion, 1e-9)
    base_baseline = (observed_baseline * _counterfactual_conversion(market, focuses) /
                     max(recent_conversion, 1e-9))
    baseline_effect = (candidate_baseline * _net_per_order(coupon, response_keep) -
                       base_baseline * _net_per_order(0, response_keep))
    average_value -= baseline_effect / max(1000.0, daily_budget)

    if day <= 6:
        value_scale = 1.0
        pace = 0.90
    else:
        if average_value >= 1.5:
            value_scale = 1.35
        elif average_value >= 1.0:
            value_scale = 1.10
        elif average_value >= 0.7:
            value_scale = 0.80
        elif average_value >= 0.4:
            value_scale = 0.45
        elif average_value >= 0.2:
            value_scale = 0.20
        else:
            value_scale = 0.05
        pace = 1.05 if day <= 12 else 1.0
        if day >= 24 and average_value >= 1.0:
            pace = 1.10
    target = daily_budget * pace * value_scale * stock_scale
    target = min(target, float(budget))

    floors = {}
    for channel in CHANNELS:
        if day <= 4:
            floors[channel] = 0.16
        elif day <= 10:
            floors[channel] = 0.06
        elif channel not in STATE["reports"]:
            floors[channel] = 0.04
        else:
            floors[channel] = 0.0
        if ((active_window and active_channel == channel) or
                study_channel == channel):
            floors[channel] = max(floors[channel], 0.30)
    caps = {c: _supply_cap(market, c) for c in CHANNELS}
    spend = _allocate(target, values, floors, caps,
                     active_channel if active_window else None)

    tested_channel = study_channel or (active_channel if active_window else None)
    if tested_channel in CHANNELS:
        minimum = min(300000.0, budget * 0.20, caps.get(tested_channel, 0.0))
        desired = max(float(spend[tested_channel]), minimum)
        delta = desired - spend[tested_channel]
        spend[tested_channel] = int(math.floor(desired))
        if delta > 0:
            others = [c for c in CHANNELS if c != tested_channel]
            excess = max(0, sum(spend.values()) - int(budget))
            if excess > 0 and others:
                other_total = sum(spend[c] for c in others)
                for channel in others:
                    cut = min(spend[channel], int(math.ceil(excess * spend[channel] / max(1, other_total))))
                    spend[channel] -= cut

    for channel in CHANNELS:
        if spend[channel] < 100 or _reliably_negative(channel):
            spend[channel] = 0
    if sum(spend.values()) <= 0:
        return _empty_action(day)
    if sum(spend.values()) > budget:
        excess = sum(spend.values()) - budget
        for channel in sorted(CHANNELS, key=lambda c: values[c]):
            cut = min(excess, spend[channel])
            spend[channel] -= cut
            excess -= cut
    if sum(spend.values()) <= 0:
        return _empty_action(day)

    overall_scores = {s: sum(_segment_signal(market, c, s) for c in CHANNELS) for s in SEGMENTS}
    overall_focus = max(SEGMENTS, key=lambda s: overall_scores[s])
    action = {
        "spend_fen": {c: int(max(0, spend[c])) for c in CHANNELS},
        "focus": overall_focus,
        "channel_focus": {c: focuses[c] for c in CHANNELS},
        "landing": page,
        "coupon_yuan": int(_clamp(coupon, 0, 699)),
        "max_touch_bid_fen": {
            c: _bid_cap(market, c, spend[c],
                        max(values[c], 0.8) if c == tested_channel else values[c])
            for c in CHANNELS
        },
    }
    if study_channel:
        action["study"] = study_channel
        STATE["study"] = {"channel": study_channel, "focus": focuses[study_channel],
                          "start": day, "end": day + 5}
        STATE["study_rejected"] = False
    else:
        action["study"] = "none"

    STATE["last_day"] = day
    STATE["last_action"] = copy.deepcopy(action)
    STATE["cached_action"] = copy.deepcopy(action)
    STATE["actions"][day] = copy.deepcopy(action)
    return copy.deepcopy(action)


_reset()
