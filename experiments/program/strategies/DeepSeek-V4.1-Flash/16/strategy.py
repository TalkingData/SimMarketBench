import math
from collections import defaultdict

HOURS_PER_WEEK = 960
MAX_SHIFTS = 80
SHIFT_CAP = 20
SHIFT_COST_FEN = 6000
VISIT_COST_FEN = 8000
SETUP_COST_FEN = 20000
SUPPORT_COST_FEN = 10000
DISTRICTS = [f'D{i:02d}' for i in range(1, 19)]
_DMAP = {f'D{i:02d}': (i - 1) // 6 for i in range(1, 19)}

_STATE = {}

def _reset_state():
    _STATE.clear()
    _STATE.update({'round': 0, 'last_offers': {}, 'attempts': {}, 'null_bonus': 0, 'req_extra': 0})

_reset_state()

def decide(obs):
    try:
        return _decide(obs)
    except Exception:
        return {}

def _i(x, default=0):
    try:
        if isinstance(x, bool):
            return default
        return int(x)
    except Exception:
        return default

def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v

def _di(district):
    return _DMAP.get(district, 0)

def _band_mid(band):
    if not isinstance(band, list) or len(band) < 2:
        return 0
    lo = max(0, _i(band[0]))
    hi = max(0, _i(band[1]))
    return (lo + hi) // 2

def _cross_fee(dist_hours, staffing):
    total = 0
    for i in range(3):
        total += max(0, dist_hours[i] - staffing[i])
    return total * 2000

def _is_joined(m):
    return bool(m.get('joined')) or m.get('status') in ('active', 'onboarding', 'dormant')

def _learn(obs, rnd):
    if rnd <= 1:
        return
    mmap = {}
    for m in obs.get('merchants') or []:
        mid = _i(m.get('id'))
        if mid > 0:
            mmap[mid] = m
    null_att = 0
    null_ok = 0
    req_att = 0
    req_ok = 0
    for mid, rec in (_STATE.get('last_offers') or {}).items():
        if _i(rec.get('week')) != rnd - 1:
            continue
        m = mmap.get(mid)
        if not m:
            continue
        ok = 1 if _is_joined(m) else 0
        if rec.get('had_req'):
            req_att += 1
            req_ok += ok
        else:
            null_att += 1
            null_ok += ok
    if null_att >= 4:
        rate = null_ok / float(null_att)
        if rate < 0.25:
            _STATE['null_bonus'] = min(300, _i(_STATE.get('null_bonus')) + 50)
        elif rate > 0.80:
            _STATE['null_bonus'] = max(0, _i(_STATE.get('null_bonus')) - 25)
    if req_att >= 4:
        rate = req_ok / float(req_att)
        if rate < 0.50:
            _STATE['req_extra'] = min(150, _i(_STATE.get('req_extra')) + 25)
        elif rate > 0.90:
            _STATE['req_extra'] = max(0, _i(_STATE.get('req_extra')) - 25)

def _parse(obs, rnd):
    cells = {}
    cell_tot = {}
    for c in obs.get('cells') or []:
        d = c.get('district')
        sl = c.get('slot')
        if not d or not sl:
            continue
        tot = {'requests': 0, 'scheduled_stock': 0, 'stockouts': 0, 'rider_misses': 0, 'delivered': 0, 'categories': []}
        for cc in c.get('categories') or []:
            cat = cc.get('category')
            if not cat:
                continue
            rec = {
                'requests': max(0, _i(cc.get('requests'))),
                'scheduled_stock': max(0, _i(cc.get('scheduled_stock'))),
                'stockouts': max(0, _i(cc.get('stockouts'))),
                'rider_misses': max(0, _i(cc.get('rider_misses'))),
                'delivered': max(0, _i(cc.get('delivered'))),
            }
            cells[(d, sl, cat)] = rec
            tot['categories'].append(cat)
            tot['requests'] += rec['requests']
            tot['scheduled_stock'] += rec['scheduled_stock']
            tot['stockouts'] += rec['stockouts']
            tot['rider_misses'] += rec['rider_misses']
            tot['delivered'] += rec['delivered']
        tot['scheduled_riders'] = max(0, _i(c.get('scheduled_riders')))
        tot['rider_capacity'] = max(0, _i(c.get('rider_capacity')))
        cell_tot[(d, sl)] = tot
    merchants = list(obs.get('merchants') or [])
    mmap = {}
    active_supply = defaultdict(int)
    for m in merchants:
        mid = _i(m.get('id'))
        if mid <= 0:
            continue
        mmap[mid] = m
        st = m.get('status')
        key = (m.get('district'), m.get('slot'), m.get('category'))
        cap = max(0, _i(m.get('weekly_capacity')))
        if m.get('joined') and st == 'active':
            active_supply[key] += cap
        elif m.get('joined') and st == 'onboarding' and _i(m.get('activation_week')) <= rnd:
            active_supply[key] += cap
    remaining = {}
    for key, rec in cells.items():
        gap = max(rec['stockouts'], rec['requests'] - rec['scheduled_stock'] - active_supply.get(key, 0))
        gap = max(0, gap)
        if rec['requests'] > 0:
            gap = min(gap, rec['requests'])
        remaining[key] = float(gap)
    return cells, cell_tot, merchants, mmap, active_supply, remaining

def _make_dispatch(cell_tot, active_supply, shifts_avail):
    shifts_avail = _clamp(shifts_avail, 0, MAX_SHIFTS)
    items = []
    for (d, sl), tot in cell_tot.items():
        req = tot['requests']
        if req <= 0:
            continue
        active = 0
        for cat in tot['categories']:
            active += active_supply.get((d, sl, cat), 0)
        potential = min(req, tot['scheduled_stock'] + active)
        riders = tot['scheduled_riders']
        need = max(0, potential - riders)
        prev_cap = tot['rider_capacity']
        if riders <= prev_cap:
            need = max(need, tot['rider_misses'])
        else:
            need = max(need, max(0, tot['rider_misses'] - (riders - prev_cap)))
        need = min(need, req)
        eff = need * 0.75
        if eff > 12:
            items.append([eff, d, sl])
    plan = defaultdict(int)
    used = 0
    while used < shifts_avail:
        best = None
        for it in items:
            if best is None or it[0] > best[0]:
                best = it
        if best is None or best[0] <= 12:
            break
        plan[(best[1], best[2])] += 1
        best[0] -= 20
        used += 1
    return plan

def _decide(obs):
    rnd = _i(obs.get('round'), 1)
    if rnd <= 1 or not _STATE:
        _reset_state()
    else:
        _learn(obs, rnd)
    _STATE['round'] = rnd
    available = max(0, _i(obs.get('available_cash_fen')))
    buffer = min(1000, available // 100)
    budget = max(0, available - buffer)
    field_hours = max(0, _i(obs.get('field_hours'), HOURS_PER_WEEK))
    shifts_avail = _clamp(_i(obs.get('dispatch_shifts'), MAX_SHIFTS), 0, MAX_SHIFTS)
    staffing = list(obs.get('staffing') or [320, 320, 320])
    while len(staffing) < 3:
        staffing.append(0)
    staffing = [max(0, _i(x)) for x in staffing[:3]]

    cells, cell_tot, merchants, mmap, active_supply, remaining = _parse(obs, rnd)
    dist_hours = [0, 0, 0]
    used_hours = 0
    support_ids = set()
    support_list = []
    service_list = []
    recruit_list = []
    recruit_ids = set()

    plan = _make_dispatch(cell_tot, active_supply, shifts_avail)
    dispatch_entries = []
    shift_total = 0
    for (d, sl), n in plan.items():
        n = _i(n)
        if n > 0:
            dispatch_entries.append({'district': d, 'slot': sl, 'shifts': n})
            shift_total += n
    shift_cost = shift_total * SHIFT_COST_FEN
    if shift_cost > budget:
        dispatch_entries = []
        shift_cost = 0
    budget -= shift_cost

    prospect_visit_hours = 0
    for m in merchants:
        if not m.get('joined') and m.get('status') in ('prospect', 'expired'):
            prospect_visit_hours += max(1, _i(m.get('visit_hours'), 1))
    frac = min(0.55, 0.25 + 0.02 * max(0, rnd - 1))
    if prospect_visit_hours < field_hours * 0.5:
        frac = min(0.65, frac + 0.15)
    support_hour_cap = int(field_hours * frac)
    support_hours_used = 0

    support_candidates = []
    sup_weeks = min(8, max(1, 13 - rnd))
    for m in merchants:
        st = m.get('status')
        if st not in ('active', 'onboarding', 'dormant'):
            continue
        mid = _i(m.get('id'))
        if mid <= 0 or mid in support_ids:
            continue
        cap = max(0, _i(m.get('weekly_capacity')))
        key = (m.get('district'), m.get('slot'), m.get('category'))
        gap = remaining.get(key, 0.0)
        rival = _band_mid(m.get('rival_orders_band'))
        ext = min(int(cap * 0.4), int(rival * 0.15))
        svc = m.get('service_request')
        kind = svc if svc in ('assortment', 'picking') else None
        lsw = _i(m.get('last_support_week'), 0)
        if st in ('active', 'onboarding') and lsw >= rnd - 1 and kind is None:
            continue
        h = max(1, _i(m.get('support_hours'), 1))
        reduce_pool = 0.0
        if st == 'onboarding' and _i(m.get('activation_week')) <= rnd:
            st = 'active'
        if st == 'dormant':
            add_cap = min(cap, gap)
            if add_cap <= 0:
                add_cap = ext
            if add_cap <= 0 and kind is None:
                continue
            value = add_cap * 2 * sup_weeks * 100
            if kind:
                value += 15000
            reduce_pool = float(add_cap)
        elif st == 'onboarding':
            add_cap = min(cap, gap)
            if add_cap <= 0:
                add_cap = ext
            if add_cap <= 0 and kind is None:
                continue
            value = add_cap * 2 * sup_weeks * 100
            if kind:
                value += 15000
            reduce_pool = float(add_cap)
        else:
            add_cap = min(max(0, cap // 4), gap)
            add_cap = min(cap, add_cap + min(max(0, cap // 5), ext))
            value = add_cap * sup_weeks * 100
            if lsw == 0 or lsw <= rnd - 3:
                own = max(0, _i(m.get('last_own_profit_fen')))
                ret = min(30000, own // 2)
                if _i(m.get('consecutive_weeks')) >= 2 or _i(m.get('contract_until')) > 0:
                    value += ret
            if kind:
                value += 15000
        net = value - SUPPORT_COST_FEN
        if net <= 0:
            continue
        score = net / float(h)
        support_candidates.append((score, net, mid, kind, h, key, reduce_pool, st))

    support_candidates.sort(key=lambda x: (-x[0], -x[1], x[4]))
    for score, net, mid, kind, h, key, reduce_pool, st in support_candidates:
        if used_hours + h > field_hours:
            continue
        if support_hours_used + h > support_hour_cap:
            continue
        m = mmap.get(mid)
        if m is None:
            continue
        di = _di(m.get('district'))
        before = _cross_fee(dist_hours, staffing)
        dist_hours[di] += h
        after = _cross_fee(dist_hours, staffing)
        extra = after - before
        cost = SUPPORT_COST_FEN + extra
        if cost > budget:
            dist_hours[di] -= h
            continue
        if kind:
            service_list.append({'merchant': mid, 'kind': kind})
        else:
            support_list.append(mid)
        support_ids.add(mid)
        support_hours_used += h
        used_hours += h
        budget -= cost
        if reduce_pool > 0:
            remaining[key] = max(0.0, remaining.get(key, 0.0) - reduce_pool)

    # recruitment and same-week support are appended below

    # ---------------- recruitment ----------------
    attempts = _STATE.setdefault('attempts', {})
    prod_weeks = max(0, 12 - rnd)
    subsidy_weeks = 2 if rnd <= 10 else (1 if rnd == 11 else 0)
    candidates = []
    for m in merchants:
        mid = _i(m.get('id'))
        if mid <= 0 or mid in recruit_ids:
            continue
        st = m.get('status')
        if _is_joined(m) or st in ('active', 'onboarding', 'dormant'):
            continue
        if st not in ('prospect', 'expired'):
            continue
        cap = max(0, _i(m.get('weekly_capacity')))
        d = m.get('district'); sl = m.get('slot'); cat = m.get('category')
        if cap <= 0 or not d or not sl or not cat or d not in _DMAP:
            continue
        rival_band = m.get('rival_orders_band'); res_band = m.get('reserved_band')
        rival = _band_mid(rival_band) if rival_band is not None else 0
        reserved = _band_mid(res_band) if res_band is not None else 0
        avail_cap = max(1, cap - reserved) if res_band is not None else cap
        key = (d, sl, cat)
        crec = cells.get(key, {})
        lastord = max(0, _i(m.get('last_orders')))
        cat_req = max(0, _i(crec.get('requests')))
        if rival > 0:
            demand_est = max(rival, lastord)
        elif lastord > 0:
            demand_est = lastord
        else:
            demand_est = max(remaining.get(key, 0.0), cat_req * 0.15)
        potential = min(float(cap), float(avail_cap), max(1.0, float(demand_est)))
        if potential <= 0 or prod_weeks <= 0:
            continue
        prior = max(0, _i(attempts.get(mid, 0)))
        rb = m.get('requested_bonus_yuan'); per = 1
        if rb is not None:
            bonus = max(0, _i(rb))
            bonus += max(10, bonus // 10) + 20 * min(prior, 5)
        else:
            if rival >= max(10, int(cap * 0.6)) or (res_band is None and cap >= 30):
                bonus = 20
            else:
                bonus = 0
            if prior > 0:
                bonus += 50 * min(prior, 5)
        bonus = min(bonus, 2000)
        fixed_cost = VISIT_COST_FEN + SETUP_COST_FEN + bonus * 100
        expected_subsidy = int(potential * min(2, prod_weeks) * per * 100)
        gross = int(potential * prod_weeks * 500)
        value = gross - expected_subsidy - fixed_cost
        margin = max(0, _i(m.get('unit_margin_fen')))
        if margin <= 0:
            value = int(value * 0.75)
        if rb is None and prior > 0:
            value = int(value * max(0.35, 1.0 - 0.12 * prior))
        if value <= 0:
            continue
        reserve = fixed_cost + per * cap * 100 * subsidy_weeks
        h = max(1, _i(m.get('visit_hours'), 1))
        candidates.append((value / float(h), value, mid, h, bonus, per, reserve))
    candidates.sort(key=lambda x: (-x[0], -x[1], x[2]))
    cross_hours_used = 0
    for score, value, mid, h, bonus, per, reserve in candidates:
        if used_hours + h > field_hours or mid in recruit_ids:
            continue
        m = mmap.get(mid)
        if m is None:
            continue
        di = _di(m.get('district'))
        prev_over = max(0, dist_hours[di] - staffing[di])
        new_over = max(0, dist_hours[di] + h - staffing[di])
        extra_h = max(0, new_over - prev_over)
        if cross_hours_used + extra_h > 160:
            continue
        cross_cost = extra_h * 2000
        total_cost = reserve + cross_cost
        if total_cost > budget or value <= cross_cost:
            continue
        recruit_list.append({'merchant': int(mid), 'bonus_yuan': int(bonus), 'per_order_yuan': int(per)})
        recruit_ids.add(mid); used_hours += h; dist_hours[di] += h
        budget -= total_cost; cross_hours_used += extra_h
        attempts[mid] = max(0, _i(attempts.get(mid, 0))) + 1

    paired_services = {}
    if rnd <= 11:
        for rec in list(recruit_list):
            mid = _i(rec.get('merchant')); m = mmap.get(mid)
            if m is None or mid in support_ids:
                continue
            svc = m.get('service_request')
            if svc not in ('assortment', 'picking'):
                continue
            hs = max(1, _i(m.get('support_hours'), 1))
            if used_hours + hs > field_hours:
                continue
            di = _di(m.get('district'))
            prev_over = max(0, dist_hours[di] - staffing[di])
            new_over = max(0, dist_hours[di] + hs - staffing[di])
            extra_h = max(0, new_over - prev_over)
            if cross_hours_used + extra_h > 160:
                continue
            total_cost = SUPPORT_COST_FEN + extra_h * 2000
            if total_cost > budget:
                continue
            entry = {'merchant': int(mid), 'kind': svc}
            service_list.append(entry); paired_services[mid] = entry
            support_ids.add(mid); used_hours += hs; dist_hours[di] += hs
            budget -= total_cost; cross_hours_used += extra_h

    def recruit_reserve(rec):
        mm = mmap.get(_i(rec.get('merchant')))
        ccap = max(0, _i(mm.get('weekly_capacity'))) if mm else 0
        return (VISIT_COST_FEN + SETUP_COST_FEN + _i(rec.get('bonus_yuan')) * 100 +
                _i(rec.get('per_order_yuan')) * ccap * 100 * subsidy_weeks)
    def total_action_cost():
        c = sum(_i(x.get('shifts')) for x in dispatch_entries) * SHIFT_COST_FEN
        c += (len(support_list) + len(service_list)) * SUPPORT_COST_FEN
        c += sum(recruit_reserve(x) for x in recruit_list)
        c += _cross_fee(dist_hours, staffing)
        return c
    while recruit_list and total_action_cost() > available:
        rec = recruit_list.pop(); mid = _i(rec.get('merchant'))
        if mid in paired_services:
            try: service_list.remove(paired_services.pop(mid))
            except Exception: pass
            support_ids.discard(mid)
    while service_list and total_action_cost() > available:
        entry = service_list.pop(); support_ids.discard(_i(entry.get('merchant')))
    while support_list and total_action_cost() > available:
        support_list.pop()
    while dispatch_entries and total_action_cost() > available:
        d = dispatch_entries[-1]; d['shifts'] = _i(d.get('shifts')) - 1
        if d['shifts'] <= 0: dispatch_entries.pop()

    offers = {}
    for rec in recruit_list:
        mid = _i(rec.get('merchant')); m = mmap.get(mid)
        if m is not None:
            offers[mid] = {'week': rnd, 'had_req': m.get('requested_bonus_yuan') is not None}
    _STATE['last_offers'] = offers

    action = {}
    if recruit_list: action['recruit'] = recruit_list
    if support_list: action['support'] = support_list
    if service_list: action['service'] = service_list
    if dispatch_entries: action['dispatch'] = dispatch_entries
    return action
