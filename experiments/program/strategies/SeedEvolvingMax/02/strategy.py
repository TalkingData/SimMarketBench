#!/usr/bin/env python3
"""Asset-light adaptive operator for the appliance-cleaning market."""

BASE = {'ac': 18900, 'hood': 24900, 'home': 54900}
MAT = {'ac': 1800, 'hood': 2400, 'home': 4500}
UNITS = {'ac': 3, 'hood': 4, 'home': 7}
CHANNELS = ('platform', 'voucher', 'community', 'crm')
REGIONS = ('north', 'east', 'south', 'west')
FEE = {'platform': 0.10, 'voucher': 0.08, 'community': 0.04, 'crm': 0.0}
SHARED = (1600, 1780, 1960)
FLEX = (1800, 2500, 3500)

M = {'day': None, 'prev_days': 3, 'last': {}, 'last_round': 0,
     'regions': {}, 'audit_round': {}, 'audit_count': {}, 'price_adj': {}}


def num(x, d=0):
    try:
        return int(x)
    except Exception:
        return d


def real(x, d=0.0):
    try:
        return float(x)
    except Exception:
        return d


def clip(x, a, b):
    return max(a, min(b, x))


def rnd25(x):
    return int(round(x / 25.0) * 25)


def region_mem(name):
    return M['regions'].setdefault(name, {
        'learned': -1, 'ch': {}, 'service_book': {}, 'aud': {},
        'bid_mult': 1.10, 'property_net': 0, 'pressure_streak': 0,
        'last_staff': None,
    })


def period_days(day):
    return 3 if (max(1, day) - 1) % 7 == 0 else 4


def roster_capacity(r, day, days):
    roster = r.get('shared_roster') if isinstance(r.get('shared_roster'), dict) else {}
    selected = []
    for k, v in roster.items():
        try:
            kn = int(k)
        except Exception:
            continue
        if day <= kn < day + days:
            selected.append((kn, v))
    if not selected:
        for k, v in roster.items():
            try:
                selected.append((int(k), v))
            except Exception:
                pass
        selected.sort()
        selected = selected[:days]
    reserved = r.get('reserved_saturdays') if isinstance(r.get('reserved_saturdays'), dict) else {}
    units = hood_units = 0
    feasible = {'ac': 0, 'hood': 0, 'home': 0}
    for kn, arr in selected:
        if not isinstance(arr, list):
            continue
        is_reserved = str(kn) in reserved or kn in reserved
        for idx, tech in enumerate(arr):
            if not isinstance(tech, dict):
                continue
            if is_reserved and idx == 0:
                continue
            slots = str(tech.get('free_slots', ''))
            n = slots.count('1')
            units += n
            can_hood = bool(tech.get('can_hood'))
            if can_hood:
                hood_units += n
            # Count complete free runs: seven isolated half-hours cannot serve
            # a double-machine clean requiring seven contiguous units.
            run = 0
            for ch in slots + '0':
                if ch == '1':
                    run += 1
                else:
                    if run >= 3:
                        feasible['ac'] += run // 3
                        if can_hood and run >= 4:
                            feasible['hood'] += run // 4
                            feasible['home'] += run // 7
                    run = 0
    return units, hood_units, feasible


def price_of(service, quote):
    return BASE[service] * max(0, quote) // 10000


def margin_model(service, quote, channel, pay, dispatch, tight, keep=0.94):
    service = service if service in BASE else 'home'
    rev = price_of(service, quote)
    # A refunded job still incurs material and labor.  The keep factor is the
    # expected retained share of revenue, not an assumption that costs vanish.
    retained_rev = int(rev * clip(keep, 0.70, 1.0))
    rate = FLEX[pay] if tight else SHARED[pay]
    if not tight:
        rate += dispatch // (3 if channel == 'community' else 1)
    units = UNITS[service]
    labor = units * rate
    travel = int(0.75 * rate)  # most jobs have no travel; allow for some
    fee = int(rev * FEE[channel])
    no_show = 250
    return max(0, retained_rev - MAT[service] - labor - travel - fee - no_show)


def update_learning(name, r, rnd):
    """Consume the previous period's receipt at most once per round."""
    mem = region_mem(name)
    if mem.get('learned') == rnd:
        return
    mem['learned'] = rnd
    rc = r.get('recent') if isinstance(r.get('recent'), dict) else {}
    if not rc:
        return
    prev = M['last'].get(name) or {}
    prev_days = max(1, M.get('prev_days', 3))
    bookings_all = 0
    slots_all = 0
    completed_all = 0
    refunds_all = 0
    for ch in CHANNELS:
        spend = max(0, num(rc.get('spend_fen_' + ch)))
        booked = max(0, num(rc.get('booked_' + ch)))
        completed = max(0, num(rc.get('completed_' + ch)))
        kept = max(0, num(rc.get('kept_' + ch)))
        refund = max(0, num(rc.get('refund_' + ch)))
        no_slot = max(0, num(rc.get('no_slot_' + ch)))
        contacts = max(0, num(rc.get('contacts_' + ch)))
        qualified = max(0, num(rc.get('qualified_' + ch)))
        impressions = max(0, num(rc.get('impressions_' + ch)))
        cost = max(0, num(rc.get('cost_fen_' + ch)))
        receipts = max(0, num(rc.get('receipts_fen_' + ch)))
        bookings_all += booked
        slots_all += no_slot
        completed_all += completed
        refunds_all += refund

        cm = mem['ch'].setdefault(ch, {
            'spend_ema': 0, 'cac_ema': 0, 'margin_ema': 0,
            'conv_ema': 0.35, 'refund_ema': 0.06, 'cost_job_ema': 0,
            'rev_kept_ema': 0, 'fail_rounds': 0, 'success_rounds': 0,
            'last_booked': 0, 'last_spend': 0, 'last_impressions': 0,
            'cpm_mult': 1.20,
        })
        cm['last_booked'] = booked
        cm['last_spend'] = spend
        cm['last_impressions'] = impressions
        if ch in ('platform', 'voucher') and rnd > 1:
            if impressions == 0:
                cm['cpm_mult'] = min(2.60, real(cm.get('cpm_mult'), 1.20) * 1.12)
            elif impressions < 80 * max(1, M.get('prev_days', 3)):
                cm['cpm_mult'] = min(2.60, real(cm.get('cpm_mult'), 1.20) * 1.05)
            elif impressions > 1000 * max(1, M.get('prev_days', 3)) and booked == 0:
                cm['cpm_mult'] = max(0.95, real(cm.get('cpm_mult'), 1.20) * 0.97)
        if spend:
            cm['spend_ema'] = 0.6 * cm['spend_ema'] + 0.4 * spend if cm['spend_ema'] else spend
        if booked and spend:
            cac = spend / booked
            cm['cac_ema'] = 0.55 * cm['cac_ema'] + 0.45 * cac if cm['cac_ema'] else cac
        if contacts >= 2:
            conv = booked / contacts
            cm['conv_ema'] = 0.6 * cm['conv_ema'] + 0.4 * conv
        if kept + refund >= 2:
            rr = refund / (kept + refund)
            cm['refund_ema'] = 0.65 * cm['refund_ema'] + 0.35 * rr
        if completed >= 2 and cost:
            cpj = cost / completed
            cm['cost_job_ema'] = 0.55 * cm['cost_job_ema'] + 0.45 * cpj if cm['cost_job_ema'] else cpj
        if kept >= 2 and receipts:
            rpk = receipts / kept
            if 3000 < rpk < 80000:
                cm['rev_kept_ema'] = 0.6 * cm['rev_kept_ema'] + 0.4 * rpk
        if booked == 0 and spend > 0:
            cm['fail_rounds'] += 1
        elif booked >= 2:
            cm['fail_rounds'] = max(0, cm['fail_rounds'] - 1)
            cm['success_rounds'] += 1

        if ch == 'platform':
            aud = str(prev.get('audience', 'broad'))
            am = mem['aud'].setdefault(aud, {'spend': 0, 'booked': 0, 'contacts': 0, 'n': 0})
            am['spend'] += spend
            am['booked'] += booked
            am['contacts'] += contacts
            am['n'] += 1

    for svc in BASE:
        n = max(0, num(rc.get('booked_' + svc)))
        old = mem['service_book'].get(svc, 0)
        mem['service_book'][svc] = 0.6 * old + 0.4 * n if old else float(n)

    pressure = slots_all + max(0, num(rc.get('expired_voucher')))
    if pressure >= 2:
        mem['pressure_streak'] += 1
    else:
        mem['pressure_streak'] = max(0, mem['pressure_streak'] - 1)

    if num(rc.get('property_won')) > 0:
        entry = num(rc.get('property_entry_fen'))
        if num(rc.get('property_kept')) > 0 or num(rc.get('property_receipts_fen')) > 0:
            pf = num(rc.get('property_receipts_fen')) - num(rc.get('property_cost_fen')) \
                 - entry - num(rc.get('property_recruiting_fee_fen'))
            mem['property_net'] = 0.65 * mem['property_net'] + 0.35 * pf if mem['property_net'] else pf
            if pf > 0:
                mem['bid_mult'] = min(1.8, mem['bid_mult'] * 1.12)
            else:
                mem['bid_mult'] = max(0.35, mem['bid_mult'] * 0.82)
    elif M.get('last', {}).get(name, {}).get('property_bid_fen', 0):
        # A lost auction is free.  Raise the shade only modestly; hard value
        # caps prevent chasing a bid beyond estimated contribution.
        mem['bid_mult'] = min(1.9, mem['bid_mult'] * 1.08)


def audit_pressure(obs, name):
    latest = None
    for a in obs.get('audits') or []:
        if not isinstance(a, dict) or a.get('region') != name:
            continue
        if latest is None or num(a.get('published_day')) >= num(latest.get('published_day')):
            latest = a
    if not latest:
        return 0.0, 0.0
    reasons = latest.get('reasons') if isinstance(latest.get('reasons'), dict) else {}
    sampled = max(1, num(latest.get('sampled'), 40))
    price = timing = 0
    for k, v in reasons.items():
        s = str(k).lower()
        n = max(0, num(v))
        if any(w in s for w in ('price', 'expensive', 'cost', 'quote', '贵', '价格', '报价')):
            price += n
        if any(w in s for w in ('time', 'slot', 'schedule', 'wait', '档期', '时间', '预约')):
            timing += n
    return price / sampled, timing / sampled


def choose_service(r, mem, rnd, tight, name):
    # Every region gets four openings of each main service.  Since the four
    # regions start at different points in the rotation, all three categories
    # are tested concurrently while each region also serves as its own control.
    rotations = (
        {'north': 'home', 'east': 'ac', 'south': 'hood', 'west': 'home'},
        {'north': 'ac', 'east': 'hood', 'south': 'home', 'west': 'ac'},
        {'north': 'hood', 'east': 'home', 'south': 'ac', 'west': 'hood'},
    )
    if rnd <= 12:
        return rotations[min(2, (rnd - 1) // 4)][name]

    sb = mem.get('service_book') or {}
    # Contribution priors reflect the documented list prices and labor.  The
    # observed booking EMAs are weighted more heavily once all tests have run.
    margin = {'ac': 6500, 'hood': 8500, 'home': 21000}
    units = UNITS
    prior = {'ac': 2.4, 'hood': 2.0, 'home': 1.8}
    scores = {}
    for svc in BASE:
        booked = max(0.0, real(sb.get(svc)))
        demand = prior[svc] + 3.0 * booked
        value = margin[svc]
        if tight:
            value = value * 7 // units[svc]
        scores[svc] = demand * value
    best = max(scores, key=scores.get)
    # Keep a small amount of ongoing exploration for changing seasonality.
    if rnd % 11 == 0:
        return {'north': 'ac', 'east': 'hood', 'south': 'home', 'west': 'ac'}[name]
    return best


def choose_audience(mem, rnd, name):
    # Crossover experiment in the first eight rounds: regions that saw broad
    # first now see intent and vice versa.  Afterwards use observed cost per
    # booking when both variants have enough evidence.
    a = mem.get('aud') or {}
    b = a.get('broad', {})
    i = a.get('intent', {})
    if b.get('n', 0) >= 2 and i.get('n', 0) >= 2:
        bb = b['spend'] / max(1, b['booked'])
        ii = i['spend'] / max(1, i['booked'])
        if b['booked'] >= 3 or i['booked'] >= 3:
            return 'broad' if bb <= ii * 1.05 else 'intent'
    if rnd <= 4:
        return 'intent' if name in ('north', 'south') else 'broad'
    if rnd <= 8:
        return 'broad' if name in ('north', 'south') else 'intent'
    return 'intent' if name in ('north', 'south') else 'broad'


def channel_budget(ch, initial, offer_daily, prev_budget, had_previous, cm, allow_cac,
                   hit_cap, no_slot_rate, refund_rate, end_factor, rnd):
    budget = float(prev_budget if had_previous else initial)
    spend = real(cm.get('last_spend'))
    booked = real(cm.get('last_booked'))
    cac = spend / booked if booked > 0 else (spend if spend > 0 else 0)
    cac_ema = real(cm.get('cac_ema')) or cac
    # Blend current and smoothed acquisition cost; zero-booked rounds are
    # informative only once enough money has been spent to expect a lead.
    if booked > 0:
        ratio = cac / max(1.0, allow_cac)
    elif spend > 0:
        ratio = 1.15 + 0.30 * min(6, real(cm.get('fail_rounds', 0)))
    else:
        ratio = 0.85

    if no_slot_rate > 0.45:
        factor = 0.58
    elif no_slot_rate > 0.22:
        factor = 0.78
    elif refund_rate > 0.16:
        factor = 0.82
    elif ratio <= 0.65 and hit_cap:
        factor = 1.22
    elif ratio <= 0.95:
        factor = 1.08 if hit_cap else 1.0
    elif ratio <= 1.20:
        factor = 0.96
    elif ratio <= 1.60:
        factor = 0.82
    else:
        factor = 0.66

    # Do not grow a channel whose authorized budget was not actually used.
    if spend > 0 and not hit_cap and ratio < 0.8:
        factor = min(factor, 1.0)
    budget *= factor

    # A small permanent test floor is useful early; later, clearly uneconomic
    # channels are allowed to reach zero and are retested occasionally.
    if rnd <= 8:
        floor = 1500
    elif rnd % 12 == 1:
        floor = 1200
    else:
        floor = 0
    if budget < floor and (initial > 0 or prev_budget > 0):
        budget = floor
    if budget < 500:
        budget = 0

    if ch in ('community', 'crm') and offer_daily > 0:
        budget = min(budget, offer_daily)
    budget *= end_factor
    return int(max(0, budget))


def property_bid(r, mem, available, media_left, day):
    if day % 14 != 1 or day >= 163 or available < 1800000:
        return 0
    pr = r.get('property_recruiting') if isinstance(r.get('property_recruiting'), dict) else {}
    ac = max(0, num(pr.get('ac_estimate')))
    hood = max(0, num(pr.get('hood_estimate')))
    households = max(0, num(pr.get('households_estimate')))
    # Registration categories overlap.  These conversion/margin priors are
    # deliberately conservative and include ongoing main-site activity.
    value = ac * 0.30 * 6500 + hood * 0.25 * 8500
    value *= 0.72  # overlap and registration-to-order attrition
    value += min(60000, households * 350)
    if value <= 0:
        value = 30000
    value = max(30000, value)
    cap = value * 0.52 * mem.get('bid_mult', 1.10)
    cap = min(cap, 450000, available * 0.025, media_left * 0.03)
    return int(max(0, cap // 100 * 100))


def staff_plan(r, mem, monthly, day, cash, pressure, vouchers, capacity_jobs, rnd):
    if not monthly:
        return None
    if day >= 160 or cash < 2200000:
        return [0, 0, 0]
    streak = mem.get('pressure_streak', 0)
    apply = (streak >= 2 or pressure >= 6 or vouchers > max(12, capacity_jobs * 2)
             or rnd == 1)
    if not apply:
        return [0, 0, 0]
    core = 0
    partner = 1
    if pressure >= 10 and vouchers >= 25 and cash > 4500000:
        core = 1
    if pressure >= 18 and cash > 7000000:
        partner = 2
    # Guarantee tier 0 is cheapest.  If a prior application produced no new
    # staff despite clear demand, improve the offer once.
    gtier = 0
    last = mem.get('last_staff') or {}
    if last.get('requested') and last.get('lost'):
        gtier = min(2, last.get('tier', 0) + 1)
    plan = [core, partner, gtier]
    mem['last_staff'] = {'core': core, 'partner': partner, 'tier': gtier,
                         'requested': bool(core or partner), 'round': rnd}
    return plan


def decide(obs):
    try:
        return _decide(obs)
    except Exception:
        return {}


def _decide(obs):
    if not isinstance(obs, dict):
        return {}
    regions_in = obs.get('regions')
    if not isinstance(regions_in, dict) or any(not isinstance(regions_in.get(n), dict) for n in REGIONS):
        return {}

    rnd = max(1, num(obs.get('round'), 1))
    day = max(1, num(obs.get('day'), 1))
    if rnd == 1 and M.get('last_round', 0) > 1:
        M.clear()
        M.update({'day': None, 'prev_days': 3, 'last': {}, 'last_round': 0,
                  'regions': {}, 'audit_round': {}, 'audit_count': {}, 'price_adj': {}})
    monthly = bool(obs.get('monthly'))
    days = period_days(day)
    if M.get('day') is not None and day > M['day']:
        M['prev_days'] = int(clip(day - M['day'], 1, 7))
    M['day'] = day
    M['last_round'] = rnd

    fin = obs.get('finance') if isinstance(obs.get('finance'), dict) else {}
    cash = max(0, num(fin.get('cash_fen'), 10000000))
    available = max(0, num(fin.get('available_fen'), cash))
    media_left = max(0, num(obs.get('media_remaining_fen'), 48000000))
    days_left = max(1, 183 - day)
    cycle = obs.get('category_cycle')
    index = num(cycle.get('index'), 100) if isinstance(cycle, dict) else 100
    demand_index = clip((max(40, index) / 100.0) ** 0.45, 0.78, 1.22)

    # Learn from the previous receipts before setting new authorizations.
    for name in REGIONS:
        update_learning(name, regions_in[name], rnd)

    cash_now = max(0, num(fin.get('cash_fen'), cash))
    receivable = max(0, num(fin.get('receivable_fen')))
    equity = cash_now + receivable
    costs_obj = fin.get('costs_fen') if isinstance(fin.get('costs_fen'), dict) else {}
    accrued_costs = sum(max(0, num(v)) for v in costs_obj.values())
    accounting_result = (num(fin.get('gross_completed_fen')) -
                         max(0, num(fin.get('posted_refund_fen'))) - accrued_costs)
    profit_factor = 1.0
    if equity < 7500000:
        profit_factor *= 0.45
    if equity < 6000000:
        profit_factor = 0.0
    if num(fin.get('gross_completed_fen')) > 2000000:
        if accounting_result < -3000000:
            profit_factor = min(profit_factor, 0.30)
        elif accounting_result < -1200000:
            profit_factor = min(profit_factor, 0.65)

    end_factor = 1.0

    plans = {}
    bids = {}
    audit_names = []
    guarantee_reserve = 0
    supply_marks = {}
    customer_marks = {}

    for name in REGIONS:
        r = regions_in[name]
        mem = region_mem(name)
        rc = r.get('recent') if isinstance(r.get('recent'), dict) else {}
        heat = clip(num(r.get('heat'), 50), 0, 120)
        rival = num(r.get('rival_quote'), 10000)
        if rival <= 0:
            rival = 10000
        reputation = real(r.get('reputation'), 1.0)
        customers = max(0, num(r.get('customers')))
        vouchers = max(0, num(r.get('vouchers')))
        dispatch = max(0, num(r.get('shared_dispatch_fen_per_halfhour')))
        roster_units, hood_units, feasible = roster_capacity(r, day, days)

        booked = sum(max(0, num(rc.get('booked_' + ch))) for ch in CHANNELS)
        completed = sum(max(0, num(rc.get('completed_' + ch))) for ch in CHANNELS)
        no_slot = sum(max(0, num(rc.get('no_slot_' + ch))) for ch in CHANNELS)
        refunds = sum(max(0, num(rc.get('refund_' + ch))) for ch in CHANNELS)
        kept = sum(max(0, num(rc.get('kept_' + ch))) for ch in CHANNELS)
        contacts = sum(max(0, num(rc.get('contacts_' + ch))) for ch in CHANNELS)
        last_staff = mem.get('last_staff') or {}
        if (last_staff.get('requested') and not last_staff.get('outcome_seen')
                and not monthly and rnd > last_staff.get('round', 0)):
            signed_now = r.get('staff') if isinstance(r.get('staff'), list) else [0, 0]
            got_core = num(signed_now[0]) if len(signed_now) > 0 else 0
            got_partner = num(signed_now[1]) if len(signed_now) > 1 else 0
            last_staff['lost'] = (got_core < num(last_staff.get('core')) or
                                  got_partner < num(last_staff.get('partner')))
            last_staff['outcome_seen'] = True

        pressure = no_slot + max(0, num(rc.get('expired_voucher')))
        no_slot_rate = no_slot / max(1.0, booked + no_slot)
        refund_rate = refunds / max(1.0, kept + refunds)
        tight = no_slot_rate > 0.20 or vouchers > max(8, roster_units * 0.7)

        price_reason, time_reason = audit_pressure(obs, name)
        if rnd == 1 and name not in M['price_adj']:
            M['price_adj'][name] = {'north': -250, 'east': 0, 'south': 250, 'west': 450}.get(name, 0)
        adj = M['price_adj'].get(name, 0)
        if rnd > 2:
            contacts = sum(max(0, num(rc.get('contacts_' + ch))) for ch in CHANNELS)
            qualified = sum(max(0, num(rc.get('qualified_' + ch))) for ch in CHANNELS)
            qrate = qualified / max(1, contacts)
            if no_slot_rate < 0.15 and contacts >= 12:
                if qrate < 0.30:
                    adj -= 50
                elif qrate > 0.58 and booked / max(1, qualified) > 0.45:
                    adj += 20
            if price_reason > 0.18:
                adj -= 75
            elif price_reason < 0.04 and qrate > 0.50:
                adj += 15
            if time_reason > 0.18 or no_slot_rate > 0.28:
                adj += 50
            if no_slot_rate < 0.05 and booked > completed * 1.3 and booked >= 4:
                adj += 25
        adj = int(clip(adj, -450, 350))
        M['price_adj'][name] = adj
        quote = rnd25(rival + adj + int(clip((reputation - 1.0) * 120, -100, 200)))
        quote = int(clip(quote, 8700, 12600))

        service = choose_service(r, mem, rnd, tight or hood_units < 5, name)
        if service == 'ac':
            quote = max(quote, 8900)
        discount = 1100
        if rnd <= 6:
            discount += {'north': -150, 'east': 150, 'south': 300, 'west': 0}.get(name, 0)
        if price_reason > 0.15:
            discount += 150
        if vouchers > 12 or no_slot_rate > 0.2:
            discount = 500
        voucher_quote = rnd25(quote - discount)
        voucher_quote = int(clip(voucher_quote, 7900, 12200))

        pay = 0
        if no_slot_rate > 0.25 or refund_rate > 0.10:
            pay = 2
        elif no_slot_rate > 0.12 or refund_rate > 0.065:
            pay = max(pay, 1)
        rival_signal = max(0, min(2, num(rc.get('rival_pay_signal'), 0)))
        if monthly and (pressure >= 2 or vouchers > 10):
            pay = max(pay, rival_signal)

        capacity_jobs = max(1.0, float(feasible.get(service, 1)))
        staff = staff_plan(r, mem, monthly, day, available if profit_factor > 0.20 else 0, pressure,
                           vouchers, capacity_jobs, rnd)
        if staff:
            guarantee_reserve += staff[0] * 462000 + staff[1] * 56000
            if staff[2] == 1:
                guarantee_reserve += staff[0] * 61600 + staff[1] * 16000
            elif staff[2] == 2:
                guarantee_reserve += staff[0] * 123200 + staff[1] * 32000

        heat_factor = clip(0.78 + heat / 160.0, 0.78, 1.45) * demand_index
        initials = {
            'platform': 14500,
            'voucher': 11500,
            'community': 12500,
            'crm': min(18000, 5000 + customers * 90) if customers >= 3 else 0,
        }
        offers = r.get('ad_offers') if isinstance(r.get('ad_offers'), dict) else {}
        prev = M['last'].get(name) or {}
        prev_budgets = prev.get('budget') if isinstance(prev.get('budget'), dict) else {}
        prev_cap = num(prev.get('cap'), -1)
        budgets = {}
        for ch in CHANNELS:
            offer = offers.get(ch) if isinstance(offers.get(ch), dict) else {}
            daily_max = max(0, num(offer.get('daily_max_fen')))
            initial = initials[ch] * heat_factor
            if ch in ('community', 'crm') and daily_max > 0:
                if rnd <= 4:
                    initial = daily_max
                else:
                    initial = min(max(initial, daily_max * 0.65), daily_max)
            cm = mem['ch'].get(ch, {})
            if not cm:
                cm = {'last_spend': 0, 'last_booked': 0, 'cac_ema': 0,
                      'refund_ema': 0.06, 'cost_job_ema': 0, 'rev_kept_ema': 0}
            keep = 1.0 - clip(real(cm.get('refund_ema'), 0.06), 0.02, 0.28)
            q_used = quote if ch != 'voucher' else voucher_quote
            model_m = margin_model(service, q_used, ch, pay, dispatch, tight, keep)
            # A home enquiry may be reconfirmed as either single service.
            # Underwrite CAC on a conservative mix rather than assuming every
            # lead becomes a full double-machine clean.
            if service == 'home':
                model_m = (0.35 * margin_model('home', q_used, ch, pay, dispatch, tight, keep) +
                           0.45 * margin_model('ac', q_used, ch, pay, dispatch, tight, keep) +
                           0.20 * margin_model('hood', q_used, ch, pay, dispatch, tight, keep))
            elif service == 'hood':
                model_m = (0.80 * model_m +
                           0.20 * margin_model('ac', q_used, ch, pay, dispatch, tight, keep))
            actual_cost = real(cm.get('cost_job_ema'))
            actual_rev = real(cm.get('rev_kept_ema'))
            if actual_cost > 0 and completed >= 2:
                observed_m = max(0, (actual_rev or price_of(service, quote) * keep) - actual_cost)
                allow_m = 0.6 * model_m + 0.4 * observed_m
            else:
                allow_m = model_m
            # Spend at most 42-55% of pre-ad contribution on acquisition.
            share = 0.55 if cm.get('success_rounds', 0) < 3 else 0.64
            # A served household has some probability of a later CRM or
            # referral order.  Count only a conservative expected fraction.
            repeat_value = 1200 if ch in ('platform', 'voucher') else 700
            allow_cac = max(1800, allow_m * share + repeat_value)
            had_previous = bool(prev_budgets) and ch in prev_budgets
            prev_b = max(0, num(prev_budgets.get(ch)))
            if (ch == 'voucher' and prev_b == 0 and prev_cap == 0 and
                    prev.get('voucher_supply_zero', False)):
                had_previous = False
            if (ch == 'crm' and prev_b == 0 and customers >= 3 and
                    num(prev.get('customers'), 0) < 3):
                budget_floor_crm = min(initial, 9000)
            else:
                budget_floor_crm = 0
            ch_no_slot = max(0, num(rc.get('no_slot_' + ch)))
            ch_booked = max(0, num(rc.get('booked_' + ch)))
            ch_kept = max(0, num(rc.get('kept_' + ch)))
            ch_refund = max(0, num(rc.get('refund_' + ch)))
            ch_no_slot_rate = ch_no_slot / max(1.0, ch_booked + ch_no_slot)
            ch_refund_rate = ch_refund / max(1.0, ch_kept + ch_refund)
            spend = max(0, num(rc.get('spend_fen_' + ch)))
            prev_days = max(1, M.get('prev_days', 3))
            hit_cap = prev_b > 0 and spend >= prev_b * prev_days * 0.78
            budgets[ch] = channel_budget(
                ch, initial, daily_max, prev_b, had_previous, cm, allow_cac,
                hit_cap, ch_no_slot_rate, ch_refund_rate, end_factor, rnd)
            if (ch == 'crm' and prev_b == 0 and customers >= 3 and
                    num(prev.get('customers'), 0) < 3):
                budgets[ch] = max(budgets[ch], int(budget_floor_crm * end_factor))

        # Voucher daily cap.  roster_units covers only shared labor; flex and
        # core are backup, so use a conservative share for coupon-originated
        # demand and subtract only part of the unredeemed backlog.
        period_capacity = max(1, int(feasible.get(service, 1)))
        # Up to three flex technicians can be offered per district/day, but
        # availability is uncertain.  Credit one average flex job per day,
        # then let no-slot receipts quickly retract the extra authorization.
        flex_jobs = days * (0.8 if pay < 2 else 1.1)
        voucher_room = (period_capacity + flex_jobs) * (0.68 if no_slot_rate < 0.15 else 0.32)
        voucher_room -= vouchers * 0.18
        cap = int(voucher_room / max(1, days) + 0.55)
        # If the previous cap sold out without unserved demand, allow one more
        # sale per day; actual fulfillment pressure remains the hard feedback.
        last_issued = max(0, num(mem.get('last_issued_vouchers')))
        prev_cap = max(0, prev_cap)
        if prev_cap > 0 and no_slot_rate < 0.08 and vouchers < period_capacity:
            if last_issued >= prev_cap * max(1, M.get('prev_days', 3)) * 0.75:
                cap += 1
        cap = int(clip(cap, 0, 8))
        if rnd <= 2:
            cap = min(max(cap, 1 if vouchers < 6 and pressure == 0 else 0), 5)
        if pressure >= 3:
            cap = max(0, cap - 1)
        voucher_supply_zero = cap <= 0
        supply_marks[name] = voucher_supply_zero
        customer_marks[name] = customers
        if cap == 0:
            budgets['voucher'] = 0
        elif budgets['voucher'] == 0 and not (rnd % 12 == 1):
            cap = 0

        valid_days = 14
        if day >= 168 or time_reason > 0.18 or no_slot_rate > 0.25:
            valid_days = 7
        elif vouchers == 0 and no_slot_rate < 0.05 and rnd > 6 and day < 150:
            valid_days = 21
        early = 70
        weekend_free = max(0, num(r.get('free_weekend_units')))
        voucher_days = 'any'
        if weekend_free < 16 and vouchers > max(6, weekend_free) and no_slot_rate > 0.12:
            voucher_days = 'weekday'
        travel = sum(max(0, num(rc.get('travel_units_' + ch))) for ch in CHANNELS)
        if travel > completed * 0.55 or no_slot_rate > 0.25:
            early = 25
        elif contacts > 0 and booked / max(1, contacts) < 0.10:
            early = 85

        contract = r.get('property_contract') if isinstance(r.get('property_contract'), dict) else {}
        own_contract = (num(contract.get('owner')) == 0 and
                        num(contract.get('until')) >= day and bool(contract))
        audience = choose_audience(mem, rnd, name)
        cpm_caps = {}
        for ch in ('platform', 'voucher'):
            offer = offers.get(ch) if isinstance(offers.get(ch), dict) else {}
            floor = max(1000, num(offer.get('floor_cpm_fen'), 18000))
            cm = mem['ch'].get(ch) or {}
            mult = clip(real(cm.get('cpm_mult'), 1.20), 1.0, 2.6)
            cpm_caps[ch] = int(clip(floor * mult, 0, 200000))

        p = {
            'budget': budgets,
            'service': service,
            'quote': int(quote),
            'voucher_quote': int(voucher_quote),
            'valid_days': int(valid_days),
            'cap': int(cap),
            'early': int(early),
            'pay': int(pay),
            'staff': staff,
            'products': {ch: service for ch in CHANNELS},
            'voucher_days': voucher_days,
            'audience': audience,
            'max_cpm_fen': cpm_caps,
        }
        if not own_contract:
            # Use the published tender location unless a rival currently holds
            # the main-site activity there.  Zero minimum avoids an unmet
            # registration threshold; labor availability limits appointments.
            event_site = int(clip(num(r.get('tender_site')), 0, 74))
            if contract and num(contract.get('owner')) == 1 and num(contract.get('until')) >= day:
                if event_site == num(contract.get('site'), -1):
                    event_site = (event_site + 1) % 75
            p['community_event'] = {
                'site': event_site,
                'lead_days': (5 - ((day - 1) % 7)) % 7 or 7,
                'minimum': 0,
                'slots': 40,
            }

        # One relatively cheap diagnostic per region after real contacts, then
        # only occasional follow-ups.  Never threaten immediate solvency.
        last_audit = M['audit_round'].get(name, -99)
        contacts_all = sum(max(0, num(rc.get('contacts_' + ch))) for ch in CHANNELS)
        audit_count = num(M.get('audit_count', {}).get(name))
        want_audit = (rnd >= 3 and rnd < 160 and rnd - last_audit >= 10 and
                      audit_count < 3 and contacts_all >= 6)
        if want_audit and profit_factor > 0.20 and available > 400000 + 18000 * (len(audit_names) + 1):
            p['audit'] = True
            audit_names.append(name)
            M['audit_round'][name] = rnd
            M.setdefault('audit_count', {})[name] = audit_count + 1

        bid = property_bid(r, mem, available, media_left, day) if profit_factor > 0.2 else 0
        if bid > 0:
            p['property_bid_fen'] = int(bid)
            p['property_recruitment'] = True
            bids[name] = bid
        plans[name] = p

    if monthly:
        def _guarantee(p):
            st = p.get('staff') or [0, 0, 0]
            tier = st[2] if len(st) > 2 else 0
            core = st[0] * (462000 + (0, 61600, 123200)[tier])
            partner = st[1] * (56000 + (0, 16000, 32000)[tier])
            return core + partner
        total_guarantee = sum(_guarantee(p) for p in plans.values())
        guarantee_cap = max(0, available * 0.33)
        if total_guarantee > guarantee_cap:
            for nm in REGIONS:
                st = plans[nm].get('staff')
                if st and st[1] > 0:
                    old = _guarantee(plans[nm])
                    st[1] = 0
                    total_guarantee -= old - _guarantee(plans[nm])
                    if total_guarantee <= guarantee_cap:
                        break
        if total_guarantee > guarantee_cap:
            for nm in REGIONS:
                st = plans[nm].get('staff')
                if st and st[0] > 0:
                    old = _guarantee(plans[nm])
                    st[0] = 0
                    total_guarantee -= old - _guarantee(plans[nm])
                    if total_guarantee <= guarantee_cap:
                        break

    # Research is optional and immediately payable.  Drop the newest audit
    # requests if all same-day commitments would leave too little liquidity.
    while audit_names and available < (guarantee_reserve + sum(bids.values()) +
                                       8500 * len(bids) + 18000 * len(audit_names) + 300000):
        nm = audit_names.pop()
        plans[nm].pop('audit', None)
        M['audit_round'][nm] = max(-99, rnd - 10)

    if len(plans) != 4:
        return {}

    if profit_factor < 1.0:
        for p in plans.values():
            for ch in CHANNELS:
                p['budget'][ch] = int(p['budget'][ch] * profit_factor)

    # National pacing: media cap is for the whole market, not each district.
    # Bid/audit/guarantee reserves are subtracted before scaling daily ads.
    audit_cost = 18000 * len(audit_names)
    bid_reserve = sum(bids.values())
    recruiting_reserve = 8500 * len(bids)
    due = fin.get('due_by_day_fen') if isinstance(fin.get('due_by_day_fen'), dict) else {}
    near_due = 0
    for k, v in due.items():
        try:
            if int(k) <= day + 7:
                near_due += max(0, num(v))
        except Exception:
            pass

    media_for_ads = max(0, media_left - bid_reserve - recruiting_reserve)
    media_daily_cap = media_for_ads / days_left * 1.18
    cash_for_ads = max(0, available - audit_cost - bid_reserve - recruiting_reserve -
                       guarantee_reserve - 1200000)
    cash_daily_cap = cash_for_ads / 30.0
    total_daily = sum(sum(p['budget'].values()) for p in plans.values())
    cap = max(0, min(media_daily_cap, cash_daily_cap))
    if total_daily > cap and total_daily > 0:
        f = cap / total_daily
        for p in plans.values():
            for ch in CHANNELS:
                p['budget'][ch] = int(p['budget'][ch] * f)

    # If several auctions would consume too much immediate cash, retain the
    # largest estimated bids but shrink the aggregate auction reserve.
    if bid_reserve > max(0, available * 0.08):
        f = max(0, available * 0.08) / bid_reserve
        for name, bid in list(bids.items()):
            nb = int(bid * f // 100 * 100)
            if nb <= 0:
                plans[name].pop('property_bid_fen', None)
                plans[name].pop('property_recruitment', None)
            else:
                plans[name]['property_bid_fen'] = nb

    # Per-district reopening markers were collected in this dictionary.
    for name in REGIONS:
        p = plans[name]
        M['last'][name] = {
            'budget': dict(p['budget']),
            'audience': p['audience'],
            'quote': p['quote'],
            'property_bid_fen': p.get('property_bid_fen', 0),
            'cap': p['cap'],
            'voucher_supply_zero': bool(supply_marks.get(name, False)),
            'customers': customer_marks.get(name, 0),
        }
    return plans
