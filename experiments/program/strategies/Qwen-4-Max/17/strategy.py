"""Two-sided incentive strategy for the ride-hailing city pilot (stdlib only).

Each completed trip contributes fare - driver base - service = 700 fen, while
incentives are paid on every redeemed completion of the cell.  A face value pays
only if 700 * (extra completions) > (coupon + bonus) * completions.  Coupons help
where demand binds, driver bonuses where supply binds; unused approved quota is
free, so quotas are generous but the cash commitment stays inside available_fen
and the incentive balance.

The agent learns per-cell demand/supply levels and pooled concave face-response
curves from the receipts, calibrates them against realised lift, and optimises
faces under a paced budget.
"""

import math

ZONES = ("residential", "business", "hub")
SLOTS = ("morning", "midday", "evening")
CELLS = [(z, s) for s in SLOTS for z in ZONES]
CIDX = dict((c, i) for i, c in enumerate(CELLS))
NOTICES = ("metro_service_change", "rail_arrivals", "roadworks")
NF = 16
RESP = (15,)

CF_GRID = (0, 50, 100, 150, 200, 300, 400, 600, 800, 1200, 1600, 2400, 3200)
BF_GRID = (0, 50, 100, 150, 200, 300, 400, 600, 800, 1200, 1600)

ST = None
DEBUG = False


def _reset():
    global ST
    ST = {
        "rows": [], "pending": None, "seen": set(),
        "margin": 700, "seed": 20240917,
        "base_req": [200.0] * 9, "base_on": [120.0] * 9,
        "k": [1.5] * 9, "kg": 1.5,
        "cr": [0.04] * 9, "crg": 0.04,
        "rho_c": 0.9, "rho_b": 1.0,
        "rc_n": 0.0, "rc_d": 0.0, "rb_n": 0.0, "rb_d": 0.0,
        "adj": [1.0] * 9, "bind": [0.0] * 9,
        "mc": 1.0, "mb": 1.0, "roic": 1.0, "roib": 1.0,
        "nc": 0.0, "nb": 0.0, "s_c": 300.0, "s_b": 300.0, "roi": 1.3, "roi_n": 0.0, "roi_d": 0.0, "nt": 0.0,
    }


def _rnd():
    ST["seed"] = (1103515245 * ST["seed"] + 12345) & 0x7FFFFFFF
    return ST["seed"] / 2147483648.0


def _clip(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def _solve(A, b):
    n = len(b)
    M = [A[i][:] + [b[i]] for i in range(n)]
    for c in range(n):
        p = c
        best = abs(M[c][c])
        for r in range(c + 1, n):
            if abs(M[r][c]) > best:
                best = abs(M[r][c]); p = r
        if best < 1e-10:
            M[c][c] += 1.0
        if p != c:
            M[c], M[p] = M[p], M[c]
        piv = M[c][c]
        row = M[c]
        for r in range(c + 1, n):
            f = M[r][c] / piv
            if f == 0.0:
                continue
            rr = M[r]
            for j in range(c, n + 1):
                rr[j] -= f * row[j]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = M[r][n]
        for j in range(r + 1, n):
            s -= M[r][j] * x[j]
        d = M[r][r]
        x[r] = s / d if abs(d) > 1e-12 else 0.0
    return x


def _ridge(X, y, prior, lam):
    p = len(prior)
    A = [[0.0] * p for _ in range(p)]
    v = [0.0] * p
    for row, t in zip(X, y):
        nz = [(i, row[i]) for i in range(p) if row[i] != 0.0]
        for i, ri in nz:
            Ai = A[i]
            for j, rj in nz:
                Ai[j] += ri * rj
            v[i] += ri * t
    for i in range(p):
        A[i][i] += lam[i]
        v[i] += lam[i] * prior[i]
    return _solve(A, v)


def _dot(x, b):
    s = 0.0
    for i in range(len(x)):
        if x[i] != 0.0:
            s += x[i] * b[i]
    return s


def _weekend(day):
    return 1.0 if (day % 7) in (6, 0) else 0.0


def _hs(f, s):
    return f / (f + s)


def _feat(kind, i, b, f, day):
    x = [0.0] * NF
    x[i] = 1.0
    s = 300.0
    if ST is not None:
        s = ST.get("s_c", 300.0) if kind == 0 else ST.get("s_b", 300.0)
    if kind == 0:
        x[9] = math.log(max(float(b.get("search_index", 100) or 100), 1.0) / 100.0)
        rv = float(b.get("rival_coupon_fen", 0) or 0)
    else:
        x[9] = math.log((max(float(b.get("driver_plans", 0) or 0), 0.0) + 10.0) / 110.0)
        rv = float(b.get("rival_bonus_fen", 0) or 0)
    n = b.get("notice", "routine")
    for j, nm in enumerate(NOTICES):
        if n == nm:
            x[10 + j] = 1.0
    x[13] = _weekend(day)
    x[14] = -_hs(rv, 300.0)
    x[15] = math.log1p(f / s)
    return x


def _smin(a, b):
    if a <= 0.0 or b <= 0.0:
        return max(0.0, min(a, b))
    m = a if a < b else b
    M = b if a < b else a
    r = m / M
    return m * (1.0 + r ** 6) ** (-1.0 / 6.0)


def _ingest(obs):
    bd = {}
    for row in obs.get("board") or []:
        key = (row.get("zone"), row.get("slot"))
        if key in CIDX:
            bd[key] = row
    rc = obs.get("last_receipt")
    if not isinstance(rc, dict):
        return bd
    day = int(rc.get("day", 0) or 0)
    if day in ST["seen"]:
        return bd
    ST["seen"].add(day)
    pend = ST["pending"] or {}
    ok = pend.get("day") == day
    pcells = pend.get("cells", {}) if ok else {}
    pact = pend.get("action", {}) if ok else {}
    for cr in rc.get("cells") or []:
        key = (cr.get("zone"), cr.get("slot"))
        if key not in CIDX:
            continue
        i = CIDX[key]
        b = pcells.get(key) or bd.get(key) or {}
        act = pact.get(key) or {}
        cf = float(act.get("coupon_fen", 0) or 0)
        bf = float(act.get("bonus_fen", 0) or 0)
        req = float(cr.get("requests", 0) or 0)
        on = float(cr.get("online", 0) or 0)
        comp = float(cr.get("completed", 0) or 0)
        un = float(cr.get("unmatched", 0) or 0)
        ca = float(cr.get("cancelled", 0) or 0)
        cc = float(cr.get("coupon_count", 0) or 0)
        bc = float(cr.get("bonus_count", 0) or 0)
        creach = float(cr.get("coupon_reached", 0) or 0)
        breach = float(cr.get("bonus_reached", 0) or 0)
        ST["rows"].append(dict(i=i, day=day, b=b, cf=cf, bf=bf, req=req,
                               on=on, comp=comp, un=un, ca=ca, cc=cc, bc=bc,
                               creach=creach, breach=breach))
        matched = comp + ca
        if matched > 10:
            crobs = ca / matched
            ST["cr"][i] = _clip(0.8 * ST["cr"][i] + 0.2 * crobs, 0.0, 0.35)
        if on > 5 and req > 20 and un > 0.05 * req:
            kobs = matched / on
            ST["k"][i] = _clip(0.75 * ST["k"][i] + 0.25 * kobs, 0.4, 4.0)
            ST["kg"] = _clip(0.9 * ST["kg"] + 0.1 * kobs, 0.4, 4.0)
        if req > 20:
            tgt = _clip((un / req - 0.04) / 0.12, -1.0, 1.0)
            ST["bind"][i] = 0.6 * ST["bind"][i] + 0.4 * tgt
        if cf > 0 and comp > 10:
            den = min(comp, creach) if creach > 0 else comp
            if den > 5:
                w = min(den / 150.0, 3.0)
                ST["rc_n"] = 0.85 * ST["rc_n"] + w * (cc / den)
                ST["rc_d"] = 0.85 * ST["rc_d"] + w
        if bf > 0 and comp > 10:
            w = min(comp / 150.0, 3.0)
            ST["rb_n"] = 0.85 * ST["rb_n"] + w * (bc / comp)
            ST["rb_d"] = 0.85 * ST["rb_d"] + w
    if ST["rc_d"] > 0:
        ST["rho_c"] = _clip(ST["rc_n"] / ST["rc_d"], 0.1, 1.0)
    if ST["rb_d"] > 0:
        ST["rho_b"] = _clip(ST["rb_n"] / ST["rb_d"], 0.1, 1.3)
    return bd


def _fit(kind):
    rows = []
    for r in ST["rows"]:
        tgt = r["req"] if kind == 0 else r["on"]
        if tgt <= 0:
            continue
        f = r["cf"] if kind == 0 else r["bf"]
        rows.append((r["i"], r["b"], f, r["day"], math.log(tgt)))
    prior = [0.0] * NF
    lam = [0.0] * NF
    for i in range(9):
        base = ST["base_req"][i] if kind == 0 else ST["base_on"][i]
        prior[i] = math.log(max(base, 5.0))
        lam[i] = 0.5
    prior[9] = 1.0 if kind == 0 else 0.6
    lam[9] = 1.5
    for j in range(10, 13):
        lam[j] = 2.0
    lam[13] = 3.0
    prior[14] = -0.12
    lam[14] = 3.0
    prior[15] = 0.55
    lam[15] = 0.5
    key = "s_c" if kind == 0 else "s_b"
    if len(rows) < 3:
        ST[key] = 300.0
        return prior
    best = None
    bsse = 1e30
    bs = 300.0
    for sc in (150.0, 300.0, 600.0, 1200.0):
        ST[key] = sc
        X = [_feat(kind, i, b, f, d) for i, b, f, d, _ in rows]
        y = [t for _, _, _, _, t in rows]
        beta = _ridge(X, y, prior, lam)
        sse = 0.0
        for xx, t in zip(X, y):
            e = _dot(xx, beta) - t
            sse += e * e
        if sse < bsse:
            bsse = sse
            best = beta
            bs = sc
    ST[key] = bs
    beta = best
    for i in range(9):
        beta[i] = _clip(beta[i], math.log(3.0), math.log(30000.0))
    beta[9] = _clip(beta[9], 0.0, 3.0 if kind == 0 else 2.5)
    for j in range(10, 13):
        beta[j] = _clip(beta[j], -1.5, 1.5)
    beta[13] = _clip(beta[13], -1.0, 1.0)
    beta[14] = _clip(beta[14], -1.2, 0.3)
    beta[15] = _clip(beta[15], 0.0, 2.5)
    return beta


def _pred(i, b, cf, bf, day, models):
    req = math.exp(_clip(_dot(_feat(0, i, b, cf, day), models[0]), math.log(3.0), math.log(30000.0)))
    on = math.exp(_clip(_dot(_feat(1, i, b, bf, day), models[1]), math.log(2.0), math.log(9000.0)))
    plans = float(b.get("driver_plans", 0) or 0)
    if plans > 0:
        on = min(on, plans * 1.08 + 2.0)
    matched = _smin(req, on * ST["k"][i])
    comp = matched * (1.0 - ST["cr"][i]) * ST["adj"][i]
    return req, on, comp


def _calibrate(models):
    nc = dc = nb = db = 0.0
    rl_tot = 0.0
    cost_tot = 0.0
    for r in ST["rows"]:
        if r["cf"] <= 0 and r["bf"] <= 0:
            continue
        c0 = _pred(r["i"], r["b"], 0, 0, r["day"], models)[2]
        cp = _pred(r["i"], r["b"], r["cf"], r["bf"], r["day"], models)[2]
        pl = cp - c0
        rl = r["comp"] - c0
        rl_tot += rl
        cost_tot += r["cc"] * r["cf"] + r["bc"] * r["bf"]
        if pl < 3.0:
            continue
        w = min(pl / 60.0, 2.0) * (1.0 + 0.1 * r["day"])
        if r["bf"] > 0 and r["cf"] <= 0:
            nb += w * rl
            db += w * pl
        elif r["cf"] > 0 and r["bf"] <= 0:
            nc += w * rl
            dc += w * pl
    if db > 20:
        ST["mb"] = _clip(0.5 * ST["mb"] + 0.5 * (nb / db), 0.55, 3.0)
    if dc > 20:
        ST["mc"] = _clip(0.5 * ST["mc"] + 0.5 * (nc / dc), 0.55, 3.0)
    if cost_tot > 20000:
        ST["roi_n"] = 0.6 * ST["roi_n"] + rl_tot * ST["margin"]
        ST["roi_d"] = 0.6 * ST["roi_d"] + cost_tot
        if ST["roi_d"] > 0:
            ST["roi"] = _clip(ST["roi_n"] / ST["roi_d"], 0.2, 4.0)


def _eval(i, b, cf, bf, day, models, comp0):
    req, on, comp = _pred(i, b, cf, bf, day, models)
    lift = comp - comp0
    if lift > 0:
        mult = ST["mb"] if bf > 0 else ST["mc"]
        if bf > 0 and cf > 0:
            mult = 0.5 * (ST["mb"] + ST["mc"])
        compv = comp0 + 0.92 * mult * lift
    else:
        compv = comp
    cc = min(comp, req * ST["rho_c"]) if cf > 0 else 0.0
    bc = comp * ST["rho_b"] if bf > 0 else 0.0
    cost = cc * cf + bc * bf
    gain = ST["margin"] * compv - cost
    return comp, cost, cc, bc, gain, req, on


def _candidates(bd, day, models):
    cand = []
    for key in CELLS:
        i = CIDX[key]
        b = bd.get(key) or {}
        comp0 = _pred(i, b, 0, 0, day, models)[2]
        lst = []
        for cf in CF_GRID:
            for bf in BF_GRID:
                t = _eval(i, b, cf, bf, day, models, comp0)
                lst.append((cf, bf) + t)
        cand.append(lst)
    return cand


def _pick(cand, lam):
    tot = 0.0
    sel = []
    for lst in cand:
        best = lst[0]
        bv = -1e30
        for t in lst:
            v = t[6] - lam * t[3]
            if v > bv:
                bv = v
                best = t
        sel.append(best)
        tot += best[3]
    return sel, tot


def _optimize(cand, budget):
    sel, tc = _pick(cand, 0.0)
    if tc <= budget:
        return sel
    lo, hi = 0.0, 120.0
    for _ in range(26):
        mid = 0.5 * (lo + hi)
        _, tc = _pick(cand, mid)
        if tc > budget:
            lo = mid
        else:
            hi = mid
    sel, _ = _pick(cand, hi)
    return sel


def _update_adj(models):
    num = [0.0] * 9
    den = [0.0] * 9
    for r in ST["rows"]:
        i = r["i"]
        cp = _pred(i, r["b"], r["cf"], r["bf"], r["day"], models)[2]
        base = cp / max(ST["adj"][i], 1e-6)
        if base > 2.0:
            w = 1.0 + 0.12 * r["day"]
            num[i] += w * _clip(r["comp"] / base, 0.4, 2.2)
            den[i] += w
    for i in range(9):
        if den[i] > 0:
            tgt = num[i] / den[i]
            ST["adj"][i] = _clip(0.6 * ST["adj"][i] + 0.4 * tgt, 0.5, 1.8)


def _probe(bd, models):
    sel = []
    clev = (100, 250)
    blev = (150, 350)
    ci = bi = 0
    for idx, key in enumerate(CELLS):
        i = CIDX[key]
        b = bd.get(key) or {}
        req0 = ST["base_req"][i]
        comp0h = float(b.get("recent_completed", 0) or 0)
        cah = float(b.get("recent_cancelled", 0) or 0)
        unshare = max(0.0, req0 - comp0h - cah) / max(req0, 1.0)
        if idx not in (1, 2, 4, 6, 8):
            cf, bf = 0, 0
        elif unshare > 0.06:
            cf, bf = 0, blev[bi % 2]
            bi += 1
        elif unshare < 0.03:
            cf, bf = clev[ci % 2], 0
            ci += 1
        else:
            cf, bf = 150, 200
        comp0 = _pred(i, b, 0, 0, 1, models)[2]
        sel.append((cf, bf) + _eval(i, b, cf, bf, 1, models, comp0))
    return sel


def _explore(sel, day, bd, models):
    if day > 6:
        return sel
    p = 0.45 if day <= 4 else 0.25
    out = []
    for idx, t in enumerate(sel):
        cf, bf = t[0], t[1]
        if _rnd() < p:
            up = _rnd() < 0.7
            if cf > 0 and (_rnd() < 0.5 or bf <= 0):
                j = CF_GRID.index(cf) if cf in CF_GRID else 3
                j = int(_clip(j + (1 if up else -1), 1, len(CF_GRID) - 1))
                cf = CF_GRID[j]
            elif bf > 0:
                j = BF_GRID.index(bf) if bf in BF_GRID else 3
                j = int(_clip(j + (1 if up else -1), 1, len(BF_GRID) - 1))
                bf = BF_GRID[j]
            elif _rnd() < 0.5:
                if ST["bind"][idx] > 0:
                    bf = 200
                else:
                    cf = 150
        out.append((cf, bf))
    nc = sum(1 for cf, bf in out if cf > 0)
    nb = sum(1 for cf, bf in out if bf > 0)
    if nc < 2:
        for i in sorted(range(9), key=lambda i: ST["bind"][i])[:2 - nc]:
            out[i] = (200, out[i][1])
    if nb < 2:
        for i in sorted(range(9), key=lambda i: -ST["bind"][i])[:2 - nb]:
            out[i] = (out[i][0], 200)
    res = []
    for idx, key in enumerate(CELLS):
        i = CIDX[key]
        b = bd.get(key) or {}
        cf, bf = out[idx]
        comp0 = _pred(i, b, 0, 0, day, models)[2]
        res.append((cf, bf) + _eval(i, b, cf, bf, day, models, comp0))
    return res


def _build(sel, avail, bal):
    limit = min(max(avail, 0), max(bal, 0))
    if limit <= 0:
        return []
    rows = []
    total = 0
    for idx, key in enumerate(CELLS):
        cf, bf, comp, cost, cc, bc, gain, req, on = sel[idx]
        cf = int(cf)
        bf = int(bf)
        if cf <= 0 and bf <= 0:
            continue
        ccount = bcount = 0
        if cf > 0:
            ccount = int(math.ceil(cc * 1.2)) + 2
            ccount = max(1, min(ccount, int(req * 1.05) + 4))
        if bf > 0:
            bcount = int(math.ceil(bc * 1.2)) + 2
            bcount = max(1, min(bcount, int(on * 1.05) + 4))
        commit = cf * ccount + bf * bcount
        rows.append([key[0], key[1], cf, ccount, bf, bcount, commit])
        total += commit
    if total > limit and total > 0:
        f = limit / float(total)
        newtot = 0
        for r in rows:
            r[3] = int(r[3] * f)
            r[5] = int(r[5] * f)
            r[6] = r[2] * r[3] + r[4] * r[5]
            newtot += r[6]
        rows.sort(key=lambda r: r[6])
        while newtot > limit and rows:
            r = rows.pop(0)
            newtot -= r[6]
    offers = []
    for r in rows:
        o = {"zone": r[0], "slot": r[1]}
        if r[2] > 0 and r[3] > 0:
            o["coupon_fen"] = int(min(r[2], 3200))
            o["coupon_count"] = int(r[3])
        if r[4] > 0 and r[5] > 0:
            o["bonus_fen"] = int(r[4])
            o["bonus_count"] = int(r[5])
        if len(o) > 2:
            offers.append(o)
    return offers


def _decide(obs):
    if not isinstance(obs, dict):
        return {}
    day = int(obs.get("round", 1) or 1)
    if ST is None or day <= 1:
        _reset()
    bd = _ingest(obs)
    if day == 1:
        for key in CELLS:
            b = bd.get(key) or {}
            i = CIDX[key]
            ST["base_req"][i] = max(float(b.get("recent_requests", 200) or 200), 5.0)
            on0 = max(float(b.get("recent_online", 120) or 120), 5.0)
            ST["base_on"][i] = on0
            m0 = float(b.get("recent_completed", 0) or 0) + float(b.get("recent_cancelled", 0) or 0)
            if m0 > 5:
                ST["k"][i] = _clip(m0 / on0, 0.6, 3.0)
                ST["cr"][i] = _clip(float(b.get("recent_cancelled", 0) or 0) / m0, 0.0, 0.3)
    avail = int(obs.get("available_fen", 0) or 0)
    bal = int(obs.get("incentive_balance_fen", 0) or 0)
    tf = obs.get("tariff") or {}
    try:
        ST["margin"] = (int(tf.get("fare_fen", 3200)) - int(tf.get("driver_base_fen", 2400))
                        - int(tf.get("service_cost_fen", 100)))
    except Exception:
        ST["margin"] = 700
    models = (_fit(0), _fit(1))
    _update_adj(models)
    _calibrate(models)
    if day == 1:
        sel = _probe(bd, models)
    else:
        days_left = max(1, 15 - day)
        pace = bal / float(days_left)
        cap = bal if days_left <= 2 else min(bal, 2.0 * pace)
        cap = min(cap, max(avail, 0) / 1.25)
        if day > 4 and ST["roi"] < 1.05:
            cap = min(cap, pace * 0.45)
        cand = _candidates(bd, day, models)
        sel = _optimize(cand, max(cap, 0.0))
        if not (day > 3 and ST["roi"] < 0.85):
            sel = _explore(sel, day, bd, models)
    offers = _build(sel, avail, bal)
    act = {}
    for o in offers:
        act[(o["zone"], o["slot"])] = {"coupon_fen": o.get("coupon_fen", 0),
                                       "bonus_fen": o.get("bonus_fen", 0)}
    ST["pending"] = {"day": day, "cells": bd, "action": act}
    if not offers:
        return {}
    return {"offers": offers}


def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        if DEBUG:
            raise
        return {}
