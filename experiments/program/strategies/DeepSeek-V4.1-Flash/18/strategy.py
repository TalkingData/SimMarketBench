import math

_STATE = None


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _median(vals):
    if not vals:
        return 0.0
    s = sorted(vals)
    n = len(s)
    if n % 2 == 1:
        return float(s[n // 2])
    return (s[n // 2 - 1] + s[n // 2]) / 2.0


def _board_map(board):
    d = {}
    for row in board:
        pid = int(row['partner_id'])
        sec = row['sector']
        d[(pid, sec)] = row
    return d


def _county_key(row):
    return (int(row['county_id']), row['sector'])


def _init_state(obs):
    board = obs.get('board', [])
    total_cases = 0
    total_ret = 0
    for row in board:
        total_cases += max(0, int(row.get('historical_cases', 0)))
        total_ret += max(0, int(row.get('historical_retained', 0)))
    gq = _clamp((total_ret + 10.0) / (total_cases + 40.0), 0.04, 0.75)

    county_rows = {}
    for row in board:
        ck = _county_key(row)
        if ck not in county_rows:
            county_rows[ck] = row

    counties = {}
    for ck, row in county_rows.items():
        recent_orders = max(0, int(row.get('recent_orders', 0)))
        recent_active = max(0, int(row.get('recent_active', 0)))
        base_u = max(0.03, recent_orders / 300.0)
        opa = recent_orders / float(max(1, recent_active))
        first_prior = 0.35 * base_u + 0.10 * opa
        mature_prior = 0.12 * base_u + 0.03 * opa
        search = max(1, int(row.get('search_index', 1)))
        counties[ck] = {
            'base_u': base_u,
            'u_current': base_u,
            'u_obs_last': base_u,
            'search_index': search,
            'cum_listed': 0,
            'first_prior': first_prior,
            'mature_prior': mature_prior,
            'initial_orders': recent_orders,
            'initial_active': recent_active
        }

    cells = {}
    for row in board:
        pid = int(row['partner_id'])
        sec = row['sector']
        ck = _county_key(row)
        cases = max(0, int(row.get('historical_cases', 0)))
        ret = max(0, int(row.get('historical_retained', 0)))
        q = _clamp((ret + 12.0 * gq) / (cases + 12.0), 0.03, 0.85)
        qfactor = _clamp(math.sqrt((q + 0.04) / (gq + 0.04)), 0.55, 1.65)
        cap = max(0, int(row.get('declared_capacity', 0)))
        rival = max(0, int(row.get('rival_offer_fen', 0)))
        rival_listed = max(0, int(row.get('rival_listed', 0)))
        pressure = 0.0
        if cap > 0:
            pressure = min(2.0, rival_listed / float(cap))
        premium = 1.05 + 0.10 * pressure
        if rival <= 0:
            premium = 1.0
        p1_prior = _clamp(math.pow(max(0.02, q), 0.35), 0.16, 0.92)
        pc_prior = _clamp(q / max(0.05, p1_prior), 0.05, 0.95)
        co = counties[ck]
        volume_factor = 0.85 + 0.15 * min(1.6, qfactor)
        cells[(pid, sec)] = {
            'partner_id': pid,
            'county_id': int(row['county_id']),
            'sector': sec,
            'q_hist': q,
            'qfactor': qfactor,
            'premium': premium,
            'cap': cap,
            'cum_listed': 0,
            'listed_obs': 0,
            'first_obs': 0,
            'due_obs': 0,
            'retained_obs': 0,
            'p1_prior': p1_prior,
            'pc_prior': pc_prior,
            'p1_est': p1_prior,
            'pc_est': pc_prior,
            'first_inc': co['first_prior'] * volume_factor,
            'mature_inc': co['mature_prior'] * volume_factor,
            'pending': 0,
            'pending_active': 0,
            'pending_orders': 0,
            'pending_paused': 0,
            'last_helped': 0,
            'last_paused': 0,
            'last_restored': 0,
            'coach_days_last': 0,
            'full_streak': 0
        }
    return {
        'round': 1,
        'cells': cells,
        'counties': counties,
        'last_targets': {},
        'last_offers': {},
        'coach_util': []
    }

def _update_state(obs, st):
    receipt = obs.get('last_receipt')
    if not receipt:
        return
    board = obs.get('board', [])
    bmap = _board_map(board)
    rmap = {}
    for rc in receipt.get('cells', []):
        rmap[(int(rc['partner_id']), rc['sector'])] = rc

    # Sum old cumulative counts before adding this receipt.
    old_county_cum = {}
    for key, c in st['cells'].items():
        ck = (c['county_id'], c['sector'])
        old_county_cum[ck] = old_county_cum.get(ck, 0) + c['cum_listed']

    agg = {}
    for key, c in st['cells'].items():
        ck = (c['county_id'], c['sector'])
        if ck not in agg:
            agg[ck] = {'listed': 0, 'first': 0, 'first_orders': 0, 'managed_orders': 0,
                       'due': 0, 'retained': 0, 'existing': 0}
        rc = rmap.get(key)
        if rc is None:
            continue
        listed = max(0, int(rc.get('listed', 0)))
        existing = max(0, int(rc.get('existing', 0)))
        first = max(0, int(rc.get('first', 0)))
        first_orders = max(0, int(rc.get('first_orders', 0)))
        due = max(0, int(rc.get('due', 0)))
        retained = max(0, int(rc.get('retained', 0)))
        managed_orders = max(0, int(rc.get('managed_orders', 0)))

        # Acceptance adaptation from the previous week's displayed terms.
        prev = st.get('last_offers', {}).get(key)
        if prev and int(prev.get('places', 0)) > 0 and int(prev.get('declared', 0)) > 0:
            target = min(int(prev.get('places', 0)), int(prev.get('declared', 0)))
            remaining_before = max(0, 300 - old_county_cum.get(ck, 0))
            if target > 0 and remaining_before > 0:
                ratio = listed / float(target)
                if listed < target - 1 and listed < remaining_before - 1:
                    if ratio < 0.35:
                        c['premium'] = min(3.0, c['premium'] * 1.30)
                    elif ratio < 0.70:
                        c['premium'] = min(3.0, c['premium'] * 1.16)
                    elif ratio < 0.92:
                        c['premium'] = min(3.0, c['premium'] * 1.08)
                    else:
                        c['premium'] = min(3.0, c['premium'] * 1.02)
                elif listed >= target - 1:
                    c['premium'] = max(1.02, c['premium'] * 0.975)

        # Empirical redemption probabilities with Beta-like shrinkage.
        if listed > 0:
            c['listed_obs'] = int(c.get('listed_obs', 0)) + listed
            c['first_obs'] = int(c.get('first_obs', 0)) + first
            w = listed / (listed + 14.0)
            c['p1_est'] = _clamp((1.0 - w) * c.get('p1_prior', 0.35) + w * (first / float(listed)), 0.05, 0.98)
        if due > 0:
            c['due_obs'] = int(c.get('due_obs', 0)) + due
            c['retained_obs'] = int(c.get('retained_obs', 0)) + retained
            w = due / (due + 12.0)
            c['pc_est'] = _clamp((1.0 - w) * c.get('pc_prior', 0.20) + w * (retained / float(due)), 0.01, 0.95)

        c['cum_listed'] = int(c.get('cum_listed', 0)) + listed
        c['pending'] = max(0, int(rc.get('pending', 0)))
        c['pending_active'] = max(0, int(rc.get('pending_active', 0)))
        c['pending_orders'] = max(0, int(rc.get('pending_orders', 0)))
        c['pending_paused'] = max(0, int(rc.get('pending_paused', 0)))
        c['last_helped'] = max(0, int(rc.get('helped', 0)))
        c['last_paused'] = max(0, int(rc.get('paused', 0)))
        c['last_restored'] = max(0, int(rc.get('restored', 0)))

        a = agg[ck]
        a['listed'] += listed
        a['existing'] += existing
        a['first'] += first
        a['first_orders'] += first_orders
        a['managed_orders'] += managed_orders
        a['due'] += due
        a['retained'] += retained

    # County-sector level baseline and incremental order-rate learning.
    for ck, a in agg.items():
        co = st['counties'].get(ck)
        if co is None:
            continue
        row = None
        for rr in board:
            if _county_key(rr) == ck:
                row = rr
                break
        total_orders = 0
        if row is not None:
            total_orders = max(0, int(row.get('recent_orders', 0)))
            co['search_index'] = max(1, int(row.get('search_index', co.get('search_index', 1))))

        cum = 0
        for key, c in st['cells'].items():
            if (c['county_id'], c['sector']) == ck:
                cum += c['cum_listed']
        co['cum_listed'] = cum

        unmanaged_count = max(0, 300 - cum)
        unmanaged_orders = max(0, total_orders - a['managed_orders'])
        base_u = max(0.03, float(co.get('base_u', max(0.03, total_orders / 300.0))))
        u = (unmanaged_orders + 20.0 * base_u) / (unmanaged_count + 20.0)
        co['u_obs_last'] = u
        co['u_current'] = 0.45 * co.get('u_current', u) + 0.55 * u
        u = co['u_current']

        # First-week incremental orders per newly listed merchant.
        if a['listed'] > 0:
            new_inc = max(0.0, a['first_orders'] / float(a['listed']) - u)
            wnew = a['listed'] / (a['listed'] + 16.0)
            co['first_prior'] = (1.0 - wnew) * co.get('first_prior', 0.45 * max(0.03, u)) + wnew * new_inc

        # Mature-week incremental orders per cumulative managed merchant.
        old_count = max(0, old_county_cum.get(ck, 0))
        old_orders = max(0, a['managed_orders'] - a['first_orders'])
        if old_count > 0:
            old_inc = max(0.0, old_orders / float(old_count) - u)
            wold = old_count / (old_count + 20.0)
            co['mature_prior'] = (1.0 - wold) * co.get('mature_prior', 0.16 * max(0.03, u)) + wold * old_inc

    # Propagate county estimates to provider-sector cells.
    for key, c in st['cells'].items():
        ck = (c['county_id'], c['sector'])
        co = st['counties'].get(ck)
        if co is None:
            continue
        qf = c.get('qfactor', 1.0)
        target_first = max(0.0, co.get('first_prior', 0.0) * qf)
        target_mature = max(0.0, co.get('mature_prior', 0.0) * qf)
        c['first_inc'] = 0.55 * c.get('first_inc', target_first) + 0.45 * target_first
        c['mature_inc'] = 0.55 * c.get('mature_inc', target_mature) + 0.45 * target_mature


    # Provider-sector specific order-rate learning after county shrinkage.
    for key, c in st['cells'].items():
        rc = rmap.get(key)
        if rc is None:
            continue
        ck = (c['county_id'], c['sector'])
        if ck not in st['counties']:
            continue
        listed = max(0, int(rc.get('listed', 0)))
        first_orders = max(0, int(rc.get('first_orders', 0)))
        managed_orders = max(0, int(rc.get('managed_orders', 0)))
        u = max(0.0, float(st['counties'][ck].get('u_current', 0.0)))
        previous_count = max(0, int(c.get('cum_listed', 0)) - listed)
        if listed > 0:
            observed = max(0.0, first_orders / float(listed) - u)
            w = listed / (listed + 12.0)
            c['first_inc'] = (1.0 - w) * float(c.get('first_inc', observed)) + w * observed
        if previous_count > 0:
            old_orders = max(0, managed_orders - first_orders)
            observed = max(0.0, old_orders / float(previous_count) - u)
            w = min(0.55, previous_count / (previous_count + 16.0))
            c['mature_inc'] = (1.0 - w) * float(c.get('mature_inc', observed)) + w * observed

def _est_p1(c):
    n = int(c.get('listed_obs', 0))
    p = float(c.get('p1_prior', 0.35))
    if n > 0:
        p = (p * 16.0 + c.get('first_obs', 0)) / (16.0 + n)
    return _clamp(p, 0.04, 0.98)


def _est_p3(c):
    n = int(c.get('due_obs', 0))
    p = float(c.get('pc_prior', 0.20))
    if n > 0:
        p = (p * 14.0 + c.get('retained_obs', 0)) / (14.0 + n)
    return _clamp(p, 0.01, 0.95)

def _case_value(c, co, rnd):
    rem_weeks = max(1, 15 - rnd)
    first = _clamp(float(c.get('first_inc', 0.0)), 0.0, 25.0)
    mature = _clamp(float(c.get('mature_inc', 0.0)), 0.0, 12.0)
    inc_orders = first + max(0, rem_weeks - 1) * mature
    # Later weeks have less execution certainty.
    if rnd >= 10:
        inc_orders *= 0.88
    elif rnd >= 8:
        inc_orders *= 0.95
    return 640.0 * max(0.0, inc_orders)


def _components(target_expected, p1, p3, reserve_cap=None):
    E = max(0.0, float(target_expected))
    p1 = _clamp(float(p1), 0.10, 0.98)
    p3 = _clamp(float(p3), 0.02, 0.92)
    if E <= 0.5:
        return 0, 0, 0, 0.0
    L = int(round(0.75 * E))
    F = int(round(0.15 * E / p1))
    R = int(round(0.10 * E / max(0.005, p1 * p3)))
    cap = int(max(E * 2.5, E + 500.0))
    if reserve_cap is not None and reserve_cap > 0:
        cap = min(cap, int(reserve_cap))
    nominal = L + F + R
    if nominal > cap and cap > 0:
        keep_L = min(L, max(0, cap - 2))
        rem = max(0, cap - keep_L)
        old_cont = max(1, F + R)
        F = int(round(F * rem / float(old_cont)))
        R = int(max(0, rem - F))
        L = keep_L
    if L + F + R <= 0:
        return 0, 0, 0, 0.0
    expected = L + p1 * F + p1 * p3 * R
    return L, F, R, expected


def _coach_budget_plan(obs, st, allowed_for_coach):
    rnd = int(obs.get('round', 1))
    avail_days = max(0, int(obs.get('coach_days', 20)))
    day_cost = max(0, int(obs.get('coach_day_fen', 80000)))
    if avail_days <= 0 or day_cost <= 0 or allowed_for_coach <= 0:
        return {}, 0
    ranked = []
    for key, c in st['cells'].items():
        pending = max(0, int(c.get('pending', 0)))
        if pending <= 0:
            continue
        rem_weeks = max(1, 15 - rnd)
        mature = max(0.20, float(c.get('mature_inc', 0.0)))
        ratio = float(c.get('pending_paused', 0)) / float(max(1, pending))
        risk = _clamp(max(0.06, ratio), 0.06, 0.75)
        benefit = pending * risk * 0.55 * rem_weeks * mature * 640.0
        max_days = min(3, max(1, (pending + 13) // 14))
        per_day = benefit / float(max_days)
        if per_day > day_cost * 0.95:
            ranked.append((per_day - day_cost, key, max_days))
    ranked.sort(reverse=True, key=lambda x: x[0])
    chosen = {}
    used_days = 0
    spent = 0
    for net, key, days in ranked:
        if net <= 0:
            continue
        remain_days = avail_days - used_days
        budget_days = max(0, (allowed_for_coach - spent) // max(1, day_cost))
        d = min(days, remain_days, budget_days)
        if d <= 0:
            continue
        chosen[key] = chosen.get(key, 0) + d
        used_days += d
        spent += d * day_cost
        if used_days >= avail_days or spent >= allowed_for_coach:
            break
    return chosen, spent

def _fallback_base(board):
    vals = []
    for row in board:
        v = int(row.get('rival_offer_fen', 0))
        if v > 0:
            vals.append(float(v))
    if vals:
        return max(100.0, _median(vals) * 0.80)
    return 600.0


def _build_action(obs, st):
    board = obs.get('board', [])
    bmap = _board_map(board)
    rnd = int(obs.get('round', 1))
    available = max(0, int(obs.get('available_fen', 0)))
    coach_days_avail = max(0, int(obs.get('coach_days', 20)))
    coach_day_cost = max(0, int(obs.get('coach_day_fen', 80000)))

    # Retain enough cash for several coming fixed-fee weeks, but do not
    # starve a profitable current week unnecessarily.
    remaining_fixed_weeks = max(0, 13 - rnd)
    fixed_reserve = int(obs.get('weekly_cost_fen', 600000)) * min(4, remaining_fixed_weeks)
    safety = 200000
    allowed_total = max(0, available - fixed_reserve - safety)
    # Use at most a large fraction of discretionary cash in one week.
    allowed_total = min(allowed_total, int(available * 0.65))
    if allowed_total <= 0:
        return []

    # Reserve a modest slice for coaching; it is usually less valuable than
    # new, high-margin listings.
    coach_budget = min(allowed_total // 5, coach_days_avail * coach_day_cost)
    coach_alloc, coach_spent = _coach_budget_plan(obs, st, coach_budget)
    offer_budget = max(0, allowed_total - coach_spent)

    fallback_base = _fallback_base(board)
    candidates = {}

    # Compute county remaining capacity.
    county_remaining = {}
    for ck, co in st['counties'].items():
        county_remaining[ck] = max(0, 300 - int(co.get('cum_listed', 0)))

    for key, c in st['cells'].items():
        row = bmap.get(key)
        if row is None:
            continue
        declared_cap = max(0, int(row.get('declared_capacity', 0)))
        ck = (c['county_id'], c['sector'])
        remaining = county_remaining.get(ck, 0)
        cap = min(declared_cap, remaining)
        if cap <= 0:
            continue

        co = st['counties'].get(ck)
        V = _case_value(c, co, rnd)
        if V <= 1.0:
            continue

        rival = max(0, int(row.get('rival_offer_fen', 0)))
        base = float(rival) if rival > 0 else fallback_base
        premium = _clamp(float(c.get('premium', 1.12)), 1.00, 3.50)

        # Safety margin against estimation error. Early weeks have more
        # uncertainty but also much more remaining value.
        if rnd <= 3:
            margin = 0.72
        elif rnd <= 8:
            margin = 0.78
        else:
            margin = 0.84
        max_expected_pay = V * margin
        target_expected = min(base * premium, max_expected_pay)

        if rival > 0:
            # Do not systematically bid far below the visible outside option.
            if target_expected < rival * 0.94:
                continue
            target_expected = max(target_expected, rival * 0.98)
        else:
            # With no visible rival quote, keep a small positive inducement.
            target_expected = max(100.0, min(target_expected, V * 0.75))

        if target_expected <= 0:
            continue

        p1 = _est_p1(c)
        p3 = _est_p3(c)

        # Cap nominal reserve per case to a reasonable multiple of expected
        # pay so contingent bonuses cannot consume the whole budget.
        reserve_cap = int(max(1.0, target_expected * 3.2))
        L, F, R, expected = _components(target_expected, p1, p3, reserve_cap)
        nominal = L + F + R
        if nominal <= 0 or expected <= 0:
            continue
        profit = V - expected
        if profit <= 0:
            continue

        score = profit * _clamp(float(c.get('qfactor', 1.0)), 0.55, 1.65)
        candidates[key] = {
            'row': row,
            'cap': cap,
            'places': 0,
            'L': int(L),
            'F': int(F),
            'R': int(R),
            'nominal': int(nominal),
            'expected': float(expected),
            'value': float(V),
            'profit': float(profit),
            'score': float(score),
            'p1': float(p1),
            'p3': float(p3)
        }

    if not candidates:
        return _format_offers({}, coach_alloc)

    # Allocate county merchant capacity between the two providers. If the
    # combined desired caps are under the county pool, both can receive full
    # capacity; otherwise allocate proportionally to expected profit quality.
    by_county = {}
    for key, cand in candidates.items():
        c = st['cells'][key]
        ck = (c['county_id'], c['sector'])
        by_county.setdefault(ck, []).append(key)

    for ck, keys in by_county.items():
        remaining = county_remaining.get(ck, 0)
        if remaining <= 0:
            continue
        caps = [candidates[k]['cap'] for k in keys]
        if sum(caps) <= remaining:
            for k in keys:
                candidates[k]['places'] = int(candidates[k]['cap'])
        else:
            weights = []
            for k in keys:
                cand = candidates[k]
                q = _clamp(float(st['cells'][k].get('qfactor', 1.0)), 0.55, 1.65)
                w = max(0.05, cand['profit'] / max(1.0, cand['value'])) * q * cand['cap']
                weights.append(w)
            wsum = sum(weights) or 1.0
            assigned = 0
            for idx, k in enumerate(keys):
                cand = candidates[k]
                if idx == len(keys) - 1:
                    p = max(0, remaining - assigned)
                else:
                    p = int(math.floor(remaining * weights[idx] / wsum))
                    p = min(p, remaining - assigned)
                p = min(p, cand['cap'], max(0, p))
                cand['places'] = int(p)
                assigned += p

    # Fit all new-offer reserve into the available budget. Keep the most
    # profitable cells first if the budget is tight.
    def total_offer_reserve():
        return sum(c['places'] * c['nominal'] for c in candidates.values() if c['places'] > 0)

    if total_offer_reserve() > offer_budget and offer_budget > 0:
        # Greedy unit allocation by profit per reserved fen, then by score.
        for c in candidates.values():
            c['places'] = 0
        order = sorted(
            candidates.keys(),
            key=lambda k: (
                candidates[k]['profit'] / max(1.0, candidates[k]['nominal']),
                candidates[k]['score']
            ),
            reverse=True
        )
        remaining_budget = int(offer_budget)
        county_left = {}
        for k, cand in candidates.items():
            ck = (int(cand['row']['county_id']), cand['row']['sector'])
            co = st['counties'].get(ck, {})
            county_left[ck] = max(0, 300 - int(co.get('cum_listed', 0)))
        for k in order:
            cand = candidates[k]
            ck = (int(cand['row']['county_id']), cand['row']['sector'])
            unit_reserve = max(1, int(cand['nominal']))
            max_afford = remaining_budget // unit_reserve
            p = min(int(cand['cap']), int(max_afford), int(county_left.get(ck, 0)))
            if p <= 0:
                continue
            cand['places'] = int(p)
            county_left[ck] = max(0, county_left.get(ck, 0) - int(p))
            remaining_budget -= p * unit_reserve
            if remaining_budget < 1:
                break

    chosen = {}
    for key, cand in candidates.items():
        p = int(cand.get('places', 0))
        if p <= 0:
            continue
        chosen[key] = {
            'partner_id': int(cand['row']['partner_id']),
            'sector': cand['row']['sector'],
            'places': p,
            'listing_fen': int(cand['L']),
            'first_fen': int(cand['F']),
            'retain_fen': int(cand['R'])
        }

    return _format_offers(chosen, coach_alloc)


def _format_offers(place_offers, coach_alloc):
    # place_offers: key -> action fields; coach_alloc: key -> days
    out = {}
    for key, row in place_offers.items():
        out[key] = dict(row)
    for key, days in coach_alloc.items():
        d = int(days)
        if d <= 0:
            continue
        if key not in out:
            out[key] = {
                'partner_id': int(key[0]),
                'sector': key[1],
                'places': 0,
                'listing_fen': 0,
                'first_fen': 0,
                'retain_fen': 0
            }
        out[key]['coach_days'] = d
    # Remove no-op rows.
    offers = []
    for key, row in out.items():
        p = int(row.get('places', 0))
        d = int(row.get('coach_days', 0))
        if p <= 0 and d <= 0:
            continue
        row['places'] = max(0, int(row.get('places', 0)))
        for fld in ('listing_fen', 'first_fen', 'retain_fen'):
            row[fld] = max(0, int(row.get(fld, 0)))
        if d > 0:
            row['coach_days'] = d
        else:
            row.pop('coach_days', None)
        offers.append(row)
    offers.sort(key=lambda r: (int(r['partner_id']), 0 if r['sector'] == 'dining' else 1))
    return offers


def decide(observation):
    global _STATE
    if not isinstance(observation, dict):
        return {'offers': []}

    rnd = int(observation.get('round', 1))
    if _STATE is None or rnd <= 1:
        _STATE = _init_state(observation)
    else:
        try:
            _update_state(observation, _STATE)
        except Exception:
            # Keep the program valid even if an unexpected receipt shape appears.
            pass

    _STATE['round'] = rnd
    try:
        offers = _build_action(observation, _STATE)
    except Exception:
        offers = []

    # Remember internal offer attributes for next week's acceptance learning.
    board = observation.get('board', [])
    bmap = _board_map(board)
    last = {}
    targets = {}
    for off in offers:
        key = (int(off['partner_id']), off['sector'])
        rec = dict(off)
        row = bmap.get(key)
        rec['declared'] = max(0, int(row.get('declared_capacity', 0))) if row else 0
        last[key] = rec
        targets[key] = int(off.get('places', 0))

    # Include cells that were skipped so acceptance control does not mistake
    # a deliberate zero offer for a capacity failure.
    _STATE['last_offers'] = last
    _STATE['last_targets'] = targets

    # Defensive final validation of the JSON action.
    clean = []
    seen = set()
    for off in offers:
        pid = int(off.get('partner_id', 0))
        sec = off.get('sector', '')
        if pid < 1 or pid > 8 or sec not in ('dining', 'leisure'):
            continue
        key = (pid, sec)
        if key in seen:
            continue
        seen.add(key)
        row = {
            'partner_id': pid,
            'sector': sec,
            'places': max(0, int(off.get('places', 0))),
            'listing_fen': max(0, int(off.get('listing_fen', 0))),
            'first_fen': max(0, int(off.get('first_fen', 0))),
            'retain_fen': max(0, int(off.get('retain_fen', 0)))
        }
        if int(off.get('coach_days', 0)) > 0:
            row['coach_days'] = int(off['coach_days'])
        clean.append(row)

    # Enforce coach-day and cash constraints even if an upstream bug occurred.
    coach_cap = max(0, int(observation.get('coach_days', 20)))
    total_days = sum(int(r.get('coach_days', 0)) for r in clean)
    if total_days > coach_cap:
        left = coach_cap
        for r in clean:
            d = int(r.get('coach_days', 0))
            take = min(d, left)
            if take > 0:
                r['coach_days'] = take
                left -= take
            else:
                r.pop('coach_days', None)

    avail = max(0, int(observation.get('available_fen', 0)))
    day_cost = max(0, int(observation.get('coach_day_fen', 80000)))

    def commit(r):
        return (int(r.get('places', 0)) *
                (int(r.get('listing_fen', 0)) + int(r.get('first_fen', 0)) + int(r.get('retain_fen', 0))) +
                int(r.get('coach_days', 0)) * day_cost)

    total = sum(commit(r) for r in clean)
    if total > avail:
        # Trim places first (least profitable last is hard to know here), then
        # coaching days if necessary.
        excess = total - avail
        for r in reversed(clean):
            if excess <= 0:
                break
            unit = int(r.get('listing_fen', 0)) + int(r.get('first_fen', 0)) + int(r.get('retain_fen', 0))
            if unit > 0 and int(r.get('places', 0)) > 0:
                cut = min(int(r['places']), (excess + unit - 1) // unit)
                r['places'] -= cut
                excess -= cut * unit
        total = sum(commit(r) for r in clean)
        if total > avail:
            excess = total - avail
            for r in reversed(clean):
                if excess <= 0:
                    break
                d = int(r.get('coach_days', 0))
                if d > 0 and day_cost > 0:
                    cut = min(d, (excess + day_cost - 1) // day_cost)
                    newd = d - cut
                    excess -= cut * day_cost
                    if newd > 0:
                        r['coach_days'] = newd
                    else:
                        r.pop('coach_days', None)

    clean = [r for r in clean if int(r.get('places', 0)) > 0 or int(r.get('coach_days', 0)) > 0]
    return {'offers': clean[:16]}
