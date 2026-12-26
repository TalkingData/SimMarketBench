# -*- coding: utf-8 -*-
import json, math

DEFAULT_PRICE = 29900

_STATE = {
    'aware': {},
    'pool_demand': {},
    'prev_free': {},
    'prev_listed': {},
    'store_rate': {},
    'quiet_frac': 0.45,
    'last_week': 0,
}

def _i(x, d=0):
    try:
        if x is None or isinstance(x, bool):
            return d
        return int(x)
    except Exception:
        try:
            return int(float(x))
        except Exception:
            return d

def _f(x, d=0.0):
    try:
        if x is None or isinstance(x, bool):
            return d
        return float(x)
    except Exception:
        return d

def _clip(x, lo, hi):
    return lo if x < lo else hi if x > hi else x

def _round(x):
    return int(math.floor(float(x) + 0.5))

def _prov(k):
    return k.split('/')[0] if isinstance(k, str) else ''

def _chan(k):
    return k.split('/')[-1] if isinstance(k, str) else ''

def _outlet_kind(k):
    if '电商' in k:
        return 'ecom'
    if '县域' in k:
        return 'county'
    if '连锁' in k:
        return 'chain'
    return 'other'

def _channel_kind(ch):
    if '县域' in ch:
        return 'county'
    if ('家电连锁' in ch) or ('同城到家' in ch) or ('核心连锁专区' in ch):
        return 'chain'
    return 'ecom'

def _blend(old, new, a=0.45):
    if old is None:
        return new
    return old * (1.0 - a) + new * a

def _pop_share(obs, prov):
    provs = obs.get('provinces') or {}
    total = 0.0
    mine = 0.0
    for p, v in provs.items():
        x = max(0.0, _f(v, 0.0))
        total += x
        if p == prov:
            mine = x
    if total > 0:
        return mine / total
    if provs:
        return 1.0 / len(provs)
    return 1.0 / 31.0

def _avg_warm(obs, prov=None):
    w = obs.get('warm_outlook') or {}
    if prov is not None:
        return _clip(_f(w.get(prov, 0.3), 0.3), 0.0, 1.0)
    if not w:
        return 0.3
    vals = [_f(x, 0.3) for x in w.values()]
    return _clip(sum(vals) / max(1, len(vals)), 0.0, 1.0)

def _bootstrap_pool(obs, key):
    prov = _prov(key)
    kind = _outlet_kind(key)
    share = _pop_share(obs, prov)
    warm = _avg_warm(obs, prov)
    season = 0.35 + 1.25 * warm
    nat = 4200.0 * season
    if kind == 'ecom':
        nat *= 0.48
    elif kind == 'chain':
        nat *= 0.37
    else:
        nat *= 0.15
    if kind != 'ecom':
        outlets = obs.get('outlets') or {}
        signed = 0
        for k, o in outlets.items():
            if _prov(k) == prov and _outlet_kind(k) == kind:
                signed += _i(o.get('signed'))
        if signed <= 0:
            return 0.0
    return max(0.5, nat * share)

def _update_from_receipt(obs, week):
    mr = obs.get('market_research')
    if isinstance(mr, dict):
        for p, d in (mr.get('by_province') or {}).items():
            if not isinstance(d, dict):
                continue
            ba = d.get('brand_awareness') or {}
            sn = _f(ba.get('sample_n'), 0.0)
            rn = _f(ba.get('recognized_n'), 0.0)
            if sn > 0:
                val = _clip(rn / sn, 0.0, 1.0)
                _STATE['aware'][p] = _blend(_STATE['aware'].get(p), val, 0.55)
            layers = d.get('layers') or {}
            qs = 0.0
            qc = 0.0
            for ld in layers.values():
                if isinstance(ld, dict):
                    qs += _f(ld.get('sample_size'), 0.0)
                    qc += _f(ld.get('quiet_premium_chosen'), 0.0)
            if qs > 0:
                val = _clip(qc / qs, 0.0, 1.0)
                _STATE['quiet_frac'] = _blend(_STATE['quiet_frac'], val, 0.35)

    r = obs.get('last_receipt') or {}
    if not isinstance(r, dict):
        return
    rw = _i(r.get('week'), 0)
    if week <= 1 or rw != week - 1:
        return

    sold = r.get('sold_units') or {}
    wholesale = r.get('wholesale_sold_units') or {}
    pools = obs.get('stocks') or {}
    for key in pools:
        kind = _outlet_kind(key)
        prov = _prov(key)
        actual = max(0.0, _f(sold.get(key), 0.0))
        if kind == 'ecom':
            actual += max(0.0, _f(wholesale.get(prov), 0.0))
        old = _STATE['pool_demand'].get(key)
        if old is None:
            old = _bootstrap_pool(obs, key)
        pf = _STATE['prev_free'].get(key)
        if pf is None:
            pf = 0.0
        if pf <= 0.5:
            # No sellable stock last week: observed sales are censored.
            new = max(old, 1.0)
        elif pf <= max(1.0, 0.20 * old) and actual >= 0.85 * pf:
            # Sold out: true demand was at least the observed sales.
            new = max(old * 1.12, actual * 1.15 + 1.0)
        else:
            new = _blend(old, actual, 0.5)
            if actual < old * 0.35:
                new = max(new, actual * 1.4 + 0.3)
        _STATE['pool_demand'][key] = max(0.5, new)

    by_kind = {}
    for ch, u in (r.get('signed_by_channel') or {}).items():
        p = _prov(ch)
        kind = _channel_kind(_chan(ch))
        kk = (p, kind)
        by_kind[kk] = by_kind.get(kk, 0.0) + max(0.0, _f(u, 0.0))
    outlets = obs.get('outlets') or {}
    for key, o in outlets.items():
        if not isinstance(o, dict):
            continue
        p = _prov(key)
        kind = _outlet_kind(key)
        pl = _STATE['prev_listed'].get(key)
        if pl is None or pl <= 0:
            continue
        units = by_kind.get((p, kind))
        if units is None:
            continue
        pool_key = p + ('/连锁' if kind == 'chain' else '/县域')
        pf = _STATE['prev_free'].get(pool_key)
        if pf is not None and pf <= 0.5:
            # The channel pool was empty, so zero/low sales cannot judge store productivity.
            continue
        rate = _clip(units / float(pl), 0.0, 20.0)
        old = _STATE['store_rate'].get((p, kind))
        _STATE['store_rate'][(p, kind)] = max(0.02, _blend(old, rate, 0.35))

def _reset_state():
    _STATE['aware'] = {}
    _STATE['pool_demand'] = {}
    _STATE['prev_free'] = {}
    _STATE['prev_listed'] = {}
    _STATE['store_rate'] = {}
    _STATE['quiet_frac'] = 0.45
    _STATE['last_week'] = 0


def _prov_latent_units(obs, prov):
    """Rough full-distribution weekly retail demand in a province."""
    share = _pop_share(obs, prov)
    warm = _avg_warm(obs, prov)
    season = 0.45 + 1.15 * warm
    nat = 4600.0 * season
    aw = _f(_STATE['aware'].get(prov, 0.28), 0.28)
    # trial provinces have some prior awareness
    outlets = obs.get('outlets') or {}
    has = False
    for k in outlets:
        if _prov(k) == prov:
            o = outlets.get(k) or {}
            if _i(o.get('signed')) > 0 or _i(o.get('listed')) > 0:
                has = True
                break
    if not has and prov not in _STATE['aware']:
        aw = min(aw, 0.18)
    quiet = _clip(_f(_STATE.get('quiet_frac', 0.45), 0.45), 0.0, 1.0)
    q_factor = _clip(0.82 + 0.40 * quiet, 0.86, 1.20)
    aw_factor = _clip((0.72 + 0.75 * aw) * q_factor, 0.50, 1.50)
    return max(0.8, nat * share * aw_factor)


def _unit_margin(obs, prov):
    """Approximate net margin per unit for direct retail in a province."""
    terms = obs.get('retail_terms') or {}
    vals = []
    for k, t in terms.items():
        if _prov(k) != prov or not isinstance(t, dict):
            continue
        price = _i(t.get('price_fen'), DEFAULT_PRICE)
        fee = _i(t.get('fee_fen'), 0)
        m = price - fee - 15400
        vals.append(m)
    if vals:
        return float(sorted(vals)[len(vals) // 2])
    return 10000.0


def _store_thresholds(obs, prov, kind):
    """Return (keep_rate, list_rate): units/store/week break-even thresholds."""
    margin = max(1500.0, _unit_margin(obs, prov))
    outlets = obs.get('outlets') or {}
    disp = 0.0
    for k, o in outlets.items():
        if _prov(k) == prov and _outlet_kind(k) == kind:
            disp = max(disp, float(_i(o.get('display_fee_fen'), 0)))
    if disp <= 0:
        disp = 6000.0 if kind == 'chain' else 4000.0
    keep_rate = disp / margin
    # listing fee is paid once; amortise over remaining weeks
    w = _i(obs.get('week', 1), 1)
    weeks = _i(obs.get('weeks', 53), 53)
    rem = max(1, weeks - w + 1)
    list_fee = 600000.0 if kind == 'chain' else 420000.0
    for k, o in outlets.items():
        if _prov(k) == prov and _outlet_kind(k) == kind:
            list_fee = float(_i(o.get('listing_fee_fen'), list_fee))
            break
    list_rate = keep_rate + list_fee / (margin * rem)
    return keep_rate, list_rate


def _invoice_will_be_collected(inv, weeks):
    try:
        due = _i(inv.get('due_week'), 0)
        if due <= weeks + 8:
            return True
    except Exception:
        pass
    return False

def decide(observation):
    obs = observation if isinstance(observation, dict) else {}
    week = _i(obs.get('week', obs.get('round', 1)), 1)
    weeks = _i(obs.get('weeks', 53), 53)
    if week <= 1:
        _reset_state()
    _update_from_receipt(obs, week)

    provs = list((obs.get('provinces') or {}).keys())
    cash = max(0, _i(obs.get('cash_fen'), 0))
    media_budget = max(0, _i(obs.get('media_budget_fen'), 0))
    stocks = obs.get('stocks') or {}
    outlets = obs.get('outlets') or {}
    retail_terms = obs.get('retail_terms') or {}
    media = obs.get('media') or {}
    dealer_requests = obs.get('dealer_requests') or {}
    dealer_offers = obs.get('dealer_offers') or {}
    credit_offers = obs.get('credit_offers') or {}
    auctions = obs.get('premium_auctions') or {}
    promo_terms = obs.get('promotion_terms') or {}
    comp_prices = obs.get('public_competitor_prices') or {}

    action = {'buy': {}, 'outlets': {}, 'media': {}, 'dealer_limits': {},
              'credit_units': {}, 'premium_bids': {}, 'promotion': {}}

    stock_meta = {}
    for key, st in stocks.items():
        if not isinstance(st, dict):
            continue
        price = max(1, _i(st.get('unit_price_fen'), 15400))
        lead = max(1, _i(st.get('lead_weeks'), 1))
        free = max(0, _i(st.get('free_units'), 0))
        transit = max(0, _i(st.get('in_transit_units'), 0))
        maxbuy = max(0, _i(st.get('max_buy_units'), 0))
        kind = _outlet_kind(key)
        rate = _STATE['pool_demand'].get(key)
        if rate is None:
            rate = _bootstrap_pool(obs, key)
        # chain/county pools can only sell through listed stores
        if kind != 'ecom':
            listed_here = 0
            pending_here = 0
            for ok, oo in outlets.items():
                if _prov(ok) == _prov(key) and _outlet_kind(ok) == kind and isinstance(oo, dict):
                    listed_here += _i(oo.get('listed'), 0)
                    pending_here += _i(oo.get('pending_listing'), 0)
            if listed_here <= 0 and pending_here <= 0:
                rate = 0.0
            else:
                # A channel pool can only sell through listed/pending stores.
                # Cap the weekly rate by a realistic per-store throughput to avoid
                # buying provincial volume with only a few pilot stores open.
                obs_rate = _STATE['store_rate'].get((_prov(key), kind))
                per_store_cap = 1.6 if obs_rate is None else max(0.8, obs_rate * 1.25)
                store_capacity = per_store_cap * (listed_here + 0.65 * pending_here)
                if store_capacity <= 0:
                    rate = 0.0
                else:
                    rate = min(rate, max(0.5, store_capacity))
        # A pool cannot sell more per week than the sum of its direct-retail limits.
        lim_sum = 0
        for tk, tt in retail_terms.items():
            if _prov(tk) != _prov(key) or not isinstance(tt, dict):
                continue
            stc = str(tt.get('stock'))
            if stc == key:
                lim_sum += max(0, _i(tt.get('weekly_limit'), 0))
            elif kind == 'ecom' and '电商' in stc:
                lim_sum += max(0, _i(tt.get('weekly_limit'), 0))
            elif kind == 'chain' and '连锁' in stc:
                lim_sum += max(0, _i(tt.get('weekly_limit'), 0))
            elif kind == 'county' and '县域' in stc:
                lim_sum += max(0, _i(tt.get('weekly_limit'), 0))
        if lim_sum > 0:
            rate = min(rate, float(lim_sum) * 1.15)
        elif kind == 'ecom':
            dp = _prov(key)
            dreq = max(0, _i(dealer_requests.get(dp), 0))
            do = dealer_offers.get(dp) or {}
            co = credit_offers.get(dp) or {}
            dcap = max(0, _i(do.get('max_units'), 0)) + max(0, _i(co.get('max_units'), 0))
            if dreq > 0 and dcap > 0:
                rate = min(rate, float(min(dreq, dcap)) * 0.45)
            else:
                rate = 0.0
        stock_meta[key] = {
            'price': price, 'lead': lead, 'free': free, 'transit': transit,
            'maxbuy': maxbuy, 'rate': max(0.0, rate), 'kind': kind, 'prov': _prov(key)
        }

    # ----- outlet expansion / withdrawal -----
    outlet_plan = {}
    for key, o in outlets.items():
        if not isinstance(o, dict):
            continue
        prov = o.get('province') or _prov(key)
        kind = _outlet_kind(key)
        listed = max(0, _i(o.get('listed'), 0))
        signed = max(0, _i(o.get('signed'), 0))
        pending_list = max(0, _i(o.get('pending_listing'), 0))
        pending_sign = max(0, _i(o.get('pending_sign'), 0))
        remaining = max(0, _i(o.get('remaining_candidates'), 0))
        listing_fee = max(0, _i(o.get('listing_fee_fen'), 0))
        display_fee = max(0, _i(o.get('display_fee_fen'), 0))
        sign_lag = max(1, _i(o.get('sign_lag'), 2))
        listing_lag = max(1, _i(o.get('listing_lag'), 2))
        latent = _prov_latent_units(obs, prov)
        channel_share = 0.36 if kind == 'chain' else 0.14
        latent_ch = latent * channel_share
        rate_obs = _STATE['store_rate'].get((prov, kind))
        if rate_obs is None:
            if listed > 0:
                rate_est = _clip(latent_ch / max(1.0, listed * 0.75), 0.15, 8.0)
            else:
                rate_est = 0.9
        else:
            rate_est = max(0.02, rate_obs)
        keep_rate, list_rate = _store_thresholds(obs, prov, kind)

        withdraw = 0
        # only withdraw after enough weeks of evidence
        if listed > 0 and week >= 7:
            if rate_obs is not None:
                if rate_obs < keep_rate * 0.45:
                    withdraw = listed
                elif rate_obs < keep_rate * 0.8:
                    withdraw = _round(listed * 0.5)
            if week >= weeks - 6 and rate_est < keep_rate:
                withdraw = max(withdraw, listed - max(0, _round(listed * 0.25)))
        withdraw = min(listed, max(0, withdraw))

        if rate_obs is not None:
            per_store = max(0.55, rate_obs)
            desired = int(math.ceil(latent_ch / max(0.75, per_store)))
            desired = max(listed, int(desired * 0.85))
        else:
            desired = int(math.ceil(latent_ch / 1.65))
            if listed > 0:
                desired = max(desired, min(signed, listed + max(0, _round(listed * 0.35))))
            if week <= 6:
                desired = max(desired, min(8, signed + remaining))
        desired = min(signed + remaining, max(listed, desired))

        sign_n = 0
        if week + sign_lag + listing_lag <= weeks - 1 and signed < desired and remaining > 0:
            sign_n = min(remaining, max(0, desired - signed - pending_sign))
        avail = max(0, signed - listed - pending_list)
        list_n = 0
        if avail > 0 and week + listing_lag <= weeks - 1 and week <= weeks - 5:
            if rate_obs is None:
                if listed == 0:
                    # Small pilot in a new province; wait for a receipt before scaling.
                    allowed = (week <= 20 and week <= weeks - 14)
                else:
                    allowed = (rate_est >= list_rate * 0.75) or (week <= 5)
            else:
                allowed = rate_obs >= list_rate * 0.85
            if allowed:
                need = max(0, desired - listed - pending_list)
                cap = avail
                # pilot cautiously before observing sales, except existing trial stores
                if rate_obs is None and listed == 0:
                    # pilot only a small batch first; wait for one receipt before scaling
                    cap = min(cap, 4 if week <= 8 else 2)
                list_n = min(cap, need)
        if sign_n or list_n or withdraw:
            outlet_plan[key] = {
                'sign': sign_n, 'list': list_n, 'withdraw': withdraw,
                'listed': listed, 'display_fee': display_fee, 'listing_fee': listing_fee,
                'kind': kind, 'prov': prov
            }

    display_cost = 0
    listing_cost = 0
    for key, pl in outlet_plan.items():
        display_cost += max(0, pl['listed'] - pl['withdraw']) * pl['display_fee']
        listing_cost += pl['list'] * pl['listing_fee']
    for key, o in outlets.items():
        if key in outlet_plan or not isinstance(o, dict):
            continue
        display_cost += max(0, _i(o.get('listed'), 0)) * max(0, _i(o.get('display_fee_fen'), 0))

    # placeholder: rest of decision in following code
    # award-winning chain zones lift chain-pool demand
    try:
        for aw in (obs.get('premium_awards') or []):
            if isinstance(aw, dict) and '南窗' in str(aw.get('winner', '')):
                pv = aw.get('province')
                for sk in list(stock_meta.keys()):
                    if _prov(sk) == pv and stock_meta[sk].get('kind') == 'chain':
                        stock_meta[sk]['rate'] = max(stock_meta[sk]['rate'] * 1.35, 1.0)
    except Exception:
        pass

    # ----- dealer / credit allocation -----
    ecom_meta = {}
    for key, sm in stock_meta.items():
        if sm['kind'] == 'ecom':
            ecom_meta[sm['prov']] = (key, sm)

    dealer_credit = {}
    dealer_cash = {}
    for prov, key in [(k, v[0]) for k, v in ecom_meta.items()]:
        sm = ecom_meta[prov][1]
        free = sm['free']
        if free <= 0:
            continue
        req = max(0, _i(dealer_requests.get(prov), 0))
        if req <= 0:
            continue
        co = credit_offers.get(prov) or {}
        do = dealer_offers.get(prov) or {}
        cmax = max(0, _i(co.get('max_units'), 0))
        dmax = max(0, _i(do.get('max_units'), 0))
        cprice = max(0, _i(co.get('unit_price_fen'), 0))
        dprice = max(0, _i(do.get('unit_price_fen'), 0))
        due = _i(co.get('due_week', weeks + 1), weeks + 1)
        collectible = due <= weeks + 8
        # estimate direct-online need to reserve stock
        direct_terms = []
        for tk, tt in retail_terms.items():
            if _prov(tk) == prov and isinstance(tt, dict):
                st = tt.get('stock')
                if st == key or '电商' in str(st):
                    direct_terms.append(tt)
        direct_rate = 0.0
        for tt in direct_terms:
            direct_rate += max(0, _i(tt.get('fee_fen'), 0) * 0)  # no-op keeps loop simple
        # pool demand covers online+wholesale; split roughly 55/45
        online_rate = max(0.5, sm['rate'] * 0.55)
        # Keep only a modest share of currently free stock for direct online;
        # wholesale buyers pay immediately (cash) or on a short receivable.
        reserve = min(online_rate * 1.25 + 2.0, max(0.0, free * 0.5))
        if week >= weeks - 2:
            reserve = 0.0
        # if direct online terms have tight limits, do not reserve beyond them
        lim_sum = 0
        for tk, tt in retail_terms.items():
            if _prov(tk) == prov and isinstance(tt, dict):
                st = tt.get('stock')
                if st == key or '电商' in str(st):
                    lim_sum += max(0, _i(tt.get('weekly_limit'), 0))
        if lim_sum > 0:
            reserve = min(reserve, float(lim_sum) * 1.5)
        sellable = max(0, _round(free - reserve))
        if sellable <= 0:
            continue
        take = min(req, sellable)
        cash_cap = min(take, dmax) if (dmax > 0 and dprice > 15400) else 0
        credit_cap = min(take, cmax) if (cmax > 0 and cprice > 15400 and collectible) else 0
        cu = 0
        du = 0
        if credit_cap > 0 and cprice > dprice * 1.02:
            cu = min(credit_cap, take)
            du = min(cash_cap, max(0, take - cu))
        else:
            du = min(cash_cap, take)
            cu = min(credit_cap, max(0, take - du))
        if cu > 0:
            dealer_credit[prov] = cu
        if du > 0:
            dealer_cash[prov] = du

    for prov, u in dealer_credit.items():
        action['credit_units'][prov] = int(u)
    for prov, u in dealer_cash.items():
        action['dealer_limits'][prov] = int(u)

    # ----- purchase plan -----
    buy_prices = {k: v['price'] for k, v in stock_meta.items()}
    mandatory = display_cost + listing_cost
    available_cash = max(0, cash - mandatory)

    # forecast wholesale demand for next lead weeks
    wholesale_forecast = {}
    for prov in set([_prov(k) for k in stock_meta]):
        req = max(0, _i(dealer_requests.get(prov), 0))
        do = dealer_offers.get(prov) or {}
        co = credit_offers.get(prov) or {}
        wf = min(req, max(0, _i(do.get('max_units'), 0)) + max(0, _i(co.get('max_units'), 0)))
        wholesale_forecast[prov] = float(wf)

    buy_plan = {}
    for key, sm in stock_meta.items():
        kind = sm['kind']
        prov = sm['prov']
        rate = sm['rate']
        if kind == 'ecom':
            wf = wholesale_forecast.get(prov, 0.0)
            base_rate = max(0.0, sm['rate'])
            # Dealer capacity is a spot opportunity, not a durable demand level.
            # Keep it as a mild upside to the smoothed e-commerce pool demand.
            if wf > base_rate * 1.6:
                base_rate = base_rate * 1.12
            rate_use = base_rate
            if week >= weeks - 3:
                rate_use = base_rate * 0.55
        elif kind == 'chain':
            rate_use = sm['rate'] if sm['rate'] > 0 else 0.0
        else:
            rate_use = sm['rate'] if sm['rate'] > 0 else 0.0

        safety = max(2.0, rate_use * 1.35 + 3.0)
        if kind != 'ecom' and sm['rate'] <= 0:
            continue
        if week + sm['lead'] > weeks - 1:
            # final arrival beyond selling window: only tiny top-up
            if week + sm['lead'] > weeks:
                continue
            safety = min(safety, max(1.0, rate_use * 0.5))
        order = _round(safety + rate_use * sm['lead'] - sm['free'] - sm['transit'])
        order = max(0, min(order, sm['maxbuy']))
        if order > 0:
            buy_plan[key] = order

    # allocate purchase budget proportional to desired spend, prioritise existing channels
    desired_spend = sum(u * buy_prices.get(k, 15400) for k, u in buy_plan.items())
    if desired_spend > available_cash and desired_spend > 0:
        scale = available_cash / float(desired_spend)
        for k in list(buy_plan.keys()):
            buy_plan[k] = int(math.floor(buy_plan[k] * scale))
            if buy_plan[k] <= 0:
                del buy_plan[k]
    # integer rounding may leave small surplus; no need to exhaust every fen

    for k, u in buy_plan.items():
        if u > 0:
            action['buy'][k] = int(u)
    # ----- media plan -----
    media_plan = {}
    if media_budget > 0 and cash > 0 and week <= weeks - 1:
        cands = []
        for mk, m in media.items():
            if not isinstance(m, dict):
                continue
            price = max(0, _i(m.get('price_fen'), 0))
            maxc = max(0, _i(m.get('max_contacts'), 0))
            if price <= 0 or maxc <= 0:
                continue
            prov = _prov(mk)
            warm = _avg_warm(obs, prov)
            aw = _f(_STATE['aware'].get(prov, 0.28), 0.28)
            latent = _prov_latent_units(obs, prov)
            prio = 0.42 + 0.90 * warm + 0.40 * (0.45 - aw) + 0.22 * min(1.0, latent / 90.0)
            if week <= 2:
                prio *= 0.78
            if week >= weeks - 5:
                prio *= 0.35
            cands.append((prio, mk, price, maxc))
        cands.sort(key=lambda x: x[0], reverse=True)
        frac = 0.055 if week <= 8 else (0.045 if week <= 40 else 0.020)
        target_spend = int(min(media_budget, int(cash * frac)))
        spend = 0
        for prio, mk, price, maxc in cands:
            if spend >= target_spend:
                break
            desired_contacts = _round(maxc * _clip(0.25 * prio, 0.05, 0.60))
            desired_contacts = max(0, min(maxc, desired_contacts))
            if desired_contacts <= 0:
                continue
            cap_budget = int((target_spend - spend) // price)
            cap_media = int((media_budget - spend) // price)
            c = min(desired_contacts, cap_budget, cap_media)
            if c <= 0:
                continue
            media_plan[mk] = max(media_plan.get(mk, 0), c)
            spend += c * price
    for mk, c in media_plan.items():
        if c > 0:
            action['media'][mk] = int(c)
    media_spend = sum(c * _i((media.get(mk) or {}).get('price_fen'), 0)
                      for mk, c in action['media'].items())

    # make room for media by scaling purchase slightly if needed
    buy_spend = sum(u * buy_prices.get(k, 15400) for k, u in action['buy'].items())
    room = cash - mandatory - media_spend
    if buy_spend > room and buy_spend > 0:
        scale = max(0.0, room / float(buy_spend))
        newbuy = {}
        for k, u in action['buy'].items():
            nu = int(math.floor(u * scale))
            if nu > 0:
                mx = stock_meta.get(k, {}).get('maxbuy', nu)
                newbuy[k] = min(nu, mx)
        action['buy'] = newbuy
        buy_spend = sum(u * buy_prices.get(k, 15400) for k, u in action['buy'].items())

    # ----- next-week direct retail price -----
    if week < weeks and isinstance(promo_terms, dict):
        minp = max(0, _i(promo_terms.get('min_price_fen'), 0))
        maxp = _i(promo_terms.get('max_price_fen'), 29900)
        lastp = _i(promo_terms.get('last_week'), weeks)
        if maxp < minp:
            maxp = minp
        if week < lastp and week < weeks:
            fees_by_prov = {}
            for tk, tt in retail_terms.items():
                if isinstance(tt, dict):
                    fees_by_prov.setdefault(_prov(tk), []).append(_i(tt.get('fee_fen'), 0))
            for prov in provs:
                fees = sorted(fees_by_prov.get(prov, [0]))
                med_fee = fees[len(fees) // 2] if fees else 0
                warm = _avg_warm(obs, prov)
                aw = _f(_STATE['aware'].get(prov, 0.28), 0.28)
                p = 27900
                if warm >= 0.65:
                    p = 26900
                if aw >= 0.45:
                    p = min(28900, p + 500)
                # protect at least 40 yuan contribution over cost+fee
                p = max(p, 15400 + med_fee + 4000)
                p = max(minp, min(maxp, p))
                if p > 0:
                    action['promotion'][prov] = int(p)
    # ----- premium auctions -----
    premium_plan = {}
    planned = mandatory + media_spend + buy_spend
    leftover = max(0, cash - planned)
    if auctions and leftover > 0:
        bid_budget = min(int(leftover * 0.50), int(cash * 0.14))
        candidates = []
        for prov, au in auctions.items():
            if not isinstance(au, dict):
                continue
            floor = max(0, _i(au.get('floor_fen'), 0))
            dep = max(0, _i(au.get('deposit_fen'), 0))
            idx = max(1, _i(au.get('last_event_index'), 100))
            # need some chain presence to use the zone
            chain_listed = 0
            chain_signed = 0
            chain_pending = 0
            for ok, oo in outlets.items():
                if _prov(ok) == prov and _outlet_kind(ok) == 'chain' and isinstance(oo, dict):
                    chain_listed += _i(oo.get('listed'), 0)
                    chain_signed += _i(oo.get('signed'), 0)
                    chain_pending += _i(oo.get('pending_listing'), 0)
            if chain_listed <= 0 and chain_pending <= 0:
                continue
            latent = _prov_latent_units(obs, prov)
            margin = max(1000.0, _unit_margin(obs, prov))
            # expected incremental margin over the 8 service weeks
            inc_units = latent * 8.0 * (0.07 + 0.09 * min(idx, 180) / 100.0)
            value = inc_units * margin
            if value < floor * 1.15:
                continue
            # modest overbid above floor, strictly value-capped
            bump = max(1, int(floor * (0.04 + 0.05 * min(idx, 160) / 100.0)))
            desired = floor + bump
            max_bid = min(int(value * 0.35), floor + int(max(0.0, value - floor) * 0.22))
            bid = max(floor, min(desired, max_bid))
            if bid + dep <= 0:
                continue
            priority = value / max(1.0, float(bid + dep))
            candidates.append((priority, prov, bid, dep, value))
        candidates.sort(key=lambda x: x[0], reverse=True)
        spent_bid = 0
        for prio, prov, bid, dep, value in candidates:
            need = bid + dep
            if spent_bid + need > bid_budget:
                continue
            premium_plan[prov] = int(bid)
            spent_bid += need
    for prov, bid in premium_plan.items():
        action['premium_bids'][prov] = int(bid)

    # ----- commit capped outlet operations -----
    final_outlets = {}
    for key, pl in outlet_plan.items():
        o = outlets.get(key) or {}
        sign = max(0, _i(pl.get('sign'), 0))
        list_n = max(0, _i(pl.get('list'), 0))
        withdraw = max(0, _i(pl.get('withdraw'), 0))
        signed = max(0, _i(o.get('signed'), 0))
        listed = max(0, _i(o.get('listed'), 0))
        pending_list = max(0, _i(o.get('pending_listing'), 0))
        remaining = max(0, _i(o.get('remaining_candidates'), 0))
        withdraw = min(withdraw, listed)
        sign = min(sign, remaining)
        list_cap = max(0, signed - listed + withdraw - pending_list)
        list_n = min(list_n, list_cap)
        rec = {}
        if sign > 0:
            rec['sign'] = int(sign)
        if list_n > 0:
            rec['list'] = int(list_n)
        if withdraw > 0:
            rec['withdraw'] = int(withdraw)
        if rec:
            final_outlets[key] = rec
    action['outlets'] = final_outlets
    for k in list(action.keys()):
        if action[k] == {} or action[k] is None:
            del action[k]
    # restore empty dicts during validation/serialisation
    action.setdefault('buy', {})
    action.setdefault('outlets', {})
    action.setdefault('media', {})
    action.setdefault('dealer_limits', {})
    action.setdefault('credit_units', {})
    action.setdefault('premium_bids', {})
    action.setdefault('promotion', {})
    # ----- final hard validation and cash reconciliation -----
    # 1) outlet caps (recheck after any edits)
    validated_outlets = {}
    for key, rec in (action.get('outlets') or {}).items():
        o = outlets.get(key)
        if not isinstance(o, dict) or not isinstance(rec, dict):
            continue
        signed = max(0, _i(o.get('signed'), 0))
        listed = max(0, _i(o.get('listed'), 0))
        pending_list = max(0, _i(o.get('pending_listing'), 0))
        remaining = max(0, _i(o.get('remaining_candidates'), 0))
        wd = min(max(0, _i(rec.get('withdraw'), 0)), listed)
        sg = min(max(0, _i(rec.get('sign'), 0)), remaining)
        li = max(0, _i(rec.get('list'), 0))
        li = min(li, max(0, signed - listed + wd - pending_list))
        v = {}
        if sg: v['sign'] = int(sg)
        if li: v['list'] = int(li)
        if wd: v['withdraw'] = int(wd)
        if v: validated_outlets[key] = v
    action['outlets'] = validated_outlets

    # 2) media and buy caps
    media2 = {}
    for mk, c in (action.get('media') or {}).items():
        m = media.get(mk)
        if not isinstance(m, dict):
            continue
        mx = max(0, _i(m.get('max_contacts'), 0))
        cc = min(max(0, _i(c, 0)), mx)
        if cc > 0:
            media2[mk] = int(cc)
    action['media'] = media2

    buy2 = {}
    for k, u in (action.get('buy') or {}).items():
        st = stocks.get(k)
        if not isinstance(st, dict):
            continue
        mx = max(0, _i(st.get('max_buy_units'), 0))
        uu = min(max(0, _i(u, 0)), mx)
        if uu > 0:
            buy2[k] = int(uu)
    action['buy'] = buy2

    credit2 = {}
    for p, u in (action.get('credit_units') or {}).items():
        co = credit_offers.get(p)
        if not isinstance(co, dict):
            continue
        uu = min(max(0, _i(u, 0)), max(0, _i(co.get('max_units'), 0)))
        if uu > 0:
            credit2[p] = int(uu)
    action['credit_units'] = credit2

    dl2 = {}
    for p, u in (action.get('dealer_limits') or {}).items():
        do = dealer_offers.get(p)
        if not isinstance(do, dict):
            dl2[p] = 0
            continue
        uu = min(max(0, _i(u, 0)), max(0, _i(do.get('max_units'), 0)))
        dl2[p] = int(uu)
    # Never let omission mean 'accept all cash dealer demand' when a limit was intended.
    for dp in (dealer_requests or {}):
        if _i(dealer_requests.get(dp), 0) > 0 and dp not in dl2:
            dl2[dp] = 0
    action['dealer_limits'] = dl2

    bid2 = {}
    for p, b in (action.get('premium_bids') or {}).items():
        au = auctions.get(p)
        if not isinstance(au, dict):
            continue
        fl = max(0, _i(au.get('floor_fen'), 0))
        bb = max(0, _i(b, 0))
        if bb >= fl:
            bid2[p] = int(bb)
    action['premium_bids'] = bid2

    if week >= weeks:
        action['promotion'] = {}
    else:
        promo2 = {}
        pmin = max(0, _i(promo_terms.get('min_price_fen'), 0))
        pmax = max(pmin, _i(promo_terms.get('max_price_fen'), 29900))
        for p, price in (action.get('promotion') or {}).items():
            if p not in (obs.get('provinces') or {}):
                continue
            pp = max(pmin, min(pmax, _i(price, 0)))
            if pp > 0:
                promo2[p] = int(pp)
        action['promotion'] = promo2

    # 3) cash reconciliation
    disp = 0
    listing = 0
    for key, o in outlets.items():
        if not isinstance(o, dict):
            continue
        listed_now = max(0, _i(o.get('listed'), 0))
        rec = action['outlets'].get(key) or {}
        wd = max(0, _i(rec.get('withdraw'), 0))
        kept = max(0, listed_now - wd)
        disp += kept * max(0, _i(o.get('display_fee_fen'), 0))
        listing += max(0, _i(rec.get('list'), 0)) * max(0, _i(o.get('listing_fee_fen'), 0))
    mandatory = disp + listing

    def _sum_buy():
        return sum(u * max(1, _i((stocks.get(k) or {}).get('unit_price_fen'), 15400))
                   for k, u in action['buy'].items())

    def _sum_media():
        return sum(c * max(0, _i((media.get(k) or {}).get('price_fen'), 0))
                   for k, c in action['media'].items())

    def _sum_bid():
        s = 0
        for p, b in action['premium_bids'].items():
            au = auctions.get(p) or {}
            s += b + max(0, _i(au.get('deposit_fen'), 0))
        return s

    # If even mandatory display exceeds cash, withdraw extra stores.
    if mandatory > cash and disp > 0:
        need = mandatory - cash
        order = sorted([k for k, o in outlets.items() if isinstance(o, dict)],
                       key=lambda k: _i((outlets.get(k) or {}).get('display_fee_fen'), 0), reverse=True)
        for key in order:
            if need <= 0:
                break
            o = outlets.get(key) or {}
            fee = max(0, _i(o.get('display_fee_fen'), 0))
            if fee <= 0:
                continue
            rec = action['outlets'].get(key) or {}
            listed_now = max(0, _i(o.get('listed'), 0))
            cur_wd = max(0, _i(rec.get('withdraw'), 0))
            kept = max(0, listed_now - cur_wd)
            extra = min(kept, int(math.ceil(need / float(fee))))
            if extra > 0:
                rec['withdraw'] = cur_wd + extra
                action['outlets'][key] = rec
                need -= extra * fee
        # recompute
        disp = 0
        for key, o in outlets.items():
            if not isinstance(o, dict):
                continue
            rec = action['outlets'].get(key) or {}
            kept = max(0, _i(o.get('listed'), 0) - _i(rec.get('withdraw'), 0))
            disp += kept * max(0, _i(o.get('display_fee_fen'), 0))
        mandatory = disp + listing

    # If listing fees alone overrun opening cash, scale listing back (all list actions kept legal).
    if mandatory > cash and listing > 0:
        allow = max(0, cash - disp)
        order2 = list(action['outlets'].keys())
        order2.sort(key=lambda kk: _i((outlets.get(kk) or {}).get('listing_fee_fen'), 0))
        remaining_allow = allow
        for kk in order2:
            rec = action['outlets'].get(kk) or {}
            li = max(0, _i(rec.get('list'), 0))
            if li <= 0:
                continue
            fee = max(0, _i((outlets.get(kk) or {}).get('listing_fee_fen'), 0))
            if fee <= 0:
                continue
            can = int(remaining_allow // fee)
            if can < li:
                if can > 0:
                    rec['list'] = can
                else:
                    rec.pop('list', None)
                action['outlets'][kk] = rec
            remaining_allow -= max(0, _i(rec.get('list'), 0)) * fee
            if remaining_allow < 0:
                rec.pop('list', None)
                action['outlets'][kk] = rec
                remaining_allow = 0
        listing = 0
        for kk, rec in action['outlets'].items():
            listing += max(0, _i(rec.get('list'), 0)) * max(0, _i((outlets.get(kk) or {}).get('listing_fee_fen'), 0))
        mandatory = disp + listing

    rem = max(0, cash - mandatory)
    # cut premium first if needed, then media, then buy
    if _sum_bid() > rem:
        action['premium_bids'] = {}
    rem = max(0, cash - mandatory - _sum_bid())
    ms = _sum_media()
    if ms > rem and ms > 0:
        scale = rem / float(ms)
        newm = {}
        for mk, c in action['media'].items():
            cc = int(math.floor(c * scale))
            if cc > 0:
                newm[mk] = min(cc, max(0, _i((media.get(mk) or {}).get('max_contacts'), cc)))
        action['media'] = newm
    rem = max(0, cash - mandatory - _sum_bid() - _sum_media())
    bs = _sum_buy()
    if bs > rem and bs > 0:
        scale = rem / float(bs)
        newb = {}
        for k, u in action['buy'].items():
            uu = int(math.floor(u * scale))
            if uu > 0:
                uu = min(uu, max(0, _i((stocks.get(k) or {}).get('max_buy_units'), uu)))
                newb[k] = uu
        action['buy'] = newb

    # 4) remember opening state for next week's diagnostics
    _STATE['prev_free'] = {}
    _STATE['prev_listed'] = {}
    for k, st in stocks.items():
        if isinstance(st, dict):
            _STATE['prev_free'][k] = max(0, _i(st.get('free_units'), 0))
    for k, o in outlets.items():
        if isinstance(o, dict):
            _STATE['prev_listed'][k] = max(0, _i(o.get('listed'), 0))
    _STATE['last_week'] = week

    # 5) omit empty keys for a clean action
    clean = {}
    for k in ('buy', 'outlets', 'media', 'dealer_limits', 'credit_units', 'premium_bids', 'promotion'):
        v = action.get(k)
        if isinstance(v, dict):
            vv = {}
            for kk, val in v.items():
                if isinstance(val, dict):
                    val = {a: _i(b, 0) for a, b in val.items() if _i(b, 0) > 0}
                else:
                    val = _i(val, 0)
                if isinstance(val, dict):
                    if val: vv[kk] = val
                elif k == 'dealer_limits':
                    vv[kk] = int(val)
                elif val > 0:
                    vv[kk] = int(val)
            if vv:
                clean[k] = vv
    return clean


# ---- final safety wrapper: never let unexpected data invalidate a market ----
_orig_decide = decide

def decide(observation):
    try:
        act = _orig_decide(observation)
        return act if isinstance(act, dict) else {}
    except Exception:
        return {}
