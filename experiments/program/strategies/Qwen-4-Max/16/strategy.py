"""Adaptive city merchant-recruitment strategy (Python standard library only)."""
from collections import defaultdict

VISIT = 8000
SETUP = 20000
SUPP = 10000
SHIFT = 6000
CAP = 20
BORROW = 2000
MOVE = 300
NET = 500
NETS = 200
MINNET = 3000

ST = {}

# (bonus multiplier, bonus add yuan, per-order yuan, prior acceptance)
STYLES = [
    (1.10, 10, 1, 0.90),
    (1.00, 0, 1, 0.80),
    (0.80, 0, 2, 0.60),
    (0.60, 0, 3, 0.40),
    (1.20, 20, 0, 0.62),
    (0.90, 0, 0, 0.42),
]


def _reg(d):
    try:
        return (int(str(d)[1:]) - 1) // 6
    except Exception:
        return 0


def _mid(b, d=0.0):
    if isinstance(b, (list, tuple)) and len(b) == 2:
        try:
            return (float(b[0]) + float(b[1])) / 2.0
        except Exception:
            return d
    return d


def _free(m):
    cap = float(m.get('weekly_capacity', 0) or 0)
    rb = m.get('reserved_band')
    if rb:
        used = _mid(rb)
    else:
        vb = m.get('rival_orders_band')
        used = _mid(vb, cap * 0.45) if vb else cap * 0.45
    return max(0.0, cap - used)


def _listing(m, st):
    fc = _free(m)
    est = fc * st['lr']
    lu = float(m.get('last_listed_units', 0) or 0)
    if m.get('joined') and lu > 0:
        return max(lu, 0.6 * est)
    return est


def decide(observation):
    try:
        a = _decide(observation)
        if not isinstance(a, dict):
            return {}
        return a
    except Exception:
        return {}


def _prob(key, st):
    n, a = st['stats'].get(key, (0, 0))
    prior = key[4] if len(key) > 4 else 0.7
    p = (a + 3.0 * prior) / (n + 3.0)
    if n < 12:
        p += 0.10 / (1.0 + n * 0.5)
    return max(0.03, min(0.97, p))


def _survweeks(m, w, L, st):
    """Weeks the merchant is likely to stay active given its own economics."""
    margin = float(m.get('unit_margin_fen', 500) or 0)
    prof = margin * w - 40.0 * L - (250.0 if L > 0 else 0.0)
    if prof >= 0:
        return st['W']
    if prof > -1500:
        return min(st['W'], 5.0)
    return min(st['W'], 2.5)


def _best_offer(m, st, rnd, w, weeks_sub):
    """Pick offer maximising expected net (fen) for this merchant."""
    ask = m.get('requested_bonus_yuan')
    known = ask is not None
    if known:
        base = float(int(ask))
    else:
        base = st['null_base']
    mid = int(m['id']) % 100
    rej = st['rejects'].get(int(m['id']), 0)
    gross = st['val_per_order'] * w * max(0.0, st.get('survW', st['W'])) * 0.88
    best = None
    forced = None
    if rnd <= 2:
        if 70 <= mid < 85:
            forced = (1.00, 0, 1, 0.80)
        elif 85 <= mid < 91:
            forced = (0.80, 0, 2, 0.60)
        elif 91 <= mid < 96:
            forced = (1.20, 20, 0, 0.62)
        elif mid >= 96:
            forced = (0.60, 0, 3, 0.40)
    for s in STYLES:
        mult, add, po, prior = s
        if forced is not None and s != forced:
            continue
        if rnd <= 2 and forced is None:
            if po == 0 or mult <= 0.9:
                continue
        b = int(round(base * mult)) + add
        if rej:
            b = int(round(b * (1.0 + 0.25 * rej))) + 25 * rej
            po = min(3, po + rej)
        b = max(0, b)
        key = (1 if known else 0, mult, add, po)
        p = _prob((key[0], mult, add, po, prior), st)
        sub = po * 100.0 * w * weeks_sub
        net = p * (gross - SETUP - b * 100.0 - sub) - VISIT
        if best is None or net > best[0]:
            best = (net, b, po, (key[0], mult, add, po, prior), p)
    if best is None:
        b = int(round(base * 1.1)) + 10
        return (0.0, b, 1, (1 if known else 0, 1.10, 10, 1, 0.90), 0.9)
    return best


def _decide(obs):
    rnd = int(obs.get('round', 1) or 1)
    rounds = int(obs.get('rounds', 12) or 12)
    cash = int(obs.get('available_cash_fen', 0) or 0)
    hours_total = int(obs.get('field_hours', 960) or 0)
    shifts_avail = int(obs.get('dispatch_shifts', 80) or 0)
    staffing = [int(x) for x in (obs.get('staffing') or [320, 320, 320])]
    if len(staffing) != 3:
        staffing = [320, 320, 320]
    merchants = obs.get('merchants') or []
    cells = obs.get('cells') or []

    st = ST
    if rnd == 1 or 'init' not in st:
        st.clear()
        st['init'] = True
        st['attempts'] = []
        st['ever'] = set()
        st['lr'] = 0.6
        st['sell'] = 0.9
        st['stats'] = {}
        st['rejects'] = {}
        st['null_base'] = 150.0
        st['ask_med'] = 150.0
        st['req_hist'] = []
        st['growth'] = 1.0
        st['svc'] = 0.25
        st['prev'] = {}
        st['treated'] = set()
        st['W'] = 10.5
        st['val_per_order'] = float(NET)

    mmap = {int(m['id']): m for m in merchants}
    for m in merchants:
        if m.get('joined'):
            st['ever'].add(int(m['id']))

    # ---- resolve last week's offer outcomes ----
    for a in st['attempts']:
        if a['accepted'] is None and a['week'] < rnd:
            ok = int(a['id']) in st['ever']
            a['accepted'] = ok
            if not ok:
                st['rejects'][a['id']] = st['rejects'].get(a['id'], 0) + 1
    agg = {}
    for a in st['attempts']:
        if a['accepted'] is None:
            continue
        k = a['style']
        n, acc = agg.get(k, (0, 0))
        agg[k] = (n + 1, acc + (1 if a['accepted'] else 0))
    st['stats'] = agg

    asks = sorted(int(m['requested_bonus_yuan']) for m in merchants
                  if m.get('requested_bonus_yuan') is not None and not m.get('joined'))
    if asks:
        st['ask_med'] = float(asks[len(asks) // 2]) or 120.0
    if st['ask_med'] <= 0:
        st['ask_med'] = 120.0
    # adapt the unknown-ask base toward observed acceptance of the reference style
    ref = (0, 1.10, 10, 1, 0.90)
    n, a = st['stats'].get(ref, (0, 0))
    if n >= 8:
        rate = (a + 1.0) / (n + 2.0)
        if rate < 0.6:
            st['null_base'] *= 1.25
        elif rate > 0.9:
            st['null_base'] *= 0.92
    st['null_base'] = max(0.25 * st['ask_med'], min(3.0 * st['ask_med'], st['null_base']))
    if rnd <= 2:
        st['null_base'] = max(st['null_base'], 0.9 * st['ask_med'])

    # ---- learn listing / sell-through behaviour ----
    ratios, sells = [], []
    for m in merchants:
        if m.get('joined') and m.get('status') == 'active':
            fc = _free(m)
            lu = float(m.get('last_listed_units', 0) or 0)
            lo = float(m.get('last_orders', 0) or 0)
            if lu > 0 and fc > 0:
                ratios.append(lu / fc)
            if lu > 0:
                sells.append(lo / lu)
    if ratios:
        ratios.sort()
        st['lr'] = 0.5 * st['lr'] + 0.5 * min(1.3, ratios[len(ratios) // 2])
    if sells:
        sells.sort()
        st['sell'] = 0.5 * st['sell'] + 0.5 * min(1.0, sells[len(sells) // 2])

    # ---- learn effect of matched special service ----
    if st['prev']:
        tg, cg = [], []
        for mid, po in st['prev'].items():
            m = mmap.get(mid)
            if not m or not m.get('joined') or m.get('status') != 'active':
                continue
            if po < 8:
                continue
            r = float(m.get('last_orders', 0) or 0) / po
            (tg if mid in st['treated'] else cg).append(r)
        if len(tg) >= 6 and len(cg) >= 12:
            tg.sort(); cg.sort()
            eff = tg[len(tg) // 2] - cg[len(cg) // 2]
            st['svc'] = max(0.0, min(0.8, 0.5 * st['svc'] + 0.5 * eff))
    st['prev'] = {int(m['id']): float(m.get('last_orders', 0) or 0)
                  for m in merchants if m.get('joined')}
    st['treated'] = set()

    # ---- cell parsing ----
    cellmap = {}
    for c in cells:
        key = (c['district'], c['slot'])
        cats = {}
        for cc in c.get('categories', []):
            cats[cc['category']] = {
                'R': float(cc.get('requests', 0) or 0),
                'SO': float(cc.get('stockouts', 0) or 0),
                'RM': float(cc.get('rider_misses', 0) or 0),
                'D': float(cc.get('delivered', 0) or 0),
                'S': float(cc.get('scheduled_stock', 0) or 0),
            }
        cellmap[key] = {'C': float(c.get('scheduled_riders', 0) or 0), 'cats': cats}

    total_req = sum(v['R'] for cd in cellmap.values() for v in cd['cats'].values())
    st['req_hist'].append(total_req)
    if len(st['req_hist']) >= 2 and st['req_hist'][-2] > 0:
        g = st['req_hist'][-1] / st['req_hist'][-2]
        st['growth'] = max(0.85, min(1.3, 0.5 * st['growth'] + 0.5 * g))
    growth = st['growth']

    # ---- supply already committed but not yet reflected in last week's actuals ----
    pending = defaultdict(float)
    Jact = defaultdict(float)
    for m in merchants:
        if not m.get('joined'):
            continue
        k = (m['district'], m['slot'], m['category'])
        stt = m.get('status')
        aw = int(m.get('activation_week', 0) or 0)
        if stt == 'onboarding' or aw >= rnd:
            pending[k] += 0.85 * _listing(m, st)
        elif stt == 'active':
            Jact[k] += _listing(m, st)

    # ---- forward-looking supply gap per cell/category ----
    gaps = {}
    any_so = False
    for key, cd in cellmap.items():
        for cat, v in cd['cats'].items():
            k = (key[0], key[1], cat)
            so = v['SO'] * growth
            if v['SO'] > 0:
                any_so = True
            g = so - pending.get(k, 0.0)
            if not any_so:
                alt = v['R'] * growth - v['S'] - Jact.get(k, 0.0) - pending.get(k, 0.0)
                g = max(g, alt)
            gaps[k] = max(0.0, g)
    if not any_so:
        for key, cd in cellmap.items():
            for cat, v in cd['cats'].items():
                k = (key[0], key[1], cat)
                gaps[k] = max(0.0, v['R'] * growth - v['S'] - Jact.get(k, 0.0)
                              - pending.get(k, 0.0))
    overfill = 1.2 if growth <= 1.03 else 1.45
    gap_avail = {k: g * overfill for k, g in gaps.items()}

    # ---- rider headroom per cell ----
    headroom = {}
    fillmap = {}
    for key, cd in cellmap.items():
        fill = 0.0
        tot_r = 0.0
        for cat, v in cd['cats'].items():
            k = (key[0], key[1], cat)
            r = v['R'] * growth
            tot_r += r
            fill += max(0.0, r - v['SO'] * growth) + min(pending.get(k, 0.0), gaps.get(k, 0.0))
        fill = min(fill, tot_r)
        fillmap[key] = fill
        headroom[key] = max(0.0, cd['C'] - fill)

    # baseline shift demand and leftover shift budget for recruit-driven supply
    base_need = 0.0
    for key, cd in cellmap.items():
        ex = fillmap.get(key, 0.0) - cd['C']
        if ex > 0:
            base_need += ex / float(CAP)
    leftover = max(0.0, shifts_avail - base_need)
    tierB = 20.0 * leftover

    st['W'] = max(0.0, rounds - rnd - 0.5)
    weeks_sub = min(2.0, max(0.0, rounds - rnd))
    sw = 2 if rnd <= 10 else (1 if rnd == 11 else 0)

    # ---- candidate recruitment offers ----
    cands = []
    for m in merchants:
        if m.get('joined') or m.get('status') not in ('prospect', 'expired'):
            continue
        mid = int(m['id'])
        if st['rejects'].get(mid, 0) >= 3:
            continue
        k = (m['district'], m['slot'], m['category'])
        g = gap_avail.get(k, 0.0)
        if g < 4:
            continue
        L = _listing(m, st)
        w = min(L, g) * st['sell']
        if w < 3:
            continue
        ck = (m['district'], m['slot'])
        hr = headroom.get(ck, 0.0)
        wa = min(w, hr)
        wb = min(max(0.0, w - wa), tierB)
        vpo = (NET * wa + NETS * wb) / w
        st['val_per_order'] = vpo
        st['survW'] = _survweeks(m, w, L, st)
        net, b, po, style, p = _best_offer(m, st, rnd, w, weeks_sub)
        if net < MINNET:
            continue
        vh = max(1, int(m.get('visit_hours', 2) or 2))
        cands.append([net / vh, mid, m, b, po, style, L, vh, k, p, vpo])
    cands.sort(key=lambda x: -x[0])

    used = [0, 0, 0]
    hours_left = hours_total
    recruit = []
    cash_limit = int(cash * 0.97)
    spent = 0
    reserve = SUPP * 30 + SHIFT * shifts_avail + MOVE * 400
    for c in cands:
        score, mid, m, b, po, style, L, vh, k, p, vpo = c
        if hours_left < vh:
            continue
        g = gap_avail.get(k, 0.0)
        w = min(L, g) * st['sell']
        if w < 3:
            continue
        ck = (m['district'], m['slot'])
        hr = headroom.get(ck, 0.0)
        wa = min(w, hr)
        wb = min(max(0.0, w - wa), tierB)
        vpo = (NET * wa + NETS * wb) / w
        gross = vpo * w * min(st['W'], _survweeks(m, w, L, st)) * 0.88
        sub = po * 100.0 * w * weeks_sub
        net = p * (gross - SETUP - b * 100.0 - sub) - VISIT
        r = _reg(m['district'])
        ob = max(0, used[r] - staffing[r])
        oa = max(0, used[r] + vh - staffing[r])
        bc = BORROW * (oa - ob)
        if net - bc < MINNET:
            continue
        rc = VISIT + SETUP + b * 100 + po * 100 * int(m.get('weekly_capacity', 0) or 0) * sw + bc
        if spent + rc > cash_limit - reserve:
            continue
        recruit.append({'merchant': mid, 'bonus_yuan': int(b), 'per_order_yuan': int(po)})
        st['attempts'].append({'id': mid, 'week': rnd, 'style': style, 'accepted': None})
        gap_avail[k] = max(0.0, g - L)
        headroom[ck] = max(0.0, hr - wa)
        tierB = max(0.0, tierB - wb)
        used[r] += vh
        hours_left -= vh
        spent += rc
        if len(recruit) >= 400:
            break

    # ---- support / special service ----
    support = []
    service = []
    sup_ids = set()
    revived = set()
    svc_boost = defaultdict(float)
    sup_cands = []
    for m in merchants:
        if not m.get('joined'):
            continue
        mid = int(m['id'])
        stt = m.get('status')
        k = (m['district'], m['slot'], m['category'])
        sh = max(1, int(m.get('support_hours', 2) or 2))
        g = gap_avail.get(k, 0.0)
        if stt == 'dormant':
            L = _listing(m, st)
            w = min(L, max(g, 0.35 * L)) * st['sell']
            Wr = min(3.0, float(rounds - rnd + 1))
            net = NET * w * Wr - SUPP
            if net > 3000 and w >= 3:
                kind = m.get('service_request')
                if kind not in ('assortment', 'picking'):
                    kind = 'support'
                sup_cands.append((net / sh, mid, sh, kind, net, k, L))
        elif stt == 'active' and m.get('service_request') in ('assortment', 'picking'):
            base = float(m.get('last_orders', 0) or 0)
            extra = min(base * st['svc'], max(g, 0.25 * base))
            net = NET * extra * 2.2 - SUPP
            if net > 2000 and base >= 10:
                sup_cands.append((net / sh, mid, sh, m['service_request'], net, k, extra))
    if 2 <= rnd <= 4 and len(st['treated']) == 0:
        have = set(c[1] for c in sup_cands)
        extra_pool = []
        for m in merchants:
            mid = int(m['id'])
            if (m.get('joined') and m.get('status') == 'active'
                    and m.get('service_request') in ('assortment', 'picking')
                    and mid not in have):
                base = float(m.get('last_orders', 0) or 0)
                if base >= 15:
                    extra_pool.append((base, mid))
        extra_pool.sort(reverse=True)
        for base, mid in extra_pool[:18]:
            m = mmap[mid]
            sh = max(1, int(m.get('support_hours', 2) or 2))
            k = (m['district'], m['slot'], m['category'])
            sup_cands.append((0.5, mid, sh, m['service_request'], 6000, k,
                              0.2 * base))
    sup_cands.sort(key=lambda x: -x[0])
    for score, mid, sh, kind, net, k, add in sup_cands:
        if hours_left < sh or mid in sup_ids:
            continue
        r = _reg(mmap[mid]['district'])
        ob = max(0, used[r] - staffing[r])
        oa = max(0, used[r] + sh - staffing[r])
        bc = BORROW * (oa - ob)
        if net - bc < 1500 and net < 5000:
            continue
        if spent + SUPP + bc > cash_limit:
            continue
        if kind == 'support':
            support.append(mid)
            revived.add(mid)
        elif mmap[mid].get('status') == 'dormant':
            service.append({'merchant': mid, 'kind': kind})
            revived.add(mid)
            st['treated'].add(mid)
            svc_boost[k] += add
        else:
            service.append({'merchant': mid, 'kind': kind})
            svc_boost[k] += add
            st['treated'].add(mid)
        sup_ids.add(mid)
        gap_avail[k] = max(0.0, gap_avail.get(k, 0.0) - add)
        used[r] += sh
        hours_left -= sh
        spent += SUPP + bc

    # ---- dispatch shifts ----
    rev_sup = defaultdict(float)
    for mid in revived:
        m = mmap.get(mid)
        if m:
            rev_sup[(m['district'], m['slot'], m['category'])] += 0.8 * _listing(m, st)
    marg = []
    for key, cd in cellmap.items():
        C = cd['C']
        fill = fillmap.get(key, 0.0)
        for cat, v in cd['cats'].items():
            k = (key[0], key[1], cat)
            fill += min(svc_boost.get(k, 0.0) + rev_sup.get(k, 0.0), v['R'] * growth)
        if fill <= C:
            continue
        need = int((fill - C + CAP - 1) // CAP)
        need = min(need, shifts_avail)
        prev = min(fill, C)
        for i in range(1, need + 1):
            cur = min(fill, C + CAP * i)
            gain = NET * (cur - prev) - SHIFT
            prev = cur
            if gain > 0:
                marg.append((gain, key, i))
    marg.sort(key=lambda x: -x[0])
    shifts_by_cell = defaultdict(int)
    nshift = 0
    for gain, key, i in marg:
        if nshift >= shifts_avail:
            break
        if shifts_by_cell[key] != i - 1:
            continue
        if spent + SHIFT > cash_limit:
            break
        shifts_by_cell[key] = i
        nshift += 1
        spent += SHIFT
    dispatch = [{'district': k[0], 'slot': k[1], 'shifts': int(n)}
                for k, n in shifts_by_cell.items() if n > 0]

    # ---- next week staffing ----
    next_staff = None
    moved = 0
    if rnd < rounds:
        opp = [0.0, 0.0, 0.0]
        for m in merchants:
            if m.get('joined') or m.get('status') not in ('prospect', 'expired'):
                continue
            k = (m['district'], m['slot'], m['category'])
            g = gap_avail.get(k, 0.0)
            if g <= 2:
                continue
            opp[_reg(m['district'])] += min(_listing(m, st), g)
        for m in merchants:
            if m.get('joined') and m.get('status') == 'dormant':
                opp[_reg(m['district'])] += 0.3 * _listing(m, st)
        tot = sum(opp)
        if tot > 0:
            tgt = [max(60.0, 960.0 * o / tot) for o in opp]
            s = sum(tgt)
            tgt = [960.0 * t / s for t in tgt]
            nxt = [0.3 * staffing[i] + 0.7 * tgt[i] for i in range(3)]
            ni = [int(round(x)) for x in nxt]
            diff = 960 - sum(ni)
            ni[ni.index(max(ni))] += diff
            ni = [max(0, int(x)) for x in ni]
            if sum(ni) == 960:
                next_staff = ni
                moved = sum(max(0, ni[i] - staffing[i]) for i in range(3))
        if next_staff is not None:
            mc = MOVE * moved
            if spent + mc > cash_limit:
                next_staff = None
                moved = 0
            else:
                spent += mc

    # ---- final guard / trimming ----
    def borrow_hours():
        return sum(max(0, used[i] - staffing[i]) for i in range(3))

    def total_cost():
        c = 0
        for r in recruit:
            m = mmap[r['merchant']]
            c += VISIT + SETUP + r['bonus_yuan'] * 100
            c += r['per_order_yuan'] * 100 * int(m.get('weekly_capacity', 0) or 0) * sw
        c += SUPP * (len(support) + len(service))
        c += BORROW * borrow_hours()
        c += MOVE * moved
        c += SHIFT * nshift
        return c

    while recruit and total_cost() > cash:
        r = recruit.pop()
        m = mmap[r['merchant']]
        used[_reg(m['district'])] -= max(1, int(m.get('visit_hours', 2) or 2))
    while (service or support) and total_cost() > cash:
        if service:
            mid = service.pop()['merchant']
        else:
            mid = support.pop()
        m = mmap[mid]
        used[_reg(m['district'])] -= max(1, int(m.get('support_hours', 2) or 2))
    while dispatch and total_cost() > cash:
        d = dispatch[-1]
        d['shifts'] -= 1
        nshift -= 1
        if d['shifts'] <= 0:
            dispatch.pop()
    if next_staff is not None and total_cost() > cash:
        next_staff = None
        moved = 0

    if sum(used) > hours_total or total_cost() > cash:
        return {}

    action = {}
    if recruit:
        action['recruit'] = recruit
    if support:
        action['support'] = sorted(support)
    if service:
        action['service'] = service
    if dispatch:
        action['dispatch'] = dispatch
    if next_staff is not None:
        action['staffing'] = [int(x) for x in next_staff]
    return action
