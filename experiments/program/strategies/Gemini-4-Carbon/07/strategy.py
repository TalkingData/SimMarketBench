import math

CREATORS = (
    'tech_lab', 'desk_tech', 'weekday_style', 'capsule_style',
    'city_ride', 'weekend_trip', 'rail_trip', 'office_notes'
)
BRIEFS = ('device', 'outfit', 'ride', 'packing', 'organize')
NATIVE_BRIEF = {
    'tech_lab': 'device',
    'desk_tech': 'device',
    'weekday_style': 'outfit',
    'capsule_style': 'outfit',
    'city_ride': 'ride',
    'weekend_trip': 'packing',
    'rail_trip': 'packing',
    'office_notes': 'organize',
}
SAME_CAT_PEER = {
    'tech_lab': 'desk_tech',
    'desk_tech': 'tech_lab',
    'weekday_style': 'capsule_style',
    'capsule_style': 'weekday_style',
    'weekend_trip': 'rail_trip',
    'rail_trip': 'weekend_trip',
}

_STATE = None

def _new_state():
    return {
        'last_day': 0,
        'daily_orders': {},
        'daily_pre_orders': {},
        'daily_returns': {},
        'daily_market_mult': {},
        'daily_claims': {},
        'first_pub_day': 999,
        'published_posts': [],
        'planned_meta': {},
        'seen_panels': set(),
        'panel_scores': {c: [] for c in CREATORS},
        'all_panel_intends': [],
        'view_ratios': {c: [] for c in CREATORS},
        'creator_claim_credit': {c: 0.0 for c in CREATORS},
        'creator_realized_views': {c: 0.0 for c in CREATORS},
        'bid_history': {},
        'clear_mult': {c: 1.015 for c in CREATORS},
        'outbid_cnt': 0,
        'sign_cnt': 0,
        'comp_brand_win': [],
        'pre_kept': 0,
        'pre_refunds': 0,
        'pre_signed_posts': [],
        'pre_orders_by_key': {},
        'overlap_jaccard': {},
        'surveyed_pairs': set(),
        'cum_committed_pre_fb': 0,
        'norm_view_equiv': 0.0,
    }

def _market_demand_mult(market):
    shop = market.get('shopping_index') or {}
    sub = market.get('substitute_yuan') or {}
    vals = []
    for b in BRIEFS:
        sh = float(shop.get(b, 100)) / 100.0
        sp = sub.get(b)
        if sp is None:
            sm = 1.16
        else:
            sm = max(0.52, min(1.28, 0.85 + (float(sp) - 399.0) / 280.0))
        vals.append(sh * sm)
    return sum(vals) / len(vals) if vals else 1.0

def _scene_brief_mult(market, creator, brief):
    feed = float((market.get('feed_index') or {}).get(brief, 100)) / 100.0
    spons = float((market.get('sponsored_index') or {}).get(brief, 100)) / 100.0
    scene = float((market.get('scene_index') or {}).get(brief, 100)) / 100.0
    shop = float((market.get('shopping_index') or {}).get(brief, 100)) / 100.0
    sp = (market.get('substitute_yuan') or {}).get(brief)
    if sp is None:
        sub_m = 1.16
    else:
        sub_m = max(0.52, min(1.28, 0.85 + (float(sp) - 399.0) / 280.0))
    native_m = 1.24 if NATIVE_BRIEF.get(creator) == brief else 0.87
    reach_m = pow(max(0.45, feed * spons), 0.78)
    conv_m = native_m * pow(max(0.45, scene * shop), 0.68) * pow(sub_m, 0.78)
    return reach_m, conv_m

def _creator_prior_q(card):
    saves = float((card or {}).get('prior_saves_per_1000_views', 30))
    return max(0.52, min(1.75, pow(max(8.0, saves) / 30.0, 0.78)))

def _update_state(st, obs):
    day = int(obs.get('day', 1))
    market = obs.get('market') or {}
    st['daily_market_mult'][day] = _market_demand_mult(market)
    creators = obs.get('creators') or {}

    comp = obs.get('comparison_panel') or {}
    if int(comp.get('sampled', 0)) >= 10:
        st['comp_brand_win'].append(float(comp.get('brand', 0)) / float(comp['sampled']))

    res = obs.get('research') or {}
    rc_list = res.get('creators') or []
    if len(rc_list) == 2 and int(res.get('sample', 0)) > 0:
        c1, c2 = str(rc_list[0]), str(rc_list[1])
        if c1 in CREATORS and c2 in CREATORS and c1 != c2:
            pair = tuple(sorted((c1, c2)))
            st['overlap_jaccard'][pair] = float(res.get('both_follow', 0)) / float(res['sample'])
            st['surveyed_pairs'].add(pair)

    pre_rec = obs.get('presale_receipt')
    if isinstance(pre_rec, dict):
        p_rday = int(pre_rec.get('day', day - 1))
        mat = pre_rec.get('matured')
        if isinstance(mat, dict):
            st['pre_kept'] += int(mat.get('kept', 0))
            st['pre_refunds'] += int(mat.get('refunds', 0))
        for item in pre_rec.get('signed') or []:
            c = item.get('creator')
            sd = item.get('slot_day')
            u = item.get('units', 0)
            if c in CREATORS and sd is not None:
                st['pre_signed_posts'].append({'creator': c, 'day': int(sd), 'units': int(u)})
        day_pre_tot = 0
        for item in pre_rec.get('orders') or []:
            c = item.get('creator')
            sd = item.get('slot_day')
            u = int(item.get('units', 0))
            day_pre_tot += u
            if c in CREATORS and sd is not None:
                k = (c, int(sd))
                st['pre_orders_by_key'][k] = st['pre_orders_by_key'].get(k, 0) + u
        st['daily_pre_orders'][p_rday] = day_pre_tot

    rec = obs.get('recent') or {}
    rday = rec.get('day')
    if rday is not None:
        rday = int(rday)
        st['daily_orders'][rday] = int(rec.get('orders', 0))
        st['daily_returns'][rday] = int(rec.get('returns', 0))

        contracts = rec.get('contracts') or {}
        prev_bids = st['bid_history'].get(rday, {})
        for c, status in contracts.items():
            if c not in CREATORS:
                continue
            binfo = prev_bids.get(c)
            if binfo:
                if status in ('signed', 'renewed'):
                    st['planned_meta'][(c, binfo['slot_day'])] = {
                        'brief': binfo['brief'],
                        'is_presale': False,
                        'mod': binfo['mod'],
                    }
                    if st['first_pub_day'] == 999:
                        st['cum_committed_pre_fb'] += binfo['cost_yuan']
                elif status == 'presale_signed':
                    st['planned_meta'][(c, binfo['slot_day'])] = {
                        'brief': binfo['brief'],
                        'is_presale': True,
                        'mod': binfo['mod'],
                    }
                    if st['first_pub_day'] == 999:
                        st['cum_committed_pre_fb'] += binfo['cost_yuan']

            if binfo and binfo['deal'] in ('single', 'option'):
                ratio = float(binfo['bid']) / float(max(1, binfo['ask']))
                if status == 'outbid':
                    st['outbid_cnt'] += 1
                    st['clear_mult'][c] = min(1.48, max(st['clear_mult'][c], ratio + 0.065))
                    tot_att = st['outbid_cnt'] + st['sign_cnt']
                    if tot_att >= 3 and (float(st['outbid_cnt']) / float(tot_att)) > 0.28:
                        for oc in CREATORS:
                            if oc != c:
                                st['clear_mult'][oc] = min(1.36, max(st['clear_mult'][oc], ratio + 0.02))
                elif status == 'signed':
                    st['sign_cnt'] += 1
                    st['clear_mult'][c] = max(1.00, 0.65 * st['clear_mult'][c] + 0.35 * max(1.00, ratio - 0.015))

        by_c = rec.get('by_creator') or {}
        day_claims = {}
        for c in CREATORS:
            cdata = by_c.get(c) or {}
            pubs = int(cdata.get('publications', 0))
            gviews = int(cdata.get('gross_views', 0))
            clm = int(cdata.get('attribution_claims', 0))
            day_claims[c] = clm
            if pubs > 0:
                st['first_pub_day'] = min(st['first_pub_day'], rday)
                meta = st['planned_meta'].get((c, rday)) or {}
                is_pre = bool(meta.get('is_presale', any(ps['creator'] == c and ps['day'] == rday for ps in st['pre_signed_posts'])))
                mod_val = float(meta.get('mod', _creator_prior_q(creators.get(c)) * 1.05))
                st['published_posts'].append({
                    'creator': c,
                    'day': rday,
                    'views': gviews,
                    'pubs': pubs,
                    'is_presale': is_pre,
                    'mod': max(0.25, mod_val),
                })
                prior_v = max(500.0, float((creators.get(c) or {}).get('prior_avg_views', 5000)))
                st['view_ratios'][c].append((float(gviews) / float(pubs)) / prior_v)
        st['daily_claims'][rday] = day_claims

    for pan in obs.get('post_panels') or []:
        c = pan.get('creator')
        pday = pan.get('post_day')
        br = pan.get('brief')
        key = (c, pday, br)
        if c in CREATORS and key not in st['seen_panels']:
            st['seen_panels'].add(key)
            surv = max(1.0, float(pan.get('surveyed', 1)))
            intend_rate = float(pan.get('intending', 0)) / surv
            detail_rate = float(pan.get('opened_details', 0)) / surv
            st['panel_scores'][c].append((intend_rate, detail_rate))
            st['all_panel_intends'].append(intend_rate)

def _settled_order_count(st, day):
    settled = sum(cnt for d, cnt in st['daily_orders'].items() if d <= day - 7)
    return settled + st['pre_kept'] + st['pre_refunds']

def _estimate_refund_rate(st, day):
    settled_orders = 0
    obs_returns = 0
    for d, ret in st['daily_returns'].items():
        if d >= 7:
            obs_returns += ret
    for d, ord_cnt in st['daily_orders'].items():
        if d <= day - 7:
            settled_orders += ord_cnt
    alpha = 2.0 + obs_returns + st['pre_refunds']
    beta = 10.5 + max(0, settled_orders - obs_returns) + st['pre_kept']
    return max(0.04, min(0.95, alpha / (alpha + beta)))

def _estimate_organic_and_lift(st, obs):
    day = int(obs.get('day', 1))
    total_pool = 32000.0

    pure_rates = []
    unclaimed_bounds = []
    cum_sold = 0.0
    for d in sorted(st['daily_orders'].keys()):
        ord_d = float(st['daily_orders'][d])
        pre_d = float(st['daily_pre_orders'].get(d, 0))
        mm = max(0.45, st['daily_market_mult'].get(d, 1.0))
        rem_frac = max(0.18, (total_pool - cum_sold) / total_pool)
        if d <= st['first_pub_day']:
            pure_rates.append(ord_d / (mm * rem_frac))
        else:
            clm_sum = float(sum(st['daily_claims'].get(d, {}).values()))
            unclaimed = max(0.0, ord_d - clm_sum)
            unclaimed_bounds.append((unclaimed * 1.08) / (mm * rem_frac))
        cum_sold += ord_d + pre_d

    if pure_rates:
        w = float(len(pure_rates))
        base_daily_org = (0.35 * 92.0 + sum(pure_rates)) / (0.35 + w)
    elif unclaimed_bounds:
        base_daily_org = sum(unclaimed_bounds) / len(unclaimed_bounds)
    else:
        base_daily_org = 92.0

    cum_orders_so_far = float(sum(st['daily_orders'].values()) + sum(st['pre_orders_by_key'].values()))
    sim_sold = cum_orders_so_far
    avg_mm = sum(st['daily_market_mult'].values()) / max(1, len(st['daily_market_mult']))
    cur_mm = max(0.55, min(1.35, 0.45 * st['daily_market_mult'].get(day, 1.0) + 0.55 * avg_mm))

    cum_pub_views = sum(float(p['views']) for p in st['published_posts']) + 5000.0 * len(obs.get('ongoing') or [])
    aware_org_boost = 1.0 + min(0.24, 0.24 * (1.0 - math.exp(-cum_pub_views / 45000.0)))

    proj_rem_organic = 0.0
    for _ in range(day, 50):
        rem_frac = max(0.06, (total_pool - sim_sold) / total_pool)
        d_org = base_daily_org * cur_mm * rem_frac * aware_org_boost
        proj_rem_organic += d_org
        sim_sold += d_org

    excess_orders = 0.0
    creator_credits = {c: 0.0 for c in CREATORS}
    sim_s = 0.0
    views_up_to = 0.0
    pubs_by_day = {}
    for p in st['published_posts']:
        pubs_by_day.setdefault(p['day'], []).append(p)

    for d in sorted(st['daily_orders'].keys()):
        ord_d = float(st['daily_orders'][d])
        pre_d = float(st['daily_pre_orders'].get(d, 0))
        mm = max(0.45, st['daily_market_mult'].get(d, 1.0))
        rem_frac = max(0.15, (total_pool - sim_s) / total_pool)
        aw_d = 1.0 + min(0.22, 0.22 * (1.0 - math.exp(-views_up_to / 45000.0)))
        est_org_d = base_daily_org * mm * rem_frac * aw_d
        if d > st['first_pub_day']:
            tot_d = ord_d + pre_d
            exc = max(-0.25 * est_org_d, tot_d - est_org_d)
            excess_orders += exc
            day_clm = st['daily_claims'].get(d, {})
            tot_c = float(sum(day_clm.values()))
            reg_exc = max(0.0, ord_d - est_org_d)
            if tot_c > 0 and reg_exc > 0:
                for c, cv in day_clm.items():
                    if cv > 0:
                        creator_credits[c] += reg_exc * (float(cv) / tot_c)
        sim_s += ord_d + pre_d
        for p in pubs_by_day.get(d, []):
            views_up_to += float(p['views'])

    norm_view_equiv = 0.0
    creator_view_equiv = {c: 0.0 for c in CREATORS}
    for p in st['published_posts']:
        pday = p['day']
        elapsed = (day - 1) - pday
        if elapsed >= 1:
            frac_realized = 1.0 - pow(0.80, elapsed)
            raw_veq = (float(p['views']) / 1000.0) * frac_realized
            pre_mult = 1.25 if p.get('is_presale') else 1.0
            norm_veq = raw_veq * p.get('mod', 1.0) * pre_mult
            norm_view_equiv += norm_veq
            if not p.get('is_presale'):
                creator_view_equiv[p['creator']] += raw_veq * max(0.3, p.get('mod', 1.0) / max(0.5, _creator_prior_q((obs.get('creators') or {}).get(p['creator']))))

    st['creator_claim_credit'] = creator_credits
    st['creator_realized_views'] = creator_view_equiv
    st['norm_view_equiv'] = norm_view_equiv

    comp_mult = 1.0
    if st['comp_brand_win']:
        recent_bw = st['comp_brand_win'][-6:]
        avg_bw = sum(recent_bw) / len(recent_bw)
        comp_mult = max(0.55, min(1.48, avg_bw / 0.32))

    panel_lift_signal = 1.0
    if st['all_panel_intends']:
        avg_pi = sum(st['all_panel_intends']) / len(st['all_panel_intends'])
        panel_lift_signal = max(0.30, min(1.45, max(0.01, avg_pi - 0.045) / 0.115))

    org_demand_signal = max(0.72, min(1.28, pow(base_daily_org / 92.0, 0.30)))
    prior_conv_per_1k = 34.0 * comp_mult * org_demand_signal * panel_lift_signal

    if norm_view_equiv > 0.30:
        emp_conv = max(0.5, excess_orders / norm_view_equiv)
        weight = min(0.95, norm_view_equiv / (norm_view_equiv + 2.0))
        global_conv_per_1k = (1.0 - weight) * prior_conv_per_1k + weight * emp_conv
    else:
        global_conv_per_1k = prior_conv_per_1k

    return base_daily_org, proj_rem_organic, global_conv_per_1k

def _creator_quality_mult(st, card, c, global_conv_1k):
    q = _creator_prior_q(card)

    panels = st['panel_scores'][c]
    if panels:
        avg_int = sum(x[0] for x in panels) / len(panels)
        avg_det = sum(x[1] for x in panels) / len(panels)
        q_pan = 0.52 * (avg_int / 0.16) + 0.48 * (avg_det / 0.24)
        q_pan = max(0.38, min(2.15, q_pan))
        w_p = min(0.68, len(panels) * 0.36)
        q = (1.0 - w_p) * q + w_p * q_pan

    veq = st['creator_realized_views'].get(c, 0.0)
    if veq >= 1.8 and global_conv_1k > 1.0:
        c_emp = st['creator_claim_credit'].get(c, 0.0) / veq
        q_clm = max(0.38, min(2.15, c_emp / global_conv_1k))
        w_c = min(0.45, veq / (veq + 8.0))
        q = (1.0 - w_c) * q + w_c * q_clm

    return q

def _estimate_post_orders(st, obs, c, brief, slot_day, extra_scheduled, global_conv_1k):
    creators = obs.get('creators') or {}
    card = creators[c]
    market = obs.get('market') or {}
    day = int(obs.get('day', 1))
    ongoing = list(obs.get('ongoing') or []) + extra_scheduled

    reach_m, conv_m = _scene_brief_mult(market, c, brief)
    prior_v = max(500.0, float(card.get('prior_avg_views', 5000)))
    aud_est = max(1000.0, float(card.get('audience_estimate', prior_v * 1.6)))
    if st['view_ratios'][c]:
        vr = sum(st['view_ratios'][c]) / len(st['view_ratios'][c])
        vr = max(0.55, min(1.55, 0.45 + 0.55 * vr))
    else:
        vr = 1.0

    near_views = 0.0
    for p in st['published_posts']:
        if p['creator'] == c and (slot_day - 7 <= p['day'] <= slot_day - 1):
            near_views += float(p['views'])
    for p in ongoing:
        if p.get('creator') == c and (slot_day - 7 <= int(p.get('day', 0)) <= slot_day + 3):
            near_views += prior_v * 0.85
    for ps in st['pre_signed_posts']:
        if ps['creator'] == c and ps['day'] >= day and (slot_day - 7 <= ps['day'] <= slot_day + 3):
            near_views += prior_v * 0.85
    fatigue_m = 1.0 / (1.0 + near_views / (1.60 * prior_v))
    exp_views = prior_v * vr * reach_m * fatigue_m

    all_c_days = (
        [p['day'] for p in st['published_posts'] if p['creator'] == c]
        + [ps['day'] for ps in st['pre_signed_posts'] if ps['creator'] == c and ps['day'] >= day]
        + [int(p.get('day', 0)) for p in ongoing if p.get('creator') == c]
    )
    recent_own = sum(1 for pd in all_c_days if abs(slot_day - pd) <= 9)
    older_own = sum(1 for pd in all_c_days if abs(slot_day - pd) > 9)
    reach_intensity = min(1.35, max(0.65, (prior_v / aud_est) / 0.60))

    peer = SAME_CAT_PEER.get(c)
    recent_peer = 0
    older_peer = 0
    overlap_w = 0.24
    if peer:
        pair = tuple(sorted((c, peer)))
        if pair in st['overlap_jaccard']:
            j = st['overlap_jaccard'][pair]
            overlap_w = (2.0 * j) / (1.0 + j) * 0.60
        all_p_days = (
            [p['day'] for p in st['published_posts'] if p['creator'] == peer]
            + [ps['day'] for ps in st['pre_signed_posts'] if ps['creator'] == peer and ps['day'] >= day]
            + [int(p.get('day', 0)) for p in ongoing if p.get('creator') == peer]
        )
        recent_peer = sum(1 for pd in all_p_days if abs(slot_day - pd) <= 9)
        older_peer = sum(1 for pd in all_p_days if abs(slot_day - pd) > 9)

    own_pen = (0.34 * recent_own + 0.16 * older_own) * reach_intensity
    peer_pen = overlap_w * recent_peer + (0.38 * overlap_w) * older_peer
    sat_m = max(0.32, 1.0 / (1.0 + own_pen + peer_pen))

    shop_days_left = max(0, 49 - int(slot_day))
    if shop_days_left <= 0:
        return 0.0, exp_views, 1.0
    horizon_m = 1.0 - pow(0.80, shop_days_left)

    cum_sold = float(sum(st['daily_orders'].values()) + sum(st['pre_orders_by_key'].values()))
    pool_m = max(0.20, (32000.0 - cum_sold) / 32000.0)
    qual_m = _creator_quality_mult(st, card, c, global_conv_1k)

    mod_no_horizon = qual_m * conv_m * sat_m * pool_m
    exp_orders = (exp_views / 1000.0) * global_conv_1k * mod_no_horizon * horizon_m
    return max(0.0, exp_orders), exp_views, mod_no_horizon

def _best_brief(st, obs, c, slot_day, extra_scheduled, global_conv_1k):
    best_b = NATIVE_BRIEF.get(c, 'device')
    best_ord = -1.0
    best_views = 0.0
    best_mod = 1.0
    for b in BRIEFS:
        eo, evw, mod = _estimate_post_orders(st, obs, c, b, slot_day, extra_scheduled, global_conv_1k)
        if eo > best_ord:
            best_ord = eo
            best_b = b
            best_views = evw
            best_mod = mod
    return best_b, best_ord, best_views, best_mod

def decide(observation):
    global _STATE
    day = int(observation.get('day', 1))
    rnd = int(observation.get('round', day))
    if _STATE is None or day == 1 or rnd == 1 or day <= _STATE['last_day']:
        _STATE = _new_state()
    st = _STATE
    _update_state(st, observation)
    st['last_day'] = day

    if day > 35:
        return {}

    rem_fen = int(observation.get('remaining_fen', 0))
    stock_units = int(observation.get('stock_units', 0))
    presale_cap = int(observation.get('presale_capacity', 0))
    creators = observation.get('creators') or {}

    settled_n = _settled_order_count(st, day)
    r_raw = _estimate_refund_rate(st, day)
    r_cushion = 0.025 * max(0.0, 1.0 - float(settled_n) / 160.0)
    r_hat = min(0.95, r_raw + r_cushion)
    margin_reg = 192.35 - 388.05 * r_hat
    base_daily_org, proj_rem_org, global_conv_1k = _estimate_organic_and_lift(st, observation)

    total_reg_stock = float(stock_units + (3000 if day < 22 else 0))

    committed_ad_orders = 0.0
    for p in observation.get('ongoing') or []:
        pc = p.get('creator')
        pb = p.get('brief', 'device')
        pd = int(p.get('day', day + 1))
        if pc in creators:
            eo, _, _ = _estimate_post_orders(st, observation, pc, pb, pd, [], global_conv_1k)
            committed_ad_orders += eo
    for p in st['published_posts']:
        elapsed = (day - 1) - p['day']
        if 0 <= elapsed <= 14:
            if p.get('is_presale') and elapsed < 5:
                rem_tail = pow(0.80, 5)
            else:
                rem_tail = pow(0.80, max(0, elapsed))
            committed_ad_orders += (float(p['views']) / 1000.0) * global_conv_1k * p.get('mod', 1.0) * rem_tail

    reg_headroom = total_reg_stock - proj_rem_org - committed_ad_orders

    cpa_samples = []
    for c, card in creators.items():
        sday = card.get('slot_day')
        ask = float(card.get('ask_yuan', 0))
        if sday is not None and ask > 0:
            _, eo_s, _, _ = _best_brief(st, observation, c, int(sday), [], global_conv_1k)
            if eo_s > 1.0:
                cpa_samples.append((ask * st['clear_mult'][c]) / eo_s)
    cpa_samples.sort()
    top_cpa = (sum(cpa_samples[:3]) / len(cpa_samples[:3])) if cpa_samples else 60.0
    affordable_reg_orders = (float(rem_fen) / 100.0) / max(22.0, top_cpa * 1.08)

    if day == 1:
        stock_factor = 0.80
    else:
        if reg_headroom <= 120.0:
            stock_factor = 0.0
        elif reg_headroom < 980.0:
            stock_factor = (reg_headroom - 120.0) / 860.0
        else:
            stock_factor = 1.0

    eff_margin_reg = max(0.0, margin_reg) * stock_factor

    if day == 1:
        budget_binding_w = 0.75
    elif reg_headroom <= 180.0:
        budget_binding_w = 0.0
    else:
        scarcity_ratio = reg_headroom / max(1.0, affordable_reg_orders)
        budget_binding_w = max(0.0, min(1.0, (scarcity_ratio - 0.78) / 0.65))

    reserved_option_fen = 0
    for c, card in creators.items():
        opt = card.get('option')
        if isinstance(opt, dict):
            if day < int(opt['open_day']) and int(opt['expires']) >= int(opt['open_day']):
                _, eo_opt, _, _ = _best_brief(st, observation, c, int(opt['day']), [], global_conv_1k)
                if eo_opt * eff_margin_reg > float(opt['strike_yuan']) * 1.14:
                    reserved_option_fen += int(opt['strike_yuan']) * 100

    has_feedback = st.get('norm_view_equiv', 0.0) >= 0.6 or day >= 6

    # 1. Evaluate Presale candidates
    best_presale = None
    best_presale_net = 0.0
    if presale_cap > 0 and margin_reg > 10.0 and day >= 2:
        if reg_headroom <= 200.0 or budget_binding_w <= 0.20:
            cannib_frac = max(0.0, min(0.10, reg_headroom / 2500.0))
        else:
            cannib_frac = min(0.25, proj_rem_org / 32000.0) * budget_binding_w

        for c in CREATORS:
            card = creators.get(c)
            if not card:
                continue
            pcard = card.get('presale')
            if not isinstance(pcard, dict):
                continue
            p_units = int(pcard.get('units', 0))
            p_day = int(pcard.get('day', 99))
            guar = int(pcard.get('guarantee_yuan', 0))
            comm = int(pcard.get('commission_yuan', 36))
            if p_units <= 0 or p_units > presale_cap or p_day > 42:
                continue
            lock_fen = (guar + p_units * comm) * 100
            if lock_fen > rem_fen:
                continue
            if not has_feedback and reg_headroom > 1400.0:
                continue

            pbrief, eo_reg, p_views, p_mod = _best_brief(st, observation, c, p_day, [], global_conv_1k)
            n_pre_days = min(5, max(0, 49 - p_day))
            if n_pre_days <= 0:
                continue
            denom_h = max(0.20, 1.0 - pow(0.80, max(1, 49 - p_day)))
            five_day_share = (1.0 - pow(0.80, n_pre_days)) / denom_h

            cum_sold = float(sum(st['daily_orders'].values()) + sum(st['pre_orders_by_key'].values()))
            pool_m = max(0.20, (32000.0 - cum_sold) / 32000.0)
            viewer_base_5d = p_views * pool_m * (base_daily_org / 32000.0) * float(n_pre_days) * 1.15
            exp_pre_demand = (eo_reg * five_day_share + viewer_base_5d) * 1.38
            u_f = float(p_units)
            if exp_pre_demand <= 0.1:
                exp_sold = 0.0
            else:
                exp_sold = (u_f * exp_pre_demand) / pow(pow(u_f, 2.4) + pow(exp_pre_demand, 2.4), 1.0 / 2.4)

            r_pre = 0.92 * r_hat
            margin_pre = (168.35 - float(comm)) - (388.05 - float(comm)) * r_pre
            if margin_pre <= 12.0:
                continue
            unit_inc_val = margin_pre - cannib_frac * eff_margin_reg
            rem_reg_tail = eo_reg * max(0.0, 1.0 - five_day_share) * (0.65 if reg_headroom > 350.0 else 0.0)
            pre_ev = exp_sold * unit_inc_val + rem_reg_tail * eff_margin_reg - float(guar)

            ask = int(card.get('ask_yuan', 999999))
            est_reg_bid = float(ask) * st['clear_mult'][c]
            reg_alt_net = max(0.0, min(eo_reg, max(0.0, reg_headroom)) * eff_margin_reg - est_reg_bid)

            lock_cost = float(p_units * comm) * (0.035 * budget_binding_w * max(0.0, (35.0 - day) / 35.0))
            net_adv = pre_ev - lock_cost - budget_binding_w * reg_alt_net

            hurdle = 550.0 if budget_binding_w < 0.35 else 1000.0
            if pre_ev > hurdle and net_adv > 350.0 and net_adv > best_presale_net:
                best_presale_net = net_adv
                best_presale = {
                    'creator': c,
                    'brief': pbrief,
                    'lock_fen': lock_fen,
                    'slot_day': p_day,
                    'guar_yuan': guar,
                    'mod': p_mod,
                }

    # 2. Evaluate Book candidates
    book_proposals = []
    extra_sched = []
    if best_presale:
        extra_sched.append({'creator': best_presale['creator'], 'day': best_presale['slot_day'], 'brief': best_presale['brief']})

    avail_fen_for_book = rem_fen - (best_presale['lock_fen'] if best_presale else 0)

    max_new_books_today = 8
    if not has_feedback:
        rem_probe_yuan = max(0, 32000 - st['cum_committed_pre_fb'])
        if day == 1:
            rem_probe_yuan = min(rem_probe_yuan, 17000)
        avail_fen_for_book = min(avail_fen_for_book, rem_probe_yuan * 100)
        max_new_books_today = 1
    elif settled_n < 60 and day <= 8:
        avail_fen_for_book = min(avail_fen_for_book, 30000 * 100)
        max_new_books_today = 2

    rem_headroom = max(0.0, (reg_headroom - 80.0) * 0.90) if day > 1 else 500.0

    scarcity_roi_boost = 0.22 * (1.0 - budget_binding_w) if (day >= 5 and day <= 29) else 0.0
    if not has_feedback:
        min_roi = 1.22
    elif settled_n < 60 and day <= 8:
        min_roi = 1.18 + 0.5 * scarcity_roi_boost
    else:
        base_roi = 1.14 if day <= 26 else 1.10
        min_roi = base_roi + scarcity_roi_boost

    # 2a. Active renewable options
    for c in CREATORS:
        if best_presale and c == best_presale['creator']:
            continue
        card = creators.get(c)
        if not card:
            continue
        opt = card.get('option')
        if isinstance(opt, dict):
            open_d = int(opt['open_day'])
            exp_d = int(opt['expires'])
            strike = int(opt['strike_yuan'])
            oday = int(opt['day'])
            if open_d <= day <= exp_d and 0 <= strike <= 420000:
                has_panel = len(st['panel_scores'][c]) > 0
                if day < exp_d and not has_panel and (exp_d - day) >= 2:
                    continue
                rbrief, eo, _, rmod = _best_brief(st, observation, c, oday, extra_sched, global_conv_1k)
                eff_eo = min(eo, rem_headroom) if stock_factor > 0 else 0.0
                ev = eff_eo * eff_margin_reg
                ren_roi = max(1.10, min_roi - 0.05)
                if ev > float(strike) * ren_roi and avail_fen_for_book >= strike * 100:
                    book_proposals.append({
                        'creator': c,
                        'brief': rbrief,
                        'deal': 'renew',
                        'bid_yuan': strike,
                        'cost_fen': strike * 100,
                        'net_ev': ev - float(strike),
                        'roi': ev / float(max(1, strike)),
                        'eo': eff_eo,
                        'slot_day': oday,
                        'mod': rmod,
                    })

    # 2b. Single / Option bookings
    tot_att = st['outbid_cnt'] + st['sign_cnt']
    emp_outbid_rate = float(st['outbid_cnt']) / float(max(4, tot_att))

    candidates = []
    for c in CREATORS:
        if best_presale and c == best_presale['creator']:
            continue
        if any(p['creator'] == c for p in book_proposals):
            continue
        card = creators.get(c)
        if not card:
            continue
        sday = card.get('slot_day')
        if sday is None:
            continue
        sday = int(sday)
        ask = int(card.get('ask_yuan', 0))
        if ask <= 0 or ask > 420000:
            continue

        bbrief, eo, _, bmod = _best_brief(st, observation, c, sday, extra_sched, global_conv_1k)
        if stock_factor <= 0.0 or eo <= 0.1 or eff_margin_reg <= 0.0:
            continue
        eff_eo = min(eo, rem_headroom)
        ev = eff_eo * eff_margin_reg

        if ev < float(ask) * min_roi:
            continue

        cm = st['clear_mult'][c]
        max_profitable_bid = int(ev / min_roi)
        nudge_scale = 0.012 + 0.055 * min(1.0, emp_outbid_rate / 0.30)
        surplus_nudge = min(0.08, max(0.0, (ev / float(ask) - 1.25) * nudge_scale))
        target_bid = int(round(float(ask) * (cm + surplus_nudge)))
        bid_yuan = max(ask, min(420000, min(max_profitable_bid, target_bid)))
        if bid_yuan < ask:
            continue

        net_single = ev - float(bid_yuan)
        if net_single <= 320.0:
            continue

        deal = 'single'
        cost_yuan = bid_yuan
        opt_day = card.get('option_day')
        opt_fee = int(card.get('option_fee_yuan', 0))
        opt_strike = int(card.get('option_strike_yuan', 0))
        if has_feedback and opt_day is not None and card.get('option') is None and opt_fee > 0 and opt_strike > 0:
            opt_day = int(opt_day)
            if opt_day <= 42 and day <= 31:
                _, eo2, _, _ = _best_brief(st, observation, c, opt_day, extra_sched + [{'creator': c, 'day': sday, 'brief': bbrief}], global_conv_1k)
                ev2 = min(eo2, max(0.0, rem_headroom - eff_eo)) * eff_margin_reg
                opt_val = max(0.0, ev2 - float(opt_strike)) * 0.78
                if opt_val > float(opt_fee) * 1.28 and (bid_yuan + opt_fee) * 100 <= avail_fen_for_book:
                    deal = 'option'
                    cost_yuan = bid_yuan + opt_fee
                    net_single += (opt_val - float(opt_fee))

        candidates.append({
            'creator': c,
            'brief': bbrief,
            'deal': deal,
            'bid_yuan': int(bid_yuan),
            'cost_fen': int(cost_yuan) * 100,
            'net_ev': net_single,
            'roi': ev / float(cost_yuan),
            'eo': eff_eo,
            'slot_day': sday,
            'mod': bmod,
        })

    if (day <= 2 and st['cum_committed_pre_fb'] == 0 and not (observation.get('ongoing') or [])
            and not candidates and stock_factor > 0.5 and eff_margin_reg > 50.0):
        best_probe = None
        best_p_score = 0.0
        for c in CREATORS:
            if best_presale and c == best_presale['creator']:
                continue
            card = creators.get(c)
            if not card or card.get('slot_day') is None:
                continue
            ask = int(card.get('ask_yuan', 0))
            if 0 < ask <= 13500 and ask * 100 <= avail_fen_for_book:
                sday = int(card['slot_day'])
                bbrief, eo, _, bmod = _best_brief(st, observation, c, sday, extra_sched, global_conv_1k)
                sc = eo / float(ask)
                if sc > best_p_score:
                    best_p_score = sc
                    best_probe = {
                        'creator': c, 'brief': bbrief, 'deal': 'single', 'bid_yuan': ask,
                        'cost_fen': ask * 100, 'net_ev': 100.0, 'roi': 1.05,
                        'eo': eo, 'slot_day': sday, 'mod': bmod,
                    }
        if best_probe:
            candidates.append(best_probe)

    candidates.sort(key=lambda x: (x['roi'], x['net_ev']), reverse=True)

    selected = list(book_proposals)
    spent_book_fen = sum(x['cost_fen'] for x in selected)
    used_headroom = sum(x['eo'] for x in selected)
    for x in selected:
        extra_sched.append({'creator': x['creator'], 'day': x['slot_day'], 'brief': x['brief']})

    eff_budget_cap = max(0, avail_fen_for_book - reserved_option_fen)
    new_books_cnt = 0
    for cand in candidates:
        if len(selected) >= 8 or new_books_cnt >= max_new_books_today:
            break
        c = cand['creator']
        sday = cand['slot_day']
        bbrief, eo_re, _, mod_re = _best_brief(st, observation, c, sday, extra_sched, global_conv_1k)
        avail_hr = max(0.0, rem_headroom - used_headroom)
        if eo_re > avail_hr:
            eo_re = avail_hr
        ev_re = eo_re * eff_margin_reg
        cost_y = cand['cost_fen'] // 100
        is_probe = (day <= 2 and st['cum_committed_pre_fb'] == 0 and new_books_cnt == 0 and len(selected) == 0)
        if not is_probe:
            if ev_re < float(cost_y) * min_roi or (ev_re - float(cost_y)) <= 320.0:
                ask_y = int((creators.get(c) or {}).get('ask_yuan', cost_y))
                if cand['deal'] == 'single' and ev_re >= float(ask_y) * min_roi and (ev_re - float(ask_y)) > 320.0:
                    new_bid = max(ask_y, int(ev_re / min_roi))
                    cand = dict(cand)
                    cand['bid_yuan'] = new_bid
                    cand['cost_fen'] = new_bid * 100
                    cost_y = new_bid
                else:
                    continue
        if spent_book_fen + cand['cost_fen'] > eff_budget_cap:
            if cand['deal'] == 'option':
                single_fen = cand['bid_yuan'] * 100
                if spent_book_fen + single_fen <= eff_budget_cap and ev_re >= float(cand['bid_yuan']) * min_roi:
                    cand = dict(cand)
                    cand['deal'] = 'single'
                    cand['cost_fen'] = single_fen
                else:
                    continue
            else:
                continue
        cand['brief'] = bbrief
        cand['mod'] = mod_re
        selected.append(cand)
        new_books_cnt += 1
        spent_book_fen += cand['cost_fen']
        used_headroom += eo_re
        extra_sched.append({'creator': c, 'day': sday, 'brief': bbrief})

    selected.sort(key=lambda x: (1 if x['deal'] == 'renew' else 0, x['roi']), reverse=True)

    day_hist = {
        x['creator']: {
            'bid': x['bid_yuan'],
            'ask': int((creators.get(x['creator']) or {}).get('ask_yuan', x['bid_yuan'])),
            'deal': x['deal'],
            'slot_day': x['slot_day'],
            'brief': x['brief'],
            'mod': x['mod'],
            'cost_yuan': x['cost_fen'] // 100,
        }
        for x in selected
    }
    if best_presale:
        day_hist[best_presale['creator']] = {
            'bid': best_presale['guar_yuan'],
            'ask': best_presale['guar_yuan'],
            'deal': 'presale',
            'slot_day': best_presale['slot_day'],
            'brief': best_presale['brief'],
            'mod': best_presale['mod'],
            'cost_yuan': best_presale['guar_yuan'],
        }
    st['bid_history'][day] = day_hist

    action = {}
    if selected:
        action['book'] = [
            {
                'creator': x['creator'],
                'brief': x['brief'],
                'deal': x['deal'],
                'bid_yuan': int(x['bid_yuan']),
            }
            for x in selected
        ]
    if best_presale:
        action['presale'] = {
            'creator': best_presale['creator'],
            'brief': best_presale['brief'],
        }
    return action
