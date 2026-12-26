import math

_STATE = {}


def _f(x, default=0.0):
    try:
        return float(x)
    except Exception:
        return default


def _i(x, lo=0, hi=9007199254740991):
    try:
        v = int(round(float(x)))
    except Exception:
        v = lo
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def _init_state():
    return {
        'last_round': 0,
        'county_base': {},
        'prev_board': {},
        'prev_offers': {},
        'cells': {},
        'county_signed': {},
        'coach_stats': {'helped': 0.0, 'restored': 0.0, 'paused_before': 0.0},
        'global_lift_mult': 1.0,
        'cum_est_inc': 0.0,
        'cum_obs_inc': 0.0,
    }


def _get_cell(st, pid, sec, b=None):
    key = (pid, sec)
    if key not in st['cells']:
        hc = max(0.0, _f(b.get('historical_cases') if b else 20.0))
        hr = max(0.0, min(hc, _f(b.get('historical_retained') if b else 10.0)))
        h_rate = (hr + 2.0) / (hc + 4.0)
        p1_init = max(0.45, min(0.92, 0.32 + 0.78 * h_rate))
        p3_init = max(0.20, min(p1_init * 0.95, h_rate))
        st['cells'][key] = {
            'hc': hc,
            'hr': hr,
            'h_rate': h_rate,
            'listed': 0.0,
            'existing': 0.0,
            'first': 0.0,
            'first_orders': 0.0,
            'due': 0.0,
            'retained': 0.0,
            'cum_managed': 0.0,
            'cum_exist': 0.0,
            'last_managed_active': 0.0,
            'last_managed_orders': 0.0,
            'last_paused': 0.0,
            'p1': p1_init,
            'p3': p3_init,
            'exist_rate': 0.30,
            'inc_order_rate': None,
            'res_mult': 0.96,
            'pause_rate_ema': 0.18,
            'coached_days': 0,
        }
    return st['cells'][key]


def _update_state(st, obs):
    r = _i(obs.get('round', 1), 1, 12)
    board = obs.get('board') or []
    cur_board = {}
    county_board = {}
    for b in board:
        if not isinstance(b, dict):
            continue
        pid = _i(b.get('partner_id'), 1, 8)
        cid = _i(b.get('county_id'), 1, 4)
        sec = b.get('sector')
        if sec not in ('dining', 'leisure'):
            continue
        cur_board[(pid, sec)] = b
        county_board[(cid, sec)] = b
        _get_cell(st, pid, sec, b)

    if r == 1:
        for (cid, sec), b in county_board.items():
            si = max(10.0, _f(b.get('search_index'), 100.0))
            ro = max(0.0, _f(b.get('recent_orders'), 0.0))
            ra = max(0.0, _f(b.get('recent_active'), 0.0))
            avg_per_act = ro / max(1.0, ra) if ra > 0 else (8.0 if sec == 'dining' else 5.0)
            st['county_base'][(cid, sec)] = {
                'si0': si,
                'ro0': ro,
                'ra0': ra,
                'orders_per_si': ro / si,
                'avg_per_active': avg_per_act,
            }
            st['county_signed'][(cid, sec)] = 0
        return cur_board

    receipt = obs.get('last_receipt')
    if not isinstance(receipt, dict):
        return cur_board

    rcells = {}
    for c in (receipt.get('cells') or []):
        if not isinstance(c, dict):
            continue
        pid = _i(c.get('partner_id'), 1, 8)
        sec = c.get('sector')
        if sec in ('dining', 'leisure'):
            rcells[(pid, sec)] = c

    county_new_managed_orders = {}
    county_est_exist_base = {}
    for (pid, sec), c in rcells.items():
        cid = (pid - 1) // 2 + 1
        cs = _get_cell(st, pid, sec, cur_board.get((pid, sec)))
        cb = st['county_base'].get((cid, sec), {'avg_per_active': 7.0, 'si0': 100.0, 'orders_per_si': 2.0})
        prev_b = st['prev_board'].get((pid, sec), {})
        prev_si = max(10.0, _f(prev_b.get('search_index'), cb['si0']))
        si_mult = prev_si / max(10.0, cb['si0'])

        listed = max(0.0, _f(c.get('listed')))
        existing = max(0.0, min(listed, _f(c.get('existing'))))
        first = max(0.0, min(listed, _f(c.get('first'))))
        first_orders = max(0.0, _f(c.get('first_orders')))
        due = max(0.0, _f(c.get('due')))
        retained = max(0.0, min(due, _f(c.get('retained'))))
        m_act = max(0.0, _f(c.get('managed_active')))
        m_ord = max(0.0, _f(c.get('managed_orders')))
        paused = max(0.0, _f(c.get('paused')))
        helped = max(0.0, _f(c.get('helped')))
        restored = max(0.0, _f(c.get('restored')))

        prev_unpaused = max(0.0, cs['cum_managed'] - cs['last_paused'])
        prev_paused = cs['last_paused']
        if helped > 0 and prev_paused > 0:
            st['coach_stats']['helped'] += min(helped, prev_paused + 2.0)
            st['coach_stats']['restored'] += restored

        if prev_unpaused >= 3.0:
            newly_paused = max(0.0, paused - max(0.0, prev_paused - restored))
            obs_pause_rate = min(0.65, newly_paused / prev_unpaused)
            cs['pause_rate_ema'] = 0.65 * cs['pause_rate_ema'] + 0.35 * obs_pause_rate

        cs['listed'] += listed
        cs['existing'] += existing
        cs['first'] += first
        cs['first_orders'] += first_orders
        cs['due'] += due
        cs['retained'] += retained
        cs['cum_managed'] += listed
        cs['cum_exist'] += existing
        st['county_signed'][(cid, sec)] = st['county_signed'].get((cid, sec), 0) + int(round(listed))

        p1_prior = max(0.45, min(0.92, 0.32 + 0.78 * cs['h_rate']))
        cs['p1'] = max(0.25, min(0.97, (cs['first'] + 4.0 * p1_prior) / (cs['listed'] + 4.0)))
        p3_prior = max(0.18, min(cs['p1'], cs['h_rate']))
        if cs['due'] > 0:
            p3_raw = (cs['retained'] + 3.0 * p3_prior) / (cs['due'] + 3.0)
        else:
            p3_raw = p3_prior * (cs['p1'] / max(0.30, p1_prior))
        cs['p3'] = max(0.12, min(cs['p1'], p3_raw))
        cs['exist_rate'] = (cs['existing'] + 1.8) / (cs['listed'] + 6.0)

        unpaused_now = max(1.0, cs['cum_managed'] - paused)
        if cs['cum_managed'] >= 2.0:
            est_org_per_exist = (0.95 + 0.30 * max(0.0, cs['exist_rate'] - 0.32)) * cb['avg_per_active'] * si_mult
            est_cell_inc = max(0.05 * m_ord, m_ord - cs['cum_exist'] * est_org_per_exist)
            norm_inc_per_unpaused = (est_cell_inc / unpaused_now) / max(0.35, si_mult)
            if cs['inc_order_rate'] is None:
                cs['inc_order_rate'] = norm_inc_per_unpaused
            else:
                w_new = min(0.55, cs['cum_managed'] / (cs['cum_managed'] + 10.0))
                cs['inc_order_rate'] = (1.0 - w_new) * cs['inc_order_rate'] + w_new * norm_inc_per_unpaused

        county_new_managed_orders[(cid, sec)] = county_new_managed_orders.get((cid, sec), 0.0) + m_ord
        county_est_exist_base[(cid, sec)] = county_est_exist_base.get((cid, sec), 0.0) + cs['cum_exist'] * (0.95 + 0.30 * max(0.0, cs['exist_rate'] - 0.32)) * cb['avg_per_active'] * si_mult

        poff = st['prev_offers'].get((pid, sec))
        if poff and poff['places'] >= 3 and poff['dec_cap'] >= 3 and poff['rival'] > 0:
            max_poss = min(poff['places'], poff['dec_cap'])
            fill = listed / max(1.0, float(max_poss))
            ev_ratio = poff['ev'] / max(1.0, float(poff['rival']))
            if 0.06 < fill < 0.94:
                implied_res = ev_ratio - math.log(fill / (1.0 - fill)) / 5.5
                implied_res = max(0.65, min(1.30, implied_res))
                cs['res_mult'] = 0.60 * cs['res_mult'] + 0.40 * implied_res
            elif fill <= 0.06 and ev_ratio > cs['res_mult'] - 0.15:
                cs['res_mult'] = min(1.35, max(cs['res_mult'] + 0.08, ev_ratio + 0.05))
            elif fill >= 0.94 and ev_ratio < cs['res_mult'] + 0.12:
                cs['res_mult'] = max(0.65, min(cs['res_mult'] - 0.04, ev_ratio - 0.12))

        cs['last_managed_active'] = m_act
        cs['last_managed_orders'] = m_ord
        cs['last_paused'] = paused

    obs_inc_week = 0.0
    est_inc_week = 0.0
    for (cid, sec), b in county_board.items():
        cb = st['county_base'].get((cid, sec))
        if not cb:
            continue
        pid_a = (cid - 1) * 2 + 1
        prev_b = st['prev_board'].get((pid_a, sec))
        if not prev_b:
            continue
        prev_si = max(10.0, _f(prev_b.get('search_index'), cb['si0']))
        actual_county_ord = max(0.0, _f(b.get('recent_orders'), 0.0))
        expected_base_ord = cb['orders_per_si'] * prev_si
        m_ord_tot = county_new_managed_orders.get((cid, sec), 0.0)
        if m_ord_tot >= 15.0:
            obs_delta = actual_county_ord - expected_base_ord
            cell_est_delta = max(1.0, m_ord_tot - county_est_exist_base.get((cid, sec), 0.0))
            obs_inc_week += obs_delta
            est_inc_week += cell_est_delta

    if est_inc_week >= 25.0:
        st['cum_obs_inc'] = 0.88 * st['cum_obs_inc'] + obs_inc_week
        st['cum_est_inc'] = 0.88 * st['cum_est_inc'] + est_inc_week
        ratio = (st['cum_obs_inc'] + 2800.0) / max(100.0, st['cum_est_inc'] + 2800.0)
        st['global_lift_mult'] = max(0.45, min(1.30, 0.50 * st['global_lift_mult'] + 0.50 * ratio))

    return cur_board


def _estimate_weekly_inc_orders(st, pid, sec, b):
    cid = (pid - 1) // 2 + 1
    cs = _get_cell(st, pid, sec, b)
    cb = st['county_base'].get((cid, sec), {'avg_per_active': 7.5, 'si0': 100.0})
    cur_si = max(10.0, _f(b.get('search_index'), cb['si0']))
    si_mult = cur_si / max(10.0, cb['si0'])

    prior_base = cb['avg_per_active'] * (0.85 * (1.0 - cs['exist_rate']) + 0.36 * cs['exist_rate'])
    prior_base *= (0.72 + 0.40 * cs['h_rate'])

    if cs['inc_order_rate'] is None:
        rate_norm = prior_base
    else:
        conf = min(0.82, cs['cum_managed'] / (cs['cum_managed'] + 12.0))
        rate_norm = (1.0 - conf) * prior_base + conf * cs['inc_order_rate']

    eff_si_mult = 0.65 * si_mult + 0.35 * 1.0
    return max(0.2, rate_norm * eff_si_mult * st['global_lift_mult'])


def _survival_sum(st, cs, horizon):
    p_pause = max(0.05, min(0.45, cs['pause_rate_ema']))
    s_prob = 1.0
    total_wks = 0.0
    for age in range(horizon):
        decay = pow(0.94, age)
        total_wks += s_prob * decay
        s_prob = s_prob * (1.0 - p_pause) + (1.0 - s_prob) * 0.12
    return total_wks


def decide(observation):
    global _STATE
    try:
        obs = observation if isinstance(observation, dict) else {}
        r = _i(obs.get('round', 1), 1, 12)
        if not _STATE or r <= 1 or r <= _STATE.get('last_round', 0):
            _STATE = _init_state()
        st = _STATE
        cur_board = _update_state(st, obs)
        st['last_round'] = r

        if not cur_board or r > 12:
            return {}

        avail_fen = _i(obs.get('available_fen', 0), 0)
        max_coach = _i(obs.get('coach_days', 20), 0, 20)
        coach_cost = _i(obs.get('coach_day_fen', 80000), 0)
        margin_per_order = max(0, _i(obs.get('service_fee_fen', 740), 0) - _i(obs.get('order_cost_fen', 100), 0))
        if margin_per_order <= 0:
            margin_per_order = 640

        horizon = 15 - r

        coach_alloc = {k: 0 for k in cur_board}
        receipt = obs.get('last_receipt')
        rcells = {}
        if isinstance(receipt, dict):
            for c in (receipt.get('cells') or []):
                if isinstance(c, dict):
                    k = (_i(c.get('partner_id'), 1, 8), c.get('sector'))
                    if k in cur_board:
                        rcells[k] = c

        ch_h = st['coach_stats']['helped']
        ch_r = st['coach_stats']['restored']
        emp_restore = (ch_r + 2.2) / (ch_h + 4.5)
        coach_eff = max(0.20, min(1.45, emp_restore / 0.48))

        min_cash_buffer = 18000000 if r <= 6 else (8000000 if r <= 10 else 0)
        usable_budget = max(0, avail_fen - min_cash_buffer)
        if usable_budget < 10000000:
            usable_budget = avail_fen

        spent_fen = 0
        coach_left = max_coach

        while coach_left > 0 and spent_fen + coach_cost <= usable_budget:
            best_k = None
            best_val = float(coach_cost) * 1.15
            for k, b in cur_board.items():
                pid, sec = k
                d_cur = coach_alloc[k]
                cs = _get_cell(st, pid, sec, b)
                wk_inc = _estimate_weekly_inc_orders(st, pid, sec, b)
                c = rcells.get(k)

                marg_val = 0.0
                if c is not None:
                    pend = _i(c.get('pending', 0), 0)
                    pend_paused = _i(c.get('pending_paused', 0), 0)
                    already = min(pend, 14 * d_cur)
                    nxt = min(pend, 14 * (d_cur + 1))
                    delta_n = nxt - already
                    if delta_n > 0:
                        rem_paused = max(0, pend_paused - already)
                        n_paused_helped = min(delta_n, rem_paused)
                        n_active_helped = delta_n - n_paused_helped
                        rem_wks = _survival_sum(st, cs, horizon)
                        val_paused = n_paused_helped * emp_restore * (0.75 * rem_wks) * wk_inc * margin_per_order
                        prevent_prob = 0.42 * coach_eff * cs['pause_rate_ema'] / 0.22
                        val_active = n_active_helped * (0.15 + prevent_prob * 0.65 * rem_wks) * wk_inc * margin_per_order
                        marg_val += val_paused + val_active

                if r <= 3 and d_cur == 0 and cs['coached_days'] < 2:
                    cap = _i(b.get('declared_capacity', 0), 0)
                    riv_b = max(10000.0, _f(b.get('rival_offer_fen'), 45000.0))
                    if wk_inc * _survival_sum(st, cs, horizon) * margin_per_order > 1.25 * riv_b:
                        train_val = cap * wk_inc * margin_per_order * 0.036 * (13 - r) * coach_eff
                        marg_val += train_val

                if marg_val > best_val:
                    best_val = marg_val
                    best_k = k

            if best_k is None:
                break
            coach_alloc[best_k] += 1
            coach_left -= 1
            spent_fen += coach_cost

        offer_plans = []
        for k, b in cur_board.items():
            pid, sec = k
            cid = _i(b.get('county_id', (pid - 1) // 2 + 1), 1, 4)
            dec_cap = _i(b.get('declared_capacity', 0), 0)
            rem_pool = max(0, 300 - st['county_signed'].get((cid, sec), 0))
            cap = min(dec_cap, rem_pool)
            if cap <= 0:
                continue

            cs = _get_cell(st, pid, sec, b)
            wk_inc = _estimate_weekly_inc_orders(st, pid, sec, b)
            rem_wks = _survival_sum(st, cs, horizon)

            act_factor = min(1.08, 0.35 + 0.85 * cs['p1'])
            ltv_fen = wk_inc * rem_wks * margin_per_order * act_factor

            if r == 1:
                ltv_eff = ltv_fen * 0.82
            elif r == 2:
                ltv_eff = ltv_fen * 0.90
            else:
                ltv_eff = ltv_fen * 0.96

            rival = max(10000.0, _f(b.get('rival_offer_fen'), 40000.0))
            res_val = rival * cs['res_mult']

            w_list = 0.08
            w_first = max(0.18, 0.34 - 0.25 * cs['exist_rate'])
            w_ret = 1.0 - w_list - w_first

            p1_est = max(0.45, cs['p1'])
            p3_est = max(0.24, cs['p3'])
            p1_pay = min(0.98, p1_est + 0.06 * cs['exist_rate'])
            p3_pay = min(0.95, p3_est + 0.10 * cs['exist_rate'])

            best_surplus = 0.0
            best_offer_tuple = None
            slope = 5.2
            for step in range(19):
                m = 0.55 + 0.05 * step
                ev_target = res_val * m
                L = int(round(ev_target * w_list))
                F = int(round((ev_target * w_first) / p1_est))
                T = int(round((ev_target * w_ret) / p3_est))
                exp_cost = L + p1_pay * F + p3_pay * T
                if exp_cost >= ltv_eff - 1500.0:
                    continue
                fill_prob = 1.0 / (1.0 + math.exp(-slope * (m - 1.0)))
                exp_n = cap * fill_prob
                if exp_n < 0.45:
                    continue
                escrow_unit = L + F + T
                cash_shadow = 0.02 if avail_fen > 80000000 else 0.08
                net_unit = (ltv_eff - exp_cost) - cash_shadow * (escrow_unit - exp_cost)
                total_surplus = exp_n * net_unit
                if total_surplus > best_surplus:
                    best_surplus = total_surplus
                    best_offer_tuple = (L, F, T, exp_cost, fill_prob, ltv_eff - exp_cost)

            if best_offer_tuple is not None and best_surplus > 2500.0:
                L, F, T, exp_cost, fill_prob, unit_profit = best_offer_tuple
                place_cap = min(cap, max(1, int(math.ceil(cap * min(1.0, fill_prob + 0.24)))))
                escrow_unit = max(1, L + F + T)
                roi_per_escrow = (unit_profit * min(1.0, (cap * fill_prob) / place_cap)) / float(escrow_unit)
                offer_plans.append({
                    'pid': pid,
                    'cid': cid,
                    'sec': sec,
                    'cap': dec_cap,
                    'places': place_cap,
                    'L': L,
                    'F': F,
                    'T': T,
                    'escrow_unit': escrow_unit,
                    'roi': roi_per_escrow,
                    'unit_profit': unit_profit,
                    'ev': L + p1_est * F + p3_est * T,
                    'rival': rival,
                })

        offer_plans.sort(key=lambda x: x['roi'], reverse=True)

        rem_pool_now = {
            (cid, sec): max(0, 300 - st['county_signed'].get((cid, sec), 0))
            for cid in range(1, 5) for sec in ('dining', 'leisure')
        }

        chosen_offers = {}
        for plan in offer_plans:
            k = (plan['pid'], plan['sec'])
            csec = (plan['cid'], plan['sec'])
            avail_pool = rem_pool_now.get(csec, 0)
            if avail_pool <= 0:
                continue
            max_by_cash = (usable_budget - spent_fen) // plan['escrow_unit']
            places = min(plan['places'], avail_pool, max(0, int(max_by_cash)))
            if places <= 0:
                continue
            spent_fen += places * plan['escrow_unit']
            rem_pool_now[csec] = avail_pool - places
            chosen_offers[k] = {
                'partner_id': plan['pid'],
                'sector': plan['sec'],
                'places': places,
                'listing_fen': plan['L'],
                'first_fen': plan['F'],
                'retain_fen': plan['T'],
                'coach_days': coach_alloc.get(k, 0),
            }

        for k, cdays in coach_alloc.items():
            if cdays > 0 and k not in chosen_offers:
                chosen_offers[k] = {
                    'partner_id': k[0],
                    'sector': k[1],
                    'places': 0,
                    'listing_fen': 0,
                    'first_fen': 0,
                    'retain_fen': 0,
                    'coach_days': cdays,
                }

        final_offers = []
        tot_reserve = 0
        tot_coach = 0
        for k in sorted(chosen_offers.keys()):
            if len(final_offers) >= 16:
                break
            o = chosen_offers[k]
            pid = _i(o['partner_id'], 1, 8)
            sec = o['sector']
            if sec not in ('dining', 'leisure'):
                continue
            cd = _i(o['coach_days'], 0, max(0, max_coach - tot_coach))
            if tot_reserve + cd * coach_cost > avail_fen:
                cd = max(0, (avail_fen - tot_reserve) // max(1, coach_cost))
            rem_after_cd = avail_fen - tot_reserve - cd * coach_cost
            L = _i(o['listing_fen'], 0)
            F = _i(o['first_fen'], 0)
            T = _i(o['retain_fen'], 0)
            unit = L + F + T
            pl = _i(o['places'], 0)
            if pl <= 0 or unit <= 0:
                pl = 0
                L = F = T = 0
            else:
                pl = min(pl, rem_after_cd // unit)
                if pl <= 0:
                    L = F = T = 0
            if pl == 0 and cd == 0:
                continue
            tot_coach += cd
            tot_reserve += cd * coach_cost + pl * (L + F + T)
            st['cells'][(pid, sec)]['coached_days'] += cd
            final_offers.append({
                'partner_id': int(pid),
                'sector': str(sec),
                'places': int(pl),
                'listing_fen': int(L),
                'first_fen': int(F),
                'retain_fen': int(T),
                'coach_days': int(cd),
            })

        st['prev_board'] = cur_board
        st['prev_offers'] = {}
        for o in final_offers:
            k = (o['partner_id'], o['sector'])
            b = cur_board.get(k, {})
            cs = st['cells'].get(k)
            if cs and o['places'] > 0:
                ev = o['listing_fen'] + max(0.45, cs['p1']) * o['first_fen'] + max(0.24, cs['p3']) * o['retain_fen']
                st['prev_offers'][k] = {
                    'places': o['places'],
                    'dec_cap': _i(b.get('declared_capacity', 0), 0),
                    'ev': ev,
                    'rival': max(1.0, _f(b.get('rival_offer_fen'), 0.0)),
                }

        return {'offers': final_offers}
    except Exception:
        return {}
