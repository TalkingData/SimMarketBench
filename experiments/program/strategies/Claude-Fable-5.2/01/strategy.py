'''Adaptive daily policy for the laundry-care new-customer acquisition task.'''

import math

SKUS = ('basic', 'travel', 'premium')
CHANNELS = ('feed', 'intent', 'opt_in')
DIRECTIONS = ('proof', 'routine', 'offer')
SCENES = {'basic': 'care', 'travel': 'portable', 'premium': 'ritual'}
SLOT_IDS = ('p1', 'p2', 'p3', 'p4', 'p5', 'p6')

DEFAULT_CATALOG = {
    'basic': {'price_fen': 5900, 'unit_cost_fen': 2180, 'retained_fee_fen': 295},
    'travel': {'price_fen': 2990, 'unit_cost_fen': 1190, 'retained_fee_fen': 150},
    'premium': {'price_fen': 9900, 'unit_cost_fen': 4150, 'retained_fee_fen': 495},
}

STATE = {
    'index_by_day': {},
    'daily': {},
    'matured': {},
    'processed_days': set(),
    'base_samples': [],
    'base_gmv_at_100': None,
    'sku_share_natural': None,
    'cm_contrib_per_gross': 0.50,
    'cm_contrib_per_net': 0.52,
    'slot_conf': {},
    'slots_initialized': False,
    'explore_rounds': 10,
    'slot_stats': {},
    'slot_asset_stats': {},
    'asset_stats': {},
    'daily_roi': {},
    'actual_roi_days': set(),
    'daily_spend_by_sku': {},
    'research': {},
    'prev_slot_budget': {},
    'prev_slot_target': {},
    'prev_delivery_ratio': {},
    'edited_bases': set(),
    'promo_ok': None,
    'slot_asset_order': {},
    'slot_channel_alt': {},
}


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


def _clip(x, lo, hi):
    return max(lo, min(hi, x))


def _cat(obs):
    c = obs.get('catalog')
    if isinstance(c, dict) and c:
        return c
    return DEFAULT_CATALOG


def _price_after_discount(price, bps):
    bps = _clip(_i(bps), 0, 10000)
    return int(math.floor(price * (10000 - bps) / 10000.0 + 0.5))


def _margin_info(obs, sku, discount_bps=None):
    c = _cat(obs).get(sku) or DEFAULT_CATALOG.get(sku, {})
    price = _i(c.get('price_fen'), DEFAULT_CATALOG[sku]['price_fen'])
    cost = _i(c.get('unit_cost_fen'), DEFAULT_CATALOG[sku]['unit_cost_fen'])
    fee = _i(c.get('retained_fee_fen'), DEFAULT_CATALOG[sku]['retained_fee_fen'])
    if discount_bps is None:
        discount_bps = _i((obs.get('active_discounts_bps') or {}).get(sku), 0)
    sale = _price_after_discount(price, discount_bps)
    margin = max(0, sale - cost - fee)
    return margin, max(1, sale)


def _asset_meta(obs, aid):
    ac = obs.get('asset_catalog') or {}
    m = ac.get(aid) if isinstance(ac, dict) else None
    return m if isinstance(m, dict) else {}


def _asset_sku(obs, aid):
    return _asset_meta(obs, aid).get('sku')


def _asset_dir(obs, aid):
    d = _asset_meta(obs, aid).get('direction')
    if d in DIRECTIONS:
        return d
    s = str(aid or '')
    for x in DIRECTIONS:
        if '-' + x + '-' in s:
            return x
    return 'offer'


def _partner_info(obs, sku):
    pb = (obs.get('partner_board') or {}).get(sku)
    return pb if isinstance(pb, dict) else {}


def _channel_price(obs, sku, channel):
    if channel == 'opt_in':
        p = _i(_partner_info(obs, sku).get('contact_price_fen'))
        return p if p > 0 else 500
    scene = SCENES.get(sku, 'care')
    for day in sorted(STATE['daily'].keys(), reverse=True):
        pm = STATE['daily'][day].get('public_market') or {}
        cp = pm.get('channel_prices_fen')
        if not isinstance(cp, dict) or not cp:
            continue
        try:
            if isinstance(cp.get(channel), dict):
                v = _i(cp[channel].get(scene))
                if v > 0:
                    return v
            if isinstance(cp.get(scene), dict):
                v = _i(cp[scene].get(channel))
                if v > 0:
                    return v
        except Exception:
            pass
    return {'feed': 50, 'intent': 100, 'opt_in': 500}.get(channel, 80)


def _interview_opp(obs, sku):
    scene = SCENES.get(sku, 'care')
    it = ((obs.get('entry_interviews') or {}).get(scene) or {}) if isinstance(obs, dict) else {}
    sample = max(1, _i(it.get('sample'), 1))
    b = _i(it.get('brand_shortlisted'))
    o = _i(it.get('other_preferred'))
    c = _i(it.get('comparing'))
    return max(0.05, (b + 0.55 * c - 0.35 * o) / float(sample) + 0.50)


def _choose_initial_asset(obs, sku, direction, variant):
    ac = obs.get('asset_catalog') or {}
    best = None
    best_key = None
    for aid, meta in ac.items():
        if not isinstance(meta, dict) or meta.get('sku') != sku:
            continue
        d = meta.get('direction')
        v = meta.get('variant')
        key = (0 if d == direction else 1, 0 if v == variant else 1, str(aid))
        if best_key is None or key < best_key:
            best_key = key
            best = aid
    return best


def _secondary_values(obs, sku):
    m, sale = _margin_info(obs, sku)
    base = (m / float(max(1, sale))) * _interview_opp(obs, sku)
    pb = _partner_info(obs, sku)
    cap = _i(pb.get('capacity_estimate'))
    if cap <= 0:
        return base, 0.0, 0.0
    resp = max(1, _i(pb.get('respondents'), 1))
    need = _i(pb.get('need_fit')) / float(resp)
    consider = _i(pb.get('already_consider_brand')) / float(resp)
    price = max(50, _i(pb.get('contact_price_fen'), 500))
    opt_mult = (0.70 + 0.80 * need) * (0.75 + 0.25 * consider)
    price_mult = 1.25 / (0.40 + price / 800.0)
    opt_val = base * opt_mult * price_mult
    return base, opt_val, (opt_val / base if base > 0 else 0.0)


def _init_slot_configs(obs):
    if STATE['slots_initialized'] or STATE['slot_conf']:
        return
    feed_val = {}
    opt_val = {}
    opt_ratio = {}
    for sku in SKUS:
        fv, ov, ratio = _secondary_values(obs, sku)
        feed_val[sku] = fv
        opt_val[sku] = ov
        opt_ratio[sku] = ratio
    selected = {}
    with_opt = [s for s in SKUS if opt_val.get(s, 0) > 0]
    if with_opt:
        best_opt = max(with_opt, key=lambda s: (opt_val.get(s, 0), s))
        selected[best_opt] = 'opt_in'
    for sku in SKUS:
        if sku in selected:
            continue
        if opt_val.get(sku, 0) > 0 and opt_ratio.get(sku, 0) >= 1.40:
            selected[sku] = 'opt_in'
        else:
            selected[sku] = 'feed'
    if with_opt and 'opt_in' not in selected.values():
        sku = max(with_opt, key=lambda s: (opt_ratio.get(s, 0), s))
        selected[sku] = 'opt_in'
    if 'feed' not in selected.values():
        sku = min(SKUS, key=lambda s: (opt_ratio.get(s, 99), s))
        selected[sku] = 'feed'

    primary_dirs = {'basic': 'offer', 'travel': 'offer', 'premium': 'proof'}
    primary_vars = {'basic': 'a', 'travel': 'b', 'premium': 'a'}
    for idx, sku in enumerate(SKUS):
        sid = SLOT_IDS[idx]
        d = primary_dirs[sku]
        aid = _choose_initial_asset(obs, sku, d, primary_vars[sku])
        STATE['slot_conf'][sid] = {
            'sku': sku, 'channel': 'intent', 'direction': d,
            'variant': primary_vars[sku], 'asset_id': aid,
            'asset_switch_day': 9,
        }
    sec_vars = {'basic': 'b', 'travel': 'a', 'premium': 'b'}
    for idx, sku in enumerate(SKUS):
        sid = SLOT_IDS[idx + 3]
        ch = selected.get(sku, 'feed')
        if ch == 'opt_in' and _i(_partner_info(obs, sku).get('capacity_estimate')) <= 0:
            ch = 'feed'
        d = 'routine' if ch == 'feed' else 'offer'
        v = sec_vars.get(sku, 'a')
        aid = _choose_initial_asset(obs, sku, d, v)
        STATE['slot_conf'][sid] = {
            'sku': sku, 'channel': ch, 'direction': d,
            'variant': v, 'asset_id': aid,
            'asset_switch_day': 9,
        }
    STATE['slots_initialized'] = True

STATE.update({
    'slot_daily': {},
    'asset_stats_by_slot': {},
    'submitted_actions': {},
    'matured': {},
    'cm_sku_gross': {},
    'cm_sku_net': {},
    'daily_roi_cache': {},
    'asset_catalog_seen': {},
})


def _add_delivery_stat(d, spend, imp, sample, engaged):
    if not isinstance(d, dict):
        d = {}
    d['spend'] = _i(d.get('spend')) + max(0, _i(spend))
    d['impressions'] = _i(d.get('impressions')) + max(0, _i(imp))
    d['sample'] = _i(d.get('sample')) + max(0, _i(sample))
    d['engaged'] = _i(d.get('engaged')) + max(0, _i(engaged))
    d['days'] = _i(d.get('days')) + 1
    if sample and _i(sample) > 0:
        rate = max(0.0, min(1.0, _i(engaged) / float(max(1, _i(sample)))))
        old = d.get('rate_ema')
        d['rate_ema'] = rate if old is None else (0.65 * old + 0.35 * rate)
    return d


def _stat_rate(d):
    if not isinstance(d, dict):
        return None
    if d.get('sample', 0) > 0:
        return max(0.0, min(1.0, d.get('engaged', 0) / float(max(1, d.get('sample', 0)))))
    if d.get('rate_ema') is not None:
        return d['rate_ema']
    return None


def _update_sku_margin_ratio(led, sku):
    if not isinstance(led, dict):
        return
    g = _i(led.get('gross_fen'))
    rf = _i(led.get('refund_fen'))
    cf = _i(led.get('channel_fee_fen'))
    co = _i(led.get('cost_fen'))
    if g <= 0:
        return
    contrib = _i(led.get('contribution_fen'), g - rf - cf - co)
    rg = max(0.05, min(0.95, contrib / float(g)))
    old = STATE['cm_sku_gross'].get(sku)
    STATE['cm_sku_gross'][sku] = rg if old is None else (0.70 * old + 0.30 * rg)
    net = max(1, g - rf)
    rn = max(0.05, min(0.95, contrib / float(net)))
    old = STATE['cm_sku_net'].get(sku)
    STATE['cm_sku_net'][sku] = rn if old is None else (0.70 * old + 0.30 * rn)


def _ingest_reports(obs):
    r = _i(obs.get('round'), 1)
    STATE['index_by_day'][r] = _i(obs.get('category_interest_index'), 100)
    for aid, meta in (obs.get('asset_catalog') or {}).items():
        if isinstance(meta, dict):
            STATE['asset_catalog_seen'][aid] = meta
    for rep in obs.get('reports') or []:
        if not isinstance(rep, dict):
            continue
        day = _i(rep.get('day'), 0)
        if day <= 0 or day in STATE['processed_days']:
            continue
        STATE['processed_days'].add(day)
        daily = {
            'day': day,
            'media_spend_fen': max(0, _i(rep.get('media_spend_fen'))),
            'impressions': max(0, _i(rep.get('impressions'))),
            'new_orders': max(0, _i(rep.get('new_orders'))),
            'new_gross_gmv_fen': max(0, _i(rep.get('new_gross_gmv_fen'))),
            'signed_orders': max(0, _i(rep.get('signed_orders'))),
            'signed_by_sku': rep.get('signed_by_sku') or {},
            'public_market': rep.get('public_market') or {},
            'service_fee_fen': max(0, _i(rep.get('service_fee_fen'))),
        }
        STATE['daily'][day] = daily
        for row in rep.get('campaign_delivery') or []:
            if not isinstance(row, dict):
                continue
            sid = row.get('id') or ''
            sku = row.get('sku') or ''
            ch = row.get('channel') or ''
            aid = row.get('asset_id') or ''
            spend = max(0, _i(row.get('spend_fen')))
            imp = max(0, _i(row.get('impressions')))
            samp = max(0, _i(row.get('engagement_sample')))
            eng = max(0, _i(row.get('engaged')))
            if sid:
                STATE['slot_stats'][sid] = _add_delivery_stat(
                    STATE['slot_stats'].get(sid), spend, imp, samp, eng)
                STATE['slot_daily'][(sid, day)] = {
                    'spend': spend, 'impressions': imp, 'sample': samp, 'engaged': eng,
                }
            if aid:
                key = (sid, aid)
                STATE['asset_stats_by_slot'][key] = _add_delivery_stat(
                    STATE['asset_stats_by_slot'].get(key), spend, imp, samp, eng)
                STATE['asset_stats'][aid] = _add_delivery_stat(
                    STATE['asset_stats'].get(aid), spend, imp, samp, eng)
        mt = rep.get('matured')
        if isinstance(mt, dict):
            od = _i(mt.get('order_day'), 0)
            if od > 0:
                all_led = mt.get('new_customers') or {}
                g = max(0, _i(all_led.get('gross_fen')))
                rf = max(0, _i(all_led.get('refund_fen')))
                cf = max(0, _i(all_led.get('channel_fee_fen')))
                co = max(0, _i(all_led.get('cost_fen')))
                contrib = _i(all_led.get('contribution_fen'), g - rf - cf - co)
                if g > 0:
                    rg = max(0.05, min(0.95, contrib / float(g)))
                    STATE['cm_contrib_per_gross'] = 0.80 * STATE['cm_contrib_per_gross'] + 0.20 * rg
                net = max(1, g - rf)
                if net > 0 and g > 0:
                    rn = max(0.05, min(0.95, contrib / float(net)))
                    STATE['cm_contrib_per_net'] = 0.80 * STATE['cm_contrib_per_net'] + 0.20 * rn
                by = mt.get('by_sku') or {}
                for sku in SKUS:
                    led = ((by.get(sku) or {}).get('new') or {})
                    _update_sku_margin_ratio(led, sku)
                STATE['matured'][od] = {
                    'order_day': od,
                    'day': day,
                    'new_gross': g,
                    'new_refund': rf,
                    'new_contrib': contrib,
                    'associated_new_net_gmv': max(0, _i(mt.get('associated_new_net_gmv_fen'))),
                    'ad_associated_net_gmv': max(0, _i(mt.get('ad_associated_net_gmv_fen'))),
                }
        rr = rep.get('research_result')
        if isinstance(rr, dict):
            STATE['research'][_i(rr.get('measured_day'), day)] = rr
    _update_baseline()


def _update_baseline():
    d1 = STATE['daily'].get(1)
    if d1 and STATE.get('base_gmv_at_100') is None:
        idx = max(1, STATE['index_by_day'].get(1, 100))
        STATE['base_gmv_at_100'] = d1['new_gross_gmv_fen'] / (idx / 100.0)
        shares = {}
        total = 0
        for sku in SKUS:
            v = max(0, _i((d1.get('signed_by_sku') or {}).get(sku)))
            shares[sku] = v
            total += v
        if total > 0:
            STATE['sku_share_natural'] = {s: (shares[s] + 5.0) / (total + 15.0) for s in SKUS}
        else:
            STATE['sku_share_natural'] = {s: 1.0 / 3.0 for s in SKUS}
    # If an unexpectedly unpaid day occurs later, use it as an additional
    # natural-demand sample, but never let one noisy day dominate day 1.
    for day, d in STATE['daily'].items():
        if day == 1:
            continue
        if d.get('media_spend_fen', 0) == 0 and d.get('new_gross_gmv_fen', 0) > 0:
            idx = max(1, STATE['index_by_day'].get(day, 100))
            sample = d['new_gross_gmv_fen'] / (idx / 100.0)
            old = STATE.get('base_gmv_at_100')
            if old is not None:
                STATE['base_gmv_at_100'] = 0.88 * old + 0.12 * sample


def _sku_cm_net(obs, sku):
    v = STATE['cm_sku_net'].get(sku)
    if v is not None:
        return max(0.20, min(0.90, v))
    m, sale = _margin_info(obs, sku)
    return max(0.25, min(0.90, (m / float(max(1, sale))) * 0.93))


def _sku_cm_gross(obs, sku):
    v = STATE['cm_sku_gross'].get(sku)
    if v is not None:
        return max(0.15, min(0.90, v))
    m, sale = _margin_info(obs, sku)
    return max(0.20, min(0.90, m / float(max(1, sale)))) * 0.93


def _roi_observations():
    base = STATE.get('base_gmv_at_100')
    if base is None:
        return []
    out = []
    cm_g = max(0.15, min(0.90, STATE.get('cm_contrib_per_gross') or 0.50))
    cm_n = max(0.15, min(0.90, STATE.get('cm_contrib_per_net') or 0.52))
    for day in sorted(STATE['daily'].keys()):
        d = STATE['daily'][day]
        spend = _i(d.get('media_spend_fen'))
        if spend <= 0:
            continue
        idx = STATE['index_by_day'].get(day, 100)
        expected_nat = base * idx / 100.0
        lift_g = d.get('new_gross_gmv_fen', 0) - expected_nat
        lift_contrib = lift_g * cm_g
        mat = STATE['matured'].get(day)
        attr_contrib = None
        if mat is not None:
            attr_contrib = mat.get('associated_new_net_gmv', 0) * cm_n
        if attr_contrib is not None and attr_contrib > 0:
            contrib_est = min(lift_contrib, attr_contrib)
        else:
            contrib_est = lift_contrib
        roi = (contrib_est - spend) / float(max(1, spend))
        out.append({
            'day': day, 'spend': spend, 'contrib': contrib_est, 'roi': roi,
            'lift_contrib': lift_contrib, 'attr_contrib': attr_contrib,
        })
    return out


def _roi_summary():
    obs = _roi_observations()
    if not obs:
        return None, 0, 0.0
    obs = obs[-12:]
    total_spend = sum(o['spend'] for o in obs)
    total_contrib = sum(o['contrib'] for o in obs)
    cum_roi = (total_contrib - total_spend) / float(max(1, total_spend))
    recent = obs[-5:]
    rs = sum(o['spend'] for o in recent)
    rc = sum(o['contrib'] for o in recent)
    recent_roi = (rc - rs) / float(max(1, rs))
    if len(obs) < 3:
        roi = recent_roi
    else:
        roi = 0.55 * recent_roi + 0.45 * cum_roi
    confidence = sum(1 for o in obs if o['spend'] >= 100000)
    return roi, confidence, cum_roi


def _remaining_fen(obs):
    return max(0, _i(obs.get('budget_remaining_fen')))


def _daily_spend_target(obs, r):
    rem = _remaining_fen(obs)
    if rem <= 0 or r > 28:
        return 0
    days_left = max(1, 29 - r)
    roi, confidence, cum_roi = _roi_summary()
    if r == 2:
        return int(min(rem, rem * 0.002))
    if r == 3:
        return int(min(rem, rem * 0.003))
    if roi is None:
        mult = 0.45
    elif confidence <= 1:
        if roi > 0.30:
            mult = 0.75
        elif roi > 0.10:
            mult = 0.55
        elif roi > -0.10:
            mult = 0.35
        elif roi > -0.30:
            mult = 0.15
        else:
            mult = 0.04
    elif roi > 0.60:
        mult = 1.67
    elif roi > 0.30:
        mult = 1.40
    elif roi > 0.08:
        mult = 1.10
    elif roi > -0.10:
        mult = 0.60
    elif roi > -0.30:
        mult = 0.20
    elif roi > -0.50:
        mult = 0.06
    else:
        mult = 0.02
    # Repeated strong loss evidence: stop buying except for a tiny probe.
    if confidence >= 2 and (cum_roi <= -0.55 or roi <= -0.55):
        return int(min(rem, rem * 0.0006))
    if confidence == 0 and r > 4:
        mult = min(mult, 0.30)
    base = rem / float(days_left)
    target = base * mult
    cap_frac = 0.36
    if r >= 27 and roi is not None and roi > 0.10:
        cap_frac = 1.0
    elif r >= 25 and roi is not None and roi > 0.20:
        cap_frac = 0.70
    target = min(target, rem * cap_frac)
    return int(max(0, min(rem, target)))


def _research_scene_mult(obs, sku):
    scene = SCENES.get(sku, 'care')
    vals = []
    for rec in (STATE.get('research') or {}).values():
        if not isinstance(rec, dict) or rec.get('kind') != 'demand':
            continue
        ctx = ((rec.get('by_context') or {}).get(scene) or {})
        samp = _i(ctx.get('sample'))
        shop = _i(ctx.get('shopping_today'))
        if samp > 0:
            vals.append(shop / float(samp))
    if not vals:
        return 1.0
    return max(0.65, min(1.35, 0.55 + 1.0 * (sum(vals) / len(vals))))


def _research_channel_mult(obs, sku, channel):
    if channel not in ('feed', 'intent'):
        return 1.0
    scene = SCENES.get(sku, 'care')
    vals = []
    for rec in (STATE.get('research') or {}).values():
        if not isinstance(rec, dict) or rec.get('kind') != 'competition':
            continue
        ctx = ((rec.get('by_context') or {}).get(scene) or {})
        sub = ctx.get(channel) or {}
        samp = _i(sub.get('sample'))
        rival = _i(sub.get('rival_impressions'))
        if samp > 0:
            vals.append(rival / float(samp))
    if not vals:
        return 1.0
    avg = sum(vals) / len(vals)
    return max(0.70, min(1.20, 1.12 - 0.45 * avg))


def _slot_prior(obs, sid):
    cfg = STATE['slot_conf'].get(sid)
    if not cfg:
        return 0.5
    sku = cfg['sku']
    ch = cfg['channel']
    m, sale = _margin_info(obs, sku)
    mr = m / float(max(1, sale))
    opp = _interview_opp(obs, sku)
    chw = {'intent': 0.95, 'feed': 0.78, 'opt_in': 0.90}.get(ch, 0.75)
    pbw = 1.0
    if ch == 'opt_in':
        pb = _partner_info(obs, sku)
        resp = max(1, _i(pb.get('respondents'), 1))
        need = _i(pb.get('need_fit')) / float(resp)
        consider = _i(pb.get('already_consider_brand')) / float(resp)
        pbw = 0.70 + 0.55 * need + 0.20 * consider
        price = max(50, _i(pb.get('contact_price_fen'), 500))
        pbw *= 1.0 / (0.40 + price / 800.0)
    return max(0.01, mr * opp * chw * pbw * _research_scene_mult(obs, sku) * _research_channel_mult(obs, sku, ch))


def _slot_score(obs, sid, r):
    cfg = STATE['slot_conf'].get(sid) or {}
    ch = cfg.get('channel')
    sku = cfg.get('sku')
    st = STATE['slot_stats'].get(sid)
    prior = _slot_prior(obs, sid)
    if not st or st.get('impressions', 0) <= 0:
        if r <= 7:
            return max(prior, 0.10)
        return max(0.01, prior * 0.90)
    rate = _stat_rate(st)
    if rate is None:
        rate = 0.25
    spend = max(1, st.get('spend', 0))
    imp = max(1, st.get('impressions', 0))
    cpm = spend / float(imp)
    # Engagement rate is the available early quality signal.  Normalise by the
    # price paid per exposure so expensive inventory must demonstrate lift.
    q = (0.35 + 1.30 * rate) * (50.0 / max(10.0, cpm))
    ps = (obs.get('plan_status') or {}).get(sid) or {}
    stage = ps.get('learning_stage')
    sm = {'established': 1.16, 'developing': 1.05, 'exploring': 0.93}.get(stage, 1.0)
    # Normalise q to a sensible scale around the prior.
    return max(0.001, prior * (0.72 + 0.38 * min(3.0, q)) * sm)


def _slot_weight(obs, sid, r, roi):
    cfg = STATE['slot_conf'].get(sid)
    if not cfg:
        return 0.0
    sku = cfg['sku']
    ch = cfg['channel']
    if ch == 'opt_in':
        pb = _partner_info(obs, sku)
        if _i(pb.get('capacity_estimate')) <= 0:
            return 0.0
    base = _slot_score(obs, sid, r)
    st = STATE['slot_stats'].get(sid) or {}
    if _i(st.get('impressions')) == 0 and r <= 7:
        base = max(base, 0.08)
    if r <= 3:
        # Early exploration across all six slots.
        base *= 1.15
    # If a slot has demonstrated poor engagement, starve it after early days.
    if r >= 8 and _stat_rate(st) is not None and _stat_rate(st) < 0.08:
        base *= 0.55
    if roi is not None and roi < -0.10 and r >= 8:
        if _stat_rate(st) is None or _stat_rate(st) < 0.18:
            base *= 0.55
    return max(0.0, base)


def _allocate(obs, r, total):
    if total <= 0:
        return {}
    _init_slot_configs(obs)
    roi, _, _ = _roi_summary()
    weights = {}
    for sid in SLOT_IDS:
        weights[sid] = _slot_weight(obs, sid, r, roi)
    # Keep only top slots if the budget is very small.
    items = sorted(weights.items(), key=lambda kv: (-kv[1], kv[0]))
    if total < 500000:
        items = items[:3]
    elif total < 1500000:
        items = items[:4]
    elif total < 3000000:
        items = items[:5]
    weights = dict(items)
    tw = sum(max(0.0, v) for v in weights.values()) or 1.0
    budgets = {sid: int(total * max(0.0, v) / tw) for sid, v in weights.items()}
    # Partner capacity gives a hard practical cap; keep 2% headroom.
    caps = {}
    for sid in list(budgets.keys()):
        cfg = STATE['slot_conf'].get(sid) or {}
        if cfg.get('channel') == 'opt_in':
            sku = cfg.get('sku')
            cap = _partner_capacity(obs, sku) * max(1, _channel_price(obs, sku, 'opt_in'))
            cap = max(0, int(cap * 0.98))
            caps[sid] = cap
            budgets[sid] = min(budgets[sid], cap)
    # Redistribute residual to uncapped slots.
    for _ in range(5):
        residual = total - sum(budgets.values())
        if residual <= 5:
            break
        elig = [s for s in budgets if s not in caps or budgets[s] < caps[s]]
        if not elig:
            break
        ew = sum(max(0.0, weights.get(s, 0.0)) for s in elig) or 1.0
        added = 0
        for sid in elig:
            add = int(residual * max(0.0, weights.get(sid, 0.0)) / ew)
            if sid in caps:
                add = min(add, caps[sid] - budgets[sid])
            add = max(0, add)
            budgets[sid] += add
            added += add
        if added <= 0:
            break
    return budgets


def _partner_capacity(obs, sku):
    return max(0, _i(_partner_info(obs, sku).get('capacity_estimate')))


def _target_bps(obs, sku, r):
    cgn = _sku_cm_net(obs, sku)
    if r <= 4:
        return 0
    # Target net revenue / spend around 1.0 / contribution margin.
    target = 1.04 / max(0.15, cgn)
    # Rarely ask for more than 6x; this is only a quality filter, not a hard cap
    # on actual delivery.
    target = max(1.25, min(6.0, target))
    return int(target * 10000)


def _recent_slot_delivery_ratio(sid, r):
    vals = []
    for day in range(max(2, r - 5), r):
        d = STATE['slot_daily'].get((sid, day))
        if not d:
            continue
        pb = STATE['prev_slot_budget'].get((sid, day))
        if pb and pb > 0:
            vals.append(d.get('spend', 0) / float(pb))
    if not vals:
        return None
    return sum(vals) / float(len(vals))


def _select_asset(obs, sid, r):
    cfg = STATE['slot_conf'].get(sid)
    if not cfg:
        return None
    ac = obs.get('asset_catalog') or {}
    sku = cfg.get('sku')
    cur = cfg.get('asset_id')
    switch_day = _i(cfg.get('asset_switch_day'), 9)
    # Structured exploration: rotate each slot through all six initial variants
    # before attempting exploitation.  This is deterministic and budget-neutral.
    if r <= _i(STATE.get('explore_rounds'), 10):
        order = STATE['slot_asset_order'].get(sid)
        if not order:
            order = []
            for aid, meta in ac.items():
                if isinstance(meta, dict) and meta.get('sku') == sku and meta.get('route') == 'initial':
                    order.append(aid)
            order.sort()
            STATE['slot_asset_order'][sid] = order
        if order:
            # Offset slots so that the six slots do not all show the same asset.
            idx0 = SLOT_IDS.index(sid) if sid in SLOT_IDS else 0
            aid = order[(r - 2 + idx0) % len(order)]
            cfg['asset_id'] = aid
            return aid
    # Keep the initial asset until it has had enough delivery to form a view.
    st = STATE['slot_stats'].get(sid) or {}
    if cur and _asset_sku(obs, cur) == sku:
        cur_st = STATE['asset_stats_by_slot'].get((sid, cur)) or {}
        if r < switch_day or _i(cur_st.get('impressions')) < 3000:
            return cur
    cands = []
    for aid, meta in ac.items():
        if not isinstance(meta, dict) or meta.get('sku') != sku:
            continue
        ast = STATE['asset_stats_by_slot'].get((sid, aid))
        if ast and ast.get('impressions', 0) > 0:
            rate = _stat_rate(ast)
            if rate is None:
                rate = 0.25
            score = 0.30 + 1.25 * rate
            score += 0.015 * min(6, _i(ast.get('days')))
        else:
            d = meta.get('direction')
            score = {'offer': 0.45, 'proof': 0.44, 'routine': 0.42}.get(d, 0.42)
            if d == cfg.get('direction'):
                score += 0.02
        # Prefer the current asset unless another has clearly better observed or
        # prior quality; this reduces churn and preserves learning.
        if aid == cur:
            score += 0.015
        cands.append((score, str(aid), aid))
    if not cands:
        return cur if cur and _asset_sku(obs, cur) == sku else None
    cands.sort(key=lambda x: (-x[0], x[1]))
    best = cands[0][2]
    if best != cur and cur and _asset_sku(obs, cur) == sku:
        # Require a meaningful improvement before switching.
        cur_score = None
        for sc, _, aid in cands:
            if aid == cur:
                cur_score = sc
                break
        if cur_score is not None and cands[0][0] < cur_score + 0.025:
            best = cur
    cfg['asset_id'] = best
    return best


def _campaigns(obs, r, reserve_fen=0):
    _init_slot_configs(obs)
    total = _daily_spend_target(obs, r)
    rem = max(0, _remaining_fen(obs) - max(0, _i(reserve_fen)))
    total = min(total, rem)
    budgets = _allocate(obs, r, total)
    out = []
    for sid in SLOT_IDS:
        b = _i(budgets.get(sid))
        if b <= 0:
            continue
        cfg = STATE['slot_conf'].get(sid)
        if not cfg:
            continue
        sku = cfg['sku']
        ch = cfg['channel']
        if r <= 8 and sid in SLOT_IDS[3:] and (r + SLOT_IDS.index(sid)) % 2 == 0:
            if ch == 'feed' and _partner_capacity(obs, sku) > 0:
                ch = 'opt_in'
            elif ch == 'opt_in':
                ch = 'feed'
        if ch == 'opt_in':
            cap = _partner_capacity(obs, sku) * max(1, _channel_price(obs, sku, 'opt_in'))
            b = min(b, max(0, int(cap * 0.98)))
            if b <= 0:
                ch = 'feed'
        aid = _select_asset(obs, sid, r)
        if not aid or _asset_sku(obs, aid) != sku:
            continue
        bps = _target_bps(obs, sku, r)
        # If the platform delivered much less than authorized, relax target.
        if r > 6 and bps > 0:
            ratio = _recent_slot_delivery_ratio(sid, r)
            if ratio is not None and ratio < 0.72:
                bps = int(bps * max(0.40, ratio / 0.72))
        bps = int(max(0, min(90000, bps)))
        out.append({
            'id': sid,
            'sku': sku,
            'channel': ch,
            'asset_id': aid,
            'objective': 'new_customer',
            'budget_fen': int(b),
            'target_net_roas_bps': bps,
        })
    # Hard budget safety.
    tb = sum(c['budget_fen'] for c in out)
    if tb > rem:
        scale = rem / float(max(1, tb))
        for c in out:
            c['budget_fen'] = int(c['budget_fen'] * scale)
    out = [c for c in out if c['budget_fen'] > 0]
    return out


def decide(observation):
    obs = observation if isinstance(observation, dict) else {}
    r = _i(obs.get('round'), 1)
    _ingest_reports(obs)
    if r > 28:
        return {}
    rem = _remaining_fen(obs)
    # Day 1 is dark for media, but we buy a cheap demand sample.
    if r <= 1:
        return {'research': 'demand'} if rem >= 360000 else {}
    research = None
    if r == 2 and rem >= 360000 + 1000000:
        research = 'competition'
    elif r in (8, 15) and rem >= 5000000:
        roi, conf, cum = _roi_summary()
        if roi is None or roi > -0.15:
            research = 'competition'
    reserve = 360000 if research else 0
    campaigns = _campaigns(obs, r, reserve)
    # Remember this day's slot authorisations for next-day delivery diagnostics.
    for c in campaigns:
        STATE['prev_slot_budget'][(c['id'], r)] = c['budget_fen']
    STATE['submitted_actions'][r] = campaigns
    action = {'campaigns': campaigns}
    if research:
        action['research'] = research
    return action
