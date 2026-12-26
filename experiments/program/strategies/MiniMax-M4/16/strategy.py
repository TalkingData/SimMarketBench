# -*- coding: utf-8 -*-
"""Adaptive city-merchant recruitment policy.

Only the Python standard library is used.  The policy keeps a small amount of
state between the twelve calls for one market and resets it when a new market
starts.  Every action is checked against the worst-case reservation rules
before it is returned; if cash is tight the action is reduced rather than
returning an invalid submission.
"""

import math

CATS = ("grocery", "fresh", "beverage", "care", "home", "pet")
MARGIN_EDGES = (40, 80, 150, 300, 500)

_STATE = {
    "round": 0,
    "offers": {},
    "history": [],
    "demand": {},
    "service_delta": {},
    "avail_model": None,
    "supply_model": None,
}


def _reset():
    _STATE["round"] = 0
    _STATE["offers"] = {}
    _STATE["history"] = []
    _STATE["demand"] = {}
    _STATE["service_delta"] = {}
    _STATE["avail_model"] = None
    _STATE["supply_model"] = None


def _i(x, default=0):
    if isinstance(x, bool):
        return default
    try:
        return int(x)
    except Exception:
        return default


def _f(x, default=0.0):
    if isinstance(x, bool):
        return default
    try:
        return float(x)
    except Exception:
        return default


def _mid(band, default=None):
    if not isinstance(band, (list, tuple)) or len(band) < 2:
        return default
    try:
        return (float(band[0]) + float(band[1])) / 2.0
    except Exception:
        return default


def _region(district):
    n = _i(str(district)[1:], 1)
    return max(0, min(2, (n - 1) // 6))


def _key(district, slot, category):
    return (str(district), str(slot), str(category))


def _status(m):
    return str(m.get("status", "prospect"))


def _explicit_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _avail_features(m):
    cap = max(0.0, _f(m.get("weekly_capacity"), 0.0))
    rival = _mid(m.get("rival_orders_band"), None)
    margin = _f(m.get("unit_margin_fen"), 0.0)
    row = [1.0, cap / 100.0, margin / 500.0,
           (rival or 0.0) / 100.0, 1.0 if rival is not None else 0.0,
           1.0 if str(m.get("slot")) == "night" else 0.0,
           1.0 if _status(m) == "expired" else 0.0,
           _f(m.get("visit_hours"), 0.0) / 5.0,
           _f(m.get("support_hours"), 0.0) / 5.0]
    cat = str(m.get("category"))
    row.extend(1.0 if cat == c else 0.0 for c in CATS)
    return row


def _fit_ridge(rows, values, penalty=3.0, skip_intercept=True):
    if not values:
        return None
    p = len(rows[0])
    a = [[0.0] * p for _ in range(p)]
    b = [0.0] * p
    for row, y in zip(rows, values):
        for i in range(p):
            b[i] += row[i] * y
            for j in range(p):
                a[i][j] += row[i] * row[j]
    for i in range(1 if skip_intercept else 0, p):
        a[i][i] += penalty
    coef = _solve_linear(a, b)
    ss = 0.0
    for row, y in zip(rows, values):
        pred = sum(c * z for c, z in zip(coef, row))
        ss += (y - pred) ** 2
    return coef, math.sqrt(ss / max(1, len(values) - p))


def _fit_availability(merchants):
    rows = []
    values = []
    for m in merchants:
        target = _mid(m.get("reserved_band"), None)
        if target is None:
            continue
        rows.append(_avail_features(m))
        values.append(max(0.0, target))
    if len(values) < 12:
        return None
    fitted = _fit_ridge(rows, values, 3.0, False)
    if fitted is None:
        return None
    return {"coef": fitted[0], "sigma": fitted[1], "n": len(values)}


def _availability(m):
    """Capacity not already committed to the two competing platforms."""
    cap = max(0.0, _f(m.get("weekly_capacity"), 0.0))
    current = _mid(m.get("reserved_band"), None)
    if current is not None:
        return max(0.0, cap - max(0.0, current))
    rival = _mid(m.get("rival_orders_band"), None)
    model = _STATE.get("avail_model")
    used = None
    if model and model.get("coef"):
        pred = sum(c * z for c, z in zip(model["coef"], _avail_features(m)))
        if rival is not None:
            # Last week's rival volume is direct evidence; the model supplies
            # the current-week adjustment and shrinkage.
            used = 0.90 * pred + 0.10 * rival
        else:
            used = pred
    elif rival is not None:
        used = rival
    if used is None:
        used = cap * 0.45
    return max(0.0, cap - min(cap, max(0.0, used)))


def _margin_bin(margin):
    b = 0
    for edge in MARGIN_EDGES:
        if margin >= edge:
            b += 1
    return b


def _default_rate(margin):
    b = _margin_bin(margin)
    return (0.25, 0.38, 0.50, 0.62, 0.74, 0.84)[b]


def _rate_bins(merchants):
    sums = [0.0] * 6
    counts = [0] * 6
    for m in merchants:
        if not m.get("joined") or _status(m) != "active":
            continue
        # last_listed_units and rival_orders_band both describe last week,
        # so use a same-period denominator.  Zero listings are valid and
        # important observations; dropping them would bias rates upward.
        total_cap = max(0.0, _f(m.get("weekly_capacity"), 0.0))
        rival = _mid(m.get("rival_orders_band"), None)
        cap = total_cap if rival is None else max(0.0, total_cap - max(0.0, rival))
        listed = max(0.0, _f(m.get("last_listed_units"), 0.0))
        if cap < 1.0:
            continue
        b = _margin_bin(_f(m.get("unit_margin_fen"), 0.0))
        sums[b] += min(1.0, listed / cap)
        counts[b] += 1
    out = []
    for b in range(6):
        prior = _default_rate((0, 40, 80, 150, 300, 500)[b])
        out.append((prior * 6.0 + sums[b]) / (6.0 + counts[b]))
    return out


def _supply_features(m):
    total_cap = max(0.0, _f(m.get("weekly_capacity"), 0.0))
    rival = _mid(m.get("rival_orders_band"), None)
    same_week_cap = total_cap if rival is None else max(0.0, total_cap - max(0.0, rival))
    row = [1.0, total_cap / 100.0, _f(m.get("unit_margin_fen"), 0.0) / 500.0,
           same_week_cap / 100.0, (rival or 0.0) / 100.0,
           1.0 if rival is not None else 0.0,
           1.0 if str(m.get("slot")) == "night" else 0.0,
           _f(m.get("support_hours"), 0.0) / 5.0,
           _f(m.get("visit_hours"), 0.0) / 5.0]
    cat = str(m.get("category"))
    row.extend(1.0 if cat == c else 0.0 for c in CATS)
    row.extend(1.0 if _region(m.get("district")) == r else 0.0 for r in range(3))
    return row


def _fit_supply_model(merchants):
    rows = []
    values = []
    for m in merchants:
        if not m.get("joined") or _status(m) != "active":
            continue
        total_cap = max(0.0, _f(m.get("weekly_capacity"), 0.0))
        rival = _mid(m.get("rival_orders_band"), None)
        cap = total_cap if rival is None else max(0.0, total_cap - max(0.0, rival))
        if cap < 1.0:
            continue
        rows.append(_supply_features(m))
        values.append(min(1.0, max(0.0, _f(m.get("last_listed_units"), 0.0) / cap)))
    if len(values) < 20:
        return None
    fitted = _fit_ridge(rows, values, 5.0, False)
    if fitted is None:
        return None
    return {"coef": fitted[0], "sigma": fitted[1], "n": len(values)}


def _supply_rate(m, rates):
    """Expected fraction of available capacity listed on this platform."""
    margin = _f(m.get("unit_margin_fen"), 0.0)
    base = rates[_margin_bin(margin)]
    model = _STATE.get("supply_model")
    if not model or not model.get("coef"):
        return base
    pred = sum(c * z for c, z in zip(model["coef"], _supply_features(m)))
    pred = min(0.95, max(0.03, pred))
    weight = model.get("n", 0) / (model.get("n", 0) + 40.0)
    return (1.0 - weight) * base + weight * pred


def _sustainable_weeks(margin):
    # The four-week basic period is not treated as guaranteed demand: low
    # margin shops can pause quickly, while healthy shops tend to renew.
    if margin < 40:
        return 1.0
    if margin < 80:
        return 2.5
    if margin < 150:
        return 4.0
    if margin < 300:
        return 6.0
    return 10.0


def _horizon(m, round_no, q, rate):
    """Expected weeks of useful supply, including likely pauses."""
    # Sign in week r and activate in r+1 or r+2.  Counting week 12
    # inclusively gives (12-r) and (11-r) active weeks, hence 11.5-r.
    remaining = max(0.0, 11.5 - float(round_no))
    margin = _f(m.get("unit_margin_fen"), 0.0)
    listed = max(q, _availability(m) * max(0.05, rate))
    # All terms below are yuan: margin is reported in fen, listing costs are
    # 0.40 yuan per unit plus 2.50 yuan per open week, and the temporary
    # order subsidy is one yuan per delivered order.
    steady = margin * q / 100.0 - 0.40 * listed - 2.50
    if steady >= 5.0:
        sustainable = 12.0
    elif steady >= 0.0:
        sustainable = 9.0
    elif steady + 1.0 * q >= 0.0:
        # The first two subsidy weeks keep the shop viable temporarily.
        sustainable = 3.0
    else:
        sustainable = 1.5
    if _status(m) == "expired" and _f(m.get("last_own_profit_fen"), 0.0) < 0:
        sustainable = min(sustainable, 2.5)
    return max(0.0, min(remaining, sustainable))


def _raw_context(obs):
    ctx = {"cat": {}, "cell": {}}
    for c in obs.get("cells", []) or []:
        ck = (str(c.get("district")), str(c.get("slot")))
        ctx["cell"][ck] = {"cap": _f(c.get("scheduled_riders"), 0.0),
                           "last_cap": _f(c.get("rider_capacity"), 0.0)}
        for x in c.get("categories", []) or []:
            k = _key(c.get("district"), c.get("slot"), x.get("category"))
            ctx["cat"][k] = {
                "demand": _f(x.get("requests"), 0.0),
                "stock": _f(x.get("scheduled_stock"), 0.0),
                "stockouts": _f(x.get("stockouts"), 0.0),
                "rider_miss": _f(x.get("rider_misses"), 0.0),
            }
    return ctx


def _features(m, ctx=None):
    cap = _f(m.get("weekly_capacity"), 0.0)
    margin = _f(m.get("unit_margin_fen"), 0.0)
    avail = _availability(m)
    rival = _mid(m.get("rival_orders_band"), 0.0) or 0.0
    has_reserved = 1.0 if isinstance(m.get("reserved_band"), (list, tuple)) else 0.0
    night = 1.0 if str(m.get("slot")) == "night" else 0.0
    key = _key(m.get("district"), m.get("slot"), m.get("category"))
    ci = (ctx or {}).get("cat", {}).get(key, {})
    demand = _f(ci.get("demand"), 0.0)
    stock = _f(ci.get("stock"), 0.0)
    cell = (ctx or {}).get("cell", {}).get((str(m.get("district")), str(m.get("slot"))), {})
    row = [1.0, cap / 100.0, margin / 500.0, avail / 100.0,
           rival / 100.0, has_reserved, cap * margin / 50000.0,
           avail * margin / 50000.0, night,
           _f(m.get("visit_hours"), 0.0) / 5.0,
           _f(m.get("support_hours"), 0.0) / 5.0,
           demand / 500.0, stock / 500.0,
           max(0.0, demand - stock) / 500.0,
           _f(ci.get("stockouts"), 0.0) / 100.0,
           _f(ci.get("rider_miss"), 0.0) / 100.0,
           _f(cell.get("cap"), 0.0) / 2000.0,
           1.0 if _status(m) == "expired" else 0.0,
           _f(m.get("lifetime_orders"), 0.0) / 100.0,
           _f(m.get("last_orders"), 0.0) / 100.0,
           _f(m.get("last_own_profit_fen"), 0.0) / 1000.0]
    cat = str(m.get("category"))
    row.extend(1.0 if cat == c else 0.0 for c in CATS)
    district = str(m.get("district"))
    row.extend(1.0 if district == "D%02d" % d else 0.0 for d in range(1, 19))
    return row


def _solve_linear(a, b):
    n = len(b)
    x = [0.0] * n
    for col in range(n):
        pivot = col
        for r in range(col + 1, n):
            if abs(a[r][col]) > abs(a[pivot][col]):
                pivot = r
        if abs(a[pivot][col]) < 1e-9:
            continue
        a[col], a[pivot] = a[pivot], a[col]
        b[col], b[pivot] = b[pivot], b[col]
        div = a[col][col]
        for j in range(col, n):
            a[col][j] /= div
        b[col] /= div
        for r in range(n):
            if r == col:
                continue
            factor = a[r][col]
            if factor == 0.0:
                continue
            for j in range(col, n):
                a[r][j] -= factor * a[col][j]
            b[r] -= factor * b[col]
    for i in range(n):
        x[i] = b[i]
    return x


def _fit_quote(merchants, ctx=None):
    rows = []
    values = []
    for m in merchants:
        if m.get("joined"):
            continue
        v = m.get("requested_bonus_yuan")
        if not _explicit_int(v) or v < 0:
            continue
        rows.append(_features(m, ctx))
        values.append(float(v))
    if not values:
        return None
    vals = sorted(values)
    median = vals[len(vals) // 2]
    if len(values) < 10:
        return {"coef": None, "sigma": max(40.0, median * 0.6),
                "median": median, "n": len(values)}
    p = len(rows[0])
    fitted = _fit_ridge(rows, values, 4.0, False)
    if fitted is None:
        return {"coef": None, "sigma": max(40.0, median * 0.6),
                "median": median, "n": len(values), "ctx": ctx}
    coef, sigma = fitted
    sigma = min(600.0, max(25.0, sigma))
    return {"coef": coef, "sigma": sigma, "median": median, "n": len(values), "ctx": ctx}


def _predict_quote(m, model):
    if not model:
        return 100.0, 60.0
    if model.get("coef") is None:
        return model["median"], model["sigma"]
    pred = sum(c * z for c, z in zip(model["coef"], _features(m, model.get("ctx"))))
    return min(5000.0, max(0.0, pred)), model["sigma"]


def _normal_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _offer(m, model, gross, q, horizon, round_no):
    """Return (bonus, per_order, acceptance probability)."""
    mid = _i(m.get("id"), 0)
    old = _STATE["offers"].get(mid, {})
    rejected = old.get("outcome") == "rejected"
    requested = m.get("requested_bonus_yuan")
    if _explicit_int(requested) and requested >= 0:
        bonus = int(requested)
        p = 0.95
        # The current explicit quote is authoritative.  A prior rejection at
        # the same quote only slightly lowers confidence; it is not a reason
        # to pay above a newly disclosed asking price.
        if rejected and int(old.get("bonus", 0)) >= bonus:
            p = 0.90
        return max(0, bonus), 1, p

    pred, sigma = _predict_quote(m, model)
    lower = 0
    if rejected:
        lower = int(old.get("bonus", 0) + max(5.0, 0.12 * old.get("bonus", 0)))
    step = max(5, int(sigma / 5.0))
    top = int(max(pred + 2.5 * sigma, lower + step, 25))
    candidates = set([0, lower, int(round(pred)), top])
    b = 0
    while b <= top:
        candidates.add(b)
        b += step
    weeks = 2 if round_no <= 10 else (1 if round_no == 11 else 0)
    subsidy = q * min(float(weeks), horizon)
    best = None
    for bonus in sorted(candidates):
        if bonus < lower:
            p = 0.0
        else:
            p = min(0.90, _normal_cdf((bonus - pred) / max(1.0, sigma)))
        value = p * (gross - 200.0 - bonus - subsidy) - 80.0
        if best is None or value > best[0]:
            best = (value, bonus, p)
    if best is None:
        return int(round(pred)), 1, 0.5
    return max(0, int(best[1])), 1, max(0.0, min(0.90, best[2]))


def _make_gap(obs, round_no, rates):
    demand = {}
    stock = {}
    rider_miss = {}
    stockouts = {}
    cells = {}
    for c in obs.get("cells", []) or []:
        ck = (str(c.get("district")), str(c.get("slot")))
        cells[ck] = c
        for x in c.get("categories", []) or []:
            k = _key(c.get("district"), c.get("slot"), x.get("category"))
            demand[k] = max(0.0, _f(x.get("requests"), 0.0))
            stock[k] = max(0.0, _f(x.get("scheduled_stock"), 0.0))
            rider_miss[k] = max(0.0, _f(x.get("rider_misses"), 0.0))
            stockouts[k] = max(0.0, _f(x.get("stockouts"), 0.0))

    expected = {}
    hist = _STATE["demand"]
    for k, d in demand.items():
        old = hist.get(k, [])
        if old:
            d = 0.70 * d + 0.30 * (sum(old) / float(len(old)))
        expected[k] = d
        hist.setdefault(k, []).append(demand[k])
        if len(hist[k]) > 6:
            hist[k] = hist[k][-6:]

    supply = dict(stock)
    for m in obs.get("merchants", []) or []:
        if not m.get("joined"):
            continue
        st = _status(m)
        avail = _availability(m)
        if st == "active":
            listed = max(_f(m.get("last_listed_units"), 0.0),
                         _f(m.get("last_orders"), 0.0))
            if listed <= 0:
                listed = avail * _supply_rate(m, rates) * 0.6
            amount = min(avail, listed)
        elif st == "onboarding" and _i(m.get("activation_week"), 0) <= round_no:
            amount = avail * _supply_rate(m, rates) * 0.75
        else:
            amount = 0.0
        k = _key(m.get("district"), m.get("slot"), m.get("category"))
        supply[k] = supply.get(k, 0.0) + amount

    gap = {}
    for k, d in expected.items():
        # Rider misses are not a stock opportunity.
        stock_demand = max(0.0, d - 0.8 * rider_miss.get(k, 0.0))
        planned_gap = max(0.0, stock_demand * 0.95 - supply.get(k, 0.0))
        # Past stockouts remain useful when this week's aggregate plan looks
        # adequate, because availability can be fragmented across shops.
        gap[k] = max(planned_gap, 0.35 * stockouts.get(k, 0.0))

    cell_info = {}
    for ck, c in cells.items():
        deliverable = 0.0
        for x in c.get("categories", []) or []:
            k = _key(c.get("district"), c.get("slot"), x.get("category"))
            deliverable += min(expected.get(k, 0.0), supply.get(k, 0.0))
        cap = max(0.0, _f(c.get("scheduled_riders"), 0.0))
        need = max(0.0, deliverable - cap)
        pressure = min(1.0, need / max(1.0, deliverable))
        cell_info[ck] = {"deliverable": deliverable, "cap": cap,
                         "need": need, "net": 5.0 - 3.0 * pressure}
    return expected, supply, gap, cells, cell_info


def _service_effect(kind):
    vals = _STATE["service_delta"].get(kind, [])
    if len(vals) < 3:
        return None
    return sum(vals) / float(len(vals))


def _service_task(m, round_no, gap, cell_info, rates):
    st = _status(m)
    kind = m.get("service_request")
    if kind not in ("assortment", "picking"):
        kind = None
    if kind is None:
        if st == "dormant":
            kind = "regular"
        elif st == "onboarding" and _f(m.get("weekly_capacity"), 0.0) >= 20:
            kind = "regular"
        elif st == "active" and _f(m.get("last_own_profit_fen"), 0.0) < 0:
            kind = "regular"
        else:
            return None

    avail = _availability(m)
    k = _key(m.get("district"), m.get("slot"), m.get("category"))
    room = max(0.0, gap.get(k, 0.0))
    requested_service = kind in ("assortment", "picking")
    if room <= 0.5 and not requested_service:
        return None
    remaining = max(0.0, 12.0 - float(round_no))
    net = cell_info.get((str(m.get("district")), str(m.get("slot"))), {}).get("net", 5.0)
    fixed = -100.0
    persistence = 1.5
    if requested_service:
        fixed += 25.0

    if st == "active":
        base = min(avail, max(_f(m.get("last_listed_units"), 0.0),
                              _f(m.get("last_orders"), 0.0)))
        if kind == "assortment":
            inc = min(room, max(0.0, avail - base), 0.35 * avail + 5.0)
        elif kind == "picking":
            unsold = max(0.0, _f(m.get("last_listed_units"), 0.0) -
                         _f(m.get("last_orders"), 0.0))
            inc = min(room, unsold, 0.35 * avail + 5.0)
        else:
            inc = min(room, max(5.0, 0.30 * base))
            persistence = 1.0
        if _f(m.get("unit_margin_fen"), 0.0) >= 150:
            fixed += 15.0
        own_profit = _f(m.get("last_own_profit_fen"), 0.0)
        if own_profit < 0:
            fixed += min(80.0, -own_profit / 200.0)
        if _i(m.get("contract_until"), 99) <= round_no:
            fixed += 20.0
        if _i(m.get("consecutive_weeks"), 0) >= 2:
            fixed += 10.0
    elif st == "onboarding":
        inc = min(room, 0.25 * avail)
        persistence = min(2.0, remaining)
    else:  # dormant: every support visit reactivates the shop this week
        inc = min(room, avail * _supply_rate(m, rates))
        # Reactivation produces orders in the current week even in round 12.
        persistence = max(1.0, min(2.5, remaining))

    learned = _service_effect(kind)
    if learned is not None and st != "dormant":
        inc = 0.5 * inc + 0.5 * max(0.0, learned)
        inc = min(inc, room, avail)
    retention = False
    if inc <= 0.5:
        # An explicitly requested, matched service may still protect a
        # profitable renewal even when this week's aggregate gap is zero.
        if requested_service and fixed > 0.0:
            inc = 1.0
            retention = True
        else:
            return None
    value = fixed + (0.0 if retention else net * inc * persistence)
    if value <= 0:
        return None
    last = _i(m.get("last_support_week"), 0)
    if st != "dormant":
        if last >= round_no - 1:
            value *= 0.50
        elif last >= round_no - 2:
            value *= 0.75
    if value <= 0:
        return None
    return {"type": "support", "merchant": m, "id": _i(m.get("id")),
            "value": value, "fixed": fixed, "variable": net * persistence,
            "q": inc, "hours": max(1, _i(m.get("support_hours"), 1)),
            "expected_hours": float(max(1, _i(m.get("support_hours"), 1))),
            "reserve": 10000, "service": kind, "retention": retention,
            "region": _region(m.get("district")), "key": k}


def _recruit_task(m, round_no, gap, cell_info, rates, model):
    avail = _availability(m)
    k = _key(m.get("district"), m.get("slot"), m.get("category"))
    room = max(0.0, gap.get(k, 0.0))
    q = min(avail * _supply_rate(m, rates), room)
    horizon = _horizon(m, round_no, q, _supply_rate(m, rates))
    if q <= 0.5 or horizon <= 0.0:
        return None
    net = cell_info.get((str(m.get("district")), str(m.get("slot"))), {}).get("net", 5.0)
    gross = net * q * horizon
    bonus, per_order, p = _offer(m, model, gross, q, horizon, round_no)
    weeks = 2 if round_no <= 10 else (1 if round_no == 11 else 0)
    subsidy = per_order * q * min(float(weeks), horizon)
    value = p * (gross - 200.0 - bonus - subsidy) - 80.0
    if value <= 0:
        return None

    service = m.get("service_request")
    if service not in ("assortment", "picking"):
        service = None
    service_extra = 0.0
    if service:
        # A same-week matched visit can improve the initial listing and keep
        # a healthy shop active; only bundle it when that is worth 100 yuan.
        inc = min(max(0.0, room - q), 0.25 * avail)
        service_extra = 25.0 + 5.0 * inc * min(2.0, horizon)
        if _f(m.get("unit_margin_fen"), 0.0) >= 150:
            service_extra += 20.0
        service_extra -= 100.0
        if service_extra <= 0:
            service = None
            service_extra = 0.0
    reserve = 8000 + 20000 + bonus * 100
    reserve += per_order * _i(m.get("weekly_capacity"), 0) * weeks * 100
    hours = max(1, _i(m.get("visit_hours"), 1))
    expected_hours = float(hours)
    if service:
        reserve += 10000
        service_hours = max(1, _i(m.get("support_hours"), 1))
        hours += service_hours
        # Same-week service is skipped when the offer is not accepted.
        expected_hours += p * service_hours
        value += p * service_extra
    if value <= 0:
        return None
    return {"type": "recruit", "merchant": m, "id": _i(m.get("id")),
            "value": value, "fixed": p * (-200.0 - bonus) - 80.0 + p * service_extra,
            "variable": p * (net * horizon - per_order * min(float(weeks), horizon)),
            "q": q, "hours": hours, "expected_hours": expected_hours,
            "reserve": reserve,
            "bonus": int(bonus), "per_order": int(per_order), "service": service,
            "region": _region(m.get("district")), "key": k}


def _choose_tasks(obs, round_no, gap, cell_info, rates, model, cash_limit):
    merchants = obs.get("merchants", []) or []
    staffing = [_i(x, 0) for x in (obs.get("staffing", [320, 320, 320]) or [320, 320, 320])[:3]]
    while len(staffing) < 3:
        staffing.append(0)
    field_hours = max(0, _i(obs.get("field_hours"), 0))
    tasks = []
    for m in merchants:
        if m.get("joined"):
            t = _service_task(m, round_no, gap, cell_info, rates)
        elif _status(m) in ("prospect", "expired"):
            t = _recruit_task(m, round_no, gap, cell_info, rates, model)
        else:
            t = None
        if t is not None:
            tasks.append(t)

    selected = []
    usage = [0, 0, 0]
    reserve = 0
    cash_reserve = 0
    gap_left = dict(gap)
    remaining = tasks
    while remaining and sum(usage) < field_hours:
        best = None
        best_idx = -1
        best_score = 0.0
        for idx, t in enumerate(remaining):
            h = max(1, t["hours"])
            if sum(usage) + h > field_hours:
                continue
            retention = bool(t.get("retention"))
            q = t["q"] if retention else min(t["q"], gap_left.get(t["key"], 0.0))
            if q <= 0.5:
                continue
            value = t["fixed"] + t["variable"] * q
            over = _overflow_cost(usage, staffing, t["region"],
                                  t.get("expected_hours", h))
            over_cash = _overflow_cost(usage, staffing, t["region"], h)
            if value - over <= 0:
                continue
            if cash_reserve + t["reserve"] + over_cash * 100 > cash_limit:
                continue
            score = (value - over) / float(h)
            if score > best_score:
                best_score = score
                best = t
                best_idx = idx
        if best is None:
            break
        q = best["q"] if best.get("retention") else min(
            best["q"], gap_left.get(best["key"], 0.0))
        best["q"] = q
        best["value"] = best["fixed"] + best["variable"] * q
        selected.append(best)
        before_over = sum(max(0, usage[i] - staffing[i]) for i in range(3))
        usage[best["region"]] += max(1, best["hours"])
        after_over = sum(max(0, usage[i] - staffing[i]) for i in range(3))
        reserve += best["reserve"]
        cash_reserve += best["reserve"] + (after_over - before_over) * 2000
        if not best.get("retention"):
            gap_left[best["key"]] = max(0.0, gap_left.get(best["key"], 0.0) - q)
        remaining.pop(best_idx)
    return selected, usage, reserve, staffing, field_hours, gap_left


def _overflow_cost(usage, staffing, region, hours):
    before = max(0, usage[region] - staffing[region])
    after = max(0, usage[region] + hours - staffing[region])
    return 20 * (after - before)


def _current_service_supply(t, round_no):
    """Whether a support visit can add fulfillable stock this week.

    Dormant shops resume immediately.  For an active shop only assortment
    work creates additional listed units; picking converts already-listed
    units and regular support mainly protects retention.  Onboarding shops
    cannot add current-week stock before activation.
    """
    m = t["merchant"]
    st = _status(m)
    kind = t.get("service")
    if t.get("retention"):
        return False
    if st == "dormant":
        return True
    if st == "active" and kind == "assortment":
        return True
    return False


def _plan_dispatch(obs, expected, supply, extra, max_shifts, cash_fen):
    if max_shifts <= 0 or cash_fen < 6000:
        return [], 0
    cells = {}
    for c in obs.get("cells", []) or []:
        ck = (str(c.get("district")), str(c.get("slot")))
        deliverable = 0.0
        for x in c.get("categories", []) or []:
            k = _key(c.get("district"), c.get("slot"), x.get("category"))
            deliverable += min(expected.get(k, 0.0), supply.get(k, 0.0) + extra.get(k, 0.0))
        current_cap = max(0.0, _f(c.get("scheduled_riders"), 0.0))
        # Extra riders can only serve this week's demand-limited and
        # stock-limited deliverable orders.  Last week's rider misses are
        # diagnostic, but must never justify capacity beyond that ceiling.
        planned_need = max(0.0, deliverable - current_cap)
        cells[ck] = {"need": planned_need, "shifts": 0}
    used = 0
    while used < max_shifts and cash_fen >= 6000:
        best = None
        best_net = 0.0
        for ck, v in cells.items():
            if v["need"] <= 0:
                continue
            orders = min(20.0, v["need"])
            net = 5.0 * orders - 60.0
            if net > best_net:
                best_net = net
                best = ck
        if best is None:
            break
        cells[best]["need"] -= 20.0
        cells[best]["shifts"] += 1
        used += 1
        cash_fen -= 6000
    out = []
    for ck, v in cells.items():
        if v["shifts"] > 0:
            out.append({"district": ck[0], "slot": ck[1], "shifts": int(v["shifts"])})
    return out, used


def _staffing_target(usage, current):
    """A valid 960-hour vector with no avoidable next-week regional deficit."""
    cur = [max(0, _i(x, 0)) for x in (current or [320, 320, 320])[:3]]
    while len(cur) < 3:
        cur.append(0)
    used = [max(0, _i(x, 0)) for x in (usage or [0, 0, 0])[:3]]
    while len(used) < 3:
        used.append(0)
    if sum(used) > 960:
        scale = 960.0 / float(sum(used))
        used = [int(math.floor(x * scale)) for x in used]
    target = list(used)
    spare = 960 - sum(target)
    if spare > 0:
        weights = [cur[i] + 1.0 for i in range(3)]
        total = sum(weights)
        adds = [int(math.floor(spare * w / total)) for w in weights]
        target = [target[i] + adds[i] for i in range(3)]
        left = 960 - sum(target)
        order = sorted(range(3), key=lambda i: weights[i], reverse=True)
        j = 0
        while left > 0:
            target[order[j % 3]] += 1
            left -= 1
            j += 1
    return target


def _transfer_cost(current, target):
    return sum(max(0, int(target[i]) - int(current[i])) for i in range(3)) * 300


def _reserve_action(selected, usage, staffing, dispatch_used, include_staffing, target):
    total = sum(int(t["reserve"]) for t in selected)
    total += sum(max(0, int(usage[i]) - int(staffing[i])) for i in range(3)) * 2000
    total += int(dispatch_used) * 6000
    if include_staffing:
        total += _transfer_cost(staffing, target)
    return total


def _action_from(selected, dispatch, include_staffing, target):
    recruit = []
    support = []
    service = []
    seen_recruit = set()
    seen_support = set()
    for t in selected:
        mid = int(t["id"])
        if t["type"] == "recruit":
            if mid in seen_recruit:
                continue
            seen_recruit.add(mid)
            recruit.append({"merchant": mid, "bonus_yuan": int(t["bonus"]),
                            "per_order_yuan": int(t["per_order"])})
            if t.get("service"):
                service.append({"merchant": mid, "kind": t["service"]})
                seen_support.add(mid)
        else:
            if mid in seen_support:
                continue
            seen_support.add(mid)
            if t.get("service") in ("assortment", "picking"):
                service.append({"merchant": mid, "kind": t["service"]})
            else:
                support.append(mid)
    action = {}
    if recruit:
        action["recruit"] = recruit
    if support:
        action["support"] = support
    if service:
        action["service"] = service
    if dispatch:
        action["dispatch"] = dispatch
    if include_staffing:
        action["staffing"] = [int(x) for x in target]
    return action


def _resolve_previous(obs):
    if not _STATE["history"]:
        return
    previous = _STATE["history"][-1]
    by_id = {_i(m.get("id")): m for m in (obs.get("merchants", []) or [])}
    for mid, offer in previous.get("offers", {}).items():
        m = by_id.get(int(mid))
        if m is None:
            continue
        accepted = bool(m.get("joined")) or _status(m) not in ("prospect", "expired")
        old = _STATE["offers"].get(int(mid), {})
        old.update({"bonus": int(offer.get("bonus", 0)),
                    "per_order": int(offer.get("per_order", 0)),
                    "outcome": "accepted" if accepted else "rejected",
                    "round": int(previous.get("round", 0))})
        _STATE["offers"][int(mid)] = old
    for rec in previous.get("services", []):
        m = by_id.get(int(rec.get("id", 0)))
        if m is None or not m.get("joined"):
            continue
        if rec.get("status") not in ("active", "dormant"):
            continue
        if _status(m) not in ("active", "dormant"):
            continue
        delta = _f(m.get("last_orders"), 0.0) - _f(rec.get("orders"), 0.0)
        kind = rec.get("kind")
        vals = _STATE["service_delta"].setdefault(kind, [])
        vals.append(delta)
        if len(vals) > 40:
            del vals[:-40]


def _remember(obs, action, selected):
    offers = {}
    for r in action.get("recruit", []) or []:
        offers[int(r["merchant"])] = {
            "bonus": int(r.get("bonus_yuan", 0)),
            "per_order": int(r.get("per_order_yuan", 0)),
        }
    services = []
    for t in selected:
        if t.get("service"):
            m = t["merchant"]
            services.append({"id": int(t["id"]), "kind": t["service"],
                             "status": _status(m),
                             "orders": _f(m.get("last_orders"), 0.0)})
    dispatch = {}
    for d in action.get("dispatch", []) or []:
        dispatch[(str(d.get("district")), str(d.get("slot")))] = _i(d.get("shifts"), 0)
    _STATE["history"].append({"round": _i(obs.get("round"), 0),
                               "offers": offers, "services": services,
                               "dispatch": dispatch})
    _STATE["round"] = _i(obs.get("round"), 0)


def _drop_one_dispatch(dispatch):
    for i in range(len(dispatch) - 1, -1, -1):
        if dispatch[i]["shifts"] > 0:
            dispatch[i]["shifts"] -= 1
            if dispatch[i]["shifts"] == 0:
                del dispatch[i]
            return True
    return False


def decide(observation):
    obs = observation or {}
    round_no = _i(obs.get("round"), 1)
    if round_no == 1 or round_no <= _STATE["round"]:
        _reset()
    _resolve_previous(obs)

    merchants = obs.get("merchants", []) or []
    ctx = _raw_context(obs)
    _STATE["avail_model"] = _fit_availability(merchants)
    _STATE["supply_model"] = _fit_supply_model(merchants)
    rates = _rate_bins(merchants)
    model = _fit_quote(merchants, ctx)
    expected, supply, gap, cells, cell_info = _make_gap(obs, round_no, rates)
    available = max(0, _i(obs.get("available_cash_fen"), 0))
    selected, usage, task_reserve, staffing, field_hours, gap_left = _choose_tasks(
        obs, round_no, gap, cell_info, rates, model, available)

    extra = {}
    for t in selected:
        if t["type"] == "support" and _current_service_supply(t, round_no):
            extra[t["key"]] = extra.get(t["key"], 0.0) + t["q"]
    overflow = sum(max(0, usage[i] - staffing[i]) for i in range(3)) * 2000
    dispatch, dispatch_used = _plan_dispatch(
        obs, expected, supply, extra, max(0, _i(obs.get("dispatch_shifts"), 0)),
        max(0, available - task_reserve - overflow))
    include_staffing = round_no < 12
    target = _staffing_target(usage, staffing)
    total = _reserve_action(selected, usage, staffing, dispatch_used,
                            include_staffing, target)

    # Optional staffing is removed first.  It is not needed for validity of
    # this week's work and is much cheaper to postpone than a bad submission.
    if total > available and include_staffing:
        include_staffing = False
        total = _reserve_action(selected, usage, staffing, dispatch_used,
                                False, target)
    while total > available and dispatch_used > 0:
        if not _drop_one_dispatch(dispatch):
            break
        dispatch_used -= 1
        total = _reserve_action(selected, usage, staffing, dispatch_used,
                                include_staffing, target)
    while total > available and selected:
        victim = min(selected, key=lambda t: t["value"] / float(max(1, t["hours"])))
        selected.remove(victim)
        usage[victim["region"]] -= max(1, victim["hours"])
        extra = {}
        for t in selected:
            if t["type"] == "support" and _current_service_supply(t, round_no):
                extra[t["key"]] = extra.get(t["key"], 0.0) + t["q"]
        task_reserve = sum(t["reserve"] for t in selected)
        overflow = sum(max(0, usage[i] - staffing[i]) for i in range(3)) * 2000
        dispatch, dispatch_used = _plan_dispatch(
            obs, expected, supply, extra, max(0, _i(obs.get("dispatch_shifts"), 0)),
            max(0, available - task_reserve - overflow))
        target = _staffing_target(usage, staffing)
        if _reserve_action(selected, usage, staffing, dispatch_used, True, target) > available:
            include_staffing = False
        total = _reserve_action(selected, usage, staffing, dispatch_used,
                                include_staffing, target)

    if total > available:
        # This is only a defensive fallback for malformed observations.
        selected, usage, dispatch, dispatch_used, include_staffing = [], [0, 0, 0], [], 0, False
        total = 0
    action = _action_from(selected, dispatch, include_staffing, target)
    _remember(obs, action, selected)
    return action
