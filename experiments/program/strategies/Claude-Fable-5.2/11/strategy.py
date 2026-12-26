import math

ITEMS = ('tee', 'shirt', 'jacket', 'trousers', 'skirt', 'vest')
REG = {'tee': 99, 'shirt': 179, 'jacket': 329, 'trousers': 229, 'skirt': 169, 'vest': 139}
COST = {'tee': 37, 'shirt': 76, 'jacket': 158, 'trousers': 94, 'skirt': 62, 'vest': 51}

D = 14
BIAS = 0
ITEM_FEATURE = {'shirt': 1, 'jacket': 2, 'trousers': 3, 'skirt': 4, 'vest': 5}
I_PAIR = 6
I_SYN = 7
I_FIT = 8
I_FABRIC = 9
I_STYLING = 10
I_DEMO_MATCH = 11
I_PRICE_REG = 12
I_PRICE_PEER = 13
NP_IDX = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11)

DEMOS = ('overview', 'fit', 'fabric', 'styling')
PREFERRED_DEMO = {'tee': 'overview', 'shirt': 'fit', 'jacket': 'fabric',
                  'trousers': 'fit', 'skirt': 'styling', 'vest': 'styling'}

FIT_NEED = {'tee': 0.2, 'shirt': 0.8, 'jacket': 0.8, 'trousers': 0.9, 'skirt': 0.6, 'vest': 0.5}
FABRIC_NEED = {'tee': 0.3, 'shirt': 0.7, 'jacket': 0.9, 'trousers': 0.6, 'skirt': 0.6, 'vest': 0.8}
STYLING_NEED = {'tee': 0.6, 'shirt': 0.4, 'jacket': 0.7, 'trousers': 0.4, 'skirt': 0.9, 'vest': 0.9}

def _center(d):
    m = sum(d.values()) / float(len(d))
    return {k: v - m for k, v in d.items()}

NEED_CENTER = {
    'fit': _center(FIT_NEED),
    'fabric': _center(FABRIC_NEED),
    'styling': _center(STYLING_NEED),
}

PAIR_SYN = {
    ('skirt', 'tee'): 1.0,
    ('shirt', 'trousers'): 1.0,
    ('shirt', 'vest'): 0.9,
    ('skirt', 'vest'): 0.9,
    ('jacket', 'trousers'): 0.9,
    ('jacket', 'skirt'): 0.7,
    ('shirt', 'skirt'): 0.6,
    ('trousers', 'vest'): 0.5,
    ('tee', 'trousers'): 0.4,
    ('jacket', 'shirt'): 0.4,
    ('jacket', 'vest'): 0.4,
    ('skirt', 'trousers'): 0.4,
    ('tee', 'shirt'): 0.3,
    ('tee', 'vest'): 0.3,
}

KEEP_BASE = {'tee': 0.84, 'shirt': 0.78, 'jacket': 0.73,
             'trousers': 0.71, 'skirt': 0.78, 'vest': 0.80}

MU0 = [0.0] * D
PREC0 = [1.0] * D
MU0[BIAS] = -3.05
PREC0[BIAS] = 0.30
for _i, _v in ((1, -0.30), (2, -0.90), (3, -0.45), (4, -0.60), (5, -0.80)):
    MU0[_i] = _v
    PREC0[_i] = 1.5
MU0[I_PAIR] = -0.35
PREC0[I_PAIR] = 1.5
MU0[I_SYN] = 0.20
PREC0[I_SYN] = 2.0
MU0[I_FIT] = 0.0
PREC0[I_FIT] = 3.0
MU0[I_FABRIC] = 0.0
PREC0[I_FABRIC] = 3.0
MU0[I_STYLING] = 0.0
PREC0[I_STYLING] = 3.0
MU0[I_DEMO_MATCH] = 0.30
PREC0[I_DEMO_MATCH] = 1.5
MU0[I_PRICE_REG] = -1.9
PREC0[I_PRICE_REG] = 0.40
MU0[I_PRICE_PEER] = -0.7
PREC0[I_PRICE_PEER] = 0.40

def _new_state():
    return {
        'history': [],
        'pending_obs': None,
        'pending_action': None,
        'last_round': 0,
        'last_processed': 0,
        'new_factor': 0.5,
        'nf_updates': 0,
        'size_alpha': [10.0, 15.0, 8.0],
    }

_STATE = _new_state()

def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))

def _solve(A, b):
    n = len(b)
    M = [list(A[i]) + [b[i]] for i in range(n)]
    for col in range(n):
        piv = col
        best = abs(M[col][col])
        for r in range(col + 1, n):
            v = abs(M[r][col])
            if v > best:
                best = v
                piv = r
        if best < 1e-12:
            continue
        if piv != col:
            M[col], M[piv] = M[piv], M[col]
        inv = 1.0 / M[col][col]
        for j in range(col, n + 1):
            M[col][j] *= inv
        for r in range(n):
            if r == col:
                continue
            f = M[r][col]
            if f == 0.0:
                continue
            for j in range(col, n + 1):
                M[r][j] -= f * M[col][j]
    return [M[i][n] for i in range(n)]

def _inverse(A):
    n = len(A)
    cols = []
    for i in range(n):
        e = [0.0] * n
        e[i] = 1.0
        cols.append(_solve(A, e))
    return [[cols[j][i] for j in range(n)] for i in range(n)]

def _clamp(v, lo, hi):
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v

def _exposure(obs):
    online = max(0.0, float(obs.get('online', 0) or 0))
    new = max(0.0, float(obs.get('new_visitors', 0) or 0))
    return max(1.0, online + _STATE.get('new_factor', 0.5) * new)

def _update_new_factor(obs, receipt):
    # Keep a conservative fixed blend of online and new visitors.  Trying to infer
    # the exact carry-over from stayed/new is noisy and can destabilise the fit.
    _STATE['new_factor'] = 0.5

def _size_weights():
    a = _STATE['size_alpha']
    t = float(sum(a))
    if t <= 0.0:
        return [0.30, 0.45, 0.25]
    return [a[0] / t, a[1] / t, a[2] / t]

def _caps_for(rack, item, pair):
    out = [0, 0, 0]
    ai = rack.get(item) or [0, 0, 0]
    ap = rack.get(pair) if pair else None
    for i in range(3):
        v = int(ai[i]) if i < len(ai) else 0
        if ap is not None:
            w = int(ap[i]) if i < len(ap) else 0
            v = min(v, w)
        out[i] = max(0, v)
    return out

def _size_update(prev_obs, prev_action, receipt):
    a = _STATE['size_alpha']
    try:
        orders = int(receipt.get('orders', 0) or 0)
        by = receipt.get('orders_by_size')
        caps = _caps_for(prev_obs.get('rack', {}), prev_action.get('item'), prev_action.get('pair'))
        cap_total = sum(caps)
        capped = cap_total > 0 and orders >= max(1, int(0.90 * cap_total))
        if (not capped) and orders > 0 and isinstance(by, list) and len(by) == 3:
            for i in range(3):
                a[i] += 0.25 + max(0.0, float(by[i]))
        sq = receipt.get('size_questions')
        if isinstance(sq, list) and len(sq) == 3:
            for i in range(3):
                a[i] += 0.10 * min(20.0, max(0.0, float(sq[i])))
        tot = sum(a)
        if tot > 800.0:
            f = 100.0 / tot
            for i in range(3):
                a[i] *= f
    except Exception:
        pass

def _demo_suit(item, pair, demo):
    if demo == 'overview':
        return 0.55
    if demo == 'fit':
        d = FIT_NEED
    elif demo == 'fabric':
        d = FABRIC_NEED
    else:
        d = STYLING_NEED
    if pair is None:
        return d.get(item, 0.5)
    return 0.5 * (d.get(item, 0.5) + d.get(pair, 0.5))

def _pair_syn(item, pair):
    if pair is None:
        return 0.0
    if item == pair:
        return 0.0
    return PAIR_SYN.get((item, pair), PAIR_SYN.get((pair, item), 0.20))

def _peer_avg(obs):
    pp = obs.get('peer_prices_yuan') if obs else None
    vals = []
    if isinstance(pp, (list, tuple)):
        for v in pp:
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                vals.append(float(v))
    if vals:
        return sum(vals) / float(len(vals))
    return 120.0

def _peer_reference(obs, item, pair):
    feat = obs.get('featured') if obs else None
    if feat not in REG:
        feat = 'tee'
    reg_total = REG[item] + (REG[pair] if pair else 0)
    return _peer_avg(obs) * float(reg_total) / float(REG[feat])

def _feature_x(item, pair, demo, paid, peer_ref):
    x = [0.0] * D
    x[BIAS] = 1.0
    if pair is None:
        if item in ITEM_FEATURE:
            x[ITEM_FEATURE[item]] = 1.0
    else:
        if item in ITEM_FEATURE:
            x[ITEM_FEATURE[item]] += 0.5
        if pair in ITEM_FEATURE:
            x[ITEM_FEATURE[pair]] += 0.5
        x[I_PAIR] = 1.0
        syn = _pair_syn(item, pair)
        if demo == 'styling':
            syn *= 1.25
        x[I_SYN] = syn
    if demo == 'fit':
        x[I_FIT] = 1.0
    elif demo == 'fabric':
        x[I_FABRIC] = 1.0
    elif demo == 'styling':
        x[I_STYLING] = 1.0
    x[I_DEMO_MATCH] = _demo_suit(item, pair, demo) - 0.55
    reg_total = REG[item] + (REG[pair] if pair else 0)
    x[I_PRICE_REG] = _clamp((float(paid) / float(reg_total)) - 1.0, -0.65, 1.60)
    pr = max(1.0, float(peer_ref))
    x[I_PRICE_PEER] = _clamp((float(paid) - pr) / pr, -0.85, 1.60)
    return x

def _fit_model():
    beta = list(MU0)
    H_last = None
    for _it in range(8):
        grad = [0.0] * D
        H = [[0.0] * D for _ in range(D)]
        for i in range(D):
            grad[i] = -PREC0[i] * (beta[i] - MU0[i])
            H[i][i] = PREC0[i]
        n_used = 0
        hist = _STATE['history']
        nh = len(hist)
        for hi, h in enumerate(hist):
            rcp = h.get('receipt') or {}
            orders = int(rcp.get('orders', 0) or 0)
            expo = float(h.get('exposure', 1.0) or 1.0)
            if expo < 3.0:
                continue
            caps = _caps_for(h.get('rack_before') or {}, h.get('item'), h.get('pair'))
            cap_total = sum(caps)
            if cap_total <= 0:
                continue
            by = rcp.get('orders_by_size')
            if isinstance(by, list) and len(by) == 3:
                if any(caps[i] > 0 and int(by[i]) >= caps[i] for i in range(3)):
                    continue
            if orders >= max(1, int(0.90 * cap_total)):
                continue
            x = _feature_x(h['item'], h['pair'], h['demo'], h['price'], h['peer'])
            eta = _dot(x, beta)
            eta = _clamp(eta, -14.0, 4.0)
            mu = math.exp(eta) * expo
            # recency weighting (very mild)
            w = 0.94 ** max(0, nh - 1 - hi)
            diff = w * (orders - mu)
            for i in range(D):
                if x[i] == 0.0:
                    continue
                grad[i] += diff * x[i]
                wmu = w * mu * x[i]
                for j in range(D):
                    if x[j] != 0.0:
                        H[i][j] += wmu * x[j]
            n_used += 1
        # solve H * delta = grad
        try:
            delta = _solve(H, grad)
        except Exception:
            break
        step = 1.0
        maxd = max(abs(v) for v in delta) if delta else 0.0
        if maxd > 2.0:
            step = 2.0 / maxd
        for i in range(D):
            beta[i] += step * delta[i]
        H_last = H
        if maxd < 1e-5:
            break
    if H_last is None:
        H_last = [[0.0] * D for _ in range(D)]
        for i in range(D):
            H_last[i][i] = PREC0[i]
    try:
        cov = _inverse(H_last)
    except Exception:
        cov = [[0.0] * D for _ in range(D)]
        for i in range(D):
            cov[i][i] = 1.0 / max(0.05, PREC0[i])
    return beta, cov

def _keep_prob(item, pair, demo, paid):
    k = KEEP_BASE[item]
    if pair is not None:
        k = min(k, KEEP_BASE[pair])
        k *= 0.90
    fit = FIT_NEED[item] if pair is None else 0.5 * (FIT_NEED[item] + FIT_NEED[pair])
    fab = FABRIC_NEED[item] if pair is None else 0.5 * (FABRIC_NEED[item] + FABRIC_NEED[pair])
    sty = STYLING_NEED[item] if pair is None else 0.5 * (STYLING_NEED[item] + STYLING_NEED[pair])
    if demo == 'fit':
        k += 0.085 * fit
    elif demo == 'fabric':
        k += 0.065 * fab
    elif demo == 'styling':
        k += 0.050 if pair is not None else 0.035 * sty
    reg_total = REG[item] + (REG[pair] if pair else 0)
    disc = max(0.0, 1.0 - float(paid) / float(reg_total))
    k -= 0.035 * disc
    return _clamp(k, 0.32, 0.94)

def _margin(item, pair, demo, paid):
    k = _keep_prob(item, pair, demo, paid)
    cost = COST[item] + (COST[pair] if pair else 0)
    return (0.97 * float(paid) - float(cost)) * k - 8.0 - (1.0 - k) * 14.0

def _expected_orders(lam, caps, weights):
    s = 0.0
    for i in range(3):
        s += min(max(0.0, lam) * weights[i], float(caps[i]))
    return s

def _price_candidates(reg_total, round_no):
    fs = [0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90,
          0.94, 0.97, 1.00, 1.03, 1.06, 1.10, 1.15, 1.20, 1.25, 1.30]
    out = set()
    for f in fs:
        out.add(max(1, int(round(reg_total * f))))
    out.add(max(1, reg_total))
    return sorted(out)

def _candidate_profit(obs, item, pair, demo, paid, beta, exposure, weights):
    caps = _caps_for(obs.get('rack') or {}, item, pair)
    if sum(caps) <= 0:
        return -1e18, 0.0
    peer_ref = _peer_reference(obs, item, pair)
    x = _feature_x(item, pair, demo, paid, peer_ref)
    eta = _clamp(_dot(x, beta), -14.0, 4.0)
    lam = math.exp(eta) * exposure
    eo = _expected_orders(lam, caps, weights)
    return eo * _margin(item, pair, demo, paid), eo

def _choose_best(obs, beta, cov, weights, round_no, exploration=True):
    rack = obs.get('rack') or {}
    exposure = _exposure(obs)
    kappa = 0.65 if round_no <= 4 else (0.40 if round_no <= 9 else 0.18)
    if not exploration:
        kappa = 0.0
    # if inventory very tight, less exploration
    best = None
    best_score = -1e30
    for item in ITEMS:
        if sum(_caps_for(rack, item, None)) <= 0:
            continue
        pair_opts = [None]
        if round_no >= 2:
            for p in ITEMS:
                if p != item and sum(_caps_for(rack, item, p)) > 0:
                    pair_opts.append(p)
        for pair in pair_opts:
            reg_total = REG[item] + (REG[pair] if pair else 0)
            prices = _price_candidates(reg_total, round_no)
            for demo in DEMOS:
                # compute structural variance once per item/pair/demo
                x0 = _feature_x(item, pair, demo, reg_total,
                                _peer_reference(obs, item, pair))
                var = 0.0
                if kappa > 0.0:
                    for i in NP_IDX:
                        if x0[i] == 0.0:
                            continue
                        row = cov[i]
                        xi = x0[i]
                        for j in NP_IDX:
                            if x0[j] != 0.0:
                                var += xi * x0[j] * row[j]
                bonus = kappa * math.sqrt(max(0.0, var))
                # choose best price by posterior mean profit
                price_best = reg_total
                score_best = -1e30
                for paid in prices:
                    prof, eo = _candidate_profit(obs, item, pair, demo, paid, beta, exposure, weights)
                    if prof <= 0.0:
                        continue
                    if prof > score_best:
                        score_best = prof
                        price_best = paid
                if score_best <= 0.0:
                    continue
                # add one standard deviation structural exploration value
                if bonus > 0.0:
                    # approximate: multiplying profit by e^bonus (if orders not capped)
                    score = score_best * math.exp(min(1.5, bonus))
                else:
                    score = score_best
                if pair is None:
                    score *= 1.03
                if score > best_score:
                    best_score = score
                    best = (item, pair, demo, price_best)
    return best

def _forced_round(obs, round_no):
    # First six rounds: test each item once, single, at the preferred demo,
    # using slightly different price ratios to learn elasticity.
    if round_no > 6:
        return None
    seq = ['tee', 'shirt', 'jacket', 'trousers', 'skirt', 'vest']
    item = seq[round_no - 1]
    rack = obs.get('rack') or {}
    if sum(_caps_for(rack, item, None)) <= 0:
        return None
    ratio = {1: 1.00, 2: 0.94, 3: 1.04, 4: 1.00, 5: 0.94, 6: 1.04}.get(round_no, 1.00)
    paid = max(1, int(round(REG[item] * ratio)))
    demo = PREFERRED_DEMO[item]
    # for tee, overview is more natural
    if item == 'tee':
        demo = 'overview'
    return item, None, demo, paid

def _make_action(item, pair, demo, paid):
    reg_total = int(REG[item] + (REG[pair] if pair else 0))
    paid = int(max(1, paid))
    if paid <= reg_total:
        list_price = reg_total
        coupon = reg_total - paid
    else:
        list_price = paid
        coupon = 0
    list_price = max(1, list_price)
    coupon = int(_clamp(coupon, 0, list_price - 1))
    return {
        'item': item,
        'pair': pair,
        'demo': demo,
        'price_yuan': int(list_price),
        'coupon_yuan': int(coupon),
    }

def _record_previous(obs):
    receipt = obs.get('receipt')
    if not isinstance(receipt, dict) or not receipt:
        return
    prev_obs = _STATE.get('pending_obs')
    prev_act = _STATE.get('pending_action')
    if not isinstance(prev_obs, dict) or not isinstance(prev_act, dict):
        return
    prev_round = int(prev_obs.get('round', 0) or 0)
    if prev_round <= 0 or prev_round <= _STATE.get('last_processed', 0):
        return
    if receipt.get('item') is None:
        return
    _STATE['last_processed'] = prev_round
    _update_new_factor(obs, receipt)
    _size_update(prev_obs, prev_act, receipt)
    item = prev_act.get('item', receipt.get('item'))
    pair = prev_act.get('pair', receipt.get('pair'))
    demo = prev_act.get('demo', receipt.get('demo', 'overview'))
    price = int(receipt.get('paid_price_yuan', 1) or 1)
    expo = _exposure(prev_obs)
    hist = {
        'round': prev_round,
        'item': item,
        'pair': pair,
        'demo': demo,
        'price': price,
        'exposure': expo,
        'peer': _peer_reference(prev_obs, item, pair),
        'rack_before': prev_obs.get('rack') or {},
        'receipt': receipt,
    }
    _STATE['history'].append(hist)

def decide(observation):
    obs = observation if isinstance(observation, dict) else {}
    round_no = int(obs.get('round', 1) or 1)
    if round_no == 1:
        _STATE.clear()
        _STATE.update(_new_state())
    try:
        _record_previous(obs)
    except Exception:
        pass
    rack = obs.get('rack') or {}
    action = None
    try:
        forced = _forced_round(obs, round_no)
        if forced is not None:
            item, pair, demo, paid = forced
            action = _make_action(item, pair, demo, paid)
        else:
            beta, cov = _fit_model()
            weights = _size_weights()
            best = _choose_best(obs, beta, cov, weights, round_no, exploration=(round_no <= 14))
            if best is None:
                best_item = 'tee'
                for cand in ITEMS:
                    if sum(_caps_for(rack, cand, None)) > 0:
                        best_item = cand
                        break
                action = _make_action(best_item, None, PREFERRED_DEMO.get(best_item, 'overview'), REG[best_item])
            else:
                action = _make_action(best[0], best[1], best[2], best[3])
    except Exception:
        best_item = 'tee'
        for cand in ITEMS:
            if sum(_caps_for(rack, cand, None)) > 0:
                best_item = cand
                break
        action = _make_action(best_item, None, PREFERRED_DEMO.get(best_item, 'overview'), REG[best_item])
    _STATE['pending_obs'] = dict(obs)
    _STATE['pending_action'] = dict(action)
    _STATE['last_round'] = round_no
    return action
