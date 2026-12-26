import math

SKUS = ('basic', 'travel', 'premium')
CHANNELS = ('feed', 'intent', 'opt_in')
SLOTS = ('p1', 'p2', 'p3', 'p4', 'p5', 'p6')
SCENE = {'basic': 'care', 'travel': 'portable', 'premium': 'ritual'}
M = 1000000.0
RESEARCH_FEE = 360000
EDIT_FEE = 980000
RESHOOT_FEE = 2880000

S = {'ctx': {}, 'reports': {}, 'seen': set(), 'day_ads': {}, 'matured': {},
     'dir_stats': {}, 'asset_stats': {}, 'research': [], 'refresh_count': 0,
     'promo_test': False, 'models': {}}


def n(v, d=0.0):
    try:
        if v is None or isinstance(v, bool):
            return d
        return float(v)
    except Exception:
        return d


def clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def dget(obj, *keys):
    cur = obj
    for k in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def channel_price(c, channel, sku):
    cp = c.get('channel_prices') or {}
    sc = SCENE[sku]
    v = dget(cp, channel, sc)
    if v is None:
        v = dget(cp, sc, channel)
    if v is None or n(v) <= 0:
        return 15.0 if channel == 'feed' else 23.0
    return n(v)


def prices_from_reports(obs):
    for rep in reversed(obs.get('reports') or []):
        pm = rep.get('public_market') if isinstance(rep, dict) else None
        if isinstance(pm, dict) and isinstance(pm.get('channel_prices_fen'), dict):
            return pm['channel_prices_fen']
    return {}


def make_context(obs):
    r = int(n(obs.get('round'), 1))
    c = {'round': r,
         'interest': n(obs.get('category_interest_index'), 100.0),
         'rival_price': n(obs.get('rival_price_fen'), 0.0),
         'rival_activity': dict(obs.get('rival_activity') or {}),
         'entry': dict(obs.get('entry_interviews') or {}),
         'partner': dict(obs.get('partner_board') or {}),
         'cycle': obs.get('category_cycle'),
         'discounts': dict(obs.get('active_discounts_bps') or {}),
         'channel_prices': prices_from_reports(obs),
         'sponsored_share': {},
         'budget_remaining': n(obs.get('budget_remaining_fen'), 0.0),
         'assets': dict(obs.get('asset_catalog') or {}),
         'plan_status': dict(obs.get('plan_status') or {}),
         'capacity': dict(obs.get('production_capacity') or {}),
         'promotions': list(obs.get('promotions') or []),
         'catalog': dict(obs.get('catalog') or {})}
    S['ctx'][r] = c
    return c


def asset_meta(c, aid, day=None):
    cc = S['ctx'].get(day, {}) if day else c
    ac = cc.get('assets', {}) if isinstance(cc, dict) else {}
    m = ac.get(aid) if isinstance(ac, dict) else None
    if isinstance(m, dict):
        return m
    out = {'sku': None, 'direction': None, 'variant': None, 'route': 'initial'}
    if isinstance(aid, str):
        parts = aid.split('-')
        if parts and parts[0] in SKUS:
            out['sku'] = parts[0]
        if len(parts) > 1:
            out['direction'] = parts[1]
    return out


def record_reports(obs):
    rnow = int(n(obs.get('round'), 1))
    for rep in (obs.get('reports') or []):
        if not isinstance(rep, dict):
            continue
        d = int(n(rep.get('day'), 0))
        if d > 0 and d not in S['seen']:
            S['seen'].add(d)
            S['reports'][d] = rep
            ads = {}
            for cd in (rep.get('campaign_delivery') or []):
                if not isinstance(cd, dict):
                    continue
                sku = cd.get('sku')
                ch = cd.get('channel')
                if sku not in SKUS or ch not in CHANNELS:
                    continue
                k = (sku, ch)
                a = ads.setdefault(k, {'spend': 0.0, 'impr': 0.0, 'eng': 0.0,
                                      'sample': 0.0, 'assets': {}})
                sp = n(cd.get('spend_fen'))
                a['spend'] += sp
                a['impr'] += n(cd.get('impressions'))
                a['eng'] += n(cd.get('engaged'))
                a['sample'] += n(cd.get('engagement_sample'))
                aid = cd.get('asset_id')
                if isinstance(aid, str):
                    a['assets'][aid] = a['assets'].get(aid, 0.0) + sp
                    am = asset_meta(S['ctx'].get(d) or {}, aid, d) if d in S['ctx'] else asset_meta({}, aid)
                    di = am.get('direction')
                    if di:
                        q = S['dir_stats'].setdefault((sku, ch, di), [0.0, 0.0, 0.0])
                        q[0] += n(cd.get('engaged')); q[1] += n(cd.get('engagement_sample')); q[2] += sp
                        z = S['asset_stats'].setdefault(aid, [0.0, 0.0, 0.0])
                        z[0] += n(cd.get('engaged')); z[1] += n(cd.get('engagement_sample')); z[2] += sp
            S['day_ads'][d] = ads
            rr = rep.get('research_result')
            if isinstance(rr, dict):
                S['research'].append(rr)
        mt = rep.get('matured')
        if isinstance(mt, dict) and mt.get('order_day') is not None:
            S['matured'][int(n(mt.get('order_day')))] = mt
    c = S['ctx'].get(rnow)
    if c is not None:
        p = prices_from_reports(obs)
        if p:
            c['channel_prices'] = p
        for rep in reversed(obs.get('reports') or []):
            pm = rep.get('public_market') if isinstance(rep, dict) else None
            if isinstance(pm, dict) and isinstance(pm.get('sponsored_share_by_scene'), dict):
                c['sponsored_share'] = pm['sponsored_share_by_scene']
                break


def baseline_features(c, sku):
    r = n(c.get('round'), 1.0)
    sc = SCENE[sku]
    e = c.get('entry', {}).get(sc, {}) if isinstance(c.get('entry'), dict) else {}
    s = max(1.0, n(e.get('sample'), 1.0))
    brand = n(e.get('brand_shortlisted')) / s
    other = n(e.get('other_preferred')) / s
    comp = n(e.get('comparing')) / s
    act = {'quiet': 0.0, 'active': 0.5, 'heavy': 1.0}.get(c.get('rival_activity', {}).get(sc), 0.5)
    pb = c.get('partner', {}).get(sku, {}) if isinstance(c.get('partner'), dict) else {}
    rr = max(1.0, n(pb.get('respondents'), 1.0))
    need = n(pb.get('need_fit')) / rr
    already = n(pb.get('already_consider_brand')) / rr
    cyc = c.get('cycle')
    ci = n(cyc.get('index'), 100.0) / 100.0 if isinstance(cyc, dict) else 1.0
    return [n(c.get('interest'), 100.0) / 100.0, brand, other, comp, act,
            need, already, ci, r / 28.0,
            math.sin(2.0 * math.pi * r / 7.0), math.cos(2.0 * math.pi * r / 7.0), 1.0]


def sku_contribution(mt, sku):
    if not isinstance(mt, dict):
        return None
    v = dget(mt, 'by_sku', sku, 'new', 'contribution_fen')
    if v is not None:
        return n(v)
    led = dget(mt, 'new_customers', 'contribution_fen')
    sb = dget(mt, 'by_sku')
    if led is not None and isinstance(sb, dict):
        tot = sum(max(0.0, n(dget(sb, x, 'new', 'gross_fen'))) for x in SKUS)
        if tot > 0:
            return n(led) * max(0.0, n(dget(sb, sku, 'new', 'gross_fen'))) / tot
    return None


def margin_estimate(sku):
    vals = []
    for mt in S['matured'].values():
        led = dget(mt, 'by_sku', sku, 'new')
        if isinstance(led, dict):
            g = n(led.get('gross_fen')); v = n(led.get('contribution_fen'))
            if g > 0:
                vals.append(v / g)
    if vals:
        return clamp(sum(vals) / len(vals), 0.05, 0.8)
    return 0.45


def proxy_contribution(rep, sku, margin):
    g = n(rep.get('new_gross_gmv_fen'))
    sb = rep.get('signed_by_sku') or {}
    tot = sum(max(0.0, n(sb.get(x))) for x in SKUS)
    share = max(0.0, n(sb.get(sku))) / tot if tot > 0 else 1.0 / 3.0
    return g * share * margin * 0.92


def ridge(X, Y, W, lam, prior):
    nf = len(prior)
    if not X:
        return list(prior)
    A = [[0.0] * nf for _ in range(nf)]
    b = [0.0] * nf
    for x, y, w in zip(X, Y, W):
        if len(x) != nf:
            continue
        ww = max(0.0, w)
        for i in range(nf):
            xi = x[i]
            b[i] += ww * xi * y
            ai = A[i]
            for j in range(nf):
                ai[j] += ww * xi * x[j]
    for i in range(nf):
        A[i][i] += lam
        b[i] += lam * prior[i]
    for k in range(nf):
        piv = k; mx = abs(A[k][k])
        for i in range(k + 1, nf):
            if abs(A[i][k]) > mx:
                mx = abs(A[i][k]); piv = i
        if mx < 1e-12:
            A[k][k] += 1e-9
        if piv != k:
            A[k], A[piv] = A[piv], A[k]
            b[k], b[piv] = b[piv], b[k]
        if abs(A[k][k]) < 1e-12:
            continue
        for i in range(k + 1, nf):
            f = A[i][k] / A[k][k]
            if f == 0.0:
                continue
            for j in range(k, nf):
                A[i][j] -= f * A[k][j]
            b[i] -= f * b[k]
    out = [0.0] * nf
    for i in range(nf - 1, -1, -1):
        v = b[i]
        for j in range(i + 1, nf):
            v -= A[i][j] * out[j]
        out[i] = v / (A[i][i] if abs(A[i][i]) > 1e-12 else 1e-9)
    return out


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def estimate_model(sku):
    rows = []
    margin = margin_estimate(sku)
    maxday = max(S['ctx'].keys()) if S['ctx'] else 0
    for d in range(1, min(28, maxday) + 1):
        c = S['ctx'].get(d)
        if c is None:
            continue
        rep = S['reports'].get(d); mt = S['matured'].get(d)
        if rep is None and mt is None:
            continue
        y = sku_contribution(mt, sku) if mt is not None else None
        w = 1.0
        if y is None:
            if rep is None:
                continue
            y = proxy_contribution(rep, sku, margin); w = 0.35
        ads = S['day_ads'].get(d, {})
        sp = {ch: ads.get((sku, ch), {}).get('spend', 0.0) / M for ch in CHANNELS}
        st = sum(sp.values())
        disc = n(c.get('discounts', {}).get(sku)) / 10000.0
        b = baseline_features(c, sku)
        x = [sp['feed'], sp['intent'], sp['opt_in'], st * st, disc * max(1.0, st),
             b[0] - 1.0, b[8] - 0.5]
        rows.append((x, y / M, w, st))
    prior = [0.55, 0.55, 0.55, 0.02, 0.0, 0.0, 0.0]
    if not rows:
        return {'beta': {ch: prior[i] for i, ch in enumerate(CHANNELS)},
                'gamma': 0.04, 'disc': 0.0, 'n': {ch: 0 for ch in CHANNELS},
                'baseline': [0.0] * 7}
    W = [q[2] for q in rows]; sw = max(1e-9, sum(W))
    mx = [sum(q[0][j] * q[2] for q in rows) / sw for j in range(7)]
    my = sum(q[1] * q[2] for q in rows) / sw
    # Centering makes the natural-contribution level irrelevant to slope identification.
    X = [[q[0][j] - mx[j] for j in range(7)] for q in rows]
    Y = [q[1] - my for q in rows]
    lam = 0.025 if len(rows) >= 12 else 0.012
    coef = ridge(X, Y, W, lam, prior)
    beta = {ch: clamp(coef[i], -0.8, 8.0) for i, ch in enumerate(CHANNELS)}
    cnt = {ch: sum(1 for q in rows if q[0][i] > 0.05) for i, ch in enumerate(CHANNELS)}
    for i, ch in enumerate(CHANNELS):
        if cnt[ch] < 3:
            beta[ch] = 0.7 * beta[ch] + 0.3 * 0.55
    quiet = [q for q in rows if q[3] < 0.03 and q[2] > 0.75]
    base = (sum(q[1] for q in quiet) / len(quiet)) if quiet else max(0.0, my - sum(beta[ch] * mx[i] for i, ch in enumerate(CHANNELS)))
    return {'beta': beta, 'gamma': clamp(coef[3], 0.004, 0.35),
            'disc': clamp(coef[4], -5.0, 5.0), 'n': cnt,
            'baseline': [base] + list(coef)}

def estimate_models():
    models = {sku: estimate_model(sku) for sku in SKUS}
    # Partial pooling of channel slopes across products raises statistical power at low test doses.
    means = {}
    for ch in CHANNELS:
        means[ch] = sum(n(models[s]['beta'].get(ch)) for s in SKUS) / 3.0
    for sku in SKUS:
        m = models[sku]
        for ch in CHANNELS:
            nn = n(m['n'].get(ch))
            w = 0.20 if nn >= 5 else (0.35 if nn >= 3 else 0.48)
            m['beta'][ch] = w * means[ch] + (1.0 - w) * n(m['beta'][ch])
            m['raw_beta_' + ch] = n(m['beta'][ch])
    S['models'] = models
    return models

def research_signal(c, sku, channel):
    sc = SCENE[sku]
    dem, comp = [], []
    for rr in S['research'][-12:]:
        bc = rr.get('by_context') or {}
        z = bc.get(sc) if isinstance(bc, dict) else None
        if not isinstance(z, dict):
            continue
        if rr.get('kind') == 'demand':
            sa = n(z.get('sample')); sh = n(z.get('shopping_today'))
            if sa > 0:
                dem.append(sh / sa)
        elif rr.get('kind') == 'competition':
            q = z.get(channel) or {}
            sa = n(q.get('sample')); ri = n(q.get('rival_impressions'))
            if sa > 0:
                comp.append(ri / sa)
    e = c.get('entry', {}).get(sc, {}) if isinstance(c.get('entry'), dict) else {}
    s = max(1.0, n(e.get('sample'), 1.0))
    brand = n(e.get('brand_shortlisted')) / s
    other = n(e.get('other_preferred')) / s
    comparing = n(e.get('comparing')) / s
    pb = c.get('partner', {}).get(sku, {}) if isinstance(c.get('partner'), dict) else {}
    rs = max(1.0, n(pb.get('respondents'), 1.0))
    need = n(pb.get('need_fit')) / rs
    already = n(pb.get('already_consider_brand')) / rs
    val = 0.12 * (n(c.get('interest'), 100.0) / 100.0 - 1.0)
    if dem:
        avg = sum(dem) / len(dem)
        val += 1.2 * (sum(dem[-3:]) / len(dem[-3:]) - avg)
    if comp:
        val -= 0.45 * (sum(comp[-3:]) / len(comp[-3:]) - 0.35)
    if channel == 'feed':
        val += 0.35 * (other + comparing - 0.45) - 0.10 * brand
    elif channel == 'intent':
        val += 0.20 * (brand - 0.35) - 0.12 * (other + comparing)
    else:
        price = n(pb.get('contact_price_fen'), 0.0)
        cat = c.get('catalog', {}).get(sku, {}) if isinstance(c.get('catalog'), dict) else {}
        unit = n(cat.get('price_fen'), 5900.0) - n(cat.get('unit_cost_fen'), 2180.0) - n(cat.get('retained_fee_fen'), 295.0)
        val += 0.40 * (need - 0.45) - 0.35 * (already - 0.30)
        if unit > 0:
            val -= 0.18 * max(0.0, price / unit - 0.25)
    act = c.get('rival_activity', {}).get(sc)
    if act == 'heavy':
        val -= 0.10 if channel != 'opt_in' else 0.04
    elif act == 'quiet' and channel == 'feed':
        val += 0.05
    return clamp(val, -0.65, 0.65)


def engagement_rate(c, sku, channel, aid, direction):
    z = S['asset_stats'].get(aid)
    rate = None
    if z and z[1] > 0:
        rate = (z[0] + 2.0) / (z[1] + 20.0)
    else:
        q = S['dir_stats'].get((sku, channel, direction))
        if q and q[1] > 0:
            rate = (q[0] + 2.0) / (q[1] + 20.0)
        else:
            pools = [v for k, v in S['dir_stats'].items() if k[2] == direction]
            if pools:
                en = sum(v[0] for v in pools); sa = sum(v[1] for v in pools)
                rate = (en + 2.0) / (sa + 25.0)
    if rate is None:
        rate = 0.15
    meta = asset_meta(c, aid)
    if meta.get('route') == 'edit' or meta.get('variant') == 'produced':
        day = n(meta.get('available_day'), c.get('round', 1))
        rate += 0.035 * clamp(1.0 - (n(c.get('round'), day) - day) / 8.0, 0.0, 1.0)
    return clamp(rate, 0.0, 0.9)


def direction_prior(c, sku, channel, direction):
    sc = SCENE[sku]
    e = c.get('entry', {}).get(sc, {}) if isinstance(c.get('entry'), dict) else {}
    s = max(1.0, n(e.get('sample'), 1.0))
    brand = n(e.get('brand_shortlisted')) / s
    other = n(e.get('other_preferred')) / s
    comp = n(e.get('comparing')) / s
    p = 0.0
    if direction == 'proof':
        p = 0.05 * (other + comp - 0.4)
    elif direction == 'offer':
        p = 0.05 * (comp + brand - 0.5)
        if channel == 'intent':
            p += 0.025
    else:
        p = 0.04 * (brand + comp - 0.5)
        if channel == 'feed':
            p += 0.02
    return clamp(p, -0.05, 0.06)


def pick_asset(c, sku, channel, preferred=None):
    assets = c.get('assets') or {}
    cand = []
    for aid, meta in assets.items():
        if not isinstance(meta, dict) or meta.get('sku') != sku:
            continue
        di = meta.get('direction')
        if not di and isinstance(aid, str) and len(aid.split('-')) > 1:
            di = aid.split('-')[1]
        if not di:
            continue
        score = engagement_rate(c, sku, channel, aid, di)
        score += direction_prior(c, sku, channel, di)
        if preferred and aid == preferred:
            score += 0.035
        h = 0.0
        for ch in str(aid) + sku + channel + str(c.get('round', 1)):
            h = (h * 131 + ord(ch)) % 1000
        score += 0.008 * (h / 1000.0 - 0.5)
        cand.append((score, aid))
    if not cand:
        return None
    cand.sort(reverse=True)
    return cand[0][1]


def slot_status(c, sku, channel):
    out = []
    for pid, st in (c.get('plan_status') or {}).items():
        if not isinstance(st, dict):
            continue
        v = 0.0
        if st.get('sku') == sku:
            v += 1.0
        if st.get('channel') == channel:
            v += 2.0
        if st.get('learning_stage') == 'established':
            v += 0.8
        elif st.get('learning_stage') == 'developing':
            v += 0.4
        out.append((v, pid, st))
    out.sort(reverse=True, key=lambda x: x[0])
    return out


def assign_slots(c, arms):
    used = set()
    result = []
    status = c.get('plan_status') or {}
    ordered = sorted(arms, key=lambda a: -a.get('score', 0.0))
    for arm in ordered:
        best, bestv = None, -1e9
        for pid in SLOTS:
            if pid in used:
                continue
            st = status.get(pid) if isinstance(status, dict) else None
            v = 0.1
            if isinstance(st, dict):
                if st.get('sku') == arm['sku']:
                    v += 2.0
                if st.get('channel') == arm['channel']:
                    v += 3.0
                if st.get('asset_id') in (c.get('assets') or {}):
                    v += 0.1
                if st.get('learning_stage') == 'established':
                    v += 0.6
                elif st.get('learning_stage') == 'developing':
                    v += 0.3
            if v > bestv:
                bestv, best = v, pid
        if best is None:
            break
        used.add(best)
        st = status.get(best) if isinstance(status, dict) else None
        pref = st.get('asset_id') if isinstance(st, dict) and st.get('sku') == arm['sku'] and st.get('channel') == arm['channel'] else None
        aid = pick_asset(c, arm['sku'], arm['channel'], pref)
        if aid is None:
            used.remove(best)
            continue
        result.append({'id': best, 'sku': arm['sku'], 'channel': arm['channel'],
                       'asset_id': aid, 'objective': 'new_customer',
                       'budget_fen': int(max(0, arm.get('budget', 0))),
                       'target_net_roas_bps': int(arm.get('target', 0))})
    return result


def base_budget(c, sku, channel, mult):
    if channel == 'opt_in':
        pb = c.get('partner', {}).get(sku, {}) if isinstance(c.get('partner'), dict) else {}
        price = n(pb.get('contact_price_fen'), 0.0)
        if price <= 0:
            price = 180.0
        cap = n(pb.get('capacity_estimate'), 3000.0)
        return clamp(price * min(cap, 5000.0) * 0.18 * mult, 80000.0,
                     min(1800000.0, max(80000.0, price * cap)))
    price = channel_price(c, channel, sku)
    return clamp(price * 19000.0 * mult, 80000.0, 1600000.0)


def cap_budget_M(c, sku, channel, r):
    remM = c.get('budget_remaining', 0.0) / M
    left = max(1.0, 29.0 - r)
    pace = remM / left
    global_cap = min(34.0, max(2.0, pace * 1.55), max(1.0, remM * 0.16))
    if channel == 'opt_in':
        pb = c.get('partner', {}).get(sku, {}) if isinstance(c.get('partner'), dict) else {}
        cp = n(pb.get('contact_price_fen'), 180.0)
        capv = cp * n(pb.get('capacity_estimate'), 3000.0) / M
        return clamp(capv, 0.12, min(global_cap / 2.0, 10.0))
    cp = channel_price(c, channel, sku)
    capv = cp * 400000.0 / M
    return clamp(capv, 0.2, min(global_cap / 2.0, 11.0))


def scale_campaigns(camps, limit):
    total = sum(x['budget_fen'] for x in camps)
    limit = max(0.0, float(limit))
    if total > limit and total > 0:
        f = limit / total
        for x in camps:
            x['budget_fen'] = int(x['budget_fen'] * f)
    for x in camps:
        x['budget_fen'] = max(0, int(x['budget_fen']))
    return [x for x in camps if x['budget_fen'] > 0]


def research_choice(r):
    if r in (1, 3, 5):
        return 'demand'
    if r in (2, 6, 16):
        return 'competition'
    return None

def refresh_choice(c, r, camps, models):
    if r not in (12, 18) or S['refresh_count'] >= 2:
        return None
    if n(c.get('capacity', {}).get('available'), 0.0) < 1.0:
        return None
    avg = sum(n((models.get(s) or {}).get('beta', {}).get(ch, 0.0)) for s in SKUS for ch in CHANNELS) / 9.0
    if avg < 1.15:
        return None
    best, bestsp = None, -1.0
    for aid, z in S['asset_stats'].items():
        if aid in (c.get('assets') or {}) and z[2] > bestsp:
            bestsp, best = z[2], aid
    if best is None and camps:
        best = camps[0]['asset_id']
    if best is None or best not in (c.get('assets') or {}):
        return None
    S['refresh_count'] += 1
    return [{'base_asset_id': best, 'route': 'edit'}]

def promotion_choice(c, r, models):
    if S['promo_test'] or r < 10 or r > 19 or r > 25:
        return None
    bestsku, bestv = None, -1e9
    rival = n(c.get('rival_price'), 0.0)
    for sku in SKUS:
        cat = c.get('catalog', {}).get(sku, {}) if isinstance(c.get('catalog'), dict) else {}
        p = n(cat.get('price_fen'), 5000.0)
        sc = SCENE[sku]
        e = c.get('entry', {}).get(sc, {}) if isinstance(c.get('entry'), dict) else {}
        s = max(1.0, n(e.get('sample'), 1.0))
        comp = n(e.get('comparing')) / s
        v = comp + (0.15 if c.get('rival_activity', {}).get(sc) == 'heavy' else 0.0)
        if rival > 0 and p > 0:
            v += 0.3 * clamp((p - rival) / p, -0.5, 0.5)
        if v > bestv:
            bestv, bestsku = v, sku
    if bestsku is None or bestv < 0.34:
        return None
    for p in (c.get('promotions') or []):
        if not isinstance(p, dict) or p.get('sku') != bestsku:
            continue
        f = n(p.get('from_day'), 0); t = n(p.get('through_day'), 0)
        if not (r + 3 < f or r + 1 > t):
            return None
    S['promo_test'] = True
    return [{'sku': bestsku, 'discount_bps': 300}]


def exploration(c, r):
    if r == 1:
        return []
    arms = []
    ladder = (0.65, 1.0, 1.55, 2.15)
    for i, sku in enumerate(SKUS):
        rot = 'opt_in' if (r + 2 * i) % 3 == 0 else 'intent'
        for j, ch in enumerate(('feed', rot)):
            k = (r * 7 + i * 5 + j * 3) % 4
            mult = ladder[k]
            arms.append({'sku': sku, 'channel': ch,
                         'budget': base_budget(c, sku, ch, mult),
                         'score': 6.0 - i - j * 0.01, 'target': 0})
    camps = assign_slots(c, arms)
    cap = min(4500000.0, max(600000.0, c.get('budget_remaining', 0.0) * 0.025))
    return scale_campaigns(camps, cap)


def exploitation(c, r, models):
    cand = []
    for sku in SKUS:
        mod = models.get(sku) or {'beta': {ch: 0.0 for ch in CHANNELS},
                                  'gamma': 0.04, 'n': {ch: 0 for ch in CHANNELS}}
        beta = mod['beta']; gamma = mod['gamma']; ncnt = mod['n']
        for ch in CHANNELS:
            bn = n(beta.get(ch)); nn = n(ncnt.get(ch))
            unc = 0.45 * math.sqrt(1.0 / (1.0 + nn)) * (1.0 if r < 18 else 0.5)
            prior = research_signal(c, sku, ch)
            stage = 0.0
            ss = slot_status(c, sku, ch)
            if ss and ss[0][2].get('learning_stage') == 'established':
                stage = 0.10
            elif ss and ss[0][2].get('learning_stage') == 'developing':
                stage = 0.05
            edge = bn - 1.0
            score = edge + 0.45 * unc + 0.45 * prior + stage
            cand.append({'sku': sku, 'channel': ch, 'score': score, 'edge': edge,
                         'beta': bn, 'gamma': gamma, 'n': nn, 'target': 0})
    cand.sort(key=lambda a: -a['score'])
    selected = [a for a in cand if a['edge'] > 0.10 and a['score'] > 0.04][:6]
    # A few tiny probes for under-tested arms while uncertainty is still material.
    if r <= 17:
        rest = [a for a in cand if a not in selected]
        rest.sort(key=lambda a: (a['n'], -a['score']))
        for a in rest[:max(0, 2 - len(selected))]:
            a = dict(a); a['score'] = -0.001; a['probe'] = True
            selected.append(a)
    sku_tot = {s: 0.0 for s in SKUS}
    for a in selected:
        sku, ch = a['sku'], a['channel']
        gamma = max(0.015, n(a['gamma']))
        capM = cap_budget_M(c, sku, ch, r)
        other = sku_tot[sku]
        opt = (a['edge'] - 2.0 * gamma * other) / (2.0 * (gamma + 0.03))
        if a.get('probe') or a['n'] < 3:
            opt = min(opt, 0.18)
        sM = clamp(opt, 0.10 if a.get('probe') else (0.28 if a['edge'] > 0.35 else 0.18), capM)
        idx = n(c.get('interest'), 100.0) / 100.0
        sM *= clamp(0.65 + 0.35 * idx, 0.5, 1.25)
        # Delivery capacity: do not authorize far beyond a plausible amount of purchasable impressions.
        if ch == 'opt_in':
            pb = c.get('partner', {}).get(sku, {}) if isinstance(c.get('partner'), dict) else {}
            cp = n(pb.get('contact_price_fen'), 180.0)
            capd = cp * n(pb.get('capacity_estimate'), 3000.0) / M
        else:
            capd = channel_price(c, ch, sku) * 240000.0 / M
        sM = min(sM, capd * 1.05)
        # Conservative correction for inventory saturation and auction slippage.
        if gamma > 0.05 or sM > 2.0:
            sM *= 0.90
        if not a.get('probe') and a['edge'] - 2.0 * gamma * (other + sM) < 0.03:
            sM *= 0.75
        a['budget'] = max(0.0, sM) * M
        sku_tot[sku] += sM
    camps = assign_slots(c, selected)
    rem = c.get('budget_remaining', 0.0)
    left = max(1.0, 29.0 - r)
    cap = min(rem * 0.18, max(3000000.0, rem / left * 1.6), 36000000.0)
    return scale_campaigns(camps, cap)

def service_fee(action):
    fee = RESEARCH_FEE if action.get('research') in ('demand', 'competition') else 0
    rf = action.get('refresh')
    if isinstance(rf, dict):
        rf = [rf]
    for x in (rf or []):
        if isinstance(x, dict) and x.get('route') == 'edit':
            fee += EDIT_FEE
        elif isinstance(x, dict) and x.get('route') == 'reshoot':
            fee += RESHOOT_FEE
    return fee


def validate(action, obs, c):
    try:
        if not isinstance(action, dict):
            return False
        if any(k not in ('campaigns', 'promotion', 'refresh', 'research') for k in action):
            return False
        camps = action.get('campaigns', []) or []
        if not isinstance(camps, list) or len(camps) > 6:
            return False
        ids = set()
        assets = obs.get('asset_catalog') or {}
        for x in camps:
            if not isinstance(x, dict) or set(x.keys()) != {'id', 'sku', 'channel', 'asset_id', 'objective', 'budget_fen', 'target_net_roas_bps'}:
                return False
            if x['id'] not in SLOTS or x['id'] in ids:
                return False
            ids.add(x['id'])
            if x['sku'] not in SKUS or x['channel'] not in CHANNELS or x['objective'] not in ('new_customer', 'net_sales'):
                return False
            am = assets.get(x['asset_id'])
            if not isinstance(am, dict) or am.get('sku') != x['sku']:
                return False
            if not isinstance(x['budget_fen'], int) or isinstance(x['budget_fen'], bool) or x['budget_fen'] < 0:
                return False
            if not isinstance(x['target_net_roas_bps'], int) or isinstance(x['target_net_roas_bps'], bool) or x['target_net_roas_bps'] < 0:
                return False
        promo = action.get('promotion')
        if promo is not None:
            pl = [promo] if isinstance(promo, dict) else promo
            r = int(n(c.get('round'), 1))
            if not isinstance(pl, list) or len(pl) > 3 or r > 25:
                return False
            seen = set()
            for p in pl:
                if not isinstance(p, dict) or set(p.keys()) != {'sku', 'discount_bps'}:
                    return False
                if p['sku'] not in SKUS or p['sku'] in seen:
                    return False
                seen.add(p['sku'])
                if not isinstance(p['discount_bps'], int) or isinstance(p['discount_bps'], bool) or not (0 <= p['discount_bps'] <= 10000):
                    return False
                for q in (obs.get('promotions') or []):
                    if isinstance(q, dict) and q.get('sku') == p['sku']:
                        f = n(q.get('from_day'), 0); t = n(q.get('through_day'), 0)
                        if not (r + 3 < f or r + 1 > t):
                            return False
        refresh = action.get('refresh')
        if refresh is not None:
            rl = [refresh] if isinstance(refresh, dict) else refresh
            if not isinstance(rl, list) or len(rl) > 2:
                return False
            cap = n(dget(obs, 'production_capacity', 'available'), 0.0)
            used = 0.0
            r = int(n(c.get('round'), 1))
            for q in rl:
                if not isinstance(q, dict) or set(q.keys()) != {'base_asset_id', 'route'}:
                    return False
                if q['route'] not in ('edit', 'reshoot'):
                    return False
                used += 1.0 if q['route'] == 'edit' else 2.0
                if q['base_asset_id'] not in (obs.get('asset_catalog') or {}):
                    return False
                if r + (2 if q['route'] == 'edit' else 4) > 28:
                    return False
            if used > cap:
                return False
        research = action.get('research')
        if research is not None:
            if research not in ('demand', 'competition') or int(n(c.get('round'), 1)) > 27:
                return False
        total = sum(x['budget_fen'] for x in camps) + service_fee(action)
        if total > n(obs.get('budget_remaining_fen'), 0.0) + 0.5:
            return False
        return True
    except Exception:
        return False


def decide(observation):
    try:
        if not isinstance(observation, dict):
            return {}
        r = int(n(observation.get('round'), 1))
        if r < 1 or r > 28:
            return {}
        c = make_context(observation)
        record_reports(observation)
        models = estimate_models()
        action = {}
        phase_explore = r <= 8
        if r == 6:
            best = max(n(models[s]['beta'][ch]) for s in SKUS for ch in CHANNELS)
            if best < 0.9:
                phase_explore = False
        camps = exploration(c, r) if phase_explore else exploitation(c, r, models)
        if camps:
            action['campaigns'] = camps
        rc = research_choice(r)
        if rc:
            action['research'] = rc
        lim = c.get('budget_remaining', 0.0) - service_fee(action) - 1000.0
        if action.get('campaigns'):
            action['campaigns'] = scale_campaigns(action['campaigns'], max(0.0, lim))
            if not action['campaigns']:
                del action['campaigns']
        rf = refresh_choice(c, r, action.get('campaigns', []), models)
        if rf:
            action['refresh'] = rf
            lim2 = c.get('budget_remaining', 0.0) - service_fee(action) - 1000.0
            if action.get('campaigns'):
                action['campaigns'] = scale_campaigns(action['campaigns'], max(0.0, lim2))
                if not action['campaigns']:
                    del action['campaigns']
        if not validate(action, observation, c):
            return {}
        return action
    except Exception:
        return {}
