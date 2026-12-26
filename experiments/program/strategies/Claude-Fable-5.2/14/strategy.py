import math
import random
from collections import defaultdict

SEND_FEN = 38
TRIAL_FEN = 165
ROYALTY_FEN = 45
PRICE_FEN = 2900
CHANNEL = 0.96
N_FEAT = 150

_STATE = {}


def _clip(p, lo=1e-9, hi=1.0 - 1e-9):
    if p < lo:
        return lo
    if p > hi:
        return hi
    return p


def _sig(x):
    if x >= 0:
        e = math.exp(-x)
        return 1.0 / (1.0 + e)
    e = math.exp(x)
    return e / (1.0 + e)


def _logit(p):
    p = _clip(p)
    return math.log(p / (1.0 - p))


def _age_bucket(valid_to, week):
    if valid_to == -99:
        return 0
    age = week - valid_to
    if age <= 2:
        return 1
    if age <= 4:
        return 2
    if age <= 8:
        return 3
    return 4


def _gap_bucket(gap):
    if gap <= 1:
        return 0
    if gap <= 3:
        return 1
    if gap <= 6:
        return 2
    if gap <= 10:
        return 3
    if gap <= 15:
        return 4
    return 5


def _prog_bucket(progress, latest):
    if progress <= 0:
        return 4
    diff = latest - progress
    if diff <= 0:
        return 0
    if diff <= 2:
        return 1
    if diff <= 5:
        return 2
    return 3


def _recent_bucket(last_heard, week):
    if last_heard is None or last_heard < -15:
        return 0
    return 1 if week - last_heard <= 4 else 0


def _cal_ctx(cal, week, work):
    row = cal.get(week)
    if row is None:
        return 0
    return (2 if row['update'][work] else 0) + (1 if row['rival'][work] else 0)


def _latest_at(cal, week, work):
    row = cal.get(week)
    if row is not None:
        return row['latest'][work]
    best = None
    for w in cal:
        if w <= week and (best is None or w > best):
            best = w
    if best is None:
        return 1
    return cal[best]['latest'][work]


def _parse_calendar(obs):
    raw = {}
    for row in obs.get('past_calendar', []) or []:
        w = int(row[0])
        raw[w] = {'latest': (int(row[1]), int(row[2])), 'rival': (1 if row[3] else 0, 1 if row[4] else 0), 'update': (0, 0)}
    weeks = sorted(raw)
    for i in range(1, len(weeks)):
        w = weeks[i]
        pw = weeks[i - 1]
        raw[w]['update'] = (1 if raw[w]['latest'][0] > raw[pw]['latest'][0] else 0, 1 if raw[w]['latest'][1] > raw[pw]['latest'][1] else 0)
    return raw


def _record_calendar(cal, obs):
    t = int(obs['round'])
    cal[t] = {'latest': (int(obs['latest'][0]), int(obs['latest'][1])), 'rival': (1 if obs['rival_releases'][0] else 0, 1 if obs['rival_releases'][1] else 0), 'update': (1 if obs['updates'][0] else 0, 1 if obs['updates'][1] else 0)}


def _load_history(obs):
    h = defaultdict(dict)
    for row in obs.get('history', []) or []:
        h[int(row[0])][int(row[1])] = (int(row[2]), int(row[3]), int(row[4]), int(row[5]), int(row[6]))
    return h


def _feat_ids(work, age, gap, prog, orders, recent, cal, refund):
    return [0, 1 + work * 5 + age, 11 + age, 16 + gap, 22 + prog, 27 + orders, 31 + recent, 33 + cal, 37 + refund, 39 + work * 4 + cal, 47 + gap * 5 + prog, 77 + age * 4 + orders, 97 + prog * 4 + cal, 117 + recent * 5 + age, 127 + gap * 2 + recent, 139 + work * 5 + gap]


def _train_logit(rows, epochs=2, lr=0.06):
    w = [0.0] * N_FEAT
    if not rows:
        return w
    pos = sum(y for y, _ in rows)
    w[0] = _logit(_clip((pos + 0.5) / (len(rows) + 1.0), 0.001, 0.5))
    for ep in range(epochs):
        step = lr / (1.0 + 0.4 * ep)
        for y, feats in rows:
            z = 0.0
            for f in feats:
                z += w[f]
            g = y - _sig(z)
            for f in feats:
                w[f] += step * g - 0.000002 * w[f]
    return w


def _pred_row(w, feats):
    z = 0.0
    for f in feats:
        z += w[f]
    return _sig(z)


def _fit_offset_logit(pairs, prior_a, prior_w):
    a = prior_a
    for _ in range(20):
        g = -prior_w * (a - prior_a)
        h = prior_w
        for p0, y in pairs:
            q = _sig(_logit(p0) + a)
            g += y - q
            h += q * (1.0 - q)
        if h <= 1e-9:
            break
        da = g / h
        a += da
        if abs(da) < 1e-7:
            break
    return max(-1.0, min(2.5, a))


def _fit_odds_slope(pairs, a0, b0, wa, wb):
    a = a0
    b = b0
    for _ in range(20):
        ga = -wa * (a - a0)
        gb = -wb * (b - b0)
        haa = wa
        hab = 0.0
        hbb = wb
        for p0, d, y in pairs:
            q = _sig(_logit(p0) + a + b * d)
            r = y - q
            wgt = q * (1.0 - q)
            ga += r
            gb += r * d
            haa += wgt
            hab += wgt * d
            hbb += wgt * d * d
        det = haa * hbb - hab * hab
        if det <= 1e-9:
            break
        da = (ga * hbb - gb * hab) / det
        db = (gb * haa - ga * hab) / det
        a += da
        b += db
        if abs(da) + abs(db) < 1e-7:
            break
    return a, b


def _fit_add_slope(pairs, m0, s0, lam):
    n = len(pairs)
    if n == 0:
        return m0, s0
    sd = 0.0
    sd2 = 0.0
    sr = 0.0
    sdr = 0.0
    for p0, d, y in pairs:
        r = y - p0
        sd += d
        sd2 += d * d
        sr += r
        sdr += d * r
    a00 = n + lam
    a01 = sd
    a11 = sd2 + lam
    b0 = sr + lam * m0
    b1 = sdr + lam * s0
    det = a00 * a11 - a01 * a01
    if det <= 1e-9:
        return m0, s0
    m = (b0 * a11 - b1 * a01) / det
    s = (b1 * a00 - b0 * a01) / det
    return m, s


def _logloss(pairs, mode, par):
    total = 0.0
    for p0, d, y in pairs:
        if mode == 'odds':
            p = _sig(_logit(p0) + par[0] + par[1] * d)
        else:
            p = _clip(p0 + par[0] + par[1] * d, 0.001, 0.999)
        p = _clip(p, 0.001, 0.999)
        total -= y * math.log(p) + (1 - y) * math.log(1 - p)
    return total / max(1, len(pairs))


def _mean_resid(pairs, prior, strength):
    if not pairs:
        return prior
    s = 0.0
    for p0, y in pairs:
        s += y - p0
    return (s + strength * prior) / (len(pairs) + strength)


def _fit_history(obs, cal):
    work_by_id = {}
    for row in obs['listeners']:
        work_by_id[int(row[0])] = int(row[1])
    hist = _load_history(obs)
    baseline = []
    treats = []
    orders = 0
    refunds = 0
    active_weeks = 0
    active_listens = 0
    for lid, cmap in hist.items():
        work = work_by_id.get(lid)
        if work is None:
            continue
        active_to = -99
        last_heard = None
        progress = 0
        order_count = 0
        ever_refund = 0
        for wk in range(-15, 1):
            row = cmap.get(wk)
            if row is None:
                heard = msg = paid = refund = revoke = 0
            else:
                heard, msg, paid, refund, revoke = row
            if paid > 0:
                orders += 1
                if refund:
                    refunds += 1
            if active_to >= wk:
                active_weeks += 1
                if heard > 0:
                    active_listens += 1
            if active_to < wk:
                age = _age_bucket(active_to, wk)
                gap = 999 if last_heard is None else wk - last_heard
                latest = _latest_at(cal, wk, work)
                feats = _feat_ids(work, age, _gap_bucket(gap), _prog_bucket(progress, latest), min(order_count, 3), _recent_bucket(last_heard, wk), _cal_ctx(cal, wk, work), ever_refund)
                y = 1 if (paid > 0 and refund == 0) else 0
                if msg == 0:
                    baseline.append((y, feats))
                else:
                    likely_trial = 1 if (msg == 2 and paid == 0 and heard > 0) else 0
                    d_obs = 29 - paid if (msg == 2 and paid > 0 and paid < 29) else None
                    treats.append((msg, y, feats, likely_trial, d_obs))
            if heard > 0:
                last_heard = wk
                progress = heard
            if paid > 0:
                if refund:
                    ever_refund = 1
                else:
                    active_to = max(active_to, wk + 3)
                    order_count += 1
    bw = _train_logit(baseline)
    plain_pairs = []
    offer_pairs = []
    known_disc = []
    for msg, y, feats, likely_trial, d_obs in treats:
        if msg == 2 and likely_trial:
            continue
        p0 = _clip(_pred_row(bw, feats), 0.002, 0.75)
        if msg == 1:
            plain_pairs.append((p0, y))
        elif msg == 2:
            offer_pairs.append((p0, y))
            if d_obs is not None:
                known_disc.append(d_obs)
    median_d = 10
    if known_disc:
        known_disc.sort()
        median_d = known_disc[len(known_disc) // 2]
    a_plain = _fit_offset_logit(plain_pairs, 0.35, 25.0)
    m_plain = _mean_resid(plain_pairs, 0.012, 25.0)
    if offer_pairs:
        a_offer = _fit_offset_logit(offer_pairs, a_plain, 25.0)
        m_offer = _mean_resid(offer_pairs, m_plain, 25.0)
        b_lo = max(0.0, min(0.02, (a_offer - a_plain) / max(1.0, float(median_d))))
        s_add = max(0.0, min(0.02, (m_offer - m_plain) / max(1.0, float(median_d))))
    else:
        b_lo = 0.002
        s_add = 0.0015
    eval_pairs = [(p0, 0, y) for p0, y in plain_pairs] + [(p0, median_d, y) for p0, y in offer_pairs]
    mode = 'odds'
    if eval_pairs:
        lo = _logloss(eval_pairs, 'odds', (a_plain, b_lo))
        la = _logloss(eval_pairs, 'add', (m_plain, s_add))
        if la < lo:
            mode = 'add'
    refund_rate = _clip((refunds + 4.0) / (orders + 100.0), 0.0, 0.2)
    listen_rate = _clip((active_listens + 10.0) / (active_weeks + 20.0), 0.2, 0.8)
    return {'bw': bw, 'mode': mode, 'a': a_plain, 'b': b_lo, 'm': m_plain, 's': s_add, 'a_prior': a_plain, 'b_prior': b_lo, 'm_prior': m_plain, 's_prior': s_add, 'median_d': median_d, 'refund_rate': refund_rate, 'listen_rate': listen_rate, 'trial_lift4': None}

def _ind_stats(obs, cal):
    work = {int(r[0]): int(r[1]) for r in obs['listeners']}
    hist = _load_history(obs)
    out = {}
    for lid, cmap in hist.items():
        w = work.get(lid)
        if w is None:
            continue
        active_to = -99
        n = 0
        y = 0
        for wk in range(-15, 1):
            row = cmap.get(wk)
            if row is None:
                heard = msg = paid = refund = revoke = 0
            else:
                heard, msg, paid, refund, revoke = row
            if active_to < wk and msg == 0:
                n += 1
                if paid > 0 and refund == 0:
                    y += 1
            if paid > 0 and refund == 0:
                active_to = max(active_to, wk + 3)
        if n >= 5:
            out[lid] = (n, y)
    return out


def _init_state(obs):
    cal = _parse_calendar(obs)
    model = _fit_history(obs, cal)
    _record_calendar(cal, obs)
    hist = _load_history(obs)
    ind = _ind_stats(obs, cal)
    model['a_hist'] = model['a']
    model['b_hist'] = model['b']
    model['m_hist'] = model['m']
    model['s_hist'] = model['s']
    model['mode_hist'] = model['mode']
    model['a_plain'] = model['a']
    model['a_offer'] = model['a']
    model['b'] = model['b']
    model['m_plain'] = model['m']
    model['m_offer'] = model['m']
    model['s'] = model['s']
    state = {
        'round': int(obs['round']),
        'cal': cal,
        'model': model,
        'hist': hist,
        'ind': ind,
        'cur': {},
        'calib_shift': 0.0,
        'online_plain': [],
        'online_offer': [],
        'online_base': [],
        'trial_pending': [],
        'trial_seen': 0,
        'trial_conv': 0,
        'last_meta': {},
        'last_p0_all': {},
        'contact_count': defaultdict(int),
    }
    _refresh_cur(state, obs)
    return state


def _refresh_cur(state, obs):
    cur = {}
    for row in obs['listeners']:
        lid = int(row[0])
        cur[lid] = {'id': lid, 'work': int(row[1]), 'last': int(row[2]),
                    'progress': int(row[3]), 'valid': int(row[4]),
                    'auth': int(row[5]), 'contact': int(row[6])}
    state['cur'] = cur


def _feats_current(state, lid, t):
    row = state['cur'].get(lid)
    if row is None:
        return None
    work = row['work']
    valid = row['valid']
    last = row['last']
    age = _age_bucket(valid, t)
    gap = 999 if last < -15 else t - last
    latest = _latest_at(state['cal'], t, work)
    prog = _prog_bucket(row['progress'], latest)
    cmap = state['hist'].get(lid, {})
    orders = 0
    refund = 0
    for w, r in cmap.items():
        if r[2] > 0:
            if r[3]:
                refund = 1
            else:
                orders += 1
    return _feat_ids(work, age, _gap_bucket(gap), prog, min(orders, 3),
                     _recent_bucket(None if last < -15 else last, t),
                     _cal_ctx(state['cal'], t, work), refund)


def _p0_current(state, lid, t):
    row = state['cur'].get(lid)
    if row is None:
        return 0.01
    feats = _feats_current(state, lid, t)
    if feats is None:
        return 0.01
    p = _clip(_pred_row(state['model']['bw'], feats), 0.0015, 0.80)
    n, y = state['ind'].get(lid, (0, 0))
    if n >= 6:
        p_ind = _clip((y + 8.0 * p) / (n + 8.0), 0.002, 0.8)
        wgt = 0.35 * min(1.0, n / 20.0)
        p = _sig((1.0 - wgt) * _logit(p) + wgt * _logit(p_ind))
    p = _sig(_logit(p) + state.get('calib_shift', 0.0))
    return _clip(p, 0.0015, 0.85)


def _treat_q(state, p0, trial, d):
    if trial:
        return 0.0
    m = state['model']
    # The plain-message intercept is shared: a 0-yuan offer is just a plain
    # message, and discounts only add the slope term.
    if m['mode'] == 'odds':
        q = _sig(_logit(p0) + m['a_plain'] + m['b'] * max(0, d))
    else:
        q = p0 + m['m_plain'] + m['s'] * max(0, d)
    return _clip(q, 0.001, 0.97)


def _base_margin(state):
    lr = state['model'].get('listen_rate', 0.5)
    return 29.0 * 96.0 - 4.0 * 45.0 * lr


def _disc_margin(state, d):
    lr = state['model'].get('listen_rate', 0.5)
    return (29.0 - d) * 96.0 - 4.0 * 45.0 * lr


def _plain_value(state, p0):
    q = _treat_q(state, p0, False, 0)
    return (q - p0) * _base_margin(state) - SEND_FEN


def _disc_value(state, p0, d):
    q = _treat_q(state, p0, False, d)
    return q * _disc_margin(state, d) - p0 * _base_margin(state) - SEND_FEN


def _trial_raw_rate(state):
    return _clip((state['trial_conv'] + 20.0 * 0.085) / (state['trial_seen'] + 20.0), 0.01, 0.5)


def _trial_value(state, p0, t):
    rate = _trial_raw_rate(state)
    h = min(4, max(1, 12 - t))
    nat = 1.0 - (1.0 - p0) ** h
    effect = max(0.0, rate - nat)
    return effect * _base_margin(state) - TRIAL_FEN - SEND_FEN

def _update_feedback(state, obs):
    t = int(obs.get('round', 1))
    if t <= 1:
        return
    events = obs.get('events', []) or []
    meta = state.get('last_meta', {}) or {}
    paid = {}
    for row in events:
        lid = int(row[0])
        paid[lid] = 1 if (int(row[7]) > 0 and int(row[8]) == 0) else 0
    # Resolve trial exposures after two weeks.
    kept = []
    for item in state.get('trial_pending', []):
        lid = item[0]
        sent = item[1]
        if paid.get(lid, 0):
            state['trial_conv'] += 1
            state['trial_seen'] += 1
        elif t - sent >= 2:
            state['trial_seen'] += 1
        else:
            kept.append(item)
    state['trial_pending'] = kept
    fail = state.get('fail_streak')
    if fail is None:
        fail = defaultdict(int)
        state['fail_streak'] = fail
    for row in events:
        lid = int(row[0])
        if int(row[1]) == 0:
            continue
        m = meta.get(lid)
        if not m:
            continue
        p0 = _clip(float(m.get('p0', 0.03)))
        trial = bool(m.get('trial', False))
        d = int(m.get('d', 0))
        y = paid.get(lid, 0)
        if trial:
            continue
        if y:
            fail[lid] = 0
        else:
            fail[lid] = min(3, int(fail.get(lid, 0)) + 1)
        if d <= 0:
            state['online_plain'].append((p0, y))
        else:
            state['online_offer'].append((p0, d, y))
    model = state['model']
    if state.get('online_plain'):
        model['a_plain'] = _fit_offset_logit(state['online_plain'], model['a_hist'], 60.0)
        if model['mode'] == 'add':
            mp, _ = _fit_add_slope([(p, 0.0, y) for p, y in state['online_plain']], model['m_hist'], 0.0, 60.0)
            model['m_plain'] = mp
    if state.get('online_offer'):
        if model['mode'] == 'odds':
            a_off, b = _fit_odds_slope(state['online_offer'], model['a_hist'], model['b_hist'], 60.0, 30.0)
            model['a_offer'] = a_off
            model['b'] = max(0.0, min(0.03, b))
        else:
            mo, s = _fit_add_slope(state['online_offer'], model['m_hist'], model['s_hist'], 60.0)
            model['m_offer'] = mo
            model['s'] = max(0.0, min(0.03, s))
            if state.get('online_plain'):
                mp, _ = _fit_add_slope([(p, 0.0, y) for p, y in state['online_plain']], model['m_hist'], 0.0, 60.0)
                model['m_plain'] = mp
    if len(state.get('online_plain', [])) + len(state.get('online_offer', [])) >= 200:
        pairs = [(p, 0.0, y) for p, y in state['online_plain']] + list(state['online_offer'])
        lo = _logloss(pairs, 'odds', (model['a_plain'], model['b']))
        la = _logloss(pairs, 'add', (model['m_plain'], model['s']))
        if la + 0.01 < lo:
            model['mode'] = 'add'
        elif lo + 0.01 < la:
            model['mode'] = 'odds'


def _trial_value2(state, p0, t):
    if state.get('trial_seen', 0) >= 8:
        rate = (state.get('trial_conv', 0) + 1.0) / (state.get('trial_seen', 0) + 10.0)
        effect = max(-0.05, min(0.30, rate - 0.06))
    else:
        effect = 0.015
    h = min(4, max(1, 12 - t))
    effect_h = effect * h / 4.0
    lr = state['model'].get('listen_rate', 0.5)
    return effect_h * _base_margin(state) - TRIAL_FEN - SEND_FEN - ROYALTY_FEN * lr

def _choose_action(obs, state):
    t = int(obs['round'])
    rng = random.Random(9001 + t)
    if t <= 2:
        trial_frac = 0.030
        explore_frac = 0.10
    elif t <= 5:
        trial_frac = 0.015
        explore_frac = 0.05
    else:
        trial_frac = 0.0
        explore_frac = 0.02
    # Trial exploration is capped so the learning cost stays bounded.
    if state.get('trial_seen', 0) + len(state.get('trial_pending', [])) >= 400:
        trial_frac = 0.0
    disc_grid = [2, 4, 6, 8, 10, 12, 14, 16, 20]
    batches = defaultdict(list)
    meta = {}
    p0_map = {}
    eligible = 0
    for row in obs['listeners']:
        lid = int(row[0])
        work = int(row[1])
        valid = int(row[4])
        auth = int(row[5])
        contact = int(row[6])
        if not auth or not contact:
            continue
        if valid >= t:
            continue
        eligible += 1
        p0 = _p0_current(state, lid, t)
        p0_map[lid] = p0
        v_plain = _plain_value(state, p0)
        best_d = 0
        best_v = v_plain
        for d in disc_grid:
            vd = _disc_value(state, p0, d)
            if vd > best_v:
                best_v = vd
                best_d = d
        # Explore alternative discount levels on a small fraction of listeners
        # so the discount response slope can be corrected online.
        explore = (rng.random() < explore_frac)
        if explore:
            if p0 < 0.04:
                d_alt = rng.choice([4, 8, 12, 16, 20])
            elif p0 < 0.15:
                d_alt = rng.choice([2, 4, 6, 8, 10, 12])
            else:
                d_alt = rng.choice([0, 2, 4])
            best_d = d_alt
            best_v = v_plain if d_alt == 0 else _disc_value(state, p0, d_alt)
        use_trial = False
        if p0 < 0.25 and trial_frac > 0.0 and rng.random() < trial_frac:
            use_trial = True
            best_d = 0
            best_v = _trial_value2(state, p0, t)
        if best_v <= 0.0 and not forced_trial:
            continue
        upd = bool(obs['updates'][work]) if work in (0, 1) else False
        msg = 'release' if upd else 'continue'
        if use_trial:
            key = (msg, True, 0)
            meta[lid] = {'p0': p0, 'trial': True, 'd': 0}
        else:
            key = (msg, False, int(best_d))
            meta[lid] = {'p0': p0, 'trial': False, 'd': int(best_d)}
        batches[key].append(lid)
        if use_trial:
            state['trial_pending'].append((lid, t))
    out = []
    for (msg, trial, d), ids in batches.items():
        if not ids:
            continue
        b = {'ids': ids}
        if msg:
            b['message'] = msg
        if trial:
            b['trial'] = True
        if d:
            b['discount_yuan'] = int(d)
        out.append(b)
    state['last_meta'] = meta
    state['last_p0_all'] = p0_map
    return {'batches': out}


def decide(observation):
    obs = observation
    t = int(obs.get('round', 1))
    state = _STATE.get('state')
    if state is None or t <= 1 or obs.get('history'):
        state = _init_state(obs)
        _STATE['state'] = state
    else:
        state['round'] = t
        _refresh_cur(state, obs)
        _update_feedback(state, obs)
        _record_calendar(state['cal'], obs)
    return _choose_action(obs, state)

# ---- Revised model and decision functions (later definitions override earlier ones) ----

def _fit_history(obs, cal):
    work_by_id = {int(r[0]): int(r[1]) for r in obs['listeners']}
    hist = _load_history(obs)
    baseline = []
    treats = []
    trial_candidates = []
    orders = 0
    refunds = 0
    active_weeks = 0
    active_listens = 0
    for lid, cmap in hist.items():
        work = work_by_id.get(lid)
        if work is None:
            continue
        active_to = -99
        last_heard = None
        progress = 0
        order_count = 0
        ever_refund = 0
        for wk in range(-15, 1):
            row = cmap.get(wk)
            if row is None:
                heard = msg = paid = refund = revoke = 0
            else:
                heard, msg, paid, refund, revoke = row
            if paid > 0:
                orders += 1
                if refund:
                    refunds += 1
            if active_to >= wk:
                active_weeks += 1
                if heard > 0:
                    active_listens += 1
            if active_to < wk:
                age = _age_bucket(active_to, wk)
                gap = 999 if last_heard is None else wk - last_heard
                latest = _latest_at(cal, wk, work)
                feats = _feat_ids(work, age, _gap_bucket(gap), _prog_bucket(progress, latest),
                                  min(order_count, 3), _recent_bucket(last_heard, wk),
                                  _cal_ctx(cal, wk, work), ever_refund)
                y = 1 if (paid > 0 and refund == 0) else 0
                if msg == 0:
                    baseline.append((y, feats))
                elif msg == 2 and paid == 0 and heard > 0:
                    # Expired, offered something, listened free: this is a trial.
                    if wk <= -4:
                        trial_candidates.append((wk, lid, feats))
                else:
                    if msg == 2:
                        if paid > 0:
                            d_obs = max(0, min(28, 29 - int(paid)))
                        else:
                            d_obs = None
                    else:
                        d_obs = 0
                    treats.append((msg, y, feats, d_obs, wk, work, lid))
            if heard > 0:
                last_heard = wk
                progress = heard
            if paid > 0:
                if refund:
                    ever_refund = 1
                else:
                    active_to = max(active_to, wk + 3)
                    order_count += 1
    bw = _train_logit(baseline)

    # Infer discounts for historical offer messages whose recipients did not buy.
    known_cell = defaultdict(list)
    all_known = []
    for msg, y, feats, d_obs, wk, work, lid in treats:
        if msg == 2 and d_obs is not None:
            known_cell[(wk, work)].append(d_obs)
            known_cell[(wk, 1 - work)].append(d_obs)
            all_known.append(d_obs)
    all_known.sort()
    fallback = all_known[len(all_known) // 2] if all_known else 8
    plain_pairs = []
    offer_pairs = []
    for msg, y, feats, d_obs, wk, work, lid in treats:
        p0 = _clip(_pred_row(bw, feats), 0.002, 0.75)
        if msg == 1:
            plain_pairs.append((p0, y))
        else:
            if d_obs is None:
                vals = known_cell.get((wk, work)) or known_cell.get((wk, 1 - work)) or [fallback]
                vals = sorted(vals)
                d_eff = vals[len(vals) // 2]
            else:
                d_eff = d_obs
            offer_pairs.append((p0, d_eff, y))

    a_plain = _fit_offset_logit(plain_pairs, 0.25, 30.0)
    m_plain = _mean_resid(plain_pairs, 0.010, 30.0)
    if offer_pairs:
        a_offer, b_odds = _fit_odds_slope(offer_pairs, a_plain, 0.002, 30.0, 15.0)
        m_offer, s_add = _fit_add_slope(offer_pairs, m_plain, 0.0015, 30.0)
    else:
        a_offer, b_odds = a_plain, 0.002
        m_offer, s_add = m_plain, 0.0015
    # Compare logistic and additive treatment models on historical obs.
    mode = 'odds'
    if plain_pairs or offer_pairs:
        def _total_ll(par_plain, par_offer):
            n = 0
            s = 0.0
            for p0, y in plain_pairs:
                p = _sig(_logit(p0) + par_plain) if mode == 'odds' else _clip(p0 + par_plain, 0.001, 0.999)
                s -= y * math.log(p) + (1 - y) * math.log(1 - p)
                n += 1
            for p0, d, y in offer_pairs:
                p = (_sig(_logit(p0) + par_offer[0] + par_offer[1] * d)
                     if mode == 'odds' else _clip(p0 + par_offer[0] + par_offer[1] * d, 0.001, 0.999))
                s -= y * math.log(p) + (1 - y) * math.log(1 - p)
                n += 1
            return s / max(1, n)
        mode = 'odds'
        lo = _total_ll(a_plain, (a_offer, b_odds))
        mode = 'add'
        la = _total_ll(m_plain, (m_offer, s_add))
        mode = 'odds' if lo <= la + 0.003 else 'add'

    # Historical trial lift: compare 4-week conversion of trial recipients with
    # the natural 4-week conversion predicted by the baseline model.
    trial_conv_sum = 0.0
    trial_nat_sum = 0.0
    trial_n = 0
    if trial_candidates:
        for wk, lid, feats in trial_candidates:
            p0 = _clip(_pred_row(bw, feats), 0.002, 0.75)
            nat = 1.0 - (1.0 - p0) ** 4
            cmap = hist.get(lid, {})
            conv = 0
            for j in range(1, 5):
                r = cmap.get(wk + j)
                if r is not None and r[2] > 0 and r[3] == 0:
                    conv = 1
                    break
            trial_conv_sum += conv
            trial_nat_sum += nat
            trial_n += 1
    prior_eff = 0.02
    trial_lift = (trial_conv_sum - trial_nat_sum + 10.0 * prior_eff) / (trial_n + 10.0)
    trial_lift = max(-0.05, min(0.35, trial_lift))

    refund_rate = _clip((refunds + 4.0) / (orders + 100.0), 0.0, 0.20)
    listen_rate = _clip((active_listens + 10.0) / (active_weeks + 20.0), 0.2, 0.8)
    return {
        'bw': bw, 'mode': mode,
        'a': a_plain, 'b': b_odds, 'm': m_plain, 's': s_add,
        'a_plain': a_plain, 'a_offer': a_offer, 'm_plain': m_plain, 'm_offer': m_offer,
        'a_hist': a_plain, 'a_offer_hist': a_offer, 'b_hist': b_odds,
        'm_hist': m_plain, 'm_offer_hist': m_offer, 's_hist': s_add,
        'mode_hist': mode, 'median_d': fallback,
        'refund_rate': refund_rate, 'listen_rate': listen_rate,
        'trial_lift': trial_lift, 'trial_hist_n': trial_n,
    }


_old_init_state = _init_state


def _init_state(obs):
    state = _old_init_state(obs)
    m = state['model']
    m['a_offer'] = m.get('a_offer_hist', m['a_plain'])
    m['m_offer'] = m.get('m_offer_hist', m['m_plain'])
    return state


def _base_margin(state):
    lr = state['model'].get('listen_rate', 0.5)
    return PRICE_FEN * CHANNEL - 4.0 * ROYALTY_FEN * lr


def _disc_margin(state, d):
    lr = state['model'].get('listen_rate', 0.5)
    return (PRICE_FEN - d * 96.0) * CHANNEL - 4.0 * ROYALTY_FEN * lr


def _plain_value(state, p0):
    q = _treat_q(state, p0, False, 0)
    return (q - p0) * _base_margin(state) - SEND_FEN


def _disc_value(state, p0, d):
    q = _treat_q(state, p0, False, d)
    return q * _disc_margin(state, d) - p0 * _base_margin(state) - SEND_FEN


def _trial_value2(state, p0, t):
    m = state['model']
    hist = float(m.get('trial_lift', 0.0))
    hn = int(m.get('trial_hist_n', 0))
    seen = int(state.get('trial_seen', 0))
    if seen > 0:
        online = (state.get('trial_conv', 0) - state.get('trial_nat', 0.0)) / seen
        eff = (hn * hist + seen * online) / (hn + seen)
    else:
        eff = hist
    eff = max(-0.05, min(0.35, eff))
    h = min(4, max(1, 12 - t))
    # Baseline hazard implied by p0 gives the natural conversion over h weeks.
    nat = 1.0 - (1.0 - p0) ** h
    lift = max(0.0, 1.0 - (1.0 - nat) * (1.0 - max(0.0, eff)) - nat)
    # Simpler and more conservative: effect is the excess 4-week conversion.
    lift = max(0.0, eff)
    lr = m.get('listen_rate', 0.5)
    return lift * _base_margin(state) - TRIAL_FEN - SEND_FEN - ROYALTY_FEN * lr


def _update_feedback(state, obs):
    t = int(obs.get('round', 1))
    if t <= 1:
        return
    events = obs.get('events', []) or []
    meta = state.get('last_meta', {}) or {}
    paid = {}
    for row in events:
        lid = int(row[0])
        paid[lid] = 1 if (int(row[7]) > 0 and int(row[8]) == 0) else 0
    # Track trial conversions over a four-week window.
    kept = []
    for item in state.get('trial_pending', []):
        lid, sent, p0, conv, nat4 = item
        if paid.get(lid, 0) and not conv:
            conv = True
        if t - sent >= 4:
            state['trial_seen'] = state.get('trial_seen', 0) + 1
            if conv:
                state['trial_conv'] = state.get('trial_conv', 0) + 1
            state['trial_nat'] = state.get('trial_nat', 0.0) + nat4
        else:
            kept.append([lid, sent, p0, conv, nat4])
    state['trial_pending'] = kept
    fail = state.get('fail_streak')
    if fail is None:
        fail = defaultdict(int)
        state['fail_streak'] = fail
    for row in events:
        lid = int(row[0])
        if int(row[1]) == 0:
            continue
        m = meta.get(lid)
        if not m:
            continue
        p0 = _clip(float(m.get('p0', 0.03)))
        trial = bool(m.get('trial', False))
        d = int(m.get('d', 0))
        y = paid.get(lid, 0)
        if trial:
            continue
        if y:
            fail[lid] = 0
        else:
            fail[lid] = min(4, int(fail.get(lid, 0)) + 1)
        if d <= 0:
            state['online_plain'].append((p0, y))
        else:
            state['online_offer'].append((p0, d, y))
    model = state['model']
    if state.get('online_plain'):
        model['a_plain'] = _fit_offset_logit(state['online_plain'], model['a_hist'], 60.0)
        if model['mode'] == 'add':
            mp, _ = _fit_add_slope([(p, 0.0, y) for p, y in state['online_plain']], model['m_hist'], 0.0, 60.0)
            model['m_plain'] = mp
    if state.get('online_offer'):
        if model['mode'] == 'odds':
            a_off, b = _fit_odds_slope(state['online_offer'], model['a_hist'], model['b_hist'], 60.0, 30.0)
            model['a_offer'] = a_off
            model['b'] = max(0.0, min(0.035, b))
        else:
            mo, s = _fit_add_slope(state['online_offer'], model['m_hist'], model['s_hist'], 60.0)
            model['m_offer'] = mo
            model['s'] = max(0.0, min(0.035, s))
            if state.get('online_plain'):
                mp, _ = _fit_add_slope([(p, 0.0, y) for p, y in state['online_plain']], model['m_hist'], 0.0, 60.0)
                model['m_plain'] = mp
    if len(state.get('online_plain', [])) + len(state.get('online_offer', [])) >= 200:
        pairs = [(p, 0.0, y) for p, y in state['online_plain']] + list(state['online_offer'])
        lo = _logloss(pairs, 'odds', (model['a_plain'], model['b']))
        la = _logloss(pairs, 'add', (model['m_plain'], model['s']))
        if la + 0.01 < lo:
            model['mode'] = 'add'
        elif lo + 0.01 < la:
            model['mode'] = 'odds'

def _p0_current(state, lid, t):
    p = _p0_prev(state, lid, t)
    fail = state.get('fail_streak', {}).get(lid, 0)
    if fail:
        p = _sig(_logit(p) - 0.12 * min(3, fail))
    return _clip(p, 0.0015, 0.85)


def _trial_value2(state, p0, t):
    m = state['model']
    hist = float(m.get('trial_lift', 0.0))
    hn = int(m.get('trial_hist_n', 0))
    seen = int(state.get('trial_seen', 0))
    if seen > 0:
        online_conv = state.get('trial_conv', 0)
        online_nat = state.get('trial_nat', 0.0)
        online = (online_conv - online_nat) / seen
        eff = (hn * hist + seen * online) / (hn + seen)
    else:
        eff = hist
    # UCB-style optimism while trial evidence is thin: gives a small number
    # of low-p0 trials a chance to prove themselves, then decays quickly.
    n_eff = hn + seen
    eff_ucb = eff + 0.12 / math.sqrt(n_eff + 3.0)
    eff_use = max(0.0, min(0.40, eff_ucb))
    # Sending a trial to someone who would have renewed naturally loses part
    # of that full-price sale, so the arm is suited to low-propensity people.
    cannib = 0.55 * p0 * _base_margin(state)
    lr = m.get('listen_rate', 0.5)
    return eff_use * _base_margin(state) - TRIAL_FEN - SEND_FEN - ROYALTY_FEN - cannib


def _choose_action(obs, state):
    t = int(obs['round'])
    rng = random.Random(7001 + t)
    if t <= 2:
        explore_frac = 0.07
    elif t <= 4:
        explore_frac = 0.04
    elif t <= 6:
        explore_frac = 0.02
    else:
        explore_frac = 0.01
    disc_grid = [2, 4, 6, 8, 10, 12, 14, 16, 18, 20]
    # Only low-propensity listeners receive a random trial probe, and the
    # cumulative number of probes is capped.
    trial_used = state.get('trial_seen', 0) + len(state.get('trial_pending', []))
    trial_probe_frac = 0.0
    hist_n = int(state['model'].get('trial_hist_n', 0))
    if trial_used < 200:
        trial_probe_frac = 0.008 if t <= 2 else (0.004 if t <= 4 else 0.002)
    pending_ids = {item[0] for item in state.get('trial_pending', [])}
    batches = defaultdict(list)
    meta = {}
    p0_map = {}
    for row in obs['listeners']:
        lid = int(row[0])
        work = int(row[1])
        valid = int(row[4])
        auth = int(row[5])
        contact = int(row[6])
        if not auth or not contact or valid >= t:
            continue
        if lid in pending_ids:
            continue
        p0 = _p0_current(state, lid, t)
        p0_map[lid] = p0
        v_plain = _plain_value(state, p0)
        best_d = 0
        best_v = v_plain
        for d in disc_grid:
            vd = _disc_value(state, p0, d)
            if vd > best_v:
                best_v = vd
                best_d = d
        use_trial = False
        forced_trial = False
        if p0 < 0.20:
            vt = _trial_value2(state, p0, t)
            if vt > best_v:
                use_trial = True
                best_v = vt
                best_d = 0
        if not use_trial and trial_probe_frac > 0.0 and p0 < 0.10:
            if rng.random() < trial_probe_frac:
                use_trial = True
                forced_trial = True
                best_v = 0.01
                best_d = 0
        # Explore alternative discount levels on a small fraction of listeners
        # to improve the discount-response estimate online.
        if not use_trial and rng.random() < explore_frac:
            if p0 < 0.04:
                d_alt = rng.choice([4, 8, 12, 16, 20])
            elif p0 < 0.15:
                d_alt = rng.choice([2, 4, 6, 8, 10, 12])
            else:
                d_alt = rng.choice([0, 2, 4])
            vd = _plain_value(state, p0) if d_alt == 0 else _disc_value(state, p0, d_alt)
            best_d = d_alt
            best_v = vd
        if best_v <= 0.0 and not forced_trial:
            continue
        upd = bool(obs['updates'][work]) if work in (0, 1) else False
        msg = 'release' if upd else 'continue'
        if use_trial:
            key = (msg, True, 0)
            meta[lid] = {'p0': p0, 'trial': True, 'd': 0}
            nat4 = 1.0 - (1.0 - p0) ** 4
            state['trial_pending'].append([lid, t, p0, False, nat4])
        else:
            key = (msg, False, int(best_d))
            meta[lid] = {'p0': p0, 'trial': False, 'd': int(best_d)}
        batches[key].append(lid)
    out = []
    for (msg, trial, d), ids in batches.items():
        if not ids:
            continue
        b = {'ids': ids}
        if msg:
            b['message'] = msg
        if trial:
            b['trial'] = True
        if d:
            b['discount_yuan'] = int(d)
        out.append(b)
    state['last_meta'] = meta
    state['last_p0_all'] = p0_map
    state['round'] = t
    return {'batches': out}


# Preserve the earlier _p0_current and override it after it is defined.
_p0_prev = _p0_current


def decide(observation):
    obs = observation
    t = int(obs.get('round', 1))
    state = _STATE.get('state')
    if state is None or t <= 1 or obs.get('history'):
        state = _init_state(obs)
        _STATE['state'] = state
    else:
        _refresh_cur(state, obs)
        _update_feedback(state, obs)
        _record_calendar(state['cal'], obs)
        state['round'] = t
    return _choose_action(obs, state)

def _p0_clean(state, lid, t):
    feats = _feats_current(state, lid, t)
    if feats is None:
        return 0.01
    p = _clip(_pred_row(state['model']['bw'], feats), 0.0015, 0.80)
    n, y = state['ind'].get(lid, (0, 0))
    if n >= 6:
        p_ind = _clip((y + 8.0 * p) / (n + 8.0), 0.002, 0.8)
        wgt = 0.35 * min(1.0, n / 20.0)
        p = _sig((1.0 - wgt) * _logit(p) + wgt * _logit(p_ind))
    p = _sig(_logit(p) + state.get('calib_shift', 0.0))
    return _clip(p, 0.0015, 0.85)


_p0_prev = _p0_clean

def _trial_value2(state, p0, t):
    m = state['model']
    hist = float(m.get('trial_lift', 0.0))
    hn = int(m.get('trial_hist_n', 0))
    seen = int(state.get('trial_seen', 0))
    if seen > 0:
        online_conv = state.get('trial_conv', 0)
        online_nat = state.get('trial_nat', 0.0)
        online = (online_conv - online_nat) / seen
        eff = (hn * hist + seen * online) / (hn + seen)
    else:
        eff = hist
    n_eff = hn + seen
    # Small UCB bonus while evidence is thin.
    eff_ucb = eff + 0.09 / math.sqrt(n_eff + 3.0)
    eff_use = max(0.0, min(0.40, eff_ucb))
    lr = m.get('listen_rate', 0.5)
    return eff_use * _base_margin(state) - TRIAL_FEN - SEND_FEN - ROYALTY_FEN * lr


# Replace only the trial-probe branch while keeping the rest of the selector.
_prev_choose_action = _choose_action


def _choose_action(obs, state):
    return _prev_choose_action(obs, state)

def _fit_history(obs, cal):
    work_by_id = {}
    for row in obs['listeners']:
        work_by_id[int(row[0])] = int(row[1])
    hist = _load_history(obs)
    base = []
    treats = []
    trial_candidates = []
    orders = 0
    refunds = 0
    active_weeks = 0
    active_listens = 0
    for lid, cmap in hist.items():
        work = work_by_id.get(lid)
        if work is None:
            continue
        active_to = -99
        last_heard = None
        progress = 0
        order_count = 0
        ever_refund = 0
        for wk in range(-15, 1):
            row = cmap.get(wk)
            if row is None:
                heard = msg = paid = refund = revoke = 0
            else:
                heard, msg, paid, refund, revoke = row
            if paid > 0:
                orders += 1
                if refund:
                    refunds += 1
            if active_to >= wk:
                active_weeks += 1
                if heard > 0:
                    active_listens += 1
            if active_to < wk:
                age = _age_bucket(active_to, wk)
                gap = 999 if last_heard is None else wk - last_heard
                latest = _latest_at(cal, wk, work)
                feats = _feat_ids(work, age, _gap_bucket(gap), _prog_bucket(progress, latest),
                                  min(order_count, 3), _recent_bucket(last_heard, wk),
                                  _cal_ctx(cal, wk, work), ever_refund)
                y = 1 if (paid > 0 and refund == 0) else 0
                if msg == 0:
                    base.append((y, feats, lid))
                elif msg == 2 and paid == 0 and heard > 0:
                    if wk <= -4:
                        trial_candidates.append((wk, lid, feats))
                else:
                    if msg == 2:
                        if paid > 0:
                            d_obs = max(0, min(28, 29 - int(paid)))
                        else:
                            d_obs = None
                    else:
                        d_obs = 0
                    treats.append((msg, y, feats, d_obs, wk, work, lid))
            if heard > 0:
                last_heard = wk
                progress = heard
            if paid > 0:
                if refund:
                    ever_refund = 1
                else:
                    active_to = max(active_to, wk + 3)
                    order_count += 1

    bw_all = _train_logit([(y, f) for y, f, _ in base])
    be = [(y, f) for y, f, lid in base if lid % 2 == 0]
    bo = [(y, f) for y, f, lid in base if lid % 2 == 1]
    bw_even = _train_logit(be) if len(be) >= 80 else bw_all
    bw_odd = _train_logit(bo) if len(bo) >= 80 else bw_all

    def oos_p0(lid, feats):
        bw = bw_odd if lid % 2 == 0 else bw_even
        return _clip(_pred_row(bw, feats), 0.0015, 0.80)

    known_cell = defaultdict(list)
    all_known = []
    for msg, y, feats, d_obs, wk, work, lid in treats:
        if msg == 2 and d_obs is not None:
            known_cell[(wk, work)].append(d_obs)
            known_cell[(wk, 1 - work)].append(d_obs)
            all_known.append(d_obs)
    all_known.sort()
    fallback = all_known[len(all_known) // 2] if all_known else 8

    plain_pairs = []
    offer_pairs = []
    eval_pairs = []
    for msg, y, feats, d_obs, wk, work, lid in treats:
        p0 = oos_p0(lid, feats)
        if msg == 1:
            plain_pairs.append((p0, y))
            eval_pairs.append((p0, 0.0, y))
        else:
            if d_obs is None:
                vals = known_cell.get((wk, work)) or known_cell.get((wk, 1 - work)) or [fallback]
                vals = sorted(vals)
                d_eff = vals[len(vals) // 2]
            else:
                d_eff = d_obs
            offer_pairs.append((p0, d_eff, y))
            eval_pairs.append((p0, d_eff, y))

    a_plain = _fit_offset_logit(plain_pairs, math.log(1.25), 80.0)
    m_plain = _mean_resid(plain_pairs, 0.006, 80.0)
    # Selection in the handover messaging is only partly observable; cap the
    # inferred lift to keep decisions robust to residual confounding.
    a_plain = max(-0.5, min(math.log(2.5), a_plain))
    m_plain = max(-0.02, min(0.08, m_plain))
    if offer_pairs:
        a_offer, b_odds = _fit_odds_slope(offer_pairs, a_plain, 0.0015, 80.0, 50.0)
        m_offer, s_add = _fit_add_slope(offer_pairs, m_plain, 0.0010, 50.0)
    else:
        a_offer, b_odds = a_plain, 0.0015
        m_offer, s_add = m_plain, 0.0010
    b_odds = max(0.0, min(0.01, b_odds))
    s_add = max(0.0, min(0.008, s_add))
    mode = 'odds'
    if eval_pairs:
        lo = _logloss(eval_pairs, 'odds', (a_plain, b_odds))
        la = _logloss(eval_pairs, 'add', (m_plain, s_add))
        mode = 'odds' if lo <= la + 0.005 else 'add'

    conv_sum = 0.0
    nat_sum = 0.0
    tn = 0
    for wk, lid, feats in trial_candidates:
        p0 = oos_p0(lid, feats)
        conv = 0
        cmap = hist.get(lid, {})
        for j in range(1, 5):
            rr = cmap.get(wk + j)
            if rr is not None and rr[2] > 0 and rr[3] == 0:
                conv = 1
                break
        conv_sum += conv
        nat_sum += 1.0 - (1.0 - p0) ** 4
        tn += 1
    trial_lift = (conv_sum - nat_sum + 40.0 * 0.02) / (tn + 40.0)
    trial_lift = max(-0.05, min(0.35, trial_lift))

    refund_rate = _clip((refunds + 4.0) / (orders + 100.0), 0.0, 0.20)
    listen_rate = _clip((active_listens + 10.0) / (active_weeks + 20.0), 0.2, 0.8)
    return {
        'bw': bw_all, 'mode': mode,
        'a': a_plain, 'b': b_odds, 'm': m_plain, 's': s_add,
        'a_plain': a_plain, 'a_offer': a_offer,
        'm_plain': m_plain, 'm_offer': m_offer,
        'a_hist': a_plain, 'a_offer_hist': a_offer, 'b_hist': b_odds,
        'm_hist': m_plain, 'm_offer_hist': m_offer, 's_hist': s_add,
        'mode_hist': mode, 'median_d': fallback,
        'refund_rate': refund_rate, 'listen_rate': listen_rate,
        'trial_lift': trial_lift, 'trial_hist_n': tn,
    }
