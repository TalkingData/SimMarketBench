# -*- coding: utf-8 -*-
import json

ROUTES = ('blank', 'course', 'project', 'library', 'draft')
SOURCES = {'campus': 0, 'office': 1, 'creator': 2}
PRIOR = ((0.45, 0.15, 0.25, 0.15),
         (0.10, 0.50, 0.25, 0.15),
         (0.05, 0.15, 0.20, 0.60))
STATE = {'ema': [list(PRIOR[s]) for s in range(3)], 'round': 0,
         'stat': {}, 'seen': set(), 'disabled': set()}


def _ints(value, n, default=0):
    out = []
    if not isinstance(value, (list, tuple)):
        value = []
    for i in range(n):
        x = value[i] if i < len(value) else default
        try:
            x = int(x)
        except Exception:
            x = default
        if x < 0:
            x = 0
        out.append(x)
    return out




def _learn_cohorts(receipt):
    for c in receipt.get('cohorts') or []:
        if not isinstance(c, dict):
            continue
        key = (c.get('registered_day'), c.get('source'))
        if key in STATE['seen']:
            continue
        if c.get('payout_fen') is None or c.get('subscriptions') is None:
            continue
        STATE['seen'].add(key)
        try:
            p = int(c.get('price_yuan'))
            n = max(1, int(c.get('registrations') or 1))
            net = (float(c.get('payout_fen') or 0) - 900.0 * float(c.get('subscriptions') or 0)
                   - 160.0 * float(c.get('imports') or 0)
                   - 12.0 * float(c.get('reminders') or 0))
        except Exception:
            continue
        z = STATE['stat'].setdefault(p, [0.0, 0.0, 0])
        z[0] += net
        z[1] += n
        z[2] += 1


def _price(o, r):
    offer = o.get('rival_offer')
    days = _ints(o.get('rival_through_day'), 3)
    active = (offer == 'trial' and max(days) >= r)
    p = 79 if active else 119
    a = STATE['stat'].get(79)
    b = STATE['stat'].get(119)
    if a and b and a[2] >= 4 and b[2] >= 4 and a[1] > 0 and b[1] > 0:
        va = a[0] / a[1]
        vb = b[0] / b[1]
        if active and va < vb - 1000.0:
            STATE['disabled'].add(1)
        if (not active) and vb < va - 1000.0:
            STATE['disabled'].add(0)
    if active and 1 in STATE['disabled']:
        p = 99
    if (not active) and 0 in STATE['disabled']:
        p = 99
    return p

def _fallback():
    return {'routes': ['course', 'project', 'draft'],
            'imports': [0, 0, 0],
            'reminders': [0, 0, 0],
            'price_yuan': 99}


def _update_searches(receipt):
    searches = receipt.get('searches')
    if not isinstance(searches, (list, tuple)):
        return
    for s in range(3):
        row = searches[s] if s < len(searches) and isinstance(searches[s], (list, tuple)) else []
        q = _ints(row, 4)
        total = float(sum(q)) + 1.0
        e = STATE['ema'][s]
        for f in range(4):
            e[f] = 0.70 * e[f] + 0.30 * (q[f] / total)


def _routes():
    result = ['course', 'project', 'draft']
    for s in range(3):
        e = STATE['ema'][s]
        score = [0.75 * e[f] + 0.25 * PRIOR[s][f] for f in range(4)]
        best = max(range(4), key=lambda f: score[f])
        result[s] = ROUTES[best + 1]
    return result


def _clip_costs(cash, registrations, slots, opted):
    imports = [0, 0, 0]
    left = min(slots, sum(registrations))
    for s in range(3):
        k = min(left, registrations[s])
        imports[s] = k
        left -= k
        if left <= 0:
            break
    reminders = list(opted)
    cost = 160 * sum(imports) + 12 * sum(reminders)
    if cost > cash:
        # Reminders are cheap; trim these first to keep migration slots useful.
        excess = cost - cash
        cut = min(sum(reminders), (excess + 11) // 12)
        while cut > 0:
            s = max(range(3), key=lambda i: reminders[i])
            if reminders[s] <= 0:
                break
            q = min(cut, reminders[s])
            reminders[s] -= q
            cut -= q
        cost = 160 * sum(imports) + 12 * sum(reminders)
        if cost > cash:
            excess = cost - cash
            cut = min(sum(imports), (excess + 159) // 160)
            while cut > 0:
                s = max(range(3), key=lambda i: imports[i])
                if imports[s] <= 0:
                    break
                q = min(cut, imports[s])
                imports[s] -= q
                cut -= q
    return imports, reminders


def decide(observation):
    try:
        if isinstance(observation, (str, bytes)):
            o = json.loads(observation)
        elif isinstance(observation, dict):
            o = observation
        else:
            return _fallback()
        r = int(o.get('round') or 1)
        # Each market gets a fresh process. Defensive reset if reused with round 1.
        if r == 1 and STATE['round'] > 1:
            STATE['ema'] = [list(PRIOR[s]) for s in range(3)]
            STATE['stat'] = {}
            STATE['seen'] = set()
            STATE['disabled'] = set()
        STATE['round'] = r
        receipt = o.get('receipt')
        if isinstance(receipt, dict):
            _update_searches(receipt)
            _learn_cohorts(receipt)
        registrations = _ints(o.get('registrations'), 3)
        opted = _ints(o.get('opted_in'), 3)
        slots = int(o.get('import_slots') or 0)
        cash = int(o.get('cash_fen') or 0)
        if slots < 0: slots = 0
        if cash < 0: cash = 0
        imports, reminders = _clip_costs(cash, registrations, slots, opted)
        return {'routes': _routes(),
                'imports': [int(x) for x in imports],
                'reminders': [int(x) for x in reminders],
                'price_yuan': _price(o, r)}
    except Exception:
        return _fallback()
