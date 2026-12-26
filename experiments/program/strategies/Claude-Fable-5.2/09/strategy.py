import json

SEGMENTS = ('fast', 'dining', 'franchise')
ROLES = ('store', 'hq', 'finance')
EVIDENCE = ('case', 'demo', 'worksheet')
CHANNELS = ('trade', 'clinic', 'partner')

BASE_FEE = {'trade': 7800, 'clinic': 11500, 'partner': 9800}
BASE_PRICE = {'fast': 22000, 'dining': 34000, 'franchise': 48500}
BASE_DELIVERY = {'fast': 8500, 'dining': 12800, 'franchise': 17300}
SEG_AVG_MARGIN = {'fast': 14000, 'dining': 22000, 'franchise': 32000}
STORE_FEE = 900
ACCESS_MAX = 5300

TRIAGE_COST = 1100
WORKSHOP_COST = 5200
PILOT_COST = 13500
BRIEF_COST = 2800
RESERVE_COST = 3800

ROLE_IMPORTANCE = {'store': 0.98, 'hq': 1.08, 'finance': 1.05}
ROLE_EVIDENCE = {
    'store': {'case': 1.04, 'demo': 1.16, 'worksheet': 0.90},
    'hq': {'case': 1.12, 'demo': 1.05, 'worksheet': 1.00},
    'finance': {'case': 0.94, 'demo': 0.86, 'worksheet': 1.18},
}

_STATE = None


def _i(x, default=0):
    try:
        if x is None:
            return default
        if isinstance(x, bool):
            return int(x)
        return int(x)
    except Exception:
        return default


def _clamp(v, lo, hi):
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def _new_state():
    return {
        'round': None,
        'week': 0,
        'closed': set(),
        'lost_week': {},
        'seen_ids': {},
        'seen_reports': set(),
        'yield': {},
        'bid': {},
        'report_history': [],
        'campaigns_by_seg': {'fast': 0, 'dining': 0, 'franchise': 0},
        'our_touches': {},
    }


def _reset_state(obs):
    global _STATE
    _STATE = _new_state()
    _STATE['round'] = obs.get('round')


def _ensure_state(obs):
    global _STATE
    week = _i(obs.get('week'), 1)
    rnd = obs.get('round')
    if _STATE is None:
        _reset_state(obs)
    elif week == 1 and _STATE.get('week', 0) > 1:
        _reset_state(obs)
    elif rnd is not None and _STATE.get('round') is not None and rnd != _STATE['round']:
        _reset_state(obs)


def _record_yield(key, value):
    if key is None:
        return
    _STATE['yield'].setdefault(key, []).append(float(value))


def _update_state(obs):
    _ensure_state(obs)
    week = _i(obs.get('week'), 1)
    _STATE['week'] = max(_STATE.get('week', 0), week)

    for d in obs.get('deliveries') or []:
        if not isinstance(d, dict):
            continue
        lid = d.get('id')
        if lid is None:
            continue
        lid = str(lid)
        st = d.get('status')
        if st in ('signed', 'accepted', 'terminated'):
            _STATE['closed'].add(lid)
            _STATE['lost_week'].pop(lid, None)
        elif st == 'lost':
            if lid not in _STATE['closed']:
                _STATE['lost_week'][lid] = max(_STATE['lost_week'].get(lid, -99), week)

    leads_in = obs.get('leads') or {}
    if isinstance(leads_in, dict):
        for lid, l in leads_in.items():
            if not isinstance(l, dict):
                continue
            lid = str(lid)
            seg = l.get('segment')
            if seg in SEGMENTS:
                _STATE['seen_ids'][lid] = seg

    for r in obs.get('reports') or []:
        if not isinstance(r, dict):
            continue
        rw = _i(r.get('week'), week - 1)
        seg = r.get('segment')
        role = r.get('role')
        ev = r.get('evidence')
        ch = r.get('channel')
        bid = _i(r.get('bid_yuan'), 0)
        key = (rw, seg, role, ev, ch, bid)
        if key in _STATE['seen_reports']:
            continue
        _STATE['seen_reports'].add(key)
        _STATE['report_history'].append(dict(r))

        if seg in _STATE['campaigns_by_seg']:
            _STATE['campaigns_by_seg'][seg] += 1

        new_accounts = _i(r.get('new_crm_accounts'), 0)
        forms = max(0, min(_i(r.get('form_fills'), 0), 50))
        metric = float(new_accounts) + 0.08 * float(forms)
        _record_yield(('seg', seg), metric)
        _record_yield(('role', role), metric)
        _record_yield(('ev', ev), metric)
        _record_yield(('ch', ch), metric)
        _record_yield(('combo', seg, role, ev, ch), metric)

        if ch in BASE_FEE:
            cost_metric = metric * 9000.0 / float(BASE_FEE[ch])
            _record_yield(('ch_cost', ch), cost_metric)
            _record_yield(('combo_cost', seg, role, ev, ch), cost_metric)
            old = _STATE['bid'].get(ch)
            if old is None or rw >= old.get('week', -1):
                _STATE['bid'][ch] = {
                    'week': rw,
                    'bid': bid,
                    'won': bool(r.get('won_boost')),
                    'paid': _i(r.get('paid_yuan'), 0),
                }


def _hist_factor(key, blend=0.30):
    vals = _STATE['yield'].get(key) if _STATE else None
    if not vals:
        return 1.0
    n = len(vals)
    avg = (sum(vals) + 2.0 * 1.5) / (n + 2.0)
    raw = avg / 1.5
    f = 1.0 + blend * (raw - 1.0)
    return _clamp(f, 0.82, 1.24)


def _integration_factor(l):
    diag = l.get('diagnostic') or {}
    if not isinstance(diag, dict):
        return 0.70
    x = diag.get('integration')
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        if x >= 2:
            return 0.95
        if x >= 1:
            return 0.70
        return 0.45
    s = str(x).lower()
    if any(t in s for t in ('high', 'complex', 'heavy', 'difficult', 'deep', 'custom', '复杂', '高', '深度', '定制', '多系统')):
        return 0.95
    if any(t in s for t in ('medium', 'moderate', 'mid', 'normal', 'standard', 'api', 'erp', '中', '一般', '标准', '接口')):
        return 0.70
    if any(t in s for t in ('low', 'simple', 'light', 'easy', 'none', 'no', '简单', '低', '无')):
        return 0.45
    return 0.70


def _stage_factor(l):
    diag = l.get('diagnostic') or {}
    if not isinstance(diag, dict):
        return 1.0
    x = diag.get('stage')
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        if x >= 3:
            return 1.12
        if x <= 1:
            return 0.90
        return 1.0
    s = str(x).lower()
    if any(t in s for t in ('lost', 'closed', 'failed', 'dormant', 'stalled', 'dead', 'inactive', 'no need', '流失', '关闭', '失败', '沉睡', '停滞', '搁置', '无需求')):
        return 0.35
    if any(t in s for t in ('ready', 'decision', 'select', 'shortlist', 'proposal', 'negotiat',
                            'commit', 'hot', 'won', 'intent', 'purchase', 'rfp', 'tender',
                            'contract', 'sign', '选型', '决策', '立项', '签约', '热', '采购', '招标', '合同')):
        return 1.15
    if any(t in s for t in ('evaluat', 'consider', 'interest', 'warm', 'workshop', 'trial',
                            'proposal', '方案', '评估', '考虑', '意向', '试点', '温')):
        return 1.06
    if any(t in s for t in ('cold', 'early', 'explor', 'lead', 'new', 'nurture',
                            'aware', 'discover', '冷', '早期', '探索', '新', '认知', '了解')):
        return 0.90
    return 1.0


def _source_factor(l):
    src = str(l.get('source') or '').lower()
    fw = _i(l.get('first_week'), 99)
    if not src:
        if fw <= 1:
            return 0.80
        return 1.0
    if any(t in src for t in ('organic', 'inbound', 'natural', 'baseline', 'existing', 'walk',
                              'referral', '自', '原有', '自然', '入站', '转介')):
        return 0.80
    if any(t in src for t in ('campaign', 'trade', 'clinic', 'partner', 'event', 'content',
                              '活动', '渠道', '专题', '诊所', '伙伴')):
        return 1.08
    return 1.0


def _actual_selection(l):
    v = l.get('selection_week')
    if isinstance(v, int) and not isinstance(v, bool):
        return v if v > 0 else None
    try:
        iv = int(v)
        return iv if iv > 0 else None
    except Exception:
        return None


def _estimated_selection(l, week):
    actual = _actual_selection(l)
    if actual is not None:
        return actual
    diag = l.get('diagnostic') or {}
    if isinstance(diag, dict):
        d = diag.get('decision_in_weeks')
        try:
            if d is not None and not isinstance(d, bool):
                di = int(d)
                if di >= 0 and di <= 30:
                    return week + di
        except Exception:
            pass
    return None


def _committee_values(l):
    c = l.get('committee') or {}
    if not isinstance(c, dict):
        return 0, 0, 0, 3
    support = concern = unconf = 0
    for r in ROLES:
        v = c.get(r)
        if v == 'support':
            support += 1
        elif v == 'concern':
            concern += 1
        elif v == 'unconfirmed':
            unconf += 1
    missing = max(0, 3 - support - concern - unconf)
    return support, concern, unconf, missing


def _margin(l):
    seg = l.get('segment')
    if seg not in BASE_PRICE:
        seg = 'fast'
    stores = max(1, _i(l.get('stores'), 1))
    price = BASE_PRICE[seg] + STORE_FEE * stores
    access = ACCESS_MAX * _integration_factor(l)
    return price - BASE_DELIVERY[seg] - access


def _lead_info(l, week, eng_avg=None, eng_scale=None, lid=None):
    seg = l.get('segment')
    if seg not in BASE_PRICE:
        seg = 'fast'
    margin = _margin(l)
    support, concern, unconf, missing = _committee_values(l)
    comm_f = 1.0 + 0.07 * support - 0.085 * concern - 0.025 * unconf - 0.025 * missing
    comm_f = _clamp(comm_f, 0.78, 1.22)

    decl = l.get('declared_role')
    c = l.get('committee') or {}
    if isinstance(c, dict):
        if c.get(decl) == 'support':
            comm_f *= 1.06
        elif c.get(decl) == 'concern':
            comm_f *= 1.04

    eng = _i(l.get('engagement'), 0)
    if eng_avg is None or not eng_scale:
        eng_f = 1.0
    else:
        eng_f = 1.0 + _clamp((eng - eng_avg) / max(eng_scale, 1.0), -0.20, 0.20)

    factor = comm_f * eng_f * _stage_factor(l) * _source_factor(l)

    actual = _actual_selection(l)
    est = _estimated_selection(l, week)
    sel = actual if actual is not None else est
    if sel is not None:
        if sel < week:
            factor *= 0.52
        elif sel == week:
            factor *= 1.20
        elif sel <= week + 2:
            factor *= 1.16
        elif sel <= week + 4:
            factor *= 1.10
        elif sel <= week + 8:
            factor *= 1.03

    pr = l.get('pilot_result')
    if pr == 'passed':
        factor *= 1.35
    elif pr == 'blocked':
        factor *= 0.35

    if l.get('workshop_verified'):
        factor *= 1.08

    rsw = l.get('reserved_start_week')
    if rsw is not None:
        if _i(rsw, -1) >= week:
            factor *= 1.25
        else:
            factor *= 0.72

    lost_w = None
    if _STATE is not None:
        lost_w = _STATE.get('lost_week', {}).get(str(lid), None)
    if lost_w is not None and 0 <= week - _i(lost_w, -99) <= 8:
        factor *= 0.25
    elif lost_w is not None:
        factor *= 0.72

    if l.get('renewal_signal') == 'reported_offer':
        factor *= 0.86

    mr = l.get('migration_request')
    if mr == 'store_trial':
        factor *= 1.05
    elif mr == 'documents':
        factor *= 1.02

    if l.get('launch_preference') == 'tight':
        factor *= 1.05

    recent = 0
    for h in l.get('internal_handoffs') or []:
        if not isinstance(h, dict):
            continue
        hw = _i(h.get('week'), -99)
        if 0 <= week - hw <= 3:
            rec = h.get('receiver')
            if rec in ROLES:
                recent += 1
    if recent:
        factor *= min(1.08, 1.0 + 0.025 * recent)

    factor = _clamp(factor, 0.25, 2.2)
    quality = margin * factor
    return {
        'seg': seg,
        'margin': margin,
        'quality': quality,
        'factor': factor,
        'actual_sel': actual,
        'est_sel': est,
        'eng': eng,
    }


def _touches(l):
    t = l.get('touches') or {}
    return t if isinstance(t, dict) else {}


def _has_touch(l, key):
    return _i(_touches(l).get(key), 0) > 0


def _pilot_pending(l, week):
    if l.get('pilot_result') in ('passed', 'blocked'):
        return False
    pp = l.get('pilot_pending_until')
    if pp is None:
        return False
    try:
        return int(pp) >= week
    except Exception:
        return False


def _open_capacity(obs, week):
    open_map = obs.get('implementation_open') or {}
    cap = {}
    if isinstance(open_map, dict):
        for k, v in open_map.items():
            try:
                sw = int(k)
            except Exception:
                continue
            if week + 1 <= sw <= week + 4:
                cap[sw] = max(0, _i(v, 0))
    return cap


def _capacity_left(cap, sw, units):
    return _i(cap.get(int(sw), 0), 0) >= max(1, units)


def _reserve_start_week(l, info, obs, week, cap):
    if not l.get('workshop_verified'):
        return None
    if l.get('reserved_start_week') is not None:
        return None
    if _has_touch(l, 'reserve'):
        return None

    iu = l.get('implementation_units')
    if iu is None:
        return None
    units = max(1, _i(iu, 1))
    valid = sorted([sw for sw, av in cap.items() if av >= units])
    if not valid:
        return None

    margin = info['margin']
    quality = info['quality']
    actual = info['actual_sel']

    if actual is not None:
        # A confirmed selection week must line up with the lock window:
        # selection week and the following two weeks.
        if actual < week or actual > week + 4:
            return None
        aligned = [sw for sw in valid if actual <= sw <= actual + 2]
        if not aligned:
            return None
        if margin < 15000 or quality < 16000:
            return None
        # Just-in-time reservation avoids paying 3,800 yuan for a lock that
        # expires if the customer's selection slips.  Reserve early only when
        # the aligned week is already almost full and the account is valuable.
        if actual <= week + 2:
            return min(aligned)
        tight = any(cap.get(sw, 0) <= units + 1 for sw in aligned)
        if tight and quality >= 22000:
            return min(aligned)
        return None

    pref = l.get('launch_preference')
    pr = l.get('pilot_result')
    est = info.get('est_sel')
    if pref == 'tight' and quality >= 17000:
        if est is not None and week + 1 <= est <= week + 4:
            near = [sw for sw in valid if abs(sw - est) <= 1]
            if near:
                return min(near, key=lambda x: abs(x - est))
        return min(valid)
    if pr == 'passed' and quality >= 18500:
        if est is not None and week + 1 <= est <= week + 4:
            near = [sw for sw in valid if abs(sw - est) <= 1]
            if near:
                return min(near, key=lambda x: abs(x - est))
        return min(valid)

    # If implementation capacity is genuinely scarce, high-value accounts can
    # justify locking a slot before the selection date is disclosed.  This is a
    # small option premium (3,800 yuan) against a large expected margin.
    total_cap = sum(cap.values())
    if quality >= 27000 and total_cap <= max(3, units * 3):
        return min(valid)
    return None


def _should_pilot(l, info, week):
    if not l.get('workshop_verified'):
        return False
    if _has_touch(l, 'pilot'):
        return False
    if l.get('pilot_result') is not None:
        return False
    if _pilot_pending(l, week):
        return False
    if week > 15:
        return False

    sel = info['actual_sel'] if info['actual_sel'] is not None else info['est_sel']
    if sel is not None and sel < week + 2:
        return False

    margin = info['margin']
    quality = info['quality']
    mr = l.get('migration_request')

    if mr == 'store_trial':
        # A requested store trial is likely to be part of the customer's
        # evaluation criteria.  Still avoid it when the deal is too small to
        # absorb the 13,500 yuan outlay.
        return margin >= 20500 and quality >= 15500

    # Otherwise a pilot is a de-risking move reserved for very large accounts
    # with enough time before the selection date.
    if margin < 31000 or quality < 24500:
        return False
    if sel is not None and sel < week + 3:
        return False
    if week > 13:
        return False

    diag = l.get('diagnostic') or {}
    integ = str(diag.get('integration', '')).lower() if isinstance(diag, dict) else ''
    complex_integration = any(t in integ for t in ('high', 'complex', 'heavy', '复杂', '高'))
    return complex_integration or l.get('renewal_signal') == 'reported_offer'


def _direct_workshop_ok(l, info, week):
    if _has_touch(l, 'workshop'):
        return False
    sel = info.get('actual_sel')
    if sel is not None and sel < week:
        return False
    # Skip the one-week triage step only when a confirmed selection date is
    # very close and the account is large enough to justify the upfront spend.
    if sel is not None and week <= sel <= week + 2 and info['margin'] >= 19000:
        return True
    if sel is not None and week <= sel <= week + 3 and info['margin'] >= 30000:
        return True
    return False


def _brief_choice(l, info, week):
    if week > 17:
        return None
    if _pilot_pending(l, week):
        return None
    quality = info['quality']
    margin = info['margin']
    if quality < 11500 and margin < 15000:
        return None
    if margin < 11000:
        return None

    c = l.get('committee') or {}
    if not isinstance(c, dict):
        c = {}
    t = _touches(l)
    decl = l.get('declared_role')
    mr = l.get('migration_request')
    actual = info['actual_sel']
    est = info['est_sel']
    sel = actual if actual is not None else est
    near = sel is not None and week <= sel <= week + 5

    recent_receivers = set()
    for h in l.get('internal_handoffs') or []:
        if isinstance(h, dict):
            hw = _i(h.get('week'), -99)
            if 0 <= week - hw <= 3:
                rec = h.get('receiver')
                if rec in ROLES:
                    recent_receivers.add(rec)

    best = None
    for role in ROLES:
        if _i(t.get('brief_' + role), 0) > 0:
            continue
        status = c.get(role)
        if status == 'support':
            continue
        role_score = ROLE_IMPORTANCE.get(role, 1.0)
        if status == 'concern':
            role_score *= 1.42
        elif status == 'unconfirmed':
            role_score *= 1.05
        else:
            role_score *= 0.98
        if role == decl:
            role_score *= 1.10
        if role in recent_receivers:
            role_score *= 1.12
        if mr == 'documents' and role == 'finance':
            role_score *= 1.32
        if mr == 'store_trial' and role in ('store', 'hq'):
            role_score *= 1.12
        if near:
            role_score *= 1.15
        if quality < 15000 and status != 'concern':
            role_score *= 0.78
        # Do not waste a brief on a role that already supports if another
        # role still has a concern.
        if status is None and quality < 12500:
            role_score *= 0.85
        if best is None or role_score > best[0]:
            ev = 'worksheet' if role == 'finance' else ('demo' if role == 'store' else 'case')
            best = (role_score, role, ev)
    if best is None:
        return None
    role_score, role, ev = best
    score = quality * (0.70 + 0.40 * min(role_score, 2.0))
    if near:
        score *= 1.10
    return {'id': None, 'action': 'brief', 'role': role, 'evidence': ev,
            'cost': BRIEF_COST, 'hours': 1, 'next_hours': 0, 'score': score}


def _choose_bid(ch, obs, remaining, base_fee, floor, week):
    media = obs.get('media') or {}
    m = media.get(ch) or {}
    ref = _i(m.get('reference_yuan'), 0)

    surplus = remaining - base_fee - floor
    if surplus <= 0:
        return 0

    st = _STATE['bid'].get(ch) if _STATE else None
    if st is None:
        # First attempt: reference price is the published market signal.  Add
        # a modest cushion rather than bidding far above it; the boost is a
        # small lift and the base content is delivered even if we lose.
        if ref > 0:
            b = ref + 500
        else:
            b = 1200
    elif st.get('won'):
        thr = max(0, _i(st.get('paid'), 0) - base_fee)
        if thr > 0:
            b = thr + 100
        elif ref > 0:
            b = ref + 300
        else:
            b = 900
    else:
        last = max(0, _i(st.get('bid'), 0))
        if last <= 0:
            b = (ref + 500) if ref > 0 else 1200
        else:
            # Lost the last auction: ratchet up but never chase absurdly.
            b = max(last + 500, int(last * 1.20))
            if ref > 0:
                b = max(b, ref + 500)

    if ref > 0:
        cap = int(ref * 1.5) + 800
    else:
        cap = 2500
    cap = _clamp(cap, 0, 10000)
    if remaining < 50000:
        cap = min(cap, 2500)
    elif remaining < 90000:
        cap = min(cap, 5000)
    b = _clamp(b, 0, cap)
    # Keep a small reserve so a bid cannot consume all remaining follow-up
    # budget in a single week.
    b = min(b, max(0, surplus - 500))
    if b < 300:
        return 0
    return int(b)

def _seg_hist_new(seg):
    vals = _STATE['yield'].get(('seg', seg)) if _STATE else None
    if not vals:
        return 1.8
    return max(0.3, min(4.5, (sum(vals) + 2.0 * 1.8) / (len(vals) + 2.0)))


def _policy_cap(remaining, week):
    weeks_left = max(1, 19 - week)
    return min(remaining, int(remaining * 1.35 / weeks_left))


def _campaign_score(seg, role, ev, ch, obs, week, seg_unseen, seg_active_value,
                    active_by_seg, lead_infos, cycle_index):
    market = obs.get('market') or {}
    seg_market = market.get(seg) or {}
    heat = _clamp(_i(seg_market.get(role), 100) / 100.0, 0.55, 1.80)

    pipeline = _clamp(_i((obs.get('pipeline_pulse') or {}).get(seg), 100) / 100.0, 0.50, 1.50)
    comp = (obs.get('competitor') or {}).get(seg) or {}
    bundle = _clamp(_i(comp.get('bundle_index'), 100) / 100.0, 0.50, 1.80)
    copy = _clamp(_i(comp.get('copy_index'), 100) / 100.0, 0.50, 1.80)
    comp_factor = 1.0 - 0.10 * (bundle - 1.0) - 0.06 * (copy - 1.0)
    comp_factor = _clamp(comp_factor, 0.66, 1.10)

    unseen = max(0, _i(seg_unseen.get(seg), 0))
    margin = SEG_AVG_MARGIN.get(seg, 14000)
    # A campaign cannot convert the whole unseen pool at once.  Cap the
    # per-campaign new-account potential and let segment saturation reduce it.
    per_campaign_new = min(4.0, max(0.0, unseen * 0.55))
    per_campaign_new *= 0.55 + 0.45 * min(1.0, unseen / 10.0)
    seg_hist = _seg_hist_new(seg)
    per_campaign_new *= _clamp(seg_hist / 1.8, 0.55, 1.35)
    sat = 1.0 / (1.0 + 0.26 * _STATE.get('campaigns_by_seg', {}).get(seg, 0))
    novel_value = per_campaign_new * margin * sat

    active = max(0.0, seg_active_value.get(seg, 0.0))
    # Warming existing accounts matters, but must not let an exhausted segment
    # dominate fresh acquisition forever.
    active_value = 0.16 * active
    base_value = novel_value + active_value
    if base_value <= 0:
        return None

    seg_factor = _clamp(0.76 + 0.24 * pipeline, 0.72, 1.18)
    if cycle_index is not None:
        cyc = _clamp(cycle_index / 100.0, 0.80, 1.20)
    else:
        cyc = 1.0
    seg_score = base_value * seg_factor * comp_factor * cyc

    active_ids = active_by_seg.get(seg) if isinstance(active_by_seg.get(seg), dict) else {}
    total_active_q = sum(max(0.0, lead_infos[lid]['quality']) for lid in active_ids) + 1.0

    # Role heat plus the visible committee gap.  If the segment's active pool is
    # still small, lean on published topic heat instead.
    gap_q = 0.0
    for lid in active_ids:
        l = active_ids[lid]
        c = l.get('committee') or {}
        st = c.get(role) if isinstance(c, dict) else None
        if st == 'support':
            continue
        w = 1.5 if st == 'concern' else (0.9 if st in (None, 'unconfirmed') else 0.6)
        gap_q += max(0.0, lead_infos[lid]['quality']) * w
    gap_ratio = gap_q / total_active_q
    active_share = active / (active + novel_value / max(margin, 1.0) * 14000.0 + 1.0)
    role_factor = (heat ** 0.90) * (1.0 + 0.18 * _clamp(gap_ratio, 0.0, 1.5) * active_share)

    ev_match = ROLE_EVIDENCE.get(role, {}).get(ev, 1.0)
    need_q = 0.0
    for lid in active_ids:
        l = active_ids[lid]
        c = l.get('committee') or {}
        if isinstance(c, dict) and c.get(role) == 'support':
            continue
        mr = l.get('migration_request')
        if (mr == 'store_trial' and ev in ('demo', 'case')) or (mr == 'documents' and ev == 'worksheet'):
            need_q += max(0.0, lead_infos[lid]['quality'])
    need_ratio = need_q / total_active_q
    ev_factor = ev_match * (1.0 + 0.08 * _clamp(need_ratio, 0.0, 1.0))

    cov = _clamp(_i((obs.get('partner_coverage') or {}).get(seg), 100) / 100.0, 0.0, 1.5)
    new_share = _clamp(novel_value / max(novel_value + active_value, 1.0), 0.0, 1.0)
    if ch == 'trade':
        ch_mult = 1.12 * new_share + 0.78 * (1.0 - new_share)
    elif ch == 'clinic':
        ch_mult = 0.82 * new_share + 1.18 * (1.0 - new_share)
    else:
        ch_mult = (0.84 + 0.30 * cov) * new_share + (0.80 + 0.24 * cov) * (1.0 - new_share)

    att = _clamp(_i(((obs.get('media') or {}).get(ch) or {}).get('attention_index'), 100) / 100.0, 0.50, 1.50)
    att_f = 0.78 + 0.22 * att
    fee_f = 9000.0 / float(BASE_FEE[ch])
    period_f = 1.0
    if ch == 'trade' and week <= 7:
        period_f += 0.10
    elif ch == 'clinic' and week >= 8:
        period_f += 0.07
    elif ch == 'partner' and cov >= 0.85:
        period_f += 0.06
    ch_factor = ch_mult * att_f * fee_f * period_f * _hist_factor(('ch', ch), 0.22)

    combo_factor = _hist_factor(('combo', seg, role, ev, ch), 0.28)
    ev_hist = _hist_factor(('ev', ev), 0.18)
    role_hist = _hist_factor(('role', role), 0.18)

    # Slight exploration bonus for combinations not yet tried in a segment.
    tried = set()
    for r in _STATE.get('report_history', []) if _STATE else []:
        if r.get('segment') == seg:
            tried.add((r.get('role'), r.get('evidence'), r.get('channel')))
    explore = 1.04 if (role, ev, ch) not in tried else 1.0

    total = seg_score * role_factor * ev_factor * ch_factor * combo_factor * ev_hist * role_hist * explore
    return total


def _choose_campaign(obs, week, remaining, lead_infos, active_by_seg,
                     seg_unseen, seg_active, min_keep):
    if week > 15 or remaining <= 0:
        return None, 0

    unseen_total = sum(max(0, _i(seg_unseen.get(s), 0)) for s in SEGMENTS)
    warm_total = sum(max(0.0, v.get('quality', 0.0)) for v in lead_infos.values())
    if unseen_total == 0 and warm_total < 12000:
        return None, 0

    # Late in the decision window a campaign only makes sense if there is
    # enough time for the newly identified accounts to be worked.
    week_factor = 1.0
    if week >= 15:
        week_factor = 0.88
    if week >= 16:
        week_factor = 0.74

    cycle_index = None
    cycle = obs.get('category_cycle')
    if isinstance(cycle, dict):
        ci = cycle.get('index')
        if ci is not None:
            cycle_index = _i(ci, 100)

    candidates = []
    for seg in SEGMENTS:
        for role in ROLES:
            for ev in EVIDENCE:
                for ch in CHANNELS:
                    sc = _campaign_score(
                        seg, role, ev, ch, obs, week, seg_unseen,
                        seg_active, active_by_seg, lead_infos, cycle_index)
                    if sc is not None:
                        candidates.append((sc * week_factor, seg, role, ev, ch))
    if not candidates:
        return None, 0
    candidates.sort(key=lambda x: x[0], reverse=True)

    # Keep enough uncommitted budget for the follow-ups we can actually use
    # this week plus a buffer for future follow-ups.
    future_buffer = 2500 * max(0, 18 - week)
    keep = max(0, min(remaining, _i(min_keep, 0) + future_buffer))

    for _, seg, role, ev, ch in candidates:
        fee = BASE_FEE[ch]
        if fee > remaining:
            continue
        # If even the base fee would violate the reserve, skip this channel.
        if fee > remaining - keep:
            continue
        floor = max(0, min(remaining - fee, keep))
        bid = _choose_bid(ch, obs, remaining, fee, floor, week)
        commit = fee + bid
        if commit > remaining - keep:
            bid = max(0, remaining - keep - fee)
            commit = fee + bid
        if fee > remaining - keep:
            continue
        # If the channel is expensive and the expected campaign score is only
        # average, prefer a cheaper channel (already in candidates list).
        return {
            'segment': seg,
            'role': role,
            'evidence': ev,
            'channel': ch,
            'bid_yuan': int(max(0, bid)),
        }, int(fee + max(0, bid))
    return None, 0


def _primary_candidate(l, lid, info, obs, week, cap):
    if l.get('pilot_result') == 'blocked':
        return None

    margin = info['margin']
    quality = info['quality']
    actual = info['actual_sel']

    if not l.get('workshop_verified'):
        # A workshop already in progress cannot be repeated.
        if _has_touch(l, 'workshop'):
            return None

        diag = l.get('diagnostic')
        triaged = _has_touch(l, 'triage')

        if diag is None:
            if triaged:
                # Triage was already run; if the diagnostic still did not
                # arrive, wait rather than repeating or spending on a workshop
                # without qualification data.
                return None

            if _direct_workshop_ok(l, info, week):
                score = quality * 1.10
                return {'id': lid, 'action': 'workshop', 'cost': WORKSHOP_COST,
                        'hours': 2, 'next_hours': 0, 'score': score}

            if margin < 9000 or quality < 8500 or week > 17:
                return None
            # If the notified selection week is already behind us, do not
            # pour more money into an obviously stale opportunity.
            if actual is not None and actual < week:
                return None
            score = quality * 0.86
            return {'id': lid, 'action': 'triage', 'cost': TRIAGE_COST,
                    'hours': 1, 'next_hours': 0, 'score': score}

        # Diagnostic exists (provided at source or from a prior triage).
        if margin < 11500 or quality < 10500:
            return None
        if actual is not None and actual < week - 1:
            return None
        near = actual is not None and actual <= week + 3
        score = quality * (1.30 if near else 1.10)
        return {'id': lid, 'action': 'workshop', 'cost': WORKSHOP_COST,
                'hours': 2, 'next_hours': 0, 'score': score}

    # Workshop has completed.  A blocked pilot means the technical fit is poor.
    if _pilot_pending(l, week):
        sw = _reserve_start_week(l, info, obs, week, cap)
        if sw is not None:
            score = quality * 1.90
            return {'id': lid, 'action': 'reserve', 'start_week': int(sw),
                    'cost': RESERVE_COST, 'hours': 1, 'next_hours': 0, 'score': score}
        return None

    if _should_pilot(l, info, week):
        sw = _reserve_start_week(l, info, obs, week, cap)
        if sw is not None and actual is not None and actual <= week + 2:
            score = quality * 1.90
            return {'id': lid, 'action': 'reserve', 'start_week': int(sw),
                    'cost': RESERVE_COST, 'hours': 1, 'next_hours': 0, 'score': score}
        score = quality * (1.36 if l.get('migration_request') == 'store_trial' else 0.86)
        return {'id': lid, 'action': 'pilot', 'cost': PILOT_COST,
                'hours': 3, 'next_hours': 2, 'score': score}

    sw = _reserve_start_week(l, info, obs, week, cap)
    if sw is not None:
        score = quality * 1.90
        return {'id': lid, 'action': 'reserve', 'start_week': int(sw),
                'cost': RESERVE_COST, 'hours': 1, 'next_hours': 0, 'score': score}
    return None


def _origin_classify(l, week, last_campaign):
    src = str(l.get('source') or '').lower()
    baseline_terms = (
        'organic', 'inbound', 'natural', 'baseline', 'existing', 'walk', 'old',
        'repeat', '自有', '原有', '自然', '入站', '老客', '存量', '门店自然'
    )
    if any(t in src for t in baseline_terms):
        return 'baseline'
    paid_terms = (
        'campaign', 'trade', 'clinic', 'partner', 'event', 'content', 'form',
        'booking', 'webinar', 'seminar', 'ad', 'ads', 'media', 'paid', 'search',
        'social', '活动', '渠道', '专题', '诊所', '伙伴', '表单', '预约', '广告',
        '内容', '投放', '留资'
    )
    if any(t in src for t in paid_terms):
        return 'paid'

    fw = _i(l.get('first_week'), week)
    if fw <= 1:
        return 'baseline'
    # A self-reported date plus a recent campaign in the same segment is the
    # best available attribution signal when source labels are opaque.
    reports = _STATE.get('report_history', []) if _STATE else []
    for r in reports:
        if not isinstance(r, dict):
            continue
        try:
            rw = _i(r.get('week'), -99)
        except Exception:
            continue
        if r.get('segment') == l.get('segment') and 0 <= fw - rw <= 3:
            return 'paid'
    if last_campaign is not None and last_campaign.get('segment') == l.get('segment'):
        lw = _i(last_campaign.get('week'), -99)
        if 0 <= fw - lw <= 3:
            return 'paid'
    return 'baseline'

def decide(observation):
    try:
        obs = observation if isinstance(observation, dict) else {}
        _update_state(obs)
        week = _i(obs.get('week'), 1)
        remaining = _i(obs.get('remaining_yuan'), 0)
        available_hours = _i(obs.get('available_sales_hours'), 0)
        next_hours = _i(obs.get('next_week_sales_hours'), 0)

        if _STATE is None:
            return {}
        _STATE.setdefault('origin', {})
        _STATE.setdefault('last_campaign', None)

        leads_in = obs.get('leads') or {}
        leads = {}
        if isinstance(leads_in, dict):
            for k, v in leads_in.items():
                if isinstance(v, dict):
                    lid0 = str(k)
                    lcopy = dict(v)
                    touched = dict(v.get('touches') or {})
                    own = _STATE.get('our_touches', {}).get(lid0, {})
                    for tk, tw in own.items():
                        if _i(touched.get(tk), 0) <= 0:
                            touched[tk] = _i(tw, 1)
                    lcopy['touches'] = touched
                    leads[lid0] = lcopy

        # Classify newly seen accounts as incremental (campaign-originated) or
        # baseline (natural/original business).  Existing classifications are
        # never overwritten.
        last_camp = _STATE.get('last_campaign')
        for lid, l in leads.items():
            if lid not in _STATE['origin']:
                _STATE['origin'][lid] = _origin_classify(l, week, last_camp)

        closed = _STATE['closed']
        active_ids = [lid for lid in leads if lid not in closed]

        engs = [_i(leads[lid].get('engagement'), 0) for lid in active_ids]
        eng_avg = None
        eng_scale = None
        if len(engs) >= 2:
            eng_avg = sum(engs) / float(len(engs))
            eng_scale = max(4.0, (max(engs) - min(engs)) / 2.0, abs(eng_avg) * 0.5)

        lead_infos = {}
        for lid in active_ids:
            l = leads[lid]
            info = _lead_info(l, week, eng_avg, eng_scale)
            origin = _STATE['origin'].get(lid, 'baseline')
            if origin == 'baseline':
                info['factor'] *= 0.85
                info['quality'] *= 0.85
            elif origin == 'paid':
                info['factor'] *= 1.03
                info['quality'] *= 1.03
            lead_infos[lid] = info

        active_by_seg = {s: {} for s in SEGMENTS}
        seg_seen = {s: 0 for s in SEGMENTS}
        seg_active = {s: 0.0 for s in SEGMENTS}

        for lid, seg0 in _STATE.get('seen_ids', {}).items():
            if seg0 in SEGMENTS:
                seg_seen[seg0] += 1
        for lid, l in leads.items():
            seg = l.get('segment')
            if seg in SEGMENTS and lid not in _STATE.get('seen_ids', {}):
                seg_seen[seg] += 1
            if lid in closed:
                continue
            if lid not in lead_infos:
                continue
            s = lead_infos[lid]['seg']
            active_by_seg[s][lid] = l
            seg_active[s] += max(0.0, lead_infos[lid]['quality'])

        seg_unseen = {s: max(0, 27 - seg_seen[s]) for s in SEGMENTS}

        cap = _open_capacity(obs, week)

        # Generate at most one candidate per active account.  If no primary
        # follow-up is useful, a role brief can still improve an account.
        candidates = []
        lost_map = _STATE.get('lost_week', {}) if _STATE else {}
        for lid in active_ids:
            l = leads[lid]
            info = lead_infos[lid]
            if info['margin'] <= 0:
                continue
            if l.get('pilot_result') == 'blocked':
                continue
            lw = lost_map.get(lid)
            if lw is not None and 0 <= week - _i(lw, -99) <= 4:
                continue
            prim = _primary_candidate(l, lid, info, obs, week, cap)
            if prim is not None:
                candidates.append(prim)
            # A role brief is a cheap one-hour filler.  Include it alongside
            # the primary path, but rank it below that path for the same
            # account so it only consumes otherwise unused capacity.
            if _has_touch(l, 'workshop') and not l.get('workshop_verified'):
                br = None
            else:
                br = _brief_choice(l, info, week)
            if br is not None:
                br['id'] = lid
                br['score'] = br.get('score', 0.0) * 0.82
                if prim is not None:
                    br['score'] = min(br['score'], prim.get('score', 0.0) * 0.90)
                candidates.append(br)

        candidates.sort(key=lambda c: (c.get('score', 0.0), -c.get('cost', 0)), reverse=True)

        # Estimate how much of this week's plan should be protected from the
        # campaign budget.
        planned_cost = 0
        planned_ids = set()
        tmp_hours = available_hours
        tmp_pilots_next = 0
        for c in candidates:
            lid = c.get('id')
            if lid in planned_ids:
                continue
            hrs = _i(c.get('hours'), 0)
            if hrs > tmp_hours:
                continue
            if c.get('action') == 'pilot':
                if tmp_pilots_next + 2 > next_hours:
                    continue
                tmp_pilots_next += 2
            planned_ids.add(lid)
            planned_cost += _i(c.get('cost'), 0)
            tmp_hours -= hrs
            if tmp_hours <= 0:
                break
        planned_keep = min(remaining, planned_cost)

        # Capacity-aware campaign gate: every new paid lead consumes at
        # least a workshop/reserve path; when the visible high-quality paid
        # pipeline already fills the remaining sales-hour capacity, more
        # campaigns only add cost.  Baseline leads do not count because the
        # incremental score is measured against a zero-marketing baseline.
        future_capacity = available_hours + 5 * max(0, 18 - week)
        paid_need = 0
        all_need = 0
        for lid in active_ids:
            info = lead_infos[lid]
            if info['quality'] < 11500 and info['margin'] < 14000:
                continue
            l = leads[lid]
            if not l.get('workshop_verified'):
                units = 2 + (0 if l.get('diagnostic') is not None else 1)
            else:
                units = 1
            all_need += units
            if info.get('origin') == 'paid':
                paid_need += units

        campaign = None
        campaign_commit = 0
        allow_campaign = True
        if paid_need >= future_capacity * 0.86:
            allow_campaign = False
        if week >= 16:
            allow_campaign = False
        if allow_campaign:
            campaign, campaign_commit = _choose_campaign(
                obs, week, remaining, lead_infos, active_by_seg,
                seg_unseen, seg_active, planned_keep)

        rem_budget = remaining - campaign_commit
        if rem_budget < 0:
            campaign = None
            campaign_commit = 0
            rem_budget = remaining

        rem_hours = available_hours
        pilot_next_used = 0
        used_ids = set()
        selected = []

        for c in candidates:
            lid = c.get('id')
            if lid in used_ids or lid not in leads:
                continue
            l = leads[lid]
            info = lead_infos[lid]
            action_kind = c.get('action')
            cost = _i(c.get('cost'), 0)
            hrs = _i(c.get('hours'), 0)

            if action_kind == 'reserve':
                # Recompute against the capacity already consumed by earlier
                # reserve candidates in this same week.
                sw = _reserve_start_week(l, info, obs, week, cap)
                if sw is None:
                    continue
                c['start_week'] = int(sw)
            elif action_kind == 'pilot':
                if pilot_next_used + 2 > next_hours:
                    continue

            if cost > rem_budget or hrs > rem_hours:
                continue

            used_ids.add(lid)
            rem_budget -= cost
            rem_hours -= hrs

            if action_kind == 'reserve':
                sw = int(c['start_week'])
                units = max(1, _i(l.get('implementation_units'), 1))
                if cap.get(sw, 0) < units:
                    # Should not happen after the recheck, but keep the
                    # invariant strict.
                    rem_budget += cost
                    rem_hours += hrs
                    used_ids.discard(lid)
                    continue
                cap[sw] = cap.get(sw, 0) - units
            elif action_kind == 'pilot':
                pilot_next_used += 2

            item = {'id': lid, 'action': action_kind}
            if action_kind == 'brief':
                item['role'] = c['role']
                item['evidence'] = c['evidence']
            elif action_kind == 'reserve':
                item['start_week'] = int(c['start_week'])
            selected.append(item)
            if rem_hours <= 0:
                break

        action = {}
        if campaign is not None:
            action['campaign'] = campaign
            _STATE['last_campaign'] = {
                'week': week,
                'segment': campaign.get('segment'),
                'role': campaign.get('role'),
            }
        if selected:
            action['nurture'] = selected
            own = _STATE.setdefault('our_touches', {})
            for item in selected:
                lid0 = item.get('id')
                if lid0 is None:
                    continue
                lid0 = str(lid0)
                act = item.get('action')
                rec = own.setdefault(lid0, {})
                if act == 'brief':
                    rec['brief_' + str(item.get('role'))] = week
                elif act in ('triage', 'workshop', 'pilot', 'reserve'):
                    rec[act] = week
        return action
    except Exception:
        return {}
