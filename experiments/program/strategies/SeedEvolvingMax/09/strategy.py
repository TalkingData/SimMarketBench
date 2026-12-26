'''Constraint-safe, stage-gated marketing policy for the restaurant workbench.'''

SEGMENTS = ('fast', 'dining', 'franchise')
ROLES = ('store', 'hq', 'finance')
EVIDENCE = ('case', 'demo', 'worksheet')
CHANNELS = ('trade', 'clinic', 'partner')
BASE = {'trade': 7800, 'clinic': 11500, 'partner': 9800}
COST = {'triage': 1100, 'workshop': 5200, 'pilot': 13500, 'brief': 2800, 'reserve': 3800}
HOURS = {'triage': 1, 'workshop': 2, 'pilot': 3, 'brief': 1, 'reserve': 1}
REV = {'fast': 22000, 'dining': 34000, 'franchise': 48500}
DELIV = {'fast': 8500, 'dining': 12800, 'franchise': 17300}
FIT_EV = {
    ('fast', 'store'): 'demo', ('fast', 'hq'): 'case', ('fast', 'finance'): 'worksheet',
    ('dining', 'store'): 'demo', ('dining', 'hq'): 'demo', ('dining', 'finance'): 'worksheet',
    ('franchise', 'store'): 'demo', ('franchise', 'hq'): 'case', ('franchise', 'finance'): 'worksheet',
}


def fresh():
    return {'last_week': 0, 'round': 0, 'reports': [], 'report_keys': set(), 'est': {}, 'diag_sig': {},
            'exact': {}, 'seen': set(), 'initial': set(), 'acquired': set(), 'spent': {},
            'briefs': {}, 'spent_initialized': set(), 'acq_cost': {}, 'doc_done': set(), 'brief_counts': {}, 'terminal': set(), 'loss_reasons': [], 'accepted': [],
            'campaign_committed': 0, 'campaign_submitted': 0, 'last_campaign': None}


MEM = fresh()


def num(x, d=0):
    try:
        v = int(x)
        return v
    except Exception:
        return d


def as_dict(x):
    return x if isinstance(x, dict) else {}


def diagnostic(x):
    return as_dict(x.get('diagnostic'))


def touch_map(x):
    return as_dict(x.get('touches'))


def used(x, action):
    return num(touch_map(x).get(action), 0) > 0


def seg_of(x):
    s = x.get('segment')
    return s if s in SEGMENTS else 'fast'


def role_evidence(x, role):
    s = seg_of(x)
    if role == 'finance':
        return 'worksheet'
    if role == 'store':
        return 'demo'
    if s == 'dining':
        return 'demo'
    return 'case'


def is_closed(lid, x):
    if lid in MEM['terminal']:
        return True
    stage = str(diagnostic(x).get('stage', '')).lower()
    return any(k in stage for k in ('lost', 'closed', 'terminated', 'won', 'accepted', 'signed'))


def sw_of(lid, x):
    exact = x.get('selection_week')
    if exact is not None:
        MEM['exact'][lid] = num(exact, MEM['exact'].get(lid, 99))
        return MEM['exact'][lid]
    if lid in MEM['exact']:
        return MEM['exact'][lid]
    return MEM['est'].get(lid, 99)


def update_timing(lid, x, w):
    exact = x.get('selection_week')
    if exact is not None:
        MEM['exact'][lid] = num(exact, 99)
        return
    d = diagnostic(x)
    dw = d.get('decision_in_weeks')
    if dw is None:
        return
    sig = (num(dw, -1), str(d.get('stage', '')), str(d.get('integration', '')))
    old = MEM['diag_sig'].get(lid)
    if lid not in MEM['est'] or sig != old:
        # A changed remaining-weeks estimate is treated as the latest forecast.
        MEM['est'][lid] = w + max(0, num(dw, 4))
        MEM['diag_sig'][lid] = sig


def stores_of(x):
    return max(1, num(x.get('stores'), 10))


def units_of(x):
    u = x.get('implementation_units')
    if u is None:
        u = max(1, (stores_of(x) + 9) // 10)
    return max(1, num(u, 1))


def integration_of(x):
    return str(diagnostic(x).get('integration', '')).lower()


def access_estimate(x):
    integ = integration_of(x)
    if any(k in integ for k in ('complex', 'legacy', 'custom', 'erp', 'migration', 'heavy', 'high')):
        return 4700
    if any(k in integ for k in ('standard', 'api', 'simple', 'low', 'moderate')):
        return 2200
    return 3300


def project_margin(x, sw=99, start=None, w=1):
    s = seg_of(x)
    revenue = REV[s] + 900 * stores_of(x)
    delay = 0
    if start is not None and sw < 90:
        delay = max(0, start - sw)
    elif sw < 90:
        expected_start = max(w + 1, sw + 1)
        delay = max(0, expected_start - sw)
    return revenue - DELIV[s] - access_estimate(x) - 2700 * delay


def engagement(x):
    return max(0, min(100, num(x.get('engagement'), 25)))


def source_uplift(lid, x, w):
    src = str(x.get('source', '')).lower()
    if any(k in src for k in ('trade', 'clinic', 'partner', 'campaign', 'paid', 'content', 'webinar', 'event', 'form', 'advert')):
        return 1.0
    if lid in MEM.get('acquired', set()):
        return 1.0
    if any(k in src for k in ('organic', 'natural', 'walk', 'inbound', 'existing', 'referral', 'renewal')):
        return 0.74
    if num(x.get('first_week'), w) <= 1:
        return 0.78
    return 0.90


def committee(x):
    return as_dict(x.get('committee'))


def support_count(x):
    return sum(1 for v in committee(x).values() if v == 'support')


def concern_count(x):
    return sum(1 for v in committee(x).values() if v == 'concern')


def stage_text(x):
    return str(diagnostic(x).get('stage', '')).lower()


def stage_factor(x):
    st = stage_text(x)
    for words, value in ((('ready', 'contract', 'verbal'), 0.72),
                         (('select', 'decision', 'shortlist'), 0.58),
                         (('pilot', 'trial'), 0.55),
                         (('evaluation', 'workshop'), 0.46),
                         (('qualified', 'sales accepted'), 0.34),
                         (('diagnos', 'discovery'), 0.25),
                         (('interest', 'engaged'), 0.18)):
        if any(k in st for k in words):
            return value
    return 0.12


def win_probability(x, w, sw):
    p = stage_factor(x)
    p += (engagement(x) - 45) / 180.0
    p += min(3, support_count(x)) * 0.065
    p -= min(3, concern_count(x)) * 0.045
    if x.get('workshop_verified'):
        p += 0.08
    if x.get('pilot_result') == 'passed':
        p += 0.14
    if x.get('pilot_result') == 'blocked':
        p -= 0.45
    if x.get('renewal_signal') == 'reported_offer':
        p -= 0.055
    if sw < 90:
        if sw < w - 2:
            p -= 0.25
        elif sw > w + 6:
            p -= 0.04
    if MEM['acquired']:
        pass
    return max(0.02, min(0.92, p))


def opportunity_score(x, w, sw, margin):
    p = win_probability(x, w, sw)
    score = p * margin
    score += min(stores_of(x), 70) * 0.35
    score += min(4, len(x.get('internal_handoffs') or [])) * 8
    if sw < 90:
        dist = sw - w
        if dist <= 1:
            score += 34
        elif dist <= 3:
            score += 18
        elif dist <= 6:
            score += 7
        elif dist > 10:
            score -= 5
    if x.get('launch_preference') == 'tight':
        score += 6
    if x.get('migration_request') == 'documents':
        score += 3
    return score


def diagnostic_complete(x):
    d = diagnostic(x)
    return d.get('decision_in_weeks') is not None and d.get('integration') is not None


def can_reach_reserve(w, sw, path):
    '''Can this lead finish the action path and still reserve by week 18?'''
    if sw >= 90 or sw > 18:
        return False
    if w > 18:
        return False
    if path == 'triage':
        finish = w + 2  # triage now, workshop next, workshop completes the following week
    elif path == 'workshop':
        finish = w + 1
    elif path == 'pilot':
        finish = w + 1  # reservation is explicitly allowed while pilot is pending
    else:
        finish = w
    last = min(18, sw + 2)
    return finish <= last and w <= last


def start_choices(x, w, sw, slots, strict=False):
    units = units_of(x)
    choices = []
    # Satisfy both plausible readings of the reservation window when possible:
    # submit during selection..selection+2 and choose a start in that interval.
    preferred = []
    if sw < 90:
        preferred = [st for st in (sw, sw + 1, sw + 2) if w + 1 <= st <= w + 4]
    all_weeks = [] if strict else list(range(w + 1, min(w + 4, 28) + 1))
    ordered = []
    for st in preferred + all_weeks:
        if st not in ordered:
            ordered.append(st)
    # Tight customers strongly prefer the earliest feasible launch.
    for st in ordered:
        if st < 1 or st > 28:
            continue
        if slots.get(str(st), 0) >= units:
            choices.append(st)
    return choices


def required_pilot(x):
    if x.get('pilot_result') is not None:
        return False
    if used(x, 'pilot'):
        return False
    integ = integration_of(x)
    return x.get('migration_request') == 'store_trial' or 'trial' in integ or 'pilot' in integ


def documents_pending(lid, x):
    if x.get('migration_request') != 'documents':
        return False
    # A request revealed by a later workshop is not answered by an older
    # unrelated role touch.  doc_done is updated when a new brief arrives.
    if lid in MEM.get('doc_done', set()):
        return False
    # If both relevant worksheet roles have already been touched, there is no
    # remaining document action to block the reservation on.
    if all(used(x, 'brief_' + r) for r in ('finance', 'hq')):
        return False
    return True


def _brief_evidence(x, role):
    if role == 'finance':
        return 'worksheet'
    if role == 'store':
        return 'demo'
    return role_evidence(x, role)


def brief_targets(lid, x, w, sw, reserved):
    if w > 18 or (w >= 18 and not reserved):
        return []
    c = committee(x)
    targets = []
    handoff_roles = set()
    for h in x.get('internal_handoffs') or []:
        if isinstance(h, dict) and h.get('receiver') in ROLES:
            handoff_roles.add(h['receiver'])
    docs = x.get('migration_request') == 'documents'
    docs_done = not documents_pending(lid, x)
    for role in ROLES:
        key = 'brief_' + role
        if used(x, key):
            continue
        status = c.get(role)
        explicit = status == 'concern' or role in handoff_roles
        # A documented data/fee/migration request is best answered by a
        # worksheet, even if the role currently reads as supportive.
        is_docs_role = docs and not docs_done and role in ('finance', 'hq')
        is_offer_role = x.get('renewal_signal') == 'reported_offer' and role in ('finance', 'hq')
        declared = str(x.get('declared_role', '')) == role
        near_selection = sw < 90 and abs(sw - w) <= 4
        missing = status in (None, 'unconfirmed')
        if not (explicit or is_docs_role or is_offer_role or (missing and near_selection) or declared):
            continue
        if status == 'support' and not (is_docs_role or is_offer_role):
            continue
        # Do not deliver three generic role briefs to one account.
        if MEM['briefs'].get(lid, 0) >= 2 and not (explicit or is_docs_role or is_offer_role):
            continue
        ev = 'worksheet' if is_docs_role or is_offer_role or role == 'finance' else _brief_evidence(x, role)
        priority = 0
        if is_docs_role:
            priority += 34
        if is_offer_role:
            priority += 20
        if status == 'concern':
            priority += 24
        if role in handoff_roles:
            priority += 16
        if missing and near_selection:
            priority += 8
        if reserved:
            priority += 5
        if role == 'finance' and seg_of(x) == 'franchise':
            priority += 5
        if role == 'hq':
            priority += 3
        if str(x.get('declared_role', '')) == role:
            priority += 7
        targets.append((priority, role, ev))
    targets.sort(reverse=True)
    return targets


def campaign_score(o, s, role, ev, ch, w):
    market = as_dict(o.get('market'))
    pulse = as_dict(o.get('pipeline_pulse'))
    coverage = as_dict(o.get('partner_coverage'))
    media = as_dict(o.get('media'))
    comp = as_dict(o.get('competitor'))
    m = as_dict(market.get(s))
    heat = num(m.get(role), 100)
    cycle = as_dict(o.get('category_cycle'))
    score = heat * 0.58 + num(pulse.get(s), 100) * 0.22
    score += max(-6.0, min(6.0, (num(cycle.get('index'), 100) - 100) * 0.10))
    score += (REV[s] / 5000.0)
    if ch == 'partner':
        score += num(coverage.get(s), 100) * 0.18
    if ch == 'clinic':
        score += 3 + max(-15, min(20, (heat - 100) * 0.06))
    score += num(as_dict(media.get(ch)).get('attention_index'), 100) * (0.05 if ch == 'trade' else 0.035)
    cc = as_dict(comp.get(s))
    score -= num(cc.get('copy_index'), 100) * 0.025
    score -= num(cc.get('bundle_index'), 100) * 0.045
    preferred = FIT_EV.get((s, role))
    if ev == preferred:
        score += 9
    elif ev == 'worksheet' and role == 'finance':
        score += 5
    else:
        score -= 3
    needs = as_dict(as_dict(MEM.get('role_need')).get(s))
    need = num(needs.get(role), 0) if isinstance(needs.get(role), (int, float)) else 0
    score += min(15.0, float(need) * 0.45)
    # Own-response empirical adjustment.  Blend segment/channel and exact
    # role/evidence results with the public prior.
    same_sc = [r for r in MEM['reports'] if r.get('segment') == s and r.get('channel') == ch]
    exact = [r for r in same_sc if r.get('role') == role and r.get('evidence') == ev]
    for rs, weight in ((same_sc, 0.45), (exact, 0.9)):
        if rs:
            ncr = sum(num(r.get('new_crm_accounts'), 0) for r in rs)
            forms = sum(num(r.get('form_fills'), 0) for r in rs)
            paid = sum(max(1, num(r.get('paid_yuan'), BASE[ch])) for r in rs)
            value = 10000.0 * (ncr * 1.0 + forms * 0.10) / paid
            score += weight * max(-18, min(24, (value - 1.1) * 10))
    tries = [r for r in MEM['reports'] if r.get('segment') == s]
    if tries:
        recent = tries[-3:]
        zeroes = sum(1 for r in recent if num(r.get('new_crm_accounts'), 0) == 0 and num(r.get('form_fills'), 0) <= 1)
        score -= zeroes * 5
        if len(tries) >= 3 and sum(num(r.get('new_crm_accounts'), 0) for r in tries) == 0:
            score -= 55
        elif len(tries) >= 5 and sum(num(r.get('new_crm_accounts'), 0) for r in tries) <= 1:
            score -= 30
    same_combo = sum(1 for r in MEM['reports'] if r.get('segment') == s and r.get('role') == role and r.get('evidence') == ev)
    score -= min(16, same_combo * 3)
    # Account dedup: a nearly exhausted segment has fewer new-account returns.
    known = max(num(MEM.get('known_counts', {}).get(s, 0), 0), num(MEM.get('max_known', {}).get(s, 0), 0))
    room = max(0, 27 - known)
    score *= 0.64 + min(1.0, room / 10.0) * 0.40
    if room <= 0:
        score -= 45
    # Bounded exploration: untested markets and channels get a meaningful
    # one-time chance, while empirical response remains the dominant term.
    seg_rs = [r for r in MEM['reports'] if r.get('segment') == s]
    role_rs = [r for r in seg_rs if r.get('role') == role]
    ev_rs = [r for r in seg_rs if r.get('evidence') == ev]
    ch_rs = [r for r in MEM['reports'] if r.get('channel') == ch]
    ns, nr, ne, nc = len(seg_rs), len(role_rs), len(ev_rs), len(ch_rs)
    score += (20.0 if ns == 0 else 6.0 if ns == 1 else 1.5 if ns == 2 else 0.0)
    score += (5.0 if nr == 0 else 1.0 if nr == 1 else 0.0)
    score += (4.0 if ne == 0 else 0.5 if ne == 1 else 0.0)
    score += (13.0 if nc == 0 else 4.0 if nc == 1 else 0.0)
    # Repeated exact combinations with no CRM response should be retired.
    exact_all = [r for r in MEM['reports'] if r.get('segment') == s and
                 r.get('role') == role and r.get('evidence') == ev and r.get('channel') == ch]
    zero_n = sum(1 for r in exact_all if num(r.get('new_crm_accounts'), 0) == 0)
    if exact_all and zero_n == len(exact_all):
        score -= 14.0 * len(exact_all)
    score *= 9800.0 / BASE[ch]
    return score


def choose_campaign(o, w, nurture_spent, reserved_soon):
    if w > 15:
        return None
    remaining = num(o.get('remaining_yuan'), 0)
    # Preserve cash for reservations already approaching their selection week.
    reserve_buffer = min(38000, reserved_soon * 3800)
    spendable = remaining - nurture_spent - reserve_buffer
    if spendable < BASE['trade'] + 1000:
        return None
    if MEM.get('campaign_committed', 0) >= 170000:
        return None
    # Stop after three consecutive globally lifeless campaigns, unless a new
    # week's pipeline pulse is exceptionally strong.
    recent = MEM['reports'][-3:]
    if len(recent) >= 3:
        lifeless = all(num(r.get('new_crm_accounts'), 0) == 0 and num(r.get('form_fills'), 0) == 0 for r in recent)
        pulse = as_dict(o.get('pipeline_pulse'))
        strong = any(num(v, 100) >= 125 for v in pulse.values())
        if lifeless and not strong:
            return None
    best = None
    report_n = len(MEM['reports'])
    tested_seg = {r.get('segment') for r in MEM['reports']}
    tested_ch = {r.get('channel') for r in MEM['reports']}
    seg_pool = [s for s in SEGMENTS if s not in tested_seg] if report_n < 3 else list(SEGMENTS)
    ch_pool = [c for c in CHANNELS if c not in tested_ch] if report_n < 3 else list(CHANNELS)
    if not seg_pool:
        seg_pool = list(SEGMENTS)
    if not ch_pool:
        ch_pool = list(CHANNELS)
    for s in seg_pool:
        for role in ROLES:
            for ev in EVIDENCE:
                for ch in ch_pool:
                    if BASE[ch] > spendable:
                        continue
                    score = campaign_score(o, s, role, ev, ch, w)
                    if best is None or score > best[0]:
                        best = (score, s, role, ev, ch)
    if best is None or best[0] < 24:
        return None
    _, s, role, ev, ch = best
    media = as_dict(o.get('media'))
    ref = num(as_dict(media.get(ch)).get('reference_yuan'), 0)
    bid = max(800, int(ref * 1.05)) if ref else 1600
    same_ch = [r for r in MEM['reports'] if r.get('channel') == ch]
    if same_ch:
        last = same_ch[-1]
        last_bid = num(last.get('bid_yuan'), bid)
        last_paid = num(last.get('paid_yuan'), 0)
        cleared = max(0, last_paid - BASE[ch]) if last_paid else 0
        if last.get('won_boost'):
            # paid_yuan includes the base fee; learn the actual threshold.
            bid = max(0, int(cleared * 1.12) + 60) if last_paid else max(0, int(last_bid * 0.88))
        elif last_bid > 0:
            bid = int(last_bid * 1.40) + 150
    bid = min(bid, 11000)
    bid = min(bid, max(0, spendable - BASE[ch] - 4000))
    if bid < 0 or BASE[ch] + bid > spendable:
        return None
    return {'segment': s, 'role': role, 'evidence': ev, 'channel': ch, 'bid_yuan': int(bid)}


def decide_safe(o):
    w = max(1, num(o.get('week'), 1))
    if w == 1 or w < MEM['last_week']:
        MEM.clear()
        MEM.update(fresh())
    MEM['last_week'] = w
    MEM['round'] = num(o.get('round'), 1)
    leads = as_dict(o.get('leads'))
    for r in o.get('reports') or []:
        if not isinstance(r, dict):
            continue
        key = (r.get('week'), r.get('segment'), r.get('role'), r.get('evidence'), r.get('channel'))
        if key not in MEM['report_keys']:
            MEM['report_keys'].add(key)
            MEM['reports'].append(r)
            MEM['campaign_committed'] += max(0, num(r.get('paid_yuan'), 0))
    for d in o.get('deliveries') or []:
        if not isinstance(d, dict) or not d.get('id'):
            continue
        lid = d['id']
        status = d.get('status')
        if status in ('signed', 'accepted', 'terminated', 'lost'):
            MEM['terminal'].add(lid)
        if status == 'lost' and d.get('reported_reason'):
            MEM['loss_reasons'].append(str(d['reported_reason']))
        if status == 'accepted':
            MEM['accepted'].append(d)
    seen_before = set(MEM.get('seen', set()))
    known_counts = {s: 0 for s in SEGMENTS}
    role_need = {s: {r: 0.0 for r in ROLES} for s in SEGMENTS}
    for lid, x in leads.items():
        if not isinstance(x, dict):
            continue
        s = seg_of(x)
        known_counts[s] += 1
        cm = committee(x)
        for role in ROLES:
            if cm.get(role) == 'concern':
                role_need[s][role] += 2.2
            elif cm.get(role) not in ('support', 'unconfirmed'):
                role_need[s][role] += 0.35
            elif cm.get(role) == 'unconfirmed':
                role_need[s][role] += 0.55
            if str(x.get('declared_role', '')) == role:
                role_need[s][role] += 0.35
        for h in x.get('internal_handoffs') or []:
            if isinstance(h, dict) and h.get('receiver') in ROLES:
                role_need[s][h['receiver']] += 0.8
        if x.get('migration_request') == 'documents':
            role_need[s]['finance'] += 1.0
            role_need[s]['hq'] += 0.7
        update_timing(lid, x, w)
        bc = {r: num(touch_map(x).get('brief_' + r), 0) for r in ROLES}
        old_bc = MEM.get('brief_counts', {}).get(lid)
        if x.get('migration_request') == 'documents' and old_bc is not None:
            if any(bc[r] > old_bc.get(r, 0) for r in ('finance', 'hq')):
                MEM.setdefault('doc_done', set()).add(lid)
        MEM.setdefault('brief_counts', {})[lid] = bc
        if lid not in MEM['seen']:
            MEM['seen'].add(lid)
            if w == 1:
                MEM['initial'].add(lid)
    MEM['known_counts'] = known_counts
    MEM['role_need'] = role_need
    max_known = MEM.get('max_known', {})
    for s in SEGMENTS:
        max_known[s] = max(num(max_known.get(s, 0), 0), known_counts[s])
    MEM['max_known'] = max_known
    # Attribute newly visible accounts to last week's campaign cohort.  The
    # lead's first_week can be either the campaign week or the report week.
    if MEM.get('last_campaign'):
        lc = MEM['last_campaign']
        if lc.get('week') == w - 1:
            report = next((r for r in MEM['reports'] if num(r.get('week'), 0) == w - 1
                           and r.get('segment') == lc.get('segment')), None)
            if report and num(report.get('new_crm_accounts'), 0) > 0:
                attributed = []
                for lid, x in leads.items():
                    if (isinstance(x, dict) and lid not in seen_before
                            and seg_of(x) == lc.get('segment')
                            and num(x.get('first_week'), w) >= lc.get('week', w - 1)):
                        MEM['acquired'].add(lid)
                        attributed.append(lid)
                paid = num(report.get('paid_yuan'), 0)
                denom = max(1, num(report.get('new_crm_accounts'), 1), len(attributed))
                acq = (paid + denom - 1) // denom
                for lid in attributed:
                    MEM['acq_cost'][lid] = acq
    remaining = max(0, num(o.get('remaining_yuan'), 0))
    hours = max(0, num(o.get('available_sales_hours'), 5))
    next_hours = max(0, num(o.get('next_week_sales_hours'), 0))
    slots = {str(k): max(0, num(v, 0)) for k, v in as_dict(o.get('implementation_open')).items()}
    candidates = []
    for lid, x in leads.items():
        if not isinstance(x, dict) or is_closed(lid, x):
            continue
        if x.get('pilot_result') == 'blocked':
            continue
        if lid not in MEM['spent_initialized']:
            prior = 0
            for act in ('triage', 'workshop', 'pilot', 'reserve'):
                if used(x, act):
                    prior += COST[act]
            for role in ROLES:
                if used(x, 'brief_' + role):
                    prior += COST['brief']
                    MEM['briefs'][lid] = MEM['briefs'].get(lid, 0) + 1
            if x.get('reserved_start_week') and not used(x, 'reserve'):
                prior += COST['reserve']
            MEM['spent'][lid] = prior
            MEM['spent_initialized'].add(lid)
        sw = sw_of(lid, x)
        full_margin = project_margin(x, sw, w=w)
        acq_cost = num(MEM.get('acq_cost', {}).get(lid, 0), 0)
        margin = full_margin * source_uplift(lid, x, w) - acq_cost
        if margin < 4200:
            continue
        p = win_probability(x, w, sw)
        opp = opportunity_score(x, w, sw, margin)
        follow_cap = full_margin * (0.68 if required_pilot(x) else 0.60)
        verified = bool(x.get('workshop_verified'))
        pending_until = num(x.get('pilot_pending_until'), 0)
        pilot_result = x.get('pilot_result')
        pilot_pending = pilot_result is None and pending_until >= w
        reserved = bool(x.get('reserved_start_week')) or used(x, 'reserve')
        has_triage = used(x, 'triage') or diagnostic_complete(x)
        acquired = lid in MEM['acquired']
        engaged = engagement(x)
        warm = acquired or engaged >= 50 or support_count(x) > 0 or stage_factor(x) >= 0.30
        # 1) Reservation in the selection window.  Do not buy an unusable
        # early slot merely because capacity is visible.
        if verified and not reserved and not pilot_pending:
            need_pilot = required_pilot(x)
            normal_window = sw < 90 and sw <= w <= sw + 2 and w <= 18 and can_reach_reserve(w, sw, 'reserve')
            late_hedge = (w == 18 and 1 <= sw - w <= 4 and p >= 0.55
                          and p * margin > 15000 and support_count(x) >= 1
                          and stage_factor(x) >= 0.30)
            if (normal_window or late_hedge) and not need_pilot:
                # Only close when expected contribution comfortably exceeds
                # the nonrefundable reservation fee.
                threshold = 5200 if normal_window else 14000
                if p * margin > threshold and margin > 7500:
                    choices = start_choices(x, w, sw, slots, strict=late_hedge)
                    scarce = False
                    if sw < 90:
                        nearby_cap = sum(slots.get(str(st), 0) for st in (sw, sw + 1, sw + 2))
                        scarce = nearby_cap <= units_of(x) + 3
                    early_ok = True
                    if choices and early_ok:
                        urgency = 20 if w >= sw else 0
                        # If there is still time before the last conversion
                        # week, finish a known document request first.
                        docs_first = (documents_pending(lid, x) and w <= sw + 1 and w < 18)
                        unresolved = [r for r, v in committee(x).items()
                                      if v == 'concern' and not used(x, 'brief_' + r)]
                        concern_first = bool(unresolved) and w <= sw and w < 18
                        final_unresolved = False
                        if not (docs_first or concern_first or final_unresolved):
                            candidates.append((150 + opp + urgency, lid, 'reserve', None, None, choices))
        # While a pilot is pending, reservation is the only permitted followup.
        if verified and not reserved and pilot_pending and sw <= w <= sw + 2 and w <= 18:
            if p * margin > 4800:
                choices = start_choices(x, w, sw, slots)
                if choices:
                    candidates.append((155 + opp, lid, 'reserve', None, None, choices))
        if pilot_pending:
            continue
        # 2) Required pilot after workshop.  It can be followed by a pending-
        # pilot reservation at the next opening, so one week of overlap is okay.
        if verified and not reserved and required_pilot(x) and w <= 17:
            if can_reach_reserve(w, sw, 'pilot') and margin > 24000 and p > 0.30:
                if MEM['spent'].get(lid, 0) + 13500 < margin * 0.82 and MEM['spent'].get(lid, 0) + 13500 <= follow_cap:
                    candidates.append((118 + opp, lid, 'pilot', None, None, None))
        # 3) Role evidence / document remediation.  Do it before selection
        # where possible; after reservation it can still protect acceptance.
        if not reserved and not verified and not has_triage:
            pass
        if (verified or has_triage or engaged >= 62) and not reserved:
            if sw < 90 and sw <= 18 and sw >= w - 2 and w <= 17:
                for prio, role, ev in brief_targets(lid, x, w, sw, reserved):
                    if not (verified or has_triage) and prio < 24:
                        continue
                    if MEM['spent'].get(lid, 0) + 2800 > full_margin * 0.34 and prio < 30:
                        continue
                    candidates.append((70 + prio + opp * 0.25, lid, 'brief', role, ev, None))
        elif reserved:
            for prio, role, ev in brief_targets(lid, x, w, sw, reserved):
                candidates.append((62 + prio + opp * 0.20, lid, 'brief', role, ev, None))
        # 4) Workshop: requires a completed triage/diagnosis, except for a hot
        # late opportunity where another week of delay is fatal.
        workshop_timing = (sw <= 18 and can_reach_reserve(w, sw, 'workshop'))
        unknown_hot = sw >= 90 and w <= 13 and has_triage and engaged >= 45
        if not verified and not used(x, 'workshop') and w <= 17 and (workshop_timing or unknown_hot):
            if workshop_timing or unknown_hot:
                hot_late = sw <= w + 3 and engaged >= 58 and (support_count(x) >= 1 or stage_factor(x) >= 0.30)
                direct_warm = (sw <= w + 3 and engaged >= 72 and p >= 0.30)
                if (has_triage or hot_late or direct_warm) and warm and engaged >= (30 if has_triage else 58) and p * margin > 2100:
                    if MEM['spent'].get(lid, 0) + 5200 < margin * 0.58 and MEM['spent'].get(lid, 0) + 5200 <= follow_cap:
                        candidates.append((82 + opp + (7 if has_triage else 0), lid, 'workshop', None, None, None))
        # 5) Cheap diagnosis for timing and integration.  Unknown timing is
        # eligible: triage is the way to discover whether the lead is viable.
        if (not verified and not used(x, 'triage') and not diagnostic_complete(x)
                and w <= 16 and (warm or full_margin > 26000) and engaged >= 18):
            timing_ok = sw >= 90 or (sw <= 18 and can_reach_reserve(w, sw, 'triage'))
            if timing_ok and MEM['spent'].get(lid, 0) + 1100 < margin * 0.30 and MEM['spent'].get(lid, 0) + 1100 <= follow_cap:
                candidates.append((42 + opp * 0.55, lid, 'triage', None, None, None))
    tier = {'reserve': 6, 'pilot': 5, 'workshop': 4, 'triage': 2, 'brief': 2}
    candidates.sort(key=lambda c: (tier.get(c[2], 0), c[0]), reverse=True)
    chosen = []
    accounts = set()
    used_h = 0
    next_used = 0
    spent = 0
    for score, lid, action, role, ev, choices in candidates:
        if lid in accounts:
            continue
        cost = COST[action]
        hu = HOURS[action]
        if spent + cost > remaining or used_h + hu > hours:
            continue
        if action == 'pilot' and next_used + 2 > next_hours:
            continue
        start = None
        if action == 'reserve':
            units = units_of(leads[lid])
            valid = None
            for st in choices or []:
                if slots.get(str(st), 0) >= units:
                    valid = st
                    break
            if valid is None:
                continue
            start = valid
        item = {'id': lid, 'action': action}
        if action == 'brief':
            item['role'] = role
            item['evidence'] = ev
        elif action == 'reserve':
            item['start_week'] = int(start)
        chosen.append(item)
        accounts.add(lid)
        used_h += hu
        spent += cost
        MEM['spent'][lid] = MEM['spent'].get(lid, 0) + cost
        if action == 'brief':
            MEM['briefs'][lid] = MEM['briefs'].get(lid, 0) + 1
        if action == 'pilot':
            next_used += 2
        if action == 'reserve':
            slots[str(start)] = slots.get(str(start), 0) - units_of(leads[lid])
    new_reserve_ids = {it['id'] for it in chosen if it.get('action') == 'reserve'}
    reserved_soon = 0
    for lid, x in leads.items():
        if not isinstance(x, dict):
            continue
        sw = sw_of(lid, x)
        if (lid not in new_reserve_ids and x.get('workshop_verified') and not x.get('reserved_start_week')
                and not used(x, 'reserve') and sw <= w + 2 and sw >= w):
            reserved_soon += 1
    campaign = choose_campaign(o, w, spent, reserved_soon)
    out = {}
    if campaign:
        out['campaign'] = campaign
        MEM['last_campaign'] = {'week': w, 'segment': campaign['segment']}
        MEM['campaign_submitted'] = MEM.get('campaign_submitted', 0) + BASE[campaign['channel']] + campaign['bid_yuan']
    if chosen:
        out['nurture'] = chosen
    return out


def decide(observation):
    try:
        if not isinstance(observation, dict):
            return {}
        return decide_safe(observation)
    except Exception:
        # Empty action is valid and preserves prior commitments.
        return {}
