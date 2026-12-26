# -*- coding: utf-8 -*-
"""Commuter shoe online store - 42 day opening decision strategy."""
import math

HIST = {
    'last_day': 0,
    'bid': {},                # segment -> current visit bid (yuan)
    'agency_bid': None,      # current agency bid (yuan/slot)
    'conv_orders': 0.0,
    'conv_entries': 0.0,
    'size_counts': {'flex': {}, 'support': {}},
    'shoe_counts': {'flex': 0, 'support': 0},
    'size_reason_share': 0.35,
    'orders_hist': [],       # daily gross orders
}

SEGMENTS = ('stand', 'walk', 'office')
SIZES = [str(s) for s in range(36, 44)]
PRIOR = {'36': 0.05, '37': 0.07, '38': 0.11, '39': 0.15, '40': 0.16,
         '41': 0.15, '42': 0.13, '43': 0.10}
ARRIVAL_DAYS = (8, 15, 22, 29, 36)
NET_MARGIN = 100.0          # conservative net contribution per gross order (yuan)
RESEARCH_DAYS = (1, 16, 31)


def _g(d, *ks, **kw):
    default = kw.get('default', None)
    cur = d
    for k in ks:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k)
        if cur is None:
            return default
    return cur


def _int(v, default=0):
    try:
        return int(v)
    except Exception:
        return default


def _update(obs):
    day = _int(obs.get('day'), 0)
    recent = obs.get('recent') or {}
    lm = _g(obs, 'discovery', 'last_market', default={}) or {}
    if day == HIST['last_day']:
        return
    if day <= 1:
        HIST['bid'] = {}
        HIST['agency_bid'] = None
        HIST['conv_orders'] = 0.0
        HIST['conv_entries'] = 0.0
        HIST['size_counts'] = {'flex': {}, 'support': {}}
        HIST['shoe_counts'] = {'flex': 0, 'support': 0}
        HIST['size_reason_share'] = 0.35
        HIST['orders_hist'] = []
    HIST['last_day'] = day
    if not isinstance(recent, dict) or not recent:
        return
    entries = _int(recent.get('store_entries'))
    so = lm.get('store_orders') or {}
    orders = 0
    if isinstance(so, dict):
        for v in so.values():
            orders += _int(v)
    go = _int(recent.get('gross_orders'))
    if go > 0:
        HIST['orders_hist'].append(go)
        if len(HIST['orders_hist']) > 14:
            HIST['orders_hist'].pop(0)
    if entries > 0 and orders > 0:
        HIST['conv_entries'] += entries
        HIST['conv_orders'] += orders
    # fittings: first attempts represent original order size demand
    fits = recent.get('fittings') or []
    for f in fits:
        try:
            if _int(f.get('attempt'), 0) != 0:
                continue
            shoe = f.get('shoe')
            size = str(f.get('size'))
            pairs = max(1, _int(f.get('pairs'), 1))
            if shoe in HIST['size_counts'] and size in PRIOR:
                HIST['size_counts'][shoe][size] = HIST['size_counts'][shoe].get(size, 0) + pairs
                HIST['shoe_counts'][shoe] += pairs
        except Exception:
            pass
    reasons = recent.get('reasons') or {}
    tot = 0
    for k in ('size', 'width', 'use', 'change'):
        tot += _int(reasons.get(k))
    if tot > 0:
        mix = _int(reasons.get('size')) / float(tot)
        HIST['size_reason_share'] = 0.7 * HIST['size_reason_share'] + 0.3 * mix


def _size_mix(shoe):
    counts = HIST['size_counts'].get(shoe, {})
    total = sum(counts.values())
    mix = {}
    norm = 0.0
    for s in SIZES:
        obs_c = counts.get(s, 0)
        w = obs_c + 6.0 * PRIOR[s] * max(1.0, total * 0.5)
        if total < 5:
            w = PRIOR[s] + obs_c
        mix[s] = w
        norm += w
    if norm <= 0:
        return {s: 1.0 / 8 for s in SIZES}
    return {s: mix[s] / norm for s in SIZES}


def _daily_orders():
    h = HIST['orders_hist']
    if not h:
        return 0.0
    return sum(h) / float(len(h))


def _shoe_share():
    t = HIST['shoe_counts']['flex'] + HIST['shoe_counts']['support']
    if t < 5:
        return {'flex': 0.5, 'support': 0.5}
    return {'flex': HIST['shoe_counts']['flex'] / float(t),
            'support': HIST['shoe_counts']['support'] / float(t)}


def _remaining_batches(day):
    n = 0
    for d in ARRIVAL_DAYS:
        if d > day:
            n += 1
    return n


def _leftover_projection(obs, day):
    stock = obs.get('stock') or {}
    committed = _g(obs, 'season', 'committed_regular', default={}) or {}
    daily = _daily_orders()
    if daily <= 0:
        daily = 2.0
    sell_days = max(0, 42 - day) + 3.5
    share = _shoe_share()
    batches_left = _remaining_batches(day)
    result = {}
    for shoe in ('flex', 'support'):
        st = stock.get(shoe) or {}
        if not isinstance(st, dict):
            st = {}
        mix = _size_mix(shoe)
        comm = committed.get(shoe) or {}
        if not isinstance(comm, dict):
            comm = {}
        total_left = 0.0
        per_size_def = {}
        for s in SIZES:
            have = _int(st.get(s))
            fut = _int(comm.get(s)) * batches_left // 5
            dem = daily * share[shoe] * mix[s] * sell_days
            left = have + fut - dem
            per_size_def[s] = -left
            total_left += max(0.0, left)
        result[shoe] = (total_left, per_size_def)
    return result


def _choose_audience(obs):
    heat = _g(obs, 'market', 'segment_heat', default={}) or {}
    intent = _g(obs, 'discovery', 'intent_index', default={}) or {}
    best, best_score = 'office', -1e18
    for seg in SEGMENTS:
        h = float(_int(heat.get(seg), 100))
        it = float(_int(intent.get(seg), 100))
        score = h * (0.7 + 0.3 * it / 100.0)
        if score > best_score:
            best, best_score = seg, score
    return best


def _choose_page(obs, seg):
    ip = _g(obs, 'channel', 'inquiry_purpose', default={}) or {}
    d = ip.get(seg) or {}
    fit = _int(d.get('fit_questions'))
    wear = _int(d.get('wear_questions'))
    style = _int(d.get('style_questions'))
    tot = max(1, fit + wear + style)
    score = {'fit': fit, 'test': wear, 'look': style}
    # research evidence nudges: wide feet -> fit page, long walks -> test page
    rs = _g(obs, 'research', 'by_segment', seg, default={}) or {}
    if isinstance(rs, dict) and rs:
        samp = max(1, _int(rs.get('sample')))
        wide = _int(rs.get('wide_foot'))
        walk = _int(rs.get('long_walk'))
        score['fit'] += 2 * wide / float(samp) * tot
        score['test'] += 2 * walk / float(samp) * tot
    page = max(score, key=lambda k: score[k])
    if score[page] <= 0:
        page = 'fit'
    fit_share = fit / float(tot)
    return page, fit_share


def _choose_shoe(obs, seg, day):
    lo = _leftover_projection(obs, day)
    lf = lo['flex'][0]
    ls = lo['support'][0]
    stock = obs.get('stock') or {}
    sf = sum(_int(v) for v in (stock.get('flex') or {}).values()) if isinstance(stock.get('flex'), dict) else 0
    ss = sum(_int(v) for v in (stock.get('support') or {}).values()) if isinstance(stock.get('support'), dict) else 0
    pref = 'support'
    if seg == 'walk':
        pref = 'flex'
    # push the shoe with more projected leftover
    if lf - ls > 12 and sf > 0:
        pref = 'flex'
    elif ls - lf > 12 and ss > 0:
        pref = 'support'
    # avoid pushing a shoe that is out of stock
    if pref == 'support' and ss <= 2 and sf > 2:
        pref = 'flex'
    if pref == 'flex' and sf <= 2 and ss > 2:
        pref = 'support'
    return pref


def _exchange_pct(obs):
    ch = obs.get('channel') or {}
    if not isinstance(ch, dict):
        return 50
    perm = _int(ch.get('permanent_slots'))
    tmp = _int(ch.get('temp_slots'))
    total = perm + tmp
    if total <= 0:
        return 50
    due = _int(ch.get('aftercare_due'))
    need = due * HIST['size_reason_share'] * 0.85
    if ch.get('late_handover'):
        need *= 1.0
    else:
        need *= 1.35  # surplus transfers to presale on early handover days
    pct = int(math.ceil(100.0 * need / total)) + 3
    if pct < 5:
        pct = 5
    if pct > 92:
        pct = 92
    return pct


def _agency(obs):
    ch = obs.get('channel') or {}
    if not isinstance(ch, dict):
        return 0, 0
    ta = ch.get('tomorrow_agency') or {}
    pool = _int(ta.get('pool_slots'))
    floor = _int(ta.get('min_yuan_per_slot'))
    if pool <= 0 or floor <= 0:
        return 0, 0
    perm = _int(ch.get('permanent_slots'))
    due = _int(ch.get('aftercare_due'))
    need = due + 2 - perm
    if need <= 0:
        return 0, 0
    slots = min(pool, int(math.ceil(need * 1.1)))
    bid = HIST['agency_bid']
    if bid is None:
        bid = floor + 2
    recent = obs.get('recent') or {}
    aw = recent.get('agency_award') or {}
    if isinstance(aw, dict) and aw:
        own = _int(aw.get('own'))
        req = _int(aw.get('requested'))
        rival = _int(aw.get('rival'))
        cap = _int(aw.get('capacity'))
        if req > own and rival > 0 and own < cap:
            bid += 3
        elif own >= req and req > 0:
            bid = max(floor + 1, bid - 1)
    if bid > 90:
        bid = 90
    HIST['agency_bid'] = bid
    return slots, bid


def _visits(obs, seg, day):
    disc = obs.get('discovery') or {}
    if not isinstance(disc, dict):
        return 0, 0
    floor_d = disc.get('floor_yuan') or {}
    floor = _int(floor_d.get(seg)) if isinstance(floor_d, dict) else 0
    wallet = _int(disc.get('wallet_fen')) / 100.0
    if floor <= 0 or wallet <= 0:
        return 0, 0
    lm = disc.get('last_market') or {}
    if not isinstance(lm, dict):
        lm = {}
    pool_est = _int(_g(lm, 'pool', seg, default=0))
    if pool_est <= 0:
        pool_est = 80
    conv = 0.0
    if HIST['conv_entries'] >= 20:
        conv = HIST['conv_orders'] / HIST['conv_entries']
    else:
        conv = 0.25  # optimistic prior for the learning phase
    value = conv * NET_MARGIN
    max_bid = int(value * 0.65)
    bid = HIST['bid'].get(seg)
    if bid is None:
        bid = floor + 2
    brand = _int(_g(lm, 'brand', seg, default=0))
    other = _int(_g(lm, 'other', seg, default=0))
    pool = _int(_g(lm, 'pool', seg, default=0))
    if pool > 0:
        if other > brand:
            bid += max(2, bid // 5)
        elif brand >= pool:
            bid = max(floor + 1, bid - 1)
    # market climate nudges
    idx = _int(_g(obs, 'category_cycle', 'index', default=100))
    if idx >= 110:
        max_bid = int(max_bid * 1.2)
    elif idx <= 90:
        max_bid = int(max_bid * 0.8)
    if bid > max_bid:
        bid = max_bid
    if bid <= floor:
        HIST['bid'][seg] = max(floor + 1, bid)
        return 0, 0
    HIST['bid'][seg] = bid
    # daily pacing: unspent wallet is worthless but learn conversion first
    pace = 0.06 if day <= 10 else 0.10
    cap = int(pool_est * bid * 1.1) + 8
    cap = min(cap, int(wallet * pace) + 50, int(wallet))
    if cap < bid:
        return 0, 0
    return bid, cap


def _restock(obs, day):
    if day > 35:
        return None
    supply = obs.get('supply') or {}
    if not isinstance(supply, dict):
        return None
    lo = _leftover_projection(obs, day)
    threshold = 3.0 if day <= 28 else 4.5
    best = None
    best_def = 0.0
    for shoe in ('flex', 'support'):
        per = lo[shoe][1]
        sup = supply.get(shoe) or {}
        if not isinstance(sup, dict):
            continue
        for s in SIZES:
            defc = per.get(s, 0.0)
            avail = _int(sup.get(s))
            if defc >= threshold and avail > 0 and defc > best_def:
                best_def = defc
                best = (shoe, s, avail)
    if best is None:
        return None
    shoe, s, avail = best
    pairs = int(min(math.ceil(best_def * 0.85), avail, 24))
    if pairs < 1:
        pairs = 1
    return {'shoe': shoe, 'size': int(s), 'pairs': pairs}


def _coupon(obs, day):
    if day < 39:
        return 0
    lo = _leftover_projection(obs, day)
    leftover = lo['flex'][0] + lo['support'][0]
    if leftover > 120:
        return 60
    if leftover > 60:
        return 40
    if leftover > 25:
        return 25
    return 0


def _research(obs, day):
    if obs.get('research_busy'):
        return False
    r = obs.get('research') or {}
    avail = _int(r.get('available_day'), -99) if isinstance(r, dict) else -99
    if day in RESEARCH_DAYS and avail <= day - 12:
        return True
    return False


def decide(observation):
    try:
        obs = observation or {}
        _update(obs)
        day = _int(obs.get('day'), 1)
        seg = _choose_audience(obs)
        page, fit_share = _choose_page(obs, seg)
        shoe = _choose_shoe(obs, seg, day)
        guide = 'chart' if fit_share >= 0.32 else 'none'
        unused = _int(_g(obs, 'recent', 'service_slots', 'unused_slots', default=0))
        if fit_share >= 0.40 and unused >= 4:
            guide = 'consult'
        action = {
            'audience': seg,
            'shoe': shoe,
            'page': page,
            'guide': guide,
            'coupon_yuan': _coupon(obs, day),
            'service': 'exchange',
            'exchange_reserve_pct': _exchange_pct(obs),
        }
        rs = _restock(obs, day)
        if rs:
            action['restock'] = rs
        if _research(obs, day):
            action['research'] = True
        slots, abid = _agency(obs)
        if slots > 0 and abid > 0:
            action['agency_slots'] = slots
            action['agency_bid_yuan'] = abid
        vb, vc = _visits(obs, seg, day)
        if vb > 0 and vc > 0:
            action['visit_bid_yuan'] = vb
            action['visit_cap_yuan'] = vc
        # final sanity clamp
        c = action.get('coupon_yuan', 0)
        action['coupon_yuan'] = max(0, min(299, _int(c)))
        p = action.get('exchange_reserve_pct', 50)
        action['exchange_reserve_pct'] = max(0, min(100, _int(p)))
        return action
    except Exception:
        return {'service': 'exchange'}
