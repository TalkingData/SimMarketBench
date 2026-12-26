import math

ITEMS = ['tee', 'shirt', 'jacket', 'trousers', 'skirt', 'vest']
LIST = {'tee': 99, 'shirt': 179, 'jacket': 329, 'trousers': 229, 'skirt': 169, 'vest': 139}
COST = {'tee': 37, 'shirt': 76, 'jacket': 158, 'trousers': 94, 'skirt': 62, 'vest': 51}
INITIAL = {'tee': 565, 'shirt': 380, 'jacket': 182, 'trousers': 324, 'skirt': 277, 'vest': 212}
AFFINITY = {'tee': 1.15, 'shirt': 1.00, 'jacket': 0.82, 'trousers': 1.05, 'skirt': 0.95, 'vest': 0.85}
# Rows are normalized so an even mix of the three question classes gives 1.0.
QMAP = {
    'tee': [1.333, 0.889, 0.778],
    'shirt': [0.828, 1.241, 0.931],
    'jacket': [0.700, 1.200, 1.100],
    'trousers': [0.879, 1.241, 0.879],
    'skirt': [0.842, 0.789, 1.368],
    'vest': [1.000, 0.800, 1.200],
}
DEMO = {
    'tee': {'overview': 1.03, 'fit': 1.02, 'fabric': 1.06, 'styling': 0.98},
    'shirt': {'overview': 0.97, 'fit': 1.11, 'fabric': 1.05, 'styling': 1.02},
    'jacket': {'overview': 0.95, 'fit': 1.04, 'fabric': 1.13, 'styling': 1.06},
    'trousers': {'overview': 0.96, 'fit': 1.13, 'fabric': 1.02, 'styling': 1.00},
    'skirt': {'overview': 0.96, 'fit': 1.03, 'fabric': 1.00, 'styling': 1.14},
    'vest': {'overview': 0.98, 'fit': 1.00, 'fabric': 1.04, 'styling': 1.11},
}
BASE_RETURN = {'tee': 0.22, 'shirt': 0.25, 'jacket': 0.19, 'trousers': 0.26, 'skirt': 0.30, 'vest': 0.23}
DEMOS = ['overview', 'fit', 'fabric', 'styling']
STATE = None


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def median2(a, b):
    return 0.5 * (a + b)


def fresh_state():
    return {
        'started': False,
        'round': 0,
        'cached': None,
        'pending': None,
        'hist': [],
        'recorded': set(),
        'q_ema': [1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0],
        'size_alpha': [3.0, 4.5, 2.5],
        'peer_base': None,
        'peer_mult': 1.0,
        'peer_climate': 1.0,
        'new_weight': 0.30,
        'traffic_err_a': 0.0,
        'traffic_err_b': 0.0,
        'avg_exposure': 300.0,
        'beta': 2.15,
    }


def rack_counts(obs):
    rack = obs.get('rack') if isinstance(obs, dict) else None
    out = {}
    for item in ITEMS:
        vals = rack.get(item) if isinstance(rack, dict) else None
        arr = []
        for s in range(3):
            try:
                v = int(vals[s])
            except Exception:
                v = INITIAL[item]
            arr.append(max(0, v))
        out[item] = arr
    return out


def exposure(obs, st):
    try:
        online = max(0.0, float(obs.get('online', 0)))
    except Exception:
        online = 0.0
    try:
        new = max(0.0, float(obs.get('new_visitors', 0)))
    except Exception:
        new = 0.0
    return max(10.0, online + st['new_weight'] * new)


def paid_from_action(action):
    try:
        return max(1, int(action.get('price_yuan', LIST[action.get('item', 'tee')])) - int(action.get('coupon_yuan', 0)))
    except Exception:
        return 99


def ingest(obs, receipt, st):
    r = int(obs.get('round', st['round'] + 1))
    p = st.get('pending')
    prev_obs = None
    action = None
    if p and int(p.get('round', -1)) == r - 1:
        prev_obs = p.get('obs')
        action = p.get('action')
    key = r - 1
    if key in st['recorded']:
        st['pending'] = None
        return
    if not isinstance(receipt, dict) or not receipt.get('item'):
        return
    item = receipt.get('item') if receipt.get('item') in ITEMS else 'tee'
    pair = receipt.get('pair') if receipt.get('pair') in ITEMS and receipt.get('pair') != item else None
    demo = receipt.get('demo') if receipt.get('demo') in DEMOS else 'overview'
    try:
        orders = max(0, int(receipt.get('orders', 0)))
    except Exception:
        orders = 0
    try:
        paid = max(1, int(receipt.get('paid_price_yuan', 0)))
    except Exception:
        paid = paid_from_action(action or {})
    try:
        coupon = max(0, int(receipt.get('coupon_yuan', 0)))
    except Exception:
        coupon = 0
    if action is None:
        pre = paid + coupon
        if pair:
            pre = LIST[item] + LIST[pair]
        action = {'item': item, 'pair': pair, 'demo': demo, 'price_yuan': pre, 'coupon_yuan': coupon}
    if prev_obs is None:
        prev_obs = obs
    E = exposure(prev_obs, st)
    pre = int(action.get('price_yuan', LIST[item] + (LIST[pair] if pair else 0)))
    list_total = LIST[item] + (LIST[pair] if pair else 0)
    x = math.log(max(1.0, paid) / max(1.0, list_total))
    peer_m = 1.0
    if prev_obs is not None:
        peers = prev_obs.get('peer_prices_yuan') or []
        if len(peers) >= 2:
            try:
                pm = median2(float(peers[0]), float(peers[1]))
                if pm > 0 and st.get('peer_base'):
                    peer_m = clamp((pm / st['peer_base']) ** 0.50, 0.86, 1.16)
            except Exception:
                pass
    h = {
        'round': key, 'item': item, 'pair': pair, 'demo': demo,
        'orders': orders, 'paid': paid, 'pre': pre, 'x': x,
        'E': E, 'peer_m': peer_m, 'age': 0, 'learn_orders': float(orders),
        'qmatch': 1.0,
    }
    st['hist'].append(h)
    st['recorded'].add(key)
    for old in st['hist']:
        if old is not h:
            old['age'] = old.get('age', 0) + 1
    st['avg_exposure'] = 0.85 * st['avg_exposure'] + 0.15 * E
    sizes = receipt.get('orders_by_size') or [0, 0, 0]
    sq = receipt.get('size_questions') or [0, 0, 0]
    prev_rack = prev_obs.get('rack') if isinstance(prev_obs, dict) else None
    for s in range(3):
        try:
            sold_s = max(0, int(sizes[s]))
            censored = False
            if isinstance(prev_rack, dict) and isinstance(prev_rack.get(item), list) and s < len(prev_rack[item]):
                avail_s = max(0, int(prev_rack[item][s]))
                censored = avail_s > 0 and sold_s >= avail_s
            # A sold-out size's order count is right-censored; do not treat
            # its truncated sales as evidence of low underlying demand.
            st['size_alpha'][s] += (0.25 * sold_s if censored else sold_s) + 0.05 * max(0, int(sq[s]))
        except Exception:
            pass
    # If one or more sizes sold out, infer demand from the uncensored size
    # mix.  This affects only rate learning, not order or revenue records.
    try:
        if not pair and isinstance(prev_rack, dict) and isinstance(prev_rack.get(item), list):
            av = [max(0, int(prev_rack[item][k])) for k in range(3)]
            so = [max(0, int(sizes[k])) for k in range(3)]
            cens = [av[k] > 0 and so[k] >= av[k] for k in range(3)]
            if any(cens):
                w = size_weights(st)
                unc = [k for k in range(3) if not cens[k] and w[k] > 0]
                if unc and sum(so[k] for k in unc) > 0:
                    d_hat = sum(so[k] for k in unc) / max(1e-6, sum(w[k] for k in unc))
                else:
                    d_hat = orders / 0.70
                h['learn_orders'] = float(clamp(max(orders, d_hat), orders, 1.8 * orders + 3.0))
    except Exception:
        pass
    qs = receipt.get('questions') or [0, 0, 0]
    try:
        qv = [max(0.0, float(qs[k])) for k in range(3)]
        qt = sum(qv)
        if qt > 0:
            share = [v / qt for v in qv]
            st['q_ema'] = [0.45 * st['q_ema'][k] + 0.55 * share[k] for k in range(3)]
    except Exception:
        pass
    # Infer whether the opening online count already includes new arrivals.
    # Compare the two most plausible stock-flow identities over transitions.
    try:
        stayed = max(0.0, float(receipt.get('stayed', 0)))
        cur_online = max(0.0, float(obs.get('online', 0)))
        prev_new = max(0.0, float(prev_obs.get('new_visitors', 0)))
        cur_new = max(0.0, float(obs.get('new_visitors', 0)))
        scale = max(50.0, cur_online)
        ea = abs(cur_online - stayed - prev_new) / scale
        eb = abs(cur_online - stayed - cur_new) / scale
        st['traffic_err_a'] = 0.90 * st['traffic_err_a'] + 0.10 * ea
        st['traffic_err_b'] = 0.90 * st['traffic_err_b'] + 0.10 * eb
        if st['traffic_err_a'] > 0 and st['traffic_err_b'] > 0:
            if st['traffic_err_a'] < 0.75 * st['traffic_err_b']:
                target = 1.0
            elif st['traffic_err_b'] < 0.75 * st['traffic_err_a']:
                target = 0.0
            else:
                target = 0.30
            st['new_weight'] = 0.80 * st['new_weight'] + 0.20 * target
    except Exception:
        pass
    try:
        prev_online = max(0.0, float(prev_obs.get('online', 0)))
        if prev_online >= 30:
            stay_y = clamp(stayed / max(20.0, E - 0.7 * orders), 0.0, 1.15)
            h['stay_y'] = stay_y
    except Exception:
        pass
    st['pending'] = None


def retention_bonus(st, demo, online, r):
    remaining = 18 - r
    if remaining <= 0:
        return 0.0
    vals = [h for h in st['hist'] if h.get('stay_y') is not None]
    if len(vals) < 2:
        return 0.0
    gw = 0.0
    gy = 0.0
    dw = 0.0
    dy = 0.0
    for h in vals:
        w = 0.90 ** h.get('age', 0)
        y = h['stay_y']
        gw += w
        gy += w * y
        if h['demo'] == demo:
            dw += w
            dy += w * y
    if gw <= 0:
        return 0.0
    baseline = gy / gw
    pred = (dy + 5.0 * baseline) / (dw + 5.0)
    horizon = min(3.0, 0.7 + 0.16 * remaining)
    return max(-0.35 * online, min(0.55 * online, online * horizon * 1.6 * (pred - baseline)))


def fit_beta(st):
    recs = [h for h in st['hist'] if not h.get('pair') and h['E'] > 0]
    if len(recs) < 2:
        return 2.15
    best_b = 2.15
    best_ll = -1e100
    weighted = []
    for bi in range(31):
        b = 1.0 + 3.2 * bi / 30.0
        ll = -0.5 * ((b - 2.15) / 1.15) ** 2
        for item in ITEMS:
            rr = [h for h in recs if h['item'] == item]
            if not rr:
                continue
            den = 0.0
            orders = 0.0
            for h in rr:
                w = 0.94 ** h.get('age', 0)
                demo_m = DEMO[item].get(h['demo'], 1.0)
                mu_e = h['E'] * demo_m * h['peer_m'] * math.exp(-b * h['x'])
                den += w * mu_e
                orders += w * h.get('learn_orders', h['orders'])
            prior_a = 3.0 * AFFINITY[item]
            rate = (orders + prior_a) / (den + 120.0)
            for h in rr:
                w = 0.94 ** h.get('age', 0)
                demo_m = DEMO[item].get(h['demo'], 1.0)
                mu = h['E'] * demo_m * h['peer_m'] * math.exp(-b * h['x']) * rate
                ll += w * (h.get('learn_orders', h['orders']) * math.log(mu + 1e-8) - mu)
        if ll > best_ll:
            best_ll = ll
            best_b = b
    # A small posterior average avoids jumping between grid endpoints.
    logs = []
    vals = []
    for bi in range(31):
        b = 1.0 + 3.2 * bi / 30.0
        ll = -0.5 * ((b - 2.15) / 1.15) ** 2
        for item in ITEMS:
            rr = [h for h in recs if h['item'] == item]
            if not rr:
                continue
            den = orders = 0.0
            for h in rr:
                w = 0.94 ** h.get('age', 0)
                demo_m = DEMO[item].get(h['demo'], 1.0)
                den += w * h['E'] * demo_m * h['peer_m'] * math.exp(-b * h['x'])
                orders += w * h.get('learn_orders', h['orders'])
            rate = (orders + 3.0 * AFFINITY[item]) / (den + 120.0)
            for h in rr:
                w = 0.94 ** h.get('age', 0)
                demo_m = DEMO[item].get(h['demo'], 1.0)
                mu = h['E'] * demo_m * h['peer_m'] * math.exp(-b * h['x']) * rate
                ll += w * (h.get('learn_orders', h['orders']) * math.log(mu + 1e-8) - mu)
        vals.append(b)
        logs.append(ll)
    mx = max(logs)
    weights = [math.exp(max(-60.0, v - mx)) for v in logs]
    mean = sum(v * w for v, w in zip(vals, weights)) / max(1e-12, sum(weights))
    return clamp(0.35 * best_b + 0.65 * mean, 1.0, 4.2)


def estimate_rates(st, beta):
    recs = [h for h in st['hist'] if not h.get('pair')]
    total_o = 5.0
    total_e = 200.0
    for h in recs:
        w = 0.94 ** h.get('age', 0)
        demo_m = DEMO[h['item']].get(h['demo'], 1.0)
        adj = h['E'] * demo_m * h['peer_m'] * math.exp(-beta * h['x'])
        total_o += w * h['orders']
        total_e += w * adj
    global_r = clamp(total_o / total_e, 0.0008, 0.20)
    rates = {}
    upper = {}
    for item in ITEMS:
        alpha = global_r * AFFINITY[item] * 120.0
        beta_e = 120.0
        orders = 0.0
        trials = 0
        for h in recs:
            if h['item'] != item:
                continue
            trials += 1
            w = 0.94 ** h.get('age', 0)
            demo_m = DEMO[item].get(h['demo'], 1.0)
            adj = h['E'] * demo_m * h['peer_m'] * math.exp(-beta * h['x'])
            alpha += w * h['orders']
            beta_e += w * adj
            orders += w * h.get('learn_orders', h['orders'])
        mean = alpha / beta_e
        z = 1.05 if st['round'] <= 8 else 0.42
        up = (alpha + z * math.sqrt(max(0.5, alpha))) / beta_e
        rates[item] = {'mean': mean, 'upper': up, 'trials': trials, 'orders': orders, 'beta_e': beta_e}
    return global_r, rates


def demo_multiplier(st, item, demo, rates, beta):
    prior = DEMO[item][demo]
    ao = 0.0
    mu = 0.0
    for h in st['hist']:
        if h.get('pair') or h['item'] != item or h['demo'] != demo:
            continue
        w = 0.94 ** h.get('age', 0)
        base = h['E'] * rates[item]['mean'] * h['peer_m'] * math.exp(-beta * h['x'])
        ao += w * h.get('learn_orders', h['orders'])
        mu += w * base
    # Three expected orders of prior shrinkage keeps a noisy first trial from dominating.
    return clamp((ao + 3.0 * prior) / (mu + 3.0), 0.72, 1.48)


def pair_acceptance(st, rates, beta):
    ao = 0.0
    mu = 0.0
    trials = 0
    for h in st['hist']:
        if not h.get('pair'):
            continue
        i, j = h['item'], h['pair']
        rbase = max(rates[i]['mean'], 0.65 * rates[i]['mean'] + 0.35 * rates[j]['mean'])
        lt = LIST[i] + LIST[j]
        dm = 0.5 * (DEMO[i].get(h['demo'], 1.0) + DEMO[j].get(h['demo'], 1.0))
        base = h['E'] * rbase * h['peer_m'] * math.exp(-beta * math.log(max(1, h['paid']) / lt)) * dm
        w = 0.94 ** h.get('age', 0)
        ao += w * h.get('learn_orders', h['orders'])
        mu += w * base
        trials += 1
    alpha = 2.0 + ao
    b = 5.0 + mu
    mean = clamp(alpha / b, 0.12, 1.60)
    upper = clamp((alpha + (0.75 if st['round'] <= 11 else 0.32) * math.sqrt(max(1.0, alpha))) / b, 0.10, 1.85)
    return mean, upper, trials


def size_weights(st):
    a = [max(0.2, v) for v in st['size_alpha']]
    tot = sum(a)
    return [v / tot for v in a]


def question_context(st):
    q = st['q_ema']
    out = {}
    for item in ITEMS:
        m = sum(q[k] * QMAP[item][k] for k in range(3))
        out[item] = clamp(m ** 0.60, 0.80, 1.24)
    return out


def size_concern(obs, st):
    receipt = obs.get('receipt') if isinstance(obs, dict) else {}
    if not isinstance(receipt, dict) or not receipt.get('size_questions'):
        return 0.45
    try:
        sq = sum(max(0, int(v)) for v in receipt.get('size_questions'))
        qs = sum(max(0, int(v)) for v in receipt.get('questions'))
        return clamp((sq / max(1.0, sq + 0.65 * qs)) / 0.38, 0.0, 1.4)
    except Exception:
        return 0.45


def return_rate(item, demo, depth, concern):
    r = BASE_RETURN[item]
    if demo == 'fit':
        r -= 0.015 + 0.022 * concern
    elif demo == 'fabric' and item in ('shirt', 'jacket', 'trousers'):
        r -= 0.012
    elif demo == 'styling':
        r -= 0.005
    if depth > 0.15:
        r += 0.040 * min(1.0, (depth - 0.15) / 0.30)
    return clamp(r, 0.08, 0.46)


def unit_contribution(paid, cost, ret):
    return 0.97 * paid * (1.0 - ret) - cost * (1.0 - ret) - 8.0 - 14.0 * ret


def fatigue(st, item, pair):
    n = 0
    for h in reversed(st['hist']):
        if h['item'] == item and h.get('pair') == pair:
            n += 1
        else:
            break
    if n <= 0:
        return 1.0
    return max(0.76, 0.93 ** n)


def opportunity_cost(st, item, rack, rates, E):
    future = max(0, 18 - st['round'])  # rounds after the current one
    if future <= 0:
        return 0.0
    rr = rates[item]
    trials = rr['trials']
    prior_vel = rr['mean'] * st['avg_exposure']
    if trials:
        vel = (rr['orders'] + 2.0 * prior_vel) / (trials + 2.0)
    else:
        vel = prior_vel
    stock = sum(rack[item])
    future_demand = vel * future
    if future_demand <= 0.01 or stock <= 0:
        return 0.0
    shortage = clamp((vel * (future + 1) - stock) / future_demand, 0.0, 1.0)
    if shortage <= 0:
        return 0.0
    ret = BASE_RETURN[item]
    margin = max(10.0, unit_contribution(LIST[item], COST[item], ret))
    return shortage * 0.62 * margin


def capped_orders(D, avail, weights):
    total = 0.0
    for s in range(3):
        total += min(max(0.0, D * weights[s]), max(0.0, float(avail[s])))
    return total


def fallback(obs):
    item = 'tee'
    if isinstance(obs, dict) and obs.get('featured') in ITEMS:
        item = obs['featured']
    try:
        rack = rack_counts(obs)
        if sum(rack[item]) <= 0:
            item = max(ITEMS, key=lambda i: sum(rack[i]))
    except Exception:
        pass
    return {'item': item, 'pair': None, 'demo': 'fit', 'price_yuan': LIST[item], 'coupon_yuan': 0}


def decide(observation):
    global STATE
    try:
        obs = observation if isinstance(observation, dict) else {}
        r = int(obs.get('round', 1))
        if r < 1 or r > 18:
            return fallback(obs)
        if STATE is None:
            STATE = fresh_state()
        st = STATE
        if r == 1 and st.get('started'):
            STATE = fresh_state()
            st = STATE
        if st.get('round') == r and st.get('cached') is not None:
            return dict(st['cached'])
        if r > 1:
            ingest(obs, obs.get('receipt') or {}, st)
        st['round'] = r
        st['started'] = True
        peers = obs.get('peer_prices_yuan') or []
        if len(peers) >= 2:
            try:
                pm = max(1.0, median2(float(peers[0]), float(peers[1])))
                if st['peer_base'] is None:
                    st['peer_base'] = pm
                st['peer_mult'] = clamp((pm / st['peer_base']) ** 0.50, 0.86, 1.16)
                st['peer_climate'] = clamp((pm / 155.0) ** 0.18, 0.90, 1.10)
            except Exception:
                pass
        rack = rack_counts(obs)
        E = exposure(obs, st)
        beta = fit_beta(st)
        st['beta'] = beta
        global_r, rates = estimate_rates(st, beta)
        qctx = question_context(st)
        sw = size_weights(st)
        concern = size_concern(obs, st)
        effective_beta = beta
        # Absolute current peer climate has only a small effect.
        peer_now = st['peer_mult'] * st['peer_climate']
        forced_explore = False and r <= 6 and any(rates[i]['trials'] == 0 and sum(rack[i]) > 0 for i in ITEMS)
        forced_factor = 0.91 if forced_explore else 0.92
        best_score = -1e100
        best_action = None
        best_info = None
        price_fs = [1.00, 0.96, 0.92, 0.88, 0.84, 0.80, 0.76, 0.72, 0.68]
        if r >= 10 or beta >= 2.8:
            price_fs += [0.64, 0.60]
        if r >= 14 or beta >= 3.45:
            price_fs += [0.56, 0.52]
        if r >= 17:
            price_fs += [0.48, 0.44]

        def consider(item, pair, demo, paid, score, orders, contrib):
            nonlocal best_score, best_action, best_info
            if score > best_score:
                pre = LIST[item] + (LIST[pair] if pair else 0)
                paid = max(1, int(round(paid)))
                pre = max(pre, paid)
                coupon = max(0, pre - paid)
                if coupon >= pre:
                    return
                best_score = score
                best_action = {'item': item, 'pair': pair, 'demo': demo, 'price_yuan': int(pre), 'coupon_yuan': int(coupon)}
                best_info = (orders, contrib)

        # Single-item candidates.
        for item in ITEMS:
            if sum(rack[item]) <= 0:
                continue
            if forced_explore and rates[item]['trials'] > 0:
                continue
            opp = opportunity_cost(st, item, rack, rates, E)
            proven_inelastic = beta <= 1.65 and any(
                not h.get('pair') and h['item'] == item and h['orders'] >= 15 and h['paid'] >= 0.98 * LIST[item]
                for h in st['hist']
            )
            item_price_fs = price_fs + ([1.04, 1.08] if r >= 10 and proven_inelastic else [])
            for demo in DEMOS:
                dm0 = demo_multiplier(st, item, demo, rates, beta)
                qd, qc, qs = st['q_ema']
                if demo == 'fit':
                    dm0 *= 1.0 + 0.13 * (3.0 * qc - 1.0) + 0.055 * concern
                elif demo == 'styling':
                    dm0 *= 1.0 + 0.15 * (3.0 * qs - 1.0)
                elif demo == 'fabric':
                    dm0 *= 1.0 + 0.08 * (3.0 * qd - 1.0)
                elif demo == 'overview':
                    dm0 *= 1.0 + 0.04 * (3.0 * qd - 1.0)
                for fi, f in enumerate(item_price_fs):
                    if forced_explore and abs(f - forced_factor) > 0.021:
                        continue
                    paid = max(1, int(round(LIST[item] * f)))
                    depth = clamp(1.0 - paid / LIST[item], 0.0, 0.45)
                    x = math.log(paid / LIST[item])
                    coupon_salience = 1.0 + 0.22 * depth
                    ret = return_rate(item, demo, depth, concern)
                    contrib = unit_contribution(paid, COST[item], ret)
                    min_contrib = 6.0 if r <= 15 else (3.0 if r == 16 else 0.8)
                    if contrib < min_contrib:
                        continue
                    q = rates[item]['upper'] * math.exp(-effective_beta * x) * dm0 * qctx[item] * peer_now * coupon_salience
                    q *= fatigue(st, item, None)
                    q = min(0.80, max(0.0, q))
                    D = E * q
                    orders = capped_orders(D, rack[item], sw)
                    score = orders * (contrib - opp)
                    # Price and demo information are valuable while enough live rounds remain.
                    probe = 0.0
                    if r <= 13 and not forced_explore:
                        own = [h for h in st['hist'] if not h.get('pair') and h['item'] == item]
                        if paid >= 0.985 * LIST[item] and not any(h['paid'] >= 0.985 * LIST[item] for h in own):
                            probe += 0.085
                        if paid <= 0.85 * LIST[item] and not any(h['paid'] <= 0.85 * LIST[item] for h in own):
                            probe += 0.085
                        if not own and r <= 10:
                            probe += 0.25
                        if not any(h['demo'] == demo for h in own):
                            probe += 0.022 if r <= 10 else 0.0
                    score += E * probe
                    score += retention_bonus(st, demo, obs.get('online', E), r)
                    if score > -1e90:
                        consider(item, None, demo, paid, score, orders, contrib)

        # Pair candidates. They are evaluated with a conservative whole-order return probability.
        pair_mean, pair_upper, pair_trials = pair_acceptance(st, rates, beta)
        for item in ITEMS:
            if sum(rack[item]) <= 0:
                continue
            if forced_explore:
                # During the initial comparison block, learn each item alone.
                if rates[item]['trials'] > 0:
                    continue
            for second in ITEMS:
                if second == item or sum(rack[second]) <= 0:
                    continue
                common_total = sum(min(rack[item][s], rack[second][s]) for s in range(3))
                if common_total <= 0:
                    continue
                if r <= 2 or forced_explore:
                    continue
                # Avoid exploring bundles when one component is nearly sold out.
                if common_total < 12 and pair_trials == 0:
                    continue
                opp = opportunity_cost(st, item, rack, rates, E) + opportunity_cost(st, second, rack, rates, E)
                rbase = max(rates[item]['upper'], 0.65 * rates[item]['upper'] + 0.35 * rates[second]['upper'])
                for demo in ('overview', 'fit', 'fabric', 'styling'):
                    dm = 0.5 * (demo_multiplier(st, item, demo, rates, beta) + demo_multiplier(st, second, demo, rates, beta))
                    if demo == 'styling':
                        dm *= 1.0 + 0.14 * (3.0 * st['q_ema'][2] - 1.0)
                    for f in (1.00, 0.94, 0.88, 0.82):
                        paid = max(2, int(round((LIST[item] + LIST[second]) * f)))
                        depth = 1.0 - f
                        ri = return_rate(item, demo, depth, concern)
                        rj = return_rate(second, demo, depth, concern)
                        ret = clamp(1.0 - (1.0 - ri) * (1.0 - rj), 0.12, 0.56)
                        cost = COST[item] + COST[second]
                        contrib = unit_contribution(paid, cost, ret)
                        if contrib < (8.0 if r <= 15 else 3.0 if r == 16 else 1.0):
                            continue
                        x = math.log(paid / (LIST[item] + LIST[second]))
                        q = rbase * pair_upper * math.exp(-effective_beta * x) * dm * peer_now
                        q *= 0.5 * (qctx[item] + qctx[second]) * (1.0 + 0.18 * depth)
                        q *= fatigue(st, item, second)
                        q = min(0.70, max(0.0, q))
                        avail = [min(rack[item][s], rack[second][s]) for s in range(3)]
                        orders = capped_orders(E * q, avail, sw)
                        score = orders * (contrib - opp)
                        if r <= 6 and pair_trials < 1:
                            score += E * 1.20
                        elif r <= 9 and pair_trials < 1:
                            score += E * 0.015
                        if r <= 12 and pair_trials < 3:
                            score += E * 0.015
                        consider(item, second, demo, paid, score, orders, contrib)

        if best_action is None:
            return fallback(obs)
        st['cached'] = dict(best_action)
        st['pending'] = {'round': r, 'obs': {**obs, 'rack': rack}, 'action': dict(best_action)}
        return dict(best_action)
    except Exception:
        try:
            act = fallback(obs if isinstance(obs, dict) else {})
        except Exception:
            act = {'item': 'tee', 'pair': None, 'demo': 'fit', 'price_yuan': 99, 'coupon_yuan': 0}
        try:
            if STATE is not None:
                STATE['cached'] = dict(act)
                STATE['pending'] = {'round': int(obs.get('round', 1)), 'obs': obs, 'action': dict(act)}
        except Exception:
            pass
        return act
