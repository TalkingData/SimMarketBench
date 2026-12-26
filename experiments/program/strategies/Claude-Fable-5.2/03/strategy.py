import math

CHANNELS = ('review', 'video', 'search')
SEGMENTS = ('run', 'commute', 'gym')
STUDY_FEE_FEN = 60000
DEFAULT_BUDGET_FEN = 36000000
BASE_ATTR = {'review': 0.018, 'video': 0.014, 'search': 0.022}
INC_PRIOR = {'review': 0.60, 'video': 0.55, 'search': 0.20}
PRIOR_TOUCHES = {'review': 3000.0, 'video': 3000.0, 'search': 3000.0}
AFFINITY = {
    'run': {'fit': 1.15, 'proof': 1.00, 'deal': 0.90},
    'commute': {'fit': 0.95, 'proof': 1.00, 'deal': 1.15},
    'gym': {'fit': 1.00, 'proof': 1.15, 'deal': 0.92},
}
STATE = None


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _to_float(x, default=0.0):
    try:
        if isinstance(x, bool):
            return float(int(x))
        return float(x)
    except Exception:
        return float(default)


def _to_int(x, default=0):
    try:
        return int(round(_to_float(x, default)))
    except Exception:
        return int(default)


def _extract_media(market):
    market = market if isinstance(market, dict) else {}
    m = market.get('media')
    m = m if isinstance(m, dict) else {}
    out = {}
    for c in CHANNELS:
        d = m.get(c)
        d = d if isinstance(d, dict) else {}
        out[c] = {
            'quote': max(0, _to_int(d.get('quote_fen_per_touch'), 0)),
            'avail': max(0, _to_int(d.get('available_touches'), 0)),
            'pressure': max(1, _to_int(d.get('industry_pressure_index'), 100)),
        }
    return out


def _extract_market(market):
    market = market if isinstance(market, dict) else {}
    p = market.get('purchase_panel')
    p = p if isinstance(p, dict) else {}
    panel = {}
    for c in CHANNELS:
        panel[c] = {}
        cp = p.get(c)
        cp = cp if isinstance(cp, dict) else {}
        for s in SEGMENTS:
            d = cp.get(s)
            d = d if isinstance(d, dict) else {}
            rec = int(_clamp(_to_int(d.get('receptive'), 24), 0, 48))
            pc = int(_clamp(_to_int(d.get('price_comparers'), 24), 0, 48))
            panel[c][s] = (rec, pc)
    heat = {}
    h = market.get('segment_heat')
    h = h if isinstance(h, dict) else {}
    for s in SEGMENTS:
        heat[s] = max(1, _to_int(h.get(s), 100))
    subs = {}
    sb = market.get('substitutes')
    sb = sb if isinstance(sb, dict) else {}
    for s in SEGMENTS:
        d = sb.get(s)
        d = d if isinstance(d, dict) else {}
        subs[s] = {
            'median': max(0, _to_int(d.get('median_price_yuan'), 0)),
            'fit': max(1, _to_int(d.get('fit_index'), 100)),
            'avail': max(1, _to_int(d.get('availability_index'), 100)),
        }
    return {'panel': panel, 'heat': heat, 'subs': subs}


def _segment_weights(mkt):
    raw = []
    for s in SEGMENTS:
        rec = 0
        pc = 0
        for c in CHANNELS:
            r, q = mkt['panel'][c][s]
            rec += r
            pc += q
        rec_rate = rec / 144.0
        var = 0.05 + rec_rate
        heat = mkt['heat'][s] / 100.0
        sub = mkt['subs'][s]
        fit = max(0.40, sub['fit'] / 100.0)
        av = max(0.40, sub['avail'] / 100.0)
        raw.append(max(0.001, (var ** 0.72) * (heat ** 0.38) * (fit ** 0.16) * (av ** -0.18)))
    total = sum(raw)
    out = {}
    for i, s in enumerate(SEGMENTS):
        out[s] = raw[i] / total
    return out


def _expected_margin_fen(coupon_yuan, keep_rate):
    price_fen = 69900.0 - 100.0 * float(coupon_yuan)
    kept_rev = 0.95 * price_fen
    return keep_rate * kept_rev - 31200.0 - (1.0 - keep_rate) * 1800.0


def _choose_offer(obs, mkt, st, day, rounds):
    seg_w = _segment_weights(mkt)
    avg_gap = 0.0
    avg_pc = 0.0
    avg_avail = 0.0
    for s in SEGMENTS:
        w = seg_w[s]
        sub = mkt['subs'][s]
        med = sub['median']
        gap = max(0, 699 - med) if med > 0 else 0
        avg_gap += w * gap
        pcs = 0
        recs = 0
        for c in CHANNELS:
            r, q = mkt['panel'][c][s]
            recs += r
            pcs += q
        avg_pc += w * (pcs / 144.0)
        avg_avail += w * sub['avail']
    market = obs.get('market') if isinstance(obs, dict) else {}
    market = market if isinstance(market, dict) else {}
    announced = set(_to_int(x, -999) for x in (market.get('announced_deal_days') or []))
    deal_day = bool(market.get('festival')) or (day in announced)
    coupon = 0
    if deal_day and avg_gap >= 30.0 and avg_pc >= 0.52 and avg_avail >= 90.0:
        coupon = int(round(min(20.0, max(0.0, 0.10 * avg_gap))))
    elif (not deal_day) and avg_pc >= 0.78 and avg_gap >= 120.0 and avg_avail >= 110.0:
        coupon = 5
    coupon = int(_clamp(coupon, 0, 25))
    fit_s = 0.0
    proof_s = 0.0
    deal_s = 0.0
    for s in SEGMENTS:
        w = seg_w[s]
        sub = mkt['subs'][s]
        fit = max(0.50, sub['fit'] / 100.0)
        av = max(0.50, sub['avail'] / 100.0)
        rec = 0
        pc = 0
        for c in CHANNELS:
            r, q = mkt['panel'][c][s]
            rec += r
            pc += q
        rec_rate = rec / 144.0
        pc_rate = pc / 144.0
        fit_s += w * AFFINITY[s]['fit'] * (fit ** 0.45)
        proof_s += w * AFFINITY[s]['proof'] * (0.86 + 0.18 * (1.0 - min(1.0, av)) + 0.10 * min(1.0, rec_rate / 0.60))
        deal_mult = 0.72 if coupon < 10 else (0.95 + 0.45 * pc_rate)
        deal_s += w * AFFINITY[s]['deal'] * deal_mult
    fit_s *= 0.97
    proof_s *= 1.03
    if fit_s >= proof_s and fit_s >= deal_s:
        landing = 'fit'
    elif deal_s >= proof_s and deal_s >= fit_s and coupon >= 10:
        landing = 'deal'
    else:
        landing = 'proof'
    return coupon, landing


def _focus_score(c, s, mkt, coupon, landing, st):
    rec, pc = mkt['panel'][c][s]
    recept = 0.05 + rec / 48.0
    heat = mkt['heat'][s] / 100.0
    sub = mkt['subs'][s]
    fit = max(0.50, sub['fit'] / 100.0)
    av = max(0.50, sub['avail'] / 100.0)
    pc_rate = pc / 48.0
    lf = AFFINITY[s][landing]
    if landing == 'fit':
        lf *= 0.88 + 0.26 * (fit ** 0.5)
    elif landing == 'proof':
        lf *= 0.92 + 0.18 * (1.0 - min(1.1, av))
    else:
        lf *= (0.55 + 0.90 * pc_rate) * (1.10 if coupon > 0 else 0.80)
    price_factor = 1.0
    med = sub['median']
    if med > 0:
        gap = (699.0 - coupon - med) / 699.0
        if gap > 0:
            price_factor -= 0.22 * pc_rate * min(1.0, gap)
        else:
            price_factor += 0.08 * pc_rate * min(0.30, -gap)
    price_factor = max(0.40, price_factor)
    v = recept * (heat ** 0.36) * (fit ** 0.15) * (av ** -0.20) * lf * price_factor
    if isinstance(st, dict):
        lift = st.get('study_lift', {}).get(c, {}).get(s)
        if lift is not None:
            v *= _clamp(1.0 + 0.70 * _to_float(lift, 0.0), 0.78, 1.30)
        try:
            cs = st['channels'][c]
            fs = cs['focus_stats'][s]
            ft = _to_float(fs.get('touches'), 0.0)
            fa = _to_float(fs.get('attr'), 0.0)
            ct = _to_float(cs.get('touches'), 0.0)
            ca = _to_float(cs.get('attr'), 0.0)
            if ft >= 400.0 and ct >= 1000.0 and ca > 0.0:
                seg_rate = (fa + 0.020 * 500.0) / (ft + 500.0)
                ch_rate = (ca + 0.020 * 3000.0) / (ct + 3000.0)
                ratio = seg_rate / max(0.001, ch_rate)
                v *= _clamp(0.78 + 0.22 * ratio, 0.78, 1.28)
        except Exception:
            pass
    return max(0.0001, v)


def _best_focus(c, mkt, coupon, landing, st):
    best = 'run'
    bestv = -1.0
    for s in SEGMENTS:
        v = _focus_score(c, s, mkt, coupon, landing, st)
        if v > bestv:
            bestv = v
            best = s
    return best, bestv


def _estimate_price(c, media, st):
    cs = st['channels'][c]
    quote = media[c]['quote']
    press = media[c]['pressure']
    actual = cs.get('avg_price_ema')
    base = quote
    if base <= 0:
        base = actual if actual is not None else 0
    if base <= 0:
        return 0
    press_est = base * max(0.55, press / 100.0)
    if actual is not None:
        est = 0.55 * actual + 0.45 * press_est
    else:
        est = 0.45 * base + 0.55 * press_est
    return max(1, int(round(est)))


def _channel_metrics(c, st, media, margin_fen):
    cs = st['channels'][c]
    n = float(cs['touches'])
    a = float(cs['attr'])
    prior = BASE_ATTR[c]
    if isinstance(st, dict):
        pr = st.get('panel_rate', {}).get(c)
        if pr is not None:
            prior = _clamp(0.40 * BASE_ATTR[c] + 0.60 * _to_float(pr, BASE_ATTR[c]), 0.003, 0.090)
    if n > 0.0:
        rate = (a + prior * PRIOR_TOUCHES[c]) / (n + PRIOR_TOUCHES[c])
    else:
        rate = prior
    inc = cs.get('inc_share')
    if inc is None:
        inc = INC_PRIOR[c]
    first = float(cs['first'])
    repeat = float(cs['repeat'])
    denom = first + repeat
    fresh = 1.0 if denom <= 0.0 else first / denom
    fresh_mult = 0.58 + 0.42 * fresh
    price = _estimate_price(c, media, st)
    if price <= 0:
        return {'rate': rate, 'inc': inc, 'fresh': fresh, 'gross_per_touch': 0.0, 'gross_roi': 0.0, 'net_roi': -1.0, 'price': 0, 'margin_per_touch': 0.0}
    inc_rate = rate * inc * fresh_mult
    margin_per_touch = inc_rate * margin_fen * _clamp(_to_float(st.get('dedup_factor'), 1.0), 0.25, 1.0)
    gross_roi = margin_per_touch / float(price)
    return {
        'rate': rate, 'inc': inc, 'fresh': fresh, 'price': price,
        'gross_per_touch': margin_per_touch, 'gross_roi': gross_roi,
        'net_roi': gross_roi - 1.0, 'margin_per_touch': margin_per_touch,
    }

def _new_state():
    ch = {}
    for c in CHANNELS:
        ch[c] = {
            'spend': 0, 'touches': 0, 'first': 0, 'repeat': 0, 'detail': 0, 'attr': 0, 'days': 0,
            'avg_price_ema': None, 'last_authorized': 0, 'last_spend': 0, 'last_touches': 0,
            'last_available': 0, 'last_bid': None, 'last_focus': None, 'no_delivery_days': 0,
            'inc_share': None, 'study_inc': {},
            'focus_stats': {s: {'touches': 0, 'attr': 0, 'spend': 0, 'first': 0, 'repeat': 0, 'days': 0} for s in SEGMENTS},
        }
    return {
        'last_day': 0, 'last_decision': None, 'last_ingested_day': 0,
        'channels': ch, 'orders_by_day': {}, 'attrs_by_day': {}, 'context_by_day': {},
        'sum_orders': 0, 'sum_returns': 0, 'sum_kept_new': 0, 'sum_revenue': 0, 'sum_attr': 0, 'dedup_factor': 1.0,
        'mature_kept': 0, 'mature_returns': 0, 'keep_rate': 0.88,
        'organic_ema': 220.0, 'orders_ema': 240.0,
        'seen_studies': set(), 'study_inc': {}, 'study_started': [],
        'study_slots': 0, 'current_study': None,
    }


def _get_state(obs):
    global STATE
    day = _to_int(obs.get('day'), 1) if isinstance(obs, dict) else 1
    if STATE is None:
        STATE = _new_state()
    elif day == 1 and STATE.get('last_day', 0) != 0:
        STATE = _new_state()
    return STATE


def _safe_dict(x):
    return x if isinstance(x, dict) else {}


def _ingest_receipt(obs, st):
    day = _to_int(obs.get('day'), 1)
    if st.get('last_ingested_day') == day:
        return
    st['last_ingested_day'] = day
    recent = _safe_dict(obs.get('recent'))
    if not recent:
        return
    prev_day = day - 1
    orders = max(0, _to_int(recent.get('orders'), 0))
    returns = max(0, _to_int(recent.get('returns'), 0))
    kept_raw = recent.get('kept_new')
    kept_new = max(0, _to_int(kept_raw, 0)) if kept_raw is not None else 0
    revenue = max(0, _to_int(recent.get('revenue_fen'), 0))
    st['sum_orders'] += orders
    st['sum_returns'] += returns
    st['sum_kept_new'] += kept_new
    st['sum_revenue'] += revenue
    # kept_new/returns are cohort completions; estimate the eventual keep rate once mature data exists.
    if kept_new > 0 or returns > 0:
        st['mature_kept'] += kept_new
        st['mature_returns'] += returns
        n = st['mature_kept'] + st['mature_returns']
        kr = (st['mature_kept'] + 12.0) / (n + 14.0)
        st['keep_rate'] = _clamp(kr, 0.62, 0.985)
    all_ch = _safe_dict(recent.get('by_channel'))
    attrs = {}
    total_attr = 0
    for c in CHANNELS:
        d = _safe_dict(all_ch.get(c))
        cs = st['channels'][c]
        spend = max(0, _to_int(d.get('spend_fen'), 0))
        touches = max(0, _to_int(d.get('touches'), 0))
        first = max(0, _to_int(d.get('first_touches'), 0))
        repeat = max(0, _to_int(d.get('repeat_touches'), 0))
        detail = max(0, _to_int(d.get('detail_visits'), 0))
        attr = max(0, _to_int(d.get('attributed_orders'), 0))
        attrs[c] = attr
        total_attr += attr
        focus = d.get('focus')
        if isinstance(focus, str) and focus in SEGMENTS:
            cs['last_focus'] = focus
        if touches <= 0 and spend <= 0:
            continue
        cs['spend'] += spend
        cs['touches'] += touches
        cs['first'] += first
        cs['repeat'] += repeat
        cs['detail'] += detail
        cs['attr'] += attr
        cs['days'] += 1
        cs['last_spend'] = spend
        cs['last_touches'] = touches
        cs['last_authorized'] = max(0, _to_int(d.get('authorized_fen'), cs['last_authorized']))
        if touches > 0 and spend > 0:
            p = spend / float(touches)
            cs['avg_price_ema'] = p if cs['avg_price_ema'] is None else 0.62 * cs['avg_price_ema'] + 0.38 * p
        if touches == 0 and spend > 0:
            cs['no_delivery_days'] += 1
        else:
            cs['no_delivery_days'] = 0
        if isinstance(focus, str) and focus in SEGMENTS and touches > 0:
            fs = cs['focus_stats'][focus]
            fs['touches'] += touches
            fs['attr'] += attr
            fs['spend'] += spend
            fs['first'] += first
            fs['repeat'] += repeat
            fs['days'] += 1
        bid = d.get('max_touch_bid_fen')
        if bid is not None:
            cs['last_bid'] = max(0, _to_int(bid, 0))
    st['sum_attr'] = st.get('sum_attr', 0) + total_attr
    if st.get('sum_attr', 0) > 0 and st.get('sum_orders', 0) > 0:
        st['dedup_factor'] = min(1.0, (st['sum_orders'] + 20.0) / (st['sum_attr'] + 20.0))
    st['attrs_by_day'][prev_day] = attrs
    st['orders_by_day'][prev_day] = {'orders': orders, 'returns': returns, 'kept_new': kept_new, 'revenue': revenue}
    if orders > 0:
        st['orders_ema'] = 0.72 * st['orders_ema'] + 0.28 * float(orders)
        # Rough organic estimate: subtract deduplicated incremental estimate from attributed orders.
        est_mkt = 0.0
        for c in CHANNELS:
            inc = st['channels'][c].get('inc_share')
            if inc is None:
                inc = INC_PRIOR[c]
            est_mkt += attrs[c] * inc * _to_float(st.get('dedup_factor'), 1.0)
        organic = max(35.0, float(orders) - min(float(orders) * 0.92, est_mkt))
        st['organic_ema'] = 0.82 * st['organic_ema'] + 0.18 * organic


def _study_inc_from_report(r, prior):
    tn = max(0, _to_int(r.get('treatment_n'), 0))
    cn = max(0, _to_int(r.get('control_n'), 0))
    tk = max(0, _to_int(r.get('treatment_kept'), 0))
    ck = max(0, _to_int(r.get('control_kept'), 0))
    if tn <= 0 or cn <= 0:
        return prior, 0.0
    tr = tk / float(tn)
    cr = ck / float(cn)
    if tr <= 0.0:
        raw_inc = 0.0
    else:
        raw_inc = (tr - cr) / tr
    raw_inc = _clamp(raw_inc, 0.0, 1.0)
    # Trust the experiment more when it contains more kept events.
    events = tk + ck
    trust = _clamp(events / 80.0, 0.0, 0.88)
    inc = (1.0 - trust) * prior + trust * raw_inc
    return _clamp(inc, 0.0, 0.95), trust


def _ingest_studies(obs, st):
    reports = obs.get('studies') or []
    if not isinstance(reports, list):
        reports = []
    for r in reports:
        if not isinstance(r, dict):
            continue
        c = r.get('channel')
        f = r.get('focus')
        key = (c, f, _to_int(r.get('start_day'), -1), _to_int(r.get('published_day'), -1))
        if key in st['seen_studies']:
            continue
        st['seen_studies'].add(key)
        if c not in CHANNELS or f not in SEGMENTS:
            continue
        prior = INC_PRIOR[c]
        inc, trust = _study_inc_from_report(r, prior)
        st['study_inc'].setdefault(c, {})[f] = inc
        cs = st['channels'][c]
        cs['study_inc'][f] = inc
        # Channel-level estimate: blend all studied focuses, strongly weighting the latest one.
        vals = []
        for sf, val in cs['study_inc'].items():
            vals.append(val)
        if vals:
            wavg = sum(vals) / float(len(vals))
            cur = cs.get('inc_share')
            if cur is None:
                cs['inc_share'] = _clamp(0.25 * prior + 0.75 * wavg, 0.0, 0.95)
            else:
                cs['inc_share'] = _clamp(0.45 * cur + 0.55 * wavg, 0.0, 0.95)

def _stock_projection(obs, st):
    day = _to_int(obs.get('day'), 1)
    stock = max(0, _to_int(obs.get('stock_units'), 0))
    inbound = obs.get('inbound') or []
    if not isinstance(inbound, list):
        inbound = []
    future_in = 0
    for it in inbound:
        if not isinstance(it, dict):
            continue
        d = _to_int(it.get('day'), 999)
        if d >= day:
            stock += max(0, _to_int(it.get('units'), 0))
            if d <= 35:
                future_in += max(0, _to_int(it.get('units'), 0))
    return stock, future_in


def _choose_study(obs, st, remaining_fen, day, rounds):
    busy = bool(obs.get('study_busy'))
    if busy:
        return 'none'
    if remaining_fen < STUDY_FEE_FEN + 50000:
        return 'none'
    # Studies publish after 6 observation days + 5 return days; useful only with time left.
    if day > rounds - 12:
        return 'none'
    # Prioritize channels that are likely valuable and have not been tested yet.
    # At most one study per channel; two per channel only if still unclear later.
    best = None
    bestv = -1.0
    for c in CHANNELS:
        cnt = 0
        for (ch, fo, sd, pd) in st['seen_studies']:
            if ch == c:
                cnt += 1
        started = 0
        for item in st['study_started']:
            if item.get('channel') == c and not item.get('done'):
                started += 1
        done_this_channel = cnt
        active_this = started
        # Count reports to know whether channel has been evaluated
        studied_n = len([x for x in st['study_inc'].get(c, {})]) if c in st['study_inc'] else 0
        if studied_n >= 2:
            continue
        if c == 'search':
            # Search is cheap and incremental in principle; test it too.
            base = 0.62
        elif c == 'video':
            base = 0.72
        else:
            base = 0.78
        if studied_n == 0:
            base += 0.18
        else:
            base -= 0.10
        # Later days are less valuable; reduce study attractiveness.
        base -= max(0.0, (day - 8) / 30.0)
        if base > bestv:
            bestv = base
            best = c
    if best is None or bestv <= 0:
        return 'none'
    # Do not start a study in the very first days if we cannot afford to activate the channel meaningfully.
    total_remaining = max(0, remaining_fen - STUDY_FEE_FEN)
    if total_remaining < 80000:
        return 'none'
    return best


def _channel_roi_rank(st, media, margin_fen):
    rows = []
    for c in CHANNELS:
        m = _channel_metrics(c, st, media, margin_fen)
        rows.append((m['net_roi'], c, m))
    rows.sort(reverse=True, key=lambda x: (x[0], x[1]))
    return rows


def _desired_channel_spend(c, rank_idx, st, media, margin_fen, daily_budget, day_left, stock_ratio):
    m = _channel_metrics(c, st, media, margin_fen)
    roi = m['net_roi']
    # Early phase: explore all channels with small amounts; then concentrate on proven ones.
    if day_left >= 20:
        share = {'review': 0.38, 'video': 0.38, 'search': 0.24}[c]
        if m['rate'] > 0 and m['gross_roi'] < 0.25:
            share *= 0.35
        elif m['gross_roi'] < 0.55:
            share *= 0.65
        return int(daily_budget * share)
    # Middle and late phase: size by estimated marginal return.
    if roi <= -0.25:
        share = 0.04
    elif roi <= 0.0:
        share = 0.10
    elif roi <= 0.35:
        share = 0.24
    elif roi <= 0.8:
        share = 0.42
    elif roi <= 1.5:
        share = 0.66
    else:
        share = 0.86
    if rank_idx == 0:
        share = min(0.90, share * 1.25)
    elif rank_idx == 2:
        share *= 0.62
    if stock_ratio < 0.35:
        share *= 0.55
    return int(daily_budget * share)


def _apply_spend_floor_and_cap(c, spend, media, remaining_fen, st, cap_remaining_by_channel=None, day_left=1):
    min_unit = max(1, media[c]['quote'])
    avail_value = media[c]['avail'] * int(max(1, media[c]['quote']))
    if avail_value > 0:
        spend = min(spend, max(min_unit, avail_value))
    if cap_remaining_by_channel is not None:
        spend = min(spend, max(0, cap_remaining_by_channel))
    spend = min(spend, max(0, remaining_fen))
    if spend < min_unit and avail_value > 0 and remaining_fen >= min_unit:
        spend = 0
    return int(max(0, spend))

def _select_study_channel(obs, st, media, remaining_fen, day, rounds, metrics=None):
    if bool(obs.get('study_busy')):
        return 'none'
    if day > rounds - 12:
        return 'none'
    if remaining_fen < STUDY_FEE_FEN + 40000:
        return 'none'
    studied = set()
    for item in st.get('seen_studies', set()):
        if item and item[0] in CHANNELS:
            studied.add(item[0])
    candidates = [c for c in CHANNELS if c not in studied and media[c]['avail'] > 0 and media[c]['quote'] > 0]
    if not candidates:
        return 'none'
    if not studied:
        for _c in ('review', 'video', 'search'):
            if _c in candidates:
                return _c
        # First study fallback: pick the channel with the largest plausible gross-profit pool.
        # This usually selects the channel that will receive the largest budget.
        best = candidates[0]
        bestv = -1.0
        for c in candidates:
            m = metrics.get(c, {}) if isinstance(metrics, dict) else {}
            gr = max(0.0, _to_float(m.get('gross_roi'), 0.0))
            pool = min(20000.0, float(media[c]['avail']))
            # A small uncertainty bonus for search: its incrementality is the most likely to be over-claimed.
            unc = 1.18 if c == 'search' else 1.0
            v = max(0.02, gr) * pool * unc
            if v > bestv:
                bestv = v
                best = c
        return best
    # Later study: learn about the next-most-valuable channel not yet tested.
    best = candidates[0]
    bestv = -1.0
    for c in candidates:
        m = metrics.get(c, {}) if isinstance(metrics, dict) else {}
        gr = max(0.0, _to_float(m.get('gross_roi'), 0.0))
        pool = min(20000.0, float(media[c]['avail']))
        v = max(0.02, gr) * pool
        if v > bestv:
            bestv = v
            best = c
    return best


def _inventory_context(obs, st):
    day = _to_int(obs.get('day'), 1)
    raw_stock = max(0, _to_int(obs.get('stock_units'), 0))
    inbound = obs.get('inbound') or []
    if not isinstance(inbound, list):
        inbound = []
    stock_now = raw_stock
    stock_to35 = raw_stock
    for it in inbound:
        if not isinstance(it, dict):
            continue
        d = _to_int(it.get('day'), 999)
        u = max(0, _to_int(it.get('units'), 0))
        if d <= day:
            stock_now += u
        if day <= d <= 35:
            stock_to35 += u
        elif d <= day:
            stock_to35 += u
    days_to_sell = max(1, 36 - day)
    organic = max(25.0, _to_float(st.get('organic_ema'), 220.0))
    expected_organic = organic * days_to_sell
    coverage = stock_to35 / max(1.0, expected_organic)
    return stock_now, stock_to35, coverage, organic


def _inventory_factor(coverage, stock_now):
    if stock_now <= 0:
        return 0.0
    if coverage <= 0.85:
        return 0.0
    if coverage < 1.35:
        return _clamp((coverage - 0.85) / 0.50, 0.0, 1.0)
    return 1.0


def _panel_rate_priors(mkt):
    out = {}
    try:
        sw = _segment_weights(mkt)
    except Exception:
        sw = {seg: 1.0 / len(SEGMENTS) for seg in SEGMENTS}
    for c in CHANNELS:
        avg = 0.0
        best = 0.0
        for s in SEGMENTS:
            rec = mkt['panel'][c][s][0] / 48.0
            avg += sw.get(s, 1.0 / len(SEGMENTS)) * rec
            if rec > best:
                best = rec
        blended_rec = 0.55 * avg + 0.45 * best
        panel_prior = 0.003 + 0.060 * blended_rec
        base = BASE_ATTR.get(c, 0.02)
        out[c] = _clamp(0.42 * base + 0.58 * panel_prior, 0.003, 0.085)
    return out


def _allocate_media(st, media, metrics, daily_budget, study_ch, current_study, day, stock_now):
    search_studied = False
    search_inc = None
    try:
        si = st.get('study_inc', {}).get('search', {})
        if isinstance(si, dict) and si:
            search_studied = True
            search_inc = sum(si.values()) / float(len(si))
    except Exception:
        pass
    raw = {}
    for c in CHANNELS:
        m = metrics[c]
        avail = media[c]['avail']
        if avail <= 0 or media[c]['quote'] <= 0:
            raw[c] = 0.0
            continue
        gr = max(0.0, _to_float(m.get('gross_roi'), 0.0))
        ne = gr - 1.0
        if day <= 5:
            base = max(0.03, min(4.0, gr if gr > 0 else 0.04))
        else:
            base = min(4.0, ne + 0.25) if ne > 0 else 0.0
            if base <= 0.0 and day <= 13:
                base = 0.012
        if c == 'search':
            if not search_studied:
                base *= 0.28
            elif search_inc is not None:
                if search_inc < 0.15:
                    base *= 0.20
                elif search_inc < 0.30:
                    base *= 0.55
                elif search_inc > 0.55:
                    base *= 1.15
        cs = st['channels'][c]
        if _to_int(cs.get('no_delivery_days'), 0) >= 2:
            base *= 0.50
        cap_cost = avail * max(1.0, _to_float(m.get('price'), media[c]['quote']))
        cap_frac = _clamp(cap_cost / max(1.0, float(daily_budget)), 0.0, 1.0)
        raw[c] = base * (0.40 + 0.60 * cap_frac)
    # Before search has been studied, do not let brand search dominate the budget.
    if not search_studied:
        other = sum(raw.get(c, 0.0) for c in CHANNELS if c != 'search')
        if raw.get('search', 0.0) > 0.0:
            if other <= 0.0:
                raw['search'] = 0.0
            else:
                raw['search'] = min(raw['search'], (0.18 / 0.82) * other)
    # Keep enough support on an active study channel so the treatment group is really exposed.
    floor_ch = None
    if isinstance(current_study, dict):
        floor_ch = current_study.get('channel')
    if study_ch in CHANNELS:
        floor_ch = study_ch
    if floor_ch in CHANNELS and media[floor_ch]['avail'] > 0 and media[floor_ch]['quote'] > 0:
        min_w = 0.12 if (floor_ch == 'search' and not search_studied) else 0.20
        total_raw = sum(raw.get(c, 0.0) for c in CHANNELS)
        if total_raw <= 0.0:
            raw[floor_ch] = 0.10
            total_raw = 0.10
        other = total_raw - raw.get(floor_ch, 0.0)
        if other > 0.0:
            need = (min_w / (1.0 - min_w)) * other
            if raw.get(floor_ch, 0.0) < need:
                raw[floor_ch] = need
        else:
            raw[floor_ch] = max(raw.get(floor_ch, 0.0), 0.10)
    total_raw = sum(raw.get(c, 0.0) for c in CHANNELS)
    if total_raw <= 0.0 or daily_budget <= 0 or stock_now <= 0:
        return {c: 0 for c in CHANNELS}
    weights = {c: raw.get(c, 0.0) / total_raw for c in CHANNELS}
    max_auth = {}
    for c in CHANNELS:
        est = max(1.0, _to_float(metrics[c].get('price'), media[c]['quote']))
        cap_by_avail = int(media[c]['avail'] * est * 1.35)
        max_auth[c] = max(0, min(int(daily_budget), cap_by_avail))
    auth = {}
    for c in CHANNELS:
        auth[c] = min(int(daily_budget * weights[c]), max_auth[c])
    for _ in range(3):
        leftover = int(daily_budget - sum(auth.values()))
        if leftover <= 0:
            break
        rooms = {}
        for c in CHANNELS:
            room = max_auth[c] - auth[c]
            if room > 0 and weights[c] > 0.0:
                rooms[c] = room
        if not rooms:
            break
        for c in sorted(rooms.keys(), key=lambda x: weights[x], reverse=True):
            add = min(rooms[c], leftover)
            if add <= 0:
                continue
            auth[c] += add
            leftover -= add
            if leftover <= 0:
                break
    for c in CHANNELS:
        auth[c] = max(0, int(auth[c]))
    return auth


def _max_bid_fen(c, media, st, metrics):
    quote = media[c]['quote']
    if quote <= 0:
        return 0
    pressure = max(50, _to_int(media[c].get('pressure'), 100))
    market_cap = max(quote * 1.50, quote * 1.25 * (pressure / 100.0))
    cap = min(quote * 3.00, market_cap)
    mt = _to_float(metrics.get('margin_per_touch'), 0.0)
    if mt > 0.0:
        cap = min(cap, mt * 1.20)
    # Never make the cap so tight that a normal reference-price delivery cannot occur.
    cap = max(cap, quote * 1.10)
    return int(max(1, round(cap)))


def _decide_impl(observation):
    obs = observation if isinstance(observation, dict) else {}
    st = _get_state(obs)
    day = max(1, _to_int(obs.get('day'), 1))
    rounds = max(1, _to_int(obs.get('rounds'), 28))
    remaining = max(0, _to_int(obs.get('remaining_fen'), DEFAULT_BUDGET_FEN))
    market = obs.get('market') if isinstance(obs.get('market'), dict) else {}
    media = _extract_media(market)
    mkt = _extract_market(market)
    if st.get('last_ingested_day') != day:
        try:
            _ingest_receipt(obs, st)
        except Exception:
            pass
        try:
            _ingest_studies(obs, st)
        except Exception:
            pass
    # Keep focus scoring in sync with newly published study results.
    try:
        for c, d in st.get('study_inc', {}).items():
            if isinstance(d, dict):
                st.setdefault('study_lift', {}).setdefault(c, {}).update(d)
    except Exception:
        pass
    try:
        st['panel_rate'] = _panel_rate_priors(mkt)
    except Exception:
        pass
    # Expire or clear a completed study lock.
    cur = st.get('current_study')
    if isinstance(cur, dict):
        s0 = _to_int(cur.get('start_day'), day)
        if day > s0 + 11:
            st['current_study'] = None
            cur = None
        elif day > s0 + 5 and not bool(obs.get('study_busy')):
            st['current_study'] = None
            cur = None
    coupon, landing = _choose_offer(obs, mkt, st, day, rounds)
    margin_fen = _expected_margin_fen(coupon, max(0.55, _to_float(st.get('keep_rate'), 0.88)))
    metrics = {}
    for c in CHANNELS:
        try:
            metrics[c] = _channel_metrics(c, st, media, margin_fen)
        except Exception:
            metrics[c] = {'rate': BASE_ATTR.get(c, 0.02), 'inc': INC_PRIOR.get(c, 0.4), 'fresh': 1.0,
                          'gross_per_touch': 0.0, 'gross_roi': 0.0, 'net_roi': -1.0, 'price': max(1, media[c]['quote']),
                          'margin_per_touch': 0.0}
    stock_now, stock_to35, coverage, organic = _inventory_context(obs, st)
    inv_factor = _inventory_factor(coverage, stock_now)
    days_left = max(1, rounds - day + 1)
    # Study scheduling: test search first, then one of the other channels.
    study = _select_study_channel(obs, st, media, remaining, day, rounds, metrics)
    if stock_now <= 0 or inv_factor <= 0.02:
        study = 'none'
    study_fee = STUDY_FEE_FEN if study != 'none' else 0
    if study != 'none' and remaining - study_fee < 10000:
        study = 'none'
        study_fee = 0
    media_remaining = max(0, remaining - study_fee)
    daily_budget = int((media_remaining / float(days_left)) * inv_factor)
    # Early days are exploratory: do not commit the full average daily budget
    # before channel response and incrementality have been observed.
    if day <= 3:
        daily_budget = int(daily_budget * 0.35)
    elif day <= 7:
        daily_budget = int(daily_budget * 0.55)
    elif day <= 12:
        daily_budget = int(daily_budget * 0.80)
    daily_budget = min(daily_budget, 2000000)
    try:
        market_now = obs.get('market') if isinstance(obs.get('market'), dict) else {}
        ann = set(_to_int(x, -999) for x in (market_now.get('announced_deal_days') or []))
        if bool(market_now.get('festival')) or day in ann:
            daily_budget = int(daily_budget * 1.25)
    except Exception:
        pass
    try:
        cc = obs.get('category_cycle')
        if isinstance(cc, dict):
            idx = _to_int(cc.get('index'), 100)
            if idx >= 108:
                daily_budget = int(daily_budget * 1.10)
            elif idx <= 92:
                daily_budget = int(daily_budget * 0.90)
    except Exception:
        pass
    if study != 'none' and daily_budget < 12000:
        study = 'none'
        study_fee = 0
        media_remaining = remaining
        daily_budget = int((media_remaining / float(days_left)) * inv_factor)
    # Per-channel focus, with study-window locks.
    seg_w = _segment_weights(mkt)
    default_focus = 'run'
    best_w = -1.0
    for s in SEGMENTS:
        if seg_w.get(s, 0.0) > best_w:
            best_w = seg_w.get(s, 0.0)
            default_focus = s
    channel_focus = {}
    for c in CHANNELS:
        try:
            fcs, _ = _best_focus(c, mkt, coupon, landing, st)
        except Exception:
            fcs = default_focus
        channel_focus[c] = fcs
    locked_focus = None
    if isinstance(st.get('current_study'), dict):
        cs_study = st['current_study']
        s0 = _to_int(cs_study.get('start_day'), day)
        if s0 <= day <= s0 + 5:
            ch = cs_study.get('channel')
            fo = cs_study.get('focus')
            if ch in CHANNELS and fo in SEGMENTS:
                channel_focus[ch] = fo
                locked_focus = (ch, fo)
    # If a new study is selected today, lock this channel's current focus.
    new_lock_day = None
    if study != 'none' and study in CHANNELS:
        st['current_study'] = {'channel': study, 'focus': channel_focus.get(study, default_focus),
                               'start_day': day, 'rounds': 6}
        new_lock_day = day
        locked_focus = (study, channel_focus.get(study, default_focus))
    auth = _allocate_media(st, media, metrics, daily_budget, study, st.get('current_study'), day, stock_now)
    # Cancel a study if its channel is receiving no meaningful support.
    if study != 'none' and auth.get(study, 0) <= 0:
        study = 'none'
        study_fee = 0
        if new_lock_day == day and isinstance(st.get('current_study'), dict):
            st['current_study'] = None
    if daily_budget <= 0 or stock_now <= 0 or inv_factor <= 0.02:
        auth = {c: 0 for c in CHANNELS}
        study = 'none'
    if study != 'none' and locked_focus is not None and locked_focus[0] == study:
        channel_focus[study] = locked_focus[1]
    bids = {}
    active_study_ch = None
    if isinstance(st.get('current_study'), dict) and study in CHANNELS:
        active_study_ch = study
    for c in CHANNELS:
        if auth.get(c, 0) <= 0:
            continue
        try:
            cap = _max_bid_fen(c, media, st, metrics[c])
        except Exception:
            cap = max(1, media[c]['quote'])
        if c == active_study_ch:
            cap = max(cap, int(round(media[c]['quote'] * 1.05)))
        bids[c] = max(0, int(cap))
    action = {
        'spend_fen': {c: int(max(0, auth.get(c, 0))) for c in CHANNELS},
        'focus': default_focus,
        'landing': landing,
        'coupon_yuan': int(_clamp(int(coupon), 0, 699)),
        'channel_focus': {c: channel_focus.get(c, default_focus) for c in CHANNELS},
        'study': study if study in CHANNELS else 'none',
    }
    if bids:
        action['max_touch_bid_fen'] = bids
    st['last_day'] = day
    st['last_decision'] = {k: (dict(v) if isinstance(v, dict) else v) for k, v in action.items()}
    return action


def _sanitize_action(action):
    if not isinstance(action, dict) or not action:
        return {}
    focus = action.get('focus')
    if focus not in SEGMENTS:
        focus = 'run'
    landing = action.get('landing')
    if landing not in ('fit', 'proof', 'deal'):
        landing = 'proof'
    coupon = int(_clamp(_to_int(action.get('coupon_yuan'), 0), 0, 699))
    spend_in = action.get('spend_fen') if isinstance(action.get('spend_fen'), dict) else {}
    spend = {c: max(0, _to_int(spend_in.get(c), 0)) for c in CHANNELS}
    cf_in = action.get('channel_focus') if isinstance(action.get('channel_focus'), dict) else {}
    cf = {}
    for c in CHANNELS:
        v = cf_in.get(c)
        cf[c] = v if v in SEGMENTS else focus
    study = action.get('study')
    if study not in CHANNELS:
        study = 'none'
    out = {'spend_fen': spend, 'focus': focus, 'landing': landing,
           'coupon_yuan': coupon, 'channel_focus': cf, 'study': study}
    if isinstance(action.get('max_touch_bid_fen'), dict):
        mb = {}
        for c in CHANNELS:
            if c in action['max_touch_bid_fen']:
                mb[c] = max(0, _to_int(action['max_touch_bid_fen'].get(c), 0))
        if mb:
            out['max_touch_bid_fen'] = mb
    return out


def decide(observation):
    try:
        return _sanitize_action(_decide_impl(observation))
    except Exception:
        return {}
