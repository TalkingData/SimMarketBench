# -*- coding: utf-8 -*-
"""Adaptive operating policy for the Nanwindow circulation-fan market.

Standard library only; all persistent state lives in module globals.  The
policy is deliberately conservative about contractual cash commitments, while
using the receipt stream to learn local demand, media response and auction
competitiveness.
"""
import math

H = {
    'w': 0,
    'hist': [],             # one compact record per elapsed week
    'action': {},
    'pool_sales': {},       # cumulative signed units by stock pool
    'prov_sales': {},       # cumulative signed units by province
    'chan_sales': {},
    'wholesale': {},
    'media_req': {},
    'media_got': {},
    'media_paid': {},
    'payout': {},
    'refund': {},
    'returns': {},
    'cash': [],
    'credit_issued': 0,
    'credit_recv': 0,
    'credit_bad': 0,
    'bids': [],             # (week, won, bid, floor)
    'last_prices': {},
}


def S(key):
    if '/' in key:
        a, b = key.split('/', 1)
        return a, b
    return key, ''


def I(x, d=0):
    try:
        v = int(x)
        return v if v > 0 else 0
    except Exception:
        return d


def D(x):
    return x if isinstance(x, dict) else {}


def L(x):
    return x if isinstance(x, (list, tuple)) else []


def F(x, d=0.0):
    try:
        return float(x)
    except Exception:
        return d


def ingest(o):
    """Record last week's published receipt and the action that caused it."""
    w = I(o.get('week'), 1)
    H['w'] = w
    H['cash'].append((w, I(o.get('cash_fen'))))
    r = o.get('last_receipt')
    if not isinstance(r, dict) or I(r.get('week')) != w - 1:
        r = {}
    sold = D(r.get('sold_units'))
    g = D(r.get('signed_gross_fen'))
    fee = D(r.get('signed_channel_fee_fen'))
    chan = D(r.get('signed_by_channel'))
    ws = D(r.get('wholesale_sold_units'))
    mreq = D(r.get('media_requested'))
    mgot = D(r.get('media_contacts'))
    mpaid = D(r.get('media_paid_fen'))
    for k, v in sold.items():
        H['pool_sales'][k] = H['pool_sales'].get(k, 0) + I(v)
        p, _ = S(k)
        H['prov_sales'][p] = H['prov_sales'].get(p, 0) + I(v)
    for k, v in chan.items():
        H['chan_sales'][k] = H['chan_sales'].get(k, 0) + I(v)
    for k, v in ws.items():
        H['wholesale'][k] = H['wholesale'].get(k, 0) + I(v)
    for k, v in mreq.items():
        H['media_req'][k] = H['media_req'].get(k, 0) + I(v)
    for k, v in mgot.items():
        H['media_got'][k] = H['media_got'].get(k, 0) + I(v)
    for k, v in mpaid.items():
        H['media_paid'][k] = H['media_paid'].get(k, 0) + I(v)
    for k, v in (D(r.get('payout_fen'))).items():
        H['payout'][k] = H['payout'].get(k, 0) + I(v)
    for k, v in (D(r.get('refund_fen'))).items():
        H['refund'][k] = H['refund'].get(k, 0) + I(v)
    for k, v in (D(r.get('returns_requested'))).items():
        H['returns'][k] = H['returns'].get(k, 0) + I(v)
    for p, d in (D(r.get('credit_settlement'))).items():
        if isinstance(d, dict):
            H['credit_recv'] += I(d.get('received_fen'))
            H['credit_bad'] += I(d.get('written_off_fen'))
    for p, d in (D(r.get('premium_bids'))).items():
        if isinstance(d, dict):
            H['bids'].append((w-1, bool(d.get('won')), I(d.get('fee_fen')), 0))
    ps, gs, fs = {}, {}, {}
    for k, v in sold.items():
        p, _ = S(k); ps[p] = ps.get(p, 0) + I(v)
    for k, v in g.items():
        p, _ = S(k); gs[p] = gs.get(p, 0) + I(v)
    for k, v in fee.items():
        p, _ = S(k); fs[p] = fs.get(p, 0) + I(v)
    msp, mct = {}, {}
    for k, v in mpaid.items():
        p, _ = S(k); msp[p] = msp.get(p, 0) + I(v)
    for k, v in mgot.items():
        p, _ = S(k); mct[p] = mct.get(p, 0) + I(v)
    H['hist'].append(dict(w=w-1, sold=ps, units=sold, gross=gs, fee=fs,
                          wholesale=dict(ws), media_spend=msp, contacts=mct,
                          action=H.get('action', {}), warm=D(o.get('warm_outlook')),
                          listed=sum(I(d.get('listed')) for d in (D(o.get('outlets'))).values())))


def awareness(o):
    aw, qp, _, _ = research(o)
    return aw, qp


def research(o):
    """Awareness, quiet preference and channel visit shares from latest survey."""
    aw, qp, visits, pools = {}, {}, {}, {}
    mr = o.get('market_research')
    if isinstance(mr, dict):
        bp = D(mr.get('by_province'))
        for p, d in bp.items():
            if not isinstance(d, dict): continue
            a = d.get('brand_awareness') or {}
            n, k = I(a.get('sample_n')), I(a.get('recognized_n'))
            if n: aw[p] = (k + 3.0)/(n + 10.0)
            tot = cho = 0
            pool = {'电商':0.0,'连锁':0.0,'县域':0.0}
            for L in D(d.get('layers')).values():
                if not isinstance(L, dict): continue
                sz = I(L.get('sample_size'))
                tot += sz; cho += I(L.get('quiet_premium_chosen'))
                cv = L.get('channel_visits') or {}
                for ch, v in cv.items():
                    q = I(v)
                    visits[(p,ch)] = visits.get((p,ch),0) + q
                    if ch in ('综合商城旗舰店','家电商城品牌店','品牌内容店'): pool['电商'] += q
                    elif ch in ('家电连锁','同城到家','核心连锁专区'): pool['连锁'] += q
                    elif ch == '县域合作店': pool['县域'] += q
            if tot: qp[p] = (cho+2.0)/(tot+8.0)
            z = sum(pool.values()) or 1
            pools[p] = {k:v/z for k,v in pool.items()}
    return aw, qp, visits, pools


def price_stats(o):
    """Estimate average achieved direct price and price/demand elasticity."""
    points, avg = [], 29900.0
    for rec in H['hist'][-12:]:
        for p, u in (rec.get('sold') or {}).items():
            g = (rec.get('gross') or {}).get(p, 0)
            if u >= 5 and g > 0:
                pr = g/u
                points.append((p, pr, u))
                avg = 0.8*avg + 0.2*pr
    # normalized sales vs price, controlling crudely for province scale
    if len(points) >= 30:
        base = {}
        for p, pr, u in points:
            base[p] = base.get(p, 0) + u
        xs, ys = [], []
        for p, pr, u in points:
            b = base[p]/max(1, sum(1 for q,_,_ in points if q==p))
            xs.append(pr/29900.0); ys.append(u/max(1.0,b))
        mx, my = sum(xs)/len(xs), sum(ys)/len(ys)
        cov = sum((x-mx)*(y-my) for x,y in zip(xs,ys))
        var = sum((x-mx)**2 for x in xs)
        slope = cov/max(1e-6,var)
    else:
        slope = 0.0
    return avg, max(-8.0, min(4.0, slope))


def notice_lag(o):
    """Latest effective settlement term change, if already public."""
    w = H['w']
    best, lag = -1, None
    for n in L(o.get('macro_notices')):
        if not isinstance(n, dict): continue
        e = I(n.get('effective_week'))
        if e <= w and e >= best and I(n.get('settlement_lag')) >= 0:
            best, lag = e, I(n.get('settlement_lag'))
    return lag

def macro(o):
    arr = L(o.get('macro_indicators'))
    best, val = -10**9, 100.0
    for d in arr:
        if not isinstance(d, dict):
            continue
        t = I(d.get('published_at'), -1)
        if t >= best:
            best, val = t, F(d.get('value'), 100.0)
    return max(0.55, min(1.5, val / 100.0))


def trailing_sales():
    """Decayed average sales by province and by pool over the last 6 receipts."""
    ps, ks = {}, {}
    h = H['hist'][-6:]
    for j, rec in enumerate(reversed(h)):
        d = 0.72 ** j
        for p, v in (rec.get('sold') or {}).items():
            ps[p] = ps.get(p, 0) + d * v
        for k, v in (rec.get('units') or {}).items():
            ks[k] = ks.get(k, 0) + d * v
    norm = sum(0.72 ** j for j in range(len(h))) or 1
    return {k: v / norm for k, v in ps.items()}, {k: v / norm for k, v in ks.items()}


def media_effect(o, margin):
    """Empirical net sales value per fen of media, shrunk toward a global mean."""
    hist = H['hist']
    val, conf = {}, {}
    global_num = global_den = 0.0
    for p in D(o.get('provinces')):
        # baseline is the mean sales in low-spend recent weeks
        base, bn, num, den = 0.0, 0.0, 0.0, 0.0
        for j, rec in enumerate(reversed(hist[-10:])):
            decay = 0.8 ** j
            spend = (rec.get('media_spend') or {}).get(p, 0)
            units = (rec.get('sold') or {}).get(p, 0)
            if spend < 50000:
                base += decay * units; bn += decay
            if spend >= 50000:
                b = base / max(bn, 0.3)
                num += decay * max(0.0, units - 0.75*b) * margin
                den += decay * spend
        if den > 0:
            val[p] = num / den
            conf[p] = min(1.0, den / 20_000_000.0)
            global_num += num; global_den += den
    gm = global_num / max(1.0, global_den)
    return {p: 0.35*gm + 0.65*val.get(p, gm) for p in val}, gm, conf


def estimates(o):
    stocks = D(o.get('stocks'))
    outlets = D(o.get('outlets'))
    rt = D(o.get('retail_terms'))
    prov = D(o.get('provinces'))
    warm = D(o.get('warm_outlook'))
    aw, qp, visits, pshare = research(o)
    mf = macro(o)
    pops = {p: max(1, I(v)) for p, v in prov.items()}
    maxpop = max(pops.values()) if pops else 1
    cap, footprint, disp, fee, lag = {}, {}, {}, {}, {}
    for k, d in rt.items():
        d = D(d)
        p, c = S(k)
        cap[p] = cap.get(p, 0) + I((d or {}).get('weekly_limit'))
        fee[p] = max(fee.get(p, 0), I((d or {}).get('fee_fen')))
        lag[p] = max(lag.get(p, 1), I((d or {}).get('payout_lag'), 1))
    for k, d in outlets.items():
        d = D(d)
        p, c = S(k)
        footprint[p] = footprint.get(p, 0) + I((d or {}).get('listed'))
        disp[p] = disp.get(p, 0) + I((d or {}).get('listed')) * I((d or {}).get('display_fee_fen'))
    tprov, tpool = trailing_sales()
    est = {}
    for p in prov:
        base = tprov.get(p, 0)
        popscale = (0.25 + 0.75 * (pops.get(p,1)/maxpop)**0.55)
        a = aw.get(p, 0.12)
        structural = (0.65*footprint.get(p,0) + 0.025*cap.get(p, 0)) * popscale * (0.4 + 2.2*a)
        wf = 0.6 + 1.3 * max(0.0, min(1.0, F(warm.get(p), 0.5)))
        qf = 0.8 + 0.7 * qp.get(p, 0.35)
        est[p] = max(0.05, (0.78*base + 0.22*structural) * wf * qf * mf)
    pe = {}
    for k in stocks:
        p, c = S(k)
        weights, keys = [], [x for x in stocks if S(x)[0] == p]
        for x in keys:
            _, typ = S(x)
            out = outlets.get(p + '/' + typ, {})
            if typ == '县域':
                struct = I(out.get('listed')) * 0.8
            elif typ == '连锁':
                struct = I(out.get('listed')) * 1.0 + 0.01*cap.get(p, 0)
            else:
                struct = 0.02 * cap.get(p, 0)
            sv = pshare.get(p, {}).get(typ, 0.20)
            weights.append(max(0.02, 0.66*tpool.get(x, 0) + 0.14*struct + 0.20*est.get(p,0)*sv + 0.05))
        tot = sum(weights) or 1
        for x, ww in zip(keys, weights):
            pe[x] = est.get(p,0) * ww / tot
    return dict(est=est, pool=pe, cap=cap, footprint=footprint, disp=disp, visits=visits, pshare=pshare,
                fee=fee, lag=lag, aw=aw, qp=qp, pops=pops, maxpop=maxpop,
                warm=warm, macro=mf)


def decide(o):
    ingest(o)
    w = H['w']; weeks = I(o.get('weeks'), 53)
    cash = I(o.get('cash_fen')); mbudget = I(o.get('media_budget_fen'))
    stocks = D(o.get('stocks'))
    outlets = D(o.get('outlets'))
    media = D(o.get('media'))
    prov = D(o.get('provinces'))
    rt = D(o.get('retail_terms'))
    dreq = D(o.get('dealer_requests'))
    doff = D(o.get('dealer_offers'))
    coff = D(o.get('credit_offers'))
    auct = D(o.get('premium_auctions'))
    comp = D(o.get('public_competitor_prices'))
    pt = D(o.get('promotion_terms'))
    E = estimates(o)
    # Evidence of profitable sales in the receipt stream.  This gates purely
    # speculative commitments (media, auctions, new listings).
    recent_units = sum(sum((r.get('sold') or {}).values()) + sum((r.get('wholesale') or {}).values()) for r in H['hist'][-4:])
    lifetime_units = sum(H['pool_sales'].values()) + sum(H['wholesale'].values())
    evidence = min(1.0, recent_units/500.0 + lifetime_units/10000.0)
    est, pe, cap, aw, qp = E['est'], E['pool'], E['cap'], E['aw'], E['qp']
    warm, pops, maxpop = E['warm'], E['pops'], E['maxpop']
    act = {}

    # cash reserve for retained shop display fees and settlement shocks
    reserve = sum(I(D(d).get('listed')) * I(D(d).get('display_fee_fen')) for d in outlets.values())
    nl = notice_lag(o)
    maxlag = nl if nl is not None else max([E['lag'].get(p, 2) for p in prov] or [2])
    refunds = sum(H['refund'].values())
    gross = sum(H['payout'].values()) + 1
    cushion = int(cash * (0.025 + 0.012*maxlag)) + min(40_000_000, int(refunds*0.25))
    if w > 45:
        cushion += int(cash * 0.06)
    avail = max(0, cash - reserve - cushion)
    used = 0
    def ok(x):
        return x >= 0 and used + x <= avail

    # ---------- dealer cash and credit deliveries ----------
    ec_free = {}
    for k, d in stocks.items():
        d = D(d)
        p, c = S(k)
        if c == '电商': ec_free[p] = I(d.get('free_units'))
    bad = H['credit_bad']; recv = H['credit_recv']
    reliable = bad <= 0.04*max(1, bad+recv) and (recv > 0 or w <= 5) and w <= 45
    credit, limits = {}, {}
    for p, d in coff.items():
        d = D(d)
        if p not in dreq: continue
        price, due = I(d.get('unit_price_fen')), I(d.get('due_week'))
        cp = I(D(doff.get(p)).get('unit_price_fen'))
        mx = min(I(d.get('max_units')), I(dreq.get(p)), ec_free.get(p, 0))
        if reliable and price >= int(cp*1.22) and due <= w+4 and mx > 0:
            q = min(mx, ec_free.get(p,0)//4)
            if q:
                credit[p] = q
                H['credit_issued'] += q*price
    for p, req in dreq.items():
        d = D(doff.get(p))
        if not isinstance(d, dict):
            continue
        price, mx = I(d.get('unit_price_fen')), I(d.get('max_units'))
        if price <= 15600:
            limits[p] = 0
            continue
        q = min(I(req), mx, ec_free.get(p, 0)) - credit.get(p, 0)
        limits[p] = max(0, q)
    if limits: act['dealer_limits'] = limits
    if credit: act['credit_units'] = credit

    # ---------- next-week direct retail price ----------
    promo = {}
    if w < weeks and w < I(pt.get('last_week'), weeks):
        minp, maxp = I(pt.get('min_price_fen')), I(pt.get('max_price_fen'), 9000000)
        yp = comp.get('远岚') or {}
        avg_price, slope = price_stats(o)
        plist = sorted(prov)
        for j, p in enumerate(plist):
            unit = I(D(stocks.get(p+'/电商')).get('unit_price_fen'), 15400)
            fee = E['fee'].get(p, 2500)
            floor = min(29900, unit + fee + 3500)
            target = 29900
            rival = I(yp.get(p), 29900)
            if rival and rival < 29900:
                target = max(floor, rival - 200)
            if qp.get(p, .35) > .55 and aw.get(p, .12) > .18:
                target = min(32900, target + 1200)
            # Deterministic staggered price tests: learn elasticity from the
            # realized receipt stream without ever pricing below variable cost.
            if 3 <= w <= 18 and (j + 3*w) % 7 == 0:
                target = 26900 if (j+w) % 2 else 31900
            elif slope < -1.0:
                # linear demand Q = Q0*(1 + slope*(p/p0-1)); maximize (p-c)*Q
                c = unit + fee
                # p0 = 29900; with Q = a + b*p, optimum = (a - b*c)/(-2*b)
                b = slope/29900.0
                a = 1.0 - slope
                opt = (a - b*c)/max(1e-9, -2*b)
                target = int(0.55*target + 0.45*max(floor, min(38000, opt)))
            # late-season inventory clearance, only where stock is heavy
            if w > weeks-8:
                local = sum(I(D(stocks.get(p+'/'+c)).get('free_units')) for c in ('电商','连锁','县域'))
                if local > 6*max(1, est.get(p, 1)):
                    target = max(floor, target - 1800)
            target = max(minp, min(maxp, int(target)))
            if target != 29900:
                promo[p] = target
    if promo: act['promotion'] = promo

    # ---------- premium zone sealed bids ----------
    bids = {}
    losses = sum(1 for t, won, b, f in H['bids'] if not won and t >= w-16)
    inc_frac = min(0.14, 0.012 + 0.025*losses)
    for p, a in auct.items():
        a = D(a)
        floor, dep = I(a.get('floor_fen')), I(a.get('deposit_fen'))
        idx = I(a.get('last_event_index'), 100)
        opens, last = I(a.get('opens_week'), w+4), I(a.get('last_week'), w+11)
        if opens > weeks or floor <= 0: continue
        chain_cap = 0
        for k, d in rt.items():
            d = D(d)
            pp, c = S(k)
            if pp == p and ('连锁' in c or '专区' in c):
                chain_cap += I(d.get('weekly_limit'))
        listed = I(D(outlets.get(p+'/连锁')).get('listed'))
        margin = 29900 - E['fee'].get(p, 2500) - 15400
        units = 8 * (idx/100.0) * (0.25*chain_cap + 0.7*listed + 0.2*est.get(p, 0))
        value = units * max(3000, margin) * 0.40
        capbid = min(int(value*0.30), int(floor*1.22))
        offer = floor + max(10000, int(floor*inc_frac))
        awards = L(o.get('premium_awards'))
        wins = sum(1 for t,won,b,f in H['bids'] if won)
        premium_proof = wins > 0 or any(isinstance(x,dict) and x.get('winner')=='南窗' for x in awards)
        # One limited exploration round is allowed at the first auction.
        exploration = (w <= 8 and len(bids) < 6 and idx >= 125)
        if capbid >= offer and evidence > 0.12 and (premium_proof or exploration) and ok(offer+dep) and used+offer+dep < 0.055*max(1, avail)*evidence:
            bids[p] = offer
    if bids:
        act['premium_bids'] = bids
        used += sum(b + I(D(auct.get(p)).get('deposit_fen')) for p, b in bids.items())

    # ---------- stores: free early signing, selective listing ----------
    oa = {}
    if w <= weeks-12:
        scores = []
        for k, d in outlets.items():
            d = D(d)
            p, c = S(k)
            if p not in prov: continue
            sc = (pops.get(p,1)/maxpop)**0.65 * (0.5+1.8*aw.get(p,.12)) * (0.55+F(warm.get(p),.5))
            sc *= 0.75 + 0.5*qp.get(p,.35)/.35
            sc += 0.18*est.get(p,0)/max(1, sum(est.values())/max(1,len(est)))
            if c == '县域': sc *= 1.18
            sc *= 0.75 + 1.2*E['pshare'].get(p, {}).get(c, 0.30)
            scores.append((sc, k, d))
        scores.sort(reverse=True, key=lambda x: x[0])
        obudget = min(int(avail*(0.20 if w <= 14 else 0.08)*evidence), 320_000_000 if w <= 14 else 100_000_000)
        spent = 0
        for sc, k, d in scores:
            p, c = S(k)
            fee, dfee = I(d.get('listing_fee_fen')), I(d.get('display_fee_fen'))
            remain, listed = I(d.get('remaining_candidates')), I(d.get('listed'))
            lag = I(d.get('sign_lag'), 2) + I(d.get('listing_lag'), 2)
            # withdraw a small slice of persistently unproductive shops
            tprov, _ = trailing_sales()
            avg = tprov.get(p, 0)
            withdraw = 0
            unit_margin = max(3000, 29900 - E['fee'].get(p,2500) - 15400)
            local_fee = E['disp'].get(p, 0)
            contribution = avg * unit_margin
            wr = F(warm.get(p), .5)
            # Protect stores in provinces about to enter their warm season.
            seasonal_guard = wr < 0.62 or w > weeks-12
            if w > 12 and listed > 6 and contribution < 1.15*local_fee and seasonal_guard:
                withdraw = max(1, listed//(2 if wr < 0.35 else 5))
            elif w > 20 and listed > 8 and avg < 0.10*max(1, E['footprint'].get(p, 1)) and seasonal_guard:
                withdraw = max(1, listed//10)
            # sign is free now; preserve the option to list later
            want_sign = 0
            if remain and w + lag + 8 <= weeks:
                ideal = int((pops.get(p,1)/maxpop) * (55 if c=='县域' else 42) * (0.7+F(warm.get(p),.5)))
                already = I(d.get('signed')) + I(d.get('pending_sign')) + I(d.get('pending_listing'))
                want_sign = min(remain, max(0, ideal-already), I(d.get('new_order_limit'), remain))
            max_list = I(d.get('signed')) - listed + withdraw - I(d.get('pending_listing'))
            want_list = 0
            horizon = weeks - w - lag
            if max_list > 0 and horizon >= 8 and spent < obudget:
                # require expected per-store contribution to cover entry + display
                unit_contrib = 29900 - E['fee'].get(p, 2500) - 15400
                expected = 0.35 * unit_contrib * horizon * (0.5+F(warm.get(p),.5)) * (0.5+aw.get(p,.12))
                if expected > fee + dfee*horizon*0.85:
                    want_list = min(max_list, I(d.get('new_order_limit'), max_list))
                    want_list = min(want_list, max(0, (obudget-spent)//max(1, fee+3*dfee)))
            if want_sign or want_list or withdraw:
                oa[k] = {}
                if want_sign: oa[k]['sign'] = want_sign
                if want_list: oa[k]['list'] = want_list
                if withdraw: oa[k]['withdraw'] = withdraw
                spent += want_list*(fee+3*dfee)
        # cash only pays listing fee now
        cost = sum(I(d.get('list'))*I(D(outlets.get(k)).get('listing_fee_fen')) for k,d in oa.items())
        if not ok(cost):
            ratio = max(0, avail-used)/max(1, cost)
            for k, d in list(oa.items()):
                d = D(d)
                n = int(I(d.get('list'))*ratio)
                if n: d['list'] = n
                else: d.pop('list', None)
            cost = sum(I(d.get('list'))*I(D(outlets.get(k)).get('listing_fee_fen')) for k,d in oa.items())
        if oa:
            act['outlets'] = oa
            used += cost

    # ---------- media: response-guided exploration and exploitation ----------
    ma = {}
    if w <= weeks-4 and mbudget > 0:
        margin = 29900 - 2500 - 15400
        eff, gm, conf = media_effect(o, margin)
        cand = []
        for k, d in media.items():
            d = D(d)
            p, c = S(k)
            price, mx = I(d.get('price_fen')), I(d.get('max_contacts'))
            if price <= 0 or mx <= 0: continue
            a = aw.get(p, .12)
            sat = max(0.15, 1.0 - 1.4*max(0, a-.35))
            # empirical value per fen; untried keys get global prior and a bonus
            roi = 0.45*gm + 0.55*eff.get(p, gm)
            score = (0.55 + 1.5*roi) * sat * (0.6+F(warm.get(p),.5)) * (0.6+0.4*est.get(p,0)/max(1,sum(est.values())/max(1,len(est))))
            score /= price ** 0.35
            if H['media_req'].get(k, 0) > 2000:
                fill = H['media_got'].get(k,0)/max(1,H['media_req'][k])
                score *= 0.6 + min(1.0, fill)
            cand.append((score, price, k, mx, p))
        cand.sort(reverse=True, key=lambda x: x[0])
        # raise cap when measured media response is profitable
        prof = max(0.0, gm-1.0)
        roi_gate = min(1.0, max(0.12, gm))
        mlimit = min(int(avail*(0.025+min(0.06,0.04*prof))*evidence*roi_gate), int(mbudget*(0.018+min(0.035,0.025*prof))*evidence*roi_gate), 70_000_000)
        mspend = 0
        for score, price, k, mx, p in cand:
            if mspend >= mlimit or used >= avail: break
            q = min(mx, (mlimit-mspend)//price, (avail-used)//price)
            # broad cheap exploration early, then concentrate on proven keys
            if w < 7:
                q = min(q, 250000)
            elif eff.get(p, gm) < 0.9*max(0.2, gm):
                q = min(q, 60000)
            if gm < 0.7:
                q = min(q, 120000)
            if q <= 0: continue
            ma[k] = q
            mspend += q*price
        if ma:
            act['media'] = ma
            used += mspend

    # ---------- inventory purchases ----------
    buy = {}
    inv_limit = int((avail-used)*(0.98 if w < 42 else 0.85))
    inv = 0
    rows = []
    for k, d in stocks.items():
        d = D(d)
        p, c = S(k)
        unit, lead = I(d.get('unit_price_fen'), 15400), I(d.get('lead_weeks'), 1)
        mx = min(I(d.get('max_buy_units')), (avail-used)//max(1,unit))
        if unit <= 0 or mx <= 0 or w+lead > weeks: continue
        free, transit = I(d.get('free_units')), I(d.get('in_transit_units'))
        dem = pe.get(k, 0)
        deal = 0
        if c == '电商':
            off = D(doff.get(p))
            if I(off.get('unit_price_fen')) > unit + 500:
                deal = min(I(dreq.get(p)), I(off.get('max_units')))
        # enough stock for the current order cycle plus observed retail demand
        target = deal*(lead+1) + dem*(E['lag'].get(p,2)+lead+2.0)
        # A small opening inventory is needed to reveal latent retail demand;
        # otherwise a zero-sales province never enters the feedback loop.
        boot = 0.0
        if c == '电商': boot = 0.03*cap.get(p,0)
        else:
            out = D(outlets.get(p+'/'+c))
            boot = 0.8*I(out.get('listed'))
        if w <= weeks-12: target = max(target, boot*(lead+1))
        # Inventory bought near year end must have enough weeks to clear.
        sell_weeks = max(0, weeks - w - lead + 2)
        target = min(target, max(0.0, (dem+deal)*sell_weeks))
        need = int(max(0, target-free-transit))
        if need <= 0: continue
        q = min(mx, need)
        rm = 29900 - E['fee'].get(p, 2500) - unit
        dm = max(0, I(D(doff.get(p)).get('unit_price_fen')) - unit) if c=='电商' else 0
        value = (dm*min(deal,q) + max(0,rm)*min(dem,q))/max(1,q)
        rows.append((value, k, d, q, unit, dem, deal))
    rows.sort(reverse=True, key=lambda x: x[0])
    if w > weeks-4: rows = [x for x in rows if x[6] > 0]
    for value, k, d, q, unit, dem, deal in rows:
        if inv >= inv_limit: break
        q = min(q, (inv_limit-inv)//unit, I(d.get('max_buy_units')))
        p, c = S(k)
        dm = max(0, I(D(doff.get(p)).get('unit_price_fen')) - unit) if c=='电商' else 0
        if value < 1200 and dm < 800: continue
        if q > 0:
            buy[k] = q; inv += q*unit
    if buy:
        act['buy'] = buy
        used += inv

    # ---------- strict final validation / cash fallback ----------
    def sanitize(A):
        out = {}
        for key in ('buy','media','dealer_limits','credit_units','premium_bids','promotion','outlets'):
            if key in A and isinstance(A[key], dict):
                out[key] = {}
                for k, v in A[key].items():
                    if key == 'outlets':
                        if k not in outlets or not isinstance(v, dict): continue
                        d = {}
                        for f in ('sign','list','withdraw'):
                            q = I(v.get(f))
                            if q: d[f] = q
                        od = D(outlets.get(k))
                        sg = min(d.get('sign',0), I(od.get('remaining_candidates')))
                        wd = min(d.get('withdraw',0), I(od.get('listed')))
                        ml = max(0, I(od.get('signed'))-I(od.get('listed'))+wd-I(od.get('pending_listing')))
                        ls = min(d.get('list',0), ml)
                        d = {}
                        if sg: d['sign']=sg
                        if ls: d['list']=ls
                        if wd: d['withdraw']=wd
                        if d: out[key][k]=d
                    else:
                        q = I(v)
                        if q <= 0 and key not in ('dealer_limits','promotion'): continue
                        if key == 'buy' and (k not in stocks or q > I(D(stocks.get(k)).get('max_buy_units'))): continue
                        if key == 'media' and (k not in media or q > I(D(media.get(k)).get('max_contacts'))): continue
                        if key == 'dealer_limits' and k not in dreq: continue
                        if key == 'credit_units' and (k not in coff or q > I(D(coff.get(k)).get('max_units')) or q > I(dreq.get(k))): continue
                        if key == 'premium_bids' and (k not in auct or q < I(D(auct.get(k)).get('floor_fen'))): continue
                        if key == 'promotion' and (k not in prov or q > I(pt.get('max_price_fen'), 9000000) or q < I(pt.get('min_price_fen'))): continue
                        out[key][k] = q
                if not out[key]: out.pop(key)
        if w >= weeks: out.pop('promotion', None); out.pop('premium_bids', None)
        # media reservation cannot exceed the remaining annual authorization
        mm = sum(q*I(D(media.get(k)).get('price_fen')) for k,q in out.get('media',{}).items())
        if mm > mbudget:
            scale = mbudget/max(1,mm)
            for k,q in list(out['media'].items()):
                n = int(q*scale)
                if n > 0: out['media'][k] = n
                else: del out['media'][k]
        # cap dealer cash at remaining request after credit
        for p, q in list(out.get('dealer_limits', {}).items()):
            out['dealer_limits'][p] = max(0, min(q, I(dreq.get(p)) - I(out.get('credit_units', {}).get(p))))
        # total opening cash commitment
        def cost(A):
            c = sum(q*I(D(stocks.get(k)).get('unit_price_fen')) for k,q in A.get('buy',{}).items())
            c += sum(q*I(D(media.get(k)).get('price_fen')) for k,q in A.get('media',{}).items())
            c += sum(I(D(d).get('list'))*I(D(outlets.get(k)).get('listing_fee_fen')) for k,d in A.get('outlets',{}).items())
            c += sum(q+I(D(auct.get(p)).get('deposit_fen')) for p,q in A.get('premium_bids',{}).items())
            wd = {k: I(D(d).get('withdraw')) for k,d in A.get('outlets',{}).items()}
            c += sum(max(0,I(D(d).get('listed'))-wd.get(k,0))*I(D(d).get('display_fee_fen')) for k,d in outlets.items())
            return c
        total = cost(out)
        if total > cash:
            for f in ('premium_bids','media','outlets','buy'):
                if total <= cash: break
                if f in out:
                    del out[f]; total = cost(out)
        return out
    A = sanitize(act)
    H['action'] = A
    return A
