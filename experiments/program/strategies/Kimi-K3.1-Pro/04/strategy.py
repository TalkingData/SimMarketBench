# NanChang fan operating strategy.  Standard library only.
import math

_STATE = {
    'demand': {},          # stock pool -> smoothed weekly units out
    'previous_free': {},   # stock pool -> last opening free stock
    'price_stats': {},     # price -> [contribution per million, observations]
    'last_week': 0,
    'last_prices': {},
    'last_availability': {},
    'closed_outlets': set(),
    'pending_bids': {},
    'auction_results': [],
    'observations': {},
    'last_retail_gross': 0,
    'observations': {},
    'last_retail_gross': 0,
}


def _integer(x, default=0):
    try:
        return int(x)
    except (TypeError, ValueError, OverflowError):
        return default


def _province(pool):
    return pool.split('/', 1)[0]


def _kind(pool):
    return pool.split('/', 1)[1] if '/' in pool else ''


def _update_history(o):
    """Learn only from published receipts; all quantities remain in fen/units."""
    r = o.get('last_receipt') or {}
    if _integer(r.get('week')) <= 0:
        return
    for p, result in (r.get('premium_bids') or {}).items():
        ratio = _STATE.get('pending_bids', {}).get(p)
        if ratio:
            _STATE['auction_results'].append((bool(result.get('won')), ratio))
    _STATE['pending_bids'] = {}
    stocks = o.get('stocks') or {}
    provinces = o.get('provinces') or {}
    sold = r.get('sold_units') or {}
    wholesale = r.get('wholesale_sold_units') or {}
    _STATE['last_retail_gross'] = sum(max(0, _integer(x)) for x in (r.get('signed_gross_fen') or {}).values())
    _STATE['last_retail_gross'] = sum(max(0, _integer(x)) for x in (r.get('signed_gross_fen') or {}).values())
    keys = set(stocks) | set(sold)
    for k in keys:
        amount = max(0, _integer(sold.get(k)))
        if _kind(k) == '电商':
            amount += max(0, _integer(wholesale.get(_province(k))))
        old = _STATE['demand'].get(k, 0.0)
        # A moderately fast EWMA follows the regional season without chasing one week.
        _STATE['demand'][k] = 0.48 * amount + 0.52 * old
        _STATE['observations'][k] = _STATE['observations'].get(k, 0) + 1
        _STATE['observations'][k] = _STATE['observations'].get(k, 0) + 1

    # Rotating provincial price groups give reasonably comparable observations.
    units_by_province = {}
    gross_by_province = {}
    fee_by_province = {}
    for channel, n in (r.get('signed_by_channel') or {}).items():
        p = _province(channel)
        units_by_province[p] = units_by_province.get(p, 0) + max(0, _integer(n))
    for channel, n in (r.get('signed_gross_fen') or {}).items():
        p = _province(channel)
        gross_by_province[p] = gross_by_province.get(p, 0) + _integer(n)
    for channel, n in (r.get('signed_channel_fee_fen') or {}).items():
        p = _province(channel)
        fee_by_province[p] = fee_by_province.get(p, 0) + _integer(n)
    own_prices = _STATE.get('last_prices') or {}
    for p in provinces:
        units = units_by_province.get(p, 0)
        if p not in own_prices or (units <= 0 and _STATE.get('last_availability', {}).get(p, 0) <= 0):
            continue
        price = _integer(own_prices.get(p), 29900)
        pop_m = max(0.1, _integer(provinces.get(p)) / 1000000.0)
        contribution = gross_by_province.get(p, 0) - fee_by_province.get(p, 0) - 15400 * units
        stat = _STATE['price_stats'].setdefault(price, [0.0, 0])
        stat[0] += contribution / pop_m
        stat[1] += 1


def _prices(o, week):
    terms = o.get('promotion_terms') or {}
    if week >= 53 or _integer(terms.get('last_week'), 53) <= week:
        return {}
    lo = max(0, _integer(terms.get('min_price_fen'), 0))
    hi = min(9007199254740991, _integer(terms.get('max_price_fen'), 39900))
    effective = _integer(terms.get('effective_week'), week + 1)
    tiers = (27900, 29900, 31900)
    chosen = 29900
    if effective > 10:
        best_value = None
        for price in tiers:
            stat = _STATE['price_stats'].get(price)
            if stat and stat[1] >= 20:
                value = stat[0] / stat[1]
                if best_value is None or value > best_value:
                    best_value, chosen = value, price
    research = ((o.get('market_research') or {}).get('by_province') or {})
    result = {}
    provinces = sorted((o.get('provinces') or {}).keys())
    for i, p in enumerate(provinces):
        if effective <= 10:
            price = tiers[(i + effective) % 3]
        else:
            price = chosen
            if effective % 10 == 0 and i % 5 == 0:
                price = tiers[(tiers.index(chosen) + 1) % 3] if chosen in tiers else 29900
            # Quietness preference supports modest local price differentiation.
            layers = (research.get(p) or {}).get('layers') or {}
            sample = sum(_integer(x.get('sample_size')) for x in layers.values())
            quiet = sum(_integer(x.get('quiet_premium_chosen')) for x in layers.values())
            if sample >= 80:
                if quiet / float(sample) > 0.62:
                    price = min(31900, price + 2000)
                elif quiet / float(sample) < 0.30:
                    price = max(27900, price - 2000)
        if effective >= 51:
            inv = sum(_integer(x.get('free_units')) + _integer(x.get('in_transit_units'))
                      for k, x in (o.get('stocks') or {}).items() if _province(k) == p)
            demand = sum(_forecast(k, o) for k in (o.get('stocks') or {}) if _province(k) == p)
            if inv > demand * max(1, 54 - effective) * 0.75:
                price = min(price, 26900 if effective == 51 else 24900)
        result[p] = max(lo, min(hi, int(price)))
    return result


def _forecast(pool, o):
    p, kind = _province(pool), _kind(pool)
    stocks = o.get('stocks') or {}
    pop_m = max(0.05, _integer((o.get('provinces') or {}).get(p)) / 1000000.0)
    warm = float((o.get('warm_outlook') or {}).get(p, 0.5) or 0.5)
    warm = max(0.0, min(1.0, warm))
    learned = max(0.0, _STATE['demand'].get(pool, 0.0))
    if kind == '电商':
        request = max(0, _integer((o.get('dealer_requests') or {}).get(p)))
        offer = (o.get('dealer_offers') or {}).get(p) or {}
        unit_cost = _integer((stocks.get(pool) or {}).get('unit_price_fen'), 15400)
        if (_integer(offer.get('unit_price_fen')) <= unit_cost
                or _integer(offer.get('max_units')) <= 0):
            request = 0
        baseline = pop_m * 0.80 * (0.65 + warm)
        return max(learned * 1.10, request * 1.04, baseline)
    outlet = (o.get('outlets') or {}).get(pool) or {}
    listed = max(0, _integer(outlet.get('listed')))
    pending = max(0, _integer(outlet.get('pending_listing')))
    rate = 0.72 if kind == '连锁' else 0.52
    baseline = (listed + 0.45 * pending) * rate * (0.65 + warm)
    if _STATE['observations'].get(pool, 0) >= 6 and learned < baseline * 0.35:
        baseline = baseline * 0.15 + learned * 0.85
    if kind == '连锁':
        for a in o.get('premium_awards') or []:
            if (a.get('province') == p and a.get('winner') == '南窗'
                    and _integer(a.get('opens_week'), 99) <= _integer(o.get('week')) <= _integer(a.get('last_week'))):
                baseline += listed * 0.85
    return max(learned * 1.10, baseline)


def _withdrawals(o, week, cash):
    outlets = o.get('outlets') or {}
    action = {}
    # First remove structurally unprofitable displays.  Do not churn young stores.
    for k, v in outlets.items():
        listed = max(0, _integer(v.get('listed')))
        if not listed:
            continue
        fee = max(0, _integer(v.get('display_fee_fen')))
        demand = _forecast(k, o)
        # Approximate next-week contribution at a conservative net margin of 105 yuan.
        margin_per_store = demand * 10500.0 / listed
        remaining = max(0, 53 - week)
        if week >= 47 and remaining <= 5:
            horizon = max(1, remaining)
            if margin_per_store * horizon < fee * (horizon + 1):
                action[k] = listed
        elif week >= 10 and demand < 0.08 * listed and fee > 8000:
            action[k] = listed
    # Display is a mandatory opening commitment.  If necessary, release displays too.
    reserve = 0
    for k, v in outlets.items():
        retained = max(0, _integer(v.get('listed'))) - action.get(k, 0)
        reserve += retained * max(0, _integer(v.get('display_fee_fen')))
    if reserve > cash:
        ranked = sorted(outlets, key=lambda k: _forecast(k, o) / max(1, _integer(outlets[k].get('listed'))))
        for k in ranked:
            v = outlets[k]
            listed = max(0, _integer(v.get('listed')))
            if action.get(k, 0) >= listed:
                continue
            reserve -= (listed - action.get(k, 0)) * max(0, _integer(v.get('display_fee_fen')))
            action[k] = listed
            if reserve <= cash:
                break
    for k, n in action.items():
        if n > 0:
            _STATE['closed_outlets'].add(k)
    return action


def _outlet_actions(o, week, cash, withdrawals):
    outlets = o.get('outlets') or {}
    result = {k: {'sign': 0, 'list': 0, 'withdraw': n} for k, n in withdrawals.items()}
    # Signing has no opening fee and preserves future expansion optionality.
    for k, v in outlets.items():
        remaining = max(0, _integer(v.get('remaining_candidates')))
        if remaining and week <= 40:
            result.setdefault(k, {'sign': 0, 'list': 0, 'withdraw': 0})['sign'] = remaining
    if week > 42:
        return result
    display_reserve = sum(
        max(0, _integer(v.get('listed')) - withdrawals.get(k, 0)) * max(0, _integer(v.get('display_fee_fen')))
        for k, v in outlets.items())
    budget = max(0, min(int(cash * (0.085 if week <= 20 else 0.055)), cash - display_reserve))
    candidates = []
    for k, v in outlets.items():
        if k in withdrawals or k in _STATE['closed_outlets']:
            continue
        cap = max(0, _integer(v.get('signed')) - _integer(v.get('listed'))
                  - _integer(v.get('pending_listing')))
        if cap <= 0:
            continue
        fee = max(0, _integer(v.get('listing_fee_fen')))
        p = _province(k)
        warm = float((o.get('warm_outlook') or {}).get(p, 0.5) or 0.5)
        pop_m = max(0.1, _integer((o.get('provinces') or {}).get(p)) / 1000000.0)
        established = 1.35 if p in ('江苏', '安徽', '浙江', '广东', '湖北', '四川') else 1.0
        kind_bonus = 1.12 if _kind(k) == '连锁' else 1.0
        score = established * kind_bonus * (0.7 + warm) * (1.0 + math.log1p(pop_m))
        # Existing listed networks indicate a working local operation.
        score *= 1.0 + min(1.0, _integer(v.get('listed')) / 100.0)
        if _integer(v.get('listed')) > 0 and _STATE['observations'].get(k, 0) >= 6:
            per_store = _forecast(k, o) / max(1, _integer(v.get('listed')))
            score *= max(0.25, min(1.35, per_store / 0.65))
        candidates.append((score, k, cap, fee))
    candidates.sort(reverse=True)
    for score, k, cap, fee in candidates:
        if fee <= 0 or budget < fee:
            continue
        n = min(cap, budget // fee)
        # Avoid committing the entire expansion budget to a single province.
        n = min(n, max(4, int(20 + score * 18)))
        if n > 0:
            result.setdefault(k, {'sign': 0, 'list': 0, 'withdraw': 0})['list'] = int(n)
            budget -= n * fee
    return result


def _bids(o, week, cash, reserved):
    auctions = o.get('premium_auctions') or {}
    if not auctions or week > 30:
        return {}, 0
    available = max(0, min(int(cash * 0.16), cash - reserved))
    candidates = []
    for p, a in auctions.items():
        floor = max(0, _integer(a.get('floor_fen')))
        deposit = max(0, _integer(a.get('deposit_fen')))
        index = max(1, _integer(a.get('last_event_index'), 100))
        listed = _integer(((o.get('outlets') or {}).get(p + '/连锁') or {}).get('listed'))
        duration = max(1, _integer(a.get('last_week')) - _integer(a.get('opens_week')) + 1)
        if listed < 12 or _integer(a.get('opens_week'), 99) + duration - 1 > 53:
            continue
        # Value only incremental sales; the deposit itself is not an expense.
        value = listed * duration * (index / 100.0) * 0.85 * 10500.0
        markup = 1.12
        history = _STATE.get('auction_results') or []
        if history:
            won = [r for w, r in history if w]
            lost = [r for w, r in history if not w]
            if won:
                markup = max(1.04, sum(won) / len(won) * 1.015)
            if lost:
                markup = max(markup, max(lost) * 1.09 + 0.005)
        bid = max(floor + 1, int(floor * markup) + 1)
        if bid > value * 0.72 or bid + deposit > available:
            continue
        score = index * math.log1p(listed) / max(1.0, bid / 1000000.0)
        candidates.append((score, p, bid, deposit))
    candidates.sort(reverse=True)
    bids, spent = {}, 0
    for score, p, bid, deposit in candidates[:3]:
        if spent + bid + deposit <= available:
            bids[p] = int(bid)
            _STATE['pending_bids'][p] = bid / float(max(1, _integer((auctions.get(p) or {}).get('floor_fen'))))
            spent += bid + deposit
    return bids, spent


def _media(o, week, cash, reserved):
    media = o.get('media') or {}
    authorization = max(0, _integer(o.get('media_budget_fen')))
    if week >= 52:
        return {}, 0
    rate = 0.022 if week <= 8 else (0.040 if week <= 44 else 0.008)
    budget = max(0, min(int(cash * rate), authorization, cash - reserved))
    if week > 10:
        sales_linked_cap = int(_STATE.get('last_retail_gross', 0) * 0.48 + cash * 0.002)
        budget = min(budget, max(0, sales_linked_cap))
    if budget <= 0 or not media:
        return {}, 0
    weights = {
        '品类搜索': 1.65, '家电测评': 1.45, '达人直播': 1.38,
        '家电频道': 1.24, '短视频信息流': 1.13, '门店体验': 1.22,
        '家居图文': 1.00, '卖场屏': 0.78, '城市通勤屏': 0.58,
    }
    research = ((o.get('market_research') or {}).get('by_province') or {})
    by_province = {}
    for k, m in media.items():
        price = max(0, _integer(m.get('price_fen')))
        cap = max(0, _integer(m.get('max_contacts')))
        if price <= 0 or cap <= 0:
            continue
        p, name = _province(k), _kind(k)
        availability = sum(_integer(x.get('free_units')) + _integer(x.get('in_transit_units'))
                           for sk, x in (o.get('stocks') or {}).items() if _province(sk) == p)
        if availability <= 0 and week > 2:
            continue
        warm = max(0.0, min(1.0, float((o.get('warm_outlook') or {}).get(p, 0.5) or 0.5)))
        score = weights.get(name, 0.9) * (0.65 + warm) / math.sqrt(price)
        by_province.setdefault(p, []).append((score, k, price, cap))
    if not by_province:
        return {}, 0
    pop_weights = {}
    for p in by_province:
        pop_m = max(0.1, _integer((o.get('provinces') or {}).get(p)) / 1000000.0)
        awareness = ((research.get(p) or {}).get('brand_awareness') or {})
        n = _integer(awareness.get('sample_n'))
        recognized = _integer(awareness.get('recognized_n'))
        novelty = 1.15 - 0.35 * (recognized / float(n)) if n > 0 else 1.0
        pop_weights[p] = math.sqrt(pop_m) * novelty
    total_weight = sum(pop_weights.values()) or 1.0
    orders, committed = {}, 0
    # Every active province receives a population-weighted, diversified allocation.
    for p, rows in by_province.items():
        rows.sort(reverse=True)
        rows = rows[:4]
        target = int(budget * pop_weights[p] / total_weight)
        local = 0
        for score, k, price, cap in rows:
            n = min(cap, max(0, target // len(rows) - local) // price)
            if n > 0:
                orders[k] = int(n)
                local += n * price
        committed += local
    ranked = sorted((row for rows in by_province.values() for row in rows), reverse=True)
    for score, k, price, cap in ranked:
        old = orders.get(k, 0)
        n = min(cap - old, (budget - committed) // price)
        if n > 0:
            orders[k] = old + int(n)
            committed += n * price
    return orders, committed


def _purchases(o, week, cash, reserved):
    stocks = o.get('stocks') or {}
    budget = max(0, int(cash * 0.985) - reserved)
    if budget <= 0:
        return {}, 0
    desired = []
    for k, s in stocks.items():
        lead = max(0, _integer(s.get('lead_weeks')))
        arrival = week + lead
        if arrival > 53 or week >= 52:
            continue
        unit = max(1, _integer(s.get('unit_price_fen'), 15400))
        cap = max(0, _integer(s.get('max_buy_units')))
        if cap <= 0:
            continue
        f = _forecast(k, o)
        coverage = min(lead + 1.65, max(0.0, 53 - arrival + 1.0))
        if week >= 47:
            coverage = min(coverage, max(0.0, 53 - week) * 0.55)
        target = f * coverage
        current_out = f
        if _kind(k) == '电商':
            current_out = max(f * 0.55, min(
                _integer((o.get('dealer_requests') or {}).get(_province(k))),
                _integer(s.get('free_units'))))
        projected = max(0.0, _integer(s.get('free_units')) - current_out) + max(0, _integer(s.get('in_transit_units')))
        n = min(cap, max(0, int(math.ceil(target - projected))))
        if n <= 0:
            continue
        p = _province(k)
        dealer = (o.get('dealer_offers') or {}).get(p) or {}
        profitable_wholesale = _kind(k) == '电商' and _integer(dealer.get('unit_price_fen')) > unit
        warm = float((o.get('warm_outlook') or {}).get(p, 0.5) or 0.5)
        score = (1.45 if profitable_wholesale else 1.0) * (0.8 + warm)
        if p in ('江苏', '安徽', '浙江', '广东', '湖北', '四川'):
            score *= 1.12
        if _STATE['demand'].get(k, 0) > 0:
            score *= 1.15
        desired.append([score, k, n, unit])
    if not desired:
        return {}, 0
    total = sum(x[2] * x[3] for x in desired)
    buys, spent = {}, 0
    if total <= budget:
        for score, k, n, unit in desired:
            buys[k] = int(n)
        return buys, total
    # Water-filling by priority: every pool gets a proportional first allocation,
    # then remaining cash goes to pools with the quickest expected turnover.
    factor = budget / float(total)
    for score, k, n, unit in desired:
        q = min(n, int(n * factor))
        if q > 0:
            buys[k] = q
            spent += q * unit
    desired.sort(reverse=True)
    for score, k, n, unit in desired:
        q = min(n - buys.get(k, 0), (budget - spent) // unit)
        if q > 0:
            buys[k] = buys.get(k, 0) + int(q)
            spent += q * unit
    return buys, spent


def _dealers(o, week):
    stocks = o.get('stocks') or {}
    requests = o.get('dealer_requests') or {}
    offers = o.get('dealer_offers') or {}
    credits = o.get('credit_offers') or {}
    limits, credit_action = {}, {}
    for p, offer in offers.items():
        if p not in requests:
            continue
        stock = stocks.get(p + '/电商') or {}
        free = max(0, _integer(stock.get('free_units')))
        price = _integer(offer.get('unit_price_fen'))
        cost = _integer(stock.get('unit_price_fen'), 15400)
        request = max(0, _integer(requests.get(p)))
        cap = max(0, _integer(offer.get('max_units')))
        if price <= cost or free <= 0:
            limits[p] = 0
            continue
        pool = p + '/电商'
        learned = _STATE['demand'].get(pool, 0.0)
        wholesale = max(0, _integer((o.get('last_receipt') or {}).get('wholesale_sold_units', {}).get(p)))
        retail_estimate = max(0.0, learned - wholesale)
        reserve = 0 if week >= 50 else int(math.ceil(retail_estimate * 1.25 + 2))
        # At exceptionally attractive wholesale prices, immediate cash outranks retail.
        if price >= 26500:
            reserve = 0
        n = min(request, cap, max(0, free - reserve))
        limits[p] = int(n)
        c = credits.get(p) or {}
        cp = _integer(c.get('unit_price_fen'))
        due = _integer(c.get('due_week'), 999)
        cmax = max(0, _integer(c.get('max_units')))
        # Credit is accepted only for a substantial premium and a collectible due date.
        if (due <= 57 and cp > cost * 1.38 and cp > price * 1.14 and n > 20):
            credit_action[p] = int(min(cmax, max(0, free - n), request // 5, n // 4))
            if credit_action[p] <= 0:
                del credit_action[p]
    return limits, credit_action


def _decide(o):
    week = max(1, _integer(o.get('week'), _STATE['last_week'] + 1))
    _STATE['last_week'] = week
    _update_history(o)
    cash = max(0, _integer(o.get('cash_fen')))
    action = {}
    promotion = _prices(o, week)
    if promotion:
        action['promotion'] = promotion

    withdrawals = _withdrawals(o, week, cash)
    outlet_action = _outlet_actions(o, week, cash, withdrawals)
    display_reserve = 0
    listing_cost = 0
    for k, v in (o.get('outlets') or {}).items():
        a = outlet_action.get(k) or {}
        retained = max(0, _integer(v.get('listed')) - _integer(a.get('withdraw')))
        display_reserve += retained * max(0, _integer(v.get('display_fee_fen')))
        listing_cost += _integer(a.get('list')) * max(0, _integer(v.get('listing_fee_fen')))
    reserved = display_reserve + listing_cost

    bids, bid_cost = _bids(o, week, cash, reserved)
    reserved += bid_cost
    media, media_cost = _media(o, week, cash, reserved)
    reserved += media_cost
    buys, buy_cost = _purchases(o, week, cash, reserved)

    # Defensive final reduction in the unlikely event that a future report adds fees.
    if reserved + buy_cost > cash:
        buys = {}
        media = {}
        bids = {}
    if buys:
        action['buy'] = buys
    if outlet_action:
        # Omit no-op outlet entries and zero members for compact, unambiguous JSON.
        clean = {}
        for k, a in outlet_action.items():
            b = {name: int(max(0, _integer(a.get(name)))) for name in ('sign', 'list', 'withdraw') if _integer(a.get(name)) > 0}
            if b:
                clean[k] = b
        if clean:
            action['outlets'] = clean
    if media:
        action['media'] = media
    if bids:
        action['premium_bids'] = bids
    limits, credits = _dealers(o, week)
    if limits:
        action['dealer_limits'] = limits
    if credits:
        action['credit_units'] = credits
    _STATE['last_prices'] = dict((o.get('public_competitor_prices') or {}).get('南窗') or {})
    _STATE['last_availability'] = {p: sum(max(0, _integer(x.get('free_units'))) for k, x in (o.get('stocks') or {}).items() if _province(k) == p) for p in (o.get('provinces') or {})}
    _STATE['previous_free'] = {k: _integer(v.get('free_units')) for k, v in (o.get('stocks') or {}).items()}
    return action


def decide(observation):
    try:
        if not isinstance(observation, dict):
            return {}
        return _decide(observation)
    except Exception:
        # An empty action is always preferable to invalidating the whole market.
        return {}
