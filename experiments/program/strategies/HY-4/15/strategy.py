import math
import random

_RNG = random.Random(712367)
REWARDS = [0, 3, 8, 15, 25, 40, 60, 90, 130, 200]
NREW = len(REWARDS)

_S = {
    'round': 0,
    'competitor': False,
    'last_actions': {},
    'snaps': {},
    'level': {},
    'join_stats': {},
    'ws_stats': {},
    'ws_gain': 0.55,
    'w': [-3.0, 1.0, 1.0, 0.5, 1.0, 1.2, 1.5, -0.3, -0.8, -0.5, 0.4, -0.2, 0.5, 0.3, 0.3, 0.2, 0.0],
    'cw': [-3.5, -0.3, -0.3, -0.1, -0.3, -0.3, -0.5, 0.2, 0.2, 0.1, 1.0, -0.3, 0.1, -0.4, -0.4, -0.2, 0.0],
    'seat_sum': 0.0,
    'seat_n': 0.0,
    'sign_n': 0.0,
    'work_sent': set(),
    'total_join_obs': 0,
    'work_model': [-0.6, 0.5, 0.25, 0.3, 0.2, -0.5, 0.15],
    'work_samples': [],
    'work_seen': set(),
    'event_vocab': {},
}

def _i(x, d=0):
    try:
        return int(x)
    except Exception:
        return d

def _sig(z):
    if z > 25.0:
        return 1.0 - 1e-10
    if z < -25.0:
        return 1e-10
    return 1.0 / (1.0 + math.exp(-z))

def _dot(w, x):
    s = 0.0
    for a, b in zip(w, x):
        s += a * b
    return s

def _feat(s, r, competitor):
    t = s['team']
    due = t[2]
    contacts = max(1, t[1])
    return [
        1.0,
        min(2.0, t[3] / 6.0),
        min(2.0, t[4] / 5.0),
        min(2.0, t[5] / 3.0),
        min(2.0, t[7] / 6.0),
        min(3.0, t[8] / 4.0),
        1.0 if s['complete'] else 0.0,
        min(2.0, max(0, due - r) / 5.0),
        max(-2.0, min(0, due - r) / 3.0),
        1.0 if competitor else 0.0,
        1.0 if s['workshop'] else 0.0,
        1.0 if s['review_pending'] else 0.0,
        min(1.5, t[3] / contacts),
        min(1.0, s.get('invited', 0.0)),
        min(1.0, s.get('work_count', 0.0)),
        min(1.5, s.get('reward_offer', 0.0) / 60.0),
        1.0 if s.get('joint_trigger') else 0.0,
    ]

def _psign(s, r, competitor):
    return _sig(_dot(_S['w'], _feat(s, r, competitor)))

def _lost(p):
    for e in p.get('events', []):
        if len(e) > 2:
            z = str(e[2])
            if '沿用' in z or '原工具' in z:
                return True
    return False

def _signed(t, p):
    return (t[9] == 1 or p.get('seats', 0) > 0 or
            (p.get('ledger') and p['ledger'][0] > 0))

def _members(p):
    out = {}
    for m in p.get('members', []):
        if isinstance(m, (list, tuple)) and len(m) >= 8:
            out[_i(m[0], -1)] = m
    return out

def _recipients(p, audience):
    ans = []
    for m in p.get('members', []):
        if len(m) < 8 or _i(m[1]) != 0:
            continue
        k = _i(m[0], -1)
        typ = 'staff' if k <= 5 else 'guest'
        if k == 0:
            continue
        if audience == 'staff' and k > 5:
            continue
        if audience == 'guest' and k <= 5:
            continue
        ans.append((k, typ))
    return ans

def _snapshot(t, p, workshop=False):
    return {
        'team': list(t),
        'complete': bool(p.get('complete')),
        'edited': bool(p.get('edited')),
        'stage': str(p.get('stage', '')),
        'workshop': bool(workshop),
        'review_pending': ('评审' in str(p.get('stage', ''))),
        'seats': _i(p.get('seats', 0)),
        'signed': _signed(t, p),
        'lost': _lost(p),
    }

def _event_penalties(p):
    used = set()
    refused = set()
    good = set()
    ver = _i(p.get('version', 1), 1)
    for e in p.get('events', []):
        if len(e) < 5:
            continue
        wk, mid, what, v, src = _i(e[0]), _i(e[1], -1), str(e[2]), _i(e[3], -1), _i(e[4], -1)
        if mid <= 0:
            continue
        if v == ver or v <= 0:
            used.add(mid)
            if '改派' in what or '拒绝' in what or '退件' in what:
                refused.add(mid)
            if any(k in what for k in ('修订', '编辑', '评审', '办结', '完成', '签收')):
                good.add(mid)
    for q in _S['work_sent']:
        if q[0] == _i(p.get('id'), -1) and q[1] == ver:
            used.add(q[2])
    return used, refused, good

def _work_features(p, mid):
    mm = _members(p)
    m = mm.get(mid)
    if m is None:
        return [0.0] * 7
    return [1.0, 1.0 if _i(m[1]) else 0.0,
            min(1.0, _i(m[6])), min(1.0, _i(m[5])),
            min(1.0, _i(m[4]) / 5.0), _history_bonus(p, mid) / 3.0,
            1.0 if _i(m[2]) else 0.0]

def _fit_work_model():
    dat = _S['work_samples']
    if len(dat) < 5:
        return
    w = _S['work_model']
    for _ in range(12):
        g = [0.0] * len(w)
        for x, y in dat[-2000:]:
            pr = _sig(_dot(w, x))
            for k in range(len(w)):
                g[k] += (y - pr) * x[k]
        for k in range(len(w)):
            w[k] = max(-6.0, min(6.0, w[k] + 0.08 * g[k] / (1.0 + 0.02 * len(dat))))

def _work_success(p, mid):
    return _sig(_dot(_S['work_model'], _work_features(p, mid)))

def _history_bonus(p, mid):
    b = 0.0
    fname = str(p.get('file', ''))
    for e in p.get('history', []):
        if len(e) >= 4 and _i(e[1], -1) == mid:
            op = str(e[2])
            obj = e[3]
            same = (str(obj) == fname or obj == p.get('file'))
            if any(k in op for k in ('修订', '编辑', '接手', '评审', '办理', '完成', '指派')):
                b += 1.2 if same else 0.45
            if any(k in op for k in ('拒绝', '改派', '退回', '退件')):
                b -= 1.5
    if mid == p.get('editor'):
        b += 0.6
    if mid == p.get('reviewer'):
        b += 0.6
    return max(-4.0, min(6.0, b))

def _learn(obs, td, pd):
    r = _i(obs.get('round'), 1)
    if _S['round'] != r - 1 or not _S['last_actions']:
        return
    comp_prev = _S['competitor']
    total_n = 0
    for pid, a in _S['last_actions'].items():
        p = pd.get(pid)
        t = td.get(pid)
        snap = _S['snaps'].get(pid)
        if p is None or t is None or snap is None:
            continue
        mm = _members(p)
        joins = 0
        joints = 0
        for mid, typ in a['recipients']:
            m = mm.get(mid)
            if m is None:
                continue
            j = 1 if _i(m[1]) else 0
            jj = 1 if _i(m[3]) > 0 else 0
            joins += j
            joints += jj
            key = (a['reward_idx'], a['trigger'], typ, bool(comp_prev))
            st = _S['join_stats'].setdefault(key, [0, 0, 0])
            st[0] += 1
            st[1] += j
            st[2] += jj
            _S['total_join_obs'] += 1
            total_n += 1
        nrec = max(1, len(a['recipients']))
        old = _S['level'].get(pid, 3)
        if joins == 0 and nrec > 0:
            # A failed offer is evidence that a stronger offer is needed.
            _S['level'][pid] = min(NREW - 1, old + (2 if a['reward_idx'] >= 4 else 1))
        elif joins > 0:
            if _RNG.random() < 0.18:
                _S['level'][pid] = max(0, old - 1)
            elif joins < nrec and _RNG.random() < 0.25:
                _S['level'][pid] = min(NREW - 1, old + 1)
        # Workshop short-term effect, stratified by stage of team adoption.
        s0 = snap['team']
        out = (0.55 * (t[7] - s0[7]) + 1.6 * (t[8] - s0[8]) +
               0.18 * ((t[4] + t[5]) - (s0[4] + s0[5])))
        key = (min(4, s0[3] // 2), min(3, s0[8] // 2), bool(comp_prev))
        d = _S['ws_stats'].setdefault(key, {0: [0.0, 0], 1: [0.0, 0]})
        z = d[1 if a['workshop'] else 0]
        z[0] += out
        z[1] += 1
        # Contract hazard model: only projects still in play last week.
        if not snap['signed'] and not snap['lost']:
            y = 1.0 if _signed(t, p) else 0.0
            a_snap = _S['last_actions'].get(pid, {})
            snap['invited'] = min(1.0, len(a_snap.get('recipients', [])) / 4.0)
            snap['work_count'] = min(1.0, _S.get('last_work', {}).get(pid, 0))
            snap['reward_offer'] = REWARDS[a_snap.get('reward_idx', 0)]
            snap['joint_trigger'] = (a_snap.get('trigger') == 'joint')
            x = _feat(snap, r - 1, comp_prev)
            pr = _sig(_dot(_S['w'], x))
            lr = 0.035
            for k in range(len(_S['w'])):
                g = (y - pr) * x[k] - 0.0007 * _S['w'][k]
                _S['w'][k] = max(-8.0, min(8.0, _S['w'][k] + lr * g))
            yc = 1.0 if _lost(p) else 0.0
            pc = _sig(_dot(_S['cw'], x))
            for k in range(len(_S['cw'])):
                gc = (yc - pc) * x[k] - 0.0008 * _S['cw'][k]
                _S['cw'][k] = max(-8.0, min(8.0, _S['cw'][k] + 0.025 * gc))
            if y > 0:
                ds = _i(p.get('seats', 0)) - snap['seats']
                if ds <= 0:
                    ds = _i(p.get('ledger', [0])[0], 0) // 5900
                _S['seat_sum'] += max(1, ds)
                _S['seat_n'] += 1
                _S['sign_n'] += 1
    # Learn handler willingness from newly visible workflow events.
    sent = {}
    for q in _S['work_sent']:
        if len(q) == 4:
            sent.setdefault((q[0], q[3], q[1]), []).append(q[2])
    for pid, p in pd.items():
        for e in p.get('events', []):
            if len(e) < 5:
                continue
            key = (_i(p.get('id'), pid), _i(e[0]), _i(e[1], -1), str(e[2]), _i(e[3], -1), _i(e[4], -1))
            if key in _S['work_seen']:
                continue
            _S['work_seen'].add(key)
            thinglist = sent.get((key[0], key[2], key[4]))
            if not thinglist:
                continue
            txt = str(e[2])
            good = any(k in txt for k in ('修订', '编辑', '评审', '办结', '完成', '签收', '交付', '接手'))
            bad = any(k in txt for k in ('请求改派', '改派', '拒绝', '退回', '退件'))
            if good and not bad:
                y = 1.0
            elif bad:
                y = 0.0
            else:
                continue
            _S['work_samples'].append((_work_features(p, key[2]), y))
    _fit_work_model()
    # Pooled workshop effect estimate.
    num = 0.0
    den = 0.0
    for key, d in _S['ws_stats'].items():
        a0, a1 = d[0], d[1]
        if a0[1] >= 4 and a1[1] >= 4:
            wgt = min(a0[1], a1[1])
            num += wgt * (a1[0] / a1[1] - a0[0] / a0[1])
            den += wgt
    if den > 0:
        _S['ws_gain'] = max(-1.0, min(3.0, 0.7 * _S['ws_gain'] + 0.3 * num / den))

def _avg_seats(t=None, p=None):
    if _S['seat_n'] >= 3:
        return max(1.0, min(8.0, _S['seat_sum'] / _S['seat_n']))
    if t is not None:
        return max(1.0, min(6.0, (t[1] - t[10]) * 0.65))
    return 3.0

def _estimate_values(td, pd, r, competitor):
    seat = _avg_seats()
    inc = 59.0 * seat
    vals = [0.0, 0.0, 0.0, 0.0, 0.0]
    n = 0
    for pid, p in pd.items():
        t = td.get(pid)
        if t is None:
            continue
        snap = _snapshot(t, p)
        if snap['signed'] or snap['lost']:
            continue
        x = _feat(snap, r, competitor)
        b = _sig(_dot(_S['w'], x)) * inc
        x2 = list(x)
        x2[1] += 1.0 / 6.0
        x2[2] += 0.20
        x2[12] += 0.14
        v_join = _sig(_dot(_S['w'], x2)) * inc - b + 0.55 * _sig(_dot(_S['w'], x)) * 59.0
        x3 = list(x)
        x3[4] += 0.25
        x3[5] += 0.25
        v_joint = _sig(_dot(_S['w'], x3)) * inc - b
        x4 = list(x)
        x4[6] = 1.0
        v_done = _sig(_dot(_S['w'], x4)) * inc - b
        x5 = list(x)
        x5[3] += 0.25
        x5[4] += 0.12
        v_guest = max(0.0, _sig(_dot(_S['w'], x5)) * inc - b)
        vals[0] += max(0.0, v_join)
        vals[1] += max(0.0, v_guest)
        vals[2] += max(0.0, v_joint)
        vals[3] += max(0.0, v_done)
        vals[4] += _sig(_dot(_S['w'], x))
        n += 1
        if n >= 160:
            break
    if n == 0:
        return 32.0, 12.0, 14.0, 30.0, 0.08, seat
    # Reasonable floors prevent the learned model from shutting down exploration.
    return (max(8.0, min(90.0, vals[0] / n)),
            max(3.0, min(45.0, vals[1] / n)),
            max(4.0, min(70.0, vals[2] / n)),
            max(5.0, min(160.0, vals[3] / n)),
            max(0.005, min(0.6, vals[4] / n)), seat)

def _arm_score(idx, trigger, typ, competitor, vstaff, vguest, vjoint):
    key = (idx, trigger, typ, bool(competitor))
    n = j = jj = 0
    st = _S['join_stats'].get(key)
    if st:
        n += st[0]; j += st[1]; jj += st[2]
    key2 = (idx, trigger, typ, not bool(competitor))
    st2 = _S['join_stats'].get(key2)
    if st2:
        n += 0.35 * st2[0]; j += 0.35 * st2[1]; jj += 0.35 * st2[2]
    prior = 0.26 if typ == 'staff' else 0.18
    p = (j + 4.0 * prior) / (n + 4.0)
    q = (jj + 0.9) / (n + 3.0)
    q = min(q, p)
    cost = REWARDS[idx] * (p if trigger == 'join' else q)
    val = p * (vstaff if typ == 'staff' else vguest) + q * vjoint - cost - 0.35
    explore = 0.9 * math.sqrt(math.log(2.0 + _S['total_join_obs']) / (2.0 + n))
    return val + explore

# ---- State enrichment (overrides the minimal snapshot above) ----
def _snapshot(t, p, workshop=False):
    mm = _members(p)
    ij = ej = ai = ae = 0
    for k, m in mm.items():
        if _i(m[1]):
            if k <= 5:
                ij += 1
            else:
                ej += 1
        if _i(m[2]):
            if k <= 5:
                ai += 1
            else:
                ae += 1
    return {
        'team': list(t), 'complete': bool(p.get('complete')),
        'edited': bool(p.get('edited')), 'stage': str(p.get('stage', '')),
        'workshop': bool(workshop),
        'review_pending': ('评审' in str(p.get('stage', ''))),
        'seats': _i(p.get('seats', 0)), 'signed': _signed(t, p),
        'lost': _lost(p), 'internal_joined': max(1, ij),
        'external_joined': ej, 'active_internal': ai, 'active_external': ae,
        'int_contacts': max(1, t[1] - t[10]), 'ext_contacts': t[10],
        'version': _i(p.get('version', 1), 1),
        'invited': 0.0, 'work_count': 0.0, 'reward_offer': 0.0,
        'joint_trigger': False,
    }

def _event_penalties2(p):
    used = set()
    refused = set()
    ver = _i(p.get('version', 1), 1)
    pid = _i(p.get('id'), -1)
    work_words = ('接手', '修订', '编辑', '评审', '退回', '改派',
                  '办结', '完成', '签收', '交付', '请求', '转交', '通知')
    for e in p.get('events', []):
        if len(e) < 5:
            continue
        mid, what, v = _i(e[1], -1), str(e[2]), _i(e[3], -1)
        if mid <= 0 or not any(k in what for k in work_words):
            continue
        if v == ver or v <= 0:
            used.add(mid)
            if any(k in what for k in ('改派', '拒绝', '退回', '退件')):
                refused.add(mid)
    for q in _S['work_sent']:
        if q[0] == pid and q[1] == ver:
            used.add(q[2])
    return used, refused

def _arm_value(idx, trig, typ, competitor, vstaff, vguest, vjoint, scale=1.0):
    key = (idx, trig, typ, bool(competitor))
    n = j = jj = 0.0
    st = _S['join_stats'].get(key)
    if st:
        n += st[0]; j += st[1]; jj += st[2]
    st2 = _S['join_stats'].get((idx, trig, typ, not bool(competitor)))
    if st2:
        n += 0.35 * st2[0]; j += 0.35 * st2[1]; jj += 0.35 * st2[2]
    prior = 0.26 if typ == 'staff' else 0.18
    p = (j + 4.0 * prior) / (n + 4.0)
    q = (jj + 0.9) / (n + 3.0)
    q = min(q, p * 0.92)
    pay = REWARDS[idx] * (p if trig == 'join' else q)
    base = vstaff if typ == 'staff' else vguest
    raw = (p * base + q * vjoint - pay - 0.35) * scale
    explore = 0.65 * math.sqrt(math.log(2.0 + _S['total_join_obs']) / (2.0 + n))
    return raw + explore

def _marginals(s, r, competitor, p):
    x = _feat(s, r, competitor)
    b = _sig(_dot(_S['w'], x))
    ij = s['internal_joined']
    rev = 59.0 * ij * b
    x1 = list(x); x1[1] += 1.0 / 6.0; x1[2] += 0.20; x1[4] += 0.12; x1[12] += 0.14
    b1 = _sig(_dot(_S['w'], x1))
    vstaff = 59.0 * (ij + 1) * b1 - rev
    x2 = list(x); x2[1] += 1.0 / 6.0; x2[3] += 0.30; x2[4] += 0.18; x2[12] += 0.10
    b2 = _sig(_dot(_S['w'], x2))
    vguest = 59.0 * ij * (b2 - b)
    if s['review_pending'] and not p.get('review_access'):
        vguest += 3.0 * b2
    x3 = list(x); x3[4] += 0.25; x3[5] += 0.25
    b3 = _sig(_dot(_S['w'], x3))
    vjoint = 59.0 * ij * (b3 - b) + 1.2 * b3
    due = s['team'][2]
    urgency = 1.0 + 0.16 * max(0, 4 - (due - r))
    if not s['complete'] and due - r <= 4:
        urgency += 0.18
    urgency = min(1.8, urgency)
    vstaff = max(2.0 + 14.0 * b, min(90.0, vstaff * urgency))
    vguest = max(0.8 + 2.0 * b, min(35.0, vguest * urgency))
    vjoint = max(1.5 + 2.0 * b, min(45.0, vjoint * urgency))
    if competitor:
        vstaff *= 0.93; vguest *= 0.93; vjoint *= 0.93
    churn = _sig(_dot(_S['cw'], x))
    protect = (1.0 + 1.8 * churn) * (0.5 + 0.5 * b)
    vstaff *= protect; vguest *= protect; vjoint *= protect
    return b, vstaff, vguest, vjoint, x, rev

def _candidates(p, t, r, competitor):
    s = _snapshot(t, p)
    if s['signed'] or s['lost']:
        return []
    b, vstaff, vguest, vjoint, x, rev = _marginals(s, r, competitor, p)
    recs = {}
    for aud in ('staff', 'guest', 'all'):
        rr = _recipients(p, aud)
        recs[aud] = rr
    av = {}
    for idx in range(NREW):
        for trig in ('join', 'joint'):
            av[(idx, trig, 'staff')] = _arm_value(idx, trig, 'staff', competitor, vstaff, vguest, vjoint)
            av[(idx, trig, 'guest')] = _arm_value(idx, trig, 'guest', competitor, vstaff, vguest, vjoint)
    ws_effect = -12.0 + _S['ws_gain'] * vjoint * 0.55 + 1.0 * b
    # The no-action arm must always exist.
    out = [(0.0, 0.0, 0.0, 0, 'staff', 'join', 0, False, [])]
    for ws in (False, True):
        wsv = ws_effect if ws else 0.0
        for aud in ('staff', 'guest', 'all'):
            rr = recs[aud]
            n = len(rr)
            if n == 0 and not ws:
                continue
            if n == 0 and aud != 'staff':
                continue
            ns = sum(1 for _, typ in rr if typ == 'staff')
            ng = n - ns
            for idx in range(NREW):
                commit = REWARDS[idx] * n
                for trig in ('join', 'joint'):
                    val = (av[(idx, trig, 'staff')] * ns +
                           av[(idx, trig, 'guest')] * ng + wsv)
                    need = commit + 0.35 * n + (12.0 if ws else 0.0)
                    out.append((val, need, commit, n, aud, trig, idx, ws, rr))
    return out

# ---- Aggregate reward-response models fitted on all observed invitation results ----
_S['p_par'] = [-1.15, 0.38, -0.18, -0.35, 0.02, 0.05]
_S['q_par'] = [-1.25, 0.32, -0.20, -0.30, 0.08, 0.04]

def _rfeat(idx, trig, typ, competitor):
    return [1.0, math.sqrt(REWARDS[idx]) / 3.2,
            1.0 if competitor else 0.0,
            1.0 if typ == 'guest' else 0.0,
            1.0 if trig == 'joint' else 0.0,
            REWARDS[idx] / 45.0 * (1.0 if competitor else 0.0)]

def _fit_logit(par, dat, ycol, prior):
    cells = []
    for (idx, trig, typ, comp), st in dat.items():
        if st[0] > 0:
            x = _rfeat(idx, trig, typ, comp)
            cells.append((x, st[0], st[ycol], 1.0 if comp == bool(_S['competitor']) else 0.65))
    for _ in range(18):
        g = [0.0] * len(par)
        for x, n, y, wt in cells:
            base = sum(a * b for a, b in zip(par, x))
            p = _sig(min(20.0, max(-20.0, base)))
            d = wt * n * (y / n - p)
            for k in range(len(par)):
                g[k] += d * x[k]
        for k in range(len(par)):
            g[k] -= 0.22 * (par[k] - prior[k])
            par[k] = max(-7.0, min(7.0, par[k] + 0.055 * g[k] / (1.0 + 0.005 * len(cells))))

def _fit_join():
    dat = _S['join_stats']
    if not dat:
        return
    _fit_logit(_S['p_par'], dat, 1, [-1.15, 0.38, -0.18, -0.35, 0.02, 0.05])
    _fit_logit(_S['q_par'], dat, 2, [-1.25, 0.32, -0.20, -0.30, 0.08, 0.04])

def _arm_value2(idx, trig, typ, competitor, vstaff, vguest, vjoint, scale=1.0):
    x = _rfeat(idx, trig, typ, competitor)
    p = _sig(min(12.0, max(-12.0, sum(a * b for a, b in zip(_S['p_par'], x)))))
    q = _sig(min(12.0, max(-12.0, sum(a * b for a, b in zip(_S['q_par'], x)))))
    key = (idx, trig, typ, bool(competitor))
    st = _S['join_stats'].get(key)
    n = st[0] if st else 0.0
    if n > 0:
        p = (p * 5.0 + st[1]) / (5.0 + n)
        q = (q * 4.0 + st[2]) / (4.0 + n)
    q = min(q, p * 0.95)
    cost = REWARDS[idx] * (p if trig == 'join' else q)
    base = vstaff if typ == 'staff' else vguest
    raw = (p * base + q * vjoint - cost - 0.35) * scale
    explore = 0.45 * math.sqrt(math.log(3.0 + _S['total_join_obs']) / (3.0 + n))
    return raw + explore

def _candidates2(p, t, r, competitor):
    s = _snapshot(t, p)
    if s['signed'] or s['lost']:
        return []
    b, vstaff, vguest, vjoint, x, rev = _marginals(s, r, competitor, p)
    recs = {a: _recipients(p, a) for a in ('staff', 'guest', 'all')}
    av = {}
    for idx in range(NREW):
        for trig in ('join', 'joint'):
            av[(idx, trig, 'staff')] = _arm_value2(idx, trig, 'staff', competitor, vstaff, vguest, vjoint)
            av[(idx, trig, 'guest')] = _arm_value2(idx, trig, 'guest', competitor, vstaff, vguest, vjoint)
    ws_effect = -12.0 + max(0.0, _S['ws_gain']) * vjoint * 0.55 + 1.2 * b
    out = [(0.0, 0.0, 0.0, 0, 'staff', 'join', 0, False, [])]
    for ws in (False, True):
        wsv = ws_effect if ws else 0.0
        for aud in ('staff', 'guest', 'all'):
            rr = recs[aud]
            n = len(rr)
            if not n and (not ws or aud != 'staff'):
                continue
            ns = sum(1 for _, typ in rr if typ == 'staff')
            ng = n - ns
            for idx in range(NREW):
                commit = REWARDS[idx] * n
                for trig in ('join', 'joint'):
                    val = av[(idx, trig, 'staff')] * ns + av[(idx, trig, 'guest')] * ng + wsv
                    need = commit + 0.35 * n + (12.0 if ws else 0.0)
                    out.append((val, need, commit, n, aud, trig, idx, ws, rr))
    # Randomized policy exploration to identify the reward response function.
    pid = _i(p.get('id'), 0)
    if (pid * 73 + r * 17) % 11 == 0:
        idx = (pid // 3 + r * 2 + (pid % 7)) % NREW
        trig = 'joint' if (pid + r) % 3 == 0 else 'join'
        ws = (pid + 2 * r) % 11 == 0
        aud = 'all' if (pid + r) % 2 == 0 else 'staff'
        rr = recs[aud]
        if rr:
            n = len(rr)
            ns = sum(1 for _, typ in rr if typ == 'staff')
            ng = n - ns
            val = (av[(idx, trig, 'staff')] * ns + av[(idx, trig, 'guest')] * ng +
                   (ws_effect if ws else 0.0) + 0.60 * math.sqrt(math.log(2 + r)) * n)
            need = REWARDS[idx] * n + 0.35 * n + (12.0 if ws else 0.0)
            out.append((val, need, REWARDS[idx] * n, n, aud, trig, idx, ws, rr))
    return out

# ---- File handoff and external-review scheduling ----
def _work_schedule(td, pd, r, competitor, cash_fen, vs, vg, vj, vd, cp, seat):
    agency_cap = {}
    for p in pd.values():
        for m in p.get('members', []):
            if len(m) < 8:
                continue
            org = _i(m[7])
            if org > 0 and _i(m[0]) >= 6:
                cap = min(_i(m[5], 0), _i(m[6], 0))
                agency_cap[org] = max(agency_cap.get(org, 0), cap)
    used_agency = {k: 0 for k in agency_cap}
    work = []
    seen_pids = set()
    rows = []
    for pid, p in pd.items():
        t = td.get(pid)
        if t is None or p.get('complete'):
            continue
        stage = str(p.get('stage', ''))
        s = _snapshot(t, p)
        if s['signed'] or s['lost'] or '在途' in stage or '已交付' in stage:
            continue
        b, vstaff, vguest, vjoint, x, rev = _marginals(s, r, competitor, p)
        xd = list(x); xd[6] = 1.0
        delta = _sig(_dot(_S['w'], xd)) - b
        value = max(0.0, delta) * 59.0 * min(6.0, s['internal_joined']) + 1.5 * b
        dleft = s['team'][2] - r
        if dleft <= 3:
            value *= 1.20 + 0.10 * (3 - dleft)
        elif dleft > 7:
            value *= 0.82
        # Probability that the paperwork intervention actually changes contract odds.
        value = min(170.0, value * (0.45 + 0.35 * b))
        mm = _members(p)
        used, refused = _event_penalties2(p)
        ver = s['version']
        cand = []
        need_handoff = (any(k in stage for k in ('接手', '待修', '重新')) and not p.get('edited'))
        if need_handoff:
            for mid in range(1, 6):
                m = mm.get(mid)
                if m is None or not _i(m[1]) or _i(m[6]) <= 0:
                    continue
                if mid in used or (pid, ver, 'handoff', mid) in _S['work_sent']:
                    continue
                sc = (_history_bonus(p, mid) * 1.3 + 0.20 * min(10, _i(m[4])) +
                      0.8 * _i(m[2]) + 0.35 * (_i(m[3]) > 0) -
                      5.0 * (mid in refused) + 3.0 * _work_success(p, mid) +
                      0.15 * _RNG.random())
                cand.append(('handoff', mid, sc))
        need_review = (p.get('reviewer') is not None and not p.get('review_access') and
                       not any(k in stage for k in ('在途', '已交付')))
        if need_review:
            for mid in range(6, 9):
                m = mm.get(mid)
                if m is None or not _i(m[1]):
                    continue
                if mid in used or (pid, ver, 'review', mid) in _S['work_sent']:
                    continue
                org = _i(m[7])
                cap = agency_cap.get(org, 0)
                if cap <= 0:
                    continue
                sc = (_history_bonus(p, mid) * 1.3 + 0.18 * min(10, _i(m[4])) +
                      0.8 * _i(m[2]) + 0.30 * (_i(m[3]) > 0) -
                      5.0 * (mid in refused) + 3.0 * _work_success(p, mid) -
                      0.5 * (used_agency.get(org, 0) / (cap + 1.0)) + 0.15 * _RNG.random())
                cand.append(('review', mid, sc))
        if cand:
            cand.sort(key=lambda z: -z[2])
            picks = []
            kinds = set()
            for thing0, mid0, sc0 in cand:
                if thing0 in kinds or sc0 <= -0.5:
                    continue
                kinds.add(thing0)
                picks.append((thing0, mid0, sc0))
                if len(picks) >= 2:
                    break
            for thing0, mid0, sc0 in picks:
                rows.append((value - 5.0, pid, [(thing0, mid0, sc0)]))
    rows.sort(key=lambda z: (-z[0], z[1], z[2][0][2]))
    budget = min(cash_fen // 500, 1800)
    # Reserve enough cash for at least a low-cost invitation round.
    budget = min(budget, max(0, cash_fen // 500 - 100))
    used_kind = set()
    _S['this_work'] = {}
    for score, pid, cand in rows:
        if len(work) >= budget or score <= -2.0:
            continue
        for thing, mid, sc in cand:
            if (pid, thing) in used_kind:
                continue
            p = pd[pid]
            if thing == 'review':
                org = _i(_members(p)[mid][7])
                cap = agency_cap.get(org, 0)
                if used_agency.get(org, 0) >= cap:
                    continue
                used_agency[org] = used_agency.get(org, 0) + 1
            work.append([pid, thing, mid])
            used_kind.add((pid, thing))
            _S['work_sent'].add((pid, _i(p.get('version', 1), 1), thing, mid))
            z = _S['this_work']
            z[pid] = z.get(pid, 0) + 1
            break
    return work

# ---- Lagrangian weekly campaign allocation ----
def _select_arms(td, pd, r, competitor, cash_fen, work_cost):
    cash = cash_fen - work_cost
    shares = [0.0, 0.22, 0.26, 0.30, 0.34, 0.42, 0.52, 0.68, 0.92]
    cap_yuan = cash / 100.0 * shares[min(8, max(1, r))]
    cap = max(0.0, min(cash / 100.0, cap_yuan))
    arms = {}
    pool = []
    floor = 0.16 + (0.04 if competitor else 0.0)
    for pid, p in pd.items():
        t = td.get(pid)
        if t is None:
            continue
        cands = _candidates2(p, t, r, competitor)
        if not cands:
            continue
        level = _S['level'].get(pid, 3)
        arr = []
        for c in cands:
            val, need, commit, n, aud, trig, idx, ws, rr = c
            if need > cap and cap > 0:
                continue
            if n > 0 and idx != level and not (c[0] > 0 and ws):
                val -= min(1.2, 0.035 * abs(idx - level) * n)
            arr.append((val, need, c))
        pool.append((pid, arr))
    def choose(lam):
        out = {}
        total = 0.0
        for pid, arr in pool:
            bv = 0.0
            bc = None
            for val, need, c in arr:
                z = val - lam * need
                if z > bv:
                    bv = z; bc = c
            if bc is not None and bv > 0:
                out[pid] = bc
                total += bc[1]
        return out, total
    lo, hi = floor, 30.0
    for _ in range(27):
        mid = 0.5 * (lo + hi)
        out, total = choose(mid)
        if total <= cap + 1e-9:
            hi = mid
        else:
            lo = mid
    best, btotal = choose(hi)
    # Any remaining budget can fund positive arms with the best value density.
    left = cap - btotal
    if left > 0:
        extra = []
        for pid, arr in pool:
            for val, need, c in arr:
                if c[4] == 'staff' and c[3] == 0 and not c[7]:
                    continue
                if pid not in best and need * 100 <= left and val > 0:
                    extra.append((val / max(1.0, need), val, pid, c))
        extra.sort(reverse=True)
        for _, _, pid, c in extra:
            if pid in best or c[1] > left:
                continue
            best[pid] = c
            left -= c[1]
    return best

def _validate(action, td, pd, cash_fen):
    used_pids = set()
    max_fen = 0
    for b in action.get('batches', []):
        if set(b.keys()) - {'teams', 'audience', 'trigger', 'reward_yuan', 'workshop'}:
            raise ValueError('unknown field')
        aud = b['audience']
        trig = b['trigger']
        rw = b['reward_yuan']
        if aud not in ('staff', 'guest', 'all') or trig not in ('join', 'joint'):
            raise ValueError('enum')
        if not isinstance(rw, int) or rw < 0 or not isinstance(b['workshop'], bool):
            raise ValueError('type')
        for pid in b['teams']:
            if not isinstance(pid, int) or pid < 1 or pid > 480 or pid in used_pids:
                raise ValueError('team')
            used_pids.add(pid)
            p = pd.get(pid)
            if p is None:
                raise ValueError('no project')
            rr = _recipients(p, aud)
            max_fen += rw * len(rr) * 100 + 35 * len(rr) + (1200 if b['workshop'] else 0)
    wseen = set()
    for row in action.get('work', []):
        if len(row) != 3:
            raise ValueError('work row')
        pid, thing, mid = row
        if not isinstance(pid, int) or pid < 1 or pid > 480:
            raise ValueError('work pid')
        if thing not in ('handoff', 'review'):
            raise ValueError('work thing')
        if not isinstance(mid, int):
            raise ValueError('work mid')
        if thing == 'handoff' and not (1 <= mid <= 5):
            raise ValueError('handoff mid')
        if thing == 'review' and not (6 <= mid <= 8):
            raise ValueError('review mid')
        if (pid, thing) in wseen:
            raise ValueError('work duplicate')
        wseen.add((pid, thing))
        if mid not in _members(pd[pid]):
            raise ValueError('no member')
        max_fen += 500
    if max_fen > cash_fen:
        raise ValueError('cash %d > %d' % (max_fen, cash_fen))
    if len(__import__('json').dumps(action, separators=(',', ':'))) > 260000:
        raise ValueError('size')
    return max_fen

def decide(observation):
    obs = observation if isinstance(observation, dict) else {}
    r = _i(obs.get('round'), 1)
    cash_fen = _i(obs.get('cash_fen'), 0)
    competitor = bool(obs.get('competitor_offer'))
    td = {}
    for t in obs.get('teams', []):
        if len(t) >= 11:
            td[_i(t[0], -1)] = t
    pd = {}
    for p in obs.get('projects', []):
        if isinstance(p, dict):
            pd[_i(p.get('id'), -1)] = p
    _learn(obs, td, pd)
    _fit_join()
    _S['round'] = r
    _S['competitor'] = competitor
    vs, vg, vj, vd, cp, seat = _estimate_values(td, pd, r, competitor)
    work = _work_schedule(td, pd, r, competitor, cash_fen, vs, vg, vj, vd, cp, seat)
    # A dense, moderate, joint-work-conditioned campaign is the dominant
    # baseline.  Labelled experiments are confined to a small fraction of
    # spaces so that exploration cannot destroy the campaign's economics.
    best = {}
    last = {}
    for pid, p in pd.items():
        t = td.get(pid)
        if t is None:
            continue
        ss = _snapshot(t, p)
        if ss['signed'] or ss['lost']:
            continue
        rr = _recipients(p, 'staff')
        if p.get('reviewer') is not None and not p.get('review_access'):
            online_ext = sum(1 for m in p['members'] if m[0] >= 6 and m[1])
            if online_ext == 0:
                rr = _recipients(p, 'all')
        idx = 3
        trig = 'joint'
        aud = 'staff' if all(typ == 'staff' for _, typ in rr) else 'all'
        ws = False
        ws_value = max(0.0, _S['ws_gain']) * vj * 0.4 + 1.5 * cp * 59.0 * seat
        if (False and
                (pid * 17 + r * 7) % 41 == 0 and
                ss['team'][8] == 0 and ss['internal_joined'] >= 3):
            ws = True
        if (pid * 31 + r * 19) % 23 == 0:
            idx = (pid // 7 + 2 * r) % 5
            trig = 'join' if (pid + r) % 4 == 0 else 'joint'
            aud = 'staff' if (pid + r) % 9 == 0 else 'all'
            rr = _recipients(p, aud)
        if not rr:
            rr = _recipients(p, 'staff')
            aud = 'staff'
        n = len(rr)
        need = REWARDS[idx] * n + 0.35 * n + (12.0 if ws else 0.0)
        best[pid] = (0.0, need, REWARDS[idx] * n, n, aud, trig, idx, ws, rr)
    groups = {}
    snaps = {}
    for pid, c in best.items():
        val, need, commit, n, aud, trig, idx, ws, rr = c
        if n == 0 and not ws:
            continue
        key = (aud, trig, REWARDS[idx], ws)
        groups.setdefault(key, []).append(pid)
        last[pid] = {'recipients': rr, 'reward_idx': idx, 'trigger': trig, 'workshop': ws}
    for pid, p in pd.items():
        t = td.get(pid)
        if t is not None:
            ss = _snapshot(t, p, workshop=(pid in last and last[pid]['workshop']))
            aa = last.get(pid, {})
            ss['invited'] = min(1.0, len(aa.get('recipients', [])) / 4.0)
            ss['work_count'] = min(1.0, _S.get('this_work', {}).get(pid, 0))
            ss['reward_offer'] = REWARDS[aa.get('reward_idx', 0)]
            ss['joint_trigger'] = (aa.get('trigger') == 'joint')
            snaps[pid] = ss
    batches = []
    for (aud, trig, rw, ws), ids in groups.items():
        ids.sort()
        batches.append({'teams': ids, 'audience': aud, 'trigger': trig,
                        'reward_yuan': int(rw), 'workshop': bool(ws)})
    batches.sort(key=lambda b: (-len(b['teams']), b['audience'], b['trigger'], b['reward_yuan']))
    action = {'batches': batches, 'work': work}
    try:
        _validate(action, td, pd, cash_fen)
    except Exception:
        # Guaranteed legal fallback: remove costly items in low-value order.
        while True:
            try:
                _validate(action, td, pd, cash_fen)
                break
            except Exception:
                if action['work']:
                    row = action['work'].pop()
                    _S['work_sent'].discard((row[0], _i(pd[row[0]].get('version', 1), 1), row[1], row[2]))
                    z = _S.get('this_work', {})
                    z[row[0]] = max(0, z.get(row[0], 0) - 1)
                elif action['batches']:
                    action['batches'].sort(key=lambda b: (b['reward_yuan'], len(b['teams'])))
                    b = action['batches'].pop(0)
                    for pid in b['teams']:
                        last.pop(pid, None)
                else:
                    break
    _S['last_actions'] = last
    _S['snaps'] = snaps
    _S['last_work'] = dict(_S.get('this_work', {}))
    return action
