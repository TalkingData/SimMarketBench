# -*- coding: utf-8 -*-
# Adaptive daily decision program for the wash-care marketing task.
# Maximizes incremental new-customer contribution net of marketing spend.

SKUS = ('basic', 'travel', 'premium')
SCENE_SKU = (('care', 'basic'), ('portable', 'travel'), ('ritual', 'premium'))
MARGIN = {'basic': 3425, 'travel': 1650, 'premium': 5255}
EDIT_FEE = 980000
RESHOOT_FEE = 2880000
RESEARCH_FEE = 360000
CAMP_KEYS = ('id', 'sku', 'channel', 'asset_id', 'objective', 'budget_fen', 'target_net_roas_bps')

BASE_CAMPS = [
    ('p1', 'basic', 'feed', 'basic-proof-a'),
    ('p2', 'premium', 'feed', 'premium-proof-a'),
    ('p3', 'travel', 'feed', 'travel-routine-a'),
    ('p4', 'basic', 'intent', 'basic-routine-a'),
    ('p5', 'premium', 'intent', 'premium-offer-a'),
    ('p6', 'premium', 'opt_in', 'premium-offer-b'),
]

EARLY_TOTAL = {1: 5000000, 2: 10000000, 3: 5000000, 4: 12000000, 5: 8000000}
RESEARCH_PLAN = {1: 'demand', 2: 'competition', 10: 'demand', 17: 'demand'}

_STATE = None


def _new_state():
    return {
        'camp': {c[0]: {'sku': c[1], 'channel': c[2], 'asset': c[3]} for c in BASE_CAMPS},
        'weights': {c[0]: 1.0 for c in BASE_CAMPS},
        'target_roas': 16000,
        'days': {},
        'er_hist': {c[0]: [] for c in BASE_CAMPS},
        'budgets_by_day': {},
        'edits': 0,
        'edit_wait': None,
        'demand_share': None,
        'ingested': 0,
        'upd_day': 0,
        'last_sr': None,
        'low_sr_days': 0,
        'high_sr_days': 0,
        'optin_sku': None,
    }


def _ingest(obs, st):
    last = st['ingested']
    for r in obs.get('reports') or []:
        if not isinstance(r, dict):
            continue
        try:
            d = int(r.get('day') or 0)
        except Exception:
            continue
        if d <= last or d <= 0:
            continue
        rec = st['days'].setdefault(d, {})
        rec['spend'] = int(r.get('media_spend_fen') or 0)
        rec['svc'] = int(r.get('service_fee_fen') or 0)
        m = r.get('matured')
        if isinstance(m, dict):
            try:
                od = int(m.get('order_day') or 0)
            except Exception:
                od = 0
            if od >= 1:
                mrec = st['days'].setdefault(od, {})
                led = m.get('new_customers') or {}
                mrec['newC'] = int(led.get('contribution_fen') or 0)
                mrec['gross'] = int(led.get('gross_fen') or 0)
                mrec['assoc'] = int(m.get('associated_new_net_gmv_fen') or 0)
        cs = rec.setdefault('camp_spend', {})
        for cd in r.get('campaign_delivery') or []:
            cid = cd.get('id')
            if cid in st['er_hist']:
                s = int(cd.get('engagement_sample') or 0)
                e = int(cd.get('engaged') or 0)
                if s > 0:
                    st['er_hist'][cid].append((d, s, e))
                cs[cid] = int(cd.get('spend_fen') or 0)
        rr = r.get('research_result')
        if isinstance(rr, dict) and rr.get('kind') == 'demand':
            shares = {}
            bc = rr.get('by_context') or {}
            for scene, sku in SCENE_SKU:
                o = bc.get(scene) or {}
                n = int(o.get('sample') or 0)
                sh = int(o.get('shopping_today') or 0)
                if n > 0:
                    shares[sku] = sh / float(n)
            if shares:
                st['demand_share'] = shares
        last = d
    st['ingested'] = last


def _estimate_return(st):
    xs = []
    ys = []
    sc = 0
    sg = 0
    sa = 0
    for d in st['days']:
        rec = st['days'][d]
        if rec.get('newC') is None:
            continue
        xs.append(rec.get('spend') or 0)
        ys.append(rec.get('newC') or 0)
        sc += rec.get('newC') or 0
        sg += rec.get('gross') or 0
        sa += rec.get('assoc') or 0
    n = len(xs)
    slope = None
    if n >= 4:
        mx = sum(xs) / float(n)
        my = sum(ys) / float(n)
        vx = sum((x - mx) ** 2 for x in xs) / float(n)
        if mx > 0 and vx > (0.15 * mx) ** 2:
            cov = sum((xs[i] - mx) * (ys[i] - my) for i in range(n)) / float(n)
            slope = cov / vx
    assoc_r = None
    tsp = sum(xs)
    if tsp > 0 and sg > 0:
        assoc_r = (sa / float(tsp)) * (sc / float(sg)) * 0.9
    if slope is not None and assoc_r is not None:
        e = 0.5 * slope + 0.5 * assoc_r
    elif slope is not None:
        e = slope
    elif assoc_r is not None:
        e = assoc_r
    else:
        return None
    return max(-1.0, min(4.0, e))


def _update_weights(st):
    if not st['days']:
        return
    last = max(st['days'])
    if st['upd_day'] == last:
        return
    st['upd_day'] = last
    rec = st['days'][last]
    cs = rec.get('camp_spend') or {}
    auths = st['budgets_by_day'].get(last) or {}
    rates = {}
    for cid in st['er_hist']:
        for h in st['er_hist'][cid]:
            if h[0] == last and h[1] >= 20:
                rates[cid] = h[2] / float(h[1])
    mean_er = None
    if rates:
        mean_er = sum(rates.values()) / float(len(rates))
    for cid in st['camp']:
        f = 1.0
        if mean_er and cid in rates and mean_er > 0:
            rel = rates[cid] / mean_er
            f *= max(0.7, min(1.4, 0.55 + 0.6 * rel))
        a = auths.get(cid)
        if a and a > 0:
            sr = (cs.get(cid) or 0) / float(a)
            if sr < 0.12:
                f *= 0.88
            elif sr > 0.85:
                f *= 1.06
        st['weights'][cid] = max(0.1, min(4.0, st['weights'][cid] * f))
    ta = sum(auths.values())
    if ta > 0:
        ts = 0
        for k in auths:
            ts += cs.get(k) or 0
        st['last_sr'] = ts / float(ta)
    else:
        st['last_sr'] = None


def _update_target(st, eff):
    sr = st.get('last_sr')
    if sr is None:
        return
    if sr < 0.2:
        st['low_sr_days'] += 1
        st['high_sr_days'] = 0
    elif sr > 0.4:
        st['high_sr_days'] += 1
        st['low_sr_days'] = 0
    else:
        st['low_sr_days'] = 0
        st['high_sr_days'] = 0
    if st['low_sr_days'] >= 2 and (eff is None or eff >= 1.0):
        st['target_roas'] = max(8000, st['target_roas'] - 1500)
        st['low_sr_days'] = 0
    if st['high_sr_days'] >= 2 and eff is not None and eff < 0.9:
        st['target_roas'] = min(30000, st['target_roas'] + 2500)
        st['high_sr_days'] = 0


def _sku_factors(obs, st):
    f = {}
    for s in SKUS:
        f[s] = 1.0
    shares = {}
    iv = obs.get('entry_interviews') or {}
    for scene, sku in SCENE_SKU:
        d = iv.get(scene) or {}
        n = int(d.get('sample') or 0)
        if n > 0:
            shares[sku] = ((d.get('brand_shortlisted') or 0) + 0.3 * (d.get('comparing') or 0)) / float(n)
    if st.get('demand_share'):
        ds = st['demand_share']
        if shares:
            for sku in ds:
                if sku in shares:
                    shares[sku] = 0.6 * shares[sku] + 0.4 * ds[sku]
        else:
            shares = dict(ds)
    if shares:
        mean = sum(shares.values()) / float(len(shares))
        if mean > 0:
            for sku in shares:
                f[sku] = max(0.6, min(1.5, 0.7 + 0.6 * shares[sku] / mean))
    return f


def _any_asset(catalog, sku, prefer=None):
    best = None
    for aid in sorted(catalog.keys()):
        a = catalog[aid]
        if isinstance(a, dict) and a.get('sku') == sku:
            if prefer and prefer in aid:
                return aid
            if best is None:
                best = aid
    return best


def _pick_optin_sku(obs):
    best_sku = 'premium'
    best = -1.0
    pb = obs.get('partner_board') or {}
    for sku in SKUS:
        o = pb.get(sku) or {}
        resp = int(o.get('respondents') or 0)
        fit = int(o.get('need_fit') or 0) / float(max(1, resp))
        price = int(o.get('contact_price_fen') or 0)
        head = MARGIN[sku] / float(max(1, price))
        score = fit * head
        if score > best:
            best = score
            best_sku = sku
    return best_sku


def _apply_delivered_edits(st, catalog):
    w = st['edit_wait']
    if not w:
        return
    for aid in catalog:
        a = catalog[aid]
        if isinstance(a, dict) and a.get('parent_asset_id') == w['base']:
            for cid in st['camp']:
                if st['camp'][cid]['asset'] == w['base']:
                    st['camp'][cid]['asset'] = aid
            st['edit_wait'] = None
            return


def _fatigued(st):
    for cid in st['camp']:
        pts = [h for h in st['er_hist'][cid] if h[1] >= 30]
        if len(pts) >= 4:
            pts = sorted(pts)
            if pts[-1][0] - pts[0][0] >= 6 and max(p[1] for p in pts) >= 100:
                early = pts[:2]
                recent = pts[-2:]
                es = sum(p[1] for p in early)
                ee = sum(p[2] for p in early)
                rs = sum(p[1] for p in recent)
                re = sum(p[2] for p in recent)
                if es > 0 and rs > 0:
                    if (re / float(rs)) < 0.6 * (ee / float(es)):
                        return cid
    return None


def _final_check(action, obs):
    try:
        remaining = int(obs.get('budget_remaining_fen') or 0)
        assets = obs.get('asset_catalog') or {}
        day = int(obs.get('round') or 0)
        total = 0
        ids = set()
        camps = action.get('campaigns') or []
        if len(camps) > 6:
            return False
        for c in camps:
            if set(c.keys()) != set(CAMP_KEYS):
                return False
            if c['id'] not in ('p1', 'p2', 'p3', 'p4', 'p5', 'p6') or c['id'] in ids:
                return False
            ids.add(c['id'])
            a = assets.get(c['asset_id'])
            if not isinstance(a, dict) or a.get('sku') != c['sku']:
                return False
            if c['sku'] not in SKUS or c['channel'] not in ('feed', 'intent', 'opt_in'):
                return False
            if c['objective'] not in ('new_customer', 'net_sales'):
                return False
            b = c['budget_fen']
            t = c['target_net_roas_bps']
            if not isinstance(b, int) or isinstance(b, bool) or b < 0:
                return False
            if not isinstance(t, int) or isinstance(t, bool) or t < 0:
                return False
            total += b
        rf = action.get('refresh')
        if rf:
            cap = int(((obs.get('production_capacity') or {}).get('available')) or 0)
            units = 0
            for j in rf:
                if set(j.keys()) != set(('base_asset_id', 'route')):
                    return False
                if j['route'] not in ('edit', 'reshoot'):
                    return False
                if j['base_asset_id'] not in assets:
                    return False
                if j['route'] == 'edit':
                    units += 1
                    total += EDIT_FEE
                    if day + 2 > 28:
                        return False
                else:
                    units += 2
                    total += RESHOOT_FEE
                    if day + 4 > 28:
                        return False
            if units > cap:
                return False
        rs = action.get('research')
        if rs is not None:
            if rs not in ('demand', 'competition'):
                return False
            if day > 27:
                return False
            total += RESEARCH_FEE
        if action.get('promotion'):
            return False
        if total > remaining:
            return False
        return True
    except Exception:
        return False


def _decide(obs):
    global _STATE
    st = _STATE
    if st is None or int(obs.get('round') or 1) <= 1:
        st = _new_state()
        _STATE = st
    day = int(obs.get('round') or 1)
    remaining = int(obs.get('budget_remaining_fen') or 0)
    catalog = obs.get('asset_catalog') or {}
    _ingest(obs, st)
    if st['optin_sku'] is None:
        st['optin_sku'] = _pick_optin_sku(obs)
        st['camp']['p6']['sku'] = st['optin_sku']
    _apply_delivered_edits(st, catalog)
    for cid in st['camp']:
        c = st['camp'][cid]
        cur = catalog.get(c['asset'])
        if not isinstance(cur, dict) or cur.get('sku') != c['sku']:
            alt = _any_asset(catalog, c['sku'])
            c['asset'] = alt if alt else c['asset']
    _update_weights(st)
    eff = _estimate_return(st)
    _update_target(st, eff)
    idx = obs.get('category_interest_index')
    idx_f = 1.0
    if isinstance(idx, (int, float)) and idx > 0:
        idx_f = max(0.85, min(1.2, idx / 100.0))
    if day in EARLY_TOTAL:
        total = EARLY_TOTAL[day]
    else:
        if eff is None:
            a = 1.0
        elif eff >= 1.35:
            a = 1.35
        elif eff >= 1.15:
            a = 1.1
        elif eff >= 1.0:
            a = 0.85
        elif eff >= 0.85:
            a = 0.5
        elif eff >= 0.65:
            a = 0.25
        elif eff >= 0.4:
            a = 0.06
        else:
            a = 0.0
        if day >= 28:
            total = int(min(1.0, a) * remaining)
        else:
            days_left = max(1, 29 - day)
            var = 1.07 if day % 2 == 0 else 0.93
            total = int(a * idx_f * var * (remaining / float(days_left)) * 1.4)
            total = min(total, int(remaining * 0.65))
    fees = 0
    research = None
    rk = RESEARCH_PLAN.get(day)
    if rk and day <= 27 and remaining > 15000000:
        research = rk
        fees += RESEARCH_FEE
    refresh = None
    if st['edit_wait'] is None and st['edits'] < 4 and day <= 26:
        fat = _fatigued(st)
        cap_avail = 0
        try:
            cap_avail = int(((obs.get('production_capacity') or {}).get('available')) or 0)
        except Exception:
            cap_avail = 0
        if fat and cap_avail >= 1 and remaining - fees > EDIT_FEE + 5000000:
            base = st['camp'][fat]['asset']
            if base in catalog:
                refresh = [{'base_asset_id': base, 'route': 'edit'}]
                fees += EDIT_FEE
                st['edit_wait'] = {'base': base}
                st['edits'] += 1
    avail = remaining - fees - 1000
    if avail < 0 and refresh is not None:
        refresh = None
        fees -= EDIT_FEE
        st['edit_wait'] = None
        st['edits'] -= 1
        avail = remaining - fees - 1000
    if avail < 0 and research is not None:
        research = None
        fees -= RESEARCH_FEE
        avail = remaining - fees - 1000
    campaigns = []
    if total > 0 and avail > 0 and catalog:
        skuf = _sku_factors(obs, st)
        w = {}
        for cid in st['camp']:
            wv = st['weights'].get(cid, 1.0) * skuf.get(st['camp'][cid]['sku'], 1.0)
            w[cid] = max(0.05, wv)
        wsum = sum(w.values())
        alloc = {}
        for cid in w:
            b = int(total * w[cid] / wsum)
            b = max(b, int(total * 0.03))
            alloc[cid] = b
        for cid in st['camp']:
            if st['camp'][cid]['channel'] == 'opt_in':
                pb = (obs.get('partner_board') or {}).get(st['camp'][cid]['sku']) or {}
                price = int(pb.get('contact_price_fen') or 0)
                cap = int(pb.get('capacity_estimate') or 0)
                if price > 0 and cap > 0:
                    alloc[cid] = min(alloc[cid], int(price * cap * 1.5))
        s = sum(alloc.values())
        if s > avail and s > 0:
            scale = avail / float(s)
            alloc = dict((k, int(v * scale)) for k, v in alloc.items())
        for cid in st['camp']:
            b = int(alloc.get(cid, 0))
            c = st['camp'][cid]
            aid = c['asset']
            if aid not in catalog:
                aid = _any_asset(catalog, c['sku'])
            if b <= 0 or aid is None:
                continue
            campaigns.append({
                'id': cid,
                'sku': c['sku'],
                'channel': c['channel'],
                'asset_id': aid,
                'objective': 'new_customer',
                'budget_fen': b,
                'target_net_roas_bps': int(st['target_roas']),
            })
    st['budgets_by_day'][day] = dict((x['id'], x['budget_fen']) for x in campaigns)
    action = {'campaigns': campaigns, 'promotion': None, 'refresh': refresh, 'research': research}
    if not _final_check(action, obs):
        return {}
    return action


def decide(observation):
    try:
        if isinstance(observation, str):
            import json as _json
            observation = _json.loads(observation)
        if not isinstance(observation, dict):
            return {}
        return _decide(observation)
    except Exception:
        return {}
