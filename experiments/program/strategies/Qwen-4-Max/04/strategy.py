# -*- coding: utf-8 -*-
"""南窗循环扇 · 全国扩销经营策略 (纯标准库, 在线自适应控制)"""

import math

COST = 15400
REG = 29900
LADDER = [23900, 25900, 27900, 29900, 31900, 33900, 35900]
EXPAND_OK = True
TRIAL = ('江苏', '安徽', '浙江', '广东', '湖北', '四川')
_ST = {}


def _i(x, d=0):
    try:
        if isinstance(x, bool):
            return d
        if isinstance(x, int):
            return x
        if isinstance(x, float):
            if x != x or x in (float('inf'), float('-inf')):
                return d
            return int(x)
        if isinstance(x, str):
            return int(float(x.strip()))
    except Exception:
        pass
    return d


def _f(x, d=0.0):
    try:
        if isinstance(x, bool):
            return d
        v = float(x)
        if v != v or v in (float('inf'), float('-inf')):
            return d
        return v
    except Exception:
        return d


def _d(x):
    return x if isinstance(x, dict) else {}


def _cl(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def _pk(key):
    s = str(key).split('/')
    if len(s) >= 2:
        return s[0], s[-1]
    return s[0], ''


def _h(s):
    v = 7
    for ch in str(s):
        v = (v * 131 + ord(ch)) & 0x7FFFFFFF
    return v


def _init():
    _ST.clear()
    _ST.update(rate={}, psr={}, n={}, avail={}, stk={}, peff={}, warm={}, sc={},
               rung={}, prung={}, recv=0.0, wo=0.0, mcost=0.0, mshare=0.02,
               grp={}, liftT=0.0, liftC=0.0, wT=0.0, wC=0.0, seen=0,
               last_media=0.0, last_lift=1.0, credit_ok=1.0)


def decide(observation):
    try:
        obs = _d(observation)
        wk = _i(obs.get('week'), _i(obs.get('round'), 1))
        if wk <= 1 or not _ST:
            _init()
        a = _plan(obs, max(1, wk))
        return a if isinstance(a, dict) else {}
    except Exception:
        return {}


def _pf(price):
    if price <= 0:
        return 2.0
    return _cl((float(REG) / float(price)) ** 1.5, 0.45, 2.2)


def _season(p, w):
    v = _ST['sc'].get((p, w))
    if v is None:
        v = 0.9775
    return v


def _mkseason(provs, wk, weeks):
    known = {}
    for (pp, ww), v in _ST['warm'].items():
        known.setdefault(pp, {})[ww] = v
    for p in provs:
        k = known.get(p, {})
        for w in range(max(1, wk - 3), min(weeks, wk + 9) + 1):
            if w in k:
                val = k[w]
            elif k:
                bw = min(k.keys(), key=lambda z: abs(z - w))
                val = k[bw]
            else:
                val = 0.45
            _ST['sc'][(p, w)] = 0.55 + 0.95 * _cl(val, 0.0, 1.0)


def _prior_rate(sk, popn):
    p, kind = _pk(sk)
    base = max(1.0, popn.get(p, 10000000) / 1000000.0)
    bonus = 1.25 if p in TRIAL else 0.85
    if kind == '电商':
        return base * 2.0 * bonus
    return 0.0


def _fc(sk, w, stkmap, plim, price=0):
    p, kind = _pk(sk)
    s = _season(p, w)
    if kind in ('连锁', '县域'):
        r = _ST['psr'].get(sk)
        if r is None:
            r = 1.1 if kind == '连锁' else 0.75
        v = r * max(0, stkmap.get(sk, 0)) * s
    else:
        r = _ST['rate'].get(sk)
        if r is None:
            r = 0.0
        v = r * s
    if price:
        v *= _pf(price)
    lim = plim.get(sk, 0)
    if lim > 0:
        v = min(v, float(lim))
    return max(0.0, v)


def _learn(obs, wk, pch, pfee, plim, provs, ppools, stkmap):
    rc = _d(obs.get('last_receipt'))
    pw = wk - 1
    if pw < 1 or _i(rc.get('week'), -1) != pw:
        return
    sold = _d(rc.get('sold_units'))
    gross = _d(rc.get('signed_gross_fen'))
    cfee = _d(rc.get('signed_channel_fee_fen'))
    whole = _d(rc.get('wholesale_sold_units'))
    for p, v in _d(rc.get('credit_settlement')).items():
        v = _d(v)
        _ST['recv'] += max(0, _i(v.get('received_fen')))
        _ST['wo'] += max(0, _i(v.get('written_off_fen')))
    tot = _ST['recv'] + _ST['wo']
    if tot > 0:
        _ST['credit_ok'] = _cl(_ST['recv'] / tot, 0.0, 1.0)
    wh = _ST.setdefault('whist', {})
    for p in provs:
        u = max(0, _i(whole.get(p)))
        wh[p] = 0.6 * wh.get(p, 0.0) + 0.4 * u
    for mk, v in _d(rc.get('media_paid_fen')).items():
        _ST['mcost'] += max(0, _i(v))
    pu = {}
    pc = {}
    cens = {}
    for sk, chans in pch.items():
        p, kind = _pk(sk)
        u = max(0, _i(sold.get(sk)))
        g = 0
        f = 0
        for c in chans:
            g += max(0, _i(gross.get(c)))
            f += max(0, _i(cfee.get(c)))
        pu[p] = pu.get(p, 0) + u
        pc[p] = pc.get(p, 0) + (g - f - u * COST)
        avail = max(0, _i(_ST['avail'].get(sk)))
        if kind == '电商':
            avail = max(0, avail - max(0, _i(whole.get(p))))
        lim = max(0, _i(plim.get(sk)))
        s = _season(p, pw)
        stocked = max(0, _i(_ST['stk'].get(sk)))
        tight = (avail > 0 and u >= 0.9 * avail) or (lim > 0 and u >= 0.95 * lim)
        if tight:
            cens[p] = True
        if kind in ('连锁', '县域'):
            if stocked > 0 and avail > 0:
                hn = u / s / _pf(_i(_ST['peff'].get((p, pw)), REG))
                hist = _ST.setdefault('shist', {}).setdefault(sk, [])
                hist.append((math.log(max(1.0, float(stocked))), math.log(max(0.5, hn))))
                if len(hist) > 16:
                    del hist[0]
                if len(hist) >= 5:
                    mx = sum(z[0] for z in hist) / len(hist)
                    my = sum(z[1] for z in hist) / len(hist)
                    vx = sum((z[0] - mx) ** 2 for z in hist)
                    if vx > 0.02:
                        cxy = sum((z[0] - mx) * (z[1] - my) for z in hist)
                        bb = _cl(cxy / vx, 0.0, 1.0)
                        nn = min(1.0, len(hist) / 10.0)
                        _ST.setdefault('belas', {})[sk] = 0.6 * (1 - nn) + bb * nn
                _ST['n'][sk] = _ST.get('n', {}).get(sk, 0) + 1
                r = u / float(stocked) / s / _pf(_i(_ST['peff'].get((p, pw)), REG))
                old = _ST['psr'].get(sk, 0.0)
                if tight:
                    _ST['psr'][sk] = max(old * (1.6 if u >= 0.98 * max(1, avail) else 1.3), r * 1.2)
                elif u > 0:
                    _ST['psr'][sk] = (0.6 * old + 0.4 * r) if old > 0 else r
                else:
                    _ST['psr'][sk] = old * 0.75
            if lim > 0 and stocked > 0:
                _ST['psr'][sk] = min(_ST['psr'].get(sk, 0.0), 1.5 * lim / stocked)
        else:
            if avail > 0:
                _ST['n'][sk] = _ST.get('n', {}).get(sk, 0) + 1
                r = u / s / _pf(_i(_ST['peff'].get((p, pw)), REG))
                old = _ST['rate'].get(sk, 0.0)
                if tight:
                    _ST['rate'][sk] = max(old * (1.6 if u >= 0.98 * max(1, avail) else 1.3), r * 1.2)
                elif u > 0:
                    _ST['rate'][sk] = (0.6 * old + 0.4 * r) if old > 0 else r
                else:
                    _ST['rate'][sk] = old * 0.75
            if lim > 0:
                _ST['rate'][sk] = min(_ST['rate'].get(sk, 0.0), 1.5 * lim)
    wk_contrib = 0.0
    for v3 in pc.values():
        wk_contrib += v3
    _ST['contrib'] = _ST.get('contrib', 0.0) + max(0.0, wk_contrib)
    _ST['ctrail'] = 0.6 * _ST.get('ctrail', 0.0) + 0.4 * max(0.0, wk_contrib)
    for p in provs:
        exp = 0.0
        marg = 0.0
        for sk in ppools.get(p, []):
            fl = pfee.get(sk, [0])
            fa = sum(fl) / max(1, len(fl))
            m = REG - min(fa, REG) - COST
            exp += _fc(sk, pw, _ST['stk'], plim)
            marg += m
        marg = marg / max(1, len(ppools.get(p, [])))
        expc = exp * marg
        if expc <= 1000:
            continue
        ratio = _cl(pc.get(p, 0) / expc, 0.0, 4.0)
        pr = _i(_ST['peff'].get((p, pw)), REG)
        w = _cl(expc / 1000000.0, 0.02, 1000.0)
        if not cens.get(p):
            e = _ST['rung'].get(pr)
            if e is None:
                _ST['rung'][pr] = [ratio * w, w, 1]
            else:
                e[0] += ratio * w
                e[1] += w
                e[2] += 1
            e2 = _ST['prung'].get((p, pr))
            if e2 is None:
                _ST['prung'][(p, pr)] = [ratio * w, w, 1]
            else:
                e2[0] += ratio * w
                e2[1] += w
                e2[2] += 1


    se = _ST.setdefault('sema', {})
    for sk2, ch2 in pch.items():
        av2 = max(0, _i(_ST['avail'].get(sk2)))
        if av2 > 0:
            u2 = max(0, _i(sold.get(sk2)))
            se[sk2] = 0.5 * se.get(sk2, 0.0) + 0.5 * u2
    pop = _ST.get('pop', {})
    db = _ST.setdefault('didbase', {})
    for p2 in provs:
        vv = pu.get(p2, 0) / max(1.0, pop.get(p2, 10000000) / 1000000.0) / max(0.3, _season(p2, pw))
        if pw <= 2:
            db[p2] = 0.5 * db.get(p2, 0.0) + 0.5 * vv if p2 in db else vv
        elif 4 <= pw <= 14 and p2 in _ST['grp'] and db.get(p2, 0) > 0.01:
            rr = _cl(vv / db[p2], 0.0, 5.0)
            if _ST['grp'][p2] == 1:
                _ST['liftT'] += rr
                _ST['wT'] += 1.0
            else:
                _ST['liftC'] += rr
                _ST['wC'] += 1.0


    nse = _ST.setdefault('nsema', {})
    for sk2 in pch:
        av2 = max(0, _i(_ST['avail'].get(sk2)))
        if av2 <= 0:
            continue
        p2, kind2 = _pk(sk2)
        u2 = max(0, _i(sold.get(sk2)))
        base = u2 / max(0.3, _season(p2, pw)) / _pf(_i(_ST['peff'].get((p2, pw)), REG))
        old = nse.get(sk2)
        if u2 >= 0.95 * av2:
            nse[sk2] = max((old * 1.15) if old else 0.0, base * 1.10)
        else:
            nse[sk2] = (0.5 * old + 0.5 * base) if old else base


def _fc(sk, w, stkmap, plim, price=0):
    p, kind = _pk(sk)
    s = _season(p, w)
    if kind in ('连锁', '县域'):
        r = _ST['psr'].get(sk)
        if r is None:
            r = 0.55 if kind == '连锁' else 0.40
        v = r * max(0, stkmap.get(sk, 0)) * s
    else:
        r = _ST['rate'].get(sk)
        if r is None:
            r = _prior_rate(sk, _ST.get('pop', {}))
        v = r * s
    if price:
        v *= _pf(price)
    if sk in plim:
        v = min(v, float(max(0, plim[sk])))
    return max(0.0, v)


def _margin(sk, price, pfee):
    fl = pfee.get(sk) or [0]
    tot = 0.0
    for f in fl:
        tot += max(0.0, price - min(f, price) - COST)
    return tot / max(1, len(fl))


def _exp_listed(g, w, wk):
    n = max(0, _i(g.get('listed')))
    for it in (g.get('listing_due') or []):
        if isinstance(it, (list, tuple)) and len(it) >= 2:
            dw = _i(it[0])
            if wk <= dw <= w:
                n += max(0, _i(it[1]))
    return n


def _plan(obs, wk):
    if not _ST or 'warm' not in _ST:
        _init()
    weeks = max(1, _i(obs.get('weeks'), 53))
    cash = max(0, _i(obs.get('cash_fen')))
    mbud = max(0, _i(obs.get('media_budget_fen')))
    stocks = _d(obs.get('stocks'))
    outlets = _d(obs.get('outlets'))
    retail = _d(obs.get('retail_terms'))
    medias = _d(obs.get('media'))
    popraw = _d(obs.get('provinces'))
    provs = sorted(popraw.keys())
    popn = dict((p, max(1, _i(popraw.get(p), 10000000))) for p in provs)
    _ST['pop'] = popn
    doff = _d(obs.get('dealer_offers'))
    coff = _d(obs.get('credit_offers'))
    dreq = _d(obs.get('dealer_requests'))
    aucs = _d(obs.get('premium_auctions'))
    pt = _d(obs.get('promotion_terms'))
    pmin = max(0, _i(pt.get('min_price_fen'), 0))
    pmax = max(pmin, _i(pt.get('max_price_fen'), 9007199254740991))
    for p, v in _d(obs.get('warm_outlook')).items():
        _ST['warm'][(p, wk + 2)] = _cl(_f(v, 0.45), 0.0, 1.0)
    _mkseason(provs, wk, weeks)

    pch = {}
    pfee = {}
    plim = {}
    ppools = {}
    for ck, cv in retail.items():
        cv = _d(cv)
        sk = str(cv.get('stock', ''))
        if not sk:
            continue
        pch.setdefault(sk, []).append(ck)
        pfee.setdefault(sk, []).append(max(0, _i(cv.get('fee_fen'))))
        plim[sk] = plim.get(sk, 0) + max(0, _i(cv.get('weekly_limit')))
    for sk in stocks:
        p = _pk(sk)[0]
        lst = ppools.setdefault(p, [])
        if sk not in lst:
            lst.append(sk)
    opool = {}
    for ok, ov in outlets.items():
        ov = _d(ov)
        sk = str(ov.get('stock', ''))
        if not sk:
            p, kind = _pk(ok)
            sk = p + '/' + kind
        opool[ok] = sk

    curprice = {}
    pc_pub = _d(obs.get('public_competitor_prices'))
    mine = _d(pc_pub.get('南窗'))
    comp = _d(pc_pub.get('远岚'))
    for p in provs:
        curprice[p] = max(1, _i(mine.get(p), _i(_ST['peff'].get((p, wk)), REG)))
        _ST['peff'][(p, wk)] = curprice[p]

    stk_now = {}
    for ok, ov in outlets.items():
        ov = _d(ov)
        stk_now[opool[ok]] = max(0, _i(ov.get('stocked')))
    _learn(obs, wk, pch, pfee, plim, provs, ppools, stk_now)

    # 退货折损
    rc = _d(obs.get('last_receipt'))
    gsum = sum(max(0, _i(v)) for v in _d(rc.get('signed_gross_fen')).values())
    rsum = sum(max(0, _i(v)) for v in _d(rc.get('refund_fen')).values())
    _ST['gg'] = _ST.get('gg', 0.0) + gsum
    _ST['rr'] = _ST.get('rr', 0.0) + rsum
    hair = 1.0
    if _ST['gg'] > 0:
        hair = _cl(1.0 - _ST['rr'] / _ST['gg'], 0.75, 1.0)

    left = weeks - wk
    act = {}
    ot = {}
    buy = {}
    med = {}
    promo = {}
    bids = {}
    dl = {}
    cu = {}

    # ---------- 价格 ----------
    gr = _ST['rung']
    gmean = {}
    for pr, e in gr.items():
        if e[1] > 0:
            gmean[pr] = e[0] / e[1]
    gbest = REG
    if gmean:
        gbest = max(gmean.keys(), key=lambda z: gmean[z])
    nxt = wk + 1
    for p in provs:
        pools = ppools.get(p, [])
        if not pools:
            continue
        avail = 0.0
        dem = 0.0
        for sk in pools:
            sv = _d(stocks.get(sk))
            avail += max(0, _i(sv.get('free_units'))) + max(0, _i(sv.get('in_transit_units')))
            dem += _fc(sk, nxt, stk_now, plim)
        cover = avail / max(1.0, dem)
        cands = list(LADDER)
        cp = _i(comp.get(p), REG)
        if 15000 < cp < 40000 and cp not in cands:
            cands.append(cp)
        scores = {}
        for pr in cands:
            g = gmean.get(pr)
            pe = _ST['prung'].get((p, pr))
            num = 0.0
            den = 0.0
            if g is not None:
                num += g * 3.0
                den += 3.0
            if pe and pe[1] > 0:
                num += (pe[0] / pe[1]) * 4.0
                den += 4.0
            if den <= 0:
                sc = 1.0 + 0.06 * (1.0 if pr == REG else 0.0)
            else:
                sc = num / den
            if pe is None or pe[2] < 2:
                sc += 0.10
            scores[pr] = sc
        best = max(cands, key=lambda z: (scores[z], -abs(z - REG)))
        if (_h(p) + wk * 17) % 100 < 14 and left > 6:
            best = cands[(_h(p + str(wk)) // 7) % len(cands)]
        if cover < 0.85 and left > 4:
            best = max(best, min(33900, int(curprice[p] * 1.06)))
        if left <= 3:
            over = avail - dem * max(1, left)
            if over > 0.25 * max(1.0, avail):
                best = 17900 if left <= 1 else 20900
            elif left <= 1:
                best = min(best, 23900)
        elif left <= 7 and cover > 2.6:
            best = min(best, 24900)
        best = int(_cl(best, max(pmin, 12000), pmax))
        if wk < weeks:
            promo[p] = best
    for p in provs:
        if p not in promo:
            promo[p] = curprice[p]

    # ---------- 门店 ----------
    disp = 0
    cand_list = []
    for ok in sorted(outlets.keys()):
        ov = _d(outlets.get(ok))
        sk = opool[ok]
        p, kind = _pk(ok)
        listed = max(0, _i(ov.get('listed')))
        signed = max(0, _i(ov.get('signed')))
        fee = max(0, _i(ov.get('listing_fee_fen')))
        dfee = max(0, _i(ov.get('display_fee_fen')))
        rem = max(0, _i(ov.get('remaining_candidates')))
        pend_l = max(0, _i(ov.get('pending_listing')))
        upo = max(0, _i(ov.get('units_per_outlet')))
        n = _ST['n'].get(sk, 0)
        price = promo.get(p, REG)
        marg = _margin(sk, price, pfee) * hair
        psr = _ST['psr'].get(sk)
        if psr is None:
            psr = 0.55 if kind == '连锁' else 0.40
        bb = _ST.get('belas', {}).get(sk, 0.4)
        net_avg = psr * _season(p, nxt) * marg - dfee
        net = psr * bb * _season(p, nxt) * marg - dfee
        entry = {}
        w = 0
        if listed > 0 and n >= 3 and net_avg < -0.10 * max(1, dfee):
            w = listed
        elif listed > 0 and left <= 1 and net_avg < 0:
            w = listed
        if w > 0:
            entry['withdraw'] = w
        keep = listed - w
        disp += keep * dfee
        # 签约免费, 前景好就签
        if rem > 0 and left > 8 and (net > 0 or n < 2):
            sg = min(rem, 45)
            if sg > 0:
                entry['sign'] = sg
        room = max(0, signed - listed + w - pend_l)
        if room > 0 and fee > 0 and left > 6:
            payback = fee / max(1.0, net)
            ok_expand = net > 0 and payback < min(8.0, max(3.0, left * 0.28))
            if EXPAND_OK and ok_expand and n >= 4:
                ev = _ST.get('belas', {}).get(sk)
                lim_cnt = 24 if (ev is not None and ev > 0.55) else 2
                cnt = int(min(room, max(1, int(left * 0.6)), lim_cnt))
                if cnt > 0:
                    cand_list.append((net / fee, ok, cnt, fee, sk, upo))
            elif EXPAND_OK and n < 2 and listed == 0 and left > 14 and wk >= 3:
                ecr = _ST['rate'].get(p + '/电商', 0.0)
                if ecr > 0:
                    cand_list.append((ecr / 1e9 + 1e-12, ok, min(room, 3), fee, sk, upo))
        if entry:
            ot[ok] = entry
    cand_list.sort(reverse=True)

    # ---------- 采购 ----------
    nse = _ST.get('nsema', {})
    se = _ST.get('sema', {})
    pool_out = {}
    for ok2, sk2 in opool.items():
        pool_out.setdefault(sk2, []).append(ok2)
    exp_now = {}
    exp_arr = {}
    upo_pool = {}
    for sk2, oks in pool_out.items():
        us = 0
        en = 0
        for ok2 in oks:
            g2 = _d(outlets.get(ok2))
            us += max(0, _i(g2.get('units_per_outlet')))
            en += _exp_listed(g2, wk, wk)
        upo_pool[sk2] = us / max(1, len(oks))
        exp_now[sk2] = max(1, en)
    nat_actual = 0.0
    for v2 in se.values():
        nat_actual += v2
    inv_now = 0
    for sv2 in stocks.values():
        inv_now += max(0, _i(_d(sv2).get('free_units'))) + max(0, _i(_d(sv2).get('in_transit_units')))
    max_inv = nat_actual * 2.6 + 5000.0
    unit_room = max(0.0, max_inv - inv_now)
    want = {}
    for sk2 in sorted(stocks.keys()):
        sv = _d(stocks.get(sk2))
        p2, kind2 = _pk(sk2)
        free = max(0, _i(sv.get('free_units')))
        transit = max(0, _i(sv.get('in_transit_units')))
        lead = max(0, _i(sv.get('lead_weeks'), 1))
        cap = max(0, _i(sv.get('max_buy_units')))
        up = max(1, _i(sv.get('unit_price_fen'), COST))
        arr = wk + lead
        if arr > weeks or cap <= 0:
            continue
        base = nse.get(sk2)
        if base is None:
            if kind2 == '电商':
                base = _prior_rate(sk2, _ST.get('pop', {}))
            else:
                base = 0.45 * max(0, stk_now.get(sk2, 0))
        pr2 = promo.get(p2, REG)
        grow = 1.0
        if kind2 in ('连锁', '县域'):
            en = exp_now.get(sk2, 1)
            ea = 0
            for ok2 in pool_out.get(sk2, []):
                ea += _exp_listed(_d(outlets.get(ok2)), arr, wk)
            grow = _cl(ea / float(max(1, en)), 0.5, 2.5)
        seq = []
        for ww in range(wk, weeks + 1):
            seq.append(base * grow * _season(p2, ww) * _pf(pr2))
        if not seq:
            continue
        nc = min(len(seq), lead + 2)
        target = sum(seq[:nc]) * 1.02
        if kind2 in ('连锁', '县域'):
            ea = 0
            for ok2 in pool_out.get(sk2, []):
                ea += _exp_listed(_d(outlets.get(ok2)), arr, wk)
            target = max(target, min(ea * upo_pool.get(sk2, 0) * 0.85, target * 1.3))
        i_arr = min(lead, len(seq) - 1)
        rem_arr = sum(seq[i_arr:]) * (0.82 if left <= 5 else 0.90)
        need = min(target, rem_arr) - free - transit
        if weeks - arr + 1 <= 2 and free >= 1.05 * sum(seq[i_arr:i_arr + 2]):
            need = 0.0
        q = int(_cl(need, 0, cap))
        if q > 0:
            want[sk2] = (q, up, sum(seq[:nc]) / max(1, nc))
    tot_want = 0
    for q, up, dm in want.values():
        tot_want += q
    if tot_want > unit_room and tot_want > 0:
        f = unit_room / tot_want
        nw = {}
        for k2, (q, up, dm) in want.items():
            q2 = int(q * f)
            if q2 > 0:
                nw[k2] = (q2, up, dm)
        want = nw
    return _finish(act, obs, wk, weeks, cash, mbud, stocks, outlets, opool, pch, pfee,
                   plim, ppools, provs, popn, stk_now, promo, ot, cand_list, want,
                   medias, doff, coff, dreq, aucs, pmin, pmax, curprice, hair, left)


def _finish(act, obs, wk, weeks, cash, mbud, stocks, outlets, opool, pch, pfee,
            plim, ppools, provs, popn, stk_now, promo, ot, cand_list, want,
            medias, doff, coff, dreq, aucs, pmin, pmax, curprice, hair, left):
    disp = 0
    for ok, ov in outlets.items():
        g = _d(ov)
        keep = max(0, max(0, _i(g.get('listed'))) - _i(_d(ot.get(ok)).get('withdraw')))
        disp += keep * max(0, _i(g.get('display_fee_fen')))
    if disp > cash * 0.75:
        order = sorted(outlets.keys(), key=lambda k: _ST['psr'].get(opool.get(k, ''), 0.0))
        for ok in order:
            if disp <= cash * 0.55:
                break
            g = _d(outlets.get(ok))
            fee = max(0, _i(g.get('display_fee_fen')))
            listed = max(0, _i(g.get('listed')))
            cw = _i(_d(ot.get(ok)).get('withdraw'))
            room = listed - cw
            if fee <= 0 or room <= 0:
                continue
            cut = min(room, int((disp - cash * 0.55) // fee) + 1)
            if cut > 0:
                ot.setdefault(ok, {})['withdraw'] = cw + cut
                disp -= cut * fee
    reserve = min(cash * 0.12, disp * 2.0 + 200000.0)
    spend = max(0.0, cash - disp - reserve)

    # ---- 核心专区投标 ----
    bids = {}
    bidcost = 0
    if aucs and left > 6:
        plan = []
        for p, a in aucs.items():
            a = _d(a)
            floor = max(0, _i(a.get('floor_fen')))
            dep = max(0, _i(a.get('deposit_fen')))
            idx = max(1, _i(a.get('last_event_index'), 100))
            ow = _i(a.get('opens_week'), wk + 4)
            lw = min(weeks, _i(a.get('last_week'), ow + 7))
            nw = max(0, lw - ow + 1)
            ck = p + '/连锁'
            g = _d(outlets.get(ck))
            if not g:
                continue
            el = _exp_listed(g, ow, wk)
            if el <= 0 or nw <= 0 or floor <= 0:
                continue
            psr = _ST['psr'].get(ck, 0.5)
            ecr = _ST['rate'].get(p + '/电商', 0.0)
            base = max(psr * el, ecr * 0.8)
            marg = _margin(ck, promo.get(p, REG), pfee) * hair
            val = base * (idx / 100.0) * 0.85 * nw * marg
            cap = 0.30 * val
            if cap < floor * 1.02:
                continue
            bid = int(min(cap, floor * 1.15 + 100))
            if bid < floor:
                continue
            plan.append((val / max(1.0, bid + dep), p, bid, dep))
        plan.sort(reverse=True)
        capbid = spend * 0.22
        for sc, p, bid, dep in plan:
            if bidcost + bid + dep <= capbid:
                bids[p] = bid
                bidcost += bid + dep
    spend_left = max(0.0, spend - bidcost)

    # ---- 采购 ----
    buy = {}
    buycost = 0
    capbuy = spend_left * 0.88
    order = []
    for sk, (q, up, dem) in want.items():
        p, kind = _pk(sk)
        turn = dem / max(1.0, q)
        bonus = 1.25 if kind == '电商' else 1.0
        order.append((turn * bonus, sk, q, up))
    order.sort(reverse=True)
    for sc, sk, q, up in order:
        if buycost >= capbuy:
            break
        afford = int((capbuy - buycost) // up)
        n = min(q, afford)
        if n > 0:
            buy[sk] = n
            buycost += n * up
    spend_left = max(0.0, spend_left - buycost)

    # ---- 上架 ----
    listcost = 0
    contrib = max(0.0, _ST.get('contrib', 0.0))
    ctrail = max(0.0, _ST.get('ctrail', 0.0))
    lcum = _ST.get('lcum', 0.0)
    ltot = max(0.0, 0.12 * contrib + 150000000.0 - lcum)
    lwk = 0.22 * ctrail + 40000000.0
    caplist = min(spend_left, spend * 0.40, ltot, lwk)
    for sc, ok, cnt, fee, sk, upo in cand_list:
        if listcost >= caplist or fee <= 0:
            continue
        g = _d(outlets.get(ok))
        nol = g.get('new_order_limit')
        if nol is not None and _i(nol) > 0:
            cnt = min(cnt, _i(nol))
        afford = int((caplist - listcost) // fee)
        n = min(cnt, afford)
        if n > 0:
            e = ot.setdefault(ok, {})
            e['list'] = _i(e.get('list')) + n
            listcost += n * fee
            _ST['lcum'] = _ST.get('lcum', 0.0) + n * fee
    spend_left = max(0.0, spend_left - listcost)

    # ---- 媒体 ----
    med = {}
    if wk == 2:
        big = sorted(provs, key=lambda z: (-popn.get(z, 0), z))[:12]
        for j, p in enumerate(big):
            _ST['grp'][p] = 1 if j % 2 == 0 else 0
    if wk == 15:
        lt = _ST['liftT'] / max(1e-9, _ST['wT'])
        lc = _ST['liftC'] / max(1e-9, _ST['wC'])
        if _ST['wT'] > 0 and _ST['wC'] > 0 and lc > 0:
            r = lt / lc
            _ST['mshare'] = 0.20 if r > 1.35 else (0.12 if r > 1.18 else (0.05 if r > 1.06 else 0.0))
    mshare = _ST['mshare']
    contrib = max(0.0, _ST.get('contrib', 0.0))
    ctrail = max(0.0, _ST.get('ctrail', 0.0))
    mcum = _ST.get('mcost', 0.0)
    fac = 1.0 if mshare <= 0.05 else (1.6 if mshare <= 0.12 else 2.2)
    total_allow = max(0.0, 0.12 * fac * contrib + 4000000.0 - mcum)
    wk_allow = 0.16 * fac * ctrail + 400000.0
    if wk <= 14:
        total_allow = max(0.0, 250000000.0 - mcum)
        wk_allow = min(0.005 * cash, 20000000.0)
    mtarget = int(max(0.0, min(mbud, spend_left, spend * 0.25, total_allow, wk_allow)))
    if mshare <= 0.0 and wk > 15:
        mtarget = 0
    if mtarget > 20000 and wk >= 3 and left > 3:
        rank = []
        for p in provs:
            if 3 <= wk <= 14 and _ST['grp'].get(p) != 1:
                continue
            sk = p + '/电商'
            free = max(0, _i(_d(stocks.get(sk)).get('free_units')))
            if free <= 0:
                continue
            v = _fc(sk, wk + 1, stk_now, plim, promo.get(p, REG)) * _margin(sk, promo.get(p, REG), pfee)
            if v > 0:
                rank.append((v, p))
        rank.sort(reverse=True)
        rank = rank[:6] if wk <= 14 else rank[:10]
        if rank:
            per = mtarget // len(rank)
            byp = {}
            for mk, mv in medias.items():
                pp = _pk(mk)[0]
                byp.setdefault(pp, []).append((_i(_d(mv).get('price_fen'), 1), mk))
            for v, p in rank:
                bl = per
                lst = sorted(byp.get(p, []))
                for pr, mk in lst:
                    if pr <= 0 or bl < pr:
                        continue
                    mx = max(0, _i(_d(medias.get(mk)).get('max_contacts')))
                    n = min(mx, bl // pr)
                    if n > 0:
                        med[mk] = n
                        bl -= n * pr

    # ---- 经销 ----
    dl = {}
    cu = {}
    for p in provs:
        sk = p + '/电商'
        sv = _d(stocks.get(sk))
        if not sv:
            continue
        free = max(0, _i(sv.get('free_units')))
        need = 0.0
        for j in (1, 2):
            need += _fc(sk, min(weeks, wk + j), stk_now, plim, promo.get(p, REG))
        surplus = max(0.0, free - need * 1.05)
        do = _d(doff.get(p))
        co = _d(coff.get(p))
        dp = _i(do.get('unit_price_fen'))
        cp = _i(co.get('unit_price_fen'))
        rnet = promo.get(p, REG) - (sum(pfee.get(sk) or [0]) / max(1, len(pfee.get(sk) or [0]))) - COST
        cnet = cp - COST
        dnet = dp - COST
        cmax = min(max(0, _i(co.get('max_units'))), max(0, _i(dreq.get(p))))
        cwant = 0
        if (cnet > 1200 and _ST['credit_ok'] > 0.85 and _i(co.get('due_week'), 99) <= weeks + 4
                and surplus > 0 and left >= 0):
            frac = 0.6 if cnet >= rnet else 0.35
            cwant = int(min(cmax, surplus * frac))
            if cwant > 0:
                cu[p] = cwant
        rest = max(0.0, surplus - cwant)
        if dp > 0:
            if dnet >= rnet * 0.98:
                pass
            else:
                rem_req = max(0, _i(dreq.get(p)) - cwant)
                dl[p] = int(min(rest, rem_req, max(0, _i(do.get('max_units')))))
    if wk >= weeks - 1:
        for p in provs:
            sk = p + '/电商'
            free = max(0, _i(_d(stocks.get(sk)).get('free_units')))
            if free > 0 and _i(_d(doff.get(p)).get('unit_price_fen')) > COST:
                dl.pop(p, None)

    if buy:
        act['buy'] = buy
    if ot:
        act['outlets'] = ot
    if med:
        act['media'] = med
    if bids:
        act['premium_bids'] = bids
    if dl:
        act['dealer_limits'] = dl
    if cu:
        act['credit_units'] = cu
    if promo and wk < weeks:
        act['promotion'] = dict((p, int(_cl(int(v), pmin, pmax))) for p, v in promo.items())

    for sk, sv in stocks.items():
        _ST['avail'][sk] = max(0, _i(_d(sv).get('free_units')))
    for ok, ov in outlets.items():
        _ST['stk'][opool[ok]] = max(0, _i(_d(ov).get('stocked')))
    return act
