import json

ST = {}

def _i(x, d=0):
    try:
        if isinstance(x, bool):
            return d
        return int(x)
    except Exception:
        return d

def _f(x, d=0.0):
    try:
        if isinstance(x, bool):
            return d
        return float(x)
    except Exception:
        return d

def _n(x):
    x = _i(x, 0)
    return x if x > 0 else 0

def _ptype(k):
    if '电商' in k:
        return 'ecom'
    if '连锁' in k:
        return 'chain'
    return 'county'

def _pstock(p, t):
    return p + '/' + {'ecom': '电商', 'chain': '连锁', 'county': '县域'}.get(t, t)

def _etype(k):
    if '县域' in k:
        return 'county'
    if '连锁' in k or '到家' in k or '柜台' in k:
        return 'chain'
    return 'ecom'

def decide(obs):
    w = _i(obs.get('week', 1), 1)
    weeks = _i(obs.get('weeks', 53), 53) or 53
    cash = _n(obs.get('cash_fen', 0))
    mbud = _n(obs.get('media_budget_fen', 0))
    provs = obs.get('provinces') or {}
    stocks = obs.get('stocks') or {}
    outlets = obs.get('outlets') or {}
    media = obs.get('media') or {}
    retail = obs.get('retail_terms') or {}
    rec = obs.get('last_receipt') or {}
    warm = obs.get('warm_outlook') or {}
    auctions = obs.get('premium_auctions') or {}
    comp = obs.get('public_competitor_prices') or {}
    mr = obs.get('market_research') or {}

    if 'prov_ema' not in ST:
        ST['prov_ema'] = {}
        ST['pool_ema'] = {}
        ST['prev_listed'] = {}
        ST['cur_free'] = {}
        ST['entry_stock'] = {}

    emap = {}
    for k, v in retail.items():
        if isinstance(v, dict):
            sk = v.get('stock')
            if isinstance(sk, str):
                emap[k] = sk
    if emap:
        ST['entry_stock'] = emap
    emap = ST['entry_stock']

    prov_direct = {}
    prov_ecom = {}
    prov_chan = {}
    direct_stock = {}
    if _i(rec.get('week', 0), 0) > 0:
        sbc = rec.get('signed_by_channel') or {}
        for k, u in sbc.items():
            u = _n(u)
            if u <= 0:
                continue
            p = k.split('/', 1)[0]
            prov_direct[p] = prov_direct.get(p, 0) + u
            sk = emap.get(k)
            if not sk:
                sk = _pstock(p, _etype(k))
            if sk in stocks:
                direct_stock[sk] = direct_stock.get(sk, 0) + u
            if _ptype(sk) == 'ecom':
                prov_ecom[p] = prov_ecom.get(p, 0) + u
            else:
                prov_chan[p] = prov_chan.get(p, 0) + u
        wh = rec.get('wholesale_sold_units') or {}
        for p, u in wh.items():
            u = _n(u)
            if u <= 0:
                continue
            prov_direct[p] = prov_direct.get(p, 0) + u
            sk = _pstock(p, 'ecom')
            if sk in stocks:
                direct_stock[sk] = direct_stock.get(sk, 0) + u

    for p in provs:
        old = _f(ST['prov_ema'].get(p, 0.0))
        val = float(prov_direct.get(p, 0))
        ST['prov_ema'][p] = val if old <= 0 else old * 0.6 + val * 0.4
    for k in stocks:
        old = _f(ST['pool_ema'].get(k, 0.0))
        val = float(direct_stock.get(k, 0))
        ST['pool_ema'][k] = val if old <= 0 else old * 0.6 + val * 0.4
    prev_free = ST.get('cur_free') or {}

    aware = {}
    if isinstance(mr, dict):
        for p, d in (mr.get('by_province') or {}).items():
            if not isinstance(d, dict):
                continue
            ba = d.get('brand_awareness') or {}
            sn = _n(ba.get('sample_n', 0))
            rn = _n(ba.get('recognized_n', 0))
            if sn > 0:
                aware[p] = max(0.0, min(1.0, rn / float(sn)))

    limit_stock = {}
    fee_stock = {}
    for k, v in retail.items():
        if not isinstance(v, dict):
            continue
        sk = v.get('stock')
        if sk in stocks:
            limit_stock[sk] = limit_stock.get(sk, 0) + _n(v.get('weekly_limit', 0))
            fee_stock.setdefault(sk, []).append(_n(v.get('fee_fen', 0)))

    prov_need = {}
    for p in provs:
        pop = _n(provs.get(p, 0)) or 1
        season = 0.6 + 0.8 * _f(warm.get(p, 0.5), 0.5)
        base = pop / 1000000.0 * 1.6 * season
        listed = 0
        signed = 0
        for t in ('chain', 'county'):
            o = outlets.get(_pstock(p, t)) or {}
            if isinstance(o, dict):
                listed += _n(o.get('listed', 0))
                signed += _n(o.get('signed', 0))
        aw = aware.get(p, 0.08)
        if listed > 0:
            base *= 1.7 + 2.0 * aw
        elif signed > 0:
            base *= 1.2 + aw
        else:
            base *= 0.55 + 0.8 * aw
        try:
            sw = _n((comp.get('南窗') or {}).get(p, 29900)) or 29900
            yl = _n((comp.get('远岚') or {}).get(p, 29900)) or 29900
            base *= max(0.5, min(1.5, (yl / float(sw)) ** 1.2))
        except Exception:
            pass
        prov_need[p] = max(0.2, base)

    pool_demand = {}
    for k, s in stocks.items():
        if not isinstance(s, dict):
            continue
        p = k.split('/', 1)[0]
        typ = _ptype(k)
        base = prov_need.get(p, 1.0)
        if typ == 'ecom':
            d = base * 0.55
        else:
            o = outlets.get(k) or {}
            listed = _n(o.get('listed', 0)) if isinstance(o, dict) else 0
            signed = _n(o.get('signed', 0)) if isinstance(o, dict) else 0
            d = base * (0.30 if typ == 'chain' else 0.15)
            if listed <= 0:
                d *= 0.0 if signed <= 0 else 0.15
            else:
                d *= min(1.0, 0.35 + listed / 80.0)
        ema = _f(ST['pool_ema'].get(k, 0.0))
        if ema > 0:
            d = max(d * 0.5, ema)
        pf = _n(prev_free.get(k, 0))
        sold = direct_stock.get(k, 0)
        if pf > 0 and sold >= 0.75 * pf:
            d = max(d, sold * 1.25)
        lim = limit_stock.get(k)
        if typ != 'ecom' and lim is not None:
            d = min(d, float(lim))
        if w >= weeks - 6:
            d *= min(1.0, max(0.0, (weeks - w + 1) / 6.0))
        pool_demand[k] = max(0.0, d)
    import math
    direct_actual = {}
    for k, u in (rec.get('sold_units') or {}).items():
        direct_actual[k] = _n(u)
    for k in stocks:
        old = _f(ST['pool_ema'].get(k, 0.0))
        val = float(direct_actual.get(k, 0))
        ST['pool_ema'][k] = val if old <= 0 else old * 0.6 + val * 0.4
    obs_total = sum(_n(v) for v in direct_actual.values()) + sum(_n(v) for v in (rec.get('wholesale_sold_units') or {}).values())
    old = _f(ST.get('total_ema', 0.0))
    ST['total_ema'] = float(obs_total) if old <= 0 else old * 0.6 + float(obs_total) * 0.4
    dealer_requests = obs.get('dealer_requests') or {}
    dealer_offers = obs.get('dealer_offers') or {}
    credit_offers = obs.get('credit_offers') or {}
    tot_limit = 0
    for v in retail.values():
        if isinstance(v, dict):
            tot_limit += _n(v.get('weekly_limit', 0))
    total_pop = sum(_n(v) for v in provs.values()) or 1
    nat = total_pop / 20000.0 if total_pop > 10000000 else 30000.0
    if tot_limit > 0:
        nat = min(nat, tot_limit * 0.8)
    nat = max(1200.0, min(80000.0, nat))
    if _f(ST.get('total_ema', 0.0)) > 0:
        nat = max(nat, _f(ST.get('total_ema', 0.0)) * 1.15)
    if obs_total > 0:
        nat = max(nat, float(obs_total) * 1.10)
    weights = {}
    for p in provs:
        pop = _n(provs.get(p, 0)) or 1
        season = 0.65 + 0.7 * _f(warm.get(p, 0.5), 0.5)
        aw = aware.get(p, 0.08)
        weights[p] = float(pop) * season * (0.55 + 0.9 * aw)
    nw = sum(weights.values())
    if nw <= 0:
        for p in provs:
            weights[p] = 1.0
        nw = float(len(provs) or 1)
    prov_demand = {}
    prov_actual = {}
    for p in provs:
        prov_demand[p] = nat * weights.get(p, 1.0) / nw
        prov_actual[p] = 0.0
    for k, u in (rec.get('signed_by_channel') or {}).items():
        p = k.split('/', 1)[0]
        if p in prov_actual:
            prov_actual[p] += _n(u)
    new_pool = {}
    for k, s in stocks.items():
        if not isinstance(s, dict):
            continue
        p = k.split('/', 1)[0]
        typ = _ptype(k)
        base = prov_demand.get(p, 1.0)
        if typ == 'ecom':
            has_ch = False
            has_ct = False
            for tt in ('chain', 'county'):
                oo = outlets.get(_pstock(p, tt)) or {}
                if isinstance(oo, dict) and _n(oo.get('listed', 0)) > 0:
                    if tt == 'chain':
                        has_ch = True
                    else:
                        has_ct = True
            sh = 1.0 - (0.30 if has_ch else 0.0) - (0.15 if has_ct else 0.0)
            d = base * sh
        else:
            oo = outlets.get(k) or {}
            listed = _n(oo.get('listed', 0)) if isinstance(oo, dict) else 0
            signed = _n(oo.get('signed', 0)) if isinstance(oo, dict) else 0
            share = 0.30 if typ == 'chain' else 0.15
            if listed <= 0:
                d = base * share * (0.03 if signed > 0 else 0.0)
            else:
                d = base * share
        lim = limit_stock.get(k)
        if lim:
            d = min(d, float(lim) * 0.9)
        oldp = _f(ST['pool_ema'].get(k, 0.0))
        pf = _n((ST.get('cur_free') or {}).get(k, 0))
        if oldp > 0 and pf > 0:
            d = max(d, oldp * 1.15)
        if w >= weeks - 5:
            d *= max(0.0, min(1.0, (weeks - w + 1) / 5.0))
        new_pool[k] = max(0.0, d)
    pool_demand = new_pool
    withdraw_actions = {}
    display_base = 0
    for ok, oo in outlets.items():
        if isinstance(oo, dict):
            display_base += _n(oo.get('listed', 0)) * _n(oo.get('display_fee_fen', 0))
    if display_base > cash:
        deficit = display_base - cash
        rows = []
        for ok, oo in outlets.items():
            if not isinstance(oo, dict):
                continue
            fee = _n(oo.get('display_fee_fen', 0))
            listed = _n(oo.get('listed', 0))
            if fee <= 0 or listed <= 0:
                continue
            rows.append((pool_demand.get(ok, 0.0) / float(fee), fee, listed, ok))
        rows.sort()
        for _, fee, listed, ok in rows:
            if deficit <= 0:
                break
            need = int(math.ceil(deficit / float(fee)))
            n = min(listed, need)
            if n > 0:
                withdraw_actions[ok] = n
                deficit -= n * fee
        display_base = 0
        for ok, oo in outlets.items():
            if isinstance(oo, dict):
                wd = _n(withdraw_actions.get(ok, 0))
                display_base += max(0, _n(oo.get('listed', 0)) - wd) * _n(oo.get('display_fee_fen', 0))
    cap = max(0, cash - display_base)
    if cap > 0:
        reserve = min(cap * 0.5, max(cap * 0.08, display_base * 1.5))
        spend_cap = max(0.0, cap - reserve)
    else:
        spend_cap = 0.0
    order_need = {}
    for k, s in stocks.items():
        if not isinstance(s, dict):
            continue
        d = pool_demand.get(k, 0.0)
        lead = _n(s.get('lead_weeks', 1))
        arr = w + lead
        if arr > weeks or d <= 0:
            continue
        rem = weeks - arr + 1
        d_eff = d
        p = k.split('/', 1)[0]
        if _ptype(k) == 'ecom':
            off = dealer_offers.get(p) or {}
            dreq = _n(dealer_requests.get(p, 0))
            doff = _n(off.get('unit_price_fen', 0))
            if dreq > 0 and doff > 17000:
                d_eff = d + min(d * 0.8, float(dreq) * 0.45)
        target = d_eff * min(float(lead + 2), max(1.0, float(rem)))
        if rem >= 4:
            target *= 1.12
        avail = _n(s.get('free_units', 0)) + _n(s.get('in_transit_units', 0))
        need = max(0.0, target - avail)
        mb = _n(s.get('max_buy_units', 0))
        need = min(need, float(mb))
        if rem <= 1:
            need = min(need, max(0.0, d_eff * 0.8 - _n(s.get('free_units', 0))))
        if need > 0.5:
            order_need[k] = int(math.floor(need))
    outlet_actions = {}
    for ok, oo in outlets.items():
        if not isinstance(oo, dict):
            continue
        remc = _n(oo.get('remaining_candidates', 0))
        if remc <= 0:
            continue
        lag = _n(oo.get('sign_lag', 1)) + _n(oo.get('listing_lag', 1))
        if w + lag + 1 > weeks:
            continue
        if 'new_order_limit' in oo:
            lim = _n(oo.get('new_order_limit', 0))
        else:
            lim = remc
        n = min(remc, max(0, lim))
        if n > 0:
            outlet_actions[ok] = {'sign': n}
    expansion_budget = spend_cap * 0.10
    list_candidates = []
    if expansion_budget > 0:
        for ok, oo in outlets.items():
            if not isinstance(oo, dict):
                continue
            typ = _ptype(ok)
            if typ == 'ecom':
                continue
            d = pool_demand.get(ok, 0.0)
            if d <= 0:
                continue
            listed = _n(oo.get('listed', 0))
            signed = _n(oo.get('signed', 0))
            pending = _n(oo.get('pending_listing', 0))
            wd = _n(withdraw_actions.get(ok, 0))
            max_now = max(0, signed - listed + wd - pending)
            if max_now <= 0:
                continue
            if w < 3 and listed == 0:
                continue
            stk = stocks.get(ok) or {}
            if _n(stk.get('free_units', 0)) + _n(stk.get('in_transit_units', 0)) <= 0 and listed == 0:
                continue
            thr = _f(oo.get('units_per_outlet', 1.0), 1.0)
            if thr <= 0:
                thr = 1.0
            thr = max(0.35, min(4.0, thr))
            desired = int(math.ceil(d / thr))
            gap = min(max_now, max(0, desired - listed - pending))
            if gap <= 0:
                continue
            lag = _n(oo.get('listing_lag', 1))
            if w + lag + 2 > weeks:
                continue
            fee = _n(oo.get('listing_fee_fen', 0))
            disp = _n(oo.get('display_fee_fen', 0))
            gm = 10000.0
            vals = []
            for rk, rv in retail.items():
                if isinstance(rv, dict) and rv.get('stock') == ok:
                    pp = _n(rv.get('price_fen', 29900)) or 29900
                    ff = min(pp, _n(rv.get('fee_fen', 0)))
                    vals.append(pp - ff - 15400)
            if vals:
                gm = sum(vals) / float(len(vals))
            score = thr * gm - disp * 1.3 - (fee / float(max(1, weeks - w - lag)))
            if score > 0:
                list_candidates.append((score, ok, gap, fee))
        list_candidates.sort(reverse=True)
        used = 0.0
        for score, ok, gap, fee in list_candidates:
            if used >= expansion_budget:
                break
            n = gap
            if fee > 0:
                n = min(n, int((expansion_budget - used) // fee))
            if n > 0:
                if ok not in outlet_actions:
                    outlet_actions[ok] = {}
                outlet_actions[ok]['list'] = n
                used += n * fee
    media_actions = {}
    media_reserve = 0
    if mbud > 0 and media:
        mbudget = int(min(mbud, spend_cap * 0.13))
        if mbudget > 0:
            items = []
            for mk, mv in media.items():
                if not isinstance(mv, dict):
                    continue
                p = mk.split('/', 1)[0]
                price = _n(mv.get('price_fen', 0))
                mx = _n(mv.get('max_contacts', 0))
                if price <= 0 or mx <= 0:
                    continue
                if w >= weeks - 2:
                    continue
                if p not in provs:
                    continue
                aw = aware.get(p, 0.08)
                season = 0.6 + 0.8 * _f(warm.get(p, 0.5), 0.5)
                provscore = float(_n(provs.get(p, 0)) or 1) * season * (0.5 + 0.8 * aw)
                provscore /= (float(price) ** 0.8)
                items.append((provscore * (mx ** 0.15), mk, price, mx))
            items.sort(reverse=True)
            per_round = float(mbudget) / max(1.0, min(8.0, len(items) * 0.8))
            for _, mk, price, mx in items:
                if mbudget <= 0:
                    break
                n = min(mx, int(min(per_round, mbudget) // price))
                if n > 0:
                    media_actions[mk] = n
                    mbudget -= n * price
    premium_bids = {}
    if auctions:
        seen = {}
        for pa in (obs.get('premium_awards') or []):
            if isinstance(pa, dict):
                seen[(pa.get('province'), _i(pa.get('opens_week', 0)))] = pa.get('winner')
        for p, au in auctions.items():
            if not isinstance(au, dict):
                continue
            ow = _i(au.get('opens_week', 0), 0)
            lw = _i(au.get('last_week', 0), 0)
            if ow and w + 3 > ow:
                continue
            floor = _n(au.get('floor_fen', 0))
            dep = _n(au.get('deposit_fen', 0))
            idx = _n(au.get('last_event_index', 100)) or 100
            if floor <= 0 or w >= weeks - 4:
                continue
            if idx < 75:
                continue
            # only a modest number of core-zone bids, based on available cash
            max_allowed = max(0, cash - display_base - sum(_n((outlets.get(ok) or {}).get('listed', 0)) * _n((outlets.get(ok) or {}).get('display_fee_fen', 0)) for ok in outlets) - sum(v * _n(media.get(mk, {}).get('price_fen', 0)) for mk, v in media_actions.items()) - sum(15400 * n for n in order_need.values()) - sum((outlet_actions.get(ok, {}).get('list', 0)) * _n((outlets.get(ok) or {}).get('listing_fee_fen', 0)) for ok in outlets))
            if max_allowed <= 0:
                continue
            cap_bid = int(max(0, spend_cap * 0.08))
            bid = min(cap_bid, floor + max(0, int((idx - 100) * floor // 300)))
            if bid < floor:
                bid = floor
            if bid + dep <= max_allowed and bid + dep <= cash:
                premium_bids[p] = int(bid)
    promotion = {}
    if w < weeks:
        maxp = _n((obs.get('promotion_terms') or {}).get('max_price_fen', 1000000)) or 1000000
        minp = _n((obs.get('promotion_terms') or {}).get('min_price_fen', 0))
        for p in provs:
            listed = 0
            for tt in ('chain', 'county'):
                oo = outlets.get(_pstock(p, tt)) or {}
                if isinstance(oo, dict):
                    listed += _n(oo.get('listed', 0))
            if listed <= 0:
                continue
            if w >= weeks - 2:
                continue
            base = 29900
            # small targeted price cuts: more aggressive when awareness is low or stock is plentiful
            aw = aware.get(p, 0.08)
            free = 0
            for k, s in stocks.items():
                if isinstance(s, dict) and k.startswith(p + '/'):
                    free += _n(s.get('free_units', 0))
            cut = 0
            if aw < 0.10:
                cut = 3000
            elif aw < 0.20:
                cut = 2000
            elif aw < 0.30:
                cut = 1000
            if free > 300:
                cut += 500
            cut = max(0, min(cut, 5000))
            price = max(minp, min(maxp, base - cut))
            if price != base:
                promotion[p] = int(price)
    dealer_limits = {}
    credit_units = {}
    for p, req in dealer_requests.items():
        req = _n(req)
        if req <= 0:
            continue
        if p not in provs:
            continue
        doff = dealer_offers.get(p) or {}
        c = credit_offers.get(p) or {}
        dprice = _n(doff.get('unit_price_fen', 0))
        cmax = _n(c.get('max_units', 0))
        cprice = _n(c.get('unit_price_fen', 0))
        # conservative credit only when the cash need is modest; core purpose is clearance
        max_credit = min(cmax, int(req * 0.20))
        if max_credit > 0 and cprice >= 17000:
            credit_units[p] = max_credit
        rem = max(0, req - _n(credit_units.get(p, 0)))
        if rem > 0 and dprice >= 16500:
            dealer_limits[p] = rem
    buy_actions = {}
    order_total = 0
    # reserve display + listing fees + bids before spending on purchases/media
    mandatory_display = display_base
    listing_cost = sum(_n((outlets.get(ok) or {}).get('listing_fee_fen', 0)) * _n(outlet_actions.get(ok, {}).get('list', 0)) for ok in outlets if isinstance(outlets.get(ok), dict))
    bid_cost = sum(int(v) + _n((auctions.get(p) or {}).get('deposit_fen', 0)) for p, v in premium_bids.items())
    media_cost = sum(_n(media.get(mk, {}).get('price_fen', 0)) * _n(v) for mk, v in media_actions.items())
    avail_cash = max(0, cash - mandatory_display - listing_cost - bid_cost - media_cost)
    ranked = []
    for k, n in order_need.items():
        s = stocks.get(k) or {}
        up = _n(s.get('unit_price_fen', 15400)) or 15400
        d = pool_demand.get(k, 0.0)
        if n > 0:
            ranked.append((d / float(up), k, n, up))
    ranked.sort(reverse=True)
    for _, k, n, up in ranked:
        if avail_cash <= 0:
            break
        can = min(n, avail_cash // up)
        if can <= 0:
            continue
        buy_actions[k] = int(can)
        avail_cash -= can * up
        order_total += can
    # Trim any over-budget fields defensively; all keys come from observation.
    def trim_media():
        total = 0
        for mk in list(media_actions):
            price = _n((media.get(mk) or {}).get('price_fen', 0))
            maxc = _n((media.get(mk) or {}).get('max_contacts', 0))
            n = min(_n(media_actions[mk]), maxc)
            if n <= 0 or price <= 0:
                del media_actions[mk]
                continue
            media_actions[mk] = n
            total += n * price
        limit = min(mbud, cash)
        while total > limit:
            if not media_actions:
                break
            mk = max(media_actions, key=lambda x: _n((media.get(x) or {}).get('price_fen', 0)))
            if media_actions[mk] > 1:
                media_actions[mk] -= 1
                total -= _n((media.get(mk) or {}).get('price_fen', 0))
            else:
                total -= _n((media.get(mk) or {}).get('price_fen', 0))
                del media_actions[mk]
        return media_actions
    trim_media()
    for ok in list(outlet_actions):
        oo = outlets.get(ok)
        if not isinstance(oo, dict):
            del outlet_actions[ok]
            continue
        a = outlet_actions[ok]
        wd = _n(a.get('withdraw', 0))
        sg = _n(a.get('sign', 0))
        ls = _n(a.get('list', 0))
        max_wd = _n(oo.get('listed', 0))
        max_sg = _n(oo.get('remaining_candidates', 0))
        max_ls = max(0, _n(oo.get('signed', 0)) - _n(oo.get('listed', 0)) + wd - _n(oo.get('pending_listing', 0)))
        if wd > max_wd or sg > max_sg or ls > max_ls or wd == 0 and sg == 0 and ls == 0:
            wd = min(wd, max_wd)
            sg = min(sg, max_sg)
            ls = min(ls, max_ls)
        clean = {}
        if wd:
            clean['withdraw'] = int(wd)
        if sg:
            clean['sign'] = int(sg)
        if ls:
            clean['list'] = int(ls)
        if clean:
            outlet_actions[ok] = clean
        else:
            del outlet_actions[ok]
    # Absolute budget trim loop using the exact validation formula.
    for _ in range(80):
        disp = 0
        for ok, oo in outlets.items():
            if isinstance(oo, dict):
                wd = _n(outlet_actions.get(ok, {}).get('withdraw', 0))
                disp += max(0, _n(oo.get('listed', 0)) - wd) * _n(oo.get('display_fee_fen', 0))
        mcost = sum(_n((media.get(mk) or {}).get('price_fen', 0)) * _n(n) for mk, n in media_actions.items())
        bcost = sum(_n(n) * _n((stocks.get(k) or {}).get('unit_price_fen', 15400)) for k, n in buy_actions.items())
        lcost = sum(_n(a.get('list', 0)) * _n((outlets.get(k) or {}).get('listing_fee_fen', 0)) for k, a in outlet_actions.items() if isinstance(outlets.get(k), dict))
        pcost = sum(_n(v) + _n((auctions.get(p) or {}).get('deposit_fen', 0)) for p, v in premium_bids.items())
        excess = disp + mcost + bcost + lcost + pcost - cash
        if excess <= 0:
            break
        if buy_actions:
            k = max(buy_actions, key=lambda x: buy_actions[x] * _n((stocks.get(x) or {}).get('unit_price_fen', 15400)))
            buy_actions[k] -= 1
            if buy_actions[k] <= 0:
                del buy_actions[k]
            continue
        if premium_bids:
            p = max(premium_bids)
            dep = _n((auctions.get(p) or {}).get('deposit_fen', 0))
            if premium_bids[p] > _n((auctions.get(p) or {}).get('floor_fen', 0)):
                premium_bids[p] -= 1
            else:
                del premium_bids[p]
            continue
        if media_actions:
            mk = max(media_actions, key=lambda x: media_actions[x] * _n((media.get(x) or {}).get('price_fen', 0)))
            media_actions[mk] -= 1
            if media_actions[mk] <= 0:
                del media_actions[mk]
            continue
        listed_ls = [k for k, a in outlet_actions.items() if _n(a.get('list', 0)) > 0]
        if listed_ls:
            k = max(listed_ls, key=lambda x: _n(outlet_actions[x].get('list', 0)) * _n((outlets.get(x) or {}).get('listing_fee_fen', 0)))
            outlet_actions[k]['list'] = _n(outlet_actions[k].get('list', 0)) - 1
            if outlet_actions[k]['list'] <= 0:
                del outlet_actions[k]['list']
                if not outlet_actions[k]:
                    del outlet_actions[k]
            continue
        if credit_units:
            p = max(credit_units)
            credit_units[p] -= 1
            if credit_units[p] <= 0:
                del credit_units[p]
            continue
        break
    # promotion price limits
    if w >= weeks:
        promotion = {}
    else:
        minp = _n((obs.get('promotion_terms') or {}).get('min_price_fen', 0))
        maxp = _n((obs.get('promotion_terms') or {}).get('max_price_fen', 9007199254740991)) or 9007199254740991
        for p in list(promotion):
            if p not in provs:
                del promotion[p]
            else:
                promotion[p] = max(minp, min(maxp, _n(promotion[p])))
    for p in list(premium_bids):
        au = auctions.get(p)
        if not isinstance(au, dict):
            del premium_bids[p]
        else:
            fl = _n(au.get('floor_fen', 0))
            if _n(premium_bids[p]) < fl:
                if fl + _n(au.get('deposit_fen', 0)) <= cash:
                    premium_bids[p] = fl
                else:
                    del premium_bids[p]
    ST['cur_free'] = {k: _n((s or {}).get('free_units', 0)) for k, s in stocks.items() if isinstance(s, dict)}
    ST['prev_listed'] = {k: _n((o or {}).get('listed', 0)) for k, o in outlets.items() if isinstance(o, dict)}
    out = {}
    if buy_actions:
        out['buy'] = {k: int(v) for k, v in buy_actions.items() if _n(v) > 0}
    if outlet_actions:
        out['outlets'] = {k: {kk: int(vv) for kk, vv in v.items() if _n(vv) > 0} for k, v in outlet_actions.items() if any(_n(x) > 0 for x in v.values())}
    if media_actions:
        out['media'] = {k: int(v) for k, v in media_actions.items() if _n(v) > 0}
    if dealer_limits:
        out['dealer_limits'] = {k: int(v) for k, v in dealer_limits.items() if _n(v) > 0}
    if credit_units:
        out['credit_units'] = {k: int(v) for k, v in credit_units.items() if _n(v) > 0}
    if premium_bids:
        out['premium_bids'] = {k: int(v) for k, v in premium_bids.items() if _n(v) > 0}
    if promotion:
        out['promotion'] = {k: int(v) for k, v in promotion.items() if _n(v) > 0}
    return out
