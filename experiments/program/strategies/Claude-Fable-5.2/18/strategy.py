import json

C_PER_ORDER = 640
POOL = 300
DEFAULT_BASE_RATE = 1.5
INC_EXISTING = 0.15
SPLIT_A = 0.65
SPLIT_B = 0.10
SPLIT_C = 0.25
COACH_PAUSE_LOSS = 0.70
COACH_EFFECT_PRIOR = 0.50
PAUSE_RATE_PRIOR = 0.30

_STATE = None


def _int(x):
    try:
        if isinstance(x, bool):
            return int(x)
        return int(x)
    except Exception:
        return 0


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _blend(old, new, w):
    return old * (1.0 - w) + new * w


def _cell_key(pid, sec):
    return (pid, sec)


def _init_state(obs):
    board = obs.get('board') or []
    markets = {}
    cells = {}
    for row in board:
        pid = _int(row.get('partner_id'))
        sec = row.get('sector')
        cid = _int(row.get('county_id'))
        if pid <= 0 or sec not in ('dining', 'leisure'):
            continue
        mk = (cid, sec)
        if mk not in markets:
            ro = _int(row.get('recent_orders'))
            ra = _int(row.get('recent_active'))
            si = _int(row.get('search_index'))
            base = ro / float(ra) if ra > 0 else DEFAULT_BASE_RATE
            base = _clamp(base, 0.2, 50.0)
            markets[mk] = {
                'county_id': cid,
                'sector': sec,
                'base_rate': base,
                'initial_search': max(1, si),
                'search_index': si,
                'recent_orders': ro,
                'recent_active': ra,
                'listed_total': 0,
            }
        m = markets[mk]
        hc = _int(row.get('historical_cases'))
        hr = _int(row.get('historical_retained'))
        hist = _clamp((hr + 0.5) / (hc + 1.0), 0.03, 0.90)
        p_first = _clamp(0.52 + 0.20 * hist, 0.38, 0.84)
        p_ret_cond = _clamp(hist / max(0.25, p_first), 0.05, 0.90)
        ex_share = _clamp(0.18 + 0.55 * (m['recent_active'] / float(POOL)), 0.18, 0.75)
        market_avg = max(0.02, m['recent_orders'] / float(POOL))
        prior_wo = max(0.08, min(50.0, market_avg * (0.70 + 1.00 * hist)))
        cells[_cell_key(pid, sec)] = {
            'partner_id': pid,
            'sector': sec,
            'county_id': cid,
            'market': mk,
            'hist_rate': hist,
            'hist_cases': hc,
            'first_rate': p_first,
            'retain_cond': p_ret_cond,
            'existing_share': ex_share,
            'weekly_orders': prior_wo,
            'orders_obs': 0,
            'cum_listed': 0,
            'active_rate': None,
            'price_mult': 1.05,
            'last_fill': None,
            'last_pending': 0,
            'last_pending_active': 0,
            'last_paused': 0,
            'last_helped': 0,
            'last_restored': 0,
        }
    return {
        'round': 1,
        'markets': markets,
        'cells': cells,
        'last_offers': {},
        'last_caps': {},
        'last_receipt_cells': {},
        'last_receipt_week': 0,
        'last_extras_week': 0,
        'pause_rate': PAUSE_RATE_PRIOR,
        'pause_obs': 0,
        'coach_effect': COACH_EFFECT_PRIOR,
    }


def _refresh_board(state, obs):
    by_cell = {}
    for row in obs.get('board') or []:
        pid = _int(row.get('partner_id'))
        sec = row.get('sector')
        cid = _int(row.get('county_id'))
        if pid <= 0 or sec not in ('dining', 'leisure'):
            continue
        ck = _cell_key(pid, sec)
        by_cell[ck] = row
        mk = (cid, sec)
        m = state['markets'].get(mk)
        if m is not None:
            m['recent_orders'] = _int(row.get('recent_orders'))
            m['recent_active'] = _int(row.get('recent_active'))
            m['search_index'] = _int(row.get('search_index'))
    return by_cell


def _update_from_receipt(state, obs):
    rec = obs.get('last_receipt')
    if not rec:
        return
    week = _int(rec.get('week'))
    if week <= state.get('last_receipt_week', 0):
        return
    state['last_receipt_week'] = week
    rec_cells = {}
    for row in rec.get('cells') or []:
        pid = _int(row.get('partner_id'))
        sec = row.get('sector')
        if pid > 0 and sec in ('dining', 'leisure'):
            rec_cells[_cell_key(pid, sec)] = row
    state['last_receipt_cells'] = rec_cells

    tot_pending = 0
    tot_pending_paused = 0
    tot_helped = 0
    tot_restored = 0
    for ck, cell in state['cells'].items():
        rc = rec_cells.get(ck)
        if not rc:
            continue
        m = state['markets'][cell['market']]
        listed = _int(rc.get('listed'))
        existing = _int(rc.get('existing'))
        first = _int(rc.get('first'))
        first_orders = _int(rc.get('first_orders'))
        due = _int(rc.get('due'))
        retained = _int(rc.get('retained'))
        managed_active = _int(rc.get('managed_active'))
        managed_orders = _int(rc.get('managed_orders'))
        pending = _int(rc.get('pending'))
        pending_active = _int(rc.get('pending_active'))
        pending_paused = _int(rc.get('pending_paused'))
        helped = _int(rc.get('helped'))
        restored = _int(rc.get('restored'))

        if listed > 0:
            cell['cum_listed'] += listed
            m['listed_total'] += listed

        offer = state['last_offers'].get(ck) or {}
        last_places = _int(offer.get('places'))
        last_cap = _int(state['last_caps'].get(ck))
        effective = min(last_places, last_cap)
        if effective >= 1:
            fill = listed / float(effective)
            cell['last_fill'] = fill
            mult = cell.get('price_mult', 1.0)
            limited_by_places = last_places < last_cap
            if fill >= 0.99:
                mult *= 0.995 if limited_by_places else 0.95
            elif fill >= 0.80:
                mult *= 0.98
            elif fill >= 0.55:
                mult *= 1.03
            elif fill >= 0.30:
                mult *= 1.10
            elif fill > 0.0:
                mult *= 1.18
            else:
                mult *= 1.28
            cell['price_mult'] = _clamp(mult, 0.35, 3.5)

        if listed >= 3:
            cell['first_rate'] = _blend(cell['first_rate'], _clamp(first / float(listed), 0.0, 1.0), 0.35)
            cell['existing_share'] = _blend(cell['existing_share'], _clamp(existing / float(listed), 0.0, 1.0), 0.35)

        cum = cell['cum_listed']
        if cum >= 3 and managed_orders > 0:
            obs_wo = _clamp(managed_orders / float(cum), 0.01, 500.0)
            if cell['orders_obs'] == 0:
                cell['weekly_orders'] = obs_wo
            else:
                cell['weekly_orders'] = _blend(cell['weekly_orders'], obs_wo, 0.40)
            cell['orders_obs'] += 1

        if due >= 3:
            qcond = _clamp(retained / float(due), 0.0, 1.0)
            w = _clamp(0.10 + due / 50.0, 0.10, 0.45)
            cell['retain_cond'] = _blend(cell['retain_cond'], qcond, w)

        if cum > 0 and managed_active >= 0:
            cell['active_rate'] = _clamp(managed_active / float(cum), 0.0, 1.0)

        cell['last_pending'] = pending
        cell['last_pending_active'] = pending_active
        cell['last_paused'] = _int(rc.get('paused'))
        cell['last_helped'] = helped
        cell['last_restored'] = restored

        tot_pending += pending
        tot_pending_paused += pending_paused
        tot_helped += helped
        tot_restored += restored

    if tot_pending >= 8:
        obs_pause = _clamp(tot_pending_paused / float(tot_pending), 0.0, 1.0)
        w = _clamp(0.15 + tot_pending / 80.0, 0.15, 0.45)
        state['pause_rate'] = _blend(state['pause_rate'], max(obs_pause, 0.05), w)
        state['pause_obs'] += 1
    # restored/helped is not a clean measure of avoided pauses; keep coach_effect prior.

def _ensure_extra_fields(cell):
    if 'first_orders_rate' not in cell:
        cell['first_orders_rate'] = max(0.05, cell.get('weekly_orders', 0.1) * 1.5)
    if 'first_orders_obs' not in cell:
        cell['first_orders_obs'] = 0
    if 'run_rate' not in cell:
        cell['run_rate'] = None
    if 'run_obs' not in cell:
        cell['run_obs'] = 0


def _learn_extras(state, obs):
    rec = obs.get('last_receipt')
    if not rec:
        return
    week = _int(rec.get('week'))
    if week <= _int(state.get('last_extras_week')):
        return
    state['last_extras_week'] = week
    for row in rec.get('cells') or []:
        pid = _int(row.get('partner_id'))
        sec = row.get('sector')
        cell = state['cells'].get(_cell_key(pid, sec))
        if cell is None:
            continue
        _ensure_extra_fields(cell)
        listed = _int(row.get('listed'))
        first_orders = _int(row.get('first_orders'))
        managed_orders = _int(row.get('managed_orders'))
        if listed >= 1:
            rate = _clamp(first_orders / float(listed), 0.0, 200.0)
            if cell['first_orders_obs'] == 0:
                cell['first_orders_rate'] = rate
            else:
                cell['first_orders_rate'] = _blend(cell['first_orders_rate'], rate, 0.40)
            cell['first_orders_obs'] += 1
        prior_cum = max(0, _int(cell.get('cum_listed')) - listed)
        if prior_cum >= 2 and managed_orders >= first_orders:
            run = _clamp((managed_orders - first_orders) / float(prior_cum), 0.0, 500.0)
            if cell['run_obs'] == 0:
                cell['run_rate'] = run
            else:
                cell['run_rate'] = _blend(cell['run_rate'], run, 0.35)
            cell['run_obs'] += 1


def _update_market_bases(state, by_cell):
    seen = set()
    for ck, row in by_cell.items():
        cid = _int(row.get('county_id'))
        sec = row.get('sector')
        mk = (cid, sec)
        if mk in seen:
            continue
        seen.add(mk)
        m = state['markets'].get(mk)
        if m is None:
            continue
        ro = _int(row.get('recent_orders'))
        ra = _int(row.get('recent_active'))
        si = _int(row.get('search_index'))
        if ra > 0:
            b = _clamp(ro / float(ra), 0.2, 50.0)
            m['base_rate'] = _blend(m['base_rate'], b, 0.30)
        m['recent_orders'] = ro
        m['recent_active'] = ra
        m['search_index'] = si


def _estimate_gross_value(state, cell, rnd):
    rem = max(0, 15 - rnd)
    if rem <= 0:
        return 0.0
    _ensure_extra_fields(cell)
    p_first = _clamp(cell.get('first_rate', 0.60), 0.02, 0.95)
    first_ord = cell.get('first_orders_rate')
    if first_ord is None:
        first_ord = max(0.05, cell.get('weekly_orders', 0.1) * 1.5)
    run = cell.get('run_rate')
    if run is None:
        run = max(0.0, cell.get('weekly_orders', 0.0))
    first_ord = max(0.0, first_ord)
    run = max(0.0, run)
    total_orders = first_ord + max(0, rem - 1) * run
    ex = _clamp(cell.get('existing_share', 0.20), 0.0, 1.0)
    inc_factor = 1.0 - ex * (1.0 - INC_EXISTING)
    trend = 1.0
    m = state['markets'].get(cell.get('market'))
    if m is not None and m.get('initial_search', 0) > 0:
        trend = _clamp(m.get('search_index', m['initial_search']) / float(m['initial_search']), 0.55, 1.70)
    total_orders *= inc_factor * (0.65 + 0.35 * trend)
    return max(0.0, total_orders * C_PER_ORDER)


def _bid_components(cell, gross, rival_fen):
    _ensure_extra_fields(cell)
    p_first = _clamp(cell.get('first_rate', 0.60), 0.02, 0.95)
    p_ret = _clamp(p_first * cell.get('retain_cond', 0.50), 0.0, 0.95)
    wa, wb, wc = 0.60, 0.15, 0.25
    expected_factor = wa + wb * p_first + wc * p_ret
    if expected_factor < 0.15:
        expected_factor = 0.15
    if rival_fen > 0:
        target_expected = rival_fen * _clamp(cell.get('price_mult', 1.05), 0.50, 2.5)
    else:
        target_expected = max(50.0, gross * 0.12)
    margin_cap = 0.50 if _int(cell.get('orders_obs')) == 0 else 0.60
    target_expected = min(target_expected, gross * margin_cap)
    if target_expected <= 1.0:
        return 0, 0, 0, expected_factor, 0.0
    nominal = target_expected / expected_factor
    nominal = min(nominal, gross * 0.75)
    nominal = max(nominal, 1.0)
    listing = int(nominal * wa)
    first = int(nominal * wb)
    retain = int(nominal) - listing - first
    if retain < 0:
        retain = 0
    expected_pay = listing + first * p_first + retain * p_ret
    return listing, first, retain, expected_factor, expected_pay


def _allocate_market(remaining, caps, weights):
    n = len(caps)
    alloc = [0] * n
    rem = max(0, remaining)
    for i in range(n):
        cap = max(0, _int(caps[i]))
        w = max(0.0, float(weights[i]))
        if w > 0.0 and cap > 0 and rem > 0:
            alloc[i] = min(cap, rem)
    return alloc


def _coach_plan(state, obs, rnd):
    days_avail = max(0, _int(obs.get('coach_days')))
    day_cost = max(0, _int(obs.get('coach_day_fen')))
    if days_avail <= 0 or rnd < 2 or rnd > 12:
        return {}
    rec = obs.get('last_receipt') or {}
    rc_by = {}
    for row in rec.get('cells') or []:
        pid = _int(row.get('partner_id'))
        sec = row.get('sector')
        if pid > 0 and sec in ('dining', 'leisure'):
            rc_by[_cell_key(pid, sec)] = row
    slots = []
    pause_rate = _clamp(max(state.get('pause_rate', 0.40), 0.20), 0.10, 0.90)
    coach_effect = _clamp(state.get('coach_effect', COACH_EFFECT_PRIOR), 0.15, 0.95)
    for ck, cell in state['cells'].items():
        rc = rc_by.get(ck)
        if not rc:
            continue
        pending = _int(rc.get('pending'))
        paused = _int(rc.get('paused'))
        pending_orders = _int(rc.get('pending_orders'))
        pending_paused = _int(rc.get('pending_paused'))
        cand = pending
        if cand <= 0:
            continue
        _ensure_extra_fields(cell)
        run = cell.get('run_rate')
        if run is None or run <= 0.01:
            run = max(0.01, cell.get('weekly_orders', 0.1))
        pend_rate = pending_orders / float(max(1, pending)) if pending > 0 else 0.0
        rate = max(run, pend_rate, 0.05)
        if _int(rc.get('pending_active')) <= 0:
            rate = max(0.05, rate * 0.35)
        ex = _clamp(cell.get('existing_share', 0.20), 0.0, 1.0)
        inc_factor = 1.0 - ex * (1.0 - INC_EXISTING)
        rem = max(1, 15 - rnd)
        risk = max(pause_rate, pending_paused / float(max(1, pending)))
        benefit_per_merchant = rate * C_PER_ORDER * inc_factor * rem * risk * coach_effect * COACH_PAUSE_LOSS
        n_days = min(days_avail, (cand + 13) // 14)
        for d in range(n_days):
            served = min(14, cand - 14 * d)
            slots.append((served * benefit_per_merchant, ck))
    if not slots:
        return {}
    slots.sort(key=lambda x: -x[0])
    alloc = {}
    used = 0
    hurdle = day_cost * 1.00
    for value, ck in slots:
        if used >= days_avail:
            break
        if value < hurdle:
            continue
        alloc[ck] = alloc.get(ck, 0) + 1
        used += 1
    return alloc

def _fit_budget(items, obs):
    avail = max(0, _int(obs.get('available_fen')))
    day_cost = max(0, _int(obs.get('coach_day_fen')))
    max_days = max(0, _int(obs.get('coach_days')))
    for it in items:
        it['coach_days'] = max(0, min(_int(it.get('coach_days')), max_days, 20))
    total_days = sum(_int(it.get('coach_days')) for it in items)
    if total_days > max_days:
        excess = total_days - max_days
        for it in reversed(items):
            if excess <= 0:
                break
            d = _int(it.get('coach_days'))
            cut = min(d, excess)
            it['coach_days'] = d - cut
            excess -= cut
    def item_cost(it):
        per = _int(it.get('listing_fen')) + _int(it.get('first_fen')) + _int(it.get('retain_fen'))
        return _int(it.get('places')) * per + _int(it.get('coach_days')) * day_cost
    total = sum(item_cost(it) for it in items)
    if total <= avail:
        return items
    # Trim the least valuable places first, one place at a time.
    guard = 0
    while total > avail and guard < 100000:
        guard += 1
        have = [it for it in items if _int(it.get('places')) > 0]
        if not have:
            break
        worst = min(have, key=lambda it: (it.get('_net', 0.0), _int(it.get('places'))))
        worst['places'] = _int(worst.get('places')) - 1
        total = sum(item_cost(it) for it in items)
    # If even no places cannot fit, trim optional coach days.
    guard = 0
    while total > avail and guard < 1000:
        guard += 1
        have = [it for it in items if _int(it.get('coach_days')) > 0]
        if not have:
            break
        worst = have[-1]
        worst['coach_days'] = _int(worst.get('coach_days')) - 1
        total = sum(item_cost(it) for it in items)
    while total > avail:
        # Remaining awards cannot be cut further; remove another place if possible.
        have = [it for it in items if _int(it.get('places')) > 0]
        if not have:
            break
        worst = min(have, key=lambda it: (it.get('_net', 0.0), _int(it.get('places'))))
        worst['places'] = _int(worst.get('places')) - 1
        total = sum(item_cost(it) for it in items)
    return items

def decide(observation):
    global _STATE
    if not isinstance(observation, dict):
        return {}
    rnd = _int(observation.get('round'))
    if _STATE is None or rnd == 1:
        _STATE = _init_state(observation)
    state = _STATE
    state['round'] = rnd
    _update_from_receipt(state, observation)
    _learn_extras(state, observation)
    by_cell = _refresh_board(state, observation)
    _update_market_bases(state, by_cell)
    if rnd < 1 or rnd > 12:
        return {}

    remaining_market = {}
    for mk, m in state['markets'].items():
        remaining_market[mk] = max(0, POOL - max(0, _int(m.get('listed_total'))))

    draft = {}
    for ck, cell in state['cells'].items():
        pid, sec = ck
        row = by_cell.get(ck)
        if row is None:
            continue
        cap = max(0, _int(row.get('declared_capacity')))
        rival = max(0, _int(row.get('rival_offer_fen')))
        gross = _estimate_gross_value(state, cell, rnd)
        listing, first, retain, ef, exp_pay = _bid_components(cell, gross, rival)
        net = gross - exp_pay
        fill = cell.get('last_fill')
        if fill is None:
            fillf = 0.80
        else:
            fillf = _clamp(0.25 + 0.75 * fill, 0.25, 1.15)
        weight = 0.0
        if cap > 0 and remaining_market.get(cell['market'], 0) > 0 and gross > 50.0 and net > 0.0:
            weight = max(0.0, net) * fillf * (0.60 + 0.40 * cell.get('hist_rate', 0.5))
        draft[ck] = {
            'partner_id': pid,
            'sector': sec,
            'cap': cap,
            'gross': gross,
            'listing_fen': listing,
            'first_fen': first,
            'retain_fen': retain,
            'expected_pay': exp_pay,
            'net': net,
            'weight': weight,
            'places': 0,
            'coach_days': 0,
            '_net': net,
        }

    markets_cells = {}
    for ck, it in draft.items():
        mk = state['cells'][ck]['market']
        markets_cells.setdefault(mk, []).append(ck)
    for mk, cks in markets_cells.items():
        rem = remaining_market.get(mk, 0)
        caps = [draft[ck]['cap'] for ck in cks]
        weights = [draft[ck]['weight'] for ck in cks]
        alloc = _allocate_market(rem, caps, weights)
        for ck, p in zip(cks, alloc):
            draft[ck]['places'] = p

    coach_alloc = _coach_plan(state, observation, rnd)
    items = []
    last_offers = {}
    last_caps = {}
    for ck, it in draft.items():
        it['coach_days'] = max(0, _int(coach_alloc.get(ck, 0)))
        if it['places'] <= 0 and it['coach_days'] <= 0:
            last_offers[ck] = {'places': 0, 'listing_fen': it['listing_fen'], 'first_fen': it['first_fen'], 'retain_fen': it['retain_fen'], 'coach_days': 0}
            continue
        action = {
            'partner_id': _int(it['partner_id']),
            'sector': it['sector'],
            'places': _int(it['places']),
            'listing_fen': _int(it['listing_fen']),
            'first_fen': _int(it['first_fen']),
            'retain_fen': _int(it['retain_fen']),
            'coach_days': _int(it['coach_days']),
            '_net': float(it['net']),
        }
        items.append(action)
        last_offers[ck] = dict(action)

    # preserve last_offers for every cell, including no-place cells
    for ck in state['cells']:
        if ck not in last_offers:
            last_offers[ck] = {'places': 0}

    items = _fit_budget(items, observation)
    for it in items:
        it.pop('_net', None)
    # drop empty rows after budget fitting
    final_items = []
    for it in items:
        if _int(it.get('places')) <= 0 and _int(it.get('coach_days')) <= 0:
            continue
        if _int(it.get('places')) <= 0:
            for k in ('listing_fen', 'first_fen', 'retain_fen'):
                it.pop(k, None)
        final_items.append(it)

    final_by_cell = {}
    for ck in state['cells']:
        final_by_cell[ck] = {'places': 0, 'listing_fen': 0, 'first_fen': 0, 'retain_fen': 0, 'coach_days': 0}
    for it in final_items:
        ck = _cell_key(_int(it.get('partner_id')), it.get('sector'))
        final_by_cell[ck] = {
            'places': _int(it.get('places')),
            'listing_fen': _int(it.get('listing_fen')),
            'first_fen': _int(it.get('first_fen')),
            'retain_fen': _int(it.get('retain_fen')),
            'coach_days': _int(it.get('coach_days')),
        }
    state['last_offers'] = final_by_cell
    state['last_caps'] = {ck: max(0, _int((by_cell.get(ck) or {}).get('declared_capacity'))) for ck in state['cells']}
    state['last_receipt_cells'] = {}
    return {'offers': final_items}
