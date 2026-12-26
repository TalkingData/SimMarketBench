import math
import json

PRODUCTS = ('snack', 'family', 'gift')
RES = ('raw', 'shell', 'freight')
STD = {'snack': 2590, 'family': 5990, 'gift': 10900}
UNITS = {'snack': 1, 'family': 3, 'gift': 5}
PRIOR = [math.log(0.35), 0.90, -1.5, 0.1, 0.30, -1.0, -0.2]
LAM = [8.0, 8.0, 7.0, 30.0, 12.0, 12.0, 12.0]

_HIST = []
_DATA = {p: [] for p in PRODUCTS}
_FACTOR = {'raw': 1.08, 'shell': 1.10, 'freight': 1.14}
_GROSS = {}
_REFUND = []
_LATE = 0.0
_SPOT = 0
_SCALE = {p: 1.0 for p in PRODUCTS}


def _n(v, d=0):
    try:
        if v is None or isinstance(v, bool):
            return int(v) if isinstance(v, bool) else d
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return d


def _f(v, d=0.0):
    try:
        if v is None:
            return d
        return float(v)
    except (TypeError, ValueError, OverflowError):
        return d


def _d(v):
    return v if isinstance(v, dict) else {}


def _clamp(x, a, b):
    return a if x < a else (b if x > b else x)


def _std(o):
    lp = _d(_d(o.get('market')).get('list_price_fen'))
    s = _d(lp.get('standard'))
    out = {}
    for p in PRODUCTS:
        q = _n(s.get(p), STD[p])
        out[p] = q if q > 0 else STD[p]
    return out


def _signals(o):
    m = _d(o.get('market'))
    hp = _d(m.get('household_panel'))
    day = _n(o.get('day'), 1)
    resp = max(1, _n(hp.get('respondents'), 300))
    scale = 24000.0 / (20.0 * resp)
    grec = _f(hp.get('gift_recent')) * scale
    gtent = _f(hp.get('gift_tentative')) * scale
    rtent = _f(hp.get('routine_tentative')) * scale
    gi = max(0, _n(m.get('gift_interest_index')))
    gp = max(0, _n(m.get('gift_pipeline_index')))
    rp = max(0, _n(m.get('routine_pipeline_index')))
    g = 0.70 * gi + 0.35 * gp + 0.30 * grec
    g = max(g, 0.55 * gi, 0.45 * gtent)
    r = max(0.75 * rp + 0.25 * rtent, 0.60 * rp)
    cc = _d(o.get('category_cycle'))
    mult = 1.0
    if cc:
        mult = _clamp(_n(cc.get('index'), 100) / 100.0, 0.6, 1.6)
    if day >= 18 and _LATE > 0:
        g *= (0.8 + 0.6 * _LATE)
    return {'snack': max(2.0, r * mult), 'family': max(2.0, 0.75 * r * mult),
            'gift': max(1.0, g * mult)}


def _x(o, sig, feature, p, m, disc):
    mkt = _d(o.get('market'))
    s = max(1.0, _f(sig.get(p), 2.0))
    mm = max(0.03, _f(m, 1.0))
    rival = 0.0
    if _d(mkt).get('rival_offer') == p:
        rival = _n(mkt.get('rival_discount_pct')) / 100.0
    sub = (_n(mkt.get('substitute_index'), 80) - 80) / 100.0
    return [1.0, math.log1p(s), math.log(mm), max(0.0, _f(disc)) / 100.0,
            1.0 if feature == p else 0.0, rival, sub]


def _solve(a, b):
    n = len(b)
    a = [row[:] for row in a]
    b = b[:]
    for i in range(n):
        k = max(range(i, n), key=lambda j: abs(a[j][i]))
        if abs(a[k][i]) < 1e-10:
            a[i][i] += 1e-6
            k = i
        if k != i:
            a[i], a[k] = a[k], a[i]
            b[i], b[k] = b[k], b[i]
        piv = a[i][i]
        for j in range(i + 1, n):
            t = a[j][i] / piv
            if t:
                for q in range(i, n):
                    a[j][q] -= t * a[i][q]
                b[j] -= t * b[i]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        v = b[i]
        for j in range(i + 1, n):
            v -= a[i][j] * x[j]
        x[i] = v / a[i][i]
    return x


def _fit(p):
    n = 7
    a = [[0.0] * n for _ in range(n)]
    b = [0.0] * n
    for i in range(n):
        a[i][i] = LAM[i]
        b[i] = LAM[i] * PRIOR[i]
    recs = _DATA[p][-30:]
    for k, (w, xx, y) in enumerate(recs):
        age = len(recs) - k
        ww = w * (0.75 + 0.25 * min(1.0, age / 10.0))
        for i in range(n):
            b[i] += ww * y * xx[i]
            for j in range(n):
                a[i][j] += ww * xx[i] * xx[j]
    c = _solve(a, b)
    c[0] = _clamp(c[0], -6.0, 5.0)
    c[1] = _clamp(c[1], 0.25, 1.4)
    c[2] = _clamp(c[2], -3.5, -0.9)
    c[3] = _clamp(c[3], -0.5, 1.2)
    c[4] = _clamp(c[4], -0.1, 0.7)
    c[5] = _clamp(c[5], -2.0, 0.6)
    c[6] = _clamp(c[6], -1.2, 1.0)
    return c


def _predict(o, sig, p, m, disc=0, feature=None):
    c = _fit(p)
    xx = _x(o, sig, feature, p, m, disc)
    z = sum(c[i] * xx[i] for i in range(7))
    return _clamp(_SCALE.get(p, 1.0) * math.exp(_clamp(z, -8.0, 11.0)), 0.0, 30000.0)


def _retention():
    if _REFUND:
        r = sum(_REFUND[-8:]) / len(_REFUND[-8:])
    else:
        r = 0.0
    return _clamp(0.95 * (1.0 - r), 0.62, 0.95)


def _supply(o):
    st = _d(o.get('stock'))
    c = _d(o.get('contract'))
    rem = _d(c.get('remaining_deliveries'))
    inb = _d(o.get('inbound'))
    raw = max(0, _n(st.get('raw_units')))
    for v in rem.values():
        raw += max(0, _n(v))
    shell = max(0, _n(st.get('shells')))
    freight = 0
    for dd in inb.values():
        z = _d(dd)
        raw += max(0, _n(z.get('raw')))
        shell += max(0, _n(z.get('shell')))
        freight += max(0, _n(z.get('freight')))
    return raw, shell, max(0, _n(st.get('gift_boxes'))), freight


def _state(o):
    c = _d(o.get('contract'))
    m = _d(o.get('market'))
    lp = _d(m.get('list_price_fen')).get('standard')
    rec = _n(c.get('recovery_fen'), 500)
    if rec < 0:
        rec = 500
    return {'day': _n(o.get('day'), _n(o.get('round'), 1)),
            'round': _n(o.get('round'), 1),
            'cash': max(0, _n(o.get('cash_fen'))),
            'market': m, 'contract': c,
            'std': _std(o), 'sig': _signals(o),
            'ret': _retention(), 'rec': rec,
            'holiday': _n(m.get('holiday_delivery_day'), 28),
            'std_days': _n(m.get('standard_days'), 3),
            'capacity': max(0, _n(m.get('assembly_capacity'))),
            'freight': max(0, _n(o.get('reserved_freight'))),
            'raw_supply': _supply(o)[0], 'shell_supply': _supply(o)[1],
            'boxes': _supply(o)[2]}


def _learn(o):
    global _LATE, _SPOT
    r = _d(o.get('recent'))
    day = _n(r.get('day'))
    if not day:
        return
    ent = None
    for e in reversed(_HIST):
        if e['day'] == day:
            ent = e
            break
    if ent and not ent.get('learned'):
        ent['learned'] = True
        lp = _d(r.get('list_prices_fen'))
        pm = _d(r.get('promotions'))
        single = _d(r.get('promotion'))
        if not pm and single.get('offer') in PRODUCTS:
            aud = single.get('audience', 'all')
            if aud in ('all', single.get('offer')):
                pm = {single['offer']: {'discount_pct': single.get('discount_pct', 0)}}
        orders = _d(r.get('orders'))
        fin = _d(r.get('finance_fen'))
        for p in PRODUCTS:
            price = _n(lp.get(p), ent['std'][p])
            obj = _d(pm.get(p))
            disc = _n(obj.get('discount_pct'))
            aud = obj.get('audience', 'all')
            if aud not in ('all', p):
                disc = 0
            disc = _clamp(disc, 0, 100)
            m = max(0.02, price * (100 - disc) / (100.0 * max(1, ent['std'][p])))
            xx = _x(ent['obs'], ent['sig'], ent['action'].get('feature'), p, m, disc)
            q = max(0, _n(orders.get(p)))
            y = math.log1p(q)
            w = 1.0
            if p == 'gift' and _n(_d(ent['obs'].get('stock')).get('gift_boxes')) < 1.3 * q:
                w = 0.35
            if ent['sig'][p] < 2 and q > 50:
                w = 0.5
            _DATA[p].append((w, xx, y))
            # Fast multiplicative level correction for the demand curve.
            if q > 0 or w > 0.5:
                c0 = _fit(p)
                z0 = sum(c0[i] * xx[i] for i in range(7))
                prior = _SCALE.get(p, 1.0) * math.exp(_clamp(z0, -8.0, 11.0))
                ratio = (q + 2.0) / (prior + 2.0)
                _SCALE[p] = _clamp(_SCALE.get(p, 1.0) * math.exp(0.32 * math.log(_clamp(ratio, 0.15, 6.0))),
                                   0.08, 12.0)
        auc = _d(r.get('auction'))
        rv = _d(ent['action'].get('reserve'))
        for res in RES:
            a = _d(auc.get(res))
            req = _d(rv.get(res))
            if not req or _n(req.get('bid_fen')) <= 0:
                continue
            won = max(0, _n(a.get('won')))
            taken = max(0, _n(a.get('market_taken')))
            want = max(0, _n(req.get('units')))
            if won == 0 and taken > 0:
                _FACTOR[res] = min(2.2, _FACTOR[res] + 0.08)
            elif want > 0 and won >= 0.9 * want and taken > 0:
                _FACTOR[res] = max(1.001, _FACTOR[res] - 0.015)
            elif taken == 0:
                _FACTOR[res] = max(1.001, _FACTOR[res] - 0.01)
    fin = _d(r.get('finance_fen'))
    g = max(0, _n(fin.get('gross_fen')))
    rf = max(0, _n(fin.get('refund_fen')))
    _GROSS[day] = g
    lg = _GROSS.get(day - 6, 0)
    if lg > 0 and rf > 0:
        _REFUND.append(_clamp(rf / float(lg), 0.0, 0.9))
    if _n(o.get('day'), 1) == 1:
        late = _d(_d(o.get('market')).get('late_panel'))
        iv = max(1, _n(late.get('interviewed'), 1))
        _LATE = _clamp(_n(late.get('tentative_orders')) / float(iv), 0.0, 1.0)
        ex = _d(_d(o.get('market')).get('exchange'))
        _SPOT = _n(_d(ex.get('raw')).get('floor_fen'))


def _best_alt(S, eff):
    vals = []
    for p in PRODUCTS:
        box = 780 if p == 'gift' else 0
        vals.append((max(0, eff[p]) * S['ret'] - 460 - box) / UNITS[p])
    return max(0.0, max(vals))


def _forecast(o, S, eff, promos, feature=None):
    pred = {}
    for p in PRODUCTS:
        m = max(0.02, eff[p] / float(S['std'][p]))
        pred[p] = _predict(o, S['sig'], p, m, _n(_d(promos.get(p)).get('discount_pct')), feature)
    days = max(0, 42 - S['day'] + 1)
    gd = max(0, min(days, S['holiday'] - S['day'] + 1 - max(0, _n(_d(o.get('market')).get('standard_days'), 3) - 1)))
    routine = (pred['snack'] * 1.0 + pred['family'] * 3.0) * days
    gift = pred['gift'] * 5.0 * gd
    return pred, 0.85 * (routine + gift)


def _raw_opp(o, S, eff, promos, feature=None):
    pred, demand = _forecast(o, S, eff, promos, feature)
    supply = max(1.0, S['raw_supply'])
    scarcity = demand / supply
    alt = _best_alt(S, eff)
    t = _clamp((scarcity - 0.75) / 0.5, 0.0, 1.0)
    return S['rec'] + t * max(0.0, alt - S['rec']), scarcity, pred, demand, alt


def _price_grid(p):
    if p == 'gift':
        return [0.45, 0.55, 0.65, 0.75, 0.85, 0.92, 1.0, 1.08, 1.16, 1.24, 1.38, 1.55, 1.75, 2.0]
    return [0.55, 0.65, 0.75, 0.85, 0.92, 1.0, 1.08, 1.16, 1.24, 1.38, 1.55, 1.75, 2.0]


def _opt_multiplier(o, S, p, raw_opp, feature=None, post=False):
    c = _fit(p)
    e = -c[2]
    var = 460.0 + UNITS[p] * raw_opp + (780.0 if p == 'gift' else 0.0)
    if post and p == 'gift':
        var = 460.0
    base = _predict(o, S['sig'], p, 1.0, 0, feature)
    best, bm = -1e18, 1.0
    for m in _price_grid(p):
        q = base * (m ** (-e))
        profit = q * (S['std'][p] * m * S['ret'] - var)
        if not post:
            profit *= (1.0 - 0.025 * abs(math.log(m)))
        if profit > best:
            best, bm = profit, m
    return bm


def _promo_for(o, S, p):
    c = _fit(p)
    if c[3] < 0.05:
        return 0
    res = _d(o.get('research'))
    sample = max(1, _n(res.get('sample'), 300))
    deal = _n(res.get('deal_waiters')) / float(sample)
    m = S['market']
    rival = _n(m.get('rival_discount_pct')) if m.get('rival_offer') == p else 0
    d = 0
    if deal > 0.12:
        d = max(d, min(12, int(4 + 30 * deal)))
    if rival >= 8:
        d = max(d, min(15, int(0.6 * rival)))
    if p == 'gift' and 12 <= S['day'] <= S['holiday'] - 2 and S['sig']['gift'] < 80:
        d = max(d, 7)
    return _clamp(d, 0, 25)


def _assignment(o, S, budget):
    # Retail conversion of contract raw is generally worth more than the
    # processor's buyout plus the sealed-bid fee; keep the contract intact.
    return {}, 0


def _wholesale(o, S, eff, promos, feature):
    off = _d(S['contract'].get('offer'))
    if not off:
        return {}
    q = max(0, _n(off.get('units')))
    hi = _n(off.get('high_fen'))
    lo = _n(off.get('low_fen'))
    if q <= 0 or max(hi, lo) <= 0:
        return {}
    opp, scarcity, _, _, alt = _raw_opp(o, S, eff, promos, feature)
    # Make the floor slightly below the higher of terminal recovery and retail option value.
    floor = int(max(lo - 1, min(opp - 1, opp * 0.90))) if opp > 0 else 0
    if hi > opp * 1.15 and scarcity > 0.8:
        floor = max(floor, int(opp * 0.9))
    floor = _clamp(floor, 0, min(hi, lo, 1000000))
    if hi < floor and lo < floor:
        return {}
    lots = _d(S['contract'].get('remaining_deliveries'))
    delivery = str(_n(off.get('delivery_day')))
    return {'forward_units': q, 'wholesale_floor_fen': floor}


def _reserve(o, S, budget, eff, promos, feature):
    ex = _d(S['market'].get('exchange'))
    opp, scarcity, pred, demand, alt = _raw_opp(o, S, eff, promos, feature)
    cash = min(budget, S['cash'])
    day = S['day']
    gd = max(0, S['holiday'] - day + 1)
    out = {}
    priority = []
    # Marginal cash value of one raw unit (yuan fen) from retail scarcity or recovery.
    raw_value = opp * 1.15 if scarcity > 1.0 else opp
    # A gift shell unlocks the sale of one finished gift box (5 raw units and one shell).
    gp = pred['gift']
    gift_margin = max(0.0, eff['gift'] * S['ret'] - 460 - 780 - 5 * opp)
    shell_value = max(0.0, min(gift_margin, 3000.0)) * min(1.0, max(0.25, gd / 8.0))
    freight_value = max(0.0, eff['gift'] * S['ret'] * 0.12 - 520)
    # Raw auctions take 2 to 6 days; do not buy for a post-deadline arrival.
    raw = _d(ex.get('raw'))
    due = _n(raw.get('due_day'))
    if due <= S['holiday'] + 1 or due <= 35:
        pass
    else:
        raw_value *= 0.45
    candidates = []
    for res, value in (('raw', raw_value), ('shell', shell_value), ('freight', freight_value)):
        e = _d(ex.get(res))
        floor = max(0, _n(e.get('floor_fen')))
        avail = max(0, _n(e.get('units')))
        if avail <= 0 or floor <= 0:
            continue
        maxbid = int(min(value, floor * 1.8 + 250))
        bid = int(math.ceil(floor * _FACTOR[res]))
        bid = min(bid, maxbid)
        if bid < floor:
            continue
        # Value decays for late arrivals and when the gift deadline has passed.
        if res == 'shell' and gd <= 0:
            continue
        if res == 'freight' and (S['freight'] > 0 or gd <= 0 or due > S['holiday']):
            continue
        if res == 'raw' and day > 31:
            continue
        affordable = cash // bid if bid > 0 else 0
        units = min(avail, affordable)
        if res == 'shell':
            units = min(units, max(0, int(0.6 * demand / 5 + 0.35 * gp * gd) - S['shell_supply']))
        elif res == 'raw':
            units = min(units, max(0, int(0.45 * max(0.0, demand - S['raw_supply'])) ))
        elif res == 'freight':
            units = min(units, max(0, int(0.5 * gp * min(7, gd))))
        if units <= 0 or bid <= 0:
            continue
        # Keep a cash reserve for a future high-value gift packaging/freight auction.
        if day < 25 and cash - units * bid < 0.18 * max(1, _n(o.get('cash_fen'))) * 0 + 1500000:
            pass
        candidates.append((value - bid, res, units, bid))
    # Higher net surplus per committed fen first.
    candidates.sort(key=lambda z: (z[0] / max(1, z[3])) * (1.0 + 0.02 * len(priority)), reverse=True)
    for _, res, units, bid in candidates:
        if cash < bid:
            continue
        units = min(units, int(cash // bid))
        if units <= 0:
            continue
        out[res] = {'units': int(units), 'bid_fen': int(bid)}
        priority.append(res)
        cash -= units * bid
    if not out:
        return {}
    for r in RES:
        if r not in priority:
            priority.append(r)
    return {'reserve': out, 'reserve_priority': priority}


def _box_run(o, S, eff, promos, feature):
    if S['capacity'] <= 0 or S['day'] >= S['holiday']:
        return 0
    pred, demand = _forecast(o, S, eff, promos, feature)
    gd = max(0, S['holiday'] - S['day'] + 1)
    # Sales of boxes packed today start tomorrow; ship lead time can disqualify late boxes.
    sellable = max(0, min(gd - 1, S['holiday'] - S['day'] - max(0, S['std_days'] - 1) + 1))
    if S['day'] < 3:
        sellable = max(sellable, min(gd - 1, 20))
    if sellable <= 0:
        return 0
    target = int(min(7, sellable) * pred['gift'] * (0.9 + 0.02 * (S['sig']['gift'] / 100.0)))
    target += int(0.15 * max(0.0, S['sig']['gift'] - 80))
    # Do not consume raw that could otherwise be sold profitably as routine packs.
    if demand > 1.25 * S['raw_supply']:
        target = int(target * 0.65)
    target = min(target, S['capacity'], S['shell_supply'], max(0, S['raw_supply']) // 5)
    target -= S['boxes']
    return max(0, min(S['capacity'], target, 10000))


def _delivery(S):
    if S['freight'] > 0 and S['day'] <= S['holiday'] - 1:
        return 'express'
    return 'standard'


def _prices(o, S, eff, feature, promos, post=False):
    # First pick effective prices from the demand model, then realize them as list prices.
    raw_opp, _, _, _, _ = _raw_opp(o, S, eff, promos, feature)
    prices = {}
    for p in PRODUCTS:
        m = _opt_multiplier(o, S, p, raw_opp, feature, post)
        # Early exploration: small pseudo-random price perturbations identify elasticity.
        h = (S['day'] * 37 + 13 * PRODUCTS.index(p) + 7 * _n(S['market'].get('gift_pipeline_index'), 0)) % 11
        if not post and S['day'] <= 12 and h in (1, 4, 8):
            m *= (0.90, 1.10, 1.22)[(1, 4, 8).index(h)]
        m = _clamp(m, 0.45, 2.0)
        disc = _n(_d(promos.get(p)).get('discount_pct')) if promos else 0
        price = S['std'][p] * m * 100.0 / max(1.0, 100.0 - disc)
        price = _clamp(int(round(price)), int(S['std'][p] * 0.40), int(S['std'][p] * 2.4))
        prices[p] = price
    return prices


def _feature(o, S):
    sig = S['sig']
    day = S['day']
    if day <= S['holiday'] and sig['gift'] > 0.9 * (sig['snack'] + sig['family']) and sig['gift'] > 45:
        return 'gift'
    if sig['family'] > 1.4 * sig['snack'] and day > 8:
        return 'family'
    # Rotate feature in the first week to learn its incremental lift.
    if day <= 7:
        return ('snack', 'family', 'gift')[(day - 1) % 3]
    return 'snack'


def decide(observation):
    try:
        o = _d(observation)
        _learn(o)
        S = _state(o)
        a = {}
        budget = S['cash']
        assign, assign_cost = _assignment(o, S, budget)
        a.update(assign)
        budget -= assign_cost
        # Choose candidate shelf and compute marginal values jointly.
        feature = _feature(o, S)
        promos = {}
        for p in PRODUCTS:
            d = _promo_for(o, S, p)
            if d > 0:
                promos[p] = {'discount_pct': int(d)}
        prices = _prices(o, S, S['std'], feature, promos)
        eff = {}
        for p in PRODUCTS:
            disc = _n(_d(promos.get(p)).get('discount_pct'))
            eff[p] = prices[p] * (100 - disc) / 100.0
        # A second price pass using opportunity-cost-aware marginal costs.
        opp, _, _, _, _ = _raw_opp(o, S, eff, promos, feature)
        for p in PRODUCTS:
            m = _opt_multiplier(o, S, p, opp, feature)
            disc = _n(_d(promos.get(p)).get('discount_pct'))
            prices[p] = _clamp(int(round(S['std'][p] * m * 100.0 / max(1.0, 100.0 - disc))),
                               int(S['std'][p] * 0.40), int(S['std'][p] * 2.4))
            eff[p] = prices[p] * (100 - disc) / 100.0
        a['prices_fen'] = {k: int(v) for k, v in prices.items()}
        a['feature'] = feature
        if promos:
            a['promotions'] = promos
        a['box_run'] = int(_box_run(o, S, eff, promos, feature))
        a['delivery'] = _delivery(S)
        ws = _wholesale(o, S, eff, promos, feature)
        a.update(ws)
        r = _reserve(o, S, budget, eff, promos, feature)
        a.update(r)
        if S['day'] <= 20 and not _n(o.get('survey_busy')) and S['cash'] > 3000000 and S['sig']['gift'] > 60:
            a['survey'] = True
        if S['day'] == 35 or S['round'] >= _n(o.get('rounds'), 35):
            post_promos = {}
            post_eff = {}
            post_prices = _prices(o, S, S['std'], 'snack', {}, True)
            for p in PRODUCTS:
                post_eff[p] = post_prices[p]
            a['postseason'] = {'prices_fen': {k: int(v) for k, v in post_prices.items()}}
        _HIST.append({'day': S['day'], 'obs': o, 'action': dict(a), 'sig': S['sig'],
                      'std': S['std'], 'learned': False})
        if len(_HIST) > 60:
            del _HIST[:-60]
        return a
    except Exception:
        return {}

# ---- optimized decision layer -------------------------------------------------
_CACHE = {}
_SURVEYS = 0

def _fitc(p):
    if p not in _CACHE:
        _CACHE[p] = _fit(p)
    return _CACHE[p]

def _predc(o, S, p, m, disc, feature):
    c = _fitc(p)
    xx = _x(o, S['sig'], feature, p, m, disc)
    z = sum(c[i] * xx[i] for i in range(7))
    return _clamp(_SCALE.get(p, 1.0) * math.exp(_clamp(z, -8.0, 11.0)), 0.0, 30000.0)

def _score(o, S, feature, eff, promos, opp, dispatch=460):
    # Expected one-day contribution; opportunity cost of raw is charged per unit.
    boxes = S['boxes'] + min(S['capacity'], max(0, _n(_d(o.get('stock')).get('shells'))))
    total = 0.0
    qs = {}
    for p in PRODUCTS:
        m = max(0.02, eff[p] / float(S['std'][p]))
        d = _n(_d(promos.get(p)).get('discount_pct'))
        q = _predc(o, S, p, m, d, feature)
        if p == 'gift':
            q = min(q, boxes)
        else:
            q = min(q, max(0.0, _n(_d(o.get('stock')).get('raw_units'), 10000)) / float(UNITS[p]))
        var = dispatch + UNITS[p] * opp + (600.0 if p == 'gift' else 0.0)
        total += q * (eff[p] * S['ret'] - var) - (25000.0 if promos.get(p) else 0.0)
        qs[p] = q
    return total, qs

def _shelf(o, S, opp, explore=False):
    best = (-1e30, None)
    for feature in PRODUCTS:
        eff = dict(S['std'])
        promos = {}
        for sweep in range(2):
            for p in PRODUCTS:
                bp, bm, bd = -1e30, 1.0, 0
                for m in (0.60, 0.70, 0.78, 0.85, 0.92, 1.0, 1.08, 1.16, 1.24, 1.34, 1.45, 1.60, 1.80, 2.0):
                    for d in ((0,) if len(_DATA[p]) < 7 else (0, 5, 10)):
                        x = dict(eff)
                        x[p] = S['std'][p] * m
                        z = dict(promos)
                        if d:
                            z[p] = {'discount_pct': d}
                        else:
                            z.pop(p, None)
                        sc, _ = _score(o, S, feature, x, z, opp)
                        if sc > bp:
                            bp, bm, bd = sc, m, d
                eff[p] = S['std'][p] * bm
                if bd:
                    promos[p] = {'discount_pct': bd}
                else:
                    promos.pop(p, None)
        sc, qs = _score(o, S, feature, eff, promos, opp)
        if sc > best[0]:
            best = (sc, (feature, dict(eff), dict(promos), qs))
    _, (feature, eff, promos, qs) = best
    prices = {}
    for p in PRODUCTS:
        disc = _n(_d(promos.get(p)).get('discount_pct'))
        price = eff[p] * 100.0 / max(1.0, 100.0 - disc)
        price = _clamp(int(round(price)), int(S['std'][p] * 0.58), int(S['std'][p] * 2.10))
        prices[p] = price
        eff[p] = price * (100 - disc) / 100.0
    if explore and S['day'] <= 14:
        h = (S['day'] * 17 + _n(S['market'].get('substitute_index'), 80)) % 7
        if h in (1, 3, 5):
            p = PRODUCTS[h % 3]
            mult = (0.90, 1.10, 1.22)[(1, 3, 5).index(h)]
            disc = _n(_d(promos.get(p)).get('discount_pct'))
            prices[p] = _clamp(int(round(prices[p] * mult)), int(S['std'][p] * 0.58),
                               int(S['std'][p] * 2.10))
            eff[p] = prices[p] * (100 - disc) / 100.0
    return feature, prices, eff, promos

def _wholesale2(o, S, eff, promos, feature):
    off = _d(S['contract'].get('offer'))
    if not off:
        return {}
    q = max(0, _n(off.get('units')))
    hi = max(0, _n(off.get('high_fen')))
    lo = max(0, _n(off.get('low_fen')))
    if q <= 0 or max(hi, lo) <= 0:
        return {}
    lt = _d(S['contract'].get('last_trade'))
    # Prior competition: when both tiers were oversubscribed, rationing is likely.
    fill = 1.0
    if lt:
        ch = max(1, _n(lt.get('high_capacity'), 1))
        cl = max(1, _n(lt.get('low_capacity'), 1))
        uh = _n(lt.get('market_high')) / float(ch)
        ul = _n(lt.get('market_low')) / float(cl)
        fill = _clamp(1.15 - 0.45 * max(uh, ul), 0.35, 1.0)
    opp, scarcity, _, _, _ = _raw_opp(o, S, eff, promos, feature)
    # Expected retail alternative is discounted for the chance that demand never appears.
    value = opp * _clamp(0.90 + 0.10 * scarcity, 0.80, 1.0)
    if hi <= value and lo <= value:
        return {}
    # A floor above the low tier rejects the low tier; a floor below it accepts both.
    floor = int(_clamp(value * fill, 0, max(hi, lo) + 1))
    if floor > hi and floor > lo:
        return {}
    # Never accept a tier below the floor, and avoid the low tier when it loses money.
    if lo < value - 50 and floor <= lo:
        floor = min(hi, lo + 1) if hi > value else 0
    if floor > hi and floor > lo:
        return {}
    return {'forward_units': q, 'wholesale_floor_fen': max(0, floor)}


def _reserve2(o, S, budget, eff, promos, feature):
    ex = _d(S['market'].get('exchange'))
    opp, scarcity, pred, demand, alt = _raw_opp(o, S, eff, promos, feature)
    day = S['day']
    gd = max(0, S['holiday'] - day + 1)
    cash = min(budget, S['cash'])
    if day < 24:
        cash = max(0, cash - 1500000)
    # Acquisition value (not opportunity cost): extra raw only pays when it unlocks retail sales.
    raw_deficit = max(0.0, demand - S['raw_supply'])
    raw_value = S['rec'] if raw_deficit <= 0 else _clamp(S['rec'] + (alt - S['rec']) * min(1.0, raw_deficit / max(1.0, demand)) * 0.85, S['rec'], 2600.0)
    if scarcity > 1.2:
        raw_value = max(raw_value, _clamp(0.85 * alt, S['rec'], 2600.0))
    gift_margin = max(0.0, eff['gift'] * S['ret'] - 460 - 600 - 5 * opp)
    sellable = max(0, min(7, S['holiday'] - day - 2))
    shell_value = min(gift_margin, 3200.0) * min(1.0, sellable / 6.0)
    # Express slots help gift orders that standard shipping cannot deliver in time.
    late_risk = S['day'] + max(1, S['std_days']) - S['holiday']
    freight_value = 0.0
    if late_risk >= -3:
        freight_value = _clamp(0.08 * gift_margin + 0.035 * eff['gift'] * S['ret'], 0.0, 1400.0)
    candidates = []
    for res, value in (('raw', raw_value), ('shell', shell_value), ('freight', freight_value)):
        e = _d(ex.get(res))
        floor = max(0, _n(e.get('floor_fen')))
        avail = max(0, _n(e.get('units')))
        due = _n(e.get('due_day'))
        if avail <= 0 or floor <= 0 or value <= floor:
            continue
        if res == 'shell' and (sellable <= 0 or due > S['holiday'] - 1):
            continue
        if res == 'freight' and (S['freight'] > 0 or gd <= 0 or due > S['holiday'] or pred['gift'] < 15 or late_risk < -5):
            continue
        if res == 'raw' and (day > 33 or due > 42):
            continue
        bid = int(math.ceil(floor * _FACTOR[res]))
        bid = min(bid, int(min(value, floor * 2.4 + 300)))
        if bid < floor:
            continue
        affordable = cash // bid
        units = min(avail, affordable)
        if res == 'shell':
            units = min(units, max(0, int(0.55 * pred['gift'] * sellable) - S['shell_supply']))
        elif res == 'raw':
            units = min(units, max(0, int(0.65 * raw_deficit)), max(0, int(0.5 * (S['holiday'] - day + 1) * pred['snack'])))
        else:
            units = min(units, max(0, int(0.45 * pred['gift'] * min(4, max(1, S['holiday'] - due + 1)))))
        if units <= 0:
            continue
        candidates.append(((value - bid) / float(bid), res, units, bid))
    candidates.sort(key=lambda z: z[0], reverse=True)
    out, priority = {}, []
    for _, res, units, bid in candidates:
        units = min(units, int(cash // bid))
        if units <= 0:
            continue
        out[res] = {'units': int(units), 'bid_fen': int(bid)}
        priority.append(res)
        cash -= units * bid
    if not out:
        return {}
    for r in RES:
        if r not in priority:
            priority.append(r)
    return {'reserve': out, 'reserve_priority': priority}

def _box_run2(o, S, eff, promos, feature, opp):
    if S['capacity'] <= 0 or S['day'] >= S['holiday'] - 1:
        return 0
    st = _d(o.get('stock'))
    raw_now = max(0, _n(st.get('raw_units')))
    shells_now = max(0, _n(st.get('shells')))
    gd = max(0, S['holiday'] - S['day'] - max(1, S['std_days'] - 1))
    if gd <= 0:
        return 0
    margin = eff['gift'] * S['ret'] - 460 - 600 - 5 * opp
    if margin <= 0:
        return 0
    pred, demand = _forecast(o, S, eff, promos, feature)
    target = int(pred['gift'] * min(4.5, gd) + 0.15 * max(0.0, S['sig']['gift'] - 80))
    if demand > 1.2 * S['raw_supply']:
        target = int(target * _clamp(S['raw_supply'] / max(1.0, demand), 0.3, 1.0))
    target -= S['boxes']
    return max(0, min(S['capacity'], shells_now, raw_now // 5, target, 10000))

def decide(observation):
    try:
        global _SURVEYS, _CACHE
        _CACHE = {}
        if isinstance(observation, str):
            observation = json.loads(observation)
        o = _d(observation)
        _learn(o)
        S = _state(o)
        mm = S['market']
        if not mm.get('list_price_fen') and not mm.get('household_panel') and not mm.get('exchange') and not mm.get('routine_pipeline_index'):
            z = {'prices_fen': {k: int(v) for k, v in S['std'].items()}, 'feature': 'snack',
                 'box_run': 0, 'delivery': 'standard'}
            if S['day'] == 35:
                z['postseason'] = {'prices_fen': {k: int(v) for k, v in S['std'].items()}}
            return z
        a = {}
        budget = S['cash']
        assign, assign_cost = _assignment(o, S, budget)
        a.update(assign)
        budget -= assign_cost
        opp0, _, _, _, _ = _raw_opp(o, S, S['std'], {}, 'snack')
        feature, prices, eff, promos = _shelf(o, S, opp0, explore=True)
        opp, scarcity, _, _, alt = _raw_opp(o, S, eff, promos, feature)
        # One refinement of the shelf using scarcity-aware raw opportunity cost.
        if abs(opp - opp0) > 50:
            feature, prices, eff, promos = _shelf(o, S, opp, explore=(S['day'] <= 14))
            opp, scarcity, _, _, alt = _raw_opp(o, S, eff, promos, feature)
        a['prices_fen'] = {k: int(v) for k, v in prices.items()}
        a['feature'] = feature
        if promos:
            a['promotions'] = promos
        a['box_run'] = int(_box_run2(o, S, eff, promos, feature, opp))
        if S['freight'] > 0 and S['day'] + max(1, S['std_days']) >= S['holiday'] and S['day'] <= S['holiday']:
            a['delivery'] = 'express'
        else:
            a['delivery'] = 'standard'
        a.update(_wholesale2(o, S, eff, promos, feature))
        a.update(_reserve2(o, S, budget, eff, promos, feature))
        if S['day'] == 35:
            pp = {}
            for p in ('snack', 'family'):
                d = _n(_d(promos.get(p)).get('discount_pct'))
                pp[p] = _clamp(int(round(prices[p] * (1.0 + d / 100.0))), int(S['std'][p] * 0.6), int(S['std'][p] * 1.6))
            pp['gift'] = int(S['std']['gift'] * 0.78)
            a['postseason'] = {'prices_fen': pp}
        _HIST.append({'day': S['day'], 'obs': o, 'action': dict(a), 'sig': S['sig'],
                      'std': S['std'], 'learned': False})
        if len(_HIST) > 60:
            del _HIST[:-60]
        return a
    except Exception:
        return {}
