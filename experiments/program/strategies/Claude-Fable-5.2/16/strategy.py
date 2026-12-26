import math

_STATE = {}

def _reset():
    _STATE.clear()
    _STATE['round'] = 0
    _STATE['demand'] = {}
    _STATE['last_invites'] = {}
    _STATE['fail_count'] = {}
    _STATE['asked_attempts'] = 0
    _STATE['asked_success'] = 0
    _STATE['null_attempts'] = 0
    _STATE['null_success'] = 0
    _STATE['prev_offer'] = {}

def _num(v, default=0.0):
    if v is None or isinstance(v, bool):
        return default
    try:
        return float(v)
    except Exception:
        return default

def _int(v, default=0):
    if v is None or isinstance(v, bool):
        return default
    try:
        return int(v)
    except Exception:
        return default

def _band_info(m):
    commit_vals = []
    demand_vals = []
    for name in ('rival_orders_band', 'reserved_band'):
        b = m.get(name)
        if isinstance(b, list) and len(b) >= 2:
            lo = _num(b[0])
            hi = _num(b[1])
            if lo > hi:
                lo, hi = hi, lo
            commit_vals.append(hi)
            demand_vals.append((lo + hi) / 2.0)
    if not commit_vals:
        return 0.0, 0.0
    return max(commit_vals), max(demand_vals)

def _zone_index(d):
    s = str(d)
    if len(s) >= 2 and s[1:].isdigit():
        n = int(s[1:])
        if n <= 6:
            return 0
        if n <= 12:
            return 1
        return 2
    return 0

def _update_outcomes(obs, by_id):
    last = _STATE.get('last_invites') or {}
    for mid, info in last.items():
        m = by_id.get(mid)
        signed = bool(m and m.get('joined'))
        if info.get('kind') == 'asked':
            _STATE['asked_attempts'] = _STATE.get('asked_attempts', 0) + 1
            if signed:
                _STATE['asked_success'] = _STATE.get('asked_success', 0) + 1
        else:
            _STATE['null_attempts'] = _STATE.get('null_attempts', 0) + 1
            if signed:
                _STATE['null_success'] = _STATE.get('null_success', 0) + 1
        if signed:
            _STATE['fail_count'].pop(mid, None)
        else:
            _STATE['fail_count'][mid] = _STATE['fail_count'].get(mid, 0) + 1
    _STATE['last_invites'] = {}

def _asked_prob():
    a = _STATE.get('asked_attempts', 0)
    if a >= 20:
        rate = _STATE.get('asked_success', 0) / float(a)
        return max(0.25, min(0.95, rate))
    return 0.9

def _bonus_mult():
    a = _STATE.get('asked_attempts', 0)
    if a >= 20:
        rate = _STATE.get('asked_success', 0) / float(a)
        if rate < 0.4:
            return 1.5
        if rate < 0.65:
            return 1.25
        if rate < 0.85:
            return 1.1
    return 1.0

def _null_prob():
    a = _STATE.get('null_attempts', 0)
    s = _STATE.get('null_success', 0)
    if a == 0:
        return 0.15
    p = (float(s) + 0.4) / (float(a) + 4.0)
    return max(0.05, min(0.75, p))


def _forecast(obs, by_id):
    dmap = _STATE.setdefault('demand', {})
    cells = obs.get('cells') or []
    for c in cells:
        dist = c.get('district')
        slot = c.get('slot')
        for cat in (c.get('categories') or []):
            name = cat.get('category')
            key = (dist, slot, name)
            req = _num(cat.get('requests'))
            deliv = _num(cat.get('delivered'))
            so = _num(cat.get('stockouts'))
            rm = _num(cat.get('rider_misses'))
            stock = _num(cat.get('scheduled_stock'))
            old = dmap.get(key)
            if old is None:
                old = req
            else:
                old = 0.5 * old + 0.5 * req
            dmap[key] = max(req, old, deliv + so + rm)
    return dmap

def _cell_map(obs):
    out = {}
    for c in (obs.get('cells') or []):
        out[(c.get('district'), c.get('slot'))] = c
    return out

def _gap_for_cell(c):
    tot_dem = 0.0
    tot_stock = 0.0
    tot_deliv = 0.0
    for cat in (c.get('categories') or []):
        tot_dem += _num(cat.get('requests'))
        tot_stock += _num(cat.get('scheduled_stock'))
        tot_deliv += _num(cat.get('delivered'))
    return max(0.0, tot_dem - tot_stock), max(0.0, tot_dem - tot_deliv)

def _supply_headroom(obs, by_id):
    hm = {}
    for c in (obs.get('cells') or []):
        cap = _num(c.get('rider_capacity'))
        sched = _num(c.get('scheduled_riders'))
        for cat in (c.get('categories') or []):
            key = (c.get('district'), c.get('slot'), cat.get('category'))
            req = _num(cat.get('requests'))
            stock = _num(cat.get('scheduled_stock'))
            base = max(0.0, max(req, stock) - sched)
            hm[key] = base
    return hm

def _estimate_units(m, obs, dmap, cellmap):
    dist = m.get('district')
    slot = m.get('slot')
    cat = m.get('category')
    cap = _num(m.get('weekly_capacity'))
    key = (dist, slot, cat)
    dem = dmap.get(key)
    if dem is None:
        c = cellmap.get((dist, slot))
        dem = 0.0
        if c:
            for cc in (c.get('categories') or []):
                if cc.get('category') == cat:
                    dem = _num(cc.get('requests'))
                    break
    _, band_dem = _band_info(m)
    if band_dem > 0:
        dem = max(dem, band_dem)
    last = _num(m.get('last_listed_units'))
    if last > 0:
        dem = max(dem, last)
    return max(0.0, min(cap, dem))

def _activation_prob(m):
    st = m.get('status')
    if st == 'active' or st == 'dormant':
        return 1.0
    if st == 'onboarding':
        return 1.0
    return 0.75

def _support_worth(m, obs, dmap, cellmap, week):
    st = m.get('status')
    if st == 'expired':
        return False, 0.0
    if m.get('joined') and st == 'active':
        if _int(m.get('last_support_week')) == week:
            return False, 0.0
        units = _estimate_units(m, obs, dmap, cellmap)
        margin = _num(m.get('unit_margin_fen'))
        if units * margin > 15000 and units > 0:
            return True, units * margin
        return False, 0.0
    if st == 'dormant':
        units = _estimate_units(m, obs, dmap, cellmap)
        margin = _num(m.get('unit_margin_fen'))
        if units * margin > 8000:
            return True, units * margin
        return False, 0.0
    return False, 0.0


def _reserve_weeks(week):
    if week <= 10:
        return 2
    if week == 11:
        return 1
    return 0

def _offer_reserve_fen(m, per_order, week):
    rw = _reserve_weeks(week)
    if rw <= 0:
        return 0
    return int(per_order) * _int(m.get('weekly_capacity')) * rw * 100

def _recruit_max_cost(m, bonus, per_order, week):
    return 8000 + 20000 + int(bonus) * 100 + _offer_reserve_fen(m, per_order, week)

def _planned_zone_hours(action, by_id):
    zones = [0, 0, 0]
    recruited = set(req.get('merchant') for req in action.get('recruit', []))
    for req in action.get('recruit', []):
        m = by_id.get(_int(req.get('merchant')))
        if not m or m.get('joined'):
            continue
        zones[_zone_index(m.get('district'))] += _int(m.get('visit_hours'))
    for mid in action.get('support', []):
        m = by_id.get(_int(mid))
        if not m:
            continue
        if (not m.get('joined')) and (_int(mid) not in recruited):
            continue
        zones[_zone_index(m.get('district'))] += _int(m.get('support_hours'))
    for svc in action.get('service', []):
        mid = _int(svc.get('merchant'))
        m = by_id.get(mid)
        if not m:
            continue
        if (not m.get('joined')) and (mid not in recruited):
            continue
        zones[_zone_index(m.get('district'))] += _int(m.get('support_hours'))
    return zones

def _max_action_cost(obs, action, by_id):
    week = _int(obs.get('round'), 1)
    cash = 0
    recruited = set()
    for req in action.get('recruit', []):
        mid = _int(req.get('merchant'))
        if mid in recruited:
            continue
        recruited.add(mid)
        m = by_id.get(mid)
        if not m or m.get('joined'):
            continue
        cash += _recruit_max_cost(m, _int(req.get('bonus_yuan')), _int(req.get('per_order_yuan')), week)
    support_seen = set()
    for mid in action.get('support', []):
        mid = _int(mid)
        if mid in support_seen:
            continue
        support_seen.add(mid)
        m = by_id.get(mid)
        if not m:
            continue
        if (not m.get('joined')) and (mid not in recruited):
            continue
        cash += 10000
    for svc in action.get('service', []):
        mid = _int(svc.get('merchant'))
        if mid in support_seen:
            continue
        support_seen.add(mid)
        m = by_id.get(mid)
        if not m:
            continue
        if (not m.get('joined')) and (mid not in recruited):
            continue
        cash += 10000
    for d in action.get('dispatch', []):
        cash += _int(d.get('shifts')) * 6000
    staffing = action.get('staffing')
    if staffing is not None and week < 12:
        cur = obs.get('staffing') or [0, 0, 0]
        moved = 0
        for i in range(3):
            moved += max(0, _int(staffing[i]) - _int(cur[i]))
        cash += moved * 300
    zones = _planned_zone_hours(action, by_id)
    cur_staff = obs.get('staffing') or [0, 0, 0]
    borrowed = 0
    for i in range(3):
        borrowed += max(0, zones[i] - _int(cur_staff[i]))
    cash += borrowed * 2000
    return cash

def _action_field_hours(action, by_id):
    zones = _planned_zone_hours(action, by_id)
    return sum(zones)

def _cell_profit_value(A, B, C, max_shifts=12):
    best = 500 * (min(A, C) - B)
    kmax = max(0, (int(math.ceil(max(0.0, A - C) / 20.0))) + 1)
    kmax = min(kmax, max_shifts)
    for k in range(1, kmax + 1):
        val = 500 * (min(A, C + 20 * k) - B) - 6000 * k
        if val > best:
            best = val
    return best

def _cell_arrays(obs, dmap, scale=1.0):
    cells = {}
    for c in (obs.get('cells') or []):
        dist = c.get('district')
        slot = c.get('slot')
        C = _num(c.get('scheduled_riders'))
        Rs = {}
        Ss = {}
        for cat in (c.get('categories') or []):
            nm = cat.get('category')
            Rs[nm] = _num(cat.get('requests')) * scale
            Ss[nm] = _num(cat.get('scheduled_stock'))
        B = min(sum(min(Rs[nm], Ss[nm]) for nm in Rs), C)
        cells[(dist, slot)] = {'C': C, 'R': Rs, 'S': Ss, 'B': B}
    return cells

def _add_supply(cell, cat, units, U):
    R = cell['R'].get(cat, 0.0)
    S = cell['S'].get(cat, 0.0)
    before = min(R, S + U.get(cat, 0.0))
    U[cat] = U.get(cat, 0.0) + max(0.0, units)
    after = min(R, S + U.get(cat, 0.0))
    return after - before

def _cell_A(cell, U):
    return sum(min(cell['R'].get(cat, 0.0), cell['S'].get(cat, 0.0) + U.get(cat, 0.0)) for cat in cell['R'])

def _merchant_avail_capacity(m):
    wc = _num(m.get('weekly_capacity'))
    if wc <= 0:
        return 0.0
    b = m.get('reserved_band')
    if isinstance(b, list) and len(b) >= 2:
        upper = max(_num(b[0]), _num(b[1]))
        return max(0.0, min(wc, wc - upper))
    b = m.get('rival_orders_band')
    if isinstance(b, list) and len(b) >= 2:
        upper = max(_num(b[0]), _num(b[1]))
        return max(0.0, min(wc, wc - upper))
    return wc * 0.5

def _demand_scale_for_round(r):
    if r <= 1:
        return 0.95
    if r <= 3:
        return 0.92
    return 0.90


def _remaining_active_weeks(week):
    if week >= 12:
        return 0
    return max(0, 12 - week)

def _band_upper(m):
    upper = 0.0
    for name in ('reserved_band', 'rival_orders_band'):
        b = m.get(name)
        if isinstance(b, list) and len(b) >= 2:
            upper = max(upper, _num(b[0]), _num(b[1]))
    return upper

def _null_bonus_yuan(m, obs):
    ratios = []
    raws = []
    for x in (obs.get('merchants') or []):
        if x.get('joined'):
            continue
        req = x.get('requested_bonus_yuan')
        if req is None:
            continue
        cap = _num(x.get('weekly_capacity'))
        if cap <= 0:
            continue
        raws.append(_num(req))
        ratios.append(_num(req) / cap)
    if not raws:
        return 100
    raws.sort()
    ratios.sort()
    raw_med = raws[len(raws) // 2]
    ratio_med = ratios[len(ratios) // 2]
    cap = _num(m.get('weekly_capacity'))
    est = 0.5 * raw_med + 0.5 * ratio_med * cap
    if est < 50:
        est = 50
    return int(round(est))

def _joined_base_supply(obs, week):
    supply = {}
    per_mid = {}
    for m in (obs.get('merchants') or []):
        mid = _int(m.get('id'))
        if not m.get('joined'):
            continue
        st = m.get('status')
        cap = _num(m.get('weekly_capacity'))
        if cap <= 0:
            continue
        base = 0.0
        if st == 'dormant':
            base = 0.0
        elif st == 'onboarding':
            aw = _int(m.get('activation_week'))
            if aw > 0 and aw > week:
                base = 0.0
            else:
                upper = _band_upper(m)
                cap_eff = max(0.0, cap - upper) if upper > 0 else cap
                b = max(_num(m.get('last_listed_units')), _num(m.get('last_orders')), 0.45 * cap)
                base = max(0.0, min(cap_eff, b))
        elif st == 'active':
            b = max(_num(m.get('last_listed_units')), _num(m.get('last_orders')))
            if b <= 0:
                b = 0.45 * cap
            base = max(0.0, min(cap, b))
        if base > 0:
            key = (m.get('district'), m.get('slot'), m.get('category'))
            supply[key] = supply.get(key, 0.0) + base
            per_mid[mid] = base
    return supply, per_mid

def _dormant_revive_units(m):
    cap = _num(m.get('weekly_capacity'))
    if cap <= 0:
        return 0.0
    upper = _band_upper(m)
    cap_eff = max(0.0, cap - upper) if upper > 0 else cap
    last = _num(m.get('last_listed_units'))
    last_orders = _num(m.get('last_orders'))
    target = max(last, last_orders, 0.55 * cap)
    return max(0.0, min(cap_eff, target))

def _active_support_boost(m, base_units):
    cap = _num(m.get('weekly_capacity'))
    if cap <= 0:
        return 0.0
    upper = _band_upper(m)
    cap_eff = max(0.0, cap - upper) if upper > 0 else cap
    base = min(cap_eff, max(0.0, _num(base_units)))
    if base >= cap_eff - 0.5:
        return 0.0
    req = m.get('service_request')
    frac = 0.20 if req in ('assortment', 'picking') else 0.12
    return max(0.0, min(cap_eff - base, frac * cap_eff))

def _workload_scores(obs, by_id, week, selected_ids, remaining_gap, joined_base_by_mid, selected_support):
    scores = [0.0, 0.0, 0.0]
    for m in (obs.get('merchants') or []):
        mid = _int(m.get('id'))
        if m.get('joined'):
            if mid in selected_support:
                continue
            st = m.get('status')
            h = _num(m.get('support_hours'))
            if h <= 0:
                continue
            if st == 'dormant':
                u = _dormant_revive_units(m)
            elif st in ('active', 'onboarding'):
                req = m.get('service_request')
                if req not in ('assortment', 'picking'):
                    continue
                u = _active_support_boost(m, joined_base_by_mid.get(mid, 0.0))
            else:
                continue
            key = (m.get('district'), m.get('slot'), m.get('category'))
            g = remaining_gap.get(key, 0.0)
            if g <= 0.5 or u <= 0.5:
                continue
            w = min(2.5, max(0.15, min(u, g) / 40.0))
            scores[_zone_index(m.get('district'))] += h * w
            continue
        if mid in selected_ids:
            continue
        st = m.get('status')
        if st not in ('prospect', 'expired'):
            continue
        if week >= 12:
            continue
        cap = _merchant_avail_capacity(m)
        if cap <= 0.5:
            continue
        h = _num(m.get('visit_hours'))
        if h <= 0:
            continue
        key = (m.get('district'), m.get('slot'), m.get('category'))
        g = remaining_gap.get(key, 0.0)
        if g <= 0.5:
            continue
        u = min(cap, g)
        if u <= 0.5:
            continue
        req = m.get('requested_bonus_yuan')
        if req is None:
            p = _null_prob()
        else:
            p = _asked_prob()
        w = min(2.5, max(0.1, (u * p) / 40.0))
        scores[_zone_index(m.get('district'))] += h * w
    return scores

def _allocate_staffing(scores, total=960):
    s = sum(max(0.0, x) for x in scores)
    if s <= 0:
        return None
    raw = [total * max(0.0, x) / s for x in scores]
    floors = [int(math.floor(x)) for x in raw]
    rem = total - sum(floors)
    order = sorted(range(3), key=lambda i: raw[i] - floors[i], reverse=True)
    for i in range(rem):
        floors[order[i % 3]] += 1
    out = []
    for v in floors:
        out.append(max(0, min(total, int(v))))
    d = total - sum(out)
    if d > 0:
        for i in range(3):
            if d <= 0:
                break
            add = min(d, total - out[i])
            out[i] += add
            d -= add
    elif d < 0:
        for i in range(3):
            if d >= 0:
                break
            remv = min(-d, out[i])
            out[i] -= remv
            d += remv
    return out if sum(out) == total else None


def _health_factor(m):
    um = _num(m.get('unit_margin_fen'))
    if um >= 150:
        return 1.0
    if um >= 80:
        return 0.92
    if um >= 40:
        return 0.8
    if um >= 0:
        return 0.55
    if um >= -50:
        return 0.3
    return 0.1

def _recruit_weeks_est(m, week):
    rem = max(0, 12 - week)
    if rem <= 0:
        return 0.0
    h = _health_factor(m)
    base = min(4, rem)
    return base + max(0, rem - 4) * h

def _support_horizon(m, week):
    rem = max(0, 13 - week)
    if rem <= 0:
        return 1.0
    h = _health_factor(m)
    if m.get('status') == 'dormant':
        return 1.0 + max(0, min(rem, 4) - 1) * 0.6 + max(0, rem - 4) * 0.3 * h
    return 1.0 + max(0, min(rem, 4) - 1) * 0.2


def _make_work_cells(obs):
    out = {}
    for c in (obs.get('cells') or []):
        dist = c.get('district')
        slot = c.get('slot')
        R = {}
        S = {}
        for cat in (c.get('categories') or []):
            nm = cat.get('category')
            R[nm] = _num(cat.get('requests'))
            S[nm] = _num(cat.get('scheduled_stock'))
        C = _num(c.get('scheduled_riders'))
        B = min(sum(min(R[nm], S[nm]) for nm in R), C)
        out[(dist, slot)] = {'R': R, 'S': S, 'C': C, 'B': B}
    return out

def _cell_value(w):
    A = sum(min(w['R'][cat], w['S'][cat]) for cat in w['R'])
    return _cell_profit_value(A, w['B'], w['C'], 12)

def _cell_gap(w, cat):
    return max(0.0, w['R'].get(cat, 0.0) - w['S'].get(cat, 0.0))

def _add_units_work(w, cat, u):
    if u <= 0:
        return
    if cat not in w['S']:
        w['S'][cat] = 0.0
    w['S'][cat] += u

def _borrow_increment(zone_hours, staffing, z, vh):
    old_ex = max(0, zone_hours[z] - staffing[z])
    new_ex = max(0, zone_hours[z] + vh - staffing[z])
    return new_ex - old_ex

def _offer_terms(m, obs, week):
    req = m.get('requested_bonus_yuan')
    if req is not None:
        bonus = max(0, _int(req))
        return bonus, 1, _asked_prob()
    bonus = _null_bonus_yuan(m, obs)
    if bonus > 300:
        bonus = 300
    p = _null_prob()
    if _STATE.get('null_attempts', 0) < 30:
        p = max(p, 0.30)
    return int(bonus), 1, p

def _candidate_units(m, w, week):
    cat = m.get('category')
    cap = _num(m.get('weekly_capacity'))
    if cap <= 0:
        return 0.0
    res_b = m.get('reserved_band')
    if isinstance(res_b, list) and len(res_b) >= 2:
        lo = _num(res_b[0])
        hi = _num(res_b[1])
        if lo > hi:
            lo, hi = hi, lo
        committed = 0.5 * (lo + hi)
    else:
        committed = 0.0
    avail = max(0.0, cap - committed)
    gap = _cell_gap(w, cat)
    riv = 0.0
    riv_b = m.get('rival_orders_band')
    if isinstance(riv_b, list) and len(riv_b) >= 2:
        lo = _num(riv_b[0])
        hi = _num(riv_b[1])
        if lo > hi:
            lo, hi = hi, lo
        riv = 0.5 * (lo + hi)
    hist = max(_num(m.get('last_listed_units')), _num(m.get('last_orders')))
    demand_like = max(gap, riv, hist)
    return max(0.0, min(avail, demand_like))


def _clone_cells(cells):
    out = {}
    for k, w in cells.items():
        out[k] = {'R': dict(w['R']), 'S': dict(w['S']), 'C': w['C'], 'B': w['B']}
    return out

def _cell_value_m(w, max_shifts=3):
    A = 0.0
    for cat in w['R']:
        A += min(w['R'][cat], w['S'].get(cat, 0.0))
    C = w['C']
    B = w.get('B', min(A, C))
    if B > A:
        B = A
    return _cell_profit_value(A, B, C, max_shifts)

def _temp_add_delta(w, cat, units):
    before = _cell_value_m(w)
    old = w['S'].get(cat, 0.0)
    w['S'][cat] = old + units
    after = _cell_value_m(w)
    w['S'][cat] = old
    return after - before

def decide(observation):
    obs = observation or {}
    r = _int(obs.get('round'), 1)
    by_id = {}
    for m in (obs.get('merchants') or []):
        by_id[_int(m.get('id'))] = m
    if _STATE.get('round', 0) != r:
        if _STATE.get('round', 0) == 0 or r == 1:
            _reset()
        _STATE['round'] = r
        _update_outcomes(obs, by_id)
    _STATE['round'] = r
    dmap = _forecast(obs, by_id)
    field_hours = _int(obs.get('field_hours'), 0)
    avail_cash = _int(obs.get('available_cash_fen'), 0)
    cur_staff = [_int(x) for x in (obs.get('staffing') or [0, 0, 0])]
    while len(cur_staff) < 3:
        cur_staff.append(0)
    plan_work = {}
    for c in (obs.get('cells') or []):
        dist = c.get('district')
        slot = c.get('slot')
        R = {}
        S = {}
        for cat in (c.get('categories') or []):
            nm = cat.get('category')
            req = max(_num(cat.get('requests')), _num(cat.get('delivered')) + _num(cat.get('stockouts')) + _num(cat.get('rider_misses')), dmap.get((dist, slot, nm), 0.0))
            R[nm] = req
            S[nm] = _num(cat.get('scheduled_stock'))
        C = _num(c.get('scheduled_riders'))
        B = min(sum(min(R[nm], S[nm]) for nm in R), C)
        plan_work[(dist, slot)] = {'R': R, 'S': S, 'C': C, 'B': B}
    joined_base_by_mid = {}
    for m in (obs.get('merchants') or []):
        mid = _int(m.get('id'))
        if not m.get('joined'):
            continue
        st = m.get('status')
        cap = _num(m.get('weekly_capacity'))
        if cap <= 0:
            continue
        cap_eff = cap
        upper = _band_upper(m)
        if upper > 0:
            cap_eff = max(0.0, cap - upper)
        base = 0.0
        if st == 'active':
            base = max(_num(m.get('last_orders')), 0.5 * _num(m.get('last_listed_units')), 0.35 * cap_eff)
            base = max(0.0, min(cap_eff, base))
        elif st == 'onboarding':
            aw = _int(m.get('activation_week'))
            if aw == 0 or aw <= r:
                base = max(_num(m.get('last_orders')), 0.5 * _num(m.get('last_listed_units')), 0.30 * cap_eff)
                base = max(0.0, min(cap_eff, base))
        if base > 0:
            key = (m.get('district'), m.get('slot'), m.get('category'))
            w = plan_work.get((m.get('district'), m.get('slot')))
            if w is not None:
                cat = m.get('category')
                w['S'][cat] = w['S'].get(cat, 0.0) + base
            joined_base_by_mid[mid] = base
    for k, w in plan_work.items():
        A = sum(min(w['R'][c], w['S'].get(c, 0.0)) for c in w['R'])
        w['B'] = min(A, w['C'])
    now_work = _clone_cells(plan_work)
    items = []
    for m in (obs.get('merchants') or []):
        mid = _int(m.get('id'))
        if not m.get('joined'):
            continue
        st = m.get('status')
        key = (m.get('district'), m.get('slot'))
        w = plan_work.get(key)
        if w is None:
            continue
        cat = m.get('category')
        h = _int(m.get('support_hours'))
        if h <= 0:
            continue
        sreq = m.get('service_request')
        units = 0.0
        kind = 'support'
        horizon = 1.0
        if st == 'dormant':
            units = _dormant_revive_units(m)
            horizon = _support_horizon(m, r)
            if sreq in ('assortment', 'picking'):
                kind = 'service'
        elif st == 'active' and sreq in ('assortment', 'picking'):
            base = joined_base_by_mid.get(mid, 0.0)
            units = _active_support_boost(m, base)
            horizon = 1.0
            kind = 'service'
        else:
            continue
        gap = max(0.0, w['R'].get(cat, 0.0) - w['S'].get(cat, 0.0))
        units = min(units, gap)
        if units <= 0.5:
            continue
        delta = _temp_add_delta(w, cat, units)
        if delta <= 0:
            continue
        gross = delta * horizon
        cost = 10000 + 2000 * h
        net = gross - cost
        if net <= 0:
            continue
        items.append({'type': 'support', 'mid': mid, 'hours': h, 'zone': _zone_index(m.get('district')), 'kind': kind, 'net': net, 'units': units, 'horizon': horizon})
    for m in (obs.get('merchants') or []):
        if r >= 12:
            break
        mid = _int(m.get('id'))
        if m.get('joined'):
            continue
        st = m.get('status')
        if st not in ('prospect', 'expired'):
            continue
        if _STATE.get('fail_count', {}).get(mid, 0) >= 4:
            continue
        key = (m.get('district'), m.get('slot'))
        w = plan_work.get(key)
        if w is None:
            continue
        cat = m.get('category')
        h = _int(m.get('visit_hours'))
        if h <= 0:
            continue
        units = _candidate_units(m, w, r)
        if units <= 0.5:
            continue
        bonus, per, p = _offer_terms(m, obs, r)
        if p <= 0:
            continue
        delta = _temp_add_delta(w, cat, units)
        if delta <= 0:
            continue
        eff_weeks = max(0.0, _recruit_weeks_est(m, r) - 0.5)
        rw = _reserve_weeks(r)
        visit_cost = 8000 + 2000 * h
        setup_cost = 20000 + int(bonus) * 100 + per * min(rw, 2) * units * 100
        expected_gross = p * delta * eff_weeks
        expected_net = expected_gross - visit_cost - p * setup_cost
        if expected_net <= 0:
            continue
        items.append({'type': 'recruit', 'mid': mid, 'hours': h, 'zone': _zone_index(m.get('district')), 'net': expected_net, 'units': units, 'p': p, 'bonus': int(bonus), 'per': int(per), 'cap': _num(m.get('weekly_capacity')), 'delta': delta})
    items.sort(key=lambda it: (it.get('net', 0.0) / max(1.0, float(it.get('hours', 1))), it.get('net', 0.0)), reverse=True)
    action = {'recruit': [], 'support': [], 'service': [], 'dispatch': []}
    zone_hours = [0, 0, 0]
    supported = set()
    recruited = set()
    for it in items:
        mid = it.get('mid')
        h = _int(it.get('hours'), 0)
        if h <= 0 or sum(zone_hours) + h > field_hours:
            continue
        m = by_id.get(mid)
        if not m:
            continue
        if it.get('type') == 'support':
            if mid in supported or not m.get('joined'):
                continue
            st = m.get('status')
            key = (m.get('district'), m.get('slot'))
            w = plan_work.get(key)
            if w is None:
                continue
            cat = m.get('category')
            sreq = m.get('service_request')
            if st == 'dormant':
                units = _dormant_revive_units(m)
                horizon = _support_horizon(m, r)
                use_service = sreq in ('assortment', 'picking')
            elif st == 'active' and sreq in ('assortment', 'picking'):
                units = _active_support_boost(m, joined_base_by_mid.get(mid, 0.0))
                horizon = 1.0
                use_service = True
            else:
                continue
            gap = max(0.0, w['R'].get(cat, 0.0) - w['S'].get(cat, 0.0))
            units = min(units, gap)
            if units <= 0.5:
                continue
            delta = _temp_add_delta(w, cat, units)
            net = delta * horizon - (10000 + 2000 * h)
            if net <= 0:
                continue
            entry = None
            if use_service:
                entry = {'merchant': int(mid), 'kind': sreq}
                action['service'].append(entry)
            else:
                action['support'].append(int(mid))
            if _max_action_cost(obs, action, by_id) > avail_cash - 1:
                action['service'].pop() if use_service else action['support'].pop()
                continue
            supported.add(mid)
            zone_hours[it.get('zone', 0)] += h
            w['S'][cat] = w['S'].get(cat, 0.0) + units
            w['B'] = min(sum(min(w['R'][c], w['S'].get(c, 0.0)) for c in w['R']), w['C'])
            nw = now_work.get(key)
            if nw is not None:
                nw['S'][cat] = nw['S'].get(cat, 0.0) + units
                nw['B'] = min(sum(min(nw['R'][c], nw['S'].get(c, 0.0)) for c in nw['R']), nw['C'])
        else:
            if mid in recruited or m.get('joined'):
                continue
            st = m.get('status')
            if st not in ('prospect', 'expired') or r >= 12:
                continue
            key = (m.get('district'), m.get('slot'))
            w = plan_work.get(key)
            if w is None:
                continue
            cat = m.get('category')
            units = _candidate_units(m, w, r)
            if units <= 0.5:
                continue
            bonus, per, p = _offer_terms(m, obs, r)
            if p <= 0:
                continue
            delta = _temp_add_delta(w, cat, units)
            eff_weeks = max(0.0, _recruit_weeks_est(m, r) - 0.5)
            rw = _reserve_weeks(r)
            expected_gross = p * delta * eff_weeks
            expected_cost = 8000 + 2000 * h + p * (20000 + int(bonus) * 100 + per * min(rw, 2) * units * 100)
            if expected_gross - expected_cost <= 0:
                continue
            offer = {'merchant': int(mid), 'bonus_yuan': int(bonus), 'per_order_yuan': int(per)}
            action['recruit'].append(offer)
            if _max_action_cost(obs, action, by_id) > avail_cash - 1:
                action['recruit'].pop()
                continue
            recruited.add(mid)
            zone_hours[it.get('zone', 0)] += h
            add_units = p * units
            w['S'][cat] = w['S'].get(cat, 0.0) + add_units
            w['B'] = min(sum(min(w['R'][c], w['S'].get(c, 0.0)) for c in w['R']), w['C'])
            _STATE.setdefault('last_invites', {})[mid] = {'kind': 'asked' if m.get('requested_bonus_yuan') is not None else 'null'}
    max_shifts = _int(obs.get('dispatch_shifts'), 0)
    cell_rank = []
    for key, w in now_work.items():
        base_val = _cell_value_m(w, 0)
        best_k = 0
        best_gain = 0.0
        for k in range(1, max_shifts + 1):
            gain = _cell_value_m(w, k) - base_val
            if gain > best_gain:
                best_gain = gain
                best_k = k
        if best_k > 0 and best_gain > 0:
            cell_rank.append((best_gain / max(1, best_k), key, best_k))
    cell_rank.sort(reverse=True)
    used_shifts = 0
    dispatch_map = {}
    for _, key, want_k in cell_rank:
        if used_shifts >= max_shifts:
            break
        w = now_work.get(key)
        if w is None:
            continue
        k = min(want_k, max_shifts - used_shifts)
        gains = []
        for kk in range(1, k + 1):
            gain_kk = _cell_value_m(w, kk) - _cell_value_m(w, kk - 1)
            if gain_kk > 0:
                gains.append((gain_kk, kk))
        take = 0
        total_cost = 0
        for gain_kk, kk in gains:
            if gain_kk <= 0:
                continue
            if _max_action_cost(obs, {'recruit': action['recruit'], 'support': action['support'], 'service': action['service'], 'dispatch': [{'district': key[0], 'slot': key[1], 'shifts': take + 1}]}, by_id) > avail_cash - 1:
                break
            take += 1
            total_cost += 6000
        if take <= 0:
            continue
        dispatch_map[key] = take
        used_shifts += take
    for key, k in dispatch_map.items():
        action['dispatch'].append({'district': key[0], 'slot': key[1], 'shifts': int(k)})
    if r < 12:
        remain_cells = {}
        for key, w in plan_work.items():
            nw = now_work.get(key)
            if nw is None:
                continue
            rr = {}
            ss = {}
            for cat, val in w['R'].items():
                rr[cat] = val
                ss[cat] = max(w['S'].get(cat, 0.0), nw['S'].get(cat, 0.0))
            remain_cells[key] = {'R': rr, 'S': ss, 'C': w['C'], 'B': w['B']}
        done_support = set(supported)
        done_recruit = set(recruited)
        gap = {}
        for key, w in remain_cells.items():
            for cat, rv in w['R'].items():
                gap[(key[0], key[1], cat)] = max(0.0, rv - w['S'].get(cat, 0.0))
        selected_ids = set()
        for it in items:
            if it.get('type') == 'recruit' and it.get('mid') in done_recruit:
                selected_ids.add(it.get('mid'))
        scores = _workload_scores(obs, by_id, r, selected_ids, gap, {}, done_support)
        if False and sum(scores) > 0:
            st = _allocate_staffing(scores, 960)
            if st is not None and r < 12:
                if st != cur_staff:
                    action['staffing'] = st
    total_cost = _max_action_cost(obs, action, by_id)
    if total_cost > avail_cash:
        while action['dispatch'] and total_cost > avail_cash:
            d = action['dispatch'][-1]
            if d['shifts'] > 1:
                d['shifts'] -= 1
            else:
                action['dispatch'].pop()
            total_cost = _max_action_cost(obs, action, by_id)
        while action['recruit'] and total_cost > avail_cash:
            action['recruit'].pop()
            total_cost = _max_action_cost(obs, action, by_id)
        while action['service'] and total_cost > avail_cash:
            action['service'].pop()
            total_cost = _max_action_cost(obs, action, by_id)
        while action['support'] and total_cost > avail_cash:
            action['support'].pop()
            total_cost = _max_action_cost(obs, action, by_id)
        if 'staffing' in action and total_cost > avail_cash:
            action.pop('staffing', None)
    return action


def _v2_update_state(obs, by_id):
    r = _int(obs.get('round'), 1)
    if _STATE.get('round', 0) != r:
        if r == 1 or _STATE.get('round', 0) == 0:
            _reset()
        else:
            _update_outcomes(obs, by_id)
        _STATE['round'] = r

def _v2_forecast(obs):
    dmap = _STATE.setdefault('demand', {})
    for c in (obs.get('cells') or []):
        dist = c.get('district')
        slot = c.get('slot')
        for cat in (c.get('categories') or []):
            nm = cat.get('category')
            cur = max(_num(cat.get('requests')), _num(cat.get('delivered')) + _num(cat.get('stockouts')) + _num(cat.get('rider_misses')))
            key = (dist, slot, nm)
            old = dmap.get(key)
            if old is None:
                dmap[key] = cur
            else:
                dmap[key] = max(cur, 0.6 * cur + 0.4 * old)
    return dmap

def _v2_active_supply(m, r):
    st = m.get('status')
    cap = _num(m.get('weekly_capacity'))
    if cap <= 0:
        return 0.0
    if st == 'dormant':
        return 0.0
    if st == 'onboarding':
        aw = _int(m.get('activation_week'))
        if aw == 0 or aw > r:
            return 0.0
    if st not in ('active', 'onboarding'):
        return 0.0
    listed = _num(m.get('last_listed_units'))
    orders = _num(m.get('last_orders'))
    up = _band_upper(m)
    cap_eff = max(0.0, cap - up) if up > 0 else cap
    base = max(orders, 0.5 * listed, 0.35 * cap_eff)
    return max(0.0, min(cap_eff, base))

def _v2_build_work(obs, dmap, r):
    work = {}
    for c in (obs.get('cells') or []):
        dist = c.get('district')
        slot = c.get('slot')
        R = {}
        S = {}
        for cat in (c.get('categories') or []):
            nm = cat.get('category')
            R[nm] = dmap.get((dist, slot, nm), max(_num(cat.get('requests')), _num(cat.get('delivered')) + _num(cat.get('stockouts')) + _num(cat.get('rider_misses'))))
            S[nm] = _num(cat.get('scheduled_stock'))
        C = _num(c.get('scheduled_riders'))
        work[(dist, slot)] = {'R': R, 'S': S, 'C': C, 'B': 0.0}
    joined_base = {}
    for m in (obs.get('merchants') or []):
        mid = _int(m.get('id'))
        if not m.get('joined'):
            continue
        base = _v2_active_supply(m, r)
        if base <= 0:
            continue
        key = (m.get('district'), m.get('slot'))
        w = work.get(key)
        if w is None:
            continue
        cat = m.get('category')
        w['S'][cat] = w['S'].get(cat, 0.0) + base
        joined_base[mid] = base
    for w in work.values():
        A = sum(min(w['R'].get(cat, 0.0), w['S'].get(cat, 0.0)) for cat in w['R'])
        w['B'] = min(A, w['C'])
    return work, joined_base

def _v2_health_factor(m):
    um = _num(m.get('unit_margin_fen'))
    if um >= 200:
        return 1.0
    if um >= 100:
        return 0.95
    if um >= 50:
        return 0.85
    if um >= 20:
        return 0.7
    if um >= 0:
        return 0.5
    if um >= -50:
        return 0.2
    return 0.0

def _v2_expected_weeks(m, r):
    rem = 12 - r
    avail = rem - 0.5
    if avail <= 0:
        return 0.0
    base = min(4.0, avail)
    extra = max(0.0, avail - 4.0) * _v2_health_factor(m)
    return base + extra

def _v2_terms(m, obs):
    req = m.get('requested_bonus_yuan')
    if req is not None:
        bonus = max(0, _int(req))
        mult = _bonus_mult()
        if mult > 1.0:
            bonus = int(round(bonus * mult))
        p = _asked_prob()
        kind = 'asked'
    else:
        bonus = min(300, max(0, _int(_null_bonus_yuan(m, obs))))
        p = _null_prob()
        if _STATE.get('null_attempts', 0) < 10:
            p = max(p, 0.15)
        kind = 'null'
    return bonus, 1, p, kind

def _v2_avail_cap(m):
    cap = _num(m.get('weekly_capacity'))
    if cap <= 0:
        return 0.0
    committed = 0.0
    rb = m.get('reserved_band')
    if isinstance(rb, list) and len(rb) >= 2:
        lo = _num(rb[0])
        hi = _num(rb[1])
        if lo > hi:
            lo, hi = hi, lo
        committed = max(committed, hi)
    vb = m.get('rival_orders_band')
    if isinstance(vb, list) and len(vb) >= 2:
        lo = _num(vb[0])
        hi = _num(vb[1])
        if lo > hi:
            lo, hi = hi, lo
        committed = max(committed, 0.5 * (lo + hi))
    return max(0.0, cap - committed)



def _v2_supply_value(w, cat, units):
    if units <= 0:
        return 0.0
    gap = max(0.0, w['R'].get(cat, 0.0) - w['S'].get(cat, 0.0))
    u = min(units, gap)
    if u <= 0:
        return 0.0
    A_total = 0.0
    for c in w['R']:
        A_total += min(w['R'].get(c, 0.0), w['S'].get(c, 0.0))
    C = w['C']
    free_head = max(0.0, C - A_total)
    free = min(u, free_head)
    rem = u - free
    # Assume about 45 additional weekly units per cell can be unlocked by
    # the 80 citywide dispatch shifts (roughly 2.2 shifts per cell).
    cap_with_dispatch = C + 45.0
    extra_room = max(0.0, cap_with_dispatch - A_total - free)
    extra = min(rem, extra_room)
    return 500.0 * free + 200.0 * extra

def _v2_eval_recruit(m, obs, r, plan_work, with_borrow=0.0):
    key = (m.get('district'), m.get('slot'))
    w = plan_work.get(key)
    if w is None:
        return None
    cat = m.get('category')
    gap = max(0.0, w['R'].get(cat, 0.0) - w['S'].get(cat, 0.0))
    units = min(gap, _v2_avail_cap(m))
    if units <= 0.5:
        return None
    delta = _v2_supply_value(w, cat, units)
    if delta <= 0:
        return None
    bonus, per, p, kind = _v2_terms(m, obs)
    if p <= 0:
        return None
    eff = _v2_expected_weeks(m, r)
    if eff <= 0:
        return None
    h = _int(m.get('visit_hours'))
    if h <= 0:
        return None
    sub_weeks = min(2.0, eff)
    visit_cost = 8000 + int(max(0.0, with_borrow) * 2000)
    setup_cost = 20000 + int(bonus) * 100 + int(per) * units * sub_weeks * 100
    gross = p * delta * eff
    net = gross - visit_cost - p * setup_cost
    if net <= 0:
        return None
    score = net / max(1.0, float(h))
    return {'m': m, 'mid': _int(m.get('id')), 'zone': _zone_index(m.get('district')), 'h': h, 'units': units, 'delta': delta, 'p': p, 'bonus': int(bonus), 'per': int(per), 'kind': kind, 'eff': eff, 'net': net, 'score': score}

def _v2_select_recruits(obs, r, by_id, plan_work, action, zone_hours, field_hours, avail_cash, cur_staff):
    cands = []
    for m in (obs.get('merchants') or []):
        if m.get('joined'):
            continue
        if m.get('status') not in ('prospect', 'expired'):
            continue
        mid = _int(m.get('id'))
        if _STATE.get('fail_count', {}).get(mid, 0) >= 4:
            continue
        it = _v2_eval_recruit(m, obs, r, plan_work, 0.0)
        if it is not None:
            cands.append(it)
    cands.sort(key=lambda x: (x['score'], x['net']), reverse=True)
    used_hours = sum(zone_hours)
    for it in cands:
        m = it['m']
        h = it['h']
        if used_hours + h > field_hours:
            continue
        z = it['zone']
        borrow = _borrow_increment(zone_hours, cur_staff, z, h)
        cur_it = _v2_eval_recruit(m, obs, r, plan_work, borrow)
        if cur_it is None or cur_it['net'] <= 0:
            continue
        offer = {'merchant': int(it['mid']), 'bonus_yuan': int(cur_it['bonus']), 'per_order_yuan': int(cur_it['per'])}
        action['recruit'].append(offer)
        if _max_action_cost(obs, action, by_id) > avail_cash:
            action['recruit'].pop()
            continue
        zone_hours[z] += h
        used_hours += h
        key = (m.get('district'), m.get('slot'))
        w = plan_work.get(key)
        if w is not None:
            cat = m.get('category')
            w['S'][cat] = w['S'].get(cat, 0.0) + cur_it['p'] * cur_it['units']
            A = sum(min(w['R'].get(c, 0.0), w['S'].get(c, 0.0)) for c in w['R'])
            w['B'] = min(A, w['C'])
        _STATE.setdefault('last_invites', {})[it['mid']] = {'kind': cur_it['kind']}


def _v2_clone_work(work):
    out = {}
    for k, w in work.items():
        out[k] = {'R': dict(w['R']), 'S': dict(w['S']), 'C': w['C'], 'B': w['B']}
    return out

def _v2_support_value(m, r, work, zone_hours, cur_staff):
    if not m.get('joined'):
        return None
    st = m.get('status')
    if st not in ('dormant', 'active', 'onboarding'):
        return None
    if _int(m.get('last_support_week')) == r:
        return None
    h = _int(m.get('support_hours'))
    cap = _num(m.get('weekly_capacity'))
    if h <= 0 or cap <= 0:
        return None
    key = (m.get('district'), m.get('slot'))
    w = work.get(key)
    if w is None:
        return None
    cat = m.get('category')
    gap = max(0.0, w['R'].get(cat, 0.0) - w['S'].get(cat, 0.0))
    if gap <= 0.5:
        return None
    sreq = m.get('service_request')
    if st == 'dormant':
        units = max(_num(m.get('last_listed_units')), _num(m.get('last_orders')), 0.55 * cap)
        units = min(units, cap, gap)
        remaining = max(1, 13 - r)
        horizon = min(max(1.6, min(6.0, float(12 - r))), float(remaining))
        kind = sreq if sreq in ('assortment', 'picking') else 'support'
    elif sreq in ('assortment', 'picking'):
        units = min(0.21 * cap, gap)
        horizon = min(1.25, float(max(1, 13 - r)))
        kind = sreq
    else:
        return None
    if units <= 0.5:
        return None
    delta = _v2_supply_value(w, cat, units)
    if delta <= 0:
        return None
    z = _zone_index(m.get('district'))
    borrow = _borrow_increment(zone_hours, cur_staff, z, h)
    cost = 10000 + int(borrow) * 2000
    net = delta * horizon - cost
    if net <= 0:
        return None
    return {'m': m, 'mid': _int(m.get('id')), 'z': z, 'h': h, 'units': units, 'delta': delta, 'kind': kind, 'net': net, 'score': net / max(1.0, float(h)), 'key': key, 'cat': cat, 'horizon': horizon}

def _v2_select_supports(obs, r, work, action, zone_hours, field_hours, avail_cash, cur_staff, by_id):
    cands = []
    for m in (obs.get('merchants') or []):
        it = _v2_support_value(m, r, work, zone_hours, cur_staff)
        if it is not None:
            cands.append(it)
    cands.sort(key=lambda x: (x['score'], x['net']), reverse=True)
    supported = set()
    used_hours = sum(zone_hours)
    for it in cands:
        mid = it['mid']
        if mid in supported:
            continue
        h = it['h']
        if used_hours + h > field_hours:
            continue
        m = it['m']
        cur = _v2_support_value(m, r, work, zone_hours, cur_staff)
        if cur is None or cur['net'] <= 0:
            continue
        if cur['kind'] == 'support':
            action['support'].append(int(mid))
        else:
            action['service'].append({'merchant': int(mid), 'kind': cur['kind']})
        if _max_action_cost(obs, action, by_id) > avail_cash:
            if cur['kind'] == 'support':
                action['support'].pop()
            else:
                action['service'].pop()
            continue
        supported.add(mid)
        zone_hours[cur['z']] += h
        used_hours += h
        w = work.get(cur['key'])
        if w is not None:
            w['S'][cur['cat']] = w['S'].get(cur['cat'], 0.0) + cur['units']
            A = sum(min(w['R'].get(c, 0.0), w['S'].get(c, 0.0)) for c in w['R'])
            w['B'] = min(A, w['C'])
    return supported

def _v2_marginal_shift_gain(w, k):
    A = sum(min(w['R'].get(c, 0.0), w['S'].get(c, 0.0)) for c in w['R'])
    C = w['C']
    B = min(w.get('B', 0.0), A)
    cur = min(A, C + 20.0 * k)
    nxt = min(A, C + 20.0 * (k + 1))
    return 500.0 * (nxt - cur) - 6000.0

def _v2_allocate_dispatch(obs, work, action, avail_cash, by_id):
    max_shifts = min(80, _int(obs.get('dispatch_shifts'), 0))
    if max_shifts <= 0:
        return
    base_cost = _max_action_cost(obs, action, by_id)
    max_afford = max(0, (avail_cash - base_cost) // 6000)
    max_shifts = min(max_shifts, max_afford)
    counts = {k: 0 for k in work}
    for _ in range(max_shifts):
        best_key = None
        best_gain = 0.0
        for k, w in work.items():
            g = _v2_marginal_shift_gain(w, counts[k])
            if g > best_gain:
                best_gain = g
                best_key = k
        if best_key is None:
            break
        counts[best_key] += 1
    for k, c in counts.items():
        if c > 0:
            action['dispatch'].append({'district': k[0], 'slot': k[1], 'shifts': int(c)})

def _v2_make_staffing(zone_hours, cur_staff):
    total = 960
    cur = [max(0, min(total, _int(x))) for x in cur_staff]
    # First preserve total 960.
    diff = total - sum(cur)
    if diff > 0:
        cur[0] += diff
    elif diff < 0:
        remove = -diff
        for i in range(3):
            t = min(remove, cur[i])
            cur[i] -= t
            remove -= t
            if remove <= 0:
                break
    zh = [max(0, _int(x)) for x in zone_hours]
    deficits = [max(0, zh[i] - cur[i]) for i in range(3)]
    need = sum(deficits)
    if need <= 0:
        return None
    target = list(cur)
    for i in range(3):
        target[i] += deficits[i]
    slack = [max(0, cur[i] - zh[i]) for i in range(3)]
    rem = need
    for i in sorted(range(3), key=lambda j: slack[j], reverse=True):
        if rem <= 0:
            break
        take = min(rem, slack[i], target[i])
        target[i] -= take
        slack[i] -= take
        rem -= take
    if rem != 0 or sum(target) != total:
        return None
    if target == cur:
        return None
    return [int(x) for x in target]

def _decide_core(observation):
    obs = observation or {}
    r = _int(obs.get('round'), 1)
    by_id = {_int(m.get('id')): m for m in (obs.get('merchants') or [])}
    if _STATE.get('round', 0) != r:
        if r == 1 or _STATE.get('round', 0) == 0:
            _reset()
        else:
            _update_outcomes(obs, by_id)
        _STATE['round'] = r
    _STATE['round'] = r
    dmap = _v2_forecast(obs)
    work, joined_base = _v2_build_work(obs, dmap, r)
    action = {'recruit': [], 'support': [], 'service': [], 'dispatch': []}
    field_hours = _int(obs.get('field_hours'), 0)
    avail_cash = _int(obs.get('available_cash_fen'), 0)
    cur_staff = [_int(x) for x in (obs.get('staffing') or [0, 0, 0])]
    while len(cur_staff) < 3:
        cur_staff.append(0)
    zone_hours = [0, 0, 0]
    supported = _v2_select_supports(obs, r, work, action, zone_hours, field_hours, avail_cash, cur_staff, by_id)
    dispatch_work = _v2_clone_work(work)
    if r <= 11:
        _v2_select_recruits(obs, r, by_id, work, action, zone_hours, field_hours, avail_cash, cur_staff)
    _v2_allocate_dispatch(obs, dispatch_work, action, avail_cash, by_id)
    if r < 12:
        st = _v2_make_staffing(zone_hours, cur_staff)
        if st is not None:
            action['staffing'] = st
            if _max_action_cost(obs, action, by_id) > avail_cash:
                action.pop('staffing', None)
    # final safety trim
    while _max_action_cost(obs, action, by_id) > avail_cash:
        if action['dispatch']:
            d = action['dispatch'][-1]
            if d['shifts'] > 1:
                d['shifts'] -= 1
            else:
                action['dispatch'].pop()
        elif action['recruit']:
            action['recruit'].pop()
        elif action['service']:
            action['service'].pop()
        elif action['support']:
            action['support'].pop()
        elif 'staffing' in action:
            action.pop('staffing')
        else:
            break
    _STATE['last_invites'] = {}
    for o in action.get('recruit', []):
        mid = _int(o.get('merchant'))
        m = by_id.get(mid)
        if m is None:
            continue
        _STATE['last_invites'][mid] = {'kind': 'asked' if m.get('requested_bonus_yuan') is not None else 'null'}
    return action



def decide(observation):
    try:
        return _decide_core(observation)
    except Exception:
        return {}
