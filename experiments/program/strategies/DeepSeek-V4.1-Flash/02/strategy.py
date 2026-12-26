DISTRICTS = ('north', 'east', 'south', 'west')
UNITS = {'ac': 3, 'hood': 4, 'home': 7}
FLEX_TECHS_PER_DAY = 2
INIT_LEVEL = 6000          # fen/day per district (60 yuan)
MIN_LEVEL = 800
MAX_LEVEL = 26000
STATE = {}


def _i(x, d=0):
    try:
        return int(x)
    except Exception:
        return d


def _nn(x):
    return max(0, _i(x))


def _clamp(x, lo, hi):
    x = int(x)
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _recent(reg):
    r = reg.get('recent') or {}
    return r if isinstance(r, dict) else {}


def _runs(s):
    best = 0
    cur = 0
    out = []
    for ch in s:
        if ch == '1':
            cur += 1
            if cur > best:
                best = cur
        else:
            if cur:
                out.append(cur)
                cur = 0
    if cur:
        out.append(cur)
    return out, best


def _jobs_from_slots(s, units):
    runs, _ = _runs(s)
    n = 0
    for r in runs:
        n += r // units
    return n


def _roster_keys(reg, seg_days):
    roster = reg.get('shared_roster') or {}
    if not isinstance(roster, dict):
        return []
    keys = []
    for k in roster.keys():
        try:
            keys.append(int(k))
        except Exception:
            pass
    keys.sort()
    return keys[:max(1, seg_days)]


def _shared_jobs(reg, seg_days, svc):
    units = UNITS.get(svc, 3)
    roster = reg.get('shared_roster') or {}
    total = 0
    for d in _roster_keys(reg, seg_days):
        techs = roster.get(str(d)) or roster.get(d) or []
        if not isinstance(techs, list):
            continue
        for t in techs:
            if not isinstance(t, dict):
                continue
            if svc != 'ac' and not bool(t.get('can_hood')):
                continue
            total += _jobs_from_slots(str(t.get('free_slots') or ''), units)
    return int(total)


def _service_capacity(reg, seg_days, svc):
    units = UNITS.get(svc, 3)
    keys = _roster_keys(reg, seg_days)
    shared = _shared_jobs(reg, seg_days, svc)
    flex = len(keys) * FLEX_TECHS_PER_DAY * (8 // units)
    staff = reg.get('staff') or [0, 0]
    try:
        fixed = max(0, int(staff[0]))
        partner = max(0, int(staff[1]))
    except Exception:
        fixed = partner = 0
    fixed_jobs = fixed * (8 // units) * len(keys)
    partner_jobs = 0
    for d in keys:
        if (d - 1) % 7 == 5:   # day 1 is Monday, Saturday is day 6 mod 7
            partner_jobs += partner * (8 // units)
    return int(shared + flex + fixed_jobs + partner_jobs)


def _weekend_scarce(reg):
    roster = reg.get('shared_roster') or {}
    if not isinstance(roster, dict):
        return False
    we = []
    wd = []
    for k, techs in roster.items():
        try:
            d = int(k)
        except Exception:
            continue
        units = 0
        if isinstance(techs, list):
            for t in techs:
                if isinstance(t, dict):
                    units += str(t.get('free_slots') or '').count('1')
        if (d - 1) % 7 in (5, 6):
            we.append(units)
        else:
            wd.append(units)
    if not we or not wd:
        return False
    return (sum(we) * len(wd)) < (sum(wd) * len(we) * 0.55)


def _service_choice(reg):
    recent = _recent(reg)
    booked = sum(_nn(recent.get(k)) for k in (
        'booked_platform', 'booked_voucher', 'booked_community', 'booked_crm'))
    customers = _nn(reg.get('customers'))
    heat = _i(reg.get('heat'))
    rep = float(reg.get('reputation') or 0)
    home_cap = _service_capacity(reg, 3, 'home')
    hood_cap = _service_capacity(reg, 3, 'hood')
    if home_cap >= 3 and heat >= 70 and customers >= 10 and rep >= 0.85 and booked >= 3:
        return 'home'
    if hood_cap >= 5 and heat >= 50 and customers >= 4:
        return 'hood'
    return 'ac'


def _quote_plan(reg, state):
    rival = _i(reg.get('rival_quote'), 10000)
    if rival <= 0:
        rival = 10000
    rep = float(reg.get('reputation') or 0)
    adj = _i(state.get('quote_adj'), -300)
    if rep >= 1.2:
        adj += 200
    elif rep >= 0.9:
        adj += 80
    q = _clamp(rival + adj, 8200, 14500)
    # Voucher is a modest discount but never a loss-leading price.
    vq = _clamp(q - 600, 8000, 13800)
    return int(q), int(vq)


def _update_region_state(reg, state):
    recent = _recent(reg)
    if not recent:
        return
    booked = sum(_nn(recent.get(k)) for k in (
        'booked_platform', 'booked_voucher', 'booked_community', 'booked_crm'))
    no_slot = sum(_nn(recent.get(k)) for k in (
        'no_slot_platform', 'no_slot_voucher', 'no_slot_community', 'no_slot_crm'))
    spend = sum(_nn(recent.get(k)) for k in (
        'spend_fen_platform', 'spend_fen_voucher', 'spend_fen_community', 'spend_fen_crm'))
    level = _i(state.get('level'), INIT_LEVEL)
    adj = _i(state.get('quote_adj'), -300)
    if no_slot > 0:
        level = level * 3 // 4
        adj += 200 + min(200, no_slot * 40)
    elif booked >= 4:
        level = min(MAX_LEVEL, level * 5 // 4)
        adj += 60
    elif booked >= 1:
        level = min(MAX_LEVEL, level * 11 // 10)
        adj += 20
    elif spend > 0:
        level = max(MIN_LEVEL, level * 2 // 3)
        adj -= 250
    state['level'] = _clamp(level, MIN_LEVEL, MAX_LEVEL)
    state['quote_adj'] = _clamp(adj, -1500, 1500)
    state['last_booked'] = booked
    state['last_no_slot'] = no_slot
    state['last_spend'] = spend


def _budget_level(obs, reg, state, seg_days, capacity_jobs):
    rnd = _i(obs.get('round'), 1)
    rounds = _i(obs.get('rounds'), 52) or 52
    day = _i(obs.get('day'), 1)
    if rnd >= rounds or day >= 179:
        return 0
    if capacity_jobs <= 0:
        return 0
    fin = obs.get('finance') or {}
    cash = _nn(fin.get('cash_fen'))
    avail = _nn(fin.get('available_fen'))
    media = _nn(obs.get('media_remaining_fen'))
    pot = min(cash, avail, media)
    if pot <= 0:
        return 0
    remaining_days = max(1, 183 - day)
    # Use at most 55% of currently spendable funds over the remaining horizon,
    # split across four districts. Revenue replenishes the pool when successful.
    safe = (pot * 55 // 100) // max(1, 4 * remaining_days)
    level = min(_i(state.get('level'), INIT_LEVEL), safe)
    return _clamp(level, 0, MAX_LEVEL)


def _supply_spend_cap(offer):
    if not isinstance(offer, dict):
        return 0
    im = _nn(offer.get('daily_impressions'))
    if im <= 0:
        return 0
    fl = _i(offer.get('floor_cpm_fen'))
    if fl <= 0:
        return 10 ** 12
    max_cpm = fl + max(fl // 8, 500)
    return max_cpm * im // 1000


def _alloc_budget(total, reg):
    total = _nn(total)
    if total <= 0:
        return {'platform': 0, 'voucher': 0, 'community': 0, 'crm': 0}
    offers = reg.get('ad_offers') or {}
    p_offer = offers.get('platform') or {}
    v_offer = offers.get('voucher') or {}
    c_offer = offers.get('community') or {}
    r_offer = offers.get('crm') or {}
    pcap = _supply_spend_cap(p_offer)
    vcap = _supply_spend_cap(v_offer)
    comm_max = _nn(c_offer.get('daily_max_fen'))
    crm_max = _nn(r_offer.get('daily_max_fen'))
    customers = _nn(reg.get('customers'))

    p = min(total * 52 // 100, pcap)
    v = min(total * 30 // 100, vcap)
    comm = min(total * 12 // 100, comm_max) if comm_max > 0 else 0
    crm = min(total * 6 // 100, crm_max) if customers > 0 and crm_max > 0 else 0

    # Move unused platform/voucher share to the other auction channel.
    used = p + v + comm + crm
    extra = max(0, total - used)
    add = min(extra, max(0, vcap - v))
    v += add
    extra -= add
    add = min(extra, max(0, pcap - p))
    p += add

    return {
        'platform': _clamp(p, 0, 10 ** 9),
        'voucher': _clamp(v, 0, 10 ** 9),
        'community': _clamp(comm, 0, 10 ** 9),
        'crm': _clamp(crm, 0, 10 ** 9),
    }


def _max_cpm(offer):
    if not isinstance(offer, dict):
        return 12000
    fl = _i(offer.get('floor_cpm_fen'))
    if fl <= 0:
        return 12000
    return int(fl + max(fl // 8, 500))


def _voucher_cap(level, capacity_jobs, seg_days, svc):
    if level <= 0 or capacity_jobs <= 0:
        return 0
    cap_budget = max(1, min(6, (level + 1999) // 2500))
    jobs_per_day = max(1, capacity_jobs // max(1, seg_days))
    cap = min(cap_budget, jobs_per_day)
    if svc == 'home':
        cap = min(cap, 2)
    return int(_clamp(cap, 0, 6))


def _staff_request(obs, reg, state, seg_days, svc):
    if not bool(obs.get('monthly')):
        return None
    recent = _recent(reg)
    booked = sum(_nn(recent.get(k)) for k in (
        'booked_platform', 'booked_voucher', 'booked_community', 'booked_crm'))
    no_slot = sum(_nn(recent.get(k)) for k in (
        'no_slot_platform', 'no_slot_voucher', 'no_slot_community', 'no_slot_crm'))
    prev_days = max(1, _i(state.get('last_days'), 4))
    demand_x10 = booked * 10 // prev_days
    units = UNITS.get(svc, 3)
    jobs_per_core = max(1, 8 // units)

    # Capacity without core/partner: shared free runs plus conservative flex availability.
    shared = _shared_jobs(reg, seg_days, svc)
    flex = seg_days * FLEX_TECHS_PER_DAY * (8 // units)
    base_x10 = (shared + flex) * 10 // max(1, seg_days)
    need_x10 = max(0, demand_x10 - base_x10 * 9 // 10)
    core = (need_x10 + jobs_per_core * 10 - 1) // (jobs_per_core * 10) if need_x10 > 0 else 0

    if no_slot > 0:
        core = max(core, 1)
    if no_slot >= 3:
        core = max(core, 2)
    if no_slot >= 7:
        core = max(core, 3)
    core = _clamp(core, 0, 3)

    fin = obs.get('finance') or {}
    usable = min(_nn(fin.get('cash_fen')), _nn(fin.get('available_fen')))
    weekend_free = _nn(reg.get('free_weekend_units'))
    partner = 0
    if no_slot > 0 or (booked >= 2 and weekend_free < 80 and usable > 1500000):
        partner = 1
    if no_slot >= 3 and weekend_free < 120 and usable > 3000000:
        partner = 2
    partner = _clamp(partner, 0, 2)

    # Guarantee exposure is prepaid for the full block. Keep it within one third
    # of currently usable cash and do not sign staff without recent demand.
    def guarantee_cost(c, p):
        return c * 523600 + p * 72000  # guarantee tier 1, fen

    while core + partner > 0 and guarantee_cost(core, partner) > usable // 3:
        if partner > 0:
            partner -= 1
        elif core > 0:
            core -= 1
    if booked <= 0 and no_slot <= 0:
        core = 0
        partner = 0

    tier = 0
    if core + partner > 0:
        tier = 1
        if (no_slot >= 3 or demand_x10 >= 80) and usable > 5000000:
            tier = 2
    return [int(core), int(partner), int(tier)]


def _is_tender_day(day):
    return day == 1 or (day >= 15 and (day - 1) % 14 == 0)


def _tender_fields(obs, reg, total_budget):
    day = _i(obs.get('day'), 1)
    if not _is_tender_day(day):
        return {}
    fin = obs.get('finance') or {}
    cash = _nn(fin.get('cash_fen'))
    avail = _nn(fin.get('available_fen'))
    media = _nn(obs.get('media_remaining_fen'))
    usable = min(cash, avail, media)
    if usable < 20000 or cash < 300000:
        return {'property_bid_fen': 0, 'property_recruitment': False}
    pr = reg.get('property_recruiting') or {}
    ac_est = _nn(pr.get('ac_estimate'))
    hood_est = _nn(pr.get('hood_estimate'))
    # Conservative potential contribution of the advertised three sites.
    potential = ac_est * 8000 + hood_est * 10000
    bid = 5000 + potential // 10
    bid = _clamp(bid, 5000, 120000)
    bid = min(bid, cash // 100, usable // 200)
    if bid < 3000:
        bid = 0
    recruit = bool(bid > 0 and total_budget >= 3000 and usable > 50000)
    return {'property_bid_fen': int(bid), 'property_recruitment': recruit}


def decide(observation):
    try:
        obs = observation if isinstance(observation, dict) else {}
        regions = obs.get('regions') or {}
        if not isinstance(regions, dict) or not regions:
            return {}
        rnd = _i(obs.get('round'), 1)
        if rnd == 1 or _i(obs.get('day'), 1) == 1:
            STATE.clear()
        seg_days = 3 if (rnd % 2 == 1) else 4
        monthly = bool(obs.get('monthly'))
        action = {}
        for name in DISTRICTS:
            reg = regions.get(name) or {}
            st = STATE.get(name)
            if not isinstance(st, dict):
                st = {'level': INIT_LEVEL, 'quote_adj': -300, 'last_days': 4}
                STATE[name] = st
            _update_region_state(reg, st)

            svc = _service_choice(reg)
            capacity = _service_capacity(reg, seg_days, svc)
            level = _budget_level(obs, reg, st, seg_days, capacity)
            budget = _alloc_budget(level, reg)
            quote, vquote = _quote_plan(reg, st)
            cap = _voucher_cap(level, capacity, seg_days, svc)
            if level <= 0:
                budget = {'platform': 0, 'voucher': 0, 'community': 0, 'crm': 0}
                cap = 0

            if monthly:
                staff = _staff_request(obs, reg, st, seg_days, svc)
            else:
                staff = None

            plan = {
                'budget': budget,
                'service': svc,
                'quote': int(quote),
                'voucher_quote': int(vquote),
                'valid_days': 14,
                'cap': int(cap),
                'early': 15 if _weekend_scarce(reg) else 25,
                'pay': 1,
                'staff': staff,
                'max_cpm_fen': {
                    'platform': _max_cpm((reg.get('ad_offers') or {}).get('platform') or {}),
                    'voucher': _max_cpm((reg.get('ad_offers') or {}).get('voucher') or {}),
                },
            }
            if _weekend_scarce(reg):
                plan['voucher_days'] = 'weekday'

            tender = _tender_fields(obs, reg, sum(budget.values()))
            if tender:
                plan.update(tender)

            action[name] = plan
            st['last_days'] = seg_days
        return action
    except Exception:
        return {}
