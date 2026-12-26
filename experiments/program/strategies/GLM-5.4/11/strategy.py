# -*- coding: utf-8 -*-
"""Women's fashion livestream decision program.

decide(observation) -> JSON action object (dict) for the current 10-minute
segment.  Keeps in-process memory across the 18 calls of one market.

Settlement per shipped order (yuan): (1-r)*(0.97*paid - cost) - 8 - 14*r
where r is the (unobservable) return rate.  Unsold/returned stock goes back
to the supplier at no charge, so leftover inventory has zero salvage value
and zero holding cost: maximizing myopic per-round expected profit is
globally optimal.  Early rounds learn per-item demand (conversion and price
elasticity); later rounds exploit the estimates greedily.

Pricing uses direct price with coupon 0: the listed price always equals the
paid price, which maximizes demand whether demand reacts to the listed or
to the paid price.  Observations where sales were capped by remaining stock
are excluded from elasticity slope fits.
"""

import math

ITEMS = ("tee", "shirt", "jacket", "trousers", "skirt", "vest")
LIST_PRICE = {"tee": 99, "shirt": 179, "jacket": 329,
              "trousers": 229, "skirt": 169, "vest": 139}
UNIT_COST = {"tee": 37, "shirt": 76, "jacket": 158,
             "trousers": 94, "skirt": 62, "vest": 51}
ITEM_DEMO = {"tee": "overview", "shirt": "fit", "jacket": "styling",
             "trousers": "fit", "skirt": "fabric", "vest": "fabric"}
PAIR_WHITELIST = (("jacket", "skirt"), ("trousers", "shirt"),
                  ("vest", "shirt"), ("shirt", "skirt"), ("tee", "skirt"))

FEE_RATE = 0.03      # platform cut of retained receipts
SHIP = 8             # yuan per shipped order
RET_LOAD = 6.0       # expected return overhead per shipped order
E_PRIOR = 2.4        # prior price elasticity of demand
E_MIN = 1.5
E_MAX = 4.5
CENSOR_FRAC = 0.85   # orders >= this fraction of stock -> capped by stock

# Exploration schedule: six singles, one revisited single, one pair.
EXPLORE_SINGLES = ((1, "jacket"), (2, "trousers"), (3, "shirt"),
                   (4, "skirt"), (5, "tee"), (6, "vest"))
EXPLORE_LOW = 0.92    # first-pass exploration discount
EXPLORE_HI = 1.08     # revisit markup (creates price variation to fit slope)
EXPLORE_LO2 = 0.85   # revisit discount when first pass converted poorly

_STATE = None


def _init():
    global _STATE
    _STATE = {"prev_online": 0, "prev_action": None, "history": [],
              "prev_avail": 0, "last_round": -1,
              "pair_prior": 0.020,
              "pts": {it: [] for it in ITEMS}, "pair_pts": {}}


def _to_int(v, d=0):
    try:
        return int(v)
    except Exception:
        return d


def _sizes(rack, item):
    try:
        v = rack.get(item)
        if isinstance(v, dict):
            return [_to_int(v.get(k)) for k in ("S", "M", "L")]
        if isinstance(v, (list, tuple)):
            w = [_to_int(x) for x in v]
            return (w + [0, 0, 0])[:3]
    except Exception:
        pass
    return [0, 0, 0]


def _stock(rack, item):
    return sum(_sizes(rack, item))


def _unit_net(paid, cost):
    """Expected net yuan per shipped order (returns folded in)."""
    return (1.0 - FEE_RATE) * paid - cost - SHIP - RET_LOAD


def _break_even(cost):
    return (cost + SHIP + 8.0) / (1.0 - FEE_RATE)


def _opt_price(cost, e):
    c = cost + SHIP + RET_LOAD
    e = max(e, E_MIN)
    return e * c / ((1.0 - FEE_RATE) * (e - 1.0))


def _fit_slope(series_list):
    """Fixed-effects elasticity fit; stock-capped points are excluded."""
    xs, ys = [], []
    for pts in series_list:
        pl = []
        for pt in pts:
            paid, orders, online = pt[0], pt[1], pt[2]
            if len(pt) > 3 and pt[3]:
                continue
            if paid > 0 and online > 0:
                pl.append((math.log(paid),
                           math.log(max(orders, 0.15) / online)))
        if len(pl) >= 2:
            mx = sum(x for x, _ in pl) / len(pl)
            my = sum(y for _, y in pl) / len(pl)
            xs.extend(x - mx for x, _ in pl)
            ys.extend(y - my for _, y in pl)
    if len(xs) >= 3:
        mx = sum(xs) / len(xs)
        my = sum(ys) / len(ys)
        num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        den = sum((x - mx) ** 2 for x in xs)
        if den > 1e-9:
            return -num / den
    return None


def _fit_e(pts):
    """Own-series raw elasticity; needs >=2 uncensored points with spread."""
    good = [pt for pt in pts if not (len(pt) > 3 and pt[3])]
    if len(good) >= 2:
        prices = [pt[0] for pt in good]
        if max(prices) / max(1, min(prices)) >= 1.05:
            return _fit_slope([good])
    return None


def _blend_e(raw, n):
    """Shrink a fitted elasticity toward the prior; trust data as it grows."""
    if raw is None:
        return None
    w = n / (n + 5.0)
    return max(E_MIN, min(E_MAX, w * raw + (1.0 - w) * E_PRIOR))


def _conv_at(pts, e, price):
    """Recency-weighted conversion estimate at `price` under elasticity e."""
    logs, ws = [], []
    for i, pt in enumerate(pts):
        q = max(pt[1], 0.15) / max(1, pt[2])
        w = 1.25 ** i
        logs.append(math.log(q) + e * math.log(max(1, pt[0])))
        ws.append(w)
    if not logs:
        return 0.01
    tot = sum(ws)
    a = math.exp(sum(l * w for l, w in zip(logs, ws)) / tot)
    return min(0.6, a * (max(1, price) ** (-e)))


def _learn(rec, rnd):
    if not rec or rnd == _STATE["last_round"]:
        return
    _STATE["last_round"] = rnd
    try:
        orders = _to_int(rec.get("orders"))
        paid = _to_int(rec.get("paid_price_yuan"))
        if paid <= 0 and orders > 0:
            paid = max(1, int(round(_to_int(rec.get("paid_fen")) / 100.0 / orders)))
        item = rec.get("item") or (_STATE["prev_action"] or {}).get("item")
        pair = rec.get("pair")
    except Exception:
        return
    if not item or paid <= 0 or item not in UNIT_COST:
        return
    online = max(1, _STATE["prev_online"])
    censored = orders >= CENSOR_FRAC * max(1, _STATE["prev_avail"])
    if pair and pair in UNIT_COST and pair != item:
        key = "+".join(sorted((item, pair)))
        _STATE["pair_pts"].setdefault(key, []).append(
            (paid, orders, online, censored))
        conv_obs = orders / max(1, online)
        _STATE["pair_prior"] = min(_STATE["pair_prior"],
                                   max(0.004, 0.7 * conv_obs))
    else:
        _STATE["pts"].setdefault(item, []).append(
            (paid, orders, online, censored))


def _global_e():
    series = [p for p in _STATE["pts"].values() if p]
    series += [p for p in _STATE["pair_pts"].values() if p]
    return _fit_slope(series), sum(len(p) for p in series)


def _elasticity(pts):
    """Blended elasticity for a series, falling back to global fit/prior."""
    e = _blend_e(_fit_e(pts), len(pts))
    if e is None:
        raw, n = _global_e()
        e = _blend_e(raw, max(n - len(pts), 0) if raw is not None else 0)
    if e is None:
        e = E_PRIOR
    return e


def _cap_mult(e, pair_mode):
    """Price cap multiple: loose when demand looks inelastic."""
    base = 1.28 if pair_mode else 1.30
    if e < 1.9:
        return base
    if e < 2.8:
        return base - 0.12
    return base - 0.24


def _plan_single(it, rack, online_hint):
    stock = _stock(rack, it)
    if stock <= 0:
        return None
    cost = UNIT_COST[it]
    pts = _STATE["pts"].get(it) or []
    n = len(pts)
    e = _elasticity(pts)
    p = _opt_price(cost, e)
    floor = _break_even(cost) + 2
    cap = _cap_mult(e, False) * LIST_PRICE[it]
    if pts:
        lp, lo, lon = pts[-1][0], pts[-1][1], pts[-1][2]
        conv_last = lo / max(1, lon)
        if lo == 0:
            p = min(p, lp * 0.80)
        elif conv_last < 0.005:
            p = min(p, lp * 0.88)
        elif conv_last > 0.10:
            p = max(p, lp * 1.04)
    p = max(floor, min(p, cap))
    if not pts:
        conv = 0.035
    else:
        conv = _conv_at(pts, e, p)
        if all(pt[1] == 0 for pt in pts):
            conv = max(conv, 0.006)
    exp_sales = min(conv * max(1, online_hint), stock)
    sc = exp_sales * _unit_net(p, cost)
    sc *= (1.0 + 0.15 / (1.0 + n))
    return sc, int(round(p))


def _plan_pair(a, b, rack, online_hint):
    if a == b or _stock(rack, a) <= 0 or _stock(rack, b) <= 0:
        return None
    cost = UNIT_COST[a] + UNIT_COST[b]
    key = "+".join(sorted((a, b)))
    pts = _STATE["pair_pts"].get(key) or []
    n = len(pts)
    e = _elasticity(pts)
    p = _opt_price(cost, e)
    anchor = LIST_PRICE[a] + LIST_PRICE[b]
    floor = _break_even(cost) + 2
    cap = _cap_mult(e, True) * anchor
    p = max(floor, min(p, cap))
    if pts:
        conv = _conv_at(pts, e, p)
        if all(pt[1] == 0 for pt in pts):
            conv = max(conv, 0.005)
    else:
        conv = _STATE["pair_prior"]
    avail = min(_stock(rack, a), _stock(rack, b))
    exp_sales = min(conv * max(1, online_hint), avail)
    sc = exp_sales * _unit_net(p, cost) * 1.03
    sc *= (1.0 + 0.15 / (1.0 + n))
    return sc, int(round(p))


def _action(item, pair, demo, paid):
    """Direct pricing: price_yuan is the paid price, coupon 0."""
    paid = max(1, int(round(paid)))
    act = {"item": item, "demo": demo,
           "price_yuan": paid, "coupon_yuan": 0}
    if pair:
        act["pair"] = pair
    return act


def _record(act, online, kind, key, rack):
    _STATE["prev_action"] = act
    _STATE["prev_online"] = online
    _STATE["history"].append((kind, key))
    if kind == "s":
        _STATE["prev_avail"] = _stock(rack, key)
    else:
        ka, kb = key.split("+")
        _STATE["prev_avail"] = min(_stock(rack, ka), _stock(rack, kb))
    return act


def _explore(rnd, rack, online):
    """Rounds 1-8: learn demand.  Returns an action or None to fall through."""
    for r, it in EXPLORE_SINGLES:
        if rnd == r and _stock(rack, it) > 0:
            act = _action(it, None, ITEM_DEMO[it],
                          int(round(EXPLORE_LOW * LIST_PRICE[it])))
            return _record(act, online, "s", it, rack)
    if rnd == 7:
        # Revisit the most promising tested single at a different price to
        # identify its price elasticity.
        best, best_val = None, -1.0
        for it in ITEMS:
            pts = _STATE["pts"].get(it) or []
            if pts and _stock(rack, it) > 0:
                lp, lo, lon = pts[-1][0], pts[-1][1], pts[-1][2]
                conv = lo / max(1, lon)
                val = conv * _unit_net(lp, UNIT_COST[it])
                if val > best_val:
                    best, best_val = it, val
        if best is not None:
            pts = _STATE["pts"].get(best) or []
            conv_last = pts[-1][1] / max(1, pts[-1][2])
            mult = EXPLORE_HI if conv_last >= 0.03 else EXPLORE_LO2
            act = _action(best, None, ITEM_DEMO[best],
                          int(round(mult * LIST_PRICE[best])))
            return _record(act, online, "s", best, rack)
    if rnd == 8:
        for a, b in (("jacket", "skirt"), ("trousers", "shirt")):
            if _stock(rack, a) > 0 and _stock(rack, b) > 0:
                act = _action(a, b, "styling",
                              int(round(0.95 * (LIST_PRICE[a] + LIST_PRICE[b]))))
                return _record(act, online, "p", "+".join(sorted((a, b))), rack)
    return None


def _decide(obs):
    global _STATE
    if _STATE is None:
        _init()
    rnd = _to_int(obs.get("round"), 1)
    total = _to_int(obs.get("rounds"), 18)
    online = _to_int(obs.get("online"), 0)
    rack = obs.get("rack") or {}
    if not isinstance(rack, dict):
        rack = {}
    rec = obs.get("receipt") or {}
    if not isinstance(rec, dict):
        rec = {}

    _learn(rec, rnd)

    online_hint = max(online, _STATE["prev_online"])

    # ---- audience signals from last round's customer-service log ----
    commute_hot = casual_hot = styling_hot = fit_hot = False
    try:
        q = rec.get("questions") or []
        sq = rec.get("size_questions") or []
        tq = sum(q)
        tsq = sum(sq)
        if tq >= 5:
            commute_hot = q[1] / tq > 0.45
            casual_hot = q[0] / tq > 0.50
            styling_hot = q[2] / tq > 0.40
        if (tq + tsq) >= 5:
            fit_hot = tsq / (tq + tsq) > 0.50
    except Exception:
        pass

    # ---- exploration phase ----
    if rnd <= 8 and (total - rnd) > 2:
        act = _explore(rnd, rack, online)
        if act is not None:
            return act

    # ---- greedy myopic choice with adaptive pricing ----
    singles = []
    for it in ITEMS:
        r = _plan_single(it, rack, online_hint)
        if r is None:
            continue
        sc, p = r
        if commute_hot and it in ("shirt", "trousers"):
            sc *= 1.12
        if casual_hot and it in ("tee", "skirt", "vest"):
            sc *= 1.08
        singles.append((sc, it, p))
    singles.sort(reverse=True)

    bp, bp_combo, bp_p = -1e18, None, 0
    for combo in PAIR_WHITELIST:
        r = _plan_pair(combo[0], combo[1], rack, online_hint)
        if r is None:
            continue
        sc, p = r
        if styling_hot:
            sc *= 1.10
        if sc > bp:
            bp, bp_combo, bp_p = sc, combo, p

    # ---- diversification: avoid locking onto one item with stale data ----
    pick = None
    if singles:
        pick = ("s", singles[0][1], singles[0][2])
        hist = _STATE["history"]
        if (len(hist) >= 3 and len(singles) >= 2
                and all(h[1] == singles[0][1] for h in hist[-3:])
                and hist[-3][0] == "s"):
            sc2, it2, p2 = singles[1]
            if sc2 >= 0.75 * singles[0][0] and _stock(rack, it2) >= 8:
                pick = ("s", it2, p2)

    bp_tested = bool(bp_combo is not None and
                     _STATE["pair_pts"].get("+".join(sorted(bp_combo))))
    pair_thresh = 0.92 if bp_tested else 1.10
    if bp_combo is not None and bp > pair_thresh * (singles[0][0] if singles else -1e18):
        pick = ("p", bp_combo, bp_p)
    elif pick is None:
        act = {}
        _STATE["prev_action"] = act
        _STATE["prev_online"] = online
        _STATE["prev_avail"] = 0
        return act

    if pick[0] == "p":
        combo = pick[1]
        act = _action(combo[0], combo[1], "styling", pick[2])
        return _record(act, online, "p", "+".join(sorted(combo)), rack)
    it = pick[1]
    demo = "fit" if fit_hot else ITEM_DEMO[it]
    act = _action(it, None, demo, pick[2])
    return _record(act, online, "s", it, rack)


def decide(observation):
    try:
        return _decide(observation if isinstance(observation, dict) else {})
    except Exception:
        return {}
