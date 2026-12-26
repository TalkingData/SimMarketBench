"""Adaptive store-live strategy (standard library only)."""
import math

ITEMS = ("tee", "shirt", "jacket", "trousers", "skirt", "vest")
DEMOS = ("overview", "fit", "fabric", "styling")
P0 = {"tee": 99, "shirt": 179, "jacket": 329, "trousers": 229,
      "skirt": 169, "vest": 139}
COST = {"tee": 37, "shirt": 76, "jacket": 158, "trousers": 94,
        "skirt": 62, "vest": 51}
# daily, commuting, styling / matching appeal
APPEAL = {
    "tee": (0.80, 0.10, 0.10), "shirt": (0.18, 0.72, 0.10),
    "jacket": (0.08, 0.80, 0.12), "trousers": (0.32, 0.55, 0.13),
    "skirt": (0.58, 0.20, 0.22), "vest": (0.58, 0.20, 0.22),
}
NF = 20
PRIOR = [math.log(0.055), 2.7, 0.35, -0.18, 0.08, 0.05, 0.10,
         0.0, 0.0, 0.0, 0.0, 0.0, 0.28, 0.18, -0.10, 0.12,
         0.25, -0.06, 0.12, 0.55]
PREC = [3.0, 1.5, 2.0, 2.0, 4.0, 4.0, 4.0,
        2.0, 2.0, 2.0, 2.0, 2.0, 3.0, 3.0, 4.0, 4.0,
        4.0, 4.0, 4.0, 1.5]
NR = 8
RPRIOR = [math.log(0.55), 0.05, 0.03, 0.08, -0.02, 0.08, 0.10, -0.05]
RPREC = [4.0, 4.0, 4.0, 4.0, 4.0, 4.0, 4.0, 4.0]
PMULTS = (0.72, 0.80, 0.86, 0.94, 1.00, 1.06, 1.14, 1.22)
CFRACS = (0.0, 0.05, 0.10, 0.16, 0.24)
S = {"hist": [], "peer0": None, "size_mix": [0.30, 0.50, 0.20],
     "beta": None, "inv": None, "rbeta": None, "rinv": None,
     "last_action": None}


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def _shares(a, smooth=1.0):
    try:
        v = [max(0.0, float(x)) + smooth for x in a[:3]]
    except Exception:
        v = [1.0, 1.0, 1.0]
    while len(v) < 3:
        v.append(1.0)
    t = sum(v)
    return [x / t for x in v]


def _rack(obs):
    r = obs.get("rack") or {}
    out = {}
    for it in ITEMS:
        try:
            v = [max(0, int(float(x))) for x in (r.get(it) or [0, 0, 0])[:3]]
        except Exception:
            v = [0, 0, 0]
        while len(v) < 3:
            v.append(0)
        out[it] = v
    return out


def _peers(obs):
    try:
        p = [max(0.0, float(x)) for x in (obs.get("peer_prices_yuan") or [0, 0])[:2]]
    except Exception:
        p = [0.0, 0.0]
    while len(p) < 2:
        p.append(0.0)
    return p


def _context(obs, receipt):
    peers = _peers(obs)
    if S["peer0"] is None:
        S["peer0"] = max(1.0, 0.5 * (peers[0] + peers[1])) if max(peers) > 0 else 200.0
    pf = _clamp((0.5 * (peers[0] + peers[1])) / S["peer0"], 0.72, 1.40)
    featured = obs.get("featured")
    if featured not in P0:
        featured = "tee"
    # A comparable competitor quote, rescaled to the value of the offered goods.
    pavg = 0.5 * (peers[0] + peers[1])
    return {
        "round": int(obs.get("round") or len(S["hist"]) + 1),
        "rounds": int(obs.get("rounds") or 18),
        "online": max(1, int(obs.get("online") or 1)),
        "new_visitors": max(0, int(obs.get("new_visitors") or 0)),
        "featured": featured, "rack": _rack(obs), "peers": peers,
        "peer_factor": pf, "pavg": pavg,
        "q": _shares((receipt or {}).get("questions"), 1.0),
        "sq": _shares((receipt or {}).get("size_questions"), 1.0),
        "size_mix": list(S["size_mix"]),
        "last_item": (S["last_action"] or {}).get("item"),
    }


def _anchor(ctx, item, pair):
    base = P0[item] + (P0[pair] if pair else 0)
    return max(1.0, base * ctx["peer_factor"])


def _competitor_ref(ctx, item, pair):
    base = P0[item] + (P0[pair] if pair else 0)
    ref = ctx["pavg"] * base / max(1.0, S["peer0"] or 200.0)
    return _clamp(ref, 0.35 * base, 2.5 * base)


def _align(ctx, item, pair, demo):
    q = ctx["q"]
    a = APPEAL[item]
    if pair:
        b = APPEAL[pair]
        a = (0.38 * a[0] + 0.38 * b[0], 0.38 * a[1] + 0.38 * b[1],
             0.38 * a[2] + 0.38 * b[2] + 0.24)
    group = sum(a[k] * q[k] for k in range(3))
    group = _clamp((group - 0.27) / 0.40, -0.8, 1.4)
    sq = ctx["sq"]
    concentration = max(sq)
    if demo == "styling":
        da = q[2] - 0.25
    elif demo == "fit":
        da = (concentration - 0.34) * 1.3 + q[0] * 0.10
    elif demo == "fabric":
        da = (P0[item] / 330.0) * 0.35 + q[1] * 0.16 - 0.17
    else:
        da = 0.10 - 0.5 * max(0.0, concentration - 0.4)
    return group, _clamp(da * 2.0, -0.7, 1.2), group


def _stock(ctx, item, pair):
    a = ctx["rack"].get(item, [0, 0, 0])
    if pair:
        b = ctx["rack"].get(pair, [0, 0, 0])
        return [min(a[k], b[k]) for k in range(3)]
    return list(a)


def _size_meta(ctx, item, pair):
    st = _stock(ctx, item, pair)
    total = sum(st)
    if total <= 0:
        return st, 0.0, 0.5
    ss = [x / total for x in st]
    mix = ctx["size_mix"]
    shortfall = sum(max(0.0, mix[k] - ss[k]) for k in range(3))
    adequacy = _clamp(1.0 - shortfall, 0.0, 1.0)
    return st, adequacy, _clamp(shortfall, 0.0, 1.0)


def _features(ctx, a):
    item, pair, demo = a["item"], a.get("pair"), a["demo"]
    paid = a["price_yuan"] - a["coupon_yuan"]
    anchor = _anchor(ctx, item, pair)
    cref = _competitor_ref(ctx, item, pair)
    group, dalign, _ = _align(ctx, item, pair, demo)
    _, adequacy, _ = _size_meta(ctx, item, pair)
    cf = a["coupon_yuan"] / max(1.0, a["price_yuan"])
    x = [0.0] * NF
    x[0] = 1.0
    x[1] = _clamp((anchor - paid) / anchor, -1.5, 1.5)
    x[2] = cf
    x[3] = 1.0 if pair else 0.0
    x[4] = 1.0 if demo == "fit" else 0.0
    x[5] = 1.0 if demo == "fabric" else 0.0
    x[6] = 1.0 if demo == "styling" else 0.0
    for k, it in enumerate(ITEMS[1:]):
        x[7 + k] = 1.0 if item == it else 0.0
    x[12] = group
    x[13] = dalign
    x[14] = (ctx["round"] - 9.5) / 9.0
    x[15] = adequacy - 0.75
    x[16] = ctx["peer_factor"] - 1.0
    x[17] = 1.0 if item == ctx["last_item"] else 0.0
    x[18] = 1.0 if (pair and demo == "styling") else 0.0
    x[19] = _clamp((cref - paid) / anchor, -2.0, 2.0)
    return x


def _rfeatures(ctx, a):
    demo = a["demo"]
    _, _, group = _align(ctx, a["item"], a.get("pair"), demo)
    cf = a["coupon_yuan"] / max(1.0, a["price_yuan"])
    return [1.0, 1.0 if demo == "fit" else 0.0,
            1.0 if demo == "fabric" else 0.0,
            1.0 if demo == "styling" else 0.0,
            1.0 if a.get("pair") else 0.0, cf, group,
            (ctx["round"] - 9.5) / 9.0]


def _solve(A, b):
    n = len(b)
    M = [list(A[i]) + [b[i]] for i in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda i: abs(M[i][c]))
        if abs(M[p][c]) < 1e-10:
            M[c][c] += 1e-6
            p = c
        M[c], M[p] = M[p], M[c]
        pv = M[c][c]
        for j in range(c, n + 1):
            M[c][j] /= pv
        for i in range(n):
            if i != c and abs(M[i][c]) > 1e-14:
                f = M[i][c]
                for j in range(c, n + 1):
                    M[i][j] -= f * M[c][j]
    return [M[i][n] for i in range(n)]


def _inverse(A):
    n = len(A)
    M = [list(A[i]) + [1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda i: abs(M[i][c]))
        if abs(M[p][c]) < 1e-10:
            M[c][c] += 1e-6
            p = c
        M[c], M[p] = M[p], M[c]
        pv = M[c][c]
        for j in range(c, 2 * n):
            M[c][j] /= pv
        for i in range(n):
            if i != c and abs(M[i][c]) > 1e-14:
                f = M[i][c]
                for j in range(c, 2 * n):
                    M[i][j] -= f * M[c][j]
    return [row[n:] for row in M]


def _ridge(samples, prior, prec):
    n = len(prior)
    A = [[prec[i] if i == j else 0.0 for j in range(n)] for i in range(n)]
    b = [prec[i] * prior[i] for i in range(n)]
    for x, y, w in samples:
        for i in range(n):
            if x[i] == 0.0:
                continue
            b[i] += w * x[i] * y
            xi = w * x[i]
            Ai = A[i]
            for j in range(n):
                if x[j] != 0.0:
                    Ai[j] += xi * x[j]
    inv = _inverse(A)
    beta = [sum(inv[i][j] * b[j] for j in range(n)) for i in range(n)]
    return beta, inv


def _fit():
    cs, rs = [], []
    for h in S["hist"]:
        o = h.get("outcome")
        if not o:
            continue
        ctx, a = h["ctx"], h["action"]
        orders = max(0, int(o.get("orders") or 0))
        exposure = max(1.0, float(ctx["online"]))
        y = math.log((orders + 0.5) / exposure)
        # mild weighting: high-order observations are less noisy in log space
        w = 0.75 + 0.25 * min(1.0, orders / 20.0)
        cs.append((_features(ctx, a), y, w))
        stayed = max(0, int(o.get("stayed") or 0))
        denom = max(1.0, ctx["online"] - orders + 1.0)
        ry = math.log((stayed + 1.0) / denom)
        rs.append((_rfeatures(ctx, a), _clamp(ry, -3.0, 0.2), 1.0))
    if cs:
        S["beta"], S["inv"] = _ridge(cs, PRIOR, PREC)
    else:
        S["beta"], S["inv"] = list(PRIOR), _inverse([[PREC[i] if i == j else 0.0 for j in range(NF)] for i in range(NF)])
    if rs:
        S["rbeta"], S["rinv"] = _ridge(rs, RPRIOR, RPREC)
    else:
        S["rbeta"], S["rinv"] = list(RPRIOR), _inverse([[RPREC[i] if i == j else 0.0 for j in range(NR)] for i in range(NR)])


def _dot(a, b):
    return sum(a[i] * b[i] for i in range(len(a)))


def _quad(inv, x):
    return max(0.0, sum(x[i] * inv[i][j] * x[j] for i in range(len(x)) for j in range(len(x))))


def _novelty(ctx, a, r):
    hist = S["hist"]
    ci = cd = cp = ce = cc = 0
    pm = (a["price_yuan"] - a["coupon_yuan"]) / _anchor(ctx, a["item"], a.get("pair"))
    bucket = min(7, max(0, int((pm - 0.6) / 0.14)))
    cf = a["coupon_yuan"] / max(1, a["price_yuan"])
    has_pair = bool(a.get("pair"))
    for h in hist:
        b = h["action"]
        hc = h["ctx"]
        if b.get("item") == a["item"]:
            ci += 1
        if b.get("demo") == a["demo"]:
            cd += 1
        if bool(b.get("pair")) == has_pair:
            cp += 1
        paid = b["price_yuan"] - b["coupon_yuan"]
        hpm = paid / _anchor(hc, b["item"], b.get("pair"))
        if min(7, max(0, int((hpm - 0.6) / 0.14))) == bucket:
            ce += 1
        hcf = b["coupon_yuan"] / max(1, b["price_yuan"])
        if abs(hcf - cf) < 0.04:
            cc += 1
    strength = 0.34 * max(0.0, 1.0 - (r - 1) / 18.0)
    return strength * (0.8 / (1 + ci) + 0.45 / (1 + cd) + 0.35 / (1 + cp) +
                       0.45 / (1 + ce) + 0.35 / (1 + cc))

def _risk(ctx, a, shortfall):
    item, pair, demo = a["item"], a.get("pair"), a["demo"]
    paid = a["price_yuan"] - a["coupon_yuan"]
    anchor = _anchor(ctx, item, pair)
    cref = _competitor_ref(ctx, item, pair)
    cf = a["coupon_yuan"] / max(1, a["price_yuan"])
    group, dalign, _ = _align(ctx, item, pair, demo)
    r = 0.15
    r += 0.22 * min(1.5, max(0.0, paid / max(1.0, cref) - 1.0))
    r += 0.16 * min(1.5, max(0.0, a["price_yuan"] / anchor - 1.0))
    r += 0.40 * cf
    r += 0.055 if pair else 0.0
    r += 0.11 * shortfall
    r += 0.035 * max(0.0, 0.6 - group)
    if demo == "fit":
        r -= 0.045 + 0.045 * max(ctx["sq"])
    elif demo == "fabric":
        r -= 0.035
    elif demo == "styling":
        r -= 0.030 + 0.055 * ctx["q"][2]
        if pair:
            r -= 0.025
    r -= 0.025 * max(0.0, dalign)
    return _clamp(r, 0.02, 0.65)


def _score(ctx, a, r):
    x = _features(ctx, a)
    beta, inv = S["beta"], S["inv"]
    logc = _clamp(_dot(x, beta), -7.0, -0.35)
    var = _quad(inv, x)
    ucb = (0.36 if r <= 8 else 0.20) * math.sqrt(0.40 * var)
    conv = math.exp(logc + min(0.65, ucb)) * (1.0 + _novelty(ctx, a, r))
    conv = _clamp(conv, 0.0002, 0.72)
    st, adequacy, shortfall = _size_meta(ctx, a["item"], a.get("pair"))
    if sum(st) <= 0:
        return -1e12, None
    mix = ctx["size_mix"]
    demand = ctx["online"] * conv
    orders = 0.0
    for k in range(3):
        orders += min(float(st[k]), demand * mix[k] + 0.4)
    # allow modest substitution from sold-out sizes into other available sizes
    leftover = max(0.0, demand - orders)
    if leftover > 0:
        free = sum(max(0.0, st[k] - demand * mix[k] - 0.4) for k in range(3))
        orders += min(leftover, free) * 0.45
    paid = a["price_yuan"] - a["coupon_yuan"]
    cost = COST[a["item"]] + (COST[a["pair"]] if a.get("pair") else 0)
    keep = 0.97 * paid - cost - 8.0
    risk = _risk(ctx, a, shortfall)
    per = (1.0 - risk) * keep - risk * 22.0
    profit = orders * per
    z = _rfeatures(ctx, a)
    retention = _clamp(math.exp(_clamp(_dot(z, S["rbeta"]), -3.0, -0.02)), 0.02, 0.92)
    remaining = max(0, ctx["rounds"] - r)
    future = max(0.0, ctx["online"] - orders) * retention * 3.5 * min(1.0, remaining / 7.0)
    # featured-item agreement can encode a visible demand trend
    if a["item"] == ctx["featured"]:
        group, _, _ = _align(ctx, a["item"], a.get("pair"), a["demo"])
        future += (0.012 + 0.008 * min(1.0, max(0.0, group))) * orders * max(20.0, keep)
    return profit + future, {"conv": conv, "orders": orders, "risk": risk, "per": per}


def _candidates(ctx):
    for item in ITEMS:
        for pair in (None,) + tuple(x for x in ITEMS if x != item):
            anchor = _anchor(ctx, item, pair)
            for pm in PMULTS:
                paid = max(1, int(round(anchor * pm)))
                for cf in CFRACS:
                    coupon = int(round(paid * cf))
                    price = paid + coupon
                    if coupon < 0 or coupon >= price or price > 9007199254740991:
                        continue
                    for demo in DEMOS:
                        yield {"item": item, "pair": pair, "demo": demo,
                               "price_yuan": int(price), "coupon_yuan": int(coupon)}


def _with_stock(pref, rack):
    if sum(rack.get(pref, [0, 0, 0])) > 0:
        return pref
    return max(ITEMS, key=lambda x: sum(rack[x]) * (0.97 * P0[x] - COST[x]))


def _forced(ctx, r):
    rack = ctx["rack"]
    pf = ctx["peer_factor"]
    if r == 1:
        it = _with_stock("tee", rack)
        paid = max(1, int(round(P0[it] * pf)))
        return {"item": it, "pair": None, "demo": "fit",
                "price_yuan": paid, "coupon_yuan": 0}
    if r == 2:
        it = _with_stock("shirt", rack)
        paid = max(1, int(round(P0[it] * pf * 1.12)))
        return {"item": it, "pair": None, "demo": "fabric",
                "price_yuan": paid, "coupon_yuan": 0}
    if r == 3:
        it = _with_stock("trousers", rack)
        paid = max(1, int(round(P0[it] * pf * 0.75)))
        return {"item": it, "pair": None, "demo": "overview",
                "price_yuan": paid, "coupon_yuan": 0}
    if r == 4:
        it = _with_stock("jacket", rack)
        paid = max(1, int(round(P0[it] * pf)))
        coupon = int(round(paid * 0.10))
        return {"item": it, "pair": None, "demo": "styling",
                "price_yuan": paid + coupon, "coupon_yuan": coupon}
    if r == 5:
        it = _with_stock("shirt", rack)
        pair = _with_stock("trousers", rack)
        if pair == it:
            pair = max((x for x in ITEMS if x != it),
                       key=lambda x: sum(min(rack[it][k], rack[x][k]) for k in range(3)))
        anchor = _anchor(ctx, it, pair)
        paid = max(1, int(round(anchor * 0.90)))
        return {"item": it, "pair": pair, "demo": "styling",
                "price_yuan": paid, "coupon_yuan": 0}
    return None


def _safe(ctx):
    rack = ctx["rack"]
    it = _with_stock("tee", rack)
    paid = max(1, int(round(P0[it] * ctx["peer_factor"])))
    return {"item": it, "pair": None, "demo": "fit",
            "price_yuan": paid, "coupon_yuan": 0}


def _normalize(a, ctx):
    out = {"item": a["item"], "demo": a["demo"],
           "price_yuan": int(a["price_yuan"]),
           "coupon_yuan": int(a["coupon_yuan"])}
    if a.get("pair") and a["pair"] != out["item"] and sum(_stock(ctx, out["item"], a["pair"])) > 0:
        out["pair"] = a["pair"]
    elif a.get("pair"):
        # Pair unavailable: rescale the offer from the two-item anchor to the
        # single-item anchor so an empty rack cannot create an absurd quote.
        old_anchor = max(1.0, _anchor(ctx, out["item"], a["pair"]))
        new_anchor = max(1.0, _anchor(ctx, out["item"], None))
        factor = new_anchor / old_anchor
        out["price_yuan"] = max(1, int(round(out["price_yuan"] * factor)))
        out["coupon_yuan"] = max(0, int(round(out["coupon_yuan"] * factor)))
    out["price_yuan"] = max(1, min(9007199254740991, out["price_yuan"]))
    out["coupon_yuan"] = max(0, min(out["price_yuan"] - 1, out["coupon_yuan"]))
    S["last_action"] = out
    return out


def _decide(obs):
    receipt = obs.get("receipt") or {}
    if S["hist"] and receipt:
        S["hist"][-1]["outcome"] = receipt
        try:
            osz = _shares(receipt.get("orders_by_size"), 0.35)
            qsz = _shares(receipt.get("size_questions"), 0.35)
            old = S["size_mix"]
            S["size_mix"] = [_clamp(0.72 * old[k] + 0.16 * osz[k] + 0.12 * qsz[k], 0.03, 0.90)
                             for k in range(3)]
            t = sum(S["size_mix"])
            S["size_mix"] = [v / t for v in S["size_mix"]]
        except Exception:
            pass
    ctx = _context(obs, receipt)
    _fit()
    r = ctx["round"]
    forced = _forced(ctx, r)
    if forced is not None:
        a = forced
    else:
        best, ba = -1e18, None
        for a in _candidates(ctx):
            sc, _ = _score(ctx, a, r)
            if sc > best:
                best, ba = sc, a
        a = ba or _safe(ctx)
    out = _normalize(a, ctx)
    S["hist"].append({"ctx": ctx, "action": out, "outcome": None})
    return out


def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        try:
            ctx = _context(observation or {}, {})
            return _normalize(_safe(ctx), ctx)
        except Exception:
            return {"item": "tee", "pair": None, "demo": "fit",
                    "price_yuan": 99, "coupon_yuan": 0}
