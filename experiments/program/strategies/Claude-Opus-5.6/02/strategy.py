"""Adaptive strategy for the appliance-cleaning business task."""

DISTRICTS = ('north', 'east', 'south', 'west')
SERVICES = ('ac', 'hood', 'home')
CHANNELS = ('platform', 'voucher', 'community', 'crm')
BASE = {'ac': 18900, 'hood': 24900, 'home': 54900}
UNITS = {'ac': 3, 'hood': 4, 'home': 7}

_STATE = {'regions': {d: {'hist': [], 'last': None} for d in DISTRICTS}}


def _i(x, default=0):
    try:
        if x is None or isinstance(x, bool):
            return default
        return int(x)
    except Exception:
        return default


def _rec(region):
    r = region.get('recent')
    return r if isinstance(r, dict) else {}


def _add_history(name, rec, round_no):
    st = _STATE['regions'].setdefault(name, {'hist': [], 'last': None})
    if st.get('last') == round_no:
        return st
    st['last'] = round_no
    row = {}
    for ch in CHANNELS:
        row[ch] = {
            'imp': _i(rec.get('impressions_' + ch)),
            'contacts': _i(rec.get('contacts_' + ch)),
            'qualified': _i(rec.get('qualified_' + ch)),
            'booked': _i(rec.get('booked_' + ch)),
            'completed': _i(rec.get('completed_' + ch)),
            'kept': _i(rec.get('kept_' + ch)),
            'refund': _i(rec.get('refund_' + ch)),
            'spend': _i(rec.get('spend_fen_' + ch)),
            'receipts': _i(rec.get('receipts_fen_' + ch)),
            'cost': _i(rec.get('cost_fen_' + ch)),
            'no_slot': _i(rec.get('no_slot_' + ch)),
        }
    row['service'] = {s: _i(rec.get('service_' + s)) for s in SERVICES}
    row['booked_service'] = {s: _i(rec.get('booked_' + s)) for s in SERVICES}
    row['issued'] = _i(rec.get('issued_voucher'))
    row['expired'] = _i(rec.get('expired_voucher'))
    st['hist'].append(row)
    if len(st['hist']) > 8:
        st['hist'] = st['hist'][-8:]
    return st


def _totals(st, ch, window=6):
    out = {'imp': 0, 'contacts': 0, 'qualified': 0, 'booked': 0, 'kept': 0,
           'refund': 0, 'spend': 0, 'receipts': 0, 'cost': 0, 'no_slot': 0, 'rounds': 0}
    for row in st.get('hist', [])[-window:]:
        x = row.get(ch, {})
        any_data = any(x.get(k, 0) for k in ('imp', 'contacts', 'booked', 'spend', 'kept', 'receipts'))
        if any_data:
            out['rounds'] += 1
        for k in ('imp', 'contacts', 'qualified', 'booked', 'kept', 'refund', 'spend', 'receipts', 'cost', 'no_slot'):
            out[k] += x.get(k, 0)
    return out


def _shared_free(region, service):
    roster = region.get('shared_roster') or {}
    total = 0
    hood = 0
    for arr in roster.values():
        if not isinstance(arr, list):
            continue
        for a in arr:
            if not isinstance(a, dict):
                continue
            fs = a.get('free_slots') or ''
            n = sum(1 for c in str(fs) if c == '1')
            total += n
            if a.get('can_hood'):
                hood += n
    if service in ('hood', 'home'):
        total = min(total, hood)
    return total


def _capacity_jobs(region, service):
    free = _shared_free(region, service)
    staff = region.get('staff') or []
    fixed = _i(staff[0]) if len(staff) > 0 else 0
    partner = _i(staff[1]) if len(staff) > 1 else 0
    # fixed: 28 days x 8 slots; partner: 4 Saturdays x 8 slots
    contract_units = fixed * 28 * 8 + partner * 4 * 8
    return free // UNITS[service] + contract_units // UNITS[service]


def _choose_service(region, st):
    rec = _rec(region)
    heat = _i(region.get('heat'), 50)
    score = {s: 0.0 for s in SERVICES}
    for s in SERVICES:
        score[s] += 0.7 * _i(rec.get('service_' + s))
        score[s] += 0.4 * _i(rec.get('booked_' + s))
    score['ac'] += 0.35
    score['hood'] += 0.9
    score['home'] += 0.35
    if _capacity_jobs(region, 'home') < 2:
        score['home'] -= 2.0
    if _capacity_jobs(region, 'hood') < 2:
        score['hood'] -= 1.2
    if _capacity_jobs(region, 'ac') < 1:
        score['ac'] -= 2.0
    if heat >= 95:
        score['hood'] += 0.6
        score['home'] += 0.4
    elif heat < 55:
        score['ac'] += 0.6
    return max(SERVICES, key=lambda s: score[s])


def _choose_quote(region, st, round_no):
    rival = _i(region.get('rival_quote'), 10000)
    if rival <= 0:
        rival = 10000
    tot = _totals(st, 'platform', 5)
    conv = tot['booked'] / max(1, tot['qualified']) if tot['qualified'] else 0.0
    if tot['booked'] >= 2 and conv >= 0.15 and tot['no_slot'] == 0:
        q = int(rival * 1.03)
    elif tot['qualified'] >= 4 and tot['booked'] == 0:
        q = int(rival * 0.88)
    elif round_no > 4 and tot['spend'] > 0 and tot['contacts'] == 0:
        q = int(rival * 0.90)
    else:
        q = int(rival * 0.96)
    return max(7600, min(14000, q))


def _base_budget(floor, imps, target):
    b = int(floor * target / 1000.0)
    if imps > 0:
        b = min(b, max(0, int(imps * floor / 1000.0)))
    return max(0, b)


def _plan_region(obs, region, name, round_no, monthly, day):
    fin = obs.get('finance') or {}
    cash = _i(fin.get('cash_fen'), 0)
    avail = _i(fin.get('available_fen'), cash)
    media = _i(obs.get('media_remaining_fen'), 0)
    rec = _rec(region)
    st = _add_history(name, rec, round_no)
    offers = region.get('ad_offers') or {}

    service = _choose_service(region, st)
    quote = _choose_quote(region, st, round_no)
    voucher_quote = max(7600, min(14000, int(quote * 0.93)))

    # Voucher cap/validity: keep liability small and tighten after expiry.
    issued = _i(rec.get('issued_voucher'))
    expired = _i(rec.get('expired_voucher'))
    if round_no <= 2:
        cap = 5
    elif expired > 0 and issued > 0:
        cap = max(2, 10 - min(8, 5 * expired // max(1, issued)))
    elif issued > 0:
        cap = min(20, 8 + issued // 2)
    else:
        cap = 8
    cap = min(cap, max(5, _capacity_jobs(region, service) * 2))
    valid_days = 14

    budgets = {ch: 0 for ch in CHANNELS}
    p_tot = _totals(st, 'platform', 6)
    v_tot = _totals(st, 'voucher', 6)
    c_tot = _totals(st, 'community', 6)
    crm_tot = _totals(st, 'crm', 6)

    p_offer = offers.get('platform') or {}
    v_offer = offers.get('voucher') or {}
    p_floor = _i(p_offer.get('floor_cpm_fen'), 18000)
    v_floor = _i(v_offer.get('floor_cpm_fen'), 18000)
    p_imps = _i(p_offer.get('daily_impressions'), 0)
    v_imps = _i(v_offer.get('daily_impressions'), 0)

    # Platform: primary paid channel. Explore small, then scale on actual bookings.
    if round_no <= 1:
        budgets['platform'] = max(1000, min(15000, _base_budget(p_floor, p_imps, 1000)))
    elif p_tot['booked'] >= 1:
        if p_tot['no_slot'] > 0 or _capacity_jobs(region, service) < 3:
            target = 300
        else:
            target = min(6000, 1800 + 600 * p_tot['booked'])
        budgets['platform'] = max(1500, min(25000, _base_budget(p_floor, p_imps, target)))
    elif p_tot['contacts'] >= 5:
        budgets['platform'] = max(1500, min(12000, _base_budget(p_floor, p_imps, 700)))
    elif p_tot['imp'] >= 3000 and p_tot['contacts'] == 0:
        budgets['platform'] = 0
    else:
        budgets['platform'] = max(1500, min(12000, _base_budget(p_floor, p_imps, 700)))

    # Voucher: only after platform proves demand or voucher itself converts.
    if p_tot['booked'] >= 1 or v_tot['booked'] >= 1:
        if not (v_tot['rounds'] >= 2 and v_tot['spend'] > 0 and v_tot['booked'] == 0):
            budgets['voucher'] = max(800, min(5000, _base_budget(v_floor, v_imps, 180)))

    # Community: only with an active contract or proven community bookings.
    contract = region.get('property_contract') or {}
    contract_active = bool(contract) and _i(contract.get('owner'), 1) == 0 and _i(contract.get('until'), 0) >= day
    c_offer = offers.get('community') or {}
    c_dmax = _i(c_offer.get('daily_max_fen'), 0)
    if c_dmax > 0 and (contract_active or c_tot['booked'] >= 1):
        budgets['community'] = min(c_dmax, 8000 if contract_active else 3000)
    elif c_dmax > 0 and (round_no == 1 or (p_tot['rounds'] >= 4 and p_tot['spend'] > 0 and p_tot['contacts'] == 0 and round_no % 4 == 0)):
        # Periodic small community test if paid platform repeatedly gets no response.
        budgets['community'] = min(c_dmax, 2000)

    # CRM: zero channel fee, so use it whenever a customer pool exists.
    crm_offer = offers.get('crm') or {}
    crm_dmax = _i(crm_offer.get('daily_max_fen'), 0)
    customers = _i(region.get('customers'), 0)
    if customers > 0 and crm_dmax > 0:
        if crm_tot['booked'] >= 1:
            budgets['crm'] = min(crm_dmax, 20000)
        else:
            budgets['crm'] = min(crm_dmax, 5000)

    # Global safety: keep total daily authorization small relative to cash/media.
    total_b = sum(budgets.values())
    safe_daily = max(0, min(avail, media) // 100)
    safe_daily = min(safe_daily, 80000)
    if total_b > safe_daily and total_b > 0:
        scale = safe_daily / float(total_b)
        for ch in budgets:
            budgets[ch] = int(budgets[ch] * scale)
    if cash < 2000000:
        for ch in ('platform', 'voucher', 'community'):
            budgets[ch] = budgets[ch] // 2
    if cash < 500000:
        for ch in ('platform', 'voucher'):
            budgets[ch] = 0

    # No fixed/partner guarantees: they are long commitments and initial cash is limited.
    staff_plan = [0, 0, 0] if monthly else None

    # Conservative property bid on tender days only (days 1, 15, 29, ...).
    prop_fields = {}
    if (day - 1) % 14 == 0:
        pr = region.get('property_recruiting') or {}
        ac_est = _i(pr.get('ac_estimate'), 0)
        hood_est = _i(pr.get('hood_estimate'), 0)
        potential = ac_est * 6000 + hood_est * 9000
        if cash > 5000000 and media > 1000000 and potential >= 100000:
            bid = max(5000, min(30000, int(potential * 0.02)))
            prop_fields['property_bid_fen'] = bid
            prop_fields['property_recruitment'] = bool(potential >= 200000 and c_dmax > 0)

    plan = {
        'budget': budgets,
        'service': service,
        'quote': int(quote),
        'voucher_quote': int(voucher_quote),
        'valid_days': int(valid_days),
        'cap': int(cap),
        'early': 60 if p_tot['booked'] < 2 else 80,
        'pay': 0,
        'staff': staff_plan,
    }
    plan.update(prop_fields)

    # Ensure ad bidding can participate when a floor is above the default cap.
    mc = {}
    if p_floor > 0:
        mc['platform'] = min(60000, max(p_floor, int(p_floor * 1.15)))
    if v_floor > 0:
        mc['voucher'] = min(60000, max(v_floor, int(v_floor * 1.15)))
    if mc:
        plan['max_cpm_fen'] = mc

    return plan


def decide(observation):
    if not isinstance(observation, dict):
        return {}
    try:
        round_no = _i(observation.get('round'), 1)
        monthly = bool(observation.get('monthly'))
        day = _i(observation.get('day'), 1)
        regions = observation.get('regions') or {}
        action = {}
        for name in DISTRICTS:
            region = regions.get(name)
            if not isinstance(region, dict):
                region = {}
            action[name] = _plan_region(observation, region, name, round_no, monthly, day)
        return action
    except Exception:
        return {}
