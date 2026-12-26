import math

ITEMS = {
    'tee':      {'base': 99,  'cost': 37,  'aff': (0.85, 0.20, 0.30)},
    'shirt':    {'base': 179, 'cost': 76,  'aff': (0.20, 0.85, 0.45)},
    'jacket':   {'base': 329, 'cost': 158, 'aff': (0.25, 0.65, 0.60)},
    'trousers': {'base': 229, 'cost': 94,  'aff': (0.40, 0.75, 0.50)},
    'skirt':    {'base': 169, 'cost': 62,  'aff': (0.45, 0.50, 0.75)},
    'vest':     {'base': 139, 'cost': 51,  'aff': (0.50, 0.35, 0.80)},
}
ORDER = ('tee', 'shirt', 'jacket', 'trousers', 'skirt', 'vest')

GOOD_PAIRS = {
    ('jacket', 'trousers'): 1.23,
    ('trousers', 'jacket'): 1.23,
    ('jacket', 'skirt'): 1.23,
    ('skirt', 'jacket'): 1.23,
    ('shirt', 'trousers'): 1.29,
    ('trousers', 'shirt'): 1.29,
    ('shirt', 'skirt'): 1.27,
    ('skirt', 'shirt'): 1.27,
    ('shirt', 'jacket'): 1.20,
    ('jacket', 'shirt'): 1.20,
    ('vest', 'trousers'): 1.19,
    ('trousers', 'vest'): 1.19,
    ('vest', 'skirt'): 1.22,
    ('skirt', 'vest'): 1.22,
    ('shirt', 'vest'): 1.25,
    ('vest', 'shirt'): 1.25,
    ('tee', 'jacket'): 1.20,
    ('tee', 'trousers'): 1.24,
    ('trousers', 'tee'): 1.24,
    ('tee', 'skirt'): 1.24,
    ('tee', 'vest'): 1.22,
}

_S = {}

def _num(v, d=0.0):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else float(d)

def _est_return_rate(is_pair, demo, fit_done, rel_p, sq_rate):
    base_r = 0.23 + min(0.11, max(-0.03, (sq_rate - 0.10) * 0.85))
    r = base_r + (0.045 if is_pair else 0.0)
    if demo == 'fit':
        r -= 0.055
    elif fit_done:
        r -= 0.028
    if demo == 'fabric':
        r -= 0.038
    if is_pair and demo == 'styling':
        r -= 0.030
    if rel_p < 0.72:
        r += 0.11 * (0.72 - rel_p)
    elif rel_p > 1.0:
        r += 0.08 * (rel_p - 1.0)
    return min(0.58, max(0.07, r))

def _unit_profit(paid, cost, r):
    return (1.0 - r) * (0.97 * paid - cost) - 8.0 - 14.0 * r

def _reset():
    _S.clear()
    _S.update({
        'last_round': 0,
        'prev_online': 280.0,
        'prev_avail': [80, 120, 65],
        'prev_factor': 0.55,
        'fatigue': {k: 0.0 for k in ORDER},
        'recent_leads': [],
        'demo_seen': {k: set() for k in ORDER},
        'last_act': None,
        'conv_single': 0.125,
        'conv_bundle': 0.122,
        'single_n': 0,
        'bundle_n': 0,
        'price_mult': 0.89,
        'arms': {
            -0.045: {'w': 0.8, 'val': 1.00},
             0.000: {'w': 1.0, 'val': 1.02},
             0.045: {'w': 0.8, 'val': 1.00},
        },
        'last_arm': 0.000,
        'last_expected_pv': 4.5,
        'item_perf': {k: 1.0 for k in ORDER},
        'peer_obs': [],
        'peer_mult_est': 0.90,
        'peer_conf': 0.5,
        'size_counts': [18.0, 27.0, 15.0],
        'q_ema': [0.38, 0.37, 0.25],
        'sq_rate_ema': 0.10,
        'stay_rate_ema': 0.58,
        'new_vis_ema': 160.0,
    })

def _infer_peer_mult(featured, peers):
    if not (isinstance(peers, (list, tuple)) and len(peers) == 2):
        _S['peer_conf'] = 0.0
        return _S['peer_mult_est']
    p1 = _num(peers[0], 0.0)
    p2 = _num(peers[1], 0.0)
    valid_p = [p for p in (p1, p2) if 35.0 <= p <= 800.0]
    if not valid_p:
        _S['peer_conf'] = 0.0
        return _S['peer_mult_est']
    pavg = sum(valid_p) / len(valid_p)
    f_base = float(ITEMS[featured]['base'])
    _S['peer_obs'].append((f_base, pavg))

    ratios_feat = [pa / fb for fb, pa in _S['peer_obs']]
    ratios_fix = [pa / 172.0 for fb, pa in _S['peer_obs']]
    mean_rf = sum(ratios_feat) / len(ratios_feat)
    mean_rx = sum(ratios_fix) / len(ratios_fix)
    err_feat = sum(pow(rf - mean_rf, 2) + (0.30 if (rf < 0.62 or rf > 1.18) else 0.0) for rf in ratios_feat)
    err_fix = sum(pow(rx - mean_rx, 2) + (0.30 if (rx < 0.62 or rx > 1.18) else 0.0) for rx in ratios_fix)

    if min(err_feat, err_fix) > 0.15 * len(_S['peer_obs']):
        _S['peer_conf'] = 0.15
        return _S['peer_mult_est']

    _S['peer_conf'] = 0.85
    if err_fix + 0.003 < err_feat:
        est = ratios_fix[-1]
    else:
        est = ratios_feat[-1] if 0.64 <= ratios_feat[-1] <= 1.15 else ratios_fix[-1]
    est = min(1.00, max(0.74, est))
    if len(_S['peer_obs']) == 1:
        _S['peer_mult_est'] = 0.35 * 0.90 + 0.65 * est
    else:
        _S['peer_mult_est'] = 0.45 * _S['peer_mult_est'] + 0.55 * est
    return _S['peer_mult_est']

def _relevance_factor(item, pair, demo, seg):
    aff1 = sum(seg[i] * ITEMS[item]['aff'][i] for i in range(3))
    rec_cnt = _S['recent_leads'][-3:].count(item)
    rec_pen = pow(0.72, rec_cnt)
    if pair is None:
        m = aff1 * _S['item_perf'][item]
        if demo == 'overview' and len(_S['demo_seen'][item]) == 0:
            m *= 1.09
        elif demo in ('fit', 'fabric'):
            m *= 1.07
        elif demo == 'styling':
            m *= 0.94
        fat_pen = (1.0 / (1.0 + 0.24 * _S['fatigue'][item])) * (0.35 + 0.65 * rec_pen)
        return max(0.05, m * fat_pen)
    else:
        aff2 = sum(seg[i] * ITEMS[pair]['aff'][i] for i in range(3))
        syn = GOOD_PAIRS.get((item, pair), 1.15)
        sty_mod = 0.82 + 0.55 * seg[2]
        m = 0.5 * (aff1 + aff2) * syn * sty_mod * (1.18 if demo == 'styling' else 0.90)
        m *= 0.5 * (_S['item_perf'][item] + _S['item_perf'][pair])
        fat_val = 0.70 * _S['fatigue'][item] + 0.30 * _S['fatigue'][pair]
        fat_pen = (1.0 / (1.0 + 0.22 * fat_val)) * (0.30 + 0.70 * rec_pen)
        return max(0.05, m * fat_pen)

def decide(observation):
    if not isinstance(observation, dict):
        return {'item': 'tee', 'demo': 'overview', 'price_yuan': 99, 'coupon_yuan': 0}

    rnd = max(1, int(_num(observation.get('round'), 1)))
    total_rounds = max(rnd, int(_num(observation.get('rounds'), 18)))
    if rnd == 1 or not _S or rnd <= _S.get('last_round', 0):
        _reset()
    _S['last_round'] = rnd

    online = max(1.0, _num(observation.get('online'), 200.0))
    new_vis = max(0.0, _num(observation.get('new_visitors'), online * 0.45))
    if rnd == 1:
        _S['new_vis_ema'] = max(20.0, new_vis)
    else:
        _S['new_vis_ema'] = 0.65 * _S['new_vis_ema'] + 0.35 * new_vis

    featured = observation.get('featured', 'tee')
    if featured not in ITEMS:
        featured = 'tee'

    peer_mult = _infer_peer_mult(featured, observation.get('peer_prices_yuan', []))
    if rnd == 1 and _S['peer_conf'] >= 0.5:
        _S['price_mult'] = min(0.95, max(0.77, peer_mult))

    receipt = observation.get('receipt', {})
    if not isinstance(receipt, dict):
        receipt = {}

    zeros = [0, 0, 0]
    rack = observation.get('rack', {})
    stocks = {}
    total_pieces = 0
    for k in ORDER:
        v = rack.get(k, zeros) if isinstance(rack, dict) else zeros
        stocks[k] = [max(0, int(_num(x))) for x in v] if isinstance(v, (list, tuple)) and len(v) == 3 else [0, 0, 0]
        total_pieces += sum(stocks[k])

    rem_rounds = max(1, total_rounds - rnd + 1)

    if rnd > 1 and 'item' in receipt:
        p_item = receipt.get('item')
        p_pair = receipt.get('pair')
        p_demo = receipt.get('demo', 'overview')
        orders = max(0.0, _num(receipt.get('orders'), 0.0))
        paid = max(1.0, _num(receipt.get('paid_price_yuan'), 100.0))
        stayed = max(0.0, _num(receipt.get('stayed'), 0.0))
        prev_on = max(1.0, _S['prev_online'])

        rem_v = max(1.0, prev_on - orders)
        _S['stay_rate_ema'] = 0.65 * _S['stay_rate_ema'] + 0.35 * min(0.92, stayed / rem_v)

        qs = receipt.get('questions', zeros)
        if isinstance(qs, (list, tuple)) and len(qs) == 3:
            qv = [max(0.0, _num(x)) for x in qs]
            qt = sum(qv)
            if qt > 0:
                _S['q_ema'] = [0.35 * _S['q_ema'][i] + 0.65 * (qv[i] / qt) for i in range(3)]

        sq = receipt.get('size_questions', zeros)
        ob = receipt.get('orders_by_size', zeros)
        if isinstance(sq, (list, tuple)) and len(sq) == 3:
            sq_vals = [max(0.0, _num(x)) for x in sq]
            for i in range(3):
                _S['size_counts'][i] = 0.88 * _S['size_counts'][i] + sq_vals[i] * 0.6
            adj_sq = (sum(sq_vals) / prev_on) * (1.25 if p_demo == 'fit' else 0.90)
            _S['sq_rate_ema'] = 0.65 * _S['sq_rate_ema'] + 0.35 * adj_sq
        if isinstance(ob, (list, tuple)) and len(ob) == 3:
            ob_vals = [max(0.0, _num(x)) for x in ob]
            for i in range(3):
                _S['size_counts'][i] += ob_vals[i] * 1.5
        else:
            ob_vals = [orders / 3.0] * 3

        if p_item in ITEMS:
            is_pair = p_pair in ITEMS
            cost = ITEMS[p_item]['cost'] + (ITEMS[p_pair]['cost'] if is_pair else 0)
            base_s = float(ITEMS[p_item]['base'] + (ITEMS[p_pair]['base'] if is_pair else 0))
            rel_p = paid / base_s

            uncensored = 0.0
            p_avail = _S['prev_avail']
            for s in range(3):
                if p_avail[s] > 0 and ob_vals[s] >= p_avail[s]:
                    uncensored += ob_vals[s] * 1.22
                else:
                    uncensored += ob_vals[s]

            obs_conv = max(0.0005, uncensored / prev_on)
            p_fac = max(0.08, _S['prev_factor'])
            ref_anchor = peer_mult if _S['peer_conf'] >= 0.5 else 0.89
            p_norm = pow(ref_anchor / max(0.50, rel_p), 2.4)
            implied_c = min(0.50, max(0.004, obs_conv / max(0.10, p_fac * p_norm)))

            if is_pair:
                _S['bundle_n'] += 1
                alpha = 0.58 if _S['bundle_n'] <= 2 else 0.32
                _S['conv_bundle'] = (1.0 - alpha) * _S['conv_bundle'] + alpha * implied_c
            else:
                _S['single_n'] += 1
                alpha = 0.58 if _S['single_n'] <= 2 else 0.32
                _S['conv_single'] = (1.0 - alpha) * _S['conv_single'] + alpha * implied_c

            fit_done = ('fit' in _S['demo_seen'][p_item])
            r_est = _est_return_rate(is_pair, p_demo, fit_done, rel_p, _S['sq_rate_ema'])
            u_pi = _unit_profit(paid, cost, r_est)
            realized_pv = max(0.0, (uncensored * u_pi) / prev_on)

            # Partially unbias arm evaluation against anchor price so true elasticity registers without drift
            mode_c_now = _S['conv_bundle'] if is_pair else _S['conv_single']
            anchor_paid = max(cost + 15.0, base_s * _S['price_mult'])
            anchor_rel = anchor_paid / base_s
            anchor_r = _est_return_rate(is_pair, p_demo, fit_done, anchor_rel, _S['sq_rate_ema'])
            anchor_upi = max(2.0, _unit_profit(anchor_paid, cost, anchor_r))
            anchor_pnorm = pow(ref_anchor / max(0.50, anchor_rel), 2.4)
            anchor_pv = max(0.15, mode_c_now * p_fac * anchor_pnorm * anchor_upi)

            ratio_pv = min(1.8, max(0.35, (realized_pv + 0.45 * anchor_pv) / (1.45 * anchor_pv)))

            arm = _S['last_arm']
            if arm in _S['arms']:
                a = _S['arms'][arm]
                a['w'] = 0.78 * a['w'] + 1.0
                a['val'] += (ratio_pv - a['val']) / a['w']

            best_arm = max(_S['arms'].items(), key=lambda kv: kv[1]['val'])[0]
            pw = 0.28 * _S['peer_conf']
            _S['price_mult'] = (1.0 - pw) * _S['price_mult'] + pw * min(0.96, max(0.75, peer_mult)) + 0.32 * best_arm

            # Inventory-aware conversion adjustment: never slash price for low raw conversion
            # if absolute piece velocity is already on pace to clear stock!
            pieces_sold = uncensored * (2.0 if is_pair else 1.0)
            target_pace = total_pieces / float(rem_rounds + 1.0)
            if orders == 0:
                _S['price_mult'] -= 0.035
            elif pieces_sold > 1.25 * target_pace:
                _S['price_mult'] += 0.020
            elif pieces_sold < 0.60 * target_pace:
                if obs_conv < 0.032:
                    _S['price_mult'] -= 0.028
                elif obs_conv < 0.055:
                    _S['price_mult'] -= 0.012
            elif obs_conv > 0.135:
                _S['price_mult'] += 0.020
            elif obs_conv > 0.095:
                _S['price_mult'] += 0.010

            _S['price_mult'] = min(0.97, max(0.74, _S['price_mult']))

            pred_c = mode_c_now * p_fac * p_norm
            res = min(1.55, max(0.60, (obs_conv + 0.015) / (pred_c + 0.015)))
            _S['item_perf'][p_item] = 0.72 * _S['item_perf'][p_item] + 0.28 * res
            if is_pair:
                _S['item_perf'][p_pair] = 0.80 * _S['item_perf'][p_pair] + 0.20 * res

            for k in ORDER:
                if k == p_item:
                    _S['fatigue'][k] += 1.0
                elif is_pair and k == p_pair:
                    _S['fatigue'][k] += 0.75
                else:
                    _S['fatigue'][k] = max(0.0, _S['fatigue'][k] - 0.75)
            _S['recent_leads'].append(p_item)
            _S['demo_seen'][p_item].add(p_demo)
            if is_pair:
                _S['demo_seen'][p_pair].add(p_demo)

    sz_tot = sum(_S['size_counts'])
    size_mix = [x / sz_tot for x in _S['size_counts']] if sz_tot > 0 else [0.30, 0.45, 0.25]
    seg = _S['q_ema']

    est_avg_online = 0.5 * online + 0.5 * (_S['new_vis_ema'] / max(0.18, 1.0 - _S['stay_rate_ema'] * 0.90))
    est_total_views = online + max(0, rem_rounds - 1) * est_avg_online

    shadow = {}
    avg_c = 0.5 * (_S['conv_single'] + _S['conv_bundle'])
    total_expected_units = est_total_views * avg_c * 1.6
    abundant_shift = -0.025 if (total_pieces > 0 and total_expected_units < 0.48 * total_pieces and rnd <= total_rounds - 3) else 0.0

    for k in ORDER:
        stk = sum(stocks[k])
        dem = est_total_views * avg_c * 0.24
        ratio = dem / max(1.0, float(stk))
        base_m = 0.75 * (0.92 * ITEMS[k]['base'] - ITEMS[k]['cost']) - 11.0
        shadow[k] = min(0.42 * base_m, 0.20 * base_m * (ratio - 0.90)) if ratio > 0.95 else 0.0

    if rnd == 1:
        chosen_arm = 0.000
    elif rnd == 2:
        chosen_arm = -0.045
    elif rnd == 3:
        chosen_arm = 0.045
    else:
        chosen_arm = max(
            _S['arms'].items(),
            key=lambda kv: kv[1]['val'] + 0.12 * math.sqrt(math.log(rnd + 1.0) / max(0.8, kv[1]['w']))
        )[0]

    force_single = (rnd == 1) or (rnd == 4 and _S['single_n'] < 2 and _S['conv_bundle'] < 0.72 * _S['conv_single'])
    force_bundle = (rnd == 2)

    ref_anchor = peer_mult if _S['peer_conf'] >= 0.5 else _S['price_mult']
    candidates = []
    opts = [(k, None) for k in ORDER] + list(GOOD_PAIRS.keys())

    for pass_idx in range(2):
        for item, pair in opts:
            if pass_idx == 0:
                if force_single and pair is not None:
                    continue
                if force_bundle and pair is None:
                    continue

            is_pair = pair is not None
            avail = stocks[item] if not is_pair else [min(stocks[item][i], stocks[pair][i]) for i in range(3)]
            cap = sum(avail)
            if cap <= 0:
                continue

            base = ITEMS[item]['base'] + (ITEMS[pair]['base'] if is_pair else 0)
            cost = ITEMS[item]['cost'] + (ITEMS[pair]['cost'] if is_pair else 0)

            if is_pair:
                cand_demo = 'styling'
            else:
                seen = _S['demo_seen'][item]
                if 'fit' not in seen:
                    cand_demo = 'fit'
                elif len(seen) == 0:
                    cand_demo = 'overview'
                elif item in ('jacket', 'vest', 'shirt') and 'fabric' not in seen:
                    cand_demo = 'fabric'
                else:
                    cand_demo = 'fit'

            fac = _relevance_factor(item, pair, cand_demo, seg)
            mode_c = _S['conv_bundle'] if is_pair else _S['conv_single']
            fit_done = ('fit' in _S['demo_seen'][item])
            sh_cost = shadow[item] + (shadow[pair] if is_pair else 0.0)

            scarcity_mult = 0.0
            if sh_cost > 12.0:
                scarcity_mult = min(0.05, sh_cost / 550.0)
            elif cap < rem_rounds * 4:
                scarcity_mult = 0.04

            target_mult = min(0.98, max(0.73, _S['price_mult'] + 0.65 * chosen_arm + scarcity_mult + abundant_shift))
            paid = max(int(math.ceil(cost / 0.85)) + 12, min(base - 1, int(round(base * target_mult))))
            rel_p = paid / float(base)

            r_est = _est_return_rate(is_pair, cand_demo, fit_done, rel_p, _S['sq_rate_ema'])
            u_pi = _unit_profit(paid, cost, r_est)
            if u_pi <= 1.0:
                continue

            p_norm = pow(ref_anchor / max(0.50, rel_p), 2.4)
            pred_conv = min(0.62, max(0.0005, mode_c * fac * p_norm))
            raw_ord = online * pred_conv
            exp_ord = sum(min(float(avail[s]), raw_ord * size_mix[s]) for s in range(3))

            fit_invest_bonus = 0.0
            if not is_pair and cand_demo == 'fit' and not fit_done and rnd <= 8:
                fit_invest_bonus = 0.08 * exp_ord * u_pi

            repeat_pen = 0.68 if _S['last_act'] == (item, pair) else (
                0.82 if (_S['last_act'] is not None and set(x for x in _S['last_act'] if x) == set(x for x in (item, pair) if x)) else 1.0
            )

            score = (exp_ord * (u_pi - 0.55 * sh_cost) + fit_invest_bonus) * repeat_pen
            price = int(base)
            coupon = int(max(0, min(price - 1, price - paid)))
            exp_pv = (exp_ord * u_pi) / online
            candidates.append((score, item, pair, cand_demo, price, coupon, avail, fac, exp_pv))
        if candidates:
            break

    if not candidates:
        return {'item': featured, 'demo': 'overview', 'price_yuan': int(ITEMS[featured]['base']), 'coupon_yuan': 0}

    candidates.sort(key=lambda x: x[0], reverse=True)
    _, item, pair, demo, price, coupon, avail, chosen_fac, exp_pv = candidates[0]

    _S['prev_online'] = online
    _S['prev_avail'] = list(avail)
    _S['prev_factor'] = chosen_fac
    _S['last_expected_pv'] = max(0.5, exp_pv)
    _S['last_act'] = (item, pair)
    _S['last_arm'] = chosen_arm

    act = {
        'item': item,
        'demo': demo,
        'price_yuan': int(price),
        'coupon_yuan': int(coupon),
    }
    if pair is not None:
        act['pair'] = pair
    return act
