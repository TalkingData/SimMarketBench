import math

ZONES = ("residential", "business", "hub")
SLOTS = ("morning", "midday", "evening")
CELLS = [(z, s) for s in SLOTS for z in ZONES]
IDX = {c: i for i, c in enumerate(CELLS)}
MAXINT = 9007199254740991
DIM = 35
CDIM = 24

def _key(c):
    return (c.get("zone"), c.get("slot"))

def _num(v, d=0):
    try:
        return float(v)
    except Exception:
        return float(d)

def _safe(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)

def _tanh(v):
    return math.tanh(_safe(v, -8.0, 8.0))

S = {
    "anchor": {}, "prev_board": {}, "last_action": {}, "hist": [],
    "cap": 1.0, "c_int": 0.025, "c_slope": 0.004,
    "p_int": 4.0, "p_slope": 3.0,
    "aud_c": 1.0, "aud_b": 1.0, "red_c": 0.6, "red_b": 0.6,
    "theta_r": None, "theta_o": None, "roi_c": [], "roi_b": [], "scale": 1.0, "theta_comp": None,
}

PR_R = [0.0, 1.0, 0.22, 0.15, 0.0, 0.0,
        0.10, 0.15, 0.15, 0.12, -0.03, 0.0] + [0.0] * (DIM - 12)
PR_O = [0.0, 0.30, 0.0, 0.0, 0.20, 0.14, 0.55,
        0.05, 0.12, -0.05, 0.08, 0.0] + [0.0] * (DIM - 12)
RIDGE = [20.0] * DIM
for i in (1,): RIDGE[i] = 40.0
for i in (2, 3, 4, 5): RIDGE[i] = 7.0
for i in range(12, 21): RIDGE[i] = 5.0
for i in range(21, DIM): RIDGE[i] = 8.0

def _feat(kind, ctx, c_avg, b_avg):
    x = [0.0] * DIM
    rc = _num(ctx.get("rival_coupon_fen"), 0)
    rb = _num(ctx.get("rival_bonus_fen"), 0)
    si = max(1.0, _num(ctx.get("search_index"), 100))
    dp = max(0.0, _num(ctx.get("driver_plans"), 0))
    ao = max(1.0, _num(ctx.get("anchor_on"), 1000))
    day = _num(ctx.get("day"), 1)
    flow = _num(ctx.get("flow"), 0)
    notice = ctx.get("notice", "routine")
    x[0] = 1.0
    x[1] = math.log(si / 100.0)
    if kind == "r":
        x[2] = _tanh((c_avg - rc) / 300.0)
        x[3] = _tanh((c_avg - rc) / 800.0)
    else:
        x[4] = _tanh((b_avg - rb) / 300.0)
        x[5] = _tanh((b_avg - rb) / 800.0)
    if kind == "r":
        x[6] = 1.0 if notice == "metro_service_change" else 0.0
        x[7] = 1.0 if notice == "rail_arrivals" else 0.0
        x[8] = 1.0 if notice == "roadworks" else 0.0
        x[9] = math.log(si / 100.0)
        x[10] = day / 14.0
        x[11] = flow * 0.1
    else:
        x[6] = math.log((dp + 20.0) / (ao + 20.0))
        x[7] = 1.0 if notice == "metro_service_change" else 0.0
        x[8] = 1.0 if notice == "rail_arrivals" else 0.0
        x[9] = 1.0 if notice == "roadworks" else 0.0
        x[10] = flow
        x[11] = day / 14.0
    j = 12 + int(ctx.get("idx", 0)) % 9
    x[j] = 1.0
    d = int(_num(ctx.get("day"), 1)) - 1
    if 0 <= d < 14: x[21 + d] = 1.0
    return x

def _solve(A, b):
    n = len(b)
    M = [list(A[i]) + [b[i]] for i in range(n)]
    for k in range(n):
        p = k
        for i in range(k + 1, n):
            if abs(M[i][k]) > abs(M[p][k]): p = i
        if abs(M[p][k]) < 1e-12: continue
        M[k], M[p] = M[p], M[k]
        pv = M[k][k]
        for j in range(k, n + 1): M[k][j] /= pv
        for i in range(n):
            if i == k: continue
            f = M[i][k]
            if f:
                for j in range(k, n + 1): M[i][j] -= f * M[k][j]
    return [M[i][n] for i in range(n)]


PR_C = [0.0] * CDIM
PR_C[1] = 0.85
PR_C[2] = 0.35
PR_C[4] = 0.12
PR_C[5] = 0.18
PR_C[6] = -0.10
PR_C[8] = -0.12
PR_C[9] = -0.12
PR_C[20] = 0.06
PR_C[21] = 0.06
CRIDGE = [18.0] * CDIM
for i in (1, 2, 4, 5, 6, 8, 9): CRIDGE[i] = 8.0
for i in (16, 17, 18, 19, 20, 21, 22, 23): CRIDGE[i] = 6.0

def _cfeat(ctx, c_avg, b_avg, c_int, b_int, req0, on0):
    x = [0.0] * CDIM
    si = max(1.0, _num(ctx.get("search_index"), 100))
    dp = max(0.0, _num(ctx.get("driver_plans"), 0))
    ao = max(1.0, _num(ctx.get("anchor_on"), 1000))
    arc = max(1.0, _num(ctx.get("anchor_req"), 1000))
    rc = _num(ctx.get("rival_coupon_fen"), 0)
    rb = _num(ctx.get("rival_bonus_fen"), 0)
    day = _num(ctx.get("day"), 1)
    n = ctx.get("notice", "routine")
    z, sl = ctx.get("zone", ""), ctx.get("slot", "")
    x[0] = 1.0
    x[1] = math.log(si / 100.0)
    x[2] = math.log((dp + 20.0) / (ao + 20.0))
    x[3] = _safe(_num(ctx.get("flow"), 0) * 0.25, -0.8, 0.8)
    x[4] = 1.0 if n == "metro_service_change" else 0.0
    x[5] = 1.0 if n == "rail_arrivals" else 0.0
    x[6] = 1.0 if n == "roadworks" else 0.0
    x[7] = 1.0 if (n == "rail_arrivals" and z == "hub") else 0.0
    x[8] = _tanh(rc / 500.0)
    x[9] = _tanh(rb / 500.0)
    x[10] = day / 14.0
    x[11] = math.sin(day * 2.0 * math.pi / 7.0)
    x[12] = math.cos(day * 2.0 * math.pi / 7.0)
    x[13] = 1.0 if z == "business" else 0.0
    x[14] = 1.0 if z == "hub" else 0.0
    x[15] = 1.0 if sl == "midday" else 0.0
    x[16] = 1.0 if sl == "evening" else 0.0
    x[17] = _tanh(c_avg / 300.0)
    x[18] = _tanh(max(0.0, c_avg - rc) / 300.0)
    x[19] = _tanh(b_avg / 300.0)
    x[20] = _tanh(max(0.0, b_avg - rb) / 300.0)
    x[21] = _safe(c_int, 0.0, 1.2)
    x[22] = _safe(b_int, 0.0, 1.2)
    x[23] = _safe(math.log((arc + 20.0) / (ao + 20.0)), -2.0, 2.0)
    return x

def _fit_comp():
    A = [[0.0] * CDIM for _ in range(CDIM)]
    b = [0.0] * CDIM
    for i in range(CDIM):
        A[i][i] = CRIDGE[i]
        b[i] = CRIDGE[i] * PR_C[i]
    for h in S["hist"]:
        c = h["ctx"]
        req = max(1.0, _num(h.get("requests"), 1))
        on = max(1.0, _num(h.get("online"), 1))
        req0, on0 = _levels(c, 0.0, 0.0)
        c_avg = _num(h.get("coupon_fen"), 0) * min(1.0, _num(h.get("coupon_reached"), 0) / req)
        b_avg = _num(h.get("bonus_fen"), 0) * min(1.0, _num(h.get("bonus_reached"), 0) / on)
        c_int = min(1.2, _num(h.get("coupon_reached"), 0) / max(1.0, req0))
        b_int = min(1.2, _num(h.get("bonus_reached"), 0) / max(1.0, on0))
        x = _cfeat(c, c_avg, b_avg, c_int, b_int, req0, on0)
        ac = max(1.0, _num(c.get("anchor_comp"), 1000))
        y = math.log((_num(h.get("completed"), 0) + 30.0) / (ac + 30.0))
        y = _safe(y, -2.5, 2.5)
        w = 1.0 + 0.02 * max(0, _num(c.get("day"), 1) - 1)
        for i in range(CDIM):
            if x[i] == 0.0: continue
            b[i] += w * x[i] * y
            for j in range(i, CDIM):
                if x[j]: A[i][j] += w * x[i] * x[j]
    for i in range(CDIM):
        for j in range(i): A[i][j] = A[j][i]
    return [_safe(v, -2.0, 2.0) for v in _solve(A, b)]

def _pred_comp(ctx, c_avg, b_avg, c_int, b_int, req0, on0):
    th = S["theta_comp"] or PR_C
    ac = max(1.0, _num(ctx.get("anchor_comp"), 1000))
    y = _dot(th, _cfeat(ctx, c_avg, b_avg, c_int, b_int, req0, on0))
    return math.exp(_safe(math.log(ac + 30.0) + y, 0.0, 13.0)) - 30.0

def _fit(kind):
    pri = PR_R if kind == "r" else PR_O
    A = [[0.0] * DIM for _ in range(DIM)]
    b = [0.0] * DIM
    for i in range(DIM):
        A[i][i] = RIDGE[i]
        b[i] = RIDGE[i] * pri[i]
    for h in S["hist"]:
        c = h["ctx"]
        rc = max(1.0, _num(h.get("requests"), 1))
        on = max(1.0, _num(h.get("online"), 1))
        c_avg = _num(h.get("coupon_fen"), 0) * min(1.0, _num(h.get("coupon_reached"), 0) / rc)
        b_avg = _num(h.get("bonus_fen"), 0) * min(1.0, _num(h.get("bonus_reached"), 0) / on)
        x = _feat(kind, c, c_avg, b_avg)
        ar = max(1.0, _num(c.get("anchor_req"), rc))
        ao = max(1.0, _num(c.get("anchor_on"), on))
        y = math.log((_num(h.get("requests"), 1) + 50.0) / (ar + 50.0)) if kind == "r" else math.log((on + 20.0) / (ao + 20.0))
        y = _safe(y, -3.0, 3.0)
        w = 1.0 + 0.03 * max(0, _num(c.get("day"), 1) - 1)
        for i in range(DIM):
            if x[i] == 0.0: continue
            b[i] += w * x[i] * y
            for j in range(i, DIM):
                if x[j]: A[i][j] += w * x[i] * x[j]
    for i in range(DIM):
        for j in range(i): A[i][j] = A[j][i]
    th = _solve(A, b)
    return [_safe(v, -3.0, 3.0) for v in th]

def _dot(a, b):
    s = 0.0
    for i in range(len(a)): s += a[i] * b[i]
    return s

def _levels(ctx, c_avg, b_avg):
    ar = max(1.0, _num(ctx.get("anchor_req"), 1000))
    ao = max(1.0, _num(ctx.get("anchor_on"), 1000))
    xr = _feat("r", ctx, c_avg, b_avg)
    xo = _feat("o", ctx, c_avg, b_avg)
    tr = S["theta_r"] or PR_R
    to = S["theta_o"] or PR_O
    req = math.exp(_safe(math.log(ar + 50.0) + _dot(tr, xr), 0.0, 13.0)) - 50.0
    on = math.exp(_safe(math.log(ao + 20.0) + _dot(to, xo), 0.0, 13.0)) - 20.0
    return _safe(req, 1.0, 200000.0), _safe(on, 1.0, 12000.0)

def _complete(req, on, ctx):
    cap = S["cap"]
    supply = max(1.0, cap * on)
    matched = min(req, supply)
    ratio = req / supply
    pickup = S["p_int"] + S["p_slope"] * max(0.0, ratio - 1.0)
    pickup = _safe(pickup, 0.0, 35.0)
    cr = S["c_int"] + S["c_slope"] * pickup
    if ctx.get("notice") == "roadworks": cr += 0.025
    cr = _safe(cr, 0.0, 0.55)
    return matched * (1.0 - cr), cr, pickup

def _predict(ctx, cf, cc, bf, bc, comp0=None):
    req0, on0 = _levels(ctx, 0.0, 0.0)
    if comp0 is None:
        comp0, _, _ = _complete(req0, on0, ctx)
    ac = max(1.0, req0 * S["aud_c"])
    ab = max(1.0, on0 * S["aud_b"])
    req, on = req0, on0
    for _ in range(3):
        cur_ac = max(1.0, req * S["aud_c"])
        cur_ab = max(1.0, on * S["aud_b"])
        fc = min(1.0, cc / cur_ac) if cf > 0 else 0.0
        fb = min(1.0, bc / cur_ab) if bf > 0 else 0.0
        req, on = _levels(ctx, cf * fc, bf * fb)
    cur_ac = max(1.0, req * S["aud_c"])
    cur_ab = max(1.0, on * S["aud_b"])
    reach_c = min(cc, cur_ac) if cf > 0 else 0.0
    reach_b = min(bc, cur_ab) if bf > 0 else 0.0
    comp, _, _ = _complete(req, on, ctx)
    cost = cf * reach_c * S["red_c"] + bf * reach_b * S["red_b"]
    application = cf * cc + bf * bc
    profit = 700.0 * (comp - comp0) - cost
    return {"profit": profit, "cost": cost, "app": application,
            "req": req, "on": on, "comp": comp}

def _ctx(obs, cell, day):
    k = _key(cell)
    a = S["anchor"].get(k, {})
    c = dict(cell)
    c["idx"] = IDX.get(k, 0)
    c["day"] = day
    c["anchor_req"] = max(1.0, _num(a.get("req"), _num(cell.get("recent_requests"), 1000)))
    c["anchor_on"] = max(1.0, _num(a.get("on"), max(_num(cell.get("recent_online"), 500), _num(cell.get("driver_plans"), 500))))
    c["anchor_comp"] = max(1.0, _num(a.get("comp"), _num(cell.get("recent_completed"), 1000)))
    lr = (obs.get("last_receipt") or {})
    flow = 0.0
    for r in lr.get("cells", []):
        if _key(r) == k:
            flow = math.log((_num(r.get("arrivals"), 0) + _num(r.get("empty_departures"), 0) + 20.0) / (c["anchor_on"] + 20.0))
            break
    c["flow"] = _safe(flow, -3.0, 3.0)
    return c

def _record(obs, day):
    lr = obs.get("last_receipt")
    if not lr or not S["last_action"]: return
    pb = S["prev_board"]
    for r in lr.get("cells", []):
        k = _key(r)
        old = pb.get(k, {})
        act = S["last_action"].get(k, {})
        c = dict(old)
        c.update({"zone": k[0], "slot": k[1], "idx": IDX.get(k, 0), "day": max(1, day - 1)})
        a = S["anchor"].get(k, {})
        c["anchor_req"] = max(1.0, _num(a.get("req"), _num(r.get("requests"), 1000)))
        c["anchor_on"] = max(1.0, _num(a.get("on"), _num(r.get("online"), 500)))
        c["anchor_comp"] = max(1.0, _num(a.get("comp"), _num(r.get("completed"), 1000)))
        c["flow"] = _safe(math.log((_num(r.get("arrivals"), 0) + _num(r.get("empty_departures"), 0) + 20.0) / (c["anchor_on"] + 20.0)), -3.0, 3.0)
        h = {"ctx": c, "day": max(1, day - 1)}
        for f in ("requests", "online", "completed", "unmatched", "cancelled", "mean_pickup_minutes",
                  "arrivals", "empty_departures", "coupon_reached", "bonus_reached", "coupon_count", "bonus_count",
                  "coupon_cost_fen", "bonus_cost_fen"):
            h[f] = _num(r.get(f), 0)
        h["coupon_fen"] = _num(act.get("coupon_fen"), 0)
        h["bonus_fen"] = _num(act.get("bonus_fen"), 0)
        h["coupon_approved"] = _num(r.get("coupon_approved"), 0)
        h["bonus_approved"] = _num(r.get("bonus_approved"), 0)
        S["hist"].append(h)
    if len(S["hist"]) > 200: S["hist"] = S["hist"][-200:]

def _stats():
    H = S["hist"]
    if not H: return
    caps = []
    for h in H:
        on = _num(h.get("online"), 0); req = _num(h.get("requests"), 1)
        matched = _num(h.get("completed"), 0) + _num(h.get("cancelled"), 0)
        if on > 0 and _num(h.get("unmatched"), 0) > 0.05 * req:
            caps.append(matched / on)
    if caps:
        caps.sort(); med = caps[len(caps) // 2]
        S["cap"] = _safe((S["cap"] * 8.0 + med * len(caps)) / (8.0 + len(caps)), 0.25, 3.0)
    xs = []; ys = []
    for h in H:
        m = _num(h.get("completed"), 0) + _num(h.get("cancelled"), 0)
        if m > 0:
            xs.append(_num(h.get("mean_pickup_minutes"), 0)); ys.append(_num(h.get("cancelled"), 0) / m)
    if len(xs) >= 6:
        n = len(xs); mx = sum(xs) / n; my = sum(ys) / n
        xx = sum((x - mx) ** 2 for x in xs) + 400.0
        xy = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) + 400.0 * 0.004
        sl = _safe(xy / xx, 0.0, 0.03)
        it = _safe(my - sl * mx, 0.0, 0.30)
        S["c_slope"] = 0.6 * S["c_slope"] + 0.4 * sl
        S["c_int"] = 0.6 * S["c_int"] + 0.4 * it
    px = []; py = []
    for h in H:
        on = max(1.0, _num(h.get("online"), 1)); req = _num(h.get("requests"), 1)
        px.append(req / max(1.0, S["cap"] * on)); py.append(_num(h.get("mean_pickup_minutes"), 0))
    if len(px) >= 6:
        n = len(px); mx = sum(px) / n; my = sum(py) / n
        xx = sum((x - mx) ** 2 for x in px) + 20.0
        xy = sum((x - mx) * (y - my) for x, y in zip(px, py)) + 20.0 * 3.0
        sl = _safe(xy / xx, 0.0, 20.0); it = _safe(my - sl * mx, 0.0, 20.0)
        S["p_slope"] = 0.7 * S["p_slope"] + 0.3 * sl
        S["p_int"] = 0.7 * S["p_int"] + 0.3 * it
    for typ, base, key in (("c", "requests", "aud_c"), ("b", "online", "aud_b")):
        vals = []
        for h in H:
            ap = _num(h.get(typ + "oupon_approved") if typ == "c" else h.get("bonus_approved"), 0)
            re = _num(h.get("coupon_reached") if typ == "c" else h.get("bonus_reached"), 0)
            den = max(1.0, _num(h.get(base), 1))
            if ap > 1.02 * re and re > 0: vals.append(re / den)
        if vals:
            vals.sort(); v = vals[len(vals) // 2]
            S[key] = _safe((S[key] * 8.0 + v * len(vals)) / (8.0 + len(vals)), 0.15, 4.0)
    for typ, rk, ck, sk in (("c", "coupon_reached", "coupon_count", "red_c"),
                            ("b", "bonus_reached", "bonus_count", "red_b")):
        num = sum(_num(h.get(ck), 0) for h in H)
        den = sum(_num(h.get(rk), 0) for h in H)
        S[sk] = _safe((S[sk] * 300.0 + num) / (300.0 + den), 0.02, 1.5)
    S["theta_r"] = _fit("r")
    S["theta_o"] = _fit("o")
    # Empirical incremental-completion return per paid incentive cent.
    # Use no-action cells in the same day/slot as a local control whenever available.
    byday = {}
    for h in H: byday.setdefault(h["day"], []).append(h)
    for typ, fld, paidfld, out in (("c", "coupon_fen", "coupon_cost_fen", "roi_c"),
                                   ("b", "bonus_fen", "bonus_cost_fen", "roi_b")):
        vals = []
        for d, hs in byday.items():
            ctrl = [h["ctx"].get("slot")]
            controls = {}
            for h in hs:
                controls.setdefault(h["ctx"].get("slot"), []).append(h)
            for h in hs:
                paid = _num(h.get(paidfld), 0)
                face = _num(h.get(fld), 0)
                if paid < 10000 or face <= 0: continue
                # predict zero-incentive completion using fitted structural model
                c = h["ctx"]
                req0, on0 = _levels(c, 0.0, 0.0)
                comp0, _, _ = _complete(req0, on0, c)
                inc = _num(h.get("completed"), 0) - comp0
                # shrink by external-condition uncertainty
                vals.append((700.0 * inc - paid) / paid)
        if vals:
            vals.sort()
            med = vals[len(vals)//2]
            S[out] = vals[-30:]
            S[out + "_med"] = med if out + "_med" not in S else 0.7 * S[out + "_med"] + 0.3 * med
    nc = len(S["roi_c"]); nb = len(S["roi_b"])
    mc = S.get("roi_c_med", -1.0); mb = S.get("roi_b_med", -1.0)
    conf = min(1.0, (nc + nb) / 20.0)
    gain = max(0.0, max(mc, mb))
    S["scale"] = _safe(1.0 + conf * min(2.5, gain * 1.5), 0.5, 4.0)

def _candidates(ctx):
    req0, on0 = _levels(ctx, 0.0, 0.0)
    comp0, _, _ = _complete(req0, on0, ctx)
    rc = _num(ctx.get("rival_coupon_fen"), 0)
    rb = _num(ctx.get("rival_bonus_fen"), 0)
    fc = sorted(set([0, 60, 140, 260, 400, 650, int(_safe(rc + 60, 60, 650))]))
    fb = sorted(set([0, 60, 140, 260, 400, 650, int(_safe(rb + 60, 60, 650))]))
    fr = (0.0, 0.10, 0.25, 0.50, 1.0)
    cc_t = [0] + [int(req0 * S["aud_c"] * f) for f in fr[1:]]
    bc_t = [0] + [int(on0 * S["aud_b"] * f) for f in fr[1:]]
    out = []
    for cf in fc:
        ccs = [0] if cf == 0 else cc_t[1:]
        for cc in ccs:
            if cc < 1: continue
            for bf in fb:
                bcs = [0] if bf == 0 else bc_t[1:]
                for bc in bcs:
                    if bf and bc < 1: continue
                    p = _predict(ctx, cf, cc, bf, bc, comp0)
                    if p["profit"] <= 0 or p["cost"] <= 0: continue
                    if p["profit"] < 0.1 * p["cost"]: continue
                    p.update({"cf": cf, "cc": cc, "bf": bf, "bc": bc})
                    p["eff"] = p["profit"] / ((p["cost"] + 60000.0) ** 0.78)
                    out.append(p)
    out.sort(key=lambda p: p["eff"], reverse=True)
    return out[:70], comp0

def _mk_offer(k, cf, cc, bf, bc):
    o = {"zone": k[0], "slot": k[1]}
    if cf > 0 and cc > 0:
        o["coupon_fen"] = int(cf); o["coupon_count"] = int(cc)
    if bf > 0 and bc > 0:
        o["bonus_fen"] = int(bf); o["bonus_count"] = int(bc)
    return o

def _actmap(offers):
    return {_key(o): o for o in offers}

def _clamp(offers, avail, bal):
    cap = min(max(0, _num(avail, 0)), max(0, _num(bal, 0)) if bal is not None else max(0, _num(avail, 0)))
    total = 0
    for o in offers:
        total += _num(o.get("coupon_fen"), 0) * _num(o.get("coupon_count"), 0)
        total += _num(o.get("bonus_fen"), 0) * _num(o.get("bonus_count"), 0)
    hard = max(0, _num(avail, 0))
    limit = min(hard, cap)
    if total > limit and total > 0:
        f = limit / total * 0.995
        for o in offers:
            for fk, ck in (("coupon_fen", "coupon_count"), ("bonus_fen", "bonus_count")):
                if ck in o:
                    o[ck] = int(max(0, min(MAXINT, math.floor(_num(o[ck], 0) * f))))
    # final exact hard check
    tot = sum(_num(o.get("coupon_fen"), 0) * _num(o.get("coupon_count"), 0) + _num(o.get("bonus_fen"), 0) * _num(o.get("bonus_count"), 0) for o in offers)
    if tot > hard:
        acc = 0
        for o in offers:
            for fk, ck in (("coupon_fen", "coupon_count"), ("bonus_fen", "bonus_count")):
                if ck not in o: continue
                val = int(o[ck]); face = int(o.get(fk, 0))
                room = max(0, hard - acc) // max(1, face)
                nv = min(val, room)
                o[ck] = nv; acc += nv * face
    for o in offers:
        if o.get("coupon_fen", 0) <= 0 or o.get("coupon_count", 0) <= 0:
            o.pop("coupon_fen", None); o.pop("coupon_count", None)
        if o.get("bonus_fen", 0) <= 0 or o.get("bonus_count", 0) <= 0:
            o.pop("bonus_fen", None); o.pop("bonus_count", None)
    return offers

def _day1(obs, ctxs):
    avail = _num(obs.get("available_fen"), 0)
    bal = _num(obs.get("incentive_balance_fen"), avail)
    offers = []
    # modest, informative two-sided probes; activation/response is learned from receipts
    pats = [(0, 0, 0, 0), (1, .08, 0, 0), (0, 0, 1, .08), (2, .06, 2, .06),
            (1, .12, 0, 0), (0, 0, 1, .12), (2, .10, 0, 0), (0, 0, 2, .10), (1, .06, 1, .06)]
    levels = (0, 120, 220)
    for i, k in enumerate(CELLS):
        c = ctxs[k]
        req0, on0 = _levels(c, 0.0, 0.0)
        rc = _num(c.get("rival_coupon_fen"), 0); rb = _num(c.get("rival_bonus_fen"), 0)
        pc, fc, pb, fb = pats[i]
        cf = min(320, levels[pc] + int(.25 * min(rc, 400))) if pc else 0
        bf = min(320, levels[pb] + int(.25 * min(rb, 400))) if pb else 0
        cc = int(req0 * S["aud_c"] * fc) if cf else 0
        bc = int(on0 * S["aud_b"] * fb) if bf else 0
        offers.append(_mk_offer(k, cf, cc, bf, bc))
    return _clamp(offers, avail, bal)

def _explore_candidate(ctx, i, day, cf=None, cc=None, bf=None, bc=None):
    req0, on0 = _levels(ctx, 0.0, 0.0)
    comp0, _, _ = _complete(req0, on0, ctx)
    grid = (60, 130, 220, 330, 450)
    fr = (.06, .14, .28, .50)
    if cf is None: cf = grid[(i * 2 + day) % len(grid)]
    if bf is None: bf = grid[(i * 3 + day * 2 + 1) % len(grid)]
    if cc is None: cc = int(req0 * S["aud_c"] * fr[(i + day) % len(fr)])
    if bc is None: bc = int(on0 * S["aud_b"] * fr[(i * 2 + day) % len(fr)])
    p = _predict(ctx, cf, cc, bf, bc, comp0)
    p.update({"cf": cf, "cc": cc, "bf": bf, "bc": bc, "eff": 0.0})
    return p

def _choose(obs, ctxs, day):
    avail = _num(obs.get("available_fen"), 0)
    bal = _num(obs.get("incentive_balance_fen"), avail)
    rem = max(1, 15 - day)
    if day == 1: return _day1(obs, ctxs)
    B = min(avail * 0.9, bal * 1.35 * S["scale"] / rem, 4000000.0 * S["scale"])
    A_cap = min(avail, bal) * 0.95
    cand = {}
    for k in CELLS: cand[k], _ = _candidates(ctxs[k])
    forced = {}
    # Early controlled probes; rotate cells to cover contexts.
    if day <= 3:
        for t in range(2):
            k = CELLS[(day * 3 + t * 4) % 9]
            forced[k] = {"cf": 0, "cc": 0, "bf": 0, "bc": 0,
                         "profit": 0.0, "cost": 0.0, "app": 0.0, "eff": 0.0}
        for t in range(3):
            k = CELLS[(day * 2 + t * 3 + 1) % 9]
            if k in forced: continue
            if t % 2 == 0:
                q = _explore_candidate(ctxs[k], CELLS.index(k), day)
                p = _predict(ctxs[k], q["cf"], q["cc"], 0, 0)
                p.update({"cf": q["cf"], "cc": q["cc"], "bf": 0, "bc": 0, "eff": 0.0})
                forced[k] = p
            else:
                q = _explore_candidate(ctxs[k], CELLS.index(k), day)
                p = _predict(ctxs[k], 0, 0, q["bf"], q["bc"])
                p.update({"cf": 0, "cc": 0, "bf": q["bf"], "bc": q["bc"], "eff": 0.0})
                forced[k] = p
    elif day % 2 == 1 and day >= 5:
        k = CELLS[(day * 5) % 9]
        forced[k] = {"cf": 0, "cc": 0, "bf": 0, "bc": 0,
                     "profit": 0.0, "cost": 0.0, "app": 0.0, "eff": 0.0}
    chosen = {}
    cost_used = app_used = 0.0
    for k, p in forced.items():
        if p["app"] <= A_cap - app_used and p["cost"] <= B - cost_used:
            chosen[k] = p; cost_used += p["cost"]; app_used += p["app"]
    # Greedy marginal upgrades, one candidate per cell.
    free = [k for k in CELLS if k not in chosen]
    while free:
        best = None; bk = None; bs = -1e18
        for k in free:
            cur = chosen.get(k, {"profit": 0.0, "cost": 0.0, "app": 0.0})
            for p in cand[k]:
                dc = p["cost"] - cur["cost"]; da = p["app"] - cur["app"]
                dp = p["profit"] - cur["profit"]
                if dp <= 0 or dc < 0 or da < 0: continue
                if cost_used + dc > B or app_used + da > A_cap: continue
                sc = dp / ((dc + 60000.0) ** 0.78)
                if sc > bs: bs = sc; best = p; bk = k
        if best is None: break
        cost_used += best["cost"] - chosen.get(bk, {"cost": 0.0})["cost"]
        app_used += best["app"] - chosen.get(bk, {"app": 0.0})["app"]
        chosen[bk] = best
        free.remove(bk)
    offers = []
    for k in CELLS:
        p = chosen.get(k, {})
        offers.append(_mk_offer(k, int(p.get("cf", 0)), int(p.get("cc", 0)),
                                int(p.get("bf", 0)), int(p.get("bc", 0))))
    return _clamp(offers, avail, bal)

def decide(observation):
    try:
        obs = observation if isinstance(observation, dict) else {}
        day = int(_num(obs.get("round"), 1))
        board = obs.get("board") or []
        if not S["anchor"]:
            for c in board:
                k = _key(c)
                S["anchor"][k] = {
                    "req": max(1.0, _num(c.get("recent_requests"), 1000)),
                    "on": max(1.0, max(_num(c.get("recent_online"), 500), _num(c.get("driver_plans"), 500))),
                    "comp": max(1.0, _num(c.get("recent_completed"), 1000)),
                }
        _record(obs, day)
        _stats()
        ctxs = {}
        for c in board:
            k = _key(c)
            if k in IDX: ctxs[k] = _ctx(obs, c, day)
        for k in CELLS:
            if k not in ctxs:
                ctxs[k] = {"zone": k[0], "slot": k[1], "idx": IDX[k], "day": day,
                           "anchor_req": 1000.0, "anchor_on": 1000.0, "anchor_comp": 1000.0,
                           "search_index": 100, "driver_plans": 1000,
                           "rival_coupon_fen": 0, "rival_bonus_fen": 0, "flow": 0.0}
        offers = _choose(obs, ctxs, day)
        S["prev_board"] = {k: ctxs[k] for k in CELLS}
        S["last_action"] = _actmap(offers)
        return {"offers": offers}
    except Exception:
        S["last_action"] = {}
        S["prev_board"] = {}
        return {"offers": []}
