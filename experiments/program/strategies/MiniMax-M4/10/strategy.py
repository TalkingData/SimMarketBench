# -*- coding: utf-8 -*-
"""Online operating policy for the six-week outdoor equipment shop.

Only the standard library is used.  State is kept in this module for one
market/process and is reset when the round number moves backwards.
"""

import math
import statistics

BASE_PRICES = [699, 599, 129, 89]
COST_FEN = [39000, 33500, 6500, 4300]
RUSH_NUM = 112
RUSH_DEN = 100
FIXED_DAILY_FEN = 1500000
CONTENT_COST_FEN = 80000
SHIPPING_FEN = 1600
CHANNEL_RATE = 0.97

# Initial demand and conversion priors are intentionally conservative.  They
# are replaced quickly by receipts, while still giving sensible day-1 actions.
PRIOR_ORDERS = [8.0, 7.0, 14.0, 20.0]
PRIOR_CONVERSION = [0.040, 0.035, 0.070, 0.100]
MEDIA_TESTS = [500, 1000, 2000]

_STATE = {}


def _new_state():
    return {
        "last_round": 0,
        "last_action": None,
        "actions": [],
        "receipts": [],
        "rates": list(PRIOR_ORDERS),
        "conversion": list(PRIOR_CONVERSION),
        "order_history": [[] for _ in range(4)],
        "total_history": [],
        "weekend_factor": 1.20,
        "attach": 0.55,
        "attach_samples": [],
        "prev_orders": None,
        "prev_bundle": True,
        "arrival_rate": 0.55,
        "reservation_conversion": 0.50,
        "last_interest": None,
        "refund_rate": [0.03, 0.03, 0.03, 0.03],
        "price_mult": [1.0, 1.0, 1.0, 1.0],
        "media_obs": [],
        "content_obs": [],
        "content_days": set(),
        "last_media_day": -99,
        "media_level": 0.0,
        # Observation.sessions contains only today/future dates.  Keep the
        # complete schedule ourselves so weekly crew capacity is not exceeded.
        "known_sessions": set(),
        "announced_days": set(),
        # Contextual ridge model observations: one row per receipt/product.
        "model_obs": [],
        "last_context": None,
        "price_trial_index": 0,
    }


def _state():
    global _STATE
    if not _STATE:
        _STATE = _new_state()
    return _STATE


def _as_int(value, default=0):
    try:
        if isinstance(value, bool):
            return int(value)
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _as_float(value, default=0.0):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _vec(value, size=4, default=0):
    result = [default] * size
    try:
        for i in range(min(size, len(value))):
            result[i] = max(0, _as_int(value[i], default))
    except (TypeError, ValueError):
        pass
    return result


def _week(day):
    return (max(1, day) - 1) // 7


def _dow(day):
    return (max(1, day) - 1) % 7 + 1


def _key(mapping, day):
    if not isinstance(mapping, dict):
        return None
    for key in (str(day), day):
        if key in mapping:
            return mapping[key]
    return None


def _sessions(obs):
    result = []
    raw = obs.get("sessions")
    if isinstance(raw, list):
        for value in raw:
            day = _as_int(value, 0)
            if 1 <= day <= 42 and day not in result:
                result.append(day)
    return result


def _peer_stats(obs):
    """Median and lower-quartile peer price for each product."""
    medians = [None] * 4
    lower = [None] * 4
    peers = obs.get("peer_prices")
    if not isinstance(peers, list):
        return medians, lower
    for i in range(4):
        values = []
        for row in peers:
            try:
                value = _as_float(row[i], None)
            except (TypeError, IndexError):
                continue
            if value is not None and value > 0:
                values.append(value)
        if values:
            values.sort()
            medians[i] = statistics.median(values)
            pos = 0.25 * (len(values) - 1)
            lo = int(math.floor(pos))
            hi = int(math.ceil(pos))
            lower[i] = values[lo] + (values[hi] - values[lo]) * (pos - lo)
    return medians, lower


def _peer_count(obs, day):
    peers = obs.get("peer_sessions")
    if not isinstance(peers, list):
        return 0
    count = 0
    for row in peers:
        try:
            if any(_as_int(value, -1) == day for value in row):
                count += 1
        except TypeError:
            continue
    return count


def _receipt_orders(receipt):
    return _vec(receipt.get("orders") if isinstance(receipt, dict) else None, 4, 0)


def _rush_unit_cost(i):
    # Round upwards: the cash validator must never be underestimated.
    return (COST_FEN[i] * RUSH_NUM + RUSH_DEN - 1) // RUSH_DEN


def _order_contribution_fen(prices, bundle, attach, refund_rate):
    """Expected contribution per order, in fen, using the observed mix."""
    values = []
    for i in range(4):
        revenue = float(prices[i]) * 100.0
        cost = float(COST_FEN[i])
        if i == 0 and bundle:
            revenue += attach * float(prices[3]) * 100.0
            cost += attach * float(COST_FEN[3])
        margin = revenue * CHANNEL_RATE - cost - SHIPPING_FEN
        r = max(0.0, min(0.6, float(refund_rate[i])))
        # A returned order loses both shipping legs; stock itself comes back.
        values.append((1.0 - r) * margin - r * 2.0 * SHIPPING_FEN)
    return values


def _blended_order_value(st, action, orders):
    prices = _vec(action.get("prices"), 4, 0) if isinstance(action, dict) else []
    prices = [prices[i] if prices[i] > 0 else BASE_PRICES[i] for i in range(4)]
    bundle = bool(action.get("bundle", True)) if isinstance(action, dict) else True
    values = _order_contribution_fen(prices, bundle, st["attach"], st["refund_rate"])
    weights = [float(x) for x in orders]
    if sum(weights) <= 0:
        weights = list(PRIOR_ORDERS)
    total = sum(weights)
    return sum(values[i] * weights[i] for i in range(4)) / total


def _update_weekend_factor(st):
    weekend = []
    weekday = []
    for day, total in st["total_history"][-28:]:
        if _dow(day) in (6, 7):
            weekend.append(total)
        else:
            weekday.append(total)
    if len(weekend) >= 2 and len(weekday) >= 3:
        observed = (statistics.mean(weekend) + 0.5) / (statistics.mean(weekday) + 0.5)
        observed = max(0.70, min(1.80, observed))
        st["weekend_factor"] = 0.70 * st["weekend_factor"] + 0.30 * observed


def _update_from_receipt(st, obs, action, context=None):
    receipt = obs.get("receipt")
    if not isinstance(receipt, dict) or not receipt:
        return
    day = _as_int(receipt.get("day"), 0)
    if day <= 0:
        return

    orders = _receipt_orders(receipt)
    refunds = _vec(receipt.get("refund_orders"), 4, 0)
    visits = max(0, _as_int(receipt.get("visits"), 0))
    sellout_raw = receipt.get("session_sellout")
    sellout = [False] * 4
    if isinstance(sellout_raw, list):
        for i in range(min(4, len(sellout_raw))):
            sellout[i] = bool(sellout_raw[i])

    estimated = [float(x) for x in orders]
    # The first two receipts can contain inherited/pending orders.  They are
    # still used for promotion attribution below, but not for demand levels.
    learn_demand = True
    context = context if isinstance(context, dict) else {}
    receipt_factor = max(0.50, _as_float(context.get("day_factor"),
                                         _day_factor(st, obs, day)))
    context_prices = context.get("prices", [])
    context_refs = context.get("refs", [])
    for i in range(4):
        if not learn_demand:
            continue
        if visits > 0:
            observed_conversion = float(orders[i]) / float(visits)
            old_conversion = st["conversion"][i]
            if not sellout[i]:
                st["conversion"][i] = 0.70 * old_conversion + 0.30 * observed_conversion
            else:
                # Observed orders are censored by stock.  Do not learn a lower
                # conversion from a sell-out; infer demand from prior conversion.
                estimated[i] = max(float(orders[i]), float(visits) * old_conversion)
        if orders[i] > 0:
            observed_refund = min(0.6, float(refunds[i]) / float(orders[i]))
            st["refund_rate"][i] = 0.85 * st["refund_rate"][i] + 0.15 * observed_refund

        # Gentle price feedback from conversion surprises.  Live/content
        # effects remain possible, hence the small 1% move.
        if visits > 20 and not sellout[i] and old_conversion > 0:
            ratio = (float(orders[i]) / float(visits)) / old_conversion
            if ratio > 1.55:
                st["price_mult"][i] = min(1.08, st["price_mult"][i] * 1.010)
            elif ratio < 0.45:
                st["price_mult"][i] = max(0.92, st["price_mult"][i] * 0.990)

        # Store a weekday/base-price-equivalent rate.  _demand_between applies
        # seasonality once, while the price optimiser applies price and peer
        # effects.  The elasticity is constrained to be negative and is
        # regularised towards -2, so this cannot explode on sparse data.
        elasticity = _elasticity(st, i)
        try:
            actual_price = float(context_prices[i])
        except (TypeError, IndexError):
            actual_price = float(BASE_PRICES[i])
        if actual_price <= 0:
            actual_price = float(BASE_PRICES[i])
        price_norm = (float(BASE_PRICES[i]) / actual_price) ** elasticity
        try:
            peer_ref = float(context_refs[i])
        except (TypeError, IndexError):
            peer_ref = float(BASE_PRICES[i])
        market_norm = _market_factor(peer_ref, float(BASE_PRICES[i]), elasticity)
        price_norm = max(0.25, min(4.0, price_norm / max(0.25, market_norm)))
        estimated[i] = max(0.0, estimated[i]) * price_norm / receipt_factor
        history = st["order_history"][i]
        history.append(max(0.0, estimated[i]))
        if len(history) > 14:
            history.pop(0)
        st["rates"][i] = 0.66 * st["rates"][i] + 0.34 * max(0.0, estimated[i])

    if learn_demand:
        st["total_history"].append((day, sum(estimated)))
        if len(st["total_history"]) > 42:
            st["total_history"].pop(0)
        _update_weekend_factor(st)

    # Dispatch is normally one day after payment.  Ignore the first two days
    # because inherited orders are mixed into dispatch figures.
    dispatched = _vec(receipt.get("dispatched"), 4, 0)
    previous = st.get("prev_orders")
    if day >= 3 and previous is not None and st.get("prev_bundle"):
        family = float(previous[0])
        if family >= 3 and dispatched[0] >= 0.6 * family:
            extra_lamps = float(dispatched[3]) - float(previous[3])
            sample = max(0.0, min(1.0, extra_lamps / family))
            st["attach_samples"].append(sample)
            if len(st["attach_samples"]) > 10:
                st["attach_samples"].pop(0)
            st["attach"] = 0.70 * st["attach"] + 0.30 * sample

    arrivals = _as_int(receipt.get("reservation_arrivals"), 0)
    interest = st.get("last_interest")
    if interest is not None and arrivals > 0 and sum(interest) > 0:
        rate = max(0.05, min(1.0, float(arrivals) / float(sum(interest))))
        st["arrival_rate"] = 0.75 * st["arrival_rate"] + 0.25 * rate
    reservation_orders = _as_int(receipt.get("reservation_orders_estimate"), -1)
    if arrivals > 0 and reservation_orders >= 0:
        conversion = max(0.05, min(1.0, float(reservation_orders) / float(arrivals)))
        st["reservation_conversion"] = 0.75 * st["reservation_conversion"] + 0.25 * conversion

    # Direct response observations.  Content and paid media are kept apart
    # so that entry 2 can be attributed cleanly.
    entry_orders = _vec(receipt.get("entry_orders"), 3, 0)
    entry_visits = _vec(receipt.get("entry_visits"), 3, 0)
    if isinstance(action, dict):
        media = max(0, _as_int(action.get("media"), 0))
        content = bool(action.get("content", False))
        content_hours = _as_int(receipt.get("content_hours"), 0)
        value = _blended_order_value(st, action, orders)
        if media > 0 and not content:
            st["media_obs"].append({
                "spend": float(media), "orders": float(entry_orders[2]),
                "visits": float(entry_visits[2]), "value": float(value),
            })
            if len(st["media_obs"]) > 10:
                st["media_obs"].pop(0)
        if content and media == 0 and content_hours > 0:
            # Content also creates reservations.  Value only a discounted,
            # expected fraction of them; this avoids treating a reservation
            # as a guaranteed order while still rewarding useful content.
            new_res = max(0, _as_int(receipt.get("new_reservations"), 0))
            future_orders = (new_res * st["arrival_rate"]
                             * st["reservation_conversion"] * 0.50)
            st["content_obs"].append({
                "spend": 800.0,
                "orders": float(entry_orders[2]) + future_orders,
                "visits": float(entry_visits[2]), "value": float(value),
            })
            if len(st["content_obs"]) > 10:
                st["content_obs"].pop(0)
        if content_hours > 0:
            st["content_days"].add(day)
        else:
            st["content_days"].discard(day)

    _record_model_observation(st, receipt, context if isinstance(context, dict) else {})
    st["prev_orders"] = orders
    st["prev_bundle"] = bool(action.get("bundle", True)) if isinstance(action, dict) else True
    st["receipts"].append(receipt)
    if len(st["receipts"]) > 60:
        st["receipts"].pop(0)


# The weak elasticity prior avoids committing to a price response before
# the staggered early price trials provide identification.
MODEL_PRIOR_MEAN = [-2.5, 1.0, -2.0, 0.15, 0.10, 0.10, 0.0, 0.05, 0.10, 0.0]
MODEL_PRIOR_PREC = [0.5, 3.0, 3.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]
OPTIMIZER_WEIGHT = 0.50
PRICE_TRIALS = [(0, 0.92), (0, 1.08), (1, 0.92), (1, 1.08),
                (2, 0.92), (2, 1.08), (3, 0.92), (3, 1.08)]


def _solve_linear(matrix, vector):
    """Small pivoted Gaussian elimination; returns None on singularity."""
    n = len(vector)
    a = [list(map(float, row)) + [float(vector[i])] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-10:
            return None
        if pivot != col:
            a[col], a[pivot] = a[pivot], a[col]
        div = a[col][col]
        for j in range(col, n + 1):
            a[col][j] /= div
        for r in range(n):
            if r == col:
                continue
            factor = a[r][col]
            if factor == 0.0:
                continue
            for j in range(col, n + 1):
                a[r][j] -= factor * a[col][j]
    return [a[i][n] for i in range(n)]


def _model_features(context, receipt, i, st):
    visits = max(0, _as_int(receipt.get("visits"), 0))
    live_hours = max(0, _as_int(receipt.get("live_hours"), 0))
    content_hours = max(0, _as_int(receipt.get("content_hours"), 0))
    media = max(0, _as_int(context.get("media"), 0))
    prices = context.get("prices", BASE_PRICES)
    refs = context.get("refs", BASE_PRICES)
    try:
        price = float(prices[i])
        ref = float(refs[i])
    except (TypeError, IndexError):
        price, ref = float(BASE_PRICES[i]), float(BASE_PRICES[i])
    if price <= 0:
        price = float(BASE_PRICES[i])
    if ref <= 0:
        ref = float(BASE_PRICES[i])
    arrivals = max(0, _as_int(receipt.get("reservation_arrivals"), 0))
    returning = max(0, _as_int(receipt.get("returning_estimate"), 0))
    factor = max(0.50, _as_float(context.get("day_factor"), 1.0))
    return [
        1.0,
        math.log(float(visits) + 1.0),
        math.log(price / ref),
        min(1.5, float(live_hours) / 5.0),
        min(1.5, float(content_hours) / 3.0),
        math.log1p(float(media)) / math.log1p(1000.0),
        math.log(factor),
        min(3.0, float(arrivals) / 10.0),
        1.0 if (i == 0 and bool(context.get("bundle", True))) else 0.0,
        min(1.0, float(returning) / (float(visits) + 1.0)),
    ]


def _record_model_observation(st, receipt, context):
    if not isinstance(receipt, dict) or not isinstance(context, dict):
        return
    orders = _receipt_orders(receipt)
    sellout_raw = receipt.get("session_sellout")
    sellout = [False] * 4
    if isinstance(sellout_raw, list):
        for i in range(min(4, len(sellout_raw))):
            sellout[i] = bool(sellout_raw[i])
    for i in range(4):
        # A sell-out censors demand and would bias elasticity downward.
        if sellout[i]:
            continue
        x = _model_features(context, receipt, i, st)
        y = math.log(float(orders[i]) + 0.5)
        st["model_obs"].append({"x": x, "y": y, "product": i})
    if len(st["model_obs"]) > 168:
        st["model_obs"].pop(0)


def _model_coefficients(st, product):
    n = len(MODEL_PRIOR_MEAN)
    matrix = [[0.0] * n for _ in range(n)]
    vector = [0.0] * n
    for j in range(n):
        matrix[j][j] = MODEL_PRIOR_PREC[j]
        vector[j] = MODEL_PRIOR_PREC[j] * MODEL_PRIOR_MEAN[j]
    rows = [row for row in st["model_obs"] if row.get("product") == product]
    # Recent observations receive a little more weight, which helps when a
    # market changes its response during the six weeks.
    for pos, row in enumerate(rows):
        weight = 1.0 + 0.5 * (pos + 1) / max(1, len(rows))
        x = row["x"]
        y = float(row["y"])
        for j in range(n):
            vector[j] += weight * x[j] * y
            for k in range(n):
                matrix[j][k] += weight * x[j] * x[k]
    result = _solve_linear(matrix, vector)
    return result if result is not None else list(MODEL_PRIOR_MEAN)


def _elasticity(st, product):
    coefficient = _model_coefficients(st, product)[2]
    return max(-4.0, min(-0.35, coefficient))


def _channel_effect(st, index):
    values = [_model_coefficients(st, i)[index] for i in range(4)]
    return statistics.mean(values)


def _live_target(st):
    if len(st["model_obs"]) < 16:
        return 4
    effect = _channel_effect(st, 3)
    if effect > 0.24:
        return 5
    if effect < 0.04:
        return 3
    return 4


def _base_forecast(st):
    result = []
    for i in range(4):
        history = st["order_history"][i]
        if not history:
            result.append(max(0.35, st["rates"][i]))
            continue
        recent = history[-6:]
        median = statistics.median(recent)
        level = st["rates"][i]
        trend = 0.0
        if len(history) >= 4:
            trend = (history[-1] - history[-4]) / 3.0
        forecast = 0.50 * level + 0.50 * median + 0.10 * trend
        result.append(max(0.35, forecast))
    return result


def _day_factor(st, obs, day):
    factor = st["weekend_factor"] if _dow(day) in (6, 7) else 1.0
    if _dow(day) in (6, 7):
        outlook = _as_float(obs.get("weekend_outlook"), 1.0)
        factor *= max(0.72, min(1.40, 1.0 + 0.55 * (outlook - 1.0)))
    return factor


def _unit_rates(base_rates, bundle, attach):
    rates = list(base_rates)
    if bundle:
        rates[3] += attach * base_rates[0]
    return rates


def _demand_between(st, obs, rates, start_day, end_day):
    total = [0.0] * 4
    for day in range(max(1, start_day), min(42, end_day) + 1):
        factor = _day_factor(st, obs, day)
        for i in range(4):
            total[i] += rates[i] * factor
    return total


def _inbound_map(obs, round_no):
    result = {}
    inbound = obs.get("inbound")
    if not isinstance(inbound, list):
        return result
    for offset, row in enumerate(inbound):
        day = round_no + 1 + offset
        if day > 42:
            continue
        result[day] = _vec(row, 4, 0)
    return result


def _position(obs, round_no, i, end_day=42):
    total = _vec(obs.get("stock"), 4, 0)[i]
    inbound = obs.get("inbound")
    if isinstance(inbound, list):
        for offset, row in enumerate(inbound):
            day = round_no + 1 + offset
            if day > end_day:
                continue
            try:
                total += max(0, _as_int(row[i], 0))
            except (TypeError, IndexError):
                pass
    return float(total)


def _cash_budget_fen(obs, round_no):
    cash = _as_int(obs.get("cash_fen"), 0)
    remaining = max(0, 42 - round_no + 1)
    reserve = FIXED_DAILY_FEN * min(7, remaining) + 1000000
    return max(0, cash - reserve)


def _price_floor(i, round_no):
    # The terminal stock recovery is 90% of cost.  A sale is preferable as
    # long as its net proceeds exceed that recovery with a small cushion.
    cushion = 1.10 if round_no < 34 else (1.06 if round_no < 39 else 1.02)
    salvage = 0.90 * COST_FEN[i]
    return (salvage + SHIPPING_FEN) / CHANNEL_RATE * cushion / 100.0


def _market_factor(peer_price, base_price, elasticity):
    """Moderate cross-price effect of the peer market on demand."""
    try:
        peer_price = float(peer_price)
        base_price = float(base_price)
    except (TypeError, ValueError):
        return 1.0
    if peer_price <= 0 or base_price <= 0:
        return 1.0
    factor = (peer_price / base_price) ** (-0.5 * elasticity)
    return max(0.72, min(1.38, factor))


def _price_candidates(i, round_no, current, anchor, peer):
    floor = float(_price_floor(i, round_no))
    ceiling = float(BASE_PRICES[i]) * 1.18
    if peer is not None:
        ceiling = max(ceiling, min(float(BASE_PRICES[i]) * 1.28,
                                  float(peer) * 1.10))
    lo = max(1, int(math.ceil(floor)))
    hi = max(lo, int(math.floor(ceiling)))
    values = {lo, hi}
    for value in (current, anchor, peer):
        try:
            value = int(round(float(value)))
        except (TypeError, ValueError):
            continue
        if value > 0:
            values.add(max(lo, min(hi, value)))
    for step in range(41):
        values.add(int(round(lo + (hi - lo) * step / 40.0)))
    return sorted(values)


def _single_price_objective(price, i, base_rate, position, factor_sum,
                            elasticity, market, refund_rate):
    demand = base_rate * factor_sum * market * (float(price) / BASE_PRICES[i]) ** elasticity
    sold = max(0.0, min(position, demand))
    salvage = 0.90 * COST_FEN[i] / 100.0
    kept = 1.0 - refund_rate
    return (kept * (CHANNEL_RATE * float(price) * sold
                    - 16.0 * sold - salvage * sold)
            - refund_rate * 32.0 * sold)


def _family_lamp_objective(p0, p3, base_rates, positions, factor_sum,
                           elasticities, markets, attach, bundle, refunds):
    """Contribution of family-tent and lamp prices, including attached lamps."""
    if bundle:
        effective = (float(p0) + attach * float(p3)) / (
            float(BASE_PRICES[0]) + attach * float(BASE_PRICES[3]))
    else:
        effective = float(p0) / float(BASE_PRICES[0])
    family_demand = (base_rates[0] * factor_sum * markets[0]
                     * max(0.05, effective) ** elasticities[0])
    lamp_demand = (base_rates[3] * factor_sum * markets[3]
                   * (float(p3) / float(BASE_PRICES[3])) ** elasticities[3])
    family_sold = max(0.0, min(positions[0], family_demand))
    attached = 0.0
    if bundle:
        attached = max(0.0, min(attach * family_sold, positions[3]))
    lamp_sold = max(0.0, min(positions[3] - attached, lamp_demand))

    salvage0 = 0.90 * COST_FEN[0] / 100.0
    salvage3 = 0.90 * COST_FEN[3] / 100.0
    gross = family_sold * float(p0) + attached * float(p3)
    r0 = refunds[0]
    r3 = refunds[3]
    family_value = ((1.0 - r0) * (CHANNEL_RATE * gross - 16.0 * family_sold
                                  - salvage0 * family_sold - salvage3 * attached)
                    - r0 * 32.0 * family_sold)
    lamp_value = ((1.0 - r3) * (CHANNEL_RATE * float(p3) * lamp_sold
                                 - 16.0 * lamp_sold - salvage3 * lamp_sold)
                  - r3 * 32.0 * lamp_sold)
    return family_value + lamp_value


def _heuristic_prices(st, obs, round_no, rates, bundle):
    peer_median, peer_lower = _peer_stats(obs)
    current = _vec(obs.get("prices"), 4, 0)
    stock = _vec(obs.get("stock"), 4, 0)
    remaining = _demand_between(st, obs, rates, round_no, 42)
    next_three = _demand_between(st, obs, rates, round_no, round_no + 2)
    outlook = _as_float(obs.get("weekend_outlook"), 1.0)
    result = []
    for i in range(4):
        base = float(BASE_PRICES[i])
        reference = base
        if peer_median[i] is not None:
            reference = 0.70 * peer_median[i] + 0.30 * base
            if peer_lower[i] is not None:
                reference = min(reference, 0.50 * peer_lower[i] + 0.50 * reference)

        position = _position(obs, round_no, i)
        ratio = position / max(1.0, remaining[i])
        if ratio > 2.20:
            inventory_factor = 0.90
        elif ratio > 1.50:
            inventory_factor = 0.94
        elif ratio > 1.00:
            inventory_factor = 0.97
        elif ratio > 0.60:
            inventory_factor = 0.99
        else:
            inventory_factor = 1.0

        near_cover = float(stock[i]) / max(0.35, next_three[i])
        if near_cover < 0.70:
            inventory_factor = max(inventory_factor, 1.09)
        elif near_cover < 1.30:
            inventory_factor = max(inventory_factor, 1.04)

        weekend_factor = 1.0
        if _dow(round_no) in (6, 7):
            weekend_factor = max(0.95, min(1.05, 1.0 + 0.30 * (outlook - 1.0)))
        target = reference * inventory_factor * weekend_factor * st["price_mult"][i]
        floor = _price_floor(i, round_no)
        ceiling = base * 1.18
        target = max(floor, min(ceiling, target))
        old = float(current[i]) if current[i] > 0 else target
        new = int(round(0.30 * old + 0.70 * target))
        new = max(int(math.ceil(floor)), min(int(math.floor(ceiling)), new))
        result.append(max(1, new))
    return result


def _apply_price_trial(st, obs, round_no, prices):
    """Run one staggered, low-cost price trial when its slot is uncapped."""
    index = st.get("price_trial_index", 0)
    if index >= len(PRICE_TRIALS) or round_no > 18:
        return prices
    product, factor = PRICE_TRIALS[index]
    caps = _key(obs.get("announced_prices"), round_no)
    cap = _vec(caps, 4, 0)[product] if caps is not None else 0
    # A current cap censors the experiment: defer it to the next uncapped
    # opening instead of recording a row with no price variation.
    if cap > 0:
        return prices
    trial = int(round(float(BASE_PRICES[product]) * factor))
    trial = max(int(math.ceil(_price_floor(product, round_no))), trial)
    result = list(prices)
    result[product] = max(1, trial)
    st["price_trial_index"] = index + 1
    return result


def _target_prices(st, obs, round_no, base_rates, bundle):
    """Choose prices by expected contribution over the remaining horizon.

    Existing inventory is valued at its 90% liquidation value.  This makes a
    discounted sale preferable to salvage while preventing needless markdowns
    when inventory is scarce.  Prices are smoothed and bounded every day.
    """
    peer_median, peer_lower = _peer_stats(obs)
    current = _vec(obs.get("prices"), 4, 0)
    positions = [_position(obs, round_no, i) for i in range(4)]
    factor_sum = sum(_day_factor(st, obs, day) for day in range(round_no, 43))
    factor_sum = max(1.0, factor_sum)
    model_elasticities = [_elasticity(st, i) for i in range(4)]
    refunds = [max(0.0, min(0.6, st["refund_rate"][i])) for i in range(4)]

    # Optimise expected contribution over an ensemble of elasticity scenarios.
    # A single point estimate is fragile early in the market: live, content,
    # weekends and peer sessions all confound the observed price response.
    # The model estimate receives the largest weight, while fixed low/high
    # scenarios protect against both under- and over-estimating sensitivity.
    scenario_elasticities = [
        list(model_elasticities), [-0.8] * 4, [-1.4] * 4, [-2.7] * 4]
    scenario_weights = [0.40, 0.15, 0.20, 0.25]
    today_caps = _key(obs.get("announced_prices"), round_no)
    cap_values = _vec(today_caps, 4, 0) if today_caps is not None else [0] * 4
    actual_current = []
    for i in range(4):
        value = current[i] if current[i] > 0 else BASE_PRICES[i]
        if cap_values[i] > 0:
            value = min(value, cap_values[i])
        actual_current.append(max(1.0, float(value)))
    scenario_rates = []
    scenario_markets = []
    for elasticities in scenario_elasticities:
        rates = []
        markets = []
        for i in range(4):
            ratio = actual_current[i] / float(BASE_PRICES[i])
            # base_rates were normalised with the model elasticity.  Convert
            # that base-price rate to the equivalent rate under this scenario.
            converted = float(base_rates[i]) * ratio ** (
                model_elasticities[i] - elasticities[i])
            rates.append(max(0.05, min(float(base_rates[i]) * 4.0, converted)))
            peer = peer_median[i] if peer_median[i] is not None else BASE_PRICES[i]
            markets.append(_market_factor(peer, BASE_PRICES[i], elasticities[i]))
        scenario_rates.append(rates)
        scenario_markets.append(markets)
    attach = max(0.0, min(1.0, st.get("attach", 0.55)))

    # Market anchors retain a small stabilising influence and are also useful
    # before enough receipts exist for the contextual model.
    anchors = []
    for i in range(4):
        base = float(BASE_PRICES[i])
        reference = base
        if peer_median[i] is not None:
            reference = 0.70 * peer_median[i] + 0.30 * base
            if peer_lower[i] is not None:
                reference = min(reference, 0.50 * peer_lower[i] + 0.50 * reference)
        anchors.append(reference * st["price_mult"][i])

    candidates = [
        _price_candidates(i, round_no, current[i], anchors[i], peer_median[i])
        for i in range(4)
    ]

    # Independent products.
    optimum = list(anchors)
    for i in (1, 2):
        def single_value(price, product=i):
            return sum(weight * _single_price_objective(
                price, product, scenario_rates[k][product], positions[product],
                factor_sum, scenario_elasticities[k][product],
                scenario_markets[k][product], refunds[product])
                for k, weight in enumerate(scenario_weights))
        optimum[i] = max(
            candidates[i],
            key=lambda price: (single_value(price),
                               -abs(float(price) - float(anchors[i]))))

    # Coordinate family tents and lamps twice: each price changes both family
    # demand and the lamp inventory available to standalone orders.
    def family_value(price, lamp_price):
        return sum(weight * _family_lamp_objective(
            price, lamp_price, scenario_rates[k], positions, factor_sum,
            scenario_elasticities[k], scenario_markets[k], attach, bundle,
            refunds) for k, weight in enumerate(scenario_weights))

    def family_key(price, lamp_price):
        return (family_value(price, lamp_price),
                -abs(float(price) - float(anchors[0])))

    def lamp_key(family_price, price):
        return (family_value(family_price, price),
                -abs(float(price) - float(anchors[3])))

    optimum[0] = max(candidates[0], key=lambda price: family_key(price, anchors[3]))
    optimum[3] = max(candidates[3], key=lambda price: lamp_key(optimum[0], price))
    for _ in range(2):
        optimum[0] = max(candidates[0], key=lambda price: family_key(price, optimum[3]))
        optimum[3] = max(candidates[3], key=lambda price: lamp_key(optimum[0], price))

    result = []
    for i in range(4):
        floor = float(_price_floor(i, round_no))
        ceiling = float(max(candidates[i]))
        target = 0.85 * float(optimum[i]) + 0.15 * float(anchors[i])
        old = float(current[i]) if current[i] > 0 else target
        # Limit daily movement to avoid oscillation and customer confusion.
        target = max(old * 0.85, min(old * 1.15, target))
        target = max(floor, min(ceiling, target))
        result.append(max(1, int(round(target))))
    return result


def _choose_bundle(st, obs, round_no, base_rates):
    stock = _vec(obs.get("stock"), 4, 0)
    lead = max(0, _as_int(obs.get("lead_days"), 3))
    with_bundle = _unit_rates(base_rates, True, st["attach"])
    without_bundle = _unit_rates(base_rates, False, st["attach"])
    lamp_need = _demand_between(st, obs, with_bundle, round_no, round_no + lead + 2)[3]
    lamp_without = _demand_between(st, obs, without_bundle, round_no, round_no + lead + 2)[3]
    family_need = _demand_between(st, obs, with_bundle, round_no, round_no + lead + 2)[0]
    lamp_position = _position(obs, round_no, 3, round_no + lead + 2)
    family_position = _position(obs, round_no, 0, round_no + lead + 2)
    # Keep the inherited/default bundle unless it would clearly starve lamps
    # while family tents remain available.
    if lamp_position < lamp_need + 1.0 and family_position > family_need:
        return False
    if float(stock[3]) < 0.8 * lamp_without and float(stock[0]) > 2.0:
        return False
    return True


def _choose_reserve(st, obs, round_no, live, bundle, rates):
    zero = [0, 0, 0, 0]
    if not live:
        return zero
    interest = _key(obs.get("reservation_interest"), round_no)
    if interest is None:
        return zero
    groups = _vec(interest, 4, 0)
    if sum(groups) <= 0:
        return zero
    stock = _vec(obs.get("stock"), 4, 0)
    expected_orders = [float(g) * st["arrival_rate"] * st["reservation_conversion"] for g in groups]
    reserve = [0, 0, 0, 0]
    for i in range(4):
        need = expected_orders[i]
        if i == 3 and bundle:
            need += expected_orders[0] * st["attach"]
        # Reserving abundant stock only risks withholding it from shelf
        # customers.  Reserve only when the item is genuinely scarce.
        if float(stock[i]) <= max(3.0 * rates[i], 3.0 * need):
            reserve[i] = int(math.ceil(1.10 * need))
    for i in range(4):
        cap = int(float(stock[i]) * 0.60)
        reserve[i] = max(0, min(reserve[i], cap, stock[i]))
    return reserve


def _content_target(st):
    observations = st["content_obs"]
    if len(observations) < 2:
        return 4
    rois = []
    for item in observations[-4:]:
        profit = item["orders"] * item["value"] / 100.0
        rois.append(profit / max(1.0, item["spend"]))
    average = statistics.mean(rois)
    if average < 0.35:
        return 2
    if average > 1.50:
        return 5
    return 4


def _content_decision(st, obs, round_no, live, sessions, suppress=False):
    if suppress or round_no > 41:
        return False
    target = _content_target(st)
    made = sum(1 for day in st["content_days"] if _week(day) == _week(round_no))
    if made >= target:
        return False
    crew = _as_int(obs.get("crew_hours"), 0)
    prepared = _as_int(obs.get("prepared_hours"), 0)
    future_live = sum(1 for day in sessions if day >= round_no and _week(day) == _week(round_no))
    live_need = 5 * future_live
    if crew - live_need < 3:
        return False
    # Spread content over non-live days when possible; this also leaves live
    # demonstrations and preparation hours easier to separate.
    if live:
        remaining_nonlive = sum(
            1 for day in range(round_no + 1, min(42, _week(round_no) * 7 + 7) + 1)
            if _week(day) == _week(round_no) and day not in sessions
        )
        if remaining_nonlive >= max(1, target - made):
            return False
    return True


def _media_choice(st, obs, round_no, live, content, cash_budget_fen):
    if cash_budget_fen <= 0:
        return 0
    observations = st["media_obs"]
    quote = max(1, _as_int(obs.get("media_quote_index"), 100))
    outlook = _as_float(obs.get("weekend_outlook"), 1.0)

    # Clean, spaced experiments establish the response curve before scaling.
    if len(observations) < len(MEDIA_TESTS):
        if content or live or round_no > 39:
            return 0
        if round_no - st["last_media_day"] < 2:
            return 0
        spend = float(MEDIA_TESTS[len(observations)])
    else:
        scored = []
        for item in observations:
            profit = item["orders"] * item["value"] / 100.0 - item["spend"]
            roi = (profit + item["spend"]) / max(1.0, item["spend"])
            scored.append((profit, roi, item["spend"]))
        viable = [item for item in scored if item[1] >= 0.90 and item[0] > 0]
        if not viable:
            return 0
        best = max(viable, key=lambda item: (item[0], item[1]))
        spend = best[2]
        best_roi = max(item[1] for item in viable)
        largest = max(item[2] for item in scored)
        # Probe one level above a clearly profitable response, but never keep
        # escalating after the largest tested level disappoints.
        if best_roi >= 1.50 and spend >= largest and largest < 5000:
            spend = min(5000.0, largest * 2.0)
        if content:
            return 0
        if best_roi < 1.15 and round_no - st["last_media_day"] < 2:
            return 0

    if _dow(round_no) in (5, 6, 7):
        spend *= max(0.70, min(1.30, 1.0 + 1.2 * (outlook - 1.0)))
    spend *= 100.0 / quote
    spend = int(round(max(0.0, min(5000.0, spend)) / 100.0) * 100)
    if spend < 300:
        return 0
    spend = min(spend, int(cash_budget_fen // 100))
    return max(0, spend)


def _projected_inventory(obs, round_no, i, rates, start_day, end_day):
    """Inventory at the start of end_day after demand through end_day-1."""
    stock = float(_vec(obs.get("stock"), 4, 0)[i])
    inbound = _inbound_map(obs, round_no)
    for day in range(start_day, end_day):
        stock += float(inbound.get(day, [0, 0, 0, 0])[i])
        # The observation's stock is an opening value, so consume from today.
        stock -= rates[i] * _day_factor(_state(), obs, day)
    stock += float(inbound.get(end_day, [0, 0, 0, 0])[i])
    return stock


def _procurement(st, obs, round_no, rates, cash_budget_fen, content, media):
    supplier = _vec(obs.get("supplier"), 4, 0)
    expedited = _vec(obs.get("expedited"), 4, 0)
    lead = max(0, _as_int(obs.get("lead_days"), 3))
    buy = [0, 0, 0, 0]
    rush = [0, 0, 0, 0]
    if round_no >= 41:
        return buy, rush

    regular_arrival = round_no + lead
    rush_arrival = round_no + (2 if round_no % 2 == 0 else 3)
    regular_allowed = regular_arrival <= 40
    rush_allowed = rush_arrival <= 41
    if not regular_allowed and not rush_allowed:
        return buy, rush
    target_end = min(42, (regular_arrival + 6) if regular_allowed
                     else (rush_arrival + 1))
    # Compare all demand from today through the target horizon with all
    # inventory already available or inbound.  Omitting demand before the
    # regular arrival would over-order every day.
    target_demand = _demand_between(st, obs, rates, round_no, target_end)
    safety = [1.5 * rates[i] for i in range(4)]

    regular_need = [0, 0, 0, 0]
    rush_need = [0, 0, 0, 0]
    for i in range(4):
        position = _position(obs, round_no, i, target_end)
        regular_need[i] = (int(math.ceil(target_demand[i] + safety[i] - position))
                          if regular_allowed else 0)

        # Rush only when regular supply cannot arrive before a projected
        # shortage.  The rush quantity merely bridges to regular arrival.
        if rush_allowed and (not regular_allowed or rush_arrival < regular_arrival):
            minimum = None
            bridge_end = regular_arrival if regular_allowed else 42
            for day in range(round_no, bridge_end):
                projected = _projected_inventory(obs, round_no, i, rates, round_no, day + 1)
                if minimum is None or projected < minimum:
                    minimum = projected
            if minimum < 0.50 * rates[i]:
                at_rush = _projected_inventory(obs, round_no, i, rates, round_no, rush_arrival)
                bridge = _demand_between(st, obs, rates, rush_arrival,
                                         (regular_arrival - 1) if regular_allowed else 42)[i]
                rush_need[i] = int(math.ceil(bridge + safety[i] - at_rush))

    # The workbench processes regular requests first.  Regular quantity may
    # therefore consume the supplier pool (including units that could have
    # been expedited); rush is requested only from the remaining pool and
    # expedited quota.  The regular need is reduced by the rush bridge so
    # the two orders do not double-cover the same demand.
    for i in range(4):
        # The rush bridge is part of the same total deficit, so remove it from
        # the regular quantity.  Regular requests are nevertheless submitted
        # first by the workbench; leaving the bridge quantity out of the
        # regular request makes the remaining source available to rush.
        bridge = max(0, min(rush_need[i], supplier[i], expedited[i]))
        regular_q = max(0, regular_need[i] - bridge)
        regular_q = min(regular_q, max(0, supplier[i] - bridge))
        remaining_source = max(0, supplier[i] - regular_q)
        rush_q = max(0, min(rush_need[i], remaining_source, expedited[i]))
        buy[i] = regular_q
        rush[i] = rush_q

    spend = (CONTENT_COST_FEN if content else 0) + int(media) * 100
    budget = max(0, cash_budget_fen - spend)
    total = sum(buy[i] * COST_FEN[i] for i in range(4))
    total += sum(rush[i] * _rush_unit_cost(i) for i in range(4))

    # Trim regular orders before urgent rush bridges.  Quantities are reduced
    # in chunks, using exact integer arithmetic, so the cash check is safe.
    if total > budget:
        for i in range(4):
            while buy[i] > 0 and total > budget:
                quantity = min(buy[i], max(1, (total - budget) // COST_FEN[i] + 1))
                buy[i] -= quantity
                total -= quantity * COST_FEN[i]
        for i in range(4):
            unit = _rush_unit_cost(i)
            while rush[i] > 0 and total > budget:
                quantity = min(rush[i], max(1, (total - budget) // unit + 1))
                rush[i] -= quantity
                total -= quantity * unit
    return buy, rush


def _choose_announcement(st, obs, round_no, prices, rates):
    if round_no >= 41:
        return 0, None
    sessions = sorted(st["known_sessions"])
    announced = obs.get("announced_prices")
    current_week = _week(round_no)
    crew = _as_int(obs.get("crew_hours"), 0)
    prepared = _as_int(obs.get("prepared_hours"), 0)
    target = _live_target(st)
    candidates = []
    for day in range(round_no + 2, min(42, round_no + 7) + 1):
        if day in sessions or day in st["announced_days"]:
            continue
        if isinstance(announced, dict) and (str(day) in announced or day in announced):
            continue
        week = _week(day)
        count = sum(1 for session in sessions if _week(session) == week)
        if count >= target:
            continue
        if week == current_week:
            live_count = sum(1 for session in sessions if session >= round_no and _week(session) == week)
            if crew < 5 * (live_count + 1) + 3:
                continue
        peer_count = _peer_count(obs, day)
        score = -3.0 * peer_count + 0.20 * min(6, day - round_no)
        # Fill the current week first: a session announced for next week can
        # wait, while an empty slot this week loses a full week of demand.
        if week == current_week:
            score += 6.0
        elif week == current_week + 1:
            score += 1.0
        if _dow(day) in (6, 7):
            score += 1.0
        candidates.append((score, -peer_count, day))
    if not candidates:
        return 0, None
    candidates.sort(reverse=True)
    day = candidates[0][2]

    remaining = _demand_between(st, obs, rates, round_no, 42)
    outlook = _as_float(obs.get("weekend_outlook"), 1.0)
    caps = []
    for i in range(4):
        ratio = _position(obs, round_no, i) / max(1.0, remaining[i])
        discount = 0.95
        if ratio > 1.20:
            discount = 0.92
        if _dow(day) in (6, 7):
            if outlook > 1.12:
                discount = max(discount, 0.97)
            elif outlook < 0.90:
                discount = min(discount, 0.93)
        floor = _price_floor(i, round_no)
        cap = int(round(min(float(prices[i]), float(prices[i])) * discount))
        cap = max(int(math.ceil(floor)), cap)
        caps.append(max(1, cap))
    return day, caps


def _copy_action(action):
    return {key: (list(value) if isinstance(value, list) else value)
            for key, value in action.items()}


def decide(observation):
    """Return one JSON-serialisable action for the current opening report."""
    obs = observation if isinstance(observation, dict) else {}
    st = _state()
    round_no = max(1, min(42, _as_int(obs.get("round"), 1)))

    if st["last_round"] == round_no and st["last_action"] is not None:
        return _copy_action(st["last_action"])
    if st["last_round"] and round_no < st["last_round"]:
        _STATE.clear()
        st = _state()

    previous_action = st["actions"][-1]["action"] if st["actions"] else {}
    _update_from_receipt(st, obs, previous_action, st.get("last_context"))
    # Merge the visible future schedule into the persistent schedule.  This
    # also protects against announcing the same date twice if a receipt is
    # delayed or an opening report omits an old session.
    for session_day in _sessions(obs):
        st["known_sessions"].add(session_day)
    announced = obs.get("announced_prices")
    if isinstance(announced, dict):
        for key in announced:
            announced_day = _as_int(key, 0)
            if 1 <= announced_day <= 42:
                st["announced_days"].add(announced_day)
                st["known_sessions"].add(announced_day)

    base_rates = _base_forecast(st)
    bundle = _choose_bundle(st, obs, round_no, base_rates)
    rates = _unit_rates(base_rates, bundle, st["attach"])
    prices = _target_prices(st, obs, round_no, base_rates, bundle)
    # Blend the contextual optimiser with the stable inventory/market policy.
    # This limits tail risk when early elasticity estimates are confounded by
    # live, content, weekend and peer effects.
    heuristic = _heuristic_prices(st, obs, round_no, rates, bundle)
    weight = OPTIMIZER_WEIGHT
    prices = [int(round(weight * float(prices[i])
                        + (1.0 - weight) * float(heuristic[i])))
              for i in range(4)]
    prices = [max(int(math.ceil(_price_floor(i, round_no))), prices[i])
              for i in range(4)]

    sessions = _sessions(obs)
    live = round_no in sessions
    if live:
        live = bool(_as_int(obs.get("crew_hours"), 0) > 0 or _as_int(obs.get("prepared_hours"), 0) > 0)
    reserve = _choose_reserve(st, obs, round_no, live, bundle, rates)

    cash_budget = _cash_budget_fen(obs, round_no)
    # While media is being tested, keep content off the same day so that the
    # content-promotion entry can be attributed to paid media.
    # Content and paid media are alternated while the media response curve is
    # being measured.  This preserves content on non-test days and keeps the
    # content-promotion entry attributable on media-test days.
    content = _content_decision(st, obs, round_no, live, sessions, suppress=False)
    if content and cash_budget < CONTENT_COST_FEN:
        content = False
    media = _media_choice(st, obs, round_no, live, content, cash_budget)
    if media > 0:
        content = False
    if media > max(0, cash_budget - (CONTENT_COST_FEN if content else 0)):
        media = max(0, int((cash_budget - (CONTENT_COST_FEN if content else 0)) // 100) * 100)

    buy, rush = _procurement(st, obs, round_no, rates, cash_budget, content, media)
    announce, caps = _choose_announcement(st, obs, round_no, prices, rates)

    action = {
        "prices": [int(max(1, value)) for value in prices],
        "buy": [int(max(0, value)) for value in buy],
        "rush": [int(max(0, value)) for value in rush],
        "reserve": [int(max(0, value)) for value in reserve],
        "live": bool(live),
        "content": bool(content),
        "bundle": bool(bundle),
        "announce": int(max(0, announce)),
        "media": int(max(0, media)),
    }
    if announce and caps is not None:
        action["offer_prices"] = [int(max(1, value)) for value in caps]
        st["announced_days"].add(int(announce))
        st["known_sessions"].add(int(announce))

    st["last_round"] = round_no
    st["last_action"] = _copy_action(action)
    st["actions"].append({"day": round_no, "action": _copy_action(action)})
    if len(st["actions"]) > 60:
        st["actions"].pop(0)
    if content:
        st["content_days"].add(round_no)
    if media > 0:
        st["last_media_day"] = round_no
    interest = _key(obs.get("reservation_interest"), round_no)
    st["last_interest"] = _vec(interest, 4, 0) if interest is not None else None

    peer_median, _ = _peer_stats(obs)
    today_caps = _key(obs.get("announced_prices"), round_no)
    cap_values = _vec(today_caps, 4, 0) if today_caps is not None else [0] * 4
    actual_prices = []
    for i in range(4):
        listing = int(action["prices"][i])
        actual_prices.append(min(listing, cap_values[i]) if cap_values[i] > 0 else listing)
    st["last_context"] = {
        "prices": actual_prices,
        "refs": [peer_median[i] if peer_median[i] is not None else BASE_PRICES[i]
                 for i in range(4)],
        "media": int(media),
        "bundle": bool(bundle),
        "day_factor": _day_factor(st, obs, round_no),
    }
    return action
