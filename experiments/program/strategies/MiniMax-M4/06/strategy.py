# -*- coding: utf-8 -*-
"""Online opening-decision policy for the commuter-shoe task.

The policy deliberately keeps a small amount of state in the module.  It uses
 delayed fitting receipts for retention/size learning, daily order receipts for
 conversion learning, and simple economic estimates for auctions and stock.
"""
import math

SEGMENTS = ("stand", "walk", "office")
SHOES = ("flex", "support")
PAGES = ("look", "fit", "test")
GUIDES = ("none", "chart", "consult")
SIZES = tuple(range(36, 44))
PRICE = {"flex": 299, "support": 369}
COST = {"flex": 126, "support": 168}


def _num(x, default=0.0):
    try:
        if x is None:
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def _int(x, default=0):
    try:
        if x is None:
            return default
        return int(x)
    except (TypeError, ValueError):
        return default


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _sigmoid(z):
    if z >= 0:
        e = math.exp(-min(z, 60.0))
        return 1.0 / (1.0 + e)
    e = math.exp(max(z, -60.0))
    return e / (1.0 + e)


def _logit(p):
    p = _clamp(p, 1e-4, 1.0 - 1e-4)
    return math.log(p / (1.0 - p))


def _solve(a, b):
    """Solve a small dense linear system; all callers add ridge regularisation."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = col
        best = abs(m[col][col])
        for r in range(col + 1, n):
            v = abs(m[r][col])
            if v > best:
                best, piv = v, r
        if best < 1e-10:
            continue
        if piv != col:
            m[col], m[piv] = m[piv], m[col]
        div = m[col][col]
        if abs(div) < 1e-12:
            continue
        for c in range(col, n + 1):
            m[col][c] /= div
        for r in range(n):
            if r == col:
                continue
            f = m[r][col]
            if abs(f) < 1e-14:
                continue
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    return [m[i][n] if abs(m[i][i]) > 1e-12 else 0.0 for i in range(n)]


class LinearModel(object):
    def __init__(self, dim, l2=3.0):
        self.dim = dim
        self.l2 = l2
        self.w = [0.0] * dim

    def fit(self, rows):
        d = self.dim
        a = [[0.0] * d for _ in range(d)]
        b = [0.0] * d
        for x, y, wt in rows:
            if len(x) != d:
                continue
            for i in range(d):
                xi = x[i] * wt
                if xi == 0.0:
                    continue
                b[i] += xi * y
                for j in range(d):
                    a[i][j] += xi * x[j]
        for i in range(d):
            a[i][i] += self.l2 if i else 0.15
        self.w = _solve(a, b)

    def predict(self, x):
        z = 0.0
        for wi, xi in zip(self.w, x):
            z += wi * xi
        return z


class LogisticModel(object):
    def __init__(self, dim, l2=1.5, prior=0.5):
        self.dim = dim
        self.l2 = l2
        self.w = [0.0] * dim
        self.w[0] = _logit(prior)

    def fit(self, rows):
        d = self.dim
        w = self.w[:]
        for _ in range(14):
            h = [[0.0] * d for _ in range(d)]
            g = [0.0] * d
            for i in range(d):
                h[i][i] = self.l2 if i else 0.05
                g[i] = -(self.l2 if i else 0.05) * w[i]
            for x, y, wt in rows:
                if len(x) != d:
                    continue
                z = 0.0
                for wi, xi in zip(w, x):
                    z += wi * xi
                p = _sigmoid(z)
                q = wt * max(p * (1.0 - p), 1e-5)
                r = wt * (y - p)
                for i in range(d):
                    xi = x[i]
                    if xi == 0.0:
                        continue
                    g[i] += r * xi
                    for j in range(d):
                        h[i][j] += q * xi * x[j]
            try:
                delta = _solve(h, g)
            except Exception:
                break
            scale = 1.0
            for v in delta:
                if abs(v) > 2.5:
                    scale = min(scale, 2.5 / abs(v))
            for i in range(d):
                w[i] += scale * delta[i]
            if max(abs(v) for v in delta) < 1e-5:
                break
        self.w = w

    def predict(self, x):
        z = 0.0
        for wi, xi in zip(self.w, x):
            z += wi * xi
        return _sigmoid(z)


def _onehot(value, values):
    return [1.0 if value == v else 0.0 for v in values]


def _map_values(obj, shoe):
    out = {}
    if not isinstance(obj, dict):
        return out
    raw = obj.get(shoe, {})
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        try:
            kk = int(k)
        except (TypeError, ValueError):
            continue
        if 36 <= kk <= 43:
            out[kk] = max(0, _int(v, 0))
    return out


def _total(obj, shoe):
    return sum(_map_values(obj, shoe).values())


def _prior_size_weights():
    return {36: 0.055, 37: 0.09, 38: 0.14, 39: 0.18,
            40: 0.18, 41: 0.14, 42: 0.10, 43: 0.055}


class State(object):
    def __init__(self):
        self.last_day = 0
        self.rounds = None
        self.actions = {}
        self.contexts = {}
        self.daily = {}
        self.fit_rows = []
        self.research_requests = []
        self.pending = {}
        self.research_totals = {}
        self.research_seen = set()
        self.exchange_size_cache = None
        self.exchange_rate_cache = None
        self.last_action = None
        self.last_observation_day = None
        self.size_cache = None
        self.share_cache = None


_STATE = State()


def _reset():
    global _STATE
    _STATE = State()


def _traits(ctx, seg):
    cache = ctx.setdefault("_cache", {})
    key = ("traits", seg)
    if key in cache:
        return cache[key]
    r = ctx.get("research_by", {}).get(seg, {})
    sample = _num(r.get("sample"), 0.0)
    if sample <= 0:
        result = (0.30, 0.30)
    else:
        result = (_clamp(_num(r.get("wide_foot")) / sample, 0.0, 1.0),
                  _clamp(_num(r.get("long_walk")) / sample, 0.0, 1.0))
    cache[key] = result
    return result


def _purpose(ctx, seg):
    cache = ctx.setdefault("_cache", {})
    key = ("purpose", seg)
    if key in cache:
        return cache[key]
    p = ctx.get("purpose", {}).get(seg, {})
    sample = _num(p.get("sample"), 0.0)
    if sample <= 0:
        result = {"fit": 1.0 / 3.0, "wear": 1.0 / 3.0,
                  "style": 1.0 / 3.0}
    else:
        result = {"fit": _clamp(_num(p.get("fit_questions")) / sample, 0.0, 1.0),
                  "wear": _clamp(_num(p.get("wear_questions")) / sample, 0.0, 1.0),
                  "style": _clamp(_num(p.get("style_questions")) / sample, 0.0, 1.0)}
    cache[key] = result
    return result


def _make_context(obs, state):
    ch = obs.get("channel") or {}
    market = obs.get("market") or {}
    disc = obs.get("discovery") or {}
    research = obs.get("research") or {}
    rby = research.get("by_segment") or {}
    if rby:
        report_key = (_int(research.get("available_day"), 0),
                      _int(research.get("field_day"), 0))
        if report_key not in _STATE.research_seen:
            for seg in SEGMENTS:
                src = rby.get(seg) or {}
                dst = _STATE.research_totals.setdefault(
                    seg, {"sample": 0.0, "wide_foot": 0.0, "long_walk": 0.0})
                dst["sample"] += max(0.0, _num(src.get("sample"), 0.0))
                dst["wide_foot"] += max(0.0, _num(src.get("wide_foot"), 0.0))
                dst["long_walk"] += max(0.0, _num(src.get("long_walk"), 0.0))
            _STATE.research_seen.add(report_key)
    merged_research = _STATE.research_totals if _STATE.research_totals else rby
    purpose = {}
    for seg in SEGMENTS:
        purpose[seg] = (ch.get("inquiry_purpose") or {}).get(seg, {}) or {}
    heat = {s: _num((market.get("segment_heat") or {}).get(s), 100.0) for s in SEGMENTS}
    intent = {s: _num((disc.get("intent_index") or {}).get(s), 100.0) for s in SEGMENTS}
    enquiries = {s: _num((ch.get("enquiries") or {}).get(s), 0.0) for s in SEGMENTS}
    cyc = obs.get("category_cycle") or {}
    ctx = {
        "day": _int(obs.get("day"), 0),
        "heat": heat,
        "intent": intent,
        "enquiries": enquiries,
        "purpose": purpose,
        "rival_offer": _num(market.get("rival_offer_yuan"), 0.0),
        "rival_focus": market.get("rival_focus", ""),
        "cycle": _num(cyc.get("index"), 100.0),
        "rating": _num(market.get("store_rating_x100"), 440.0),
        "late": bool(ch.get("late_handover", False)),
        "aftercare": _int(ch.get("aftercare_due"), 0),
        "permanent": _int(ch.get("permanent_slots"), 0),
        "temp": _int(ch.get("temp_slots"), 0),
        "tomorrow_pool": _int((ch.get("tomorrow_agency") or {}).get("pool_slots"), 0),
        "tomorrow_min": _int((ch.get("tomorrow_agency") or {}).get("min_yuan_per_slot"), 0),
        "floor": {s: _int((disc.get("floor_yuan") or {}).get(s), 0) for s in SEGMENTS},
        "wallet": _int(disc.get("wallet_fen"), 0),
        "stock": obs.get("stock") or {},
        "supply": obs.get("supply") or {},
        "season": obs.get("season") or {},
        "research_by": merged_research,
        "research_available": _int(research.get("available_day"), 0),
        "research_busy": bool(obs.get("research_busy", False)),
        "last_market": disc.get("last_market") or {},
        "entries_rate": 100.0,
        "_cache": {},
        "_recent": obs.get("recent") or {},
        "_stock_maps": {sh: _map_values(obs.get("stock") or {}, sh) for sh in SHOES},
        "_supply_maps": {sh: _map_values(obs.get("supply") or {}, sh) for sh in SHOES},
    }
    # A smoothed entry rate is useful for consultation and checkout capacity.
    vals = []
    for d in sorted(state.daily)[-7:]:
        v = state.daily[d].get("entries", 0)
        if v > 0:
            vals.append(float(v))
    if vals:
        ctx["entries_rate"] = (sum(vals) + 100.0) / (len(vals) + 1.0)
    return ctx


def _default_action(seg, ctx):
    p = _purpose(ctx, seg)
    wide, longwalk = _traits(ctx, seg)
    fit = _clamp(p["fit"] + 0.35 * wide, 0.0, 1.0)
    wear = _clamp(p["wear"] + 0.35 * longwalk, 0.0, 1.0)
    style = p["style"]
    page = max((("look", style), ("fit", fit), ("test", wear)), key=lambda z: z[1])[0]
    support = {"stand": 0.66, "walk": 0.34, "office": 0.45}.get(seg, 0.5)
    support = 0.75 * support + 0.25 * _clamp(0.5 + wide - longwalk, 0.0, 1.0)
    shoe = "support" if support >= 0.5 else "flex"
    guide = "consult" if fit > 0.42 else "chart" if fit > 0.20 else "none"
    return {"audience": seg, "shoe": shoe, "page": page, "guide": guide,
            "coupon_yuan": 10}


def _order_x(seg, action, ctx, visits):
    focus = 1.0 if action.get("audience") == seg else 0.0
    shoe = action.get("shoe", "flex")
    page = action.get("page", "look")
    guide = action.get("guide", "none")
    c = _num(action.get("coupon_yuan"), 0.0) / 100.0
    segv = _onehot(seg, SEGMENTS)
    shoev = _onehot(shoe, SHOES)
    pagev = _onehot(page, PAGES)
    guidev = _onehot(guide, GUIDES)
    x = [1.0]
    x += segv
    x += [focus]
    x += shoev + pagev + guidev
    x += [c, _num(ctx["heat"].get(seg), 100.0) / 100.0,
          _num(ctx["intent"].get(seg), 100.0) / 100.0,
          _num(ctx["enquiries"].get(seg), 0.0) / 100.0,
          _num(visits, 0.0) / 100.0,
          _num(ctx.get("rival_offer"), 0.0) / 100.0,
          _num(ctx.get("cycle"), 100.0) / 100.0,
          _num(ctx.get("day"), 1.0) / 42.0,
          (_num(ctx.get("rating"), 440.0) - 440.0) / 100.0]
    x += [focus * v for v in shoev]
    x += [focus * v for v in pagev]
    x += [focus * v for v in guidev[1:]]
    x += [focus * c]
    x += [sv * v for sv in segv for v in shoev]
    x += [sv * v for sv in segv for v in pagev]
    return x


ORDER_DIM = 1 + 3 + 1 + 2 + 3 + 3 + 9 + 2 + 3 + 2 + 1 + 6 + 9


def _ret_x(seg, shoe, page, guide, coupon, focus, ctx):
    segv = _onehot(seg, SEGMENTS)
    shoev = _onehot(shoe, SHOES)
    pagev = _onehot(page, PAGES)
    guidev = _onehot(guide, GUIDES)
    wide, longwalk = _traits(ctx, seg)
    x = [1.0] + segv + shoev + pagev + guidev
    x += [_num(coupon, 0.0) / 100.0, focus]
    x += [sv * v for sv in segv for v in shoev]
    x += [sv * v for sv in segv for v in pagev]
    x += [focus * v for v in guidev[1:]]
    x += [wide, longwalk]
    return x


RET_DIM = 1 + 3 + 2 + 3 + 3 + 2 + 6 + 9 + 2 + 2
PEX_DIM = RET_DIM + 5


def _pex_x(seg, shoe, page, guide, coupon, focus, ctx, proc_action, proc_ctx):
    x = _ret_x(seg, shoe, page, guide, coupon, focus, ctx)
    service = 1.0 if proc_action.get("service", "refund") == "exchange" else 0.0
    reserve = _num(proc_action.get("exchange_reserve_pct"), 50.0) / 100.0
    stock = float(_total(proc_ctx.get("stock", {}), shoe))
    x += [service, reserve, 1.0 if proc_ctx.get("late") else 0.0,
          stock / 100.0, _num(proc_ctx.get("aftercare"), 0.0) / 100.0]
    return x


def _heur_orders(seg, action, ctx, visits, conv):
    enq = _num(ctx["enquiries"].get(seg), 0.0)
    base = 1.5 + 0.20 * enq
    base *= _clamp(_num(ctx["heat"].get(seg), 100.0) / 100.0, 0.5, 1.8)
    base *= _clamp(_num(ctx["intent"].get(seg), 100.0) / 100.0, 0.5, 1.8)
    base *= _clamp(_num(ctx.get("cycle"), 100.0) / 100.0, 0.75, 1.25)
    base *= _clamp(1.0 + (_num(ctx.get("rating"), 440.0) - 440.0) / 1000.0,
                   0.90, 1.10)
    if action.get("audience") == seg:
        base *= 1.30
    wide, longwalk = _traits(ctx, seg)
    support = {"stand": 0.66, "walk": 0.34, "office": 0.45}.get(seg, 0.5)
    support = 0.75 * support + 0.25 * _clamp(0.5 + wide - longwalk, 0.0, 1.0)
    pref = support if action.get("shoe") == "support" else 1.0 - support
    base *= 0.86 + 0.28 * pref
    p = _purpose(ctx, seg)
    fit = _clamp(p["fit"] + 0.35 * wide, 0.0, 1.0)
    wear = _clamp(p["wear"] + 0.35 * longwalk, 0.0, 1.0)
    match = {"look": p["style"], "fit": fit, "test": wear}.get(action.get("page"), 0.33)
    base *= 0.80 + 0.42 * match
    guide = action.get("guide", "none")
    if guide == "consult":
        base *= 1.0 + 0.20 * fit
    elif guide == "chart":
        base *= 1.0 + 0.09 * fit
    c = _num(action.get("coupon_yuan"), 0.0)
    base *= 1.0 + 0.004 * c - 0.00008 * c * c
    rival = _num(ctx.get("rival_offer"), 0.0)
    if rival > c + 0.5:
        base *= 0.93
    elif rival > 0 and c >= rival:
        base *= 1.03
    # A rival promoting the same shoe makes that offer harder to convert.
    if ctx.get("rival_focus") in SHOES:
        base *= 0.96 if ctx.get("rival_focus") == action.get("shoe") else 1.02
    return max(0.05, base + _num(visits, 0.0) * conv)


def _prior_p0(seg, shoe, page, guide, ctx):
    p = 0.67
    if seg == "stand" and shoe == "support":
        p += 0.04
    if seg == "walk" and shoe == "flex":
        p += 0.04
    if page == "fit":
        p += 0.025
    if page == "test":
        p += 0.015
    if guide == "consult":
        p += 0.025
    elif guide == "chart":
        p += 0.01
    return _clamp(p, 0.45, 0.9)


def _order_value(shoe, coupon, p0, pex, p2, opportunity=None):
    price = max(0.0, PRICE.get(shoe, 299.0) - _num(coupon, 0.0))
    if opportunity is None:
        opportunity = 70.0 if shoe == "flex" else 95.0
    final_keep = _clamp(p0 + (1.0 - p0) * pex * p2, 0.0, 1.0)
    # Purchases are already committed.  The marginal cost of using a regular
    # unit is the clearance receipt forgone, not the full procurement cost.
    value = final_keep * (price * 0.95 - opportunity)
    value -= 8.5
    value -= (1.0 - p0) * 11.0
    value -= (1.0 - p0) * pex * 8.5
    value -= (1.0 - p0) * pex * (1.0 - p2) * 11.0
    value -= (1.0 - final_keep) * 0.10 * opportunity
    return value


def _record_receipt(state, obs, ctx):
    rec = obs.get("recent") or {}
    if not isinstance(rec, dict) or not rec:
        return
    rday = _int(rec.get("day"), _int(obs.get("day"), 1) - 1)
    if rday in state.daily:
        return
    lm = (obs.get("discovery") or {}).get("last_market") or {}
    action = state.actions.get(rday, {})
    old_ctx = state.contexts.get(rday, ctx)
    orders = {}
    raw_orders = lm.get("store_orders") or {}
    for seg in SEGMENTS:
        orders[seg] = _int(raw_orders.get(seg), 0)
    gross = _int(rec.get("gross_orders"), 0)
    if sum(orders.values()) <= 0 and gross > 0:
        enq = [max(0.0, _num(old_ctx["enquiries"].get(s), 0.0)) for s in SEGMENTS]
        tot = sum(enq) or 1.0
        left = gross
        for i, seg in enumerate(SEGMENTS):
            if i == len(SEGMENTS) - 1:
                orders[seg] = left
            else:
                orders[seg] = int(round(gross * enq[i] / tot))
                left -= orders[seg]
    brand = {s: _int((lm.get("brand") or {}).get(s), 0) for s in SEGMENTS}
    other = {s: _int((lm.get("other") or {}).get(s), 0) for s in SEGMENTS}
    pool = {s: _int((lm.get("pool") or {}).get(s), 0) for s in SEGMENTS}
    slots = rec.get("service_slots") or {}
    state.daily[rday] = {
        "day": rday,
        "action": action,
        "entries": _int(rec.get("store_entries"), 0),
        "gross": gross,
        "orders": orders,
        "brand": brand,
        "other": other,
        "pool": pool,
        "kept": _int(rec.get("kept"), 0),
        "refunds": _int(rec.get("refunds"), 0),
        "exchanges": _int(rec.get("exchanges"), 0),
        "reasons": rec.get("reasons") or {},
        "service_slots": slots,
        "agency_award": rec.get("agency_award") or {},
        "consultations": _int(rec.get("consultations"), 0),
        "return_restock": _int(rec.get("return_restock"), 0),
        "damaged": _int(rec.get("damaged"), 0),
    }
    # The supplier fee is the authoritative accepted quantity.
    pending = state.pending.get(rday)
    finance = rec.get("finance_fen") or {}
    if pending is not None and "expedite_fen" in finance:
        accepted = max(0, _int(finance.get("expedite_fen"), 0) // 650)
        pending["pairs"] = min(pending.get("pairs", 0), accepted)
    for row in rec.get("fittings") or []:
        if not isinstance(row, dict):
            continue
        item = dict(row)
        item["process_day"] = rday
        state.fit_rows.append(item)
    state.size_cache = None
    state.share_cache = None
    state.exchange_size_cache = None
    state.exchange_rate_cache = None


def _aggregate_rows(rows):
    """Collapse repeated weighted observations without changing their likelihood."""
    table = {}
    for x, y, wt in rows:
        if len(x) == 0 or wt <= 0:
            continue
        key = (tuple(round(v, 7) for v in x), float(y))
        table[key] = table.get(key, 0.0) + float(wt)
    return [(list(key[0]), key[1], wt) for key, wt in table.items()]


def _fit_models(state, current_ctx):
    # Conversion/order model.
    rows = []
    now = _int(current_ctx.get("day"), 1)
    for d in sorted(state.daily):
        rec = state.daily[d]
        action = rec.get("action") or {}
        ctx = state.contexts.get(d, current_ctx)
        age = max(0, now - d)
        wt = 0.93 ** age
        for seg in SEGMENTS:
            rows.append((_order_x(seg, action, ctx, rec["brand"].get(seg, 0)),
                         float(rec["orders"].get(seg, 0)), wt))
    # Weak pseudo observations anchor the scale before receipts arrive.
    for seg in SEGMENTS:
        for shoe in SHOES:
            for page in PAGES:
                a = _default_action(seg, current_ctx)
                a["shoe"], a["page"] = shoe, page
                target = _heur_orders(seg, a, current_ctx, 0, 0.08)
                rows.append((_order_x(seg, a, current_ctx, 0), target, 0.35))
    order_model = LinearModel(ORDER_DIM, 4.0)
    order_model.fit(rows)

    p0rows, pexrows, p2rows = [], [], []
    # Retention parameters are non-stationary over a six-week launch.  Recent
    # receipts are more relevant, and the cap guarantees bounded work even if
    # a market supplies an unexpectedly large number of fitting rows.
    fit_source = state.fit_rows[-12000:]
    for row in fit_source:
        oday = _int(row.get("order_day"), 0)
        seg = row.get("segment", "office")
        if seg not in SEGMENTS:
            continue
        shoe = row.get("shoe", "flex")
        if shoe not in SHOES:
            continue
        action = state.actions.get(oday, {})
        ctx = state.contexts.get(oday, current_ctx)
        page = action.get("page", "look")
        guide = action.get("guide", "none")
        coupon = action.get("coupon_yuan", 0)
        focus = 1.0 if action.get("audience") == seg else 0.0
        outcome = row.get("outcome", "")
        pairs = max(1.0, _num(row.get("pairs"), 1.0))
        age = max(0, now - oday)
        wt = pairs * (0.96 ** age)
        x = _ret_x(seg, shoe, page, guide, coupon, focus, ctx)
        if _int(row.get("attempt"), 0) == 0:
            p0rows.append((x, 1.0 if outcome == "kept" else 0.0, wt))
            if outcome != "kept":
                pday = _int(row.get("process_day"), oday + 6)
                pa = state.actions.get(pday, {})
                pc = state.contexts.get(pday, current_ctx)
                pexrows.append((_pex_x(seg, shoe, page, guide, coupon, focus,
                                       ctx, pa, pc),
                                1.0 if outcome == "exchanged" else 0.0, wt))
        else:
            if outcome in ("kept", "refunded"):
                p2rows.append((x, 1.0 if outcome == "kept" else 0.0, wt))
    # Priors are deliberately mild and cover the action space.
    for seg in SEGMENTS:
        for shoe in SHOES:
            for page in PAGES:
                for guide in GUIDES:
                    a = _default_action(seg, current_ctx)
                    focus = 1.0 if a.get("audience") == seg else 0.0
                    x = _ret_x(seg, shoe, page, guide, 0, focus, current_ctx)
                    p0rows.append((x, _prior_p0(seg, shoe, page, guide, current_ctx), 0.5))
                    pa = {"service": "exchange", "exchange_reserve_pct": 50}
                    pexrows.append((_pex_x(seg, shoe, page, guide, 0, focus,
                                           current_ctx, pa, current_ctx), 0.55, 0.5))
                    p2rows.append((x, 0.66, 0.5))
    # Fittings contain many repeated customer rows.  Aggregating identical
    # feature/label pairs is exact for the weighted log likelihood and keeps
    # late-season training comfortably inside the response-time budget.
    m0 = LogisticModel(RET_DIM, 1.6, 0.68)
    mx = LogisticModel(PEX_DIM, 1.6, 0.55)
    m2 = LogisticModel(RET_DIM, 1.6, 0.66)
    m0.fit(_aggregate_rows(p0rows))
    mx.fit(_aggregate_rows(pexrows))
    m2.fit(_aggregate_rows(p2rows))
    return order_model, m0, mx, m2


def _predict_retention(models, seg, shoe, action, ctx, proc_action, proc_ctx):
    _, m0, mx, m2 = models
    focus = 1.0 if action.get("audience") == seg else 0.0
    page = action.get("page", "look")
    guide = action.get("guide", "none")
    coupon = _num(action.get("coupon_yuan"), 0.0)
    cache = ctx.setdefault("_ret_cache", {})
    pstock = _total(proc_ctx.get("stock", {}), shoe)
    key = (seg, shoe, page, guide, coupon, focus,
           proc_action.get("service", "refund"),
           _num(proc_action.get("exchange_reserve_pct"), 50.0),
           bool(proc_ctx.get("late")), pstock,
           _num(proc_ctx.get("aftercare"), 0.0))
    hit = cache.get(key)
    if hit is not None:
        return hit
    x = _ret_x(seg, shoe, page, guide, coupon, focus, ctx)
    p0 = m0.predict(x)
    pex = mx.predict(_pex_x(seg, shoe, page, guide, coupon, focus, ctx,
                            proc_action, proc_ctx))
    p2 = m2.predict(x)
    result = (p0, pex, p2)
    cache[key] = result
    return result


def _size_weights(state, shoe):
    cache = getattr(state, "size_cache", None)
    if cache is not None and cache[0] == len(state.fit_rows):
        return cache[1].get(shoe, _prior_size_weights())
    result = {}
    for sh in SHOES:
        prior = _prior_size_weights()
        counts = {z: 0.0 for z in SIZES}
        for row in state.fit_rows:
            if _int(row.get("attempt"), 0) != 0 or row.get("shoe") != sh:
                continue
            size = _int(row.get("size"), 0)
            if size in counts:
                counts[size] += max(1.0, _num(row.get("pairs"), 1.0))
        n = sum(counts.values())
        if n <= 0:
            result[sh] = dict(prior)
        else:
            result[sh] = {z: (counts[z] + 4.0 * prior[z]) / (n + 4.0)
                          for z in SIZES}
    state.size_cache = (len(state.fit_rows), result)
    return result[shoe]


def _exchange_size_weights(state, shoe):
    cache = getattr(state, "exchange_size_cache", None)
    if cache is not None and cache[0] == len(state.fit_rows):
        return cache[1].get(shoe, _prior_size_weights())
    result = {}
    for sh in SHOES:
        prior = _prior_size_weights()
        counts = {z: 0.0 for z in SIZES}
        for row in state.fit_rows:
            if (_int(row.get("attempt"), 0) != 0 or row.get("shoe") != sh or
                    row.get("outcome") != "exchanged"):
                continue
            size = _int(row.get("sent_size"), 0)
            if size in counts:
                counts[size] += max(1.0, _num(row.get("pairs"), 1.0))
        n = sum(counts.values())
        if n <= 0:
            result[sh] = dict(prior)
        else:
            result[sh] = {z: (counts[z] + 6.0 * prior[z]) / (n + 6.0)
                          for z in SIZES}
    state.exchange_size_cache = (len(state.fit_rows), result)
    return result[shoe]


def _exchange_rate(state):
    cache = getattr(state, "exchange_rate_cache", None)
    if cache is not None and cache[0] == len(state.fit_rows):
        return cache[1]
    nonkept = 0.0
    exchanged = 0.0
    for row in state.fit_rows:
        if _int(row.get("attempt"), 0) != 0:
            continue
        outcome = row.get("outcome")
        if outcome == "kept":
            continue
        pairs = max(1.0, _num(row.get("pairs"), 1.0))
        nonkept += pairs
        if outcome == "exchanged":
            exchanged += pairs
    result = (exchanged + 2.0) / (nonkept + 4.0)
    state.exchange_rate_cache = (len(state.fit_rows), result)
    return result


def _shoe_share(state, shoe):
    cache = getattr(state, "share_cache", None)
    if cache is not None and cache[0] == len(state.fit_rows):
        return cache[1].get(shoe, 0.5)
    counts = {sh: 0.0 for sh in SHOES}
    for row in state.fit_rows:
        if _int(row.get("attempt"), 0) == 0 and row.get("shoe") in counts:
            counts[row["shoe"]] += max(1.0, _num(row.get("pairs"), 1.0))
    n = sum(counts.values())
    prior = {"flex": 0.55, "support": 0.45}
    result = {sh: (counts[sh] + 8.0 * prior[sh]) / (n + 8.0) for sh in SHOES}
    state.share_cache = (len(state.fit_rows), result)
    return result[shoe]


def _recent_rate(state):
    vals = [float(state.daily[d].get("gross", 0)) for d in sorted(state.daily)]
    vals = vals[-7:]
    return (sum(vals) + 8.0) / (len(vals) + 1.0)


def _season_map(ctx, key, shoe):
    return _map_values((ctx.get("season") or {}).get(key, {}), shoe)


def _pending_pairs(state, shoe, size, day, until):
    total = 0
    for item in state.pending.values():
        if item.get("shoe") == shoe and _int(item.get("size"), 0) == size:
            arrival = _int(item.get("arrival"), 999)
            if day < arrival <= until:
                total += max(0, _int(item.get("pairs"), 0))
    return total


def _stock_projection(state, ctx, shoe, size):
    day = _int(ctx.get("day"), 1)
    stock = (ctx.get("_stock_maps") or {}).get(shoe)
    if stock is None:
        stock = _map_values(ctx.get("stock", {}), shoe)
    committed = _season_map(ctx, "committed_regular", shoe).get(size, 0)
    future = committed / 5.0 * sum(1 for z in (8, 15, 22, 29, 36) if z > day)
    pending = _pending_pairs(state, shoe, size, day, 70)
    demand = (_recent_rate(state) * _shoe_share(state, shoe) *
              _size_weights(state, shoe).get(size, 0.0) * max(0, 49 - day))
    supply = stock.get(size, 0) + future + pending
    return supply - demand, demand


def _terminal_tradein(state, ctx, shoe, size):
    """Receipt for one additional unit if it remains unsold at clearance."""
    priority = _season_map(ctx, "tradein_fen", shoe).get(size, 0)
    excess = _season_map(ctx, "excess_tradein_fen", shoe).get(size, 0)
    capacity = _season_map(ctx, "tradein_capacity", shoe).get(size, 0)
    projected, _ = _stock_projection(state, ctx, shoe, size)
    return float(excess) if projected >= capacity else float(priority)


def _unit_tradein(state, ctx, shoe, size):
    """Shadow value of consuming an already committed regular-stock unit."""
    terminal = _terminal_tradein(state, ctx, shoe, size)
    projected, demand = _stock_projection(state, ctx, shoe, size)
    if demand <= 0:
        return terminal
    margin_fen = max(0.0, PRICE[shoe] * 0.95 - COST[shoe]) * 100.0
    scarce = max(terminal, 0.70 * margin_fen)
    # Smoothly move from clearance value to the margin of the future sale
    # that an early order would displace as stock cover approaches zero.
    cover = (projected + demand) / demand
    if cover >= 1.30:
        return terminal
    if cover <= 0.70:
        return scarce
    weight = (1.30 - cover) / 0.60
    return terminal + (scarce - terminal) * weight


def _opportunity_cost(state, ctx, shoe):
    cache = ctx.setdefault("_cache", {})
    key = ("opportunity", shoe)
    hit = cache.get(key)
    if hit is not None:
        return hit
    weights = _size_weights(state, shoe)
    result = sum(weights.get(z, 0.0) * _unit_tradein(state, ctx, shoe, z)
                 for z in SIZES) / 100.0
    cache[key] = result
    return result


def _stock_factor(state, shoe, expected_orders, ctx):
    cache = ctx.setdefault("_cache", {})
    # Quantising to 0.05 orders changes the score negligibly and makes the
    # hundreds of candidate evaluations share one inventory calculation.
    q = round(max(0.0, expected_orders) * 20.0) / 20.0
    key = ("stock_factor", shoe, q)
    hit = cache.get(key)
    if hit is not None:
        return hit
    stock = (ctx.get("_stock_maps") or {}).get(shoe)
    if stock is None:
        stock = _map_values(ctx.get("stock", {}), shoe)
    weights = _size_weights(state, shoe)
    exchange_weights = _exchange_size_weights(state, shoe)
    exchange_rate = _exchange_rate(state)
    if q <= 0:
        result = 1.0 if sum(stock.values()) > 0 else 0.0
    else:
        result = 0.0
        for size in SIZES:
            # Exchange shipments consume a second, different size.  Include a
            # modest target-size requirement so a nominally stocked shoe is
            # not selected when the likely replacement sizes are unavailable.
            need = q * weights.get(size, 0.0) * 1.25
            need += q * exchange_rate * exchange_weights.get(size, 0.0) * 1.10
            have = float(stock.get(size, 0))
            result += weights.get(size, 0.0) * (1.0 if need <= 0.01 else min(1.0, have / need))
        result = _clamp(result, 0.0, 1.0)
    cache[key] = result
    return result


def _smoothed_conversion(state):
    entries = 0.0
    orders = 0.0
    for d in sorted(state.daily)[-10:]:
        rec = state.daily[d]
        entries += max(0.0, float(rec.get("entries", 0)))
        orders += max(0.0, float(rec.get("gross", 0)))
    return (orders + 8.0) / (entries + 100.0)


def _previous_auction(state, seg):
    # Search by segment: rotating the promoted audience must not erase the
    # most informative auction result for this audience.
    for d in sorted(state.daily, reverse=True):
        rec = state.daily[d]
        action = rec.get("action") or {}
        if action.get("audience") != seg or _int(action.get("visit_bid_yuan"), 0) <= 0:
            continue
        return {"day": d, "action": action,
                "own": rec.get("brand", {}).get(seg, 0),
                "other": rec.get("other", {}).get(seg, 0),
                "pool": rec.get("pool", {}).get(seg, 0)}
    return None


def _estimate_visits(state, seg, ctx, bid, cap):
    floor = _int(ctx["floor"].get(seg), 0)
    if bid <= 0 or cap <= 0 or bid < floor:
        return 0
    last = ctx.get("last_market") or {}
    pool = _int((last.get("pool") or {}).get(seg), 0)
    other = _int((last.get("other") or {}).get(seg), 0)
    if pool <= 0:
        pool = max(20, int(_num(ctx["enquiries"].get(seg), 0) * 2.0))
    prev = _previous_auction(state, seg)
    if prev is not None:
        old_bid = _int(prev["action"].get("visit_bid_yuan"), 0)
        if prev["own"] > 0:
            if bid < old_bid:
                alloc = max(0, pool - other)
            elif prev["other"] <= 0:
                alloc = pool
            else:
                # Same bid should reproduce approximately the same share.
                alloc = max(prev["own"], min(pool, cap // max(1, bid)))
        else:
            # We lost last time and have raised the bid: assume a majority,
            # not certainty, because the rival bid itself is unobservable.
            alloc = int(pool * (0.80 if bid > old_bid else 0.0))
    else:
        alloc = pool if other <= 0 else max(pool - other, int(pool * 0.50))
    return max(0, min(int(alloc), cap // max(1, bid)))


def _paid_conversion(state, ctx, conv, models):
    """Shrink the regression's first-visit slope towards a conservative prior."""
    cache = ctx.setdefault("_cache", {})
    key = ("paid_conversion", len(state.daily), len(state.fit_rows))
    if key in cache:
        return cache[key]
    intents = [_clamp(_num(ctx["intent"].get(x), 100.0) / 100.0, 0.5, 1.8)
               for x in SEGMENTS]
    intent = sum(intents) / float(len(intents))
    prior = _clamp(conv * (0.80 + 0.40 * intent), 0.03, 0.25)
    result = prior
    if models:
        try:
            learned = models[0].w[17] / 100.0
            days = 0
            for rec in state.daily.values():
                if sum(_int(v, 0) for v in (rec.get("brand") or {}).values()) > 0:
                    days += 1
            learned = _clamp(learned, 0.0, 0.50)
            result = (days * learned + 8.0 * prior) / (days + 8.0)
        except (AttributeError, IndexError, TypeError):
            result = prior
    cache[key] = result
    return result


def _visit_plan(state, seg, ctx, order_value, conv, models=None):
    floor = _int(ctx["floor"].get(seg), 0)
    wallet_yuan = _int(ctx.get("wallet"), 0) // 100
    if wallet_yuan <= 0 or order_value <= 0:
        return 0, 0, 0
    paid_conv = _paid_conversion(state, ctx, conv, models)
    intent = _clamp(_num(ctx["intent"].get(seg), 100.0) / 100.0, 0.5, 1.8)
    value = paid_conv * order_value * (0.75 + 0.35 * intent)
    max_bid = value * 0.80
    if max_bid < 1.0 or floor + 1 > max_bid:
        return 0, 0, 0
    # Start below willingness-to-pay.  A lost auction is free, so the bid is
    # raised only after observing a loss; a win is retained rather than
    # immediately jumping to the full valuation.
    bid = max(floor + 1, int(round(max_bid * 0.65)))
    prev = _previous_auction(state, seg)
    if prev is not None:
        pbid = _int(prev["action"].get("visit_bid_yuan"), 0)
        if prev["own"] <= 0:
            bid = max(bid, pbid + max(1, int(math.ceil(0.15 * pbid))))
        else:
            bid = max(floor + 1, min(pbid, int(max_bid)))
    bid = int(min(bid, int(math.floor(max_bid))))
    if bid < floor + 1:
        return 0, 0, 0
    last = ctx.get("last_market") or {}
    pool = _int((last.get("pool") or {}).get(seg), 0)
    if pool <= 0:
        pool = max(20, int(_num(ctx["enquiries"].get(seg), 0) * 2.0))
    day = _int(ctx.get("day"), 1)
    remaining = max(1, 43 - day)
    pace = wallet_yuan * min(0.08, 1.6 / remaining)
    cap = int(min(wallet_yuan, max(bid, bid * pool * 1.15), max(bid, pace)))
    if cap < bid:
        return 0, 0, 0
    alloc = _estimate_visits(state, seg, ctx, bid, cap)
    return int(bid), int(cap), int(alloc)


def _exchange_need(obs, ctx):
    rec = obs.get("recent") or {}
    kept = _num(rec.get("kept"), 0.0)
    refunds = _num(rec.get("refunds"), 0.0)
    exchanges = _num(rec.get("exchanges"), 0.0)
    processed = kept + refunds + exchanges
    p_nonkeep = (refunds + exchanges + 2.0) / (processed + 8.0)
    reasons = rec.get("reasons") or {}
    size = _num(reasons.get("size"), 0.0)
    p_size = (size + 1.0) / (refunds + exchanges + 4.0)
    p_accept = (exchanges + 1.0) / (size + 2.0)
    expected = _num(ctx.get("aftercare"), 0.0) * p_nonkeep * p_size * p_accept
    stock = sum(_total(ctx.get("stock", {}), sh) for sh in SHOES)
    return max(0.0, min(expected, 0.8 * stock))


def _reserve_pct(obs, ctx):
    total = _int(ctx.get("permanent"), 0) + _int(ctx.get("temp"), 0)
    if total <= 0:
        return 0
    # On an early handover unused reserved capacity is explicitly transferable
    # to presales, so reserving all of it has essentially no opportunity cost.
    if not ctx.get("late"):
        return 100
    expected = _exchange_need(obs, ctx)
    slots = int(math.ceil(expected * 1.25 + (1.0 if expected > 0.2 else 0.0)))
    return int(_clamp(math.ceil(100.0 * slots / total), 0, 100))


def _presales_capacity(obs, ctx, reserve_pct):
    total = _int(ctx.get("permanent"), 0) + _int(ctx.get("temp"), 0)
    if total <= 0:
        return 0
    if ctx.get("late"):
        reserved = int(math.floor(total * reserve_pct / 100.0))
    else:
        # Exchanges are handled first.  Reserve a modest buffer in the
        # capacity forecast, while the action itself still reserves 100%.
        reserved = int(math.ceil(_exchange_need(obs, ctx) * 1.5 + 0.25))
    return max(0, total - reserved)


def _agency_plan(state, obs, ctx, action, order_value):
    pool = _int(ctx.get("tomorrow_pool"), 0)
    minimum = _int(ctx.get("tomorrow_min"), 0)
    if pool <= 0:
        return 0, 0
    rec = obs.get("recent") or {}
    slots = rec.get("service_slots") or {}
    if not slots:
        return 0, 0
    used = (_num(slots.get("exchange_slots")) + _num(slots.get("consult_slots")) +
            _num(slots.get("checkout_slots")))
    unused = _num(slots.get("unused_slots"))
    capacity = _num(slots.get("permanent_slots")) + _num(slots.get("temp_slots"))
    if capacity <= 0 or used <= 0:
        return 0, 0
    # A late handover can waste reserved slots; that is not evidence of a
    # presales bottleneck.  Otherwise unused capacity is the direct signal.
    if unused >= max(2.0, 0.12 * capacity):
        return 0, 0
    if ctx.get("late") and unused > 0:
        return 0, 0
    shortage = 1.0 - unused / max(1.0, capacity)
    request = int(math.ceil(capacity * (0.12 + 0.18 * shortage)))
    if action.get("guide") == "consult":
        request += 1
    request = int(min(pool, max(1, request), 10))
    max_bid = min(30.0, max(8.0, 0.18 * max(0.0, order_value)))
    if minimum > max_bid:
        return 0, 0
    bid = max(minimum + 1, int(round(max_bid * 0.50)))
    award = rec.get("agency_award") or {}
    if award:
        own = _int(award.get("own"), 0)
        rival = _int(award.get("rival"), 0)
        requested = _int(award.get("requested"), 0)
        if requested > 0 and own < requested and rival > 0:
            old = _int(award.get("paid_fen"), 0) // max(1, own) // 100
            previous = state.actions.get(_int(award.get("turn"), 0), {})
            old = max(old, _int(previous.get("agency_bid_yuan"), 0))
            bid = max(bid, old + 2)
    bid = min(bid, int(max_bid) + 1)
    if bid < minimum + 1:
        return 0, 0
    return request, int(bid)


def _future_regular(ctx, shoe, size, day):
    season = ctx.get("season") or {}
    committed = _map_values(season.get("committed_regular", {}), shoe)
    total = float(committed.get(size, 0))
    if total <= 0:
        return 0.0
    return total / 5.0


def _restock_plan(state, ctx, action, models):
    day = _int(ctx.get("day"), 1)
    arrival = day + 3
    if arrival > 49:
        return None
    total_rate = _recent_rate(state)
    best = None
    season = ctx.get("season") or {}
    for shoe in SHOES:
        share = _shoe_share(state, shoe)
        weights = _size_weights(state, shoe)
        exchange_weights = _exchange_size_weights(state, shoe)
        exchange_rate = _exchange_rate(state)
        stock = _map_values(ctx.get("stock", {}), shoe)
        supply = _map_values(ctx.get("supply", {}), shoe)
        cost = _num((season.get("standard_cost_fen") or {}).get(shoe), COST[shoe] * 100) / 100.0
        for size in SIZES:
            rate = total_rate * share * weights.get(size, 0.0)
            rate += total_rate * share * exchange_rate * exchange_weights.get(size, 0.0)
            if rate <= 0.01 or supply.get(size, 0) <= 0:
                continue
            future = 0.0
            for z in (8, 15, 22, 29, 36):
                if day < z <= arrival:
                    future += _season_map(ctx, "committed_regular", shoe).get(size, 0) / 5.0
            pending = _pending_pairs(state, shoe, size, day, arrival)
            available = stock.get(size, 0) + future + pending - rate * 3.0
            next_regular = min([z for z in (8, 15, 22, 29, 36) if z > arrival] or [49])
            cover = max(1.0, min(float(next_regular - arrival), 49.0 - arrival, 7.0))
            target = rate * cover * 1.15
            deficit = target - available
            if deficit < max(1.0, rate * 0.9):
                continue
            qty = min(int(supply.get(size, 0)), int(math.ceil(deficit)),
                      int(math.ceil(rate * 5.0)) + 1, 30)
            if qty < 1:
                continue
            seg = action.get("audience", "office")
            p0, pex, p2 = _predict_retention(models, seg, shoe, action, ctx, action, ctx)
            pkeep = _clamp(p0 + (1.0 - p0) * pex * p2, 0.0, 1.0)
            price = PRICE[shoe] - _num(action.get("coupon_yuan"), 0.0)
            trade = _terminal_tradein(state, ctx, shoe, size) / 100.0
            kept_value = price * 0.95 - cost - 6.5 - 8.5
            unsold_value = trade - cost - 6.5
            unit_ev = pkeep * kept_value + (1.0 - pkeep) * unsold_value - 12.0
            if unit_ev < 12.0:
                continue
            score = unit_ev * min(qty, deficit)
            if best is None or score > best[0]:
                best = (score, {"shoe": shoe, "size": int(size), "pairs": int(qty)})
    return best[1] if best is not None else None


def _presales_demand(state, ctx, audience):
    entries_rate = _num(ctx.get("entries_rate"), 100.0)
    consult_num, consult_den = 0.0, 0.0
    checkout_num, checkout_den = 0.0, 0.0
    for d in sorted(state.daily)[-10:]:
        rec = state.daily[d]
        entries = _num(rec.get("entries"), 0.0)
        if entries <= 0:
            continue
        slots = rec.get("service_slots") or {}
        checkout_num += _num(slots.get("checkout_slots"), 0.0)
        checkout_den += entries
        action = rec.get("action") or {}
        if action.get("guide") == "consult" and action.get("audience") == audience:
            consult_num += _num(rec.get("consultations"), 0.0)
            consult_den += entries
    checkout_rate = (checkout_num + 2.0) / (checkout_den + 40.0)
    if consult_den > 0:
        consult_rate = (consult_num + 1.0) / (consult_den + 20.0)
    else:
        consult_rate = 0.20 * _purpose(ctx, audience)["fit"]
    return entries_rate * _clamp(consult_rate, 0.0, 0.60), \
        entries_rate * _clamp(checkout_rate, 0.0, 0.30)


def _candidate_coupons(ctx):
    rival = int(_clamp(_num(ctx.get("rival_offer"), 0.0), 0, 299))
    vals = {0, 10, 20, 30}
    if rival <= 100:
        vals.add(rival)
        vals.add(rival + 5)
    return sorted(v for v in vals if 0 <= v <= 100)


def _evaluate(state, models, ctx, action, visits, conv, reserve_pct):
    order_model, _, _, _ = models
    total_orders = 0.0
    total_value = 0.0
    main = action.get("shoe", "flex")
    page = action.get("page", "look")
    guide = action.get("guide", "none")
    coupon = _num(action.get("coupon_yuan"), 0.0)
    audience = action.get("audience", "office")
    base_share = _shoe_share(state, main)
    focus_share = _clamp(base_share * 1.5 / (base_share * 1.5 + (1.0 - base_share) * 0.75), 0.05, 0.95)
    n = len(state.daily)
    blend = min(0.82, n / (n + 9.0))
    cache = ctx.setdefault("_cache", {})
    orders_by_segment = {}
    demand_by_shoe = {shoe: 0.0 for shoe in SHOES}
    for seg in SEGMENTS:
        v = visits if seg == audience else 0
        okey = ("orders", seg, audience, main, page, guide, coupon, v)
        orders = cache.get(okey)
        if orders is None:
            heur = _heur_orders(seg, action, ctx, v, conv)
            model = max(0.0, order_model.predict(_order_x(seg, action, ctx, v)))
            orders = (1.0 - blend) * heur + blend * model
            cache[okey] = orders
        orders_by_segment[seg] = orders
        for shoe in SHOES:
            share = focus_share if shoe == main else 1.0 - focus_share
            demand_by_shoe[shoe] += orders * share
    # Stock is shared by all customer groups.  Apply one availability factor
    # to aggregate demand instead of counting the same units once per group.
    factor_by_shoe = {shoe: _stock_factor(state, shoe, demand_by_shoe[shoe], ctx)
                      for shoe in SHOES}
    for seg in SEGMENTS:
        orders = orders_by_segment[seg]
        for shoe in SHOES:
            share = focus_share if shoe == main else 1.0 - focus_share
            expected = orders * share
            factor = factor_by_shoe[shoe]
            p0, pex, p2 = _predict_retention(models, seg, shoe, action, ctx, action, ctx)
            opp = _opportunity_cost(state, ctx, shoe)
            value = _order_value(shoe, coupon, p0, pex, p2, opp)
            total_orders += expected * factor
            total_value += expected * factor * value
    # Consultation consumes scarce service capacity and has a direct fee.
    if guide == "consult":
        available = float(_presales_capacity(ctx.get("_recent", {}), ctx, reserve_pct))
        need, checkout = _presales_demand(state, ctx, audience)
        available = max(0.0, available - checkout)
        if need > 0:
            total_value *= _clamp(available / need, 0.0, 1.0)
        total_value -= 7.0 * min(need, max(0.0, available))
    return total_value, total_orders


def _choose_action(state, obs, ctx, models):
    overall_conv = _smoothed_conversion(state)
    conv = _paid_conversion(state, ctx, overall_conv, models)
    reserve_pct = _reserve_pct(obs, ctx)
    coupons = _candidate_coupons(ctx)
    best = None
    counts = state.actions.get("__counts__", {})
    for aud in SEGMENTS:
        for shoe in SHOES:
            for page in PAGES:
                for guide in GUIDES:
                    for coupon in coupons:
                        action = {"audience": aud, "shoe": shoe, "page": page,
                                  "guide": guide, "coupon_yuan": int(coupon),
                                  "service": "exchange",
                                  "exchange_reserve_pct": int(reserve_pct)}
                        p0, pex, p2 = _predict_retention(models, aud, shoe, action, ctx,
                                                           action, ctx)
                        ov = _order_value(shoe, coupon, p0, pex, p2,
                                          _opportunity_cost(state, ctx, shoe))
                        bid, cap, alloc = _visit_plan(state, aud, ctx, ov, overall_conv, models)
                        action["visit_bid_yuan"] = int(bid)
                        action["visit_cap_yuan"] = int(cap)
                        score, orders = _evaluate(state, models, ctx, action, alloc,
                                                   conv, reserve_pct)
                        score -= float(alloc) * float(bid)
                        if bid > 0:
                            plain = dict(action)
                            plain["visit_bid_yuan"], plain["visit_cap_yuan"] = 0, 0
                            plain_score, plain_orders = _evaluate(state, models, ctx, plain,
                                                                  0, conv, reserve_pct)
                            if plain_score >= score:
                                action, score, orders = plain, plain_score, plain_orders
                        key = (aud, shoe, page, guide)
                        count = counts.get(key, 0)
                        if _int(ctx.get("day"), 1) <= 30 and score > 0:
                            score *= 1.0 + 0.03 / math.sqrt(1.0 + count)
                        if best is None or score > best[0]:
                            best = (score, action, orders)
    if best is None:
        return _default_action("office", ctx), 0.0
    return best[1], best[2]


def _research_wanted(state, ctx):
    if ctx.get("research_busy"):
        return False
    day = _int(ctx.get("day"), 1)
    if not state.research_requests:
        return True
    return day - max(state.research_requests) >= 14 and day <= 29


def _decide_impl(observation):
    """Return one JSON-serialisable action for the current opening."""
    global _STATE
    if not isinstance(observation, dict):
        return {}
    day = _int(observation.get("day"), 0)
    rounds = _int(observation.get("rounds"), 42)
    if _STATE.rounds is not None and rounds != _STATE.rounds:
        _reset()
    if _STATE.last_day and day < _STATE.last_day:
        _reset()
    _STATE.rounds = rounds
    if day <= 0:
        return {}
    if _STATE.last_observation_day == day and _STATE.last_action is not None:
        return dict(_STATE.last_action)
    # Arrivals are already included in today's stock.
    for key in list(_STATE.pending):
        if _int(_STATE.pending[key].get("arrival"), 999) <= day:
            _STATE.pending.pop(key, None)
    ctx = _make_context(observation, _STATE)
    _STATE.contexts[day] = ctx
    _record_receipt(_STATE, observation, ctx)
    models = _fit_models(_STATE, ctx)
    action, _ = _choose_action(_STATE, observation, ctx, models)
    action["research"] = bool(_research_wanted(_STATE, ctx))
    if action["research"]:
        _STATE.research_requests.append(day)
    restock = _restock_plan(_STATE, ctx, action, models)
    if restock is not None:
        action["restock"] = restock
        _STATE.pending[day] = {"shoe": restock["shoe"], "size": restock["size"],
                               "pairs": restock["pairs"], "arrival": day + 3}
    p0, pex, p2 = _predict_retention(models, action.get("audience", "office"),
                                       action.get("shoe", "flex"), action, ctx,
                                       action, ctx)
    ov = _order_value(action.get("shoe", "flex"), action.get("coupon_yuan", 0),
                      p0, pex, p2,
                      _opportunity_cost(_STATE, ctx, action.get("shoe", "flex")))
    slots, bid = _agency_plan(_STATE, observation, ctx, action, ov)
    action["agency_slots"] = int(slots)
    action["agency_bid_yuan"] = int(bid)
    # Final defensive normalisation: the controller rejects malformed values.
    action["coupon_yuan"] = int(_clamp(_int(action.get("coupon_yuan"), 0), 0, 299))
    action["exchange_reserve_pct"] = int(_clamp(_int(action.get("exchange_reserve_pct"), 50), 0, 100))
    action["agency_slots"] = max(0, _int(action.get("agency_slots"), 0))
    action["agency_bid_yuan"] = max(0, _int(action.get("agency_bid_yuan"), 0))
    action["visit_bid_yuan"] = max(0, _int(action.get("visit_bid_yuan"), 0))
    action["visit_cap_yuan"] = max(0, _int(action.get("visit_cap_yuan"), 0))
    if action.get("restock") is not None:
        r = action["restock"]
        if (r.get("shoe") not in SHOES or _int(r.get("size"), 0) not in SIZES or
                _int(r.get("pairs"), 0) < 1):
            action.pop("restock", None)
            _STATE.pending.pop(day, None)
    _STATE.actions[day] = dict(action)
    counts = _STATE.actions.setdefault("__counts__", {})
    key = (action.get("audience"), action.get("shoe"), action.get("page"), action.get("guide"))
    counts[key] = counts.get(key, 0) + 1
    _STATE.last_day = day
    _STATE.last_observation_day = day
    _STATE.last_action = dict(action)
    return dict(action)




def decide(observation):
    """Safe public entry point used by the runner."""
    try:
        return _decide_impl(observation)
    except Exception:
        # The empty action is explicitly valid and avoids overspending or an
        # invalid record.  State is intentionally left untouched so the next
        # opening can continue from the last consistent receipt.
        return {}
