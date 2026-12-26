import math

_SKUS = ('basic', 'travel', 'premium')
_SCENES = {'basic': 'care', 'travel': 'portable', 'premium': 'ritual'}
_PLANS = (
    ('p1', 'basic', 'feed', 'basic-routine-a'),
    ('p2', 'travel', 'feed', 'travel-routine-a'),
    ('p3', 'travel', 'intent', 'travel-offer-a'),
    ('p4', 'premium', 'intent', 'premium-offer-a'),
    ('p5', 'basic', 'opt_in', 'basic-offer-a'),
    ('p6', 'premium', 'opt_in', 'premium-routine-a'),
)
_BASE_TARGET = {'feed': 28000, 'intent': 26500, 'opt_in': 25500}
_RESEARCH_FEE = 360000
_STATE = {'indices': {}}

def _i(value, default=0):
    try:
        return int(value)
    except Exception:
        return default

def _f(value, default=0.0):
    try:
        return float(value)
    except Exception:
        return default

def _clamp(value, low, high):
    if value < low:
        return low
    if value > high:
        return high
    return value

def _mean(values):
    if not values:
        return None
    return sum(values) / len(values)

def _reports(obs):
    result = {}
    for item in (obs.get('reports') or []):
        if isinstance(item, dict):
            result[_i(item.get('day'))] = item
    return result

def _store_index(day, obs):
    indices = _STATE.get('indices')
    if not isinstance(indices, dict):
        indices = {}
        _STATE['indices'] = indices
    indices[day] = _i(obs.get('category_interest_index'), 100)

def _category_factor(day, obs):
    indices = _STATE.get('indices') or {}
    base = _i(indices.get(1), 100)
    if base <= 0:
        base = 100
    current = _i(indices.get(day), 0)
    if current <= 0:
        current = _i(obs.get('category_interest_index'), base)
    raw = current / base
    return _clamp(0.7 * raw + 0.3, 0.72, 1.28)

def _margin(obs, sku):
    cat = ((obs.get('catalog') or {}).get(sku) or {})
    price = _i(cat.get('price_fen'), 0)
    fee = _i(cat.get('retained_fee_fen'), 0)
    cost = _i(cat.get('unit_cost_fen'), 0)
    return max(1, price - fee - cost)

def _price(obs, sku):
    return _i((((obs.get('catalog') or {}).get(sku) or {}).get('price_fen')), 0)

def _pick_asset(obs, sku, preferred):
    catalog = obs.get('asset_catalog') or {}
    info = catalog.get(preferred)
    if isinstance(info, dict) and info.get('sku') == sku:
        return preferred
    matches = []
    for asset_id, asset in catalog.items():
        if isinstance(asset, dict) and asset.get('sku') == sku:
            matches.append(asset_id)
    matches.sort()
    if matches:
        return matches[0]
    return None

def _baseline(obs, reports):
    report = reports.get(1)
    if not isinstance(report, dict):
        return None
    new_orders = max(0, _i(report.get('new_orders')))
    new_gmv = max(0, _i(report.get('new_gross_gmv_fen')))
    total_orders = max(1, _i(report.get('signed_orders')))
    new_share = _clamp(new_orders / total_orders, 0.0, 1.0)
    signed_by = report.get('signed_by_sku') or {}
    units = {}
    for sku in _SKUS:
        units[sku] = max(0.0, _i(signed_by.get(sku)) * new_share)
    contrib_total = None
    contrib_by = {}
    refund_by = {}
    for rep in reports.values():
        matured = rep.get('matured')
        if not isinstance(matured, dict):
            continue
        if _i(matured.get('order_day')) != 1:
            continue
        new_customers = matured.get('new_customers') or {}
        contrib_total = max(0, _i(new_customers.get('contribution_fen')))
        by_sku = matured.get('by_sku') or {}
        for sku in _SKUS:
            led = ((by_sku.get(sku) or {}).get('new') or {})
            signed = max(0, _i(led.get('signed_orders')))
            if signed > 0:
                units[sku] = float(signed)
                contrib_by[sku] = max(0, _i(led.get('contribution_fen')))
                refund_by[sku] = _clamp(_i(led.get('refund_orders')) / signed, 0.0, 1.0)
        break
    if contrib_total is None:
        approx = 0.0
        for sku in _SKUS:
            approx += units[sku] * _margin(obs, sku) * 0.85
        contrib_total = int(max(0.0, approx))
    if not contrib_by:
        for sku in _SKUS:
            contrib_by[sku] = int(max(0.0, units[sku] * _margin(obs, sku) * 0.85))
    return {
        'new_orders': new_orders,
        'new_gmv': new_gmv,
        'units_by_sku': units,
        'contrib_total': contrib_total,
        'contrib_by_sku': contrib_by,
        'refund_by_sku': refund_by,
    }

def _latest_research(reports):
    demand_raw = {}
    demand_day = -1
    competition = {}
    competition_day = -1
    for rep in reports.values():
        rr = rep.get('research_result')
        if not isinstance(rr, dict):
            continue
        kind = rr.get('kind')
        measured = _i(rr.get('measured_day'), 0)
        by_ctx = rr.get('by_context') or {}
        if kind == 'demand' and measured >= demand_day:
            demand_day = measured
            demand_raw = {}
            for scene, item in by_ctx.items():
                if isinstance(item, dict):
                    sample = _i(item.get('sample'))
                    today = _i(item.get('shopping_today'))
                    if sample > 0:
                        demand_raw[scene] = today / sample
        elif kind == 'competition' and measured >= competition_day:
            competition_day = measured
            competition = {}
            for scene, by_ch in by_ctx.items():
                if not isinstance(by_ch, dict):
                    continue
                for ch in ('feed', 'intent'):
                    item = by_ch.get(ch)
                    if isinstance(item, dict):
                        sample = _i(item.get('sample'))
                        rival = _i(item.get('rival_impressions'))
                        if sample > 0:
                            competition[(scene, ch)] = rival / sample
    demand = {}
    valid = list(demand_raw.values())
    avg = _mean(valid)
    if avg and avg > 0:
        for scene, ratio in demand_raw.items():
            demand[scene] = _clamp(math.sqrt(max(0.05, ratio) / avg), 0.6, 1.4)
    comp = {}
    valid = list(competition.values())
    avg = _mean(valid)
    if avg is not None:
        for key, share in competition.items():
            comp[key] = _clamp(1.0 + 0.5 * (avg - share), 0.7, 1.2)
    return {'demand': demand, 'competition': comp}

def _entry_factors(obs):
    raw = {}
    interviews = obs.get('entry_interviews') or {}
    for sku in _SKUS:
        item = interviews.get(_SCENES[sku]) or {}
        sample = _i(item.get('sample'))
        if sample > 0:
            brand = _i(item.get('brand_shortlisted'))
            comparing = _i(item.get('comparing'))
            other = _i(item.get('other_preferred'))
            raw[sku] = (brand + 0.35 * comparing + 0.05 * other) / sample
    avg = _mean(list(raw.values()))
    if not avg or avg <= 0:
        return {sku: 1.0 for sku in _SKUS}
    return {sku: _clamp(raw.get(sku, avg) / avg, 0.55, 1.45) for sku in _SKUS}

def _partner_factor(obs, sku):
    board = ((obs.get('partner_board') or {}).get(sku) or {})
    respondents = max(1, _i(board.get('respondents')))
    need = _clamp(_i(board.get('need_fit')), 0, respondents)
    consider = _clamp(_i(board.get('already_consider_brand')), 0, respondents)
    price = max(1, _i(board.get('contact_price_fen')))
    if need <= 0:
        return 0.3
    value = (need / respondents) * _margin(obs, sku)
    ratio = value / price
    factor = 0.45 + 0.55 * ratio
    factor *= 1.0 + 0.25 * (consider / respondents)
    return _clamp(factor, 0.3, 1.6)

def _partner_cap(obs, sku):
    board = ((obs.get('partner_board') or {}).get(sku) or {})
    capacity = max(0, _i(board.get('capacity_estimate')))
    price = max(0, _i(board.get('contact_price_fen')))
    return capacity * price

def _roi_metrics(obs, reports, baseline):
    if baseline is None:
        return None, {}, {}
    records = []
    for rep in reports.values():
        matured = rep.get('matured')
        if isinstance(matured, dict):
            order_day = _i(matured.get('order_day'))
            source = reports.get(order_day)
            if order_day >= 2 and isinstance(source, dict):
                records.append((order_day, source, matured))
    records.sort(key=lambda x: x[0])
    records = records[-6:]
    total_incr = 0.0
    total_spend = 0.0
    sku_incr = {sku: 0.0 for sku in _SKUS}
    sku_spend = {sku: 0.0 for sku in _SKUS}
    channel_incr = {ch: 0.0 for ch in ('feed', 'intent', 'opt_in')}
    channel_spend = {ch: 0.0 for ch in ('feed', 'intent', 'opt_in')}
    for order_day, source, matured in records:
        deliveries = source.get('campaign_delivery') or []
        spend_total = 0.0
        spend_by_sku = {sku: 0.0 for sku in _SKUS}
        spend_by_channel = {ch: 0.0 for ch in ('feed', 'intent', 'opt_in')}
        channel_weight = {ch: 0.0 for ch in ('feed', 'intent', 'opt_in')}
        for cd in deliveries:
            if not isinstance(cd, dict):
                continue
            spend = max(0, _i(cd.get('spend_fen')))
            sku = cd.get('sku')
            ch = cd.get('channel')
            spend_total += spend
            if sku in spend_by_sku:
                spend_by_sku[sku] += spend
            if ch in spend_by_channel:
                spend_by_channel[ch] += spend
                sample = _i(cd.get('engagement_sample'))
                engaged = _i(cd.get('engaged'))
                er = engaged / sample if sample > 0 else 0.15
                channel_weight[ch] += spend * (0.55 + _clamp(er, 0.0, 2.0))
        if spend_total <= 0:
            continue
        new = matured.get('new_customers') or {}
        actual = max(0, _i(new.get('contribution_fen')))
        factor = _category_factor(order_day, obs)
        base_total = baseline['contrib_total'] * factor
        incr = max(0.0, actual - base_total)
        total_incr += incr
        total_spend += spend_total
        by_sku = matured.get('by_sku') or {}
        for sku in _SKUS:
            spend_s = spend_by_sku.get(sku, 0.0)
            if spend_s <= 0:
                continue
            led = ((by_sku.get(sku) or {}).get('new') or {})
            actual_s = max(0, _i(led.get('contribution_fen')))
            base_s = baseline['contrib_by_sku'].get(sku, 0) * factor
            incr_s = max(0.0, actual_s - base_s)
            sku_incr[sku] += incr_s
            sku_spend[sku] += spend_s
        total_weight = sum(channel_weight.values())
        if total_weight > 0:
            for ch in channel_spend:
                if spend_by_channel[ch] > 0:
                    alloc = incr * channel_weight[ch] / total_weight
                    channel_incr[ch] += alloc
                    channel_spend[ch] += spend_by_channel[ch]
    glob = _clamp(total_incr / total_spend, 0.0, 5.0) if total_spend > 0 else None
    sku_roi = {}
    for sku in _SKUS:
        if sku_spend[sku] > 0:
            sku_roi[sku] = _clamp(sku_incr[sku] / sku_spend[sku], 0.0, 5.0)
    ch_roi = {}
    for ch in channel_spend:
        if channel_spend[ch] > 0:
            ch_roi[ch] = _clamp(channel_incr[ch] / channel_spend[ch], 0.0, 5.0)
    return glob, sku_roi, ch_roi

def _global_performance(global_roi):
    if global_roi is None:
        return 1.0
    if global_roi >= 1.8:
        return 1.18
    if global_roi >= 1.3:
        return 1.05
    if global_roi >= 1.0:
        return 0.95
    if global_roi >= 0.75:
        return 0.60
    if global_roi >= 0.5:
        return 0.35
    if global_roi >= 0.25:
        return 0.16
    return 0.05

def _ramp(day):
    if day <= 3:
        return 0.60
    if day <= 5:
        return 0.80
    if day <= 8:
        return 0.95
    return 1.0

def _previous_delivery(reports, day):
    prev = reports.get(day - 1)
    budgets = {}
    targets = {}
    spends = {}
    engagement = {}
    if not isinstance(prev, dict):
        return budgets, targets, spends, engagement
    action = prev.get('action') or {}
    for campaign in (action.get('campaigns') or []):
        if isinstance(campaign, dict):
            pid = campaign.get('id')
            budgets[pid] = max(0, _i(campaign.get('budget_fen')))
            targets[pid] = max(0, _i(campaign.get('target_net_roas_bps')))
    for cd in (prev.get('campaign_delivery') or []):
        if not isinstance(cd, dict):
            continue
        pid = cd.get('id')
        spends[pid] = spends.get(pid, 0) + max(0, _i(cd.get('spend_fen')))
        sample = _i(cd.get('engagement_sample'))
        engaged = _i(cd.get('engaged'))
        if sample > 0:
            engagement[pid] = _clamp(engaged / sample, 0.0, 2.0)
    return budgets, targets, spends, engagement

def _targets(obs, day, reports, global_roi):
    prev_budgets, _prev_targets, prev_spends, _ = _previous_delivery(reports, day)
    rival_activity = obs.get('rival_activity') or {}
    plan_status = obs.get('plan_status') or {}
    saved = _STATE.get('targets')
    if not isinstance(saved, dict):
        saved = {}
        _STATE['targets'] = saved
    result = {}
    for pid, sku, channel, _asset in _PLANS:
        scene = _SCENES[sku]
        margin = _margin(obs, sku)
        price = max(1, _price(obs, sku))
        margin_ratio = margin / price
        desired = _BASE_TARGET.get(channel, 29000) * (0.56 / max(0.30, margin_ratio))
        activity = rival_activity.get(scene, 'active')
        if activity == 'heavy':
            desired *= 1.05
        elif activity == 'quiet':
            desired *= 0.97
        cat_factor = _category_factor(day, obs)
        if cat_factor >= 1.12:
            desired *= 0.96
        elif cat_factor <= 0.88:
            desired *= 1.04
        if global_roi is not None:
            if global_roi < 0.5:
                desired *= 1.30
            elif global_roi < 0.75:
                desired *= 1.15
            elif global_roi < 1.0:
                desired *= 1.05
            elif global_roi > 1.6:
                desired *= 0.94
        prev_budget = prev_budgets.get(pid, 0)
        prev_spend = prev_spends.get(pid, 0)
        no_delivery = False
        if prev_budget > 0:
            ratio = prev_spend / prev_budget
            if ratio < 0.08:
                desired *= 0.85
                no_delivery = True
            elif ratio < 0.25:
                desired *= 0.95
            elif ratio > 0.98 and global_roi is not None and global_roi < 0.8:
                desired *= 1.10
        stage = (plan_status.get(pid) or {}).get('learning_stage')
        if stage == 'exploring':
            desired *= 0.97
        elif stage == 'established':
            desired *= 1.03
        desired = _clamp(desired, 15000, 60000)
        old = saved.get(pid)
        if no_delivery:
            target = desired
        elif isinstance(old, (int, float)) and 0 < old < 100000:
            target = 0.70 * old + 0.30 * desired
        else:
            target = desired
        saved[pid] = target
        result[pid] = int(round(target))
    return result

def _plan_weights(obs, day, reports, sku_roi, channel_roi):
    entry = _entry_factors(obs)
    research = _latest_research(reports)
    demand = research.get('demand') or {}
    competition = research.get('competition') or {}
    rival_price = _i(obs.get('rival_price_fen'), 0)
    rival_activity = obs.get('rival_activity') or {}
    _prev_budgets, _prev_targets, _prev_spends, prev_engagement = _previous_delivery(reports, day)
    weights = []
    for pid, sku, channel, _asset in _PLANS:
        scene = _SCENES[sku]
        price = max(1, _price(obs, sku))
        margin = _margin(obs, sku)
        # Contribution per order, moderated so travel is not starved by lower ticket.
        w = math.sqrt(max(0.2, margin / 3443.0))
        w *= 0.6 + 0.4 * entry.get(sku, 1.0)
        if scene in demand:
            w *= demand[scene]
        if rival_price > 0:
            ratio = price / rival_price
            if ratio <= 0.75:
                w *= 1.08
            elif ratio >= 1.35:
                w *= 0.90
        activity = rival_activity.get(scene, 'active')
        if activity == 'quiet':
            w *= 1.06
        elif activity == 'heavy':
            w *= 0.86
        ch_base = {'feed': 1.0, 'intent': 1.08, 'opt_in': 1.28}.get(channel, 1.0)
        w *= ch_base
        if channel in ('feed', 'intent'):
            w *= competition.get((scene, channel), 1.0)
        if channel == 'opt_in':
            w *= _partner_factor(obs, sku)
            if _partner_cap(obs, sku) <= 0:
                w = 0.0
        if sku in sku_roi:
            roi = sku_roi[sku]
            w *= _clamp(0.55 + 0.55 * roi, 0.35, 1.6)
        if channel in channel_roi:
            roi = channel_roi[channel]
            w *= _clamp(0.60 + 0.50 * roi, 0.35, 1.5)
        er = prev_engagement.get(pid)
        if er is not None:
            w *= _clamp(0.72 + 0.80 * er, 0.70, 1.30)
        weights.append(max(0.0, w))
    return weights

def _allocate(total, weights, obs):
    n = len(weights)
    if n == 0 or total <= 0:
        return [0] * n
    caps = []
    for _pid, sku, channel, _asset in _PLANS:
        if channel == 'opt_in':
            caps.append(min(total, _partner_cap(obs, sku)))
        else:
            caps.append(total)
    total_weight = sum(weights)
    if total_weight <= 0:
        raw = [total / n] * n
    else:
        raw = [total * w / total_weight for w in weights]
    budgets = [min(int(part), caps[i]) for i, part in enumerate(raw)]
    left = total - sum(budgets)
    active = [i for i in range(n) if budgets[i] < caps[i] and weights[i] > 0]
    guard = 0
    while left > 0 and active and guard < 100:
        guard += 1
        sw = sum(weights[i] for i in active)
        if sw <= 0:
            sw = len(active)
        added = 0
        for i in active:
            share = left * (weights[i] if weights[i] > 0 else 1.0) / sw
            inc = min(int(share), caps[i] - budgets[i], left)
            if inc > 0:
                budgets[i] += inc
                added += inc
        if added <= 0:
            j = max(active, key=lambda i: weights[i])
            inc = min(left, caps[j] - budgets[j])
            if inc <= 0:
                active.remove(j)
                continue
            budgets[j] += inc
            added = inc
        left -= added
        active = [i for i in active if budgets[i] < caps[i]]
    return budgets

def decide(observation):
    obs = observation if isinstance(observation, dict) else {}
    day = _i(obs.get('round'), 1)
    if day <= 0 or day > 28:
        return {}
    if day == 1:
        _STATE.clear()
        _STATE['indices'] = {}
    _store_index(day, obs)
    reports = _reports(obs)

    if day == 1:
        remaining = max(0, _i(obs.get('budget_remaining_fen')))
        if remaining >= 2 * _RESEARCH_FEE:
            return {'research': 'demand'}
        return {}

    remaining = max(0, _i(obs.get('budget_remaining_fen')))
    if remaining <= 100:
        return {}

    baseline = _baseline(obs, reports)
    global_roi, sku_roi, channel_roi = _roi_metrics(obs, reports, baseline)
    weights = _plan_weights(obs, day, reports, sku_roi, channel_roi)
    targets = _targets(obs, day, reports, global_roi)

    days_left = max(1, 29 - day)
    perf = _global_performance(global_roi)
    cat_factor = _category_factor(day, obs)
    daily_total = int(remaining * _ramp(day) * perf / days_left)
    daily_total = int(daily_total * cat_factor)
    daily_total = min(remaining, max(0, daily_total))

    # One paid competition sample on day 2; demand was sampled on day 1.
    research = None
    fee = 0
    research_days = {1: 'demand', 2: 'competition', 8: 'demand', 9: 'competition',
                     15: 'demand', 16: 'competition', 22: 'demand', 23: 'competition'}
    want_research = research_days.get(day)
    if want_research and remaining >= 2 * _RESEARCH_FEE and daily_total >= 2 * _RESEARCH_FEE:
        research = want_research
        fee = _RESEARCH_FEE
    campaign_total = max(0, daily_total - fee)
    if campaign_total <= 0 and research is None:
        return {}

    budgets = _allocate(campaign_total, weights, obs) if campaign_total > 0 else [0] * len(_PLANS)
    campaigns = []
    for idx, (pid, sku, channel, preferred_asset) in enumerate(_PLANS):
        budget = max(0, int(budgets[idx]))
        if budget <= 0:
            continue
        asset_id = _pick_asset(obs, sku, preferred_asset)
        if not asset_id:
            continue
        campaigns.append({
            'id': pid,
            'sku': sku,
            'channel': channel,
            'asset_id': asset_id,
            'objective': 'new_customer',
            'budget_fen': int(budget),
            'target_net_roas_bps': int(targets.get(pid, 32000)),
        })

    # Safety: never exceed the opening available budget.
    total_requested = sum(c['budget_fen'] for c in campaigns) + fee
    if total_requested > remaining:
        overflow = total_requested - remaining
        for campaign in reversed(campaigns):
            take = min(campaign['budget_fen'], overflow)
            campaign['budget_fen'] -= take
            overflow -= take
            if overflow <= 0:
                break
        campaigns = [c for c in campaigns if c['budget_fen'] > 0]

    action = {'campaigns': campaigns}
    if research is not None:
        action['research'] = research
    return action
