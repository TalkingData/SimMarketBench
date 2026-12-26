"""Sports-earbud launch: adaptive daily media / page / coupon policy.

Standard library only, no I/O.  Core ideas:
  * fit daily store orders on [heat, heat*adstock_c] with a ridge prior
    anchored on platform attribution -> incremental orders per touch per
    channel, without needing a clean organic baseline;
  * margin per order = keep*0.95*(price-coupon) - 312 - (1-keep)*18;
  * spend level follows measured marginal ROI, with periodic re-probes so
    the policy can never latch at zero;
  * page / coupon chosen by multiplier x margin with a pessimistic bound,
    because a coupon also erodes margin on organic orders.
"""

import json
import math

CH = ("review", "video", "search")
SEG = ("run", "commute", "gym")
LAND = ("fit", "proof", "deal")

PRICE = 69900
COST = 31200
RET_FEE = 1800
COMM = 0.05
STUDY_FEE = 60000

DELAY = {
    "review": (0.28, 0.20, 0.14, 0.11, 0.08, 0.06, 0.05, 0.04, 0.025, 0.015),
    "video": (0.45, 0.25, 0.15, 0.09, 0.06),
    "search": (0.75, 0.25),
}
MAT = {}
for _c in CH:
    _a = 0.0
    _l = []
    for _w in DELAY[_c]:
        _a += _w
        _l.append(_a)
    MAT[_c] = tuple(_l)

S = {}


def _reset():
    S.clear()
    S.update({
        "day_seen": 0, "processed": 0, "hist": [], "act": {}, "heat": {},
        "b0": 40.0, "beta": {c: 0.005 for c in CH},
        "g": {l: 1.0 for l in LAND}, "e": 0.0015,
        "gnum": {l: [0.0, 0.0] for l in LAND},
        "enum": [0.0, 0.0],
        "keep": [32.8, 7.2],
        "keep_page": {l: [0.0, 0.0] for l in LAND},
        "keep_cb": {i: [0.0, 0.0] for i in range(6)},
        "attr": {c: [0.0, 0.0] for c in CH},
        "cost": {c: [0.0, 0.0] for c in CH},
        "first": {c: 0.0 for c in CH}, "repeat": {c: 0.0 for c in CH},
        "seg": {c: {x: [0.0, 0.0] for x in SEG} for c in CH},
        "tmax": {c: 0 for c in CH},
        "last_buy": {c: 0 for c in CH},
        "study_mult": {c: 1.0 for c in CH}, "studies_seen": set(),
        "org_obs": [], "last": None,
    })


def _f(d, k, dv=0.0):
    try:
        v = d.get(k, dv)
        return float(dv) if v is None else float(v)
    except Exception:
        return float(dv)


def _i(d, k, dv=0):
    try:
        return int(_f(d, k, dv))
    except Exception:
        return dv


def _cl(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _cbi(c):
    if c <= 0:
        return 0
    if c <= 50:
        return 1
    if c <= 100:
        return 2
    if c <= 160:
        return 3
    if c <= 240:
        return 4
    return 5


def _mult(l, c):
    return S["g"][l] * (1.0 + S["e"] * c)


def _keep(l, c):
    a0, b0 = S["keep"]
    k0 = a0 / max(1e-9, a0 + b0)
    pa, pb = S["keep_page"][l]
    kp = (pa + 20.0 * k0) / (pa + pb + 20.0)
    ba, bb = S["keep_cb"][_cbi(c)]
    kb = (ba + 20.0 * k0) / (ba + bb + 20.0)
    return _cl(k0 + (kp - k0) + (kb - k0), 0.30, 0.97)


def _evk(k, c):
    pay = PRICE - int(c) * 100
    return k * (1.0 - COMM) * pay - COST - (1.0 - k) * RET_FEE


def _ev(l, c):
    return _evk(_keep(l, c), c)


def _heat(market, cc):
    sh = market.get("segment_heat") or {}
    h = (sum(_f(sh, s, 100.0) for s in SEG) / 3.0) / 100.0
    if market.get("festival"):
        h *= 1.25
    h *= 0.80 + 0.20 * _f(cc or {}, "index", 100.0) / 100.0
    return _cl(h, 0.4, 2.5)


def _adstock(c, day):
    t = 0.0
    w = DELAY[c]
    for h in S["hist"]:
        age = day - h["day"]
        if 0 <= age < len(w):
            t += h["touches"][c] * w[age]
    return t


def _matured(c, upto):
    t = 0.0
    m = MAT[c]
    for h in S["hist"]:
        age = upto - h["day"]
        if age >= 0:
            t += h["touches"][c] * (m[age] if age < len(m) else 1.0)
    return t


def _cost(c, quote):
    n, d = S["cost"][c]
    return max(1.0, n / d) if d > 0 else max(1.0, quote)


def _solve(A, b):
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for i in range(n):
        p = i
        for r in range(i + 1, n):
            if abs(M[r][i]) > abs(M[p][i]):
                p = r
        if abs(M[p][i]) < 1e-12:
            return None
        M[i], M[p] = M[p], M[i]
        piv = M[i][i]
        for r in range(i + 1, n):
            fac = M[r][i] / piv
            if fac:
                for k in range(i, n + 1):
                    M[r][k] -= fac * M[i][k]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        acc = M[i][n]
        for j in range(i + 1, n):
            acc -= M[i][j] * x[j]
        x[i] = acc / M[i][i]
    return x


def _attr_prior(c, upto):
    n, _ = S["attr"][c]
    d = _matured(c, upto)
    if d <= 0:
        return 0.004
    return _cl(0.6 * n / d, 0.0003, 0.06)


def _fit(upto):
    rows = []
    for h in S["hist"]:
        m = _mult(h["landing"], h["coupon"]) * h["heat"]
        f = [m] + [m * _adstock(c, h["day"]) for c in CH]
        rows.append((f, h["orders"]))
    if not rows:
        return
    A = [[0.0] * 4 for _ in range(4)]
    b = [0.0] * 4
    for f, o in rows:
        for i in range(4):
            b[i] += f[i] * o
            fi = f[i]
            for j in range(4):
                A[i][j] += fi * f[j]
    pri = [S["b0"]] + [_attr_prior(c, upto) for c in CH]
    if S["org_obs"]:
        pri[0] = sum(S["org_obs"]) / len(S["org_obs"])
    n = len(rows)
    for i in range(4):
        lam = 3.0 * A[i][i] / max(1, n) + 1e-9
        A[i][i] += lam
        b[i] += lam * pri[i]
    x = _solve(A, b)
    if x is None:
        return
    S["b0"] = _cl(x[0], 2.0, 400.0)
    for i, c in enumerate(CH):
        S["beta"][c] = _cl(x[i + 1], 0.0, 0.12)


def _refit_mult():
    gn = {l: [0.0, 0.0] for l in LAND}
    en = [0.0, 0.0]
    for h in S["hist"]:
        base = h["heat"] * (S["b0"] + sum(S["beta"][c] * _adstock(c, h["day"]) for c in CH))
        if base < 3.0:
            continue
        l, c = h["landing"], h["coupon"]
        gn[l][0] += h["orders"] / (1.0 + S["e"] * c)
        gn[l][1] += base
        if c > 0:
            r = h["orders"] / (base * S["g"][l]) - 1.0
            w = base * S["g"][l]
            en[0] += w * c * r
            en[1] += w * c * c
    for l in LAND:
        num, den = gn[l]
        S["g"][l] = _cl((num + 60.0) / (den + 60.0), 0.45, 2.2)
        S["gnum"][l] = [num, den]
    pw = 2500.0
    S["e"] = _cl((en[0] + 0.0015 * pw) / (en[1] + pw), 0.0, 0.006)
    S["enum"] = en


def _update(obs):
    day = _i(obs, "day", _i(obs, "round", 1))
    y = day - 1
    if y < 1 or S["processed"] >= y:
        return
    S["processed"] = y
    rec = obs.get("recent") or {}
    if not isinstance(rec, dict) or not rec:
        return
    a = S["act"].get(y) or {}
    l = a.get("landing", "fit")
    cp = int(a.get("coupon", _i(rec, "coupon_yuan", 0)))
    orders = _i(rec, "orders")
    kept = _i(rec, "kept_new")
    rets = _i(rec, "returns")
    media = _i(rec, "media_fen")
    heat = S["heat"].get(y, 1.0)
    by = rec.get("by_channel") or {}
    touches = {}
    for c in CH:
        b = by.get(c) or {}
        t = _i(b, "touches")
        sp = _i(b, "spend_fen")
        touches[c] = t
        if t > 0:
            S["attr"][c][0] += _i(b, "attributed_orders")
            S["attr"][c][1] += t
            S["cost"][c][0] += sp
            S["cost"][c][1] += t
            S["first"][c] += _i(b, "first_touches")
            S["repeat"][c] += _i(b, "repeat_touches")
            S["last_buy"][c] = y
            S["tmax"][c] = max(S["tmax"][c], t)
            fo = b.get("focus") or a.get("focus")
            if fo in SEG:
                ss = S["seg"][c][fo]
                ss[0] += _i(b, "attributed_orders")
                ss[1] += t
    S["hist"].append({"day": y, "touches": touches, "orders": orders, "heat": heat,
                      "landing": l, "coupon": cp, "media": media})
    if media == 0 and sum(touches.values()) == 0:
        carry = sum(S["beta"][c] * _adstock(c, y) for c in CH) * heat
        if carry < 0.3 * max(1.0, orders):
            S["org_obs"].append(max(0.0, orders - carry) / max(0.35, heat))
    _fit(y)
    _refit_mult()
    tot = kept + rets
    if tot > 0:
        co = None
        for h in S["hist"]:
            if h["day"] == y - 5 and not h.get("settled"):
                co = h
                break
        if co is None:
            bd = 1e9
            for h in S["hist"]:
                if y - 8 <= h["day"] <= y - 3 and h["orders"] > 0 and not h.get("settled"):
                    df = abs(h["orders"] - tot)
                    if df < bd:
                        bd = df
                        co = h
        if co is not None:
            co["settled"] = True
            S["keep"][0] = 0.85 * S["keep"][0] + 0.15 * kept
            S["keep"][1] = 0.85 * S["keep"][1] + 0.15 * rets
            kp = S["keep_page"][co["landing"]]
            kp[0] += kept
            kp[1] += rets
            kb = S["keep_cb"][_cbi(co["coupon"])]
            kb[0] += kept
            kb[1] += rets
    for st in obs.get("studies") or []:
        if not isinstance(st, dict):
            continue
        key = (st.get("channel"), st.get("start_day"))
        if key in S["studies_seen"]:
            continue
        S["studies_seen"].add(key)
        c = st.get("channel")
        if c not in CH:
            continue
        tn = _f(st, "treatment_n", 0)
        cn = _f(st, "control_n", 0)
        if tn > 30 and cn > 30:
            pt = _cl(_f(st, "treatment_kept", 0) / tn, 0.0, 1.0)
            pc = _cl(_f(st, "control_kept", 0) / cn, 0.0, 1.0)
            lift = pt - pc
            se = math.sqrt(max(1e-9, pt * (1 - pt) / tn + pc * (1 - pc) / cn))
            rel = lift / max(0.004, pc)
            # causal check: only act when the signal clears sampling noise
            if lift + se <= 0.0:
                mult = 0.30
            elif lift < se:
                mult = 0.80
            elif rel >= 0.5:
                mult = 1.15
            else:
                mult = 1.0
            S["study_mult"][c] = mult


def _seg_focus(market, c):
    panel = (market.get("purchase_panel") or {}).get(c) or {}
    subs = market.get("substitutes") or {}
    sh = market.get("segment_heat") or {}
    best = "run"
    bv = -1e18
    for s in SEG:
        p = panel.get(s) or {}
        rec = _f(p, "receptive", 24.0) / 48.0
        cmp_ = _f(p, "price_comparers", 24.0) / 48.0
        hs = _f(sh, s, 100.0) / 100.0
        sb = subs.get(s) or {}
        mp = _f(sb, "median_price_yuan", 0.0)
        av = _f(sb, "availability_index", 100.0)
        fi = _f(sb, "fit_index", 100.0)
        if mp <= 0:
            comp = 1.15
        else:
            comp = 1.0 + 0.25 * _cl((mp - 699.0) / 699.0, -1.0, 1.0) \
                   + 0.20 * (100.0 - av) / 100.0 + 0.15 * (fi - 100.0) / 100.0
            comp = _cl(comp, 0.5, 1.6)
        v = (0.25 + rec) * hs * comp * (1.0 - 0.20 * cmp_)
        ss = S["seg"][c][s]
        if ss[1] > 2500.0:
            ta = sum(S["seg"][c][x][0] for x in SEG)
            tt = sum(S["seg"][c][x][1] for x in SEG)
            mean = ta / max(1.0, tt)
            rel = _cl((ss[0] / ss[1]) / max(1e-6, mean), 0.4, 2.5)
            w = _cl(ss[1] / 25000.0, 0.0, 0.65)
            v = v * ((1.0 - w) + w * rel)
        if v > bv:
            bv = v
            best = s
    return best


def _best_page():
    best = "fit"
    bv = -1e18
    for l in LAND:
        v = S["g"][l] * _ev(l, 0)
        if v > bv:
            bv = v
            best = l
    return best


def _pick(day):
    if day == 2:
        return "fit", 0
    if day == 3:
        return "proof", 0
    if day == 4:
        return "deal", 0
    if day == 6:
        return _best_page(), 90
    if day == 10 and S["e"] > 0.0008:
        return _best_page(), 150
    if day in (12, 19, 26):
        least = min(LAND, key=lambda l: S["gnum"][l][1])
        bp = _best_page()
        if S["gnum"][least][1] < 150.0 and S["g"][least] >= 0.8 * S["g"][bp]:
            return least, 0
    inc_val = S["g"]["fit"] * _ev("fit", 0)
    best = ("fit", 0)
    bv = inc_val
    e_low = max(0.0, S["e"] - 1.0 / math.sqrt(S["enum"][1] + 2500.0))
    for l in LAND:
        num, den = S["gnum"][l]
        g_low = max(0.4, S["g"][l] - S["g"][l] / math.sqrt(max(60.0, den)))
        for c in (0, 40, 90, 150):
            if l == "fit" and c == 0:
                continue
            ev = _ev(l, c)
            if ev <= 0:
                continue
            val = g_low * (1.0 + e_low * c) * ev
            if val > bv * 1.05:
                bv = val
                best = (l, c)
    if bv <= 0:
        return "fit", 0
    return best


def _plan(obs, day, market, heat):
    remaining = _i(obs, "remaining_fen", 0)
    stock = _i(obs, "stock_units", 0)
    for it in obs.get("inbound") or []:
        if _i(it, "day", 99) <= day:
            stock += _i(it, "units", 0)
    l, cp = _pick(day)
    action = {"spend_fen": {c: 0 for c in CH}, "focus": _seg_focus(market, "review"),
              "landing": l, "coupon_yuan": int(cp),
              "channel_focus": {c: _seg_focus(market, c) for c in CH},
              "max_touch_bid_fen": {c: 0 for c in CH}, "study": "none"}
    if day == 1:
        return {}
    if _ev(l, cp) <= 0:
        bl, bc, bv2 = "fit", 0, -1e18
        for ll in LAND:
            e2 = _ev(ll, 0)
            if e2 > bv2:
                bv2, bl, bc = e2, ll, 0
        l, cp = bl, bc
        action["landing"], action["coupon_yuan"] = l, int(cp)
    if remaining <= 0 or stock <= 0 or _ev(l, cp) <= 0:
        return action
    media = market.get("media") or {}
    quote = {}
    avail = {}
    for c in CH:
        m = media.get(c) or {}
        quote[c] = max(1.0, _f(m, "quote_fen_per_touch", 80.0))
        avail[c] = max(0, _i(m, "available_touches", 0))
    ev = _ev(l, cp)
    val = {}
    cost = {}
    roi = {}
    for c in CH:
        ft = S["first"][c]
        rt = S["repeat"][c]
        fresh = _cl(0.45 + ft / max(1.0, ft + rt), 0.6, 1.1) if (ft + rt) > 0 else 1.0
        val[c] = S["beta"][c] * S["study_mult"][c] * fresh * ev
        cost[c] = _cost(c, quote[c])
        roi[c] = val[c] / cost[c]
    if day <= 7:
        # designed experiment: vary channel mix and intensity by day so the
        # regression can separate organic demand from each channel's effect
        plan = {2: ({"review": 1.0}, 700_000),
                3: ({"video": 1.0}, 700_000),
                4: ({"search": 1.0}, 500_000),
                5: ({}, 0),
                6: ({"review": 0.7, "search": 0.3}, 450_000),
                7: ({"video": 0.6, "review": 0.4}, 450_000)}
        shares, total = plan.get(day, ({}, 0))
        total = int(min(total, remaining * 0.05))
        for c in CH:
            w = shares.get(c, 0.0)
            if w <= 0 or avail[c] <= 0:
                continue
            bid = int(quote[c] * 1.15)
            t = min(avail[c], int(total * w) // max(1, bid))
            if t > 0:
                action["spend_fen"][c] = t * bid
                action["max_touch_bid_fen"][c] = bid
    else:
        best_roi = max(roi.values())
        gate = _cl((best_roi - 0.90) / 0.25, 0.0, 1.0)
        accel = 1.0 + 2.0 * _cl((best_roi - 1.2) / 1.2, 0.0, 1.0)
        mult = gate * accel
        days_left = max(1, 29 - day)
        target = int(remaining / days_left * mult)
        target = int(min(target, remaining * (0.45 if day < 26 else 1.0)))
        if market.get("festival") or day in (market.get("announced_deal_days") or []):
            target = int(target * 1.25)
        if day % 5 == 0:
            target = max(target, int(min(remaining * 0.008, 120_000)))
        cands = [c for c in CH if roi[c] > 1.05 and avail[c] > 0 and val[c] > quote[c]]
        if target > 0 and cands:
            want = {}
            for c in cands:
                pool = max(0.0, 500000.0 - S["first"][c])
                sat = _cl(pool / 200000.0, 0.25, 1.0)
                ramp = max(4000.0, 2.5 * S["tmax"][c])
                want[c] = int(min(avail[c] * sat, ramp))
            carry = sum(S["beta"][c] * _adstock(c, day) for c in CH)
            exp_now = (S["b0"] + carry) * heat * _mult(l, cp)
            exp_new = sum(S["beta"][c] * want[c] * DELAY[c][0] for c in cands) * heat * _mult(l, cp)
            if exp_now + exp_new > stock * 0.9 and stock > 0:
                sc = _cl((stock * 0.9 - exp_now) / max(1.0, exp_new), 0.0, 1.0)
                for c in want:
                    want[c] = int(want[c] * sc)
            wsum = sum(roi[c] ** 2 * want[c] for c in cands)
            if wsum > 0:
                for c in cands:
                    bid = int(min(max(cost[c], quote[c]) * 1.25, val[c] * 0.90))
                    bid = max(bid, int(quote[c] * 0.98))
                    if bid < 1 or bid >= val[c]:
                        continue
                    alloc = int(target * (roi[c] ** 2 * want[c]) / wsum)
                    t = min(want[c], alloc // max(1, bid))
                    if t > 0:
                        action["spend_fen"][c] = t * bid
                        action["max_touch_bid_fen"][c] = bid
    if not bool(obs.get("study_busy", False)) and remaining >= STUDY_FEE + 50000:
        if day in (4, 5) and action["spend_fen"]["search"] > 0 and not S["studies_seen"]:
            action["study"] = "search"
        elif day in (16, 17) and len(S["studies_seen"]) >= 1:
            pick = None
            for c in ("review", "video"):
                if action["spend_fen"][c] > 0 and (pick is None or S["first"][c] > S["first"][pick]):
                    pick = c
            if pick:
                action["study"] = pick
    return action


def decide(observation):
    try:
        if isinstance(observation, dict):
            obs = observation
        elif isinstance(observation, (str, bytes)):
            try:
                parsed = json.loads(observation)
                obs = parsed if isinstance(parsed, dict) else {}
            except Exception:
                obs = {}
        else:
            obs = {}
        day = _i(obs, "day", _i(obs, "round", 1))
        if not S or day < S.get("day_seen", 0):
            _reset()
        S["day_seen"] = day
        _update(obs)
        market = obs.get("market") or {}
        heat = _heat(market, obs.get("category_cycle"))
        S["heat"][day] = heat
        action = _plan(obs, day, market, heat)
        S["act"][day] = {"landing": action.get("landing", "fit"),
                         "coupon": int(action.get("coupon_yuan", 0)),
                         "focus": action.get("focus", "run")}
        S["last"] = action
        return action
    except Exception:
        return {}
