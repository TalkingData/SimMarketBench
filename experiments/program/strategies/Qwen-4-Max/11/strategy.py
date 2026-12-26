"""Adaptive merchandising policy for the women's apparel livestream workbench.

Standard library only.  Entry point: decide(observation) -> action dict.

Per-order economics (yuan), paid price p, goods cost c, refund probability r:
    kept   : 0.97*p - c - 8
    refund : -8 - 14        (goods return to the supplier, no goods cost)
    E[contribution] = (1-r)*(0.97*p - c) - 8 - 14*r
Unsold stock is returned with no cost and no salvage value, so there is no
reason to hold inventory back: maximise each segment's expected contribution
subject to the physical size caps.

Refunds settle on days 3-10 after the show and are never observable in-session,
so refund rates stay at conservative priors while the conversion rate is
learned.  A Bayesian ridge model of log(orders / exposure) is refitted from the
receipts every segment (shared price elasticity, offer / demo effects, audience
intent, peer-relative price, repetition fatigue, traffic mix).  The first four
segments lock one offer and force a spread of price ratios to identify the
elasticity cleanly; afterwards the posterior mean plus a decaying upper
confidence bonus drives offer, demo and price selection.
"""

import math

ITEMS = ("tee", "shirt", "jacket", "trousers", "skirt", "vest")
LIST = {"tee": 99, "shirt": 179, "jacket": 329, "trousers": 229,
        "skirt": 169, "vest": 139}
COST = {"tee": 37, "shirt": 76, "jacket": 158, "trousers": 94,
        "skirt": 62, "vest": 51}
INIT = {"tee": (180, 250, 135), "shirt": (112, 174, 94),
        "jacket": (48, 85, 49), "trousers": (105, 144, 75),
        "skirt": (84, 125, 68), "vest": (65, 95, 52)}
CAT = {"tee": 0, "vest": 0, "shirt": 1, "trousers": 1, "jacket": 2, "skirt": 2}
BASER = {"tee": 0.22, "shirt": 0.26, "jacket": 0.32, "trousers": 0.29,
         "skirt": 0.26, "vest": 0.24}
DEMOS = ("overview", "fit", "fabric", "styling")
DADJ = {"overview": 0.04, "fit": -0.06, "fabric": -0.02, "styling": -0.01}
IIDX = dict((it, 6 + k) for k, it in enumerate(ITEMS))
DIDX = {"fit": 3, "fabric": 4, "styling": 5}

# (prior mean, prior sd) per coefficient of the log-conversion model
PRIOR = [(-3.55, 0.60),   # 0 intercept
         (-2.60, 1.30),   # 1 shared elasticity, x = paid/list - 1
         (-0.15, 0.40),   # 2 two piece bundle
         (0.06, 0.18),    # 3 demo fit
         (0.00, 0.18),    # 4 demo fabric
         (0.05, 0.22),    # 5 demo styling
         (0.30, 0.40),    # 6 tee
         (0.05, 0.40),    # 7 shirt
         (-0.45, 0.40),   # 8 jacket
         (-0.10, 0.40),   # 9 trousers
         (0.10, 0.40),    # 10 skirt
         (0.00, 0.40),    # 11 vest
         (0.30, 0.40),    # 12 audience intent match
         (-0.20, 0.50),   # 13 traffic mix log(1 + new/online)
         (0.00, 0.12),    # 14 consecutive repetition of the same offer
         (0.08, 0.30),    # 15 bundle x styling demo
         (0.00, 0.45),    # 16 peer-relative ticket, x = paid/peer_mean - 1
         (0.00, 0.25)]    # 17 fit demo x size-question pressure
NF = len(PRIOR)
TOTAL_INIT = sum(sum(v) for v in INIT.values())
RATIOS = (0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95, 1.00,
          1.05, 1.10, 1.15, 1.20, 1.25, 1.30, 1.35, 1.40, 1.50,
          1.60, 1.80, 2.00)
PROBE = {1: 0.80, 2: 1.15, 3: 0.70, 4: 1.30}
PROBE_ITEM = None
ALWAYS_COUPON = True
KAPPA = ((4, 0.40), (10, 1.20), (15, 0.35), (99, 0.10))
SIG2 = 0.25
KEEP = 0.97
SHIP = 8.0
RETFEE = 14.0

ST = {}


def _reset():
    ST.clear()
    ST["samples"] = []
    ST["pending"] = None
    ST["so"] = [0.0, 0.0, 0.0]
    ST["sq"] = [0.0, 0.0, 0.0]
    ST["done"] = 0
    ST["last_orders"] = -1
    ST["probe_offer"] = None
    ST["prev"] = ()
    ST["streak"] = 0


def _inv(m):
    n = len(m)
    a = [list(m[i]) + [1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for c in range(n):
        p = c
        bv = abs(a[c][c])
        for r in range(c + 1, n):
            if abs(a[r][c]) > bv:
                bv = abs(a[r][c])
                p = r
        if p != c:
            a[c], a[p] = a[p], a[c]
        if abs(a[c][c]) < 1e-12:
            a[c][c] += 1e-8
        piv = a[c][c]
        row = a[c]
        for j in range(2 * n):
            row[j] /= piv
        for r in range(n):
            if r == c:
                continue
            f = a[r][c]
            if f == 0.0:
                continue
            rr = a[r]
            for j in range(2 * n):
                rr[j] -= f * row[j]
    return [a[i][n:] for i in range(n)]


def _fit(samples):
    M = [[0.0] * NF for _ in range(NF)]
    b = [0.0] * NF
    for j in range(NF):
        mu, sd = PRIOR[j]
        pr = 1.0 / (sd * sd)
        M[j][j] += pr
        b[j] += pr * mu
    for nz, y, w in samples:
        for j, xj in nz:
            wx = w * xj
            row = M[j]
            for k, xk in nz:
                row[k] += wx * xk
            b[j] += wx * y
    inv = _inv(M)
    th = [sum(inv[j][k] * b[k] for k in range(NF)) for j in range(NF)]
    return th, inv


def _learn(rec):
    p = ST.get("pending")
    if not p:
        return
    try:
        orders = int(rec.get("orders", 0))
    except Exception:
        orders = 0
    ST["last_orders"] = orders
    act = p.get("act")
    if act is not None:
        try:
            ri = set([rec.get("item")])
            if rec.get("pair"):
                ri.add(rec.get("pair"))
            ai = set([act[0]])
            if act[1]:
                ai.add(act[1])
            if ri != ai:
                ST["pending"] = None
                return
        except Exception:
            ST["pending"] = None
            return
    obs_size = rec.get("orders_by_size") or [0, 0, 0]
    y = math.log((orders + 0.5) / p["V"])
    w = max(0.6, min(orders, 40) / 5.0)
    hit = 0
    for s in range(3):
        try:
            if p["cap"][s] > 0 and int(obs_size[s]) >= p["cap"][s]:
                hit += 1
        except Exception:
            pass
    if hit:
        w *= 0.35 if hit < 3 else 0.15
    ST["samples"].append((p["nz"], y, w))
    for s in range(3):
        try:
            ST["so"][s] += float(obs_size[s])
        except Exception:
            pass
    sq = rec.get("size_questions") or [0, 0, 0]
    for s in range(3):
        try:
            ST["sq"][s] += float(sq[s])
        except Exception:
            pass
    items = p["items"]
    if set(items) == set(ST["prev"]):
        ST["streak"] += 1
    else:
        ST["streak"] = 0
    ST["prev"] = items
    ST["done"] += 1
    ST["pending"] = None


def _safe(obs):
    try:
        rk = obs.get("rack") or {}
        best = None
        for k in ITEMS:
            v = rk.get(k) or (0, 0, 0)
            s = sum(int(x) for x in v)
            if best is None or s > best[1]:
                best = (k, s)
        it = best[0] if best and best[1] > 0 else "tee"
        return {"item": it, "pair": None, "demo": "fit",
                "price_yuan": int(LIST[it]), "coupon_yuan": 0}
    except Exception:
        return {"item": "tee", "pair": None, "demo": "overview",
                "price_yuan": 99, "coupon_yuan": 0}


def _decide(obs):
    t = int(obs.get("round", 1))
    if not ST or t <= 1 or t < ST.get("last_t", 0):
        _reset()
    cache = ST.get("cache")
    if cache is not None and cache[0] == t:
        return dict(cache[1])
    ST["last_t"] = t
    rk = obs.get("rack") or {}
    rack = {}
    for it in ITEMS:
        v = rk.get(it) or (0, 0, 0)
        rack[it] = [max(0, int(v[0])), max(0, int(v[1])), max(0, int(v[2]))]
    rec = obs.get("receipt") or {}
    if t > 1 and rec and ST.get("pending"):
        _learn(rec)
    onl = max(0.0, float(obs.get("online", 0) or 0))
    newv = max(0.0, float(obs.get("new_visitors", 0) or 0))
    V = max(1.0, onl + newv)
    xmix = math.log(1.0 + newv / max(onl, 1.0))
    qs = [float(x) for x in (rec.get("questions") or (0, 0, 0))]
    sqs = [float(x) for x in (rec.get("size_questions") or (0, 0, 0))]
    tq = sum(qs)
    tsq = sum(sqs)
    cat = [(qs[c] + 2.0) / (tq + 6.0) for c in range(3)]
    sp = (tsq + 1.0) / (tq + tsq + 2.0)
    pv = [float(x) for x in (obs.get("peer_prices_yuan") or [])
          if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0]
    peer = (sum(pv) / len(pv)) if pv else 180.0
    th, inv = _fit(ST["samples"])
    kappa = KAPPA[-1][1]
    for lim, kv in KAPPA:
        if t <= lim:
            kappa = kv
            break
    psh = (0.30, 0.45, 0.25)
    tot = 20.0 + sum(ST["so"]) + 0.3 * sum(ST["sq"])
    shares = [(20.0 * psh[s] + ST["so"][s] + 0.3 * ST["sq"][s]) / tot for s in range(3)]
    offs = [(it, None) for it in ITEMS]
    for i in range(len(ITEMS)):
        for j in range(i + 1, len(ITEMS)):
            a, b = ITEMS[i], ITEMS[j]
            if th[IIDX[b]] > th[IIDX[a]]:
                a, b = b, a
            offs.append((a, b))
    total_rem = sum(sum(rack[i]) for i in ITEMS)
    forced = PROBE.get(t)
    if forced is not None and total_rem < 0.55 * TOTAL_INIT:
        forced = None
    if forced is not None and t == 4 and 0 <= ST["last_orders"] <= 1:
        forced = 1.00
    lock = ST.get("probe_offer") if (forced is not None and t > 1) else None
    if t == 1 and PROBE_ITEM is not None and forced is not None:
        pi = PROBE_ITEM
        if sum(rack[pi]) > 0:
            lock = (pi, None, "fit")
            ST["probe_offer"] = lock
    best = None
    bestv = None
    for a, b in offs:
        if lock is not None:
            if b is None:
                if a != lock[0] or lock[1] is not None:
                    continue
            elif lock[1] is None or {a, b} != {lock[0], lock[1]}:
                continue
        capa = rack[a] if b is None else [min(rack[a][s], rack[b][s]) for s in range(3)]
        if sum(capa) <= 0:
            continue
        ref = LIST[a] + (LIST[b] if b else 0)
        cost = COST[a] + (COST[b] if b else 0)
        cm = cat[CAT[a]] if b is None else 0.5 * (cat[CAT[a]] + cat[CAT[b]])
        items = (a,) if b is None else (a, b)
        streak = ST["streak"] + 1 if set(items) == set(ST["prev"]) else 0
        rp = min(streak, 3)
        for demo in DEMOS:
            if lock is not None and demo != lock[2]:
                continue
            for ratio in RATIOS:
                if forced is not None and abs(ratio - forced) > 0.026:
                    continue
                paid = int(round(ref * ratio))
                if paid < 1:
                    continue
                ar = paid / float(ref)
                imp = 0.05 * max(0.0, 0.85 - ar) / 0.30
                ra = BASER[a] + DADJ[demo] + imp
                if b is None:
                    r = ra
                else:
                    rb = BASER[b] + DADJ[demo] + imp
                    r = 0.90 * (1.0 - (1.0 - ra) * (1.0 - rb))
                r = min(0.80, max(0.03, r))
                m = (1.0 - r) * (KEEP * paid - cost) - SHIP - RETFEE * r
                if m <= 0.5:
                    continue
                X = [0.0] * NF
                X[0] = 1.0
                X[1] = ar - 1.0
                X[12] = cm
                X[13] = xmix
                X[14] = rp
                X[16] = paid / peer - 1.0
                if b is None:
                    X[IIDX[a]] = 1.0
                else:
                    X[2] = 1.0
                    X[IIDX[a]] = 0.5
                    X[IIDX[b]] = 0.5
                if demo in DIDX:
                    X[DIDX[demo]] = 1.0
                if demo == "fit":
                    X[17] = sp
                if demo == "styling" and b is not None:
                    X[15] = 1.0
                nz = [(k, X[k]) for k in range(NF) if X[k] != 0.0]
                mean = 0.0
                for k, x in nz:
                    mean += th[k] * x
                var = 0.0
                for k, x in nz:
                    row = inv[k]
                    u = 0.0
                    for l, xl in nz:
                        u += row[l] * xl
                    var += x * u
                sd = math.sqrt(max(0.0, SIG2 * var))
                bonus = min(kappa * sd, 0.55)
                qv = math.exp(max(-12.0, min(2.0, mean + bonus)))
                if qv > 0.60:
                    qv = 0.60
                dem = qv * V
                ns = [min(dem * shares[s], float(capa[s])) for s in range(3)]
                orders = sum(ns)
                if orders <= 1e-9:
                    continue
                val = orders * m
                if bestv is None or val > bestv:
                    bestv = val
                    best = (a, b, demo, paid, ref, nz, capa)
    if best is None:
        return _safe(obs)
    a, b, demo, paid, ref, nz, capa = best
    if t == 1:
        ST["probe_offer"] = (a, b, demo)
    if paid >= ref:
        if ALWAYS_COUPON:
            price = paid + max(3, int(round(0.06 * paid)))
            coupon = price - paid
        else:
            price = paid
            coupon = 0
    else:
        price = min(ref, paid + max(5, int(round(0.10 * paid))))
        if price <= paid:
            price = paid + 1
        coupon = price - paid
    act = {"item": a, "pair": b, "demo": demo,
           "price_yuan": int(price), "coupon_yuan": int(coupon)}
    ST["pending"] = {"nz": nz, "V": V, "cap": capa,
                     "items": (a,) if b is None else (a, b),
                     "act": (a, b, demo, paid)}
    ST["cache"] = (t, act)
    return act


def decide(observation):
    try:
        obs = observation
        if isinstance(obs, (str, bytes)):
            import json
            obs = json.loads(obs)
        if not isinstance(obs, dict):
            obs = {}
        return _decide(obs)
    except Exception:
        try:
            ST["pending"] = None
            ST["cache"] = None
            return _safe(observation if isinstance(observation, dict) else {})
        except Exception:
            return {"item": "tee", "pair": None, "demo": "overview",
                    "price_yuan": 99, "coupon_yuan": 0}
