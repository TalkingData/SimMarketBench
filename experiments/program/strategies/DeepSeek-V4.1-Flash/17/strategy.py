import math

ZONES = ('residential', 'business', 'hub')
SLOTS = ('morning', 'midday', 'evening')
CELLS = [(z, s) for s in SLOTS for z in ZONES]
MP = 20000.0
MARGIN = 700.0
STATE = {}


def _clip(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _sig(x):
    if x >= 0.0:
        e = math.exp(-x)
        return 1.0 / (1.0 + e)
    e = math.exp(x)
    return e / (1.0 + e)


def _logit(p):
    p = _clip(p, 0.0001, 0.9999)
    return math.log(p / (1.0 - p))


def _f(x, d=0.0):
    try:
        return float(x)
    except Exception:
        return d


def _i(x, d=0):
    try:
        return int(x)
    except Exception:
        return d


def _reset():
    global STATE
    STATE = {
        'r': 0,
        'obs': None,
        'act': None,
        'cells': {},
        'bd': 1.5,
        'bs': 2.0,
        'spend_mult': 6.0,
        'last_target': 0.0,
        'betas': False
    }


def _rowmap(obs):
    out = {}
    for row in (obs.get('board') or []):
        z = row.get('zone')
        s = row.get('slot')
        if z in ZONES and s in SLOTS:
            out[(z, s)] = row
    return out


def _estimate_betas(rows):
    pd = []
    ps = []
    for key in CELLS:
        row = rows.get(key)
        if not row:
            continue
        search = max(_f(row.get('search_index'), 100.0), 10.0)
        M = MP * search / 100.0
        req = max(0.0, _f(row.get('recent_requests'), 0.0))
        online = max(0.0, _f(row.get('recent_online'), 0.0))
        plans = max(0.0, _f(row.get('driver_plans'), 0.0))
        rc = max(0.0, _f(row.get('rival_coupon_fen'), 0.0))
        rb = max(0.0, _f(row.get('rival_bonus_fen'), 0.0))
        if M > 0.0 and req > 0.0:
            d = _clip(req / M, 0.0005, 0.95)
            pd.append((rc / 1000.0, _logit(d)))
        P = max(plans, online * 1.25, 1.0)
        if online > 0.0:
            ss = _clip(online / P, 0.002, 0.95)
            ps.append((rb / 1000.0, _logit(ss)))
    def fit(points, prior):
        if len(points) < 4:
            return prior
        mx = sum(p[0] for p in points) / len(points)
        my = sum(p[1] for p in points) / len(points)
        num = 0.0
        den = 0.0
        for x, y in points:
            dx = x - mx
            num += dx * (y - my)
            den += dx * dx
        if den < 0.02:
            return prior
        slope = num / den
        if slope >= -0.1:
            return prior
        est = _clip(-slope, 0.8, 8.0)
        return _clip(0.25 * prior + 0.75 * est, 0.8, 8.0)
    return fit(pd, 3.0), fit(ps, 3.5)


def _init_cell(key, row):
    search = max(_f(row.get('search_index'), 100.0), 10.0)
    M = MP * search / 100.0
    req = max(0.0, _f(row.get('recent_requests'), 0.0))
    comp = max(0.0, _f(row.get('recent_completed'), 0.0))
    online = max(0.0, _f(row.get('recent_online'), 0.0))
    canc = max(0.0, _f(row.get('recent_cancelled'), 0.0))
    plans = max(0.0, _f(row.get('driver_plans'), 0.0))
    rc = max(0.0, _f(row.get('rival_coupon_fen'), 0.0))
    rb = max(0.0, _f(row.get('rival_bonus_fen'), 0.0))
    if M > 0.0 and req > 0.0:
        sd = _clip(req / M, 0.0005, 0.95)
    else:
        sd = 0.02
    ad = _logit(sd) + STATE['bd'] * rc / 1000.0
    P = max(plans, online * 1.25, 1.0)
    if online > 0.0:
        ss = _clip(online / P, 0.002, 0.95)
    else:
        ss = 0.25
    ass = _logit(ss) + STATE['bs'] * rb / 1000.0
    cap = 2.0
    if online > 0.0 and comp > 0.0:
        cap = _clip(comp / online, 0.5, 6.0)
    STATE['cells'][key] = {'ad': ad, 'as': ass, 'cap': cap, 'n': 0}


def _update(obs):
    prev_obs = STATE.get('obs')
    prev_act = STATE.get('act')
    rec = obs.get('last_receipt')
    if not prev_obs or not prev_act or not rec:
        return
    prev = _rowmap(prev_obs)
    recmap = {}
    for c in (rec.get('cells') or []):
        recmap[(c.get('zone'), c.get('slot'))] = c
    actmap = {}
    for o in (prev_act.get('offers') or []):
        actmap[(o.get('zone'), o.get('slot'))] = o
    actual = max(0.0, _f(rec.get('coupon_cost_fen'), 0.0)) + max(0.0, _f(rec.get('bonus_cost_fen'), 0.0))
    prev_target = max(1.0, _f(STATE.get('last_target'), 0.0))
    ratio = actual / prev_target
    if ratio < 0.65:
        mult = min(2.0, 0.90 / max(0.05, ratio))
        STATE['spend_mult'] = _clip(STATE['spend_mult'] * mult, 1.0, 40.0)
    elif ratio > 1.35:
        mult = max(0.40, 1.05 / ratio)
        STATE['spend_mult'] = _clip(STATE['spend_mult'] * mult, 1.0, 40.0)
    for key in CELLS:
        c = STATE['cells'].get(key)
        if not c:
            continue
        prow = prev.get(key, {})
        rr = recmap.get(key, {})
        off = actmap.get(key, {})
        search = max(_f(prow.get('search_index'), 100.0), 10.0)
        M = MP * search / 100.0
        req = max(0.0, _f(rr.get('requests'), 0.0))
        comp = max(0.0, _f(rr.get('completed'), 0.0))
        online = max(0.0, _f(rr.get('online'), 0.0))
        canc = max(0.0, _f(rr.get('cancelled'), 0.0))
        rc = max(0.0, _f(prow.get('rival_coupon_fen'), 0.0))
        rb = max(0.0, _f(prow.get('rival_bonus_fen'), 0.0))
        cf = max(0.0, _f(off.get('coupon_fen'), 0.0))
        bf = max(0.0, _f(off.get('bonus_fen'), 0.0))
        cr = max(0.0, _f(rr.get('coupon_reached'), 0.0))
        br = max(0.0, _f(rr.get('bonus_reached'), 0.0))
        if M > 0.0:
            sd = _clip(req / M, 0.0005, 0.95)
            y = _logit(sd)
            ad = c['ad']
            bd = STATE['bd']
            d0 = _sig(ad - bd * rc / 1000.0)
            if cf > 0.0 and cr > 0.0:
                r = _clip(cr / M, 0.0, 1.0)
                df = _sig(ad + bd * (cf - rc) / 1000.0)
                sp = _clip(d0 + r * (df - d0), 0.0002, 0.9998)
                der_ad = ((1.0 - r) * d0 * (1.0 - d0) + r * df * (1.0 - df)) / (sp * (1.0 - sp))
                der_bd = ((1.0 - r) * d0 * (1.0 - d0) * (-rc / 1000.0) + r * df * (1.0 - df) * ((cf - rc) / 1000.0)) / (sp * (1.0 - sp))
                res = _clip(y - _logit(sp), -8.0, 8.0)
                c['ad'] = _clip(ad + 0.35 * res * _clip(der_ad, -2.0, 2.0), -15.0, 15.0)
                if abs(cf - rc) > 50.0 and r > 0.02:
                    STATE['bd'] = _clip(bd + 0.12 * res * _clip(der_bd, -2.0, 2.0), 0.3, 7.0)
            else:
                res = _clip(y - _logit(d0), -8.0, 8.0)
                c['ad'] = _clip(ad + 0.45 * res, -15.0, 15.0)
        plans = max(0.0, _f(prow.get('driver_plans'), 0.0))
        P = max(plans, online * 1.25, 1.0)
        if online > 0.0:
            so = _clip(online / P, 0.002, 0.95)
            y = _logit(so)
            ass = c['as']
            bs = STATE['bs']
            s0 = _sig(ass - bs * rb / 1000.0)
            if bf > 0.0 and br > 0.0:
                r = _clip(br / P, 0.0, 1.0)
                sf = _sig(ass + bs * (bf - rb) / 1000.0)
                sp = _clip(s0 + r * (sf - s0), 0.0002, 0.9998)
                der_as = ((1.0 - r) * s0 * (1.0 - s0) + r * sf * (1.0 - sf)) / (sp * (1.0 - sp))
                der_bs = ((1.0 - r) * s0 * (1.0 - s0) * (-rb / 1000.0) + r * sf * (1.0 - sf) * ((bf - rb) / 1000.0)) / (sp * (1.0 - sp))
                res = _clip(y - _logit(sp), -8.0, 8.0)
                c['as'] = _clip(ass + 0.35 * res * _clip(der_as, -2.0, 2.0), -15.0, 15.0)
                if abs(bf - rb) > 50.0 and r > 0.02:
                    STATE['bs'] = _clip(bs + 0.12 * res * _clip(der_bs, -2.0, 2.0), 0.3, 8.0)
            else:
                res = _clip(y - _logit(s0), -8.0, 8.0)
                c['as'] = _clip(ass + 0.45 * res, -15.0, 15.0)
        if online > 0.0 and req > 0.0:
            unmatched = max(0.0, req - comp - canc) / max(req, 1.0)
            rpo = comp / max(online, 1.0)
            if unmatched > 0.05:
                c['cap'] = _clip(0.5 * c['cap'] + 0.5 * _clip(rpo, 0.5, 6.0), 0.5, 6.0)
            else:
                c['cap'] = _clip(max(c['cap'], min(6.0, rpo * 1.15)), 0.5, 6.0)
        c['n'] = c.get('n', 0) + 1


def _faces(rival, max_face):
    vals = {100, 200, 300, 400, 500, 600, 800, 1000, 1200, 1500, 1800, 2200, 2600, 3000}
    if max_face >= 3200:
        vals.add(3200)
    for d in (50, 100, 200, 400, 600, 800, 1200):
        v = int(round(rival)) + d
        if 0 < v <= max_face:
            vals.add(v)
    v = int(round(rival * 1.2))
    if 0 < v <= max_face:
        vals.add(v)
    return sorted(v for v in vals if 0 < v <= max_face)


def _qvals(qmax):
    if qmax < 1:
        return []
    vals = {1}
    for fr in (0.02, 0.05, 0.10, 0.20, 0.35, 0.55, 0.75, 1.0):
        vals.add(max(1, int(math.ceil(qmax * fr))))
    for x in (5, 10, 20, 50, 100, 200, 400, 800, 1500, 3000, 6000, 12000, 20000):
        if x <= qmax:
            vals.add(x)
    return sorted(v for v in vals if 1 <= v <= qmax)


def _pareto_cands(cands):
    by_app = {}
    for c in cands:
        app = int(c['app'])
        if app < 1:
            continue
        old = by_app.get(app)
        if old is None or c['net'] > old['net']:
            by_app[app] = c
    items = sorted(by_app.items(), key=lambda kv: kv[0])
    out = []
    best = -1e100
    for a, c in items:
        if c['net'] > best + 1e-6:
            out.append(c)
            best = c['net']
    if len(out) > 30:
        keep = set()
        for idx in range(min(10, len(out))):
            keep.add(idx)
        for idx in range(max(0, len(out) - 10), len(out)):
            keep.add(idx)
        for j in range(10):
            keep.add(int(round(j * (len(out) - 1) / 9.0)))
        for c in sorted(out, key=lambda x: x['net'] / max(1.0, x['app']), reverse=True)[:8]:
            keep.add(out.index(c))
        out = [out[i] for i in sorted(keep)]
    return out


def _make_candidates(rows, bapp, rnd):
    groups = []
    for key in CELLS:
        row = rows.get(key, {})
        c = STATE['cells'].get(key)
        if not c:
            continue
        search = max(_f(row.get('search_index'), 100.0), 10.0)
        M = MP * search / 100.0
        plans = max(0.0, _f(row.get('driver_plans'), 0.0))
        online_hand = max(0.0, _f(row.get('recent_online'), 0.0))
        P = max(plans, online_hand * 1.25, 1.0)
        rc = max(0.0, _f(row.get('rival_coupon_fen'), 0.0))
        rb = max(0.0, _f(row.get('rival_bonus_fen'), 0.0))
        ad = c['ad']
        ass = c['as']
        bd = STATE['bd']
        bs = STATE['bs']
        cap = c['cap']
        d0 = _sig(ad - bd * rc / 1000.0)
        s0 = _sig(ass - bs * rb / 1000.0)
        D0 = M * d0
        S0 = P * s0
        Q0 = min(D0, cap * S0)
        clist = []
        blist = []
        for fc in _faces(rc, 3200):
            qmax = min(M, bapp // max(1, fc))
            if qmax < 1:
                continue
            df = _sig(ad + bd * (fc - rc) / 1000.0)
            for q in _qvals(int(qmax)):
                D1 = (M - q) * d0 + q * df
                Q1 = min(D1, cap * S0)
                if D1 > 0.0:
                    cc = q * df * min(1.0, Q1 / D1)
                else:
                    cc = 0.0
                cc = min(cc, float(q), Q1)
                cost = fc * cc
                net = MARGIN * (Q1 - Q0) - cost
                app = fc * q
                clist.append({'side': 0, 'zone': key[0], 'slot': key[1], 'face': fc, 'q': q, 'D': D1, 'Q': Q1, 'df': df, 'cost': cost, 'net': net, 'app': app, 'cc': cc})
        for fb in _faces(rb, 3000):
            qmax = min(P, bapp // max(1, fb))
            if qmax < 1:
                continue
            sf = _sig(ass + bs * (fb - rb) / 1000.0)
            for q in _qvals(int(qmax)):
                S1 = (P - q) * s0 + q * sf
                Q1 = min(D0, cap * S1)
                if S1 > 0.0:
                    bc = q * sf * min(1.0, Q1 / S1)
                else:
                    bc = 0.0
                bc = min(bc, float(q), Q1)
                cost = fb * bc
                net = MARGIN * (Q1 - Q0) - cost
                app = fb * q
                blist.append({'side': 1, 'zone': key[0], 'slot': key[1], 'face': fb, 'q': q, 'S': S1, 'Q': Q1, 'sf': sf, 'cost': cost, 'net': net, 'app': app, 'bc': bc})
        opts = []
        opts.extend(clist)
        opts.extend(blist)
        if clist and blist:
            csel = []
            bsel = []
            for arr, sel in ((clist, csel), (blist, bsel)):
                seen = set()
                def take(x):
                    k = (x['face'], x['q'])
                    if k not in seen:
                        seen.add(k)
                        sel.append(x)
                for x in sorted(arr, key=lambda y: y.get('D', y.get('S', 0.0)), reverse=True)[:6]:
                    take(x)
                for x in sorted(arr, key=lambda y: y.get('D', y.get('S', 0.0)) / max(1.0, y['app']), reverse=True)[:5]:
                    take(x)
                for x in sorted(arr, key=lambda y: y['net'], reverse=True)[:6]:
                    take(x)
            for ccand in csel:
                for bcand in bsel:
                    app = ccand['app'] + bcand['app']
                    if app > bapp:
                        continue
                    D1 = ccand['D']
                    S1 = bcand['S']
                    Q1 = min(D1, cap * S1)
                    cc = ccand['q'] * ccand['df']
                    if D1 > 0.0:
                        cc *= min(1.0, Q1 / D1)
                    cc = min(cc, float(ccand['q']), Q1)
                    bc = bcand['q'] * bcand['sf']
                    if S1 > 0.0:
                        bc *= min(1.0, Q1 / S1)
                    bc = min(bc, float(bcand['q']), Q1)
                    cost = ccand['face'] * cc + bcand['face'] * bc
                    net = MARGIN * (Q1 - Q0) - cost
                    opts.append({'side': 2, 'zone': key[0], 'slot': key[1], 'fc': ccand['face'], 'qc': ccand['q'], 'fb': bcand['face'], 'qb': bcand['q'], 'cost': cost, 'net': net, 'app': app, 'cc': cc, 'bc': bc})
        pruned = _pareto_cands(opts)
        if pruned:
            groups.append(pruned)
    return groups


def _choose(groups, budget):
    if not groups:
        return []
    states = {0: (0.0, ())}
    for opts in groups:
        new = {}
        for a, (v, sel) in states.items():
            old = new.get(a)
            if old is None or v > old[0]:
                new[a] = (v, sel + (None,))
        for opt in opts:
            oa = int(opt['app'])
            if oa > budget or oa < 1:
                continue
            for a, (v, sel) in states.items():
                na = a + oa
                if na > budget:
                    continue
                nv = v + opt['net']
                old = new.get(na)
                if old is None or nv > old[0]:
                    new[na] = (nv, sel + (opt,))
        items = sorted(new.items(), key=lambda kv: kv[0])
        pruned = {}
        best = -1e100
        for a, (v, sel) in items:
            if v > best + 1e-6:
                pruned[a] = (v, sel)
                best = v
        if len(pruned) > 4500:
            arr = sorted(pruned.items(), key=lambda kv: kv[0])
            keep = {}
            for a, v in sorted(arr, key=lambda kv: kv[1][0], reverse=True)[:1800]:
                keep[a] = v
            n = len(arr)
            for j in range(2700):
                a, v = arr[int(round(j * (n - 1) / 2699.0))]
                keep[a] = v
            pruned = keep
        states = pruned
    bestv = -1e100
    bestsel = ()
    for a, (v, sel) in states.items():
        if v > bestv:
            bestv = v
            bestsel = sel
    if bestv <= 0.0:
        return []
    return [c for c in bestsel if c is not None]


def _finalize(obs, action):
    avail = max(0, _i(obs.get('available_fen'), 0))
    clean = []
    seen = set()
    total = 0
    for o in (action.get('offers') or []):
        z = o.get('zone')
        s = o.get('slot')
        if z not in ZONES or s not in SLOTS or (z, s) in seen:
            continue
        cf = max(0, _i(o.get('coupon_fen'), 0))
        cc = max(0, _i(o.get('coupon_count'), 0))
        bf = max(0, _i(o.get('bonus_fen'), 0))
        bc = max(0, _i(o.get('bonus_count'), 0))
        if cf > 3200:
            cf = 3200
        row = {}
        if cf > 0 and cc > 0:
            row['coupon_fen'] = cf
            row['coupon_count'] = cc
        if bf > 0 and bc > 0:
            row['bonus_fen'] = bf
            row['bonus_count'] = bc
        if not row:
            continue
        cost = cf * cc + bf * bc
        if total + cost > avail:
            continue
        total += cost
        row['zone'] = z
        row['slot'] = s
        clean.append(row)
        seen.add((z, s))
    clean.sort(key=lambda o: (SLOTS.index(o['slot']), ZONES.index(o['zone'])))
    return {'offers': clean}


def _decide(obs):
    rnd = _i(obs.get('round'), 1)
    rounds = _i(obs.get('rounds'), 14)
    if rnd <= 1 or STATE.get('r') != rnd - 1:
        _reset()
    if STATE.get('obs') is not None and obs.get('last_receipt') is not None and STATE.get('act') is not None:
        _update(obs)
    rows = _rowmap(obs)
    if rnd <= 1 or not STATE.get('betas'):
        bd, bs = _estimate_betas(rows)
        STATE['bd'] = bd
        STATE['bs'] = bs
        STATE['betas'] = True
    for key in CELLS:
        if key not in STATE['cells']:
            _init_cell(key, rows.get(key, {}))
    balance = max(0, _i(obs.get('incentive_balance_fen'), 0))
    avail = max(0, _i(obs.get('available_fen'), 0))
    remaining = max(1, rounds - rnd + 1)
    tariff = obs.get('tariff') or {}
    fee = max(0, _i(tariff.get('daily_project_fee_fen'), 0))
    base_target = balance / float(remaining) if balance > 0 else 0.0
    STATE['last_target'] = base_target
    if balance <= 0 or avail <= 0 or base_target <= 0.0:
        action = {'offers': []}
        STATE['r'] = rnd
        STATE['obs'] = obs
        STATE['act'] = action
        return action
    cash_cap = max(0, avail - fee * max(0, remaining - 1))
    bapp = int(min(float(balance), float(cash_cap), base_target * STATE['spend_mult']))
    bapp = max(0, bapp)
    if bapp <= 0:
        action = {'offers': []}
        STATE['r'] = rnd
        STATE['obs'] = obs
        STATE['act'] = action
        return action
    groups = _make_candidates(rows, bapp, rnd)
    selected = _choose(groups, bapp)
    if not selected and rnd <= 6 and groups:
        pool = []
        for grp in groups:
            if grp:
                pool.append(max(grp, key=lambda c: c['net']))
        pool.sort(key=lambda c: c['net'], reverse=True)
        total = 0
        for cand in pool[:5]:
            if total + cand['app'] <= bapp:
                selected.append(cand)
                total += cand['app']
    raw = {'offers': []}
    for c in selected:
        z = c['zone']
        s = c['slot']
        row = {'zone': z, 'slot': s}
        if c['side'] == 0:
            row['coupon_fen'] = int(c['face'])
            row['coupon_count'] = int(c['q'])
        elif c['side'] == 1:
            row['bonus_fen'] = int(c['face'])
            row['bonus_count'] = int(c['q'])
        else:
            row['coupon_fen'] = int(c['fc'])
            row['coupon_count'] = int(c['qc'])
            row['bonus_fen'] = int(c['fb'])
            row['bonus_count'] = int(c['qb'])
        raw['offers'].append(row)
    action = _finalize(obs, raw)
    STATE['r'] = rnd
    STATE['obs'] = obs
    STATE['act'] = action
    return action


def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        return {'offers': []}
