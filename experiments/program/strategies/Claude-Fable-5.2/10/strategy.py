"""42-day decision strategy for the outdoor gear store.

Only the standard library is used.  The module keeps process-local state
across the 42 calls to decide(observation).
"""

import math

# Contract constants ---------------------------------------------------------
BASE_PRICES = [699, 599, 129, 89]
BASE_COSTS = [390, 335, 65, 43]
REG_COST_FEN = [39000, 33500, 6500, 4300]
RUSH_COST_FEN = [43680, 37520, 7280, 4816]  # 112% of regular, exact fen
CHANNEL_FEE = 0.03
SHIP_FEE = 16
FIXED_DAY_FEN = 15_000 * 100
CONTENT_COST_FEN = 800 * 100
ROUNDS = 42

# The hand-over data encodes one normal day's order basket:
# 120 old orders worth 55,340 yuan at list prices = 40 bundles, 30 light
# tents, 35 mats, 15 single lamps.  The opening stock and in-transit counts
# are exactly 15 and 5 days of the corresponding product demand
# [40, 30, 35, 55] when every family tent is bundled with one lamp.
BASE_ORDER_RATE = [40.0, 30.0, 35.0, 15.0]

CONTRIB_BUNDLE = [
    699 + 89 - 390 - 43 - CHANNEL_FEE * (699 + 89) - SHIP_FEE,
    599 - 335 - CHANNEL_FEE * 599 - SHIP_FEE,
    129 - 65 - CHANNEL_FEE * 129 - SHIP_FEE,
    89 - 43 - CHANNEL_FEE * 89 - SHIP_FEE,
]
CONTRIB_SINGLE = [
    699 - 390 - CHANNEL_FEE * 699 - SHIP_FEE,
    599 - 335 - CHANNEL_FEE * 599 - SHIP_FEE,
    129 - 65 - CHANNEL_FEE * 129 - SHIP_FEE,
    89 - 43 - CHANNEL_FEE * 89 - SHIP_FEE,
]

_STATE = None


# Basic helpers --------------------------------------------------------------

def _to_int(x, default=0):
    try:
        if isinstance(x, bool):
            return int(x)
        return int(x)
    except Exception:
        return default


def _vec(v, n, default=0):
    out = [default] * n
    if isinstance(v, (list, tuple)):
        for i in range(min(n, len(v))):
            out[i] = _to_int(v[i], default)
    return out


def _clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def _median(vals):
    vals = sorted(float(v) for v in vals if v is not None)
    if not vals:
        return None
    n = len(vals)
    if n % 2:
        return vals[n // 2]
    return 0.5 * (vals[n // 2 - 1] + vals[n // 2])


def _solve_linear(A, b):
    n = len(A)
    M = [list(map(float, A[i])) + [float(b[i])] for i in range(n)]
    for col in range(n):
        piv = None
        best = 0.0
        for row in range(col, n):
            v = abs(M[row][col])
            if v > best:
                best = v
                piv = row
        if piv is None or best < 1e-10:
            return None
        if piv != col:
            M[col], M[piv] = M[piv], M[col]
        p = M[col][col]
        for j in range(col, n + 1):
            M[col][j] /= p
        for row in range(n):
            if row == col:
                continue
            f = M[row][col]
            if abs(f) < 1e-14:
                continue
            for j in range(col, n + 1):
                M[row][j] -= f * M[col][j]
    return [M[i][n] for i in range(n)]


def _ols(rows, y):
    n = len(rows)
    if n == 0:
        return None
    p = len(rows[0])
    if n < p + 2:
        return None
    XtX = [[0.0] * p for _ in range(p)]
    Xty = [0.0] * p
    for row, yy in zip(rows, y):
        for i in range(p):
            xi = float(row[i])
            Xty[i] += xi * yy
            for j in range(p):
                XtX[i][j] += xi * float(row[j])
    for i in range(p):
        XtX[i][i] += 1e-9
    return _solve_linear(XtX, Xty)


# State and receipt learning -------------------------------------------------

def _init_state(obs):
    return {
        'cat_rate': list(BASE_ORDER_RATE),
        'attach': 1.0,
        'live_mult': 1.2,
        'res_conv': 0.7,
        'typical_res': None,
        'res_samples': [],
        'avg_contrib': 150.0,
        'global_conv': 0.10,
        'promo_conv': 0.08,
        'sellout_recent': 0.0,
        'promo_records': [],
        'pending': [],
        'actions': {},
        'lead_by_day': {},
        'orders_by_day': {},
        'obs_by_day': {},
        'res_at_start': {},
        'processed_receipts': set(),
        'content_week': {},
        'live_done_week': {},
        'media_slope': None,
    }


def _process_receipt(obs, st):
    rec = obs.get('receipt')
    if not isinstance(rec, dict) or not rec:
        return
    day = _to_int(rec.get('day'), 0)
    if day <= 0 or day in st['processed_receipts']:
        return
    st['processed_receipts'].add(day)

    orders = _vec(rec.get('orders'), 4, 0)
    sellout = rec.get('session_sellout')
    if not isinstance(sellout, list):
        sellout = [False, False, False, False]
    sellout = [bool(sellout[i]) if i < len(sellout) else False for i in range(4)]

    # Reservations observed at the start of a session day are a clean sample
    # of booking demand, unaffected by how many sales occurred later that day.
    sample = st['res_at_start'].get(day)
    if sample is not None:
        st['res_samples'].append(sample)
        med = _median(st['res_samples'][-12:])
        if med is not None:
            st['typical_res'] = med

    # Demand learning.  Non-live days identify the shelf baseline; live
    # days identify the multiplier that live sessions add to that baseline.
    is_live = bool(rec.get('live'))
    if is_live:
        base_total = sum(st['cat_rate'])
        obs_total = float(sum(orders))
        if any(sellout):
            obs_total = max(obs_total, base_total * st.get('live_mult', 1.2) * 1.03)
        ratio = _clamp(obs_total / max(1.0, base_total), 0.5, 3.0)
        st['live_mult'] = _clamp(0.85 * st.get('live_mult', 1.2) + 0.15 * ratio, 0.8, 2.5)
    else:
        for i in range(4):
            cur = st['cat_rate'][i]
            val = float(orders[i])
            if sellout[i]:
                floor_demand = cur + max(1.0, 0.08 * cur)
                val = max(val, floor_demand)
                alpha = 0.12
            else:
                alpha = 0.25
            val = _clamp(val, 0.55 * cur, 1.75 * cur)
            cur = (1.0 - alpha) * cur + alpha * val
            st['cat_rate'][i] = _clamp(cur, 0.5, 2500.0)

    # Estimate lamp attachment from the previous day's orders and today's
    # dispatch.  Dispatches lag orders by one day.
    prev_orders = st['orders_by_day'].get(day - 1)
    if prev_orders is not None and prev_orders[0] >= 3:
        disp = _vec(rec.get('dispatched'), 4, 0)
        prev_act = st['actions'].get(day - 1) or {}
        prev_bundle = bool(prev_act.get('bundle', True))
        if prev_bundle:
            implied = (disp[3] - prev_orders[3]) / float(max(1, prev_orders[0]))
            implied = _clamp(implied, 0.0, 1.10)
        else:
            implied = 0.0
        st['attach'] = 0.85 * st['attach'] + 0.15 * implied

    # Reservation conversion.
    arrivals = _to_int(rec.get('reservation_arrivals'), 0)
    res_orders = _to_int(rec.get('reservation_orders_estimate'), 0)
    if arrivals > 0:
        ratio = _clamp(res_orders / float(arrivals), 0.05, 1.5)
        st['res_conv'] = 0.80 * st['res_conv'] + 0.20 * ratio

    # Traffic conversion calibration.
    total_orders = sum(orders)
    visits = _to_int(rec.get('visits'), 0)
    if visits > 0:
        conv = _clamp(total_orders / float(visits), 0.0, 1.0)
        st['global_conv'] = 0.80 * st['global_conv'] + 0.20 * conv
    ev = _vec(rec.get('entry_visits'), 3, 0)
    eo = _vec(rec.get('entry_orders'), 3, 0)
    if ev[2] > 0:
        conv2 = _clamp(eo[2] / float(ev[2]), 0.0, 1.0)
        st['promo_conv'] = 0.80 * st['promo_conv'] + 0.20 * conv2

    # Order mix contribution.
    if total_orders > 0:
        act = st['actions'].get(day) or {}
        bundle = bool(act.get('bundle', True))
        contrib = CONTRIB_BUNDLE if bundle else CONTRIB_SINGLE
        avg = sum((orders[i] / float(total_orders)) * contrib[i] for i in range(4))
        st['avg_contrib'] = 0.85 * st['avg_contrib'] + 0.15 * avg

    # Sell-out pressure.
    if any(sellout):
        st['sellout_recent'] = min(8.0, st['sellout_recent'] + 1.5)
    else:
        st['sellout_recent'] = max(0.0, st['sellout_recent'] - 0.35)

    # Promo/media observation record.
    prev_obs = st['obs_by_day'].get(day)
    if prev_obs is not None:
        act = st['actions'].get(day) or {}
        media = _to_int(act.get('media'), 0)
        quote = max(1, _to_int(prev_obs.get('media_quote_index'), 100))
        eff_media = media * 100.0 / quote
        st['promo_records'].append({
            'day': day,
            'promo_visits': float(ev[2]),
            'content_hours': float(_to_int(rec.get('content_hours'), 0)),
            'live_hours': float(_to_int(rec.get('live_hours'), 0)),
            'media_eff': eff_media,
            'outlook': float(prev_obs.get('weekend_outlook', 1.0)),
        })
        if len(st['promo_records']) > 40:
            st['promo_records'] = st['promo_records'][-40:]

    # Store actual orders for the one-day-lag attachment estimate.
    st['orders_by_day'][day] = orders

    # Confirmed purchase orders become pending for dates beyond the visible
    # seven-day inbound window.
    if prev_obs is not None:
        lead = max(1, _to_int(st['lead_by_day'].get(day), 7))
        reg = _vec(rec.get('regular_confirmed'), 4, 0)
        rush = _vec(rec.get('rush_confirmed'), 4, 0)
        if any(reg):
            st['pending'].append({'arrival': day + lead, 'qty': reg})
        if any(rush):
            r_arr = 2 if day % 2 == 0 else 3
            st['pending'].append({'arrival': day + r_arr, 'qty': rush})


def _pending_far(st, r):
    out = [0, 0, 0, 0]
    keep = []
    for item in st['pending']:
        arr = _to_int(item.get('arrival'), 0)
        if arr <= r + 7:
            continue
        keep.append(item)
        q = _vec(item.get('qty'), 4, 0)
        for i in range(4):
            out[i] += q[i]
    st['pending'] = keep[-100:]
    return out


# Forecast helpers -----------------------------------------------------------

def _season_factor(day, obs):
    try:
        outlook = float(obs.get('weekend_outlook', 1.0))
    except Exception:
        outlook = 1.0
    rel = ((day - 1) % 7) + 1
    if rel in (6, 7):
        return _clamp(1.0 + 0.15 * (outlook - 1.0), 0.85, 1.25)
    return 1.0


def _prod_rate(st, bundle_flag):
    attach = st['attach'] if bundle_flag else 0.0
    cat = st['cat_rate']
    return [cat[0], cat[1], cat[2], cat[3] + attach * cat[0]]


def _inbound_rows(obs):
    inbound = obs.get('inbound')
    rows = []
    if isinstance(inbound, list):
        for row in inbound[:7]:
            rows.append(_vec(row, 4, 0))
    while len(rows) < 7:
        rows.append([0, 0, 0, 0])
    return rows


def _reservation_orders(obs, st, date):
    """Expected orders by category from current reservations for a date."""
    interest = obs.get('reservation_interest')
    if not isinstance(interest, dict):
        interest = {}
    resv = obs.get('reservations')
    if not isinstance(resv, dict):
        resv = {}
    row = interest.get(str(date), interest.get(date))
    vals = None
    if isinstance(row, list) and len(row) >= 4:
        cand = [max(0.0, float(_to_int(row[i], 0))) for i in range(4)]
        if sum(cand) > 0:
            vals = cand
    if vals is None:
        groups = _to_int(resv.get(str(date), resv.get(date, 0)), 0)
        if groups <= 0:
            return [0.0, 0.0, 0.0, 0.0]
        cat = st['cat_rate']
        s = sum(cat) if sum(cat) > 0 else 1.0
        vals = [groups * cat[i] / s for i in range(4)]
    conv = max(0.1, st.get('res_conv', 0.7))
    return [vals[i] * conv for i in range(4)]


def _project_demands(obs, st, r, horizon, bundle_flag, planned_sessions):
    attach = st['attach'] if bundle_flag else 0.0
    out = []
    for t in range(1, horizon + 1):
        date = r + t
        factor = _season_factor(date, obs)
        live_factor = st.get('live_mult', 1.2) if date in planned_sessions else 1.0
        base_orders = [st['cat_rate'][i] * factor * live_factor for i in range(4)]
        res_orders = _reservation_orders(obs, st, date)
        orders = [max(base_orders[i], res_orders[i]) for i in range(4)]
        prod = [orders[0], orders[1], orders[2], orders[3] + attach * orders[0]]
        out.append(prod)
    return out


# Scheduling, content, pricing ----------------------------------------------

def _week_bounds(day):
    ws = ((day - 1) // 7) * 7 + 1
    return ws, ws + 6


def _decide_announce(obs, st, r):
    if r >= ROUNDS:
        return 0
    sessions = set(_to_int(x) for x in (obs.get('sessions') or []) if _to_int(x, 0) > 0)
    peer_sets = []
    peer = obs.get('peer_sessions')
    if isinstance(peer, list):
        for arr in peer:
            if isinstance(arr, list):
                peer_sets.append(set(_to_int(x) for x in arr if _to_int(x, 0) > 0))
    interest = obs.get('reservation_interest')
    if not isinstance(interest, dict):
        interest = {}

    # Fill the earliest week that still has fewer than five sessions.  Five
    # live days (25h) plus five content productions (15h) uses the full 40h.
    for wk in range(0, 4):
        ws = 1 + 7 * wk
        we = min(ROUNDS, ws + 6)
        if we <= r:
            continue
        count = len([d for d in sessions if ws <= d <= we]) + _to_int(st.get('live_done_week', {}).get(wk, 0), 0)
        if count >= 5:
            continue
        lo = max(ws, r + 1)
        candidates = [d for d in range(lo, we + 1) if d not in sessions]
        if not candidates:
            continue
        best_date = 0
        best_score = -1e9
        for d in candidates:
            lead = d - r
            rel = ((d - 1) % 7) + 1
            score = 6.0 - 0.30 * lead
            if rel in (6, 7):
                score += 0.45
            elif rel in (2, 4):
                score += 0.15
            peer_count = sum(1 for ps in peer_sets if d in ps)
            score -= 0.40 * peer_count
            row = interest.get(str(d), interest.get(d))
            if isinstance(row, list) and sum(_to_int(x, 0) for x in row) > 0:
                score += 0.25
            if (d - 1) in sessions or (d + 1) in sessions:
                score -= 0.25
            if score > best_score:
                best_score = score
                best_date = d
        return best_date
    return 0


def _decide_content(obs, st, r, live_today, planned_sessions, total_budget_fen):
    if total_budget_fen < CONTENT_COST_FEN:
        return False
    crew = max(0, _to_int(obs.get('crew_hours'), 0))
    live_use = min(5, crew) if live_today else 0
    ws, we = _week_bounds(r)
    future_live = [d for d in planned_sessions if r < d <= we]
    reserve_future = 5 * len(future_live)
    slack = crew - live_use - reserve_future
    if slack < 3:
        return False

    week_idx = (r - 1) // 7
    used = _to_int(st['content_week'].get(week_idx, 0), 0)
    if used >= 5:
        return False
    slots_left = 5 - used
    remaining_days = we - r + 1
    if slots_left >= remaining_days:
        return True

    rel = ((r - 1) % 7) + 1
    try:
        outlook = float(obs.get('weekend_outlook', 1.0))
    except Exception:
        outlook = 1.0
    if live_today or rel >= 6 or outlook >= 1.05:
        return True
    # If we are behind the weekly five-production pace, use a weekday too.
    return used < 3 and rel >= 3


def _cash_budget_fen(obs, r):
    cash = _to_int(obs.get('cash_fen'), 0)
    if cash <= 0:
        return 0
    remaining = max(1, ROUNDS - r + 1)
    settle = max(0, _to_int(obs.get('settlement_days'), 5))
    # New sales receipts arrive after at least 3 days to confirm receipt plus
    # the settlement delay (typically 5 more days).  Keep enough cash to pay
    # fixed costs through that gap plus a working buffer.
    reserve_days = min(remaining, max(7, min(14, settle + 3)))
    fixed_reserve = reserve_days * FIXED_DAY_FEN
    buffer = 20_000 * 100
    return max(0, cash - fixed_reserve - buffer)


def _decide_prices(obs, st, r, bundle_flag):
    stock = _vec(obs.get('stock'), 4, 0)
    inbound_rows = _inbound_rows(obs)
    inbound7 = [sum(row[i] for row in inbound_rows) for i in range(4)]
    long_pending = _pending_far(st, r)
    rate_prod = _prod_rate(st, bundle_flag)
    days_left = ROUNDS - r + 1

    peer = obs.get('peer_prices')
    peer_med = list(BASE_PRICES)
    if isinstance(peer, list):
        for i in range(4):
            vals = []
            for row in peer:
                if isinstance(row, list) and len(row) >= 4:
                    v = _to_int(row[i], 0)
                    if v > 0:
                        vals.append(v)
            med = _median(vals)
            if med is not None:
                peer_med[i] = med

    prices = []
    for i in range(4):
        base = BASE_PRICES[i]
        cost = BASE_COSTS[i]
        zero_floor = int(math.ceil((cost + SHIP_FEE) / (1.0 - CHANNEL_FEE)))
        recovery_floor = int(math.ceil((0.9 * cost + SHIP_FEE) / (1.0 - CHANNEL_FEE)))
        p = base

        # Modest competitive matching.  Never match peers below the
        # zero-contribution floor during the normal selling season.
        if peer_med[i] < 0.95 * p and peer_med[i] >= max(zero_floor, int(round(0.88 * base))):
            p = int(round(peer_med[i]))

        supply = stock[i] + inbound7[i] + long_pending[i]
        demand_left = max(1.0, rate_prod[i] * days_left)
        excess_ratio = (supply - demand_left) / demand_left

        if days_left <= 14:
            discount = 0.0
            if days_left <= 7:
                if excess_ratio > 0.05:
                    discount = 0.10
                if excess_ratio > 0.25:
                    discount = 0.22
                if excess_ratio > 0.50:
                    discount = 0.35
            else:
                if excess_ratio > 0.20:
                    discount = 0.07
                if excess_ratio > 0.50:
                    discount = 0.15
            if discount > 0.0:
                floor = recovery_floor if days_left <= 7 else zero_floor
                candidate = int(round(p * (1.0 - discount)))
                candidate = max(floor, candidate)
                p = min(p, candidate)

        prices.append(max(1, int(p)))
    return prices


# Media ----------------------------------------------------------------------

def _estimate_media_slope(st):
    recs = st.get('promo_records') or []
    if len(recs) < 10:
        return None
    recs = recs[-24:]
    effective = [r['media_eff'] for r in recs]
    if max(effective) - min(effective) < 250.0:
        return None
    rows = []
    y = []
    for rec in recs:
        rows.append([
            1.0,
            float(rec['content_hours']),
            float(rec['live_hours']),
            float(rec['media_eff']),
            float(rec['outlook'] - 1.0),
        ])
        y.append(float(rec['promo_visits']))
    coef = _ols(rows, y)
    if coef is None:
        return None
    return coef[3]


def _min_cover_days(obs, st, bundle_flag):
    stock = _vec(obs.get('stock'), 4, 0)
    rows = _inbound_rows(obs)
    inb = [sum(row[i] for row in rows) for i in range(4)]
    rate = _prod_rate(st, bundle_flag)
    covers = []
    for i in range(4):
        if rate[i] > 0.5:
            covers.append((stock[i] + inb[i]) / rate[i])
    return min(covers) if covers else 99.0


def _decide_media(obs, st, r, content_flag, live_today, bundle_flag, budget_fen):
    if budget_fen <= 0:
        return 0
    if _min_cover_days(obs, st, bundle_flag) < 2.0:
        return 0
    quote = max(1, _to_int(obs.get('media_quote_index'), 100))

    slope = _estimate_media_slope(st)
    if slope is not None:
        st['media_slope'] = slope
    else:
        slope = st.get('media_slope')

    if slope is None:
        # Small deliberate variation gives the OLS estimator information
        # while keeping spend modest in the first two weeks.
        pattern = [0, 700, 1400, 2100]
        target = pattern[(r - 1) % len(pattern)]
    else:
        # slope is promo visits per effective yuan at quote index 100.
        value_per_yuan = slope * st['promo_conv'] * st['avg_contrib'] * 100.0 / quote
        if value_per_yuan > 3.0:
            target = 2500
        elif value_per_yuan > 2.0:
            target = 1800
        elif value_per_yuan > 1.35:
            target = 1200
        elif value_per_yuan > 0.90:
            target = 600
        else:
            target = 0
        if quote < 90:
            target = int(target * 1.15)
        elif quote > 115:
            target = int(target * 0.85)

    try:
        outlook = float(obs.get('weekend_outlook', 1.0))
    except Exception:
        outlook = 1.0
    if outlook > 1.05:
        target = int(target * 1.15)
    elif outlook < 0.95:
        target = int(target * 0.75)
    if live_today:
        target = int(target * 1.10)

    target = max(0, int(target))
    # Keep at least half of the discretionary budget for replenishment.
    target = min(target, 3000, max(0, budget_fen // 100 // 2))
    return target


# Procurement ----------------------------------------------------------------

def _plan_procurement(obs, st, r, bundle_flag, planned_sessions):
    stock = _vec(obs.get('stock'), 4, 0)
    inbound_rows = _inbound_rows(obs)
    rate_prod = _prod_rate(st, bundle_flag)
    lead = max(1, min(_to_int(obs.get('lead_days'), 3), 20))
    days_left = ROUNDS - r + 1
    horizon = min(max(1, days_left - 1), max(lead + 1, 4))
    horizon = max(1, horizon)

    # Remove pending entries now covered by the visible seven-day inbound
    # window, then build a per-day inbound table for the projection.
    keep = []
    for item in st['pending']:
        arr = _to_int(item.get('arrival'), 0)
        if arr > r + 7:
            keep.append(item)
    st['pending'] = keep[-100:]

    future_in = [[0, 0, 0, 0] for _ in range(horizon)]
    for t in range(1, horizon + 1):
        if t <= 7:
            future_in[t - 1] = list(inbound_rows[t - 1])
        else:
            for item in st['pending']:
                if _to_int(item.get('arrival'), 0) == r + t:
                    q = _vec(item.get('qty'), 4, 0)
                    for i in range(4):
                        future_in[t - 1][i] += q[i]

    demands = _project_demands(obs, st, r, horizon, bundle_flag, planned_sessions)
    today_factor = _season_factor(r, obs)
    rate_today = [rate_prod[i] * today_factor for i in range(4)]

    sellout_pressure = min(8.0, st.get('sellout_recent', 0.0))
    safety_days = _clamp(3.5 + 0.40 * sellout_pressure, 3.0, 6.0)
    # Near the horizon, do not require safety stock beyond the remaining days.
    remaining_after = max(0, days_left - 1 - horizon)
    terminal_days = min(safety_days, remaining_after)
    t_rush = 2 if r % 2 == 0 else 3

    buy = [0, 0, 0, 0]
    rush = [0, 0, 0, 0]
    supplier = _vec(obs.get('supplier'), 4, 0)
    expedited = _vec(obs.get('expedited'), 4, 0)

    for i in range(4):
        supplier[i] = max(0, supplier[i])
        expedited[i] = max(0, min(expedited[i], supplier[i]))

        safety = max(0.0, rate_prod[i] * terminal_days)
        pos = float(stock[i]) - rate_today[i]
        positions = []
        for t in range(horizon):
            pos += future_in[t][i]
            pos -= demands[t][i]
            positions.append(pos)

        rush_need = 0
        if lead > t_rush and r + t_rush <= ROUNDS and t_rush <= horizon:
            if r + lead > ROUNDS:
                end_t = horizon
            else:
                end_t = min(horizon, lead - 1)
            if end_t >= t_rush:
                min_gap = min(positions[t - 1] for t in range(t_rush, end_t + 1))
                rush_need = max(0, int(math.ceil(safety - min_gap)))
                if rush_need > 0:
                    for t in range(t_rush, horizon + 1):
                        positions[t - 1] += rush_need

        reg_need = 0
        if lead <= horizon and r + lead <= ROUNDS:
            min_after = min(positions[t - 1] for t in range(lead, horizon + 1))
            reg_need = max(0, int(math.ceil(safety - min_after)))

        rush_need = min(rush_need, expedited[i], supplier[i])
        reg_need = min(reg_need, max(0, supplier[i] - rush_need))
        rush[i] = max(0, rush_need)
        buy[i] = max(0, reg_need)

    return buy, rush


def _fit_procurement_budget(buy, rush, budget_fen):
    max_buy = list(buy)
    if budget_fen <= 0:
        return [0, 0, 0, 0], [0, 0, 0, 0]
    rem = budget_fen

    rush_total = sum(rush[i] * RUSH_COST_FEN[i] for i in range(4))
    if rush_total > rem and rush_total > 0:
        factor = rem / float(rush_total)
        for i in range(4):
            rush[i] = int(rush[i] * factor)
    spent = sum(rush[i] * RUSH_COST_FEN[i] for i in range(4))
    rem = max(0, budget_fen - spent)

    reg_total = sum(buy[i] * REG_COST_FEN[i] for i in range(4))
    if reg_total > rem and reg_total > 0:
        factor = rem / float(reg_total)
        for i in range(4):
            buy[i] = int(buy[i] * factor)
    spent = sum(buy[i] * REG_COST_FEN[i] + rush[i] * RUSH_COST_FEN[i] for i in range(4))
    rem = max(0, budget_fen - spent)

    # Spend tiny rounding remainders in priority order without exceeding the
    # originally planned quantities.
    priority = [0, 3, 1, 2]
    changed = True
    while changed:
        changed = False
        for i in priority:
            if rem >= REG_COST_FEN[i] and buy[i] < max_buy[i]:
                buy[i] += 1
                rem -= REG_COST_FEN[i]
                changed = True
    return buy, rush


# Main entry point -----------------------------------------------------------

def decide(observation):
    global _STATE
    obs = observation if isinstance(observation, dict) else {}
    if _STATE is None:
        _STATE = _init_state(obs)
    st = _STATE

    r = _to_int(obs.get('round'), 1)
    r = _clamp(r, 1, ROUNDS)

    # Store today's observation before processing the previous day's receipt.
    st['obs_by_day'][r] = {
        'round': r,
        'weekend_outlook': obs.get('weekend_outlook', 1.0),
        'media_quote_index': _to_int(obs.get('media_quote_index'), 100),
        'lead_days': _to_int(obs.get('lead_days'), 3),
        'sessions': list(obs.get('sessions') or []),
    }
    sessions = set(_to_int(x) for x in (obs.get('sessions') or []) if _to_int(x, 0) > 0)
    if r in sessions:
        resv_obj = obs.get('reservations')
        if isinstance(resv_obj, dict):
            st['res_at_start'][r] = _to_int(resv_obj.get(str(r), resv_obj.get(r, 0)), 0)

    _process_receipt(obs, st)

    stock = _vec(obs.get('stock'), 4, 0)
    inbound_rows = _inbound_rows(obs)

    # Bundle decision: preserve family-tent sales if lamps are about to run
    # out before the next arrivals.
    bundle_today = True
    lamp_rate = st['cat_rate'][3] + st['attach'] * st['cat_rate'][0]
    if stock[0] > 0 and lamp_rate > 0:
        lamp_next2 = sum(row[3] for row in inbound_rows[:2])
        if stock[3] + lamp_next2 < 2.0 * lamp_rate:
            bundle_today = False

    crew_hours = max(0, _to_int(obs.get('crew_hours'), 0))
    prepared = max(0, _to_int(obs.get('prepared_hours'), 0))
    live_today = bool(r in sessions and (crew_hours + prepared) > 0 and sum(stock) > 0)

    announce = _decide_announce(obs, st, r)
    planned_sessions = set(sessions)
    if announce > 0:
        planned_sessions.add(announce)

    total_budget = _cash_budget_fen(obs, r)
    content_flag = _decide_content(obs, st, r, live_today, planned_sessions, total_budget)

    prices = _decide_prices(obs, st, r, bundle_today)

    content_cost = CONTENT_COST_FEN if content_flag else 0
    budget_after_content = max(0, total_budget - content_cost)
    media = _decide_media(obs, st, r, content_flag, live_today, bundle_today, budget_after_content)
    media_cost = media * 100
    if media_cost > budget_after_content:
        media = max(0, budget_after_content // 100)
        media_cost = media * 100

    proc_budget = max(0, budget_after_content - media_cost)
    buy, rush = _plan_procurement(obs, st, r, bundle_today, planned_sessions)
    buy, rush = _fit_procurement_budget(buy, rush, proc_budget)

    # Final defensive validation/clamping against contract capacities.
    supplier = _vec(obs.get('supplier'), 4, 0)
    expedited = _vec(obs.get('expedited'), 4, 0)
    for i in range(4):
        supplier[i] = max(0, supplier[i])
        expedited[i] = max(0, min(expedited[i], supplier[i]))
        rush[i] = max(0, min(int(rush[i]), expedited[i], supplier[i]))
        buy[i] = max(0, min(int(buy[i]), max(0, supplier[i] - rush[i])))

    action = {
        'prices': [max(1, int(x)) for x in prices],
        'buy': [max(0, int(x)) for x in buy],
        'rush': [max(0, int(x)) for x in rush],
        'live': bool(live_today),
        'content': bool(content_flag),
        'bundle': bool(bundle_today),
        'media': max(0, int(media)),
    }
    if announce > 0 and r < announce <= ROUNDS and announce not in sessions:
        action['announce'] = int(announce)

    # Store the day's decisions for receipt processing tomorrow.
    st['actions'][r] = dict(action)
    st['lead_by_day'][r] = _to_int(obs.get('lead_days'), 3)
    if content_flag:
        week_idx = (r - 1) // 7
        st['content_week'][week_idx] = _to_int(st['content_week'].get(week_idx, 0), 0) + 1
    if live_today:
        week_idx = (r - 1) // 7
        st['live_done_week'][week_idx] = _to_int(st['live_done_week'].get(week_idx, 0), 0) + 1

    return action
