import math

SEGMENTS = ('fast', 'dining', 'franchise')
ROLES = ('store', 'hq', 'finance')
EVIDENCES = ('case', 'demo', 'worksheet')
CHANNELS = ('trade', 'clinic', 'partner')

BASE_FEE = {'trade': 7800, 'clinic': 11500, 'partner': 9800}
SEG_REV = {'fast': 22000, 'dining': 34000, 'franchise': 48500}
SEG_COST = {'fast': 8500, 'dining': 12800, 'franchise': 17300}
SEG_STORES = {'fast': 6, 'dining': 8, 'franchise': 10}
SEG_ACCOUNT_VALUE = {'fast': 4200, 'dining': 6000, 'franchise': 8500}

ROLE_FIT = {
    'fast': {'store': 1.10, 'hq': 0.96, 'finance': 0.88},
    'dining': {'store': 0.98, 'hq': 1.10, 'finance': 0.98},
    'franchise': {'store': 0.90, 'hq': 1.14, 'finance': 1.08},
}
EVIDENCE_FIT = {
    'fast': {
        'store': {'case': 0.90, 'demo': 1.00, 'worksheet': 0.64},
        'hq': {'case': 1.00, 'demo': 0.88, 'worksheet': 0.82},
        'finance': {'case': 0.84, 'demo': 0.60, 'worksheet': 1.00},
    },
    'dining': {
        'store': {'case': 0.92, 'demo': 1.00, 'worksheet': 0.70},
        'hq': {'case': 1.00, 'demo': 0.84, 'worksheet': 0.92},
        'finance': {'case': 0.86, 'demo': 0.60, 'worksheet': 1.00},
    },
    'franchise': {
        'store': {'case': 1.00, 'demo': 0.90, 'worksheet': 0.82},
        'hq': {'case': 1.00, 'demo': 0.78, 'worksheet': 0.94},
        'finance': {'case': 0.90, 'demo': 0.58, 'worksheet': 1.00},
    },
}

ROLE_NEED_WEIGHT = {
    'fast': {'store': 1.00, 'hq': 0.85, 'finance': 0.78},
    'dining': {'store': 0.84, 'hq': 1.00, 'finance': 0.94},
    'franchise': {'store': 0.70, 'hq': 1.00, 'finance': 1.00},
}

POS_SOURCE = (
    'campaign', 'content', 'trade', 'clinic', 'partner', 'media', 'event',
    'seminar', 'webinar', 'form', 'signup', 'registration', 'paid', 'marketing',
    '广告', '活动', '专题', '表单', '报名', '诊所', '伙伴', '媒体', '推广', '营销',
)
NEG_SOURCE = (
    'inbound', 'organic', 'natural', 'referral', 'existing', 'walkin', 'walk_in',
    'store', 'baseline', 'legacy', '官网', '自然', '入站', '转介绍', '老客', '原有',
    '到店', '自然流量',
)

_STATE = None


def as_int(v, default=0):
    try:
        if v is None:
            return default
        return int(v)
    except Exception:
        return default


def as_float(v, default=0.0):
    try:
        if v is None:
            return default
        return float(v)
    except Exception:
        return default


def clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def lower(v):
    try:
        return str(v).lower()
    except Exception:
        return ''


def ratio(obs, pred, prior):
    return clamp((obs + prior) / (pred + prior), 0.45, 2.20)


def new_state():
    return {
        'last_week': 0,
        'round': None,
        'initial_budget': None,
        'campaigns_run': 0,
        'campaign_spent_actual': 0,
        'pending_campaign': None,
        'last_report_new_accounts': 0,
        'seen_ids': set(),
        'inc_by_id': {},
        'signed_ids': set(),
        'closed_ids': set(),
        'global_obs': 0.0,
        'global_pred': 0.0,
        'chan_obs': {c: 0.0 for c in CHANNELS},
        'chan_pred': {c: 0.0 for c in CHANNELS},
        'seg_obs': {s: 0.0 for s in SEGMENTS},
        'seg_pred': {s: 0.0 for s in SEGMENTS},
        'role_obs': {r: 0.0 for r in ROLES},
        'role_pred': {r: 0.0 for r in ROLES},
        'ev_obs': {e: 0.0 for e in EVIDENCES},
        'ev_pred': {e: 0.0 for e in EVIDENCES},
        'combo_count': {},
        'boost_wins': {c: [] for c in CHANNELS},
        'boost_losses': {c: [] for c in CHANNELS},
    }


def ensure_state(obs):
    global _STATE
    week = max(1, as_int(obs.get('week'), 1))
    rnd = obs.get('round')
    if _STATE is None:
        _STATE = new_state()
    elif week <= 1 or week < as_int(_STATE.get('last_week'), 0):
        _STATE = new_state()
    st = _STATE
    st['last_week'] = week
    if rnd is not None:
        st['round'] = rnd
    if st.get('initial_budget') is None:
        st['initial_budget'] = max(0, as_int(obs.get('remaining_yuan'), 260000))
    return st


def update_campaign_stats(obs, st):
    reports = obs.get('reports') or []
    if not isinstance(reports, list):
        reports = []
    last_actual = 0
    pending = st.get('pending_campaign')
    for rep in reports:
        if not isinstance(rep, dict):
            continue
        s = rep.get('segment')
        r = rep.get('role')
        e = rep.get('evidence')
        c = rep.get('channel')
        if s not in SEGMENTS or r not in ROLES or e not in EVIDENCES or c not in CHANNELS:
            continue
        actual = max(0, as_int(rep.get('new_crm_accounts'), 0))
        pred = 2.0
        if isinstance(pending, dict) and pending.get('key') == (s, r, e, c):
            pred = max(0.10, as_float(pending.get('pred'), 2.0))
        st['global_obs'] += actual
        st['global_pred'] += pred
        st['chan_obs'][c] += actual
        st['chan_pred'][c] += pred
        st['seg_obs'][s] += actual
        st['seg_pred'][s] += pred
        st['role_obs'][r] += actual
        st['role_pred'][r] += pred
        st['ev_obs'][e] += actual
        st['ev_pred'][e] += pred
        key = (s, r, e, c)
        st['combo_count'][key] = as_int(st['combo_count'].get(key), 0) + 1
        paid = max(0, as_int(rep.get('paid_yuan'), 0))
        st['campaign_spent_actual'] = as_int(st.get('campaign_spent_actual'), 0) + paid
        bid = max(0, as_int(rep.get('bid_yuan'), 0))
        if bid > 0:
            base = BASE_FEE[c]
            if bool(rep.get('won_boost', False)):
                extra = max(0, paid - base)
                st['boost_wins'][c].append(extra)
                if len(st['boost_wins'][c]) > 8:
                    del st['boost_wins'][c][0:len(st['boost_wins'][c]) - 8]
            else:
                st['boost_losses'][c].append(bid)
                if len(st['boost_losses'][c]) > 8:
                    del st['boost_losses'][c][0:len(st['boost_losses'][c]) - 8]
        last_actual += actual
    st['last_report_new_accounts'] = last_actual
    st['pending_campaign'] = None


def update_deliveries(obs, st):
    for d in (obs.get('deliveries') or []):
        if not isinstance(d, dict):
            continue
        cid = d.get('id')
        if cid is None:
            continue
        cid = str(cid)
        status = d.get('status')
        if status == 'signed':
            st['signed_ids'].add(cid)
        elif status in ('accepted', 'terminated', 'lost'):
            st['closed_ids'].add(cid)


def source_weight(src):
    txt = lower(src)
    if not txt:
        return None
    for x in NEG_SOURCE:
        if x in txt:
            return 0.0
    for x in POS_SOURCE:
        if x in txt:
            return 1.0
    return None


def classify_leads(obs, st, week):
    leads = obs.get('leads') or {}
    if not isinstance(leads, dict):
        return
    known = st['seen_ids']
    inc_map = st['inc_by_id']
    report_actual = as_int(st.get('last_report_new_accounts'), 0)
    new_ids = []
    for lid, lead in leads.items():
        if not isinstance(lead, dict):
            continue
        lid = str(lid)
        sw = source_weight(lead.get('source'))
        if lid in known:
            if lid not in inc_map:
                inc_map[lid] = 0.0
            continue
        new_ids.append((lid, lead, sw))
    if not new_ids:
        return
    if week <= 1:
        for lid, lead, sw in new_ids:
            known.add(lid)
            inc_map[lid] = 0.30
        return
    clear_pos = []
    ambiguous = []
    for lid, lead, sw in new_ids:
        known.add(lid)
        if sw is None:
            ambiguous.append((lid, lead))
        elif sw >= 1.0:
            clear_pos.append(lid)
            inc_map[lid] = 1.0
        else:
            inc_map[lid] = 0.30
    rem = max(0, report_actual - len(clear_pos))
    # Ambiguous new leads appearing in a campaign-report week are treated as incremental; otherwise baseline.
    for lid, lead in ambiguous:
        if report_actual > 0 and rem > 0:
            inc_map[lid] = 1.0
            rem -= 1
        elif report_actual > 0 and ambiguous:
            inc_map[lid] = 0.30
        else:
            inc_map[lid] = 0.30


def integration_cost(lead):
    diag = lead.get('diagnostic')
    val = diag.get('integration') if isinstance(diag, dict) else None
    txt = lower(val)
    if txt:
        if any(x in txt for x in ('high', 'complex', 'heavy', 'hard', '多', '复杂', '高')):
            return 5300.0
        if any(x in txt for x in ('medium', 'moderate', 'standard', 'mid', '中')):
            return 2650.0
        if any(x in txt for x in ('low', 'simple', 'light', 'basic', 'none', '低', '简单')):
            return 0.0
        try:
            n = float(txt)
            if n <= 1:
                return 0.0
            if n <= 2:
                return 2650.0
            return 5300.0
        except Exception:
            pass
    return 2650.0


def engagement_score(lead):
    raw = as_float(lead.get('engagement'), 0.0)
    if raw <= 1.0:
        v = raw
    elif raw <= 5.0:
        v = raw / 5.0
    elif raw <= 10.0:
        v = raw / 10.0
    elif raw <= 20.0:
        v = raw / 20.0
    else:
        v = raw / 100.0
    return clamp(v, 0.0, 1.25)


def committee_info(lead):
    comm = lead.get('committee')
    if not isinstance(comm, dict):
        comm = {}
    seg = lead.get('segment')
    if seg not in ROLE_NEED_WEIGHT:
        seg = 'fast'
    weights = ROLE_NEED_WEIGHT[seg]
    total_w = 0.0
    score = 0.0
    support = 0
    concern = 0
    missing = []
    for r in ROLES:
        w = weights.get(r, 0.8)
        total_w += w
        if r not in comm or comm.get(r) in (None, ''):
            missing.append(r)
            continue
        st = lower(comm.get(r))
        if st == 'support':
            v = 1.0
            support += 1
        elif st == 'concern':
            v = -1.0
            concern += 1
        elif st == 'unconfirmed':
            v = 0.05
        else:
            v = 0.0
        score += w * v
    if total_w > 0:
        score /= total_w
    return clamp(score, -1.0, 1.0), support, concern, missing


def stage_score(lead):
    diag = lead.get('diagnostic')
    if not isinstance(diag, dict):
        return 0.45
    txt = lower(diag.get('stage'))
    if not txt:
        return 0.45
    if any(x in txt for x in ('decision', 'select', 'ready', 'procure', 'contract', 'negotiat', 'sign', 'closing', 'commit', 'purchase')):
        return 1.0
    if any(x in txt for x in ('eval', 'consider', 'compare', 'demo', 'pilot', 'workshop', 'proposal', 'trial', 'review', 'qualif')):
        return 0.75
    if any(x in txt for x in ('aware', 'interest', 'cold', 'initial', 'lead', 'contact', 'nurture', 'new', 'discover')):
        return 0.40
    try:
        n = float(txt)
        return clamp(n / 5.0, 0.2, 1.0)
    except Exception:
        return 0.55


def handoff_count(lead):
    hs = lead.get('internal_handoffs')
    if not isinstance(hs, list):
        return 0
    roles = set()
    for h in hs:
        if isinstance(h, dict):
            for k in ('sender', 'receiver'):
                v = lower(h.get(k))
                if v in ROLES:
                    roles.add(v)
    return len(roles)


def expected_gross_margin(lead):
    seg = lead.get('segment')
    if seg not in SEG_REV:
        seg = 'fast'
    stores = max(1, as_int(lead.get('stores'), SEG_STORES.get(seg, 6)))
    g = SEG_REV[seg] + 900.0 * stores - SEG_COST[seg] - integration_cost(lead)
    sw = lead.get('selection_week')
    rw = lead.get('reserved_start_week')
    if isinstance(sw, int) and isinstance(rw, int) and rw > sw:
        g -= 2700.0 * min(8, rw - sw)
    return max(3000.0, g)


def close_probability(lead, week, inc):
    if inc <= 0.0 or lead.get('pilot_result') == 'blocked':
        return 0.0
    eng = engagement_score(lead)
    comm, support, concern, missing = committee_info(lead)
    stage = stage_score(lead)
    hand = min(3, handoff_count(lead))
    p = 0.015 + 0.20 * min(1.0, eng) + 0.16 * comm + 0.10 * stage + 0.020 * hand
    if inc >= 0.75:
        p += 0.05
    if lead.get('workshop_verified'):
        p += 0.10
    if isinstance(lead.get('reserved_start_week'), int):
        p += 0.10
    pr = lead.get('pilot_result')
    if pr == 'passed':
        p += 0.15
    sw = lead.get('selection_week')
    if isinstance(sw, int) and sw <= week + 3:
        p += 0.03
    if lead.get('renewal_signal') == 'reported_offer':
        p += 0.03
    if len(missing) >= 2:
        p -= 0.02
    if concern >= 2:
        p -= 0.04
    return clamp(p, 0.02, 0.82)


def campaign_prediction(obs, st, s, r, e, c):
    market = (obs.get('market') or {}).get(s) or {}
    heat = clamp(as_float(market.get(r), 100.0) / 100.0, 0.45, 2.0)
    pulse = clamp(as_float((obs.get('pipeline_pulse') or {}).get(s), 100.0) / 100.0, 0.60, 1.60)
    media = (obs.get('media') or {}).get(c) or {}
    att = clamp(as_float(media.get('attention_index'), 100.0) / 100.0, 0.50, 1.90)
    if c == 'partner':
        cov = clamp(as_float((obs.get('partner_coverage') or {}).get(s), 100.0) / 100.0, 0.55, 1.50)
        att *= cov
    comp = (obs.get('competitor') or {}).get(s) or {}
    bundle = as_float(comp.get('bundle_index'), 100.0)
    copy = as_float(comp.get('copy_index'), 100.0)
    comp_f = 1.0 / (1.0 + max(0.0, copy - 100.0) / 210.0 + max(0.0, bundle - 100.0) / 360.0)
    comp_f = clamp(comp_f, 0.45, 1.08)
    cyc = obs.get('category_cycle')
    cyc_f = 1.0
    if isinstance(cyc, dict):
        cyc_f = clamp(as_float(cyc.get('index'), 100.0) / 100.0, 0.85, 1.18)
    base = 2.8 * (heat ** 0.80) * (pulse ** 0.25) * (att ** 0.55) * comp_f * cyc_f
    base *= ROLE_FIT.get(s, {}).get(r, 1.0)
    base *= EVIDENCE_FIT.get(s, {}).get(r, {}).get(e, 0.85)
    base *= ratio(st['global_obs'], st['global_pred'], 10.0)
    base *= ratio(st['chan_obs'][c], st['chan_pred'][c], 8.0) ** 0.65
    base *= ratio(st['seg_obs'][s], st['seg_pred'][s], 8.0) ** 0.45
    base *= ratio(st['role_obs'][r], st['role_pred'][r], 8.0) ** 0.40
    base *= ratio(st['ev_obs'][e], st['ev_pred'][e], 8.0) ** 0.40
    cnt = as_int(st['combo_count'].get((s, r, e, c)), 0)
    base /= (1.0 + 0.08 * cnt)
    return clamp(base, 0.08, 10.0)


def bid_plan(obs, st, c, base, pred, value_per_account, max_commit):
    media = (obs.get('media') or {}).get(c) or {}
    ref = max(0, as_int(media.get('reference_yuan'), 0))
    max_bid = min(5500, max(0, int(max_commit) - base))
    if ref <= 0 or max_bid < 200:
        return 0, 0.0
    wins = st['boost_wins'].get(c) or []
    losses = st['boost_losses'].get(c) or []
    if wins:
        vals = sorted(float(x) for x in wins)
        est = vals[len(vals) // 2]
    else:
        est = float(ref)
    if losses:
        est = max(est, max(float(x) for x in losses) + 350.0)
    target = int(max(ref * 1.05, est * 1.08, 250.0))
    if losses and len(losses) > len(wins):
        target = int(target * 1.10)
    bid = min(max_bid, max(200, target))
    if bid < max(200, int(ref * 0.80)):
        return 0, 0.0
    n = len(wins) + len(losses)
    hist = (len(wins) + 1.0) / (n + 2.0)
    if bid >= target and (wins or bid > ref):
        pwin = clamp(max(0.55, hist), 0.10, 0.85)
    else:
        pwin = clamp(min(0.45, hist), 0.08, 0.65)
    extra_est = pwin * min(float(bid), est if wins else float(ref))
    lift_accounts = pred * 0.18 * pwin
    marginal_value = lift_accounts * value_per_account
    if marginal_value > extra_est * 1.20 and bid >= 200:
        return int(bid), max(0.0, extra_est)
    return 0, 0.0


def segment_activity(obs, st):
    counts = {s: 0 for s in SEGMENTS}
    backlog = {s: 0 for s in SEGMENTS}
    leads = obs.get('leads') or {}
    if not isinstance(leads, dict):
        return counts, backlog
    inc_map = st['inc_by_id']
    for lid, lead in leads.items():
        if not isinstance(lead, dict):
            continue
        seg = lead.get('segment')
        if seg not in SEGMENTS:
            continue
        counts[seg] += 1
        inc = as_float(inc_map.get(str(lid)), 0.0)
        if inc >= 0.5 and not lead.get('workshop_verified') and lead.get('pilot_result') != 'blocked':
            backlog[seg] += 1
    return counts, backlog


def choose_campaign(obs, st, week, remaining):
    if week > 15:
        return None
    if as_int(st.get('campaigns_run'), 0) >= 14:
        return None
    initial = max(1, as_int(st.get('initial_budget'), 260000))
    spent = as_int(st.get('campaign_spent_actual'), 0)
    camp_cap = int(initial * 0.55)
    if spent >= camp_cap - 7000:
        return None
    counts, backlog = segment_activity(obs, st)
    backlog_total = sum(backlog.values())
    crun = as_int(st.get('campaigns_run'), 0)
    if crun >= 2:
        if week > 5 and backlog_total >= 32:
            return None
        if week > 9 and backlog_total >= 25:
            return None
    if week <= 10:
        floor = max(22000, int(initial * 0.22))
    elif week <= 13:
        floor = max(14000, int(initial * 0.12))
    else:
        floor = 8000
    max_commit_budget = min(remaining - floor, camp_cap - spent)
    if max_commit_budget < 7800:
        return None
    best = None
    for s in SEGMENTS:
        bs = backlog.get(s, 0)
        pen = 1.0 / (1.0 + max(0, bs - 6) * 0.028)
        if counts.get(s, 0) >= 27:
            continue
        value = SEG_ACCOUNT_VALUE.get(s, 5000)
        for r in ROLES:
            for e in EVIDENCES:
                for c in CHANNELS:
                    base = BASE_FEE[c]
                    if base > max_commit_budget:
                        continue
                    pred = campaign_prediction(obs, st, s, r, e, c) * pen
                    pred_eff = max(0.08, pred)
                    bid, exp_extra = bid_plan(obs, st, c, base, pred_eff, value, max_commit_budget)
                    commit = base + bid
                    if commit > max_commit_budget:
                        continue
                    net = pred_eff * value - base - exp_extra
                    key = (s, r, e, c)
                    if best is None or net > best['net']:
                        best = {
                            'segment': s, 'role': r, 'evidence': e, 'channel': c,
                            'bid': int(bid), 'commit': int(commit), 'pred': pred_eff,
                            'net': float(net), 'exp_extra': float(exp_extra),
                            'key': key, 'base': base,
                        }
    if best is None:
        return None
    if crun >= 2 and best['net'] <= 0.0:
        return None
    if week >= 13 and crun >= 2 and best['net'] < 900.0:
        return None
    if crun == 0 and week <= 3 and best['net'] < -5000.0:
        # One calibration campaign is still worth running unless it is catastrophically bad.
        return None
    return best


def valid_reserve_week(lead, obs, week):
    if not lead.get('workshop_verified'):
        return None, False
    touches = lead.get('touches') or {}
    if not isinstance(touches, dict):
        touches = {}
    if as_int(touches.get('reserve'), 0) > 0:
        return None, False
    if isinstance(lead.get('reserved_start_week'), int):
        return None, False
    units = lead.get('implementation_units')
    if not isinstance(units, int) or units <= 0:
        return None, False
    op = obs.get('implementation_open') or {}
    if not isinstance(op, dict):
        return None, False
    caps = {}
    for k, v in op.items():
        try:
            wk = int(k)
        except Exception:
            continue
        if wk < week + 1 or wk > week + 4:
            continue
        cap = max(0, as_int(v, 0))
        if cap >= units:
            caps[wk] = cap
    if not caps:
        return None, False
    sw = lead.get('selection_week')
    aligned = False
    candidates = []
    if isinstance(sw, int):
        if sw > week + 4 or sw < week - 2:
            return None, False
        lo = max(week + 1, sw)
        hi = min(week + 4, sw + 2)
        for wk in sorted(caps.keys()):
            if lo <= wk <= hi:
                candidates.append(wk)
        aligned = bool(candidates)
    else:
        pref = lower(lead.get('launch_preference'))
        passed = lead.get('pilot_result') == 'passed'
        if passed:
            candidates = sorted(caps.keys())
            aligned = True
        elif pref == 'tight':
            candidates = sorted(caps.keys())
            aligned = True
        elif pref == 'flexible':
            candidates = sorted(caps.keys(), reverse=True)
            aligned = False
        elif lead.get('renewal_signal') == 'reported_offer':
            candidates = sorted(caps.keys())[:2]
            aligned = False
        else:
            candidates = sorted(caps.keys())
            aligned = False
    for wk in candidates:
        if wk in caps:
            return wk, bool(aligned)
    return None, False


def best_brief(lead):
    touches = lead.get('touches') or {}
    if not isinstance(touches, dict):
        touches = {}
    best_role = None
    best_need = 0.0
    for r in ROLES:
        if as_int(touches.get('brief_' + r), 0) > 0:
            continue
        comm = lead.get('committee')
        if not isinstance(comm, dict):
            comm = {}
        st = lower(comm.get(r))
        if st == 'support':
            need = 0.10
        elif st == 'concern':
            need = 1.00
        elif st == 'unconfirmed':
            need = 0.65
        else:
            need = 0.80
        seg = lead.get('segment')
        if seg not in ROLE_NEED_WEIGHT:
            seg = 'fast'
        need *= ROLE_NEED_WEIGHT[seg].get(r, 0.8)
        if lead.get('migration_request') == 'documents' and r == 'finance':
            need += 0.35
        hs = lead.get('internal_handoffs')
        if isinstance(hs, list):
            for h in hs:
                if isinstance(h, dict) and lower(h.get('receiver')) == r:
                    need += 0.15
                    break
        if need > best_need:
            best_need = need
            best_role = r
    if best_role is None or best_need < 0.55:
        return None, 0.0
    e = 'worksheet' if best_role == 'finance' else ('demo' if best_role == 'store' else 'case')
    if lead.get('segment') == 'dining' and best_role == 'hq':
        e = 'case'
    return best_role, best_need


def build_candidates(obs, st, week):
    leads = obs.get('leads') or {}
    if not isinstance(leads, dict):
        return []
    cands = []
    inc_map = st['inc_by_id']
    signed = st['signed_ids']
    closed = st['closed_ids']
    for lid, lead in leads.items():
        if not isinstance(lead, dict):
            continue
        lid = str(lid)
        if lid in signed or lid in closed:
            continue
        inc = as_float(inc_map.get(lid), 0.0)
        if inc < 0.25:
            continue
        if lead.get('pilot_result') == 'blocked':
            continue
        g = expected_gross_margin(lead)
        p = close_probability(lead, week, inc)
        if p <= 0.0:
            continue
        touches = lead.get('touches') or {}
        if not isinstance(touches, dict):
            touches = {}
        diag = lead.get('diagnostic')
        has_diag = isinstance(diag, dict)
        eng = engagement_score(lead)
        comm, support, concern, missing = committee_info(lead)
        ppu = as_int(lead.get('pilot_pending_until'), 0)
        pilot_touches = as_int(touches.get('pilot'), 0)
        pilot_pending = (lead.get('pilot_result') is None and pilot_touches > 0 and ppu >= week)

        # Action values use only the expected probability lift caused by the action.
        def action_net(p_after, cost, base_value):
            return (clamp(p_after, 0.02, 0.92) - p) * base_value - cost

        # While a pilot is pending, only a reservation may be submitted for that account.
        if pilot_pending:
            swk, aligned = valid_reserve_week(lead, obs, week)
            if swk is not None:
                units = max(1, as_int(lead.get('implementation_units'), 1))
                lift = 0.16 if aligned else 0.05
                net = action_net(p + lift, 3800.0, g * inc) + (1200.0 if aligned else 0.0)
                if net > 0:
                    cap = as_int((obs.get('implementation_open') or {}).get(str(swk)), 0)
                    cands.append({
                        'id': lid, 'action': 'reserve', 'cost': 3800, 'hours': 1,
                        'next_hours': 0, 'start_week': int(swk), '_units': units,
                        '_cap_units': cap, 'net': net, 'priority': net / 1.0,
                    })
            continue

        # Reservation is time-sensitive and directly affects implementation conversion.
        swk, aligned = valid_reserve_week(lead, obs, week)
        if swk is not None:
            units = max(1, as_int(lead.get('implementation_units'), 1))
            lift = 0.18 if aligned else 0.05
            net = action_net(p + lift, 3800.0, g * inc) + (1400.0 if aligned else 0.0)
            if net > 0 and (aligned or p >= 0.25):
                cap = as_int((obs.get('implementation_open') or {}).get(str(swk)), 0)
                cands.append({
                    'id': lid, 'action': 'reserve', 'cost': 3800, 'hours': 1,
                    'next_hours': 0, 'start_week': int(swk), '_units': units,
                    '_cap_units': cap, 'net': net, 'priority': net / 1.0,
                })

        # Triage buys timing/integration information that makes later qualification possible.
        if as_int(touches.get('triage'), 0) == 0 and not has_diag and week <= 16:
            net = action_net(p + 0.035, 1100.0, g * inc) + (350.0 if p >= 0.08 else 150.0)
            if net > 0 and p >= 0.05:
                cands.append({
                    'id': lid, 'action': 'triage', 'cost': 1100, 'hours': 1,
                    'next_hours': 0, 'net': net, 'priority': net / 1.0,
                })

        # Workshop qualifies the account and unlocks pilot and reservation.
        if (not lead.get('workshop_verified')) and as_int(touches.get('workshop'), 0) == 0 and week <= 16:
            ready_for_workshop = has_diag or (eng >= 0.65 and (support >= 1 or comm >= 0.20))
            if ready_for_workshop and p >= 0.08:
                lift = 0.22 if eng >= 0.65 else 0.14
                net = action_net(p + lift, 5200.0, g * inc) + 900.0
                if net > -500.0 and g * inc >= 6500.0:
                    cands.append({
                        'id': lid, 'action': 'workshop', 'cost': 5200, 'hours': 2,
                        'next_hours': 0, 'net': max(0.0, net), 'priority': max(0.0, net) / 2.0,
                    })

        # Briefs repair missing or concerned roles and improve multi-threading.
        if week <= 16 and (lead.get('workshop_verified') or has_diag or eng >= 0.55 or comm >= 0.15):
            role, need = best_brief(lead)
            if role is not None:
                lift = 0.030 * need
                net = action_net(p + lift, 2800.0, g * inc) + (500.0 if concern >= 1 else 150.0)
                if net > 0 and need >= 0.65:
                    e = 'worksheet' if role == 'finance' else ('demo' if role == 'store' else 'case')
                    cands.append({
                        'id': lid, 'action': 'brief', 'cost': 2800, 'hours': 1,
                        'next_hours': 0, 'role': role, 'evidence': e,
                        'net': net, 'priority': net / 1.0,
                    })

        # Pilot is expensive; reserve it for explicit store-trial requests or very strong high-value accounts.
        if (lead.get('workshop_verified') and as_int(touches.get('pilot'), 0) == 0
                and lead.get('pilot_result') is None and week <= 12):
            store_trial = lead.get('migration_request') == 'store_trial'
            large_strong = (g >= 36000.0 and p >= 0.30 and lead.get('renewal_signal') == 'reported_offer')
            if store_trial or large_strong:
                lift = 0.24 if store_trial else 0.16
                net = action_net(p + lift, 13500.0, g * inc) + (1200.0 if store_trial else 0.0)
                if net > 0 and (store_trial or p >= 0.30):
                    cands.append({
                        'id': lid, 'action': 'pilot', 'cost': 13500, 'hours': 3,
                        'next_hours': 2, 'net': net,
                        'priority': net / (3.0 + 0.6 * 2.0),
                    })

    # Remove dominated same-account actions by keeping the best priority per account where prereqs overlap.
    by_id = {}
    for c in cands:
        lid = c['id']
        prev = by_id.get(lid)
        if prev is None or c.get('priority', 0.0) > prev.get('priority', 0.0):
            by_id[lid] = c
    out = list(by_id.values())
    out.sort(key=lambda x: (-x.get('priority', 0.0), x.get('cost', 0)))
    return out


def greedy_select(cands, budget, avail_hours, next_avail):
    used_accounts = set()
    used_units = {}
    sel = []
    spent = 0
    score = 0.0
    hours_left = max(0, as_int(avail_hours, 0))
    next_left = max(0, as_int(next_avail, 0))
    for c in cands:
        lid = c.get('id')
        if lid in used_accounts:
            continue
        cost = max(0, as_int(c.get('cost'), 0))
        h = max(0, as_int(c.get('hours'), 0))
        nh = max(0, as_int(c.get('next_hours'), 0))
        if cost > budget - spent or h > hours_left or nh > next_left:
            continue
        if c.get('action') == 'reserve':
            swk = c.get('start_week')
            units = max(1, as_int(c.get('_units'), 1))
            cap = as_int(c.get('_cap_units'), 0)
            already = as_int(used_units.get(swk), 0)
            if cap <= 0 or already + units > cap:
                continue
            used_units[swk] = already + units
        used_accounts.add(lid)
        sel.append(c)
        spent += cost
        score += as_float(c.get('net'), 0.0)
        hours_left -= h
        next_left -= nh
    return sel, spent, score, hours_left, next_left


def decide(observation):
    obs = observation if isinstance(observation, dict) else {}
    week = max(1, as_int(obs.get('week'), 1))
    st = ensure_state(obs)
    update_campaign_stats(obs, st)
    update_deliveries(obs, st)
    classify_leads(obs, st, week)

    remaining = max(0, as_int(obs.get('remaining_yuan'), 0))
    avail_hours = max(0, as_int(obs.get('available_sales_hours'), 0))
    next_hours = max(0, as_int(obs.get('next_week_sales_hours'), 0))

    cands = build_candidates(obs, st, week)
    sel_no, spent_no, score_no, _, _ = greedy_select(cands, remaining, avail_hours, next_hours)

    camp = choose_campaign(obs, st, week, remaining)
    selected = sel_no
    selected_camp = None
    if camp is not None:
        commit = as_int(camp.get('commit'), 0)
        if commit > 0 and commit <= remaining:
            sel_yes, spent_yes, score_yes, _, _ = greedy_select(
                cands, remaining - commit, avail_hours, next_hours
            )
            total_no = score_no
            total_yes = as_float(camp.get('net'), 0.0) + score_yes
            crun = as_int(st.get('campaigns_run'), 0)
            choose = total_yes > total_no + 100.0
            if crun == 0 and week <= 3:
                choose = True
            if choose:
                selected_camp = camp
                selected = sel_yes

    action = {}
    if selected_camp is not None:
        action['campaign'] = {
            'segment': selected_camp['segment'],
            'role': selected_camp['role'],
            'evidence': selected_camp['evidence'],
            'channel': selected_camp['channel'],
            'bid_yuan': int(selected_camp['bid']),
        }
        st['campaigns_run'] = as_int(st.get('campaigns_run'), 0) + 1
        st['pending_campaign'] = {
            'week': week,
            'key': selected_camp['key'],
            'pred': max(0.10, as_float(selected_camp.get('pred'), 2.0)),
        }
    else:
        st['pending_campaign'] = None

    nurture = []
    for c in selected:
        act = c.get('action')
        item = {'id': str(c.get('id')), 'action': act}
        if act == 'brief':
            item['role'] = c.get('role')
            item['evidence'] = c.get('evidence')
        elif act == 'reserve':
            item['start_week'] = int(c.get('start_week'))
        nurture.append(item)
    if nurture:
        action['nurture'] = nurture
    return action
