"""南窗循环扇全国扩销策略（标准库实现）。

设计原则：
- 用市场调查、旺季展望、宏观指数和上周回单自适应估计需求；
- 采购、上架、媒体、专区投标全部按现金约束顺序分配；
- 直营优先，经销商只卖直营预计需求之外的库存；
- 门店上架按回收期决策，签约免费故尽早签完候选网点；
- 价格保持正毛利，并根据竞争价、库存和销售反馈调整。
"""

import math

REGULAR_PRICE = 29900
COST = 15400

_STATE = {
    "prev_week": None,
    "momentum": {},
    "prev_expected": {},
    "prev_free": {},
    "last_prov_sales": {},
    "last_promo": {},
    "media_delivery": {},
    "premium_wins": 0,
    "premium_losses": 0,
}

# 每次 decide 时填充的只读上下文，避免重复解析。
_CTX = {}


def _i(x, default=0):
    try:
        return int(x)
    except Exception:
        return default


def _f(x, default=0.0):
    try:
        return float(x)
    except Exception:
        return default


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _split_key(k):
    if '/' in str(k):
        a, b = str(k).split('/', 1)
        return a, b
    return str(k), ''


def _pop_of(obs, prov):
    v = _i((obs.get('provinces') or {}).get(prov), 0)
    if 0 < v < 1000000:
        v *= 10000
    return v


def _pool_of_stock(stock_key):
    _, b = _split_key(stock_key)
    return b


def _pool_of_channel(channel_name, stock_hint=''):
    if stock_hint:
        _, p = _split_key(stock_hint)
        if p:
            return p
    ch = str(channel_name)
    if '县域' in ch:
        return '县域'
    if '连锁' in ch or '到家' in ch or '专区' in ch:
        return '连锁'
    return '电商'


def _research(obs):
    out = {}
    mr = obs.get('market_research')
    if not isinstance(mr, dict):
        return out
    for prov, bp in (mr.get('by_province') or {}).items():
        if not isinstance(bp, dict):
            continue
        ba = bp.get('brand_awareness') or {}
        sn = _i(ba.get('sample_n'))
        rn = _i(ba.get('recognized_n'))
        aware = (rn / float(sn)) if sn > 0 else 0.12
        total_s = 0
        total_q = 0
        visits = {}
        for layer in (bp.get('layers') or {}).values():
            if not isinstance(layer, dict):
                continue
            total_s += _i(layer.get('sample_size'))
            total_q += _i(layer.get('quiet_premium_chosen'))
            for ch, n in (layer.get('channel_visits') or {}).items():
                visits[ch] = visits.get(ch, 0) + _i(n)
        quiet = (total_q / float(total_s)) if total_s > 0 else 0.5
        out[prov] = {
            'awareness': _clamp(aware, 0.02, 0.9),
            'quiet': _clamp(quiet, 0.05, 0.95),
            'visits': visits,
        }
    return out


def _pool_shares(research_prov):
    groups = {'电商': 0, '连锁': 0, '县域': 0, '经销': 0, '未访问': 0}
    for ch, n in (research_prov.get('visits') or {}).items():
        chs = str(ch)
        if chs == '未访问':
            groups['未访问'] += _i(n)
        elif '县域' in chs:
            groups['县域'] += _i(n)
        elif '经销' in chs:
            groups['经销'] += _i(n)
        elif '连锁' in chs or '到家' in chs or '专区' in chs:
            groups['连锁'] += _i(n)
        else:
            groups['电商'] += _i(n)
    total = groups['电商'] + groups['连锁'] + groups['县域'] + groups['经销']
    if total <= 0:
        return {'电商': 1.0, '连锁': 0.8, '县域': 0.6, '经销': 0.75}
    factors = {}
    for k in ('电商', '连锁', '县域', '经销'):
        share = groups[k] / float(total)
        factors[k] = _clamp(0.45 + 1.5 * share, 0.35, 1.8)
    return factors


def _macro_factor(obs):
    inds = obs.get('macro_indicators') or []
    if not inds:
        return 1.0
    item = inds[-1]
    if not isinstance(item, dict):
        return 1.0
    val = _f(item.get('value'), 100.0)
    if val <= 3.0:
        return _clamp(val, 0.7, 1.3)
    return _clamp(val / 100.0, 0.7, 1.3)


def _max_fee(obs, prov, pool=None):
    mx = 0
    for rk, ri in (obs.get('retail_terms') or {}).items():
        if not isinstance(ri, dict):
            continue
        p, _ = _split_key(rk)
        if p != prov:
            continue
        if pool is not None:
            rp = _pool_of_channel(ri.get('stock', ''), ri.get('stock', ''))
            if rp != pool:
                continue
        mx = max(mx, _i(ri.get('fee_fen'), 0))
    return mx


def _capacity(obs, prov, pool):
    cap = None
    for rk, ri in (obs.get('retail_terms') or {}).items():
        if not isinstance(ri, dict):
            continue
        p, _ = _split_key(rk)
        if p != prov:
            continue
        rp = _pool_of_channel(rk, ri.get('stock', ''))
        if rp == pool:
            wl = _i(ri.get('weekly_limit'), 0)
            cap = wl if cap is None else cap + wl
    if pool in ('连锁', '县域'):
        oi = (obs.get('outlets') or {}).get(prov + '/' + pool)
        if isinstance(oi, dict):
            listed = max(_i(oi.get('listed')), _i(oi.get('stocked')))
            upo = max(1, _i(oi.get('units_per_outlet'), 1))
            ocap = listed * upo
            cap = ocap if cap is None else min(cap, ocap)
        else:
            cap = 0
    if cap is None:
        pop = _pop_of(obs, prov)
        cap = max(100.0, pop * 0.00005)
    return max(0.0, float(cap))


def _latent_demand(obs, prov, pool, price=None):
    pop = _pop_of(obs, prov)
    if pop <= 0:
        return 0.0
    if price is None:
        price = _CTX.get('prices', {}).get(prov, REGULAR_PRICE)
    price = max(1, _i(price, REGULAR_PRICE))
    base = pop * 0.000020
    r = _CTX.get('research', {}).get(prov, {})
    aware = _f(r.get('awareness'), 0.12)
    quiet = _f(r.get('quiet'), 0.5)
    warm = _f((obs.get('warm_outlook') or {}).get(prov), 0.5)
    macro = _f(_CTX.get('macro'), 1.0)
    momentum = _f(_STATE['momentum'].get(prov), 1.0)
    aware_factor = _clamp(0.25 + 0.75 * aware, 0.25, 0.95)
    seasonal = _clamp(0.55 + 0.90 * warm, 0.45, 1.5)
    price_factor = _clamp((REGULAR_PRICE / float(price)) ** 1.25, 0.55, 1.8)
    comp = _f(_CTX.get('comp_remote', {}).get(prov), REGULAR_PRICE)
    if comp < price:
        price_factor *= _clamp((comp / float(price)) ** 2, 0.55, 1.0)
    appeal = _clamp(0.85 + 0.35 * quiet, 0.8, 1.2)
    pool_factor = _f(_CTX.get('shares', {}).get(prov, {}).get(pool),
                     {'电商': 1.0, '连锁': 0.8, '县域': 0.6}.get(pool, 1.0))
    return max(0.0, base * aware_factor * seasonal * price_factor * macro * momentum * appeal * pool_factor)


def _demand(obs, prov, pool, price=None):
    latent = _latent_demand(obs, prov, pool, price)
    return min(latent, _capacity(obs, prov, pool))


def _dealer_potential(obs, prov):
    req = _i((obs.get('dealer_requests') or {}).get(prov), 0)
    if req <= 0:
        return 0
    cash = (obs.get('dealer_offers') or {}).get(prov) or {}
    credit = (obs.get('credit_offers') or {}).get(prov) or {}
    cp = _i(cash.get('unit_price_fen'), 0)
    cm = _i(cash.get('max_units'), 0)
    crp = _i(credit.get('unit_price_fen'), 0)
    crm = _i(credit.get('max_units'), 0)
    due = _i(credit.get('due_week'), 0)
    total = 0
    if cp >= COST + 1500:
        total += max(0, cm)
    if crp >= COST + 2500 and 0 < due <= 61:
        total += max(0, crm)
    return min(req, total)


def _dealer_target(obs, prov):
    direct = _demand(obs, prov, '电商')
    pot = _dealer_potential(obs, prov)
    if pot <= 0:
        return 0.0
    return min(float(pot), max(300.0, direct * 2.0)) * 0.8


def _target_units(obs, prov, pool, lead):
    week = _i(obs.get('week'), 1)
    lead = max(1, _i(lead, 1))
    if week + lead > 50:
        return 0
    warm = _f((obs.get('warm_outlook') or {}).get(prov), 0.5)
    cover = lead + 2.0 + (1.0 if warm >= 0.6 else 0.0)
    cover = min(cover, 6.0)
    if week >= 45:
        cover = min(cover, max(1.0, (53 - week) / 4.0))
    if pool == '电商':
        direct = _demand(obs, prov, '电商')
        target = direct * cover + _dealer_target(obs, prov)
    else:
        oi = (obs.get('outlets') or {}).get(prov + '/' + pool)
        if not isinstance(oi, dict):
            return 0
        listed = _i(oi.get('listed'))
        pending = _i(oi.get('pending_listing'))
        signed = _i(oi.get('signed'))
        if listed <= 0 and pending <= 0 and signed <= 0:
            return 0
        latent = _latent_demand(obs, prov, pool)
        target = latent * cover
        if listed <= 0 and pending <= 0:
            target *= 0.5
    return int(max(0.0, target))


def _decide_buy(obs, action, budget):
    week = _i(obs.get('week'), 1)
    stocks = obs.get('stocks') or {}
    cands = []
    for sk, si in stocks.items():
        if not isinstance(si, dict):
            continue
        prov, pool = _split_key(sk)
        if not prov or not pool:
            continue
        free = _i(si.get('free_units'))
        transit = _i(si.get('in_transit_units'))
        max_buy = _i(si.get('max_buy_units'))
        price = _i(si.get('unit_price_fen'), COST)
        lead = max(1, _i(si.get('lead_weeks'), 1))
        if max_buy <= 0 or price <= 0 or price > 22000:
            continue
        target = _target_units(obs, prov, pool, lead)
        need = max(0, target - free - transit)
        if need <= 0:
            continue
        if pool == '电商':
            dem = _demand(obs, prov, '电商') + _dealer_target(obs, prov)
        else:
            dem = _latent_demand(obs, prov, pool)
        warm = _f((obs.get('warm_outlook') or {}).get(prov), 0.5)
        mom = _f(_STATE['momentum'].get(prov), 1.0)
        priority = dem * (1.0 + warm) * mom
        if pool == '电商':
            priority *= 1.25
        else:
            priority *= 0.8
        cands.append((priority, need, prov, pool, price, max_buy, lead))
    cands.sort(reverse=True, key=lambda x: x[0])
    remaining = max(0, _i(budget))
    for _, need, prov, pool, price, max_buy, lead in cands:
        if remaining < price:
            break
        affordable = remaining // price
        buy = min(need, max_buy, affordable)
        if buy < 5:
            continue
        action.setdefault('buy', {})[prov + '/' + pool] = int(buy)
        remaining -= int(buy) * price


def _decide_outlets(obs, action, listing_budget):
    week = _i(obs.get('week'), 1)
    outlets = obs.get('outlets') or {}
    # 签约不收费，尽早把候选网点全部签下，之后按回收期决定是否上架。
    if week <= 40:
        for ok, oi in outlets.items():
            if not isinstance(oi, dict):
                continue
            rem = _i(oi.get('remaining_candidates'))
            if rem > 0:
                action.setdefault('outlets', {}).setdefault(ok, {})['sign'] = int(rem)
    # 上架按边际门店回收期决策。
    cands = []
    for ok, oi in outlets.items():
        if not isinstance(oi, dict):
            continue
        prov, pool = _split_key(ok)
        if pool not in ('连锁', '县域'):
            continue
        signed = _i(oi.get('signed'))
        listed = _i(oi.get('listed'))
        pending_listing = _i(oi.get('pending_listing'))
        can_list = max(0, signed - listed - pending_listing)
        if can_list <= 0:
            continue
        listing_lag = max(1, _i(oi.get('listing_lag'), 1))
        if week + listing_lag > 50:
            continue
        price = _CTX.get('prices', {}).get(prov, REGULAR_PRICE)
        fee = _max_fee(obs, prov, pool)
        margin = price - fee - COST
        if margin <= 0:
            continue
        latent = _latent_demand(obs, prov, pool, price)
        if latent <= 0:
            continue
        display = _i(oi.get('display_fee_fen'))
        listing_fee = _i(oi.get('listing_fee_fen'))
        horizon = max(1, 50 - (week + listing_lag))
        required_net = listing_fee / float(horizon) + display
        if required_net <= 0:
            max_stores = listed + pending_listing + can_list
        else:
            max_stores = int(latent * margin / required_net)
        effective = listed + pending_listing
        additional = max(0, max_stores - effective)
        to_list = min(can_list, additional)
        if to_list <= 0:
            continue
        warm = _f((obs.get('warm_outlook') or {}).get(prov), 0.5)
        mom = _f(_STATE['momentum'].get(prov), 1.0)
        priority = (latent * margin / max(float(effective + 1), 1.0)) * (1.0 + warm) * mom / max(float(listing_fee), 1.0)
        cands.append((priority, ok, to_list, listing_fee))
    cands.sort(reverse=True, key=lambda x: x[0])
    remaining = max(0, _i(listing_budget))
    for _, ok, to_list, fee in cands:
        if fee <= 0:
            n = to_list
        else:
            affordable = remaining // fee
            n = min(to_list, affordable)
        if n <= 0:
            continue
        action.setdefault('outlets', {}).setdefault(ok, {})['list'] = int(n)
        remaining -= int(n) * fee


def _decide_dealer(obs, action):
    week = _i(obs.get('week'), 1)
    stocks = obs.get('stocks') or {}
    dealer_requests = obs.get('dealer_requests') or {}
    dealer_offers = obs.get('dealer_offers') or {}
    credit_offers = obs.get('credit_offers') or {}
    macro = _f(_CTX.get('macro'), 1.0)
    provs = set(dealer_requests.keys()) | set(dealer_offers.keys()) | set(credit_offers.keys())
    for prov in provs:
        req = _i(dealer_requests.get(prov), 0)
        if req <= 0:
            continue
        cash = dealer_offers.get(prov) or {}
        credit = credit_offers.get(prov) or {}
        cash_price = _i(cash.get('unit_price_fen'), 0)
        cash_max = min(req, max(0, _i(cash.get('max_units'), 0)))
        credit_price = _i(credit.get('unit_price_fen'), 0)
        credit_max = min(req, max(0, _i(credit.get('max_units'), 0)))
        due = _i(credit.get('due_week'), week + 4)
        ecom_free = _i((stocks.get(prov + '/电商') or {}).get('free_units'), 0)
        direct_demand = _demand(obs, prov, '电商')
        direct_reserve = min(ecom_free, int(direct_demand))
        available = max(0, ecom_free - direct_reserve)
        if available <= 0:
            action.setdefault('dealer_limits', {})[prov] = 0
            continue
        cash_ok = cash_price >= COST + 1500 and cash_max > 0
        credit_ok = credit_price >= COST + 2500 and credit_max > 0 and 0 < due <= 61
        risk = 1.0
        if due > 56:
            risk *= 0.6
        if macro < 0.9:
            risk *= 0.7
        if macro < 0.8:
            risk *= 0.5
        if _STATE['momentum'].get(prov, 1.0) < 0.8:
            risk *= 0.7
        cash_margin = (cash_price - COST) if cash_ok else -1.0
        credit_margin = ((credit_price - COST) * risk) if credit_ok else -1.0
        credit_alloc = 0
        cash_alloc = 0
        if cash_ok and credit_ok:
            if credit_margin > cash_margin:
                credit_alloc = min(credit_max, available)
                cash_alloc = min(cash_max, req - credit_alloc, available - credit_alloc)
            else:
                cash_alloc = min(cash_max, available)
                credit_alloc = min(credit_max, req - cash_alloc, available - cash_alloc)
        elif cash_ok:
            cash_alloc = min(cash_max, available)
        elif credit_ok:
            credit_alloc = min(credit_max, available)
        if credit_alloc > 0:
            action.setdefault('credit_units', {})[prov] = int(credit_alloc)
        # 对每省都显式给出上限，避免默认接受超出直营预留的现款需求。
        action.setdefault('dealer_limits', {})[prov] = int(max(0, cash_alloc))


def _provider_effectiveness(provider):
    p = str(provider)
    if '搜索' in p:
        return 1.0
    if '直播' in p:
        return 0.9
    if '信息流' in p:
        return 0.85
    if '测评' in p:
        return 0.8
    if '图文' in p:
        return 0.7
    if '频道' in p:
        return 0.65
    if '体验' in p:
        return 0.6
    if '卖场' in p:
        return 0.4
    if '通勤' in p:
        return 0.35
    return 0.55


def _media_target(obs, cash_cap):
    rem_budget = _i(obs.get('media_budget_fen'), 0)
    if rem_budget <= 0 or cash_cap <= 0:
        return 0
    week = _i(obs.get('week'), 1)
    if week >= 50:
        return 0
    rem_weeks = max(1, 54 - week)
    pops = obs.get('provinces') or {}
    total_pop = sum(_pop_of(obs, p) for p in pops)
    if total_pop <= 0:
        avg_warm = 0.5
    else:
        avg_warm = sum(_f((obs.get('warm_outlook') or {}).get(p), 0.5) * _i(v) for p, v in pops.items()) / float(total_pop)
    season = 0.45 + 1.1 * avg_warm
    if week >= 49:
        season *= 0.5
    macro = _f(_CTX.get('macro'), 1.0)
    if macro < 0.9:
        season *= 0.75
    target = rem_budget / float(rem_weeks) * season
    target = min(target, cash_cap * 0.35)
    return int(max(0.0, target))


def _decide_media(obs, action, target_spend, cash_cap, budget_remaining):
    spend_cap = max(0, min(_i(target_spend), _i(cash_cap), _i(budget_remaining)))
    if spend_cap <= 0:
        return
    media = obs.get('media') or {}
    pops = obs.get('provinces') or {}
    macro = _f(_CTX.get('macro'), 1.0)
    scored = []
    for mk, mi in media.items():
        if not isinstance(mi, dict):
            continue
        prov, _ = _split_key(mk)
        price = _i(mi.get('price_fen'), 0)
        maxc = _i(mi.get('max_contacts'), 0)
        if price <= 0 or maxc <= 0:
            continue
        eff = _provider_effectiveness(mi.get('provider', ''))
        pop = _pop_of(obs, prov)
        pop_factor = _clamp((pop / 50000000.0) ** 0.5, 0.5, 2.0) if pop > 0 else 0.8
        warm = _f((obs.get('warm_outlook') or {}).get(prov), 0.5)
        warm_factor = 0.4 + 1.2 * warm
        r = _CTX.get('research', {}).get(prov, {})
        aware = _f(r.get('awareness'), 0.12)
        quiet = _f(r.get('quiet'), 0.5)
        aware_factor = _clamp(1.4 - 0.8 * aware, 0.6, 1.4)
        appeal = 0.9 + 0.2 * quiet
        mom = _f(_STATE['momentum'].get(prov), 1.0)
        # 有库存/上架门店的省份优先；否则只做品牌储备。
        has_stock = False
        for pool in ('电商', '连锁', '县域'):
            if _i((obs.get('stocks') or {}).get(prov + '/' + pool, {}).get('free_units'), 0) > 0:
                has_stock = True
                break
        if has_stock:
            stock_factor = 1.0
        elif _i((obs.get('outlets') or {}).get(prov + '/连锁', {}).get('signed'), 0) > 0:
            stock_factor = 0.8
        else:
            stock_factor = 0.55
        ratio = _clamp(_f(_STATE['media_delivery'].get(mk), 1.0), 0.3, 1.2)
        score = eff * pop_factor * warm_factor * aware_factor * appeal * macro * mom * stock_factor * ratio / float(price)
        scored.append((score, mk, price, maxc))
    scored.sort(reverse=True, key=lambda x: x[0])
    spent = 0
    for score, mk, price, maxc in scored:
        if spent >= spend_cap:
            break
        if score < 0.0000005:
            continue
        n = min(maxc, (spend_cap - spent) // price)
        if n <= 0:
            continue
        action.setdefault('media', {})[mk] = int(n)
        spent += int(n) * price


def _has_active_award(obs, prov, opens_week):
    for aw in (obs.get('premium_awards') or []):
        if not isinstance(aw, dict):
            continue
        if aw.get('province') != prov:
            continue
        winner = str(aw.get('winner', ''))
        if '南窗' not in winner:
            continue
        last = _i(aw.get('last_week'), 0)
        if last >= opens_week - 1:
            return True
    return False


def _decide_premium(obs, action, cash_cap):
    auctions = obs.get('premium_auctions') or {}
    if not auctions or cash_cap <= 0:
        return
    week = _i(obs.get('week'), 1)
    macro = _f(_CTX.get('macro'), 1.0)
    cands = []
    for prov, au in auctions.items():
        if not isinstance(au, dict):
            continue
        floor = _i(au.get('floor_fen'), 0)
        dep = _i(au.get('deposit_fen'), 0)
        idx = _i(au.get('last_event_index'), 100)
        opens = _i(au.get('opens_week'), 0)
        last = _i(au.get('last_week'), 0)
        if floor <= 0 or dep < 0 or opens <= 0 or opens > 50 or last < week:
            continue
        if idx < 70:
            continue
        if _has_active_award(obs, prov, opens):
            continue
        oi = (obs.get('outlets') or {}).get(prov + '/连锁') or {}
        future_stores = max(_i(oi.get('listed')), _i(oi.get('signed')), _i(oi.get('pending_sign')) // 2, 1)
        upo = max(1, _i(oi.get('units_per_outlet'), 1))
        chain_cap = future_stores * upo
        chain_demand = min(_latent_demand(obs, prov, '连锁'), float(chain_cap))
        if chain_demand <= 0:
            continue
        price = _CTX.get('prices', {}).get(prov, REGULAR_PRICE)
        fee = _max_fee(obs, prov, '连锁')
        margin = max(8000.0, float(price - fee - COST))
        event = _clamp(idx / 100.0, 0.7, 2.5)
        value = chain_demand * margin * 8.0 * event * macro * _f(_STATE['momentum'].get(prov), 1.0)
        max_bid_value = int(value * 0.45)
        max_bid = min(int(floor * 1.6), max_bid_value, int(cash_cap) - dep)
        if max_bid < floor:
            continue
        heat = _clamp((idx - 80) / 120.0, 0.0, 1.0)
        bid = floor + max(1, int(floor * (0.015 + 0.08 * heat)))
        if bid > max_bid:
            bid = max_bid
        if bid < floor:
            continue
        total = bid + dep
        if total > cash_cap:
            continue
        priority = value / float(max(total, 1)) * _clamp(idx / 100.0, 0.7, 2.5)
        cands.append((priority, prov, bid, total))
    cands.sort(reverse=True, key=lambda x: x[0])
    remaining = max(0, _i(cash_cap))
    for _, prov, bid, total in cands:
        if total > remaining:
            continue
        action.setdefault('premium_bids', {})[prov] = int(bid)
        remaining -= total


def _decide_promotion(obs, action):
    week = _i(obs.get('week'), 1)
    if week >= 53:
        return
    terms = obs.get('promotion_terms') or {}
    eff_week = _i(terms.get('effective_week'), week + 1)
    last_week = _i(terms.get('last_week'), 53)
    if eff_week > 53 or last_week < week + 1:
        return
    min_p = _i(terms.get('min_price_fen'), 0)
    max_p = _i(terms.get('max_price_fen'), 9007199254740991)
    for prov in sorted((obs.get('provinces') or {}).keys()):
        max_fee = _max_fee(obs, prov, None)
        floor = max(min_p, COST + max_fee + 1000)
        cur = _i(_STATE.get('last_promo', {}).get(prov), 0)
        if cur <= 0:
            cur = _i(_CTX.get('prices', {}).get(prov), REGULAR_PRICE)
        if cur <= 0:
            cur = REGULAR_PRICE
        target = cur
        if target < floor or target > max_p:
            target = max(floor, min(REGULAR_PRICE, max_p))
        comp = _f(_CTX.get('comp_remote', {}).get(prov), REGULAR_PRICE)
        if comp < target:
            cand = int(comp) - 100
            if cand >= floor:
                target = cand
        r = _CTX.get('research', {}).get(prov, {})
        aware = _f(r.get('awareness'), 0.12)
        quiet = _f(r.get('quiet'), 0.5)
        warm = _f((obs.get('warm_outlook') or {}).get(prov), 0.5)
        mom = _f(_STATE['momentum'].get(prov), 1.0)
        last_sales = _i(_STATE.get('last_prov_sales', {}).get(prov), 0)
        last_stock = _i(_STATE.get('prev_free', {}).get(prov), 0)
        if warm >= 0.55 and aware < 0.25:
            target = min(target, max(floor, 28900))
        if last_stock > 0 and last_sales == 0 and week >= 2:
            target = max(floor, target - 1000)
        if last_stock > 0 and last_sales >= 0.75 * last_stock and mom > 1.05:
            target = min(max_p, target + 1000)
        if quiet >= 0.65 and warm >= 0.7 and aware >= 0.35 and comp >= REGULAR_PRICE:
            target = max(target, 30900)
        if target > REGULAR_PRICE and warm < 0.5:
            target = REGULAR_PRICE
        target = int(round(target / 100.0) * 100)
        target = int(_clamp(target, floor, max_p))
        if target != REGULAR_PRICE:
            action.setdefault('promotion', {})[prov] = target
            _STATE.setdefault('last_promo', {})[prov] = target
        else:
            _STATE.setdefault('last_promo', {})[prov] = REGULAR_PRICE


def _update_from_receipt(obs):
    lr = obs.get('last_receipt')
    if not isinstance(lr, dict):
        return
    curw = _i(obs.get('week'), 1)
    rw = _i(lr.get('week'), -1)
    if rw != curw - 1 or rw <= 0:
        return
    sold = lr.get('sold_units') or {}
    prov_sales = {}
    for k, v in sold.items():
        prov, _ = _split_key(k)
        prov_sales[prov] = prov_sales.get(prov, 0) + _i(v)
    _STATE['last_prov_sales'] = prov_sales
    for prov in set(_STATE.get('prev_expected', {}).keys()) | set(prov_sales.keys()):
        exp = _f(_STATE.get('prev_expected', {}).get(prov), 0.0)
        act = _f(prov_sales.get(prov), 0.0)
        old = _f(_STATE['momentum'].get(prov), 1.0)
        if exp > 0:
            ratio = act / exp
            if exp < 10 and act == 0:
                ratio = 0.85
            ratio = _clamp(ratio, 0.5, 2.0)
            if act > 0 and _i(_STATE.get('prev_free', {}).get(prov), 0) <= max(1, int(exp * 0.15)):
                ratio = min(2.0, ratio * 1.15)
            new = 0.6 * old + 0.4 * ratio
        elif act > 0:
            new = min(2.0, old * 1.2 + 0.2)
        else:
            new = old
        _STATE['momentum'][prov] = _clamp(new, 0.6, 2.0)
    req = lr.get('media_requested') or {}
    con = lr.get('media_contacts') or {}
    for mk, n in req.items():
        if _i(n) > 0:
            ratio = _i(con.get(mk), 0) / float(_i(n))
            old = _f(_STATE['media_delivery'].get(mk), 1.0)
            _STATE['media_delivery'][mk] = _clamp(0.5 * old + 0.5 * ratio, 0.2, 1.2)
    pb = lr.get('premium_bids') or {}
    for _, b in pb.items():
        if isinstance(b, dict):
            if b.get('won'):
                _STATE['premium_wins'] += 1
            else:
                _STATE['premium_losses'] += 1


def _prepare_context(obs):
    _CTX.clear()
    _CTX['research'] = _research(obs)
    _CTX['macro'] = _macro_factor(obs)
    shares = {}
    for prov in (obs.get('provinces') or {}).keys():
        shares[prov] = _pool_shares(_CTX['research'].get(prov, {}))
    _CTX['shares'] = shares
    prices = {}
    comp_remote = {}
    pc = obs.get('public_competitor_prices') or {}
    nan = pc.get('南窗') or {}
    far = pc.get('远岚') or {}
    for prov in (obs.get('provinces') or {}).keys():
        p = _i(nan.get(prov), 0)
        if p <= 0:
            p = _i(_STATE.get('last_promo', {}).get(prov), REGULAR_PRICE)
        if p <= 0:
            p = REGULAR_PRICE
        prices[prov] = p
        cp = _i(far.get(prov), 0)
        comp_remote[prov] = cp if cp > 0 else REGULAR_PRICE
    _CTX['prices'] = prices
    _CTX['comp_remote'] = comp_remote


def _committed_cash(action, obs):
    total = 0
    for sk, n in (action.get('buy') or {}).items():
        si = (obs.get('stocks') or {}).get(sk) or {}
        total += _i(n) * _i(si.get('unit_price_fen'), COST)
    for ok, ov in (action.get('outlets') or {}).items():
        oi = (obs.get('outlets') or {}).get(ok) or {}
        total += _i(ov.get('list')) * _i(oi.get('listing_fee_fen'), 0)
    for mk, n in (action.get('media') or {}).items():
        mi = (obs.get('media') or {}).get(mk) or {}
        total += _i(n) * _i(mi.get('price_fen'), 0)
    for prov, bid in (action.get('premium_bids') or {}).items():
        au = (obs.get('premium_auctions') or {}).get(prov) or {}
        total += _i(bid) + _i(au.get('deposit_fen'), 0)
    return total


def _display_fees(obs):
    total = 0
    for _, oi in (obs.get('outlets') or {}).items():
        if isinstance(oi, dict):
            total += _i(oi.get('listed')) * _i(oi.get('display_fee_fen'))
    return total


def _clean(obj):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            v = _clean(v)
            if isinstance(v, dict) and not v:
                continue
            if isinstance(v, int) and v == 0 and k not in ('dealer_limits',):
                continue
            out[k] = v
        return out
    return obj


def decide(observation):
    obs = observation if isinstance(observation, dict) else {}
    week = _i(obs.get('week'), 1)
    cash = _i(obs.get('cash_fen'), 0)
    action = {}

    _prepare_context(obs)
    _update_from_receipt(obs)

    # 记录本周开盘的库存和预计直销量，供下周回单反馈使用。
    expected = {}
    free_by_prov = {}
    for prov in (obs.get('provinces') or {}).keys():
        total = 0
        free_sum = 0
        for pool in ('电商', '连锁', '县域'):
            free = _i((obs.get('stocks') or {}).get(prov + '/' + pool, {}).get('free_units'), 0)
            free_sum += free
            if free > 0:
                total += min(free, _demand(obs, prov, pool))
        expected[prov] = total
        free_by_prov[prov] = free_sum

    # 现金分配：先留出陈列费和少量安全垫，再按采购、上架、媒体、专区顺序分配。
    display = _display_fees(obs)
    reserve = display + int(max(0.0, cash * 0.05))
    cash_avail = max(0, cash - reserve)

    buy_budget = int(cash_avail * 0.60)
    _decide_buy(obs, action, buy_budget)
    buy_spent = 0
    for sk, n in (action.get('buy') or {}).items():
        si = (obs.get('stocks') or {}).get(sk) or {}
        buy_spent += _i(n) * _i(si.get('unit_price_fen'), COST)
    cash_after_buy = max(0, cash_avail - buy_spent)

    listing_budget = int(cash_after_buy * 0.60)
    _decide_outlets(obs, action, listing_budget)
    listing_spent = 0
    for ok, ov in (action.get('outlets') or {}).items():
        oi = (obs.get('outlets') or {}).get(ok) or {}
        listing_spent += _i(ov.get('list')) * _i(oi.get('listing_fee_fen'), 0)
    cash_after_listing = max(0, cash_after_buy - listing_spent)

    _decide_dealer(obs, action)

    media_target = _media_target(obs, cash_after_listing)
    media_budget_remaining = _i(obs.get('media_budget_fen'), 0)
    media_cash_cap = int(cash_after_listing * 0.35)
    _decide_media(obs, action, media_target, media_cash_cap, media_budget_remaining)
    media_spent = 0
    for mk, n in (action.get('media') or {}).items():
        mi = (obs.get('media') or {}).get(mk) or {}
        media_spent += _i(n) * _i(mi.get('price_fen'), 0)
    cash_after_media = max(0, cash_after_listing - media_spent)

    premium_cash_cap = int(cash_after_media * 0.20)
    _decide_premium(obs, action, premium_cash_cap)

    _decide_promotion(obs, action)

    # 保险：如仍超出现金约束，按媒体、采购、上架顺序削减。
    # 正常情况下上述顺序已保证不超。
    if _committed_cash(action, obs) + display > cash:
        for mk in list((action.get('media') or {}).keys()):
            del action['media'][mk]
        if _committed_cash(action, obs) + display > cash:
            for sk in list((action.get('buy') or {}).keys()):
                del action['buy'][sk]
        if _committed_cash(action, obs) + display > cash:
            for ok in list((action.get('outlets') or {}).keys()):
                action['outlets'][ok].pop('list', None)
                if not action['outlets'][ok]:
                    del action['outlets'][ok]

    _STATE['prev_week'] = week
    _STATE['prev_expected'] = expected
    _STATE['prev_free'] = free_by_prov
    return _clean(action)


if __name__ == '__main__':
    import json
    print(json.dumps(decide({'week': 1, 'cash_fen': 3000000000, 'weeks': 53, 'provinces': {}, 'stocks': {}, 'outlets': {}}), ensure_ascii=False))
