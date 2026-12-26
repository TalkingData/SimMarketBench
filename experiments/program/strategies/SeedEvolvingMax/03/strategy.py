import math

CHANNELS = ('review', 'video', 'search')
SEGMENTS = ('run', 'commute', 'gym')
PAGES = ('fit', 'proof', 'deal')
Q0 = {'review': 0.45, 'video': 0.35, 'search': 0.08}
INITIAL_COUPONS = (0, 70, 140)

_S = None


def clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def num(x, default=0.0):
    try:
        if x is None:
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def integer(x, default=0, fallback=None):
    for value in (x, default, fallback):
        try:
            if value is None:
                continue
            return int(value)
        except (TypeError, ValueError):
            pass
    return 0


def reset_state():
    return {
        'last_day': 0,
        'actions': {},
        'payloads': {},
        'receipts': {},
        'orders': {},
        'market_levels': {},
        'stock_ok': {},
        'cohorts': [],
        'reports': {},
        'report_order': [],
        'q': dict(Q0),
        'focus_prev': {},
        'locks': {},
        'coupon_levels': INITIAL_COUPONS,
    }


def segment_data(obs, seg):
    market = obs.get('market') or {}
    heat = num((market.get('segment_heat') or {}).get(seg), 100.0) / 100.0
    sub = (market.get('substitutes') or {}).get(seg) or {}
    med = num(sub.get('median_price_yuan'), 0.0)
    fit = clamp((num(sub.get('fit_index'), 100.0) - 100.0) / 100.0, -1.5, 1.5)
    avail = clamp((num(sub.get('availability_index'), 100.0) - 100.0) / 100.0, -1.5, 1.5)
    if med <= 0:
        gap = 0.65
    else:
        gap = clamp((med - 699.0) / 450.0, -1.2, 1.2)
    sub_factor = math.exp(0.16 * gap - 0.09 * fit - 0.055 * avail)
    return clamp(heat, 0.35, 1.8), clamp(gap, -1.5, 1.5), sub_factor


def market_level(obs):
    heats = []
    subs = []
    for seg in SEGMENTS:
        heat, gap, sf = segment_data(obs, seg)
        heats.append(heat)
        subs.append(sf)
    level = (sum(heats) / 3.0) * (sum(subs) / 3.0)
    cyc = obs.get('category_cycle')
    if isinstance(cyc, dict):
        idx = num(cyc.get('index'), 100.0)
        level *= 1.0 + 0.12 * clamp((idx - 100.0) / 50.0, -2.0, 2.0)
    market = obs.get('market') or {}
    if market.get('festival'):
        level *= 1.10
    return clamp(level, 0.25, 2.5)


def segment_scores(obs, channel, coupon):
    market = obs.get('market') or {}
    panel = market.get('purchase_panel') or {}
    cp = panel.get(channel) or {}
    scores = {}
    for seg in SEGMENTS:
        row = cp.get(seg) or {}
        receptive = num(row.get('receptive'), 24.0)
        comparers = num(row.get('price_comparers'), 24.0)
        r = clamp((receptive + 5.0) / 58.0, 0.05, 0.95)
        pc = clamp(comparers / 48.0, 0.0, 1.0)
        heat, gap, sf = segment_data(obs, seg)
        effective_gap = gap + clamp(coupon / 450.0, 0.0, 0.6)
        price_factor = 1.0 + 0.13 * pc * clamp(effective_gap, -1.5, 1.5)
        scores[seg] = r * (0.70 + 0.30 * heat) * sf * price_factor
    return scores


def choose_focuses(obs, state, day, coupon):
    result = {}
    totals = {s: 0.0 for s in SEGMENTS}
    for ci, channel in enumerate(CHANNELS):
        scores = segment_scores(obs, channel, coupon)
        for seg in SEGMENTS:
            totals[seg] += scores[seg]
        best = max(SEGMENTS, key=lambda s: scores[s])
        locked = None
        lock = state['locks'].get(channel)
        if lock is not None:
            focus, start, end = lock
            if start <= day <= end:
                locked = focus
        if locked is not None:
            choice = locked
        else:
            prev = state['focus_prev'].get(channel)
            if prev in scores and scores[prev] >= 0.94 * scores[best]:
                choice = prev
            else:
                choice = best
        result[channel] = choice
        state['focus_prev'][channel] = choice
    default = max(SEGMENTS, key=lambda s: totals[s])
    return default, result


def choose_coupon_levels(obs):
    gaps = []
    comps = []
    market = obs.get('market') or {}
    panel = market.get('purchase_panel') or {}
    for seg in SEGMENTS:
        heat, gap, sf = segment_data(obs, seg)
        gaps.append(gap)
        vals = []
        for channel in CHANNELS:
            row = (panel.get(channel) or {}).get(seg) or {}
            vals.append(num(row.get('price_comparers'), 24.0))
        comps.append(sum(vals) / max(1, len(vals)))
    gap = sum(gaps) / 3.0
    comp = sum(comps) / 3.0
    if gap < -0.50:
        return (0, 110, 220)
    if gap < -0.30 or comp > 34.0:
        return (0, 80, 160)
    if gap > 0.28 and comp < 27.0:
        return (0, 40, 80)
    return INITIAL_COUPONS


def process_recent(obs, state):
    day = integer(obs.get('day'), obs.get('round'), 1)
    rd = day - 1
    rec = obs.get('recent') or {}
    if rec and rd >= 1 and rd not in state['receipts']:
        state['receipts'][rd] = rec
        if integer(obs.get('stock_units'), 999999) < 50:
            state['stock_ok'][rd] = False
        orders = integer(rec.get('orders'), 0)
        state['orders'][rd] = max(0, orders)
        cohort_day = rd - 5
        if cohort_day in state['orders'] and cohort_day in state['actions']:
            n = state['orders'][cohort_day]
            returns = integer(rec.get('returns'), 0)
            kept = integer(rec.get('kept_new'), 0)
            if n > 0 and 0 <= returns <= n:
                action = state['actions'][cohort_day]
                state['cohorts'].append({
                    'page': action['landing'],
                    'coupon': action['coupon'],
                    'n': n,
                    'r': returns,
                    'kept': max(0, kept),
                })
    for rep in obs.get('studies') or []:
        if not isinstance(rep, dict):
            continue
        channel = rep.get('channel')
        start = integer(rep.get('start_day'), 0)
        key = (channel, start)
        if key in state['reports']:
            continue
        state['reports'][key] = rep
        state['report_order'].append(key)
        if channel in CHANNELS:
            tn = max(1, integer(rep.get('treatment_n'), 0))
            cn = max(1, integer(rep.get('control_n'), 0))
            tk = max(0, integer(rep.get('treatment_kept'), 0))
            ck = max(0, integer(rep.get('control_kept'), 0))
            expected_control = ck * tn / float(cn)
            excess = max(0.0, tk - expected_control)
            prior = Q0.get(channel, 0.5)
            claims = 0
            for rd, rec in state["receipts"].items():
                if start <= rd <= start + 5:
                    claims += integer(((rec.get("by_channel") or {}).get(channel) or {}).get("attributed_orders"), 0)
            if claims > 0:
                q = (excess + 7.0 * prior) / (claims + 7.0)
            else:
                q = (excess + 18.0 * prior) / (max(1, tk) + 18.0)
            state["q"][channel] = clamp(q, 0.015, 1.0)


def return_estimate(state, page, coupon):
    cohorts = state['cohorts']
    prior_r = 0.13
    tn = sum(c['n'] for c in cohorts)
    tr = sum(c['r'] for c in cohorts)
    glob = (tr + 30.0 * prior_r) / (tn + 30.0)
    pn = sum(c['n'] for c in cohorts if c['page'] == page)
    pr = sum(c['r'] for c in cohorts if c['page'] == page)
    rp = (pr + 40.0 * glob) / (pn + 40.0)
    cn = sum(c['n'] for c in cohorts if c['coupon'] == coupon)
    cr = sum(c['r'] for c in cohorts if c['coupon'] == coupon)
    rc = (cr + 60.0 * glob) / (cn + 60.0)
    r = clamp(0.62 * rp + 0.38 * rc, 0.025, 0.60)
    kept = sum(c['kept'] for c in cohorts)
    retained = sum(max(0, c['n'] - c['r']) for c in cohorts)
    if retained > 0:
        new_share = clamp((kept + 42.5) / (retained + 50.0), 0.05, 1.0)
    else:
        new_share = 0.85
    return r, new_share


def gross_margin_yuan(coupon, return_rate):
    payment = 699.0 - float(clamp(coupon, 0, 699))
    kept_margin = 0.95 * payment - 312.0
    return (1.0 - return_rate) * kept_margin - return_rate * 330.0


def window_stats(state, day, days=7):
    first = max(1, day - 1 - days + 1)
    out = {}
    for channel in CHANNELS:
        out[channel] = {
            'S': 0, 'A': 0, 'V': 0, 'T': 0, 'F': 0,
            'order_days': 0, 'daily_S': [], 'daily_A': [],
        }
    orders = 0
    used_days = 0
    for rd in sorted(state['receipts']):
        if rd < first or rd > day - 1:
            continue
        rec = state['receipts'][rd]
        used_days += 1
        orders += max(0, integer(rec.get('orders'), 0))
        by = rec.get('by_channel') or {}
        for channel in CHANNELS:
            row = by.get(channel) or {}
            s = max(0, integer(row.get('spend_fen'), 0))
            a = max(0, integer(row.get('attributed_orders'), 0))
            t = max(0, integer(row.get('touches'), 0))
            f = max(0, integer(row.get('first_touches'), 0))
            v = max(0, integer(row.get('detail_visits'), 0))
            z = out[channel]
            z['S'] += s
            z['A'] += a
            z['T'] += t
            z['F'] += f
            z['V'] += v
            z['daily_S'].append(s)
            z['daily_A'].append(a)
            if a > 0:
                z['order_days'] += 1
    return out, orders, used_days


def dedup_factor(stats, orders):
    claims = sum(stats[c]['A'] for c in CHANNELS)
    if claims >= 8 and orders > 0:
        raw = clamp(orders / float(claims), 0.05, 0.85)
        raw = min(raw, 0.75)
        return clamp((raw * claims + 35.0 * 0.58) / (claims + 35.0), 0.08, 0.75)
    return 0.58


def coupon_basis(coupon, levels):
    l0, l1, l2 = [float(x) for x in levels]
    c = float(max(0, coupon))
    if c <= l1:
        b1 = c / max(1.0, l1)
        b2 = 0.0
    else:
        den = max(1.0, l2 - l1)
        b1 = (l2 - c) / den
        b2 = (c - l1) / den
    return b1, b2


def solve_linear(a, b):
    n = len(b)
    if n == 0 or len(a) != n:
        return None
    m = []
    for i in range(n):
        if len(a[i]) != n:
            return None
        m.append([float(x) for x in a[i]] + [float(b[i])])
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-9:
            return None
        if pivot != col:
            m[col], m[pivot] = m[pivot], m[col]
        pv = m[col][col]
        for j in range(col, n + 1):
            m[col][j] /= pv
        for r in range(n):
            if r == col:
                continue
            factor = m[r][col]
            if abs(factor) < 1e-12:
                continue
            for j in range(col, n + 1):
                m[r][j] -= factor * m[col][j]
    return [m[i][n] for i in range(n)]


def store_features(rd, page, coupon, total_visits, levels, day_for_trend=None):
    b1, b2 = coupon_basis(coupon, levels)
    u = clamp(coupon / max(1.0, float(levels[2])), 0.0, 2.0)
    ad = math.log1p(max(0.0, total_visits) / 250.0)
    trend = ((rd if day_for_trend is None else day_for_trend) - 14.0) / 14.0
    return [
        1.0,
        ad,
        1.0 if page == 'proof' else 0.0,
        1.0 if page == 'deal' else 0.0,
        b1,
        b2,
        (1.0 if page == 'deal' else 0.0) * u,
        trend,
    ]


def fit_store_model(state, obs, day):
    rows = []
    for rd, rec in state['receipts'].items():
        if rd >= day or rd not in state['actions'] or rd not in state['market_levels']:
            continue
        if integer(rec.get('orders'), 0) < 0:
            continue
        action = state['actions'][rd]
        visits = 0
        by = rec.get('by_channel') or {}
        for c in CHANNELS:
            visits += max(0, integer((by.get(c) or {}).get('detail_visits'), 0))
        x = store_features(rd, action['landing'], action['coupon'], visits,
                           state['coupon_levels'])
        mlevel = max(0.25, state['market_levels'][rd])
        y = math.log(max(0, integer(rec.get('orders'), 0)) + 0.5) - math.log(mlevel)
        weight = 1.0
        if not state['stock_ok'].get(rd, True):
            weight = 0.15
        rows.append((x, y, weight))
    k = 8
    priors = [math.log(12.0), 0.35, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    precision = [0.02, 3.0, 3.0, 3.0, 2.6, 2.6, 6.0, 8.0]
    ata = [[0.0] * k for _ in range(k)]
    aty = [0.0] * k
    for x, y, w in rows:
        for i in range(k):
            aty[i] += w * x[i] * y
            for j in range(k):
                ata[i][j] += w * x[i] * x[j]
    for i in range(k):
        ata[i][i] += precision[i]
        aty[i] += precision[i] * priors[i]
    beta = solve_linear(ata, aty)
    if beta is None:
        beta = priors[:]
    return beta, len(rows)


def expected_visits(state, stats, obs, budgets):
    market = obs.get('market') or {}
    media = market.get('media') or {}
    total = 0.0
    for c in CHANNELS:
        budget = max(0.0, budgets.get(c, 0.0))
        if budget <= 0:
            continue
        z = stats[c]
        cpt = z['S'] / float(z['T']) if z['T'] >= 30 else 0.0
        vpt = z['V'] / float(z['T']) if z['T'] >= 30 else 0.16
        if cpt <= 0:
            qprice = max(1.0, num(((media.get(c) or {}).get('quote_fen_per_touch')), 100.0))
            cpt = qprice * 1.20
        vpt = clamp(vpt, 0.01, 0.85)
        total += budget / cpt * vpt
    return total


def choose_store(obs, state, day, stats):
    if day <= 9:
        k = day - 1
        page = PAGES[k % 3]
        coupon_index = (k // 3 + k % 3) % 3
        return page, int(state['coupon_levels'][coupon_index])
    beta, n = fit_store_model(state, obs, day)
    if n < 5:
        return 'fit', 0
    market_level_now = market_level(obs)
    recent_budgets = {c: stats[c]['S'] / 7.0 for c in CHANNELS}
    vpred = expected_visits(state, stats, obs, recent_budgets)
    best = None
    best_score = -1e100
    levels = state['coupon_levels']
    max_coupon = int(levels[2])
    avg_comp = 0.0
    panel = (obs.get('market') or {}).get('purchase_panel') or {}
    comps = []
    for s in SEGMENTS:
        for c in CHANNELS:
            comps.append(num(((panel.get(c) or {}).get(s) or {}).get('price_comparers'), 24.0))
    avg_comp = sum(comps) / max(1, len(comps))
    gap_sum = 0.0
    for s in SEGMENTS:
        gap_sum += segment_data(obs, s)[1]
    high_pressure = avg_comp > 32.0 or gap_sum / 3.0 < -0.25
    if high_pressure and max_coupon >= int(levels[2]) and day <= 18:
        max_coupon = min(240, max_coupon + 60)
    candidates = list(range(0, max_coupon + 1, 10))
    if max_coupon not in candidates:
        candidates.append(max_coupon)
    for coupon in candidates:
        for page in PAGES:
            r, new_share = return_estimate(state, page, coupon)
            margin = gross_margin_yuan(coupon, r)
            x = store_features(day, page, coupon, vpred, levels, day_for_trend=day)
            log_orders = math.log(max(0.25, market_level_now)) + sum(a * b for a, b in zip(beta, x))
            log_orders = clamp(log_orders, -5.0, 9.2)
            orders = max(0.0, math.exp(log_orders) - 0.5)
            score = orders * margin * new_share
            if score > best_score * 1.008:
                best_score = score
                best = (page, coupon)
    if best is None:
        best = ('fit', 0)
    return best


def upcoming_deal_factor(obs, day):
    market = obs.get('market') or {}
    if market.get('festival'):
        return 1.06
    announced = market.get('announced_deal_days') or []
    try:
        future = [integer(x, day) for x in announced if day < integer(x, day) <= day + 2]
    except TypeError:
        future = []
    if future:
        return 0.82
    return 1.0


def stock_factor(obs, day):
    stock = max(0, integer(obs.get('stock_units'), 0))
    inbound = 0
    for row in obs.get('inbound') or []:
        if integer(row.get('day'), -1) == day:
            inbound += max(0, integer(row.get('units'), 0))
    available = stock + inbound
    if available <= 0:
        return 0.0, available
    if available < 80:
        return 0.12, available
    if available < 250:
        return 0.35, available
    if available < 550:
        return 0.65, available
    return 1.0, available


def study_choice(obs, state, day, remaining):
    if obs.get('study_busy') or remaining < 100000:
        return 'none'
    studied = set()
    for key in state['report_order']:
        studied.add(key[0])
    reports = len(state['report_order'])
    if reports == 0 and day <= 4:
        media = (obs.get('market') or {}).get('media') or {}
        search_ok = integer((media.get('search') or {}).get('available_touches'), 0) > 0
        return 'search' if search_ok else ('review' if integer((media.get('review') or {}).get('available_touches'), 0) > 0 else 'video')
    if reports == 1 and day <= 16:
        if 'search' not in studied and remaining >= 120000:
            return 'search'
        candidates = [c for c in CHANNELS if c not in studied]
        if not candidates:
            return 'none'
        best = None
        best_spend = -1
        for c in candidates:
            spend = 0
            for rd, rec in state['receipts'].items():
                if rd >= day - 8:
                    spend += integer(((rec.get('by_channel') or {}).get(c) or {}).get('spend_fen'), 0)
            if spend > best_spend:
                best_spend = spend
                best = c
        return best or candidates[0]
    return 'none'


def channel_performance(state, day):
    out = {}
    for c in CHANNELS:
        out[c] = {'S': 0.0, 'A': 0.0, 'T': 0.0, 'V': 0.0, 'F': 0.0,
                  'wS': 0.0, 'wA': 0.0, 'wT': 0.0, 'wV': 0.0,
                  'recentS': 0.0, 'recentA': 0.0, 'days': 0}
    for rd, rec in state['receipts'].items():
        if rd >= day or rd < 1:
            continue
        age = max(0, day - 1 - rd)
        w = 0.91 ** age
        by = rec.get('by_channel') or {}
        for c in CHANNELS:
            row = by.get(c) or {}
            S = max(0, integer(row.get('spend_fen'), 0))
            A = max(0, integer(row.get('attributed_orders'), 0))
            T = max(0, integer(row.get('touches'), 0))
            V = max(0, integer(row.get('detail_visits'), 0))
            F = max(0, integer(row.get('first_touches'), 0))
            z = out[c]
            z['S'] += S; z['A'] += A; z['T'] += T; z['V'] += V; z['F'] += F
            z['wS'] += w * S; z['wA'] += w * A; z['wT'] += w * T; z['wV'] += w * V
            z['days'] += 1
            if age <= 6:
                z['recentS'] += S; z['recentA'] += A
    return out


def compute_budgets(obs, state, day, coupon, study_channel):
    remaining = max(0, integer(obs.get('remaining_fen'), 0))
    stats7, orders7, used_days = window_stats(state, day, 7)
    perf = channel_performance(state, day)
    dedup = dedup_factor(stats7, orders7)
    r, new_share = return_estimate(state, 'fit', coupon)
    margin_fen = max(0.0, gross_margin_yuan(coupon, r) * 100.0)
    market = obs.get('market') or {}
    media = market.get('media') or {}
    sf, available_stock = stock_factor(obs, day)
    timing = upcoming_deal_factor(obs, day)
    cycle_scale = clamp(0.82 + 0.18 * market_level(obs), 0.75, 1.22)
    budgets = {}
    ratios = {}
    expected_cpt = {}
    for c in CHANNELS:
        row = media.get(c) or {}
        quote = max(0, integer(row.get('quote_fen_per_touch'), 0))
        avail = max(0, integer(row.get('available_touches'), 0))
        pressure = clamp(num(row.get('industry_pressure_index'), 100.0) / 100.0, 0.5, 2.5)
        z = perf[c]
        cpt = z['S'] / z['T'] if z['T'] >= 25 else 0.0
        if cpt <= 0:
            cpt = max(1.0, quote * (0.95 + 0.12 * max(0.0, pressure - 1.0)))
        expected_cpt[c] = cpt
        if avail <= 0 or quote <= 0 or remaining <= 0 or sf <= 0 or margin_fen <= 0:
            budgets[c] = 0
            ratios[c] = 0.0
            continue
        panel_row = ((market.get('purchase_panel') or {}).get(c) or {})
        vals = [num((panel_row.get(seg) or {}).get('receptive'), 24.0) for seg in SEGMENTS]
        survey = sum(vals) / 3.0
        opportunity = clamp((survey + 4.0) / 34.0, 0.65, 1.40)
        target_touches = {'review': 300.0, 'video': 460.0, 'search': 340.0}[c] * opportunity
        base = target_touches * cpt
        base = clamp(base, 180000.0, 520000.0)
        supply_cap = max(120000.0, avail * 0.16 * cpt)
        base = min(base, supply_cap)
        q = state['q'].get(c, Q0.get(c, 0.4))
        payment_fen = max(0.0, (699.0 - float(clamp(coupon, 0, 699))) * 100.0)
        kept_margin_fen = max(0.0, 0.95 * payment_fen - 31200.0)
        studied_channel = any(k[0] == c for k in state['report_order'])
        claim_margin_fen = kept_margin_fen if studied_channel else margin_fen
        value_per_claim = q * new_share * max(1.0, claim_margin_fen)
        prior_spend = 260000.0 if day <= 10 else 360000.0
        prior_ratio = 0.72 if c != 'search' else 0.55
        prior_claims = prior_ratio * prior_spend / max(1.0, value_per_claim)
        a_est = z['wA'] + prior_claims
        s_est = z['wS'] + prior_spend
        ratio = a_est * value_per_claim / max(1.0, s_est)
        raw_ratio = z['wA'] * value_per_claim / max(1.0, z['wS']) if z['wS'] > 100000 else prior_ratio
        ratios[c] = ratio
        factor = 1.0
        if z['S'] >= 120000:
            if ratio >= 4.0:
                factor = 4.20
            elif ratio >= 2.50:
                factor = 3.10
            elif ratio >= 1.75:
                factor = 2.10
            elif ratio >= 1.30:
                factor = 1.55
            elif ratio >= 1.02:
                factor = 1.22
            elif ratio >= 0.80:
                factor = 0.90
            elif ratio >= 0.60:
                factor = 0.42
            elif ratio >= 0.40:
                factor = 0.16
            else:
                factor = 0.02
            if z['A'] < 5 and ratio > 1.1:
                factor = min(factor, 1.18)
            if z['S'] >= 650000:
                a_lcb = max(0.0, z['A'] - 1.35 * math.sqrt(max(0.0, z['A'])))
                if a_lcb <= 0 and raw_ratio < 0.30:
                    factor = min(factor, 0.10)
                elif ratio < 0.30:
                    factor = 0.04
            if c != 'search' and z['T'] >= 250:
                fresh = z['F'] / float(z['T'])
                if fresh < 0.10:
                    factor *= 0.55
                elif fresh < 0.20:
                    factor *= 0.78
                elif fresh > 0.55:
                    factor *= 1.04
            if pressure > 1.18:
                factor *= clamp(1.0 - 0.55 * (pressure - 1.18), 0.60, 1.0)
        if day <= 3:
            factor = 0.82 if c == 'search' else 1.0
        if c in CHANNELS:
            lock = state['locks'].get(c)
            if lock is not None and lock[1] <= day <= lock[2]:
                factor = max(factor, 0.38)
        budget = base * factor * timing * sf * cycle_scale
        prev = state['actions'].get(day - 1)
        if prev:
            prev_auth = max(0, integer((prev.get('spend') or {}).get(c), 0))
            if prev_auth > 0 and day > 3:
                budget = min(budget, max(220000.0, prev_auth * 1.65))
        if z['T'] > 0 and z['F'] / z['T'] < 0.12 and day >= 10:
            budget = min(budget, 180000.0)
        budget = min(budget, 8000000.0)
        if budget < 50000:
            budget = 0
        budgets[c] = int(max(0, budget))
    days_left = max(1, 29 - day)
    if day <= 6:
        daily_cap = 1500000
    elif day <= 12:
        daily_cap = 2600000
    elif day <= 20:
        daily_cap = 4200000
    else:
        daily_cap = max(2500000, int(remaining / float(max(2, days_left)) * 1.5))
    usable = max(0, remaining - (60000 if study_channel != 'none' else 0))
    daily_cap = min(daily_cap, usable)
    total = sum(budgets.values())
    if total > daily_cap and total > 0:
        scale = daily_cap / float(total)
        for c in CHANNELS:
            budgets[c] = int(budgets[c] * scale)
    total = sum(budgets.values())
    if total > usable:
        scale = usable / float(total) if total > 0 else 0
        for c in CHANNELS:
            budgets[c] = int(budgets[c] * scale)
    for c in CHANNELS:
        budgets[c] = min(max(0, integer(budgets[c], 0)), max(0, usable))
    return budgets, stats7, ratios, expected_cpt


def make_bids(obs, state, day, budgets, expected_cpt):
    market = obs.get('market') or {}
    media = market.get('media') or {}
    bids = {}
    for channel in CHANNELS:
        if budgets.get(channel, 0) <= 0:
            bids[channel] = 0
            continue
        row = media.get(channel) or {}
        quote = max(1, integer(row.get('quote_fen_per_touch'), 100))
        pressure = clamp(num(row.get('industry_pressure_index'), 100.0) / 100.0, 0.5, 2.5)
        recent = max(0.0, expected_cpt.get(channel, 0.0))
        bid = max(quote * (1.02 + 0.10 * max(0.0, pressure - 1.0)), recent * 1.10, quote * 1.03)
        prev_action = state['actions'].get(day - 1) or {}
        prev_bid = 0
        if day - 1 in state['receipts']:
            prev_bid = integer((prev_action.get('bids') or {}).get(channel), 0)
            rec = state['receipts'][day - 1]
            touches = integer(((rec.get('by_channel') or {}).get(channel) or {}).get('touches'), 0)
            spent = integer(((rec.get('by_channel') or {}).get(channel) or {}).get('spend_fen'), 0)
            if touches == 0 and spent == 0 and prev_bid > 0:
                bid = max(bid, prev_bid * 1.35)
        ceiling = max(quote * 5, int(recent * 3), 1000)
        bid = min(bid, ceiling)
        bids[channel] = int(max(1, bid))
    return bids


def decide(observation):
    global _S
    obs = observation if isinstance(observation, dict) else {}
    day = max(1, integer(obs.get('day'), integer(obs.get('round'), 1)))
    if _S is None:
        _S = reset_state()
    if day == _S['last_day'] and day in _S['payloads']:
        return _S['payloads'][day]
    if day < _S['last_day'] or (day == 1 and _S['last_day'] >= 1):
        _S = reset_state()
    state = _S
    if day == 1 and state['last_day'] == 0:
        state['coupon_levels'] = choose_coupon_levels(obs)
    process_recent(obs, state)
    state['market_levels'][day] = market_level(obs)
    remaining = max(0, integer(obs.get('remaining_fen'), 36000000))
    _, stock_available = stock_factor(obs, day)
    preliminary_coupon = int(state['coupon_levels'][0])
    default_focus, focuses = choose_focuses(obs, state, day, preliminary_coupon)
    study_channel = study_choice(obs, state, day, remaining)
    if study_channel in CHANNELS:
        seg = focuses.get(study_channel, default_focus)
        state['locks'][study_channel] = (seg, day, day + 5)
        focuses[study_channel] = seg
    stats, _, _ = window_stats(state, day, 7)
    page, coupon = choose_store(obs, state, day, stats)
    default_focus, focuses = choose_focuses(obs, state, day, coupon)
    if study_channel in CHANNELS:
        lock = state['locks'].get(study_channel)
        if lock is not None and lock[1] <= day <= lock[2]:
            focuses[study_channel] = lock[0]
    budgets, stats, ratios, expected_cpt = compute_budgets(
        obs, state, day, coupon, study_channel
    )
    if stock_available <= 0:
        budgets = {c: 0 for c in CHANNELS}
    bids = make_bids(obs, state, day, budgets, expected_cpt)
    spend = {c: int(max(0, budgets.get(c, 0))) for c in CHANNELS}
    if sum(spend.values()) <= 0 and stock_available <= 0:
        action = {}
    else:
        action = {
            'spend_fen': spend,
            'focus': default_focus,
            'channel_focus': {c: focuses[c] for c in CHANNELS},
            'landing': page,
            'coupon_yuan': int(coupon),
            'max_touch_bid_fen': bids,
            'study': study_channel if study_channel in CHANNELS else 'none',
        }
    state['last_day'] = day
    state['actions'][day] = {
        'landing': page,
        'coupon': int(coupon),
        'focuses': dict(focuses),
        'spend': dict(spend),
        'bids': dict(bids),
        'study': study_channel,
    }
    state['stock_ok'][day] = stock_available >= 250
    state['payloads'][day] = action
    return action
