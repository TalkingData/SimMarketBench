# Adaptive seasonal store strategy. Standard library only.
import math
from collections import defaultdict

SEGS = ('stand', 'walk', 'office')
SHOES = ('flex', 'support')
PAGES = ('look', 'fit', 'test')
GUIDES = ('none', 'chart', 'consult')
PRICE = {'flex': 29900, 'support': 36900}
COST = {'flex': 12600, 'support': 16800}
REG_DAYS = (8, 15, 22, 29, 36)

S = {
    'acts': {}, 'sig': {}, 'entries': {}, 'brand': {}, 'lm': {}, 'net': {},
    'conv': [], 'fit': [], 'demand': defaultdict(int), 'exdemand': defaultdict(int),
    'rival_visit': {}, 'rival_agency': None, 'agency_last': None,
    'restock_at': defaultdict(int), 'inflight': defaultdict(int),
    'last_day': 0, 'ref_orders': [], 'kept_hist': {},
    'cohort': defaultdict(lambda: {'kept': 0, 'refunded': 0, 'exchanged': 0, 'second': 0, 'net': 0.0, 'shoe': {}, 'n': 0}),
    'clear': None, 'emp_net': None, 'outbound': defaultdict(int),
}


def I(x, d=0):
    try:
        if x is None or isinstance(x, bool):
            return d
        return int(x)
    except Exception:
        return d


def F(x, d=0.0):
    try:
        if x is None or isinstance(x, bool):
            return d
        return float(x)
    except Exception:
        return d


def O(x):
    return x if isinstance(x, dict) else {}


def G(d, k, default=0):
    d = O(d)
    v = d.get(k, default)
    if v is None:
        return default
    return v


def SG(d, shoe, size, default=0):
    d = O(G(O(d), shoe, {}))
    v = d.get(str(size), d.get(size, default))
    return I(v, default)


def clip(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def cfg_of(a):
    a = O(a)
    aud = a.get('audience', 'office')
    sh = a.get('shoe', 'flex')
    pg = a.get('page', 'look')
    gd = a.get('guide', 'none')
    cp = I(a.get('coupon_yuan', 0), 0)
    if aud not in SEGS: aud = 'office'
    if sh not in SHOES: sh = 'flex'
    if pg not in PAGES: pg = 'look'
    if gd not in GUIDES: gd = 'none'
    return (aud, sh, pg, gd, cp)


def sim_cfg(a, b):
    s = 1.0
    for i in range(4):
        s *= 1.0 if a[i] == b[i] else 0.29
    s *= max(0.11, 1.0 - abs(a[4] - b[4]) / 58.0)
    return s


def finance_net(fin):
    fin = O(fin)
    pos = I(G(fin, 'gross_fen', 0), 0)
    costs = ('refund_fen', 'goods_fen', 'outbound_fen', 'reverse_fen',
             'commission_fen', 'consult_fen', 'agency_fen', 'expedite_fen',
             'research_fen', 'visit_fen')
    return pos - sum(I(G(fin, k, 0), 0) for k in costs)


def ingest(obs, day):
    # Reports refer to the previous natural day.
    r = O(G(obs, 'recent', {}))
    disc = O(G(obs, 'discovery', {}))
    lm = O(G(disc, 'last_market', {}))
    rd = I(G(r, 'day', day - 1), day - 1)
    ld = I(G(lm, 'day', rd), rd)
    if lm:
        S['lm'][ld] = lm
    brand = O(G(lm, 'brand', {}))
    btot = max(0, sum(I(G(brand, s, 0), 0) for s in SEGS))
    S['brand'][ld] = btot
    entries = max(0, I(G(r, 'store_entries', 0), 0))
    orders = max(0, I(G(r, 'gross_orders', 0), 0))
    net = finance_net(G(r, 'finance_fen', {}))
    S['net'][rd] = net
    S['entries'][rd] = (entries, btot, orders)
    S['kept_hist'][rd] = max(0, I(G(r, 'kept', 0), 0))
    S['outbound'][rd] = max(0, I(G(r, 'outbound_pairs', 0), 0))
    S['ref_orders'].append((rd, max(0, I(G(r, 'referred_orders', 0), 0))))
    if len(S['ref_orders']) > 80:
        S['ref_orders'] = S['ref_orders'][-80:]
    act = S['acts'].get(ld, S['acts'].get(rd, {}))
    cfg = cfg_of(act)
    if entries >= 5:
        S['conv'].append({'day': ld, 'cfg': cfg, 'w': min(600.0, max(8.0, float(entries))),
                          'conv': clip(orders / max(1.0, float(entries)), 0.0, 0.9),
                          'netpv': net / max(1.0, float(entries))})
        if len(S['conv']) > 100: S['conv'] = S['conv'][-100:]
    # Fitting outcomes, grouped to keep kernel evaluation fast.
    agg = {}
    for f in G(r, 'fittings', []) or []:
        f = O(f)
        od = I(G(f, 'order_day', rd - 6), rd - 6)
        a = S['acts'].get(od, {})
        c = cfg_of(a)
        seg = G(f, 'segment', 'office')
        sh = G(f, 'shoe', 'flex')
        if seg not in SEGS: seg = 'office'
        if sh not in SHOES: sh = 'flex'
        sz = I(G(f, 'size', 39), 39)
        att = I(G(f, 'attempt', 0), 0)
        n = max(1, I(G(f, 'pairs', 1), 1))
        out = G(f, 'outcome', 'kept')
        reason = G(f, 'reason', '')
        sent = G(f, 'sent_size', None)
        key = (c, seg, sh, sz, att)
        z = agg.setdefault(key, {'n': 0, 'kept': 0, 'ref': 0, 'exch': 0,
                                 'size': 0, 'width': 0, 'use': 0, 'change': 0,
                                 'service': O(a).get('service', 'refund')})
        z['n'] += n
        co = S['cohort'][od]
        co['shoe'][sh] = co['shoe'].get(sh, 0) + n
        co['n'] += n
        cp0 = I(O(a).get('coupon_yuan', 0), 0)
        revenue = (PRICE.get(sh, 29900) - 100 * cp0) * 0.95
        ship = 850.0 + (1100.0 if out != 'kept' else 0.0)
        if att == 1:
            co['second'] += n
            ship += 1950.0
        if out == 'kept':
            net = revenue - COST.get(sh, 12600) - ship
            co['kept'] += n
        elif out == 'refunded':
            net = -ship - 0.10 * COST.get(sh, 12600)
            co['refunded'] += n
        else:
            net = -ship
            co['exchanged'] += n
        co['net'] += n * net
        if out == 'kept': z['kept'] += n
        elif out == 'refunded': z['ref'] += n
        elif out == 'exchanged':
            z['exch'] += n
            t = I(sent, sz)
            if t != sz:
                S['exdemand'][(sh, t)] += 2 * n
        if reason == 'size': z['size'] += n
        elif reason == 'width': z['width'] += n
        elif reason == 'use': z['use'] += n
        elif reason == 'change': z['change'] += n
        if att == 0:
            S['demand'][(sh, sz)] += n
    for key, z in agg.items():
        c, seg, sh, sz, att = key
        z.update({'day': rd, 'cfg': c, 'seg': seg, 'shoe': sh, 'size': sz,
                  'attempt': att})
        S['fit'].append(z)
    if len(S['fit']) > 900: S['fit'] = S['fit'][-900:]
    # Learn the competitor's first-visit bid from allocation outcomes.
    if lm and act:
        aud = cfg[0]
        b = I(O(act).get('visit_bid_yuan', 0), 0)
        cap = I(O(act).get('visit_cap_yuan', 0), 0)
        wanted = cap // b if b > 0 else 0
        pool = I(G(G(lm, 'pool', {}), aud, 0), 0)
        own = I(G(G(lm, 'brand', {}), aud, 0), 0)
        other = I(G(G(lm, 'other', {}), aud, 0), 0)
        if b >= I(G(G(disc, 'floor_yuan', {}), aud, 0), 0) and wanted > 0:
            old = S['rival_visit'].get(aud)
            if own < wanted and other > 0 and own + other >= pool * 0.6:
                est = b + (4 if own == 0 else 2)
                S['rival_visit'][aud] = max(old or 0, est)
            elif own >= wanted and old is not None:
                S['rival_visit'][aud] = max(0, min(old, b - 1))
    # Learn the competitor's agency bid from yesterday's auction receipt.
    aw = O(G(r, 'agency_award', {}))
    if aw:
        turn = I(G(aw, 'turn', rd), rd)
        a = O(S['acts'].get(turn, {}))
        b = I(a.get('agency_bid_yuan', 0), 0)
        req = I(G(aw, 'requested', 0), 0)
        own = I(G(aw, 'own', 0), 0)
        rival = I(G(aw, 'rival', 0), 0)
        cap = I(G(aw, 'capacity', 0), 0)
        S['agency_last'] = aw
        if b > 0 and req > 0:
            old = S['rival_agency']
            if own < req and rival > 0:
                S['rival_agency'] = max(old or 0, b + 2)
            elif own >= req and old is not None:
                S['rival_agency'] = max(0, min(old, b - 1))
    # Record signals for scaling today's demand estimates.
    ch = O(G(obs, 'channel', {}))
    heat = O(G(O(G(obs, 'market', {})), 'segment_heat', {}))
    intent = O(G(disc, 'intent_index', {}))
    enq = O(G(ch, 'enquiries', {}))
    S['sig'][day] = {'heat': {s: F(G(heat, s, 100), 100) for s in SEGS},
                     'intent': {s: F(G(intent, s, 100), 100) for s in SEGS},
                     'enq': {s: F(G(enq, s, 0), 0) for s in SEGS},
                     'floor': {s: F(G(G(disc, 'floor_yuan', {}), s, 0), 0) for s in SEGS}}
    # Release restocks whose three-day lead time has elapsed, and age in-flight orders.
    arrived = S['restock_at'].pop(day, 0)
    for key in list(S['inflight']):
        S['inflight'][key] *= 0.82
        if S['inflight'][key] < 0.4:
            del S['inflight'][key]
    S['last_day'] = day


def predict_conv(cfg, day, prior):
    num, den = prior * 125.0, 125.0
    for x in S['conv']:
        age = max(0, day - x['day'])
        w = x['w'] * math.exp(-0.035 * age) * sim_cfg(cfg, x['cfg'])
        num += w * x['conv']; den += w
    return clip(num / den, 0.015, 0.65)


def predict_fit(cfg, seg, sh, day):
    nk, dk = 0.72 * 35.0, 35.0
    ns, ds = 0.23 * 35.0, 35.0
    nw, dw = 0.15 * 35.0, 35.0
    nu, du = 0.13 * 35.0, 35.0
    nc, dc = 0.12 * 35.0, 35.0
    na, da = 0.48 * 25.0, 25.0
    for x in S['fit']:
        if x['attempt'] != 0: continue
        age = max(0, day - x['day'])
        w = x['n'] * math.exp(-0.020 * age) * sim_cfg(cfg, x['cfg'])
        w *= (1.0 if x['seg'] == seg else 0.42)
        w *= (1.0 if x['shoe'] == sh else 0.58)
        if w <= 0: continue
        n = max(1, x['n'])
        nk += w * (x['kept'] + 0.76 * x['exch']) / n; dk += w
        bad = max(1, x['size'] + x['width'] + x['use'] + x['change'])
        ns += w * x['size'] / bad; ds += w
        nw += w * x['width'] / bad; dw += w
        nu += w * x['use'] / bad; du += w
        nc += w * x['change'] / bad; dc += w
        if x['size'] > 0 and x['service'] == 'exchange':
            na += w * min(1.0, x['exch'] / float(x['size'])); da += w
    return (clip(nk / dk, 0.25, 0.96), clip(ns / ds, 0.03, 0.75),
            clip(nw / dw, 0.02, 0.60), clip(nu / du, 0.02, 0.60),
            clip(nc / dc, 0.02, 0.60), clip(na / da, 0.08, 0.95))


def n_eff(cfg, day):
    z = 0.0
    for x in S['conv']:
        z += math.exp(-0.035 * max(0, day - x['day'])) * sim_cfg(cfg, x['cfg'])
    return z


def future_fraction(day, horizon=100):
    return sum(1 for d in REG_DAYS if day < d <= day + horizon) / 5.0


def clearance_context(obs, day):
    sea = O(G(obs, 'season', {}))
    stock = O(G(obs, 'stock', {}))
    cap = O(G(sea, 'tradein_capacity', {}))
    pri = O(G(sea, 'tradein_fen', {}))
    exc = O(G(sea, 'excess_tradein_fen', {}))
    reg = O(G(sea, 'committed_regular', {}))
    rate = []
    for d in range(max(1, day - 6), day):
        t = S['entries'].get(d)
        if t: rate.append(max(t[2], S['outbound'].get(d, 0)))
    daily = clip(sum(rate) / max(1, len(rate)), 2.0, 450.0) if rate else 30.0
    rem = max(1.0, min(8.0, 43 - day) + 3.3)
    future_sales = daily * rem * 0.92
    weights, futdata, curdata, capdata = {}, {}, {}, {}
    tot_cur, tot_fut = 0.0, 0.0
    for sh in SHOES:
        for sz in range(36, 44):
            k = (sh, sz)
            cur = max(0.0, float(SG(stock, sh, sz, 0)))
            fut = max(0.0, float(SG(reg, sh, sz, 0))) * future_fraction(day, 70)
            fut += S['inflight'].get(k, 0)
            curdata[k], futdata[k] = cur, fut
            capdata[k] = max(0.0, float(SG(cap, sh, sz, 0)))
            tot_cur += cur; tot_fut += fut
            weights[k] = 0.9 + 0.7 * max(0.0, 1.0 - abs(sz - 39.5) / 3.5) + 0.10 * S['demand'].get(k, 0)
    wtot = sum(weights.values()) or 1.0
    supply = tot_cur + tot_fut
    closure = clip(supply - future_sales, 0.0, supply)
    close = {}
    for k, w in weights.items():
        share = (curdata[k] + futdata[k] + 0.8 * w) / max(1.0, supply + 0.8 * wtot)
        close[k] = min(closure * share * (supply + 0.8 * wtot) / max(1.0, supply), curdata[k] + futdata[k] + 3.0)
        pex = clip((close[k] - capdata[k]) / max(1.0, close[k]), 0.0, 1.0)
        p = float(SG(pri, k[0], k[1], 0))
        e = float(SG(exc, k[0], k[1], 0))
        if p <= 0: p = COST[k[0]] * 0.72
        if e <= 0: e = p * 0.65
        weights[k] = (1.0 - pex) * p + pex * e
    return {'weights': weights, 'closure': closure, 'supply': supply,
            'daily': daily, 'future_sales': future_sales, 'close': close}


def empirical_net_order(day):
    num, den, n = 0.0, 0.0, 0
    ctx = S.get('clear') or {}
    weights = ctx.get('weights', {})
    for od, c in S['cohort'].items():
        if day - od > 24 or c['n'] < 2: continue
        w = min(150.0, float(c['n'])) * math.exp(-0.025 * (day - od))
        raw = c['net'] / max(1.0, float(c['n']))
        adj = 0.0
        totshoe = sum(c['shoe'].values()) or 1
        for sh, cnt in c['shoe'].items():
            vals = [weights.get((sh, z), COST[sh] * 0.65) for z in range(36, 44)]
            tbar = sum(vals) / 8.0
            adj += (cnt / float(totshoe)) * max(-4000.0, COST[sh] - tbar)
        adj *= c['kept'] / max(1.0, float(c['n']))
        num += w * (raw + adj)
        den += w; n += c['n']
    if den < 1 or n < 20: return None
    return clip(num / den, 1000.0, 26000.0), n


def marginal_tradein(obs, sh, size, day):
    ctx = S.get('clear')
    if not ctx: ctx = clearance_context(obs, day)
    return ctx['weights'].get((sh, size), COST[sh] * 0.65)


def avg_tradein(obs, sh, day):
    ww, ss = 0.0, 0.0
    for sz in range(36, 44):
        # central sizes are usually more liquid
        prior = 1.0 + 1.8 * max(0.0, 1.0 - abs(sz - 39.5) / 3.5)
        w = prior + 0.6 * S['demand'].get((sh, sz), 0)
        ww += w; ss += w * marginal_tradein(obs, sh, sz, day)
    return ss / max(1e-6, ww)


def demand_signals(obs, day):
    ch = O(G(obs, 'channel', {}))
    heat = O(G(O(G(obs, 'market', {})), 'segment_heat', {}))
    disc = O(G(obs, 'discovery', {}))
    intent = O(G(disc, 'intent_index', {}))
    enq = O(G(ch, 'enquiries', {}))
    cyc = G(obs, 'category_cycle', None)
    cm = 1.0
    if isinstance(cyc, dict):
        idx = F(G(cyc, 'index', 100), 100)
        pub = F(G(cyc, 'published_period', day), day)
        fade = clip(1.0 - max(0.0, day - pub) / 35.0, 0.25, 1.0)
        if idx > 0: cm = 1.0 + fade * clip((idx / 100.0 - 1.0) * 0.45, -0.25, 0.35)
    tot_e0 = sum(max(0.0, F(G(enq, z, 0), 0)) for z in SEGS)
    sig = {}
    for s in SEGS:
        h = clip(F(G(heat, s, 100), 100) / 100.0, 0.35, 2.3)
        it = clip(F(G(intent, s, 100), 100) / 100.0, 0.35, 2.3)
        e = max(0.0, F(G(enq, s, 0), 0))
        sig[s] = {'heat': h, 'intent': it, 'enq': e,
                  'traffic': clip(h * cm * clip(e / max(8.0, (tot_e0 if 'tot_e0' in locals() else 30.0)), 0.5, 1.8), 0.2, 3.5),
                  'demand': clip(h * it * cm, 0.2, 3.5),
                  'floor': max(0, I(G(G(disc, 'floor_yuan', {}), s, 0), 0))}
    tot_e = sum(v['enq'] for v in sig.values()) or 1.0
    for s in SEGS: sig[s]['enq_sh'] = (sig[s]['enq'] + 4.0) / (tot_e + 12.0)
    return sig, cm


def pool_estimate(obs, day, s, sig, cm):
    lm = O(G(G(obs, 'discovery', {}), 'last_market', {}))
    prior = clip(430.0 * sig[s]['traffic'] * (sig[s]['enq_sh'] * 3.0) / 3.0, 15.0, 900.0)
    if not lm:
        return prior
    pools = O(G(lm, 'pool', {}))
    last = max(0.0, F(G(pools, s, 0), 0))
    prev = S['sig'].get(day - 1, {}).get('heat', {}).get(s, sig[s]['heat'])
    scale = clip(sig[s]['heat'] / max(0.3, prev), 0.65, 1.55)
    return clip(0.72 * last * scale * cm + 0.28 * prior, 0.0, 1200.0)


def organic_estimate(day):
    vals = []
    for d in range(max(1, day - 5), day):
        t = S['entries'].get(d)
        if t:
            vals.append(max(0, t[0] - t[1]))
    if not vals: return 70.0
    return clip(sum(vals) / len(vals), 5.0, 600.0)


def referral_bonus(day, net_keep):
    ro = sum(n for d, n in S['ref_orders'] if day - d <= 18)
    kt = sum(S['kept_hist'].get(d, 0) for d in range(max(1, day - 24), max(2, day - 6)))
    rate = clip((ro + 1.5) / max(12.0, float(kt)), 0.0, 0.55)
    decay = clip((52.0 - day) / 14.0, 0.0, 1.0)
    return rate * net_keep * 0.75 * decay


def config_value(obs, day, cfg, sig, cm, rival_offer, rival_focus):
    aud, sh, pg, gd, cp = cfg
    s = sig[aud]
    ch = O(G(obs, 'channel', {}))
    pur = O(G(O(G(ch, 'inquiry_purpose', {})), aud, {}))
    samp = max(1.0, F(G(pur, 'sample', 1), 1))
    fq = F(G(pur, 'fit_questions', 0), 0) / samp
    wq = F(G(pur, 'wear_questions', 0), 0) / samp
    sq = F(G(pur, 'style_questions', 0), 0) / samp
    res = O(G(obs, 'research', {}))
    rs = O(G(O(G(res, 'by_segment', {})), aud, {}))
    rsamp = max(1.0, F(G(rs, 'sample', 1), 1))
    wide = F(G(rs, 'wide_foot', 0), 0) / rsamp
    walk = F(G(rs, 'long_walk', 0), 0) / rsamp
    prior_conv = clip(0.145 * s['intent'], 0.035, 0.38)
    conv = predict_conv(cfg, day, prior_conv)
    keep, szf, widf, usef, chgf, accept = predict_fit(cfg, aud, sh, day)
    learn = clip(1.0 - 0.020 * len(S['conv']), 0.18, 1.0)
    pm = {'look': sq, 'fit': fq, 'test': wq}
    conv *= 1.0 + learn * 0.13 * (pm[pg] - 0.34)
    # Product / segment priors, faded out as fitting evidence arrives.
    sp = 0.0
    if sh == 'support':
        sp += 0.055 if aud == 'stand' else (-0.015 if aud == 'office' else -0.035)
        sp += 0.10 * (wide - 0.27) - 0.045 * (walk - 0.30)
    else:
        sp += 0.055 if aud == 'walk' else (0.020 if aud == 'office' else -0.035)
        sp += 0.085 * (walk - 0.30) - 0.06 * (wide - 0.27)
    if rival_focus == sh: sp -= 0.035
    conv *= 1.0 + learn * clip(sp, -0.18, 0.18)
    if gd == 'consult':
        conv *= 1.0 + learn * (0.035 + 0.06 * (fq + szf))
        keep += learn * 0.020 * (fq + szf)
    elif gd == 'chart':
        conv *= 1.0 + learn * 0.025 * fq
        keep += learn * 0.017 * (fq + szf)
    else:
        conv *= 1.0 + learn * 0.035 * sq
    if pg == 'fit': keep += learn * 0.022 * (szf + widf + fq)
    elif pg == 'test': keep += learn * 0.020 * (usef + wq)
    else: conv *= 1.0 + learn * 0.025 * (sq + chgf)
    conv *= 1.0 + learn * (0.0042 * cp - 0.0013 * max(0, rival_offer - cp))
    conv = clip(conv, 0.015, 0.70)
    keep = clip(keep, 0.25, 0.96)
    cp = clip(cp, 0, 299)
    T = avg_tradein(obs, sh, day)
    R = (PRICE[sh] - 100 * cp) * 0.95
    exch_prob = clip(szf * accept * 0.75, 0.0, 0.35)
    base_keep = R - 850.0 - T - 1950.0 * exch_prob
    rb = referral_bonus(day, max(0.0, base_keep))
    net_keep = base_keep + rb
    net_loss = -1950.0 - 0.08 * COST[sh]
    net_order = keep * net_keep + (1.0 - keep) * net_loss
    emp = S.get('emp_net')
    if emp:
        wgt = clip(emp[1] / 620.0, 0.0, 0.58)
        net_order = (1.0 - wgt) * net_order + wgt * clip(emp[0], 1000.0, 26000.0)
    consult_cost = 210.0 if gd == 'consult' else 0.0
    V = conv * net_order - consult_cost
    ne = n_eff(cfg, day)
    bonus = 430.0 * math.sqrt(1.0 / (1.0 + ne / 55.0)) * max(0.25, 1.0 - day / 70.0)
    return {'V': V, 'score': V + bonus, 'conv': conv, 'keep': keep,
            'net_keep': net_keep, 'tradein': T, 'szf': szf, 'accept': accept,
            'ne': ne, 'net_order': net_order}


def rival_demand_estimate(obs, s, day):
    vals = []
    for d in range(max(1, day - 6), day):
        lm = S['lm'].get(d, {})
        if lm:
            p = max(1.0, F(G(G(lm, 'pool', {}), s, 0), 0))
            o = F(G(G(lm, 'other', {}), s, 0), 0)
            vals.append(o / p)
    if not vals: return 0.42
    return clip(sum(vals) / len(vals) * 0.7 + 0.15, 0.08, 0.82)


def optimize_bid(day, s, pool, V_yuan, floor, wallet_yuan, rival_est):
    if V_yuan <= floor + 0.5 or pool <= 0 or wallet_yuan <= floor:
        return 0, 0, 0.0
    maxb = min(140, int(0.98 * V_yuan))
    if maxb < floor + 1: return 0, 0, 0.0
    rd_frac = rival_demand_estimate({}, s, day)
    rival_take = pool * rd_frac
    cand = set()
    for b in (floor + 1, floor + 2, floor + 4, int(0.45 * V_yuan),
              int(0.65 * V_yuan), maxb):
        if b >= floor + 1: cand.add(clip(b, floor + 1, maxb))
    if rival_est:
        for b in (rival_est, rival_est + 1, rival_est - 1):
            if b >= floor + 1: cand.add(clip(b, floor + 1, maxb))
    daily_wallet = wallet_yuan / max(2.0, (43 - day) * 0.32 + 1.0)
    best = (0.0, 0, 0, 0.0)
    for b in sorted(cand):
        margin = V_yuan - b
        if margin <= 0: continue
        frac = clip(1.8 * margin / max(1.0, V_yuan), 0.16, 1.0)
        desired = pool * frac
        avail = pool if (rival_est is None or b > rival_est) else max(0.0, pool - rival_take)
        visits = min(desired, avail)
        cap = int(b * math.ceil(visits * 1.04))
        cap = min(cap, int(wallet_yuan), int(daily_wallet*1.6), 16000)
        if cap < b: continue
        visits = min(visits, cap / float(b))
        gain = visits * (V_yuan - b) * 100.0
        if gain > best[0]: best = (gain, b, cap, visits)
    return best[1], best[2], best[3]


def service_plan(obs, day, val):
    ch = O(G(obs, 'channel', {}))
    total = max(0, I(G(ch, 'permanent_slots', 0), 0) + I(G(ch, 'temp_slots', 0), 0))
    due = max(0, I(G(ch, 'aftercare_due', 0), 0))
    late = bool(G(ch, 'late_handover', False))
    r = O(G(obs, 'recent', {}))
    reasons = O(G(r, 'reasons', {}))
    size_r = max(0, I(G(reasons, 'size', 0), 0))
    all_r = sum(max(0, I(G(reasons, k, 0), 0)) for k in ('size', 'width', 'use', 'change'))
    p_size = clip((size_r + 2.0) / (all_r + 8.0), 0.05, 0.65)
    exch = max(0, I(G(r, 'exchanges', 0), 0))
    p_accept = clip((exch + 1.0) / (size_r + 2.0), 0.08, 0.95)
    pred = due * clip(val['szf'] * val['accept'], 0.02, 0.65) * 0.85
    pred += due * p_size * p_accept * 0.15
    if total <= 0:
        pct = 50
    else:
        pct = int(math.ceil(100.0 * (pred * (1.10 if late else 1.28) + (0.3 if late else 1.0)) / total))
        if not late: pct = max(pct, 18)
        pct = int(clip(pct, 3, 100))
    service = 'exchange' if pred >= 0.4 or due > 0 else 'refund'
    return service, pct, pred, total


def agency_plan(obs, day, val, pred_exch, total):
    ta = O(G(O(G(obs, 'channel', {})), 'tomorrow_agency', {}))
    pool = max(0, I(G(ta, 'pool_slots', 0), 0))
    mn = max(0, I(G(ta, 'min_yuan_per_slot', 0), 0))
    if pool <= 0: return 0, 0
    perm = max(0, I(G(O(G(obs, 'channel', {})), 'permanent_slots', 0), 0))
    # Recent service receipts are summarized in the opening receipt.
    rr = O(G(obs, 'recent', {}))
    ss = O(G(rr, 'service_slots', {}))
    consult = max(0, I(G(ss, 'consult_slots', 0), 0))
    checkout = max(0, I(G(ss, 'checkout_slots', 0), 0))
    unused = max(0, I(G(ss, 'unused_slots', 0), 0))
    need = pred_exch * 0.9 + consult + checkout - perm * 0.78 - unused * 0.6
    need = int(clip(need * 1.45, 0, pool))
    if need <= 0: return 0, 0
    slot_val = clip(0.42 * val['net_keep'] / 100.0 + 0.25 * val['V'] / 100.0 + 35.0, 25.0, 145.0)
    maxb = int(0.68 * slot_val)
    if maxb <= mn: return 0, 0
    est = S['rival_agency']
    b = mn + 3
    if est is not None and est + 5 <= maxb: b = est + 5
    if S['agency_last']:
        aw = S['agency_last']
        own = I(G(aw, 'own', 0), 0)
        req = I(G(aw, 'requested', 0), 0)
        last_b = I(O(S['acts'].get(I(G(aw, 'turn', day - 1), day - 1), {})).get('agency_bid_yuan', 0), 0)
        if own >= req and last_b > mn: b = max(mn + 1, last_b - 1)
        elif own < req and last_b > 0: b = min(maxb, last_b + 3)
    b = int(clip(b, mn + 1, maxb))
    return need, b


def restock_plan(obs, day, cfg, sig, cm):
    sea = O(G(obs, 'season', {}))
    supply = O(G(obs, 'supply', {}))
    stock = O(G(obs, 'stock', {}))
    if day > 39: return None
    orders = []
    for d in range(max(1, day - 7), day):
        t = S['entries'].get(d)
        if t: orders.append(max(t[2], S['outbound'].get(d, 0)))
    daily = clip(sum(orders) / max(1, len(orders)), 3.0, 400.0) if orders else 25.0
    ctx = S.get('clear') or clearance_context(obs, day)
    if ctx['supply'] > max(40.0, ctx['future_sales'] * 1.02) and day > 5:
        return None
    horizon = max(3, min(12, 50 - day))
    demand_mult = clip(cm * (0.6 + 0.4 * sig[cfg[0]]['demand']), 0.5, 2.0)
    tot = {sh: 0.0 for sh in SHOES}
    for sh in SHOES:
        for sz in range(36, 44):
            tot[sh] += max(0, S['demand'].get((sh, sz), 0)) + 1.0
    alltot = tot['flex'] + tot['support']
    cp = cfg[4]
    best = None
    for sh in SHOES:
        shoe_share = clip(tot[sh] / max(1.0, alltot), 0.12, 0.88)
        denom = sum(max(0, S['demand'].get((sh, z), 0)) +
                    (1.0 + 1.8 * max(0.0, 1.0 - abs(z - 39.5) / 3.5)) for z in range(36, 44))
        for sz in range(36, 44):
            av = max(0, SG(supply, sh, sz, 0))
            if av <= 0: continue
            cnt = max(0, S['demand'].get((sh, sz), 0))
            pri = 1.0 + 1.8 * max(0.0, 1.0 - abs(sz - 39.5) / 3.5)
            size_share = clip((cnt + pri) / max(1.0, denom), 0.02, 0.55)
            ex_cnt = max(0, S['exdemand'].get((sh, sz), 0))
            ex_total = sum(max(0, S['exdemand'].get((sh, z), 0)) for z in range(36, 44))
            ex_share = clip((ex_cnt + 1.0) / (ex_total + 8.0), 0.02, 0.5)
            comm = SG(G(sea, 'committed_regular', {}), sh, sz, 0)
            fut = comm * future_fraction(day, horizon)
            eff = max(0, SG(stock, sh, sz, 0)) + fut + S['inflight'].get((sh, sz), 0)
            exp_dem = daily * horizon * demand_mult * shoe_share * size_share
            exp_dem += daily * horizon * 0.10 * ex_share
            shortfall = max(0.0, exp_dem - eff * 0.86)
            qty = int(min(av, 36.0, shortfall * 0.72))
            if qty < 1: continue
            C = COST[sh]
            T = marginal_tradein(obs, sh, sz, day)
            R = (PRICE[sh] - 100 * cp) * 0.95
            gain = R - 850.0 - C - 450.0
            loss = C - T
            p = clip((shortfall + 0.30 * qty) / max(1.0, qty), 0.0, 0.95)
            per = p * (gain + loss) - loss - 650.0
            score = per * qty
            if score > 15000.0 and (best is None or score > best[0]):
                best = (score, sh, sz, qty, per)
    return best


def decide(observation):
    obs = O(observation)
    day = I(G(obs, 'day', G(obs, 'round', 1)), 1)
    ingest(obs, day)
    S['clear'] = clearance_context(obs, day)
    S['emp_net'] = empirical_net_order(day)
    sig, cm = demand_signals(obs, day)
    disc = O(G(obs, 'discovery', {}))
    mkt = O(G(obs, 'market', {}))
    rival_offer = max(0, I(G(mkt, 'rival_offer_yuan', 0), 0))
    rival_focus = G(mkt, 'rival_focus', '')
    wallet_yuan = max(0, I(G(disc, 'wallet_fen', 0), 0) // 100)
    coupons = {0, 10}
    coupons.add(int(clip(rival_offer // 2, 0, 45)))
    coupons.add(int(clip(rival_offer, 0, 45)))
    coupons = sorted(c for c in coupons if 0 <= c <= 299)
    best_by_aud = {}
    for aud in SEGS:
        bb = None
        for sh in SHOES:
            for pg in PAGES:
                for gd in GUIDES:
                    for cp in coupons:
                        cfg = (aud, sh, pg, gd, cp)
                        val = config_value(obs, day, cfg, sig, cm, rival_offer, rival_focus)
                        if bb is None or val['score'] > bb[0]['score']:
                            bb = (val, cfg)
        best_by_aud[aud] = bb
    organic = organic_estimate(day)
    avg_traffic = sum(sig[s]['traffic'] for s in SEGS) / 3.0
    choice = None
    for aud, bb in best_by_aud.items():
        val, cfg = bb
        pool = pool_estimate(obs, day, aud, sig, cm)
        V_yuan = val['V'] / 100.0
        floor = sig[aud]['floor']
        rival_est = S['rival_visit'].get(aud)
        b, cap, visits = optimize_bid(day, aud, pool, V_yuan, floor, wallet_yuan, rival_est)
        organic_s = organic * clip(sig[aud]['traffic'] / max(0.2, avg_traffic), 0.35, 2.0) / 3.0
        score = (organic_s + visits) * val['V'] - visits * b * 100.0
        # A modest audience exploration bonus early in the season.
        na = sum(1 for x in S['conv'] if x['cfg'][0] == aud)
        score += 1800.0 * math.sqrt(1.0 / (1.0 + na)) * max(0.0, 1.0 - day / 55.0)
        rec = {'score': score, 'cfg': cfg, 'val': val, 'bid': b, 'cap': cap,
               'visits': visits, 'pool': pool}
        if choice is None or rec['score'] > choice['score']: choice = rec
    cfg = choice['cfg']
    val = choice['val']
    action = {
        'audience': cfg[0], 'shoe': cfg[1], 'page': cfg[2], 'guide': cfg[3],
        'coupon_yuan': int(cfg[4]),
    }
    service, pct, pred_exch, total = service_plan(obs, day, val)
    action['service'] = service
    action['exchange_reserve_pct'] = int(pct)
    if choice['bid'] > 0 and choice['cap'] >= choice['bid']:
        action['visit_bid_yuan'] = int(choice['bid'])
        action['visit_cap_yuan'] = int(choice['cap'])
    need, abid = agency_plan(obs, day, val, pred_exch, total)
    if need > 0 and abid > 0:
        action['agency_slots'] = int(need)
        action['agency_bid_yuan'] = int(abid)
    rp = restock_plan(obs, day, cfg, sig, cm)
    if rp:
        _, sh, sz, qty, _ = rp
        action['restock'] = {'shoe': sh, 'size': int(sz), 'pairs': int(qty)}
        S['restock_at'][day + 3] += qty
        S['inflight'][(sh, sz)] += qty * 0.72
    # Research costs little relative to a season of orders; refresh estimates.
    busy = bool(G(obs, 'research_busy', False))
    rep = O(G(obs, 'research', {}))
    fd = I(G(rep, 'field_day', 0), 0)
    if not busy and (day == 1 or (day in (16, 27) and fd < day - 10 and day < 30)):
        action['research'] = True
    # Final safety checks on all published validation constraints.
    for k in ('coupon_yuan', 'exchange_reserve_pct', 'visit_bid_yuan',
              'visit_cap_yuan', 'agency_slots', 'agency_bid_yuan'):
        if k in action: action[k] = max(0, int(action[k]))
    action['coupon_yuan'] = min(299, action['coupon_yuan'])
    action['exchange_reserve_pct'] = min(100, action['exchange_reserve_pct'])
    if action.get('visit_bid_yuan', 0) < sig[cfg[0]]['floor'] + 1:
        action.pop('visit_bid_yuan', None); action.pop('visit_cap_yuan', None)
    S['acts'][day] = dict(action)
    return action
