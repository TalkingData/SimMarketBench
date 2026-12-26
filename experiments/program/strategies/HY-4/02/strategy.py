# Adaptive appliance-cleaning operating policy. Standard library only.
REGIONS = ('north', 'east', 'south', 'west')
CHANNELS = ('platform', 'voucher', 'community', 'crm')
SERVICES = ('ac', 'hood', 'home')
BASE = {'ac': 18900, 'hood': 24900, 'home': 54900}       # fen
MAT = {'ac': 1800, 'hood': 2400, 'home': 4500}           # fen
UNITS = {'ac': 3, 'hood': 4, 'home': 7}
FEE = {'platform': .10, 'voucher': .08, 'community': .04, 'crm': 0.0}
CORE_PIECE = (550, 730, 910)
FLEX_PIECE = (1800, 2500, 3500)
SHARED_BASE = (1600, 1780, 1960)
INIT_SERVICE = ('home', 'home', 'hood', 'ac')
OFFSETS = (-600, -200, 200, 600)
AUD_FEE = 18000


def _i(x, d=0):
    try:
        if isinstance(x, bool):
            return int(x)
        return int(x)
    except Exception:
        return d


def _f(x, d=0.0):
    try:
        if isinstance(x, bool):
            return float(int(x))
        return float(x)
    except Exception:
        return d


def _clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def _new_hist(ch):
    prior = {'platform': 4.0, 'voucher': 3.0, 'community': 5.0, 'crm': 7.0}[ch]
    return {'spend': 100000.0, 'completed': prior, 'net': 0.0,
            'booked': prior * 1.3, 'qualified': prior * 2.4,
            'contacts': prior * 5.0, 'issued': 3.0 if ch == 'voucher' else 0.0,
            'no_slot': 0.0, 'kept': prior, 'refund': 0.2, 'impressions': 0.0,
            'views': 0.0, 'no_show': 0.0, 'travel': 0.0, 'expired': 0.0}


def _new_state(i):
    return {'hist': {c: _new_hist(c) for c in CHANNELS},
            'svc': {c: {k: 2.0 for k in SERVICES} for c in CHANNELS},
            'service': INIT_SERVICE[i], 'offset': OFFSETS[i],
            'audience': 'broad' if i < 2 else 'intent',
            'last_service': INIT_SERVICE[i], 'last_offset': OFFSETS[i],
            'last_audience': 'broad' if i < 2 else 'intent',
            'service_since': 1, 'pay': 0, 'bid': 45000, 'bid_pending': False,
            'wins': 0, 'losses': 0, 'property_net': 0.0,
            'net_ewma': 0.0, 'spend_ewma': 0.0, 'desired_core': 0,
            'audit_price': 0.0, 'audit_slot': 0.0, 'audit_area': 0.0,
            'audit_service': 0.0, 'audit_trust': 0.0,
            'early': 30, 'last_no_show': 0.0,
             'jobs_shared': 0.0, 'jobs_core': 0.0, 'jobs_partner': 0.0, 'jobs_flex': 0.0}


S = {r: _new_state(i) for i, r in enumerate(REGIONS)}
G = {'round': 0, 'day': 1, 'cum_net': 0.0, 'net_ewma': 0.0,
     'wealth_prev': None, 'profit_scale': 1.0, 'audit_prev': 0, 'seen_audits': set(),
     'ev_service': {}, 'ev_offset': {}, 'ev_aud': {}, 'last_action': {},
     'stop': False}
for k in SERVICES:
    G['ev_service'][k] = {'spend': 100000.0, 'net': 0.0, 'completed': 4.0}
for k in OFFSETS:
    G['ev_offset'][k] = {'spend': 100000.0, 'net': 0.0, 'completed': 4.0}
for k in ('broad', 'intent'):
    G['ev_aud'][k] = {'spend': 100000.0, 'net': 0.0, 'completed': 4.0}


def _decay_dict(d, q):
    for v in d.values():
        if isinstance(v, dict):
            for k in list(v.keys()):
                if isinstance(v[k], (int, float)):
                    v[k] *= q


def _add_ev(ev, key, spend, net, completed):
    if key not in ev:
        ev[key] = {'spend': 50000.0, 'net': 0.0, 'completed': 2.0}
    d = ev[key]
    d['spend'] += spend
    d['net'] += net
    d['completed'] += completed


def _score_ev(ev, key):
    d = ev.get(key)
    if not d:
        return 0.0
    den = d['spend'] + 50000.0
    return .7 * (d['net'] / den) + .3 * (d['completed'] / den) * 22000.0


def _best_ev(ev, keys, default):
    best, bs = default, -1e9
    for k in keys:
        s = _score_ev(ev, k)
        # mild preference for information on rarely used arms
        d = ev.get(k, {})
        s += .025 * (100000.0 / (d.get('spend', 100000.0) + 100000.0))
        if s > bs:
            bs, best = s, k
    return best


def _apply_audits(obs):
    audits = obs.get('audits') or []
    if not isinstance(audits, list):
        return
    for a in audits:
        if not isinstance(a, dict):
            continue
        key = (a.get('region'), a.get('published_day'), a.get('sampled'), str(a.get('reasons'))[:200])
        if key in G['seen_audits']:
            continue
        G['seen_audits'].add(key)
        r = a.get('region')
        if r not in S:
            continue
        reasons = a.get('reasons') or {}
        if not isinstance(reasons, dict):
            continue
        st = S[r]
        for k, v in reasons.items():
            n = _f(v)
            kl = str(k).lower()
            if any(t in kl for t in ('price', 'quote', 'cost', 'expensive', 'budget', 'value',
                                     '价', '贵', '预算', '报价')):
                st['audit_price'] = .8 * st['audit_price'] + n
            elif any(t in kl for t in ('slot', 'schedule', 'time', 'appointment', 'availab',
                                      'capacity', '档', '时间', '排期', '约不')):
                st['audit_slot'] = .8 * st['audit_slot'] + n
            elif any(t in kl for t in ('area', 'scope', 'distance', 'region', 'coverage',
                                      'outside', '范围', '区域', '地址')):
                st['audit_area'] = .8 * st['audit_area'] + n
            elif any(t in kl for t in ('service', 'device', 'product', 'match', 'fit', 'type',
                                      '品类', '设备', '服务')):
                st['audit_service'] = .8 * st['audit_service'] + n
            elif any(t in kl for t in ('trust', 'reputation', 'brand', 'rival', 'competitor',
                                      '口碑', '信任', '同行')):
                st['audit_trust'] = .8 * st['audit_trust'] + n
        # keep signals from becoming permanent
        for kk in ('audit_price', 'audit_slot', 'audit_area', 'audit_service', 'audit_trust'):
            st[kk] *= .85


def _update(obs):
    G['round'] = _i(obs.get('round'), G['round'] + 1)
    G['day'] = _i(obs.get('day'), G['day'])
    _apply_audits(obs)
    for ev in (G['ev_service'], G['ev_offset'], G['ev_aud']):
        _decay_dict(ev, .90)
    regions = obs.get('regions') or {}
    if not isinstance(regions, dict):
        regions = {}
    fin = obs.get('finance') or {}
    wealth = _f(fin.get('cash_fen')) + _f(fin.get('receivable_fen')) - _f(fin.get('held_fen'))
    if G['wealth_prev'] is not None:
        dw = wealth - G['wealth_prev']
        G['net_ewma'] = .75 * G['net_ewma'] + .25 * dw
    G['wealth_prev'] = wealth
    period_net = 0.0
    for r in REGIONS:
        st = S[r]
        for kk in ('audit_price', 'audit_slot', 'audit_area', 'audit_service', 'audit_trust'):
            st[kk] *= .90
        reg = regions.get(r) or {}
        rec = reg.get('recent') or {}
        if not isinstance(rec, dict):
            rec = {}
        for c in CHANNELS:
            _decay_dict({c: st['hist'][c]}, .82)
        # Resolve the tender submitted at the preceding decision.
        if st['bid_pending']:
            won = _i(rec.get('property_won')) > 0
            if won:
                st['wins'] += 1
                st['bid'] = max(10000, int(st['bid'] * .80))
            else:
                st['losses'] += 1
                st['bid'] = min(180000, int(st['bid'] * 1.25) + 4000)
            pnet = -_f(rec.get('property_recruiting_fee_fen')) - _f(rec.get('property_entry_fen'))
            st['property_net'] += pnet
            if st['property_net'] < -200000 and won:
                st['bid'] = max(10000, int(st['bid'] * .65))
            elif st['property_net'] > 300000 and won:
                st['bid'] = min(240000, int(st['bid'] * 1.12) + 5000)
            st['bid_pending'] = False
        # Contract-specific receipts/costs arrive over several later rounds.
        st['property_net'] = .97 * st['property_net'] + .12 * (
            _f(rec.get('property_receipts_fen')) - _f(rec.get('property_cost_fen'))
            - _f(rec.get('property_recruiting_fee_fen')))
        tot_spend = 0.0
        tot_net = 0.0
        tot_completed = 0.0
        tot_issued = 0.0
        for c in CHANNELS:
            h = st['hist'][c]
            sp = _f(rec.get('spend_fen_' + c))
            comp = _f(rec.get('completed_' + c))
            rev = _f(rec.get('receipts_fen_' + c))
            cost = _f(rec.get('cost_fen_' + c))
            net = rev - cost - sp
            h['spend'] += sp
            h['completed'] += comp
            h['net'] += net
            h['booked'] += _f(rec.get('booked_' + c))
            h['qualified'] += _f(rec.get('qualified_' + c))
            h['contacts'] += _f(rec.get('contacts_' + c))
            h['no_slot'] += _f(rec.get('no_slot_' + c))
            h['kept'] += _f(rec.get('kept_' + c))
            h['refund'] += _f(rec.get('refund_' + c))
            h['impressions'] += _f(rec.get('impressions_' + c))
            h['views'] += _f(rec.get('area_views_' + c))
            h['no_show'] += _f(rec.get('no_show_' + c))
            h['travel'] += _f(rec.get('travel_units_' + c))
            svc = st['svc'][c]
            for k in SERVICES:
                svc[k] = .82 * svc[k] + (_f(rec.get('service_' + k)) / len(SERVICES)
                                          + .45 * _f(rec.get('booked_' + k)) / len(SERVICES))
            if c == 'voucher':
                h['expired'] += _f(rec.get('expired_voucher'))
                h['issued'] += _f(rec.get('issued_voucher'))
                tot_issued += _f(rec.get('issued_voucher'))
            tot_spend += sp
            tot_net += net
            tot_completed += comp
        for src in ('shared', 'core', 'partner', 'flex'):
            st['jobs_' + src] = .80 * st['jobs_' + src] + _f(rec.get('jobs_' + src))
        fixed = (_f(rec.get('core_guarantee_fen')) + _f(rec.get('partner_guarantee_fen'))
                 + _f(rec.get('property_entry_fen')))
        tot_net -= fixed
        st['net_ewma'] = .75 * st['net_ewma'] + .25 * tot_net
        st['spend_ewma'] = .75 * st['spend_ewma'] + .25 * tot_spend
        st['last_no_show'] = sum(_f(rec.get('no_show_' + c)) for c in CHANNELS)
        period_net += tot_net
        _add_ev(G['ev_service'], st['last_service'], tot_spend, tot_net, tot_completed)
        _add_ev(G['ev_offset'], st['last_offset'], tot_spend, tot_net, tot_completed)
        # Audience evidence is specifically associated with platform economics.
        hp = st['hist']['platform']
        _add_ev(G['ev_aud'], st['last_audience'],
                _f(rec.get('spend_fen_platform')),
                _f(rec.get('receipts_fen_platform')) - _f(rec.get('cost_fen_platform')) - _f(rec.get('spend_fen_platform')),
                _f(rec.get('booked_platform')))
        del hp
    period_net -= G['audit_prev']
    G['audit_prev'] = 0
    G['cum_net'] += period_net
    G['net_ewma'] = .75 * G['net_ewma'] + .25 * period_net
    # A wealth/earnings feedback loop protects the revolving cash balance.
    if wealth < 7000000:
        G['profit_scale'] = _clamp(.55 + .45 * wealth / 10000000., .45, 1.0)
    elif G['cum_net'] < -1500000:
        G['profit_scale'] = .78
    else:
        G['profit_scale'] = _clamp(1.0 + G['cum_net'] / 25000000. + G['net_ewma'] / 5000000., .75, 1.30)


def _windows(slots, L):
    jobs, run = 0, 0
    for ch in slots:
        if ch == '1':
            run += 1
        else:
            jobs += run // L
            run = 0
    jobs += run // L
    return jobs


def _capacity(reg, service):
    L = UNITS[service]
    roster = reg.get('shared_roster') or {}
    if not isinstance(roster, dict):
        roster = {}
    contract = reg.get('property_contract') or {}
    owner = _i(contract.get('owner'), 1) if isinstance(contract, dict) else 1
    reserved = reg.get('reserved_saturdays') or {}
    if not isinstance(reserved, dict):
        reserved = {}
    rdays = set(str(_i(k)) for k in reserved.keys())
    jobs = 0.0
    weekday_jobs = 0.0
    weekend_jobs = 0.0
    units = 0.0
    hood_units = 0.0
    wd_days = 0
    we_days = 0
    for dstr, techs in roster.items():
        d = _i(dstr, 0)
        is_we = (d % 7) in (0, 6)
        if is_we:
            we_days += 1
        else:
            wd_days += 1
        if isinstance(techs, dict):
            it = list(techs.items())
        elif isinstance(techs, (list, tuple)):
            it = list(enumerate(techs))
        else:
            it = []
        for key, t in it:
            if not isinstance(t, dict):
                continue
            slot_str = str(t.get('free_slots') or '')
            n = slot_str.count('1')
            reserved0 = (is_we and str(d) in rdays and str(key) == '0')
            if reserved0 and owner != 0:
                continue
            units += n
            if t.get('can_hood'):
                hood_units += n
            if service != 'ac' and not t.get('can_hood'):
                continue
            w = float(_windows(slot_str, L))
            if reserved0:
                w *= .60
            jobs += w
            if is_we:
                weekend_jobs += w
            else:
                weekday_jobs += w
    # Travel and existing-business transitions consume some apparent slots.
    jobs *= .84
    weekday_jobs *= .84
    weekend_jobs *= .84
    weekend = _f(reg.get('free_weekend_units'))
    extra = weekend / (L + .45)
    jobs += extra
    weekend_jobs += extra
    daily = jobs / 14.0
    return {'jobs14': jobs, 'daily': daily, 'shared_units': units,
            'shared_hood_units': hood_units, 'weekend_units': weekend,
            'weekday_jobs': weekday_jobs, 'weekend_jobs': weekend_jobs,
            'weekday_days': max(1, wd_days), 'weekend_days': max(1, we_days)}

def _kept_ratio(st, c):
    h = st['hist'][c]
    k, rr = h['kept'], h['refund']
    return _clamp(k / (k + rr + .001), .70, .99)


def _margin(reg, st, service, quote, pay, c):
    price = BASE[service] * quote / 10000.0
    if service == 'home':
        price *= .88  # some dual-machine leads are repriced as single-machine jobs
    dispatch = _f(reg.get('shared_dispatch_fen_per_halfhour'))
    factor = 1.0 / 3.0 if c == 'community' else 1.0
    shared = SHARED_BASE[pay] + max(0.0, dispatch) * factor
    labor = min(shared, FLEX_PIECE[pay])
    signed = reg.get('staff') or []
    if isinstance(signed, (list, tuple)) and len(signed) and _i(signed[0]) > 0:
        labor = min(labor, CORE_PIECE[pay])
    cost = MAT[service] + (UNITS[service] + .45) * labor + price * FEE[c]
    return price * _kept_ratio(st, c) - cost


def _caps(reg, max_cpm):
    offers = reg.get('ad_offers') or {}
    if not isinstance(offers, dict):
        offers = {}
    out = {}
    for c in ('platform', 'voucher'):
        o = offers.get(c) or {}
        di = _f(o.get('daily_impressions'))
        cpm = _f(max_cpm.get(c, 18000))
        out[c] = max(0.0, cpm * di / 1000.0)
    for c in ('community', 'crm'):
        o = offers.get(c) or {}
        out[c] = max(0.0, _f(o.get('daily_max_fen')))
    return out


def _max_cpm(reg, st):
    offers = reg.get('ad_offers') or {}
    if not isinstance(offers, dict):
        offers = {}
    out = {}
    for c in ('platform', 'voucher'):
        o = offers.get(c) or {}
        fl = max(0.0, _f(o.get('floor_cpm_fen')))
        h = st['hist'][c]
        roi = h['net'] / (h['spend'] + 50000.)
        mult = 1.10 if roi < .25 else 1.22
        # Never bid below the published floor; allow a premium to win supply.
        cpm = int(_clamp(fl * mult, fl, max(30000., fl * 1.30)))
        if fl <= 0:
            cpm = 18000
        out[c] = cpm
    return out


def _global_hist(c):
    d = {}
    for k in S[REGIONS[0]]['hist'][c]:
        d[k] = 0.0
    for r in REGIONS:
        h = S[r]['hist'][c]
        for k in d:
            d[k] += h.get(k, 0.)
    for k in d:
        d[k] /= 4.0
    return d

def _channel_weights(reg, st, service, quote, pay, vouchers, expired):
    caps = {}
    for c in CHANNELS:
        h, gh = st['hist'][c], _global_hist(c)
        den = .65 * h['spend'] + .35 * gh['spend'] + 40000.
        opf = (.65 * h['completed'] + .35 * gh['completed']) / den
        netroi = (.65 * h['net'] + .35 * gh['net']) / den
        margin = _margin(reg, st, service, quote, pay, c)
        gain = opf * margin - 1.0
        score = .58 * gain + .42 * netroi
        w = .08 + max(0.0, score) * 1.35
        ns = .65 * h['no_slot'] + .35 * gh['no_slot']
        bk = .65 * h['booked'] + .35 * gh['booked']
        w *= _clamp(1.0 - 1.4 * ns / (bk + 8.0), .45, 1.0)
        if c in ('platform', 'voucher'):
            vr = (.65 * h['views'] + .35 * gh['views']) / (.65 * h['impressions'] + .35 * gh['impressions'] + 1000.)
            if vr < .35:
                w *= .82
        if c == 'voucher':
            if h['expired'] > 3:
                w *= .75
            if vouchers > 18:
                w *= max(.25, 1.0 - vouchers / 40.)
            if expired > 2:
                w *= .65
        if c == 'crm' and _f(reg.get('customers')) > 0:
            w *= 1.08
        if c == 'community' and (reg.get('property_contract') or {}).get('owner') == 0:
            w *= 1.12
        caps[c] = max(.03, w)
    return caps


def _allocate(target, weights, caps):
    out = {c: 0.0 for c in CHANNELS}
    active = [c for c in CHANNELS if caps.get(c, 0) > 0]
    remaining = max(0.0, target)
    for _ in range(6):
        if remaining <= 1 or not active:
            break
        tw = sum(weights[c] for c in active)
        if tw <= 0:
            break
        base = remaining
        changed = False
        for c in list(active):
            room = max(0.0, caps[c] - out[c])
            want = min(room, base * weights[c] / tw, remaining)
            if want > 0:
                out[c] += want
                remaining -= want
                changed = True
            if out[c] >= caps[c] - .5:
                active.remove(c)
        if not changed:
            break
    return {c: int(max(0, out[c])) for c in CHANNELS}


def _cycle_factor(cat, day):
    if not isinstance(cat, dict):
        return 1.0
    idx = _f(cat.get('index'), 100.)
    end = _f(cat.get('window_end'), day)
    freshness = 1.0 - _clamp((day - end) / 35., 0., .7)
    return _clamp(1.0 + (idx / 100. - 1.) * .8 * freshness, .65, 1.4)


def _target_total(obs, caps_by_region, cap_info):
    fin = obs.get('finance') or {}
    day = _i(obs.get('day'), 1)
    days_left = max(1, 183 - day)
    media = max(0., _f(obs.get('media_remaining_fen')))
    avail = max(0., _f(fin.get('available_fen'), _f(fin.get('cash_fen'))))
    lag = _f(fin.get('current_lag_days'), 6.)
    maxlag = lag
    notices = fin.get('notices') or []
    if isinstance(notices, list):
        for nt in notices:
            if isinstance(nt, dict) and _f(nt.get('effective_day'), day) >= day:
                maxlag = max(maxlag, _f(nt.get('lag_days'), lag))
    bid_day = ((day - 1) % 14 == 0)
    monthly = bool(obs.get('monthly'))
    reserve = 1000000. + (1800000. if monthly else 0.) + (250000. if bid_day else 0.)
    cash_cap = max(0., avail - reserve * (1. + .06 * (maxlag - lag))) / max(5., maxlag + 3.)
    pace = media / days_left * (.85 + .50 * day / 182.)
    # Keep a media-utilization floor: early fixed costs must not cause a spiral.
    if day < 150 and avail > 4500000:
        pace = max(pace, 120000.)
    # Aggregate realized ROI and appointment pressure moderate the pace.
    regs = obs.get('regions') or {}
    pnet = 0.0
    pspend = 0.0
    nslot = 0.0
    pbooked = 0.0
    if isinstance(regs, dict):
        for rr in REGIONS:
            rc = (regs.get(rr) or {}).get('recent') or {}
            if not isinstance(rc, dict):
                rc = {}
            for cc in CHANNELS:
                sp = _f(rc.get('spend_fen_' + cc))
                pspend += sp
                pnet += (_f(rc.get('receipts_fen_' + cc)) - _f(rc.get('cost_fen_' + cc)) - sp)
                nslot += _f(rc.get('no_slot_' + cc))
                pbooked += _f(rc.get('booked_' + cc))
    # Smooth feedback avoids a low-spend spiral caused by one noisy receipt.
    z = pnet / (pspend + 150000.)
    G['roi_ewma'] = .85 * G.get('roi_ewma', 0.) + .15 * z
    roi_scale = _clamp(1.0 + .28 * G['roi_ewma'], .90, 1.15)
    # Contribution margin excluding fixed commitments is a clean marginal
    # profitability signal; sustained losses justify winding acquisition down.
    loss_scale = 1.0
    if G['round'] >= 5 and G['roi_ewma'] < -.30 and G['cum_net'] < -2500000:
        G['stop'] = True
        loss_scale = _clamp(.75 + 1.7 * G['roi_ewma'], .04, .35)
        if G['cum_net'] < -2000000:
            loss_scale *= .65
    slot_scale = _clamp(1.0 - .18 * nslot / (pbooked + 16.), .92, 1.0)
    lag_scale = _clamp(1.0 - .015 * (maxlag - lag), .92, 1.0)
    # conversion prior gives a capacity-denominated advertising ceiling
    opf = sum(_channel_weights(caps_by_region[r][0], S[r], caps_by_region[r][1],
                               caps_by_region[r][2], S[r]['pay'],
                               _f(caps_by_region[r][0].get('vouchers')),
                               _f((caps_by_region[r][0].get('recent') or {}).get('expired_voucher')))[c]
              * (.65 * S[r]['hist'][c]['completed'] + .35 * _global_hist(c)['completed'])
              / (.65 * S[r]['hist'][c]['spend'] + .35 * _global_hist(c)['spend'] + 40000.)
              for r in REGIONS for c in CHANNELS) / 16.0
    cap_jobs = sum(cap_info[r]['daily'] for r in REGIONS)
    capacity_cap = cap_jobs * .80 * 100.0 / max(opf, 1e-6)
    return min(pace * G['profit_scale'] * roi_scale * loss_scale * slot_scale * lag_scale
               * _cycle_factor(obs.get('category_cycle'), day),
               cash_cap, capacity_cap)


def _region_weights(obs, cap_info):
    regions = obs.get('regions') or {}
    heats, reps, caps = [], [], []
    for r in REGIONS:
        reg = regions.get(r) or {}
        heats.append(max(1., _f(reg.get('heat'), 100.)))
        reps.append(max(.05, _f(reg.get('reputation'), .8)))
        caps.append(max(.2, cap_info[r]['daily']))
    ah, ar, ac = sum(heats) / 4., sum(reps) / 4., sum(caps) / 4.
    ws = []
    for i, r in enumerate(REGIONS):
        st = S[r]
        prof = st['net_ewma'] / (st['spend_ewma'] + 80000.)
        w = (_clamp(heats[i] / ah, .45, 2.0) * _clamp(reps[i] / ar, .55, 1.8)
             * _clamp(.45 + .55 * caps[i] / ac, .45, 1.8)
             * _clamp(.75 + .35 * prof, .45, 1.7))
        ws.append(max(.05, w))
    z = sum(ws)
    return [min(.40, max(.10, w / z)) for w in ws]


def _staff_and_pay(obs, r, reg, st, cap_info, demand):
    if not obs.get('monthly'):
        return None, st['pay']
    fin = obs.get('finance') or {}
    avail = max(0., _f(fin.get('available_fen'), _f(fin.get('cash_fen'))))
    day = _i(obs.get('day'), 1)
    rec = reg.get('recent') or {}
    signal = _clamp(_i(rec.get('rival_pay_signal')), 0, 2)
    signed = reg.get('staff') or []
    core_signed = _i(signed[0]) if isinstance(signed, (list, tuple)) and signed else 0
    ns = sum(h['no_slot'] for h in st['hist'].values())
    recent_booked = sum(_f(rec.get('booked_' + c)) for c in CHANNELS)
    total_jobs = sum(st['jobs_' + k] for k in ('shared', 'core', 'partner', 'flex'))
    flex_share = st['jobs_flex'] / (total_jobs + 1.)
    ns_ratio = ns / (recent_booked + 5.)
    recent_jobs = sum(_f(rec.get('completed_' + c)) for c in CHANNELS)
    period_days = 3 if (day - 1) % 7 == 0 else 4
    utilization = recent_jobs / max(1., period_days * max(.4, cap_info['daily']))
    tight = (cap_info['daily'] < demand * .75 or ns_ratio > .12 or
             _f(reg.get('vouchers')) > 15 or utilization > .82)
    profitable = (G['cum_net'] > -1500000 or G['round'] < 8) and not (
        G['round'] >= 5 and G['roi_ewma'] < -.35)
    # Fixed guarantees are prepaid for 28 days: hire only with evidence of
    # demand pressure or a profitable, capacity-constrained operation.
    core = 0
    if day <= 141 and profitable and avail > 4500000:
        if tight or (utilization > .55 and st['net_ewma'] > -150000):
            core = 1
        if (avail > 12000000 and tight and utilization > .85 and
                st['net_ewma'] > 150000 and demand > 3):
            core = 2
        if (day <= 169 and utilization > .80 and st['net_ewma'] > 300000
                and G['cum_net'] > 0 and avail > 8000000):
            core = 1
        if G['round'] <= 2 and r in ('north', 'south') and avail > 7000000:
            core = 1
    if avail < 3500000:
        core = 0
    partner = 0
    if day <= 169 and profitable and avail > 4500000:
        weekend = cap_info['weekend_units']
        if (weekend < cap_info['shared_units'] * .22 or tight or
                (G['round'] <= 2 and r in ('east', 'west'))):
            partner = 1
    gtier = 0
    if st['desired_core'] > 0 and core_signed == 0 and core > 0 and tight:
        gtier = 1
    if signal >= 2 and tight and avail > 15000000 and st['net_ewma'] > 100000:
        gtier = 2
    pay = 0
    if (ns_ratio > .10 and flex_share < .18 and st['net_ewma'] > -300000):
        pay = 1
    if signal >= 1 and (tight or core_signed < core) and (st['net_ewma'] > -200000):
        pay = 1
    if ((signal >= 2 or flex_share < .06) and ns_ratio > .20 and tight
            and st['net_ewma'] > 300000):
        pay = 2
    st['desired_core'] = core
    return [core, partner, gtier], pay


def _tender(obs, r, reg, st, avail, media):
    day = _i(obs.get('day'), 1)
    if ((day - 1) % 14 != 0 or day > 169 or
            (G['round'] >= 5 and G['roi_ewma'] < -.35)):
        return 0, False
    pr = reg.get('property_recruiting') or {}
    est = max(0., _f(pr.get('ac_estimate'))) + max(0., _f(pr.get('hood_estimate')))
    hh = max(0., _f(pr.get('households_estimate')))
    base = _clamp(int((est + .15 * hh) * 2600.), 12000, 110000)
    if st['bid'] <= 0:
        st['bid'] = base
    bid = min(int(st['bid']), base * 2, int(base * .75))
    if st['property_net'] < -300000:
        bid = int(bid * .65)
    total_cap = min(avail * .10, media * .03)
    bid = min(bid, max(0, int(total_cap / 4.)))
    contract = reg.get('property_contract') or {}
    if contract.get('owner') == 0 and _f(contract.get('until')) >= day:
        bid = 0
    if bid < 5000:
        bid = 0
    return int(bid), bid > 0


def _audit_flags(obs, avail):
    rd = _i(obs.get('round'), 1)
    out = {r: False for r in REGIONS}
    if avail < 200000:
        return out, 0
    if rd == 1:
        for r in REGIONS:
            out[r] = True
    n = sum(1 for v in out.values() if v)
    return out, n


def _voucher_days(reg, cp, st):
    # Natural day 1 is Monday, hence days 6 and 7 of each week are the weekend.
    wd = cp['weekday_jobs'] / cp['weekday_days']
    we = cp['weekend_jobs'] / cp['weekend_days']
    h = st['hist']['voucher']
    press = h['no_slot'] / (h['booked'] + 5.)
    if we < .45 * wd and (press > .10 or h['expired'] > 2):
        return 'weekday'
    if wd < .35 * we and press > .12 and _f(reg.get('vouchers')) > 8:
        return 'weekend'
    return 'any'


def _product_map(reg, st, service, cp):
    # Channel-specific services are useful only when one product is clearly
    # preferred and the roster can actually perform it.
    hood_ok = (cp['shared_hood_units'] > .15 * cp['shared_units'] or
               cp['weekend_units'] > 20)
    out = {}
    for c in CHANNELS:
        sv = st['svc'][c]
        best = max(SERVICES, key=lambda k: sv[k])
        total = sum(sv.values()) + 1.
        if (best != service and sv[best] > 1.7 * sv[service] and
                sv[best] > .28 * total and sv[best] > 8.):
            if best != 'ac' and not hood_ok:
                continue
            out[c] = best
    return out


def _event_map(reg, st, cp, day):
    contract = reg.get('property_contract') or {}
    if isinstance(contract, dict) and contract.get('owner') == 0 and _f(contract.get('until')) >= day:
        return None
    if day > 169 or cp['daily'] < .75:
        return None
    site = _i(reg.get('tender_site'), 0)
    site = int(_clamp(site, 0, 74))
    slots = int(_clamp(cp['daily'] * 2.2, 2., 24.))
    # Allow several days for registrations but keep the visit within the roster.
    lead = int(_clamp(3 + (day % 3), 1, 6))
    minimum = int(_clamp(slots * .30, 2., 10.))
    return {'site': site, 'lead_days': lead, 'minimum': minimum, 'slots': slots}


def decide(observation):
    try:
        if not isinstance(observation, dict) or not isinstance(observation.get('regions'), dict):
            return {}
        _update(observation)
        if G.get('stop'):
            return {}
        obs = observation
        rd = _i(obs.get('round'), 1)
        day = _i(obs.get('day'), 1)
        regions = obs.get('regions') or {}
        fin = obs.get('finance') or {}
        avail = max(0., _f(fin.get('available_fen'), _f(fin.get('cash_fen'))))
        media = max(0., _f(obs.get('media_remaining_fen')))
        cap_info = {}
        choices = {}
        for i, r in enumerate(REGIONS):
            reg = regions.get(r) or {}
            st = S[r]
            # Balanced exploration for the first twelve decisions, then pooled UCB-like choice.
            block = (rd - 1) // 2
            if rd <= 12:
                service = SERVICES[(i + block) % 3]
                offset = OFFSETS[(i + block) % 4]
                audience = ('broad', 'intent')[(i + (block // 2)) % 2]
            else:
                service = _best_ev(G['ev_service'], SERVICES, st['service'])
                offset = _best_ev(G['ev_offset'], OFFSETS, st['offset'])
                audience = _best_ev(G['ev_aud'], ('broad', 'intent'), st['audience'])
                if (rd + i) % 17 == 0:
                    service = SERVICES[(SERVICES.index(service) + 1 + i) % 3]
                if (rd + i) % 19 == 0:
                    audience = 'broad' if audience == 'intent' else 'intent'
            if st['audit_service'] > 18 and rd > 6:
                service = SERVICES[(SERVICES.index(service) + 1) % 3]
            if st['audit_area'] > 18:
                audience = 'intent'
            if st['audit_price'] > 18:
                offset -= 250
            if st['audit_trust'] > 18:
                offset -= 200
            cp = _capacity(reg, service)
            # AC-only technicians cannot profitably absorb the dual/hood offer.
            if service != 'ac' and cp['shared_hood_units'] < .18 * cp['shared_units'] and cp['weekend_units'] < 20:
                service = 'ac'
                cp = _capacity(reg, service)
            rival = _f(reg.get('rival_quote'), 10000.)
            if rival < 3000:
                rival = 10000.
            rep = _f(reg.get('reputation'), .8)
            if rep > 1.5:
                rep /= 100.
            premium = int(_clamp((rep - .8) * 500., -200., 300.))
            quote = int(_clamp(rival + offset + premium, 7200, 13000))
            voucher_quote = int(_clamp(quote - 700 + int(st['audit_price'] * 4), 6700, 12500))
            staff, pay = _staff_and_pay(obs, r, reg, st, cp, max(1., cp['daily']))
            st['pay'] = pay
            cap_info[r] = cp
            choices[r] = (reg, st, service, offset, audience, quote, voucher_quote, staff)
        # Compute a global daily promotion ceiling, then apportion by region.
        packed = {r: (choices[r][0], choices[r][2], choices[r][5]) for r in REGIONS}
        target = _target_total(obs, packed, cap_info)
        rw = _region_weights(obs, cap_info)
        audits, naudit = _audit_flags(obs, avail)
        bid_day = ((day - 1) % 14 == 0)
        period_days = 3 if (day - 1) % 7 == 0 else 4
        period_days = max(1, min(period_days, 183 - day))
        action = {}
        for i, r in enumerate(REGIONS):
            reg, st, service, offset, audience, quote, voucher_quote, staff = choices[r]
            cp = cap_info[r]
            max_cpm = _max_cpm(reg, st)
            caps = _caps(reg, max_cpm)
            vouchers = _f(reg.get('vouchers'))
            rec = reg.get('recent') or {}
            expired = _f(rec.get('expired_voucher'))
            weights = _channel_weights(reg, st, service, quote, st['pay'], vouchers, expired)
            allocation = _allocate(target * rw[i], weights, caps)
            bid, recruit = _tender(obs, r, reg, st, avail, media)
            if bid:
                st['bid_pending'] = True
                fee = _f((reg.get('property_recruiting') or {}).get('recruiting_fee_fen'), 8500.)
                need = int((fee + 4000.) / period_days)
                allocation['community'] = max(allocation['community'], need)
            # Do not sell more vouchers than available service capacity can plausibly redeem.
            valid_days = 21 if day < 160 else (14 if day < 171 else 7)
            hv = st['hist']['voucher']
            sold_per_day = (hv['issued'] + .5) / (hv['spend'] + 50000.) * max(1., allocation['voucher'] * period_days) / period_days
            cap_tickets = int(_clamp(max(2., sold_per_day * 1.8), 0,
                                     max(0., cp['daily'] * .85 - vouchers / max(4., valid_days)) * 1.4 + 3))
            if allocation['voucher'] <= 0 or day > 175 or cp['daily'] < .7:
                cap_tickets = 0
            if expired > 3:
                cap_tickets = int(cap_tickets * .65)
            ns_total = sum(st['hist'][c]['no_slot'] for c in CHANNELS)
            bk_total = sum(st['hist'][c]['booked'] for c in CHANNELS)
            early_target = (42. - 6. * st['last_no_show'] + 30. * ns_total / (bk_total + 10.)
                            + 8. * (st['audit_slot'] > 18)
                            + 6. * (cp['weekend_units'] > cp['shared_units'] * .25))
            early = int(_clamp(.65 * st['early'] + .35 * early_target, 5, 75))
            st['early'] = early
            vdays = _voucher_days(reg, cp, st)
            prods = _product_map(reg, st, service, cp)
            event = _event_map(reg, st, cp, day)
            plan = {'budget': {c: int(max(0, allocation[c])) for c in CHANNELS},
                    'service': service,
                    'quote': int(quote),
                    'voucher_quote': int(voucher_quote),
                    'valid_days': valid_days,
                    'cap': int(cap_tickets),
                    'early': early,
                    'pay': int(_clamp(st['pay'], 0, 2)),
                    'staff': staff if obs.get('monthly') else None,
                    'max_cpm_fen': {c: int(max(0, max_cpm[c])) for c in ('platform', 'voucher')},
                    'audience': audience,
                    'voucher_days': vdays,
                    'property_recruitment': bool(recruit)}
            if bid > 0 and bid_day:
                plan['property_bid_fen'] = int(bid)
            elif bid_day:
                plan['property_bid_fen'] = 0
            if prods:
                plan['products'] = prods
            if audits[r]:
                plan['audit'] = True
            action[r] = plan
            st['last_service'] = service
            st['last_offset'] = offset
            st['last_audience'] = audience
            st['service'] = service
            st['offset'] = offset
            st['audience'] = audience
        G['audit_prev'] = naudit * AUD_FEE
        G['last_action'] = action
        return action
    except Exception:
        # A structurally valid no-op is preferable to an exception or an invalid plan.
        return {}
