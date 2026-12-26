import math

CHANNELS = ('review', 'video', 'search')
SEGMENTS = ('run', 'commute', 'gym')
PRIOR = {'review': 0.30, 'video': 0.25, 'search': 0.38}

_S = {
    'last_action': None,
    'last_action_day': None,
    'last_processed_day': None,
    'history': [],
    'daily_orders': {},
    'day_indices': {},
    'return_rate': 0.15,
    'baseline_samples': [],
    'landing': 'proof',
    'cap_factor': {'review': 3.0, 'video': 3.0, 'search': 3.0},
}


def _num(x, default=0.0):
    try:
        if x is None:
            return float(default)
        return float(x)
    except Exception:
        return float(default)


def _int(x, default=0):
    try:
        if x is None:
            return int(default)
        return int(x)
    except Exception:
        return int(default)


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _panel(obs, ch, seg, key, default):
    try:
        return _num(obs['market']['purchase_panel'][ch][seg].get(key), default)
    except Exception:
        return float(default)


def _heat(obs, seg):
    try:
        return _num(obs['market']['segment_heat'].get(seg), 100.0)
    except Exception:
        return 100.0


def _sub(obs, seg, key, default):
    try:
        return _num(obs['market']['substitutes'][seg].get(key), default)
    except Exception:
        return float(default)


def _media(obs, ch, key, default):
    try:
        return _num(obs['market']['media'][ch].get(key), default)
    except Exception:
        return float(default)


def _demand_index(obs):
    day = _int(obs.get('day'), 1)
    avg_heat = sum(_heat(obs, s) for s in SEGMENTS) / 3.0
    cycle = 1.0
    cc = obs.get('category_cycle')
    if isinstance(cc, dict):
        cycle = _clamp(_num(cc.get('index'), 100.0) / 100.0, 0.7, 1.3)
    fest = 1.0
    market = obs.get('market') or {}
    if market.get('festival'):
        fest *= 1.20
    try:
        if day in [int(x) for x in (market.get('announced_deal_days') or [])]:
            fest *= 1.15
    except Exception:
        pass
    return _clamp(avg_heat / 100.0 * cycle * fest, 0.2, 3.0)


def _net_value_fen(coupon_yuan, rr):
    kept = (69900.0 - 100.0 * coupon_yuan) * 0.95 - 31200.0
    returned = -33000.0
    rr = _clamp(rr, 0.0, 0.6)
    return (1.0 - rr) * kept + rr * returned

_S.update({'seen_studies': set(), 'study_results': [], 'study_channel': None, 'study_focus': None, 'study_start_day': None, 'last_quotes': {}, 'day_indices': {}})


def _update_studies(obs):
    st = _S
    for item in (obs.get('studies') or []):
        if not isinstance(item, dict):
            continue
        key = (item.get('channel'), item.get('focus'), _int(item.get('start_day'), -1), _int(item.get('end_day'), -1), _int(item.get('published_day'), -1))
        if key in st['seen_studies']:
            continue
        st['seen_studies'].add(key)
        nt = max(1, _int(item.get('treatment_n'), 0))
        nc = max(1, _int(item.get('control_n'), 0))
        kt = max(0, _int(item.get('treatment_kept'), 0))
        kc = max(0, _int(item.get('control_kept'), 0))
        pt = kt / float(nt)
        pc = kc / float(nc)
        lift = pt - pc
        se = math.sqrt(max(1e-12, pt * (1.0 - pt) / nt + pc * (1.0 - pc) / nc))
        st['study_results'].append({'channel': item.get('channel'), 'focus': item.get('focus'), 'start_day': _int(item.get('start_day'), 0), 'published_day': _int(item.get('published_day'), 0), 'treatment_n': nt, 'control_n': nc, 'treatment_kept': kt, 'control_kept': kc, 'lift': lift, 'lift_per_1000': lift * 1000.0, 'z': lift / se})


def _segment_score(obs, ch, seg, landing, coupon):
    heat = _clamp(_heat(obs, seg) / 100.0, 0.25, 2.5)
    receptive = _clamp(_panel(obs, ch, seg, 'receptive', 18.0) / 48.0, 0.0, 1.0)
    price_comp = _clamp(_panel(obs, ch, seg, 'price_comparers', 18.0) / 48.0, 0.0, 1.0)
    med = _sub(obs, seg, 'median_price_yuan', 0.0)
    price_ratio = 1.15 if med <= 0 else _clamp(med / 699.0, 0.45, 1.6)
    fit = _clamp(_sub(obs, seg, 'fit_index', 100.0) / 100.0, 0.4, 2.2)
    avail = _clamp(_sub(obs, seg, 'availability_index', 100.0) / 100.0, 0.4, 2.2)
    score = heat * (0.25 + 0.75 * receptive) * (price_ratio ** 0.55)
    score /= ((0.50 + 0.50 * fit) * (0.50 + 0.50 * avail)) ** 0.5
    if landing == 'fit':
        score *= 1.12 if seg in ('run', 'gym') else 0.95
    elif landing == 'proof':
        score *= 1.07 if seg == 'commute' else 1.0
    elif landing == 'deal':
        score *= 0.88 + 0.45 * price_comp
    if coupon <= 0 and price_comp > 0.58 and med > 0 and med < 699:
        score *= 0.90
    return max(0.01, score)


def _best_segment(obs, ch, landing='proof', coupon=0):
    best = SEGMENTS[0]
    best_score = -1.0
    for seg in SEGMENTS:
        sc = _segment_score(obs, ch, seg, landing, coupon)
        if sc > best_score:
            best_score = sc
            best = seg
    return best

_S.update({'baseline_rate': None, 'credit': 0.75, 'perf': {c: {'touches': 0.0, 'first': 0.0, 'repeat': 0.0, 'detail': 0.0, 'attr': 0.0, 'spend': 0.0} for c in CHANNELS}, 'focus_perf': {c: {s: {'touches': 0.0, 'attr': 0.0} for s in SEGMENTS} for c in CHANNELS}, 'landing_perf': {'fit': 0.0, 'proof': 0.0, 'deal': 0.0}, 'landing_n': {'fit': 0, 'proof': 0, 'deal': 0}})


def _baseline_est(obs):
    rate = _S.get('baseline_rate')
    if rate is None:
        rate = 30.0
    idx = max(0.1, _num((_S.get('day_indices') or {}).get(_int(obs.get('day'), 1) - 1), 1.0))
    return max(0.0, rate * idx)


def _update_previous(obs):
    st = _S
    day = _int(obs.get('day'), 0)
    pd = day - 1
    if day <= 1 or st.get('last_action_day') != pd or st.get('last_processed_day') == pd:
        return
    action = st.get('last_action') or {}
    spends = action.get('spend_fen') if isinstance(action.get('spend_fen'), dict) else {}
    cf = action.get('channel_focus') if isinstance(action.get('channel_focus'), dict) else {}
    gf = action.get('focus') if action.get('focus') in SEGMENTS else 'run'
    landing = action.get('landing') if action.get('landing') in ('fit', 'proof', 'deal') else 'fit'
    recent = obs.get('recent') if isinstance(obs.get('recent'), dict) else {}
    by = recent.get('by_channel') if isinstance(recent.get('by_channel'), dict) else {}
    auth_total = sum(max(0, _int(spends.get(c), 0)) for c in CHANNELS)
    orders = max(0, _int(recent.get('orders'), 0))
    returns = max(0, _int(recent.get('returns'), 0))
    kept = max(0, _int(recent.get('kept_new'), 0))
    media = max(0, _int(recent.get('media_fen'), 0))
    study = max(0, _int(recent.get('study_fen'), 0))
    coupon = max(0, _int(recent.get('coupon_yuan'), 0))
    idx = max(0.1, _num((st.get('day_indices') or {}).get(pd), 1.0))
    attr_sum = 0
    for c in CHANNELS:
        rc = by.get(c) if isinstance(by.get(c), dict) else {}
        sp = max(0, _int(rc.get('spend_fen'), 0))
        tt = max(0, _int(rc.get('touches'), 0))
        ft = max(0, _int(rc.get('first_touches'), 0))
        rt = max(0, _int(rc.get('repeat_touches'), 0))
        dv = max(0, _int(rc.get('detail_visits'), 0))
        at = max(0, _int(rc.get('attributed_orders'), 0))
        f = rc.get('focus')
        if f not in SEGMENTS:
            f = cf.get(c)
        if f not in SEGMENTS:
            f = gf
        p = st['perf'][c]
        p['touches'] = 0.82 * p['touches'] + tt
        p['first'] = 0.82 * p['first'] + ft
        p['repeat'] = 0.82 * p['repeat'] + rt
        p['detail'] = 0.82 * p['detail'] + dv
        p['attr'] = 0.82 * p['attr'] + at
        p['spend'] = 0.82 * p['spend'] + sp
        fp = st['focus_perf'][c][f]
        fp['touches'] = 0.82 * fp['touches'] + tt
        fp['attr'] = 0.82 * fp['attr'] + at
        auth = max(0, _int(spends.get(c), 0))
        q = _num((st.get('last_quotes') or {}).get(c), 0.0)
        if auth > 0:
            if tt <= 0:
                st['cap_factor'][c] = min(8.0, st['cap_factor'].get(c, 1.5) * 1.6)
            elif q > 0:
                ratio = (sp / float(tt)) / q
                if ratio > 2.5:
                    st['cap_factor'][c] = max(1.15, st['cap_factor'].get(c, 1.5) * 0.90)
        attr_sum += at
        st['history'].append({'day': pd, 'channel': c, 'spend': sp, 'touches': tt, 'first': ft, 'repeat': rt, 'detail': dv, 'attr': at, 'focus': f, 'landing': landing})
    st['daily_orders'][pd] = orders
    bd = pd - 5
    if bd in st['daily_orders'] and st['daily_orders'][bd] >= 8:
        sample = _clamp(returns / max(1.0, float(st['daily_orders'][bd])), 0.01, 0.6)
        st['return_rate'] = _clamp(0.88 * st.get('return_rate', 0.15) + 0.12 * sample, 0.04, 0.45)
    if auth_total <= 0 and pd == 1:
        st['baseline_rate'] = max(1.0, orders / idx)
        st['baseline_samples'].append({'day': pd, 'orders': orders, 'index': idx})
    b_est = st.get('baseline_rate') * idx if st.get('baseline_rate') is not None else orders
    inc = max(0.0, orders - b_est)
    if auth_total > 0 and attr_sum >= 8 and orders > 0:
        sc = _clamp((max(0.0, orders - b_est)) / float(attr_sum), 0.2, 1.1)
        st['credit'] = _clamp(0.92 * st.get('credit', 0.75) + 0.08 * sc, 0.3, 1.0)
    st['history'].append({'day': pd, 'channel': '_total', 'orders': orders, 'returns': returns, 'kept': kept, 'media_fen': media, 'study_fen': study, 'coupon': coupon, 'attr': attr_sum, 'inc': inc, 'index': idx, 'landing': landing, 'auth_total': auth_total})
    st['last_processed_day'] = pd

PRIOR_CONV = {'review': 0.010, 'video': 0.006, 'search': 0.016}


def _pick_landing_coupon(obs):
    fit = 0.0
    pc = 0.0
    med = 0.0
    ws = 0.0
    for ch in CHANNELS:
        for seg in SEGMENTS:
            w = max(0.05, _heat(obs, seg) / 100.0) * (0.4 + _panel(obs, ch, seg, 'receptive', 18.0) / 48.0)
            fit += w * _sub(obs, seg, 'fit_index', 100.0)
            pc += w * _panel(obs, ch, seg, 'price_comparers', 18.0) / 48.0
            med += w * _sub(obs, seg, 'median_price_yuan', 0.0)
            ws += w
    fit /= max(1e-9, ws)
    pc /= max(1e-9, ws)
    med /= max(1e-9, ws)
    if fit < 97.0 and _heat(obs, 'run') + _heat(obs, 'gym') > 1.05 * _heat(obs, 'commute'):
        return 'fit', 0
    if pc > 0.47 and 0 < med < 690:
        return 'deal', 30
    return 'proof', 0


def _choose_focus(obs, ch, landing, coupon):
    best = SEGMENTS[0]
    bs = -1.0
    for seg in SEGMENTS:
        sc = _segment_score(obs, ch, seg, landing, coupon)
        for sr in _S.get('study_results', []):
            if sr.get('channel') == ch and sr.get('focus') == seg:
                z = _num(sr.get('z'), 0.0)
                lift = _num(sr.get('lift'), 0.0)
                if z > 0.4 and lift > 0:
                    sc *= 1.0 + min(0.6, lift * 10.0)
                elif z < -0.4 and lift < 0:
                    sc *= 0.75
        fp = _S['focus_perf'][ch][seg]
        if fp['touches'] > 80:
            sc *= 0.82 + 0.30 * min(1.7, (fp['attr'] / max(1.0, fp['touches'])) / 0.015)
        if sc > bs:
            bs = sc
            best = seg
    return best

PRIOR_CONV = {'review': 0.012, 'video': 0.007, 'search': 0.020}


def _channel_metrics(obs, landing, coupon, day):
    rr = _clamp(_num(_S.get('return_rate'), 0.15), 0.02, 0.5)
    nv = max(0.0, _net_value_fen(coupon, rr))
    credit = _clamp(_num(_S.get('credit'), 0.75), 0.30, 1.0)
    out = {}
    for ch in CHANNELS:
        q = max(1.0, _media(obs, ch, 'quote_fen_per_touch', 500.0))
        avail = max(0.0, _media(obs, ch, 'available_touches', 0.0))
        press = max(20.0, _media(obs, ch, 'industry_pressure_index', 100.0))
        h = _S['perf'][ch]
        prior = PRIOR_CONV[ch]
        conv = (h['attr'] + prior * 120.0) / (h['touches'] + 120.0)
        if h['touches'] > 35.0:
            fs = _clamp(h['first'] / max(1.0, h['touches']), 0.2, 1.0)
            conv *= 0.70 + 0.30 * fs
        focus = _choose_focus(obs, ch, landing, coupon)
        for sr in _S.get('study_results', []):
            if sr.get('channel') == ch:
                nt = max(1.0, float(sr.get('treatment_n', 1)))
                nc = max(1.0, float(sr.get('control_n', 1)))
                pt = _num(sr.get('treatment_kept'), 0.0) / nt
                pc = _num(sr.get('control_kept'), 0.0) / nc
                rel = _clamp((pt - pc) / max(0.004, pc), -0.8, 1.5)
                conv *= 1.0 + (0.55 if sr.get('focus') == focus else 0.15) * rel
        value = max(0.0, conv) * credit * nv
        mkt = q * (_clamp(press / 100.0, 0.65, 3.0) ** 0.75)
        if h['touches'] > 80.0:
            mkt = 0.60 * mkt + 0.40 * (h['spend'] / max(1.0, h['touches']))
        mkt = max(1.0, mkt)
        roi = value / mkt
        out[ch] = {'quote': q, 'avail': avail, 'pressure': press, 'conv': conv, 'value': value, 'mkt': mkt, 'roi': roi, 'profit': value - mkt, 'focus': focus, 'touches': h['touches']}
    return out


def _plan_budget(obs, stats, day, budget):
    budget = max(0.0, float(budget))
    if budget <= 0.0 or day > 28:
        return 0.0
    left = max(1, 29 - day)
    pace = 0.88 if day <= 4 else 1.0
    if 10 < day <= 18:
        pace = 1.08
    elif 18 < day <= 24:
        pace = 1.16
    elif day > 24:
        pace = 1.26
    if day >= 28:
        return budget
    planned = budget / left * pace
    planned *= _clamp(0.78 + 0.22 * _demand_index(obs), 0.82, 1.18)
    market = obs.get('market') or {}
    if market.get('festival'):
        planned *= 1.15
    try:
        if _int(obs.get('day'), 0) in [int(x) for x in (market.get('announced_deal_days') or [])]:
            planned *= 1.10
    except Exception:
        pass
    stock_now = max(0, _int(obs.get('stock_units'), 0))
    for ib in (obs.get('inbound') or []):
        if isinstance(ib, dict) and _int(ib.get('day'), 0) <= day:
            stock_now += max(0, _int(ib.get('units'), 0))
    if stock_now <= 30:
        planned = 0.0
    elif stock_now < 200:
        planned = min(planned, budget * 0.02)
    elif stock_now < 500:
        planned = min(planned, budget / left * 0.8)
    best = max([s['roi'] for s in stats.values()] or [0.0])
    if day > 7:
        if best < 0.62:
            planned *= 0.22
        elif best < 0.85:
            planned *= 0.58
        elif best > 1.35:
            planned *= 1.10
    return _clamp(planned, 0.0, budget)


def _choose_study(obs, stats, day):
    if obs.get('study_busy') or day not in (2, 13):
        return None
    if _int(obs.get('remaining_fen'), 0) < 180000:
        return None
    studied = {sr.get('channel') for sr in _S.get('study_results', [])}
    best = None
    best_score = -1.0
    for ch in CHANNELS:
        if day == 13 and ch in studied:
            continue
        s = stats[ch]
        if s['avail'] < 80:
            continue
        sc = (0.4 + min(2.0, s['roi'])) * math.sqrt(max(1.0, s['avail']) / 1000.0)
        if sc > best_score:
            best_score = sc
            best = ch
    return best

def _stock_now(obs, day):
    s = max(0, _int(obs.get('stock_units'), 0))
    for ib in (obs.get('inbound') or []):
        if isinstance(ib, dict) and _int(ib.get('day'), 0) <= day:
            s += max(0, _int(ib.get('units'), 0))
    return s


def _build_action(obs):
    st = _S
    day = _int(obs.get('day'), 1)
    remaining = max(0, _int(obs.get('remaining_fen'), 0))
    stock = _stock_now(obs, day)
    landing, coupon = _pick_landing_coupon(obs)
    if coupon > 0:
        coupon = 30
    stats = _channel_metrics(obs, landing, coupon, day)
    study_ch = None
    if day in (2, 13) and stock > 100:
        study_ch = _choose_study(obs, stats, day)
    study_fee = 60000 if study_ch else 0
    media_budget = max(0, remaining - study_fee)
    planned = _plan_budget(obs, stats, day, media_budget)
    if day <= 5 and stock > 300:
        planned = max(planned, min(media_budget, 600000))
    if day >= 28:
        best_roi = max([s['roi'] for s in stats.values()] or [0.0])
        planned = media_budget if (stock > 40 and best_roi >= 0.92) else 0.0
    if stock <= 30:
        planned = 0.0
    elif stock < 200:
        planned = min(planned, media_budget * 0.25)
    planned = _clamp(planned, 0.0, media_budget)
    weights = {}
    caps = {}
    for ch in CHANNELS:
        s = stats[ch]
        h = st['perf'][ch]
        if s['avail'] <= 0:
            continue
        if h['touches'] < 140:
            w = 0.28 + 0.12 * _clamp(s['roi'], 0.0, 2.5)
        else:
            if s['roi'] < 0.62:
                continue
            if s['roi'] < 0.92:
                w = 0.05
            else:
                w = 0.08 + 0.90 * min(2.8, s['roi'] - 0.85)
        cap = max(0.0, s['avail'] * s['mkt'] * 1.10)
        if cap <= 1.0:
            continue
        weights[ch] = max(0.01, w)
        caps[ch] = cap
    alloc = {ch: 0.0 for ch in CHANNELS}
    if planned > 0 and weights:
        sw = sum(weights.values())
        for ch, w in weights.items():
            alloc[ch] = min(caps[ch], planned * w / sw)
        total = sum(alloc.values())
        if total > media_budget and total > 0:
            for ch in CHANNELS:
                alloc[ch] *= media_budget / total
    spends = {ch: max(0, int(alloc.get(ch, 0.0))) for ch in CHANNELS}
    total_spend = sum(spends.values())
    if total_spend > media_budget and total_spend > 0:
        for ch in CHANNELS:
            spends[ch] = int(spends[ch] * media_budget / total_spend)
    active = [ch for ch in CHANNELS if spends[ch] > 0]
    best_ch = 'review'
    if active:
        best_ch = max(active, key=lambda c: stats[c]['roi'])
    focus = stats[best_ch]['focus'] if best_ch in stats else 'run'
    cf = {ch: stats[ch]['focus'] for ch in CHANNELS}
    mb = {}
    for ch in CHANNELS:
        if spends[ch] > 0:
            factor = _clamp(_num(st.get('cap_factor', {}).get(ch), 1.12), 1.04, 3.2)
            mb[ch] = max(1, int(stats[ch]['mkt'] * factor + 0.5))
        else:
            mb[ch] = 0
    action = {'spend_fen': spends, 'focus': focus, 'landing': landing, 'coupon_yuan': int(_clamp(coupon, 0, 699)), 'channel_focus': cf, 'max_touch_bid_fen': mb}
    action['study'] = study_ch if study_ch else 'none'
    return action


def decide(observation):
    obs = observation if isinstance(observation, dict) else {}
    st = _S
    day = _int(obs.get('day'), 1)
    try:
        st['day_indices'][day] = _demand_index(obs)
        if day <= 1:
            st['cap_factor'] = {ch: 1.12 for ch in CHANNELS}
        _update_studies(obs)
        _update_previous(obs)
        if day <= 1 or day > 28:
            action = {}
        else:
            action = _build_action(obs)
        st['last_action'] = action
        st['last_action_day'] = day
        st['last_quotes'] = {ch: _media(obs, ch, 'quote_fen_per_touch', 500.0) for ch in CHANNELS}
        if isinstance(action, dict) and action.get('landing') in ('fit', 'proof', 'deal'):
            st['landing'] = action.get('landing')
        return action
    except Exception:
        return {}
