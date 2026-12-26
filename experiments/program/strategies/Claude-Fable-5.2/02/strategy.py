import math

REGIONS = ('north', 'east', 'south', 'west')
CHANNELS = ('platform', 'voucher', 'community', 'crm')
SERVICE_UNITS = {'ac': 3, 'hood': 4, 'home': 7}
BASE_FEN = {'ac': 18900, 'hood': 24900, 'home': 54900}
MATERIAL_FEN = {'ac': 1800, 'hood': 2400, 'home': 4500}
CHANNEL_FEE = {'platform': 0.10, 'voucher': 0.08, 'community': 0.04, 'crm': 0.0}
FIXED_GUAR_YUAN = (165, 187, 209)
PARTNER_GUAR_YUAN = (140, 180, 220)
STAT_KEYS = ('impressions', 'area_views', 'contacts', 'qualified', 'booked',
             'completed', 'no_slot', 'kept', 'refund', 'spend',
             'receipts', 'cost', 'travel', 'no_show')
FIELD_PREFIX = (
    ('impressions', 'impressions_'), ('area_views', 'area_views_'),
    ('contacts', 'contacts_'), ('qualified', 'qualified_'),
    ('booked', 'booked_'), ('completed', 'completed_'),
    ('no_slot', 'no_slot_'), ('kept', 'kept_'), ('refund', 'refund_'),
    ('spend', 'spend_fen_'), ('receipts', 'receipts_fen_'),
    ('cost', 'cost_fen_'), ('travel', 'travel_units_'), ('no_show', 'no_show_'),
)
AUDIT_FEN = 18000

_STATE = {}


def si(v, d=0):
    try:
        return int(v)
    except Exception:
        return d


def clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def new_stats():
    return dict((k, 0) for k in STAT_KEYS)


def reset_state():
    _STATE.clear()
    _STATE.update({
        'last_round': 0,
        'stats_g': dict((ch, new_stats()) for ch in CHANNELS),
        'stats_r': dict((rg, dict((ch, new_stats()) for ch in CHANNELS)) for rg in REGIONS),
        'extras': {'core': 0, 'partner': 0, 'entry': 0, 'audit': 0},
        'mult_g': {'platform': 1.0, 'voucher': 0.85, 'community': 1.15, 'crm': 1.0},
        'mult_r': dict((rg, dict((ch, 1.0) for ch in CHANNELS)) for rg in REGIONS),
        'global_scale': 0.8,
        'pay': dict((rg, 0) for rg in REGIONS),
        'quote': dict((rg, 10000) for rg in REGIONS),
        'no_slot_streak': dict((rg, 0) for rg in REGIONS),
        'good_streak': dict((rg, 0) for rg in REGIONS),
        'rival_signal': dict((rg, 0) for rg in REGIONS),
        'last_recent': dict((rg, {}) for rg in REGIONS),
        'audits_seen': [],
        'audit_done': dict((rg, False) for rg in REGIONS),
        'audit_price': dict((rg, 0) for rg in REGIONS),
        'audit_schedule': dict((rg, 0) for rg in REGIONS),
        'audit_trust': dict((rg, 0) for rg in REGIONS),
        'audit_service': dict((rg, 0) for rg in REGIONS),
        'prop_factor': dict((rg, 0.05) for rg in REGIONS),
        'prop_lose': dict((rg, 0) for rg in REGIONS),
        'prop_stats': dict((rg, {'won': 0, 'entry': 0, 'rec_fee': 0, 'receipts': 0,
                                  'cost': 0, 'booked': 0, 'est_sum': 0}) for rg in REGIONS),
        'prev_bid': dict((rg, 0) for rg in REGIONS),
        'prev_bid_round': dict((rg, 0) for rg in REGIONS),
        'prev_prop_est': dict((rg, 0) for rg in REGIONS),
        'prev_fee': dict((rg, 8500) for rg in REGIONS),
        'prev_cap_jobs': dict((rg, 1) for rg in REGIONS),
        'last_booked': dict((rg, 0) for rg in REGIONS),
        'last_noslot': dict((rg, 0) for rg in REGIONS),
        'last_spend': dict((rg, 0) for rg in REGIONS),
        'last_util': dict((rg, 0.0) for rg in REGIONS),
        'prev_max_cpm': dict((rg, {'platform': 0, 'voucher': 0}) for rg in REGIONS),
        'prev_budget': dict((rg, dict((ch, 0) for ch in CHANNELS)) for rg in REGIONS),
        'prev_service': dict((rg, 'home') for rg in REGIONS),
        'cum_prop_net': dict((rg, 0) for rg in REGIONS),
    })


def ensure_state():
    if not _STATE:
        reset_state()


def add_recent(obs, r):
    ensure_state()
    regs = obs.get('regions') or {}
    if r <= 1:
        return
    total_booked = 0
    total_noslot = 0
    total_spend = 0
    total_cap = 0
    for rg in REGIONS:
        reg = regs.get(rg) or {}
        rec = reg.get('recent')
        if not isinstance(rec, dict):
            rec = {}
        _STATE['last_recent'][rg] = rec
        for ch in CHANNELS:
            sg = _STATE['stats_g'][ch]
            sr = _STATE['stats_r'][rg][ch]
            for key, prefix in FIELD_PREFIX:
                v = si(rec.get(prefix + ch, 0), 0)
                if v:
                    sg[key] += v
                    sr[key] += v
        _STATE['extras']['core'] += si(rec.get('core_guarantee_fen', 0), 0)
        _STATE['extras']['partner'] += si(rec.get('partner_guarantee_fen', 0), 0)
        _STATE['extras']['entry'] += si(rec.get('property_entry_fen', 0), 0)
        ps = _STATE['prop_stats'][rg]
        ps['won'] += si(rec.get('property_won', 0), 0)
        ps['entry'] += si(rec.get('property_entry_fen', 0), 0)
        ps['rec_fee'] += si(rec.get('property_recruiting_fee_fen', 0), 0)
        ps['receipts'] += si(rec.get('property_receipts_fen', 0), 0)
        ps['cost'] += si(rec.get('property_cost_fen', 0), 0)
        ps['booked'] += si(rec.get('property_recruiting_booked', 0), 0)
        booked = sum(si(rec.get('booked_' + ch, 0), 0) for ch in CHANNELS)
        noslot = sum(si(rec.get('no_slot_' + ch, 0), 0) for ch in CHANNELS)
        spend = sum(si(rec.get('spend_fen_' + ch, 0), 0) for ch in CHANNELS)
        total_booked += booked
        total_noslot += noslot
        total_spend += spend
        _STATE['last_booked'][rg] = booked
        _STATE['last_noslot'][rg] = noslot
        _STATE['last_spend'][rg] = spend
        cap_prev = max(1, _STATE['prev_cap_jobs'].get(rg, 1))
        _STATE['last_util'][rg] = float(booked) / float(cap_prev)
        total_cap += cap_prev
        if noslot > max(1, int(booked * 0.10)):
            _STATE['no_slot_streak'][rg] = _STATE['no_slot_streak'].get(rg, 0) + 1
        elif noslot == 0:
            _STATE['no_slot_streak'][rg] = max(0, _STATE['no_slot_streak'].get(rg, 0) - 1)
        if booked > 0 and noslot < max(1, int(booked * 0.05)):
            _STATE['good_streak'][rg] = _STATE['good_streak'].get(rg, 0) + 1
        else:
            _STATE['good_streak'][rg] = 0
        _STATE['rival_signal'][rg] = si(rec.get('rival_pay_signal', 0), 0)
        if _STATE['prev_bid_round'].get(rg, 0) == r - 1 and _STATE['prev_bid'].get(rg, 0) > 0:
            if si(rec.get('property_won', 0), 0) > 0:
                _STATE['prop_factor'][rg] = max(0.01, _STATE['prop_factor'].get(rg, 0.05) * 0.95)
                _STATE['prop_lose'][rg] = 0
                est = _STATE['prev_prop_est'].get(rg, 0)
                if est > 0:
                    _STATE['prop_stats'][rg]['est_sum'] += est
            else:
                _STATE['prop_factor'][rg] = min(0.6, _STATE['prop_factor'].get(rg, 0.05) * 1.6)
                _STATE['prop_lose'][rg] = _STATE['prop_lose'].get(rg, 0) + 1
            _STATE['prev_bid'][rg] = 0
            _STATE['prev_prop_est'][rg] = 0
    _STATE['last_total_booked'] = total_booked
    _STATE['last_total_noslot'] = total_noslot
    _STATE['last_total_spend'] = total_spend
    _STATE['last_total_cap'] = total_cap


def process_audits(obs, r):
    ensure_state()
    for a in obs.get('audits') or []:
        rg = a.get('region')
        if rg not in REGIONS:
            continue
        key = (rg, a.get('published_day'), a.get('sampled'))
        if key in _STATE['audits_seen']:
            continue
        _STATE['audits_seen'].append(key)
        reasons = a.get('reasons') or {}
        top = ''
        topv = 0
        for k, v in reasons.items():
            vv = si(v, 0)
            if vv > topv:
                top = str(k)
                topv = vv
        if not top:
            continue
        s = top.lower()
        if any(x in s for x in ('价', '贵', 'price', 'cost', '便宜')):
            _STATE['audit_price'][rg] += 1
        elif any(x in s for x in ('时间', '档期', '排', '周末', '约满', 'slot', 'time', '没空')):
            _STATE['audit_schedule'][rg] += 1
        elif any(x in s for x in ('信任', '口碑', '评价', '正规', '放心', 'trust')):
            _STATE['audit_trust'][rg] += 1
        elif any(x in s for x in ('服务', '品类', '双机', '单', '油烟', '空调', '不需要', '无需求')):
            _STATE['audit_service'][rg] += 1


def shared_jobs_from_run(run, units):
    if run < units:
        return 0
    if run == units:
        return 1
    return max(1, (run - 1) // units)


def capacity_info(obs, rg, r, service):
    reg = ((obs.get('regions') or {}).get(rg) or {})
    day0 = si(obs.get('day', 1), 1)
    days = 3 if (r % 2 == 1) else 4
    units = SERVICE_UNITS[service]
    roster = reg.get('shared_roster') or {}
    shared_jobs = 0
    for i in range(days):
        arr = roster.get(str(day0 + i)) or []
        for tech in arr:
            if service != 'ac' and not tech.get('can_hood'):
                continue
            fs = tech.get('free_slots') or ''
            for part in fs.split('0'):
                if part:
                    shared_jobs += shared_jobs_from_run(len(part), units)
    st = reg.get('staff') or [0, 0]
    fixed = si(st[0], 0) if len(st) > 0 else 0
    partner = si(st[1], 0) if len(st) > 1 else 0
    sats = 0
    for i in range(days):
        if ((day0 + i - 1) % 7) == 5:
            sats += 1
    flex_per_day = 3
    tech_days = fixed * days + partner * sats + flex_per_day * days
    per_day = 2 if service == 'ac' else 1
    tech_jobs = tech_days * per_day
    cap_jobs = shared_jobs + tech_jobs
    pending = si(reg.get('vouchers', 0), 0)
    pending_red = min(pending, int(math.ceil(pending * days / 14.0)))
    eff_jobs = max(0, cap_jobs - pending_red)
    return {'days': days, 'cap_jobs': cap_jobs, 'eff_jobs': eff_jobs,
            'shared_jobs': shared_jobs, 'tech_jobs': tech_jobs,
            'pending': pending, 'pending_red': pending_red,
            'sats': sats}


def prepare_state():
    ensure_state()
    _STATE.setdefault('budget_state', dict((rg, dict((ch, None) for ch in CHANNELS)) for rg in REGIONS))
    _STATE.setdefault('voucher_cap_state', dict((rg, None) for rg in REGIONS))
    _STATE.setdefault('prop_conv', dict((rg, 0.15) for rg in REGIONS))
    _STATE.setdefault('bid_aggr', dict((rg, 0.30) for rg in REGIONS))
    _STATE.setdefault('prev_prop_est', dict((rg, 0) for rg in REGIONS))
    _STATE.setdefault('prev_prop_fee', dict((rg, 8500) for rg in REGIONS))
    for key in ('prev_bid', 'prev_bid_round', 'prev_prop_est', 'prev_fee',
                'prev_cap_jobs', 'last_booked', 'last_noslot', 'last_spend',
                'last_util', 'prev_service'):
        if key not in _STATE:
            _STATE[key] = dict((rg, 0) for rg in REGIONS)


def shared_jobs_from_run(run, units):
    if run < units:
        return 0
    return run // units


def capacity_info(obs, rg, r, service):
    reg = ((obs.get('regions') or {}).get(rg) or {})
    day0 = si(obs.get('day', 1), 1)
    days = 3 if (r % 2 == 1) else 4
    units = SERVICE_UNITS[service]
    roster = reg.get('shared_roster') or {}
    shared_jobs = 0
    for i in range(days):
        arr = roster.get(str(day0 + i)) or []
        for tech in arr:
            if service != 'ac' and not tech.get('can_hood'):
                continue
            fs = tech.get('free_slots') or ''
            for part in fs.split('0'):
                if part:
                    shared_jobs += shared_jobs_from_run(len(part), units)
    st = reg.get('staff') or [0, 0]
    fixed = si(st[0], 0) if len(st) > 0 else 0
    partner = si(st[1], 0) if len(st) > 1 else 0
    sats = 0
    for i in range(days):
        if ((day0 + i - 1) % 7) == 5:
            sats += 1
    flex_per_day = 3
    tech_days = fixed * days + partner * sats + flex_per_day * days
    per_day = 2 if service in ('ac', 'hood') else 1
    tech_jobs = tech_days * per_day
    cap_jobs = shared_jobs + tech_jobs
    pending = si(reg.get('vouchers', 0), 0)
    pending_red = min(pending, int(math.ceil(pending * days / 14.0)))
    eff_jobs = max(0, cap_jobs - pending_red)
    return {'days': days, 'cap_jobs': cap_jobs, 'eff_jobs': eff_jobs,
            'shared_jobs': shared_jobs, 'tech_jobs': tech_jobs,
            'pending': pending, 'pending_red': pending_red,
            'sats': sats}


def channel_metrics(rg, ch):
    sg = _STATE['stats_g'][ch]
    sr = _STATE['stats_r'][rg][ch]
    st = sr if sr.get('completed', 0) >= 8 else sg
    c = max(0, si(st.get('completed', 0)))
    receipts = si(st.get('receipts', 0))
    cost = si(st.get('cost', 0))
    spend = si(st.get('spend', 0))
    denom = max(1, c)
    return {
        'completed': c,
        'booked': si(st.get('booked', 0)),
        'no_slot': si(st.get('no_slot', 0)),
        'impressions': si(st.get('impressions', 0)),
        'contacts': si(st.get('contacts', 0)),
        'qualified': si(st.get('qualified', 0)),
        'spend': spend,
        'receipts': receipts,
        'cost': cost,
        'margin': (receipts - cost) / float(denom),
        'net': (receipts - cost - spend) / float(denom),
        'cpj': spend / float(denom),
        'refund': si(st.get('refund', 0)),
    }


def offer_values(obs, rg):
    reg = ((obs.get('regions') or {}).get(rg) or {})
    ao = reg.get('ad_offers') or {}
    p = ao.get('platform') or {}
    v = ao.get('voucher') or {}
    c = ao.get('community') or {}
    m = ao.get('crm') or {}
    return {
        'platform': (max(0, si(p.get('floor_cpm_fen', 18000), 18000)),
                     max(0, si(p.get('daily_impressions', 0), 0))),
        'voucher': (max(0, si(v.get('floor_cpm_fen', 18000), 18000)),
                    max(0, si(v.get('daily_impressions', 0), 0))),
        'community': max(0, si(c.get('daily_max_fen', 0), 0)),
        'crm': max(0, si(m.get('daily_max_fen', 0), 0)),
    }


def choose_service_and_cap(obs, rg, r):
    caps = dict((svc, capacity_info(obs, rg, r, svc)) for svc in ('ac', 'hood', 'home'))
    # approximate contribution per job in fen, using conservative flex labor.
    svc_margin = {'ac': 8000, 'hood': 11000, 'home': 30000}
    best = 'ac'
    best_score = -1
    for svc in ('ac', 'hood', 'home'):
        score = caps[svc]['eff_jobs'] * svc_margin[svc]
        if score > best_score:
            best_score = score
            best = svc
    if best_score <= 0:
        # no effective capacity; still submit a legal default.
        best = 'ac'
    return best, caps[best], caps


def choose_quote(obs, rg, r, service, cap):
    reg = ((obs.get('regions') or {}).get(rg) or {})
    rival = max(0, si(reg.get('rival_quote', 10000), 10000))
    if rival <= 0:
        target = 10000
    else:
        target = rival - 150
    heat = si(reg.get('heat', 50), 50)
    if heat >= 75:
        target += 250
    elif heat <= 25:
        target -= 250
    rep = 0.0
    try:
        rep = float(reg.get('reputation', 0.0))
    except Exception:
        rep = 0.0
    if rep > 0:
        target += int(clamp(rep * 120.0, 0, 500))
    target -= 250 * min(2, _STATE['audit_price'].get(rg, 0))
    target += 150 * min(2, _STATE['no_slot_streak'].get(rg, 0))
    if _STATE['audit_schedule'].get(rg, 0) > 0:
        target += 100
    # If many impressions but few contacts, trial a small discount.
    st_p = _STATE['stats_r'][rg]['platform']
    if st_p.get('impressions', 0) > 300 and st_p.get('contacts', 0) < 3:
        target -= 150
    target = int(clamp(target, 7800, 13000))
    prev = _STATE.get('quote', {}).get(rg)
    if prev is not None:
        target = int(clamp(target, prev - 350, prev + 350))
    _STATE['quote'][rg] = target
    return target


def choose_voucher_quote(obs, rg, r, service, quote):
    vq = int(round(quote * 0.90))
    m = channel_metrics(rg, 'voucher')
    if m['completed'] >= 20 and m['net'] < 0:
        vq -= 200
    if service == 'home':
        vq = int(round(quote * 0.92))
    vq = int(clamp(vq, max(6500, quote - 700), max(6500, quote - 150)))
    return vq


def choose_cap(reg, cap, service, r, rg):
    pending = cap['pending']
    cap_jobs = cap['cap_jobs']
    if cap_jobs <= 0 or cap['eff_jobs'] <= 0:
        return 0
    target_pending = max(2.0, cap_jobs * 1.25)
    if pending >= target_pending:
        return 0
    prev = _STATE['voucher_cap_state'].get(rg)
    daily_cap_jobs = cap_jobs / float(max(1, cap['days']))
    max_cap = 8 if service == 'home' else 12
    if prev is None:
        desired = daily_cap_jobs * (0.20 if service == 'home' else 0.30)
    else:
        desired = daily_cap_jobs * (0.18 if service == 'home' else 0.26)
        rec = _STATE['last_recent'].get(rg) or {}
        issued = si(rec.get('issued_voucher', 0), 0)
        expired = si(rec.get('expired_voucher', 0), 0)
        if expired > 0:
            desired *= 0.6
        if issued > 0 and pending < target_pending * 0.35:
            desired *= 1.15
    if pending > target_pending * 0.70:
        desired = min(desired, prev * 0.5 if prev else desired * 0.5)
    cap_val = int(round(desired))
    if prev is not None:
        cap_val = int(round(prev * 0.65 + cap_val * 0.35))
    cap_val = int(clamp(cap_val, 0, max_cap))
    _STATE['voucher_cap_state'][rg] = cap_val
    return cap_val


def initial_budget(obs, rg, ch, service, max_cpm):
    offers = offer_values(obs, rg)
    reg = ((obs.get('regions') or {}).get(rg) or {})
    if ch in ('platform', 'voucher'):
        floor, supply = offers[ch]
        if supply <= 0:
            return 0
        bid_cpm = max(1000, int(floor * 1.25) + 100) if floor > 0 else max(1000, max_cpm.get(ch, 18000))
        max_useful = bid_cpm * supply / 1000.0
        if ch == 'platform':
            b = clamp(int(max_useful * 0.22), 8000, 30000)
        else:
            b = clamp(int(max_useful * 0.16), 4000, 18000)
        return int(min(b, max_useful)) if max_useful > 0 else 0
    daily_max = offers[ch]
    if daily_max <= 0:
        return 0
    if ch == 'community':
        return int(min(daily_max, 8000))
    customers = si(reg.get('customers', 0), 0)
    if customers <= 0:
        return 0
    return int(min(daily_max, max(2000, daily_max // 3, min(8000, customers * 25))))


def update_budget(obs, rg, ch, service, cap, r, max_cpm):
    offers = offer_values(obs, rg)
    prev = _STATE['budget_state'][rg].get(ch)
    if r <= 1 or prev is None:
        b = initial_budget(obs, rg, ch, service, max_cpm)
    else:
        m = channel_metrics(rg, ch)
        c = m['completed']
        if c >= 8:
            net = m['net']
            if net > 15000:
                f = 1.8
            elif net > 8000:
                f = 1.45
            elif net > 2000:
                f = 1.2
            elif net > 0:
                f = 1.05
            elif net > -5000:
                f = 0.72
            else:
                f = 0.30
        elif m['spend'] > 0:
            if m['booked'] > 0:
                f = 1.22
            elif m['impressions'] > 200:
                f = 0.78
            else:
                f = 0.90
        else:
            f = 1.0
        if m['booked'] > 0 and m['no_slot'] > max(2, int(0.12 * m['booked'])):
            f *= 0.50
        streak = _STATE['no_slot_streak'].get(rg, 0)
        if streak >= 3:
            f *= 0.30
        elif streak == 2:
            f *= 0.55
        elif streak == 1:
            f *= 0.78
        if cap['eff_jobs'] <= 0:
            f *= 0.20
        if ch == 'voucher' and cap['pending'] > cap['cap_jobs'] * 1.5:
            f *= 0.35
        b = prev * f
        if b < 0:
            b = 0
        if c >= 15 and m['net'] < -10000:
            b = min(b, 300)
        if prev == 0 and c >= 8 and m['net'] > 0 and streak == 0:
            b = max(b, 1500)
    if ch in ('platform', 'voucher'):
        floor, supply = offers[ch]
        if supply <= 0:
            b = 0
        else:
            bid_cpm = max(1000, int(floor * 1.25) + 100) if floor > 0 else max(1000, max_cpm.get(ch, 18000))
            max_useful = bid_cpm * supply / 1000.0
            b = min(b, max_useful)
        abs_cap = 35000 if ch == 'platform' else 20000
    else:
        daily_max = offers[ch]
        if daily_max <= 0:
            b = 0
        else:
            b = min(b, daily_max)
        abs_cap = 20000 if ch == 'community' else 15000
    b = int(clamp(b, 0, abs_cap))
    _STATE['budget_state'][rg][ch] = b
    return b


def process_property_feedback(obs, r):
    regs = obs.get('regions') or {}
    for rg in REGIONS:
        if _STATE.get('prev_bid_round', {}).get(rg, 0) != r - 1:
            continue
        if _STATE.get('prev_bid', {}).get(rg, 0) <= 0:
            continue
        rec = ((regs.get(rg) or {}).get('recent') or {})
        won = si(rec.get('property_won', 0), 0) > 0
        if won:
            est = _STATE.get('prev_prop_est', {}).get(rg, 0)
            booked = si(rec.get('property_recruiting_booked', 0), 0)
            old = _STATE['prop_conv'].get(rg, 0.10)
            if est > 0 and booked > 0:
                conv = clamp(float(booked) / float(est), 0.01, 0.45)
                _STATE['prop_conv'][rg] = old * 0.7 + conv * 0.3
            else:
                if est > 0:
                    _STATE['prop_conv'][rg] = max(0.03, old * 0.75)
            _STATE['bid_aggr'][rg] = max(0.10, _STATE['bid_aggr'].get(rg, 0.12) * 0.95)
        else:
            _STATE['bid_aggr'][rg] = min(0.40, _STATE['bid_aggr'].get(rg, 0.12) * 1.20)


def property_decision(obs, rg, r, day, avail_cash, media_remaining):
    if day % 14 != 1:
        return 0, False, 0
    reg = ((obs.get('regions') or {}).get(rg) or {})
    pr = reg.get('property_recruiting') or {}
    hh = max(0, si(pr.get('households_estimate', 0), 0))
    ac_est = max(0, si(pr.get('ac_estimate', 0), 0))
    hood_est = max(0, si(pr.get('hood_estimate', 0), 0))
    fee = max(0, si(pr.get('recruiting_fee_fen', 8500), 8500))
    if hh <= 0 and ac_est + hood_est <= 0:
        return 0, False, 0
    if avail_cash <= 200000 or media_remaining <= 200000:
        return 0, False, 0
    contract = reg.get('property_contract') or {}
    if si(contract.get('owner', 1), 1) == 0 and si(contract.get('until', 0), 0) >= day + 7:
        return 0, False, 0
    conv = _STATE.get('prop_conv', {}).get(rg, 0.10)
    pot_margin = ac_est * 10000 + hood_est * 13500
    if pot_margin <= 0:
        pot_margin = hh * 1200
    expected_margin = pot_margin * conv
    aggr = _STATE.get('bid_aggr', {}).get(rg, 0.12)
    bid = int(expected_margin * aggr)
    bid = min(bid, 50000, max(1000, int(avail_cash * 0.02)))
    bid = max(0, bid)
    rec = False
    if bid > 0 and hh >= 8 and expected_margin > fee * 2.0:
        rec = True
    if bid > 0 and avail_cash < bid + (fee if rec else 0) + 100000:
        bid = max(0, avail_cash - (fee if rec else 0) - 100000)
        bid = int(min(bid, 50000))
    if bid <= 0:
        return 0, False, 0
    _STATE['prev_prop_est'][rg] = ac_est + hood_est
    _STATE['prev_prop_fee'][rg] = fee
    return int(bid), bool(rec), fee


def update_global_scale(r):
    sg = _STATE['stats_g']
    comp = sum(si(sg[ch].get('completed', 0)) for ch in CHANNELS)
    if comp < 25:
        return
    receipts = sum(si(sg[ch].get('receipts', 0)) for ch in CHANNELS)
    cost = sum(si(sg[ch].get('cost', 0)) for ch in CHANNELS)
    spend = sum(si(sg[ch].get('spend', 0)) for ch in CHANNELS)
    net_per = float(receipts - cost - spend) / float(max(1, comp))
    if net_per > 30000:
        target = 1.6
    elif net_per > 18000:
        target = 1.35
    elif net_per > 8000:
        target = 1.1
    elif net_per > 2000:
        target = 0.9
    elif net_per > 0:
        target = 0.75
    else:
        target = 0.5
    cur = _STATE.get('global_scale', 0.8)
    _STATE['global_scale'] = clamp(cur * 0.7 + target * 0.3, 0.35, 1.8)


def choose_pay(obs, rg, r):
    prev = _STATE['pay'].get(rg, 0)
    if r <= 1:
        _STATE['pay'][rg] = 0
        return 0
    rival = _STATE['rival_signal'].get(rg, 0)
    streak = _STATE['no_slot_streak'].get(rg, 0)
    target = prev
    if streak >= 1 and target < 2:
        target += 1
    if streak >= 3:
        target = 2
    if streak >= 1 and rival > target:
        target = rival
    if streak == 0 and target > 0 and _STATE['good_streak'].get(rg, 0) >= 2:
        target -= 1
    target = int(clamp(target, 0, 2))
    _STATE['pay'][rg] = target
    return target


def choose_staff(obs, rg, r, monthly, pay, avail_cash):
    if not monthly:
        return None
    reg = ((obs.get('regions') or {}).get(rg) or {})
    cur = reg.get('staff') or [0, 0]
    cur_fixed = si(cur[0], 0) if len(cur) > 0 else 0
    cur_partner = si(cur[1], 0) if len(cur) > 1 else 0
    streak = _STATE['no_slot_streak'].get(rg, 0)
    util = _STATE.get('last_util', {}).get(rg, 0.0)
    fixed_req = 0
    partner_req = 0
    guarantee_tier = 2
    # Only request staff after observed capacity shortage, because flex and shared
    # capacity are cheaper when available.
    if streak >= 1 and avail_cash > 800000:
        partner_req = 1
    if streak >= 2 and avail_cash > 2500000:
        partner_req = 2
    if streak >= 2 and avail_cash > 4000000:
        fixed_req = 1
    if streak >= 4 and avail_cash > 8000000:
        fixed_req = 2
    # Keep useful existing teams when utilization was high, until contract renewal.
    if cur_partner > 0 and util > 0.55 and avail_cash > 1000000:
        partner_req = max(partner_req, min(2, cur_partner))
    if cur_fixed > 0 and util > 0.70 and avail_cash > 5000000:
        fixed_req = max(fixed_req, min(2, cur_fixed))
    # Affordability check using guarantee tier 2.
    fixed_cost = fixed_req * 209 * 28 * 100
    partner_cost = partner_req * 220 * 4 * 100
    while fixed_req > 0 and fixed_cost + partner_cost > max(0, avail_cash - 2000000):
        if partner_req > 0:
            partner_req -= 1
        else:
            fixed_req -= 1
        fixed_cost = fixed_req * 209 * 28 * 100
        partner_cost = partner_req * 220 * 4 * 100
    return [int(fixed_req), int(partner_req), int(guarantee_tier)]


def apply_finance_limits(plans, obs, r, day):
    fin = obs.get('finance') or {}
    cash = max(0, si(fin.get('available_fen', 0), 0))
    media = max(0, si(obs.get('media_remaining_fen', 0), 0))
    days = 3 if (r % 2 == 1) else 4
    remaining_rounds = max(1, 53 - r)
    # reserve operating cash; staff guarantees are prepaid at sign time and handled separately.
    reserve = max(1500000, int(cash * 0.15))
    period_auth = 0
    audit_cost = 0
    property_cost = 0
    for rg in REGIONS:
        p = plans.get(rg) or {}
        b = p.get('budget') or {}
        period_auth += sum(max(0, si(v, 0)) for v in b.values()) * days
        if p.get('audit'):
            audit_cost += AUDIT_FEN
        bid = max(0, si(p.get('property_bid_fen', 0), 0))
        if bid > 0:
            property_cost += bid
            if p.get('property_recruitment'):
                pr = (((obs.get('regions') or {}).get(rg) or {}).get('property_recruiting') or {})
                property_cost += max(0, si(pr.get('recruiting_fee_fen', 8500), 8500))
    # Keep period advertising authorization aligned with the remaining media budget and horizon.
    media_allow = 0.0 if media <= 0 else max(20000.0, (max(0, media - property_cost) / float(remaining_rounds)) * 1.6)
    cash_allow = max(0.0, (cash - reserve - audit_cost - property_cost) * 0.80)
    scale = 1.0
    if period_auth > 0:
        scale = min(scale, media_allow / float(period_auth), cash_allow / float(period_auth))
    scale = clamp(scale, 0.0, 1.0)
    # Scale bids/audits if immediate obligations exceed available cash/media.
    if audit_cost + property_cost > cash - reserve:
        avail_for_bids = max(0, cash - reserve - audit_cost)
        bids_sum = sum(max(0, si((plans.get(rg) or {}).get('property_bid_fen', 0), 0)) for rg in REGIONS)
        if bids_sum > 0:
            bscale = max(0.0, min(1.0, avail_for_bids / float(bids_sum)))
            for rg in REGIONS:
                p = plans.get(rg) or {}
                if p.get('property_bid_fen', 0) > 0:
                    p['property_bid_fen'] = int(max(0, p['property_bid_fen'] * bscale))
                    if p['property_bid_fen'] <= 0:
                        p.pop('property_bid_fen', None)
                        p.pop('property_recruitment', None)
    if scale < 0.999:
        for rg in REGIONS:
            p = plans.get(rg) or {}
            b = p.get('budget') or {}
            p['budget'] = dict((ch, int(max(0, si(v, 0)) * scale)) for ch, v in b.items())
            p['cap'] = int(max(0, si(p.get('cap', 0)) * scale))
            if p.get('property_bid_fen', 0) > 0:
                p['property_bid_fen'] = int(max(0, p['property_bid_fen'] * max(0.35, scale)))
                if p['property_bid_fen'] <= 0:
                    p.pop('property_bid_fen', None)
                    p.pop('property_recruitment', None)
    # Ensure property bids are individually affordable in both cash and media.
    for rg in REGIONS:
        p = plans.get(rg) or {}
        bid = max(0, si(p.get('property_bid_fen', 0), 0))
        if bid <= 0:
            p.pop('property_bid_fen', None)
            p.pop('property_recruitment', None)
            continue
        fee = 0
        if p.get('property_recruitment'):
            pr = (((obs.get('regions') or {}).get(rg) or {}).get('property_recruiting') or {})
            fee = max(0, si(pr.get('recruiting_fee_fen', 8500), 8500))
        max_bid = max(0, min(cash - reserve, media - fee) - fee)
        if bid > max_bid:
            bid = max(0, max_bid)
            if bid <= 0:
                p.pop('property_bid_fen', None)
                p.pop('property_recruitment', None)
            else:
                p['property_bid_fen'] = int(bid)
    # Cap voucher sales when no capacity is available.
    for rg in REGIONS:
        p = plans.get(rg) or {}
        b = p.get('budget') or {}
        if p.get('cap', 0) > 0 and b.get('voucher', 0) <= 0:
            p['cap'] = 0
    # Global property bid cap: all bids plus recruiting fees must fit both cash and media.
    bid_total = 0
    fee_total = 0
    for rg in REGIONS:
        p = plans.get(rg) or {}
        bid_total += max(0, si(p.get('property_bid_fen', 0), 0))
        if p.get('property_recruitment'):
            pr = (((obs.get('regions') or {}).get(rg) or {}).get('property_recruiting') or {})
            fee_total += max(0, si(pr.get('recruiting_fee_fen', 8500), 8500))
    overall_allow = max(0, min(cash - reserve, max(0, media - fee_total)) - fee_total)
    if bid_total > overall_allow and bid_total > 0:
        bscale = overall_allow / float(bid_total)
        for rg in REGIONS:
            p = plans.get(rg) or {}
            if p.get('property_bid_fen', 0) > 0:
                p['property_bid_fen'] = int(max(0, p['property_bid_fen'] * bscale))
                if p['property_bid_fen'] <= 0:
                    p.pop('property_bid_fen', None)
                    p.pop('property_recruitment', None)


def decide(observation):
    obs = observation or {}
    r = si(obs.get('round', 1), 1)
    day = si(obs.get('day', 1), 1)
    monthly = bool(obs.get('monthly', False))
    if r <= 1 or r <= _STATE.get('last_round', 0) or not _STATE:
        reset_state()
    prepare_state()
    ensure_state()
    _STATE['last_round'] = r
    process_property_feedback(obs, r)
    add_recent(obs, r)
    process_audits(obs, r)
    update_global_scale(r)

    fin = obs.get('finance') or {}
    avail_cash = max(0, si(fin.get('available_fen', 0), 0))
    media_remaining = max(0, si(obs.get('media_remaining_fen', 0), 0))
    plans = {}
    metas = {}
    for rg in REGIONS:
        svc, cap, all_caps = choose_service_and_cap(obs, rg, r)
        quote = choose_quote(obs, rg, r, svc, cap)
        vquote = choose_voucher_quote(obs, rg, r, svc, quote)
        pay = choose_pay(obs, rg, r)
        reg = ((obs.get('regions') or {}).get(rg) or {})
        offers = offer_values(obs, rg)
        max_cpm = {}
        for ch in ('platform', 'voucher'):
            floor, supply = offers[ch]
            if floor > 0:
                max_cpm[ch] = max(1000, int(floor * 1.12) + 100)
            else:
                max_cpm[ch] = 1000 if supply > 0 else 0
        budgets = {}
        for ch in CHANNELS:
            budgets[ch] = update_budget(obs, rg, ch, svc, cap, r, max_cpm)
        cap_val = choose_cap(reg, cap, svc, r, rg)
        if budgets.get('voucher', 0) <= 0:
            cap_val = 0
        bid, rec, fee = property_decision(obs, rg, r, day, avail_cash, media_remaining)
        early = int(clamp(100 - 20 * _STATE['no_slot_streak'].get(rg, 0), 20, 100))
        if svc == 'home':
            products = {'platform': 'home', 'voucher': 'ac', 'community': 'ac', 'crm': 'ac'}
        elif svc == 'hood':
            products = {'platform': 'hood', 'voucher': 'hood', 'community': 'hood', 'crm': 'ac'}
        else:
            products = {'platform': 'ac', 'voucher': 'ac', 'community': 'ac', 'crm': 'ac'}
        staff = choose_staff(obs, rg, r, monthly, pay, avail_cash)
        plan = {
            'budget': {
                'platform': int(max(0, budgets.get('platform', 0))),
                'voucher': int(max(0, budgets.get('voucher', 0))),
                'community': int(max(0, budgets.get('community', 0))),
                'crm': int(max(0, budgets.get('crm', 0))),
            },
            'service': svc,
            'quote': int(quote),
            'voucher_quote': int(vquote),
            'valid_days': 14,
            'cap': int(max(0, cap_val)),
            'early': int(early),
            'pay': int(pay),
            'staff': staff,
            'products': products,
            'voucher_days': 'any',
            'max_cpm_fen': max_cpm,
            'audience': 'broad',
        }
        if cap.get('eff_jobs', 0) <= 0 or budgets.get('platform', 0) + budgets.get('voucher', 0) <= 0:
            if cap.get('eff_jobs', 0) <= 0:
                plan['budget'] = {'platform': 0, 'voucher': 0, 'community': 0, 'crm': 0}
                plan['cap'] = 0
        if bid > 0:
            plan['property_bid_fen'] = int(bid)
            plan['property_recruitment'] = bool(rec)
        # Optional paid audit: one per region after the first few rounds, if affordable.
        if r == 3 and not _STATE.get('audit_done', {}).get(rg, False):
            sp = _STATE['stats_r'][rg]['platform']
            sv = _STATE['stats_r'][rg]['voucher']
            imp = si(sp.get('impressions', 0)) + si(sv.get('impressions', 0))
            bk = si(sp.get('booked', 0)) + si(sv.get('booked', 0))
            if avail_cash > 2500000 and imp >= 300 and bk <= max(2, imp // 400):
                plan['audit'] = True
                _STATE.setdefault('audit_done', {})[rg] = True
        plans[rg] = plan
        metas[rg] = {'svc': svc, 'cap': cap, 'all_caps': all_caps}

    apply_finance_limits(plans, obs, r, day)
    # Final legality cleanup and state bookkeeping.
    for rg in REGIONS:
        p = plans[rg]
        if not monthly:
            p['staff'] = None
        else:
            st = p.get('staff')
            if not isinstance(st, list) or len(st) != 3:
                st = [0, 0, 0]
            p['staff'] = [max(0, si(st[0], 0)), max(0, si(st[1], 0)), int(clamp(si(st[2], 0), 0, 2))]
        if p.get('cap', 0) <= 0 and p.get('budget', {}).get('voucher', 0) <= 0:
            prods = p.get('products') or {}
            if isinstance(prods, dict):
                p['products'] = dict((k, v) for k, v in prods.items() if k in ('platform', 'community', 'crm'))
        if p.get('budget', {}).get('platform', 0) <= 0 and p.get('budget', {}).get('voucher', 0) <= 0:
            p.pop('max_cpm_fen', None)
        if p.get('property_bid_fen', 0) <= 0:
            p.pop('property_bid_fen', None)
            p.pop('property_recruitment', None)
        if p.get('audit') is False:
            p.pop('audit', None)
        _STATE['prev_budget'][rg] = dict(p['budget'])
        _STATE['prev_max_cpm'][rg] = dict(p.get('max_cpm_fen', {}))
        _STATE['prev_service'][rg] = p['service']
        cap_jobs = 1
        if rg in metas:
            cap_jobs = max(1, metas[rg]['cap']['cap_jobs'])
        _STATE['prev_cap_jobs'][rg] = cap_jobs
        _STATE['prev_bid'][rg] = max(0, si(p.get('property_bid_fen', 0), 0))
        _STATE['prev_bid_round'][rg] = r if si(p.get('property_bid_fen', 0), 0) > 0 else 0
    return plans

# ---------------------------------------------------------------------------
# Final overrides: responsive controller and conservative capacity economics.
# ---------------------------------------------------------------------------

_OLD_DECIDE = decide


def _ensure_snaps():
    _STATE.setdefault('round_snaps', dict((rg, dict((ch, []) for ch in CHANNELS)) for rg in REGIONS))
    _STATE.setdefault('snap_services', dict((rg, []) for rg in REGIONS))


def _record_snapshot(obs, r):
    _ensure_snaps()
    if r <= 1:
        return
    regs = obs.get('regions') or {}
    for rg in REGIONS:
        rec = ((regs.get(rg) or {}).get('recent') or {})
        svc = _STATE.get('prev_service', {}).get(rg, 'home')
        _STATE['snap_services'][rg].append(svc)
        for ch in CHANNELS:
            d = {}
            for key, prefix in FIELD_PREFIX:
                d[key] = si(rec.get(prefix + ch, 0), 0)
            arr = _STATE['round_snaps'][rg][ch]
            arr.append(d)
            if len(arr) > 8:
                del arr[:-8]
        if len(_STATE['snap_services'][rg]) > 8:
            del _STATE['snap_services'][rg][:-8]


def window_metrics(rg, ch, n=6):
    _ensure_snaps()
    arr = _STATE['round_snaps'].get(rg, {}).get(ch, [])[-n:]
    fields = ('completed', 'booked', 'no_slot', 'impressions', 'contacts', 'qualified', 'spend', 'receipts', 'cost')
    sums = dict((k, 0) for k in fields)
    for d in arr:
        for k in fields:
            sums[k] += si(d.get(k, 0), 0)
    c = max(1, sums['completed'])
    sums['margin'] = (sums['receipts'] - sums['cost']) / float(c)
    sums['net'] = (sums['receipts'] - sums['cost'] - sums['spend']) / float(c)
    sums['cpj'] = sums['spend'] / float(c)
    return sums


def shared_jobs_from_run(run, units):
    # Reserve one half-hour for travel between consecutive jobs in a run.
    if run < units:
        return 0
    return (run + 1) // (units + 1)


def capacity_info(obs, rg, r, service):
    reg = ((obs.get('regions') or {}).get(rg) or {})
    day0 = si(obs.get('day', 1), 1)
    days = 3 if (r % 2 == 1) else 4
    units = SERVICE_UNITS[service]
    roster = reg.get('shared_roster') or {}
    shared_jobs = 0
    for i in range(days):
        arr = roster.get(str(day0 + i)) or []
        for tech in arr:
            if service != 'ac' and not tech.get('can_hood'):
                continue
            fs = tech.get('free_slots') or ''
            for part in fs.split('0'):
                if part:
                    shared_jobs += shared_jobs_from_run(len(part), units)
    st = reg.get('staff') or [0, 0]
    fixed = si(st[0], 0) if len(st) > 0 else 0
    partner = si(st[1], 0) if len(st) > 1 else 0
    sats = 0
    for i in range(days):
        if ((day0 + i - 1) % 7) == 5:
            sats += 1
    # Not all flex workers are guaranteed to be free or hood-capable.
    flex_per_day = 3 if service == 'ac' else 2
    tech_days = fixed * days + partner * sats + flex_per_day * days
    per_day = 2 if service == 'ac' else 1
    tech_jobs = tech_days * per_day
    cap_jobs = shared_jobs + tech_jobs
    pending = si(reg.get('vouchers', 0), 0)
    pending_red = min(pending, int(math.ceil(pending * days / 14.0)))
    eff_jobs = max(0, cap_jobs - pending_red)
    return {'days': days, 'cap_jobs': cap_jobs, 'eff_jobs': eff_jobs,
            'shared_jobs': shared_jobs, 'tech_jobs': tech_jobs,
            'pending': pending, 'pending_red': pending_red,
            'sats': sats}


def choose_pay(obs, rg, r):
    prev = _STATE['pay'].get(rg, 0)
    if r <= 1:
        _STATE['pay'][rg] = 0
        return 0
    rival = _STATE['rival_signal'].get(rg, 0)
    streak = _STATE['no_slot_streak'].get(rg, 0)
    target = prev
    # Match the rival near the start; undercut by one tier if no shortage is visible.
    if streak == 0 and rival > 0:
        target = max(0, rival - 1)
    if streak >= 1:
        target = max(target, rival, prev + 1)
    if streak >= 2:
        target = max(target, min(2, rival + 1))
    if streak >= 3:
        target = 2
    if streak == 0 and _STATE['good_streak'].get(rg, 0) >= 3 and target > 0:
        target -= 1
    target = int(clamp(target, 0, 2))
    _STATE['pay'][rg] = target
    return target


def choose_staff(obs, rg, r, monthly, pay, avail_cash):
    if not monthly:
        return None
    reg = ((obs.get('regions') or {}).get(rg) or {})
    cur = reg.get('staff') or [0, 0]
    cur_fixed = si(cur[0], 0) if len(cur) > 0 else 0
    cur_partner = si(cur[1], 0) if len(cur) > 1 else 0
    streak = _STATE['no_slot_streak'].get(rg, 0)
    util = _STATE.get('last_util', {}).get(rg, 0.0)
    fixed_req = 0
    partner_req = 0
    guarantee_tier = 2
    if streak >= 1 and avail_cash > 800000:
        partner_req = 1
    if streak >= 2 and avail_cash > 2500000:
        partner_req = 2
    if streak >= 2 and avail_cash > 4000000:
        fixed_req = 1
    if streak >= 4 and avail_cash > 8000000:
        fixed_req = 2
    if cur_partner > 0 and util > 0.55 and avail_cash > 1000000:
        partner_req = max(partner_req, min(2, cur_partner))
    if cur_fixed > 0 and util > 0.70 and avail_cash > 5000000:
        fixed_req = max(fixed_req, min(2, cur_fixed))
    if r <= 1:
        if avail_cash > 3000000:
            partner_req = max(partner_req, 1)
    fixed_cost = fixed_req * 209 * 28 * 100
    partner_cost = partner_req * 220 * 4 * 100
    while fixed_req > 0 and fixed_cost + partner_cost > max(0, avail_cash - 2000000):
        if partner_req > 0:
            partner_req -= 1
        else:
            fixed_req -= 1
        fixed_cost = fixed_req * 209 * 28 * 100
        partner_cost = partner_req * 220 * 4 * 100
    if fixed_req == 0 and partner_req == 0:
        return [0, 0, 0]
    return [int(fixed_req), int(partner_req), int(guarantee_tier)]


def update_budget(obs, rg, ch, service, cap, r, max_cpm):
    offers = offer_values(obs, rg)
    prev = _STATE['budget_state'][rg].get(ch)
    if r <= 1 or prev is None:
        b = initial_budget(obs, rg, ch, service, max_cpm)
    else:
        m = window_metrics(rg, ch, 6)
        c = m['completed']
        if c >= 8:
            net = m['net']
            if net > 12000:
                f = 1.8
            elif net > 6000:
                f = 1.45
            elif net > 1500:
                f = 1.2
            elif net > 0:
                f = 1.05
            elif net > -3500:
                f = 0.70
            else:
                f = 0.30
        elif m['spend'] > 0:
            if m['booked'] > 0:
                f = 1.20
            elif m['impressions'] > 200:
                f = 0.75
            else:
                f = 0.90
        else:
            f = 1.0
        if m['booked'] > 0 and m['no_slot'] > max(2, int(0.12 * m['booked'])):
            f *= 0.50
        streak = _STATE['no_slot_streak'].get(rg, 0)
        if streak >= 3:
            f *= 0.30
        elif streak == 2:
            f *= 0.55
        elif streak == 1:
            f *= 0.78
        if cap['eff_jobs'] <= 0:
            f *= 0.20
        if ch == 'voucher' and cap['pending'] > cap['cap_jobs'] * 1.5:
            f *= 0.35
        b = max(0.0, prev * f)
        if c >= 15 and m['net'] < -8000:
            b = min(b, 300)
        if prev == 0 and c >= 8 and m['net'] > 0 and streak == 0:
            b = max(b, 1500)
    if ch in ('platform', 'voucher'):
        floor, supply = offers[ch]
        if supply <= 0:
            b = 0
        else:
            bid_cpm = max(1000, int(floor * 1.25) + 100) if floor > 0 else max(1000, max_cpm.get(ch, 1000))
            max_useful = bid_cpm * supply / 1000.0
            b = min(b, max_useful)
        abs_cap = 60000 if ch == 'platform' else 30000
    else:
        daily_max = offers[ch]
        if daily_max <= 0:
            b = 0
        else:
            b = min(b, daily_max)
        abs_cap = 40000
    b = int(clamp(b, 0, abs_cap))
    _STATE['budget_state'][rg][ch] = b
    return b


def choose_service_and_cap(obs, rg, r):
    caps = dict((svc, capacity_info(obs, rg, r, svc)) for svc in ('ac', 'hood', 'home'))
    # Base economics per completed job (conservative, fen).
    svc_margin = {'ac': 8000, 'hood': 11000, 'home': 30000}
    # Demand signal from rounds that actually advertised each service.
    _ensure_snaps()
    svcs = _STATE['snap_services'].get(rg, [])
    demand = {}
    for svc in ('ac', 'hood', 'home'):
        imp = 0
        book = 0
        arrp = _STATE['round_snaps'][rg]['platform']
        arrv = _STATE['round_snaps'][rg]['voucher']
        n = min(len(svcs), len(arrp), len(arrv))
        for i in range(n):
            if svcs[i] != svc:
                continue
            imp += si(arrp[i].get('impressions', 0)) + si(arrv[i].get('impressions', 0))
            book += (si(arrp[i].get('booked', 0)) + si(arrv[i].get('booked', 0)))
        rate = (book + 0.5) / float(imp + 4000.0)
        demand[svc] = rate * 10000.0
    avg = sum(demand.values()) / 3.0 if demand else 1.0
    prior = {'ac': 0.95, 'hood': 1.0, 'home': 1.12}
    best = 'ac'
    best_score = -1.0
    for svc in ('ac', 'hood', 'home'):
        mult = prior[svc]
        if avg > 0 and demand[svc] > 0:
            mult *= clamp(demand[svc] / avg, 0.65, 1.5)
        score = caps[svc]['eff_jobs'] * svc_margin[svc] * mult
        if score > best_score:
            best_score = score
            best = svc
    if best_score <= 0:
        best = 'ac'
    return best, caps[best], caps


def property_decision(obs, rg, r, day, avail_cash, media_remaining):
    if day % 14 != 1:
        return 0, False, 0
    reg = ((obs.get('regions') or {}).get(rg) or {})
    pr = reg.get('property_recruiting') or {}
    hh = max(0, si(pr.get('households_estimate', 0), 0))
    ac_est = max(0, si(pr.get('ac_estimate', 0), 0))
    hood_est = max(0, si(pr.get('hood_estimate', 0), 0))
    fee = max(0, si(pr.get('recruiting_fee_fen', 8500), 8500))
    if hh <= 0 and ac_est + hood_est <= 0:
        return 0, False, 0
    if avail_cash <= 200000 or media_remaining <= 200000:
        return 0, False, 0
    contract = reg.get('property_contract') or {}
    if si(contract.get('owner', 1), 1) == 0 and si(contract.get('until', 0), 0) >= day + 7:
        return 0, False, 0
    conv = _STATE.get('prop_conv', {}).get(rg, 0.15)
    pot_margin = ac_est * 10000 + hood_est * 13500
    if pot_margin <= 0:
        pot_margin = hh * 1200
    expected_margin = pot_margin * conv
    aggr = _STATE.get('bid_aggr', {}).get(rg, 0.30)
    bid = int(expected_margin * aggr)
    bid = int(clamp(bid, 3000, 250000))
    bid = min(bid, max(1000, int(avail_cash * 0.030)))
    if bid <= 0:
        return 0, False, 0
    rec = False
    if hh >= 3 and expected_margin > fee * 1.2:
        rec = True
    if avail_cash < bid + (fee if rec else 0) + 100000:
        bid = max(0, avail_cash - (fee if rec else 0) - 100000)
        bid = int(min(bid, 250000))
    if bid <= 0:
        return 0, False, 0
    _STATE['prev_prop_est'][rg] = ac_est + hood_est
    _STATE['prev_prop_fee'][rg] = fee
    return int(bid), bool(rec), fee


def apply_capacity_brake(plans, obs, r):
    # Limit platform/voucher budgets to what the region can actually clean.
    for rg in REGIONS:
        p = plans.get(rg) or {}
        svc = p.get('service', 'ac')
        cap = capacity_info(obs, rg, r, svc)
        budget = p.get('budget') or {}
        platform = max(0, si(budget.get('platform', 0)))
        voucher = max(0, si(budget.get('voucher', 0)))
        if cap['eff_jobs'] <= 0:
            budget['platform'] = 0
            budget['voucher'] = 0
            budget['community'] = 0
            budget['crm'] = 0
            p['cap'] = 0
            continue
        mp = window_metrics(rg, 'platform', 6)
        mv = window_metrics(rg, 'voucher', 6)
        spend = mp['spend'] + mv['spend']
        booked = mp['booked'] + mv['booked']
        if booked > 0 and spend > 0:
            cpb = float(spend) / float(booked)
        elif mp['impressions'] + mv['impressions'] > 300:
            cpb = 25000.0
        else:
            cpb = 14000.0
        cpb = clamp(cpb, 3000.0, 80000.0)
        desired = (cap['eff_jobs'] / float(max(1, cap['days']))) * cpb * 0.90
        cur = platform + voucher
        if cur > desired and cur > 0:
            sc = desired / float(cur)
            budget['platform'] = int(max(0, platform * sc))
            budget['voucher'] = int(max(0, voucher * sc))
        streak = _STATE['no_slot_streak'].get(rg, 0)
        if streak >= 2:
            budget['platform'] = int(budget.get('platform', 0) * 0.50)
            budget['voucher'] = int(budget.get('voucher', 0) * 0.50)
            p['cap'] = int(max(0, si(p.get('cap', 0)) * 0.50))
        if budget.get('voucher', 0) <= 0:
            p['cap'] = 0
        p['budget'] = budget


def decide(observation):
    obs = observation or {}
    r = si(obs.get('round', 1), 1)
    _record_snapshot(obs, r)
    plans = _OLD_DECIDE(obs)
    apply_capacity_brake(plans, obs, r)
    # Final post-brake cleanup.
    for rg in REGIONS:
        p = plans.get(rg)
        if not isinstance(p, dict):
            continue
        b = p.get('budget') or {}
        if b.get('platform', 0) <= 0 and b.get('voucher', 0) <= 0:
            p.pop('max_cpm_fen', None)
        if p.get('cap', 0) <= 0 and b.get('voucher', 0) <= 0:
            prods = p.get('products') or {}
            if isinstance(prods, dict):
                p['products'] = dict((k, v) for k, v in prods.items() if k in ('platform', 'community', 'crm'))
        if p.get('property_bid_fen', 0) <= 0:
            p.pop('property_bid_fen', None)
            p.pop('property_recruitment', None)
    return plans

# ---------------------------------------------------------------------------
# Last-mile robustness overrides.
# ---------------------------------------------------------------------------
_PREV_CHOOSE_SERVICE = choose_service_and_cap
_PREV_CHOOSE_STAFF = choose_staff
_PREV_UPDATE_BUDGET = update_budget
_PREV_FINAL_DECIDE = decide


def choose_service_and_cap(obs, rg, r):
    best, cap, allcaps = _PREV_CHOOSE_SERVICE(obs, rg, r)
    prev = _STATE.get('prev_service', {}).get(rg)
    if prev in allcaps and prev != best:
        margins = {'ac': 8000, 'hood': 11000, 'home': 30000}
        pe = allcaps[prev]['eff_jobs']
        be = allcaps[best]['eff_jobs']
        _ensure_snaps()
        svcs = _STATE['snap_services'].get(rg, [])
        zero_rounds = 0
        seen_imp = 0
        for i in range(max(0, len(svcs) - 4), len(svcs)):
            if svcs[i] != prev:
                continue
            imp = si(_STATE['round_snaps'][rg]['platform'][i].get('impressions', 0)) + si(_STATE['round_snaps'][rg]['voucher'][i].get('impressions', 0))
            bk = si(_STATE['round_snaps'][rg]['platform'][i].get('booked', 0)) + si(_STATE['round_snaps'][rg]['voucher'][i].get('booked', 0))
            if imp >= 500 and bk == 0:
                zero_rounds += 1
                seen_imp += imp
        if pe > 0:
            if zero_rounds >= 2 and seen_imp >= 1200:
                return best, cap, allcaps
            if r % 8 != 1:
                return prev, allcaps[prev], allcaps
            prev_score = pe * margins[prev]
            best_score = be * margins[best]
            if prev_score >= best_score * 0.55:
                return prev, allcaps[prev], allcaps
    return best, cap, allcaps


def choose_staff(obs, rg, r, monthly, pay, avail_cash):
    if not monthly:
        return None
    res = _PREV_CHOOSE_STAFF(obs, rg, r, monthly, pay, avail_cash)
    if r <= 1:
        # Partner teams only cover Saturdays and are low risk; avoid 28-day fixed guarantees at start.
        partner = 1 if avail_cash >= 3000000 else 0
        if isinstance(res, list) and len(res) == 3:
            partner = min(1, max(partner, int(res[1])))
        return [0, int(partner), 2 if partner else 0]
    return res


def update_budget(obs, rg, ch, service, cap, r, max_cpm):
    b = _PREV_UPDATE_BUDGET(obs, rg, ch, service, cap, r, max_cpm)
    arr = _STATE.get('round_snaps', {}).get(rg, {}).get(ch, [])[-4:]
    zero = [d for d in arr if si(d.get('spend', 0), 0) > 0 and si(d.get('booked', 0), 0) == 0]
    if len(zero) >= 2:
        if ch in ('platform', 'voucher'):
            imp = sum(si(d.get('impressions', 0), 0) for d in zero)
            if imp >= 400:
                b = min(b, 200)
            elif imp >= 100:
                b = min(b, int(max(0, b) * 0.30))
            else:
                b = min(b, int(max(0, b) * 0.55))
        else:
            sp = sum(si(d.get('spend', 0), 0) for d in zero)
            if sp >= 2000:
                b = 0
            elif sp > 0:
                b = min(b, 300)
    if len(zero) >= 3 and ch in ('platform', 'voucher'):
        b = min(b, 100)
    # Monthly-to-month reopening probe so changing seasons can be rediscovered.
    if b <= 0 and r % 8 == 1 and cap.get('eff_jobs', 0) > 0:
        offers = offer_values(obs, rg)
        if ch in ('platform', 'voucher'):
            floor, supply = offers[ch]
            if supply > 0:
                b = 1000
        elif offers[ch] > 0:
            b = 300
    b = int(max(0, b))
    _STATE['budget_state'][rg][ch] = b
    return b


def decide(observation):
    obs = observation or {}
    r = si(obs.get('round', 1), 1)
    plans = _PREV_FINAL_DECIDE(obs)
    for rg in REGIONS:
        p = plans.get(rg)
        if not isinstance(p, dict):
            continue
        b = p.get('budget') or {}
        offers = offer_values(obs, rg)
        # Fix advertising bids when there is no published floor price.
        mcp = p.get('max_cpm_fen')
        if isinstance(mcp, dict):
            for ch in ('platform', 'voucher'):
                if ch not in mcp:
                    continue
                floor, supply = offers[ch]
                if supply <= 0:
                    mcp.pop(ch, None)
                elif floor > 0:
                    mcp[ch] = max(1000, int(floor * 1.12) + 100)
                else:
                    mcp[ch] = 1000
            if mcp:
                p['max_cpm_fen'] = mcp
            else:
                p.pop('max_cpm_fen', None)
        # Endgame: vouchers cannot be redeemed after the last business day.
        if r >= 52:
            if 'voucher' in b:
                b['voucher'] = 0
            p['cap'] = 0
            for ch in ('platform', 'community', 'crm'):
                if ch in b:
                    b[ch] = int(max(0, b[ch]) * 0.5)
        if 0 < b.get('platform', 0) < 250:
            b['platform'] = 0
        if 0 < b.get('voucher', 0) < 400:
            b['voucher'] = 0
        if p.get('cap', 0) <= 0 and b.get('voucher', 0) <= 0:
            p['cap'] = 0
        if b.get('voucher', 0) <= 0:
            p['cap'] = 0
        # Synchronize controller memory with the actually submitted budgets/caps.
        _STATE['budget_state'][rg] = dict((ch, max(0, si(b.get(ch, 0), 0))) for ch in CHANNELS)
        _STATE['voucher_cap_state'][rg] = max(0, si(p.get('cap', 0), 0))
        _STATE['prev_budget'][rg] = dict((ch, max(0, si(b.get(ch, 0), 0))) for ch in CHANNELS)
        if b.get('platform', 0) <= 0 and b.get('voucher', 0) <= 0:
            p.pop('max_cpm_fen', None)
        if b.get('voucher', 0) <= 0:
            p['cap'] = 0
    return plans

# Final guardrails: keep voucher ad spend and sales cap consistent, and avoid
# long guarantee contracts in the final signing period.
_LAST_CHOOSE_STAFF = choose_staff


def choose_staff(obs, rg, r, monthly, pay, avail_cash):
    res = _LAST_CHOOSE_STAFF(obs, rg, r, monthly, pay, avail_cash)
    if not monthly or not isinstance(res, list) or len(res) != 3:
        return res
    if r >= 49:
        partner = 1 if res[1] > 0 else 0
        if avail_cash < 1500000:
            partner = 0
        return [0, int(partner), 0]
    return res


def decide(observation):
    obs = observation or {}
    r = si(obs.get('round', 1), 1)
    plans = _PREV_FINAL_DECIDE(obs)
    for rg in REGIONS:
        p = plans.get(rg)
        if not isinstance(p, dict):
            continue
        b = p.get('budget')
        if not isinstance(b, dict):
            continue
        if p.get('cap', 0) <= 0:
            b['voucher'] = 0
            p['cap'] = 0
        if p.get('budget', {}).get('voucher', 0) <= 0:
            p['cap'] = 0
        # Do not buy voucher impressions when there is no voucher cap.
        if b.get('voucher', 0) <= 0:
            p['cap'] = 0
        # Final post-guardrail sync.
        _STATE['budget_state'][rg] = dict((ch, max(0, si(b.get(ch, 0), 0))) for ch in CHANNELS)
        _STATE['voucher_cap_state'][rg] = max(0, si(p.get('cap', 0), 0))
        if b.get('platform', 0) <= 0 and b.get('voucher', 0) <= 0:
            p.pop('max_cpm_fen', None)
        if b.get('voucher', 0) <= 0:
            prods = p.get('products')
            if isinstance(prods, dict):
                p['products'] = dict((k, v) for k, v in prods.items() if k != 'voucher')
    return plans

# Final outer wrapper: enforce endgame and cross-field consistency after all
# prior controller layers have run.
_FINAL_INNER_DECIDE = decide


def decide(observation):
    obs = observation or {}
    r = si(obs.get('round', 1), 1)
    plans = _FINAL_INNER_DECIDE(obs)
    for rg in REGIONS:
        p = plans.get(rg)
        if not isinstance(p, dict):
            continue
        b = p.get('budget')
        if not isinstance(b, dict):
            continue
        if r >= 52:
            b['voucher'] = 0
            p['cap'] = 0
            for ch in ('platform', 'community', 'crm'):
                if ch in b:
                    b[ch] = int(max(0, si(b.get(ch, 0), 0)) * 0.5)
        if p.get('cap', 0) <= 0:
            b['voucher'] = 0
            p['cap'] = 0
        if b.get('voucher', 0) <= 0:
            p['cap'] = 0
        if b.get('platform', 0) <= 0 and b.get('voucher', 0) <= 0:
            p.pop('max_cpm_fen', None)
        if b.get('voucher', 0) <= 0:
            prods = p.get('products')
            if isinstance(prods, dict):
                p['products'] = dict((k, v) for k, v in prods.items() if k != 'voucher')
        if p.get('property_bid_fen', 0) <= 0:
            p.pop('property_bid_fen', None)
            p.pop('property_recruitment', None)
        _STATE['budget_state'][rg] = dict((ch, max(0, si(b.get(ch, 0), 0))) for ch in CHANNELS)
        _STATE['voucher_cap_state'][rg] = max(0, si(p.get('cap', 0), 0))
    return plans

# CRM activation guardrail: referral marketing has zero channel fee, so ensure
# it receives a small test budget once customers exist, even if the previous
# authorized budget was zero while the customer pool was still empty.
_PREV_UPDATE_BUDGET_FINAL = update_budget


def update_budget(obs, rg, ch, service, cap, r, max_cpm):
    b = _PREV_UPDATE_BUDGET_FINAL(obs, rg, ch, service, cap, r, max_cpm)
    if ch == 'crm' and b <= 0:
        reg = ((obs.get('regions') or {}).get(rg) or {})
        customers = si(reg.get('customers', 0), 0)
        st = _STATE['stats_r'][rg]['crm']
        offers = offer_values(obs, rg)
        daily_max = offers.get('crm', 0)
        if customers > 0 and si(st.get('spend', 0)) == 0 and daily_max > 0:
            b = int(min(daily_max, max(500, min(3000, customers * 60))))
            b = max(0, b)
            _STATE['budget_state'][rg][ch] = b
    return b

# Final max-CPM guardrail (outermost wrapper).
_OUTER_INNER_DECIDE = decide


def decide(observation):
    obs = observation or {}
    plans = _OUTER_INNER_DECIDE(obs)
    for rg in REGIONS:
        p = plans.get(rg)
        if not isinstance(p, dict):
            continue
        offers = offer_values(obs, rg)
        mcp = p.get('max_cpm_fen')
        if isinstance(mcp, dict):
            for ch in list(mcp.keys()):
                if ch not in ('platform', 'voucher'):
                    mcp.pop(ch, None)
                    continue
                floor, supply = offers[ch]
                if supply <= 0:
                    mcp.pop(ch, None)
                elif floor > 0:
                    mcp[ch] = max(1000, int(floor * 1.12) + 100)
                else:
                    mcp[ch] = 1000
            if mcp:
                p['max_cpm_fen'] = mcp
            else:
                p.pop('max_cpm_fen', None)
        b = p.get('budget') or {}
        if p.get('cap', 0) <= 0:
            b['voucher'] = 0
            p['cap'] = 0
        if b.get('voucher', 0) <= 0:
            p['cap'] = 0
            prods = p.get('products')
            if isinstance(prods, dict):
                p['products'] = dict((k, v) for k, v in prods.items() if k != 'voucher')
        if b.get('platform', 0) <= 0 and b.get('voucher', 0) <= 0:
            p.pop('max_cpm_fen', None)
    return plans
