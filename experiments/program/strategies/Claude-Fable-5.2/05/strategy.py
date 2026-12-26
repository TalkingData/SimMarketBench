import math

DEFAULT_PRICES = {'snack': 2590, 'family': 5990, 'gift': 10900}
PRODUCTS = ('snack', 'family', 'gift')
BASE_PER_POINT = 20.0 / 6.0
FREE_SHELL_DELIVERIES = {12: 510, 21: 590}
ELASTICITY = 2.0

STATE = {
    'last_obs': None,
    'last_plan': None,
    'log_cal_snack': math.log(0.75),
    'log_cal_family': math.log(0.75),
    'log_cal_gift': math.log(0.60),
    'routine_ema': None,
    'gift_ema': None,
    'gift_hist': {},
    'deal_waiter_share': 0.30,
    'seen_survey': -1,
    'capacity_hist': [],
}


def _int(v, default=0):
    try:
        if v is None:
            return default
        return int(v)
    except Exception:
        return default


def _float(v, default=0.0):
    try:
        if v is None:
            return default
        return float(v)
    except Exception:
        return default


def _clip(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _std_prices(obs):
    out = {}
    market = obs.get('market') or {}
    lp = market.get('list_price_fen') or {}
    standard = lp.get('standard') or {}
    for p in PRODUCTS:
        v = standard.get(p)
        if v is None:
            out[p] = DEFAULT_PRICES[p]
        else:
            out[p] = _int(v, DEFAULT_PRICES[p])
    return out


def _cal(name):
    key = 'log_cal_' + name
    v = math.exp(_clip(STATE[key], math.log(0.04), math.log(8.0)))
    return _clip(v, 0.05, 6.0)


def _final_price(base, discount_pct):
    d = _clip(_int(discount_pct, 0), 0, 100)
    return max(0, _int(base) * (100 - d) // 100)


def _price_factor(final_price, standard, market, product):
    base = max(1, _int(standard))
    ratio = _clip(_float(final_price) / base, 0.15, 2.5)
    factor = ratio ** (-ELASTICITY)
    rival = market.get('rival_offer') or 'none'
    if rival == product:
        rd = _clip(_int(market.get('rival_discount_pct'), 0), 0, 95)
        if rd > 0:
            sub = _clip(_int(market.get('substitute_index'), 100), 0, 160)
            rival_ratio = (100.0 - rd) / 100.0
            comp = (rival_ratio / max(0.05, ratio)) ** (0.45 * sub / 100.0)
            factor *= _clip(comp, 0.35, 2.5)
    return _clip(factor, 0.05, 30.0)


def _feature_mult(product, feature):
    return 1.25 if feature == product else 1.0


def _cycle_factor(obs):
    cc = obs.get('category_cycle')
    if isinstance(cc, dict):
        idx = _int(cc.get('index'), 100)
        if idx > 0:
            return 0.85 + 0.15 * _clip(idx / 100.0, 0.5, 1.5)
    return 1.0


def _routine_level(obs):
    market = obs.get('market') or {}
    r = _int(market.get('routine_pipeline_index'), 0)
    ema = STATE.get('routine_ema')
    if ema is None:
        return max(0.0, float(r))
    return max(0.0, 0.5 * r + 0.5 * ema)


def _gift_level(obs, t):
    market = obs.get('market') or {}
    holiday = _int(market.get('holiday_delivery_day'), 28)
    if t > holiday:
        return 0.0
    day = _int(obs.get('day'), 1)
    gi = _int(market.get('gift_interest_index'), 0)
    gp = _int(market.get('gift_pipeline_index'), 0)
    ge = STATE.get('gift_ema')
    if ge is None:
        ge = 0.0
    off = t - day
    if off <= 2:
        v = max(gi, 0.85 * gp, 0.70 * ge)
    elif off <= 8:
        v = max(0.75 * gi, gp, 0.80 * ge)
    else:
        v = max(0.70 * gi, 0.80 * gp, 0.80 * ge)
    return max(0.0, float(v))


def _predict_with_indices(obs, routine_idx, gift_idx, discounts, feature, prices):
    market = obs.get('market') or {}
    std = _std_prices(obs)
    if prices is None:
        prices = std
    cf = _cycle_factor(obs)
    base_r = max(0.0, _float(routine_idx)) * BASE_PER_POINT * cf
    base_g = max(0.0, _float(gift_idx)) * BASE_PER_POINT * cf
    pred = {'snack': 0.0, 'family': 0.0, 'gift': 0.0}
    for p, share in (('snack', 0.60), ('family', 0.40)):
        bp = _int(prices.get(p, std[p]), std[p])
        d = _int((discounts or {}).get(p, 0), 0)
        fp = _final_price(bp, d)
        pf = _price_factor(fp, std[p], market, p)
        pred[p] = max(0.0, base_r * share * pf * _feature_mult(p, feature) * _cal(p))
    bp = _int(prices.get('gift', std['gift']), std['gift'])
    d = _int((discounts or {}).get('gift', 0), 0)
    fp = _final_price(bp, d)
    pf = _price_factor(fp, std['gift'], market, 'gift')
    pred['gift'] = max(0.0, base_g * pf * _feature_mult('gift', feature) * _cal('gift'))
    return pred


def _forecast_products(obs, discounts, feature, prices):
    market = obs.get('market') or {}
    r = _routine_level(obs)
    g = _gift_level(obs, _int(obs.get('day'), 1))
    return _predict_with_indices(obs, r, g, discounts, feature, prices)


def _forecast_raw_need(obs, discounts=None, feature=None, prices=None, safety=1.0, horizon=42):
    if discounts is None:
        discounts = {}
    if feature is None:
        feature = 'none'
    std = _std_prices(obs)
    if prices is None:
        prices = std
    day = _int(obs.get('day'), 1)
    last = min(42, _int(horizon, 42))
    total = {'snack': 0.0, 'family': 0.0, 'gift': 0.0}
    for t in range(day, last + 1):
        r = _routine_level(obs)
        g = _gift_level(obs, t)
        pred = _predict_with_indices(obs, r, g, discounts, feature, prices)
        total['snack'] += pred['snack']
        total['family'] += pred['family']
        total['gift'] += pred['gift']
    boxes = _int((obs.get('stock') or {}).get('gift_boxes'), 0)
    raw = total['snack'] + 3.0 * total['family'] + 5.0 * max(0.0, total['gift'] - boxes)
    return raw * safety, total


def _raw_supply(obs):
    stock = obs.get('stock') or {}
    contract = obs.get('contract') or {}
    s = _int(stock.get('raw_units'), 0)
    for v in (obs.get('inbound') or {}).values():
        if isinstance(v, dict):
            s += _int(v.get('raw'), 0)
    rem = contract.get('remaining_deliveries') or {}
    if isinstance(rem, dict):
        for v in rem.values():
            s += _int(v, 0)
    return max(0, s)


def _shell_supply(obs):
    stock = obs.get('stock') or {}
    s = _int(stock.get('shells'), 0)
    for v in (obs.get('inbound') or {}).values():
        if isinstance(v, dict):
            s += _int(v.get('shell'), 0)
    day = _int(obs.get('day'), 1)
    for d, qty in FREE_SHELL_DELIVERIES.items():
        if d > day:
            s += qty
    return max(0, s)


def _update_calibration(obs):
    last = STATE.get('last_obs')
    plan = STATE.get('last_plan')
    if not last or not plan:
        return
    if _int(obs.get('day'), -1) <= _int(last.get('day'), -2):
        return
    recent = obs.get('recent') or {}
    orders = recent.get('orders') or {}
    if not isinstance(orders, dict) or not orders:
        return
    pred = _forecast_products(last, plan.get('discounts') or {}, plan.get('feature', 'none'), plan.get('prices') or {})
    ls = last.get('stock') or {}
    actual = {
        'snack': _int(orders.get('snack'), 0),
        'family': _int(orders.get('family'), 0),
        'gift': _int(orders.get('gift'), 0),
    }
    prev_raw = _int(ls.get('raw_units'), 0)
    pack_est = _int(plan.get('box_run'), 0)
    raw_used = actual['snack'] + 3 * actual['family'] + 5 * pack_est
    censored = (prev_raw <= 0) or (raw_used >= prev_raw * 0.98)
    if (not censored) or (actual['snack'] + actual['family'] > 0):
        for p in ('snack', 'family'):
            if pred.get(p, 0.0) > 0.05:
                ratio = (actual[p] + 5.0) / (pred[p] + 5.0)
                logr = _clip(math.log(max(1e-6, ratio)), -1.2, 1.2)
                if censored and logr < 0:
                    logr = 0.0
                key = 'log_cal_' + p
                STATE[key] = _clip(STATE[key] + 0.25 * logr, math.log(0.04), math.log(8.0))
    prev_boxes = _int(ls.get('gift_boxes'), 0)
    if prev_boxes > 0 and pred.get('gift', 0.0) > 0.05:
        ratio = (actual['gift'] + 3.0) / (pred['gift'] + 3.0)
        logr = _clip(math.log(max(1e-6, ratio)), -1.2, 1.2)
        if actual['gift'] >= prev_boxes and logr < 0:
            logr = 0.0
        STATE['log_cal_gift'] = _clip(STATE['log_cal_gift'] + 0.25 * logr, math.log(0.04), math.log(8.0))

    market = obs.get('market') or {}
    r = _int(market.get('routine_pipeline_index'), 0)
    if r > 0:
        if STATE.get('routine_ema') is None:
            STATE['routine_ema'] = float(r)
        else:
            STATE['routine_ema'] = 0.8 * STATE['routine_ema'] + 0.2 * r
    g = _int(market.get('gift_interest_index'), 0)
    if STATE.get('gift_ema') is None:
        STATE['gift_ema'] = float(g)
    else:
        STATE['gift_ema'] = 0.8 * STATE['gift_ema'] + 0.2 * g
    d = _int(obs.get('day'), 1)
    STATE['gift_hist'][d] = g
    if len(STATE['gift_hist']) > 90:
        for k in sorted(list(STATE['gift_hist'].keys()))[:-60]:
            del STATE['gift_hist'][k]

    research = obs.get('research') or {}
    if isinstance(research, dict) and _int(research.get('sample'), 0) > 0:
        avail = _int(research.get('available_day'), -1)
        if avail != STATE.get('seen_survey', -1):
            share = _int(research.get('deal_waiters'), 0) / max(1, _int(research.get('sample'), 1))
            share = _clip(share, 0.0, 1.0)
            STATE['deal_waiter_share'] = 0.5 * STATE.get('deal_waiter_share', 0.3) + 0.5 * share
            STATE['seen_survey'] = avail

DISCOUNT_GRID = [0, 5, 10, 15, 20, 25, 30]
DAY1_GRID = [0, 5, 10, 15]


def _net_order(price, express=False):
    price = max(0, _int(price, 0))
    commission = (price * 95) // 100
    dispatch = 980 if express else 460
    return commission - dispatch


def _free_shell_total(day):
    total = 540
    if day >= 12:
        total += 510
    if day >= 21:
        total += 590
    return total


def _free_shells_left(obs):
    day = _int(obs.get('day'), 1)
    stock = obs.get('stock') or {}
    shells = _int(stock.get('shells'), 0)
    total = _free_shell_total(day)
    left = max(0, total - _int(STATE.get('packed_total'), 0))
    return min(shells, left), max(0, shells - left)


def _gift_cap(obs):
    stock = obs.get('stock') or {}
    boxes = _int(stock.get('gift_boxes'), 0)
    shells = _shell_supply(obs)
    by_shell = boxes + shells
    day = _int(obs.get('day'), 1)
    holiday = _int((obs.get('market') or {}).get('holiday_delivery_day'), 28)
    days_left = max(0, holiday - day + 1)
    cap = _int((obs.get('market') or {}).get('assembly_capacity'), 0)
    hist = STATE.get('capacity_hist') or []
    if hist:
        cap_avg = sum(hist[-7:]) / float(len(hist[-7:]))
        cap = max(cap, cap_avg)
    by_assembly = boxes + int(cap * days_left)
    return max(boxes, min(by_shell, by_assembly)) if by_assembly > 0 else by_shell


def _project_demand(obs, discounts=None, feature='none', prices=None, horizon=42, gift_cap=None):
    day = _int(obs.get('day'), 1)
    std = _std_prices(obs)
    if prices is None:
        prices = std
    if discounts is None:
        discounts = {}
    r = _routine_level(obs)
    last = min(42, _int(horizon, 42))
    total = {'snack': 0.0, 'family': 0.0, 'gift': 0.0}
    for t in range(day, last + 1):
        g = _gift_level(obs, t)
        p = _predict_with_indices(obs, r, g, discounts, feature, prices)
        for k in ('snack', 'family', 'gift'):
            total[k] += max(0.0, p.get(k, 0.0))
    if gift_cap is not None and total['gift'] > gift_cap:
        total['gift'] = max(0.0, float(gift_cap))
    raw = total['snack'] + 3.0 * total['family'] + 5.0 * total['gift']
    return raw, total


def _retail_raw_value(obs, lambda_override=None):
    std = _std_prices(obs)
    market = obs.get('market') or {}
    holiday = _int(market.get('holiday_delivery_day'), 28)
    day = _int(obs.get('day'), 1)
    vals = []
    if _int(std.get('snack'), 0) > 0:
        vals.append(_net_order(std['snack']))
    if _int(std.get('family'), 0) > 0:
        vals.append(_net_order(std['family']) / 3.0)
    if day <= holiday and _int(std.get('gift'), 0) > 0:
        vals.append((_net_order(std['gift']) - 780.0) / 5.0)
    if not vals:
        return 1500.0
    return max(1200.0, max(vals))


def _raw_shadow_price(obs, supply_override=None):
    contract = obs.get('contract') or {}
    recovery = _float(contract.get('recovery_fen'), 0.0)
    if recovery < 0:
        recovery = 0.0
    supply = _float(supply_override if supply_override is not None else _raw_supply(obs))
    std = _std_prices(obs)
    gc = _gift_cap(obs)
    d0, _ = _project_demand(obs, discounts={}, feature='none', prices=std, gift_cap=gc)
    retail_val = _retail_raw_value(obs)
    cal_updates = _int(STATE.get('cal_updates'), 0)
    if d0 <= 0.01:
        lam = recovery
    else:
        ratio = supply / max(1.0, d0)
        if ratio >= 1.25:
            lam = recovery
        elif ratio <= 0.95:
            lam = max(recovery, retail_val * 1.15)
        else:
            frac = _clip((1.25 - ratio) / 0.30, 0.0, 1.0)
            lam = recovery + frac * max(0.0, retail_val * 1.15 - recovery)
    if cal_updates == 0:
        lam = max(lam, retail_val)
    return max(recovery, lam), d0, retail_val


def _delivery_mode(obs):
    market = obs.get('market') or {}
    day = _int(obs.get('day'), 1)
    holiday = _int(market.get('holiday_delivery_day'), 28)
    std_days = _int(market.get('standard_days'), 4)
    slots = _int(obs.get('reserved_freight'), 0)
    standard_ok = (day + std_days) <= holiday
    if day > holiday:
        return 'standard', True, 0
    if standard_ok:
        return 'standard', False, None
    if slots > 0:
        return 'express', False, slots
    return 'standard', True, 0


def _evaluate_daily_plan(obs, discounts, feature, prices, lambda_raw, raw_available, gift_stock, express_cap, gift_suppressed, express_mode):
    q = _forecast_products(obs, discounts, feature, prices)
    std = _std_prices(obs)
    q = {'snack': max(0.0, q.get('snack', 0.0)), 'family': max(0.0, q.get('family', 0.0)), 'gift': max(0.0, q.get('gift', 0.0))}
    if gift_suppressed:
        q['gift'] = 0.0
    elif express_cap is not None:
        q['gift'] = min(q['gift'], float(express_cap))
    gift_sold = min(q['gift'], float(max(0, gift_stock)))
    raw_need = q['snack'] + 3.0 * q['family']
    scale = 1.0
    if raw_need > max(1.0, float(raw_available)):
        scale = max(0.0, float(raw_available) / raw_need)
    sold_snack = q['snack'] * scale
    sold_family = q['family'] * scale
    fs = _final_price(prices.get('snack', std['snack']), discounts.get('snack', 0))
    ff = _final_price(prices.get('family', std['family']), discounts.get('family', 0))
    fg = _final_price(prices.get('gift', std['gift']), discounts.get('gift', 0))
    net_s = _net_order(fs, express_mode)
    net_f = _net_order(ff, express_mode)
    net_g = _net_order(fg, express_mode)
    profit = sold_snack * (net_s - lambda_raw) + sold_family * (net_f - 3.0 * lambda_raw) + gift_sold * net_g
    profit -= 0.001 * (discounts.get('snack', 0) + discounts.get('family', 0) + discounts.get('gift', 0))
    return {
        'profit': profit,
        'q': q,
        'sold': {'snack': sold_snack, 'family': sold_family, 'gift': gift_sold},
        'raw_used': sold_snack + 3.0 * sold_family,
        'final_prices': {'snack': fs, 'family': ff, 'gift': fg},
        'net': {'snack': net_s, 'family': net_f, 'gift': net_g},
        'scale': scale,
    }


def _optimize_daily_plan(obs, lambda_raw):
    std = _std_prices(obs)
    stock = obs.get('stock') or {}
    raw_available = _int(stock.get('raw_units'), 0)
    gift_stock = _int(stock.get('gift_boxes'), 0)
    day = _int(obs.get('day'), 1)
    mode, suppressed, express_cap = _delivery_mode(obs)
    express_mode = (mode == 'express')
    grid = DAY1_GRID if day <= 1 else DISCOUNT_GRID
    if _int(STATE.get('cal_updates'), 0) == 0:
        grid = [0]
    prices_base = dict(std)
    if suppressed:
        prices_base['gift'] = std['gift']
    best = None
    for feature in PRODUCTS:
        for ds in grid:
            for df in grid:
                for dg in grid:
                    if suppressed and dg > 0:
                        continue
                    discounts = {'snack': ds, 'family': df, 'gift': dg}
                    prices = dict(prices_base)
                    ev = _evaluate_daily_plan(obs, discounts, feature, prices, lambda_raw, raw_available, gift_stock, express_cap, suppressed, express_mode)
                    p = ev['profit']
                    if best is None or p > best['profit'] + 1e-6:
                        best = {'profit': p, 'discounts': discounts, 'feature': feature, 'prices': prices, 'eval': ev, 'mode': mode, 'suppressed': suppressed, 'express_cap': express_cap}
    if best is None:
        best = {'profit': 0.0, 'discounts': {'snack': 0, 'family': 0, 'gift': 0}, 'feature': 'snack', 'prices': prices_base, 'eval': {'sold': {'snack': 0, 'family': 0, 'gift': 0}, 'raw_used': 0.0, 'q': {'snack': 0, 'family': 0, 'gift': 0}, 'final_prices': prices_base, 'net': {}}, 'mode': mode, 'suppressed': suppressed, 'express_cap': express_cap}
    best['delivery'] = 'express' if (mode == 'express' and _int(obs.get('reserved_freight'), 0) > 0) else 'standard'
    return best


def _predict_gift_for_day(obs, t, discounts, feature, prices):
    r = _routine_level(obs)
    g = _gift_level(obs, t)
    p = _predict_with_indices(obs, r, g, discounts, feature, prices)
    return max(0.0, p.get('gift', 0.0))


def _choose_box_run(obs, plan, lambda_raw):
    day = _int(obs.get('day'), 1)
    market = obs.get('market') or {}
    holiday = _int(market.get('holiday_delivery_day'), 28)
    if plan.get('suppressed') or day >= holiday:
        return 0
    stock = obs.get('stock') or {}
    capacity = _int(market.get('assembly_capacity'), 0)
    hist = STATE.get('capacity_hist') or []
    if hist:
        capacity = max(capacity, int(sum(hist[-7:]) / float(len(hist[-7:]))))
    if capacity <= 0:
        return 0
    shells = _int(stock.get('shells'), 0)
    if shells <= 0:
        return 0
    raw_on_hand = _int(stock.get('raw_units'), 0)
    ev = plan.get('eval') or {}
    raw_used_today = _float(ev.get('raw_used'), 0.0)
    raw_left = max(0, raw_on_hand - int(math.ceil(raw_used_today * 1.05)))
    raw_cap = raw_left // 5
    if raw_cap <= 0:
        return 0
    boxes = _int(stock.get('gift_boxes'), 0)
    gift_sold_today = int(math.ceil(_float((ev.get('sold') or {}).get('gift'), 0.0)))
    boxes_after = max(0, boxes - gift_sold_today)
    net_g = _net_order((plan.get('eval') or {}).get('final_prices', {}).get('gift', 10000000), plan.get('delivery') == 'express')
    free_left, paid_left = _free_shells_left(obs)
    if net_g - 5.0 * lambda_raw - 780.0 > 0:
        affordable = free_left
        if net_g - 5.0 * lambda_raw - 360.0 > 0:
            affordable += paid_left
    elif net_g - 5.0 * lambda_raw - 360.0 > 0:
        affordable = paid_left
    else:
        affordable = 0
    if affordable <= 0:
        return 0
    horizon_end = min(42, holiday)
    if horizon_end <= day:
        return 0
    discounts = plan.get('discounts') or {}
    feature = plan.get('feature') or 'none'
    prices = plan.get('prices') or _std_prices(obs)
    sales = []
    for t in range(day + 1, horizon_end + 1):
        g = _predict_gift_for_day(obs, t, discounts, feature, prices)
        sales.append(g * 1.10)
    needed = 0.0
    cum_sales = 0.0
    cap_eff = max(1, int(capacity * 0.9))
    for k, s in enumerate(sales, start=1):
        cum_sales += s
        shortfall = cum_sales - boxes_after - cap_eff * (k - 1)
        if shortfall > needed:
            needed = shortfall
    if needed <= 0:
        return 0
    pack = int(math.ceil(needed))
    pack = min(pack, capacity, shells, raw_cap, affordable)
    return max(0, int(pack))


def _projected_surplus(obs, safety=1.15, routine_disc=10):
    std = _std_prices(obs)
    gc = _gift_cap(obs)
    discounts = {'snack': routine_disc, 'family': routine_disc, 'gift': 0}
    need, totals = _project_demand(obs, discounts=discounts, feature='none', prices=std, gift_cap=gc)
    supply = _float(_raw_supply(obs))
    surplus = supply - need * safety
    return max(0.0, surplus), need, supply, totals


def _choose_assignment(obs, cash_fen):
    if _int(obs.get('day'), 1) != 1:
        return None, 0, 0, 0.0, 0.0
    contract = obs.get('contract') or {}
    offer = contract.get('assignment_offer') or {}
    if not offer:
        return None, 0, 0, 0.0, 0.0
    eligible = offer.get('eligible_lots') or {}
    lot_caps = offer.get('lot_capacity') or {}
    unit_fen = _int(contract.get('unit_fen'), 0)
    recovery = _int(contract.get('recovery_fen'), 0)
    min_bid = _int(offer.get('min_bid_fen'), 0)
    fixed = _int(offer.get('fixed_fee_fen'), 0)
    band = _int(offer.get('processor_interest_band'), 0)
    tight = _int(offer.get('tight_lot_day'), -1)
    max_fee = max(0, unit_fen - recovery)
    if max_fee <= min_bid:
        return None, 0, 0, 0.0, 0.0
    surplus, _, _, _ = _projected_surplus(obs, safety=1.5, routine_disc=15)
    if surplus < 20:
        return None, 0, 0, 0.0, 0.0
    lots = []
    for k in ('1', '8', '15', '22', '29'):
        elig = _int(eligible.get(k), 0)
        cap = _int(lot_caps.get(k), 0)
        if elig <= 0 or cap <= 0:
            continue
        d = _int(k, 0)
        priority = (0 if d != tight else 1, -d)
        lots.append((priority, k, min(elig, cap)))
    lots.sort()
    target = int(math.floor(surplus))
    target = min(target, _int(offer.get('capacity'), target))
    if target <= 0:
        return None, 0, 0, 0.0, 0.0
    chosen = {}
    remaining = target
    for _, k, cap in lots:
        if remaining <= 0:
            break
        use = min(cap, remaining)
        if use > 0:
            chosen[k] = int(use)
            remaining -= use
    total_req = sum(chosen.values())
    if total_req <= 0:
        return None, 0, 0, 0.0, 0.0
    frac = _clip(0.15 + 0.15 * band, 0.10, 0.70)
    bid = min_bid + int(round((max_fee - min_bid) * frac))
    bid = _clip(bid, min_bid, max_fee - 1 if max_fee > min_bid else min_bid)
    if bid <= 0 and min_bid <= 0:
        bid = max(1, min(max_fee - 1, max(1, max_fee // 5))) if max_fee > 1 else 0
    if bid <= 0:
        return None, 0, 0, 0.0, 0.0
    max_spend = fixed + bid * total_req
    budget_cap = max(0, _int(cash_fen) - 3_000_000)
    if max_spend > budget_cap:
        allowed_units = max(0, (budget_cap - fixed) // max(1, bid))
        if allowed_units <= 0:
            return None, 0, 0, 0.0, 0.0
        chosen2 = {}
        rem = allowed_units
        for k in ('29', '22', '15', '8', '1'):
            if k in chosen and rem > 0:
                use = min(chosen[k], rem)
                chosen2[k] = int(use)
                rem -= use
        chosen = chosen2
        total_req = sum(chosen.values())
        max_spend = fixed + bid * total_req
    margin_per_unit = max(0, unit_fen - recovery - bid)
    expected_win = min(total_req, _int(offer.get('capacity'), total_req)) * 0.6
    if margin_per_unit * expected_win <= fixed * 1.2:
        return None, 0, 0, 0.0, 0.0
    if any(v <= 0 for v in chosen.values()):
        return None, 0, 0, 0.0, 0.0
    return chosen, bid, max_spend, float(total_req), float(expected_win)

def _fit_reserves(reserves, cash, priority):
    remaining = max(0, _int(cash))
    out = {}
    for key in priority:
        if key not in reserves:
            continue
        item = reserves[key]
        units = max(0, _int(item.get('units'), 0))
        bid = max(0, _int(item.get('bid_fen'), 0))
        if units <= 0 or bid <= 0:
            continue
        afford = remaining // bid
        use = min(units, afford)
        if use <= 0:
            continue
        out[key] = {'units': int(use), 'bid_fen': int(bid)}
        remaining -= use * bid
    return out


def _choose_reserves(obs, cash_available, plan, lambda_raw, assignment_expected_units=0):
    market = obs.get('market') or {}
    exchange = market.get('exchange') or {}
    std = _std_prices(obs)
    stock = obs.get('stock') or {}
    boxes = _int(stock.get('gift_boxes'), 0)
    day = _int(obs.get('day'), 1)
    holiday = _int(market.get('holiday_delivery_day'), 28)
    std_days = _int(market.get('standard_days'), 4)
    discounts = plan.get('discounts') or {}
    feature = plan.get('feature') or 'none'
    prices = plan.get('prices') or std
    suppressed = bool(plan.get('suppressed', False))
    raw_supply_after = max(0.0, _float(_raw_supply(obs)) - _float(assignment_expected_units))
    shell_supply_now = _float(_shell_supply(obs))
    cap_now = _int(market.get('assembly_capacity'), 0)
    hist = STATE.get('capacity_hist') or []
    if hist:
        cap_est = max(cap_now, int(sum(hist[-7:]) / float(len(hist[-7:]))))
    else:
        cap_est = cap_now
    days_to_holiday = max(0, holiday - day + 1)

    g_total_raw, totals = _project_demand(obs, discounts=discounts, feature=feature, prices=prices, horizon=42, gift_cap=None)
    total_gift = float((totals or {}).get('gift', 0.0))
    routine_raw = float((totals or {}).get('snack', 0.0)) + 3.0 * float((totals or {}).get('family', 0.0))
    max_gift_by_assembly = boxes + cap_est * days_to_holiday
    max_gift_by_raw = boxes + max(0.0, raw_supply_after - routine_raw) / 5.0
    potential_gift = min(total_gift, float(max_gift_by_assembly), max(0.0, max_gift_by_raw))
    shell_deficit = max(0, int(math.ceil(potential_gift - boxes - shell_supply_now)))

    reserves = {}
    fx = exchange.get('shell') or {}
    shell_units = _int(fx.get('units'), 0)
    shell_floor = _int(fx.get('floor_fen'), 0)
    if (not suppressed) and shell_deficit > 0 and shell_units > 0:
        fp_gift = _final_price(prices.get('gift', std['gift']), discounts.get('gift', 0))
        net_g = _net_order(fp_gift, False)
        max_shell_value = net_g - 5.0 * lambda_raw - 360.0 - 80.0
        if max_shell_value > shell_floor:
            wanted = min(shell_units, int(math.ceil(shell_deficit * 0.80)))
            spread = max(0, int(max_shell_value) - shell_floor)
            bid = shell_floor + max(1, min(spread // 3, spread))
            bid = min(bid, max(shell_floor, int(max_shell_value) - 1))
            if bid > 0 and wanted > 0:
                reserves['shell'] = {'units': int(wanted), 'bid_fen': int(bid)}

    shell_added = _int((reserves.get('shell') or {}).get('units'), 0)
    gift_cap_after = min(total_gift, float(boxes) + shell_supply_now + shell_added, float(max_gift_by_assembly))
    raw_need_after, _ = _project_demand(obs, discounts=discounts, feature=feature, prices=prices, horizon=42, gift_cap=gift_cap_after)
    raw_deficit = max(0.0, raw_need_after - raw_supply_after)
    fr = exchange.get('raw') or {}
    raw_units_offer = _int(fr.get('units'), 0)
    raw_floor = _int(fr.get('floor_fen'), 0)
    raw_due = _int(fr.get('due_day'), 42)
    if raw_deficit > 1.0 and raw_units_offer > 0 and raw_due <= 42 and (not suppressed):
        max_raw_value = lambda_raw - 160.0
        if max_raw_value > raw_floor:
            wanted = min(raw_units_offer, int(math.ceil(raw_deficit * 0.85)))
            spread = max(0, int(max_raw_value) - raw_floor)
            bid = raw_floor + max(1, min(spread // 3, spread))
            bid = min(bid, max(raw_floor, int(max_raw_value) - 1))
            if bid > 0 and wanted > 0:
                reserves['raw'] = {'units': int(wanted), 'bid_fen': int(bid)}

    ff = exchange.get('freight') or {}
    freight_units = _int(ff.get('units'), 0)
    freight_floor = _int(ff.get('floor_fen'), 0)
    freight_due = _int(ff.get('due_day'), 99)
    need_express = (freight_due <= holiday) and (freight_due + std_days > holiday)
    if need_express and freight_units > 0:
        r_est = _routine_level(obs)
        g_est = _gift_level(obs, freight_due)
        pred_due = _predict_with_indices(obs, r_est, g_est, discounts, feature, prices)
        gift_due = max(0.0, float(pred_due.get('gift', 0.0)))
        if gift_due > 0.2:
            fp_gift = _final_price(prices.get('gift', std['gift']), discounts.get('gift', 0))
            max_slot_value = max(0.0, _net_order(fp_gift, True) - 5.0 * lambda_raw + 400.0)
            if max_slot_value > freight_floor:
                wanted = min(freight_units, max(1, int(math.ceil(gift_due * 1.25))))
                spread = max(0, int(max_slot_value) - freight_floor)
                bid = freight_floor + max(1, min(spread // 4, spread))
                bid = min(bid, max(freight_floor, int(max_slot_value) - 1))
                if bid > 0 and wanted > 0:
                    reserves['freight'] = {'units': int(wanted), 'bid_fen': int(bid)}

    priority = ['shell', 'raw', 'freight']
    if len(reserves) > 1:
        score = {}
        for k, item in reserves.items():
            v = _int(item['bid_fen'], 0) * _int(item['units'], 0)
            score[k] = v
        priority = sorted(reserves.keys(), key=lambda k: (-score.get(k, 0), k))
    fitted = _fit_reserves(reserves, cash_available, priority)
    prio = [k for k in priority if k in fitted]
    return fitted, prio


def _choose_wholesale(obs, lambda_raw):
    contract = obs.get('contract') or {}
    offer = contract.get('offer') or {}
    if not offer:
        return 0, 0
    offered = max(0, _int(offer.get('units'), 0))
    if offered <= 0:
        return 0, 0
    low = max(0, _int(offer.get('low_fen'), 0))
    high = max(0, _int(offer.get('high_fen'), 0))
    high_cap = max(0, _int(offer.get('high_capacity'), 0))
    low_cap = max(0, _int(offer.get('low_capacity'), 0))
    if high_cap + low_cap <= 0:
        return 0, 0
    eps = 20.0
    if high <= lambda_raw + eps:
        return 0, 0
    if low > lambda_raw + eps:
        floor = max(0, low)
    else:
        if low_cap <= 0:
            floor = max(0, low + 1)
        else:
            floor = max(0, low + 1)
    if floor > high:
        floor = high
    if floor <= 0:
        floor = 1
    return int(offered), int(floor)


def _choose_postseason(obs):
    std = _std_prices(obs)
    day = _int(obs.get('day'), 1)
    raw_supply = _float(_raw_supply(obs))
    recovery = max(0.0, _float((obs.get('contract') or {}).get('recovery_fen'), 0.0))
    r = _routine_level(obs)
    best = None
    grid = [0, 5, 10, 15, 20, 25, 30, 35, 40]
    for feature in ('snack', 'family', 'gift'):
        for ds in grid:
            for df in grid:
                discounts = {'snack': ds, 'family': df, 'gift': 100}
                prices = dict(std)
                prices['gift'] = std['gift']
                qs = 0.0
                qf = 0.0
                for t in range(day + 1, 43):
                    p = _predict_with_indices(obs, r, 0, discounts, feature, prices)
                    qs += max(0.0, p.get('snack', 0.0))
                    qf += max(0.0, p.get('family', 0.0))
                ns = _net_order(_final_price(std['snack'], ds), False)
                nf = _net_order(_final_price(std['family'], df), False)
                ms = ns - recovery
                mf = nf - 3.0 * recovery
                raw_need = qs + 3.0 * qf
                if raw_need <= raw_supply:
                    xs = qs
                    xf = qf
                else:
                    if ms >= mf:
                        xs = min(qs, raw_supply)
                        xf = min(qf, max(0.0, raw_supply - xs) / 3.0)
                    else:
                        xf = min(qf, raw_supply / 3.0)
                        xs = min(qs, max(0.0, raw_supply - 3.0 * xf))
                profit = xs * ms + xf * mf
                if best is None or profit > best['profit'] + 1e-6:
                    best = {'profit': profit, 'discounts': discounts, 'feature': feature, 'prices': prices}
    if best is None:
        return {}
    out = {}
    promos = {}
    for p in ('snack', 'family', 'gift'):
        d = _int(best['discounts'].get(p, 0), 0)
        if p == 'gift':
            continue
        if d > 0:
            promos[p] = {'discount_pct': int(_clip(d, 1, 100)), 'audience': 'all'}
    if promos:
        out['promotions'] = promos
    return out


def _daily_promotions(discounts):
    promos = {}
    for p in PRODUCTS:
        d = _int(discounts.get(p, 0), 0)
        if d > 0:
            promos[p] = {'discount_pct': int(_clip(d, 1, 100)), 'audience': 'all'}
    return promos


def decide(observation):
    obs = observation or {}
    _update_calibration(obs)
    day = _int(obs.get('day'), 1)
    cash = _int(obs.get('cash_fen'), 0)
    market = obs.get('market') or {}
    ac = _int(market.get('assembly_capacity'), 0)
    if ac > 0:
        hist = STATE.setdefault('capacity_hist', [])
        hist.append(ac)
        if len(hist) > 21:
            del hist[:-21]

    chosen_lots, assign_bid, assign_max_spend, assign_req, assign_expected = _choose_assignment(obs, cash)
    supply_override = max(0.0, _float(_raw_supply(obs)) - _float(assign_expected))
    lambda_raw, demand0, retail_val = _raw_shadow_price(obs, supply_override=supply_override)
    plan = _optimize_daily_plan(obs, lambda_raw)
    box_run = _choose_box_run(obs, plan, lambda_raw)

    cash_after_assign = max(0, cash - _int(assign_max_spend, 0))
    day_spend_cap = cash_after_assign
    if day <= 5:
        day_spend_cap = min(cash_after_assign, max(2_000_000, int(cash_after_assign * 0.45)))
    elif day <= 20:
        day_spend_cap = min(cash_after_assign, max(3_000_000, int(cash_after_assign * 0.65)))
    else:
        day_spend_cap = min(cash_after_assign, max(2_000_000, int(cash_after_assign * 0.90)))
    reserves, reserve_priority = _choose_reserves(obs, day_spend_cap, plan, lambda_raw, assign_expected)

    forward_units, wholesale_floor = _choose_wholesale(obs, lambda_raw)

    std = _std_prices(obs)
    prices_out = {}
    for p in PRODUCTS:
        prices_out[p] = _int(plan.get('prices', std).get(p, std[p]), std[p])
        if prices_out[p] < 0:
            prices_out[p] = 0
    action = {
        'prices_fen': prices_out,
        'feature': plan.get('feature', 'snack'),
        'box_run': int(max(0, box_run)),
        'delivery': plan.get('delivery', 'standard'),
    }
    promos = _daily_promotions(plan.get('discounts') or {})
    if promos:
        action['promotions'] = promos

    if chosen_lots:
        clean_lots = {}
        for k, v in chosen_lots.items():
            if _int(v, 0) > 0:
                clean_lots[str(k)] = int(v)
        if clean_lots:
            action['assign_lots'] = clean_lots
            action['assign_bid_fen'] = int(max(0, assign_bid))
    if reserves:
        action['reserve'] = reserves
        if reserve_priority:
            action['reserve_priority'] = reserve_priority
    if forward_units > 0:
        action['forward_units'] = int(forward_units)
        action['wholesale_floor_fen'] = int(max(0, wholesale_floor))

    survey = False
    if False and not obs.get('survey_busy') and day in (1, 7, 13, 19, 25):
        survey = True
    if survey:
        action['survey'] = True

    if day == 35:
        action['postseason'] = _choose_postseason(obs)

    STATE['last_obs'] = obs
    STATE['last_plan'] = {
        'day': day,
        'discounts': plan.get('discounts') or {},
        'feature': plan.get('feature', 'snack'),
        'prices': prices_out,
        'box_run': int(max(0, box_run)),
        'delivery': plan.get('delivery', 'standard'),
    }
    r_cur = _int(market.get('routine_pipeline_index'), 0)
    if r_cur > 0:
        if STATE.get('routine_ema') is None:
            STATE['routine_ema'] = float(r_cur)
        else:
            STATE['routine_ema'] = 0.85 * STATE['routine_ema'] + 0.15 * r_cur
    g_cur = _int(market.get('gift_interest_index'), 0)
    if STATE.get('gift_ema') is None:
        STATE['gift_ema'] = float(g_cur)
    else:
        STATE['gift_ema'] = 0.85 * STATE['gift_ema'] + 0.15 * g_cur
    STATE['gift_hist'][day] = g_cur
    if len(STATE['gift_hist']) > 90:
        for k in sorted(list(STATE['gift_hist'].keys()))[:-60]:
            del STATE['gift_hist'][k]
    return action

def _predict_with_indices(obs, routine_idx, gift_idx, discounts, feature, prices):
    market = obs.get('market') or {}
    std = _std_prices(obs)
    if prices is None:
        prices = std
    cf = _cycle_factor(obs)
    base_r = max(0.0, _float(routine_idx)) * BASE_PER_POINT * cf
    base_g = max(0.0, _float(gift_idx)) * BASE_PER_POINT * cf
    pred = {'snack': 0.0, 'family': 0.0, 'gift': 0.0}

    def calc(p, base, share):
        bp = _int(prices.get(p, std[p]), std[p])
        if bp < 0:
            bp = 0
        d = _int((discounts or {}).get(p, 0), 0)
        fp = _final_price(bp, d)
        if fp >= 500000 or (std[p] > 0 and fp > std[p] * 2.5):
            return 0.0
        pf = _price_factor(fp, std[p], market, p)
        return max(0.0, base * share * pf * _feature_mult(p, feature) * _cal(p))

    pred['snack'] = calc('snack', base_r, 0.60)
    pred['family'] = calc('family', base_r, 0.40)
    pred['gift'] = calc('gift', base_g, 1.0)
    return pred


def _update_calibration(obs):
    last = STATE.get('last_obs')
    plan = STATE.get('last_plan')
    if not last or not plan:
        return
    if _int(obs.get('day'), -1) <= _int(last.get('day'), -2):
        return
    recent = obs.get('recent') or {}
    if isinstance(recent, dict):
        packed = recent.get('packed')
        if packed is not None:
            STATE['packed_total'] = _int(STATE.get('packed_total'), 0) + max(0, _int(packed, 0))
    orders = recent.get('orders') or {}
    if not isinstance(orders, dict) or not orders:
        return
    pred = _forecast_products(last, plan.get('discounts') or {}, plan.get('feature', 'none'), plan.get('prices') or {})
    ls = last.get('stock') or {}
    actual = {
        'snack': _int(orders.get('snack'), 0),
        'family': _int(orders.get('family'), 0),
        'gift': _int(orders.get('gift'), 0),
    }
    prev_raw = _int(ls.get('raw_units'), 0)
    pack_est = _int(plan.get('box_run'), 0)
    raw_used = actual['snack'] + 3 * actual['family'] + 5 * pack_est
    censored = (prev_raw <= 0) or (raw_used >= prev_raw * 0.98)
    if (not censored) or (actual['snack'] + actual['family'] > 0):
        for p in ('snack', 'family'):
            if pred.get(p, 0.0) > 0.05:
                ratio = (actual[p] + 5.0) / (pred[p] + 5.0)
                logr = _clip(math.log(max(1e-6, ratio)), -1.2, 1.2)
                if censored and logr < 0:
                    logr = 0.0
                key = 'log_cal_' + p
                STATE[key] = _clip(STATE[key] + 0.25 * logr, math.log(0.04), math.log(8.0))
    prev_boxes = _int(ls.get('gift_boxes'), 0)
    if prev_boxes > 0 and pred.get('gift', 0.0) > 0.05:
        ratio = (actual['gift'] + 3.0) / (pred['gift'] + 3.0)
        logr = _clip(math.log(max(1e-6, ratio)), -1.2, 1.2)
        if actual['gift'] >= prev_boxes and logr < 0:
            logr = 0.0
        STATE['log_cal_gift'] = _clip(STATE['log_cal_gift'] + 0.25 * logr, math.log(0.04), math.log(8.0))
    research = obs.get('research') or {}
    if isinstance(research, dict) and _int(research.get('sample'), 0) > 0:
        avail = _int(research.get('available_day'), -1)
        if avail != STATE.get('seen_survey', -1):
            share = _int(research.get('deal_waiters'), 0) / max(1, _int(research.get('sample'), 1))
            share = _clip(share, 0.0, 1.0)
            STATE['deal_waiter_share'] = 0.5 * STATE.get('deal_waiter_share', 0.3) + 0.5 * share
            STATE['seen_survey'] = avail


def _raw_shadow_price(obs, supply_override=None):
    contract = obs.get('contract') or {}
    recovery = _float(contract.get('recovery_fen'), 0.0)
    if recovery < 0:
        recovery = 0.0
    supply = _float(supply_override if supply_override is not None else _raw_supply(obs))
    std = _std_prices(obs)
    gc = _gift_cap(obs)
    d0, _totals = _project_demand(obs, discounts={}, feature='none', prices=std, gift_cap=gc)
    retail_val = _retail_raw_value(obs)
    if d0 <= 0.01:
        lam = recovery
    else:
        ratio = supply / max(1.0, d0)
        if ratio >= 1.25:
            lam = recovery
        elif ratio <= 0.95:
            lam = max(recovery, retail_val * 1.15)
        else:
            frac = _clip((1.25 - ratio) / 0.30, 0.0, 1.0)
            lam = recovery + frac * max(0.0, retail_val * 1.15 - recovery)
    if _int(obs.get('day'), 1) <= 1:
        lam = max(lam, retail_val)
    return max(recovery, lam), d0, retail_val


def _optimize_daily_plan(obs, lambda_raw):
    std = _std_prices(obs)
    stock = obs.get('stock') or {}
    raw_available = _int(stock.get('raw_units'), 0)
    gift_stock = _int(stock.get('gift_boxes'), 0)
    day = _int(obs.get('day'), 1)
    mode, suppressed, express_cap = _delivery_mode(obs)
    express_mode = (mode == 'express')
    grid = [0] if day <= 1 else DISCOUNT_GRID
    prices_base = dict(std)
    if suppressed:
        prices_base['gift'] = std['gift']
    best = None
    for feature in PRODUCTS:
        for ds in grid:
            for df in grid:
                for dg in grid:
                    if suppressed and dg > 0:
                        continue
                    discounts = {'snack': ds, 'family': df, 'gift': dg}
                    prices = dict(prices_base)
                    ev = _evaluate_daily_plan(obs, discounts, feature, prices, lambda_raw, raw_available, gift_stock, express_cap, suppressed, express_mode)
                    p = ev['profit']
                    if best is None or p > best['profit'] + 1e-6:
                        best = {'profit': p, 'discounts': discounts, 'feature': feature, 'prices': prices, 'eval': ev, 'mode': mode, 'suppressed': suppressed, 'express_cap': express_cap}
    if best is None:
        best = {'profit': 0.0, 'discounts': {'snack': 0, 'family': 0, 'gift': 0}, 'feature': 'snack', 'prices': prices_base, 'eval': {'sold': {'snack': 0, 'family': 0, 'gift': 0}, 'raw_used': 0.0, 'q': {'snack': 0, 'family': 0, 'gift': 0}, 'final_prices': prices_base, 'net': {}}, 'mode': mode, 'suppressed': suppressed, 'express_cap': express_cap}
    best['delivery'] = 'express' if (mode == 'express' and _int(obs.get('reserved_freight'), 0) > 0) else 'standard'
    return best


def _raw_by_holiday(obs):
    holiday = _int((obs.get('market') or {}).get('holiday_delivery_day'), 28)
    stock = obs.get('stock') or {}
    total = _int(stock.get('raw_units'), 0)
    for k, v in (obs.get('inbound') or {}).items():
        if _int(k, 0) <= holiday and isinstance(v, dict):
            total += _int(v.get('raw'), 0)
    rem = (obs.get('contract') or {}).get('remaining_deliveries') or {}
    if isinstance(rem, dict):
        for k, v in rem.items():
            if _int(k, 0) <= holiday:
                total += _int(v, 0)
    return max(0, total)


def _choose_box_run(obs, plan, lambda_raw):
    day = _int(obs.get('day'), 1)
    market = obs.get('market') or {}
    holiday = _int(market.get('holiday_delivery_day'), 28)
    if plan.get('suppressed') or day >= holiday:
        return 0
    stock = obs.get('stock') or {}
    capacity = _int(market.get('assembly_capacity'), 0)
    hist = STATE.get('capacity_hist') or []
    if hist:
        capacity = max(capacity, int(sum(hist[-7:]) / float(len(hist[-7:]))))
    if capacity <= 0:
        return 0
    shells = _int(stock.get('shells'), 0)
    if shells <= 0:
        return 0
    discounts = plan.get('discounts') or {}
    feature = plan.get('feature') or 'none'
    prices = plan.get('prices') or _std_prices(obs)
    ev = plan.get('eval') or {}
    raw_used_today = _float(ev.get('raw_used'), 0.0)
    stock_raw = _int(stock.get('raw_units'), 0)
    raw_cap_today = max(0, int(math.floor((stock_raw - raw_used_today * 1.05) / 5.0)))
    routine_raw_holiday = 0.0
    for t in range(day, holiday + 1):
        p = _predict_with_indices(obs, _routine_level(obs), _gift_level(obs, t), discounts, 'none', prices)
        routine_raw_holiday += max(0.0, p.get('snack', 0.0)) + 3.0 * max(0.0, p.get('family', 0.0))
    raw_cap_total = max(0, int(math.floor((_raw_by_holiday(obs) - routine_raw_holiday * 1.10 - 100.0) / 5.0)))
    raw_cap = min(raw_cap_today, raw_cap_total)
    if raw_cap <= 0:
        return 0
    boxes = _int(stock.get('gift_boxes'), 0)
    gift_sold_today = int(math.ceil(_float((ev.get('sold') or {}).get('gift'), 0.0)))
    boxes_after = max(0, boxes - gift_sold_today)
    final_prices = ev.get('final_prices') or {}
    net_g = _net_order(final_prices.get('gift', 10000000), plan.get('delivery') == 'express')
    free_left, paid_left = _free_shells_left(obs)
    affordable = 0
    if net_g - 5.0 * lambda_raw - 780.0 > 0:
        affordable = free_left
        if net_g - 5.0 * lambda_raw - 360.0 > 0:
            affordable += paid_left
    elif net_g - 5.0 * lambda_raw - 360.0 > 0:
        affordable = paid_left
    if affordable <= 0:
        return 0
    sales = []
    for t in range(day + 1, holiday + 1):
        g = _predict_gift_for_day(obs, t, discounts, feature, prices)
        sales.append(max(0.0, g) * 1.10)
    needed = 0.0
    cum_sales = 0.0
    cap_eff = max(1, int(capacity * 0.85))
    for k, s in enumerate(sales, start=1):
        cum_sales += s
        shortfall = cum_sales - boxes_after - cap_eff * (k - 1)
        if shortfall > needed:
            needed = shortfall
    if needed <= 0:
        return 0
    pack = int(math.ceil(needed))
    pack = min(pack, capacity, shells, raw_cap, affordable)
    return max(0, int(pack))

STATE.setdefault('packed_total', 0)

DISCOUNT_GRID = [0, 8, 16, 24, 32]


def _project_demand(obs, discounts=None, feature='none', prices=None, horizon=42, gift_cap=None):
    day = _int(obs.get('day'), 1)
    std = _std_prices(obs)
    if prices is None:
        prices = std
    if discounts is None:
        discounts = {}
    r = _routine_level(obs)
    last = min(42, _int(horizon, 42))
    total = {'snack': 0.0, 'family': 0.0, 'gift': 0.0}
    for t in range(day, last + 1):
        g = _gift_level(obs, t)
        p = _predict_with_indices(obs, r, g, discounts, feature, prices)
        for k in ('snack', 'family', 'gift'):
            total[k] += max(0.0, p.get(k, 0.0))
    boxes_now = max(0, _int((obs.get('stock') or {}).get('gift_boxes'), 0))
    effective_gift = max(0.0, total['gift'] - boxes_now)
    if gift_cap is not None:
        effective_gift = min(effective_gift, max(0.0, float(gift_cap) - boxes_now))
    raw = total['snack'] + 3.0 * total['family'] + 5.0 * effective_gift
    total['gift_effective'] = effective_gift
    return raw, total


def _raw_shadow_price(obs, supply_override=None):
    contract = obs.get('contract') or {}
    recovery = _float(contract.get('recovery_fen'), 0.0)
    if recovery < 0:
        recovery = 0.0
    supply = _float(supply_override if supply_override is not None else _raw_supply(obs))
    std = _std_prices(obs)
    gc = _gift_cap(obs)
    d0, _totals = _project_demand(obs, discounts={}, feature='none', prices=std, gift_cap=gc)
    retail_val = _retail_raw_value(obs)
    if d0 <= 0.01:
        return recovery, d0, retail_val
    ratio = supply / max(1.0, d0)
    if ratio >= 1.02:
        lam = recovery
    elif ratio >= 0.88:
        frac = _clip((1.02 - ratio) / 0.14, 0.0, 1.0)
        lam = recovery + frac * max(0.0, retail_val * 0.98 - recovery)
    else:
        lam = max(recovery, retail_val * 0.98)
    return max(recovery, lam), d0, retail_val


def _choose_assignment(obs, cash_fen):
    if _int(obs.get('day'), 1) != 1:
        return None, 0, 0, 0.0, 0.0
    contract = obs.get('contract') or {}
    offer = contract.get('assignment_offer') or {}
    if not offer:
        return None, 0, 0, 0.0, 0.0
    eligible = offer.get('eligible_lots') or {}
    lot_caps = offer.get('lot_capacity') or {}
    unit_fen = _int(contract.get('unit_fen'), 0)
    recovery = _int(contract.get('recovery_fen'), 0)
    min_bid = _int(offer.get('min_bid_fen'), 0)
    fixed = _int(offer.get('fixed_fee_fen'), 0)
    band = _int(offer.get('processor_interest_band'), 0)
    cap_total = _int(offer.get('capacity'), 0)
    max_fee = max(0, unit_fen - recovery)
    if max_fee <= min_bid:
        return None, 0, 0, 0.0, 0.0
    surplus, need, supply, _totals = _projected_surplus(obs, safety=1.06, routine_disc=10)
    speculative = min(1500.0, need * 0.05)
    target = min(float(cap_total), surplus + speculative)
    if target < 50:
        return None, 0, 0, 0.0, 0.0
    chosen = {}
    for k in ('1', '8', '15', '22', '29'):
        elig = _int(eligible.get(k), 0)
        lc = _int(lot_caps.get(k), 0)
        use = min(elig, lc)
        if use > 0:
            chosen[k] = int(use)
    total_req = sum(chosen.values())
    if total_req <= 0:
        return None, 0, 0, 0.0, 0.0
    frac = _clip(0.25 + 0.12 * band, 0.20, 0.70)
    bid = min_bid + int(round((max_fee - min_bid) * frac))
    bid = _clip(bid, max(0, min_bid), max(0, max_fee - 1 if max_fee > 0 else 0))
    if bid <= 0:
        bid = max(1, min_bid) if max_fee > 1 else max(0, min_bid)
    if bid <= 0:
        return None, 0, 0, 0.0, 0.0
    max_spend = fixed + bid * min(total_req, max(1, cap_total))
    budget_cap = max(0, _int(cash_fen) - 2_000_000)
    if max_spend > budget_cap:
        allowed = max(0, (budget_cap - fixed) // max(1, bid))
        allowed = min(allowed, cap_total)
        if allowed <= 0:
            return None, 0, 0, 0.0, 0.0
        chosen2 = {}
        rem = allowed
        for k in ('29', '22', '15', '8', '1'):
            if k in chosen and rem > 0:
                use = min(chosen[k], rem)
                chosen2[k] = int(use)
                rem -= use
        chosen = chosen2
        total_req = sum(chosen.values())
        max_spend = fixed + bid * min(total_req, cap_total)
    margin = max(0, unit_fen - recovery - bid)
    if margin <= 0:
        return None, 0, 0, 0.0, 0.0
    expected_win = min(float(total_req), float(cap_total)) * 0.75
    if margin * expected_win < fixed:
        return None, 0, 0, 0.0, 0.0
    return chosen, bid, max_spend, float(total_req), float(expected_win)


def _choose_wholesale(obs, lambda_raw):
    contract = obs.get('contract') or {}
    offer = contract.get('offer') or {}
    if not offer:
        return 0, 0
    offered = max(0, _int(offer.get('units'), 0))
    if offered <= 0:
        return 0, 0
    low = max(0, _int(offer.get('low_fen'), 0))
    high = max(0, _int(offer.get('high_fen'), 0))
    high_cap = max(0, _int(offer.get('high_capacity'), 0))
    low_cap = max(0, _int(offer.get('low_capacity'), 0))
    if high_cap + low_cap <= 0:
        return 0, 0
    if high <= min(lambda_raw, _retail_raw_value(obs)) + 1.0:
        return 0, 0
    floor = max(0, int(math.floor(min(lambda_raw, _retail_raw_value(obs)))) + 1)
    floor = min(floor, high)
    if floor <= 0:
        floor = 1
    return int(offered), int(floor)


def _optimize_daily_plan(obs, lambda_raw):
    std = _std_prices(obs)
    stock = obs.get('stock') or {}
    raw_available = _int(stock.get('raw_units'), 0)
    gift_stock = _int(stock.get('gift_boxes'), 0)
    day = _int(obs.get('day'), 1)
    mode, suppressed, express_cap = _delivery_mode(obs)
    express_mode = (mode == 'express')
    grid = DISCOUNT_GRID
    prices_base = dict(std)
    if suppressed:
        prices_base['gift'] = std['gift']
    best = None
    for feature in PRODUCTS:
        for ds in grid:
            for df in grid:
                for dg in grid:
                    if suppressed and dg > 0:
                        continue
                    discounts = {'snack': ds, 'family': df, 'gift': dg}
                    prices = dict(prices_base)
                    ev = _evaluate_daily_plan(obs, discounts, feature, prices, lambda_raw, raw_available, gift_stock, express_cap, suppressed, express_mode)
                    p = ev['profit']
                    if best is None or p > best['profit'] + 1e-6:
                        best = {'profit': p, 'discounts': discounts, 'feature': feature, 'prices': prices, 'eval': ev, 'mode': mode, 'suppressed': suppressed, 'express_cap': express_cap}
    if best is None:
        best = {'profit': 0.0, 'discounts': {'snack': 0, 'family': 0, 'gift': 0}, 'feature': 'snack', 'prices': prices_base, 'eval': {'sold': {'snack': 0, 'family': 0, 'gift': 0}, 'raw_used': 0.0, 'q': {'snack': 0, 'family': 0, 'gift': 0}, 'final_prices': prices_base, 'net': {}}, 'mode': mode, 'suppressed': suppressed, 'express_cap': express_cap}
    best['delivery'] = 'express' if (mode == 'express' and _int(obs.get('reserved_freight'), 0) > 0) else 'standard'
    return best

def _choose_assignment(obs, cash_fen):
    if _int(obs.get('day'), 1) != 1:
        return None, 0, 0, 0.0, 0.0
    contract = obs.get('contract') or {}
    offer = contract.get('assignment_offer') or {}
    if not offer:
        return None, 0, 0, 0.0, 0.0
    eligible = offer.get('eligible_lots') or {}
    lot_caps = offer.get('lot_capacity') or {}
    unit_fen = _int(contract.get('unit_fen'), 0)
    recovery = _int(contract.get('recovery_fen'), 0)
    min_bid = _int(offer.get('min_bid_fen'), 0)
    fixed = _int(offer.get('fixed_fee_fen'), 0)
    band = _int(offer.get('processor_interest_band'), 0)
    cap_total = _int(offer.get('capacity'), 0)
    retail_val = _retail_raw_value(obs)
    max_profitable_fee = max(0, unit_fen - max(recovery, int(retail_val * 0.90)))
    if max_profitable_fee <= min_bid:
        return None, 0, 0, 0.0, 0.0
    surplus, need, supply, _totals = _projected_surplus(obs, safety=1.06, routine_disc=10)
    speculative = min(1800.0, need * 0.05)
    target = min(float(cap_total), surplus + speculative)
    if target < 50:
        return None, 0, 0, 0.0, 0.0
    chosen = {}
    remaining = target
    lots = []
    for k in ('1', '8', '15', '22', '29'):
        elig = _int(eligible.get(k), 0)
        lc = _int(lot_caps.get(k), 0)
        if elig > 0 and lc > 0:
            lots.append((int(k), min(elig, lc)))
    lots.sort(key=lambda x: -x[0])
    for _, use in lots:
        if remaining <= 0:
            break
        take = min(use, int(remaining))
        if take > 0:
            chosen[str(_)] = int(take)
            remaining -= take
    total_req = sum(chosen.values())
    if total_req <= 0:
        return None, 0, 0, 0.0, 0.0
    frac = _clip(0.50 + 0.08 * band, 0.45, 0.85)
    bid = min_bid + int(round((max_profitable_fee - min_bid) * frac))
    bid = _clip(bid, min_bid, max_profitable_fee - 1 if max_profitable_fee > min_bid else max_profitable_fee)
    if bid <= 0:
        bid = max(0, min_bid)
    if bid <= 0:
        return None, 0, 0, 0.0, 0.0
    max_spend = fixed + bid * min(total_req, max(1, cap_total))
    budget_cap = max(0, _int(cash_fen) - 2_000_000)
    if max_spend > budget_cap:
        allowed = max(0, (budget_cap - fixed) // max(1, bid))
        allowed = min(allowed, cap_total)
        if allowed <= 0:
            return None, 0, 0, 0.0, 0.0
        chosen2 = {}
        rem = allowed
        for k in ('29', '22', '15', '8', '1'):
            if k in chosen and rem > 0:
                use = min(chosen[k], rem)
                chosen2[k] = int(use)
                rem -= use
        chosen = chosen2
        total_req = sum(chosen.values())
        max_spend = fixed + bid * min(total_req, cap_total)
    margin = max(0, recovery - bid)
    if margin <= 0:
        return None, 0, 0, 0.0, 0.0
    expected_win = min(float(total_req), float(cap_total)) * 0.75
    if margin * expected_win < fixed * 0.8:
        return None, 0, 0, 0.0, 0.0
    return chosen, bid, max_spend, float(total_req), float(expected_win)


def _choose_box_run(obs, plan, lambda_raw):
    day = _int(obs.get('day'), 1)
    market = obs.get('market') or {}
    holiday = _int(market.get('holiday_delivery_day'), 28)
    if plan.get('suppressed') or day >= holiday:
        return 0
    stock = obs.get('stock') or {}
    capacity = _int(market.get('assembly_capacity'), 0)
    hist = STATE.get('capacity_hist') or []
    if hist:
        capacity = max(capacity, int(sum(hist[-7:]) / float(len(hist[-7:]))))
    if capacity <= 0:
        return 0
    shells = _int(stock.get('shells'), 0)
    if shells <= 0:
        return 0
    std = _std_prices(obs)
    future_disc = {'snack': 0, 'family': 0, 'gift': 0}
    future_prices = dict(std)
    ev = plan.get('eval') or {}
    raw_used_today = _float(ev.get('raw_used'), 0.0)
    stock_raw = _int(stock.get('raw_units'), 0)
    raw_cap_today = max(0, int(math.floor((stock_raw - raw_used_today * 1.05) / 5.0)))
    routine_raw_holiday = 0.0
    for t in range(day, holiday + 1):
        p = _predict_with_indices(obs, _routine_level(obs), _gift_level(obs, t), future_disc, 'none', future_prices)
        routine_raw_holiday += max(0.0, p.get('snack', 0.0)) + 3.0 * max(0.0, p.get('family', 0.0))
    raw_cap_total = max(0, int(math.floor((_raw_by_holiday(obs) - routine_raw_holiday * 1.10 - 80.0) / 5.0)))
    raw_cap = min(raw_cap_today, raw_cap_total)
    if raw_cap <= 0:
        return 0
    boxes = _int(stock.get('gift_boxes'), 0)
    gift_sold_today = int(math.ceil(_float((ev.get('sold') or {}).get('gift'), 0.0)))
    boxes_after = max(0, boxes - gift_sold_today)
    net_g_std = _net_order(std['gift'], False)
    free_left, paid_left = _free_shells_left(obs)
    affordable = 0
    if net_g_std - 5.0 * lambda_raw - 780.0 > 0:
        affordable = free_left
        if net_g_std - 5.0 * lambda_raw - 360.0 > 0:
            affordable += paid_left
    elif net_g_std - 5.0 * lambda_raw - 360.0 > 0:
        affordable = paid_left
    if affordable <= 0:
        return 0
    sales = []
    for t in range(day + 1, holiday + 1):
        g = _predict_gift_for_day(obs, t, future_disc, 'gift', future_prices)
        sales.append(max(0.0, g) * 1.10)
    needed = 0.0
    cum_sales = 0.0
    cap_eff = max(1, int(capacity * 0.85))
    for k, s in enumerate(sales, start=1):
        cum_sales += s
        shortfall = cum_sales - boxes_after - cap_eff * (k - 1)
        if shortfall > needed:
            needed = shortfall
    if needed <= 0:
        return 0
    pack = int(math.ceil(needed))
    pack = min(pack, capacity, shells, raw_cap, affordable)
    return max(0, int(pack))


def _optimize_daily_plan(obs, lambda_raw):
    std = _std_prices(obs)
    stock = obs.get('stock') or {}
    raw_available = _int(stock.get('raw_units'), 0)
    gift_stock = _int(stock.get('gift_boxes'), 0)
    day = _int(obs.get('day'), 1)
    mode, suppressed, express_cap = _delivery_mode(obs)
    express_mode = (mode == 'express')
    r = _routine_level(obs)
    g = _gift_level(obs, day)
    pred0 = _predict_with_indices(obs, r, g, {}, 'none', std)
    gift_fc = max(1.0, float(pred0.get('gift', 0.0)))
    coverage = float(gift_stock) / gift_fc
    max_gift_disc = 32 if coverage >= 2.5 else (16 if coverage >= 1.4 else 8)
    prices_base = dict(std)
    if suppressed:
        prices_base['gift'] = std['gift']
    best = None
    for feature in PRODUCTS:
        for ds in DISCOUNT_GRID:
            for df in DISCOUNT_GRID:
                dg_grid = [0] if suppressed else [d for d in DISCOUNT_GRID if d <= max_gift_disc]
                for dg in dg_grid:
                    discounts = {'snack': ds, 'family': df, 'gift': dg}
                    prices = dict(prices_base)
                    ev = _evaluate_daily_plan(obs, discounts, feature, prices, lambda_raw, raw_available, gift_stock, express_cap, suppressed, express_mode)
                    p = ev['profit']
                    if best is None or p > best['profit'] + 1e-6:
                        best = {'profit': p, 'discounts': discounts, 'feature': feature, 'prices': prices, 'eval': ev, 'mode': mode, 'suppressed': suppressed, 'express_cap': express_cap}
    if best is None:
        best = {'profit': 0.0, 'discounts': {'snack': 0, 'family': 0, 'gift': 0}, 'feature': 'snack', 'prices': prices_base, 'eval': {'sold': {'snack': 0, 'family': 0, 'gift': 0}, 'raw_used': 0.0, 'q': {'snack': 0, 'family': 0, 'gift': 0}, 'final_prices': prices_base, 'net': {}}, 'mode': mode, 'suppressed': suppressed, 'express_cap': express_cap}
    best['delivery'] = 'express' if (mode == 'express' and _int(obs.get('reserved_freight'), 0) > 0) else 'standard'
    return best

def _evaluate_cumulative_plan(obs, discounts, feature, prices, lambda_raw, raw_supply, gift_cap, express_mode):
    day = _int(obs.get('day'), 1)
    market = obs.get('market') or {}
    holiday = _int(market.get('holiday_delivery_day'), 28)
    std = _std_prices(obs)
    r = _routine_level(obs)
    snack = 0.0
    family = 0.0
    gift = 0.0
    for t in range(day, 43):
        g = _gift_level(obs, t)
        p = _predict_with_indices(obs, r, g, discounts, feature, prices)
        snack += max(0.0, p.get('snack', 0.0))
        family += max(0.0, p.get('family', 0.0))
        if t <= holiday:
            gift += max(0.0, p.get('gift', 0.0))
    gift = min(gift, max(0.0, float(gift_cap)))
    fs = _final_price(prices.get('snack', std['snack']), discounts.get('snack', 0))
    ff = _final_price(prices.get('family', std['family']), discounts.get('family', 0))
    fg = _final_price(prices.get('gift', std['gift']), discounts.get('gift', 0))
    net_s = _net_order(fs, express_mode)
    net_f = _net_order(ff, express_mode)
    net_g = _net_order(fg, express_mode)
    margins = {
        'snack': net_s - lambda_raw,
        'family': (net_f - 3.0 * lambda_raw) / 3.0,
        'gift': (net_g - 780.0 - 5.0 * lambda_raw) / 5.0,
    }
    demands = {'snack': snack, 'family': family, 'gift': gift}
    raw_use = {'snack': 1.0, 'family': 3.0, 'gift': 5.0}
    alloc = {'snack': 0.0, 'family': 0.0, 'gift': 0.0}
    remaining = max(0.0, float(raw_supply))
    for p in sorted(PRODUCTS, key=lambda x: -margins.get(x, 0.0)):
        if margins.get(p, 0.0) <= 0:
            continue
        max_units = demands[p]
        if raw_use[p] > 0:
            max_units = min(max_units, remaining / raw_use[p])
        max_units = max(0.0, max_units)
        alloc[p] = max_units
        remaining -= max_units * raw_use[p]
    profit = 0.0
    for p in PRODUCTS:
        alloc[p] = alloc[p]
        if p == 'snack':
            profit += alloc[p] * (net_s - lambda_raw)
        elif p == 'family':
            profit += alloc[p] * (net_f - 3.0 * lambda_raw)
        else:
            profit += alloc[p] * (net_g - 780.0 - 5.0 * lambda_raw)
    profit -= 0.0005 * (discounts.get('snack', 0) + discounts.get('family', 0) + discounts.get('gift', 0))
    return {
        'profit': profit,
        'alloc': alloc,
        'demand': demands,
        'net': {'snack': net_s, 'family': net_f, 'gift': net_g},
        'final_prices': {'snack': fs, 'family': ff, 'gift': fg},
    }


def _optimize_daily_plan(obs, lambda_raw):
    std = _std_prices(obs)
    stock = obs.get('stock') or {}
    day = _int(obs.get('day'), 1)
    mode, suppressed, express_cap = _delivery_mode(obs)
    if day > _int((obs.get('market') or {}).get('holiday_delivery_day'), 28):
        suppressed = True
    express_mode = (mode == 'express')
    raw_supply = max(0.0, float(_raw_supply(obs)))
    gift_cap = _gift_cap(obs)
    if suppressed:
        gift_cap = 0
    prices_base = dict(std)
    if suppressed:
        prices_base['gift'] = std['gift']
    best = None
    for feature in PRODUCTS:
        for ds in DISCOUNT_GRID:
            for df in DISCOUNT_GRID:
                for dg in ([0] if suppressed else DISCOUNT_GRID):
                    discounts = {'snack': ds, 'family': df, 'gift': dg}
                    prices = dict(prices_base)
                    ev = _evaluate_cumulative_plan(obs, discounts, feature, prices, lambda_raw, raw_supply, gift_cap, express_mode)
                    p = ev['profit']
                    if best is None or p > best['profit'] + 1e-6:
                        best = {'profit': p, 'discounts': discounts, 'feature': feature, 'prices': prices, 'cum': ev, 'mode': mode, 'suppressed': suppressed, 'express_cap': express_cap}
    if best is None:
        best = {'profit': 0.0, 'discounts': {'snack': 0, 'family': 0, 'gift': 0}, 'feature': 'snack', 'prices': prices_base, 'mode': mode, 'suppressed': suppressed, 'express_cap': express_cap}
    daily = _evaluate_daily_plan(obs, best['discounts'], best['feature'], best['prices'], lambda_raw, _int(stock.get('raw_units'), 0), _int(stock.get('gift_boxes'), 0), express_cap, suppressed, express_mode)
    best['eval'] = daily
    best['delivery'] = 'express' if (mode == 'express' and _int(obs.get('reserved_freight'), 0) > 0) else 'standard'
    return best


def _choose_postseason(obs):
    std = _std_prices(obs)
    day = _int(obs.get('day'), 1)
    raw_supply = _float(_raw_supply(obs))
    recovery = max(0.0, _float((obs.get('contract') or {}).get('recovery_fen'), 0.0))
    r = _routine_level(obs)
    best = None
    grid = [0, 5, 10, 15, 20, 25, 30, 35, 40]
    for feature in ('snack', 'family', 'gift'):
        for ds in grid:
            for df in grid:
                discounts = {'snack': ds, 'family': df, 'gift': 100}
                prices = dict(std)
                prices['gift'] = std['gift']
                qs = 0.0
                qf = 0.0
                for t in range(day + 1, 43):
                    p = _predict_with_indices(obs, r, 0, discounts, feature, prices)
                    qs += max(0.0, p.get('snack', 0.0))
                    qf += max(0.0, p.get('family', 0.0))
                ns = _net_order(_final_price(std['snack'], ds), False)
                nf = _net_order(_final_price(std['family'], df), False)
                ms = ns - recovery
                mf = nf - 3.0 * recovery
                raw_need = qs + 3.0 * qf
                if raw_need <= raw_supply:
                    xs = qs
                    xf = qf
                elif ms >= mf:
                    xs = min(qs, raw_supply)
                    xf = min(qf, max(0.0, raw_supply - xs) / 3.0)
                else:
                    xf = min(qf, raw_supply / 3.0)
                    xs = min(qs, max(0.0, raw_supply - 3.0 * xf))
                profit = xs * ms + xf * mf
                if best is None or profit > best['profit'] + 1e-6:
                    best = {'profit': profit, 'discounts': discounts, 'feature': feature}
    out = {'prices_fen': {'snack': int(std['snack']), 'family': int(std['family']), 'gift': 10000000}}
    promos = {}
    if best:
        for p in ('snack', 'family'):
            d = _int(best['discounts'].get(p, 0), 0)
            if d > 0:
                promos[p] = {'discount_pct': int(_clip(d, 1, 100)), 'audience': 'all'}
    if promos:
        out['promotions'] = promos
    return out

def _evaluate_cumulative_plan(obs, discounts, feature, prices, lambda_raw, raw_supply, gift_cap, express_mode):
    day = _int(obs.get('day'), 1)
    market = obs.get('market') or {}
    holiday = _int(market.get('holiday_delivery_day'), 28)
    std = _std_prices(obs)
    stock = obs.get('stock') or {}
    boxes_now = max(0, _int(stock.get('gift_boxes'), 0))
    contract = obs.get('contract') or {}
    recovery = max(0.0, _float(contract.get('recovery_fen'), 0.0))
    r = _routine_level(obs)
    snack = 0.0
    family = 0.0
    gift = 0.0
    for t in range(day, 43):
        g = _gift_level(obs, t)
        p = _predict_with_indices(obs, r, g, discounts, feature, prices)
        snack += max(0.0, p.get('snack', 0.0))
        family += max(0.0, p.get('family', 0.0))
        if t <= holiday:
            gift += max(0.0, p.get('gift', 0.0))
    gift = min(gift, max(0.0, float(gift_cap)))
    gift_existing = min(gift, float(boxes_now))
    gift_new = max(0.0, gift - gift_existing)
    fs = _final_price(prices.get('snack', std['snack']), discounts.get('snack', 0))
    ff = _final_price(prices.get('family', std['family']), discounts.get('family', 0))
    fg = _final_price(prices.get('gift', std['gift']), discounts.get('gift', 0))
    net_s = _net_order(fs, express_mode)
    net_f = _net_order(ff, express_mode)
    net_g = _net_order(fg, express_mode)
    free_left, paid_left = _free_shells_left(obs)
    if gift_new > 0:
        free_use = min(gift_new, float(max(0, free_left)))
        paid_use = max(0.0, gift_new - free_use)
        box_cost_avg = (780.0 * free_use + 360.0 * paid_use) / max(1.0, gift_new)
    else:
        box_cost_avg = 780.0
    raw_left = max(0.0, float(raw_supply))
    profit = gift_existing * net_g
    candidates = []
    if snack > 0:
        candidates.append(('snack', net_s - recovery, 1.0, snack, net_s - recovery))
    if family > 0:
        candidates.append(('family', (net_f - 3.0 * recovery) / 3.0, 3.0, family, net_f - 3.0 * recovery))
    if gift_new > 0:
        candidates.append(('gift_new', (net_g - box_cost_avg - 5.0 * recovery) / 5.0, 5.0, gift_new, net_g - box_cost_avg - 5.0 * recovery))
    candidates.sort(key=lambda x: -x[1])
    alloc = {'snack': 0.0, 'family': 0.0, 'gift_new': 0.0}
    for name, per_raw, raw_each, demand, unit_profit in candidates:
        if per_raw <= 0.0 or raw_left <= 0.0:
            continue
        units = min(demand, raw_left / raw_each)
        if units <= 0.0:
            continue
        alloc[name] = units
        raw_left -= units * raw_each
        profit += units * unit_profit
    profit -= 0.0005 * (discounts.get('snack', 0) + discounts.get('family', 0) + discounts.get('gift', 0))
    return {
        'profit': profit,
        'alloc': alloc,
        'demand': {'snack': snack, 'family': family, 'gift': gift, 'gift_existing': gift_existing, 'gift_new': gift_new},
        'net': {'snack': net_s, 'family': net_f, 'gift': net_g},
        'final_prices': {'snack': fs, 'family': ff, 'gift': fg},
    }

def _choose_assignment(obs, cash_fen):
    if _int(obs.get('day'), 1) != 1:
        return None, 0, 0, 0.0, 0.0
    contract = obs.get('contract') or {}
    offer = contract.get('assignment_offer') or {}
    if not offer:
        return None, 0, 0, 0.0, 0.0
    eligible = offer.get('eligible_lots') or {}
    lot_caps = offer.get('lot_capacity') or {}
    unit_fen = _int(contract.get('unit_fen'), 0)
    recovery = _int(contract.get('recovery_fen'), 0)
    min_bid = _int(offer.get('min_bid_fen'), 0)
    fixed = _int(offer.get('fixed_fee_fen'), 0)
    band = _int(offer.get('processor_interest_band'), 0)
    cap_total = _int(offer.get('capacity'), 0)
    if cap_total <= 0:
        return None, 0, 0, 0.0, 0.0
    gross_saving = unit_fen - recovery
    if gross_saving <= 0:
        return None, 0, 0, 0.0, 0.0
    max_fee = gross_saving - max(10, int(gross_saving * 0.08))
    if max_fee < min_bid:
        return None, 0, 0, 0.0, 0.0
    surplus, need, supply, totals = _projected_surplus(obs, safety=1.04, routine_disc=10)
    if surplus < 30:
        return None, 0, 0, 0.0, 0.0
    target = min(float(cap_total), surplus * 0.90)
    if target < 30:
        return None, 0, 0, 0.0, 0.0
    lots = []
    for k in ('29', '22', '15', '8', '1'):
        elig = _int(eligible.get(k), 0)
        lc = _int(lot_caps.get(k), 0)
        use = min(elig, lc)
        if use > 0:
            lots.append((k, use))
    chosen = {}
    remaining = int(target)
    for k, use in lots:
        if remaining <= 0:
            break
        take = min(use, remaining)
        if take > 0:
            chosen[k] = int(take)
            remaining -= take
    total_req = sum(chosen.values())
    if total_req <= 0:
        return None, 0, 0, 0.0, 0.0
    frac = _clip(0.55 + 0.10 * band, 0.50, 0.90)
    bid = min_bid + int(round((max_fee - min_bid) * frac))
    bid = _clip(bid, min_bid, max_fee)
    if bid <= 0:
        return None, 0, 0, 0.0, 0.0
    accepted_cap = min(total_req, cap_total)
    max_spend = fixed + bid * accepted_cap
    budget_cap = max(0, _int(cash_fen) - 2_000_000)
    if max_spend > budget_cap:
        allowed = max(0, (budget_cap - fixed) // max(1, bid))
        allowed = min(allowed, cap_total)
        if allowed <= 0:
            return None, 0, 0, 0.0, 0.0
        chosen2 = {}
        rem = allowed
        for k, use in lots:
            if rem <= 0:
                break
            take = min(use, rem)
            if take > 0:
                chosen2[k] = int(take)
                rem -= take
        chosen = chosen2
        total_req = sum(chosen.values())
        accepted_cap = min(total_req, cap_total)
        max_spend = fixed + bid * accepted_cap
    margin = gross_saving - bid
    expected_win = accepted_cap * 0.75
    if margin <= 0 or margin * expected_win < fixed * 0.5:
        return None, 0, 0, 0.0, 0.0
    return chosen, bid, max_spend, float(total_req), float(expected_win)

def _choose_reserves(obs, cash_available, plan, lambda_raw, assignment_expected_units=0):
    market = obs.get('market') or {}
    exchange = market.get('exchange') or {}
    std = _std_prices(obs)
    stock = obs.get('stock') or {}
    boxes = _int(stock.get('gift_boxes'), 0)
    day = _int(obs.get('day'), 1)
    holiday = _int(market.get('holiday_delivery_day'), 28)
    std_days = _int(market.get('standard_days'), 4)
    discounts = plan.get('discounts') or {}
    feature = plan.get('feature') or 'none'
    prices = plan.get('prices') or std
    suppressed = bool(plan.get('suppressed', False))
    raw_supply_after = max(0.0, _float(_raw_supply(obs)) - _float(assignment_expected_units))
    shell_supply_now = _float(_shell_supply(obs))
    cap_now = _int(market.get('assembly_capacity'), 0)
    hist = STATE.get('capacity_hist') or []
    cap_est = max(cap_now, int(sum(hist[-7:]) / float(len(hist[-7:])))) if hist else cap_now
    days_to_holiday = max(0, holiday - day + 1)
    _raw, totals = _project_demand(obs, discounts=discounts, feature=feature, prices=prices, horizon=42, gift_cap=None)
    total_gift = float((totals or {}).get('gift', 0.0))
    routine_raw = float((totals or {}).get('snack', 0.0)) + 3.0 * float((totals or {}).get('family', 0.0))
    max_gift_by_assembly = boxes + cap_est * days_to_holiday
    max_gift_by_raw = boxes + max(0.0, raw_supply_after - routine_raw) / 5.0
    potential_gift = min(total_gift, float(max_gift_by_assembly), max(0.0, max_gift_by_raw))
    shell_deficit = max(0, int(math.ceil(potential_gift - boxes - shell_supply_now)))
    reserves = {}
    fx = exchange.get('shell') or {}
    shell_units = _int(fx.get('units'), 0)
    shell_floor = _int(fx.get('floor_fen'), 0)
    if (not suppressed) and shell_deficit > 0 and shell_units > 0:
        fp_gift = _final_price(prices.get('gift', std['gift']), discounts.get('gift', 0))
        net_g = _net_order(fp_gift, False)
        max_shell_value = net_g - 5.0 * lambda_raw - 360.0 - 120.0
        if max_shell_value > shell_floor:
            wanted = min(shell_units, int(math.ceil(shell_deficit * 0.80)))
            spread = max(0, int(max_shell_value) - shell_floor)
            bid = shell_floor + max(1, int(spread * 0.45))
            bid = min(bid, max(shell_floor, int(max_shell_value) - 1))
            if bid > 0 and wanted > 0:
                reserves['shell'] = {'units': int(wanted), 'bid_fen': int(bid)}
    shell_added = _int((reserves.get('shell') or {}).get('units'), 0)
    gift_cap_after = min(total_gift, float(boxes) + shell_supply_now + shell_added, float(max_gift_by_assembly))
    raw_need_after, _ = _project_demand(obs, discounts=discounts, feature=feature, prices=prices, horizon=42, gift_cap=gift_cap_after)
    raw_deficit = max(0.0, raw_need_after - raw_supply_after)
    fr = exchange.get('raw') or {}
    raw_units_offer = _int(fr.get('units'), 0)
    raw_floor = _int(fr.get('floor_fen'), 0)
    raw_due = _int(fr.get('due_day'), 42)
    if raw_deficit > 1.0 and raw_units_offer > 0 and raw_due <= 42 and (not suppressed):
        max_raw_value = min(lambda_raw - 120.0, _retail_raw_value(obs) - 150.0)
        if max_raw_value > raw_floor:
            wanted = min(raw_units_offer, int(math.ceil(raw_deficit * 0.85)))
            spread = max(0, int(max_raw_value) - raw_floor)
            bid = raw_floor + max(1, int(spread * 0.40))
            bid = min(bid, max(raw_floor, int(max_raw_value) - 1))
            if bid > 0 and wanted > 0:
                reserves['raw'] = {'units': int(wanted), 'bid_fen': int(bid)}
    ff = exchange.get('freight') or {}
    freight_units = _int(ff.get('units'), 0)
    freight_floor = _int(ff.get('floor_fen'), 0)
    freight_due = _int(ff.get('due_day'), 99)
    need_express = (freight_due <= holiday) and (freight_due + std_days > holiday)
    if need_express and freight_units > 0:
        pred_due = _predict_with_indices(obs, _routine_level(obs), _gift_level(obs, freight_due), discounts, feature, prices)
        gift_due = max(0.0, float(pred_due.get('gift', 0.0)))
        if gift_due > 0.2:
            fp_gift = _final_price(prices.get('gift', std['gift']), discounts.get('gift', 0))
            max_slot_value = max(0.0, _net_order(fp_gift, True) - 5.0 * lambda_raw - 780.0 - 120.0)
            if max_slot_value > freight_floor:
                wanted = min(freight_units, max(1, int(math.ceil(gift_due * 1.25))))
                spread = max(0, int(max_slot_value) - freight_floor)
                bid = freight_floor + max(1, int(spread * 0.35))
                bid = min(bid, max(freight_floor, int(max_slot_value) - 1))
                if bid > 0 and wanted > 0:
                    reserves['freight'] = {'units': int(wanted), 'bid_fen': int(bid)}
    priority = ['shell', 'raw', 'freight']
    if len(reserves) > 1:
        priority = sorted(reserves.keys(), key=lambda k: (-(reserves[k]['bid_fen'] * reserves[k]['units']), k))
    fitted = _fit_reserves(reserves, cash_available, priority)
    prio = [k for k in priority if k in fitted]
    return fitted, prio


def _choose_wholesale(obs, lambda_raw):
    contract = obs.get('contract') or {}
    offer = contract.get('offer') or {}
    if not offer:
        return 0, 0
    offered = max(0, _int(offer.get('units'), 0))
    if offered <= 0:
        return 0, 0
    low = max(0, _int(offer.get('low_fen'), 0))
    high = max(0, _int(offer.get('high_fen'), 0))
    if high_cap_val := (_int(offer.get('high_capacity'), 0) + _int(offer.get('low_capacity'), 0)):
        pass
    else:
        return 0, 0
    if high <= min(lambda_raw, _retail_raw_value(obs)) + 1.0:
        return 0, 0
    std = _std_prices(obs)
    gc = _gift_cap(obs)
    need, _totals = _project_demand(obs, discounts={'snack': 10, 'family': 10, 'gift': 0}, feature='none', prices=std, horizon=42, gift_cap=gc)
    surplus = max(0.0, _float(_raw_supply(obs)) - float(need) * 1.05)
    retail_val = _retail_raw_value(obs)
    if surplus <= 1.0 and high <= retail_val * 1.15:
        return 0, 0
    max_units = offered if surplus <= 1.0 else min(offered, int(math.ceil(surplus * 1.15)))
    if max_units <= 0:
        return 0, 0
    floor = max(0, int(math.floor(min(lambda_raw, _retail_raw_value(obs)))) + 1)
    floor = min(floor, high)
    if floor <= 0:
        floor = 1
    return int(max_units), int(floor)


def _optimize_daily_plan(obs, lambda_raw):
    std = _std_prices(obs)
    stock = obs.get('stock') or {}
    day = _int(obs.get('day'), 1)
    market = obs.get('market') or {}
    holiday = _int(market.get('holiday_delivery_day'), 28)
    mode, suppressed, express_cap = _delivery_mode(obs)
    if day > holiday:
        suppressed = True
    express_mode = (mode == 'express')
    raw_supply = max(0.0, float(_raw_supply(obs)))
    gift_cap = _gift_cap(obs)
    if suppressed:
        gift_cap = 0
    prices_base = dict(std)
    if suppressed:
        prices_base['gift'] = std['gift']
    if express_mode:
        prices_base['snack'] = 10000000
        prices_base['family'] = 10000000
    best = None
    for feature in PRODUCTS:
        for ds in DISCOUNT_GRID:
            for df in DISCOUNT_GRID:
                for dg in ([0] if suppressed else DISCOUNT_GRID):
                    discounts = {'snack': ds, 'family': df, 'gift': dg}
                    prices = dict(prices_base)
                    ev = _evaluate_cumulative_plan(obs, discounts, feature, prices, lambda_raw, raw_supply, gift_cap, express_mode)
                    p = ev['profit']
                    if best is None or p > best['profit'] + 1e-6:
                        best = {'profit': p, 'discounts': discounts, 'feature': feature, 'prices': prices, 'cum': ev, 'mode': mode, 'suppressed': suppressed, 'express_cap': express_cap}
    if best is None:
        best = {'profit': 0.0, 'discounts': {'snack': 0, 'family': 0, 'gift': 0}, 'feature': 'snack', 'prices': prices_base, 'mode': mode, 'suppressed': suppressed, 'express_cap': express_cap}
    daily = _evaluate_daily_plan(obs, best['discounts'], best['feature'], best['prices'], lambda_raw, _int(stock.get('raw_units'), 0), _int(stock.get('gift_boxes'), 0), express_cap, suppressed, express_mode)
    best['eval'] = daily
    best['delivery'] = 'express' if (mode == 'express' and _int(obs.get('reserved_freight'), 0) > 0) else 'standard'
    return best


def _gift_level(obs, t):
    market = obs.get('market') or {}
    holiday = _int(market.get('holiday_delivery_day'), 28)
    if t > holiday:
        return 0.0
    day = _int(obs.get('day'), 1)
    gi = _int(market.get('gift_interest_index'), 0)
    gp = _int(market.get('gift_pipeline_index'), 0)
    ge = STATE.get('gift_ema')
    if ge is None:
        ge = 0.0
    off = t - day
    if off <= 2:
        v = max(float(gi), 0.5 * float(gp), 0.6 * float(ge))
    elif off <= 8:
        v = max(0.6 * float(gi), float(gp), 0.6 * float(ge))
    else:
        v = max(0.5 * float(gi), 0.85 * float(gp), 0.55 * float(ge))
    return max(0.0, v)


def _gift_cap(obs):
    market = obs.get('market') or {}
    stock = obs.get('stock') or {}
    boxes = _int(stock.get('gift_boxes'), 0)
    shells = _shell_supply(obs)
    day = _int(obs.get('day'), 1)
    holiday = _int(market.get('holiday_delivery_day'), 28)
    days_left = max(0, holiday - day + 1)
    exchange = market.get('exchange') or {}
    shell_offer = _int((exchange.get('shell') or {}).get('units'), 0)
    purch_days = max(0, holiday - day - 2)
    purchasable = int(shell_offer * min(purch_days, 20) * 0.5)
    by_shell = boxes + shells + purchasable
    cap = _int(market.get('assembly_capacity'), 0)
    hist = STATE.get('capacity_hist') or []
    if hist:
        cap = max(cap, int(sum(hist[-7:]) / float(len(hist[-7:]))))
    by_assembly = boxes + int(cap * days_left)
    if by_assembly <= 0:
        return by_shell
    return max(boxes, min(by_shell, by_assembly))


def _choose_wholesale(obs, lambda_raw):
    contract = obs.get('contract') or {}
    offer = contract.get('offer') or {}
    if not offer:
        return 0, 0
    offered = max(0, _int(offer.get('units'), 0))
    if offered <= 0:
        return 0, 0
    capacity = max(0, _int(offer.get('high_capacity'), 0)) + max(0, _int(offer.get('low_capacity'), 0))
    if capacity <= 0:
        return 0, 0
    high = max(0, _int(offer.get('high_fen'), 0))
    if high <= min(lambda_raw, _retail_raw_value(obs)) + 1.0:
        return 0, 0
    floor = max(0, int(math.floor(min(lambda_raw, _retail_raw_value(obs)))) + 1)
    if floor > high:
        return 0, 0
    if floor <= 0:
        floor = 1
    return int(offered), int(floor)


def _projected_surplus(obs, safety=1.15, routine_disc=10):
    std = _std_prices(obs)
    gc = _gift_cap(obs)
    need, totals = _project_demand(obs, discounts={}, feature='none', prices=std, gift_cap=gc)
    supply = _float(_raw_supply(obs))
    sf = max(1.0, _float(safety))
    surplus = supply - need * sf
    return max(0.0, surplus), need, supply, totals


def _choose_assignment(obs, cash_fen):
    if _int(obs.get('day'), 1) != 1:
        return None, 0, 0, 0.0, 0.0
    contract = obs.get('contract') or {}
    offer = contract.get('assignment_offer') or {}
    if not offer:
        return None, 0, 0, 0.0, 0.0
    eligible = offer.get('eligible_lots') or {}
    lot_caps = offer.get('lot_capacity') or {}
    unit_fen = _int(contract.get('unit_fen'), 0)
    recovery = _int(contract.get('recovery_fen'), 0)
    min_bid = _int(offer.get('min_bid_fen'), 0)
    fixed = _int(offer.get('fixed_fee_fen'), 0)
    band = _int(offer.get('processor_interest_band'), 0)
    cap_total = _int(offer.get('capacity'), 0)
    if cap_total <= 0:
        return None, 0, 0, 0.0, 0.0
    lot_list = []
    for k in ('29', '22', '15', '8', '1'):
        use = min(_int(eligible.get(k), 0), _int(lot_caps.get(k), 0))
        if use > 0:
            lot_list.append((k, use))
    total_lot_cap = sum(u for _, u in lot_list)
    max_assignable = min(cap_total, total_lot_cap)
    if max_assignable <= 0:
        return None, 0, 0, 0.0, 0.0
    std = _std_prices(obs)
    supply = _float(_raw_supply(obs))
    gc = _gift_cap(obs)
    need, _totals = _project_demand(obs, discounts={}, feature='none', prices=std, gift_cap=gc)
    retail_val = _retail_raw_value(obs)
    surplus_saving = float(unit_fen - recovery)
    tight_saving = float(unit_fen - retail_val * 0.95)
    safe_surplus = max(0.0, supply - need * 1.15)
    if tight_saving > min_bid:
        target = max_assignable
    elif surplus_saving > min_bid and safe_surplus >= 30:
        target = min(max_assignable, int(safe_surplus))
    else:
        return None, 0, 0, 0.0, 0.0
    if target < 30:
        return None, 0, 0, 0.0, 0.0
    safe_q = int(min(float(target), safe_surplus))
    if safe_q >= target:
        worst_saving = surplus_saving
    else:
        worst_saving = min(surplus_saving, tight_saving)
    if worst_saving <= min_bid:
        if surplus_saving > min_bid and safe_q >= 30:
            target = safe_q
            worst_saving = surplus_saving
        else:
            return None, 0, 0, 0.0, 0.0
    max_fee = worst_saving - max(20.0, worst_saving * 0.10)
    if max_fee < min_bid:
        return None, 0, 0, 0.0, 0.0
    agg = _clip(0.55 + 0.12 * band, 0.50, 0.85)
    bid = min_bid + int(round((max_fee - min_bid) * agg))
    bid = int(_clip(bid, min_bid, max_fee))
    if bid <= 0:
        return None, 0, 0, 0.0, 0.0
    margin = worst_saving - bid
    expected_win = min(float(target), float(cap_total)) * 0.60
    if margin <= 0 or margin * expected_win < fixed * 0.5:
        return None, 0, 0, 0.0, 0.0
    chosen = {}
    remaining = int(target)
    for k, use in lot_list:
        if remaining <= 0:
            break
        take = min(use, remaining)
        if take > 0:
            chosen[k] = int(take)
            remaining -= take
    total_req = sum(chosen.values())
    if total_req <= 0:
        return None, 0, 0, 0.0, 0.0
    accepted_cap = min(total_req, cap_total)
    max_spend = fixed + bid * accepted_cap
    budget_cap = max(0, _int(cash_fen) - 2_000_000)
    if max_spend > budget_cap:
        allowed = max(0, (budget_cap - fixed) // max(1, bid))
        if allowed <= 0:
            return None, 0, 0, 0.0, 0.0
        chosen2 = {}
        rem = allowed
        for k, use in lot_list:
            if rem <= 0:
                break
            take = min(use, rem)
            if take > 0:
                chosen2[k] = int(take)
                rem -= take
        chosen = chosen2
        total_req = sum(chosen.values())
        accepted_cap = min(total_req, cap_total)
        max_spend = fixed + bid * accepted_cap
    if total_req <= 0:
        return None, 0, 0, 0.0, 0.0
    return chosen, bid, max_spend, float(total_req), float(accepted_cap * 0.60)


def _choose_box_run(obs, plan, lambda_raw):
    day = _int(obs.get('day'), 1)
    market = obs.get('market') or {}
    holiday = _int(market.get('holiday_delivery_day'), 28)
    if plan.get('suppressed') or day >= holiday:
        return 0
    stock = obs.get('stock') or {}
    capacity = _int(market.get('assembly_capacity'), 0)
    hist = STATE.get('capacity_hist') or []
    if hist:
        capacity = max(capacity, int(sum(hist[-7:]) / float(len(hist[-7:]))))
    if capacity <= 0:
        return 0
    shells = _int(stock.get('shells'), 0)
    if shells <= 0:
        return 0
    std = _std_prices(obs)
    future_disc = {'snack': 0, 'family': 0, 'gift': 0}
    future_prices = dict(std)
    ev = plan.get('eval') or {}
    raw_used_today = _float(ev.get('raw_used'), 0.0)
    stock_raw = _int(stock.get('raw_units'), 0)
    raw_cap_today = max(0, int(math.floor((stock_raw - raw_used_today * 1.05) / 5.0)))
    routine_raw_holiday = 0.0
    for t in range(day, holiday + 1):
        p = _predict_with_indices(obs, _routine_level(obs), _gift_level(obs, t), future_disc, 'none', future_prices)
        routine_raw_holiday += max(0.0, p.get('snack', 0.0)) + 3.0 * max(0.0, p.get('family', 0.0))
    raw_cap_total = max(0, int(math.floor((_raw_by_holiday(obs) - routine_raw_holiday * 1.10 - 80.0) / 5.0)))
    raw_cap = min(raw_cap_today, raw_cap_total)
    if raw_cap <= 0:
        return 0
    boxes = _int(stock.get('gift_boxes'), 0)
    gift_sold_today = int(math.ceil(_float((ev.get('sold') or {}).get('gift'), 0.0)))
    boxes_after = max(0, boxes - gift_sold_today)
    net_g_std = _net_order(std['gift'], False)
    free_left, paid_left = _free_shells_left(obs)
    affordable = 0
    if net_g_std - 5.0 * lambda_raw - 780.0 > 0:
        affordable = free_left
        if net_g_std - 5.0 * lambda_raw - 360.0 > 0:
            affordable += paid_left
    elif net_g_std - 5.0 * lambda_raw - 360.0 > 0:
        affordable = paid_left
    if affordable <= 0:
        return 0
    std_days = _int(market.get('standard_days'), 4)
    inbound = obs.get('inbound') or {}
    ex_freight = (market.get('exchange') or {}).get('freight') or {}
    ex_due = _int(ex_freight.get('due_day'), -1)
    ex_units = _int(ex_freight.get('units'), 0)
    expected_buy = max(0, int(ex_units * 0.70)) if ex_due > day else 0
    sales = []
    for t in range(day + 1, holiday + 1):
        g = max(0.0, _predict_gift_for_day(obs, t, future_disc, 'gift', future_prices))
        if t + std_days <= holiday:
            sales.append(g * 1.10)
        else:
            slots = 0
            entry = inbound.get(str(t))
            if isinstance(entry, dict):
                slots += _int(entry.get('freight'), 0)
            if t == ex_due:
                slots += expected_buy
            sales.append(min(g, float(slots)) * 1.10)
    needed = 0.0
    cum_sales = 0.0
    cap_eff = max(1, int(capacity * 0.85))
    for k, s in enumerate(sales, start=1):
        cum_sales += s
        shortfall = cum_sales - boxes_after - cap_eff * (k - 1)
        if shortfall > needed:
            needed = shortfall
    if needed <= 0:
        return 0
    pack = int(math.ceil(needed))
    pack = min(pack, capacity, shells, raw_cap, affordable)
    return max(0, int(pack))


def _choose_postseason(obs):
    std = _std_prices(obs)
    day = _int(obs.get('day'), 1)
    raw_supply = _float(_raw_supply(obs))
    recovery = max(0.0, _float((obs.get('contract') or {}).get('recovery_fen'), 0.0))
    r = _routine_level(obs)
    best = None
    grid = [0, 5, 10, 15, 20, 25, 30, 35, 40]
    for feature in ('snack', 'family', 'gift'):
        for ds in grid:
            for df in grid:
                discounts = {'snack': ds, 'family': df, 'gift': 0}
                prices = dict(std)
                qs = 0.0
                qf = 0.0
                for t in range(day + 1, 43):
                    p = _predict_with_indices(obs, r, 0, discounts, feature, prices)
                    qs += max(0.0, p.get('snack', 0.0))
                    qf += max(0.0, p.get('family', 0.0))
                ns = _net_order(_final_price(std['snack'], ds), False)
                nf = _net_order(_final_price(std['family'], df), False)
                ms = ns - recovery
                mf = nf - 3.0 * recovery
                raw_need = qs + 3.0 * qf
                if raw_need <= raw_supply:
                    xs, xf = qs, qf
                elif ms >= mf:
                    xs = min(qs, raw_supply)
                    xf = min(qf, max(0.0, raw_supply - xs) / 3.0)
                else:
                    xf = min(qf, raw_supply / 3.0)
                    xs = min(qs, max(0.0, raw_supply - 3.0 * xf))
                profit = xs * ms + xf * mf
                if best is None or profit > best['profit'] + 1e-6:
                    best = {'profit': profit, 'discounts': discounts, 'feature': feature}
    out = {'prices_fen': {'snack': int(std['snack']), 'family': int(std['family']), 'gift': int(std['gift'])}}
    promos = {}
    if best:
        for prod in ('snack', 'family'):
            d = _int(best['discounts'].get(prod, 0), 0)
            if d > 0:
                promos[prod] = {'discount_pct': int(_clip(d, 1, 100)), 'audience': 'all'}
    if promos:
        out['promotions'] = promos
    return out
