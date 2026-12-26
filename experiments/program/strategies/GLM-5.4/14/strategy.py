import json
import random

_S = {}


def _st():
    if not _S:
        _S.update(stats={}, arm={}, attempts={}, fails={}, blacklist=set(),
                  buyers=set(), refunders=set(), responsive=set(),
                  armstats={}, theme={}, trial_cohort=set(),
                  control_cohort=set(), org_rate=0.03)
    return _S


def _person(st, i):
    s = st['stats'].get(i)
    if s is None:
        s = {'listen_weeks': 0, 'last_listen': -99, 'msg_weeks': 0,
             'msg_listen': 0, 'buy_kept': 0, 'spend_kept': 0,
             'min_price': 99, 'refunds': 0, 'orders': 0}
        st['stats'][i] = s
    return s


def _parse_history(st, hist):
    if not hist:
        return
    for row in hist:
        try:
            i = int(row[0]); wk = int(row[1]); ep = int(row[2])
            msg = int(row[3]); paid = int(row[4])
            refund = int(row[5]); revoke = int(row[6])
        except Exception:
            continue
        s = _person(st, i)
        if ep > 0:
            s['listen_weeks'] += 1
            if wk > s['last_listen']:
                s['last_listen'] = wk
            if msg > 0:
                s['msg_listen'] += 1
                st['responsive'].add(i)
        if msg > 0:
            s['msg_weeks'] += 1
        if paid > 0:
            s['orders'] += 1
            if refund:
                s['refunds'] += 1
                st['refunders'].add(i)
            else:
                s['buy_kept'] += 1
                s['spend_kept'] += paid
                if paid < s['min_price']:
                    s['min_price'] = paid
                st['buyers'].add(i)
        if revoke:
            st['blacklist'].add(i)
    buyers = st['buyers']
    if buyers:
        buys = 0
        for row in hist:
            try:
                i = int(row[0]); msg = int(row[3])
                paid = int(row[4]); refund = int(row[5])
            except Exception:
                continue
            if i in buyers and msg == 0 and paid > 0 and not refund:
                buys += 1
        st['org_rate'] = min(0.2, buys / max(1, 16 * len(buyers)))


def _parse_events(st, events):
    if not events:
        return
    for row in events:
        try:
            i = int(row[0]); sent = int(row[1]); theme_rel = int(row[2])
            trial = int(row[3]); disc = int(row[4]); listened = int(row[5])
            ep = int(row[6]); paid = int(row[7])
            refund = int(row[8]); revoke = int(row[9])
        except Exception:
            continue
        if revoke:
            st['blacklist'].add(i)
        if paid > 0:
            if refund:
                st['refunders'].add(i)
            else:
                st['buyers'].add(i)
                s = _person(st, i)
                s['buy_kept'] += 1
                s['spend_kept'] += paid
                if paid < s['min_price']:
                    s['min_price'] = paid
        if sent:
            st['attempts'][i] = st['attempts'].get(i, 0) + 1
            arm = st['arm'].get(i, 'X')
            a = st['armstats'].setdefault(arm, [0, 0, 0, 0])
            a[0] += 1
            th = 'release' if theme_rel else 'continue'
            t = st['theme'].setdefault(th, [0, 0, 0])
            t[0] += 1
            if listened:
                a[1] += 1
                t[1] += 1
                st['responsive'].add(i)
                st['fails'][i] = 0
            else:
                st['fails'][i] = st['fails'].get(i, 0) + 1
            if paid > 0 and not refund:
                a[2] += 1
                a[3] += paid
                t[2] += 1


def _arm_ev(st, arm, disc, minn=60):
    a = st['armstats'].get(arm)
    if not a or a[0] < minn:
        return None
    br = a[2] / a[0]
    lr = a[1] / a[0]
    ev = br * 0.96 * (29 - disc) - 0.38 - lr * 0.675
    return (ev, br, lr)


def _policy(st, rnd):
    org = st.get('org_rate', 0.03)
    e0 = _arm_ev(st, 'P0', 0)
    e5 = _arm_ev(st, 'P5', 5, 40)
    payer_disc = 0
    if e0 and e5 and e5[0] > e0[0] + 0.05:
        payer_disc = 5
    ref = e0 or e5
    if ref is None:
        cap = 2500
    else:
        br_eff = max(ref[1] - min(org, 0.6 * ref[1]), 0.02)
        ev_eff = br_eff * 0.96 * 29 - 0.38 - ref[2] * 0.675
        if ev_eff >= 0.8:
            cap = 4000
        elif ev_eff >= 0.15:
            cap = 2500
        elif ev_eff >= -0.2:
            cap = 1200
        else:
            cap = 400
    best = None
    for d in (0, 5, 10, 15, 20):
        e = _arm_ev(st, 'N%d' % d, d, 80) or _arm_ev(st, 'O%d' % d, d, 80)
        if e and e[1] >= 0.02 and (best is None or e[0] > best[0]):
            best = (e[0], d, e[1])
    np_disc = best[1] if best else None
    expand = bool(best and best[2] >= 0.05)
    explore = []
    if rnd <= 3:
        for d in (5, 15):
            a = st['armstats'].get('N%d' % d)
            if not a or a[0] < 150:
                explore.append(d)
    th = st['theme']
    rel = th.get('release', [0, 0, 0])
    con = th.get('continue', [0, 0, 0])
    learned = None
    try:
        if rel[0] >= 150 and con[0] >= 150:
            rr = rel[1] / rel[0]
            cc = con[1] / con[0]
            if rr > cc * 1.1:
                learned = 'release'
            elif cc > rr * 1.1:
                learned = 'continue'
    except Exception:
        learned = None
    trial_on = False
    try:
        if 3 <= rnd <= 6 and st['trial_cohort']:
            tc = st['trial_cohort']
            cc2 = st['control_cohort']
            tr = len(tc & st['buyers']) / len(tc)
            cr = (len(cc2 & st['buyers']) / len(cc2)) if cc2 else 0.0
            trial_on = tr >= cr + 0.04 and tr >= 0.06
    except Exception:
        trial_on = False
    pa = _arm_ev(st, 'PA', 0, 150)
    pr = _arm_ev(st, 'PR', 0, 150)
    act_cap = 800 if (pa is None or pa[1] >= 0.012) else 150
    ref_cap = 300 if (pr is None or pr[1] >= 0.008) else 0
    return {'payer_disc': payer_disc, 'payer_cap': cap, 'np_disc': np_disc,
            'np_cap': 2500, 'expand': expand, 'learned': learned,
            'trial_on': trial_on, 'explore': explore,
            'act_cap': act_cap, 'ref_cap': ref_cap}


def _week1(st, obs, info):
    rng = random.Random(4242)
    payers_exp, payers_act, resp_np, others = [], [], [], []
    for i, v in info.items():
        work, last, ep, mem, auth, contact = v
        if not contact or not auth or i in st['blacklist']:
            continue
        s = st['stats'].get(i)
        if i in st['buyers']:
            score = (s['spend_kept'] if s else 0) + (last + 20)
            if mem >= 1:
                payers_act.append((score, i, work))
            else:
                payers_exp.append((score, i, work))
        elif i in st['responsive'] and i not in st['refunders']:
            resp_np.append((i, work))
        elif i not in st['refunders']:
            mw = s['msg_weeks'] if s else 0
            lw = s['listen_weeks'] if s else 0
            others.append((mw, -lw, i, work))
    treat = {}
    payers_exp.sort(reverse=True)
    for score, i, work in payers_exp[:2500]:
        if i % 4 == 0:
            disc, tag = 5, 'P5'
        else:
            disc, tag = 0, 'P0'
        th = 'release' if ((i // 4) % 2 == 0) else 'continue'
        treat[i] = (th, False, disc, tag)
    payers_act.sort(reverse=True)
    for score, i, work in payers_act[:800]:
        th = 'release' if ((i // 4) % 2 == 0) else 'continue'
        treat[i] = (th, False, 0, 'PA')
    rng.shuffle(resp_np)
    n = len(resp_np)
    n_t = min(150, max(0, n // 5))
    trial_ids = resp_np[:n_t]
    rest = resp_np[n_t:]
    thirds = [rest[0::3][:500], rest[1::3][:500], rest[2::3][:500]]
    for grp, (tag, disc) in zip(thirds, (('N0', 0), ('N10', 10), ('N20', 20))):
        for i, work in grp:
            th = 'release' if ((i // 4) % 2 == 0) else 'continue'
            treat[i] = (th, False, disc, tag)
            if tag == 'N0':
                st['control_cohort'].add(i)
    for i, work in trial_ids:
        treat[i] = ('continue', True, 0, 'T')
        st['trial_cohort'].add(i)
    others.sort()
    for mw, nlw, i, work in others[:300]:
        th = 'release' if ((i // 4) % 2 == 0) else 'continue'
        treat[i] = (th, False, 10, 'O10')
    return treat


def _weekn(st, obs, info, rnd):
    pol = _policy(st, rnd)
    upd = obs.get('updates') or [False, False]

    def theme_for(work):
        if pol['learned']:
            return pol['learned']
        try:
            return 'release' if upd[work] else 'continue'
        except Exception:
            return 'continue'

    payers, resp, oth = [], [], []
    for i, v in info.items():
        work, last, ep, mem, auth, contact = v
        if not contact or not auth or i in st['blacklist']:
            continue
        if i in st['buyers']:
            if st['attempts'].get(i, 0) < 4:
                s = st['stats'].get(i)
                score = (s['spend_kept'] if s else 0) + (last + 20)
                payers.append((score, i, work, mem))
        elif i in st['responsive']:
            if st['attempts'].get(i, 0) < 3:
                resp.append((i, work))
        else:
            if st['attempts'].get(i, 0) < 2:
                oth.append((i, work))
    treat = {}
    rng = random.Random(900 + rnd)
    payers.sort(reverse=True)
    exp_cap = pol['payer_cap']
    act_cap = pol['act_cap']
    ref_cap = pol['ref_cap']
    ne = 0
    na = 0
    nr = 0
    for score, i, work, mem in payers:
        if i in st['refunders']:
            if nr >= ref_cap:
                continue
            nr += 1
            treat[i] = (theme_for(work), False, 0, 'PR')
        elif mem >= rnd:
            if na >= act_cap:
                continue
            na += 1
            treat[i] = (theme_for(work), False, 0, 'PA')
        else:
            if ne >= exp_cap:
                continue
            ne += 1
            disc = pol['payer_disc']
            if st['fails'].get(i, 0) >= 2:
                disc = min(disc + 5, 15)
            tag = 'P0' if disc == 0 else ('P5' if disc == 5 else 'PX')
            treat[i] = (theme_for(work), False, disc, tag)
    explore = pol['explore']
    if pol['np_disc'] is not None or explore:
        rng.shuffle(resp)
        n_t = 300 if pol['trial_on'] else 0
        cnt = 0
        ex_cnt = {d: 0 for d in explore}
        for i, work in resp:
            if cnt >= pol['np_cap']:
                break
            if i in st['refunders']:
                continue
            d = pol['np_disc']
            tag = 'N%d' % d if d is not None else None
            for ed in explore:
                if ex_cnt[ed] < 200:
                    ex_cnt[ed] += 1
                    d = ed
                    tag = 'N%d' % ed
                    break
            if d is None:
                break
            cnt += 1
            if cnt <= n_t:
                treat[i] = (theme_for(work), True, 0, 'T')
            else:
                treat[i] = (theme_for(work), False, d, tag)
        if pol['expand'] and pol['np_disc'] is not None:
            rng.shuffle(oth)
            c = 0
            for i, work in oth:
                if c >= 800:
                    break
                if i in st['refunders']:
                    continue
                c += 1
                treat[i] = (theme_for(work), False, pol['np_disc'],
                            'O%d' % pol['np_disc'])
    return treat


def _valid(action):
    try:
        seen = set()
        for b in action.get('batches', []):
            if set(b.keys()) - {'ids', 'message', 'trial', 'discount_yuan'}:
                return False
            ids = b['ids']
            if not isinstance(ids, list) or not ids:
                return False
            for x in ids:
                if not isinstance(x, int) or isinstance(x, bool):
                    return False
                if x < 1 or x > 10000 or x in seen:
                    return False
                seen.add(x)
            if b['message'] not in ('continue', 'release'):
                return False
            if not isinstance(b['trial'], bool):
                return False
            d = b['discount_yuan']
            if not isinstance(d, int) or isinstance(d, bool) or d < 0 or d > 28:
                return False
        return True
    except Exception:
        return False


def _decide(obs):
    st = _st()
    try:
        rnd = int(obs.get('round', 1) or 1)
    except Exception:
        rnd = 1
    rows = obs.get('listeners') or []
    if rnd <= 1:
        _parse_history(st, obs.get('history'))
    else:
        _parse_events(st, obs.get('events'))
    st['arm'] = {}
    info = {}
    for r in rows:
        try:
            i = int(r[0]); work = int(r[1]); last = int(r[2])
            ep = int(r[3]); mem = int(r[4])
            auth = int(r[5]); contact = int(r[6])
        except Exception:
            continue
        info[i] = (work, last, ep, mem, auth, contact)
    if rnd <= 1:
        treat = _week1(st, obs, info)
    else:
        treat = _weekn(st, obs, info, rnd)
    groups = {}
    for i, tg in treat.items():
        theme, trial, disc, tag = tg
        groups.setdefault((theme, bool(trial), int(disc)), []).append(int(i))
        st['arm'][int(i)] = tag
    batches = []
    for (theme, trial, disc), ids in groups.items():
        batches.append({'ids': sorted(ids), 'message': theme,
                        'trial': trial, 'discount_yuan': disc})
    action = {'batches': batches} if batches else {}
    if not _valid(action):
        return {}
    try:
        if len(json.dumps(action)) > 250000:
            return {}
    except Exception:
        return {}
    return action


def decide(observation):
    try:
        return _decide(observation or {})
    except Exception:
        return {}
