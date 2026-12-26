import math

REG = (49, 109, 189)
COST = (21, 48, 88)
SEATS = (1, 2, 4)
STORES = ('office', 'mall', 'street')
MEALS = ('lunch', 'dinner', 'party')
CONTENTS = ('menu', 'visit', 'occasion')
HORIZON = 21
ORG_EQ = 30.0

S = {}

PACKAGE_BASE = (1.30, 1.00, 0.58)
CONTENT_MATCH = (
    (1.10, 1.00, 0.90),
    (0.98, 1.08, 1.00),
    (0.90, 0.98, 1.12),
)
STORE_MATCH = (
    (1.08, 1.00, 0.90),
    (0.96, 1.06, 1.05),
    (1.00, 1.02, 1.00),
)
REPEAT_PACKAGE = (1.15, 1.00, 0.82)
SESSION_PRIOR = (
    (0.66, 0.34),
    (0.46, 0.54),
    (0.26, 0.74),
)
WEEKDAY_FACTOR = (
    ((1.15, 0.80), (1.00, 0.86), (0.93, 0.95)),
    ((0.96, 1.08), (1.07, 1.22), (1.00, 1.18)),
    ((0.98, 1.04), (1.02, 1.14), (0.98, 1.10)),
)


def _clip(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _i(x, default=0):
    try:
        return int(x)
    except Exception:
        return default


def _f(x, default=0.0):
    try:
        return float(x)
    except Exception:
        return default


def _idx(name, arr, default=0):
    try:
        return arr.index(name)
    except Exception:
        return default


def _meal_prior(mi):
    return SESSION_PRIOR[mi if 0 <= mi < 3 else 1]


def _weekday_factor(si, ki, rnd):
    w = (max(1, rnd) - 1) % 7
    weekend = 1 if w >= 5 else 0
    try:
        return WEEKDAY_FACTOR[si][ki][weekend]
    except Exception:
        return 1.0


def _avg_store_day(obs):
    sf = obs.get('seat_forecast') or []
    total = 0.0
    cnt = 0
    for day in sf:
        if not isinstance(day, list):
            continue
        for st in day:
            if not isinstance(st, list):
                continue
            for v in st[:2]:
                total += max(0, _i(v, 0))
                cnt += 1
    if cnt <= 0:
        return 120.0
    # cnt covers 4 days * 3 stores * 2 sessions
    return total / max(1.0, cnt / 2.0)


def _center3(arr):
    if not arr:
        return
    m = sum(arr) / float(len(arr))
    for j in range(len(arr)):
        arr[j] = _clip(arr[j] - m, -0.65, 0.65)


def _init(obs):
    global S
    avg = _avg_store_day(obs)
    scale = _clip(avg / 3.0, 8.0, 500.0)
    S = {
        'round': _i(obs.get('round'), 1),
        'batches': {},
        'issued': {},
        'scale': scale,
        'alpha_m': 0.62,
        'beta_p': -1.60,
        'gamma_i': 1.0,
        'log_content': [0.0, 0.0, 0.0],
        'log_package': [0.0, 0.0, 0.0],
        'log_store': [0.0, 0.0, 0.0],
        'log_network': math.log(1.12),
        'p_request': 0.84,
        'repeat_global': 0.16,
        'repeat_content': [1.0, 1.0, 1.0],
        'repeat_package': [1.0, 1.0, 1.0],
        'displace_rate': 0.55,
        'cross_share': [0.15, 0.15, 0.15],
        'offset_counts': [2.0, 2.0, 2.0, 2.0],
        'offset_w': [0.25, 0.25, 0.25, 0.25],
        'counts': {},
        'n_obs': 0,
    }


def _offset_weights():
    arr = S.get('offset_counts') or [2.0, 2.0, 2.0, 2.0]
    tot = sum(max(0.01, _f(v, 0.2)) for v in arr)
    if tot <= 0:
        return [0.25, 0.25, 0.25, 0.25]
    w = [_f(v, 0.2) / tot for v in arr]
    S['offset_w'] = w
    return w


def _forecast(obs):
    sf = obs.get('seat_forecast') or []
    rnd = _i(obs.get('round'), 1)
    fc = {}
    for d in range(1, 5):
        day = rnd + d
        arr_day = sf[d - 1] if d - 1 < len(sf) else []
        for si in range(3):
            arr_st = arr_day[si] if si < len(arr_day) else []
            for mi in range(2):
                v = max(0, _i(arr_st[mi], 0)) if mi < len(arr_st) else 0
                fc[(day, si, mi)] = v
    return fc


def _ref_price(ki, obs):
    pe = obs.get('peer_prices_yuan') or []
    th = obs.get('peer_through_day') or []
    peer = _i(pe[ki], REG[ki]) if ki < len(pe) else REG[ki]
    through = _i(th[ki], 0) if ki < len(th) else 0
    rnd = _i(obs.get('round'), 1)
    if peer > 0 and through >= rnd:
        return peer
    return REG[ki]


def _predict_q(m, p, ref, idx, ci, ki, si, net, rnd):
    scale = max(1e-6, _f(S.get('scale'), 25.0))
    alpha = _clip(_f(S.get('alpha_m'), 0.62), 0.25, 1.0)
    beta = _clip(_f(S.get('beta_p'), -1.6), -3.2, -0.4)
    gamma = _clip(_f(S.get('gamma_i'), 1.0), 0.5, 1.5)
    m_eff = max(0.0, _f(m, 0.0)) + ORG_EQ
    rp = _clip(_f(p, REG[ki]) / max(1.0, _f(ref, REG[ki])), 0.25, 4.0)
    ri = _clip(_f(idx, 100.0) / 100.0, 0.2, 4.0)
    logq = math.log(scale)
    logq += alpha * math.log(m_eff / 1000.0)
    logq += beta * math.log(rp)
    logq += gamma * math.log(ri)
    logq += math.log(max(0.05, PACKAGE_BASE[ki]))
    logq += math.log(max(0.05, CONTENT_MATCH[ci][ki]))
    logq += math.log(max(0.05, STORE_MATCH[si][ki]))
    logq += math.log(max(0.1, _weekday_factor(si, ki, rnd)))
    logq += S['log_content'][ci] + S['log_package'][ki] + S['log_store'][si]
    if net:
        logq += S.get('log_network', 0.0)
    logq = _clip(logq, -12.0, 18.0)
    return math.exp(logq)


def _session_mix_for_batch(ent, mi):
    rs = ent.get('requested_sessions') or []
    total0 = 0.0
    total1 = 0.0
    for st in rs:
        if isinstance(st, list) and len(st) >= 2:
            total0 += max(0.0, _f(st[0], 0.0))
            total1 += max(0.0, _f(st[1], 0.0))
    s = total0 + total1
    if s > 0.5:
        return (total0 / s, total1 / s)
    pr = _meal_prior(mi)
    return pr


def _store_weights_for_remaining(ent, si, net):
    rs = ent.get('requested_sessions') or []
    vals = [0.0, 0.0, 0.0]
    tot = 0.0
    for s in range(3):
        row = rs[s] if s < len(rs) and isinstance(rs[s], list) else []
        v = 0.0
        for x in row[:2]:
            v += max(0.0, _f(x, 0.0))
        vals[s] = v
        tot += v
    if tot > 0.5:
        return [v / tot for v in vals]
    if net:
        other = [0.20, 0.20, 0.20]
        other[si] = 0.60
        return other
    w = [0.0, 0.0, 0.0]
    w[si] = 1.0
    return w


def _merge_receipt(obs):
    rec = obs.get('receipt') or {}
    if not isinstance(rec, dict):
        return
    rnd = _i(obs.get('round'), 1)
    blist = rec.get('batches') or []
    delta_list = []
    for b in blist:
        if not isinstance(b, dict):
            continue
        day = _i(b.get('issue_day'), 0)
        if day < 1:
            continue
        ent = S['batches'].setdefault(day, {})
        was_seen = bool(ent.get('seen'))
        old_req = _i(ent.get('requests'), 0)
        old_red = _i(ent.get('redeemed'), 0)
        for key in ('store', 'meal', 'content', 'network', 'price_yuan', 'media_fen',
                    'sold', 'requests', 'requested_sessions', 'redeemed', 'by_store',
                    'served_sessions', 'full_refunds', 'expired_refunds',
                    'cross_store_fen', 'repeat_orders', 'invoiced_fen',
                    'received_fen', 'kitchen_fen'):
            if key in b:
                ent[key] = b[key]
        ent['issue_day'] = day
        ent['seen'] = True
        new_req = _i(ent.get('requests'), 0)
        new_red = _i(ent.get('redeemed'), 0)
        if was_seen and new_req > old_req:
            off = (rnd - 1) - day
            if 1 <= off <= 4:
                S['offset_counts'][off - 1] += (new_req - old_req)
        dr = max(0, new_red - old_red)
        if dr > 0:
            mi = _idx(ent.get('meal'), MEALS, 0)
            delta_list.append((dr, SEATS[mi]))
    _offset_weights()
    visits = rec.get('visits') or []
    visits_sum = 0.0
    for v in visits:
        visits_sum += max(0.0, _f(v, 0.0))
    delta_red_sum = sum(x[0] for x in delta_list)
    factor = 1.0
    if delta_red_sum > 0 and visits_sum > 0 and delta_red_sum > visits_sum:
        factor = visits_sum / delta_red_sum
    voucher_seats = sum(x[0] * x[1] for x in delta_list) * factor
    repeat_today = max(0, _i(rec.get('repeat_orders'), 0))
    disp_fen = _f(rec.get('displacement_fen'), 0.0)
    project_seats = voucher_seats + repeat_today
    if project_seats > 0.5:
        obs_rate = _clip((disp_fen / 1200.0) / project_seats, 0.0, 1.0)
        w = 0.25
        S['displace_rate'] = _clip((1.0 - w) * _f(S.get('displace_rate'), 0.55) + w * obs_rate, 0.0, 1.0)


def _cap_targets(obs):
    rnd = _i(obs.get('round'), 1)
    fc = _forecast(obs)
    p_req = _clip(_f(S.get('p_request'), 0.84), 0.10, 1.0)
    ow = _offset_weights()
    load = {}
    for day, ent in list(S.get('batches', {}).items()):
        if not isinstance(ent, dict) or not ent.get('seen'):
            continue
        issue = _i(ent.get('issue_day'), _i(day, 0))
        if issue <= 0 or issue + 4 < rnd + 1:
            continue
        sold = _i(ent.get('sold'), 0)
        if sold <= 0:
            continue
        req_seen = _i(ent.get('requests'), 0)
        rem_expected = sold * p_req - req_seen
        rem_upper = max(0, sold - req_seen)
        rem_req = _clip(rem_expected, 0.0, float(rem_upper))
        if rem_req <= 0.01:
            continue
        days_rem = []
        start = max(issue + 1, rnd)
        end = min(issue + 4, rnd + 4)
        if start > end:
            continue
        wsum = 0.0
        for d in range(start, end + 1):
            off = d - issue
            if 1 <= off <= 4:
                w = max(0.01, ow[off - 1])
                days_rem.append((d, w))
                wsum += w
        if wsum <= 0:
            continue
        mi_batch = _idx(ent.get('meal'), MEALS, 0)
        z = SEATS[mi_batch]
        si_main = _idx(ent.get('store'), STORES, 0)
        net = bool(ent.get('network'))
        sw = _store_weights_for_remaining(ent, si_main, net)
        smix = _session_mix_for_batch(ent, mi_batch)
        for d, w in days_rem:
            if d < rnd + 1 or d > rnd + 4:
                continue
            day_req = rem_req * w / wsum
            for si2 in range(3):
                if sw[si2] <= 1e-9:
                    continue
                for mi2 in range(2):
                    if smix[mi2] <= 1e-9:
                        continue
                    seats = day_req * sw[si2] * smix[mi2] * z
                    key = (d, si2, mi2)
                    load[key] = load.get(key, 0.0) + seats
    targets = {}
    for si in range(3):
        for ki in range(3):
            for net in (False, True):
                z = SEATS[ki]
                total = 0.0
                stores = (0, 1, 2) if net else (si,)
                for off in range(1, 5):
                    d = rnd + off
                    didx = off - 1
                    nf = max(0, min(d - 1, HORIZON) - rnd)
                    share = 1.0 / (1.0 + float(nf))
                    for s2 in stores:
                        for m2 in range(2):
                            cap = fc.get((d, s2, m2), 0)
                            used = load.get((d, s2, m2), 0.0)
                            avail = max(0.0, cap - used)
                            total += share * avail / float(z)
                targets[(si, ki, net)] = max(0.0, total)
    return targets, fc


def _repeat_ratio(si, ki, ci):
    g = _clip(_f(S.get('repeat_global'), 0.16), 0.0, 2.0)
    c = _clip(_f(S.get('repeat_content')[ci], 1.0), 0.3, 2.5)
    p = _clip(_f(S.get('repeat_package')[ki], 1.0), 0.3, 2.5)
    rp = _clip(_f(REPEAT_PACKAGE[ki], 1.0), 0.5, 1.5)
    return _clip(g * c * p * rp, 0.0, 3.0)


def _evaluate(obs, si, ki, ci, net, p, m, capreq, rnd, conf):
    ref = _ref_price(ki, obs)
    idxs = obs.get('district_index') or [100, 100, 100]
    idx = _i(idxs[si], 100) if si < len(idxs) else 100
    q = _predict_q(m, p, ref, idx, ci, ki, si, net, rnd) * max(0.05, conf)
    p_req = _clip(_f(S.get('p_request'), 0.84), 0.10, 1.0)
    req = q * p_req
    served = min(req, max(0.0, capreq))
    redeemed = served
    repeat_ratio = _repeat_ratio(si, ki, ci)
    repeat = redeemed * repeat_ratio
    cross = 0.0
    if net:
        cs = S.get('cross_share') or [0.15, 0.15, 0.15]
        cross = redeemed * _clip(_f(cs[si] if si < len(cs) else 0.15), 0.0, 0.6)
    rev = redeemed * _f(p, REG[ki]) * 0.96 + repeat * 39.0
    cost = redeemed * COST[ki] + repeat * 17.0 + cross * 16.0
    used_seats = redeemed * SEATS[ki] + repeat
    disp = used_seats * _f(S.get('displace_rate'), 0.55) * 12.0
    profit = rev - cost - disp - max(0.0, _f(m, 0.0))
    return profit, redeemed, q, req, repeat, cross


def _price_grid(ref, ki):
    reg = REG[ki]
    vals = set()
    anchors = [max(1, _i(ref, reg)), reg]
    mults = (0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.94, 0.97, 1.00, 1.03, 1.06, 1.10, 1.16, 1.24)
    for a in anchors:
        for mu in mults:
            v = int(round(a * mu))
            if v > 0:
                vals.add(v)
    base = max(1, _i(ref, reg))
    for d in (-15, -10, -8, -6, -4, -3, -2, -1, 0, 1, 2, 3, 4, 6, 8, 10, 15):
        v = base + d
        if v > 0:
            vals.add(v)
    floor_p = max(1, COST[ki] + 2)
    ceil_p = max(1, int(round(max(reg, base) * 1.35)))
    return sorted(v for v in vals if floor_p <= v <= ceil_p)


def _daily_media_cap(obs, cash_yuan, rnd):
    rem = max(1, HORIZON - rnd + 1)
    cash = max(0, _i(cash_yuan, 0))
    if cash <= 0:
        return 0
    cap = int(cash * 1.25 / float(rem))
    if rnd == 1:
        cap = min(cap, 1500)
    elif S.get('n_obs', 0) == 0:
        cap = min(cap, 1200)
    return max(0, min(cash, max(300, cap)))


def _media_grid(upper, need):
    if upper <= 0:
        return [0]
    pts = {0, int(upper)}
    for v in (50, 100, 200, 350, 500, 800, 1200, 1800, 2600, 3800, 5500, 8000, 12000, 18000, 26000):
        if v < upper:
            pts.add(v)
    if need > 0:
        pts.add(int(min(upper, max(0.0, need))))
    return sorted(pts)


def _optimize_candidate(obs, cand, capreq, cash_yuan, rnd, conf):
    si, ki, ci, net, p = cand
    if capreq <= 0:
        return _evaluate(obs, si, ki, ci, net, p, 0, 0, rnd, conf)[0], 0
    upper = _daily_media_cap(obs, cash_yuan, rnd)
    if upper <= 0:
        return _evaluate(obs, si, ki, ci, net, p, 0, capreq, rnd, conf)[0], 0
    ref = _ref_price(ki, obs)
    idxs = obs.get('district_index') or [100, 100, 100]
    idx = _i(idxs[si], 100) if si < len(idxs) else 100
    q1000 = _predict_q(1000.0, p, ref, idx, ci, ki, si, net, rnd) * max(0.05, conf)
    need = 0.0
    if q1000 > 1e-9:
        target_q = capreq / max(0.1, _f(S.get('p_request'), 0.84))
        alpha = _clip(_f(S.get('alpha_m'), 0.62), 0.25, 1.0)
        try:
            need = 1000.0 * ((max(1e-9, target_q) / q1000) ** (1.0 / alpha)) - ORG_EQ
        except Exception:
            need = 1000.0
        need = max(0.0, need)
        upper = min(upper, int(need * 1.10 + 60))
    best_profit = -1e100
    best_m = 0
    for m in _media_grid(upper, need):
        val = _evaluate(obs, si, ki, ci, net, p, m, capreq, rnd, conf)[0]
        if val > best_profit + 1e-7:
            best_profit = val
            best_m = m
    floor = 0
    if S.get('n_obs', 0) == 0 and cash_yuan >= 600 and capreq > 8:
        floor = min(700, cash_yuan)
    elif S.get('n_obs', 0) < 3 and cash_yuan >= 300 and capreq > 5:
        floor = min(300, cash_yuan)
    if floor > 0 and best_m < floor:
        best_m = min(floor, upper)
        best_profit = _evaluate(obs, si, ki, ci, net, p, best_m, capreq, rnd, conf)[0]
    return best_profit, best_m


def _full_limit(obs, si, ki, net):
    fc = _forecast(obs)
    rnd = _i(obs.get('round'), 1)
    z = SEATS[ki]
    stores = (0, 1, 2) if net else (si,)
    total_seats = 0.0
    for off in range(1, 5):
        d = rnd + off
        didx = off - 1
        for s2 in stores:
            for m2 in range(2):
                total_seats += max(0, fc.get((d, s2, m2), 0))
    p_req = _clip(_f(S.get('p_request'), 0.84), 0.10, 1.0)
    pred_cap = total_seats / float(z) / p_req
    lim = int(pred_cap * 1.55 + 10)
    return int(_clip(lim, 20, 1000000))


def _update_stats(obs):
    rnd = _i(obs.get('round'), 1)
    issued = S.get('issued') or {}
    for day, ent in list(S.get('batches', {}).items()):
        if not isinstance(ent, dict):
            continue
        if day in issued:
            ctx = issued[day]
            for k in ('store', 'meal', 'content', 'network', 'price_yuan', 'media_yuan', 'ref_price', 'index_val', 'limit'):
                if k in ctx and k not in ent:
                    ent[k] = ctx[k]
    for day, ent in list(S.get('batches', {}).items()):
        if not isinstance(ent, dict) or not ent.get('seen'):
            continue
        sold = _i(ent.get('sold'), 0)
        age = rnd - _i(ent.get('issue_day'), day)
        if not ent.get('trained') and age >= 1:
            m = _f(ent.get('media_yuan'), _f(ent.get('media_fen'), 0.0) / 100.0)
            mi = _idx(ent.get('meal'), MEALS, 0)
            p = _i(ent.get('price_yuan'), REG[mi])
            ref = _f(ent.get('ref_price'), 0.0)
            if ref <= 0:
                ref = REG[mi]
            idx = _f(ent.get('index_val'), 100.0)
            ci = _idx(ent.get('content'), CONTENTS, 0)
            si = _idx(ent.get('store'), STORES, 0)
            net = bool(ent.get('network'))
            q_pred = _predict_q(m, p, ref, idx, ci, mi, si, net, _i(ent.get('issue_day'), day))
            e = math.log((max(0.0, float(sold)) + 7.0) / (q_pred + 7.0))
            e = _clip(e, -3.0, 3.0)
            lim_chk = _i(ent.get('limit'), 0)
            if 0 < lim_chk < 1000000 and sold >= lim_chk - 1:
                e = 0.0
            n = S.get('n_obs', 0)
            lr_s = 0.90 if n < 2 else (0.55 if n < 6 else 0.32)
            lr_a = 0.10 if n < 4 else 0.04
            lr_b = 0.12 if n < 4 else 0.05
            lr_c = 0.08 if n < 6 else 0.035
            S['scale'] = _clip(S['scale'] * math.exp(lr_s * e), 0.01, 10000000.0)
            m_eff = max(0.0, m) + ORG_EQ
            S['alpha_m'] = _clip(S['alpha_m'] + lr_a * e * math.log(max(0.01, m_eff / 1000.0)), 0.25, 1.0)
            rp = _clip(float(p) / max(1.0, ref), 0.25, 4.0)
            S['beta_p'] = _clip(S['beta_p'] + lr_b * e * math.log(rp), -3.0, -0.4)
            S['gamma_i'] = _clip(_f(S.get('gamma_i'), 1.0) + lr_b * e * math.log(max(0.2, idx / 100.0)), 0.4, 1.8)
            S.setdefault('recent_err', []).append(e)
            if len(S['recent_err']) > 6:
                S['recent_err'] = S['recent_err'][-6:]
            S['log_content'][ci] = _clip(S['log_content'][ci] + lr_c * e, -0.7, 0.7)
            S['log_package'][mi] = _clip(S['log_package'][mi] + lr_c * e, -0.7, 0.7)
            S['log_store'][si] = _clip(S['log_store'][si] + lr_c * e, -0.7, 0.7)
            if net:
                S['log_network'] = _clip(S['log_network'] + lr_c * e, 0.0, math.log(3.0))
            _center3(S['log_content'])
            _center3(S['log_package'])
            _center3(S['log_store'])
            ent['trained'] = True
            S['n_obs'] = n + 1
        if sold > 0 and not ent.get('p_updated'):
            red = _i(ent.get('redeemed'), 0)
            full = _i(ent.get('full_refunds'), 0)
            exp = _i(ent.get('expired_refunds'), 0)
            req = _i(ent.get('requests'), 0)
            settled = (red + full + exp >= sold - 1) or age >= 6
            if settled and req > 0:
                ratio = _clip(float(req) / float(sold), 0.05, 1.0)
                S['p_request'] = _clip(0.85 * S['p_request'] + 0.15 * ratio, 0.10, 1.0)
                ent['p_updated'] = True
        if ent.get('network') and ent.get('by_store') and age >= 1:
            bi = _idx(ent.get('store'), STORES, 0)
            by = ent.get('by_store') or []
            red = _i(ent.get('redeemed'), 0)
            if red >= 4 and len(by) >= 3:
                try:
                    cross = max(0.0, float(sum(by)) - float(by[bi]))
                    ratio = _clip(cross / float(red), 0.0, 0.6)
                    old = S['cross_share'][bi]
                    S['cross_share'][bi] = _clip(0.85 * old + 0.15 * ratio, 0.0, 0.6)
                except Exception:
                    pass
        red = _i(ent.get('redeemed'), 0)
        if red >= 3 and age >= 3:
            ro = _i(ent.get('repeat_orders'), 0)
            last_ro = _i(ent.get('_last_ro'), -1)
            if ro != last_ro and age >= 1:
                rr = _clip(float(ro) / float(red), 0.0, 2.5)
                oldg = max(0.04, _f(S.get('repeat_global'), 0.16))
                S['repeat_global'] = _clip(0.88 * S['repeat_global'] + 0.12 * rr, 0.02, 1.5)
                ci = _idx(ent.get('content'), CONTENTS, 0)
                mi = _idx(ent.get('meal'), MEALS, 0)
                adj = _clip(math.log((rr + 0.08) / (oldg + 0.08)), -1.0, 1.0)
                S['repeat_content'][ci] = _clip(S['repeat_content'][ci] * math.exp(0.08 * adj), 0.5, 2.0)
                S['repeat_package'][mi] = _clip(S['repeat_package'][mi] * math.exp(0.08 * adj), 0.5, 2.0)
                for arr in (S['repeat_content'], S['repeat_package']):
                    g = 1.0
                    for v in arr:
                        g *= max(1e-6, v)
                    g = g ** (1.0 / len(arr))
                    for j in range(len(arr)):
                        arr[j] = _clip(arr[j] / g, 0.5, 2.0)
                ent['_last_ro'] = ro


def decide(observation):
    obs = observation or {}
    rnd = _i(obs.get('round'), 1)
    if S.get('_seen_obs_round') == rnd and S.get('_last_action') is not None:
        return dict(S['_last_action'])
    if not S or S.get('round') != rnd:
        if not S or rnd <= 1 or S.get('round') is None:
            _init(obs)
        S['round'] = rnd
    elif S.get('round') is None:
        _init(obs)
    S['round'] = rnd
    _merge_receipt(obs)
    _update_stats(obs)
    cash_yuan = max(0, _i(obs.get('cash_fen'), 0) // 100)
    errs = S.get('recent_err') or []
    cut = 1.0
    if errs:
        if errs[-1] <= -1.0:
            cut = 0.25
        elif errs[-1] <= -0.6:
            cut = 0.45
        elif len(errs) >= 2 and (errs[-1] + errs[-2]) / 2.0 <= -0.35:
            cut = 0.68
    S['_early_cut'] = cut
    targets, fc = _cap_targets(obs)
    n_obs = S.get('n_obs', 0)
    conf = 0.68 if n_obs == 0 else (0.82 if n_obs < 3 else 0.93)
    candidates = []
    for si in range(3):
        for ki in range(3):
            ref = _ref_price(ki, obs)
            for net in (False, True):
                for ci in range(3):
                    for p in _price_grid(ref, ki):
                        candidates.append((si, ki, ci, net, p))
    best_score = -1e100
    best_action = None
    best_meta = None
    counts = S.setdefault('counts', {})
    for cand in candidates:
        si, ki, ci, net, p = cand
        capreq = targets.get((si, ki, net), 0.0)
        profit, media = _optimize_candidate(obs, cand, capreq, cash_yuan, rnd, conf)
        key = (si, ki, ci, net)
        cnt = _i(counts.get(key, 0), 0)
        explore_bonus = 260.0 / (1.0 + cnt)
        score = profit + explore_bonus
        if score > best_score + 1e-7:
            best_score = score
            best_action = cand
            best_meta = (profit, media, capreq)
    if best_action is None:
        best_action = (0, 0, 0, False, REG[0])
        best_meta = (0.0, 0, 0.0)
    si, ki, ci, net, p = best_action
    profit, media, capreq = best_meta
    media = int(max(0, min(cash_yuan, media)))
    limit = _full_limit(obs, si, ki, net)
    ref = _ref_price(ki, obs)
    idxs = obs.get('district_index') or [100, 100, 100]
    idx_val = _i(idxs[si], 100) if si < len(idxs) else 100
    ctx = {
        'store': STORES[si],
        'meal': MEALS[ki],
        'content': CONTENTS[ci],
        'network': bool(net),
        'price_yuan': int(p),
        'media_yuan': int(media),
        'ref_price': float(ref),
        'index_val': float(idx_val),
        'limit': int(limit),
    }
    S.setdefault('issued', {})[rnd] = ctx
    key = (si, ki, ci, net)
    counts[key] = _i(counts.get(key, 0), 0) + 1
    action = {
        'store': STORES[si],
        'meal': MEALS[ki],
        'content': CONTENTS[ci],
        'price_yuan': int(p),
        'media_yuan': int(media),
        'limit': int(limit),
        'network': bool(net),
    }
    S['_seen_obs_round'] = rnd
    S['_last_action'] = dict(action)
    return action

# ---- v2 overrides ----
PACKAGE_BASE = (1.65, 1.00, 0.52)


def _avg_store_day(obs):
    sf = obs.get('seat_forecast') or []
    total = 0.0
    cnt = 0
    for day in sf:
        if not isinstance(day, list):
            continue
        for st in day:
            if not isinstance(st, list):
                continue
            for v in st[:2]:
                total += max(0, _i(v, 0))
                cnt += 1
    if cnt <= 0:
        return 50.0
    return total / max(1.0, cnt / 2.0)


def _init(obs):
    global S
    avg = _avg_store_day(obs)
    scale = _clip(avg * 1.25, 8.0, 2000.0)
    S = {
        'round': _i(obs.get('round'), 1),
        'batches': {},
        'issued': {},
        'scale': scale,
        'alpha_m': 0.62,
        'beta_p': -1.60,
        'gamma_i': 1.0,
        'log_content': [0.0, 0.0, 0.0],
        'log_package': [0.0, 0.0, 0.0],
        'log_store': [0.0, 0.0, 0.0],
        'log_network': math.log(1.12),
        'p_request': 0.84,
        'repeat_global': 0.16,
        'repeat_content': [1.0, 1.0, 1.0],
        'repeat_package': [1.0, 1.0, 1.0],
        'displace_rate': 0.50,
        'cross_share': [0.15, 0.15, 0.15],
        'offset_counts': [2.0, 2.0, 2.0, 2.0],
        'offset_w': [0.25, 0.25, 0.25, 0.25],
        'counts': {},
        'n_obs': 0,
        'fc_corr': {(s, m): 1.0 for s in range(3) for m in range(2)},
        'fc_saved': {},
    }


def _forecast(obs):
    sf = obs.get('seat_forecast') or []
    rnd = _i(obs.get('round'), 1)
    corr = S.get('fc_corr') or {}
    fc = {}
    for d in range(1, 5):
        day = rnd + d
        arr_day = sf[d - 1] if d - 1 < len(sf) else []
        for si in range(3):
            arr_st = arr_day[si] if si < len(arr_day) else []
            for mi in range(2):
                raw = max(0, _i(arr_st[mi], 0)) if mi < len(arr_st) else 0
                factor = _clip(_f(corr.get((si, mi), 1.0), 1.0), 0.35, 2.8)
                fc[(day, si, mi)] = max(0, int(round(raw * factor)))
    return fc


def _update_forecast_corr(obs):
    rnd = _i(obs.get('round'), 1)
    rec = obs.get('receipt') or {}
    seats = rec.get('seat_sessions') or []
    saved = S.setdefault('fc_saved', {})
    corr = S.setdefault('fc_corr', {})
    y = rnd - 1
    for si in range(3):
        row = seats[si] if si < len(seats) and isinstance(seats[si], list) else []
        for mi in range(2):
            actual = max(0, _i(row[mi], 0)) if mi < len(row) else 0
            f = saved.get((y, si, mi))
            if f is not None and f > 0:
                ratio = _clip(actual / max(1.0, float(f)), 0.25, 4.0)
                old = _f(corr.get((si, mi), 1.0), 1.0)
                corr[(si, mi)] = _clip(0.80 * old + 0.20 * ratio, 0.35, 2.8)
    sf = obs.get('seat_forecast') or []
    for off in range(1, 5):
        day = rnd + off
        arr = sf[off - 1] if off - 1 < len(sf) else []
        for si in range(3):
            row = arr[si] if si < len(arr) and isinstance(arr[si], list) else []
            for mi in range(2):
                val = max(0, _i(row[mi], 0)) if mi < len(row) else 0
                saved[(day, si, mi)] = val


def _price_grid(ref, ki):
    reg = REG[ki]
    base = max(1, _i(ref, reg))
    floor_p = max(1, COST[ki] + 2, int(round(reg * 0.55)))
    vals = set()
    for anchor in (base, reg):
        for mu in (0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.84, 0.88, 0.91, 0.94, 0.97, 1.00):
            v = int(round(anchor * mu))
            if floor_p <= v <= reg:
                vals.add(v)
    for d in (-20, -15, -12, -10, -8, -6, -5, -4, -3, -2, -1, 0, 1, 2, 3):
        v = base + d
        if floor_p <= v <= reg:
            vals.add(v)
    vals.add(max(floor_p, min(reg, reg - 1)))
    vals.add(max(floor_p, min(reg, reg - 2)))
    vals.add(max(floor_p, min(reg, reg - 3)))
    vals.add(max(floor_p, min(reg, reg - 5)))
    vals.add(max(floor_p, min(reg, reg - 8)))
    vals.add(base if floor_p <= base <= reg else reg)
    vals.add(reg)
    return sorted(vals)


def _daily_media_cap(obs, cash_yuan, rnd):
    rem = max(1, HORIZON - rnd + 1)
    cash = max(0, _i(cash_yuan, 0))
    if cash <= 0:
        return 0
    cap = int(cash * 1.25 / float(rem))
    if rnd == 1:
        cap = min(cap, 800)
    elif S.get('n_obs', 0) == 0:
        cap = min(cap, 800)
    cut = _clip(_f(S.get('_early_cut'), 1.0), 0.15, 1.0)
    cap = int(cap * cut)
    return max(0, min(cash, cap))


def _media_info_bonus(m, n_obs):
    m = max(0.0, _f(m, 0.0))
    if n_obs == 0:
        return min(250.0, 0.45 * m)
    if n_obs == 1:
        return min(140.0, 0.28 * m)
    if n_obs == 2:
        return min(60.0, 0.12 * m)
    return 0.0


def _media_grid(upper, need):
    if upper <= 0:
        return [0]
    pts = {0, int(upper)}
    for v in (50, 100, 200, 350, 500, 800, 1200, 1800, 2600, 3800, 5500, 8000, 12000, 18000, 26000):
        if v < upper:
            pts.add(v)
    if need > 0:
        pts.add(int(min(upper, max(0.0, need))))
    return sorted(pts)


def _optimize_candidate(obs, cand, capreq, cash_yuan, rnd, conf):
    si, ki, ci, net, p = cand
    n_obs = _i(S.get('n_obs'), 0)
    if capreq <= 0.5:
        raw = _evaluate(obs, si, ki, ci, net, p, 0, 0, rnd, conf)[0]
        return raw, 0
    upper = _daily_media_cap(obs, cash_yuan, rnd)
    if upper <= 0:
        raw = _evaluate(obs, si, ki, ci, net, p, 0, capreq, rnd, conf)[0]
        return raw, 0
    ref = _ref_price(ki, obs)
    idxs = obs.get('district_index') or [100, 100, 100]
    idx = _i(idxs[si], 100) if si < len(idxs) else 100
    q1000 = _predict_q(1000.0, p, ref, idx, ci, ki, si, net, rnd) * max(0.05, conf)
    need = 0.0
    if q1000 > 1e-9:
        p_req = _clip(_f(S.get('p_request'), 0.84), 0.10, 1.0)
        target_q = capreq / p_req
        alpha = _clip(_f(S.get('alpha_m'), 0.62), 0.25, 1.0)
        try:
            need = 1000.0 * ((max(1e-9, target_q) / q1000) ** (1.0 / alpha)) - ORG_EQ
        except Exception:
            need = 1200.0
        need = max(0.0, need)
        upper = min(upper, int(need * 1.08 + 70))
    upper = max(0, min(int(cash_yuan), int(upper)))
    if upper < 120 and cash_yuan >= 300 and n_obs < 4 and S.get('_low_budget_done') is None:
        upper = min(int(cash_yuan), 300)
    best_score = -1e100
    best_raw = -1e100
    best_m = 0
    for m in _media_grid(upper, need):
        m = int(max(0, min(upper, m)))
        raw = _evaluate(obs, si, ki, ci, net, p, m, capreq, rnd, conf)[0]
        score = raw + _media_info_bonus(m, n_obs)
        if score > best_score + 1e-7:
            best_score = score
            best_raw = raw
            best_m = m
    return best_score, best_m


def _decide_core(observation):
    obs = observation or {}
    rnd = _i(obs.get('round'), 1)
    if S.get('_seen_obs_round') == rnd and S.get('_last_action') is not None:
        return dict(S['_last_action'])
    if (not S) or S.get('round') is None or rnd <= 1 or rnd < _i(S.get('round'), 1):
        _init(obs)
    S['round'] = rnd
    _merge_receipt(obs)
    _update_forecast_corr(obs)
    _save_fc_snapshot(obs)
    _update_stats(obs)
    cash_yuan = max(0, _i(obs.get('cash_fen'), 0) // 100)
    targets, fc = _cap_targets(obs)
    n_obs = _i(S.get('n_obs'), 0)
    conf = 0.70 if n_obs == 0 else (0.83 if n_obs < 3 else 0.93)
    candidates = []
    for si in range(3):
        for ki in range(3):
            ref = _ref_price(ki, obs)
            for net in (False, True):
                for ci in range(3):
                    for p in _price_grid(ref, ki):
                        candidates.append((si, ki, ci, net, p))
    best_score = -1e100
    best_action = None
    best_meta = None
    counts = S.setdefault('counts', {})
    for cand in candidates:
        si, ki, ci, net, p = cand
        capreq = targets.get((si, ki, net), 0.0)
        score_media, media = _optimize_candidate(obs, cand, capreq, cash_yuan, rnd, conf)
        key = (si, ki, ci, net)
        cnt = _i(counts.get(key, 0), 0)
        explore = 240.0 / (1.0 + cnt)
        score = score_media + explore
        if score > best_score + 1e-7:
            best_score = score
            best_action = cand
            best_meta = (media, capreq)
    if best_action is None:
        best_action = (0, 0, 0, False, REG[0])
        best_meta = (0, 0.0)
    si, ki, ci, net, p = best_action
    media, capreq = best_meta
    media = int(max(0, min(cash_yuan, media)))
    limit = int(max(20, min(1000000, capreq * 1.6 + 10)))
    ref = _ref_price(ki, obs)
    idxs = obs.get('district_index') or [100, 100, 100]
    idx_val = _i(idxs[si], 100) if si < len(idxs) else 100
    ctx = {
        'store': STORES[si], 'meal': MEALS[ki], 'content': CONTENTS[ci],
        'network': bool(net), 'price_yuan': int(p), 'media_yuan': int(media),
        'ref_price': float(ref), 'index_val': float(idx_val), 'limit': int(limit),
    }
    S.setdefault('issued', {})[rnd] = ctx
    key = (si, ki, ci, net)
    counts[key] = _i(counts.get(key, 0), 0) + 1
    action = {
        'store': STORES[si], 'meal': MEALS[ki], 'content': CONTENTS[ci],
        'price_yuan': int(p), 'media_yuan': int(media), 'limit': int(limit),
        'network': bool(net),
    }
    S['_seen_obs_round'] = rnd
    S['_last_action'] = dict(action)
    return action


def _fallback_action(obs):
    return {
        'store': 'office', 'meal': 'lunch', 'content': 'menu',
        'price_yuan': 49, 'media_yuan': 0, 'limit': 100, 'network': False,
    }


def decide(observation):
    try:
        return _decide_core(observation)
    except Exception:
        try:
            return _fallback_action(observation)
        except Exception:
            return {
                'store': 'office', 'meal': 'lunch', 'content': 'menu',
                'price_yuan': 49, 'media_yuan': 0, 'limit': 100, 'network': False,
            }

def _evaluate(obs, si, ki, ci, net, p, m, capreq, rnd, conf):
    ref = _ref_price(ki, obs)
    idxs = obs.get('district_index') or [100, 100, 100]
    idx = _i(idxs[si], 100) if si < len(idxs) else 100
    q = _predict_q(m, p, ref, idx, ci, ki, si, net, rnd) * max(0.05, conf)
    p_req = _clip(_f(S.get('p_request'), 0.84), 0.10, 1.0)
    req = q * p_req
    served = min(req, max(0.0, capreq))
    redeemed = served
    z = SEATS[ki]
    total_seats = max(0.0, capreq) * z
    voucher_seats = redeemed * z
    remaining = max(0.0, total_seats - voucher_seats)
    repeat_ratio = _repeat_ratio(si, ki, ci)
    repeat = min(redeemed * repeat_ratio, remaining)
    cross = 0.0
    if net:
        cs = S.get('cross_share') or [0.15, 0.15, 0.15]
        cross = redeemed * _clip(_f(cs[si] if si < len(cs) else 0.15), 0.0, 0.6)
    rev = redeemed * _f(p, REG[ki]) * 0.96 + repeat * 39.0
    cost = redeemed * COST[ki] + repeat * 17.0 + cross * 16.0
    used_seats = voucher_seats + repeat
    disp = used_seats * _f(S.get('displace_rate'), 0.50) * 12.0
    profit = rev - cost - disp - max(0.0, _f(m, 0.0))
    return profit, redeemed, q, req, repeat, cross


def _save_fc_snapshot(obs):
    rnd = _i(obs.get('round'), 1)
    sf = obs.get('seat_forecast') or []
    saved = S.setdefault('fc_saved', {})
    for off in range(1, 5):
        day = rnd + off
        arr = sf[off - 1] if off - 1 < len(sf) else []
        for si in range(3):
            row = arr[si] if si < len(arr) and isinstance(arr[si], list) else []
            for mi in range(2):
                val = max(0, _i(row[mi], 0)) if mi < len(row) else 0
                saved[(day, si, mi)] = val
