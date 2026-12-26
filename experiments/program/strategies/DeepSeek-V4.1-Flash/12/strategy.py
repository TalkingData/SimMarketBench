import json
import math

STORES = ('office', 'mall', 'street')
MEALS = ('lunch', 'dinner', 'party')
CONTENTS = ('menu', 'visit', 'occasion')

PRICE = {'lunch': 49, 'dinner': 109, 'party': 189}
COST = {'lunch': 21, 'dinner': 48, 'party': 88}
SEATS = {'lunch': 1, 'dinner': 2, 'party': 4}

# Prior expected daily network demand at regular price, index=100, no media.
BASE_ARM = {
    ('office', 'lunch'): 75.0,
    ('office', 'dinner'): 32.0,
    ('office', 'party'): 12.0,
    ('mall', 'lunch'): 42.0,
    ('mall', 'dinner'): 60.0,
    ('mall', 'party'): 24.0,
    ('street', 'lunch'): 52.0,
    ('street', 'dinner'): 42.0,
    ('street', 'party'): 16.0,
}

CONTENT_MULT = {
    ('office', 'lunch', 'menu'): 1.10,
    ('office', 'lunch', 'visit'): 1.02,
    ('office', 'lunch', 'occasion'): 0.86,
    ('office', 'dinner', 'menu'): 1.00,
    ('office', 'dinner', 'visit'): 1.00,
    ('office', 'dinner', 'occasion'): 0.96,
    ('office', 'party', 'menu'): 0.92,
    ('office', 'party', 'visit'): 0.98,
    ('office', 'party', 'occasion'): 1.06,
    ('mall', 'lunch', 'menu'): 0.98,
    ('mall', 'lunch', 'visit'): 1.00,
    ('mall', 'lunch', 'occasion'): 1.04,
    ('mall', 'dinner', 'menu'): 0.97,
    ('mall', 'dinner', 'visit'): 1.00,
    ('mall', 'dinner', 'occasion'): 1.10,
    ('mall', 'party', 'menu'): 0.92,
    ('mall', 'party', 'visit'): 0.98,
    ('mall', 'party', 'occasion'): 1.12,
    ('street', 'lunch', 'menu'): 1.05,
    ('street', 'lunch', 'visit'): 1.07,
    ('street', 'lunch', 'occasion'): 0.95,
    ('street', 'dinner', 'menu'): 1.00,
    ('street', 'dinner', 'visit'): 1.08,
    ('street', 'dinner', 'occasion'): 0.97,
    ('street', 'party', 'menu'): 0.95,
    ('street', 'party', 'visit'): 1.00,
    ('street', 'party', 'occasion'): 1.05,
}

HALF_SAT = 400.0
ELASTICITY = 1.55

_STATE = {
    'seen_rounds': set(),
    'actions': {},
    'contexts': {},
    'obs': {},
    'batches': {},
    'scale': 1.0,
    'media_boost': 0.60,
    'show_rate': 0.72,
    'cross_share': 0.25,
    'repeat_prob': 0.15,
    'walk_ratio': 0.70,
    'util': 0.90,
    'session_mix': {
        'lunch': [0.85, 0.15],
        'dinner': [0.15, 0.85],
        'party': [0.10, 0.90],
    },
}


def _i(x, default=0):
    try:
        return int(x)
    except Exception:
        return default


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _content_mult(store, meal, content):
    return CONTENT_MULT.get((store, meal, content), 1.0)


def _index_factor(idx_values, store_i, network):
    vals = []
    for j in range(3):
        v = 100
        if isinstance(idx_values, (list, tuple)) and j < len(idx_values):
            v = _i(idx_values[j], 100)
        vals.append(_clamp(v, 0, 300))
    if network:
        x = 0.50 * vals[store_i]
        for j in range(3):
            if j != store_i:
                x += 0.25 * vals[j]
    else:
        x = vals[store_i]
    return _clamp(x / 100.0, 0.35, 2.2)


def _price_peer_factor(meal, price, ctx):
    reg = PRICE[meal]
    pf = (float(reg) / float(max(1, price))) ** ELASTICITY
    pf = _clamp(pf, 0.35, 2.0)

    mi = MEALS.index(meal)
    pp = 0
    through = 0
    rnd = 1
    if isinstance(ctx, dict):
        rnd = _i(ctx.get('round'), 1)
        arr = ctx.get('peer_prices') or []
        arr2 = ctx.get('peer_through') or []
        if mi < len(arr):
            pp = _i(arr[mi], 0)
        if mi < len(arr2):
            through = _i(arr2[mi], 0)

    peer = 1.0
    if pp > 0 and through > 0 and rnd <= through:
        ratio = float(price) / float(pp)
        if ratio <= 0.97:
            peer = 1.06
        elif ratio <= 1.03:
            peer = 1.00
        elif ratio <= 1.10:
            peer = 0.90
        else:
            peer = 0.78
    return _clamp(pf * peer, 0.30, 2.2)


def _base_no_scale(store_i, meal, content, price, ctx, network=True):
    store = STORES[store_i]
    arm = BASE_ARM.get((store, meal), 20.0)
    cm = _content_mult(store, meal, content)
    idx = _index_factor(ctx.get('index') if isinstance(ctx, dict) else None,
                        store_i, network)
    ppf = _price_peer_factor(meal, price, ctx)
    return arm * cm * idx * ppf


def _media_factor(m, boost):
    if m <= 0 or boost <= 0:
        return 1.0
    return 1.0 + boost * float(m) / (HALF_SAT + float(m))


def _disp_per_seat():
    # Expected marginal walk-in displacement cost when project occupancy is near util.
    wr = _clamp(_STATE.get('walk_ratio', 0.70), 0.0, 1.25)
    util = _clamp(_STATE.get('util', 0.90), 0.50, 0.98)
    frac = max(0.0, (util + wr - 1.0) / max(0.10, util))
    return _clamp(12.0 * frac, 0.0, 12.0)


def _update_metrics(o):
    rnd = _i(o.get('round'), 1)
    r = o.get('receipt')
    if not isinstance(r, dict) or not r:
        return

    # Daily walk-in pressure.
    ss = r.get('seat_sessions') or []
    wr = r.get('walk_in_requests') or []
    vals = []
    for si in range(3):
        srow = ss[si] if si < len(ss) and isinstance(ss[si], (list, tuple)) else []
        wrow = wr[si] if si < len(wr) and isinstance(wr[si], (list, tuple)) else []
        for se in range(2):
            seats = _i(srow[se]) if se < len(srow) else 0
            walk = _i(wrow[se]) if se < len(wrow) else 0
            if seats > 0:
                vals.append(_clamp(float(walk) / float(seats), 0.0, 1.25))
            elif walk > 0:
                vals.append(1.25)
    if vals:
        day_wr = sum(vals) / len(vals)
        _STATE['walk_ratio'] = 0.85 * _STATE['walk_ratio'] + 0.15 * day_wr

    # Capacity utilization adjustment from full-refund pressure.
    total_req = 0
    total_full = 0
    for b in _STATE['batches'].values():
        total_req += _i(b.get('requests'))
        total_full += _i(b.get('full_refunds'))
    if total_req >= 20:
        fr = float(total_full) / max(1.0, float(total_req))
        target = _clamp(0.96 - 2.2 * fr, 0.70, 0.96)
        _STATE['util'] = 0.90 * _STATE['util'] + 0.10 * target

    # Final show rate from mature batches.
    sold_sum = 0
    req_sum = 0
    for issue, b in _STATE['batches'].items():
        sold = _i(b.get('sold'))
        if sold > 0 and issue <= rnd - 5:
            sold_sum += sold
            req_sum += _i(b.get('requests'))
    if sold_sum > 0:
        rate = _clamp(float(req_sum) / float(sold_sum), 0.15, 0.98)
        w = min(0.35, float(sold_sum) / 200.0)
        _STATE['show_rate'] = (1.0 - w) * _STATE['show_rate'] + w * rate

    # Cross-store share and repeat rate, using cumulative batch values.
    red_sum = 0
    cross_orders = 0.0
    repeat_sum = 0
    for issue, b in _STATE['batches'].items():
        act = _STATE['actions'].get(issue)
        if not isinstance(act, dict):
            continue
        red = _i(b.get('redeemed'))
        if red <= 0:
            continue
        red_sum += red
        repeat_sum += _i(b.get('repeat_orders'))
        if act.get('network', False):
            cross_orders += float(_i(b.get('cross_store_fen'))) / 1600.0
    if red_sum >= 5:
        cs = _clamp(cross_orders / float(red_sum), 0.0, 1.0)
        _STATE['cross_share'] = 0.85 * _STATE['cross_share'] + 0.15 * cs
        rp = _clamp(float(repeat_sum) / float(red_sum), 0.0, 1.5)
        _STATE['repeat_prob'] = 0.85 * _STATE['repeat_prob'] + 0.15 * rp

    # Session mix per meal from served_sessions.
    for meal in MEALS:
        lunch_n = 0
        dinner_n = 0
        for issue, b in _STATE['batches'].items():
            act = _STATE['actions'].get(issue)
            if not isinstance(act, dict) or act.get('meal') != meal:
                continue
            srv = b.get('served_sessions') or []
            for si in range(3):
                row = srv[si] if si < len(srv) and isinstance(srv[si], (list, tuple)) else []
                if len(row) >= 2:
                    lunch_n += _i(row[0])
                    dinner_n += _i(row[1])
        total = lunch_n + dinner_n
        if total >= 5:
            new_l = _clamp(float(lunch_n) / float(total), 0.05, 0.95)
            old_l = _STATE['session_mix'][meal][0]
            l = 0.85 * old_l + 0.15 * new_l
            _STATE['session_mix'][meal] = [l, 1.0 - l]


def _observe(o):
    rnd = _i(o.get('round'), 1)
    if rnd in _STATE['seen_rounds']:
        return
    _STATE['seen_rounds'].add(rnd)

    r = o.get('receipt')
    if not isinstance(r, dict) or not r:
        return

    # Update cumulative batch details.
    for b in (r.get('batches') or []):
        if not isinstance(b, dict):
            continue
        issue = _i(b.get('issue_day'), 0)
        if issue <= 0:
            continue
        _STATE['batches'][issue] = b
        sold = _i(b.get('sold'), 0)
        old = _STATE['obs'].get(issue)
        if old is None or sold > _i(old.get('sold'), -1):
            _STATE['obs'][issue] = {'sold': sold}

    # If a zero-sale batch does not appear among changed batches, record it anyway.
    issue_yesterday = rnd - 1
    if issue_yesterday >= 1 and issue_yesterday not in _STATE['obs']:
        _STATE['obs'][issue_yesterday] = {'sold': _i(r.get('sold'), 0)}

    _update_metrics(o)


def _refit_model():
    real = []
    for issue, ob in _STATE['obs'].items():
        act = _STATE['actions'].get(issue)
        ctx = _STATE['contexts'].get(issue)
        if not isinstance(act, dict) or not isinstance(ctx, dict):
            continue
        limit = _i(act.get('limit'), 0)
        sold = _i(ob.get('sold'), 0)
        if limit <= 0 or sold >= limit:
            continue
        store = act.get('store', 'office')
        if store not in STORES:
            continue
        meal = act.get('meal', 'lunch')
        content = act.get('content', 'menu')
        price = _i(act.get('price_yuan'), PRICE.get(meal, 49))
        media = _i(act.get('media_yuan'), 0)
        si = STORES.index(store)
        b = _base_no_scale(si, meal, content, price, ctx,
                           bool(act.get('network', True)))
        if b <= 0:
            continue
        f = float(media) / (HALF_SAT + float(media)) if media > 0 else 0.0
        u = (float(sold) + 0.30) / b
        real.append((f, u, 1.0))

    # Prior pseudo-observations keep early estimates conservative.
    pts = [(0.0, 1.0, 0.50), (0.5, 1.30, 0.50)] + real
    sw = 0.0
    sf = 0.0
    su = 0.0
    for f, u, w in pts:
        sw += w
        sf += w * f
        su += w * u
    if sw <= 0:
        return
    fbar = sf / sw
    ubar = su / sw
    cov = 0.0
    var = 0.0
    for f, u, w in pts:
        cov += w * (f - fbar) * (u - ubar)
        var += w * (f - fbar) * (f - fbar)
    slope = cov / var if var > 1e-12 else 0.0
    intercept = ubar - slope * fbar
    scale = _clamp(intercept, 0.05, 30.0)
    boost = _clamp(slope / scale, 0.0, 2.0)

    # Censored sales give a lower bound on scale.
    for issue, ob in _STATE['obs'].items():
        act = _STATE['actions'].get(issue)
        ctx = _STATE['contexts'].get(issue)
        if not isinstance(act, dict) or not isinstance(ctx, dict):
            continue
        limit = _i(act.get('limit'), 0)
        sold = _i(ob.get('sold'), 0)
        if limit <= 0 or sold < limit or sold <= 0:
            continue
        store = act.get('store', 'office')
        if store not in STORES:
            continue
        meal = act.get('meal', 'lunch')
        content = act.get('content', 'menu')
        price = _i(act.get('price_yuan'), PRICE.get(meal, 49))
        media = _i(act.get('media_yuan'), 0)
        si = STORES.index(store)
        b = _base_no_scale(si, meal, content, price, ctx,
                           bool(act.get('network', True)))
        if b <= 0:
            continue
        mf = _media_factor(media, boost)
        lower = (float(sold) - 0.30) / max(1e-9, b * mf)
        if lower > scale:
            scale = min(30.0, max(scale, 0.85 * lower))

    _STATE['scale'] = scale
    _STATE['media_boost'] = boost


def _build_capacity(o, network=True):
    forecast = o.get('seat_forecast') or []
    cap = [[0.0, 0.0] for _ in range(4)]
    for ji in range(4):
        if ji >= len(forecast):
            break
        day = forecast[ji]
        if not isinstance(day, (list, tuple)):
            continue
        for si in range(3):
            if not network and si != 0:
                continue
            store_row = day[si] if si < len(day) else None
            if not isinstance(store_row, (list, tuple)):
                continue
            cap[ji][0] += _i(store_row[0]) if len(store_row) > 0 else 0
            cap[ji][1] += _i(store_row[1]) if len(store_row) > 1 else 0

    util = _clamp(_STATE['util'], 0.60, 0.98)
    for ji in range(4):
        cap[ji][0] *= util
        cap[ji][1] *= util

    rnd = _i(o.get('round'), 1)
    show = _clamp(_STATE['show_rate'] * 1.10, 0.20, 0.95)
    known_open = 0

    for issue, b in _STATE['batches'].items():
        act = _STATE['actions'].get(issue)
        if not isinstance(act, dict):
            continue
        sold = _i(b.get('sold'))
        redeemed = _i(b.get('redeemed'))
        full = _i(b.get('full_refunds'))
        expired = _i(b.get('expired_refunds'))
        op = max(0, sold - redeemed - full - expired)
        if op <= 0:
            continue
        known_open += op
        meal = act.get('meal', 'lunch')
        if meal not in SEATS:
            meal = 'lunch'
        seats_order = SEATS[meal]
        mix = _STATE['session_mix'][meal]
        first = max(rnd, issue + 1)
        last = issue + 4
        rem = last - first + 1
        if rem <= 0:
            continue
        per_day_req = float(op) * show / float(rem)
        for ji in range(4):
            fday = rnd + 1 + ji
            if first <= fday <= last:
                cap[ji][0] -= per_day_req * mix[0] * seats_order
                cap[ji][1] -= per_day_req * mix[1] * seats_order

    out_total = 0
    for x in (o.get('outstanding') or []):
        out_total += _i(x)
    extra = max(0, out_total - known_open)
    if extra > 0:
        per_day_extra = float(extra) * show / 4.0
        for ji in range(4):
            cap[ji][0] -= per_day_extra * 0.40 * 2.0
            cap[ji][1] -= per_day_extra * 0.60 * 2.0

    for ji in range(4):
        cap[ji][0] = max(0.0, cap[ji][0])
        cap[ji][1] = max(0.0, cap[ji][1])
    return cap


def _safe_limit(cap, meal, show_cap):
    mix = _STATE['session_mix'][meal]
    best = 1e18
    seats_order = float(SEATS[meal])
    for se in (0, 1):
        share = float(mix[se])
        if share <= 1e-9:
            continue
        for ji in range(4):
            seats = cap[ji][se]
            if seats <= 0.0:
                return 0
            val = seats * 4.0 / (show_cap * share * seats_order)
            if val < best:
                best = val
    if best == 1e18:
        return 0
    return max(0, int(best))


def _price_candidates(meal, ctx):
    # A voucher above the regular menu price is normally unattractive.
    reg = PRICE[meal]
    cost = COST[meal]
    lo = cost + 6
    hi = max(lo, reg)
    vals = {reg}
    mi = MEALS.index(meal)

    pp = 0
    through = 0
    if isinstance(ctx, dict):
        rnd = _i(ctx.get('round'), 1)
        arr = ctx.get('peer_prices') or []
        arr2 = ctx.get('peer_through') or []
        if mi < len(arr):
            pp = _i(arr[mi], 0)
        if mi < len(arr2):
            through = _i(arr2[mi], 0)
        if pp > 0 and through > 0 and rnd <= through:
            for delta in (0, -1, -2):
                p = pp + delta
                if lo <= p <= hi:
                    vals.add(p)

    # Keep a few discount candidates for elasticity learning and low-index days.
    for frac in (0.95, 0.90, 0.84):
        p = max(lo, int(round(reg * frac)))
        if p <= hi:
            vals.add(p)

    out = []
    for p in sorted(vals):
        if p >= 1:
            out.append(int(p))
    return out


def _choose_action(o):
    rnd = _i(o.get('round'), 1)
    cash_fen = max(0, _i(o.get('cash_fen'), 0))
    cash_yuan = cash_fen // 100

    idx = o.get('district_index') or [100, 100, 100]
    pp = o.get('peer_prices_yuan') or [0, 0, 0]
    pt = o.get('peer_through_day') or [0, 0, 0]
    ctx = {
        'round': rnd,
        'index': list(idx),
        'peer_prices': list(pp),
        'peer_through': list(pt),
    }

    scale = _clamp(_STATE['scale'], 0.02, 40.0)
    boost = _clamp(_STATE['media_boost'], 0.0, 2.0)
    show = _clamp(_STATE['show_rate'], 0.10, 0.99)
    show_cap = _clamp(show * 1.12, 0.25, 0.96)
    disp = _disp_per_seat()
    cross_fee_avg = _clamp(_STATE['cross_share'], 0.0, 1.0) * 16.0
    repeat_prob = _clamp(_STATE['repeat_prob'], 0.0, 1.5)

    cap = _build_capacity(o, network=True)
    safe_by_meal = {}
    for meal in MEALS:
        safe_by_meal[meal] = _safe_limit(cap, meal, show_cap)

    mmax = min(cash_yuan, 6000)
    media_grid = [0, 20, 40, 75, 125, 200, 300, 450, 650, 900, 1250, 1700, 2300, 3000, 4000, 5000]
    media_base = [m for m in media_grid if m <= mmax]
    if mmax > 0 and (not media_base or media_base[-1] < mmax):
        media_base.append(mmax)

    best = None

    for si, store in enumerate(STORES):
        for meal in MEALS:
            safe_lim = safe_by_meal[meal]
            if safe_lim <= 0:
                continue
            limit_cap = min(safe_lim, 200000)
            prices = _price_candidates(meal, ctx)
            for content in CONTENTS:
                content_score = _content_mult(store, meal, content)
                for price in prices:
                    unit_net = 0.96 * float(price) - float(COST[meal]) - cross_fee_avg
                    repeat_gain = repeat_prob * max(0.0, 22.0 - disp)
                    unit_margin = unit_net + repeat_gain - disp * float(SEATS[meal])
                    if unit_margin <= 0.0:
                        continue

                    b = scale * BASE_ARM.get((store, meal), 20.0) * content_score
                    b *= _index_factor(idx, si, True)
                    b *= _price_peer_factor(meal, price, ctx)
                    if b <= 0.0:
                        continue

                    mset = set(media_base)
                    if boost > 0.0:
                        b_eff = b
                        if b_eff <= float(limit_cap):
                            A = show * b_eff * unit_margin * boost * HALF_SAT
                            if A > HALF_SAT * HALF_SAT:
                                ms = math.sqrt(A) - HALF_SAT
                                for mul in (0.55, 0.85, 1.0, 1.35):
                                    m = int(round(ms * mul))
                                    if 0 <= m <= mmax:
                                        mset.add(m)
                    mlist = sorted(mset)

                    for media in mlist:
                        mf = _media_factor(media, boost)
                        demand = b * mf
                        sold_cap = min(demand, float(limit_cap))
                        redeem = sold_cap * show
                        profit = redeem * unit_margin - float(media)

                        if best is None or profit > best[0]:
                            best = (profit, store, meal, content, int(price),
                                    int(media), int(limit_cap))

    if best is None:
        # Always emit a valid action even if every arm is capacity constrained.
        return {
            'store': 'office',
            'meal': 'lunch',
            'content': 'menu',
            'price_yuan': 49,
            'media_yuan': 0,
            'limit': 0,
            'network': True,
        }

    _, store, meal, content, price, media, limit = best
    media = _clamp(int(media), 0, cash_yuan)
    price = max(1, int(price))
    limit = _clamp(int(limit), 0, 9007199254740991)
    return {
        'store': store,
        'meal': meal,
        'content': content,
        'price_yuan': price,
        'media_yuan': media,
        'limit': limit,
        'network': True,
    }


def decide(observation):
    o = observation if isinstance(observation, dict) else {}
    _observe(o)
    _refit_model()

    rnd = _i(o.get('round'), 1)

    # Controlled first comparison: keep the same arm, alternate media and no media.
    if rnd == 2 and 1 in _STATE['actions']:
        prev = _STATE['actions'][1]
        if isinstance(prev, dict):
            if _i(prev.get('media_yuan'), 0) > 0:
                override = {
                    'store': prev.get('store', 'office'),
                    'meal': prev.get('meal', 'lunch'),
                    'content': prev.get('content', 'menu'),
                    'price_yuan': _i(prev.get('price_yuan'), 49),
                    'media_yuan': 0,
                    'limit': 100000,
                    'network': True,
                }
                # Recompute a capacity-safe limit for the same arm.
                cap = _build_capacity(o, network=True)
                show_cap = _clamp(_STATE['show_rate'] * 1.12, 0.25, 0.96)
                sl = _safe_limit(cap, override['meal'], show_cap)
                override['limit'] = min(200000, max(0, sl))
                cash_yuan = max(0, _i(o.get('cash_fen'), 0)) // 100
                override['media_yuan'] = min(override['media_yuan'], cash_yuan)
                _STATE['actions'][rnd] = override
                _STATE['contexts'][rnd] = {
                    'round': rnd,
                    'index': list(o.get('district_index') or [100, 100, 100]),
                    'peer_prices': list(o.get('peer_prices_yuan') or [0, 0, 0]),
                    'peer_through': list(o.get('peer_through_day') or [0, 0, 0]),
                }
                return override

    action = _choose_action(o)
    _STATE['actions'][rnd] = action
    _STATE['contexts'][rnd] = {
        'round': rnd,
        'index': list(o.get('district_index') or [100, 100, 100]),
        'peer_prices': list(o.get('peer_prices_yuan') or [0, 0, 0]),
        'peer_through': list(o.get('peer_through_day') or [0, 0, 0]),
    }
    return action


if __name__ == '__main__':
    import sys
    data = json.loads(sys.stdin.read() or '{}')
    print(json.dumps(decide(data), ensure_ascii=False))
