import copy
import math

SCENES = ('storage', 'quiet', 'pet', 'upkeep')
EVIDENCES = ('demo', 'bench', 'diary')
CHANNELS = ('notes', 'video', 'search')
PROD_COST = {'demo': 4200, 'bench': 7900, 'diary': 7500}
PROD_DELAY = {'demo': 2, 'bench': 4, 'diary': 5}
PROD_LOAD = {'demo': 1, 'bench': 2, 'diary': 2}
BASE_FEE = {'notes': 4100, 'video': 5200, 'search': 1600}
RESEARCH_COST = 2200

# Prior expected attributed orders per post at market/delivery indices = 100.
# For notes/video the False key is base distribution (bid 0 or lost bid).
PRIOR_GROUP = {
    ('notes', False): 30.0,
    ('notes', True): 52.0,
    ('video', False): 38.0,
    ('video', True): 68.0,
    ('search', True): 68.0,
    ('search', False): 0.0,
}

# Prior theme/evidence affinity, used only as a small anchor.
PRIOR_SE = {
    'storage': {'demo': 1.15, 'bench': 0.95, 'diary': 0.90},
    'quiet':   {'demo': 1.05, 'bench': 1.20, 'diary': 0.85},
    'pet':     {'demo': 1.10, 'bench': 1.00, 'diary': 1.10},
    'upkeep':  {'demo': 1.00, 'bench': 0.95, 'diary': 1.20},
}

_S = None


def _clip(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _i(x, default=0):
    try:
        if x is None:
            return default
        return int(x)
    except Exception:
        return default


def _f(x, default=0.0):
    try:
        if x is None:
            return default
        return float(x)
    except Exception:
        return default


def _sigmoid(z):
    if z > 30.0:
        return 1.0
    if z < -30.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-z))


def _reset_state():
    global _S
    _S = {
        'last_day': 0,
        'last_action': {},
        'initial_budget': 220000,
        'remaining_seen': 220000,
        'next_id': 1,
        'used_ids': set(),
        'known_assets': {},
        'pending_assets': {},
        'all_posts': [],
        'posts_by_key': {},
        'seen_receipts': set(),
        'receipts': [],
        'retail_hist': {},
        'market_hist': {},
        'competitor_hist': {},
        'media_hist': {},
        'research_reports': {},
        'research_seen': set(),
        'research_submitted': set(),
        'first_post_day': None,
        'baseline_frozen': None,
        'mature_orders': 0,
        'mature_refunds': 0,
        'mature_seen': set(),
        'bid_mult': {'notes': 1.38, 'video': 1.38, 'search': 1.45},
        'clear_ratio': {'notes': 0.90, 'video': 0.90, 'search': 0.90},
        'bid_outcomes': {'notes': [], 'video': [], 'search': []},
    }


def _ensure_state(obs):
    global _S
    day = _i(obs.get('day'), 1)
    if _S is None:
        _reset_state()
    else:
        ld = _i(_S.get('last_day'), 0)
        if (day == 1 and ld > 0) or day < ld:
            _reset_state()
    cached = (_S.get('last_day') == day and day != 0)
    return _S, day, cached


def _demand_factor_from(ms, cs):
    ms = ms or {}
    cs = cs or {}
    sh = _clip(_f(ms.get('shopping_search_index'), 100.0) / 100.0, 0.35, 2.8)
    conv = _clip(_f(ms.get('conversation_index'), 100.0) / 100.0, 0.55, 1.5)
    rep = _clip(100.0 / max(50.0, _f(cs.get('repeated_claims'), 100.0)), 0.55, 1.6)
    sub = _f(cs.get('substitute_price_yuan'), 699.0)
    price = _clip((max(100.0, sub) / 699.0) ** 0.5, 0.65, 1.45)
    return sh * (0.85 + 0.15 * conv) * rep * price


def _demand_factor(S, obs, day, scene):
    ms = (obs.get('market') or {}).get(scene) or {}
    cs = (obs.get('competitor') or {}).get(scene) or {}
    return _demand_factor_from(ms, cs)


def _delivery_factor(obs, channel):
    md = (obs.get('media') or {}).get(channel) or {}
    return _clip(_f(md.get('delivery_index'), 100.0) / 100.0, 0.3, 2.5)


def _ingest_receipt(S, r):
    pd = _i(r.get('post_day'), -1)
    aid = r.get('id')
    ch = r.get('channel')
    rkey = (pd, aid, ch)
    if rkey in S['seen_receipts']:
        return
    S['seen_receipts'].add(rkey)
    p = S['posts_by_key'].get(rkey) or {}
    asset = S['known_assets'].get(aid) or {}
    sc = r.get('scene') or p.get('scene') or asset.get('scene') or 'storage'
    if sc not in SCENES:
        sc = 'storage'
    ev = p.get('evidence') or asset.get('evidence') or 'demo'
    if ev not in EVIDENCES:
        ev = 'demo'
    base = BASE_FEE.get(ch, 0)
    paid = max(1, _i(r.get('paid_yuan'), base))
    raw_attr = max(0, _i(r.get('attributed_orders'), 0))
    ms = (S['market_hist'].get(pd) or {}).get(sc) or {}
    cs = (S['competitor_hist'].get(pd) or {}).get(sc) or {}
    dem = max(0.25, _demand_factor_from(ms, cs))
    md = (S['media_hist'].get(pd) or {}).get(ch) or {}
    deliv = max(0.30, _f(md.get('delivery_index'), 100.0) / 100.0)
    norm_attr = raw_attr / dem / deliv
    bid = _i(p.get('bid_yuan'), 0)
    ref = _f(p.get('reference_yuan'), 0.0)
    won = bool(r.get('won', False))
    rec = {
        'id': aid,
        'scene': sc,
        'evidence': ev,
        'channel': ch,
        'post_day': pd,
        'won': won,
        'paid': paid,
        'base': base,
        'attr': raw_attr,
        'norm_attr': norm_attr,
        'views': max(0, _i(r.get('views'), 0)),
        'comments': max(0, _i(r.get('comments'), 0)),
        'search_visits': max(0, _i(r.get('search_visits'), 0)),
        'bid': bid,
        'reference': ref,
        'delivery': deliv,
        'demand': dem,
    }
    S['receipts'].append(rec)
    if bid > 0 and ref > 0:
        ratio = bid / ref
        S['bid_outcomes'][ch].append((ratio, won))
        if won:
            prem = max(0.0, paid - base)
            cr = _clip(prem / ref, 0.0, 1.6)
            old = S['clear_ratio'].get(ch, 0.90)
            S['clear_ratio'][ch] = _clip(0.75 * old + 0.25 * cr, 0.35, 1.25)
            S['bid_mult'][ch] = max(1.05, S['bid_mult'].get(ch, 1.15) * 0.97)
        else:
            cur = S['bid_mult'].get(ch, 1.15)
            S['bid_mult'][ch] = _clip(max(cur, ratio * 1.18, ratio + 0.12), 1.05, 2.6)
    if S['first_post_day'] is None or pd < S['first_post_day']:
        S['first_post_day'] = pd


def _ingest(S, obs, day):
    S['remaining_seen'] = _i(obs.get('remaining_yuan'), S.get('remaining_seen', 220000))
    S['market_hist'][day] = obs.get('market') or {}
    S['competitor_hist'][day] = obs.get('competitor') or {}
    S['media_hist'][day] = obs.get('media') or {}
    for row in (obs.get('retail') or []):
        dd = _i(row.get('day'), 0)
        S['retail_hist'][dd] = row
    rr = obs.get('research')
    if rr:
        key = (_i(rr.get('field_day'), -1), rr.get('scene'),
               _i(rr.get('near_term_intent'), -1), _i(rr.get('wants_verifiable_proof'), -1))
        if key not in S['research_seen']:
            S['research_seen'].add(key)
            sc = rr.get('scene')
            if sc in SCENES:
                S['research_reports'][sc] = rr
    for aid, a in (obs.get('assets') or {}).items():
        S['known_assets'][aid] = a
        S['pending_assets'].pop(aid, None)
    rm = obs.get('retail_maturity')
    if rm:
        mk = (_i(rm.get('order_day'), -1), _i(rm.get('settlement_day'), -1))
        if mk not in S['mature_seen']:
            S['mature_seen'].add(mk)
            S['mature_orders'] += _i(rm.get('orders'), 0)
            S['mature_refunds'] += _i(rm.get('refunds'), 0)
    for r in (obs.get('post_reports') or []):
        _ingest_receipt(S, r)


def _baseline_info(S):
    if not S['retail_hist']:
        return None
    first = S['first_post_day']
    if first is None:
        days = sorted(S['retail_hist'].keys())
    else:
        days = sorted(d for d in S['retail_hist'].keys() if d < first)
    if not days:
        return None
    scene_means = {}
    scene_idx = {}
    total_vals = []
    for d in days:
        row = S['retail_hist'].get(d) or {}
        so = row.get('scene_orders') or {}
        total_vals.append(_i(row.get('orders'), 0))
        for s in SCENES:
            scene_means.setdefault(s, []).append(_i(so.get(s), 0))
    out = {'days': days, 'total_mean': sum(total_vals) / float(len(total_vals)) if total_vals else 0.0}
    for s in SCENES:
        vals = scene_means.get(s) or [0]
        out[s] = sum(vals) / float(len(vals))
        iv = []
        for d in days:
            ms = (S['market_hist'].get(d) or {}).get(s) or {}
            iv.append(_f(ms.get('shopping_search_index'), 100.0))
        out[s + '_idx'] = max(20.0, sum(iv) / float(len(iv))) if iv else 100.0
    return out


def _estimate_k(S, day, margin):
    """Estimate actual incremental kept orders per attributed order.

    Uses a 50/50 two-day attribution split and a retail horizon of day-2,
    so all posts contributing to the compared retail days have receipts.
    """
    prior = 0.35
    first = S['first_post_day']
    if first is None:
        return prior, None, None
    base = S.get('baseline_frozen')
    if base is None:
        base = _baseline_info(S)
        if base is not None:
            S['baseline_frozen'] = base
    if base is None:
        return prior, None, None
    H = day - 2
    if H < first:
        return prior, None, None
    days = [d for d in sorted(S['retail_hist'].keys()) if first <= d <= H]
    if not days:
        return prior, None, None
    actual = 0.0
    pred = 0.0
    for d in days:
        row = S['retail_hist'].get(d) or {}
        actual += _i(row.get('orders'), 0)
        for s in SCENES:
            ms = (S['market_hist'].get(d) or {}).get(s) or {}
            cur_idx = _f(ms.get('shopping_search_index'), 100.0)
            b = _f(base.get(s), 0.0)
            i0 = max(20.0, _f(base.get(s + '_idx'), 100.0))
            pred += b * _clip(cur_idx / i0, 0.35, 2.8)
    lift = actual - pred
    matched_attr = 0.0
    matched_spend = 0.0
    full_posts = 0
    for r in S['receipts']:
        p = _i(r.get('post_day'), -999)
        if p + 1 <= H:
            matched_attr += _f(r.get('attr'), 0.0)
            matched_spend += _f(r.get('paid'), 0.0)
            full_posts += 1
        elif p == H:
            matched_attr += 0.5 * _f(r.get('attr'), 0.0)
            matched_spend += 0.5 * _f(r.get('paid'), 0.0)
    if matched_attr < 5.0 or matched_spend <= 1.0 or full_posts < 1:
        return prior, None, lift
    k_obs = lift / max(1.0, matched_attr)
    w = matched_attr / (matched_attr + 120.0)
    k = w * _clip(k_obs, 0.04, 1.6) + (1.0 - w) * prior
    actual_roi = lift * margin / max(1.0, matched_spend)
    return _clip(k, 0.04, 1.6), actual_roi, lift


def _research_factors(S):
    reports = S.get('research_reports') or {}
    intent_mult = {s: 1.0 for s in SCENES}
    rates = []
    for s, rr in reports.items():
        sample = max(1, _i(rr.get('sample'), 120))
        rate = _i(rr.get('near_term_intent'), 0) / float(sample)
        rates.append(rate)
    if len(rates) >= 2:
        rates.sort()
        med = rates[len(rates) // 2]
        if med > 0.02:
            for s, rr in reports.items():
                sample = max(1, _i(rr.get('sample'), 120))
                rate = _i(rr.get('near_term_intent'), 0) / float(sample)
                intent_mult[s] = _clip(rate / med, 0.82, 1.30)
    proof_mult = {}
    verif = {'demo': 0.70, 'bench': 0.90, 'diary': 0.35}
    for s in SCENES:
        rr = reports.get(s)
        for e in EVIDENCES:
            m = 1.0
            if rr:
                sample = max(1, _i(rr.get('sample'), 120))
                pr = _i(rr.get('wants_verifiable_proof'), 0) / float(sample)
                m = 1.0 + 1.5 * (pr - 0.50) * (verif[e] - 0.60)
                m = _clip(m, 0.78, 1.28)
            proof_mult[(s, e)] = m
    return intent_mult, proof_mult


def _bid_win_prob(S, channel, mult):
    outs = S.get('bid_outcomes', {}).get(channel) or []
    wins = [r for r, w in outs if w]
    losses = [r for r, w in outs if not w]
    width = 0.18
    if wins and losses:
        lo = max(losses)
        hi = min(wins)
        if hi > lo:
            thr = 0.5 * (lo + hi)
            width = max(0.08, min(0.28, 0.5 * (hi - lo)))
        else:
            thr = 0.5 * (lo + hi)
    elif losses:
        thr = max(losses) + 0.12
    elif wins:
        thr = min(wins) * 0.90
    else:
        thr = 1.00
        if channel == 'search':
            width = 0.20
    return _clip(_sigmoid((mult - thr) / width), 0.03, 0.97)


def _build_model(S, obs, day):
    recs = S.get('receipts') or []
    # refund / margin estimate
    if S.get('mature_orders', 0) > 0:
        refund_rate = S['mature_refunds'] / float(S['mature_orders'])
    else:
        refund_rate = 0.12
    refund_rate = _clip(refund_rate, 0.02, 0.38)
    margin = _clip(313.0 - 378.0 * refund_rate, 110.0, 313.0)
    k, actual_roi, lift = _estimate_k(S, day, margin)
    value_per_attr = margin * k

    # global scale from observed normalized attributed orders vs priors
    obs_sum = 0.0
    prior_sum = 0.0
    scale_n = 0
    for r in recs:
        ch = r['channel']
        won = bool(r['won'])
        if ch == 'search' and not won:
            continue
        key = (ch, won)
        obs_sum += _f(r.get('norm_attr'), 0.0)
        prior_sum += PRIOR_GROUP.get(key, 30.0)
        scale_n += 1
    if scale_n > 0:
        scale = (obs_sum + 240.0) / max(1.0, prior_sum + 240.0)
    else:
        scale = 1.0
    scale = _clip(scale, 0.15, 8.0)

    group_attr = {}
    N0 = 2.5
    for key, pg in PRIOR_GROUP.items():
        ch, won = key
        vals = []
        for r in recs:
            if r['channel'] == ch and bool(r['won']) == won:
                if ch == 'search' and not won:
                    continue
                vals.append(_f(r.get('norm_attr'), 0.0))
        prior = pg * scale
        group_attr[key] = (sum(vals) + N0 * prior) / (len(vals) + N0)

    # theme / evidence multipliers from residuals, shrunk to priors
    rs_list = [r for r in recs if not (r['channel'] == 'search' and not r['won'])]
    scene_vals = {s: [] for s in SCENES}
    ev_vals = {e: [] for e in EVIDENCES}
    residuals = []
    for r in rs_list:
        key = (r['channel'], bool(r['won']))
        ga = max(0.2, group_attr.get(key, 1.0))
        res = _f(r.get('norm_attr'), 0.0) / ga
        residuals.append((r, res))
        scene_vals[r['scene']].append(res)
        ev_vals[r['evidence']].append(res)
    scene_mult = {}
    for s in SCENES:
        vals = scene_vals[s]
        scene_mult[s] = _clip((sum(vals) + 3.0) / (len(vals) + 3.0), 0.35, 3.0)
    evidence_mult = {}
    for e in EVIDENCES:
        vals = ev_vals[e]
        evidence_mult[e] = _clip((sum(vals) + 3.0) / (len(vals) + 3.0), 0.35, 2.5)
    se_vals = {(s, e): [] for s in SCENES for e in EVIDENCES}
    for r, res in residuals:
        s = r['scene']
        e = r['evidence']
        pair = res / max(0.1, scene_mult[s] * evidence_mult[e])
        se_vals[(s, e)].append(pair)
    se_mult = {}
    for s in SCENES:
        for e in EVIDENCES:
            vals = se_vals[(s, e)]
            anchor = PRIOR_SE[s][e]
            se_mult[(s, e)] = _clip((sum(vals) + 4.0 * anchor) / (len(vals) + 4.0), 0.45, 2.4)

    pwin = {}
    for ch in CHANNELS:
        pwin[ch] = _bid_win_prob(S, ch, S['bid_mult'].get(ch, 1.15))

    intent_mult, proof_mult = _research_factors(S)
    # prior best ROI, before considering candidate-specific bonuses
    best_roi = 0.0
    for s in SCENES:
        df = _demand_factor(S, obs, day, s) * intent_mult.get(s, 1.0)
        for e in EVIDENCES:
            m = df * scene_mult[s] * evidence_mult[e] * se_mult[(s, e)] * proof_mult[(s, e)]
            for ch in CHANNELS:
                if ch == 'search':
                    groups = [(True, 0.0)]
                else:
                    groups = [(False, 0.0), (True, 0.0)]
                for won, _ in groups:
                    ga = group_attr.get((ch, won), 0.0) * m * _delivery_factor(obs, ch)
                    if ch == 'search':
                        cost = BASE_FEE[ch] + pwin[ch] * _f((obs.get('media') or {}).get(ch, {}).get('reference_yuan'), 0.0) * S['clear_ratio'].get(ch, 0.9)
                        attr = ga * pwin[ch]
                    elif won:
                        base_ga = group_attr.get((ch, False), 0.0) * m * _delivery_factor(obs, ch)
                        attr = pwin[ch] * ga + (1.0 - pwin[ch]) * base_ga
                        cost = BASE_FEE[ch] + pwin[ch] * _f((obs.get('media') or {}).get(ch, {}).get('reference_yuan'), 0.0) * S['clear_ratio'].get(ch, 0.9)
                    else:
                        attr = ga
                        cost = BASE_FEE[ch]
                    value = attr * value_per_attr
                    if cost > 0:
                        best_roi = max(best_roi, value / cost)

    total_spent_est = max(0, _i(S.get('initial_budget'), 220000) - _i(S.get('remaining_seen'), 220000))
    return {
        'margin': margin,
        'refund_rate': refund_rate,
        'k': k,
        'actual_roi': actual_roi,
        'lift': lift,
        'value_per_attr': value_per_attr,
        'scale': scale,
        'group_attr': group_attr,
        'scene_mult': scene_mult,
        'evidence_mult': evidence_mult,
        'se_mult': se_mult,
        'intent_mult': intent_mult,
        'proof_mult': proof_mult,
        'pwin': pwin,
        'best_roi_prior': best_roi,
        'total_spent_est': total_spent_est,
    }

def _scene_score(S, obs, day, model, s):
    return _demand_factor(S, obs, day, s) * model['scene_mult'].get(s, 1.0) * model['intent_mult'].get(s, 1.0)


def _ready_assets(S, obs, day):
    out = []
    for aid, a in (obs.get('assets') or {}).items():
        if not isinstance(a, dict):
            continue
        rd = _i(a.get('ready_day'), 999)
        if rd > day:
            continue
        sc = a.get('scene')
        ev = a.get('evidence')
        if sc not in SCENES or ev not in EVIDENCES:
            continue
        sr = a.get('search_ready')
        if sr is None:
            sr = False
            for p in S.get('all_posts', []):
                if p.get('id') != aid:
                    continue
                if p.get('channel') not in ('notes', 'video'):
                    continue
                pd = _i(p.get('post_day'), -999)
                if day - 10 <= pd <= day - 1:
                    sr = True
                    break
        out.append({
            'id': aid,
            'scene': sc,
            'evidence': ev,
            'ready_day': rd,
            'uses': max(0, _i(a.get('uses'), 0)),
            'search_ready': bool(sr),
        })
    out.sort(key=lambda x: (x['ready_day'], x['id']))
    return out


def _pending_pairs(S):
    pairs = set()
    for a in (S.get('known_assets') or {}).values():
        if isinstance(a, dict):
            pairs.add((a.get('scene'), a.get('evidence')))
    for a in (S.get('pending_assets') or {}).values():
        if isinstance(a, dict):
            pairs.add((a.get('scene'), a.get('evidence')))
    return pairs


def _new_asset_id(S, obs):
    used = set((S.get('known_assets') or {}).keys()) | set((S.get('pending_assets') or {}).keys())
    used |= set((obs.get('assets') or {}).keys())
    used |= set(S.get('used_ids') or set())
    n = _i(S.get('next_id'), 1)
    while n < 100000:
        aid = 'a' + str(n)
        n += 1
        if aid not in used:
            S['next_id'] = n
            S['used_ids'].add(aid)
            return aid
    return 'a999999'


def _rank_scenes(S, obs, day, model):
    scored = []
    for s in SCENES:
        scored.append((_scene_score(S, obs, day, model, s), s))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [s for _, s in scored]


def _early_desired_pair(S, obs, day, model):
    """The next exploration asset in a deliberate order.

    We want demo for the top scenes, one bench and one diary for the top
    scene.  If the highest-priority missing pair needs 2 slots but the day
    is partly occupied, the caller idles; that is preferable to pushing the
    bench/diary later by filling the next day with a demo.
    """
    pairs = _pending_pairs(S)
    order = _rank_scenes(S, obs, day, model)
    if not order:
        return None
    top = order[0]
    second = order[1] if len(order) > 1 else top
    if (top, 'demo') not in pairs:
        return (top, 'demo')
    if (second, 'demo') not in pairs and second != top:
        return (second, 'demo')
    if (top, 'bench') not in pairs:
        return (top, 'bench')
    for s in order:
        if (s, 'demo') not in pairs:
            return (s, 'demo')
    if (top, 'diary') not in pairs:
        return (top, 'diary')
    return None


def _expected_pair_value(S, obs, day, model, scene, evidence):
    """Rough undiscounted value of adding an asset, net of production."""
    delay = PROD_DELAY[evidence]
    ready = day + delay
    if ready > 28:
        return -1.0
    days_avail = 28 - ready + 1
    if days_avail <= 0:
        return -1.0
    df = _demand_factor(S, obs, day, scene) * model['intent_mult'].get(scene, 1.0)
    base_mult = (df * model['scene_mult'].get(scene, 1.0) *
                 model['evidence_mult'].get(evidence, 1.0) *
                 model['se_mult'].get((scene, evidence), 1.0) *
                 model['proof_mult'].get((scene, evidence), 1.0))
    v = model['value_per_attr']
    best_profit = -1e18
    for ch in CHANNELS:
        ga = model['group_attr']
        if ch == 'search':
            p = model['pwin'].get(ch, 0.5)
            attr = ga.get(('search', True), 0.0) * base_mult * _delivery_factor(obs, ch) * p
            ref = max(1.0, _f(((obs.get('media') or {}).get(ch) or {}).get('reference_yuan'), 1000.0))
            cost = BASE_FEE[ch] + p * ref * S['clear_ratio'].get(ch, 0.90)
            profit = attr * v - cost
        else:
            base_attr = ga.get((ch, False), 0.0) * base_mult * _delivery_factor(obs, ch)
            win_attr = ga.get((ch, True), 0.0) * base_mult * _delivery_factor(obs, ch)
            p = model['pwin'].get(ch, 0.5)
            ref = max(1.0, _f(((obs.get('media') or {}).get(ch) or {}).get('reference_yuan'), 1000.0))
            profit_base = base_attr * v - BASE_FEE[ch]
            profit_bid = (p * win_attr + (1.0 - p) * base_attr) * v - (BASE_FEE[ch] + p * ref * S['clear_ratio'].get(ch, 0.90))
            profit = max(profit_base, profit_bid)
        if profit > best_profit:
            best_profit = profit
    # an asset is not used every remaining day due to budget and other assets
    utilization = 0.42
    uses = max(1.0, min(float(days_avail) * utilization, 8.0))
    return best_profit * uses - PROD_COST[evidence]


def _choose_production(S, obs, day, model, remaining_after_research):
    pload = max(0, _i(obs.get('production_load'), 0))
    total_assets = len(S.get('known_assets') or {}) + len(S.get('pending_assets') or {})
    # absolute last days in which a delivery can still be made
    pair = None
    adaptive = False
    if day <= 9:
        pair = _early_desired_pair(S, obs, day, model)
    elif day <= 20 and total_assets < 10:
        # only fill strong missing cells; the early core is already covered
        best_val = 0.0
        for s in SCENES:
            for e in EVIDENCES:
                if (s, e) in _pending_pairs(S):
                    continue
                val = _expected_pair_value(S, obs, day, model, s, e)
                if val > best_val:
                    best_val = val
                    pair = (s, e)
        if pair is not None and best_val <= 0.0:
            pair = None
        adaptive = True
    if pair is None:
        return None
    s, e = pair
    cost = PROD_COST[e]
    load = PROD_LOAD[e]
    if _i(obs.get('production_load'), 0) + load > 2:
        return None
    if day + PROD_DELAY[e] > 28:
        return None
    if remaining_after_research < cost + 3000:
        return None
    if adaptive and remaining_after_research < 60000:
        return None
    if adaptive and day + PROD_DELAY[e] > 24:
        return None
    aid = _new_asset_id(S, obs)
    return {
        'action': {'id': aid, 'scene': s, 'evidence': e},
        'cost': cost,
        'load': load,
        'ready_day': day + PROD_DELAY[e],
    }


def _choose_research(S, obs, day, model, remaining):
    if day > 10:
        return None
    if bool(obs.get('research_pending')):
        return None
    if len(S.get('research_submitted') or set()) >= 2:
        return None
    if remaining < 70000:
        return None
    # do not spend the final cash on another survey
    submitted = S.get('research_submitted') or set()
    order = _rank_scenes(S, obs, day, model)
    for s in order:
        if s not in submitted:
            return s
    return None


def _asset_multiplier(S, model, aid):
    ratios = []
    for r in S.get('receipts', []):
        if r.get('id') != aid:
            continue
        ch = r.get('channel')
        won = bool(r.get('won'))
        if ch == 'search' and not won:
            continue
        ga = max(0.2, model['group_attr'].get((ch, won), 1.0))
        exp = (ga * model['scene_mult'].get(r['scene'], 1.0) *
               model['evidence_mult'].get(r['evidence'], 1.0) *
               model['se_mult'].get((r['scene'], r['evidence']), 1.0) *
               model['intent_mult'].get(r['scene'], 1.0) *
               model['proof_mult'].get((r['scene'], r['evidence']), 1.0))
        if exp > 0.2:
            ratios.append(_f(r.get('norm_attr'), 0.0) / exp)
    if not ratios:
        return 1.0
    return _clip((sum(ratios) + 2.0) / (len(ratios) + 2.0), 0.30, 3.0)


def _base_quality(S, obs, day, model, asset):
    s = asset['scene']
    e = asset['evidence']
    q = _demand_factor(S, obs, day, s) * model['intent_mult'].get(s, 1.0)
    q *= model['scene_mult'].get(s, 1.0) * model['evidence_mult'].get(e, 1.0)
    q *= model['se_mult'].get((s, e), 1.0) * model['proof_mult'].get((s, e), 1.0)
    q *= _asset_multiplier(S, model, asset['id'])
    uses = max(0, _i(asset.get('uses'), 0))
    q *= 0.94 ** min(uses, 12)
    return q


def _post_option(S, obs, day, model, asset, channel, force_bid=None):
    q = _base_quality(S, obs, day, model, asset)
    dfac = _delivery_factor(obs, channel)
    ga = model['group_attr']
    p = model['pwin'].get(channel, 0.5)
    clear = S['clear_ratio'].get(channel, 0.90)
    ref_raw = _f(((obs.get('media') or {}).get(channel) or {}).get('reference_yuan'), 1000.0)
    ref = max(1.0, ref_raw)
    mult = S['bid_mult'].get(channel, 1.15)
    bid_cap = max(1, int(round(ref * mult)))
    s = asset['scene']
    e = asset['evidence']
    use = 0.90 if channel == 'notes' else (0.90 if channel == 'video' else 0.85)
    # small repeated-exposure penalty for the same asset across days
    recent_same = 0
    for pst in S.get('all_posts', []):
        if pst.get('id') == asset['id'] and pst.get('channel') == channel:
            if day - 4 <= _i(pst.get('post_day'), -999) <= day - 1:
                recent_same += 1
    q *= (0.90 ** min(recent_same, 3))
    if channel == 'search':
        if not asset.get('search_ready'):
            return None
        attr = ga.get(('search', True), 0.0) * q * dfac * p
        cost = BASE_FEE[channel] + p * ref * clear
        reserve = BASE_FEE[channel] + bid_cap
        bid_yuan = bid_cap
        if force_bid is False:
            return None
    else:
        base_attr = ga.get((channel, False), 0.0) * q * dfac
        win_attr = ga.get((channel, True), 0.0) * q * dfac
        profit_base = base_attr * model['value_per_attr'] - BASE_FEE[channel]
        profit_bid = (p * win_attr + (1.0 - p) * base_attr) * model['value_per_attr'] - (BASE_FEE[channel] + p * ref * clear)
        if force_bid is True:
            use_bid = True
        elif force_bid is False:
            use_bid = False
        else:
            use_bid = profit_bid > profit_base
        if use_bid:
            attr = p * win_attr + (1.0 - p) * base_attr
            cost = BASE_FEE[channel] + p * ref * clear
            reserve = BASE_FEE[channel] + bid_cap
            bid_yuan = bid_cap
        else:
            attr = base_attr
            cost = BASE_FEE[channel]
            reserve = BASE_FEE[channel]
            bid_yuan = 0
    if cost <= 0:
        cost = 1.0
    return {
        'id': asset['id'],
        'scene': s,
        'evidence': e,
        'channel': channel,
        'bid_yuan': int(bid_yuan),
        'expected_attr': max(0.0, attr),
        'expected_cost': cost,
        'reserve': reserve,
        'profit': max(0.0, attr) * model['value_per_attr'] - cost,
        'roi': max(0.0, attr) * model['value_per_attr'] / cost,
        'asset': asset,
    }


def _forced_needs(S, obs, day, assets):
    if day > 12:
        return []
    if _i(S.get('forced_count'), 0) >= 10:
        return []
    posts = S.get('all_posts') or []
    recs = S.get('receipts') or []
    needs = []

    def submitted(channel):
        return [p for p in posts if p.get('channel') == channel]

    notes_sub = submitted('notes')
    video_sub = submitted('video')
    search_sub = submitted('search')
    notes_base = [p for p in notes_sub if _i(p.get('bid_yuan'), 0) == 0]
    video_base = [p for p in video_sub if _i(p.get('bid_yuan'), 0) == 0]
    notes_bid = [p for p in notes_sub if _i(p.get('bid_yuan'), 0) > 0]
    video_bid = [p for p in video_sub if _i(p.get('bid_yuan'), 0) > 0]
    notes_win = any(r.get('channel') == 'notes' and r.get('won') for r in recs)
    video_win = any(r.get('channel') == 'video' and r.get('won') for r in recs)
    search_win = any(r.get('channel') == 'search' and r.get('won') for r in recs)
    search_pending = any(_i(p.get('post_day'), -999) >= day - 1 for p in search_sub)
    notes_bid_pending = any(_i(p.get('post_day'), -999) >= day - 1 for p in notes_bid)
    video_bid_pending = any(_i(p.get('post_day'), -999) >= day - 1 for p in video_bid)

    if not notes_sub:
        needs.append(('channel', 'notes', False))
    if not video_sub:
        needs.append(('channel', 'video', False))
    if not search_win and not search_pending and len(search_sub) < 2:
        needs.append(('channel', 'search', True))
    if notes_base and not notes_bid and not notes_win and not notes_bid_pending:
        needs.append(('channel', 'notes', True))
    if video_base and not video_bid and not video_win and not video_bid_pending:
        needs.append(('channel', 'video', True))

    has_bench = any(a.get('evidence') == 'bench' for a in assets)
    bench_posted = False
    for p in posts:
        aid = p.get('id')
        a = S.get('known_assets', {}).get(aid, {})
        if a.get('evidence') == 'bench':
            bench_posted = True
            break
    if has_bench and not bench_posted:
        needs.append(('evidence', 'bench', False))

    has_diary = any(a.get('evidence') == 'diary' for a in assets)
    diary_posted = False
    for p in posts:
        aid = p.get('id')
        a = S.get('known_assets', {}).get(aid, {})
        if a.get('evidence') == 'diary':
            diary_posted = True
            break
    if has_diary and not diary_posted:
        needs.append(('evidence', 'diary', False))

    return needs


def _candidate_matches(cand, need):
    kind, val, flag = need
    if kind == 'channel':
        if cand['channel'] != val:
            return False
        if val == 'search':
            return cand['bid_yuan'] > 0
        if flag is True:
            return cand['bid_yuan'] > 0
        if flag is False:
            return cand['bid_yuan'] == 0
        return True
    if kind == 'evidence':
        return cand['evidence'] == val
    return False


def _select_posts(S, obs, day, model, assets, avail_budget, post_cap):
    if not assets or avail_budget <= 0 or post_cap <= 0:
        return []
    candidates = []
    for asset in assets:
        for ch in CHANNELS:
            # normal best option
            c = _post_option(S, obs, day, model, asset, ch, force_bid=None)
            if c is not None:
                candidates.append(c)
    if not candidates:
        return []
    cap_left = min(avail_budget, post_cap)
    selected = []
    used_assets = set()
    forced_today = 0
    needs = _forced_needs(S, obs, day, assets)
    for need in needs:
        if forced_today >= 2:
            break
        matches = []
        for asset in assets:
            if asset['id'] in used_assets:
                continue
            if need[0] == 'channel' and need[1] == 'search' and not asset.get('search_ready'):
                continue
            if need[0] == 'evidence' and asset.get('evidence') != need[1]:
                continue
            if need[0] == 'channel':
                ch = need[1]
                flag = need[2]
                c = _post_option(S, obs, day, model, asset, ch, force_bid=flag)
            else:
                best = None
                for ch in ('notes', 'video'):
                    c2 = _post_option(S, obs, day, model, asset, ch, force_bid=False)
                    if c2 is not None and (best is None or c2['profit'] > best['profit']):
                        best = c2
                c = best
            if c is not None:
                matches.append(c)
        matches.sort(key=lambda c: (-c['profit'], -c['roi'], c['id'], c['channel']))
        chosen = None
        for c in matches:
            if c['reserve'] <= cap_left:
                chosen = c
                break
        if chosen is not None:
            selected.append(chosen)
            used_assets.add(chosen['id'])
            cap_left -= chosen['reserve']
            forced_today += 1
            S['forced_count'] = _i(S.get('forced_count'), 0) + 1
    # normal greedy selection by ROI, with mild same-day overlap penalties
    candidates.sort(key=lambda c: (-c['roi'], -c['profit'], c['id'], c['channel']))
    changed = True
    while changed:
        changed = False
        best_idx = None
        best_score = -1e18
        for idx, c in enumerate(candidates):
            if c['id'] in used_assets:
                continue
            if c['reserve'] > cap_left:
                continue
            adj = 1.0
            for p in selected:
                if p['scene'] == c['scene']:
                    adj *= 0.90
                if p['channel'] == c['channel']:
                    adj *= 0.90
            adj_profit = c['expected_attr'] * adj * model['value_per_attr'] - c['expected_cost']
            adj_roi = (c['expected_attr'] * adj * model['value_per_attr']) / max(1.0, c['expected_cost'])
            if adj_roi < 0.98 or adj_profit <= 0.0:
                continue
            score = adj_roi
            if score > best_score:
                best_score = score
                best_idx = idx
        if best_idx is not None:
            c = candidates[best_idx]
            adj = 1.0
            for p in selected:
                if p['scene'] == c['scene']:
                    adj *= 0.90
                if p['channel'] == c['channel']:
                    adj *= 0.90
            cc = dict(c)
            cc['expected_attr'] = c['expected_attr'] * adj
            cc['profit'] = cc['expected_attr'] * model['value_per_attr'] - c['expected_cost']
            cc['roi'] = cc['expected_attr'] * model['value_per_attr'] / max(1.0, c['expected_cost'])
            selected.append(cc)
            used_assets.add(c['id'])
            cap_left -= c['reserve']
            changed = True
    return selected


def _post_cap(S, day, remaining):
    days_left = max(1, 28 - day + 1)
    if day <= 8:
        cap = int(remaining * 0.085)
        cap = max(6000, cap)
    elif day <= 20:
        cap = int(remaining * 0.14)
        cap = max(10000, cap)
    else:
        cap = int(remaining / float(days_left) * 2.0)
        cap = max(8000, cap)
    return min(remaining, cap)


def decide(observation):
    global _S
    S, day, cached = _ensure_state(observation)
    if cached:
        return copy.deepcopy(S.get('last_action') or {})
    _ingest(S, observation, day)
    remaining = max(0, _i(observation.get('remaining_yuan'), 0))
    model = _build_model(S, observation, day)
    action = {}
    budget_left = remaining

    research_scene = _choose_research(S, observation, day, model, budget_left)
    if research_scene is not None and budget_left >= RESEARCH_COST:
        action['research'] = research_scene
        budget_left -= RESEARCH_COST
        S['research_submitted'].add(research_scene)

    prod = _choose_production(S, observation, day, model, budget_left)
    if prod is not None and budget_left >= prod['cost']:
        action['produce'] = prod['action']
        budget_left -= prod['cost']
        aid = prod['action']['id']
        S['pending_assets'][aid] = {
            'id': aid,
            'scene': prod['action']['scene'],
            'evidence': prod['action']['evidence'],
            'ready_day': prod['ready_day'],
            'produce_day': day,
        }

    stock = _i(observation.get('stock_units'), 0)
    assets = _ready_assets(S, observation, day)
    post_cap = _post_cap(S, day, remaining)
    if stock <= max(0, 28 - day + 1):
        post_cap = 0
    elif stock < 40:
        post_cap = int(post_cap * stock / 40.0)
    # reserve cash that will be needed for later production has already been
    # accounted for only in the early phase; in late phase normal profitability
    # decides whether to keep spending.
    avail = max(0, budget_left)
    selected = _select_posts(S, observation, day, model, assets, avail, post_cap)
    publish = []
    committed = 0
    for c in selected:
        if committed + c['reserve'] > avail:
            continue
        # an additional hard guard: never exceed the remaining opening cash
        publish.append({
            'id': c['id'],
            'channel': c['channel'],
            'bid_yuan': int(c['bid_yuan']),
        })
        committed += c['reserve']
    if publish:
        action['publish'] = publish

    # record submitted posts for receipt matching and future search eligibility
    for c in selected:
        if not any(p['id'] == c['id'] and p['channel'] == c['channel'] and p['post_day'] == day
                   for p in S['all_posts']):
            # only record ones that actually made it into the action
            pass
    pub_by_key = set()
    for item in publish:
        pub_by_key.add((item['id'], item['channel'], item['bid_yuan']))
    for c in selected:
        if (c['id'], c['channel'], int(c['bid_yuan'])) not in pub_by_key:
            continue
        p = {
            'id': c['id'],
            'scene': c['scene'],
            'evidence': c['evidence'],
            'channel': c['channel'],
            'bid_yuan': int(c['bid_yuan']),
            'post_day': day,
            'reference_yuan': _f(((observation.get('media') or {}).get(c['channel']) or {}).get('reference_yuan'), 0.0),
        }
        S['all_posts'].append(p)
        S['posts_by_key'][(day, c['id'], c['channel'])] = p

    if publish and S.get('first_post_day') is None:
        S['first_post_day'] = day
    S['last_day'] = day
    S['last_action'] = copy.deepcopy(action)
    return action

_orig_select_posts = _select_posts


def _select_posts(S, obs, day, model, assets, avail_budget, post_cap):
    if not assets or avail_budget <= 0 or post_cap <= 0:
        return []
    cap_left = min(avail_budget, post_cap)
    selected = []
    used_ids = set()

    # First ensure every delivered asset gets at least one notes/video post.
    # This both measures its quality and opens its 10-day search window.
    published = set()
    for p in (S.get('all_posts') or []):
        if p.get('channel') in ('notes', 'video'):
            published.add(p.get('id'))

    todo = [a for a in assets if a.get('id') not in published]
    todo.sort(key=lambda a: (-_base_quality(S, obs, day, model, a), a['id']))
    for a in todo:
        if cap_left <= 0:
            break
        cands = []
        for ch in ('notes', 'video'):
            c = _post_option(S, obs, day, model, a, ch, force_bid=False)
            if c is not None:
                cands.append(c)
        if not cands:
            continue
        cands.sort(key=lambda c: (-c['profit'], c['expected_cost'], c['channel']))
        c = cands[0]
        if c['reserve'] <= cap_left:
            selected.append(c)
            used_ids.add(a['id'])
            cap_left -= c['reserve']

    # Then search on any asset whose search window is open and has not been
    # tried before, as long as it is expected to be profitable.
    search_used = set()
    for p in (S.get('all_posts') or []):
        if p.get('channel') == 'search':
            search_used.add(p.get('id'))
    for a in assets:
        if cap_left <= 0:
            break
        if a.get('id') in used_ids or a.get('id') in search_used:
            continue
        if not a.get('search_ready'):
            continue
        c = _post_option(S, obs, day, model, a, 'search', force_bid=True)
        if c is None or c['expected_attr'] <= 0:
            continue
        if c['roi'] < 0.95:
            continue
        if c['reserve'] <= cap_left:
            selected.append(c)
            used_ids.add(a.get('id'))
            cap_left -= c['reserve']

    # Remaining capacity goes to the normal ROI-greedy optimizer.
    rest_assets = [a for a in assets if a.get('id') not in used_ids]
    if rest_assets and cap_left > 0 and post_cap > 0:
        extra = _orig_select_posts(S, obs, day, model, rest_assets, cap_left, post_cap)
        selected.extend(extra)
    return selected
