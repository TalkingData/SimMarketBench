"""Silent-listener win-back policy (standard library only)."""
import random
from collections import defaultdict

PRICE = 29.0
FEE = 0.96
ROY = 0.45
SEND = 0.38
TRIALC = 1.65
FULLNET = PRICE * FEE
HORIZON = 12
RENEW_R = 0.35
RENEW_NET = FULLNET - 4.0 * ROY
OPTLOSS = 6.0
DISCS = (0, 4, 8, 12, 16, 20, 24)
ARMS = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0)] + \
       [(th, 0, db) for th in (0, 1) for db in (1, 2, 3)]
MARM = ((0, 0, 0), (1, 0, 0))
_R = random.Random(987654321)
_G = {}


def _clamp(x, a, b):
    return a if x < a else (b if x > b else x)


def _rb(r):
    if r <= 3:
        return 0
    if r <= 6:
        return 1
    if r <= 11:
        return 2
    return 3


def _bb(b):
    if b <= 0:
        return 0
    if b <= 3:
        return 1
    if b <= 10:
        return 2
    return 3


def _fb(k):
    if k <= 2:
        return 0
    if k <= 6:
        return 1
    return 2


def _db(d):
    if d <= 0:
        return 0
    if d <= 8:
        return 1
    if d <= 16:
        return 2
    return 3


def _ak(th, tr, d):
    return (th, tr, 0 if tr else _db(d))


def _renew_value(t):
    s = 0.0
    p = RENEW_R
    w = t + 4
    while w <= HORIZON:
        s += p * RENEW_NET
        p *= RENEW_R
        w += 4
    return s


def _b(seg):
    g = _G
    v = g['base'].get(seg)
    if v is not None:
        return v
    v = g['p3'].get(seg[:4])
    if v is not None:
        return v
    v = g['p2'].get((seg[0], seg[1], seg[3]))
    if v is not None:
        return v
    v = g['p1'].get((seg[0], seg[3]))
    if v is not None:
        return v
    return g['p0g'].get((seg[3],), g['gr'])


def _rebuild_base():
    g = _G
    raw = g['base_raw']
    a3 = defaultdict(lambda: [0.0, 0.0])
    a2 = defaultdict(lambda: [0.0, 0.0])
    a1 = defaultdict(lambda: [0.0, 0.0])
    a0 = defaultdict(lambda: [0.0, 0.0])
    tn = 0.0
    tk = 0.0
    for seg, (n, k) in raw.items():
        show, rb, bb, mb = seg[0], seg[1], seg[2], seg[3]
        for d, key in ((a3, (show, rb, bb, mb)), (a2, (show, rb, mb)),
                       (a1, (show, mb)), (a0, (mb,))):
            c = d[key]
            c[0] += n
            c[1] += k
        tn += n
        tk += k
    g['gr'] = (tk + 1.0) / (tn + 10.0)
    p0 = {}
    for key, (n, k) in a0.items():
        p0[key] = (k + 1.0) / (n + 10.0)
    p1 = {}
    for key, (n, k) in a1.items():
        pr = p0[(key[1],)]
        p1[key] = (k + 30.0 * pr) / (n + 30.0)
    p2 = {}
    for key, (n, k) in a2.items():
        pr = p1[(key[0], key[2])]
        p2[key] = (k + 20.0 * pr) / (n + 20.0)
    p3 = {}
    for key, (n, k) in a3.items():
        pr = p2[(key[0], key[1], key[3])]
        p3[key] = (k + 15.0 * pr) / (n + 15.0)
    full = {}
    for seg, (n, k) in raw.items():
        pr = p3[seg[:4]]
        full[seg] = (k + 10.0 * pr) / (n + 10.0)
    g['p0g'] = p0
    g['p1'] = p1
    g['p2'] = p2
    g['p3'] = p3
    g['base'] = full


def _add(d, k, n, x):
    a = d.get(k)
    if a is None:
        a = d[k] = [0.0, 0.0]
    a[0] += n
    a[1] += x


def _init(obs):
    g = _G
    g['base_raw'] = {}
    g['cb_raw'] = {}
    g['ref0'] = [0.0, 0.0]
    g['opt0'] = [0.0, 0.0]
    cal = {}
    for row in obs.get('past_calendar') or []:
        cal[row[0]] = row
    weeks = sorted(cal)
    if not weeks:
        weeks = list(range(-15, 1))
        for w in weeks:
            cal[w] = [w, 1, 1, 0, 0]
    hist = {}
    for r in obs.get('history') or []:
        hist.setdefault(r[0], {})[r[1]] = r
    recs = []
    firstw = weeks[0] + 3
    for row in obs['listeners']:
        lid = row[0]
        show = row[1]
        prog0 = row[3]
        mu0 = row[4]
        evs = hist.get(lid) or {}
        eps = [evs[w][2] for w in sorted(evs) if evs[w][2] > 0]
        cur = eps[0] if eps else prog0
        last = weeks[0] - 1
        cmu = -99
        hasorder = False
        for w in evs:
            if evs[w][4] > 0:
                hasorder = True
        premu = -99
        if not hasorder and mu0 != -99:
            premu = mu0
        consent = 1
        plat = None
        for w in weeks:
            if cmu == -99 and premu != -99 and w >= premu - 3:
                cmu = premu
            crow = cal[w]
            lat = crow[1 + show]
            riv = crow[3 + show]
            upd = 1 if (plat is not None and lat > plat) else 0
            plat = lat
            rec = w - last
            back = lat - cur
            if back < 0:
                back = 0
            mrem = (cmu - w + 1) if cmu != -99 else 0
            mb = 0 if mrem <= 0 else (4 if mrem > 4 else mrem)
            e = evs.get(w)
            ep = e[2] if e else 0
            msg = e[3] if e else 0
            paid = e[4] if e else 0
            ref = e[5] if e else 0
            opt = e[6] if e else 0
            li = 1 if ep > 0 else 0
            if consent and w >= firstw:
                seg = (show, _rb(rec), _bb(back), mb, upd, riv)
                if msg == 0:
                    _add(g['base_raw'], seg, 1, li)
                    if li and mb <= 1:
                        _add(g['cb_raw'], (mb, _rb(rec)), 1, 1 if paid > 0 else 0)
                    if paid > 0:
                        g['ref0'][0] += 1
                        g['ref0'][1] += ref
                    g['opt0'][0] += 1
                    g['opt0'][1] += opt
                else:
                    recs.append((seg, msg, li, paid, ref, opt, mb))
            if ep > 0:
                last = w
                cur = ep
            if paid > 0 and not ref:
                cmu = w + 3
            if opt:
                consent = 0
    _rebuild_base()
    hl = {1: [0.0, 0.0], 2: [0.0, 0.0]}
    hc = {1: [0.0, 0.0], 2: [0.0, 0.0]}
    ho = {1: [0.0, 0.0], 2: [0.0, 0.0]}
    for (seg, msg, li, paid, ref, opt, mb) in recs:
        p0 = _b(seg)
        hl[msg][0] += li
        hl[msg][1] += p0
        ho[msg][0] += 1
        ho[msg][1] += opt
        if li and mb == 0:
            hc[msg][0] += 1
            hc[msg][1] += 1 if paid > 0 else 0
    l1 = hl[1][0] / hl[1][1] if hl[1][1] > 3 else 1.7
    l2 = hl[2][0] / hl[2][1] if hl[2][1] > 3 else 2.1
    g['L1'] = _clamp(l1, 1.05, 4.0)
    g['L2'] = _clamp(l2, 1.05, 6.0)
    cb0 = g['cb_raw'].get((0, 2), [0.0, 0.0])
    s_all = [0.0, 0.0]
    for (mb, rb), (n, k) in g['cb_raw'].items():
        if mb == 0:
            s_all[0] += n
            s_all[1] += k
    g['hist_s0'] = s_all
    g['S0'] = (s_all[1] + 2.0) / (s_all[0] + 20.0)
    s1 = [0.0, 0.0]
    for (mb, rb), (n, k) in g['cb_raw'].items():
        if mb == 1:
            s1[0] += n
            s1[1] += k
    g['S1'] = _clamp((s1[1] + 4.0 * g['S0']) / (s1[0] + 4.0), 0.02, 0.95)
    g['HC'] = (hc[2][1] + 1.0) / (hc[2][0] + 4.0)
    g['HO'] = (ho[1][1] + ho[2][1] + 1.0) / (ho[1][0] + ho[2][0] + 60.0)
    g['lift'] = {}
    g['conv'] = {}
    g['ref'] = {}
    g['opt'] = {}
    g['trial'] = [0.0, 0.0]
    g['tdelay'] = [0.0, 0.0]
    g['prev'] = {}
    g['thu'] = {}
    for th in (0, 1):
        for u in (0, 1):
            g['thu'][(th, u)] = [0.0, 0.0]
    g['ptrial'] = []
    g['ready'] = True


def _post_init(obs):
    g = _G
    orders = defaultdict(set)
    for r in obs.get('history') or []:
        if r[4] > 0 and not r[5]:
            orders[r[0]].add(r[1])
    n = 0
    k = 0
    for lid, ws in orders.items():
        for w in ws:
            if w + 4 <= 0:
                n += 1
                if w + 4 in ws:
                    k += 1
    global RENEW_R
    RENEW_R = _clamp((k + 3.0) / (n + 10.0), 0.05, 0.7)
    g['s0raw'] = [0.0, 0.0]
    g['ctl'] = _newb()
    g['cbb'] = [[0.0, 0.0] for _ in range(NB)]
    g['armb'] = {}
    for a in ARMS:
        g['armb'][a] = _newb()
    g['thb'] = {}
    for th in (0, 1):
        for u in (0, 1):
            g['thb'][(th, u)] = _newb()
    g['cal'] = 1.0
    g['pending'] = {}
    g['tr_obs'] = [0.0, 0.0]
    g['tr_E'] = 0.0
    g['tr_n'] = 0.0
    for a in ARMS:
        g['lift'][a] = [0.0, 0.0, 0.0]
        g['conv'][a] = [0.0, 0.0]
        g['ref'][a] = [0.0, 0.0]
        g['opt'][a] = [0.0, 0.0]


def _update(obs):
    g = _G
    prev = g.get('prev') or {}
    if not prev:
        return
    ev = {}
    for r in obs.get('events') or []:
        ev[r[0]] = r
    w = obs['round'] - 1
    c0 = g['S0']
    base = g['base_raw']
    s0 = g['s0raw']
    r0 = g['ref0']
    o0 = g['opt0']
    pend = g['pending']
    for lid, st in prev.items():
        seg, arm, expired, p0, bn = st
        e = ev.get(lid)
        li = 1 if (e is not None and e[5]) else 0
        paid = e[7] if e is not None else 0
        ref = e[8] if e is not None else 0
        opt = e[9] if e is not None else 0
        sent = 1 if (e is not None and e[1]) else 0
        if arm is None or not sent:
            CB = g['ctl'][bn]
            CB[0] += 1
            CB[1] += li
            CB[2] += p0
            _add(base, seg, 1, li)
            if li and expired:
                s0[0] += 1
                s0[1] += 1 if paid > 0 else 0
                CB = g['cbb'][bn]
                CB[0] += 1
                CB[1] += 1 if paid > 0 else 0
            if paid > 0:
                r0[0] += 1
                r0[1] += ref
            o0[0] += 1
            o0[1] += opt
        else:
            L = g['lift'][arm]
            L[0] += p0
            L[1] += li
            L[2] += 1
            TU = g['thu'][(arm[0], seg[4])]
            TU[0] += p0
            TU[1] += li
            O = g['opt'][arm]
            O[0] += 1
            O[1] += opt
            if expired and li and not arm[1] and not arm[2]:
                CB = g['cbb'][bn]
                CB[0] += 1
                CB[1] += 1 if paid > 0 else 0
            if expired and li and not arm[1]:
                C = g['conv'][arm]
                C[0] += 1
                C[1] += 1 if paid > 0 else 0
            if paid > 0:
                R = g['ref'][arm]
                R[0] += 1
                R[1] += ref
            if arm[1] and e[3]:
                g['tr_n'] += 1
                pend[lid] = (w, (1.0 if li else 0.0) * c0)
    for lid in list(pend):
        tw, ex = pend[lid]
        if tw == w - 1:
            e = ev.get(lid)
            paid = e[7] if e is not None else 0
            g['tr_obs'][0] += 1
            g['tr_obs'][1] += 1 if paid > 0 else 0
            g['tr_E'] += ex
            del pend[lid]
        elif tw < w - 1:
            del pend[lid]
    _rebuild_base()
    hn = g['hist_s0']
    g['S0'] = _clamp((hn[1] + s0[1] + 2.0) / (hn[0] + s0[0] + 20.0), 0.01, 0.95)

ROYC = ROY
ORDER_NET = FULLNET - 3.5 * ROY


def _ot(t):
    return ORDER_NET + _renew_value(t)


def _gam(shape):
    return _R.gammavariate(shape, 1.0) if shape > 0 else 0.0


def _bet(a, b):
    return _R.betavariate(a if a > 0.01 else 0.01, b if b > 0.01 else 0.01)


def _params(g):
    S0 = g['S0']
    r0 = g['ref0']
    q0 = _clamp((r0[1] + 1.0) / (r0[0] + 10.0), 0.0, 0.6)
    L1 = g['L1']
    L2 = g['L2']
    th_o = [0.0, 0.0]
    th_e = [0.0, 0.0]
    for a in ARMS:
        L = g['lift'][a]
        th_o[a[0]] += L[1]
        th_e[a[0]] += L[0]
    tot_o = th_o[0] + th_o[1]
    tot_e = th_e[0] + th_e[1] + 1e-9
    gm = tot_o / tot_e if tot_e > 1 else 1.0
    fth = {}
    for th in (0, 1):
        rat = (th_o[th] + 20.0 * gm) / (th_e[th] + 20.0) if th_e[th] > 0 else gm
        fth[th] = _clamp(rat / gm if gm > 1e-6 else 1.0, 0.65, 1.5)
    fac = {}
    for th in (0, 1):
        for u in (0, 1):
            TU = g['thu'][(th, u)]
            pr = gm * fth[th]
            rat = (TU[1] + 25.0 * pr) / (TU[0] + 25.0)
            fac[(th, u)] = _clamp(rat / gm if gm > 1e-6 else 1.0, 0.55, 1.7)
    cn = [0.0] * 4
    ck = [0.0] * 4
    rn = [0.0] * 4
    rk = [0.0] * 4
    for a in ARMS:
        if a[1]:
            continue
        db = a[2]
        C = g['conv'][a]
        R = g['ref'][a]
        cn[db] += C[0]
        ck[db] += C[1]
        rn[db] += R[0]
        rk[db] += R[1]
    cpar = {}
    qpar = {}
    for db in range(4):
        f = (ck[db] + 8.0 * S0) / (S0 * (cn[db] + 8.0)) if S0 > 1e-6 else 1.0
        f = _clamp(f, 0.6, 8.0)
        m = _clamp(S0 * f, 0.005, 0.95)
        st = 10.0
        cpar[db] = _bet(ck[db] + st * m, cn[db] - ck[db] + st * (1.0 - m))
        qm = _clamp((rk[db] + 2.0 * q0) / (rn[db] + 2.0), 0.0, 0.7)
        qpar[db] = _bet(rk[db] + 6.0 * qm, rn[db] - rk[db] + 6.0 * (1.0 - qm))
    tro = g['tr_obs']
    rho = _clamp(_gam(tro[1] + 1.5) / (g['tr_E'] + 6.0), 0.0, 3.0)
    HO = g['HO']
    ctl = g['ctl']
    tn = 0.0
    tk = 0.0
    tp = 0.0
    for b in range(NB):
        tn += ctl[b][0]
        tk += ctl[b][1]
        tp += ctl[b][2]
    g['cal'] = _clamp((tk + 5.0) / (tp + 5.0), 0.6, 2.0) if tp > 20 else 1.0
    cal = g['cal']
    rctl = []
    for b in range(NB):
        n, k, ps = ctl[b]
        pm = (ps / n if n > 2 else BMID[b]) * cal
        rctl.append((k + 10.0 * pm) / (n + 10.0))
    allb = [[0.0, 0.0] for _ in range(NB)]
    for a in ARMS:
        for b in range(NB):
            allb[b][0] += g['armb'][a][b][0]
            allb[b][1] += g['armb'][a][b][1]
    aE = sum(allb[b][0] * rctl[b] for b in range(NB))
    aK = sum(allb[b][1] for b in range(NB))
    gall = (aK + 30.0) / (aE + 30.0) if aE > 1 else 1.0
    tfac = {}
    for th in (0, 1):
        for u in (0, 1):
            TB = g['thb'][(th, u)]
            E = sum(TB[b][0] * rctl[b] for b in range(NB))
            K = sum(TB[b][1] for b in range(NB))
            r = (K + 60.0 * gall) / (E + 60.0) if E > 1 else gall
            tfac[(th, u)] = _clamp(r / gall if gall > 1e-6 else 1.0, 0.6, 1.6)
    rbin = []
    for b in range(NB):
        n, k = g['cbb'][b]
        rbin.append(_clamp((k + 40.0 * S0) / (n + 40.0), 0.005, 0.95))
    out = {}
    for a in ARMS:
        th, tr, db = a
        AB = g['armb'][a]
        E = sum(AB[b][0] * rctl[b] for b in range(NB))
        K = sum(AB[b][1] for b in range(NB))
        pr = (L2 if db else L1) * (1.12 if tr else 1.0) * fth[th]
        pm = 1.0 + 0.5 * (_clamp(pr, 1.0, 6.0) - 1.0)
        lv = (K + 20.0 * pm) / (E + 20.0)
        lv = _clamp(lv, 0.5, 8.0)
        O = g['opt'][a]
        ov = _bet(O[1] + 40.0 * HO, O[0] - O[1] + 40.0 * (1.0 - HO))
        if tr:
            cv, qv = 0.0, q0
        else:
            cv, qv = cpar[db], qpar[db]
        out[a] = (lv, cv, qv, ov)
    return out, q0, rho, tfac, rbin

DISC_VAL = {0: 0, 1: 8, 2: 16, 3: 24}
BEDGE = (0.012, 0.02, 0.03, 0.045, 0.06, 0.08, 0.10, 0.13, 0.16,
         0.20, 0.24, 0.30, 0.36, 0.44, 0.55)
BMID = (0.006, 0.016, 0.025, 0.037, 0.052, 0.07, 0.09, 0.115, 0.145,
        0.18, 0.22, 0.27, 0.33, 0.40, 0.49, 0.68)
NB = 16


def _bin(p):
    b = 0
    while b < NB - 1 and p >= BEDGE[b]:
        b += 1
    return b


def _newb():
    return [[0.0, 0.0, 0.0] for _ in range(NB)]


def _decide(obs):
    g = _G
    t = int(obs['round'])
    if not g.get('ready'):
        try:
            _init(obs)
            _post_init(obs)
        except Exception:
            g['broken'] = True
            return {'batches': []}
    else:
        try:
            _update(obs)
        except Exception:
            pass
    latest = obs['latest']
    upd = obs['updates']
    riv = obs['rival_releases']
    par, q0, rho, fac, rbin = _params(g)
    S0 = g['S0']
    S1 = g.get('S1', S0)
    rv = _renew_value(t)
    base_net = FULLNET - 1.6 + rv
    coef = {0: [], 1: []}
    for u in (0, 1):
        for a in ARMS:
            lv, cv, qv, ov = par[a]
            th, tr, db = a
            d = DISC_VAL[db]
            gain = (1.0 - qv) * ((PRICE - d) * FEE - 1.6 + rv) - qv * 1.4
            cf = cv / S0 if S0 > 1e-6 else 1.0
            coef[u].append((a, lv * fac[(th, u)], cf, gain, ov, tr, d))
    wl = HORIZON - t + 1
    ENG = 0.0
    tr_net = ORDER_NET + _renew_value(t + 1)
    groups = {}
    prev = {}
    explore = (0.25, 0.16, 0.10, 0.06, 0.04, 0.03, 0.02, 0.02)[min(t, 8) - 1]
    ncontact = 0
    for row in obs['listeners']:
        lid = row[0]
        show = row[1]
        last = row[2]
        prog = row[3]
        mu = row[4]
        if not row[6] or not row[5]:
            continue
        rec = t - last
        if rec < 2:
            continue
        mrem = (mu - t + 1) if mu != -99 else 0
        if mrem >= 2:
            continue
        back = latest[show] - prog
        if back < 0:
            back = 0
        expired = 1 if mrem <= 0 else 0
        seg = (show, _rb(rec), _bb(back), 0 if expired else 1,
               1 if upd[show] else 0, 1 if riv[show] else 0)
        p0 = _clamp(_b(seg) * g['cal'], 0.001, 0.95)
        bn = _bin(p0)
        cb = rbin[bn]
        eff = cb if expired else _clamp(S1 * (cb / S0 if S0 > 1e-6 else 1.0), 0.005, 0.95)
        b_ord = p0 * eff * base_net
        best = None
        bestv = 0.15
        for (a, lv, cf, gain, ov, tr, d) in coef[1 if upd[show] else 0]:
            if tr and not expired:
                continue
            p1 = p0 * lv
            if p1 > 0.98:
                p1 = 0.98
            dl = p1 - p0
            if dl < 0.0:
                dl = 0.0
            v = -SEND + dl * (ENG - ROY) - ov * OPTLOSS - b_ord
            if tr:
                ptr = _clamp(rho * p1 * cb, 0.0, 0.95)
                v += -TRIALC + ptr * tr_net
            else:
                c = _clamp(eff * cf, 0.0, 0.97)
                v += p1 * c * gain
            if v > bestv:
                bestv = v
                best = a
        arm = best
        if _R.random() < explore:
            cand = [a for a in ARMS if (expired or not a[1])]
            arm = cand[_R.randrange(len(cand))]
        if lid % 25 == 0:
            arm = None
        if arm is None:
            prev[lid] = (seg, None, expired, p0, bn)
            continue
        groups.setdefault(arm, []).append(lid)
        prev[lid] = (seg, arm, expired, p0, bn)
        ncontact += 1
    g['prev'] = prev
    batches = []
    for a, ids in groups.items():
        if not ids:
            continue
        b = {'ids': ids}
        if a[0]:
            b['message'] = 'release'
        if a[1]:
            b['trial'] = True
        dv = DISC_VAL[a[2]]
        if dv:
            b['discount_yuan'] = dv
        batches.append(b)
    return {'batches': batches}


def _simple(obs):
    t = int(obs.get('round', 1))
    ids = []
    for row in obs.get('listeners') or []:
        if row[5] and row[6] and t - row[2] >= 2:
            ids.append(row[0])
    if not ids:
        return {'batches': []}
    return {'batches': [{'ids': ids}]}


def decide(observation):
    try:
        if _G.get('broken'):
            return {'batches': []}
        return _decide(observation)
    except Exception:
        return {'batches': []}
