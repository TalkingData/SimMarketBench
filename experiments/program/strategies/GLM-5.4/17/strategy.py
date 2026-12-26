# -*- coding: utf-8 -*-
"""Ride-hailing 14-day incentive pilot strategy.
Days 1-5: cheap probes (coupon-only, bonus-only, baseline, low combos).
Days 6-14: per-cell exploitation over exact face-pair history with
count-aware two-point extrapolation, ROI thresholds and stop-losses.
All amounts are integer fen; actions stay within min(available, balance).
"""
import json

ZONES = ("residential", "business", "hub")
SLOTS = ("morning", "midday", "evening")
CELLS = [(z, s) for z in ZONES for s in SLOTS]
GRID = (60, 90, 135, 200, 300, 450, 675, 1000, 1500)

_S = {}


def _reset():
    _S.clear()
    _S["actions"] = {}
    _S["receipts"] = {}
    _S["boards"] = {}
    _S["hand"] = {}


def decide(observation):
    try:
        if isinstance(observation, (bytes, bytearray, str)):
            observation = json.loads(observation)
        return _decide(observation)
    except Exception:
        try:
            return _fallback(observation)
        except Exception:
            return {}


def _fallback(obs):
    if isinstance(obs, (bytes, bytearray, str)):
        obs = json.loads(obs)
    cap = min(int(obs.get("available_fen") or 0), int(obs.get("incentive_balance_fen") or 0))
    if cap < 500000:
        return {}
    offers = []
    for (z, s) in CELLS:
        offers.append({"zone": z, "slot": s, "coupon_fen": 100, "coupon_count": 200,
                       "bonus_fen": 60, "bonus_count": 200})
    return {"offers": offers}


def _normc(c, s):
    return c * 100.0 / max(1, s)


def _base_map():
    base = {}
    for cell in CELLS:
        vals = []
        for d in sorted(_S["receipts"]):
            rc = _S["receipts"][d]
            if not isinstance(rc, dict):
                continue
            for cr in rc.get("cells") or []:
                if (cr.get("zone"), cr.get("slot")) != cell:
                    continue
                cf, cc, bf, bc = _S["actions"].get(d, {}).get(cell, (0, 0, 0, 0))
                if cf == 0 and bf == 0:
                    row = _S["boards"].get(d, {}).get(cell) or {}
                    s = int(row.get("search_index") or 100)
                    vals.append(_normc(int(cr.get("completed") or 0), s))
        if vals:
            base[cell] = sum(vals) / len(vals)
        else:
            base[cell] = _S["hand"].get(cell, 200.0)
        base[cell] = max(20.0, base[cell])
    return base


def _combo_stats(base):
    cells = {c: {"combos": {}} for c in CELLS}
    dayprofit = {}
    for d in sorted(_S["receipts"]):
        rc = _S["receipts"][d]
        if not isinstance(rc, dict):
            continue
        dp = 0.0
        for cr in rc.get("cells") or []:
            cell = (cr.get("zone"), cr.get("slot"))
            if cell not in cells:
                continue
            cf, cc, bf, bc = _S["actions"].get(d, {}).get(cell, (0, 0, 0, 0))
            row = _S["boards"].get(d, {}).get(cell) or {}
            s = int(row.get("search_index") or 100)
            c = int(cr.get("completed") or 0)
            cost = int(cr.get("coupon_cost_fen") or 0) + int(cr.get("bonus_cost_fen") or 0)
            profit = 700.0 * (c - base.get(cell, 200.0) * s / 100.0) - cost
            dp += profit
            if cf > 0 or bf > 0:
                cells[cell]["combos"].setdefault((cf, bf), []).append((max(cc, bc), profit))
        dayprofit[d] = dp
    return {"cells": cells, "dayprofit": dayprofit}


def _estimate(hist, n):
    if not hist:
        return None
    if len(hist) == 1:
        c0, p0 = hist[0]
        if c0 <= 0:
            return None
        return p0 * (float(n) / c0)
    c1, p1 = hist[-2]
    c2, p2 = hist[-1]
    if c2 == c1:
        return (p1 + p2) / 2.0
    slope = (p2 - p1) / float(c2 - c1)
    return p2 + slope * (n - c2)


def _mk(cell, cf, cc, bf, bc):
    o = {"zone": cell[0], "slot": cell[1]}
    has = False
    if cf > 0 and cc > 0:
        o["coupon_fen"] = int(cf)
        o["coupon_count"] = int(cc)
        has = True
    if bf > 0 and bc > 0:
        o["bonus_fen"] = int(bf)
        o["bonus_count"] = int(bc)
        has = True
    return o if has else None


def _total(spec):
    t = 0
    for cell, cf, cc, bf, bc in spec:
        t += cf * cc + bf * bc
    return t


def _build(spec, cap):
    spec = [list(it) for it in spec]
    if _total(spec) > cap and cap > 0:
        f = (cap * 0.999) / max(1.0, float(_total(spec)))
        spec = [[c, cf, (int(cc * f) if cf > 0 else 0), bf, (int(bc * f) if bf > 0 else 0)]
                for c, cf, cc, bf, bc in spec]
    guard = 0
    while _total(spec) > cap and guard < 100000:
        guard += 1
        done = False
        for it in spec:
            if it[2] > 0:
                it[2] -= 1
                done = True
                break
            if it[4] > 0:
                it[4] -= 1
                done = True
                break
        if not done:
            break
    if _total(spec) > cap:
        return {}
    offers = []
    for c, cf, cc, bf, bc in spec:
        o = _mk(c, cf, cc, bf, bc)
        if o is not None:
            offers.append(o)
    if not offers:
        return {}
    return {"offers": offers}


def _probe_spec(day):
    if day == 1:
        return [[c, 300, 100, 0, 0] for c in CELLS]
    if day == 2:
        return [[c, 0, 0, 250, 100] for c in CELLS]
    if day == 4:
        return [[c, 120, 100, 80, 100] for c in CELLS]
    if day == 5:
        return [[c, 240, 100, 160, 100] for c in CELLS]
    return []


def _adaptive(day, cap):
    if cap < 150000:
        return {}
    base = _base_map()
    stats = _combo_stats(base)
    tot_expl = 0.0
    tot_all = 0.0
    for d, p in stats["dayprofit"].items():
        tot_all += p
        if d >= 6:
            tot_expl += p
    if tot_expl < -600000 or tot_all < -2500000:
        return {}
    money_cap = min(cap, 3200000)
    spec = []
    for cell in CELLS:
        combos = stats["cells"][cell]["combos"]
        best = None
        for key, hist in combos.items():
            if not hist:
                continue
            cf, bf = key
            unit = cf + bf
            if unit <= 0:
                continue
            maxc = max(hc for hc, hp in hist)
            lim = int(1.6 * maxc) if len(hist) == 1 else int(3.0 * maxc)
            for n in GRID:
                if n > lim:
                    break
                spend = unit * n
                if spend > 450000:
                    break
                est = _estimate(hist, n)
                if est is None or est < 8000 or est < 0.10 * spend:
                    continue
                if best is None or est > best[0]:
                    best = (est, cf, bf, n, spend)
        if best is None:
            continue
        est, cf, bf, n, spend = best
        if day in (9, 12) and est >= 0.5 * spend and cf + bf < 1150:
            ncf = min(1100, cf + 130) if cf > 0 else 0
            nbf = min(800, bf + 90) if bf > 0 else 0
            if ncf != cf or nbf != bf:
                cf, bf, n = ncf, nbf, 100
        cc = n if cf > 0 else 0
        bcn = n if bf > 0 else 0
        spec.append([cell, cf, cc, bf, bcn])
    return _build(spec, money_cap)


def _decide(obs):
    day = int(obs.get("round") or 1)
    if day <= 1 or not _S:
        _reset()
    avail = int(obs.get("available_fen") or 0)
    bal = int(obs.get("incentive_balance_fen") or 0)
    rows = {}
    for r in obs.get("board") or []:
        try:
            rows[(r.get("zone"), r.get("slot"))] = r
        except Exception:
            pass
    _S["boards"][day] = rows
    if not _S["hand"]:
        for cell in CELLS:
            r = rows.get(cell) or {}
            rcpt = int(r.get("recent_completed") or 0)
            s = int(r.get("search_index") or 100)
            _S["hand"][cell] = max(20.0, _normc(rcpt, s))
    lr = obs.get("last_receipt")
    if isinstance(lr, dict):
        try:
            _S["receipts"][int(lr.get("day") or (day - 1))] = lr
        except Exception:
            pass
    cap = min(avail, bal)
    action = {}
    if cap > 0 and 1 <= day <= 14:
        if day <= 5:
            action = _build(_probe_spec(day), cap)
        else:
            action = _adaptive(day, cap)
    _S["actions"][day] = {}
    for o in action.get("offers", []) or []:
        try:
            _S["actions"][day][(o["zone"], o["slot"])] = (
                int(o.get("coupon_fen", 0)), int(o.get("coupon_count", 0)),
                int(o.get("bonus_fen", 0)), int(o.get("bonus_count", 0)))
        except Exception:
            pass
    return action
