# -*- coding: utf-8 -*-
"""Adaptive six-week store operating policy (standard library only)."""
import math

COST = [390, 335, 65, 43]
RUSH_FEN = [43680, 37520, 7280, 4816]
REG_FEN = [39000, 33500, 6500, 4300]
DEF = [699, 599, 129, 89]
MINP = [440, 390, 95, 70]
MAXP = [1400, 1200, 300, 200]
ARMS = [0, 500, 1200, 2500, 5000, 10000, 18000, 32000]

S = {
    'last': None,
    'hist': [],
    'demand_ema': None,
    'order_ema': None,
    'visits_ema': None,
    'avg_margin': 160.0,
    'refund_ema': 0.06,
    'price_samples': [],
    'price_arms': {},
    'media_samples': [],
    'media_arms': {},
    'no_content_block': -1,
    'k_media': None,
    'arrival_rate': 0.65,
    'live_value': None,
    'content_value': None,
    'seed': 0,
    'demand_scale': 1.0,
    'res_conv': 0.35,
}


def clamp(x, a, b):
    if x < a: return a
    if x > b: return b
    return x


def vec(x, n=4, default=0):
    if not isinstance(x, (list, tuple)) or len(x) < n:
        return [default] * n
    out = []
    for i in range(n):
        v = x[i]
        try:
            v = float(v)
            if not math.isfinite(v): v = default
        except Exception:
            v = default
        out.append(v)
    return out


def median(vals):
    a = sorted([x for x in vals if x is not None and math.isfinite(x)])
    if not a: return 0.0
    n = len(a)
    return a[n // 2] if n % 2 else 0.5 * (a[n // 2 - 1] + a[n // 2])


def mean(vals):
    a = [x for x in vals if x is not None and math.isfinite(x)]
    return sum(a) / len(a) if a else 0.0


def _settlement_lag(o):
    try: v = float(o.get('settlement_days') or 5)
    except Exception: v = 5.0
    text = str(o.get('announcement') or '')
    # A delivered contract amendment may mention a new settlement delay.
    import re
    nums = [float(x) for x in re.findall(r'\d+(?:\.\d+)?', text)]
    rel = [x for x in nums if 0 <= x <= 20]
    if rel: v = (v + rel[-1]) / 2.0
    return clamp(v + 3.0, 3.0, 20.0)


def wk(d):
    return (int(d) - 1) // 7


def weekend(d):
    return ((int(d) - 1) % 7) >= 5


def get_date_obj(o, key):
    x = o.get(key) or {}
    r = {}
    if isinstance(x, dict):
        for k, v in x.items():
            try: r[int(k)] = v
            except Exception: pass
    return r


def peer_ref(o):
    peers = o.get('peer_prices') or []
    out = []
    for i in range(4):
        col = []
        for p in peers:
            if isinstance(p, (list, tuple)) and len(p) == 4:
                try:
                    v = float(p[i])
                    if 0 < v < 100000: col.append(v)
                except Exception: pass
        r = median(col) if col else DEF[i]
        out.append(clamp(r, COST[i] + 45, DEF[i] * 1.6))
    return out


def caps_today(o):
    caps = get_date_obj(o, 'announced_prices').get(int(o.get('round', 1)))
    if isinstance(caps, (list, tuple)) and len(caps) == 4:
        return [int(max(1, float(caps[i]))) for i in range(4)]
    return None


def effective_prices(o, prices):
    p = [max(1, int(round(x))) for x in vec(prices, 4, 1)]
    c = caps_today(o)
    return [min(p[i], c[i]) for i in range(4)] if c else p


def unit_margins(p, bundle):
    # net contribution per order: price - purchase cost - 3% fee - 16 shipping
    m = [p[0] - COST[0] - 0.03 * p[0] - 16,
         p[1] - COST[1] - 0.03 * p[1] - 16,
         p[2] - COST[2] - 0.03 * p[2] - 16,
         p[3] - COST[3] - 0.03 * p[3] - 16]
    if bundle:
        m[0] += p[3] - COST[3] - 0.03 * p[3]
    return m


def _learn(o):
    r = o.get('receipt') or {}
    last = S['last']
    if not last or not isinstance(r, dict) or not r.get('day'):
        return
    if int(r.get('day', -1)) != last['d']:
        return
    act, ctx = last['act'], last['ctx']
    p = effective_prices(ctx['obs'], act.get('prices', DEF))
    bundle = bool(act.get('bundle', True))
    m = unit_margins(p, bundle)
    orders = vec(r.get('orders'), 4)
    refunds = vec(r.get('refund_orders'), 4)
    entry_v = vec(r.get('entry_visits'), 3)
    entry_o = vec(r.get('entry_orders'), 3)
    dis = vec(r.get('dispatched'), 4)
    gross_margin = sum(m[i] * orders[i] for i in range(4))
    avg_margin = gross_margin / max(1.0, sum(orders))
    if avg_margin > 0:
        S['avg_margin'] = 0.65 * S['avg_margin'] + 0.35 * clamp(avg_margin, 20, 1000)
    rr = sum(refunds) / max(1.0, sum(orders))
    S['refund_ema'] = 0.75 * S['refund_ema'] + 0.25 * clamp(rr, 0, 0.5)

    # Actual product shipments are the best demand signal.
    if sum(dis) <= 0:
        dis = [orders[0], orders[1], orders[2], orders[3] + (orders[0] if bundle else 0)]
    if S['demand_ema'] is None:
        S['demand_ema'] = [max(1.0, x) for x in dis]
    else:
        S['demand_ema'] = [0.55 * S['demand_ema'][i] + 0.45 * max(0.0, dis[i]) for i in range(4)]
    if S['order_ema'] is None:
        S['order_ema'] = [max(0.0, x) for x in orders]
    else:
        S['order_ema'] = [0.55 * S['order_ema'][i] + 0.45 * max(0.0, orders[i]) for i in range(4)]
    visits = float(r.get('visits') or sum(entry_v))
    S['visits_ema'] = visits if S['visits_ema'] is None else 0.6 * S['visits_ema'] + 0.4 * visits
    # Adaptive operating scale: persistent low traffic is a structurally weak market.
    if last['d'] >= 8:
        scale = clamp(sum(orders) / 85.0, 0.25, 1.35)
        S['demand_scale'] = 0.82 * S.get('demand_scale', 1.0) + 0.18 * scale

    ref = ctx['ref']
    mix = [S['order_ema'][i] + 1.0 for i in range(4)]
    ratio = sum(p[i] / ref[i] * mix[i] for i in range(4)) / sum(mix)
    shelf_v = max(1.0, entry_v[0])
    shelf_conv = clamp(entry_o[0] / shelf_v, 0.0001, 0.99)
    all_conv = clamp(sum(entry_o) / max(1.0, sum(entry_v)), 0.0001, 0.99)
    shelf_profit_per_visit = gross_margin * (entry_o[0] / max(1.0, sum(entry_o))) / shelf_v
    ps = {'d': last['d'], 'm': ratio, 'conv': shelf_conv, 'allconv': all_conv,
          'mpv': shelf_profit_per_visit, 'w': shelf_v, 'weekend': weekend(last['d']),
          'live': float(r.get('live_hours') or 0), 'media': act.get('media', 0)}
    S['price_samples'].append(ps)
    key = int(round(ratio / 0.04))
    old = S['price_arms'].get(key)
    S['price_arms'][key] = shelf_profit_per_visit if old is None else 0.65 * old + 0.35 * shelf_profit_per_visit

    q = max(10.0, float(ctx['q']))
    media = int(act.get('media') or 0)
    eff_x = media * 100.0 / q
    cflag = bool(act.get('content', False))
    ms = {'d': last['d'], 'media': media, 'x': eff_x, 'v2': entry_v[2], 'o2': entry_o[2],
          'content': cflag, 'shelf_v': shelf_v, 'margin': S['avg_margin'],
          'arm': int(round(media * q / 100.0))}
    S['media_samples'].append(ms)
    if media > 0:
        zz = [z for z in S['media_samples'] if z['media'] <= 0]
        if zz:
            vr = median([z['v2'] / max(1.0, z['shelf_v']) for z in zz])
            orr = median([z['o2'] / max(1.0, z['shelf_v']) for z in zz])
        else:
            vr = 0.0; orr = 0.0
        lift_o = max(0.0, entry_o[2] - orr * shelf_v)
        lift_v = max(0.0, entry_v[2] - vr * shelf_v)
        payoff = S['avg_margin'] * lift_o - media
        jj = min(range(len(ARMS)), key=lambda z: abs(ARMS[z] - ms['arm']))
        val, n = S['media_arms'].get(jj, (0.0, 0))
        S['media_arms'][jj] = (val + payoff, n + 1)
    if float(r.get('content_hours') or 0) <= 0 and cflag:
        S['no_content_block'] = wk(last['d'])
    lh = float(r.get('live_hours') or 0)
    ch = float(r.get('content_hours') or 0)
    if lh > 0:
        v = S['avg_margin'] * entry_o[1] / lh
        S['live_value'] = v if S['live_value'] is None else 0.7 * S['live_value'] + 0.3 * v
    if ch > 0:
        v = S['avg_margin'] * entry_o[2] / ch
        S['content_value'] = v if S['content_value'] is None else 0.7 * S['content_value'] + 0.3 * v
    arr = float(r.get('reservation_arrivals') or 0)
    obs_res = get_date_obj(ctx['obs'], 'reservations')
    reg = float(obs_res.get(last['d']) or sum(obs_res.values()) / max(1, len(obs_res) or 1))
    if reg > 0:
        S['arrival_rate'] = 0.8 * S.get('arrival_rate', 0.65) + 0.2 * clamp(arr / reg, 0.05, 1.0)
    est = float(r.get('reservation_orders_estimate') or 0)
    if arr > 0:
        S['res_conv'] = 0.75 * S.get('res_conv', 0.35) + 0.25 * clamp(est / arr, 0.02, 0.95)
    S['hist'].append({'day': last['d'], 'receipt': r, 'act': act, 'ctx': ctx})
    if len(S['hist']) > 20: S['hist'].pop(0)


def _elasticity():
    # Demand has two price-sensitive channels: visits and conversion.
    pts = {}
    for s in S['price_samples'][-30:]:
        k = int(round(s['m'] / 0.04))
        if k not in pts: pts[k] = []
        dayfac = 1.30 if s.get('weekend') else 1.0
        pts[k].append((math.log(max(0.0001, s['m'])),
                       math.log(max(1.0, s['w'] / dayfac)),
                       math.log(max(0.0001, s['conv']))))
    xs, yv, yc, ws = [], [], [], []
    for k, rows in pts.items():
        n = len(rows)
        xs.append(sum(r[0] for r in rows) / n)
        yv.append(sum(r[1] for r in rows) / n)
        yc.append(sum(r[2] for r in rows) / n)
        ws.append(float(n))
    if len(xs) < 3 or max(xs) - min(xs) < 0.07:
        return 2.2
    tw = sum(ws); mx = sum(x * w for x, w in zip(xs, ws)) / tw
    var = sum(w * (x - mx) ** 2 for x, w in zip(xs, ws)) / tw
    def slope(ys):
        my = sum(y * w for y, w in zip(ys, ws)) / tw
        cov = sum(w * (x - mx) * (y - my) for x, y, w in zip(xs, ys, ws)) / tw
        return -cov / (var + 0.012)
    ev, ec = slope(yv), slope(yc)
    # Shrink noisy channel estimates toward a modest prior.
    e = (0.3 + ev + ec) / 1.6
    return clamp(e, 0.9, 5.0)


def _price_plan(o, d):
    ref = peer_ref(o)
    cur = vec(o.get('prices'), 4, 0)
    cap = caps_today(o)
    cur_eff = [min(cur[i], cap[i]) if cap else cur[i] for i in range(4)]
    mix = [x + 1.0 for x in (S['order_ema'] or [25, 22, 30, 40])]
    cur_ratio = sum(cur_eff[i] / ref[i] * mix[i] for i in range(4)) / sum(mix)
    e = _elasticity()
    conv_obs = mean([s['conv'] for s in S['price_samples'][-6:]]) or 0.12
    c0 = conv_obs * (cur_ratio ** e)
    grid = [0.76 + 0.02 * j for j in range(31)]
    best, best_score = cur_ratio, -1e18
    emp_best = None
    if len(S['price_arms']) >= 3:
        emp_best = max(S['price_arms'].items(), key=lambda kv: kv[1])[0] * 0.04
    for m in grid:
        p = [clamp(ref[i] * m, MINP[i], MAXP[i]) for i in range(4)]
        mv = unit_margins(p, True)
        weighted = sum(mix[i] * mv[i] for i in range(4)) / sum(mix)
        score = c0 * (m ** (-e)) * weighted
        if emp_best is not None:
            score *= (1.0 - 0.06 * abs(m - emp_best))
        # softly prefer observed profitable price bands
        kk = int(round(m / 0.04))
        if kk in S['price_arms']:
            score *= 1.0 + 0.025 * clamp(S['price_arms'][kk] / 30.0, -0.25, 1.0)
        if score > best_score:
            best_score, best = score, m
    if d <= 12:
        schedule = [1.00, 0.94, 1.06, 0.88, 1.00, 1.12, 0.94, 1.06,
                    0.88, 1.00, 1.12, 0.96]
        target = schedule[(d - 1 + S['seed']) % len(schedule)]
        if d > 6:
            target = 0.6 * target + 0.4 * best
    else:
        target = 0.62 * cur_ratio + 0.38 * best
        if d % 5 == 0:
            target *= 1.0 + (0.025 if (d // 5 + S['seed']) % 2 else -0.025)
    target = clamp(target, 0.90, 1.52)
    p = [int(round(clamp(ref[i] * target, MINP[i], MAXP[i]))) for i in range(4)]
    # Inventory pressure: raise price on persistent sell-outs, trim excess stock.
    dem = S['demand_ema']
    stock = vec(o.get('stock'), 4)
    recent = S['hist'][-4:]
    if dem:
        for i in range(4):
            sell = sum(1 for h in recent if vec(h['receipt'].get('session_sellout', [False]*4), 4, 0)[i])
            if sell >= 2 and stock[i] < 2.5 * dem[i]:
                p[i] = int(round(p[i] * 1.035))
            elif stock[i] > 8 * max(1.0, dem[i]) and d > 20:
                p[i] = int(round(p[i] * 0.985))
            p[i] = int(clamp(p[i], MINP[i], MAXP[i]))
    return p


def _media_arm(o, d):
    q = max(10.0, float(o.get('media_quote_index') or 100))
    early = [1, 2, 4, 0, 3, 5, 1, 4, 2, 6, 0, 3]
    if d <= len(early):
        idx = early[(d - 1 + S['seed']) % len(early)]
        idx = min(idx, 5)
        return ARMS[idx], q
    samples = S['media_samples'][-30:]
    # Normalized zero-promotion/content baseline from recent observed days.
    zeros = [s for s in samples if s['media'] <= 0]
    if zeros:
        vr = median([s['v2'] / max(1.0, s['shelf_v']) for s in zeros])
        orr = median([s['o2'] / max(1.0, s['shelf_v']) for s in zeros])
    else:
        vr = 0.0
        orr = 0.0
    kvals, convs = [], []
    for s in samples:
        if s['media'] <= 0: continue
        lift_v = max(0.0, s['v2'] - vr * s['shelf_v'])
        if s['x'] > 0:
            kvals.append(lift_v / math.sqrt(s['x']))
        if s['v2'] > 0: convs.append(s['o2'] / s['v2'])
    K = median(kvals) if kvals else 0.0
    conv = clamp(mean(convs) or 0.10, 0.01, 0.6)
    margin = clamp(S['avg_margin'], 20.0, 1000.0)
    opt = (0.5 * margin * conv * K) ** 2 * (100.0 / q)
    # Empirical arm values: each receipt contributes exactly once.
    scores = []
    for j in range(len(ARMS)):
        val, n = S['media_arms'].get(j, (0.0, 0))
        # shrinkage toward zero: one profitable noisy observation is not enough
        scores.append(val / (n + 1.0))
    jbest = max(range(1, len(ARMS)), key=lambda j: scores[j])
    total = sum(v for v, n in S['media_arms'].values())
    count = sum(n for v, n in S['media_arms'].values())
    if scores[jbest] <= 0 or (count >= 5 and total <= 0):
        return 0, q
    # The fitted sqrt response may justify stepping up one arm at most.
    jopt = min(range(len(ARMS)), key=lambda j: abs(ARMS[j] - opt))
    if K > 1.0 and jopt > jbest and scores[jopt] >= 0:
        jbest += 1
    if (d + S['seed']) % 9 == 0 and jbest > 0:
        jbest -= 1
    arm = ARMS[jbest] * 100.0 / q
    return int(clamp(round(arm), 0, 50000)), q


def _crew_plan(o, d):
    sessions = [int(x) for x in (o.get('sessions') or []) if isinstance(x, (int, float))]
    today_session = d in sessions
    crew = float(o.get('crew_hours') or 0)
    prep = float(o.get('prepared_hours') or 0)
    we = wk(d)
    week_end = (we + 1) * 7
    future = [s for s in sessions if d <= s <= week_end]
    reserve_hours = 5.0 * len([s for s in future if s > d])
    # More live sessions when live entry is valuable relative to content entry.
    max_sessions = 4
    if S['live_value'] is not None and (S['content_value'] is None or S['live_value'] > 1.25 * S['content_value']):
        max_sessions = 5
    if prep >= 8: max_sessions = 5
    live = today_session
    if not live:
        slack = crew - reserve_hours
        good_day = weekend(d) or float(o.get('weekend_outlook') or 1) > 1.2
        interest = get_date_obj(o, 'reservation_interest').get(d, [0, 0, 0, 0])
        good_day = good_day or sum(float(x) for x in vec(interest, 4)) > 20
        if slack >= 5 and (good_day or prep >= 5) and prep >= 2:
            live = True
    # Content uses up to 3 hours after live; avoid paying for a zero-hour commission.
    content = False
    if d < 42 and crew >= 3:
        needed = (5.0 if live else 0.0) + 3.0
        if crew >= reserve_hours + needed - 2.0 or crew >= needed + 2.0:
            content = True
    return live, content, sessions, max_sessions


def _announce_plan(o, d, sessions, max_sessions):
    caps = get_date_obj(o, 'announced_prices')
    interest = get_date_obj(o, 'reservation_interest')
    regs = get_date_obj(o, 'reservations')
    peer_cnt = {}
    for row in (o.get('peer_sessions') or []):
        if isinstance(row, (list, tuple)):
            for x in row:
                try:
                    k = int(x)
                    if k >= d: peer_cnt[k] = peer_cnt.get(k, 0) + 1
                except Exception: pass
    week_count = {}
    for s in sessions:
        if s >= d: week_count[wk(s)] = week_count.get(wk(s), 0) + 1
    outlook = clamp(float(o.get('weekend_outlook') or 1), 0.5, 2.5)
    existing = set(sessions) | set(caps) | set(interest) | set(regs)
    best, score_best = 0, -1e18
    for t in range(d + 2, min(43, d + 15)):
        if t in existing: continue
        w = wk(t)
        if week_count.get(w, 0) >= max_sessions: continue
        lead = t - d
        sc = (outlook if weekend(t) else 1.0) * (1.0 + 0.055 * min(lead, 10))
        sc /= (1.0 + 0.30 * peer_cnt.get(t, 0))
        sc -= 0.035 * abs(lead - 7)
        sc -= 0.06 * week_count.get(w, 0)
        if any(abs(t - s) == 1 for s in sessions): sc *= 0.94
        # Sessions very late in the operating period have less compounding value.
        if t > 38: sc *= 0.85
        if sc > score_best:
            best, score_best = t, sc
    return int(best)


def _demand_forecast(o, d, bundle):
    base = S['demand_ema'] or [45.0, 40.0, 55.0, 75.0]
    base = [max(2.0, x) for x in base]
    lead = int(clamp(float(o.get('lead_days') or 3), 1, 7))
    horizon = int(clamp(lead + 3, 3, max(2, 43 - d)))
    outlook = clamp(float(o.get('weekend_outlook') or 1), 0.5, 2.5)
    growth = 1.018
    mult = []
    for k in range(horizon):
        mult.append((outlook if weekend(d + k) else 1.0) * (growth ** k))
    interest = get_date_obj(o, 'reservation_interest')
    regs = get_date_obj(o, 'reservations')
    typical = [0.30, 0.25, 0.25, 0.20]
    extra = [0.0] * 4
    for t in range(d, min(d + horizon, 43)):
        v = interest.get(t)
        if isinstance(v, (list, tuple)) and len(v) == 4:
            q = vec(v, 4)
        else:
            g = float(regs.get(t) or 0)
            q = [g * x for x in typical]
        # An arriving group has a moderate probability of forming its intended order.
        f = S.get('res_conv', 0.35) * S.get('arrival_rate', 0.65)
        extra[0] += q[0] * f
        extra[1] += q[1] * f
        extra[2] += q[2] * f
        extra[3] += (q[3] + (q[0] if bundle else 0)) * f
    cum = [base[i] * sum(mult) + extra[i] for i in range(4)]
    return base, cum, mult, lead, horizon


def _plan_purchase(o, d, budget_fen, bundle):
    buy = [0, 0, 0, 0]
    rush = [0, 0, 0, 0]
    if budget_fen <= 0: return buy, rush, 0
    sup = [int(max(0, x)) for x in vec(o.get('supplier'), 4)]
    exp = [int(max(0, x)) for x in vec(o.get('expedited'), 4)]
    stock = [max(0.0, x) for x in vec(o.get('stock'), 4)]
    rows = o.get('inbound') or []
    inbound = [vec(row, 4) for row in rows[:7]]
    while len(inbound) < 7: inbound.append([0, 0, 0, 0])
    base, cum, mult, lead, horizon = _demand_forecast(o, d, bundle)
    if d + lead > 42: return buy, rush, 0
    tail = clamp((42 - (d + lead) + 3) / 5.0, 0.15, 1.0)
    if d >= 36: tail *= 0.75
    existing = [stock[i] + sum(inbound[k][i] for k in range(min(7, horizon - 1))) for i in range(4)]
    target = [max(0.0, cum[i] + 3.5 * base[i] - existing[i]) * tail for i in range(4)]
    if bundle: target[3] *= 1.12
    # Expedited delivery protects the short interval before a regular arrival.
    rlead = 2 if d % 2 == 0 else 3
    if rlead < lead and d + rlead <= 42:
        pre_h = min(rlead + 1, horizon)
        pre_supply = [stock[i] + sum(inbound[k][i] for k in range(min(7, pre_h - 1))) for i in range(4)]
        pre_demand = [base[i] * sum(mult[:pre_h]) for i in range(4)]
        for i in range(4):
            gap = max(0.0, pre_demand[i] + 0.55 * base[i] - pre_supply[i])
            rush[i] = int(min(exp[i], gap * tail))
            target[i] = max(0.0, target[i] - rush[i])
    reg_cap = [max(0, sup[i] - rush[i]) for i in range(4)]
    qreg = [int(min(reg_cap[i], math.ceil(target[i]))) for i in range(4)]
    # Shortage severity and contribution per yuan of working capital set priority.
    p = vec(o.get('prices'), 4, 0)
    c = caps_today(o)
    eff = [min(p[i], c[i]) if c else p[i] for i in range(4)]
    mv = unit_margins(eff, bundle)
    score = [(mv[i] / COST[i]) * (1.0 + 2.0 * clamp(target[i] / max(1.0, cum[i]), 0, 1))
             + 3.0 * clamp((1.5 * base[i] - stock[i]) / max(1.0, base[i]), 0, 1) for i in range(4)]
    # Fill rush first (urgent), then regular requests in several passes.
    remaining = budget_fen
    for phase in (0, 1):
        cand = []
        for i in range(4):
            q = rush[i] if phase == 0 else qreg[i]
            if q > 0:
                cost = RUSH_FEN[i] if phase == 0 else REG_FEN[i]
                cand.append([i, q, cost, score[i] + (0.8 if phase == 0 else 0.0)])
        while cand and remaining > 0:
            cand.sort(key=lambda x: -x[3])
            progress = False
            for c0 in cand:
                i, q, cost, _ = c0
                if q <= 0 or remaining < cost: continue
                step = min(q, max(1, (q + 7) // 8), int(remaining // cost))
                if step <= 0: continue
                if phase == 0: rush[i] += 0  # already recorded; scale down below if needed
                c0[1] -= step
                remaining -= step * cost
                if phase == 0: buy[i] += 0
                else: buy[i] += step
                progress = True
            if not progress: break
        if phase == 0:
            # Compute actually funded rush quantities (candidate residue is unfunded).
            for c0 in cand:
                i, left, _, _ = c0
                rush[i] = max(0, rush[i] - left)
    # Cash cost is deliberately computed from full requested quantities.
    cost_fen = sum(buy[i] * REG_FEN[i] + rush[i] * RUSH_FEN[i] for i in range(4))
    return buy, rush, cost_fen


def _bundle_plan(o, d):
    interest = get_date_obj(o, 'reservation_interest').get(d, [0, 0, 0, 0])
    q = vec(interest, 4)
    orders = S['order_ema'] or [25.0, 20.0, 30.0, 40.0]
    fam = orders[0] + S['arrival_rate'] * q[0]
    lamp_orders = orders[3] + S['arrival_rate'] * q[3]
    lamp = float(vec(o.get('stock'), 4)[3])
    return lamp >= 1.05 * fam + 0.75 * lamp_orders


def decide(observation):
    try:
        o = observation if isinstance(observation, dict) else {}
        _learn(o)
        d = int(o.get('round') or 1)
        if S['seed'] == 0:
            pp = o.get('peer_prices') or []
            S['seed'] = (sum(int(float(row[0])) for row in pp if isinstance(row, (list, tuple)) and row) + d) % 5
        cash = int(o.get('cash_fen') or 0)
        payouts = [max(0.0, float(x)) for x in vec(o.get('payouts_fen'), 13, 0)]
        # Keep a small fixed-fee cushion; payouts arriving in the next two days relax it.
        buffer = max(0.0, 2200000.0 - sum(payouts[:3]))
        liquid = max(0, int(cash - buffer))
        live, content, sessions, max_sessions = _crew_plan(o, d)
        bundle = _bundle_plan(o, d)
        prices = _price_plan(o, d)
        media, q = _media_arm(o, d)
        if d >= 14 and S.get('demand_scale', 1.0) < 0.65:
            media = int(media * clamp(S.get('demand_scale', 1.0) / 0.65, 0.0, 1.0))
        media = int(min(media, max(0, liquid // 100 // 5))) if liquid < 5000000 else media
        # Preliminary purchase plan gives inventory first claim on working capital.
        desired_promo = media * 100 + (80000 if content else 0)
        promo_cap = min(desired_promo, int(liquid * 0.30))
        buy_budget = max(0, liquid - promo_cap)
        buy, rush, buy_cost = _plan_purchase(o, d, buy_budget, bundle)
        left = liquid - buy_cost
        if left < desired_promo:
            if left >= (80000 if content else 0):
                media = (left - (80000 if content else 0)) // 100
            else:
                media = 0
                content = False
        # Never let a promotion commission consume cash needed by fixed obligations.
        if cash < desired_promo + buy_cost + buffer:
            scale = max(0, cash - buffer - buy_cost)
            media = min(media, scale // 100)
            if scale < 80000: content = False
        if cash <= 0:
            buy, rush, media, content = [0,0,0,0], [0,0,0,0], 0, False
        # Content is worth little if the crew cannot actually use hours; media may still work.
        if content and float(o.get('crew_hours') or 0) < 3 + (5 if live else 0):
            if float(o.get('prepared_hours') or 0) < 3:
                media = min(media, 1200)
        announce = _announce_plan(o, d, sessions, max_sessions)
        act = {
            'prices': [int(clamp(x, 1, 9007199254740991)) for x in prices],
            'buy': [int(max(0, x)) for x in buy],
            'rush': [int(max(0, x)) for x in rush],
            'reserve': [0, 0, 0, 0],
            'live': bool(live),
            'content': bool(content),
            'bundle': bool(bundle),
            'cancel': 0,
            'announce': int(announce),
            'media': int(max(0, media)),
        }
        # Final conservative cash check (assuming all requested units are accepted).
        need = act['media'] * 100 + (80000 if act['content'] else 0)
        need += sum(act['buy'][i] * REG_FEN[i] + act['rush'][i] * RUSH_FEN[i] for i in range(4))
        if need > max(0, cash):
            excess = need - max(0, cash)
            for i in sorted(range(4), key=lambda j: REG_FEN[j]):
                if excess <= 0: break
                cut = min(act['buy'][i], math.ceil(excess / REG_FEN[i]))
                act['buy'][i] -= cut
                excess -= cut * REG_FEN[i]
            if excess > 0: act['media'] = 0
            if excess > 0: act['content'] = False
        if announce > 0 and announce not in get_date_obj(o, 'announced_prices'):
            ref = peer_ref(o)
            cap = [int(clamp(max(prices[i] * 1.50, ref[i] * 1.30), MINP[i], MAXP[i])) for i in range(4)]
            act['offer_prices'] = cap
        # Final promise check: an announced session must be new and uncapped.
        prior_caps = get_date_obj(o, 'announced_prices')
        if act['announce'] and (act['announce'] in o.get('sessions', []) or act['announce'] in prior_caps):
            act['announce'] = 0
            act.pop('offer_prices', None)
        S['last'] = {'d': d, 'act': dict(act),
                     'ctx': {'obs': o, 'ref': peer_ref(o), 'q': q}}
        return act
    except Exception:
        return {}
