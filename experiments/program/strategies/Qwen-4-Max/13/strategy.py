import math

_SRC = ("campus", "office", "creator")
_ROUTES = ("blank", "course", "project", "library", "draft")
_DEF_FEAT = (0, 1, 3)
_LADDER = (99, 125, 79, 109, 89, 135, 69)
_PROBE = {}
_GREEDY_DAY = {3: 0, 6: 1, 9: 2, 12: 0, 15: 1, 18: 2}
_TR_LO, _TR_HI = 0.7, 1.45
_RNG_LO, _RNG_HI = 35, 30
_H, _TAU, _SHIFT = 12.0, 25.0, 12.0
_FLOOR, _CAP = 15, 400
_SHRINK_K, _EXTRA_PEN, _SMOOTH = 5.0, 0.0, 1

_mem = None


def _new_mem():
    return {"days": {}, "cohorts": {}, "sub_day": {}, "search": [[0.0]*4 for _ in range(3)],
            "last_receipt": 0, "actions": {}}


def _solve(A, b):
    n = len(b)
    M = [A[i][:] + [b[i]] for i in range(n)]
    for c in range(n):
        p = c
        for r in range(c+1, n):
            if abs(M[r][c]) > abs(M[p][c]):
                p = r
        if abs(M[p][c]) < 1e-12:
            M[c][c] += 1e-9
            p = c
        if p != c:
            M[c], M[p] = M[p], M[c]
        piv = M[c][c]
        for r in range(c+1, n):
            f = M[r][c]/piv
            if f:
                for k in range(c, n+1):
                    M[r][k] -= f*M[c][k]
    x = [0.0]*n
    for r in range(n-1, -1, -1):
        s = M[r][n] - sum(M[r][k]*x[k] for k in range(r+1, n))
        x[r] = s/M[r][r] if abs(M[r][r]) > 1e-12 else 0.0
    return x


def _fit(rows, nf, pmean, pprec):
    A = [[0.0]*nf for _ in range(nf)]
    b = [0.0]*nf
    for x, y, w in rows:
        for i in range(nf):
            b[i] += w*x[i]*y
            xi = x[i]
            for j in range(nf):
                A[i][j] += w*xi*x[j]
    for i in range(nf):
        A[i][i] += pprec[i]
        b[i] += pprec[i]*pmean[i]
    beta = _solve(A, b)
    vars_ = []
    for i in range(nf):
        e = [1.0 if k == i else 0.0 for k in range(nf)]
        col = _solve(A, e)
        vars_.append(max(0.0, col[i]))
    return beta, vars_


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def _ex(v):
    return math.exp(_clamp(v, -18.0, 1.2))


def _trial_on(mem, day, s):
    snap = mem["days"].get(day)
    if snap and snap["offer"] == "trial" and snap["through"][s] >= day:
        return 1.0
    return 0.0


def _decide(obs):
    global _mem
    rnd = int(obs.get("round", 1))
    if _mem is None or rnd == 1:
        _mem = _new_mem()
    mem = _mem
    regs = [int(v) for v in obs.get("registrations", [0, 0, 0])]
    slots = int(obs.get("import_slots", 0))
    opted = [int(v) for v in obs.get("opted_in", [0, 0, 0])]
    cash = int(obs.get("cash_fen", 0))
    offer = obs.get("rival_offer", "standard")
    through = [int(v) for v in obs.get("rival_through_day", [0, 0, 0])]
    mem["days"][rnd] = {"offer": offer, "through": through}

    receipt = obs.get("receipt") or {}
    if receipt and mem["last_receipt"] != rnd:
        mem["last_receipt"] = rnd
        sr = receipt.get("searches")
        if sr:
            for s in range(3):
                for f in range(4):
                    mem["search"][s][f] = mem["search"][s][f]*0.7 + float(sr[s][f])
        for c in receipt.get("cohorts", []):
            try:
                s = _SRC.index(c["source"])
            except (ValueError, KeyError):
                continue
            key = (int(c["registered_day"]), s)
            mem["cohorts"][key] = c
            if c.get("subscriptions") is not None and key not in mem["sub_day"]:
                mem["sub_day"][key] = rnd - 1

    routes = []
    for s in range(3):
        best, bv = _DEF_FEAT[s], -1.0
        for f in range(4):
            v = mem["search"][s][f] + (20.0 if f == _DEF_FEAT[s] else 0.0)
            if v > bv:
                bv, best = v, f
        routes.append(_ROUTES[best+1])

    drows, rrows, prices_seen, offsets = [], [], [], []
    for (d, s), c in mem["cohorts"].items():
        n = int(c.get("registrations", 0))
        if n <= 0:
            continue
        p = int(c.get("price_yuan", 99))
        cov = int(c.get("imports", 0))/n
        sub = c.get("subscriptions")
        ret = c.get("retained")
        off = 1.0 if s == 1 else 0.0
        cre = 1.0 if s == 2 else 0.0
        pz = (p-99)/50.0
        if sub is not None:
            sub = int(sub)
            sd = mem["sub_day"].get((d, s), d+7)
            offsets.append(sd-d)
            ts = _trial_on(mem, sd, s)
            tg = _trial_on(mem, d, s)
            y = math.log((sub+0.5)/(n+1.0))
            drows.append(([1.0, pz, ts, tg, cov, cov*cov, off, cre], y, sub+2.0, p))
            prices_seen.append(p)
        if ret is not None and sub is not None and int(sub) > 0:
            y = math.log((int(ret)+0.5)/(int(sub)+1.0))
            rrows.append(([1.0, pz, cov, off, cre], y, int(sub)+2.0))

    db, dv = _fit([(r[0], r[1], r[2]) for r in drows], 8,
                  [math.log(0.18), -0.55, -0.30, -0.20, 0.35, -0.10, 0.0, 0.0],
                  [0.05, 1.5, 1.0, 1.0, 1.0, 2.0, 0.5, 0.5])
    rb, rv = _fit(rrows, 5, [math.log(0.85), -0.10, 0.08, 0.0, 0.0],
                  [0.1, 2.0, 1.5, 0.5, 0.5])
    off_est = 7
    if offsets:
        offsets.sort()
        off_est = offsets[len(offsets)//2]

    # covariate-adjusted targets for local price curve
    loc = []
    for x, y, w, p in drows:
        base = db[2]*x[2] + db[3]*x[3] + db[4]*x[4] + db[5]*x[5] + db[6]*x[6] + db[7]*x[7]
        loc.append((p, y-base, w))
    H = _H
    TAU = _TAU

    def curve(p):
        S0 = S1 = S2 = T0 = T1 = 0.0
        for pi, zi, wi in loc:
            u = wi*math.exp(-0.5*((pi-(p-_SHIFT))/H)**2)
            if u < 1e-6:
                continue
            dd = (pi-p)/50.0
            S0 += u; S1 += u*dd; S2 += u*dd*dd
            T0 += u*zi; T1 += u*dd*zi
        glob = db[0] + db[1]*(p-99)/50.0
        if S0 < 1e-6:
            return glob
        A = [[S0, S1], [S1, S2+TAU]]
        b = [T0, T1+TAU*db[1]]
        ab = _solve(A, b)
        wl = S0/(S0+12.0)
        return wl*ab[0] + (1.0-wl)*glob

    def q_s(lq, s, cov, ts, tg):
        off = 1.0 if s == 1 else 0.0
        cre = 1.0 if s == 2 else 0.0
        return _clamp(_ex(lq + db[2]*ts + db[3]*tg + db[4]*cov + db[5]*cov*cov + db[6]*off + db[7]*cre), 0.0004, 0.95)

    def r_s(p, s, cov):
        off = 1.0 if s == 1 else 0.0
        cre = 1.0 if s == 2 else 0.0
        return _clamp(_ex(rb[0] + rb[1]*(p-99)/50.0 + rb[2]*cov + rb[3]*off + rb[4]*cre), 0.03, 0.98)

    ts_f = [1.0 if (offer == "trial" and through[s] >= rnd+off_est) else 0.0 for s in range(3)]
    tg_f = [1.0 if (offer == "trial" and through[s] >= rnd) else 0.0 for s in range(3)]

    kap = 1.0 if rnd <= 10 else (0.5 if rnd <= 15 else 0.0)
    b4e = db[4] + kap*math.sqrt(dv[4])
    b5e = db[5]
    r2e = rb[2] + kap*math.sqrt(rv[2])

    def waterfill(price, lq, budget, greedy_first=None):
        alloc = [0, 0, 0]
        left = budget
        if greedy_first is not None:
            ok = False
            for s in range(3):
                if regs[s] <= 0:
                    continue
                c = 0.5
                q = q_s(lq, s, c, ts_f[s], tg_f[s])
                r = _clamp(_ex(rb[0] + rb[1]*(price-99)/50.0 + r2e*c
                               + rb[3]*(1.0 if s == 1 else 0.0) + rb[4]*(1.0 if s == 2 else 0.0)), 0.03, 0.98)
                m = 0.96*price*r - 9.0
                mg = q*((b4e + 2.0*b5e*c)*m + 0.96*price*r*r2e)
                if mg > 1.6:
                    ok = True
                    break
            if ok:
                order = [greedy_first] + [s for s in range(3) if s != greedy_first]
                for s in order:
                    a = min(regs[s], left)
                    alloc[s] = a
                    left -= a
            return alloc
        while left > 0:
            best_s, best_m = -1, 1.6
            for s in range(3):
                n = regs[s]
                if n <= 0 or alloc[s] >= n:
                    continue
                step = max(1, min(int(0.05*n)+1, n-alloc[s], left))
                c = (alloc[s] + 0.5*step)/n
                q = q_s(lq, s, c, ts_f[s], tg_f[s])
                r = _clamp(_ex(rb[0] + rb[1]*(price-99)/50.0 + r2e*c
                               + rb[3]*(1.0 if s == 1 else 0.0) + rb[4]*(1.0 if s == 2 else 0.0)), 0.03, 0.98)
                m = 0.96*price*r - 9.0
                mg = q*((b4e + 2.0*b5e*c)*m + 0.96*price*r*r2e)
                if mg > best_m:
                    best_m, best_s, best_step = mg, s, step
            if best_s < 0:
                break
            alloc[best_s] += best_step
            left -= best_step
        return alloc

    prev_price = mem["actions"].get(rnd-1, {}).get("price_yuan", 99)
    plan = waterfill(prev_price, curve(prev_price), slots,
                     _GREEDY_DAY.get(rnd) if rnd in _GREEDY_DAY else None)
    covp = [plan[s]/regs[s] if regs[s] > 0 else 0.0 for s in range(3)]

    if prices_seen:
        lo = max(_FLOOR, min(prices_seen)-_RNG_LO)
        hi = min(_CAP, max(prices_seen)+_RNG_HI)
    else:
        lo, hi = 15, 200
    if hi < lo:
        hi = lo
    obs_lo = min(prices_seen) if prices_seen else 99
    obs_hi = max(prices_seen) if prices_seen else 99
    best_p, best_v = 99, -1e18
    for p in range(lo, hi+1):
        pen = _EXTRA_PEN*(max(0.0, (p-obs_hi)/50.0) + max(0.0, (obs_lo-p)/50.0))
        lq = curve(p) - pen
        t = 0.0
        for s in range(3):
            if regs[s] <= 0:
                continue
            q = q_s(lq, s, covp[s], ts_f[s], tg_f[s])
            r = r_s(p, s, covp[s])
            t += regs[s]*q*(0.96*p*r - 9.0)
        if t > best_v:
            best_v, best_p = t, p
    if best_v <= -1e17:
        best_p = 99
    nd = len(set(prices_seen))
    if _SHRINK_K > 0 and nd > 0:
        w = nd/(nd+_SHRINK_K)
        best_p = int(round(w*best_p + (1.0-w)*99))
    if _SMOOTH > 1:
        recs = mem.setdefault("recs", [])
        recs.append(best_p)
        k = min(_SMOOTH, len(recs))
        best_p = int(round(sum(recs[-k:])/k))

    if rnd <= 7:
        price = _LADDER[rnd-1]
    else:
        price = best_p
        if rnd in _PROBE:
            price = int(round(best_p*_PROBE[rnd]))
        else:
            price = int(_clamp(price, prev_price*_TR_LO, prev_price*_TR_HI))
        price = int(_clamp(price, _FLOOR, _CAP))
    price = max(1, int(price))

    imports = waterfill(price, curve(price), slots,
                        _GREEDY_DAY.get(rnd) if rnd in _GREEDY_DAY else None)
    reminders = [opted[s] for s in range(3)]

    cost = 160*sum(imports) + 12*sum(reminders)
    if cost > cash:
        for s in sorted(range(3), key=lambda s: -imports[s]):
            while imports[s] > 0 and cost > cash:
                imports[s] -= 1
                cost -= 160
        for s in range(2, -1, -1):
            while reminders[s] > 0 and cost > cash:
                reminders[s] -= 1
                cost -= 12

    action = {"routes": routes, "imports": [int(v) for v in imports],
              "reminders": [int(v) for v in reminders], "price_yuan": int(price)}
    mem["actions"][rnd] = action
    return action


def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        try:
            opted = observation.get("opted_in", [0, 0, 0])
            cash = int(observation.get("cash_fen", 0))
            rem = [int(v) for v in opted]
            while 12*sum(rem) > cash:
                for s in range(2, -1, -1):
                    if rem[s] > 0:
                        rem[s] -= 1
                        break
                else:
                    break
            return {"routes": ["course", "project", "draft"], "imports": [0, 0, 0],
                    "reminders": rem, "price_yuan": 99}
        except Exception:
            return {"price_yuan": 99}
