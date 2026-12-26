"""28-day used-phone acquisition strategy (Python standard library only)."""
import math

ROWS = ("desk1", "desk2", "visit1", "visit2", "mail1", "mail2")
HAND = (12.0, 12.0, 32.0, 32.0, 20.0, 20.0)
INSP = 15.0
SHIP = 14.0
RET = 18.0
FEE = 0.015
SCREEN0 = 0.12
PMUL = 1.0
LIMBIG = 0.0
BLEND = 0.20
BANCHOR = 0.85
NOLIM = 1
S = {}


def _f(x, d=0.0):
    if isinstance(x, bool) or x is None:
        return d
    try:
        v = float(x)
    except Exception:
        return d
    if v != v or v in (float("inf"), float("-inf")):
        return d
    return v


def _a(x, n, d=0.0):
    o = [d] * n
    if isinstance(x, (list, tuple)):
        for k in range(min(n, len(x))):
            o[k] = _f(x[k], d)
    return o


def _c(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def _reset():
    S.clear()
    S["R"] = 0.90
    S["e"] = 2.5
    S["p"] = 0.88
    S["mix"] = [[0.30, 0.40, 0.30] for _ in range(6)]
    S["q1"] = [0.30] * 6
    S["org"] = [18.0] * 6
    S["orgok"] = [False] * 6
    S["yld"] = [2.0] * 6
    S["cons"] = [0.70] * 6
    S["samp"] = [[] for _ in range(6)]
    S["carry"] = [[0.0, 0.0, 0.0] for _ in range(6)]
    S["Rmul"] = [1.0, 1.03, 0.86, 0.94]
    S["pmul"] = [1.0, 1.03, 0.88, 0.94]
    S["gprofit"] = [0.0] * 4
    S["gship"] = [0.0] * 4
    S["ggross"] = [0.0] * 4
    S["gins"] = [0.0] * 4
    S["gref"] = [0.0] * 4
    S["gden"] = [0.0] * 4
    S["cdirect"] = 0.0
    S["cscreen"] = 0.0
    S["screen"] = SCREEN0
    S["capg"] = 0.36
    S["padj"] = 1.0
    S["boost"] = 1.0
    S["fill"] = 1.0
    S["pred"] = 0.0
    S["rprofit"] = [0.0] * 6
    S["rcon"] = [0.0] * 6
    S["prevW"] = None
    S["prev"] = None
    S["tgtp"] = 0.0
    S["accp"] = 0.0


def _wavg(w, mix):
    return w[0] * mix[0] + w[1] * mix[1] + w[2] * mix[2]


def _learn(obs, W):
    rec = obs.get("receipt")
    if not isinstance(rec, dict) or not rec:
        return
    panel = rec.get("panel") or []
    flow = rec.get("flow") or []
    lots = rec.get("lots") or []
    prev = S["prev"] or [{}] * 6
    Wp = S["prevW"] or W
    e = S["e"]
    acc = slrej = apps_t = 0.0
    ins_t = buy_t = 0.0
    num_reg = den_reg = 0.0
    for i in range(6):
        p = _a(panel[i] if i < len(panel) else None, 15)
        fl = _a(flow[i] if i < len(flow) else None, 13)
        pos, con, consent, rep, apps = p[0], p[1], p[2], p[3], p[4]
        acc += p[11]
        slrej += p[13]
        apps_t += apps
        insA, insB, insC = fl[0], fl[1], fl[2]
        refused, bought, paid, intake = fl[4], fl[5], fl[6], fl[7]
        shipped, gross, revx, clr = fl[8], fl[9], fl[10], fl[11]
        ins = insA + insB + insC
        ins_t += ins
        buy_t += bought
        w = _a(Wp[i % 2] if i % 2 < len(Wp) else None, 3, 1000.0)
        mix = S["mix"][i]
        if ins >= 4:
            nm = [insA / ins, insB / ins, insC / ins]
            S["mix"][i] = [0.65 * mix[k] + 0.35 * nm[k] for k in range(3)]
            mix = S["mix"][i]
        wa = _wavg(w, mix)
        tot_sh = shipped + clr
        if tot_sh > 0:
            rv = _c(revx / tot_sh, 0.0, 1.0)
            cg = clr * wa * (0.85 - 0.20 * rv)
            num_reg += gross - cg
            den_reg += shipped * wa
            S["rprofit"][i] += gross * (1 - FEE) - paid - intake - refused * RET - tot_sh * SHIP
        S["rcon"][i] += con
        if con > 0:
            S["cons"][i] = _c(0.6 * S["cons"][i] + 0.4 * (consent / con), 0.05, 1.0)
        pv = prev[i] if i < len(prev) else {}
        bud = _f(pv.get("budget"))
        if bud <= 0.5 and con > 0:
            S["org"][i] = con if not S["orgok"][i] else 0.6 * S["org"][i] + 0.4 * con
            S["orgok"][i] = True
        elif pos > 0:
            base = S["org"][i] if S["orgok"][i] else S["org"][i ^ 1]
            y = (con - base) / pos
            if y > 0.05:
                S["yld"][i] = _c(0.6 * S["yld"][i] + 0.4 * y, 0.15, 15.0)
        pool = _f(pv.get("pool"))
        ratio = _f(pv.get("ratio"), 1.0)
        if pool >= 8 and ratio > 0.2:
            q = apps / pool
            S["samp"][i].append((math.log(ratio), math.log(max(1e-4, q)), pool))
            if len(S["samp"][i]) > 10:
                S["samp"][i].pop(0)
            if q > 0.002:
                q1 = _c(q / (ratio ** e), 0.005, 1.2)
                S["q1"][i] = _c(0.55 * S["q1"][i] + 0.45 * q1, 0.005, 1.2)
        S["cdirect"] += max(0.0, con - rep)
        S["cscreen"] += rep
        S["carry"][i] = [p[8], p[9], p[10]]
    if ins_t >= 6:
        S["p"] = _c(0.75 * S["p"] + 0.25 * _c(buy_t / ins_t, 0.3, 1.0), 0.4, 0.99)
    if den_reg >= 6000 and num_reg > 0:
        ro = _c(num_reg / den_reg, 0.45, 1.35)
        wt = _c(den_reg / 200000.0, 0.10, 0.45)
        S["R"] = _c((1 - wt) * S["R"] + wt * ro, 0.5, 1.3)
    sxy = sxx = 0.0
    for i in range(6):
        sm = S["samp"][i]
        if len(sm) < 3:
            continue
        tw = sum(t[2] for t in sm)
        if tw <= 0:
            continue
        mx = sum(t[0] * t[2] for t in sm) / tw
        my = sum(t[1] * t[2] for t in sm) / tw
        for x, y, n in sm:
            w = min(n, 200.0)
            sxy += w * (x - mx) * (y - my)
            sxx += w * (x - mx) * (x - mx)
    if sxx > 1e-6:
        eo = _c(sxy / sxx, 0.5, 12.0)
        S["e"] = _c(0.55 * S["e"] + 0.45 * eo, 0.6, 12.0)
    for lot in lots:
        a = _a(lot, 16)
        g = int(_c(a[2], 0, 3))
        row = int(_c(a[1], 0, 5))
        w = _a(Wp[row % 2] if row % 2 < len(Wp) else None, 3, 1000.0)
        wa = _wavg(w, S["mix"][row])
        sh = a[11] + a[14]
        S["gins"][g] += a[3] + a[4] + a[5]
        S["gref"][g] += a[7]
        S["gship"][g] += sh
        S["ggross"][g] += a[12]
        S["gden"][g] += sh * wa
        S["gprofit"][g] += a[12] * (1 - FEE) - a[9] - a[10] - a[7] * RET - sh * SHIP
    for g in range(1, 4):
        if S["gins"][g] >= 20:
            pg = _c(1.0 - S["gref"][g] / S["gins"][g], 0.4, 0.99)
            S["pmul"][g] = _c(0.88 * S["pmul"][g] + 0.12 * (pg / max(0.4, S["p"])), 0.6, 1.15)
        if S["gden"][g] >= 20000 and S["R"] > 0:
            rg = _c(S["ggross"][g] / (S["gden"][g] * S["R"]), 0.6, 1.25)
            S["Rmul"][g] = _c(0.88 * S["Rmul"][g] + 0.12 * rg, 0.6, 1.25)
    if S["cdirect"] > 200 and S["cscreen"] > 200:
        pd = S["gprofit"][0] / S["cdirect"]
        ps = (S["gprofit"][1] + S["gprofit"][2] + S["gprofit"][3]) / S["cscreen"] - 9.0
        if ps > pd * 1.06:
            S["screen"] = _c(S["screen"] + 0.06, 0.05, 0.75)
        elif pd > ps * 1.06:
            S["screen"] = _c(S["screen"] - 0.06, 0.05, 0.75)
    den_a = max(1.0, acc + slrej)
    if slrej > 0.08 * den_a:
        S["capg"] = _c(S["capg"] * 0.93, 0.18, 0.45)
        S["padj"] = _c(S["padj"] * 0.96, 0.65, 1.10)
        S["boost"] = _c(S["boost"] * 0.94, 0.80, 2.20)
    else:
        S["padj"] = _c(0.85 * S["padj"] + 0.15, 0.65, 1.10)
        if slrej < 0.02 * den_a:
            S["capg"] = _c(S["capg"] * 1.03, 0.18, 0.45)
        if S["tgtp"] > 0 and acc < 0.92 * S["tgtp"]:
            S["boost"] = _c(S["boost"] * 1.10, 0.80, 2.20)
        else:
            S["boost"] = _c(S["boost"] * 0.98, 0.80, 2.20)
    S["accp"] = acc


def _rowvals(i, W, peer, g=0):
    w = W[i % 2]
    mix = S["mix"][i]
    anch = [max(peer[0][k], peer[1][k]) for k in range(3)]
    if sum(anch) <= 0:
        anch = [0.75 * w[k] for k in range(3)]
    A = max(1.0, _wavg(anch, mix))
    P = max(0.4, S["p"] * S["pmul"][g])
    Rg = S["R"] * S["Rmul"][g]
    fees = HAND[i] + INSP
    V = P * (Rg * _wavg(w, mix) * (1 - FEE) - SHIP) - fees - (1 - P) * RET
    cap = [Rg * w[k] * (1 - FEE) - SHIP - (fees + (1 - P) * RET) / P for k in range(3)]
    return A, V, P, cap, anch


def _table(pr):
    lim = 2000000000000000.0
    v = [min(max(0.0, _f(x)), lim) for x in pr]
    b = int(math.floor(v[2] + 0.5))
    a = int(max(0.0, math.floor(v[0] + 0.5) - b))
    u = int(max(0.0, math.floor(v[1] + 0.5) - b))
    if b + a + u <= 0:
        return None
    return [b, a, u]


def _decide(obs):
    if not isinstance(obs, dict):
        obs = {}
    rnd = int(_c(_f(obs.get("round"), 1.0), 1, 28))
    if not S or rnd == 1:
        _reset()
    Wr = obs.get("wholesale") or [[1500, 1200, 900], [3000, 2400, 1800]]
    W = [_a(Wr[m] if m < len(Wr) else None, 3, 1000.0) for m in range(2)]
    for m in range(2):
        for k in range(3):
            if W[m][k] <= 0:
                W[m][k] = 100.0
    _learn(obs, W)
    ch = obs.get("channels") or {}
    avail = max(0.0, _f(obs.get("available_yuan")))
    slots = _a(obs.get("inspection_slots"), 3, 0.0)
    peers, cost, sup = [], [], []
    for key in ROWS:
        c = ch.get(key) or {}
        py = c.get("peer_yuan") or []
        peers.append([_a(py[0] if len(py) > 0 else None, 3, 0.0),
                      _a(py[1] if len(py) > 1 else None, 3, 0.0)])
        cost.append(max(1.0, _f(c.get("contact_yuan"), 25.0)))
        sup.append(max(0.0, _f(c.get("positions"), 0.0)))
    e = S["e"]
    vals = [_rowvals(i, W, peers[i], 0) for i in range(6)]
    carry = [sum(S["carry"][i]) for i in range(6)]
    free = [S["org"][i] + carry[i] for i in range(6)]
    cpc = [cost[i] / max(0.15, S["yld"][i]) for i in range(6)]
    mm = [max(25.0, 0.03 * vals[i][1]) for i in range(6)]
    fmax = []
    for i in range(6):
        A, V, P, cap, anch = vals[i]
        fm = (V - mm[i]) / (P * A)
        fc = min([cap[k] / anch[k] for k in range(3) if anch[k] > 0] or [fm])
        fmax.append(max(0.05, min(fm, fc, 1.9)))
    wavg_all = sum(_wavg(W[i % 2], S["mix"][i]) for i in range(6)) / 6.0
    freeze = 0.85 * wavg_all + 70.0
    cash_cap = 0.90 * avail / max(150.0, freeze)
    target = max(0.0, min(S["capg"] * sum(slots), cash_cap))
    S["tgtp"] = target
    padj = S["padj"]
    boost = S["boost"]
    underfill = S["accp"] < 0.92 * S["tgtp"] if S["tgtp"] > 0 else True

    def fac(i, lam):
        A, V, P, cap, anch = vals[i]
        if V - lam <= mm[i]:
            return 0.0
        return _c(padj * e * (V - lam) / ((e + 1.0) * P * A), 0.2, fmax[i])

    def plan(lam, buds):
        tot = 0.0
        fs, qs, ds = [], [], []
        for i in range(6):
            f = fac(i, lam)
            if f <= 0.0:
                fs.append(0.0); qs.append(0.0); ds.append(0.0)
                continue
            q = min(0.95, S["q1"][i] * (f ** e))
            pool = free[i] + S["yld"][i] * min(sup[i], buds[i] / cost[i])
            fs.append(f); qs.append(q); ds.append(pool * q)
            tot += pool * q
        return tot, fs, qs, ds

    buds = [sup[i] * cost[i] for i in range(6)]
    lam = 0.0
    fs = [0.0] * 6
    qs = [0.0] * 6
    alloc = [0.0] * 6
    for _ in range(3):
        if plan(0.0, buds)[0] <= target:
            lam = 0.0
        else:
            lo, hi = 0.0, max(1.0, max(v[1] for v in vals))
            for _ in range(30):
                mid = 0.5 * (lo + hi)
                if plan(mid, buds)[0] > target:
                    lo = mid
                else:
                    hi = mid
            lam = 0.5 * (lo + hi)
        _, fs, qs, ds = plan(lam, buds)
        order = sorted(range(6), key=lambda k: -(vals[k][1] - fs[k] * vals[k][2] * vals[k][0]))
        rem = target * 1.05
        alloc = [0.0] * 6
        for i in order:
            if fs[i] <= 0.0 or qs[i] <= 0.0:
                continue
            take = min(ds[i], rem)
            alloc[i] = take
            rem = max(0.0, rem - take)
        nb = [0.0] * 6
        for i in range(6):
            if alloc[i] <= 0.01 or qs[i] <= 0.002:
                continue
            need = alloc[i] / qs[i]
            pos = max(0.0, need - free[i]) / max(0.15, S["yld"][i])
            pca = qs[i] * (vals[i][1] - vals[i][2] * fs[i] * vals[i][0])
            thr = cpc[i] * 1.02
            if pca < thr and rnd > 2:
                nb[i] = 0.0
            else:
                nb[i] = min(sup[i], pos * 1.08 * boost) * cost[i]
        if max(abs(nb[i] - buds[i]) for i in range(6)) < 1.0:
            buds = nb
            break
        buds = nb
    if lam <= 1e-6 and BLEND > 0.0:
        for i in range(6):
            if fs[i] > 0.0:
                fs[i] = _c((1.0 - BLEND) * fs[i] + BLEND * BANCHOR, 0.2, fmax[i])
    if lam <= 1e-6 and PMUL != 1.0:
        for i in range(6):
            if fs[i] > 0.0:
                fs[i] = _c(fs[i] * PMUL, 0.2, fmax[i])
    if rnd == 1:
        fs = [min(1.0, fmax[i]) for i in range(6)]
    elif rnd == 2:
        fs = [min(0.93, fmax[i]) for i in range(6)]
    else:
        for i in range(6):
            if fs[i] > 0.0:
                amp = 0.12 if rnd <= 8 else 0.10
                sgn = 1.0 if (rnd + i) % 2 == 0 else -1.0
                fs[i] = _c(fs[i] * (1.0 + amp * sgn), 0.2, fmax[i])
    budgets = list(buds)
    for i in range(6):
        if fs[i] > 0.0:
            qs[i] = min(0.95, S["q1"][i] * (fs[i] ** e))
            pool = free[i] + S["yld"][i] * min(sup[i], budgets[i] / cost[i])
            want = pool * qs[i]
            alloc[i] = min(want, max(alloc[i], want * 0.9))
        else:
            alloc[i] = 0.0
        if rnd == 1:
            budgets[i] = 0.0 if i % 2 == 0 else sup[i] * 0.55 * cost[i]
        elif rnd == 2:
            budgets[i] = min(sup[i], max(budgets[i] / cost[i], sup[i] * 0.45)) * cost[i]
    checks = [0] * 6
    for i in range(6):
        if rnd >= 28 or vals[i][1] <= mm[i] or fs[i] <= 0.0:
            continue
        expcon = S["org"][i] + S["yld"][i] * min(sup[i], budgets[i] / cost[i])
        checks[i] = int(max(0.0, math.floor(expcon * S["cons"][i] * S["screen"])))
    tc = sum(checks)
    if tc > 600:
        sc = 600.0 / tc
        checks = [int(c * sc) for c in checks]
    reserve = min(0.55 * avail, target * freeze * 1.05)
    lim = max(0.0, min(avail * 0.96, avail - reserve))
    tot = sum(budgets) + 9.0 * sum(checks)
    if tot > lim and tot > 0.0:
        sc = lim / tot
        budgets = [b * sc for b in budgets]
        checks = [int(c * sc) for c in checks]
    act, last = {}, []
    for i in range(6):
        A, V, P, cap, anch = vals[i]
        ins = {}
        b = int(max(0, math.floor(budgets[i])))
        if b > 0:
            ins["budget"] = b
        if checks[i] > 0:
            ins["checks"] = checks[i]
        f = fs[i]
        cp = S["carry"][i]
        if f <= 0.0 or V <= mm[i] or alloc[i] <= 0.01:
            ins["limit"] = 0
            ins["direct"] = None
            ins["clear"] = None
            ins["review"] = None
            ins["missing"] = None
            act[ROWS[i]] = ins
            last.append({"budget": float(b), "pool": 0.0, "ratio": 1.0})
            continue
        lim_i = int(max(1, math.ceil(alloc[i] * 1.22) + 2))
        if rnd == 1 or (LIMBIG > 0.0 and lam <= 1e-6):
            fac_lim = 0.5 if rnd == 1 else LIMBIG
            lim_i = int(max(lim_i, math.ceil(target * fac_lim) + 5))
        if NOLIM and lam <= 1e-6 and rnd >= 3:
            pass
        else:
            ins["limit"] = lim_i
        pr = [max(0.0, min(f * anch[k], cap[k] - mm[i] * 0.6)) for k in range(3)]
        ins["direct"] = _table(pr)
        for g, key in ((1, "clear"), (2, "review"), (3, "missing")):
            if cp[g - 1] <= 0:
                ins[key] = None
                continue
            Ag, Vg, Pg, capg2, anchg = _rowvals(i, W, peers[i], g)
            if Vg - lam <= mm[i] or Ag <= 0:
                ins[key] = None
                continue
            fmg = (Vg - mm[i]) / (Pg * Ag)
            fcg = min([capg2[k] / anchg[k] for k in range(3) if anchg[k] > 0] or [fmg])
            hi_g = max(0.05, min(fmg, fcg, 1.9))
            fg = _c(padj * e * (Vg - lam) / ((e + 1.0) * Pg * Ag), 0.2, hi_g)
            prg = [max(0.0, min(fg * anchg[k], capg2[k] - mm[i] * 0.6)) for k in range(3)]
            ins[key] = _table(prg)
        act[ROWS[i]] = ins
        expcon = S["org"][i] + S["yld"][i] * min(sup[i], b / cost[i])
        dpool = max(0.0, expcon - checks[i])
        wsum = dpool + sum(cp)
        if wsum > 0.0:
            numv = dpool * _wavg(pr, S["mix"][i])
            for g in range(3):
                t = ins[("clear", "review", "missing")[g]]
                if t and cp[g] > 0:
                    numv += cp[g] * _wavg([t[0] + t[1], t[0] + t[2], t[0]], S["mix"][i])
            eff = numv / wsum
        else:
            eff = _wavg(pr, S["mix"][i])
        last.append({"budget": float(b), "pool": wsum, "ratio": eff / A})
    S["prev"] = last
    S["prevW"] = W
    return act


def _safe(obs):
    if not isinstance(obs, dict):
        return {}
    Wr = obs.get("wholesale") or [[1500, 1200, 900], [3000, 2400, 1800]]
    W = [_a(Wr[m] if m < len(Wr) else None, 3, 1000.0) for m in range(2)]
    avail = max(0.0, _f(obs.get("available_yuan")))
    ch = obs.get("channels") or {}
    per = avail * 0.85 / 6.0
    act = {}
    for i, key in enumerate(ROWS):
        w = W[i % 2]
        c = ch.get(key) or {}
        cu = max(1.0, _f(c.get("contact_yuan"), 25.0))
        sp = max(0.0, _f(c.get("positions"), 0.0))
        b = int(min(per, sp * cu * 0.3))
        act[key] = {"budget": b, "limit": 30,
                    "direct": _table([0.6 * w[0], 0.6 * w[1], 0.6 * w[2]]),
                    "clear": None, "review": None, "missing": None}
    return act


def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        try:
            return _safe(observation)
        except Exception:
            return {}
