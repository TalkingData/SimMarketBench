import json
import math

_KEYS = ('desk1', 'desk2', 'visit1', 'visit2', 'mail1', 'mail2')
_MODEL = (0, 0, 1, 1, 0, 1)
_HAND = (12, 12, 32, 32, 20, 20)
_S = {}


def _clip(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _r(x):
    if x >= 0:
        return int(x + 0.5)
    return -int(-x + 0.5)


def _init_state():
    if _S:
        return _S
    _S.update({
        'rev_clear': 1.00,
        'rev_review': 0.80,
        'extra_grp': [0.10, 0.02, 0.55, 0.10],
        'close_grp': [0.05, 0.05, 0.10, 0.10],
        'return_grp': [0.08, 0.05, 0.10, 0.10],
        'show_grp': [0.75, 0.75, 0.75, 0.75],
        'grade_mix': [[0.40, 0.35, 0.25] for _ in range(6)],
        'yield': [1.5] * 6,
        'organic': [0.0] * 6,
        'app_rate': [0.55] * 6,
        'book_rate': [0.80] * 6,
        'show_rate': [0.75] * 6,
        'willing_rate': [0.70] * 6,
        'report_leads_today': [0] * 6,
        'report_counts': [[0, 0, 0] for _ in range(6)],
        'report_contact_rate': 0.80,
        'check_ratio': 0.55,
        'last_contact_price': [1] * 6,
        'init': True,
    })
    return _S


def _channel(o, i):
    ch = o.get('channels') or {}
    v = ch.get(_KEYS[i])
    if isinstance(v, dict):
        return v
    return {}


def _peer_max(o, i):
    ch = _channel(o, i)
    p = ch.get('peer_yuan') or [[0, 0, 0], [0, 0, 0]]
    out = [0, 0, 0]
    for g in range(3):
        best = 0
        for r in range(min(2, len(p))):
            row = p[r]
            if isinstance(row, (list, tuple)) and len(row) > g:
                v = int(row[g])
                if v > best:
                    best = v
        out[g] = best
    return out


def _ws_val(o, model, grade):
    ws = o.get('wholesale') or [[0, 0, 0], [0, 0, 0]]
    try:
        v = int(ws[model][grade])
        if v < 0:
            return 0
        return v
    except Exception:
        return 0


def _group_factor(grp):
    pe = _clip(_S['extra_grp'][grp], 0.0, 1.0)
    return (1.0 - pe) * _S['rev_clear'] + pe * _S['rev_review']


def _group_cost(i, grp):
    return float(_HAND[i] + 15 + 14) + 20.0 + 300.0 * _S['return_grp'][grp]


def _group_maxpays(o, i, grp):
    m = _MODEL[i]
    fac = _group_factor(grp)
    cost = _group_cost(i, grp)
    out = [0, 0, 0]
    for g in range(3):
        w = _ws_val(o, m, g)
        gross = w * fac
        fee = _r(gross * 0.015)
        net = gross - fee
        target = 8.0 + 0.002 * w
        mp = net - cost - target
        if mp < 0:
            mp = 0
        out[g] = int(mp)
    return out


def _normalize_table(des):
    a = int(des[0])
    b = int(des[1])
    c = int(des[2])
    if a < 0:
        a = 0
    if b < 0:
        b = 0
    if c < 0:
        c = 0
    base = min(a, b, c)
    if base <= 0:
        return None
    add_a = a - base
    add_b = b - base
    if add_a < 0:
        add_a = 0
    if add_b < 0:
        add_b = 0
    if base == 0 and add_a == 0 and add_b == 0:
        return None
    return [int(base), int(add_a), int(add_b)]


def _desired_table(o, i, grp):
    maxp = _group_maxpays(o, i, grp)
    peer = _peer_max(o, i)
    des = [0, 0, 0]
    for g in range(3):
        mp = maxp[g]
        if mp <= 0:
            des[g] = 0
            continue
        tgt = max(1, int(mp * 0.88))
        pm = peer[g]
        if pm > 0 and pm + 1 < tgt:
            tgt = pm + 1
        des[g] = tgt
    return _normalize_table(des)


def _table_max_pay(t):
    if not t:
        return 0
    base = t[0]
    return base + max(t[1], t[2])


def _update_receipt(o):
    rec = o.get('receipt') or {}
    if not rec:
        return
    panel = rec.get('panel') or []
    flow = rec.get('flow') or []
    lots = rec.get('lots') or []
    used_reports = list(_S['report_leads_today'])

    for i in range(6):
        p = panel[i] if i < len(panel) else []
        if isinstance(p, (list, tuple)) and len(p) >= 15:
            pos = int(p[0])
            contacts = int(p[1])
            checks = int(p[2])
            apps = int(p[4])
            if contacts > 0:
                if pos > 0:
                    raw = contacts / float(pos)
                    org_part = 0.25 * _S['organic'][i] / max(1.0, float(pos))
                    imp = _clip(raw - org_part, 0.1, 50.0)
                    _S['yield'][i] = 0.8 * _S['yield'][i] + 0.2 * imp
                else:
                    org = _clip(float(contacts), 0.0, 500.0)
                    _S['organic'][i] = 0.7 * _S['organic'][i] + 0.3 * org
                wr = _clip(p[2] / float(contacts), 0.05, 1.0)
                _S['willing_rate'][i] = 0.8 * _S['willing_rate'][i] + 0.2 * wr
            eligible = max(0, contacts - checks) + used_reports[i]
            if eligible > 0:
                ar = _clip(apps / float(eligible), 0.0, 1.5)
                _S['app_rate'][i] = 0.8 * _S['app_rate'][i] + 0.2 * ar
            if apps > 0:
                br = _clip(p[11] / float(apps), 0.0, 1.2)
                _S['book_rate'][i] = 0.8 * _S['book_rate'][i] + 0.2 * br
            rep_total = p[5] + p[6] + p[7]
            rep_contact = p[8] + p[9] + p[10]
            if rep_total > 0:
                rr = _clip(rep_contact / float(rep_total), 0.0, 1.0)
                _S['report_contact_rate'] = 0.8 * _S['report_contact_rate'] + 0.2 * rr

        f = flow[i] if i < len(flow) else []
        if isinstance(f, (list, tuple)) and len(f) >= 13:
            tot = int(f[0]) + int(f[1]) + int(f[2])
            if tot > 0:
                q = [f[0] / float(tot), f[1] / float(tot), f[2] / float(tot)]
                gm = _S['grade_mix'][i]
                _S['grade_mix'][i] = [0.9 * gm[g] + 0.1 * q[g] for g in range(3)]
                sh = _clip(f[5] / float(tot), 0.0, 1.0)
                _S['show_rate'][i] = 0.8 * _S['show_rate'][i] + 0.2 * sh
            if f[8] > 0 and f[9] > 0:
                m = _MODEL[i]
                gm = _S['grade_mix'][i]
                avgw = 0.0
                for g in range(3):
                    avgw += gm[g] * _ws_val(o, m, g)
                if avgw > 1.0:
                    obs = f[9] / float(f[8] * avgw)
                    cf = _clip(f[11] / float(f[8]), 0.0, 1.0)
                    ef = _clip(f[10] / float(f[8]), 0.0, 1.0)
                    close_base = 0.85 - 0.20 * ef
                    if cf < 0.85:
                        reg = (obs - cf * close_base) / max(0.15, 1.0 - cf)
                    else:
                        reg = obs
                    reg = _clip(reg, 0.55, 1.20)
                    alpha = min(0.5, 0.08 + f[8] / 200.0)
                    if ef > 0.02:
                        obs_clear = (reg - ef * _S['rev_review']) / max(0.10, 1.0 - ef)
                        obs_rev = (reg - (1.0 - ef) * _S['rev_clear']) / max(0.05, ef)
                        obs_clear = _clip(obs_clear, 0.60, 1.20)
                        obs_rev = _clip(obs_rev, 0.45, 1.10)
                        _S['rev_clear'] = (1.0 - alpha) * _S['rev_clear'] + alpha * obs_clear
                        _S['rev_review'] = (1.0 - alpha) * _S['rev_review'] + alpha * obs_rev
                    else:
                        _S['rev_clear'] = (1.0 - alpha) * _S['rev_clear'] + alpha * reg
                    if _S['rev_review'] > _S['rev_clear']:
                        _S['rev_review'] = _S['rev_clear']

    for lot in lots:
        if not isinstance(lot, (list, tuple)) or len(lot) < 16:
            continue
        row = int(lot[1])
        grp = int(lot[2])
        if row < 0 or row >= 6 or grp < 0 or grp > 3:
            continue
        insp = int(lot[3]) + int(lot[4]) + int(lot[5])
        ret = int(lot[7])
        pur = int(lot[8])
        ship = int(lot[11])
        ext = int(lot[13])
        clo = int(lot[14])
        a = 0.20
        if insp > 0:
            rr = _clip(ret / float(insp), 0.0, 1.0)
            _S['return_grp'][grp] = (1.0 - a) * _S['return_grp'][grp] + a * rr
            sr = _clip(pur / float(insp), 0.0, 1.0)
            _S['show_grp'][grp] = (1.0 - a) * _S['show_grp'][grp] + a * sr
        if ship > 0:
            er = _clip(ext / float(ship), 0.0, 1.0)
            cr = _clip(clo / float(ship), 0.0, 1.0)
            _S['extra_grp'][grp] = (1.0 - a) * _S['extra_grp'][grp] + a * er
            _S['close_grp'][grp] = (1.0 - a) * _S['close_grp'][grp] + a * cr

    rep_risk = 0.60 * _S['extra_grp'][1] + 0.30 * _S['extra_grp'][2] + 0.10 * _S['extra_grp'][3]
    rep_ret = 0.60 * _S['return_grp'][1] + 0.30 * _S['return_grp'][2] + 0.10 * _S['return_grp'][3]
    risk_gap = _S['extra_grp'][0] - rep_risk
    ret_gap = _S['return_grp'][0] - rep_ret
    if risk_gap > 0.04 or ret_gap > 0.03:
        _S['check_ratio'] = _clip(_S['check_ratio'] + 0.10, 0.15, 0.95)
    elif risk_gap < -0.02 and ret_gap < 0.0:
        _S['check_ratio'] = _clip(_S['check_ratio'] - 0.05, 0.15, 0.95)

    for i in range(6):
        p = panel[i] if i < len(panel) else []
        if isinstance(p, (list, tuple)) and len(p) >= 11:
            r0 = max(0, int(p[8]))
            r1 = max(0, int(p[9]))
            r2 = max(0, int(p[10]))
            _S['report_counts'][i] = [r0, r1, r2]
            _S['report_leads_today'][i] = r0 + r1 + r2
        else:
            _S['report_counts'][i] = [0, 0, 0]
            _S['report_leads_today'][i] = 0


def _estimated_net_per_checked(o, i, grp):
    fac = _group_factor(grp)
    m = _MODEL[i]
    em = 0.0
    gm = _S['grade_mix'][i]
    for g in range(3):
        w = _ws_val(o, m, g)
        gross = w * fac
        fee = _r(gross * 0.015)
        em += gm[g] * (gross - fee)
    em -= _group_cost(i, grp)
    return em


def _booked_cash_per_order(o, i, grp):
    maxp = _group_maxpays(o, i, grp)
    high = max(maxp)
    if high <= 0:
        high = 1
    return high + _HAND[i] + 15 + 18


def _table_for(o, i, grp):
    t = _desired_table(o, i, grp)
    if not t:
        return None
    # If there is no realistic positive margin, do not quote this group.
    mp = _group_maxpays(o, i, grp)
    if max(mp) <= 0:
        return None
    if max(t) <= 0:
        return None
    return [max(1, int(x)) for x in t]


def _slot_capacity(o, hand):
    slots = o.get('inspection_slots') or [0, 0, 0]
    vals = [max(0, int(x)) for x in slots[:3]]
    if hand == 32:
        return vals[0] + vals[1]
    if hand == 20:
        return vals[1] + vals[2]
    return vals[0] + vals[1] + vals[2]


def _expected_report_mix(i):
    vals = _S['report_counts'][i]
    total = vals[0] + vals[1] + vals[2]
    if total <= 0:
        return [0.60, 0.30, 0.10]
    return [vals[0] / float(total), vals[1] / float(total), vals[2] / float(total)]


def _plan_channel(o, i, remaining_cash):
    hand = _HAND[i]
    contact_price = max(1, int(_channel(o, i).get('contact_yuan', 1)))
    positions = max(0, int(_channel(o, i).get('positions', 0)))
    max_positions = min(positions, max(0, int(remaining_cash * 0.10 // contact_price)))
    if _S['organic'][i] <= 0.0 and not _S['init']:
        base_org = 0
    else:
        base_org = max(0, int(_S['organic'][i]))

    # Expected value per paid contact.
    direct = _table_for(o, i, 0)
    if direct is None:
        direct_mp = 0
    else:
        direct_mp = max(_group_maxpays(o, i, 0))
        deal_price = _table_max_pay(direct)
    # Net margin per inspected order from reports.
    rep_mix = _expected_report_mix(i)
    rep_margin = 0.0
    for gi, grp in enumerate((1, 2, 3)):
        t = _table_for(o, i, grp)
        if t is None:
            continue
        mp = _group_maxpays(o, i, grp)
        deal_price = _table_max_pay(t)
        rep_margin += rep_mix[gi] * max(0.0, min(max(mp), _group_factor(grp) * 10000) - 0)
        # Simplified: use expected net value minus the actual price we would pay.
        em = _estimated_net_per_checked(o, i, grp)
        rep_margin = rep_margin  # keep explicit below
    # Compute expected margin directly with chosen tables.
    exp_margin = 0.0
    app_rate = max(0.05, _S['app_rate'][i])
    show_rate = max(0.10, _S['show_rate'][i])
    book_rate = max(0.10, _S['book_rate'][i])
    for gi, grp in enumerate((0, 1, 2, 3)):
        t = _table_for(o, i, grp)
        if t is None:
            continue
        em = _estimated_net_per_checked(o, i, grp)
        if grp == 0:
            share = 1.0
        else:
            share = rep_mix[grp - 1] * app_rate
        exp_margin += share * em * show_rate * book_rate

    cpr = max(1, int(_S['yield'][i])) + base_org
    cpr = max(1.0, cpr)
    val_per_pos = exp_margin * cpr
    # Reserve part of the position cost as risk buffer.
    if val_per_pos <= contact_price * 1.05:
        return None

    # Only build a sensible batch on day one and when reports are due.
    target_orders = 6
    if _S['init'] and _S['report_leads_today'][i] > 0:
        target_orders = max(6, int(sum(_S['report_leads_today']) / 6.0))
    if _S['report_leads_today'][i] > 0:
        target_orders = max(target_orders, min(40, _S['report_leads_today'][i] // 2 + 4))
    npos = int(math.ceil(max(0.0, target_orders / max(0.20, book_rate * show_rate * app_rate) - base_org) / max(1.0, float(_S['yield'][i]))))
    npos = max(1, min(npos, max_positions))
    # Avoid paying for positions that cannot produce any lead at day start.
    if npos <= 0:
        return None

    budget = npos * contact_price
    slots = _slot_capacity(o, hand)
    cap_by_cash = max(0, int(remaining_cash * 0.35 // max(1, _booked_cash_per_order(o, i, 0))))
    cap_by_slots = slots * 2 + 2
    leads = base_org + npos * _S['yield'][i]
    est_apps = leads * max(0.1, app_rate) + _S['report_leads_today'][i] * _S['report_contact_rate']
    limit = int(est_apps * 1.15 + 2)
    limit = max(0, min(limit, cap_by_slots, max(10, cap_by_cash)))
    if limit <= 0:
        return None

    checks = 0
    if _S['report_leads_today'][i] > 0 or (npos >= 2 and slots > 3):
        want = int((base_org + npos * _S['yield'][i]) * _S['check_ratio'])
        checks = max(0, min(want, 40))
        # Do not over-apply beyond expected willing leads.
        checks = min(checks, max(0, int(leads * max(0.05, _S['willing_rate'][i]))))

    return {'budget': budget, 'checks': checks, 'limit': limit, 'direct': direct}


def _trim_for_auth(action, available):
    def total():
        s = 0
        for ins in action.values():
            s += int(ins.get('budget', 0))
            s += 9 * int(ins.get('checks', 0))
        return s
    while total() > available:
        excess = total() - available
        changed = False
        # Drop checks first.
        for key in list(action.keys()):
            ins = action[key]
            ch = int(ins.get('checks', 0))
            if ch > 0 and excess > 0:
                n = min(ch, max(1, (excess + 8) // 9))
                ins['checks'] = ch - n
                if ins['checks'] <= 0:
                    ins.pop('checks', None)
                excess -= 9 * n
                changed = True
        if total() <= available:
            break
        # Then reduce budgets in contact-price chunks, least useful first.
        keys = sorted(action.keys(), key=lambda k: k in ('desk1', 'desk2'), reverse=False)
        for key in keys:
            if total() <= available:
                break
            ins = action[key]
            b = int(ins.get('budget', 0))
            if b > 0:
                price = max(1, int(_S['last_contact_price'][_KEYS.index(key)]))
                cut = max(price, min(b, ((total() - available + price - 1) // price) * price))
                ins['budget'] = b - cut
                if ins['budget'] <= 0:
                    ins.pop('budget', None)
                changed = True
        if not changed:
            break


def decide(observation):
    o = observation or {}
    _init_state()
    round_no = int(o.get('round', 1))
    rounds = int(o.get('rounds', 28))
    available = max(0, int(o.get('available_yuan', 0)))

    _update_receipt(o)

    for i, key in enumerate(_KEYS):
        _S['last_contact_price'][i] = max(1, int(_channel(o, i).get('contact_yuan', 1)))

    action = {}
    remaining = available
    order = [0, 1, 2, 3, 4, 5]
    # Prioritize channels with best expected value, but all six are evaluated.
    scored = []
    for i in range(6):
        direct = _table_for(o, i, 0)
        if direct is None:
            score = -1.0
        else:
            em = _estimated_net_per_checked(o, i, 0)
            score = em * max(1.0, _S['yield'][i]) / max(1.0, float(_channel(o, i).get('contact_yuan', 1)))
        scored.append((score, i))
    scored.sort(reverse=True)
    order = [i for _, i in scored]

    for i in order:
        if remaining <= 0:
            break
        if round_no >= rounds and _S['report_leads_today'][i] == 0:
            # Last day has no new prechecks; still sell to existing report leads and direct leads if capacity.
            pass
        plan = _plan_channel(o, i, remaining)
        if plan is None:
            continue
        ins = {'direct': plan['direct']}
        if round_no >= 2:
            for grp, name in ((1, 'clear'), (2, 'review'), (3, 'missing')):
                t = _table_for(o, i, grp)
                if t is not None:
                    ins[name] = t
        if plan['budget'] > 0:
            ins['budget'] = int(plan['budget'])
        if plan['checks'] > 0 and round_no < rounds:
            ins['checks'] = int(plan['checks'])
        if plan['limit'] > 0:
            ins['limit'] = int(plan['limit'])
        action[_KEYS[i]] = ins
        # Reserve cash for bookings conservatively so later channels do not overbook.
        book_cost = _booked_cash_per_order(o, i, 0)
        remaining -= int(plan['budget']) + 9 * int(plan['checks'])
        remaining = max(0, remaining - min(plan['limit'], 6) * book_cost // 3)

    _trim_for_auth(action, available)

    # Final cleanup: omit empty instructions and ensure positive integer values.
    clean = {}
    for key, ins in action.items():
        out = {}
        for k in ('budget', 'checks', 'limit'):
            if k in ins and int(ins[k]) > 0:
                out[k] = int(ins[k])
        for k in ('direct', 'clear', 'review', 'missing'):
            v = ins.get(k)
            if isinstance(v, (list, tuple)) and len(v) == 3:
                vv = [max(0, int(x)) for x in v]
                if sum(vv) > 0:
                    out[k] = vv
        if out:
            clean[key] = out
    return clean

def _group_cost(i, grp):
    return float(_HAND[i] + 15 + 14) + 4.0 * _S['return_grp'][grp]


def _expected_pay(t, gm):
    if not t:
        return 0.0
    base, aa, bb = int(t[0]), int(t[1]), int(t[2])
    return gm[0] * (base + aa) + gm[1] * (base + bb) + gm[2] * base


def _group_profit(o, i, grp):
    t = _table_for(o, i, grp)
    if not t:
        return 0.0
    return _estimated_net_per_checked(o, i, grp) - _expected_pay(t, _S['grade_mix'][i])


def _start2():
    if _S.get('v2'):
        return
    _S.clear()
    _S.update({
        'v2': True,
        'rev_clear': 0.92,
        'rev_review': 0.60,
        'extra_grp': [0.08, 0.03, 0.35, 0.20],
        'close_grp': [0.05, 0.05, 0.10, 0.10],
        'return_grp': [0.05, 0.03, 0.08, 0.10],
        'show_grp': [0.70, 0.70, 0.70, 0.70],
        'grade_mix': [[0.35, 0.40, 0.25] for _ in range(6)],
        'yield': [1.2] * 6,
        'organic': [0.0] * 6,
        'app_rate': [0.50] * 6,
        'book_rate': [0.80] * 6,
        'show_rate': [0.75] * 6,
        'willing_rate': [0.50] * 6,
        'report_leads_today': [0] * 6,
        'report_counts': [[0, 0, 0] for _ in range(6)],
        'report_contact_rate': 0.80,
        'check_ratio': 0.25,
        'last_contact_price': [1] * 6,
        'init': True,
    })


def decide(observation):
    o = observation or {}
    _start2()
    rnd = int(o.get('round', 1))
    rounds = int(o.get('rounds', 28))
    avail = max(0, int(o.get('available_yuan', 0)))
    _update_receipt(o)
    for i, key in enumerate(_KEYS):
        _S['last_contact_price'][i] = max(1, int(_channel(o, i).get('contact_yuan', 1)))

    tabs0 = []
    tabsg = []
    for i in range(6):
        tabs0.append(_table_for(o, i, 0))
        tabsg.append([_table_for(o, i, g) for g in (1, 2, 3)])

    raw = list(o.get('inspection_slots') or [0, 0, 0])[:3]
    while len(raw) < 3:
        raw.append(0)
    slots = [max(0, int(x)) for x in raw]
    total_slots = sum(slots)

    yld = [0.0] * 6
    app = [0.0] * 6
    book = [0.0] * 6
    show = [0.0] * 6
    care = [0.0] * 6
    pos = [0] * 6
    opp = [0.0] * 6
    max_orders = [0.0] * 6
    rep_orders = [0.0] * 6
    net_order = [0.0] * 6
    freeze = [3000.0] * 6
    prices = [1] * 6

    for i in range(6):
        ch = _channel(o, i)
        prices[i] = max(1, int(ch.get('contact_yuan', 1)))
        pos[i] = max(0, int(ch.get('positions', 0)))
        yld[i] = _clip(float(_S['yield'][i]), 0.10, 30.0)
        app[i] = _clip(float(_S['app_rate'][i]), 0.05, 1.30)
        book[i] = _clip(float(_S['book_rate'][i]), 0.05, 1.0)
        show[i] = _clip(float(_S['show_rate'][i]), 0.05, 1.0)
        care[i] = _clip(float(_S['check_ratio']), 0.0, 1.0)
        opp[i] = yld[i] * app[i] * book[i]
        max_orders[i] = pos[i] * opp[i]
        rep_orders[i] = max(0, int(_S['report_leads_today'][i])) * app[i] * book[i] * 0.85

        m0 = max(0.0, _group_profit(o, i, 0)) * show[i]
        mix = _expected_report_mix(i)
        mg = 0.0
        for gi, grp in enumerate((1, 2, 3)):
            mg += mix[gi] * max(0.0, _group_profit(o, i, grp))
        mg *= show[i]
        margin = (1.0 - care[i]) * m0 + care[i] * mg
        promo_per_order = (prices[i] / opp[i]) if opp[i] > 0.01 else 1e9
        check_per_order = (care[i] * 9.0) / max(0.01, app[i] * book[i])
        net_order[i] = margin - promo_per_order - check_per_order

        high = 0
        for t in [tabs0[i]] + [x for x in tabsg[i] if x]:
            if t:
                high = max(high, _table_max_pay(t))
        freeze[i] = float(high + _HAND[i] + 15 + 18)

    wsum = 0.0
    fsum = 0.0
    for i in range(6):
        w = max_orders[i] + rep_orders[i] + 1e-6
        fsum += w * freeze[i]
        wsum += w
    avg_freeze = fsum / wsum if wsum > 0 else 3500.0
    cash_orders = int(avail * 0.72 / max(500.0, avg_freeze))
    direct_target = max(0.0, min(float(total_slots), float(cash_orders)) - sum(rep_orders))

    alloc = [0.0] * 6
    rem = direct_target
    for i in sorted(range(6), key=lambda j: net_order[j], reverse=True):
        if rem <= 0.0:
            break
        if net_order[i] <= 0.0:
            break
        take = min(max_orders[i], rem)
        alloc[i] = take
        rem -= take

    npos = [0] * 6
    for i in range(6):
        if alloc[i] > 0.0 and opp[i] > 0.01:
            npos[i] = min(pos[i], max(1, int(math.ceil(alloc[i] / opp[i]))))

    checks = [0] * 6
    if rnd < rounds and total_slots > 0:
        daily_cap = max(slots[0], slots[1], slots[2], int((total_slots + 2) // 3))
        desired_checks = min(600, max(30, int(daily_cap * 0.45)))
        remain = [max(0, pos[i] - npos[i]) for i in range(6)]
        weights = [max(0.0, net_order[i] + 5.0) * remain[i] * max(0.05, opp[i]) for i in range(6)]
        tw = sum(weights)
        if tw > 0.0:
            for i in range(6):
                share = desired_checks * weights[i] / tw
                if share <= 0.0 or remain[i] <= 0:
                    continue
                willing = _clip(float(_S['willing_rate'][i]), 0.02, 1.0)
                extra = int(math.ceil(share / max(0.01, yld[i] * willing)))
                extra = min(extra, remain[i])
                npos[i] += extra
                checks[i] = min(int(share) + 1, int(extra * yld[i] * willing))
        while sum(checks) > 600:
            j = max(range(6), key=lambda k: checks[k])
            checks[j] -= 1

    budgets = [npos[i] * prices[i] for i in range(6)]
    promo_cap = int(avail * 0.18)
    over = sum(budgets) - promo_cap
    for i in sorted(range(6), key=lambda j: net_order[j]):
        if over <= 0:
            break
        if budgets[i] <= 0:
            continue
        cut = min(budgets[i], int(math.ceil(over / float(prices[i]))) * prices[i])
        budgets[i] -= cut
        npos[i] -= cut // prices[i]
        over -= cut

    total_auth = sum(budgets) + 9 * sum(checks)
    if total_auth > avail:
        excess = total_auth - avail
        for i in sorted(range(6), key=lambda j: checks[j], reverse=True):
            if excess <= 0:
                break
            c = min(checks[i], int(math.ceil(excess / 9.0)))
            checks[i] -= c
            excess -= 9 * c
        for i in sorted(range(6), key=lambda j: net_order[j]):
            if excess <= 0:
                break
            if budgets[i] > 0:
                c = min(budgets[i], int(math.ceil(excess / float(prices[i]))) * prices[i])
                budgets[i] -= c
                npos[i] -= c // prices[i]
                excess -= c

    action = {}
    for i, key in enumerate(_KEYS):
        ins = {}
        if budgets[i] > 0:
            ins['budget'] = int(budgets[i])
        if checks[i] > 0 and rnd < rounds:
            ins['checks'] = int(checks[i])
        if tabs0[i] is not None:
            ins['direct'] = [max(0, int(x)) for x in tabs0[i]]
        if rnd >= 2 or _S['report_leads_today'][i] > 0:
            for gi, nm in enumerate(('clear', 'review', 'missing')):
                t = tabsg[i][gi]
                if t is not None:
                    ins[nm] = [max(0, int(x)) for x in t]
        if ins:
            contacts = npos[i] * yld[i] + max(0, int(_S['report_leads_today'][i]))
            limit = int(contacts * app[i] * 1.8 + 8)
            limit = max(5, min(5000, limit))
            if npos[i] == 0 and _S['report_leads_today'][i] == 0:
                limit = min(limit, 30)
            ins['limit'] = int(limit)
            action[key] = ins
    return action
