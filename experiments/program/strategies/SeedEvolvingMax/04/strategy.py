# -*- coding: utf-8 -*-
"""Adaptive national fan sales policy (Python standard library only)."""

STATE = {}
YUAN = 100
TRIAL6 = {'江苏', '安徽', '浙江', '广东', '湖北', '四川'}


def fresh_state():
    return {
        'last_week': 0,
        'receipts': {},
        'research': None,
        'cum': {},
        'opening': {},
        'price_snapshot': {},
        'warm_hist': {},
        'credit_bad': {},
    }


def as_int(x, default=0):
    try:
        return int(x)
    except Exception:
        return default


def as_float(x, default=0.0):
    try:
        return float(x)
    except Exception:
        return default


def split_key(key):
    text = str(key)
    if '/' in text:
        return text.split('/', 1)
    return text, ''


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def channel_kind(name):
    s = str(name)
    if '核心' in s or '专区' in s:
        return 'premium'
    if '县域' in s:
        return 'county'
    if '到家' in s or '同城' in s:
        return 'home'
    if '连锁' in s:
        return 'chain'
    if '内容' in s:
        return 'content'
    if '家电' in s:
        return 'appliance'
    if '综合' in s or '商城' in s or '旗舰' in s:
        return 'mall'
    return 'online'


def pool_type(stock_key, channel_name=''):
    s = str(stock_key)
    if '县域' in s:
        return 'county'
    if '连锁' in s:
        return 'chain'
    c = channel_kind(channel_name)
    if c == 'county':
        return 'county'
    if c in ('chain', 'home', 'premium'):
        return 'chain'
    return 'ecom'


def decide(observation):
    try:
        return decide_safe(observation or {})
    except Exception:
        try:
            return emergency_action(observation if isinstance(observation, dict) else {})
        except Exception:
            return {}


def decide_safe(o):
    if not STATE:
        STATE.update(fresh_state())
    w = max(1, as_int(o.get('week'), as_int(o.get('round'), 1)))
    total = max(w, as_int(o.get('weeks'), as_int(o.get('rounds'), 53)))
    if STATE.get('last_week', 0) > w or (w == 1 and STATE.get('last_week', 0) > 1):
        STATE.clear()
        STATE.update(fresh_state())
    STATE['last_week'] = w

    stocks = o.get('stocks') or {}
    outlets = o.get('outlets') or {}
    terms = o.get('retail_terms') or {}
    media = o.get('media') or {}
    pop = o.get('provinces') or {}
    warm = o.get('warm_outlook') or {}
    cash = max(0, as_int(o.get('cash_fen')))
    media_left = max(0, as_int(o.get('media_budget_fen'), 10**12))
    receipt = o.get('last_receipt') or {}

    rw = as_int(receipt.get('week'), 0)
    receipts = STATE['receipts']
    if rw > 0 and rw not in receipts:
        rec = {}
        for field in ('signed_by_channel', 'signed_gross_fen', 'signed_channel_fee_fen',
                      'sold_units', 'refunded_units', 'refund_fen', 'payout_fen',
                      'media_contacts', 'media_requested', 'media_paid_fen',
                      'wholesale_sold_units'):
            value = receipt.get(field)
            rec[field] = dict(value or {}) if isinstance(value, dict) else {}
        receipts[rw] = rec
        for cp, settlement in (receipt.get('credit_settlement') or {}).items():
            if isinstance(settlement, dict):
                written = max(0, as_int(settlement.get('written_off_fen')))
                if written > 0:
                    bad = STATE.setdefault('credit_bad', {})
                    bad[cp] = bad.get(cp, 0) + written
        cum = STATE['cum']
        for field in ('signed_by_channel', 'signed_gross_fen', 'signed_channel_fee_fen',
                      'refunded_units', 'refund_fen', 'media_paid_fen'):
            target = cum.setdefault(field, {})
            for key, value in rec[field].items():
                target[key] = as_int(target.get(key)) + as_int(value)

    STATE['opening'][w] = {
        sk: (max(0, as_int(sx.get('free_units'))), max(0, as_int(sx.get('in_transit_units'))))
        for sk, sx in stocks.items() if isinstance(sx, dict)
    }
    STATE['price_snapshot'][w] = {
        rk: max(0, as_int(t.get('price_fen'))) for rk, t in terms.items() if isinstance(t, dict)
    }

    research = o.get('market_research')
    if isinstance(research, dict) and research.get('by_province'):
        STATE['research'] = research
    research = STATE.get('research') or {}

    provinces = set(pop) | {split_key(k)[0] for k in stocks}
    provinces |= {split_key(k)[0] for k in terms}
    provinces = {p for p in provinces if p}

    macro = 1.0
    indicators = o.get('macro_indicators') or []
    if indicators:
        value = as_float(indicators[-1].get('value'), 100.0)
        macro = clamp(0.75 + 0.0025 * value, 0.75, 1.15)

    def province_research(p):
        data = ((research.get('by_province') or {}).get(p) or {})
        aware = 0.30 if p in TRIAL6 else 0.10
        brand = data.get('brand_awareness') or {}
        sample_n = as_int(brand.get('sample_n'))
        if sample_n > 0:
            aware = clamp(as_float(brand.get('recognized_n')) / sample_n, 0.0, 1.0)
        layers = data.get('layers') or {}
        samples = 0
        quiet = 0.0
        visits = {}
        for layer in layers.values():
            if not isinstance(layer, dict):
                continue
            n = max(0, as_int(layer.get('sample_size')))
            samples += n
            quiet += max(0, as_int(layer.get('quiet_premium_chosen')))
            for entry, count in (layer.get('channel_visits') or {}).items():
                kind = channel_kind(entry)
                visits[kind] = visits.get(kind, 0) + max(0, as_int(count))
        quiet_rate = quiet / samples if samples else 0.35
        visit_rates = {k: v / samples for k, v in visits.items()} if samples else {}
        return {'aware': aware, 'quiet': quiet_rate, 'visits': visit_rates, 'has': samples > 0}

    for p in provinces:
        if p in warm:
            STATE.setdefault('warm_hist', {}).setdefault(p, []).append((w, clamp(as_float(warm.get(p)), 0.0, 1.0)))

    def warm_probability(p):
        value = as_float(warm.get(p, -1.0), -1.0)
        if value >= 0:
            return clamp(value, 0.0, 1.0)
        hist = STATE.get('warm_hist', {}).get(p) or []
        return hist[-1][1] if hist else 0.30

    rdata = {p: province_research(p) for p in provinces}

    def season(p):
        probability = clamp(as_float(warm.get(p, 0.30)), 0.0, 1.0)
        return clamp((0.55 + 1.30 * probability) * macro, 0.35, 2.25)

    pop_values = [max(0.01, as_float(v)) for v in pop.values()]
    pop_ref = sorted(pop_values)[len(pop_values) // 2] if pop_values else 30_000_000.0
    pop_ref = max(1.0, pop_ref)

    def province_scale(p):
        population = max(0.01, as_float(pop.get(p, pop_ref)))
        return clamp((population / pop_ref) ** 0.70, 0.22, 2.30)

    # Last three published receipt weeks, including zeros for omitted channels.
    recent_weeks = sorted(receipts.keys(), reverse=True)[:3]
    recent_weeks = [x for x in recent_weeks if x < w]

    def history(key, field='signed_by_channel'):
        values = []
        for rw in recent_weeks:
            values.append(as_int((receipts.get(rw, {}).get(field) or {}).get(key)))
        return values

    def history_mean(key, field='signed_by_channel'):
        values = history(key, field)
        return sum(values) / len(values) if values else 0.0

    # Organize retail entries by stock pool and province.
    channels = []
    for rk, term in terms.items():
        p, channel = split_key(rk)
        sk = term.get('stock') or (p + '/' + ('县域' if channel_kind(channel) == 'county' else
                                               ('连锁' if channel_kind(channel) in ('chain', 'home', 'premium') else '电商')))
        typ = pool_type(sk, channel)
        channels.append({'key': rk, 'p': p, 'channel': channel, 'kind': channel_kind(channel),
                         'stock': sk, 'typ': typ, 'term': term})

    # ---- Sign all available candidates; list in economically screened batches ----
    sign_actions = {}
    list_caps = {}
    for ok, ox in outlets.items():
        p, typ = split_key(ok)
        cap_sign = max(0, as_int(ox.get('remaining_candidates')))
        if 'new_order_limit' in ox:
            cap_sign = min(cap_sign, max(0, as_int(ox.get('new_order_limit'))))
        sign_q = cap_sign if w <= total - 10 else 0
        if sign_q:
            sign_actions[ok] = sign_q
        listed = max(0, as_int(ox.get('listed')))
        signed = max(listed, as_int(ox.get('signed')))
        pending = max(0, as_int(ox.get('pending_listing')))
        list_caps[ok] = max(0, signed - listed - pending)

    def unit_margin(p, typ):
        prices = []
        fees = []
        for c in channels:
            if c['p'] == p and c['typ'] == typ:
                t = c['term']
                prices.append(max(0, as_int(t.get('price_fen'), 27900)))
                fees.append(max(0, as_int(t.get('fee_fen'))))
        price = sum(prices) / len(prices) if prices else 27900.0
        fee = sum(fees) / len(fees) if fees else 2500.0
        cost = 15400
        for sk, sx in stocks.items():
            if split_key(sk)[0] == p and pool_type(sk) == typ:
                cost = max(1, as_int(sx.get('unit_price_fen'), 15400))
                break
        # Allow for returns/refunds and small order-level adjustments.
        return max(800.0, price - fee - cost - 0.055 * price)

    forced_withdraw = {}
    display_before = 0
    for ok, ox in outlets.items():
        display_before += max(0, as_int(ox.get('listed'))) * max(0, as_int(ox.get('display_fee_fen')))
    if display_before > cash:
        deficit = display_before - cash
        weak_order = []
        for ok, ox in outlets.items():
            p, typ = split_key(ok)
            sales = 0.0
            for c in channels:
                if c['p'] == p and c['typ'] == pool_type(ok):
                    sales += history_mean(c['key'])
            weak_order.append((sales / max(1, as_int(ox.get('listed'))), ok))
        weak_order.sort()
        for sales, ok in weak_order:
            ox = outlets[ok]
            fee = max(0, as_int(ox.get('display_fee_fen')))
            listed = max(0, as_int(ox.get('listed')))
            if fee <= 0 or listed <= 0:
                continue
            q = min(listed, (deficit + fee - 1) // fee)
            if q > 0:
                forced_withdraw[ok] = q
                deficit -= q * fee
            if deficit <= 0:
                break

    list_wants = {}
    list_score = {}
    for ok, cap in list_caps.items():
        if cap <= 0 or w > total - 9 or forced_withdraw.get(ok, 0) > 0:
            continue
        ox = outlets[ok]
        p, typ = split_key(ok)
        if typ not in ('连锁', '县域'):
            # Outlet keys are expected to be chain/county; infer if necessary.
            typ = 'county' if '县域' in ok else 'chain'
        rd = rdata.get(p) or province_research(p)
        po = warm_probability(p)
        # Sign early, but do not incur listing and weekly display charges in
        # the cold season.  A missing outlook uses the neutral default.
        if w <= total - 12 and po < 0.16 and w < 16:
            continue
        if typ == '县域':
            per_store = 0.115
            visit = rd['visits'].get('county', 0.15)
        else:
            per_store = 0.175
            visit = rd['visits'].get('chain', 0.20) + 0.35 * rd['visits'].get('home', 0.05)
        aware_factor = 0.72 + 1.35 * rd['aware']
        research_factor = 0.80 + 0.90 * clamp(visit * 2.0, 0.0, 1.0)
        expected_store = per_store * season(p) * aware_factor * research_factor
        listed = max(1, as_int(ox.get('listed')))
        observed = 0.0
        observed_n = len(recent_weeks)
        relevant_channels = [c for c in channels if c['p'] == p and c['typ'] == typ]
        for rw in recent_weeks:
            rec = receipts.get(rw, {})
            for c in relevant_channels:
                observed += max(0, as_int((rec.get('signed_by_channel') or {}).get(c['key'])))
        if observed_n:
            observed /= observed_n
        capacity = sum(max(0, as_int(c['term'].get('weekly_limit'))) for c in relevant_channels)
        capacity_store = capacity / max(1, listed)
        if capacity_store > 0:
            expected_store = max(expected_store, capacity_store * 0.085)
        if observed_n and listed > 0:
            observed_store = observed / listed
            expected_store = 0.68 * observed_store + 0.32 * expected_store
        margin = unit_margin(p, typ)
        weekly_contribution = expected_store * margin
        display_fee = max(0, as_int(ox.get('display_fee_fen')))
        listing_fee = max(1, as_int(ox.get('listing_fee_fen'), 600000))
        weeks_left = max(1, total - w - as_int(ox.get('listing_lag'), 1))
        payback = listing_fee / max(1.0, weekly_contribution)
        viable = weekly_contribution * 1.15 > display_fee and payback < min(14.0, weeks_left * 0.75)
        experimental = w <= 3 and total - w > 15
        if not viable and not experimental:
            continue
        if experimental and not viable:
            try:
                warm_p = clamp(as_float(warm.get(p, 0.35)), 0.0, 1.0)
            except Exception:
                warm_p = 0.35
            experiment_n = int(clamp(3.0 + 7.0 * warm_p, 3.0, 10.0))
            want = min(cap, experiment_n)
        else:
            if payback <= 5.5 and weekly_contribution > display_fee * 1.8:
                fraction = 1.0
            elif payback <= 8.0:
                fraction = 0.65
            else:
                fraction = 0.35
            want = min(cap, max(1, int(cap * fraction + 0.999)))
            if w <= 3 and total - w > 15:
                # Buy a small amount of direct evidence in every market/format.
                want = max(want, min(cap, 5))
        want = min(want, 140)
        list_wants[ok] = want
        list_score[ok] = weekly_contribution / max(1.0, display_fee + 0.02 * listing_fee)

    # Spend at most 16% of opening cash on initial listing fees in one week.
    display_cash = 0
    for ok, ox in outlets.items():
        retained = max(0, as_int(ox.get('listed'))) - forced_withdraw.get(ok, 0)
        display_cash += retained * max(0, as_int(ox.get('display_fee_fen')))
    list_budget = max(0, min(cash - display_cash, int(cash * 0.16), 6_000_000 * YUAN))
    ordered_outlets = sorted(list_wants, key=lambda k: (-list_score.get(k, 0), k))
    list_q = {}
    listing_cash = 0
    for ok in ordered_outlets:
        fee = max(1, as_int(outlets[ok].get('listing_fee_fen'), 600000))
        q = list_wants[ok]
        q = min(q, list_caps[ok], max(0, (list_budget - listing_cash) // fee))
        if q > 0:
            list_q[ok] = q
            listing_cash += q * fee

    # Persistently weak stores should not continue accumulating display fees.
    # Never infer weakness from a stockout; only withdraw a cautious fraction.
    if w >= 9 and w <= total:
        for ok, ox in outlets.items():
            p_season = split_key(ok)[0]
            if warm_probability(p_season) < 0.42 and w < total - 2:
                continue
            if forced_withdraw.get(ok, 0) or list_q.get(ok, 0):
                continue
            listed = max(0, as_int(ox.get('listed')))
            if listed < 4:
                continue
            p, typ0 = split_key(ok)
            typ = 'county' if '县域' in ok else 'chain'
            sk = ox.get('stock') or (p + '/' + typ)
            sx = stocks.get(sk) or {}
            if as_int(sx.get('free_units')) <= 0 and as_int(sx.get('in_transit_units')) <= 0:
                continue
            vals = []
            for c in channels:
                if c['p'] == p and c['typ'] == typ:
                    vals.extend(history(c['key']))
            if len(vals) < 2:
                continue
            avg_units = sum(vals) / len(vals) / max(1, listed)
            margin = unit_margin(p, typ)
            display_fee = max(0, as_int(ox.get('display_fee_fen')))
            if avg_units * margin < display_fee * 0.55:
                q = min(listed, max(1, int(listed * 0.10 + 0.999)))
                forced_withdraw[ok] = q
                display_cash -= q * display_fee
    display_cash = max(0, display_cash)

    outlet_actions = {}
    for ok in set(sign_actions) | set(list_q) | set(forced_withdraw):
        action = {}
        if sign_actions.get(ok):
            action['sign'] = sign_actions[ok]
        if list_q.get(ok):
            action['list'] = list_q[ok]
        if forced_withdraw.get(ok):
            action['withdraw'] = forced_withdraw[ok]
        if action:
            outlet_actions[ok] = action

    # ---- Demand-rate estimates for each retail channel ----
    pool_rate = {}
    channel_rate = {}
    for c in channels:
        p = c['p']
        typ = c['typ']
        kind = c['kind']
        rd = rdata.get(p) or province_research(p)
        s = season(p)
        n_future = 1.0
        n_current = 1.0
        if typ != 'ecom':
            ok = p + '/县域' if typ == 'county' else p + '/连锁'
            ox = outlets.get(ok) or {}
            listed = max(0, as_int(ox.get('listed')))
            pending = max(0, as_int(ox.get('pending_listing')))
            planned = list_q.get(ok, 0)
            n_current = max(1.0, float(listed))
            n_future = max(0.0, float(listed + pending + planned))
            if kind == 'home':
                # Only the subset of stores with delivery capability participates.
                n_future *= 0.34
                n_current *= 0.34
            elif kind == 'premium':
                n_future = max(n_future, 8.0)
        if typ == 'ecom':
            base = {'mall': 1.65, 'appliance': 1.05, 'content': 0.72}.get(kind, 0.85)
            prior = base * province_scale(p) * s
        else:
            if kind == 'county':
                per = 0.115
                visit = rd['visits'].get('county', 0.16)
            elif kind == 'home':
                per = 0.070
                visit = rd['visits'].get('home', 0.06)
            elif kind == 'premium':
                per = 0.280
                visit = rd['visits'].get('premium', 0.08)
            else:
                per = 0.175
                visit = rd['visits'].get('chain', 0.20)
            aware_factor = 0.72 + 1.35 * rd['aware']
            research_factor = 0.80 + 0.90 * clamp(visit * 2.0, 0.0, 1.0)
            prior = max(0.0, n_future) * per * s * aware_factor * research_factor
        if typ == 'ecom':
            aware_factor = 0.75 + 1.15 * rd['aware']
            quiet_factor = 0.88 + 0.35 * clamp(rd['quiet'] / 0.45, 0.0, 1.4)
            visit = rd['visits'].get(kind, 0.18)
            prior *= aware_factor * quiet_factor * (0.85 + 0.65 * clamp(visit * 2.0, 0.0, 1.0))

        sk = c['stock']
        limit = max(0, as_int(c['term'].get('weekly_limit')))
        vals = []
        saturated = False
        for rw in recent_weeks:
            value = max(0, as_int((receipts.get(rw, {}).get('signed_by_channel') or {}).get(c['key'])))
            opening = (STATE.get('opening', {}).get(rw) or {}).get(sk)
            # A week opened with no available pipeline stock gives almost no
            # information about underlying demand when sales are zero.
            if value == 0 and opening is not None and opening[0] == 0 and opening[1] == 0:
                continue
            vals.append(value)
            if limit > 0 and value >= limit * 0.82:
                saturated = True
        # Contract capacity encodes provincial/channel scale.  Use a small
        # utilization fraction only as a bounded supplement to the prior.
        if limit > 0 and (typ == 'ecom' or n_future > 0):
            utilization = 0.045 if typ == 'ecom' else 0.032
            capacity_prior = limit * utilization * clamp(0.75 + 0.25 * s, 0.7, 1.2)
            prior = max(prior, min(prior * 4.0 + 1.0, capacity_prior))
        if vals:
            scale = 1.0
            if typ != 'ecom' and n_current > 0:
                scale = clamp(n_future / n_current, 0.65, 2.5)
            rate = (sum(v * scale for v in vals) + prior * 1.50) / (len(vals) + 1.50)
            if saturated:
                rate *= 1.22
        else:
            rate = prior
        cum_units = max(0, as_int((STATE['cum'].get('signed_by_channel') or {}).get(c['key'])))
        cum_refunds = max(0, as_int((STATE['cum'].get('refunded_units') or {}).get(c['key'])))
        if cum_units >= 8 and cum_refunds > 0:
            kept_ratio = clamp(1.0 - cum_refunds / float(max(1, cum_units)), 0.55, 1.0)
            rate *= kept_ratio
        channel_rate[c['key']] = rate
        pool_rate[c['stock']] = pool_rate.get(c['stock'], 0.0) + rate

    # Priors for stock pools without a current retail entry.
    for sk, sx in stocks.items():
        if sk in pool_rate:
            continue
        p, typ0 = split_key(sk)
        typ = pool_type(sk)
        s = season(p)
        if typ == 'ecom':
            rate = 2.8 * province_scale(p) * s
        else:
            ok = p + ('/县域' if typ == 'county' else '/连锁')
            n = max(0, as_int((outlets.get(ok) or {}).get('listed')))
            rate = n * (0.11 if typ == 'county' else 0.17) * s
        pool_rate[sk] = rate

    # Awarded core zones receive extra chain demand before and after opening.
    awarded = set()
    for award in o.get('premium_awards') or []:
        if not isinstance(award, dict):
            continue
        if '南窗' in str(award.get('winner')) and as_int(award.get('last_week')) >= w:
            p = award.get('province')
            awarded.add(p)
            sk = p + '/连锁'
            if sk in pool_rate:
                pool_rate[sk] *= 1.28

    # ---- Next-week direct prices ----
    competitor = o.get('public_competitor_prices') or {}
    yuanlan = competitor.get('远岚') or {}
    current_prices = {}
    for c in channels:
        current_prices[c['p']] = max(0, as_int(c['term'].get('price_fen'), 29900))
    prices = {}
    for p in provinces:
        pterms = [c for c in channels if c['p'] == p]
        if not pterms:
            continue
        rd = rdata.get(p) or province_research(p)
        if rd['quiet'] >= 0.46:
            reference = 29900
        elif rd['quiet'] >= 0.29:
            reference = 28400
        else:
            reference = 26900
        if w <= 7 and rd['aware'] < 0.18:
            reference = min(reference, 26900)

        inventory = 0
        free_inventory = 0
        demand = 0.0
        lead = 2
        for sk, sx in stocks.items():
            if split_key(sk)[0] == p:
                free = max(0, as_int(sx.get('free_units')))
                transit = max(0, as_int(sx.get('in_transit_units')))
                free_inventory += free
                inventory += free + 0.55 * transit
                demand += pool_rate.get(sk, 0.0)
                lead = max(lead, as_int(sx.get('lead_weeks'), 2))
        cover = inventory / max(1.0, demand)
        target_cover = lead + 2.4
        anchor = current_prices.get(p, 29900) or 29900
        if w <= 2:
            price = min(reference, 28900)
        elif w <= 5:
            price = int(round((0.45 * anchor + 0.55 * reference) / 100.0) * 100)
        else:
            price = anchor
            if free_inventory > 0:
                if cover < target_cover * 0.55:
                    price += 900
                elif cover < target_cover * 0.85:
                    price += 400
                elif cover > target_cover * 2.20:
                    price -= 1000
                elif cover > target_cover * 1.45:
                    price -= 500
            elif inventory <= 0:
                price = int(round((0.65 * anchor + 0.35 * reference) / 100.0) * 100)

        rival = as_int(yuanlan.get(p), 0)
        if rival > 0 and w < total - 3:
            price = min(price, rival + 800)
        price = max(19900, min(31900, price))
        weeks_left = max(0, total - w)
        if weeks_left <= 12 and w < total:
            expected_remaining = demand * (weeks_left + 0.5) * 0.84
            excess = max(0.0, inventory - expected_remaining)
            if excess > 0 and inventory > 0:
                urgency = clamp((12 - weeks_left) / 12.0 + 0.50 * excess / inventory, 0.0, 1.5)
                price -= int(urgency * 4200)
            # In the final three selling weeks, sunk stock is cleared hard.
            if weeks_left <= 3 and inventory > demand * max(0.5, weeks_left) * 1.05:
                if weeks_left >= 3:
                    markdown = 21900 if cover < 8 else 19900
                elif weeks_left == 2:
                    markdown = 19900 if cover < 6 else 16900
                else:
                    markdown = 16900 if cover < 4 else (13900 if cover < 8 else 11900)
                price = min(price, markdown)
        price = int(round(price / 100.0) * 100)
        prices[p] = max(9900 if weeks_left <= 1 else 13900, price)

    # ---- Factory orders ----
    purchase_need = {}
    target_debug = {}
    for sk, sx in stocks.items():
        p, typ0 = split_key(sk)
        typ = pool_type(sk)
        rate = max(0.05, pool_rate.get(sk, 0.5))
        price_next = prices.get(p, 27900)
        recent_gross = 0
        recent_units = 0
        for c in channels:
            if c['stock'] == sk:
                for rw in recent_weeks:
                    rec = receipts.get(rw, {})
                    recent_gross += as_int((rec.get('signed_gross_fen') or {}).get(c['key']))
                    recent_units += as_int((rec.get('signed_by_channel') or {}).get(c['key']))
        if recent_units > 0 and recent_gross > 0:
            realized_price = recent_gross / recent_units
            rate *= clamp((realized_price / max(1.0, price_next)) ** 1.35, 0.72, 1.50)
        growth = clamp(0.76 + 0.62 * clamp(as_float(warm.get(p, 0.35)), 0, 1), 0.65, 1.42)
        lead = max(0, as_int(sx.get('lead_weeks'), 2))
        horizon = 2.6 + 0.40 * lead
        target = rate * growth * (horizon + 0.35)
        weeks_after_arrival = total - w - lead + 1
        if w >= total:
            target = 0.0
        elif w >= total - 13:
            if weeks_after_arrival <= 0:
                target = 0.0
            else:
                target = min(target, rate * growth * max(0.0, float(weeks_after_arrival)))
        # Initial pipeline stock for stores that are not fully stocked yet.
        if typ != 'ecom' and weeks_after_arrival > 4 and w < total - 13:
            ok = p + ('/县域' if typ == 'county' else '/连锁')
            ox = outlets.get(ok) or {}
            units_per = clamp(as_int(ox.get('units_per_outlet'), 0), 0, 24)
            listed = max(0, as_int(ox.get('listed')))
            pending = max(0, as_int(ox.get('pending_listing')))
            planned = list_q.get(ok, 0)
            eligible = listed + pending + planned
            stocking_target = max(0, as_int(ox.get('stocking_target'), 0))
            if 0 < stocking_target <= eligible + max(5, listed):
                eligible = min(eligible, stocking_target + planned)
            stocked = max(0, as_int(ox.get('stocked')))
            missing = max(0, eligible - stocked)
            fill = missing * units_per * 0.55 + planned * units_per * 0.35
            max_fill = max(40.0, rate * 7.0)
            target += min(fill, max_fill)
        if w <= 2 and typ == 'ecom' and weeks_after_arrival > 5:
            initial_floor = 190.0 * clamp(province_scale(p), 0.40, 2.20) * (0.85 + 0.15 * s)
            target = max(target, initial_floor)
        if w <= 5 and typ != 'ecom' and weeks_after_arrival > 4 and w < total - 13:
            ok = p + ('/县域' if typ == 'county' else '/连锁')
            ox = outlets.get(ok) or {}
            upo = clamp(as_int(ox.get('units_per_outlet'), 0), 0, 24)
            eligible = max(0, as_int(ox.get('listed')) + as_int(ox.get('pending_listing')) + list_q.get(ok, 0))
            on_hand_outlets = max(0, as_int(ox.get('free_on_hand')))
            if upo > 0 and eligible > 0:
                target += max(0.0, eligible * upo * 0.70 - on_hand_outlets)
        free = max(0, as_int(sx.get('free_units')))
        transit = max(0, as_int(sx.get('in_transit_units')))
        need = target - free - transit
        if need > 0:
            purchase_need[sk] = int(need + 0.999)
            target_debug[sk] = target

    reserve = min(3_000_000 * YUAN, max(150_000 * YUAN, int(cash * 0.035)))
    spend_cap = max(0, cash - display_cash - listing_cash - reserve)
    order_candidates = []
    for sk, q in purchase_need.items():
        sx = stocks[sk]
        q = min(q, max(0, as_int(sx.get('max_buy_units'))))
        if q <= 0:
            continue
        rate = max(0.2, pool_rate.get(sk, 1.0))
        free = max(0, as_int(sx.get('free_units')))
        transit = max(0, as_int(sx.get('in_transit_units')))
        cover = (free + transit) / rate
        urgency = q / rate + max(0.0, 5.0 - cover)
        p = split_key(sk)[0]
        if p in awarded:
            urgency += 1.0
        order_candidates.append((-urgency, sk, q))
    order_candidates.sort()
    buy = {}
    cash_left_for_buy = spend_cap
    for neg, sk, q in order_candidates:
        unit = max(1, as_int(stocks[sk].get('unit_price_fen'), 15400))
        q = min(q, cash_left_for_buy // unit)
        if q > 0:
            buy[sk] = q
            cash_left_for_buy -= q * unit
    purchase_cash = sum(q * max(1, as_int(stocks[k].get('unit_price_fen'), 15400)) for k, q in buy.items())

    # ---- Dealer cash and credit ----
    dealer_limits = {}
    credit = {}
    dealer_keys = set(o.get('dealer_offers') or {}) | set(o.get('dealer_requests') or {})
    for p in dealer_keys:
        dealer_limits[p] = 0
    overdue = set()
    for inv in o.get('dealer_invoices') or []:
        if isinstance(inv, dict) and as_int(inv.get('due_week')) <= w - 3 and as_int(inv.get('unpaid_fen')) > 0:
            overdue.add(inv.get('province'))
    for p, req_value in (o.get('dealer_requests') or {}).items():
        req = max(0, as_int(req_value))
        if req <= 0:
            continue
        sk = p + '/电商'
        sx = stocks.get(sk) or {}
        free = max(0, as_int(sx.get('free_units')))
        rate = max(1.0, pool_rate.get(sk, 1.0))
        offer = (o.get('dealer_offers') or {}).get(p) or {}
        cash_price = max(0, as_int(offer.get('unit_price_fen')))
        cash_cap = max(0, as_int(offer.get('max_units'), req))
        lead = max(1, as_int((sx or {}).get('lead_weeks'), 2))
        transit = max(0, as_int(sx.get('in_transit_units')))
        reserve_weeks = 1.0 if cash_price >= 21500 else 1.8
        if w >= total - 8:
            reserve_weeks = max(0.25, float(total - w) - 0.25)
        reserve_units = max(0, int(rate * (lead + reserve_weeks) - transit + 0.999))
        excess = max(0, free - reserve_units)
        credit_offer = (o.get('credit_offers') or {}).get(p) or {}
        credit_price = max(0, as_int(credit_offer.get('unit_price_fen')))
        credit_cap = max(0, as_int(credit_offer.get('max_units')))
        cost = max(15400, as_int(sx.get('unit_price_fen'), 15400))
        direct_net = max(17000, prices.get(p, 27900) - 3000 - 0.055 * prices.get(p, 27900))
        if p not in overdue and not (STATE.get('credit_bad') or {}).get(p) and credit_price >= max(17500, cost + 1800) and credit_price >= cash_price - 500:
            due = as_int(credit_offer.get('due_week'), w + 3)
            if due <= total + 8 and w < total - 6:
                cq = min(credit_cap, req, excess, int(excess * 0.65) + 1)
                if cq > 0:
                    credit[p] = cq
                    excess -= cq
        cash_ok = cash_price >= cost + 350
        if cash_price >= max(20500, 0.84 * direct_net):
            cash_ok = cash_price >= cost + 800
        cover = free / rate
        if cover < 0.75 and cash_price < 22500:
            cash_ok = False
        if cash_ok and excess > 0:
            dq = min(req - credit.get(p, 0), cash_cap, excess)
            if dq > 0:
                dealer_limits[p] = dq

    # ---- Media tests and scaling ----
    media_action = {}
    recent_gross_total = 0
    for rw in recent_weeks[:1]:
        rec = receipts.get(rw, {})
        recent_gross_total += sum(max(0, as_int(v)) for v in (rec.get('signed_gross_fen') or {}).values())
    cash_after_stock = max(0, cash - display_cash - listing_cash - purchase_cash)
    if recent_gross_total > 0:
        weekly_media = min(int(cash_after_stock * 0.70), int(recent_gross_total * 0.16))
        weekly_media = max(0, weekly_media)
    else:
        weekly_media = min(int(cash_after_stock * 0.50), int(cash * 0.009), 300_000 * YUAN)
    if w <= 5:
        early_media = min(int(cash_after_stock * 0.35), int(cash * 0.025), 800_000 * YUAN)
        weekly_media = max(weekly_media, early_media)
    weekly_media = min(weekly_media, media_left)
    if w >= total - 5:
        weekly_media = int(weekly_media * 0.45)

    media_weight = {
        '品类搜索': 1.35, '家电频道': 1.05, '短视频信息流': 1.00,
        '家居图文': 0.78, '家电测评': 1.25, '达人直播': 1.15,
        '卖场屏': 1.00, '门店体验': 1.12, '城市通勤屏': 0.72,
    }
    media_candidates = []
    for mk, mm in media.items():
        p, provider = split_key(mk)
        unit_price = max(1, as_int(mm.get('price_fen')))
        cap = max(0, as_int(mm.get('max_contacts')))
        if cap <= 0:
            continue
        rd = rdata.get(p) or province_research(p)
        po_media = warm_probability(p)
        if po_media < 0.08 and w < total - 8:
            continue
        weight = 1.0
        for name, value in media_weight.items():
            if name in mk:
                weight = value
                break
        province_sales = 0.0
        province_stock = 0
        for sk, rate in pool_rate.items():
            if split_key(sk)[0] == p:
                province_sales += rate
                province_stock += max(0, as_int((stocks.get(sk) or {}).get('free_units')))
        if province_stock <= 0:
            continue
        stock_factor = 1.0 if province_stock > province_sales * 0.8 else 0.55
        score = weight * (0.55 + 0.90 * season(p)) * (0.75 + 0.8 * rd['aware']) * stock_factor
        delivery = history(mk, 'media_contacts')
        requested = history(mk, 'media_requested')
        if delivery and requested and sum(requested) > 0:
            ratio = sum(delivery) / max(1, sum(requested))
            score *= clamp(0.65 + 0.5 * ratio, 0.55, 1.15)
        media_candidates.append((-score, mk, unit_price, cap, p, province_sales))
    media_candidates.sort()
    media_spend = 0
    remaining_media = weekly_media
    # Initial/test allocation, followed by a second scaling pass for the best score.
    for pass_no in range(2):
        for neg, mk, unit_price, cap, p, province_sales in media_candidates:
            if remaining_media < unit_price:
                break
            already = media_action.get(mk, 0)
            test_yuan = 2_500 if w <= 5 else 5_000
            target_spend = test_yuan * YUAN if pass_no == 0 else min(remaining_media, 20_000 * YUAN)
            target_spend = min(target_spend, remaining_media)
            q = target_spend // unit_price
            if q <= 0:
                continue
            if pass_no == 1:
                q = min(q, max(1, cap - already))
            else:
                q = min(q, cap)
            # Frequency/demand sanity cap; maximum contacts remains authoritative.
            reach_cap = int((2500 + 15000 * province_scale(p)) * (0.85 + 0.20 * season(p)))
            q = min(q, max(1000, reach_cap))
            q = min(q, cap - already)
            if q > 0:
                po_scale = clamp((warm_probability(p) - 0.06) / 0.30, 0.12, 1.0)
                q = max(1, int(q * po_scale)) if po_scale < 0.99 else q
            if q <= 0:
                continue
            media_action[mk] = already + q
            cost = q * unit_price
            remaining_media -= cost
            media_spend += cost

    # ---- Selective core-zone bids ----
    bids = {}
    auction_candidates = []
    committed = purchase_cash + listing_cash + display_cash + media_spend
    free_cash = max(0, cash - committed - reserve)
    for p, auction in (o.get('premium_auctions') or {}).items():
        if p in awarded:
            continue
        floor = max(0, as_int(auction.get('floor_fen')))
        deposit = max(0, as_int(auction.get('deposit_fen')))
        idx = clamp(as_int(auction.get('last_event_index'), 100), 1, 300)
        chain_rate = 0.0
        for sk, rate in pool_rate.items():
            if split_key(sk)[0] == p and pool_type(sk) == 'chain':
                chain_rate += rate
        margin = unit_margin(p, 'chain')
        incremental_units = chain_rate * 8.0 * (0.24 + idx / 520.0) * clamp(0.65 + 0.5 * season(p), 0.5, 1.5)
        value = incremental_units * margin
        if value < floor * 2.2 or chain_rate < 3.0:
            continue
        max_bid = min(value * 0.52, free_cash * 0.16)
        if floor > max_bid or floor + deposit > free_cash:
            continue
        bid = min(max_bid, max(floor + 1, int(floor * 1.10), int(value * 0.24)))
        if bid < floor or bid + deposit > free_cash:
            continue
        score = value / max(1.0, floor + deposit)
        auction_candidates.append((-score, p, bid, deposit, value))
    auction_candidates.sort()
    auction_commit = 0
    for neg, p, bid, deposit, value in auction_candidates:
        if auction_commit + bid + deposit > min(free_cash, int(cash * 0.22)):
            continue
        bids[p] = bid
        auction_commit += bid + deposit

    action = {}
    if buy:
        action['buy'] = buy
    if outlet_actions:
        action['outlets'] = outlet_actions
    if media_action:
        action['media'] = media_action
    if dealer_limits:
        action['dealer_limits'] = dealer_limits
    if credit:
        action['credit_units'] = credit
    if bids:
        action['premium_bids'] = bids
    if w < total and prices:
        pt = o.get('promotion_terms') or {}
        pmin = max(0, as_int(pt.get('min_price_fen'), 0))
        pmax = as_int(pt.get('max_price_fen'), 9_000_000_000_000_000)
        promotion = {}
        for p, price in prices.items():
            value = int(clamp(price, pmin, pmax))
            if value != 29900:
                promotion[p] = value
        if promotion:
            action['promotion'] = promotion

    return sanitize(o, action)



def emergency_action(o):
    """Small dependency-free fallback used only after an unexpected error."""
    cash = max(0, as_int(o.get('cash_fen')))
    outlets = o.get('outlets') or {}
    display = sum(max(0, as_int(x.get('listed'))) * max(0, as_int(x.get('display_fee_fen')))
                  for x in outlets.values() if isinstance(x, dict))
    action = {}
    if display > cash:
        deficit = display - cash
        items = sorted(outlets.items(), key=lambda kv: -max(0, as_int(kv[1].get('display_fee_fen'))))
        for k, x in items:
            fee = max(0, as_int(x.get('display_fee_fen')))
            listed = max(0, as_int(x.get('listed')))
            if fee <= 0 or listed <= 0:
                continue
            q = min(listed, (deficit + fee - 1) // fee)
            if q > 0:
                action[k] = {'withdraw': q}
                deficit -= q * fee
            if deficit <= 0:
                break
    return {'outlets': action} if action else {}


def sanitize(o, action):
    """Enforce every documented key, quantity, media and cash constraint."""
    if not isinstance(action, dict):
        return {}
    w = max(1, as_int(o.get('week'), 1))
    total = as_int(o.get('weeks'), 53)
    stocks = o.get('stocks') or {}
    outlets = o.get('outlets') or {}
    media = o.get('media') or {}
    auctions = o.get('premium_auctions') or {}
    cash = max(0, as_int(o.get('cash_fen')))
    media_left = max(0, as_int(o.get('media_budget_fen'), 10**12))
    result = {}

    buy = {}
    for k, q in (action.get('buy') or {}).items():
        if k not in stocks:
            continue
        q = max(0, as_int(q))
        q = min(q, max(0, as_int(stocks[k].get('max_buy_units'))))
        if q:
            buy[k] = q
    if buy:
        result['buy'] = buy

    outlet_action = {}
    for k, value in (action.get('outlets') or {}).items():
        if k not in outlets or not isinstance(value, dict):
            continue
        ox = outlets[k]
        listed = max(0, as_int(ox.get('listed')))
        signed = max(listed, as_int(ox.get('signed')))
        pending = max(0, as_int(ox.get('pending_listing')))
        remaining = max(0, as_int(ox.get('remaining_candidates')))
        sign = min(max(0, as_int(value.get('sign'))), remaining)
        if 'new_order_limit' in ox:
            sign = min(sign, max(0, as_int(ox.get('new_order_limit'))))
        withdraw = min(max(0, as_int(value.get('withdraw'))), listed)
        list_cap = max(0, signed - listed + withdraw - pending)
        list_q = min(max(0, as_int(value.get('list'))), list_cap)
        item = {}
        if sign:
            item['sign'] = sign
        if list_q:
            item['list'] = list_q
        if withdraw:
            item['withdraw'] = withdraw
        if item:
            outlet_action[k] = item
    if outlet_action:
        result['outlets'] = outlet_action

    media_action = {}
    media_reserve = 0
    for k, q in (action.get('media') or {}).items():
        if k not in media:
            continue
        q = min(max(0, as_int(q)), max(0, as_int(media[k].get('max_contacts'))))
        cost = q * max(0, as_int(media[k].get('price_fen')))
        if q and media_reserve + cost <= media_left:
            media_action[k] = q
            media_reserve += cost
    if media_action:
        result['media'] = media_action

    dealer_offers = o.get('dealer_offers') or {}
    dealer_requests = o.get('dealer_requests') or {}
    dealer_limits = {}
    for p, q in (action.get('dealer_limits') or {}).items():
        if p not in dealer_offers and p not in dealer_requests:
            continue
        dealer_limits[p] = max(0, as_int(q))
    if dealer_limits:
        result['dealer_limits'] = dealer_limits

    credit = {}
    credit_offers = o.get('credit_offers') or {}
    for p, q in (action.get('credit_units') or {}).items():
        if p not in credit_offers:
            continue
        q = min(max(0, as_int(q)), max(0, as_int(credit_offers[p].get('max_units'))))
        if q:
            credit[p] = q
    if credit:
        result['credit_units'] = credit

    bids = {}
    for p, bid in (action.get('premium_bids') or {}).items():
        if p not in auctions:
            continue
        floor = max(0, as_int(auctions[p].get('floor_fen')))
        bid = max(0, as_int(bid))
        if bid >= floor:
            bids[p] = bid
    if bids:
        result['premium_bids'] = bids

    if w < total:
        pt = o.get('promotion_terms') or {}
        lo = max(0, as_int(pt.get('min_price_fen'), 0))
        hi = as_int(pt.get('max_price_fen'), 9_000_000_000_000_000)
        promotion = {}
        for p, price in (action.get('promotion') or {}).items():
            if p not in (o.get('provinces') or {}):
                continue
            price = int(clamp(as_int(price), lo, hi))
            promotion[p] = price
        if promotion:
            result['promotion'] = promotion

    def totals():
        buy_cash = sum(q * max(0, as_int(stocks[k].get('unit_price_fen'))) for k, q in result.get('buy', {}).items())
        list_cash = 0
        for k, value in result.get('outlets', {}).items():
            list_cash += as_int(value.get('list')) * max(0, as_int(outlets[k].get('listing_fee_fen')))
        display = 0
        for k, ox in outlets.items():
            retained = max(0, as_int(ox.get('listed')) - as_int((result.get('outlets', {}).get(k) or {}).get('withdraw')))
            display += retained * max(0, as_int(ox.get('display_fee_fen')))
        bid_cash = 0
        for p, bid in result.get('premium_bids', {}).items():
            bid_cash += bid + max(0, as_int(auctions[p].get('deposit_fen')))
        return buy_cash, list_cash, display, bid_cash

    # If an earlier estimate was off, drop optional commitments in a safe order.
    # Bid removal first, then media, then factory orders, then new listings.
    for p in list(result.get('premium_bids', {})):
        bc, lc, dc, ac = totals()
        mc = sum(q * max(0, as_int(media[k].get('price_fen'))) for k, q in result.get('media', {}).items())
        if bc + lc + dc + ac + mc <= cash:
            break
        result['premium_bids'].pop(p, None)
    if not result.get('premium_bids'):
        result.pop('premium_bids', None)

    media_items = sorted(result.get('media', {}).items(), key=lambda kv: -as_int(kv[1]))
    for k, q in media_items:
        bc, lc, dc, ac = totals()
        mc = sum(q2 * max(0, as_int(media[k2].get('price_fen'))) for k2, q2 in result.get('media', {}).items())
        if bc + lc + dc + ac + mc <= cash:
            break
        result['media'].pop(k, None)
    if not result.get('media'):
        result.pop('media', None)

    for sk in sorted(result.get('buy', {}), key=lambda k: -as_int(result['buy'][k])):
        bc, lc, dc, ac = totals()
        mc = sum(q * max(0, as_int(media[k].get('price_fen'))) for k, q in result.get('media', {}).items())
        if bc + lc + dc + ac + mc <= cash:
            break
        unit = max(1, as_int(stocks[sk].get('unit_price_fen')))
        excess = bc + lc + dc + ac + mc - cash
        q = result['buy'][sk]
        reduce_by = min(q, (excess + unit - 1) // unit)
        q -= reduce_by
        if q > 0:
            result['buy'][sk] = q
        else:
            result['buy'].pop(sk, None)
    if not result.get('buy'):
        result.pop('buy', None)

    for ok in list(result.get('outlets', {})):
        bc, lc, dc, ac = totals()
        mc = sum(q * max(0, as_int(media[k].get('price_fen'))) for k, q in result.get('media', {}).items())
        if bc + lc + dc + ac + mc <= cash:
            break
        item = result['outlets'][ok]
        if item.get('list'):
            item.pop('list', None)
        if not item.get('sign') and not item.get('withdraw'):
            result['outlets'].pop(ok, None)
    if not result.get('outlets'):
        result.pop('outlets', None)

    # Last-resort cash reconciliation: reduce retained listed stores.
    bc, lc, dc, ac = totals()
    mc = sum(q * max(0, as_int(media[k].get('price_fen'))) for k, q in result.get('media', {}).items())
    overage = bc + lc + dc + ac + mc - cash
    if overage > 0:
        ranked = sorted(outlets.items(), key=lambda kv: -max(0, as_int(kv[1].get('display_fee_fen'))))
        for ok, ox in ranked:
            fee = max(0, as_int(ox.get('display_fee_fen')))
            listed = max(0, as_int(ox.get('listed')))
            existing = result.get('outlets', {}).get(ok) or {}
            already_wd = max(0, as_int(existing.get('withdraw')))
            available = max(0, listed - already_wd)
            if fee <= 0 or available <= 0:
                continue
            q = min(available, (overage + fee - 1) // fee)
            if q > 0:
                item = dict(existing)
                item['withdraw'] = already_wd + q
                item.pop('list', None)
                result.setdefault('outlets', {})[ok] = item
                overage -= q * fee
            if overage <= 0:
                break

    return result
