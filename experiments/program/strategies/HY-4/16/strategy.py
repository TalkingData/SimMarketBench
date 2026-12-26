import math

CATS = ('grocery', 'fresh', 'beverage', 'care', 'home', 'pet')
DISTS = tuple('D%02d' % i for i in range(1, 19))
SLOTS = ('day', 'night')
ORDER_VALUE_FEN = 500          # 8 yuan service receipt - 3 yuan delivery cost
VISIT_FEN = 8000
SETUP_FEN = 20000
SUPPORT_FEN = 10000
BORROW_FEN_PER_HOUR = 2000
MOVE_FEN_PER_HOUR = 300
DISPATCH_FEN = 6000

# Tunable policy coefficients (robust defaults chosen after offline simulation)
QBIAS = 1.15      # multiplier on estimated acceptance package
GROSS = 1.0      # multiplier on expected order value
NETGATE = 60000.0    # minimum adjusted net value in fen for recruitment
SUPPORT_GATE = 20000.0 # minimum adjusted net value in fen for service/support
DISPATCH_THRESH = 15.0  # minimum expected orders per 20-order shift
AGG_FIELD = 1.0  # fraction of field hours targeted by exploration offers
MISS_W = 0.6    # weight on last-week rider misses
SCHEDGAP_W = 0.7 # weight on projected current-week scheduled capacity gap
SUPPLY_W = 1.0   # weight on supply-based eligible demand
RECRUIT_GAIN = 1.0 # adaptive confidence in long-run merchant value
RECRUIT_CUTOFF = 9  # last week for ordinary new offers

S = {
    'prev_round': 0,
    'prev_action': {},
    'prev_meta': [],
    'offer_hist': {},
    'q_samples': [],
    'q_median': 300.0,
    't_mult': 1.03,
    'accept': 0,
    'reject': 0,
    'activation_delay': 1.5,
    'demand_ema': {},
    'region_hist': [],
    'support_hist': [],
    'cash_hist': [],
    'dispatch_yield': 1.0,
    'prev_orders': 0,
    'prev_recruits': 0,
    'prev_supports': 0,
    'signed_ids': set(),
    'signed_value': 0.0,
    'signed_cost': 0.0,
    'recruit_on': True,
    'recruit_gain': 1.0,
}


def _i(x, d=0):
    try:
        return int(x)
    except Exception:
        return d


def _mid(b, default=0.0):
    if isinstance(b, (list, tuple)) and len(b) == 2:
        try:
            return (float(b[0]) + float(b[1])) / 2.0
        except Exception:
            pass
    return default


def _reg(d):
    try:
        return min(2, max(0, (int(str(d)[1:]) - 1) // 6))
    except Exception:
        return 0


def _reserve_weeks(r):
    return 2 if r <= 10 else (1 if r == 11 else 0)


def _subsidy_weeks(r):
    return min(2, max(0, 12 - r))


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _q_features(m, pressure):
    cap = max(0.0, _i(m.get('weekly_capacity'), 0))
    riv = _mid(m.get('rival_orders_band'), cap * 0.35)
    res = _mid(m.get('reserved_band'), cap * 0.35)
    key = (m.get('district'), m.get('slot'), m.get('category'))
    press = pressure.get(key, 0.0)
    ci = CATS.index(m.get('category')) if m.get('category') in CATS else 0
    x = [1.0, cap / 100.0, riv / 100.0, res / 100.0,
         _i(m.get('unit_margin_fen'), 0) / 500.0, press / 100.0,
         _i(m.get('visit_hours'), 8) / 8.0,
         _i(m.get('support_hours'), 8) / 8.0]
    x += [1.0 if j == ci else 0.0 for j in range(6)]
    return x


def _fit_q_model(samples):
    if not samples:
        return None
    n = len(samples[0][0])
    w = [0.0] * n
    lr = 0.025
    reg = 0.0015
    for epoch in range(18):
        eta = lr / (1.0 + 0.08 * epoch)
        for x, y in samples:
            e = _dot(w, x) - y
            for j in range(n):
                w[j] -= eta * (e * x[j] + reg * w[j])
    return w


def _learn(obs, merchants, pressure):
    r = _i(obs.get('round'), 1)
    byid = {m['id']: m for m in merchants}
    st = S
    lr = obs.get('last_receipt') or {}
    orders = _i(lr.get('orders'), 0) if isinstance(lr, dict) else 0
    if isinstance(lr, dict) and lr.get('week'):
        st['prev_orders'] = orders
    if isinstance(lr, dict) and lr.get('shifts'):
        # A weak observed order uplift per shift raises the bar for future shifts.
        sh = max(1, _i(lr.get('shifts'), 1))
        base = st['prev_orders'] if st['prev_orders'] else orders
        delta = (orders - base) / float(sh)
        if delta < 13.0:
            st['dispatch_yield'] = min(1.4, st['dispatch_yield'] + 0.035)
        elif delta > 20.0:
            st['dispatch_yield'] = max(0.8, st['dispatch_yield'] - 0.02)
        st['prev_orders'] = orders
    if st['prev_round'] == r - 1:
        pa = st['prev_action']
        pr = max(0, len(pa.get('recruit', [])))
        ps = len(pa.get('support', [])) + len(pa.get('service', []))
        up = orders - st['prev_orders'] if st['prev_orders'] else 0
        if pr >= 3 and isinstance(lr, dict):
            per = up / float(pr)
            # Expected long-run gain of ~30 orders per merchant; adjust confidence slowly.
            st['recruit_gain'] = max(0.45, min(1.5, st['recruit_gain'] * (1.06 if per > 35 else (0.92 if per < 8 else 1.0))))
        st['prev_recruits'] = pr
        st['prev_supports'] = ps
        meta = {z['id']: z for z in st['prev_meta']}
        for off in st['prev_action'].get('recruit', []):
            mid = _i(off.get('merchant'), 0)
            m = byid.get(mid)
            if m is None:
                continue
            z = meta.get(mid, {})
            ok = bool(m.get('joined')) or m.get('status') in ('onboarding', 'active', 'dormant')
            v = _i(off.get('bonus_yuan'), 0) + _i(off.get('per_order_yuan'), 0) * z.get('beta', 0.0)
            st['offer_hist'].setdefault(mid, []).append((r - 1, v, bool(ok)))
            if ok:
                st['accept'] += 1
                aw = _i(m.get('activation_week'), 0)
                if aw >= r - 1:
                    delay = aw - (r - 1)
                    if 0 <= delay <= 3:
                        st['activation_delay'] = 0.8 * st['activation_delay'] + 0.2 * delay
            else:
                st['reject'] += 1
        # Support outcome learning (kept lightweight and robust).
        prev_ids = list(st['prev_action'].get('support', [])) + [z.get('merchant') for z in st['prev_action'].get('service', [])]
        for mid in prev_ids:
            m = byid.get(mid)
            if m is not None:
                st['support_hist'].append((r - 1, mid, m.get('status'), _i(m.get('last_orders'), 0)))
        tot = st['accept'] + st['reject']
        if tot >= 8:
            rate = st['accept'] / float(tot)
            if rate < 0.65:
                st['t_mult'] = min(1.45, st['t_mult'] + 0.04)
            elif rate > 0.92:
                st['t_mult'] = max(1.0, st['t_mult'] - 0.015)
    # Track realized value of merchants brought in by this program.
    for mid in st['signed_ids']:
        m = byid.get(mid)
        if m is not None:
            st['signed_value'] += ORDER_VALUE_FEN * _i(m.get('last_orders'), 0)
    pa = st['prev_action']
    if pa:
        for z in pa.get('recruit', []):
            mid = _i(z.get('merchant'), 0)
            if mid in st['signed_ids']:
                continue
            m = byid.get(mid)
            if m is not None and (m.get('joined') or m.get('status') in ('onboarding','active','dormant')):
                st['signed_ids'].add(mid)
                cap = _i(m.get('weekly_capacity'), 0)
                st['signed_cost'] += VISIT_FEN + SETUP_FEN + _i(z.get('bonus_yuan'), 0)*100 + _i(z.get('per_order_yuan'), 0)*100*cap*_subsidy_weeks(r-1)
    # Forward-looking profitability gate for fresh recruitment.
    current = 0.0
    for mid in st['signed_ids']:
        m = byid.get(mid)
        if m is not None:
            current += _i(m.get('last_orders'), 0)
    projected = st['signed_value'] + ORDER_VALUE_FEN * current * max(0, 12 - r) * 0.5
    if r >= 3 and st['signed_cost'] > 30000 and projected < 0.55 * st['signed_cost']:
        st['recruit_on'] = False
    elif st['signed_cost'] > 0 and projected > 0.8 * st['signed_cost']:
        st['recruit_on'] = True    # Quoted bonuses are training examples for unquoted merchants.
    qs = []
    for m in merchants:
        q = m.get('requested_bonus_yuan')
        if q is not None and not m.get('joined'):
            try:
                qv = float(q)
            except Exception:
                continue
            if qv >= 0:
                st['q_samples'].append((m['id'], r, _q_features(m, pressure), min(12.0, qv / 1000.0), qv))
    # Deduplicate by merchant and week, keep recent samples.
    seen = set()
    uniq = []
    for z in st['q_samples'][-4000:][::-1]:
        k = (z[0], z[1])
        if k not in seen:
            seen.add(k)
            uniq.append(z)
    st['q_samples'] = uniq[::-1][-2500:]
    if st['q_samples']:
        vals = sorted(z[4] for z in st['q_samples'])
        st['q_median'] = vals[len(vals) // 2]
    st['q_model'] = _fit_q_model([(z[2], z[3]) for z in st['q_samples']])


def _cell_data(obs):
    cells = {}
    pressure = {}
    r = _i(obs.get('round'), 1)
    for c in obs.get('cells', []):
        d, sl = c.get('district'), c.get('slot')
        cats = {}
        for z in c.get('categories', []):
            cat = z.get('category')
            req = max(0, _i(z.get('requests'), 0))
            so = max(0, _i(z.get('stockouts'), 0))
            rm = max(0, _i(z.get('rider_misses'), 0))
            de = max(0, _i(z.get('delivered'), 0))
            stock = max(0, _i(z.get('scheduled_stock'), 0))
            key = (d, sl, cat)
            old = S['demand_ema'].get(key, req)
            dem = 0.75 * max(req, de + so + rm) + 0.25 * old
            S['demand_ema'][key] = dem
            cats[cat] = {'dem': dem, 'req': req, 'stock': stock,
                         'so': so, 'rm': rm, 'del': de, 'new': 0.0}
            pressure[key] = max(0.0, dem - stock)
        cells[(d, sl)] = {'cats': cats, 'riders': max(0, _i(c.get('scheduled_riders'), 0)),
                          'lastcap': max(0, _i(c.get('rider_capacity'), 0))}
    return cells, pressure


def _cap_left(m):
    cap = max(0.0, _i(m.get('weekly_capacity'), 0))
    rb = m.get('reserved_band')
    if isinstance(rb, (list, tuple)) and len(rb) == 2:
        rival = _mid(rb, cap * 0.35)
    else:
        rival = _mid(m.get('rival_orders_band'), cap * 0.35) * 0.75 + cap * 0.12
    return max(0.0, min(cap, cap - rival))


def _add_joined_supply(merchants, cells, r):
    for m in merchants:
        if not m.get('joined'):
            continue
        key = (m.get('district'), m.get('slot'), m.get('category'))
        c = cells.get((m.get('district'), m.get('slot')))
        if c is None or key[2] not in c['cats']:
            continue
        st = m.get('status')
        aw = _i(m.get('activation_week'), 0)
        cap = _cap_left(m)
        margin = _i(m.get('unit_margin_fen'), 0)
        lf = min(1.0, max(0.25, 0.35 + margin / 650.0))
        q = 0.0
        if st == 'active':
            lu = max(0, _i(m.get('last_listed_units'), 0))
            if lu > 0:
                q = min(cap, lu)
            else:
                q = cap * lf * 0.8
        elif st == 'onboarding' and aw and aw <= r:
            q = cap * lf * 0.8
        # dormant stores supply nothing unless supported this week
        if q > 0:
            c['cats'][key[2]]['new'] += q


def _cell_stats(c):
    dem = 0.0
    sup = 0.0
    rm = 0.0
    for cat in CATS:
        z = c['cats'].get(cat)
        if z:
            dem += z['dem']
            sup += min(z['dem'], z['stock'] + z['new'])
            rm += z['rm']
    return dem, sup, rm


def _dispatch_plan(obs, cells, cash_limit, dormant_boost=None):
    r = _i(obs.get('round'), 1)
    maxsh = min(80, max(0, _i(obs.get('dispatch_shifts'), 80)))
    gaps = []
    for key, c in cells.items():
        dem, sup, rm = _cell_stats(c)
        eligible = min(dem, sup) * SUPPLY_W
        gap = SCHEDGAP_W * max(0.0, eligible - c['riders'])
        # Last week's capacity misses are strong evidence of rider-limited demand.
        gap = max(gap, MISS_W * rm)
        if dormant_boost:
            gap += dormant_boost.get(key, 0.0)
        gap = min(gap, eligible, 1600.0)
        if gap > 0:
            gaps.append((gap, key))
    gaps.sort(reverse=True)
    used = 0
    cost = 0
    out = []
    for gap, key in gaps:
        placed = 0
        while used < maxsh:
            expected = min(20.0, gap - 20.0 * placed)
            if expected * S['dispatch_yield'] < DISPATCH_THRESH:
                break
            if cost + DISPATCH_FEN > cash_limit:
                break
            placed += 1
            used += 1
            cost += DISPATCH_FEN
        if placed:
            out.append({'district': key[0], 'slot': key[1], 'shifts': int(placed)})
    return out, used, cost


def _q_estimate(m, pressure, beta, r):
    st = S
    q = m.get('requested_bonus_yuan')
    if q is not None:
        try:
            q = max(0.0, float(q))
        except Exception:
            q = None
    if q is None:
        x = _q_features(m, pressure)
        w = st.get('q_model')
        pred = 1000.0 * max(0.0, _dot(w, x)) if w else st['q_median']
        if not w:
            cap = _i(m.get('weekly_capacity'), 0)
            riv = _mid(m.get('rival_orders_band'), cap * 0.3)
            pred = 0.55 * st['q_median'] + 0.25 * riv * _i(m.get('unit_margin_fen'), 0) / 100.0 + 0.3 * cap
        med = max(120.0, st['q_median'])
        q = QBIAS * min(2.2 * med, max(0.35 * med, 0.65 * pred + 0.35 * med))
    # Use rejection labels as lower bounds on the merchant's package threshold.
    hist = st['offer_hist'].get(m['id'], [])
    fails = [v for _, v, ok in hist if not ok]
    if fails:
        q = max(q, max(fails) - beta + 80.0 + 40.0 * len(fails))
    target = (q + beta) * st['t_mult'] * QBIAS + 15.0
    for _, v, ok in hist:
        if not ok:
            target = max(target, v * 1.12 + 60.0)
    return q, min(100000.0, target)


def _offer_package(m, pressure, beta, eow, r, reserve_cap):
    st = S
    q, target = _q_estimate(m, pressure, beta, r)
    sw = _subsidy_weeks(r)
    wr = _reserve_weeks(r)
    cap = max(0, _i(m.get('weekly_capacity'), 0))
    choices = [0, 1, 2] if sw > 0 else [0]
    best = None
    for s in choices:
        reserve_sub = s * 100 * cap * wr
        if reserve_sub > reserve_cap:
            continue
        bonus = max(0, int(math.ceil(target - s * beta)))
        if bonus > 8000:
            continue
        reserve = VISIT_FEN + SETUP_FEN + bonus * 100 + reserve_sub
        expected_cost = VISIT_FEN + SETUP_FEN + bonus * 100 + s * beta * 100
        # Prefer the quote's reference subsidy of 1 yuan/order; small reserve penalty.
        score = expected_cost + 0.015 * reserve_sub + (0 if s == 1 else 600)
        if best is None or score < best[0]:
            best = (score, s, bonus, reserve, expected_cost)
    if best is None:
        return None
    _, s, bonus, reserve, expected_cost = best
    return {'id': m['id'], 'bonus': bonus, 'per': s, 'reserve': reserve,
            'cost': expected_cost, 'q': q, 'target': target}


def _build_candidates(obs, merchants, cells, pressure, r, cellheads):
    rec = []
    supc = []
    delay = min(2.5, max(1.0, S['activation_delay']))
    weeks_life = max(0.0, 12.0 - r - delay + 1.0)
    eff_weeks = min(weeks_life, 4.0 + 0.72 * max(0.0, weeks_life - 4.0))
    byid = {m['id']: m for m in merchants}
    for m in merchants:
        if m.get('joined') or m.get('status') not in ('prospect', 'expired'):
            continue
        key = (m.get('district'), m.get('slot'), m.get('category'))
        c = cells.get((m.get('district'), m.get('slot')))
        if c is None or key[2] not in c['cats']:
            continue
        z = c['cats'][key[2]]
        avail = max(0.0, z['dem'] - z['stock'] - z['new'])
        cap = _cap_left(m)
        margin = _i(m.get('unit_margin_fen'), 0)
        lf = min(1.0, max(0.25, 0.35 + margin / 650.0))
        eow = min(cap * lf, avail) * 0.9
        if eow <= 0.3:
            continue
        sw = _subsidy_weeks(r)
        beta = min(2.0 * _i(m.get('weekly_capacity'), 0), eow * sw)
        gross = ORDER_VALUE_FEN * eow * eff_weeks * 0.85 * GROSS * S.get('recruit_gain', 1.0)
        # Subsidy improves a low-margin store's listing during its first two weeks.
        uplift = ORDER_VALUE_FEN * eow * min(eff_weeks, 2.0) * min(0.14, 0.025 * max(0, 500 - margin) / 100.0)
        pkg = _offer_package(m, pressure, beta, eow, r, max(200000.0, 0.12 * max(0, _i(obs.get('available_cash_fen'), 0))))
        if pkg is None:
            continue
        net = gross + uplift - pkg['cost']
        if r > RECRUIT_CUTOFF and net < 25000:
            continue
        gate = max(NETGATE, 1000.0) if S['recruit_on'] else 40000.0
        if net < gate:
            continue
        hours = max(1, _i(m.get('visit_hours'), 8))
        rec.append({'kind': 'recruit', 'id': m['id'], 'hours': hours,
                    'region': _reg(m.get('district')), 'group': key, 'net': net,
                    'reserve': pkg['reserve'], 'bonus': pkg['bonus'], 'per': pkg['per'],
                    'eow': eow, 'q': pkg['q'], 'target': pkg['target']})
    # Support / matched specialized service candidates.
    for m in merchants:
        if not m.get('joined') or m.get('status') not in ('active', 'onboarding', 'dormant'):
            continue
        key = (m.get('district'), m.get('slot'), m.get('category'))
        c = cells.get((m.get('district'), m.get('slot')))
        if c is None or key[2] not in c['cats']:
            continue
        z = c['cats'][key[2]]
        dem, csup, crm = _cell_stats(c)
        head = max(0.0, c['riders'] + 20.0 * cellheads.get((m.get('district'), m.get('slot')), 0) - min(csup, dem))
        cap = _cap_left(m)
        lo = max(0, _i(m.get('last_orders'), 0))
        lu = max(0, _i(m.get('last_listed_units'), 0))
        base = max(lo, min(cap, lu), cap * 0.45)
        eow = min(cap, z['dem'] - z['stock'] - z['new'] + max(0, lo), head) * 0.72
        eow = max(0.0, min(eow, base, cap))
        if eow <= 0.3:
            continue
        stt = m.get('status')
        sr = m.get('service_request', 'none')
        recent = 1.0 if _i(m.get('last_support_week'), 0) < r - 2 else 0.55
        weeks = min(max(0.0, 12.0 - r + 1.0), 5.0)
        if stt == 'dormant':
            val = ORDER_VALUE_FEN * eow * (0.9 + 0.65 * weeks) * 0.78 * recent
        elif sr in ('assortment', 'picking'):
            val = ORDER_VALUE_FEN * eow * weeks * 0.23 * recent
            if _i(m.get('last_own_profit_fen'), 0) < 0:
                val += ORDER_VALUE_FEN * eow * weeks * 0.22
        elif _i(m.get('last_own_profit_fen'), 0) < 0 or (lo > 0 and lu > 0 and lo < 0.35 * lu):
            val = ORDER_VALUE_FEN * eow * weeks * 0.22 * recent
        elif stt == 'onboarding':
            val = ORDER_VALUE_FEN * eow * weeks * 0.12 * recent
        else:
            continue
        net = val - SUPPORT_FEN
        hours = max(1, _i(m.get('support_hours'), 8))
        typ = 'service' if sr in ('assortment', 'picking') else 'support'
        supc.append({'kind': typ, 'id': m['id'], 'hours': hours,
                    'region': _reg(m.get('district')), 'group': key,
                    'net': net, 'reserve': SUPPORT_FEN, 'skind': sr, 'eow': eow})
    if not S['recruit_on'] and len(rec) > 4:
        rec.sort(key=lambda a: a['net'] / float(a['hours']), reverse=True)
        rec = rec[:4]
    return rec, supc


def _next_staffing(obs, merchants, region_hours, r):
    cur = obs.get('staffing') or [320, 320, 320]
    cur = [max(0, _i(cur[i], 320)) for i in range(3)]
    if sum(cur) != 960:
        cur = [320, 320, 320]
    if r >= 12:
        return None
    # Forecast next week's regional workload from remaining opportunities.
    pot = [0.0, 0.0, 0.0]
    for m in merchants:
        rr = _reg(m.get('district'))
        if not m.get('joined'):
            pot[rr] += 1.0
        elif m.get('status') == 'dormant':
            pot[rr] += 1.4
        elif m.get('service_request') in ('assortment', 'picking'):
            pot[rr] += 0.7
    pt = sum(pot)
    forecast = [960.0 * (p / pt) if pt > 0 else 320.0 for p in pot]
    pred = [0.55 * region_hours[i] + 0.45 * forecast[i] for i in range(3)]
    # Mild smoothing toward current staffing to avoid needless churn.
    pred = [0.88 * pred[i] + 0.12 * cur[i] for i in range(3)]
    t = sum(pred)
    if t <= 0:
        return cur
    vals = [int(round(960.0 * p / t)) for p in pred]
    vals = [max(0, min(960, v)) for v in vals]
    while sum(vals) < 960:
        j = max(range(3), key=lambda i: pred[i] - vals[i])
        vals[j] += 1
    while sum(vals) > 960:
        j = min(range(3), key=lambda i: pred[i] - vals[i])
        if vals[j] <= 0:
            break
        vals[j] -= 1
    return vals


def _staff_move_cost(cur, nxt):
    if not nxt:
        return 0
    moved = sum(max(0, nxt[i] - cur[i]) for i in range(3))
    return moved * MOVE_FEN_PER_HOUR


def _select(obs, merchants, cells, pressure, r, avail, dispatch):
    field_hours = max(0, _i(obs.get('field_hours'), 960))
    cur = obs.get('staffing') or [320, 320, 320]
    cur = [max(0, _i(cur[i], 320)) for i in range(3)]
    if sum(cur) != 960:
        cur = [320, 320, 320]
    # Keep cash for delivery-fee float and unexpected settlement timing.
    cash_limit = max(0, avail - max(100000, int(0.025 * max(0, avail))))
    disp_cost = sum(z['shifts'] for z in dispatch) * DISPATCH_FEN
    # Initial staffing estimate, then refine after field selection.
    heads = {(z['district'], z['slot']): z['shifts'] for z in dispatch}
    rec, sup = _build_candidates(obs, merchants, cells, pressure, r, heads)
    cands = rec + sup
    # A small exploration allowance in early weeks helps learn acceptance thresholds.
    exploration = 0.06 if r <= 4 else 0.015
    region = [0, 0, 0]
    borrowed = 0
    used_hours = 0
    used_cash = disp_cost
    chosen = []
    chosen_ids = set()
    groups = {}
    # Initial staffing and transfer cost are reserved before field choices.
    prelim = _next_staffing(obs, merchants, [320.0, 320.0, 320.0], r)
    move_cost = _staff_move_cost(cur, prelim)
    used_cash += move_cost
    # Greedy knapsack with diminishing returns in the same cell/category.
    while True:
        best = None
        bestscore = 0.0
        for idx, a in enumerate(cands):
            if a.get('used') or a['id'] in chosen_ids:
                continue
            h = a['hours']
            if used_hours + h > field_hours:
                continue
            rr = a['region']
            newreg = region[rr] + h
            db = max(0, newreg - cur[rr]) - max(0, region[rr] - cur[rr])
            extra = a['reserve'] + db * BORROW_FEN_PER_HOUR
            if used_cash + extra > cash_limit:
                continue
            gf = 1.0 / (1.0 + 0.42 * groups.get(a['group'], 0))
            adjnet = a['net'] * gf - 0.025 * extra - db * BORROW_FEN_PER_HOUR
            if a['kind'] != 'recruit':
                adjnet *= max(0.6, S.get('recruit_gain', 1.0))
            # Learning value for first offers to unquoted merchants.
            if a['kind'] == 'recruit' and r <= 5:
                adjnet += 2500.0 * exploration
            score = adjnet / float(h)
            gate = SUPPORT_GATE if a['kind'] != 'recruit' else NETGATE
            if score > bestscore and adjnet > gate:
                bestscore = score
                best = (idx, a, db, extra)
        if best is None:
            break
        idx, a, db, extra = best
        a['used'] = True
        chosen.append(a)
        chosen_ids.add(a['id'])
        region[a['region']] += a['hours']
        used_hours += a['hours']
        borrowed += db
        used_cash += extra
        groups[a['group']] = groups.get(a['group'], 0) + 1
        if len(chosen) >= 400:
            break
    nxt = _next_staffing(obs, merchants, region, r)
    newmove = _staff_move_cost(cur, nxt)
    # If the refined staffing is more expensive than the preliminary reservation, remove
    # field actions from the tail until the whole action fits.
    while used_cash - move_cost + newmove > cash_limit and chosen:
        a = chosen.pop()
        chosen_ids.discard(a['id'])
        for idx, z in enumerate(cands):
            if z is a:
                z['used'] = False
                break
        rr = a['region']
        db = max(0, region[rr] - cur[rr]) - max(0, region[rr] - a['hours'] - cur[rr])
        region[rr] -= a['hours']
        used_hours -= a['hours']
        borrowed -= db
        used_cash -= a['reserve'] + db * BORROW_FEN_PER_HOUR
        groups[a['group']] = max(0, groups.get(a['group'], 1) - 1)
        nxt = _next_staffing(obs, merchants, region, r)
        newmove = _staff_move_cost(cur, nxt)
    move_cost = newmove
    return chosen, nxt, used_hours, used_cash, region


def _validate(obs, act, byid):
    r = _i(obs.get('round'), 1)
    try:
        recruit = act.get('recruit', [])
        support = act.get('support', [])
        service = act.get('service', [])
        dispatch = act.get('dispatch', [])
        staffing = act.get('staffing')
        rids = [_i(z['merchant']) for z in recruit]
        if len(rids) != len(set(rids)):
            return False
        sids = list(support) + [_i(z['merchant']) for z in service]
        if len(sids) != len(set(sids)):
            return False
        # Hours and region borrowing (assume every offer may sign).
        reg = [0, 0, 0]
        hours = 0
        for z in recruit:
            m = byid.get(_i(z['merchant']))
            if m is None or m.get('joined'):
                return False
            h = _i(m.get('visit_hours'), 8)
            hours += h
            reg[_reg(m.get('district'))] += h
        for mid in sids:
            m = byid.get(_i(mid))
            if m is None:
                return False
            if not (m.get('joined') or _i(mid) in rids):
                continue
            h = _i(m.get('support_hours'), 8)
            hours += h
            reg[_reg(m.get('district'))] += h
        if hours > _i(obs.get('field_hours'), 960):
            return False
        cur = obs.get('staffing') or [320, 320, 320]
        borrowed = sum(max(0, reg[k] - _i(cur[k], 320)) for k in range(3))
        cost = 0
        for z in recruit:
            m = byid[_i(z['merchant'])]
            b = _i(z.get('bonus_yuan'), 0)
            p = _i(z.get('per_order_yuan'), 0)
            if b < 0 or p < 0:
                return False
            cost += VISIT_FEN + SETUP_FEN + b * 100 + p * 100 * _i(m.get('weekly_capacity'), 0) * _reserve_weeks(r)
        cost += len(sids) * SUPPORT_FEN
        cost += borrowed * BORROW_FEN_PER_HOUR
        dseen = set()
        dsum = 0
        for z in dispatch:
            k = (z.get('district'), z.get('slot'))
            if k in dseen or k[0] not in DISTS or k[1] not in SLOTS:
                return False
            dseen.add(k)
            sh = _i(z.get('shifts'), 0)
            if sh < 0 or sh > 80:
                return False
            dsum += sh
        if dsum > _i(obs.get('dispatch_shifts'), 80):
            return False
        cost += dsum * DISPATCH_FEN
        if staffing is not None:
            if len(staffing) != 3 or sum(staffing) != 960 or any(_i(x, -1) < 0 for x in staffing):
                return False
            if r <= 11:
                cost += sum(max(0, _i(staffing[k], 0) - _i(cur[k], 320)) for k in range(3)) * MOVE_FEN_PER_HOUR
        if cost > _i(obs.get('available_cash_fen'), 0):
            return False
        return True
    except Exception:
        return False


def _decide(obs):
    r = _i(obs.get('round'), 1)
    merchants = obs.get('merchants') or []
    byid = {m['id']: m for m in merchants}
    cells, pressure0 = _cell_data(obs)
    _learn(obs, merchants, pressure0)
    _add_joined_supply(merchants, cells, r)
    # Refresh pressure with projected supply from already-joined candidates.
    pressure = {}
    for key, c in cells.items():
        for cat, z in c['cats'].items():
            pressure[(key[0], key[1], cat)] = max(0.0, z['dem'] - z['stock'] - z['new'])
    avail = max(0, _i(obs.get('available_cash_fen'), 0))
    # Dormant revival supply can make extra dispatch capacity worthwhile.
    boost = {}
    for m in merchants:
        if m.get('joined') and m.get('status') == 'dormant':
            k = (m.get('district'), m.get('slot'))
            boost[k] = boost.get(k, 0.0) + 0.45 * _cap_left(m)
    dispatch, dsh, dcost = _dispatch_plan(obs, cells, max(0, avail - max(100000, int(0.025 * avail))), boost)
    chosen, staffing, used_hours, used_cash, region = _select(obs, merchants, cells, pressure, r, avail, dispatch)
    act = {}
    recruits = []
    support = []
    service = []
    meta = []
    for a in chosen:
        if a['kind'] == 'recruit':
            recruits.append({'merchant': int(a['id']), 'bonus_yuan': int(a['bonus']), 'per_order_yuan': int(a['per'])})
            meta.append({'id': int(a['id']), 'beta': float(a['eow']) * _subsidy_weeks(r),
                         'q': a['q'], 'target': a['target']})
        elif a['kind'] == 'service':
            k = a['skind'] if a['skind'] in ('assortment', 'picking') else 'assortment'
            service.append({'merchant': int(a['id']), 'kind': k})
        else:
            support.append(int(a['id']))
    if recruits:
        act['recruit'] = recruits
    if support:
        act['support'] = support
    if service:
        act['service'] = service
    if dispatch:
        act['dispatch'] = dispatch
    if staffing and r <= 11:
        act['staffing'] = [int(x) for x in staffing]
    if not _validate(obs, act, byid):
        # Strip optional pieces rather than risk an invalid market.
        if 'staffing' in act:
            del act['staffing']
            if _validate(obs, act, byid):
                S['prev_round'] = r
                S['prev_action'] = act
                S['prev_meta'] = meta
                return act
        act = {}
        meta = []
    S['prev_round'] = r
    S['prev_action'] = act
    S['prev_meta'] = meta
    S['region_hist'].append(region)
    S['cash_hist'].append((r, avail, used_cash, used_hours, dsh, len(chosen)))
    return act


def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        S['prev_round'] = _i(observation.get('round'), 1) if isinstance(observation, dict) else 0
        S['prev_action'] = {}
        S['prev_meta'] = []
        return {}
