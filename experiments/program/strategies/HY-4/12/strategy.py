# Adaptive three-store group-buying strategy (standard library only)
import math

STORES = ("office", "mall", "street")
MEALS = ("lunch", "dinner", "party")
CONTENTS = ("menu", "visit", "occasion")
REG = (49, 109, 189)
KITCHEN = (2100, 4800, 8800)          # fen per redeemed voucher
SEATS = (1, 2, 4)
PAY = 96                               # fen per yuan of voucher price (4% channel fee)
REPEAT_PAY = 3900
REPEAT_KITCHEN = 1700
DISPLACE = 1200
CROSS = 1600


def _clip(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def _log1p(v):
    return math.log1p(v) if v > -0.999 else -6.9


def _dot(a, b):
    s = 0.0
    for i in range(len(a)):
        s += a[i] * b[i]
    return s


def _dow(day):
    return (day - 1) % 7


def _wtype(day):
    d = _dow(day)
    if d >= 5:
        return 2
    if d == 0:
        return 0
    return 1


def _feature(obs, s, m, c, price, media, network, fatigue=0.0):
    r = obs.get("round", 1)
    di = obs.get("district_index", [100, 100, 100])
    peers = obs.get("peer_prices_yuan", [0, 0, 0])
    through = obs.get("peer_through_day", [0, 0, 0])
    out = obs.get("outstanding", [0, 0, 0])
    d = max(20, float(di[s])) / 100.0
    pp = max(1, int(peers[m]))
    active = 1.0 if int(through[m]) >= r and pp > 0 else 0.0
    anch = pp if active else REG[m]
    price = max(1, int(price))
    wd = _dow(r)
    weekend = 1.0 if wd >= 5 else 0.0
    x = []
    P = []
    L = []

    def add(v, p, lam):
        x.append(float(v)); P.append(float(p)); L.append(float(lam))

    add(1.0, 4.2, 0.20)                                             # scale
    add(_log1p(max(0, media) / 1000.0), 0.70, 2.0)                  # media elasticity
    add(_clip(math.log(REG[m] / price), -1.2, 1.5), 1.30, 2.2)       # discount elasticity
    add(_clip(math.log(d), -1.0, 1.0), 1.00, 2.2)                    # browsing traffic
    add(active, -0.08, 5.0)
    add(active * _clip(math.log(pp / price), -1.0, 1.3), 0.55, 3.5)
    add(1.0 if network else 0.0, 0.15, 5.0)
    add(_log1p(max(0.0, float(out[s])) / 50.0), -0.20, 5.0)         # audience saturation
    add(_clip(fatigue, 0.0, 1.0), -0.35, 6.0)
    add(weekend, 0.0, 6.0)
    add(1.0 if wd == 0 else 0.0, 0.0, 6.0)
    add(1.0 if wd == 4 else 0.0, 0.0, 6.0)
    for k in range(3):
        add(1.0 if s == k else 0.0, 0.0, 6.0)
    for k in range(3):
        add(1.0 if m == k else 0.0, 0.0, 6.0)
    for k in range(3):
        add(1.0 if c == k else 0.0, 0.0, 6.0)
    for k in range(3):
        add(1.0 if (s == k and m == k) else 0.0, 0.08, 7.0)
    for k in range(3):
        add(1.0 if (c == k and m == k) else 0.0, 0.08, 7.0)
    for k in range(3):
        add(1.0 if (s == k and weekend) else 0.0, 0.0, 8.0)
    for k in range(3):
        add(1.0 if (m == k and weekend) else 0.0, 0.0, 8.0)
    for k in range(3):
        add(1.0 if (c == k and network) else 0.0, 0.0, 8.0)
    return x, P, L


def _meta():
    o = {"round": 1, "district_index": [100, 100, 100],
         "peer_prices_yuan": REG, "peer_through_day": [0, 0, 0],
         "outstanding": [0, 0, 0]}
    x, P, L = _feature(o, 0, 0, 0, REG[0], 1000, False)
    return P, L

PRIOR, LAM = _meta()
NF = len(PRIOR)


class State:
    def __init__(self):
        self.obs = {}
        self.actions = {}
        self.samples = []
        self.theta = PRIOR[:]
        self.cov = [1.0 / v for v in LAM]
        self.sigma2 = 0.16
        self.snaps = {}
        self.final = {}
        self.sold_day = {}
        self.age_req = {}
        self.age_redeem = {}
        self.age_repeat = {}
        self.cell = {}
        self.walk_sum = {}
        self.walk_n = {}
        self.arm_n = {}
        self.price_n = {}
        self.last_cash = None
        self.media_total = 0.0
        self.gross_total = 0.0
        self.disp_total = 0.0
        self.cash_track = []
        self.recent = []

S = State()


def _solve(A, b):
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        piv = col
        best = abs(M[col][col])
        for i in range(col + 1, n):
            if abs(M[i][col]) > best:
                best = abs(M[i][col]); piv = i
        if piv != col:
            M[col], M[piv] = M[piv], M[col]
        pv = M[col][col]
        if abs(pv) < 1e-9:
            pv = 1e-9 if pv >= 0 else -1e-9
            M[col][col] = pv
        inv = 1.0 / pv
        for j in range(col, n + 1):
            M[col][j] *= inv
        for i in range(n):
            if i != col:
                f = M[i][col]
                if f:
                    for j in range(col, n + 1):
                        M[i][j] -= f * M[col][j]
    return [M[i][n] for i in range(n)]


def _fit():
    n = NF
    A = [[0.0] * n for _ in range(n)]
    b = [0.0] * n
    for i in range(n):
        A[i][i] = LAM[i]
    for x, y, w in S.samples:
        base = _dot(x, PRIOR)
        yy = y - base
        for i in range(n):
            xi = x[i] * w
            b[i] += xi * yy
            Ai = A[i]
            for j in range(i, n):
                Ai[j] += xi * x[j]
    for i in range(n):
        for j in range(i):
            A[i][j] = A[j][i]
    delta = _solve(A, b)
    S.theta = [PRIOR[i] + delta[i] for i in range(n)]
    S.cov = [1.0 / max(1e-6, A[i][i]) for i in range(n)]
    ss = 0.0; ww = 0.0
    for x, y, w in S.samples:
        e = y - _dot(x, S.theta)
        ss += w * e * e; ww += w
    S.sigma2 = _clip(ss / max(1.0, ww + len(S.samples) * 0.4), 0.04, 0.8)


def _copy_batch(b):
    keys = ("issue_day", "store", "meal", "content", "network", "price_yuan",
            "media_fen", "sold", "requests", "redeemed", "full_refunds",
            "expired_refunds", "cross_store_fen", "repeat_orders",
            "invoiced_fen", "received_fen", "kitchen_fen")
    d = {k: b.get(k, 0) for k in keys}
    d["requested_sessions"] = [[int(v) for v in row] for row in b.get("requested_sessions", [[0, 0]] * 3)]
    d["by_store"] = list(b.get("by_store", [0, 0, 0]))
    d["served_sessions"] = [[int(v) for v in row] for row in b.get("served_sessions", [[0, 0]] * 3)]
    return d


def _add_age(k, age, v):
    S.age_req[k] = S.age_req.get(k, 0) + v


def _update_receipt(obs):
    r = int(obs.get("round", 1))
    rec = obs.get("receipt") or {}
    if r <= 1 or not rec:
        return
    prev = r - 1
    S.media_total += (S.actions.get(prev) or {}).get("media_yuan", 0) * 100.0
    S.gross_total += float(rec.get("payout_fen", 0)) - float(rec.get("kitchen_fen", 0)) - float(rec.get("cross_store_fen", 0))
    S.disp_total += float(rec.get("displacement_fen", 0))
    S.cash_track.append((r, float((S.obs.get(r - 1) or {}).get("cash_fen", 5900000)),
                         float((S.obs.get(r) or {}).get("cash_fen", 5900000))))
    S.recent.append((float(rec.get("displacement_fen", 0)), float(rec.get("payout_fen", 0)),
                     float(rec.get("sold", 0))))
    S.recent = S.recent[-7:]
    sold = int(rec.get("sold", 0))
    S.sold_day[prev] = sold
    a = S.actions.get(prev)
    o = S.obs.get(prev)
    if a and o:
        fatigue = _fatigue(o, prev, a["store"], a["meal"], a["content"])
        x, _, _ = _feature(o, STORES.index(a["store"]), MEALS.index(a["meal"]),
                           CONTENTS.index(a["content"]), a["price_yuan"],
                           a["media_yuan"], a["network"], fatigue)
        lim = int(a["limit"])
        if sold < max(2, lim * 0.97):
            S.samples.append((x, math.log1p(max(0, sold)), 1.0))
        key = (a["store"], a["meal"], a["content"], bool(a["network"]))
        S.arm_n[key] = S.arm_n.get(key, 0) + 1
        pb = int(round(6.0 * a["price_yuan"] / max(1, REG[MEALS.index(a["meal"])])))
        S.price_n[pb] = S.price_n.get(pb, 0) + 1
    # Walk-in pressure by store, session and weekday class
    wr = rec.get("walk_in_requests")
    ss = rec.get("seat_sessions")
    if wr and ss:
        typ = _wtype(prev)
        for st in range(3):
            for se in range(2):
                try:
                    w = float(wr[st][se]); cap = float(ss[st][se])
                except Exception:
                    continue
                ratio = _clip(w / max(1.0, cap), 0.0, 2.0)
                kg = (st, se, -1)
                kt = (st, se, typ)
                kd = (st, se, _dow(prev) + 10)
                for k in (kg, kt, kd):
                    S.walk_sum[k] = S.walk_sum.get(k, 0.0) + ratio
                    S.walk_n[k] = S.walk_n.get(k, 0) + 1
    # Cumulative batch deltas
    for b in rec.get("batches", []) or []:
        d = _copy_batch(b)
        day = int(d["issue_day"])
        old = S.snaps.get(day)
        S.snaps[day] = d
        if old:
            dre = max(0, d["requests"] - old["requests"])
            dred = max(0, d["redeemed"] - old["redeemed"])
            drep = max(0, d["repeat_orders"] - old["repeat_orders"])
            age = prev - day
            if age >= 0:
                S.age_req[age] = S.age_req.get(age, 0) + dre
                S.age_redeem[age] = S.age_redeem.get(age, 0) + dred
                S.age_repeat[age] = S.age_repeat.get(age, 0) + drep
            key = (d["meal"], d["store"], bool(d["network"]))
            arr = S.cell.setdefault(key, [[0.0] * 2 for _ in range(3)])
            gkey = ("all", d["meal"], bool(d["network"]))
            garr = S.cell.setdefault(gkey, [[0.0] * 2 for _ in range(3)])
            for st in range(3):
                for se in range(2):
                    try:
                        v = max(0, d["requested_sessions"][st][se] - old["requested_sessions"][st][se])
                    except Exception:
                        v = 0
                    arr[st][se] += v; garr[st][se] += v
        elif d["requested_sessions"]:
            key = (d["meal"], d["store"], bool(d["network"]))
            arr = S.cell.setdefault(key, [[0.0] * 2 for _ in range(3)])
            gkey = ("all", d["meal"], bool(d["network"]))
            garr = S.cell.setdefault(gkey, [[0.0] * 2 for _ in range(3)])
            for st in range(3):
                for se in range(2):
                    try:
                        v = max(0, d["requested_sessions"][st][se])
                    except Exception:
                        v = 0
                    arr[st][se] += v; garr[st][se] += v
        if prev - day >= 5:
            S.final[day] = d


def _fatigue(obs, r, store, meal, content):
    cnt = 0
    for d in range(max(1, r - 4), r):
        a = S.actions.get(d)
        if a and a["store"] == store and a["meal"] == meal and a["content"] == content:
            cnt += 1
    return cnt / 4.0


def _rates():
    sold = red = rep = full = crossfen = netsold = 0.0
    for b in S.final.values():
        sold += b["sold"]; red += b["redeemed"]; rep += b["repeat_orders"]
        full += b["full_refunds"]; crossfen += b["cross_store_fen"]
        netsold += b["invoiced_fen"] - b["kitchen_fen"] - b["cross_store_fen"]
    request_rate = (red + full + 0.85 * 25.0) / (sold + 25.0)
    redeem_rate = (red + 0.75 * 25.0) / (sold + 25.0)
    repeat_rate = (rep + 0.35 * 30.0) / (max(1.0, red) + 30.0)
    repeat_rate = _clip(repeat_rate, 0.08, 0.85)
    cross_frac = _clip((crossfen / CROSS) / max(1.0, red), 0.0, 0.9)
    emp = netsold / max(1.0, sold)
    a = [S.age_req.get(i, 0) for i in range(1, 5)]
    if sum(a) < 8:
        a = [0.25, 0.30, 0.27, 0.18]
    tot = sum(a)
    age = [v / tot for v in a]
    return {"request": _clip(request_rate, 0.45, 0.98),
            "redeem": _clip(redeem_rate, 0.40, 0.96),
            "repeat": repeat_rate, "cross": cross_frac,
            "age": age, "emp": emp, "mature": len(S.final)}


def _cell_shares(meal, store, network):
    # Prior session affinity by meal, with main-store bias for network vouchers.
    if meal == 0:
        sw = [0.72, 0.28]
    elif meal == 1:
        sw = [0.35, 0.65]
    else:
        sw = [0.25, 0.75]
    if network:
        stw = [0.16, 0.16, 0.16]
        stw[store] = 0.52
    else:
        stw = [0.0, 0.0, 0.0]
        stw[store] = 1.0
    prior = [[stw[st] * sw[se] for se in range(2)] for st in range(3)]
    exact = S.cell.get((MEALS[meal], STORES[store], network))
    glob = S.cell.get(("all", MEALS[meal], network))
    obs = [[0.0] * 2 for _ in range(3)]
    weight = 0.0
    for ar, ww in ((exact, 0.65), (glob, 0.35)):
        if not ar:
            continue
        t = sum(sum(row) for row in ar)
        if t > 0:
            weight += ww * t
            for st in range(3):
                for se in range(2):
                    obs[st][se] += ww * ar[st][se]
    pseudo = 12.0
    out = [[0.0] * 2 for _ in range(3)]
    for st in range(3):
        for se in range(2):
            out[st][se] = pseudo * prior[st][se] + obs[st][se]
    t = sum(sum(row) for row in out)
    return [[v / t for v in row] for row in out]


def _walk_ratio(st, se, day):
    kg = (st, se, -1)
    if S.walk_n.get(kg, 0):
        base = S.walk_sum[kg] / S.walk_n[kg]
    else:
        base = 0.28
    typ = _wtype(day)
    kt = (st, se, typ)
    kd = (st, se, _dow(day) + 10)
    vt = S.walk_sum.get(kt, 0.0) / S.walk_n[kt] if S.walk_n.get(kt, 0) else base
    vd = S.walk_sum.get(kd, 0.0) / S.walk_n[kd] if S.walk_n.get(kd, 0) else vt
    nt = S.walk_n.get(kt, 0); nd = S.walk_n.get(kd, 0)
    a = nt / (nt + 4.0)
    b = nd / (nd + 5.0)
    return _clip(0.6 * ((1 - a) * base + a * vt) + 0.4 * ((1 - b) * vt + b * vd), 0.0, 1.8)


def _project_loads(obs, rates):
    r = int(obs["round"]); age = rates["age"]
    loads = [[[0.0] * 2 for _ in range(3)] for _ in range(4)]
    for day, b in S.snaps.items():
        cur = (r - 1) - day
        sold = b["sold"] or S.sold_day.get(day, 0)
        if sold <= 0:
            continue
        mex = MEALS.index(b["meal"]) if b["meal"] in MEALS else 0
        stx = STORES.index(b["store"]) if b["store"] in STORES else 0
        rem = max(0.0, sold * rates["request"] - b["requests"])
        if rem <= 0:
            continue
        poss = [a for a in range(1, 5) if a > cur]
        norm = sum(age[a - 1] for a in poss)
        if norm <= 0:
            continue
        shares = _cell_shares(mex, stx, bool(b["network"]))
        per = SEATS[mex] + rates["repeat"]
        for j in range(4):
            a = (r + 1 + j) - day
            if a in poss:
                q = rem * age[a - 1] / norm
                for st in range(3):
                    for se in range(2):
                        loads[j][st][se] += q * shares[st][se] * per
    # Capacity cushion for outstanding vouchers whose batch snapshot is stale.
    try:
        outs = [max(0.0, float(v)) for v in obs["outstanding"]]
    except Exception:
        outs = [0.0, 0.0, 0.0]
    seen = sum(max(0.0, b["sold"] - b["requests"]) for d, b in S.snaps.items()
               if 0 <= (r - 1) - d <= 4)
    missing = max(0.0, sum(outs) - seen)
    if missing > 0:
        per = 2.0 + rates["repeat"]
        q = missing * rates["request"] * per
        weights = [(outs[st] + 1.0) * (age[j] + .04) for j in range(4) for st in range(3)]
        tot = sum(weights)
        for j in range(4):
            for st in range(3):
                share = weights[j * 3 + st] / tot
                for se in range(2):
                    loads[j][st][se] += q * share * (0.62 if se == 0 else 0.38)
    return loads


def _capacity(obs, store, network, loads):
    r = int(obs["round"]); sf = obs["seat_forecast"]
    free = phys = walk = 0.0
    elig = range(3) if network else (store,)
    for j in range(4):
        day = r + 1 + j
        for st in elig:
            for se in range(2):
                try:
                    raw = float(sf[j][st][se])
                except Exception:
                    raw = 0.0
                cap = raw * 0.88
                w = _walk_ratio(st, se, day) * raw
                ld = loads[j][st][se]
                p = max(0.0, cap - ld)
                f = max(0.0, p - w)
                free += f; phys += p; walk += min(w, p)
    return free, phys, walk


def _volume_scale(r):
    if r <= 5:
        return 1.0
    gross = max(1.0, S.gross_total); disp = S.disp_total
    ratio = disp / gross
    recent_gross = sum(max(0.0, y[1]) for y in S.recent)
    recent_disp = sum(y[0] for y in S.recent)
    rr = recent_disp / max(1.0, recent_gross) if recent_gross > 0 else 0.0
    z = 0.65 * ratio + 0.35 * rr
    if z > 0.60:
        return 0.35
    if z > 0.40:
        return 0.55
    if z > 0.25:
        return 0.72
    if z > 0.15:
        return 0.88
    sold = sum(S.sold_day.values())
    if r >= 9 and sold > 30 and S.gross_total - S.disp_total - S.media_total < 0:
        return 0.60
    return 1.0


def _capacity_limit(free, phys, walk, meal, price, network, rates, r=1):
    per_seat_gain = (PAY * price - KITCHEN[meal]
                     + rates["repeat"] * (REPEAT_PAY - REPEAT_KITCHEN)
                     - (1600 * rates["cross"] if network else 0.0))
    per_seat_gain /= (SEATS[meal] + rates["repeat"])
    extra = min(walk, max(0.0, phys - free))
    excess_gain = per_seat_gain - DISPLACE
    if excess_gain > 1200:
        u = free + 0.55 * extra
    elif excess_gain > 400:
        u = free + 0.25 * extra
    else:
        u = 0.92 * free
    u = min(u, 0.86 * phys) * (0.94 if network else 0.94)
    per_sold = rates["redeem"] * (SEATS[meal] + rates["repeat"])
    scale = _volume_scale(int(r))
    return int(_clip(scale * u / max(0.2, per_sold), 0, 6000))


def _profit(n, media, meal, price, network, rates, cap):
    free, phys, walk = cap
    n = max(0.0, n)
    per = SEATS[meal] + rates["repeat"]
    served0 = n * rates["redeem"]
    u = served0 * per
    if u <= 0:
        return -media * 100.0, 0.0
    ueff = min(u, 0.95 * phys)
    scale = ueff / u
    served = served0 * scale
    rep = served * rates["repeat"]
    disp = _clip(max(0.0, ueff - free), 0.0, min(ueff, walk))
    gross = (PAY * price * served + REPEAT_PAY * rep
             - KITCHEN[meal] * served - REPEAT_KITCHEN * rep
             - (CROSS * rates["cross"] * served if network else 0.0)
             - DISPLACE * disp)
    return gross - media * 100.0, gross / max(1.0, n)


def _anchor(obs, meal):
    r = int(obs["round"])
    pp = int(obs["peer_prices_yuan"][meal])
    td = int(obs["peer_through_day"][meal])
    if td >= r and pp > 0:
        return pp
    return REG[meal]


def _ucb(x, r, key, pb):
    var = S.sigma2 * sum(S.cov[i] * x[i] * x[i] for i in range(NF))
    k = 0.60 if r <= 7 else (0.40 if r <= 14 else 0.22)
    bonus = k * math.sqrt(max(0.0, var))
    ca = S.arm_n.get(key, 0)
    cp = S.price_n.get(pb, 0)
    bonus += 0.45 * (1.0 / math.sqrt(1.0 + ca)) * max(0.0, 1.0 - r / 25.0)
    bonus += 0.30 * (1.0 / math.sqrt(1.0 + cp)) * max(0.0, 1.0 - r / 25.0)
    return _clip(bonus, 0.0, 1.4)


def _media_scale():
    # Estimate marginal ad response from early same-offer, varying-spend trials.
    pts = []
    for d in (1, 2, 3):
        a = S.actions.get(d); o = S.obs.get(d)
        sold = S.sold_day.get(d)
        if not a or not o or sold is None:
            continue
        anch = _anchor(o, MEALS.index(a["meal"]))
        try:
            di = float(o["district_index"][STORES.index(a["store"])]) / 100.0
        except Exception:
            di = 1.0
        adj = max(1.0, float(sold)) / max(.2, di) * (max(1, a["price_yuan"]) / max(1, anch)) ** 1.5
        pts.append((math.log1p(max(0, a["media_yuan"]) / 1000.0), math.log(adj)))
    if len(pts) < 2:
        return 1.0
    mx = sum(x for x, y in pts) / len(pts)
    my = sum(y for x, y in pts) / len(pts)
    num = sum((x - mx) * (y - my) for x, y in pts)
    den = sum((x - mx) ** 2 for x, y in pts)
    if den < .01:
        return 1.0
    alpha = _clip(num / den, 0.02, 1.0)
    return _clip(alpha / 0.42, 0.25, 1.6)


def _spend_cap(obs):
    r = int(obs["round"])
    cash = float(obs.get("cash_fen", 0))
    out = sum(float(v) for v in obs.get("outstanding", [0, 0, 0]))
    reserve = min(2500000.0, max(300000.0, out * 1200.0))
    avail = max(0.0, cash - reserve)
    frac = 0.55 if r <= 7 else (0.70 if r <= 15 else (0.88 if r <= 19 else 0.97))
    cap = avail * frac / 100.0
    cap = min(cap, max(0.0, 4800000.0 - S.media_total) / 100.0)
    # Empirical profitability guard: cumulative contribution before media should
    # grow faster than cumulative media spend, otherwise throttle advertising.
    if r >= 7:
        contrib = S.gross_total - S.disp_total
        # Target: cumulative media no more than ~55% of cumulative operating contribution.
        allowance = max(0.0, 0.45 * contrib - S.media_total) / max(1.0, 22.0 - r)
        cap = min(cap, allowance / 100.0)
    if r >= 10:
        contrib = S.gross_total - S.disp_total
        if contrib < 1.45 * S.media_total:
            cap *= 0.55
        elif contrib < 2.0 * S.media_total:
            cap *= 0.80
    return int(_clip(cap, 0, 16000))


def _safe_action(obs):
    cash = max(0, int(obs.get("cash_fen", 0)))
    media = min(500, cash // 100)
    return {"store": "office", "meal": "lunch", "content": "menu",
            "price_yuan": 42, "media_yuan": media, "limit": 20,
            "network": False}


def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        return _safe_action(observation if isinstance(observation, dict) else {})


def _decide(obs):
    r = int(obs.get("round", 1))
    _update_receipt(obs)
    _fit()
    S.obs[r] = {k: obs.get(k) for k in ("round", "cash_fen", "outstanding",
                "peer_prices_yuan", "peer_through_day", "district_index")}
    rates = _rates()
    loads = _project_loads(obs, rates)
    cap_spend = _spend_cap(obs)
    # First three rounds: same offer at three media levels to identify ad elasticity.
    if r <= 3:
        meal, store, cont, net = 0, 0, 0, False
        anch = _anchor(obs, meal)
        price = int(round(0.82 * anch))
        price = max(price, int(math.ceil((KITCHEN[meal] / 100.0 + 5.0) / 0.96)))
        free, phys, walk = _capacity(obs, store, net, loads)
        lim = int(_capacity_limit(free, phys, walk, meal, price, net, rates, r) * 1.25)
        lim = max(lim, 15)
        media = (800, 2400, 7200)[r - 1]
        media = min(media, cap_spend)
        a = {"store": STORES[store], "meal": MEALS[meal], "content": CONTENTS[cont],
             "price_yuan": int(price), "media_yuan": int(media), "limit": int(lim),
             "network": bool(net)}
        S.actions[r] = a
        return a
    media_grid = (0, 100, 300, 600, 1000, 1600, 2500, 4000, 6500,
                  10000, 16000, 26000)
    soft_max = int((4000 if r <= 8 else (10000 if r <= 14 else 16000)) * _media_scale())
    media_grid = tuple(m for m in media_grid if m <= min(cap_spend, soft_max))
    if not media_grid:
        media_grid = (0,)
    price_fracs = (0.65, 0.75, 0.85, 0.92, 1.00, 1.05)
    best_score = -1e18
    best = None
    for store in range(3):
        for meal in range(3):
            anch = _anchor(obs, meal)
            floor = int(math.ceil((KITCHEN[meal] / 100.0 + 4.0) / 0.96))
            prices = sorted(set(_clip(max(floor, int(round(f * anch))), floor, max(floor + 1, int(round(1.05 * REG[meal])))) for f in price_fracs))
            for cont in range(3):
                for net in (False, True):
                    fatigue = _fatigue(obs, r, STORES[store], MEALS[meal], CONTENTS[cont])
                    key = (STORES[store], MEALS[meal], CONTENTS[cont], net)
                    free, phys, walk = _capacity(obs, store, net, loads)
                    cap = (free, phys, walk)
                    for price in prices:
                        lim = _capacity_limit(free, phys, walk, meal, price, net, rates, r)
                        if lim <= 0:
                            continue
                        pb = int(round(6.0 * price / max(1, REG[meal])))
                        bscore = -1e18
                        bmedia = 0
                        for media in media_grid:
                            x, _, _ = _feature(obs, store, meal, cont, price, media, net, fatigue)
                            mu = _dot(x, S.theta)
                            unc = _ucb(x, r, key, pb)
                            mean = math.exp(_clip(mu, -3.0, 10.5)) - 1.0
                            low = math.exp(_clip(mu - 0.65 * unc, -3.0, 10.5)) - 1.0
                            up = math.exp(_clip(mu + unc, -3.0, 10.5)) - 1.0
                            n = min(0.70 * mean + 0.30 * low, lim)
                            pr, unit = _profit(n, media, meal, price, net, rates, cap)
                            explore = 0.13 * max(0.0, min(up, lim) - n) * max(0.0, unit)
                            sc = pr + explore
                            if sc > bscore:
                                bscore = sc; bmedia = media
                        if bscore > best_score:
                            best_score = bscore
                            best = {"store": STORES[store], "meal": MEALS[meal],
                                    "content": CONTENTS[cont], "price_yuan": int(price),
                                    "media_yuan": int(bmedia), "limit": int(lim),
                                    "network": bool(net)}
    if best is None or best_score < -500000 and r < 18:
        # Guarantee some exploration if the fitted model is pessimistic.
        meal, store, cont, net = 0, 0, 0, False
        price = max(30, int(round(0.8 * _anchor(obs, meal))))
        free, phys, walk = _capacity(obs, store, net, loads)
        lim = _capacity_limit(free, phys, walk, meal, price, net, rates, r)
        best = {"store": STORES[store], "meal": MEALS[meal], "content": CONTENTS[cont],
                "price_yuan": int(price), "media_yuan": int(min(1000, cap_spend)),
                "limit": int(lim), "network": False}
    if best["media_yuan"] < 300 and r <= 8 and cap_spend >= 300:
        best["media_yuan"] = 300
    best["media_yuan"] = min(best["media_yuan"], cap_spend,
                             int(max(0, obs.get("cash_fen", 0)) // 100))
    best["price_yuan"] = int(max(1, best["price_yuan"]))
    best["limit"] = int(max(1, best["limit"]))
    best["media_yuan"] = int(max(0, min(best["media_yuan"],
                                        cap_spend,
                                        max(0, int(obs.get("cash_fen", 0))) // 100)))
    S.actions[r] = best
    return best
