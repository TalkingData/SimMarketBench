"""Adaptive daily controller for the commuter-shoe online store (stdlib only).

Maximizes settled net contribution P (score = 100*P/(|P|+280000)).
Learns in-process across the 42 openings; every action is sanitized to schema.
"""
import math
from collections import defaultdict

PRICE = {'flex': 299.0, 'support': 369.0}
DEF_COST = {'flex': 126.0, 'support': 168.0}
SEGS = ('stand', 'walk', 'office')
SHOES = ('flex', 'support')
SIZES = tuple(range(36, 44))
CORE = (38, 39, 40, 41)
ARRIVALS = (8, 15, 22, 29, 36)
OUT = 8.5
REV = 11.0
COUPONS = (0, 10, 20, 30)

FIT = {
    'stand': {'support': 1.18, 'flex': 0.88},
    'walk': {'flex': 1.18, 'support': 0.88},
    'office': {'flex': 1.06, 'support': 1.00},
}

H = []


def _new_state():
    return {
    'orders': 0, 'entries': 0, 'days': 0,
    'kept': 0, 'refunded': 0, 'exchanged': 0,
    'reason': defaultdict(int),
    'checkout_used': 0, 'consult_used': 0, 'consult_entries': 0,
    'coupon': {c: {'n': 0, 'sum': 0.0} for c in COUPONS},
    'sold_shoe': defaultdict(int),
    'seg_kept': defaultdict(int),
    'expedited': [],
    'day_orders': {}, 'day_exch': {},
    'visit': {s: {'frac': 0.45, 'n': 0} for s in SEGS},
    'agency': {'req': 0, 'own': 0, 'prem': 1.0},
    'research_count': 0,
    'org_orders': 0, 'org_entries': 0,
    'pair_kept': defaultdict(int), 'pair_att': defaultdict(int),
    'seg_orders': defaultdict(int), 'seg_traffic': defaultdict(float),
    'v_spend': 0.0, 'v_incr_val': 0.0, 'v_won': 0,
    'visit_cooldown': 0, 'last_opp': {},
    'size_demand': defaultdict(int),
}


ST = _new_state()


def _g(d, *keys, default=0):
    cur = d
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur


def _cost(obs):
    c = {}
    for s in SHOES:
        v = _g(obs, 'season', 'standard_cost_fen', s, default=None)
        c[s] = v / 100.0 if isinstance(v, (int, float)) else DEF_COST[s]
    return c


def _tradein(obs, shoe, cost):
    ti = _g(obs, 'season', 'tradein_fen', shoe, default={}) or {}
    ex = _g(obs, 'season', 'excess_tradein_fen', shoe, default={}) or {}
    vals = [v / 100.0 for v in ti.values() if isinstance(v, (int, float))]
    exv = [v / 100.0 for v in ex.values() if isinstance(v, (int, float))]
    if vals:
        a = sum(vals) / len(vals)
        b = sum(exv) / len(exv) if exv else a * 0.7
        return max(0.0, 0.7 * a + 0.3 * b)
    return cost[shoe] * 0.7


def _stock(obs, shoe):
    return (obs.get('stock') or {}).get(shoe, {}) or {}


def _future_arrivals(obs, shoe):
    day = obs.get('day', 1)
    cr = _g(obs, 'season', 'committed_regular', shoe, default={}) or {}
    tot = sum((n or 0) for n in cr.values() if isinstance(n, (int, float)))
    arrived = sum(1 for d in ARRIVALS if d <= day)
    return tot * max(0, 5 - arrived) / 5.0


def _supply_total(obs, shoe):
    day = obs.get('day', 1)
    st = sum((n or 0) for n in _stock(obs, shoe).values())
    fut = _future_arrivals(obs, shoe)
    pend = sum(p for (pd, sh, z, p) in ST['expedited'] if sh == shoe and pd + 3 > day)
    return st + fut + pend


def _update(obs):
    rec = obs.get('recent') or {}
    prev = H[-1] if H else None
    pa = prev['action'] if prev else {}
    po = prev['obs'] if prev else {}
    if rec:
        rday = rec.get('day', obs.get('day', 1) - 1)
        o = rec.get('gross_orders', 0) or 0
        e = rec.get('store_entries', 0) or 0
        ST['orders'] += o
        ST['entries'] += e
        ST['days'] += 1
        ST['day_orders'][rday] = o
        ST['day_exch'][rday] = rec.get('exchanges', 0) or 0
        if prev is not None and (pa.get('visit_bid_yuan', 0) or 0) == 0:
            ST['org_orders'] += o
            ST['org_entries'] += e
        for f in rec.get('fittings') or []:
            out = f.get('outcome')
            p = f.get('pairs', 1) or 1
            try:
                ST['size_demand'][(f.get('shoe', 'flex'), int(f.get('size', 39)))] += p
            except Exception:
                pass
            if out == 'kept':
                ST['kept'] += p
                ST['sold_shoe'][f.get('shoe', 'flex')] += p
                ST['seg_kept'][f.get('segment', 'office')] += p
                key = (f.get('segment', 'office'), f.get('shoe', 'flex'))
                ST['pair_att'][key] += p
                ST['pair_kept'][key] += p
            elif out == 'refunded':
                ST['refunded'] += p
                key = (f.get('segment', 'office'), f.get('shoe', 'flex'))
                ST['pair_att'][key] += p
            elif out == 'exchanged':
                ST['exchanged'] += p
        for k, v in (rec.get('reasons') or {}).items():
            ST['reason'][k] += v or 0
        ss = rec.get('service_slots') or {}
        ST['checkout_used'] += ss.get('checkout_slots', 0) or 0
        cu = rec.get('consultations', 0) or 0
        ST['consult_used'] += cu
        if pa.get('guide') == 'consult':
            ST['consult_entries'] += e
        aa = rec.get('agency_award') or {}
        if aa:
            req = aa.get('requested', 0) or 0
            own = aa.get('own', 0) or 0
            ST['agency']['req'] += req
            ST['agency']['own'] += own
            if req > 0:
                if own < req:
                    ST['agency']['prem'] = min(30.0, ST['agency']['prem'] * 1.4 + 1.0)
                elif ST['agency']['prem'] > 1.0:
                    ST['agency']['prem'] = max(1.0, ST['agency']['prem'] * 0.7)
        if prev is not None and e > 0:
            c = pa.get('coupon_yuan', 0)
            if c in ST['coupon']:
                seg = pa.get('audience', 'office')
                sh = pa.get('shoe', 'flex')
                heat = _g(po, 'market', 'segment_heat', seg, default=100) or 100
                intent = _g(po, 'discovery', 'intent_index', seg, default=100) or 100
                cost = _cost(po)
                paid = PRICE[sh] - c
                opp = (prev.get('opp') or {}).get(sh)
                if not isinstance(opp, (int, float)):
                    opp = _tradein(po, sh, cost)
                val = paid - OUT - 0.05 * paid - opp
                norm = max(2500.0, heat * intent)
                reward = (o * val / e) * (10000.0 / norm)
                ST['coupon'][c]['n'] += 1
                ST['coupon'][c]['sum'] += reward
    lm = _g(obs, 'discovery', 'last_market', default={}) or {}
    if lm and prev is not None:
        seg = pa.get('audience')
        bid = pa.get('visit_bid_yuan', 0) or 0
        br = _g(lm, 'brand', seg, default=0) or 0
        pool = _g(lm, 'pool', seg, default=0) or 0
        v = ST['visit'].get(seg)
        if v is not None and bid > 0 and pool > 0:
            winf = br / float(pool)
            v['n'] += 1
            f = v['frac']
            if winf < 0.45:
                f += 0.08
            elif winf > 0.96:
                f -= 0.10
            elif winf > 0.88:
                f -= 0.06
            elif winf < 0.62:
                f += 0.03
            elif winf > 0.80:
                f -= 0.02
            v['frac'] = max(0.22, min(0.88, f))
        so = lm.get('store_orders') or {}
        for s2 in SEGS:
            ST['seg_orders'][s2] += so.get(s2, 0) or 0
            enq = _g(po, 'channel', 'enquiries', s2, default=0) or 0
            hh = _g(po, 'market', 'segment_heat', s2, default=100) or 100
            ST['seg_traffic'][s2] += enq * hh / 100.0
        if bid > 0:
            spend = (_g(lm, 'paid_fen', default=0) or 0) / 100.0
            entries_y = rec.get('store_entries', 0) or 0
            o_y = rec.get('gross_orders', 0) or 0
            if spend > 0 and entries_y > 0:
                if ST['org_entries'] >= 60:
                    oc = ST['org_orders'] / ST['org_entries']
                else:
                    oc = min(0.6, max(0.03, ST['orders'] / max(1, ST['entries']))) * 0.9
                exp_org = max(0, entries_y - br) * oc
                incr = max(0.0, o_y - exp_org)
                c_y = pa.get('coupon_yuan', 0) or 0
                sh_y = pa.get('shoe', 'flex')
                opp_y = (prev.get('opp') or {}).get(sh_y)
                if not isinstance(opp_y, (int, float)):
                    opp_y = _tradein(po, sh_y, _cost(po))
                paid_y = PRICE[sh_y] - c_y
                kp = _keep_est()
                po_val = kp * (paid_y - OUT - 0.05 * paid_y - opp_y) - (1 - kp) * (OUT + REV)
                ST['v_spend'] += spend
                ST['v_incr_val'] += incr * po_val
                ST['v_won'] += br
                if ST['v_spend'] >= 1500:
                    roi = ST['v_incr_val'] / ST['v_spend']
                    vv = ST['visit'].get(seg)
                    if roi < 0.5:
                        ST['visit_cooldown'] = 7
                        if vv:
                            vv['frac'] = max(0.15, vv['frac'] * 0.5)
                    elif roi < 0.85 and vv:
                        vv['frac'] = max(0.15, vv['frac'] * 0.8)


def _keep_est():
    d = ST['kept'] + ST['refunded']
    if d >= 20:
        return min(0.95, max(0.40, ST['kept'] / d))
    return 0.78


def _conv_est():
    if ST['entries'] >= 120:
        return min(0.60, max(0.03, ST['orders'] / ST['entries']))
    return 0.15


def _size_frac():
    tot = sum(ST['reason'].values())
    if tot >= 15:
        return ST['reason'].get('size', 0) / tot
    return 0.40


def _accept_est():
    sz = ST['reason'].get('size', 0)
    if sz >= 10:
        return min(0.90, max(0.20, ST['exchanged'] / sz))
    return 0.70


def _confirm_frac():
    if ST['orders'] >= 30:
        return min(1.0, max(0.15, ST['checkout_used'] / ST['orders']))
    return 0.45


def _consult_frac():
    if ST['consult_entries'] >= 120:
        return min(0.60, max(0.03, ST['consult_used'] / ST['consult_entries']))
    return 0.15


def _research_seg(obs):
    bs = _g(obs, 'research', 'by_segment', default={}) or {}
    out = {}
    for s in SEGS:
        b = bs.get(s) or {}
        n = b.get('sample', 0) or 0
        if n > 0:
            out[s] = {'wide': (b.get('wide_foot', 0) or 0) / n,
                      'walk': (b.get('long_walk', 0) or 0) / n}
    return out


def _pick_coupon(obs):
    day = obs.get('day', 1)
    arms = ST['coupon']
    if day <= 8:
        return COUPONS[(day - 1) % 4]
    t = sum(a['n'] for a in arms.values()) + 1
    best, bv = 0, -1e18
    for c, a in arms.items():
        if a['n'] == 0:
            continue
        mean = a['sum'] / a['n']
        bonus = 5.0 * math.sqrt(math.log(t + 1) / a['n'])
        v = mean + bonus
        if v > bv:
            bv, best = v, c
    return best


def _decide(obs):
    day = obs.get('day', 1)
    cost = _cost(obs)
    if ST['visit_cooldown'] > 0:
        ST['visit_cooldown'] -= 1
    keep = _keep_est()
    conv = _conv_est()
    sizef = _size_frac()
    accept = _accept_est()
    conf = _confirm_frac()
    consf = _consult_frac()
    heat = _g(obs, 'market', 'segment_heat', default={}) or {}
    intent = _g(obs, 'discovery', 'intent_index', default={}) or {}
    floors = _g(obs, 'discovery', 'floor_yuan', default={}) or {}
    wallet = (_g(obs, 'discovery', 'wallet_fen', default=0) or 0) / 100.0
    purpose = _g(obs, 'channel', 'inquiry_purpose', default={}) or {}
    perm = _g(obs, 'channel', 'permanent_slots', default=20) or 0
    temp = _g(obs, 'channel', 'temp_slots', default=0) or 0
    total_slots = perm + temp
    due = _g(obs, 'channel', 'aftercare_due', default=0) or 0
    late = bool(_g(obs, 'channel', 'late_handover', default=False))
    res = _research_seg(obs)
    rival_offer = _g(obs, 'market', 'rival_offer_yuan', default=0) or 0

    days_sell = max(1, 50 - day)
    nd = max(1, ST['days'])
    order_rate = max(2.0, ST['orders'] / nd)

    risk, opp_eff, rate_sh, surplus = {}, {}, {}, {}
    for sh in SHOES:
        sold = ST['sold_shoe'].get(sh, 0)
        r = sold / nd if ST['days'] >= 6 and (ST['kept'] + ST['refunded']) >= 20 else order_rate * 0.5
        r = max(0.5, r)
        rate_sh[sh] = r
        sup = _supply_total(obs, sh)
        dem = r * days_sell
        left = sup - dem
        surplus[sh] = left
        risk[sh] = max(0.0, left) / max(1.0, sup)
        ti = _tradein(obs, sh, cost)
        # purchase is sunk; a marginal kept sale only forgoes the buyback it displaces
        w = max(0.0, min(1.0, left / (0.25 * dem + 1.0)))
        opp_eff[sh] = ti * w
    ST['last_opp'] = dict(opp_eff)
    avg_risk = sum(risk.values()) / 2.0

    def sell_val(sh, c):
        paid = PRICE[sh] - c
        return paid - OUT - 0.05 * paid - opp_eff[sh]

    tot_kept = max(1, sum(ST['seg_kept'].values()))
    best = None
    for seg in SEGS:
        h = (heat.get(seg, 100) or 100) / 100.0
        it = (intent.get(seg, 100) or 100) / 100.0
        wide = res.get(seg, {}).get('wide', 0.0)
        lw = res.get(seg, {}).get('walk', 0.0)
        ref = 1.0 + 0.12 * (ST['seg_kept'].get(seg, 0) / tot_kept)
        for sh in SHOES:
            st = _stock(obs, sh)
            tot_st = sum((n or 0) for n in st.values())
            cov = sum(1 for z in SIZES if (st.get(str(z), 0) or 0) > 0) / 8.0
            covf = (0.35 + 0.65 * cov) * min(1.0, tot_st / max(1.0, rate_sh[sh] * 2.0))
            invf = 1.0 + 0.25 * max(-0.8, min(0.8, risk[sh] - avg_risk))
            aff = FIT[seg][sh]
            if sh == 'support':
                aff *= (1.0 + 0.5 * wide) * (1.0 - 0.2 * lw)
            else:
                aff *= (1.0 - 0.3 * wide) * (1.0 + 0.4 * lw)
            att = ST['pair_att'].get((seg, sh), 0)
            if att >= 12:
                pk = ST['pair_kept'].get((seg, sh), 0) / att
                aff *= max(0.6, min(1.5, (pk + 0.05) / (keep + 0.05)))
            tot_ord = max(1, sum(ST['seg_orders'].values()))
            tot_tr = max(1.0, sum(ST['seg_traffic'].values()))
            if tot_ord >= 30:
                os_ = ST['seg_orders'].get(seg, 0) / tot_ord
                ts_ = ST['seg_traffic'].get(seg, 0.0) / tot_tr
                if ts_ > 0.02:
                    aff *= max(0.6, min(1.6, (os_ + 0.02) / (ts_ + 0.02)))
            score = h * it * aff * covf * invf * ref * sell_val(sh, 0) * keep
            if best is None or score > best[0]:
                best = (score, seg, sh)
    _, seg, sh = best

    pp = purpose.get(seg) or {}
    n = pp.get('sample', 0) or 0
    if n > 0:
        fr = {'fit': (pp.get('fit_questions', 0) or 0) / n,
              'wear': (pp.get('wear_questions', 0) or 0) / n,
              'style': (pp.get('style_questions', 0) or 0) / n}
    else:
        fr = {'fit': 0.34, 'wear': 0.33, 'style': 0.33}
    if sizef > 0.45:
        fr['fit'] += 0.10
    dom = max(fr, key=fr.get)
    page = {'fit': 'fit', 'wear': 'test', 'style': 'look'}[dom]

    last_rec = (H[-1]['obs'].get('recent') or {}) if H else {}
    entries_est = max(20, last_rec.get('store_entries', 0) or 60)
    orders_est = max(4, last_rec.get('gross_orders', 0) or int(order_rate))
    exch_need = due * sizef * accept
    checkout_need = orders_est * conf
    consult_need = entries_est * consf
    fit_heavy = fr['fit'] >= 0.30
    if fit_heavy and total_slots >= 1.15 * (exch_need + checkout_need) + consult_need + 2:
        guide = 'consult'
        presale_need = consult_need + checkout_need
    else:
        guide = 'chart'
        presale_need = checkout_need

    coupon = _pick_coupon(obs)
    if day >= 33 and surplus.get(sh, 0) > 0.35 * rate_sh[sh] * days_sell:
        coupon = max(coupon, 20)
    if rival_offer >= 25 and (intent.get(seg, 100) or 100) < 95:
        coupon = max(coupon, min(20, rival_offer))

    service = 'exchange'
    if total_slots > 0:
        # protect checkout/consult capacity from being crowded out by exchanges
        room = max(0.0, total_slots - presale_need * 1.05)
        if late:
            res_slots = min(exch_need * 1.25 + 0.5, room)
        else:
            # early handover: unused exchange quota rolls into presale, so reserve
            # everything above presale's own need -- exchanges are free upside
            res_slots = room
        reserve = int(max(0, min(100, math.ceil(100.0 * res_slots / total_slots))))
    else:
        reserve = 50

    # ---- paid first visits: ROI-feedback controller ----
    it = (intent.get(seg, 100) or 100) / 100.0
    conv_seg = conv * max(0.5, min(1.6, it)) * 0.80
    paid = PRICE[sh] - coupon
    per_order = keep * (paid - OUT - 0.05 * paid - opp_eff[sh]) - (1 - keep) * (OUT + REV)
    value = conv_seg * per_order
    floor = floors.get(seg, 0) or 0
    lm = _g(obs, 'discovery', 'last_market', default={}) or {}
    pool_est = _g(lm, 'pool', seg, default=0) or 0
    if pool_est <= 0:
        pool_est = max(30, (_g(obs, 'channel', 'enquiries', seg, default=0) or 0) * 3)
    frac = ST['visit'][seg]['frac']
    bid, cap = 0, 0
    lo = floor + 1
    hi = int(value * 0.88)
    if ST['org_entries'] >= 60:
        org_conv = min(0.6, max(0.03, ST['org_orders'] / ST['org_entries']))
    else:
        org_conv = conv
    org_daily = max(1.0, (last_rec.get('store_entries', 0) or 60) * org_conv * 0.5)
    avail = _supply_total(obs, sh)
    extra = avail - org_daily * days_sell
    if hi >= lo and wallet > 1.0 and day <= 42 and per_order > 0 and ST['visit_cooldown'] <= 0:
        bid = min(hi, max(lo, int(round(value * frac))))
        conv_paid = max(0.03, conv_seg)
        surplus_visits = max(0.0, extra) / conv_paid
        soft_visits = max(pool_est * 0.30, surplus_visits)
        cap = int(min(wallet, bid * (soft_visits * 1.30 + 2), bid * (pool_est * 1.5 + 3)))
        if ST['v_spend'] < 1500:
            daily_cap = 1500
        else:
            roi = ST['v_incr_val'] / max(1.0, ST['v_spend'])
            daily_cap = 4000 if roi < 1.1 else max(4000, int(wallet * 0.10))
        cap = min(cap, daily_cap)
        if cap < bid:
            bid, cap = 0, 0

    # ---- agency slots for tomorrow ----
    ta = _g(obs, 'channel', 'tomorrow_agency', default={}) or {}
    pool = ta.get('pool_slots', 0) or 0
    minp = ta.get('min_yuan_per_slot', 0) or 0
    due_tm = ST['day_orders'].get(day - 5, 0) + ST['day_exch'].get(day - 5, 0)
    if due_tm <= 0:
        due_tm = due
    exch_tm = due_tm * sizef * accept
    need = exch_tm + checkout_need - perm
    # buy a few extra to enable consult on fit-heavy days when cheap
    if fit_heavy and need <= 0 and minp <= 8 and pool > 0:
        extra = consult_need + 1.3 * (exch_tm + checkout_need) + 2 - perm
        if extra > 0:
            need = min(extra, pool * 0.6)
    aslots, abid = 0, 0
    if need > 0.5 and pool > 0 and day <= 42:
        aslots = int(min(pool, max(1, math.ceil(need))))
        slot_val = 70.0 + 110.0 * (exch_tm / max(1.0, exch_tm + checkout_need))
        abid = int(min(slot_val * 0.6, minp + max(1, round(ST['agency']['prem']))))
        if abid < minp:
            abid = minp

    # ---- restock: fill sizes whose observed demand outruns available stock ----
    restock = None
    tot_exp = sum(p for (_, _, _, p) in ST['expedited'])
    if day <= 36 and tot_exp < 80:
        st = _stock(obs, sh)
        supply = (obs.get('supply') or {}).get(sh, {}) or {}
        dem = rate_sh[sh] * days_sell
        fut_sh = _future_arrivals(obs, sh)
        sd = ST['size_demand']
        tot_sd = sum(v for (s2, z2), v in sd.items() if s2 == sh)
        gaps = []
        for z in SIZES:
            have = st.get(str(z), 0) or 0
            sup = supply.get(str(z), 0) or 0
            if sup <= 0:
                continue
            share = (sd.get((sh, z), 0) / tot_sd) if tot_sd >= 12 else 0.125
            need_z = dem * share
            avail_z = have + fut_sh * share
            deficit = need_z - avail_z
            stockout = (have == 0 and share >= 0.06)
            if deficit > 0.5 or stockout:
                gaps.append((deficit + (2.0 if stockout else 0.0), z, sup))
        if gaps:
            gaps.sort(reverse=True)
            deficit, z, sup = gaps[0]
            pairs = int(min(sup, 6, max(2, math.ceil(max(1.0, deficit) * 0.8))))
            pairs = min(pairs, 80 - tot_exp)
            if pairs >= 1:
                restock = {'shoe': sh, 'size': int(z), 'pairs': pairs}
                ST['expedited'].append((day, sh, int(z), pairs))

    research = False
    if not obs.get('research_busy'):
        if day == 1 or (day == 18 and ST['research_count'] < 2):
            research = True
            ST['research_count'] += 1

    action = {
        'audience': seg, 'shoe': sh, 'page': page, 'guide': guide,
        'coupon_yuan': int(coupon), 'service': service,
        'exchange_reserve_pct': int(reserve),
        'agency_slots': int(aslots), 'agency_bid_yuan': int(abid),
        'visit_bid_yuan': int(bid), 'visit_cap_yuan': int(cap),
        'research': bool(research),
    }
    if restock:
        action['restock'] = restock
    return action


def _sanitize(a, obs):
    out = {}
    out['audience'] = a.get('audience') if a.get('audience') in SEGS else 'office'
    out['shoe'] = a.get('shoe') if a.get('shoe') in SHOES else 'flex'
    out['page'] = a.get('page') if a.get('page') in ('look', 'fit', 'test') else 'look'
    out['guide'] = a.get('guide') if a.get('guide') in ('none', 'chart', 'consult') else 'chart'
    out['service'] = a.get('service') if a.get('service') in ('refund', 'exchange') else 'exchange'
    try:
        c = int(a.get('coupon_yuan', 0))
    except Exception:
        c = 0
    out['coupon_yuan'] = max(0, min(299, c))
    try:
        r = int(a.get('exchange_reserve_pct', 50))
    except Exception:
        r = 50
    out['exchange_reserve_pct'] = max(0, min(100, r))
    for k in ('agency_slots', 'agency_bid_yuan', 'visit_bid_yuan', 'visit_cap_yuan'):
        try:
            v = int(a.get(k, 0))
        except Exception:
            v = 0
        out[k] = max(0, v)
    out['research'] = bool(a.get('research', False))
    if out['agency_slots'] > 0 and out['agency_bid_yuan'] <= 0:
        out['agency_bid_yuan'] = max(1, _g(obs, 'channel', 'tomorrow_agency', 'min_yuan_per_slot', default=1) or 1)
    if out['agency_slots'] == 0:
        out['agency_bid_yuan'] = 0
    if out['visit_bid_yuan'] <= 0 or out['visit_cap_yuan'] < out['visit_bid_yuan']:
        out['visit_bid_yuan'] = 0
        out['visit_cap_yuan'] = 0
    wallet = (_g(obs, 'discovery', 'wallet_fen', default=0) or 0) / 100.0
    if out['visit_cap_yuan'] > wallet:
        out['visit_cap_yuan'] = int(wallet)
        if out['visit_cap_yuan'] < out['visit_bid_yuan']:
            out['visit_bid_yuan'] = 0
            out['visit_cap_yuan'] = 0
    rs = a.get('restock')
    if isinstance(rs, dict) and rs.get('shoe') in SHOES:
        try:
            z = int(rs.get('size'))
            p = int(rs.get('pairs'))
            if 36 <= z <= 43 and p >= 1:
                out['restock'] = {'shoe': rs['shoe'], 'size': z, 'pairs': p}
        except Exception:
            pass
    return out


def _safe():
    return {'audience': 'office', 'shoe': 'flex', 'page': 'look', 'guide': 'chart',
            'coupon_yuan': 0, 'service': 'exchange', 'exchange_reserve_pct': 50,
            'agency_slots': 0, 'agency_bid_yuan': 0, 'visit_bid_yuan': 0,
            'visit_cap_yuan': 0, 'research': False}


def _as_obs(observation):
    if isinstance(observation, dict):
        return observation
    if isinstance(observation, (str, bytes, bytearray)):
        try:
            import json
            v = json.loads(observation)
            if isinstance(v, dict):
                return v
        except Exception:
            pass
    return {}


def decide(observation):
    global ST
    obs = _as_obs(observation)
    # each market settles independently: start clean when a new season opens
    if H and obs.get('day', 1) == 1:
        H.clear()
        ST = _new_state()
    try:
        _update(obs)
        action = _sanitize(_decide(obs), obs)
    except Exception:
        action = _safe()
    H.append({'day': obs.get('day', len(H) + 1), 'action': dict(action), 'obs': obs,
              'opp': dict(ST.get('last_opp') or {})})
    return action
