import math
import json
import copy

SEGMENTS = ('stand', 'walk', 'office')
SHOES = ('flex', 'support')
SIZES = tuple(range(36, 44))
PRICES = {'flex': 299.0, 'support': 369.0}
FALLBACK_COST = {'flex': 126.0, 'support': 168.0}
ARRIVAL_DAYS = (8, 15, 22, 29, 36)
DEFAULT_SIZE_W = {36: 0.035, 37: 0.065, 38: 0.11, 39: 0.17, 40: 0.20, 41: 0.18, 42: 0.13, 43: 0.08}
PRIOR_ELASTICITY = 2.0
PRIOR_EXCHANGE_RATE = 0.14
PRIOR_CONVERSION = 0.065

_STATE = None


def _num(x, default=0):
    try:
        if x is None:
            return default
        return int(x)
    except Exception:
        return default


def _flt(x, default=0.0):
    try:
        if x is None:
            return default
        return float(x)
    except Exception:
        return default


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _safe_div(a, b, default=0.0):
    if b == 0:
        return default
    return a / float(b)


def _size_map(obj):
    out = {z: 0 for z in SIZES}
    if not isinstance(obj, dict):
        return out
    for z in SIZES:
        out[z] = max(0, _num(obj.get(str(z), obj.get(z, 0)), 0))
    return out


def _sum_map(obj):
    return sum(_size_map(obj).values())


def _new_state():
    return {
        'records': {},
        'last_day': 0,
        'last_action': None,
        'pending_restock': {},
        'due_schedule': {},
        'due_first': {},
        'due_second': {},
        'due_scale': 1.0,
        'initial_due': 0,
        'seg_order_share_ema': {},
        'current_obs': None,
    }


def _record_items():
    if _STATE is None:
        return []
    return [(d, _STATE['records'][d]) for d in sorted(_STATE['records'].keys())]


def _empty_counts():
    return {'total': 0, 'kept': 0, 'refund': 0, 'exchange': 0, 'size': 0, 'width': 0, 'use': 0, 'change': 0}


def _add_count(d, pairs, outcome, reason):
    if pairs <= 0:
        return
    d['total'] += pairs
    if outcome == 'kept':
        d['kept'] += pairs
    elif outcome == 'refunded':
        d['refund'] += pairs
    elif outcome == 'exchanged':
        d['exchange'] += pairs
    if reason == 'size':
        d['size'] += pairs
    elif reason == 'width':
        d['width'] += pairs
    elif reason == 'use':
        d['use'] += pairs
    elif reason == 'change':
        d['change'] += pairs


def _attach_previous(day, obs):
    if day <= 1 or _STATE is None:
        return
    prev = _STATE['records'].get(day - 1)
    if prev is None:
        return
    rc = obs.get('recent')
    if isinstance(rc, dict):
        prev['receipt'] = rc
    lm = (obs.get('discovery') or {}).get('last_market')
    if isinstance(lm, dict):
        prev['last_market'] = lm
        so = lm.get('store_orders') or {}
        if isinstance(so, dict) and so:
            vals = {a: max(0, _num(so.get(a), 0)) for a in SEGMENTS}
            s = float(sum(vals.values()))
            if s > 0:
                for a in SEGMENTS:
                    old = _flt(_STATE['seg_order_share_ema'].get(a), 1.0 / 3.0)
                    obs_share = vals[a] / s
                    _STATE['seg_order_share_ema'][a] = 0.65 * old + 0.35 * obs_share


def _update_due_and_scale(day, obs):
    if _STATE is None:
        return
    rc = obs.get('recent') if isinstance(obs, dict) else None
    if isinstance(rc, dict) and rc:
        t = day - 1
        g = max(0, _num(rc.get('gross_orders'), 0))
        ex = max(0, _num(rc.get('exchanges'), 0))
        if g > 0:
            key = t + 6
            _STATE['due_first'][key] = _num(_STATE['due_first'].get(key), 0) + g
        if ex > 0:
            key = t + 6
            _STATE['due_second'][key] = _num(_STATE['due_second'].get(key), 0) + ex
        if g + ex > 0:
            _STATE['due_schedule'][t + 6] = _num(_STATE['due_schedule'].get(t + 6), 0) + g + ex
    if day == 1:
        _STATE['initial_due'] = max(0, _num((obs.get('channel') or {}).get('aftercare_due'), 0))
    ch = (obs.get('channel') or {}) if isinstance(obs, dict) else {}
    actual = _num(ch.get('aftercare_due'), 0)
    sched = _num(_STATE['due_schedule'].get(day), 0)
    if actual > 0 and sched > 0:
        ratio = _clamp(actual / float(sched), 0.45, 1.7)
        _STATE['due_scale'] = 0.75 * _flt(_STATE.get('due_scale'), 1.0) + 0.25 * ratio
    elif actual == 0 and sched > 0:
        _STATE['due_scale'] = 0.85 * _flt(_STATE.get('due_scale'), 1.0) + 0.15 * 0.45
    _STATE['due_scale'] = _clamp(_flt(_STATE.get('due_scale'), 1.0), 0.4, 1.8)


def _stats():
    st = {
        'a0_by_shoe': {s: _empty_counts() for s in SHOES},
        'a0_by_shoe_seg': {},
        'a0_by_shoe_page': {},
        'a0_by_shoe_guide': {},
        'a1_by_shoe': {s: {'total': 0, 'kept': 0, 'refund': 0} for s in SHOES},
        'size_by_shoe': {s: {z: 0 for z in SIZES} for s in SHOES},
        'due_sum': 0,
        'exch_sum': 0,
        'damaged': 0,
        'restock': 0,
        'days': [],
    }
    for day, rec in _record_items():
        obs = rec.get('obs') or {}
        rc = rec.get('receipt')
        lm = rec.get('last_market') or {}
        if isinstance(rc, dict) and rc:
            entries = max(0, _num(rc.get('store_entries'), 0))
            orders = max(0, _num(rc.get('gross_orders'), 0))
            action = rec.get('action') or {}
            aud = action.get('audience')
            paid = 0
            if isinstance(lm, dict) and lm and aud:
                paid = max(0, _num((lm.get('brand') or {}).get(aud), 0))
            st['days'].append({
                'day': day, 'entries': entries, 'orders': orders,
                'action': action, 'paid': paid, 'obs': obs,
                'fm': rec.get('last_market') or {},
            })
            st['damaged'] += max(0, _num(rc.get('damaged'), 0))
            st['restock'] += max(0, _num(rc.get('return_restock'), 0))
            fits = rc.get('fittings') or []
            if isinstance(fits, list):
                for f in fits:
                    if not isinstance(f, dict):
                        continue
                    shoe = f.get('shoe')
                    if shoe not in SHOES:
                        continue
                    seg = f.get('segment')
                    attempt = _num(f.get('attempt'), 0)
                    outcome = f.get('outcome') or ''
                    reason = f.get('reason') or ''
                    pairs = max(1, _num(f.get('pairs'), 1))
                    z = _num(f.get('size'), 0)
                    if z in SIZES:
                        st['size_by_shoe'][shoe][z] += pairs
                    order_day = _num(f.get('order_day'), 0)
                    old = _STATE['records'].get(order_day, {}) if _STATE else {}
                    old_act = old.get('action') or {}
                    page = old_act.get('page') or ''
                    guide = old_act.get('guide') or ''
                    if attempt == 0:
                        _add_count(st['a0_by_shoe'][shoe], pairs, outcome, reason)
                        key = (shoe, seg)
                        if key not in st['a0_by_shoe_seg']:
                            st['a0_by_shoe_seg'][key] = _empty_counts()
                        _add_count(st['a0_by_shoe_seg'][key], pairs, outcome, reason)
                        if page in ('look', 'fit', 'test'):
                            st['a0_by_shoe_page'].setdefault((shoe, page), _empty_counts())
                            _add_count(st['a0_by_shoe_page'][(shoe, page)], pairs, outcome, reason)
                        if guide in ('none', 'chart', 'consult'):
                            st['a0_by_shoe_guide'].setdefault((shoe, guide), _empty_counts())
                            _add_count(st['a0_by_shoe_guide'][(shoe, guide)], pairs, outcome, reason)
                    elif attempt == 1:
                        d1 = st['a1_by_shoe'][shoe]
                        d1['total'] += pairs
                        if outcome == 'kept':
                            d1['kept'] += pairs
                        elif outcome == 'refunded':
                            d1['refund'] += pairs
            # due and exchanges actually observed on this day
            d_actual = max(0, _num(((rec.get('obs') or {}).get('channel') or {}).get('aftercare_due'), 0))
            ex_actual = max(0, _num(rc.get('exchanges'), 0))
            if d_actual > 0:
                st['due_sum'] += d_actual
                st['exch_sum'] += ex_actual
    return st


def _exchange_rate(st):
    total = 0
    exch = 0
    size = 0
    for s in SHOES:
        d = st.get('a0_by_shoe', {}).get(s, _empty_counts())
        total += max(0, d.get('total', 0))
        exch += max(0, d.get('exchange', 0))
        size += max(0, d.get('size', 0))
    rate = (0.10 * 24.0 + exch) / (24.0 + total)
    # size-rate fallback when no outcomes yet
    size_rate = (0.105 * 28.0 + size) / (28.0 + total)
    rate = max(rate, size_rate * 0.62)
    return _clamp(rate, 0.015, 0.38)


def _opening_obs():
    if _STATE is not None:
        rec = _STATE['records'].get(1)
        if rec and rec.get('obs'):
            return rec['obs']
    return _STATE.get('current_obs') if _STATE else None


def _opening_supply(obs, shoe):
    base = _opening_obs() or obs
    op = _sum_map(((base.get('stock') or {}).get(shoe) or {}))
    cr = ((base.get('season') or {}).get('committed_regular') or {}).get(shoe) or {}
    return op + _sum_map(cr)


def _committed_total(obs, shoe, size=None):
    d = ((obs.get('season') or {}).get('committed_regular') or {}).get(shoe) or {}
    if size is None:
        return _sum_map(d)
    return max(0, _num(d.get(str(size), d.get(size, 0)), 0))


def _clean_pending(day):
    if _STATE is None:
        return
    pend = _STATE.get('pending_restock', {})
    for arr_day in list(pend.keys()):
        if arr_day <= day:
            del pend[arr_day]


def _remaining_batches(day):
    return sum(1 for x in ARRIVAL_DAYS if x > day)


def _future_committed_shoe(obs, day, shoe):
    return _committed_total(obs, shoe) * (_remaining_batches(day) / 5.0)


def _future_committed_sku(obs, day, shoe, size):
    return _committed_total(obs, shoe, size) * (_remaining_batches(day) / 5.0)


def _current_stock_shoe(obs, shoe):
    return _sum_map(((obs.get('stock') or {}).get(shoe) or {}))


def _size_weights(obs, shoe, st):
    w = {z: 0.75 * DEFAULT_SIZE_W.get(z, 0.0) for z in SIZES}
    op = _size_map(((obs.get('stock') or {}).get(shoe) or {}))
    tot = float(sum(op.values()))
    if tot > 0:
        for z in SIZES:
            w[z] = w.get(z, 0.0) + 0.25 * op[z] / tot
    emp = st.get('size_by_shoe', {}).get(shoe, {})
    etot = float(sum(emp.values()))
    if etot > 0:
        a = min(0.75, etot / (etot + 12.0))
        for z in SIZES:
            w[z] = (1.0 - a) * w.get(z, 0.0) + a * emp.get(z, 0) / etot
    s = sum(w.values())
    if s <= 0:
        return dict(DEFAULT_SIZE_W)
    return {z: w[z] / s for z in SIZES}


def _shoe_order_share(obs, st):
    prior = {}
    for s in SHOES:
        prior[s] = _opening_supply(obs, s)
    ps = sum(prior.values())
    if ps <= 0:
        prior = {'flex': 1.0, 'support': 1.0}
        ps = 2.0
    counts = {s: st.get('a0_by_shoe', {}).get(s, {}).get('total', 0) for s in SHOES}
    total = counts['flex'] + counts['support']
    out = {}
    for s in SHOES:
        out[s] = (8.0 * prior[s] / ps + counts[s]) / (8.0 + total)
    q = sum(out.values()) or 1.0
    return {s: out[s] / q for s in SHOES}


def _segment_potential(obs):
    ch = obs.get('channel') or {}
    enq = ch.get('enquiries') or {}
    heat = ((obs.get('market') or {}).get('segment_heat') or {})
    intent = ((obs.get('discovery') or {}).get('intent_index') or {})
    raw = {}
    for a in SEGMENTS:
        e = max(0.0, _flt(enq.get(a), 0.0))
        h = max(20.0, _flt(heat.get(a), 100.0))
        it = max(20.0, _flt(intent.get(a), 100.0))
        raw[a] = (e + 6.0) * math.sqrt(h / 100.0) * ((it / 100.0) ** 0.60)
    rs = sum(raw.values())
    if rs <= 0:
        return {a: 1.0 / 3.0 for a in SEGMENTS}
    pot = {a: raw[a] / rs for a in SEGMENTS}
    if _STATE is not None:
        ema = _STATE.get('seg_order_share_ema') or {}
        if sum(ema.values()) > 0:
            out = {}
            for a in SEGMENTS:
                out[a] = 0.72 * pot[a] + 0.28 * max(0.0, _flt(ema.get(a), 1.0 / 3.0))
            q = sum(out.values()) or 3.0
            pot = {a: out[a] / q for a in SEGMENTS}
    return pot


def _segment_shoe_affinity(st, seg, shoe):
    prior_raw = {
        ('stand', 'support'): 1.18, ('stand', 'flex'): 0.88,
        ('walk', 'flex'): 1.18, ('walk', 'support'): 0.92,
        ('office', 'flex'): 1.16, ('office', 'support'): 0.84,
    }
    p = {s: prior_raw.get((seg, s), 1.0) for s in SHOES}
    ps = sum(p.values())
    p = {s: p[s] / ps for s in SHOES}
    emp = {s: st.get('a0_by_shoe_seg', {}).get((s, seg), _empty_counts()).get('total', 0) for s in SHOES}
    tot = emp['flex'] + emp['support']
    if tot >= 4:
        a = min(0.60, tot / float(tot + 18.0))
        out = {s: (1.0 - a) * p[s] + a * emp[s] / float(tot) for s in SHOES}
        q = sum(out.values()) or 1.0
        return {s: out[s] / q for s in SHOES}
    return p


def _purpose_shares(obs, seg):
    ip = ((obs.get('channel') or {}).get('inquiry_purpose') or {}).get(seg) or {}
    sample = max(0, _num(ip.get('sample'), 0))
    if sample <= 0:
        if seg == 'office':
            return {'fit': 0.35, 'wear': 0.25, 'style': 0.40, 'sample': 0}
        return {'fit': 0.35, 'wear': 0.40, 'style': 0.25, 'sample': 0}
    return {
        'fit': _num(ip.get('fit_questions'), 0) / float(sample),
        'wear': _num(ip.get('wear_questions'), 0) / float(sample),
        'style': _num(ip.get('style_questions'), 0) / float(sample),
        'sample': sample,
    }


def _conversion_estimate(st):
    days = st.get('days') or []
    use = days[-12:]
    orders = sum(d['orders'] for d in use)
    entries = sum(d['entries'] for d in use)
    conv = (PRIOR_CONVERSION * 16.0 + orders) / (16.0 + entries)
    return _clamp(conv, 0.015, 0.35)


def _organic_fraction(st):
    days = st.get('days') or []
    use = days[-8:]
    tot_e = 0.0
    paid = 0.0
    for d in use:
        tot_e += d['entries']
        paid += d['paid']
    if tot_e <= 0:
        return 0.55
    ps = _clamp(paid / tot_e, 0.0, 0.95)
    return _clamp(1.0 - ps, 0.15, 1.0)


def _demand_forecast(obs, day, st):
    ch = obs.get('channel') or {}
    sample = max(0, _num(ch.get('inquiry_sample'), 0))
    if sample > 0:
        prior_total = sample / 12.0
    else:
        prior_total = 6.0
    prior_total = _clamp(prior_total, 1.5, 11.0)
    vals = []
    for d in (st.get('days') or [])[-6:]:
        o = max(0.0, _flt(d.get('orders'), 0.0))
        c = max(0.0, _flt((d.get('action') or {}).get('coupon_yuan'), 0.0))
        if c > 0:
            mult = (1.0 - min(0.85, c / 334.0)) ** (-1.35)
            o = o / max(0.7, mult)
        vals.append(o)
    if vals:
        a = min(0.88, len(vals) / float(len(vals) + 4.0))
        total = (1.0 - a) * prior_total + a * (sum(vals) / float(len(vals)))
    else:
        total = prior_total
    total = max(0.05, total)
    share = _shoe_order_share(obs, st)
    return total, {s: total * share[s] for s in SHOES}


def _remaining_demand(obs, day, st, daily_total, daily_by_shoe):
    pre_days = max(0, 42 - day + 1)
    post_days = max(0, 49 - max(day, 43) + 1)
    org = _organic_fraction(st)
    rem_total = daily_total * pre_days + daily_total * org * post_days
    share = _shoe_order_share(obs, st)
    return {s: rem_total * share[s] for s in SHOES}


def _supply_by_shoe(obs, day):
    out = {}
    for s in SHOES:
        out[s] = _current_stock_shoe(obs, s) + _future_committed_shoe(obs, day, s) + _pending_total(day, s)
    return out


def _expected_salvage(obs, shoe, st, leftover):
    season = obs.get('season') or {}
    cap = season.get('tradein_capacity') or {}
    cap_m = (cap.get(shoe) or {}) if isinstance(cap, dict) else {}
    pri_m = ((season.get('tradein_fen') or {}).get(shoe) or {})
    exc_m = ((season.get('excess_tradein_fen') or {}).get(shoe) or {})
    if leftover <= 1e-6:
        return _avg_tradein_priority(obs, shoe, st, excess=False)
    w = _size_weights(obs, shoe, st)
    num = 0.0
    for z in SIZES:
        lz = leftover * w.get(z, 0.125)
        cz = max(0, _num(cap_m.get(str(z), cap_m.get(z, 0)), 0))
        pv = _flt(pri_m.get(str(z), pri_m.get(z, 0)), 0.0) / 100.0
        ev = _flt(exc_m.get(str(z), exc_m.get(z, 0)), 0.0) / 100.0
        if pv <= 0:
            pv = 0.72 * _standard_cost(obs, shoe)
        if ev <= 0:
            ev = 0.55 * _standard_cost(obs, shoe)
        if cz <= 0:
            num += lz * ev
        else:
            num += min(lz, cz) * pv + max(0.0, lz - cz) * ev
    return num / leftover


def _avg_tradein_priority(obs, shoe, st, excess=False):
    key = 'excess_tradein_fen' if excess else 'tradein_fen'
    d = ((obs.get('season') or {}).get(key) or {}).get(shoe) or {}
    w = _size_weights(obs, shoe, st)
    val = 0.0
    wt = 0.0
    for z in SIZES:
        x = d.get(str(z), d.get(z, None))
        if x is not None:
            val += _flt(x, 0.0) * w[z]
            wt += w[z]
    if wt > 0 and val > 0:
        return val / wt / 100.0
    cost = _standard_cost(obs, shoe)
    return max(0.0, (0.55 if excess else 0.75) * cost)


def _standard_cost(obs, shoe):
    v = _flt(((obs.get('season') or {}).get('standard_cost_fen') or {}).get(shoe, 0), 0.0)
    if v <= 0:
        return FALLBACK_COST[shoe]
    return v / 100.0


def _tradein_capacity_total(obs, shoe):
    d = ((obs.get('season') or {}).get('tradein_capacity') or {}).get(shoe) or {}
    return max(0, _sum_map(d))


def _economics_info(obs, day, st):
    daily_total, daily_by_shoe = _demand_forecast(obs, day, st)
    rem_demand = _remaining_demand(obs, day, st, daily_total, daily_by_shoe)
    supply = _supply_by_shoe(obs, day)
    ratios = {}
    leftover = {}
    salvage = {}
    for s in SHOES:
        sup = max(0.0, supply[s])
        dem = max(0.15, rem_demand[s])
        ratios[s] = sup / dem
        leftover[s] = max(0.0, sup - dem)
        cap = _tradein_capacity_total(obs, s)
        if cap <= 0:
            salvage[s] = _avg_tradein_priority(obs, s, st, excess=True)
        elif leftover[s] > cap + 0.5:
            salvage[s] = _avg_tradein_priority(obs, s, st, excess=True)
        else:
            salvage[s] = _avg_tradein_priority(obs, s, st, excess=False)
    return {
        'daily_total': daily_total,
        'daily_by_shoe': daily_by_shoe,
        'rem_demand': rem_demand,
        'supply': supply,
        'ratio': ratios,
        'leftover': leftover,
        'salvage': salvage,
        'order_share': _shoe_order_share(obs, st),
        'daily_size_w': {s: _size_weights(obs, s, st) for s in SHOES},
    }

# ==================== decision layer helpers ====================

def _pending_total(day, shoe, size=None):
    if _STATE is None:
        return 0
    total = 0
    for arr_day, mp in _STATE.get('pending_restock', {}).items():
        if arr_day <= day:
            continue
        d = mp.get(shoe) or {}
        cm = _size_map(d)
        if size is None:
            total += sum(cm.values())
        else:
            total += cm.get(int(size), 0)
    return total


def _add_pending(arr_day, shoe, size, pairs):
    if _STATE is None:
        return
    mp = _STATE['pending_restock'].setdefault(int(arr_day), {})
    d = mp.setdefault(shoe, {})
    d[str(int(size))] = _num(d.get(str(int(size)), 0), 0) + int(pairs)


_PRIOR_REASON = {'size': 0.115, 'width': 0.045, 'use': 0.065, 'change': 0.035}
_SEG_REASON_MULT = {
    'stand': {'size': 1.00, 'width': 1.08, 'use': 1.15, 'change': 1.00},
    'walk': {'size': 1.05, 'width': 1.00, 'use': 1.10, 'change': 0.95},
    'office': {'size': 0.95, 'width': 0.90, 'use': 0.70, 'change': 1.15},
}
_PAGE_REASON_MULT = {
    'look': {'office': {'size': 1.08, 'width': 1.04, 'use': 1.00, 'change': 0.86},
             'default': {'size': 1.12, 'width': 1.06, 'use': 1.08, 'change': 1.04}},
    'fit': {'default': {'size': 0.64, 'width': 0.80, 'use': 0.96, 'change': 0.95}},
    'test': {'default': {'size': 0.94, 'width': 0.95, 'use': 0.56, 'change': 0.84}},
}
_GUIDE_REASON_MULT = {
    'none': {'size': 1.00, 'width': 1.00, 'use': 1.00, 'change': 1.00},
    'chart': {'size': 0.84, 'width': 0.90, 'use': 1.00, 'change': 1.00},
    'consult': {'size': 0.62, 'width': 0.80, 'use': 1.00, 'change': 1.00},
}
_GUIDE_CONV = {'none': 0.97, 'chart': 1.02, 'consult': 1.06}


def _reason_rates(shoe, seg, page, guide, st):
    d = st.get('a0_by_shoe', {}).get(shoe, _empty_counts())
    total = max(0, d.get('total', 0))
    base = {}
    for r, prior in _PRIOR_REASON.items():
        if total > 0:
            obs = d.get(r, 0) / float(total)
            w = min(0.35, total / float(total + 70.0))
            base[r] = (1.0 - w) * prior + w * obs
        else:
            base[r] = prior
    pg = page if page in ('look', 'fit', 'test') else 'look'
    if pg == 'look' and seg != 'office':
        pm = _PAGE_REASON_MULT['look']['default']
    elif pg == 'look':
        pm = _PAGE_REASON_MULT['look']['office']
    else:
        pm = _PAGE_REASON_MULT['fit']['default'] if pg == 'fit' else _PAGE_REASON_MULT['test']['default']
    sm = _SEG_REASON_MULT.get(seg, _SEG_REASON_MULT['office'])
    gm = _GUIDE_REASON_MULT.get(guide, _GUIDE_REASON_MULT['none'])
    out = {}
    for r in _PRIOR_REASON:
        out[r] = base[r] * sm.get(r, 1.0) * pm.get(r, 1.0) * gm.get(r, 1.0)
    total_ret = sum(out.values())
    if total_ret > 0.52:
        scale = 0.52 / total_ret
        for r in out:
            out[r] *= scale
        total_ret = 0.52
    if total_ret < 0.04:
        scale = 0.04 / max(1e-6, total_ret)
        for r in out:
            out[r] *= scale
        total_ret = 0.04
    out['total_return'] = total_ret
    out['kept'] = max(0.0, 1.0 - total_ret)
    return out


def _damage_prob(st):
    dmg = max(0, st.get('damaged', 0))
    rst = max(0, st.get('restock', 0))
    return _clamp((0.05 * 24.0 + dmg) / (24.0 + dmg + rst), 0.015, 0.16)


def _k2_keep_prob(st):
    tot = 0
    kept = 0
    for s in SHOES:
        d = st.get('a1_by_shoe', {}).get(s, {})
        tot += max(0, d.get('total', 0))
        kept += max(0, d.get('kept', 0))
    return _clamp((0.80 * 8.0 + kept) / (8.0 + tot), 0.48, 0.96)


def _exchange_request_rate(st):
    tot = 0
    size = 0
    for s in SHOES:
        d = st.get('a0_by_shoe', {}).get(s, _empty_counts())
        tot += max(0, d.get('total', 0))
        size += max(0, d.get('size', 0))
    share = (0.105 * 32.0 + size) / (32.0 + tot)
    return _clamp(share * 0.86, 0.025, 0.24)


def _exchange_stock_avail(obs, day, shoe, w, daily_shoe):
    st = _size_map(((obs.get('stock') or {}).get(shoe) or {}))
    val = 0.0
    ws = 0.0
    for z in SIZES:
        need = max(0.45, daily_shoe * w.get(z, 0.125) * 3.0 + 0.35)
        ratio = st.get(z, 0) / need
        val += min(1.0, max(0.0, ratio)) * w.get(z, 0.125)
        ws += w.get(z, 0.125)
    if ws <= 0:
        return 0.5
    return _clamp(val / ws, 0.0, 1.0)


def _expected_value(obs, day, shoe, rev, seg, page, guide, st, cost_eff=None, stock_avail=None):
    rates = _reason_rates(shoe, seg, page, guide, st)
    C = _standard_cost(obs, shoe)
    if cost_eff is None:
        cost_eff = C
    q = _damage_prob(st)
    k2 = _k2_keep_prob(st)
    w = _size_weights(obs, shoe, st)
    daily_shoe = max(0.05, _demand_forecast(obs, day, st)[1].get(shoe, 0.5))
    if stock_avail is None:
        stock_avail = _exchange_stock_avail(obs, day, shoe, w, daily_shoe)
    e = rates['size'] * 0.86 * stock_avail * 0.94
    e = min(e, max(0.0, 1.0 - rates['kept'] - 0.005))
    k = max(0.0, rates['kept'])
    r = max(0.0, 1.0 - k - e)
    K = 0.95 * rev - 8.5 - cost_eff
    EK = 0.95 * rev - 28.0 - cost_eff - q * cost_eff
    ER = -39.0 - 2.0 * q * cost_eff
    R = -19.5 - q * cost_eff
    return k * K + e * (k2 * EK + (1.0 - k2) * ER) + r * R


def _page_conv_mult(seg, page, ps):
    match = {'fit': ps.get('fit', 0.33), 'test': ps.get('wear', 0.33), 'look': ps.get('style', 0.33)}.get(page, 0.33)
    base = {'look': 1.00, 'fit': 1.02, 'test': 1.03}.get(page, 1.0)
    m = base * (1.0 + 0.16 * (match - 1.0 / 3.0))
    if seg == 'office' and page == 'look':
        m *= 1.035
    if seg in ('stand', 'walk') and page == 'test':
        m *= 1.025
    return _clamp(m, 0.90, 1.16)


def _choose_page_for(obs, day, st, inv, seg, shoe):
    ps = _purpose_shares(obs, seg)
    best = None
    for page in ('look', 'fit', 'test'):
        ev = _expected_value(obs, day, shoe, PRICES[shoe], seg, page, 'chart', st, cost_eff=inv.get('cost_eff', {}).get(shoe))
        conv = _page_conv_mult(seg, page, ps)
        sc = ev * conv
        if best is None or sc > best[0]:
            best = (sc, page, ev, conv)
    if best is None:
        return 'look', 0.0, 1.0
    return best[1], best[2], best[3]


def _inventory_info(obs, day, st):
    daily_total, daily_by_shoe = _demand_forecast(obs, day, st)
    rem_gross = _remaining_demand(obs, day, st, daily_total, daily_by_shoe)
    supply = _supply_by_shoe(obs, day)
    org = _organic_fraction(st)
    q = _damage_prob(st)
    k2 = _k2_keep_prob(st)
    net_consume = {}
    for shoe in SHOES:
        d = st.get('a0_by_shoe', {}).get(shoe, _empty_counts())
        total = max(0, d.get('total', 0))
        ret = (sum(_PRIOR_REASON.values()) * 30.0 + d.get('size', 0) + d.get('width', 0) + d.get('use', 0) + d.get('change', 0)) / (30.0 + total)
        size = (0.115 * 30.0 + d.get('size', 0)) / (30.0 + total)
        size = _clamp(size, 0.03, 0.30)
        ret = _clamp(ret, 0.05, 0.55)
        k = max(0.0, 1.0 - ret)
        e = min(size * 0.86 * 0.85, max(0.0, 1.0 - k - 0.005))
        r = max(0.0, 1.0 - k - e)
        nc = k + e * (k2 + q * (2.0 - k2)) + r * q
        net_consume[shoe] = _clamp(nc, 0.45, 1.05)
    net_demand = {s: max(0.05, rem_gross[s] * net_consume[s]) for s in SHOES}
    ratio = {s: supply.get(s, 0.0) / max(0.05, net_demand[s]) for s in SHOES}
    surplus = {s: max(0.0, supply.get(s, 0.0) - net_demand[s]) for s in SHOES}
    cost_eff = {}
    salvage = {}
    for s in SHOES:
        C = _standard_cost(obs, s)
        sv = _expected_salvage(obs, s, st, max(0.0, surplus[s]))
        salvage[s] = sv
        r = ratio[s]
        if r >= 1.18:
            cost_eff[s] = sv
        elif r <= 1.0:
            cost_eff[s] = C
        else:
            t = (r - 1.0) / 0.18
            cost_eff[s] = C - (C - sv) * min(1.0, max(0.0, t))
    return {
        'daily_total': daily_total,
        'daily_by_shoe': daily_by_shoe,
        'rem_gross': rem_gross,
        'net_consume': net_consume,
        'net_demand': net_demand,
        'supply': supply,
        'ratio': ratio,
        'surplus': surplus,
        'salvage': salvage,
        'cost_eff': cost_eff,
        'organic': org,
    }


def _choose_main_combo(obs, day, st, inv):
    pot = _segment_potential(obs)
    best = None
    for seg in SEGMENTS:
        for shoe in SHOES:
            aff = _segment_shoe_affinity(st, seg, shoe)[shoe]
            page, ev, conv = _choose_page_for(obs, day, st, inv, seg, shoe)
            r = inv['ratio'].get(shoe, 1.0)
            if r >= 1.30:
                im = 1.14
            elif r >= 1.10:
                im = 1.06
            elif r < 0.55:
                im = 0.38
            elif r < 0.78:
                im = 0.68
            elif r < 0.95:
                im = 0.88
            else:
                im = 1.0
            cur = _current_stock_shoe(obs, shoe)
            if cur <= 0.5:
                im *= 0.25
            elif cur < max(1.0, inv['daily_by_shoe'].get(shoe, 1.0) * 1.2):
                im *= 0.78
            # small early exploration bonus for under-observed segment/shoe pairs
            obs_pair = st.get('a0_by_shoe_seg', {}).get((shoe, seg), _empty_counts()).get('total', 0)
            if day <= 22 and obs_pair < 5:
                im *= 1.0 + 0.07 * (5 - obs_pair) / 5.0
            score = pot.get(seg, 1.0 / 3.0) * aff * max(0.5, ev) * conv * im
            cand = (score, seg, shoe, page, ev, conv)
            if best is None or cand[0] > best[0]:
                best = cand
    if best is None:
        return 'office', 'flex', 'look', 0.0, 1.0
    return best[1], best[2], best[3], best[4], best[5]


def _choose_coupon(obs, day, st, inv, main_shoe, seg, page):
    e = PRIOR_ELASTICITY
    mk = obs.get('market') or {}
    rf = str(mk.get('rival_focus') or '').lower()
    ro = max(0, _num(mk.get('rival_offer_yuan'), 0))
    rival_all = ('both' in rf or 'all' in rf or 'flex/support' in rf or 'flex_support' in rf)
    rem = inv.get('rem_gross') or {}
    sup = inv.get('supply') or {}
    nc = inv.get('net_consume') or {}
    max_gross = {}
    for s in SHOES:
        n = max(0.35, _flt(nc.get(s), 0.8))
        max_gross[s] = max(0.0, sup.get(s, 0.0)) / n

    def objective(c):
        total = 0.0
        for s in SHOES:
            P = PRICES[s]
            rev = P - c
            if rev <= 0:
                continue
            mult = (1.0 - c / P) ** (-e)
            if ro > 0 and c < ro and (s in rf or rival_all):
                mult *= max(0.78, 1.0 - min(0.22, ro / 250.0))
            demand = max(0.0, _flt(rem.get(s), 0.0)) * mult
            units = min(demand, max_gross[s])
            ce = inv['cost_eff'].get(s)
            seg_s, page_s = seg, page
            ev = _expected_value(obs, day, s, rev, seg_s, page_s, 'chart', st, cost_eff=ce)
            total += units * ev
        return total

    best_c = 0
    best_v = objective(0)
    for c in range(5, 206, 5):
        v = objective(c)
        if v > best_v + 1e-4:
            best_v = v
            best_c = c
    # avoid tiny discount unless it clearly improves contribution
    if best_c > 0 and best_v <= objective(0) + 1.0:
        best_c = 0
    return int(max(0, min(299, best_c)))


def _first_due_estimate(day, obs, st):
    if _STATE is None:
        return 0.0
    scale = _flt(_STATE.get('due_scale'), 1.0)
    first = _num(_STATE['due_first'].get(day), 0)
    second = _num(_STATE['due_second'].get(day), 0)
    total_sched = first + second
    actual = max(0, _num((obs.get('channel') or {}).get('aftercare_due'), 0))
    if total_sched > 0 and actual > 0:
        share = first / float(total_sched)
        return actual * share
    if first > 0:
        return first * scale
    if actual > 0:
        # no schedule (very early or initial backlog): first attempts dominate
        return actual * 0.82
    return 0.0


def _choose_reserve_pct(obs, st):
    ch = obs.get('channel') or {}
    perm = max(0, _num(ch.get('permanent_slots'), 0))
    temp = max(0, _num(ch.get('temp_slots'), 0))
    total = perm + temp
    due = max(0, _num(ch.get('aftercare_due'), 0))
    if total <= 0 or due <= 0:
        return 0
    if not bool(ch.get('late_handover')):
        return 100
    first_due = _first_due_estimate(_num(obs.get('day'), 1), obs, st)
    rate = _exchange_rate(st)
    need = first_due * rate * 1.30 + 0.6
    pct = int(math.ceil(min(1.0, need / float(total)) * 100.0))
    return int(_clamp(max(3, pct), 0, 100))


def _recent_average_receipt(st, key, n=4):
    vals = []
    for d in (st.get('days') or [])[-n:]:
        rc = None
        day = d.get('day')
        if _STATE:
            rc = (_STATE['records'].get(day) or {}).get('receipt')
        if isinstance(rc, dict):
            vals.append(max(0, _num(rc.get(key), 0)))
    if vals:
        return sum(vals) / float(len(vals))
    return 0.0


def _choose_guide(obs, day, st, inv, seg, page, reserve_pct, expected_paid):
    ch = obs.get('channel') or {}
    perm = max(0, _num(ch.get('permanent_slots'), 0))
    temp = max(0, _num(ch.get('temp_slots'), 0))
    total = perm + temp
    if total <= 0:
        return 'chart'
    late = bool(ch.get('late_handover'))
    if late:
        reserved = int(math.floor(total * _clamp(reserve_pct, 0, 100) / 100.0))
        avail = max(0, total - reserved)
    else:
        avail = total
    ps = _purpose_shares(obs, seg)
    fit_share = ps.get('fit', 0.33)
    pot = _segment_potential(obs)
    entries_avg = _recent_average_receipt(st, 'store_entries', 4)
    if entries_avg <= 0:
        entries_avg = 12.0
    expected_audience_entries = entries_avg * pot.get(seg, 1.0 / 3.0) + max(0.0, expected_paid)
    expected_consults = expected_audience_entries * fit_share * 0.62
    if fit_share >= 0.22 and expected_consults <= max(1.5, 0.78 * avail):
        return 'consult'
    if fit_share >= 0.10 or page == 'fit':
        return 'chart'
    return 'none'


def _estimate_paid_pool(obs, audience, st=None):
    lm = ((obs.get('discovery') or {}).get('last_market') or {})
    pool = max(0, _num((lm.get('pool') or {}).get(audience), 0)) if isinstance(lm, dict) else 0
    if pool > 0:
        return pool
    # use most recent market pool for this audience if recorded
    if _STATE:
        for d in reversed(sorted(_STATE['records'].keys())):
            lm2 = _STATE['records'][d].get('last_market') or {}
            if isinstance(lm2, dict):
                p = max(0, _num((lm2.get('pool') or {}).get(audience), 0))
                if p > 0:
                    return p
    heat = ((obs.get('market') or {}).get('segment_heat') or {}).get(audience, 100)
    return int(_clamp(_flt(heat, 100.0) * 0.65, 30, 180))


def _choose_visit(obs, day, st, inv, audience, shoe, page, guide, coupon, expected_ev):
    disc = obs.get('discovery') or {}
    floor = max(0, _num((disc.get('floor_yuan') or {}).get(audience), 0))
    wallet = max(0, _num(disc.get('wallet_fen'), 0) // 100)
    if floor <= 0 or wallet <= 0:
        return 0, 0, 0.0
    r = inv['ratio'].get(shoe, 1.0)
    cur = _current_stock_shoe(obs, shoe)
    if cur <= 0.5 or r <= 1.02:
        return 0, 0, 0.0
    surplus = max(0.0, _flt(inv['surplus'].get(shoe), 0.0))
    conv = _conversion_estimate(st)
    if surplus <= 0.2 or conv <= 0.005 or expected_ev <= 0.2:
        return 0, 0, 0.0
    intent = _flt(((disc.get('intent_index') or {}).get(audience)), 100.0)
    intent_m = _clamp((max(10.0, intent) / 100.0) ** 0.55, 0.72, 1.30)
    val_visitor = conv * expected_ev * intent_m * 0.92
    if val_visitor <= 0.2:
        return 0, 0, 0.0
    max_bid = int(max(0.0, val_visitor * 0.85))
    if max_bid <= 0:
        return 0, 0, 0.0
    lm = disc.get('last_market') or {}
    prev_action = (_STATE.get('last_action') or {}) if _STATE else {}
    prev_bid = max(0, _num(prev_action.get('visit_bid_yuan'), 0))
    prev_aud = prev_action.get('audience')
    bid = floor + 1
    if prev_bid > 0 and prev_aud == audience and isinstance(lm, dict) and lm:
        pool_prev = max(0, _num((lm.get('pool') or {}).get(audience), 0))
        brand_prev = max(0, _num((lm.get('brand') or {}).get(audience), 0))
        if pool_prev <= 0:
            return 0, 0, 0.0
        if brand_prev <= 0:
            step = max(1, min(6, int(math.ceil(prev_bid * 0.25))))
            bid = prev_bid + step
        else:
            drop = max(1, int(math.floor(prev_bid * 0.12)))
            bid = max(floor + 1, prev_bid - drop)
    if bid > max_bid:
        bid = max(floor, max_bid)
    if bid < floor or bid > max_bid:
        return 0, 0, 0.0
    pool_est = _estimate_paid_pool(obs, audience, st)
    max_visitors = surplus / max(0.02, conv) * 0.72
    desired = int(max(1, round(min(pool_est * 0.85, max_visitors))))
    if guide == 'consult':
        ch = obs.get('channel') or {}
        total_slots = max(0, _num(ch.get('permanent_slots'), 0)) + max(0, _num(ch.get('temp_slots'), 0))
        if total_slots > 0:
            fit_share = _purpose_shares(obs, audience).get('fit', 0.33)
            extra_for_consult = max(2.0, total_slots * 0.30)
            max_entries_from_slots = extra_for_consult / max(0.08, fit_share)
            desired = int(min(desired, max(1, round(max_entries_from_slots))))
    cap = min(wallet, max(0, bid * max(1, desired)))
    if cap <= 0:
        return 0, 0, 0.0
    return int(bid), int(cap), float(max(1, desired))


def _next_due_estimate(day, st):
    if _STATE is None:
        return 0.0
    sched = max(0, _num(_STATE['due_schedule'].get(day + 1), 0))
    scale = _flt(_STATE.get('due_scale'), 1.0)
    if sched > 0:
        return sched * scale
    vals = []
    for d in (st.get('days') or [])[-4:]:
        vals.append(max(0, _num(d.get('orders'), 0)))
    if vals:
        return (sum(vals) / float(len(vals))) * 0.90
    return 0.0


def _choose_agency(obs, day, st, seg, guide, expected_paid, reserve_pct):
    ch = obs.get('channel') or {}
    ta = ch.get('tomorrow_agency') or {}
    pool = max(0, _num(ta.get('pool_slots'), 0))
    min_yuan = max(0, _num(ta.get('min_yuan_per_slot'), 0))
    if pool <= 0:
        return 0, 0
    perm = max(0, _num(ch.get('permanent_slots'), 0))
    scale = _flt(_STATE.get('due_scale'), 1.0) if _STATE else 1.0
    first_next = _num(_STATE['due_first'].get(day + 1), 0) * scale if _STATE else 0
    if first_next <= 0 and day + 1 <= 9:
        first_next = max(0, _num(ch.get('aftercare_due'), 0)) * 0.72 * scale
    rate = _exchange_rate(st)
    exp_ex = first_next * rate * 1.18
    chk_avg = _recent_average_receipt(st, 'checkout_slots', 3)
    if chk_avg <= 0:
        chk_avg = max(0.5, _recent_average_receipt(st, 'store_entries', 3) * 0.10)
    fit_share = _purpose_shares(obs, seg).get('fit', 0.33)
    consult_factor = 0.72 if guide == 'consult' else 0.30
    exp_consult = max(0.0, expected_paid) * fit_share * consult_factor
    workload = exp_ex + exp_consult + chk_avg
    unused = []
    if _STATE:
        for d in reversed(sorted(_STATE['records'].keys())):
            rc = _STATE['records'][d].get('receipt') or {}
            ss = rc.get('service_slots') or {}
            if ss:
                unused.append(max(0, _num(ss.get('unused_slots'), 0)))
                if len(unused) >= 3:
                    break
    if unused:
        avg_unused = sum(unused) / float(len(unused))
        if avg_unused > 1.5:
            workload = max(0.0, workload - avg_unused * 0.8)
    recent_perm = _recent_average_receipt(st, 'permanent_slots', 3)
    perm_eff = max(0.0, 0.55 * perm + 0.45 * (recent_perm if recent_perm > 0 else perm))
    shortfall = int(math.ceil(max(0.0, workload - perm_eff * 0.88)))
    if shortfall <= 0:
        return 0, 0
    if exp_ex > max(1.0, 0.55 * max(1, perm_eff)):
        value_slot = 16.0
    elif exp_ex > 0.5 or (guide == 'consult' and exp_consult > max(1.0, 0.5 * max(1, perm_eff))):
        value_slot = 8.0
    else:
        value_slot = 3.0
    bid = max(1, min_yuan + 1)
    prev_act = (_STATE.get('last_action') or {}) if _STATE else {}
    prev_req = max(0, _num(prev_act.get('agency_slots'), 0))
    prev_bid = max(0, _num(prev_act.get('agency_bid_yuan'), 0))
    aa = (obs.get('recent') or {}).get('agency_award') or {}
    if prev_req > 0 and isinstance(aa, dict) and aa:
        own = max(0, _num(aa.get('own'), 0))
        req = max(0, _num(aa.get('requested'), prev_req))
        if own < req:
            bid = max(bid, prev_bid + max(1, int(math.ceil(prev_bid * 0.25))))
        elif own >= req and prev_bid > min_yuan:
            bid = max(min_yuan + 1, prev_bid - max(1, int(math.floor(prev_bid * 0.12))))
    if min_yuan > value_slot:
        return 0, 0
    bid = min(bid, int(value_slot))
    if bid <= min_yuan:
        return 0, 0
    req = min(pool, max(1, shortfall))
    return int(req), int(bid)


def _choose_restock(obs, day, st, inv, audience, shoe, page, guide, coupon):
    if day >= 42:
        return None
    supply = obs.get('supply') or {}
    rem_gross = inv['rem_gross']
    wmap = {s: _size_weights(obs, s, st) for s in SHOES}
    nc = inv['net_consume']
    best = None
    for s in SHOES:
        ratio = inv['ratio'].get(s, 1.0)
        if ratio > 1.25:
            continue
        p_sell = _clamp(0.82 / max(0.5, ratio), 0.06, 0.92)
        C = _standard_cost(obs, s)
        sv = inv['salvage'].get(s, 0.7 * C)
        margin = 0.95 * max(0.0, PRICES[s] - coupon) - C - 8.5
        pair_val = p_sell * margin - (1.0 - p_sell) * max(0.0, C - sv) - 6.5
        if pair_val <= 1.0:
            continue
        sup_map = _size_map(supply.get(s) or {})
        cur_map = _size_map(((obs.get('stock') or {}).get(s) or {}))
        cm = (((obs.get('season') or {}).get('committed_regular') or {}).get(s) or {})
        committed_map = _size_map(cm)
        remain_batches = _remaining_batches(day)
        fut_map = {z: committed_map.get(z, 0) * remain_batches / 5.0 for z in SIZES}
        pend_map = {z: _pending_total(day, s, z) for z in SIZES}
        rem_gross_s = max(0.05, rem_gross.get(s, 0.0))
        net_need_s = max(0.05, inv['net_demand'].get(s, 0.0))
        W = wmap[s]
        for z in SIZES:
            wt = W.get(z, 0.125)
            gross_need = rem_gross_s * wt
            net_need = net_need_s * wt
            have = max(0, cur_map.get(z, 0)) + fut_map.get(z, 0.0) + pend_map.get(z, 0)
            short = net_need - have
            cur_z = max(0, cur_map.get(z, 0))
            near_need = max(0.3, inv['daily_by_shoe'].get(s, 1.0) * wt * nc.get(s, 0.8) * 6.0)
            if cur_z <= 0.01 and have < near_need * 1.5:
                short = max(short, max(1.0, near_need - have))
            if short <= 0.25:
                continue
            avail = max(0, sup_map.get(z, 0))
            if avail <= 0:
                continue
            want = int(math.ceil(short))
            if ratio > 1.5:
                cap_pairs = 2
            elif ratio > 1.2:
                cap_pairs = 3
            else:
                cap_pairs = 8
            if day >= 40:
                cap_pairs = min(cap_pairs, 2)
            elif day >= 36:
                cap_pairs = min(cap_pairs, 4)
            want = max(1, min(want, avail, cap_pairs))
            score = want * pair_val * (1.0 + min(2.0, short / max(0.7, gross_need + 0.1)))
            cand = (score, s, z, want)
            if best is None or cand[0] > best[0]:
                best = cand
    if best is None:
        return None
    return {'shoe': best[1], 'size': int(best[2]), 'pairs': int(best[3])}


def _remember_action(day, obs, action):
    if _STATE is None:
        return
    rec = _STATE['records'].setdefault(day, {})
    rec['obs'] = obs
    rec['action'] = action
    _STATE['last_action'] = action


def decide(observation):
    global _STATE
    obs = copy.deepcopy(observation) if isinstance(observation, dict) else {}
    day = max(1, _num(obs.get('day'), 1))
    if day > 42:
        return {}
    if _STATE is None or day < _num(_STATE.get('last_day'), 0) or day == 1:
        _STATE = _new_state()
    _clean_pending(day)
    _attach_previous(day, obs)
    _update_due_and_scale(day, obs)
    _STATE['current_obs'] = obs
    _STATE['last_day'] = day

    st = _stats()
    inv = _inventory_info(obs, day, st)
    audience, shoe, page, ev, conv = _choose_main_combo(obs, day, st, inv)

    # preliminary paid traffic estimate for capacity/guide choice
    prev_act = _STATE.get('last_action') or {}
    lm = (obs.get('discovery') or {}).get('last_market') or {}
    prelim_paid = 0.0
    if prev_act.get('audience') == audience and _num(prev_act.get('visit_bid_yuan'), 0) > 0:
        prelim_paid = max(0.0, _flt((lm.get('brand') or {}).get(audience), 0.0))
    elif prev_act.get('audience') == audience:
        prelim_paid = 0.0
    else:
        prelim_paid = 8.0

    reserve_pct = _choose_reserve_pct(obs, st)
    guide = _choose_guide(obs, day, st, inv, audience, page, reserve_pct, prelim_paid)
    coupon = _choose_coupon(obs, day, st, inv, shoe, audience, page)
    # recompute value using selected coupon and guide
    cost_eff = inv['cost_eff'].get(shoe)
    selected_ev = _expected_value(obs, day, shoe, PRICES[shoe] - coupon, audience, page, guide, st, cost_eff=cost_eff)
    visit_bid, visit_cap, expected_paid = _choose_visit(obs, day, st, inv, audience, shoe, page, guide, coupon, selected_ev)
    if expected_paid <= 0:
        expected_paid = 0.0
    guide = _choose_guide(obs, day, st, inv, audience, page, reserve_pct, expected_paid)
    if guide == 'consult':
        selected_ev = _expected_value(obs, day, shoe, PRICES[shoe] - coupon, audience, page, guide, st, cost_eff=cost_eff)
        # guide does not change paid bid materially; keep it for traffic scope
    agency_slots, agency_bid = _choose_agency(obs, day, st, audience, guide, expected_paid, reserve_pct)
    restock = _choose_restock(obs, day, st, inv, audience, shoe, page, guide, coupon)

    action = {
        'audience': audience,
        'shoe': shoe,
        'page': page,
        'guide': guide,
        'coupon_yuan': int(_clamp(coupon, 0, 299)),
        'service': 'exchange',
        'exchange_reserve_pct': int(_clamp(reserve_pct, 0, 100)),
        'research': False,
        'agency_slots': int(max(0, agency_slots)),
        'agency_bid_yuan': int(max(0, agency_bid)),
        'visit_bid_yuan': int(max(0, visit_bid)),
        'visit_cap_yuan': int(max(0, visit_cap)),
    }
    if restock is not None and int(restock.get('pairs', 0)) > 0:
        action['restock'] = {
            'shoe': restock['shoe'],
            'size': int(_clamp(int(restock['size']), 36, 43)),
            'pairs': int(max(1, restock['pairs'])),
        }
        _add_pending(day + 3, action['restock']['shoe'], action['restock']['size'], action['restock']['pairs'])

    # final sanitize and validation guard
    action['coupon_yuan'] = int(_clamp(int(action.get('coupon_yuan', 0)), 0, 299))
    action['exchange_reserve_pct'] = int(_clamp(int(action.get('exchange_reserve_pct', 0)), 0, 100))
    for k in ('agency_slots', 'agency_bid_yuan', 'visit_bid_yuan', 'visit_cap_yuan'):
        action[k] = int(max(0, action.get(k, 0)))
    _remember_action(day, obs, action)
    return action
