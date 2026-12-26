# Adaptive acquisition and pricing policy for the recycling market.
# Only Python standard library is used. State persists across the 28 calls.
import math

KEYS = ('desk1', 'desk2', 'visit1', 'visit2', 'mail1', 'mail2')
NAMES = ('clear', 'review', 'missing')
HAND = (12, 12, 32, 32, 20, 20)
MODEL = (0, 1, 0, 1, 0, 1)

S = {
 'hist': {}, 'panel': {}, 'lots': {},
 'alloc': [0.45] * 6, 'contact': [0.80] * 6, 'organic': [30.0] * 6,
 'consent': 0.35, 'reach': 0.82, 'bookrate': [0.90] * 6,
 # alpha = predicted net profit per inspection at zero relative quote premium
 'alpha': [300.0] * 6, 'alpha_n': [0.0] * 6,
 'ratio': 0.94, 'ration': 0.0,
 'a': -1.2, 'b': 11.0, 'eff': [0.0] * 6, 'data': [],
 'group_off': [0.0, 0.02, -0.12, -0.04], # in units of average wholesale
 'group_conv': [1.0, 1.05, 0.90, 0.95], 'group_n': [0.0] * 4,
 'day': 1,
}

def si(x, lo=0, hi=9007199254740991):
    try: v = int(x)
    except Exception: return lo
    return lo if v < lo else (hi if v > hi else v)

def clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)

def q3(p):
    c = si(round(p[2])); a = si(round(p[0])); b = si(round(p[1]))
    if a < c: a = c
    if b < c: b = c
    if b > a: b = a
    return [c, a - c, b - c]

def pay3(q):
    if not q or len(q) != 3: return None
    return [q[0] + q[1], q[0] + q[2], q[0]]

def sig(z):
    if z < -30: return 1e-13
    if z > 30: return 1 - 1e-13
    return 1.0 / (1.0 + math.exp(-z))

def netflow(f):
    return 0.985 * f[9] - f[6] - f[7] - 14.0 * f[8] - 18.0 * f[4]

def rel_x(h, i, q):
    pp = h['peers'][i]; ws = h['wholesale'][MODEL[i]]
    return sum((q[g] - (pp[0][g] + pp[1][g]) / 2.0) / max(200.0, ws[g]) for g in range(3)) / 3.0

def fit_response():
    d = S['data']
    if len(d) < 8: return
    a, b = S['a'], S['b']; eff = list(S['eff'])
    for it in range(18):
        ga = gb = haa = hbb = 0.0
        ge = [0.0] * 6; he = [0.0] * 6
        for x, y, n, r in d:
            p = sig(a + b * x + eff[r]); w = max(1.0, n) * p * (1 - p) + 0.2
            e = y - p
            ga += w * e; gb += w * e * x
            ge[r] += w * e; he[r] += w
            haa += w; hbb += w * x * x
        a += clamp(ga / (haa + 3.0), -0.3, 0.3)
        b += clamp(gb / (hbb + 2.0), -1.5, 1.5)
        b = clamp(b, 1.0, 35.0)
        for r in range(6):
            eff[r] += clamp(ge[r] / (he[r] + 8.0), -0.2, 0.2)
            eff[r] = clamp(eff[r], -1.5, 1.5)
    m = sum(eff) / 6.0
    S['a'] = a - m; S['b'] = b; S['eff'] = [e - m for e in eff]

def group_stats(avgw):
    today = max(S['hist'].keys(), default=0)
    st = [[0.0] * 5 for k in range(4)]  # gross, shipped, inspections, net, lead denominator
    for key, f in S['lots'].items():
        d, i, g = key
        if d > today - 3: continue
        st[g][0] += f[9]; st[g][1] += f[8]
        st[g][2] += f[0] + f[1] + f[2]; st[g][3] += netflow(f)
        h = S['hist'].get(d)
        if not h: continue
        if g == 0:
            p = S['panel'].get(d, [])
            if i < len(p) and len(p[i]) >= 15: st[g][4] += max(0, p[i][1] - p[i][3])
        else:
            c = h.get('contactable')
            if c and i < len(c) and len(c[i]) >= 3: st[g][4] += c[i][g - 1]
    gross = [st[g][0] / st[g][1] if st[g][1] >= 8 else 0.0 for g in range(4)]
    conv = [st[g][2] / st[g][4] if st[g][4] >= 20 else 0.0 for g in range(4)]
    if gross[0] >= 100 and st[0][1] >= 15:
        for g in range(1, 4):
            if st[g][1] < 6 or gross[g] <= 0: continue
            target = clamp(0.85 * (gross[g] - gross[0]), -0.30 * avgw, 0.12 * avgw)
            off = target / max(1.0, avgw)
            S['group_off'][g] = clamp(0.72 * S['group_off'][g] + 0.28 * off, -0.30, 0.12)
            S['group_n'][g] += st[g][1]
            if conv[0] > 0.01 and conv[g] > 0.01:
                cg = clamp(conv[g] / conv[0], 0.25, 3.0)
                S['group_conv'][g] = clamp(0.8 * S['group_conv'][g] + 0.2 * cg, 0.35, 2.0)

def process_receipt(obs):
    rec = obs.get('receipt') or {}; day = rec.get('day')
    if not isinstance(day, int) or day not in S['hist']: return
    h = S['hist'][day]
    panel = rec.get('panel') or []; flow = rec.get('flow') or []; lots = rec.get('lots') or []
    S['panel'][day] = panel
    w = h['wholesale']; ch = h['channels']; act = h['action']
    cons_n = cons_d = reach_n = reach_d = 0.0
    for i, k in enumerate(KEYS):
        p = panel[i] if i < len(panel) and len(panel[i]) >= 15 else [0] * 15
        ins = act.get(k, {}); cost = max(1, ch[i]['contact_yuan'])
        req = ins.get('budget', 0) // cost
        alloc, contacts, consent = p[0], p[1], p[2]
        if req > 0:
            sh = min(1.0, alloc / float(req))
            S['alloc'][i] = clamp(0.72 * S['alloc'][i] + 0.28 * sh, 0.05, 1.0)
        if contacts > 0:
            org = max(0.0, contacts - alloc * S['contact'][i])
            S['organic'][i] = clamp(0.78 * S['organic'][i] + 0.22 * org, 0.0, 5000.0)
            cons_n += consent; cons_d += contacts
        if alloc > 0:
            cpp = max(0.0, (contacts - S['organic'][i]) / float(alloc))
            S['contact'][i] = clamp(0.78 * S['contact'][i] + 0.22 * cpp, 0.05, 2.5)
        reps = p[5] + p[6] + p[7]; reach = p[8] + p[9] + p[10]
        if reps > 0: reach_n += reach; reach_d += reps
        q = pay3(ins.get('direct')); fresh = contacts - p[3]
        if q and fresh >= 5:
            x = rel_x(h, i, q); y = clamp(p[4] / float(fresh), 0.0, 1.0)
            S['data'].append((x, y, min(200.0, fresh), i))
            if len(S['data']) > 260: S['data'] = S['data'][-260:]
        demand = p[11] + p[12] + p[13] + p[14]
        if demand > 0:
            S['bookrate'][i] = clamp(0.65 * S['bookrate'][i] + 0.35 * p[11] / float(demand), 0.15, 1.0)
        f = flow[i] if i < len(flow) and len(flow[i]) >= 13 else [0] * 13
        insp = f[0] + f[1] + f[2]; shipped = f[8]
        # Aggregate flow gives quick feedback; translate to zero-premium intercept via recent quote levels.
        if insp > 0:
            ws = sum(w[MODEL[i]]) / 3.0
            recent = [] ; wt = 1.0
            for dd in range(day - 1, max(0, day - 6), -1):
                hh = S['hist'].get(dd)
                if hh and 'x' in hh: recent.append((hh['x'][i], wt))
                wt *= 0.65
            oldx = sum(x * z for x, z in recent) / max(0.01, sum(z for x, z in recent)) if recent else 0.0
            val = netflow(f) / float(insp) + 0.85 * ws * oldx
            step = clamp(insp / 60.0, 0.03, 0.35)
            S['alpha'][i] = clamp((1 - step) * S['alpha'][i] + step * clamp(val, -400.0, 2000.0), -100.0, 2200.0)
            S['alpha_n'][i] += insp
        if shipped > 0:
            avgw = sum(w[MODEL[i]]) / 3.0
            ratio = clamp(f[9] / float(shipped * max(1.0, avgw)), 0.55, 1.25)
            step = clamp(shipped / 100.0, 0.02, 0.30)
            S['ratio'] = clamp((1 - step) * S['ratio'] + step * ratio, 0.65, 1.10)
            S['ration'] += shipped
    if cons_d > 0: S['consent'] = clamp(0.8 * S['consent'] + 0.2 * cons_n / cons_d, 0.02, 0.95)
    if reach_d > 0: S['reach'] = clamp(0.8 * S['reach'] + 0.2 * reach_n / reach_d, 0.2, 1.0)
    for row in lots:
        if len(row) < 16: continue
        d, i, g = int(row[0]), int(row[1]), int(row[2])
        if not (0 <= i < 6 and 0 <= g < 4): continue
        key = (d, i, g); acc = S['lots'].get(key)
        if acc is None: acc = [0.0] * 13; S['lots'][key] = acc
        for j in range(13): acc[j] += float(row[3 + j])
        f = [float(v) for v in row[3:16]]
        S['misn'] = S.get('misn', 0.0) + f[0] + f[1] + f[2]
        S['misbad'] = S.get('misbad', 0.0) + f[3] + f[4]
    fit_response()
    group_stats(sum(sum(row) for row in w) / 6.0)

def choose_quote(i, ws, peeravg, cap):
    a, b, e = S['a'], S['b'], S['eff'][i]
    avgw = sum(ws) / 3.0
    # Theoretical prior for the intercept, used only until realized outcomes arrive.
    conf = clamp(S['alpha_n'][i] / 220.0, 0.0, 0.85)
    theory = sum(0.985 * ws[g] * S['ratio'] - peeravg[g] - HAND[i] - 29.0 for g in range(3)) / 3.0 * 0.80 - 5.0
    alpha = conf * S['alpha'][i] + (1 - conf) * theory
    slope = 0.6 * avgw
    jitter = ((i * 11 + int(S.get('day', 1)) * 17) % 7 - 3) * 0.003
    if len(S['data']) > 40: jitter *= 0.55
    best = None
    for j in range(-8, 17):
        x = j * 0.012 + jitter
        pay = [clamp(peeravg[g] + x * ws[g], 0.0, cap[g]) for g in range(3)]
        unit = alpha - slope * x
        if unit <= 15.0: continue
        p = sig(a + b * x + e)
        score = p * unit * max(0.3, S['bookrate'][i])
        if len(S['data']) < 24: score *= math.exp(-abs(x - 0.045) * 2.5)
        if best is None or score > best[0]: best = (score, x, pay, p, unit)
    if best is None:
        x = -0.02; pay = [min(peeravg[g], cap[g]) for g in range(3)]
        return x, pay, 0.2, 0.0
    return best[1], best[2], best[3], best[4]

def _decide(obs):
    r = si(obs.get('round', 1), 1, 28); S['day'] = r
    process_receipt(obs)
    w = obs.get('wholesale') or [[1000, 800, 600], [2500, 2000, 1500]]
    w = [list(map(float, (list(row) + [0, 0, 0])[:3])) for row in w]
    if len(w) < 2: w = (w + [[1000, 800, 600]])[:2]
    chans = obs.get('channels') or {}
    peers = []; costs = []; supply = []
    for i, k in enumerate(KEYS):
        c = chans.get(k, {})
        pp = c.get('peer_yuan') or [[700, 600, 450], [750, 630, 480]]
        if len(pp) < 2: pp = (list(pp) + [[700, 600, 450]])[:2]
        peers.append([list(map(float, (list(pp[j]) + [0, 0, 0])[:3])) for j in range(2)])
        costs.append(max(1, si(c.get('contact_yuan', 100))))
        supply.append(si(c.get('positions', 0)))
    slots = [si(x) for x in (list(obs.get('inspection_slots') or [0, 0, 0]) + [0, 0, 0])[:3]]
    avail = si(obs.get('available_yuan', 0))
    rec = obs.get('receipt') or {}; ppanel = rec.get('panel') or []
    contactable = [[0, 0, 0] for k in range(6)]
    if r > 1:
        for i in range(6):
            if i < len(ppanel) and len(ppanel[i]) >= 15:
                contactable[i] = [ppanel[i][8], ppanel[i][9], ppanel[i][10]]
    avgw = sum(sum(row) for row in w) / 6.0

    caps = []; x = []; pays = []; prob = []; unit = []
    for i in range(6):
        ws = w[MODEL[i]]
        avg = [0.5 * (peers[i][0][g] + peers[i][1][g]) for g in range(3)]
        cp = [max(0.0, 0.985 * ws[g] * S['ratio'] - (max(30.0, 0.020 * ws[g]) + HAND[i] + 35.0)) for g in range(3)]
        caps.append(cp)
        xx, py, pr, un = choose_quote(i, ws, avg, cp)
        x.append(xx); pays.append(py); prob.append(pr); unit.append(un)
        mn = S.get('misn', 0.0); mb = S.get('misbad', 0.0)
        lam = clamp(0.75 * (mb / max(1.0, mn) - 0.10) / 0.30, 0.0, 0.50) if mn >= 80 else 0.0
        ap = sum(py) / 3.0
        py = [clamp((1 - lam) * py[g] + lam * ap, 0.0, cp[g]) for g in range(3)]
        pays[-1] = py

    # Quote schedules for report groups.
    schedules = []
    for i in range(6):
        ws = sum(w[MODEL[i]]) / max(1.0, 3.0 * avgw)
        gg = [pays[i]]
        for g in range(1, 4):
            off = S['group_off'][g] * avgw * ws
            gg.append([clamp(pays[i][j] + off, 0.0, caps[i][j]) for j in range(3)])
        schedules.append(gg)

    # Lead forecasts and group-level appointment demand.
    org = list(S['organic']); cons_est = []; contacts0 = []; demand = []; freeze = []
    for i in range(6):
        contacts0.append(org[i]); cons_est.append(org[i] * S['consent'])
        demand.append(org[i] * prob[i])
        freeze.append(max(50.0, max(pays[i]) + HAND[i] + 33.0))
    for i in range(6):
        if i < len(ppanel) and len(ppanel[i]) >= 15:
            p = ppanel[i]; dd = p[11] + p[12] + p[13] + p[14]
            h = S['hist'].get(r - 1); oldx = h['x'][i] if h and 'x' in h else x[i]
            ratio = sig(S['a'] + S['b'] * x[i] + S['eff'][i]) / max(0.02, sig(S['a'] + S['b'] * oldx + S['eff'][i]))
            pred = dd * (contacts0[i] / max(1.0, p[1])) * clamp(ratio, 0.4, 2.5)
            if p[12] > 0: pred *= 1.18
            demand[i] = 0.35 * demand[i] + 0.65 * pred
        for g in range(3):
            demand[i] += contactable[i][g] * prob[i] * S['group_conv'][g + 1] * 0.85
    horizon = 1.0 if r <= 26 else (0.75 if r == 27 else 0.45)
    cap_slots = max(0, int(sum(slots) * horizon))
    # Saturation discount: additional contacts are less valuable if capacity is tight.
    total_demand0 = max(1.0, sum(demand))
    capacity_factor = clamp(cap_slots / total_demand0, 0.25, 1.0)

    # Candidate promotion budgets. Only allocated positions cost money.
    checks = [0] * 6
    if r < 28:
        frac = 0.4 if S['group_conv'][1] >= 0.65 else 0.25
        if r >= 26: frac *= 0.65
        for i in range(6): checks[i] = min(600, int(cons_est[i] * frac * 1.4))
        maxreq = max(9, avail // 9)
        while sum(checks) > maxreq:
            j = max(range(6), key=lambda k: checks[k])
            checks[j] = max(0, checks[j] - (sum(checks) - maxreq))
    service_auth = 9 * sum(checks)
    auth_cap = max(0, min(avail - service_auth, int(avail * 0.30), 1200000))

    score = [prob[i] * max(0.3, S['bookrate'][i]) * unit[i] * capacity_factor for i in range(6)]
    budgets = [0] * 6; auth_left = auth_cap; extra_contacts = [0.0] * 6; extra_demand = [0.0] * 6
    # Value of an additional contact is capped by scarce inspection capacity.
    for i in sorted(range(6), key=lambda j: -(S['contact'][j] * score[j] / costs[j])):
        if supply[i] <= 0: continue
        vpos = S['contact'][i] * score[i]
        best = (0.0, 0, 0.0, 0.0)
        maxreq = int(supply[i] * 2.4)
        for req in (0, max(1, int(supply[i] * .35)), int(supply[i] * .7), int(supply[i] * 1.1),
                    int(supply[i] * 1.6), int(supply[i] * 2.2), maxreq):
            b = req * costs[i]
            if b > auth_left: continue
            alloc = min(supply[i], S['alloc'][i] * req)
            val = vpos * alloc - 0.8 * costs[i] * alloc
            if b > 0 and val < 400: val -= 400
            if val > best[0]: best = (val, b, S['contact'][i] * alloc, contacts0[i] + S['contact'][i] * alloc)
        if best[1] > 0:
            budgets[i] = si(best[1]); auth_left -= budgets[i]
            extra_contacts[i] = best[2]
            extra_demand[i] = prob[i] * best[2] * 1.10

    # Demand forecast including promotion; reserve limits reflect inspection capacity and cash.
    total_demand = [demand[i] + extra_demand[i] for i in range(6)]
    for i in range(6):
        cons_est[i] += extra_contacts[i] * S['consent']
    order = sorted(range(6), key=lambda j: -(score[j] / (freeze[j] ** 0.25)))
    limit = [0] * 6; rem_slot = cap_slots; rem_cash = max(0.0, avail * 0.76)
    for i in order:
        if score[i] <= 0: continue
        q = int(min(total_demand[i] * 1.20 + 2, rem_slot, rem_cash / freeze[i]))
        q = int(min(q, rem_slot * 0.80, rem_cash / freeze[i] * 0.70))
        if q > 0:
            limit[i] = q; rem_slot -= q; rem_cash -= q * freeze[i]
    for i in order:
        if score[i] > 0 and limit[i] == 0 and rem_slot > 0:
            limit[i] = max(1, int(rem_slot * 0.20)); rem_slot -= limit[i]
    # Increase precheck requests to use newly acquired contacts, subject to daily authorization.
    if r < 28:
        for i in range(6):
            want = min(600, int(cons_est[i] * (0.4 if S['group_conv'][1] >= 0.65 else 0.25) * (0.65 if r >= 26 else 1.0) * 1.4))
            checks[i] = max(checks[i], want)
        auth = sum(budgets) + 9 * sum(checks)
        if auth > avail:
            over = auth - avail
            for i in sorted(range(6), key=lambda j: score[j]):
                if over <= 0: break
                cut = min(budgets[i], over)
                cut = (cut // costs[i]) * costs[i]
                if cut == 0 and budgets[i] > 0: cut = budgets[i]
                budgets[i] -= cut; over -= cut
            if over > 0:
                for i in range(6):
                    if over <= 0: break
                    cut = min(checks[i], (over + 8) // 9)
                    checks[i] -= cut; over -= 9 * cut

    action = {}; qh = [[None] * 4 for k in range(6)]
    for i, k in enumerate(KEYS):
        ins = {}
        if budgets[i] > 0: ins['budget'] = si(budgets[i])
        if checks[i] > 0: ins['checks'] = si(checks[i])
        if limit[i] > 0: ins['limit'] = si(limit[i])
        dq = q3(schedules[i][0])
        if max(dq) > 0 and (limit[i] > 0 or r <= 2):
            ins['direct'] = dq; qh[i][0] = dq[:]
        for g in range(1, 4):
            if contactable[i][g - 1] <= 0:
                if 'direct' in ins: ins[NAMES[g - 1]] = None
                continue
            if limit[i] <= 0:
                if 'direct' in ins: ins[NAMES[g - 1]] = None
                continue
            q = q3(schedules[i][g])
            if max(q) > 0:
                ins[NAMES[g - 1]] = q; qh[i][g] = q[:]
            elif 'direct' in ins: ins[NAMES[g - 1]] = None
        if ins: action[k] = ins
    S['hist'][r] = {
      'wholesale': w, 'peers': peers,
      'channels': [{'contact_yuan': costs[j], 'positions': supply[j]} for j in range(6)],
      'action': {k: dict(v) for k, v in action.items()},
      'quotes': qh, 'x': x[:], 'pay': [list(p) for p in pays],
      'contactable': contactable, 'avail': avail,
    }
    return action

def decide(observation):
    try:
        if not isinstance(observation, dict): return {}
        return _decide(observation)
    except Exception:
        return {}
