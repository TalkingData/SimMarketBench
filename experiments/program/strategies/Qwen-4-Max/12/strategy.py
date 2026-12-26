"""Adaptive short-video group-buy strategy for the three-store campaign.

Standard library only.  decide(observation) -> action dict.
"""
import math
from bisect import bisect_left

STORES = ("office", "mall", "street")
MEALS = ("lunch", "dinner", "party")
CONTENTS = ("menu", "visit", "occasion")
REG = {"lunch": 49, "dinner": 109, "party": 189}
KITCH = {"lunch": 21.0, "dinner": 48.0, "party": 88.0}
SPO = {"lunch": 1, "dinner": 2, "party": 4}
SESS_PRIOR = {"lunch": (0.80, 0.20), "dinner": (0.25, 0.75), "party": (0.20, 0.80)}
CROSS_FEE = 16.0
DISP_FEE = 12.0
REP_MARGIN = 22.0
DAYS_W = (0.32, 0.28, 0.22, 0.18)

NF = 15
PRIOR = [math.log(55.0), 0.55, -2.0, -0.8, 1.0, 0.0, 0.0, -0.15, -0.5,
         0.0, 0.0, 0.05, 0.0, -0.15, -0.10]
LAM = [0.6, 3.0, 2.0, 1.5, 2.0, 1.2, 1.2, 1.2, 1.2, 1.2, 1.2, 1.2, 1.0, 1.5, 1.5]
CLAMP = [(math.log(2.0), math.log(3000.0)), (0.05, 1.30), (-6.0, -0.15),
         (-4.0, 0.6), (0.0, 2.5), (-1.6, 1.6), (-1.6, 1.6), (-1.6, 1.6),
         (-1.6, 1.6), (-1.2, 1.2), (-1.2, 1.2), (-0.8, 0.8), (-1.2, 1.2),
         (-1.2, 0.6), (-1.2, 0.6)]

ST = None


def _state():
    return {"train": [], "trained": set(), "batches": {},
            "walk": {}, "walk_all": {}, "bias": {}, "fc": {},
            "combo": {}, "sm": {}, "pbin": {}, "mbin": {},
            "theta": list(PRIOR), "probe": None, "hist": [],
            "off_w": [0.0, 0.0, 0.0, 0.0], "prev_req": {}, "prev_day": {}}


def _mat(v, r=3, c=2):
    out = [[0.0] * c for _ in range(r)]
    try:
        if isinstance(v, (list, tuple)):
            if len(v) == r and isinstance(v[0], (list, tuple)):
                for i in range(r):
                    for j in range(min(c, len(v[i]))):
                        out[i][j] = float(v[i][j])
            elif len(v) == r * c:
                for i in range(r):
                    for j in range(c):
                        out[i][j] = float(v[i * c + j])
    except Exception:
        pass
    return out


def _weekday(day):
    return (day - 1) % 7


def _is_wknd(day):
    return _weekday(day) >= 5


def _feat(store, meal, content, network, price, media, heat, peer, peer_on, wknd, fat=0.0):
    x = [0.0] * NF
    x[0] = 1.0
    x[1] = math.log((max(media, 0) + 250.0) / 1250.0)
    x[2] = float(price) / REG[meal] - 0.85
    x[3] = (float(price) / peer - 1.0) if (peer_on and peer > 0) else 0.0
    x[4] = math.log(max(heat, 1.0) / 100.0)
    x[5] = 1.0 if store == "mall" else 0.0
    x[6] = 1.0 if store == "street" else 0.0
    x[7] = 1.0 if meal == "dinner" else 0.0
    x[8] = 1.0 if meal == "party" else 0.0
    x[9] = 1.0 if content == "visit" else 0.0
    x[10] = 1.0 if content == "occasion" else 0.0
    x[11] = 1.0 if network else 0.0
    x[12] = 1.0 if wknd else 0.0
    x[13] = 1.0 if peer_on else 0.0
    x[14] = fat
    return x


def _solve(A, b):
    n = len(b)
    M = [A[i][:] + [b[i]] for i in range(n)]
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
            f = M[r][i] / piv
            if f:
                for c in range(i, n + 1):
                    M[r][c] -= f * M[i][c]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        s = M[i][n]
        for c in range(i + 1, n):
            s -= M[i][c] * x[c]
        x[i] = s / M[i][i]
    return x


def _fit(st):
    A = [[0.0] * NF for _ in range(NF)]
    b = [0.0] * NF
    for i in range(NF):
        A[i][i] += LAM[i]
        b[i] += LAM[i] * PRIOR[i]
    for x, y, w in st["train"]:
        for i in range(NF):
            xi = x[i] * w
            if xi:
                b[i] += xi * y
                Ai = A[i]
                for j in range(NF):
                    Ai[j] += xi * x[j]
    st["A"] = A
    th = _solve(A, b)
    if th is None:
        th = list(PRIOR)
    for i in range(NF):
        lo, hi = CLAMP[i]
        th[i] = max(lo, min(hi, th[i]))
    st["theta"] = th
    return th


def _ingest(st, obs):
    t = int(obs.get("round", 1))
    rc = obs.get("receipt") or {}
    if not isinstance(rc, dict) or not rc:
        return
    d = t - 1
    wr = _mat(rc.get("walk_in_requests"))
    ss = _mat(rc.get("seat_sessions"))
    st["walk"][d] = wr
    st["seats_obs"] = st.get("seats_obs", {})
    st["seats_obs"][d] = ss
    if d in st["fc"]:
        f = st["fc"][d]
        for s in range(3):
            for k in range(2):
                if f[s][k] > 4:
                    r = ss[s][k] / float(f[s][k])
                    r = max(0.55, min(1.6, r))
                    key = (s, k)
                    n, m = st["bias"].get(key, (0.0, 1.0))
                    st["bias"][key] = (n + 1.0, (m * n + r) / (n + 1.0))
    for b in rc.get("batches", []) or []:
        try:
            iday = int(b.get("issue_day", 0))
        except Exception:
            continue
        if iday <= 0:
            continue
        st["batches"][iday] = b
        try:
            rq = float(b.get("requests", 0))
        except Exception:
            rq = 0.0
        if rq <= 0.0:
            rq = float(b.get("redeemed", 0)) + float(b.get("full_refunds", 0))
        pv = st["prev_req"].get(iday, 0.0)
        pvd = st["prev_day"].get(iday, 0)
        off = (t - 1) - iday
        if 1 <= off <= 4 and rq >= pv and (pvd == t - 2 or (pv == 0.0 and iday == t - 2)):
            st["off_w"][off - 1] += rq - pv
        st["prev_req"][iday] = rq
        st["prev_day"][iday] = t - 1
        a = st["acts"].get(iday)
        if a is None or iday in st["trained"]:
            continue
        sold = float(b.get("sold", 0))
        lim = a.get("limit")
        if lim is not None and sold >= lim - 0.5:
            st["trained"].add(iday)
            continue
        ctx = st["ctx"].get(iday)
        if ctx is None:
            continue
        x = _feat(a["store"], a["meal"], a["content"], a["network"],
                  a["price"], a["media"], ctx[0], ctx[1], ctx[2], ctx[3], ctx[4])
        st["train"].append((x, math.log(sold + 0.6), 1.0))
        st["trained"].add(iday)
        st["hist"].append((iday, a, sold))
        mm = st.get("max_media", 0)
        if a["media"] > mm:
            st["max_media"] = a["media"]


    d = t - 1
    if d >= 1 and d not in st["batches"] and d in st["acts"]:
        try:
            sold_rc = int(rc.get("sold", 0))
        except Exception:
            sold_rc = 0
        a = st["acts"][d]
        st["batches"][d] = {"issue_day": d, "store": a["store"], "meal": a["meal"],
                            "content": a["content"], "network": a["network"],
                            "price_yuan": a["price"], "sold": sold_rc,
                            "redeemed": 0, "expired_refunds": 0, "full_refunds": 0,
                            "repeat_orders": 0}
        if d not in st["trained"]:
            lim = a.get("limit")
            if lim is None or sold_rc < lim - 0.5:
                ctx = st["ctx"].get(d)
                if ctx is None:
                    return
                x = _feat(a["store"], a["meal"], a["content"], a["network"],
                          a["price"], a["media"], ctx[0], ctx[1], ctx[2], ctx[3], ctx[4])
                st["train"].append((x, math.log(sold_rc + 0.6), 1.0))
                st["trained"].add(d)
                mm = st.get("max_media", 0)
                if a["media"] > mm:
                    st["max_media"] = a["media"]


def _dayw(st):
    ow = st.get("off_w") or [0.0] * 4
    tot = sum(ow)
    w = [(ow[i] + 20.0 * DAYS_W[i]) / (tot + 20.0) for i in range(4)]
    z = sum(w) or 1.0
    return [x / z for x in w]


def _rates(st, t):
    """Global show-up / repeat rates and session & network splits."""
    sold_m = 0.0
    shown_m = 0.0
    red_all = 0.0
    rep_all = 0.0
    sess = {m: [0.0, 0.0] for m in MEALS}
    net_own = 0.0
    net_tot = 0.0
    for iday, b in st["batches"].items():
        a = st["acts"].get(iday)
        if a is None:
            continue
        sold = float(b.get("sold", 0))
        exp = float(b.get("expired_refunds", 0))
        red = float(b.get("redeemed", 0))
        rep = float(b.get("repeat_orders", 0))
        if t - iday >= 6 and sold > 0:
            sold_m += sold
            shown_m += sold - exp
        red_all += red
        rep_all += rep
        rs = _mat(b.get("requested_sessions"))
        meal = a["meal"]
        for s in range(3):
            for k in range(2):
                sess[meal][k] += rs[s][k]
        if a["network"]:
            bs = b.get("by_store") or [0, 0, 0]
            si = STORES.index(a["store"])
            tot = sum(bs)
            own_r = float(bs[si])
            if tot > 0:
                net_own += float(own_r)
                net_tot += float(tot)
    show = (shown_m + 17.0) / (sold_m + 20.0)
    show = max(0.45, min(0.98, show))
    rep = (rep_all + 7.0) / (red_all + 20.0)
    rep = max(0.0, min(1.5, rep))
    splits = {}
    for m in MEALS:
        p = SESS_PRIOR[m]
        tot = sess[m][0] + sess[m][1]
        w = tot / (tot + 12.0)
        f = (sess[m][0] / tot) if tot > 0 else p[0]
        splits[m] = (w * f + (1 - w) * p[0], w * (1 - f) + (1 - w) * p[1])
    if net_tot > 0:
        own = net_own / net_tot
        own = (net_own + 6.0 * 0.55) / (net_tot + 6.0)
    else:
        own = 0.55
    own = max(0.25, min(0.95, own))
    return show, rep, splits, own


def _walkin(st, t, free):
    """Estimate walk-in demand per store/session for future days."""
    out = []
    acc = {}
    for d, wr in st["walk"].items():
        wk = 1 if _is_wknd(d) else 0
        for s in range(3):
            for k in range(2):
                key = (s, k, wk)
                n, m = acc.get(key, (0.0, 0.0))
                acc[key] = (n + 1.0, m + wr[s][k])
                key2 = (s, k, -1)
                n2, m2 = acc.get(key2, (0.0, 0.0))
                acc[key2] = (n2 + 1.0, m2 + wr[s][k])
    for i in range(4):
        day = t + 1 + i
        wk = 1 if _is_wknd(day) else 0
        m = [[0.0, 0.0] for _ in range(3)]
        for s in range(3):
            for k in range(2):
                n1, v1 = acc.get((s, k, wk), (0.0, 0.0))
                n2, v2 = acc.get((s, k, -1), (0.0, 0.0))
                prior = 0.55 * free[i][s][k]
                tot_n = n1 + n2 + 2.0
                tot_v = v1 + v2 + 2.0 * prior
                m[s][k] = tot_v / tot_n
        out.append(m)
    return out


def _pending_usage(st, t, show, splits, own):
    """Expected project seat usage for days t+1..t+4 from open batches."""
    U = [[[0.0, 0.0] for _ in range(3)] for _ in range(4)]
    for iday, b in st["batches"].items():
        a = st["acts"].get(iday)
        if a is None:
            continue
        sold = float(b.get("sold", 0))
        gone = float(b.get("redeemed", 0)) + float(b.get("full_refunds", 0)) + \
            float(b.get("expired_refunds", 0))
        pend = sold - gone
        if pend <= 0.5:
            continue
        lo = max(t + 1, iday + 1)
        hi = min(t + 4, iday + 4)
        if lo > hi:
            continue
        wts = []
        for day in range(lo, hi + 1):
            wts.append(DAYS_W[min(3, max(0, day - iday - 1))])
        tw = sum(wts) or 1.0
        si = STORES.index(a["store"])
        if a["network"]:
            share = [(1.0 - own) / 2.0] * 3
            share[si] = own
        else:
            share = [0.0] * 3
            share[si] = 1.0
        sp = splits[a["meal"]]
        spo = SPO[a["meal"]]
        req = pend * show
        for j, day in enumerate(range(lo, hi + 1)):
            i = day - (t + 1)
            if i < 0 or i > 3:
                continue
            n = req * wts[j] / tw
            for s in range(3):
                if share[s] <= 0:
                    continue
                for k in range(2):
                    U[i][s][k] += n * share[s] * sp[k] * spo
    return U


def _inv(A):
    n = len(A)
    M = [A[i][:] + [1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for i in range(n):
        p = i
        for r in range(i + 1, n):
            if abs(M[r][i]) > abs(M[p][i]):
                p = r
        if abs(M[p][i]) < 1e-10:
            M[p][i] = 1e-10
        M[i], M[p] = M[p], M[i]
        piv = M[i][i]
        for c in range(i, 2 * n):
            M[i][c] /= piv
        for r in range(n):
            if r == i:
                continue
            f = M[r][i]
            if f:
                for c in range(i, 2 * n):
                    M[r][c] -= f * M[i][c]
    return [row[n:] for row in M]


def _pending_uv(st, t, show, splits, own, rep, dw):
    U = [[[0.0, 0.0] for _ in range(3)] for _ in range(4)]
    V = [[[0.0, 0.0] for _ in range(3)] for _ in range(4)]
    for iday, b in st["batches"].items():
        a = st["acts"].get(iday)
        if a is None:
            continue
        sold = float(b.get("sold", 0))
        gone = float(b.get("redeemed", 0)) + float(b.get("full_refunds", 0)) + \
            float(b.get("expired_refunds", 0))
        pend = sold - gone
        if pend <= 0.5:
            continue
        lo = max(t + 1, iday + 1)
        hi = min(t + 4, iday + 4)
        if lo > hi:
            continue
        wts = [dw[min(3, max(0, day - iday - 1))] for day in range(lo, hi + 1)]
        tw = sum(wts) or 1.0
        si = STORES.index(a["store"])
        if a["network"]:
            share = [(1.0 - own) / 2.0] * 3
            share[si] = own
        else:
            share = [0.0] * 3
            share[si] = 1.0
        meal = a["meal"]
        sp = splits[meal]
        spt = SPO[meal] + rep
        marg = 0.96 * a["price"] - KITCH[meal] + rep * REP_MARGIN
        req = pend * show
        for j, day in enumerate(range(lo, hi + 1)):
            i = day - (t + 1)
            if i < 0 or i > 3:
                continue
            n = req * wts[j] / tw
            for s in range(3):
                if share[s] <= 0:
                    continue
                v = marg - (CROSS_FEE if (a["network"] and s != si) else 0.0)
                for k in range(2):
                    seats = n * share[s] * sp[k] * spt
                    U[i][s][k] += seats
                    V[i][s][k] += seats * v / spt
    return U, V


def _cell(S, W, U, V, n, vps):
    tot = U + n
    if tot <= 1e-9:
        return 0.0
    serv1 = S if tot > S else tot
    serv0 = S if U > S else U
    val1 = serv1 * (V + n * vps) / tot
    val0 = (serv0 * V / U) if U > 1e-9 else 0.0
    r0 = S - serv0
    if r0 < 0.0:
        r0 = 0.0
    r1 = S - serv1
    if r1 < 0.0:
        r1 = 0.0
    a0 = r0 if r0 < W else W
    a1 = r1 if r1 < W else W
    return (val1 - val0) - DISP_FEE * (a0 - a1)


def _free(st, obs):
    sf = obs.get("seat_forecast") or []
    out = []
    for i in range(4):
        m = [[30.0, 30.0] for _ in range(3)]
        try:
            blk = sf[i]
            for s in range(3):
                for k in range(2):
                    v = float(blk[s][k])
                    b = st["bias"].get((s, k), (0.0, 1.0))[1]
                    m[s][k] = max(0.0, v * b)
        except Exception:
            pass
        out.append(m)
    return out


def _pred(x, th, invA, s, kappa):
    mu = 0.0
    for i in range(NF):
        if x[i]:
            mu += th[i] * x[i]
    if kappa > 0.0 and invA is not None:
        v = 0.0
        for i in range(NF):
            xi = x[i]
            if xi:
                row = invA[i]
                acc = 0.0
                for j in range(NF):
                    if x[j]:
                        acc += row[j] * x[j]
                v += xi * acc
        if v > 0.0:
            mu += kappa * s * math.sqrt(v)
    if mu < -4.0:
        mu = -4.0
    elif mu > 9.5:
        mu = 9.5
    return max(0.0, math.exp(mu) - 0.6)


def _ctx(st, obs, t):
    free = _free(st, obs)
    show, rep, splits, own = _rates(st, t)
    walk = _walkin(st, t, free)
    dw = _dayw(st)
    U, V = _pending_uv(st, t, show, splits, own, rep, dw)
    return free, walk, U, V, show, rep, splits, own, dw


def _geom(store, meal, content, net, price, si, splits, own, rep, dw):
    if net:
        share = [(1.0 - own) / 2.0] * 3
        share[si] = own
    else:
        share = [0.0] * 3
        share[si] = 1.0
    sp = splits[meal]
    spt = SPO[meal] + rep
    marg = 0.96 * price - KITCH[meal] + rep * REP_MARGIN
    cells = []
    for i in range(4):
        w = dw[i]
        for s in range(3):
            if share[s] <= 1e-9:
                continue
            v = marg - (CROSS_FEE if (net and s != si) else 0.0)
            for k in range(2):
                f = w * share[s] * sp[k]
                if f > 1e-9:
                    cells.append((i, s, k, f * spt, f * v))
    return cells


def _profit(cells, ctx, sold, show, media, shadow):
    free, walk, U, V = ctx[0], ctx[1], ctx[2], ctx[3]
    req = sold * show
    tot = 0.0
    for i, s, k, sfac, vfac in cells:
        n = req * sfac
        if n <= 1e-9:
            continue
        S = free[i][s][k]
        W = walk[i][s][k]
        u = U[i][s][k]
        v = V[i][s][k]
        tot += _cell(S, W, u, v, n, vfac / sfac)
        if shadow > 0.0 and S > 1.0:
            util = (u + n) / S
            if util > 0.55:
                tot -= shadow * n * (util - 0.55)
    return tot - media


def _prices(meal, peer, peer_on):
    reg = REG[meal]
    ps = set()
    for f in (0.50, 0.56, 0.62, 0.68, 0.74, 0.80, 0.86, 0.92, 1.0):
        ps.add(max(1, int(round(reg * f))))
    if peer_on and peer > 0:
        for d in (-2, 0):
            p = int(peer) + d
            if 0.45 * reg <= p <= reg:
                ps.add(p)
    return sorted(ps)


MEDIA_GRID = (0, 100, 250, 450, 700, 1000, 1400, 1900, 2600, 3500, 4700, 6300, 8500, 11500, 15500)


def _prep(x, th, invA):
    mu0 = 0.0
    for i in range(NF):
        if i != 1 and x[i]:
            mu0 += th[i] * x[i]
    if invA is None:
        return mu0, 0.0, 0.0, 0.0
    ix = [0.0] * NF
    for i in range(NF):
        row = invA[i]
        acc = 0.0
        for j in range(NF):
            if j != 1 and x[j]:
                acc += row[j] * x[j]
        ix[i] = acc
    v0 = 0.0
    for i in range(NF):
        if i != 1 and x[i]:
            v0 += x[i] * ix[i]
    return mu0, v0, ix[1], invA[1][1]


def _sold_at(mu0, v0, c1, a11, th, x1, kappa, s):
    mu = mu0 + th[1] * x1
    if kappa > 0.0:
        v = v0 + 2.0 * x1 * c1 + a11 * x1 * x1
        if v > 0.0:
            mu += kappa * s * math.sqrt(v)
    if mu < -4.0:
        mu = -4.0
    elif mu > 9.5:
        mu = 9.5
    return max(0.0, math.exp(mu) - 0.6)


def _optimize(st, obs, t, ctx, th, invA, s, kappa, cash, restrict=None, min_media=0):
    di = obs.get("district_index") or [100, 100, 100]
    pp = obs.get("peer_prices_yuan") or [0, 0, 0]
    pd = obs.get("peer_through_day") or [0, 0, 0]
    wk = _is_wknd(t)
    show, rep, splits, own = ctx[4], ctx[5], ctx[6], ctx[7]
    dw = ctx[8]
    shadow = 0.6 if t <= 17 else 0.0
    tried = st["combo"]
    meds = [m for m in MEDIA_GRID if min_media <= m <= cash]
    if not meds:
        meds = [0]
    x1s = [math.log((m + 250.0) / 1250.0) for m in meds]
    best = None
    bestv = -1e18
    for store in STORES:
        si = STORES.index(store)
        heat = float(di[si])
        fat = 0.0
        for d in range(max(1, t - 5), t):
            pa = st["acts"].get(d)
            if pa is not None and pa["store"] == store:
                fat += 1.0
        fat /= 3.0
        for meal in MEALS:
            mi = MEALS.index(meal)
            peer = float(pp[mi])
            peer_on = bool(pd[mi] >= t and peer > 0)
            prices = _prices(meal, peer, peer_on)
            for content in CONTENTS:
                for net in (False, True):
                    if restrict is not None and (store, meal, content, net) != restrict[:4]:
                        continue
                    key = (store, meal, content, net)
                    bonus = 1.12 if (key not in tried and t <= 9) else 1.0
                    pl = [restrict[4]] if restrict is not None else prices
                    for price in pl:
                        cells = _geom(store, meal, content, net, price, si, splits, own, rep, dw)
                        x = _feat(store, meal, content, net, price, 0, heat, peer, peer_on, wk, fat)
                        mu0, v0, c1, a11 = _prep(x, th, invA)
                        hi_cap = max(3000.0, 2.5 * st.get("max_media", 2600))
                        for m, x1 in zip(meds, x1s):
                            sold = _sold_at(mu0, v0, c1, a11, th, x1, kappa, s) * bonus
                            if m > hi_cap:
                                sold *= 0.85
                            val = _profit(cells, ctx, sold, show, m, shadow)
                            if val > bestv:
                                bestv = val
                                best = {"store": store, "meal": meal, "content": content,
                                        "network": net, "price_yuan": int(price),
                                        "media_yuan": int(m)}
    return best, bestv


PROBES = {
    1: ("office", "lunch", "menu", False, 39, 500),
    2: ("mall", "dinner", "occasion", False, 85, 1500),
    3: ("street", "lunch", "visit", False, 29, 120),
    4: ("office", "dinner", "visit", False, 85, 2600),
    5: ("mall", "party", "occasion", False, 119, 700),
}


def _scale(st, th):
    n = 0
    ss = 0.0
    for x, y, w in st["train"]:
        mu = 0.0
        for i in range(NF):
            if x[i]:
                mu += th[i] * x[i]
        ss += (y - mu) ** 2
        n += 1
    if n < 3:
        return 0.55
    v = ss / max(1.0, n - 4.0)
    return max(0.22, min(1.1, math.sqrt(v)))


def _record(st, obs, t, act):
    si = STORES.index(act["store"])
    mi = MEALS.index(act["meal"])
    di = obs.get("district_index") or [100, 100, 100]
    pp = obs.get("peer_prices_yuan") or [0, 0, 0]
    pd = obs.get("peer_through_day") or [0, 0, 0]
    st["acts"][t] = {"store": act["store"], "meal": act["meal"],
                     "content": act["content"], "network": bool(act["network"]),
                     "price": int(act["price_yuan"]), "media": int(act["media_yuan"]),
                     "limit": act.get("limit")}
    fat = 0.0
    for d in range(max(1, t - 5), t):
        pa = st["acts"].get(d)
        if pa is not None and pa["store"] == act["store"]:
            fat += 1.0
    fat /= 3.0
    st["ctx"][t] = (float(di[si]), float(pp[mi]), bool(pd[mi] >= t and pp[mi] > 0), _is_wknd(t), fat)
    key = (act["store"], act["meal"], act["content"], bool(act["network"]))
    st["combo"][key] = st["combo"].get(key, 0) + 1


def decide(observation):
    global ST
    try:
        if isinstance(observation, str):
            import json as _json
            observation = _json.loads(observation)
        obs = observation if isinstance(observation, dict) else {}
        t = int(obs.get("round", 1) or 1)
    except Exception:
        obs = {}
        t = 1
    try:
        if ST is None or (t == 1 and ST.get("acts")):
            ST = _state()
            ST["acts"] = {}
            ST["ctx"] = {}
        st = ST
        sf = obs.get("seat_forecast") or []
        for i in range(min(4, len(sf))):
            st["fc"][t + 1 + i] = _mat(sf[i])
        _ingest(st, obs)
        cash_y = int(obs.get("cash_fen", 0) or 0) // 100
        budget = max(0, cash_y - 800)
        if t in PROBES and t <= 5:
            store, meal, content, net, price, media = PROBES[t]
            sc = 1.0
            ref = st["batches"].get(1)
            if ref is not None:
                s1 = float(ref.get("sold", 0))
                sc = max(0.3, min(2.2, (s1 + 6.0) / 40.0))
            if t >= 2:
                media = int(round(media * sc))
            media = min(media, budget)
            act = {"store": store, "meal": meal, "content": content,
                   "network": net, "price_yuan": price, "media_yuan": int(media)}
            _record(st, obs, t, act)
            return act
        th = _fit(st)
        invA = _inv(st["A"])
        s = _scale(st, th)
        if t <= 9:
            kappa = 0.9
        elif t <= 14:
            kappa = 0.55
        elif t <= 18:
            kappa = 0.3
        else:
            kappa = 0.12
        ctx = _ctx(st, obs, t)
        act, val = _optimize(st, obs, t, ctx, th, invA, s, kappa, budget)
        if act is not None and val < 0.0:
            a0, v0 = _optimize(st, obs, t, ctx, th, invA, s, 0.0, 0)
            if a0 is not None:
                act, val = a0, v0
        if act is None or val < 0.0:
            act = {"store": "office", "meal": "lunch", "content": "menu",
                   "network": False, "price_yuan": 49, "media_yuan": 0, "limit": 0}
        act["media_yuan"] = int(max(0, min(act["media_yuan"], budget)))
        act["price_yuan"] = int(max(1, act["price_yuan"]))
        _record(st, obs, t, act)
        return act
    except Exception:
        try:
            cash_y = int(obs.get("cash_fen", 0) or 0) // 100
        except Exception:
            cash_y = 0
        return {"store": "office", "meal": "lunch", "content": "menu",
                "network": False, "price_yuan": 42, "media_yuan": 0}
