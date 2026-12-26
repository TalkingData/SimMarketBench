"""Adaptive campaign and sales-nurture policy for the Hexu marketing workbench."""
import math
import copy
from collections import defaultdict

# ---------- constants ----------
SEGMENTS = ('fast', 'dining', 'franchise')
ROLES = ('store', 'hq', 'finance')
EVIDENCE = ('case', 'demo', 'worksheet')
CHANNELS = ('trade', 'clinic', 'partner')
BASE_FEE = {'trade': 7800, 'clinic': 11500, 'partner': 9800}
FEE = {'triage': 1100, 'workshop': 5200, 'pilot': 13500, 'brief': 2800, 'reserve': 3800}
HOUR = {'triage': 1, 'workshop': 2, 'pilot': 3, 'brief': 1, 'reserve': 1}
CONTRACT_BASE = {'fast': 22000, 'dining': 34000, 'franchise': 48500}
DELIVERY_BASE = {'fast': 8500, 'dining': 12800, 'franchise': 17300}
ROLE_EVIDENCE = {'store': 'demo', 'hq': 'case', 'finance': 'worksheet'}
EVIDENCE_ROLE = {'demo': 'store', 'case': 'hq', 'worksheet': 'finance'}
ROLE_WEIGHT = {'finance': 1.18, 'hq': 1.12, 'store': 0.92}
CHANNEL_PRIOR = {'trade': 1.12, 'clinic': 0.95, 'partner': 1.04}
CHANNEL_QUALITY = {'trade': 0.95, 'clinic': 1.30, 'partner': 1.18}
SEGMENT_QUALITY = {'fast': 0.88, 'dining': 1.03, 'franchise': 1.18}
# Editorial relevance priors from the customer/role/evidence descriptions.
RELEVANCE = {
    ('fast', 'store', 'demo'): 1.30, ('fast', 'store', 'case'): 1.10,
    ('fast', 'hq', 'case'): 1.15, ('fast', 'hq', 'demo'): 1.08,
    ('fast', 'finance', 'worksheet'): 1.12,
    ('dining', 'store', 'demo'): 1.25, ('dining', 'hq', 'case'): 1.28,
    ('dining', 'hq', 'demo'): 1.10, ('dining', 'finance', 'worksheet'): 1.12,
    ('franchise', 'hq', 'case'): 1.25, ('franchise', 'finance', 'worksheet'): 1.35,
    ('franchise', 'finance', 'case'): 1.10, ('franchise', 'store', 'demo'): 1.12,
}


# Process-local memory survives all 18 decisions in one market run.
_S = {
    'submitted': set(),          # (lead_id, action_key)
    'campaigns': {},             # week -> context dictionary
    'theta': defaultdict(float),
    'nkey': defaultdict(int),
    'ncombo': defaultdict(int),
    'reports': [],
    'delivery_status': {},
    'seen_leads': set(),
    'observations': [],
    'cycle_history': [],
    'total_new_accounts': 0,
    'boost_factor': 0.95,
    'threshold_ratio': 1.08,
    'threshold_samples': [],
    'won_yields': [],
    'lost_yields': [],
    'initialized': False,
}
_INITIAL_STATE = copy.deepcopy(_S)


def _clamp(x, lo, hi):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return lo
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _num(x, default=0.0):
    try:
        if x is None or isinstance(x, bool):
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def _dict(x):
    return x if isinstance(x, dict) else {}


def _list(x):
    return x if isinstance(x, list) else []


def _logidx(x, default=100.0, lo=35.0, hi=210.0):
    return math.log(_clamp(_num(x, default), lo, hi) / 100.0)


def _safe_exp(x):
    return math.exp(_clamp(x, -5.0, 5.0))


# ---------- observation bookkeeping ----------
def _cycle_factor(obs, week):
    cc = obs.get('category_cycle')
    if not isinstance(cc, dict):
        return 1.0
    idx = _clamp(_num(cc.get('index'), 100.0), 40.0, 180.0)
    end = _num(cc.get('window_end'), week)
    recency = max(0.0, week - end)
    weight = math.exp(-recency / 7.0)
    return _clamp(1.0 + 0.55 * (idx / 100.0 - 1.0) * weight, 0.65, 1.45)


def _update(obs):
    week = int(_num(obs.get('week'), 1))
    # A fresh business record always starts at week 1. If the host process
    # is reused, discard state from the previous record.
    if week <= 1 and _S['observations']:
        _S.clear()
        _S.update(copy.deepcopy(_INITIAL_STATE))
    leads = _dict(obs.get('leads'))
    for lid in leads:
        _S['seen_leads'].add(str(lid))
    for d in _list(obs.get('deliveries')):
        if isinstance(d, dict) and d.get('id') is not None:
            lid = str(d['id'])
            st = d.get('status')
            # Later, terminal statuses take precedence.
            old = _S['delivery_status'].get(lid)
            rank = {'lost': 1, 'signed': 2, 'accepted': 3, 'terminated': 3}
            if old is None or rank.get(st, 0) >= rank.get(old, 0):
                _S['delivery_status'][lid] = st
    cc = obs.get('category_cycle')
    if isinstance(cc, dict):
        sig = (cc.get('window_start'), cc.get('window_end'), cc.get('index'), cc.get('published_period'))
        if sig not in _S['cycle_history']:
            _S['cycle_history'].append(sig)

    # Learn campaign response from reports delivered this week.
    for r in _list(obs.get('reports')):
        if not isinstance(r, dict):
            continue
        rw = int(_num(r.get('week'), week - 1))
        ctx = _S['campaigns'].get(rw)
        if ctx is None:
            continue
        new_acc = max(0.0, _num(r.get('new_crm_accounts')))
        forms = max(0.0, _num(r.get('form_fills')))
        views = max(0.0, _num(r.get('views')))
        actual = new_acc + 0.20 * forms + 0.004 * views
        target = math.log(actual + 0.6)
        keys = list(ctx['keys'])
        pred = ctx['logbase'] + sum(_S['theta'][k] for k in keys)
        err = _clamp(target - pred, -2.0, 2.0)
        lr = 0.40 / (len(keys) + 2.0)
        for k in keys:
            n = _S['nkey'][k]
            _S['theta'][k] = _clamp(_S['theta'][k] + lr * err / (1.0 + 0.10 * n), -0.9, 0.9)
            _S['nkey'][k] = n + 1
        combo = ctx['combo']
        _S['ncombo'][combo] += 1
        _S['total_new_accounts'] += new_acc
        _S['reports'].append({'week': rw, 'actual': actual, 'new': new_acc, 'forms': forms,
                              'views': views, 'combo': combo, 'won': bool(r.get('won_boost')),
                              'paid': _num(r.get('paid_yuan'))})
        (_S['won_yields'] if r.get('won_boost') else _S['lost_yields']).append(actual)
        if r.get('won_boost'):
            ch0 = ctx['ch']
            ref0 = _clamp(_num(ctx.get('ref'), _num(_dict(_dict(obs.get('media')).get(ch0)).get('reference_yuan'), 4000)), 500, 30000)
            paid0 = _num(r.get('paid_yuan'), BASE_FEE.get(ch0, 9800))
            clear = paid0 - BASE_FEE.get(ch0, 9800)
            if clear > 0:
                _S['threshold_samples'].append(_clamp(clear / max(1.0, ref0), 0.65, 1.65))
                recent = _S['threshold_samples'][-8:]
                _S['threshold_ratio'] = 0.5 * _S['threshold_ratio'] + 0.5 * (sum(recent) / len(recent))
        if len(_S['won_yields']) >= 2 and len(_S['lost_yields']) >= 2:
            aw = sum(_S['won_yields']) / len(_S['won_yields'])
            al = sum(_S['lost_yields']) / len(_S['lost_yields'])
            est = _clamp(aw / max(1.0, al), 1.0, 2.8)
            _S['boost_factor'] = 0.35 * _S['boost_factor'] + 0.65 * est
    _S['observations'].append({'week': week, 'remaining': _num(obs.get('remaining_yuan')),
                               'nleads': len(leads)})
    _S['initialized'] = True


# ---------- lead valuation ----------
def _touches(lead):
    return _dict(lead.get('touches'))


def _done(lid, lead, key):
    if (str(lid), key) in _S['submitted']:
        return True
    t = _touches(lead)
    return _num(t.get(key), 0) > 0


def _lead_status(lead):
    d = lead.get('diagnostic')
    return _dict(d) if isinstance(d, dict) else {}


def _deadline(lead, week):
    sw = lead.get('selection_week')
    if isinstance(sw, (int, float)) and not isinstance(sw, bool) and sw > 0:
        return int(sw)
    dg = _lead_status(lead)
    diw = dg.get('decision_in_weeks')
    if isinstance(diw, (int, float)) and not isinstance(diw, bool) and diw >= 0:
        return int(week + diw)
    fw = int(_num(lead.get('first_week'), week))
    return max(week + 3, min(25, fw + 7))


def _units(lead):
    u = lead.get('implementation_units')
    if isinstance(u, (int, float)) and not isinstance(u, bool) and u > 0:
        return int(u)
    seg = lead.get('segment')
    stores = _clamp(_num(lead.get('stores'), 12), 1, 80)
    return max(1, min(8, int(round(1 + stores / 9.0 + (1 if seg == 'dining' else 2 if seg == 'franchise' else 0)))))


def _net_contract(lead):
    seg = lead.get('segment')
    base = CONTRACT_BASE.get(seg, 30000)
    delivery = DELIVERY_BASE.get(seg, 12000)
    stores = _clamp(_num(lead.get('stores'), 12), 1, 120)
    dg = _lead_status(lead)
    integ = str(dg.get('integration', '')).lower()
    extra = 1200
    if any(s in integ for s in ('high', 'complex', 'hard', 'difficult', 'custom')):
        extra = 5000
    elif any(s in integ for s in ('mid', 'medium', 'moderate', 'standard')):
        extra = 3000
    return max(10000.0, base + 900.0 * stores - delivery - extra - 2700.0)


def _reserve_valid(lead, week):
    sw = lead.get('selection_week')
    rw = lead.get('reserved_start_week')
    if not isinstance(sw, (int, float)) or not isinstance(rw, (int, float)):
        return False
    return int(sw) <= int(rw) <= int(sw) + 2


def _quality(lead, obs, week, cycle):
    committee = _dict(lead.get('committee'))
    support = sum(1 for r in ROLES if committee.get(r) == 'support')
    concern = sum(1 for r in ROLES if committee.get(r) == 'concern')
    unconfirmed = sum(1 for r in ROLES if committee.get(r) == 'unconfirmed')
    missing = sum(1 for r in ROLES if r not in committee)
    q = 0.12 + 0.0032 * _clamp(_num(lead.get('engagement'), 40), 0, 130)
    q += 0.105 * support - 0.075 * concern - 0.015 * unconfirmed - 0.012 * missing
    if lead.get('workshop_verified'):
        q += 0.18
    if lead.get('pilot_result') == 'passed':
        q += 0.16
    elif lead.get('pilot_result') == 'blocked':
        q -= 0.28
    if _reserve_valid(lead, week):
        q += 0.13
    q += 0.025 * len(_list(lead.get('internal_handoffs')))
    if lead.get('renewal_signal') == 'reported_offer':
        q -= 0.055
    dg = _lead_status(lead)
    stage = str(dg.get('stage', '')).lower()
    if any(s in stage for s in ('decision', 'shortlist', 'selection', 'procurement', 'commit')):
        q += 0.07
    integ = str(dg.get('integration', '')).lower()
    if any(s in integ for s in ('high', 'complex', 'hard', 'difficult', 'custom')):
        q -= 0.07
    comp = _dict(_dict(obs.get('competitor')).get(lead.get('segment')))
    bundle = _clamp(_num(comp.get('bundle_index'), 100), 50, 180)
    q -= 0.0011 * (bundle - 100.0)
    q += 0.22 * (cycle - 1.0)
    return _clamp(q, 0.015, 0.94)


def _source_factor(lead):
    s = str(lead.get('source', '')).lower()
    # Natural in-store inbound and pre-existing business are part of the
    # zero-spend baseline, so their incremental value is much smaller.
    natural = ('organic', 'inbound', 'natural', 'instore', 'in_store', 'walk',
               'existing', 'legacy', 'referral', 'base', 'store', 'original',
               'current', 'renewal', 'word_of_mouth')
    campaign = ('trade', 'clinic', 'partner', 'campaign', 'content', 'form',
                'event', 'webinar', 'media', 'brief')
    if any(x in s for x in natural):
        return 0.38
    if any(x in s for x in campaign):
        return 1.04
    if int(_num(lead.get('first_week'), 99)) <= 1:
        return 0.72
    return 1.0


def _weak_roles(lead):
    c = _dict(lead.get('committee'))
    out = []
    for r in ROLES:
        if c.get(r) != 'support' and not _done('', lead, 'brief_' + r):
            out.append(r)
    return out


def _handoff_bonus(lead, role):
    hs = _list(lead.get('internal_handoffs'))
    if not hs:
        return 1.0
    h = hs[-1]
    if isinstance(h, dict) and (h.get('receiver') == role or h.get('sender') == role):
        return 1.35
    return 1.0


def _reserve_week(lead, obs, week, used_units):
    sw = lead.get('selection_week')
    if not isinstance(sw, (int, float)) or isinstance(sw, bool):
        return None
    sw = int(sw)
    if sw < week - 1 or sw > week + 4:
        return None
    open_map = _dict(obs.get('implementation_open'))
    need = _units(lead)
    pref = lead.get('launch_preference')
    order = [sw, sw + 1, sw + 2]
    if pref == 'flexible':
        # still prefer earliest: each delayed week costs 2700 yuan in delivery
        order = [sw, sw + 1, sw + 2]
    for st in order:
        if st < week + 1 or st > week + 4 or st > sw + 2:
            continue
        key = str(st)
        if key not in open_map:
            continue
        cap = _num(open_map[key], 0) - _num(used_units.get(st), 0)
        if cap >= need:
            return st
    return None


def _remaining_work(lead, week):
    n = 0
    if not lead.get('workshop_verified'):
        n += 2
    if lead.get('migration_request') == 'store_trial' and lead.get('pilot_result') is None:
        n += 2
    c = _dict(lead.get('committee'))
    n += sum(1 for r in ROLES if c.get(r) != 'support')
    if not _reserve_valid(lead, week) and lead.get('reserved_start_week') is None:
        n += 1
    return n


def _nurture_candidates(obs, week):
    leads = _dict(obs.get('leads'))
    cycle = _cycle_factor(obs, week)
    out = []
    for lid0, lead in leads.items():
        lid = str(lid0)
        if not isinstance(lead, dict):
            continue
        if lid in _S['delivery_status']:
            continue
        pending_until = int(_num(lead.get('pilot_pending_until'), 0))
        pilot_pending = (pending_until >= week and lead.get('pilot_result') is None)
        workshop_pending = (lid, 'workshop') in _S['submitted'] and not lead.get('workshop_verified')
        seg = lead.get('segment')
        value = _net_contract(lead) * _source_factor(lead)
        q = _quality(lead, obs, week, cycle)
        deadline = _deadline(lead, week)
        time_left = deadline - week
        if time_left < -1:
            continue
        work = _remaining_work(lead, week)
        # Feasibility of the full remaining qualification chain before the selection window.
        feas = 1.0 / (1.0 + 0.20 * max(0, work - max(1, time_left)))
        urgency = 1.0 + 0.18 * math.exp(-max(0, time_left) / 4.0)
        if week > 14:
            urgency *= 1.18
        maturity = _clamp(_num(lead.get('first_week'), week), 0, 30)
        age = week - maturity
        potential = (0.62 + 0.45 * q) * value * feas * urgency

        # During a pilot result wait, only an implementation reservation is allowed.
        if pilot_pending:
            if (lead.get('workshop_verified') and lead.get('reserved_start_week') is None
                    and not _done(lid, lead, 'reserve')):
                st = _reserve_week(lead, obs, week, {})
                if st is not None:
                    gain = potential * (0.16 + (0.06 if lead.get('launch_preference') == 'tight' else 0))
                    gain += 2200.0
                    out.append({'id': lid, 'action': 'reserve', 'start_week': int(st),
                                'gain': gain, 'fee': FEE['reserve'], 'hours': HOUR['reserve'],
                                'next_hours': 0, 'units': _units(lead), 'st_week': st,
                                'key': 'reserve'})
            continue

        # 1. Cheap diagnosis for newly visible, unqualified accounts.
        if (not _done(lid, lead, 'triage') and _lead_status(lead) == {} and week <= 12
                and time_left >= 2 and not workshop_pending):
            gain = potential * (0.040 + 0.020 * (1.0 - q)) + 900.0
            if age >= 3:
                gain *= 0.82
            out.append({'id': lid, 'action': 'triage', 'gain': gain, 'fee': FEE['triage'],
                        'hours': HOUR['triage'], 'next_hours': 0, 'key': 'triage'})

        # 2. Workshop is the key gate for pilot, implementation units and disclosed dates.
        if (not lead.get('workshop_verified') and not workshop_pending
                and not _done(lid, lead, 'workshop') and time_left >= 2 and week <= 17):
            # High engagement or old leads should skip the extra triage week.
            eng = _clamp(_num(lead.get('engagement'), 40), 0, 130)
            no_diag = _lead_status(lead) == {}
            direct = (eng >= 58 or age >= 3 or time_left <= 4 or week >= 10)
            mult = 0.29 + 0.13 * (1.0 - q)
            gain = potential * mult
            if no_diag and not direct:
                gain *= 0.68  # wait one week for the cheap diagnostic
            out.append({'id': lid, 'action': 'workshop', 'gain': gain, 'fee': FEE['workshop'],
                        'hours': HOUR['workshop'], 'next_hours': 0, 'key': 'workshop'})

        # 3. Pilot for disclosed store-trial or difficult integration.
        if (lead.get('workshop_verified') and lead.get('pilot_result') is None
                and not _done(lid, lead, 'pilot') and time_left >= 3 and week <= 16):
            dg = _lead_status(lead)
            integ = str(dg.get('integration', '')).lower()
            hard = any(s in integ for s in ('high', 'complex', 'hard', 'difficult', 'custom'))
            required = lead.get('migration_request') == 'store_trial'
            if required or (hard and q >= 0.38):
                gain = potential * (0.33 if required else 0.19)
                if time_left <= 3:
                    gain *= 0.72
                out.append({'id': lid, 'action': 'pilot', 'gain': gain, 'fee': FEE['pilot'],
                            'hours': HOUR['pilot'], 'next_hours': 2, 'key': 'pilot'})

        # 4. Role-specific supplemental evidence converts concerns / unconfirmed roles.
        if week <= 17 and time_left >= 2:
            committee = _dict(lead.get('committee'))
            t = _touches(lead)
            for role in ROLES:
                if committee.get(role) == 'support':
                    continue
                bkey = 'brief_' + role
                if _done(lid, lead, bkey) or _num(t.get(bkey), 0) > 0:
                    continue
                if (lid, bkey) in _S['submitted']:
                    continue
                ev = ROLE_EVIDENCE[role]
                if role == 'finance' and lead.get('migration_request') == 'documents':
                    ev = 'worksheet'
                role_mult = ROLE_WEIGHT[role] * _handoff_bonus(lead, role)
                if committee.get(role) == 'concern':
                    role_mult *= 1.25
                elif role not in committee:
                    role_mult *= 0.92
                gain = potential * (0.085 + 0.035 * (1.0 - q)) * role_mult
                out.append({'id': lid, 'action': 'brief', 'role': role, 'evidence': ev,
                            'gain': gain, 'fee': FEE['brief'], 'hours': HOUR['brief'],
                            'next_hours': 0, 'key': bkey})

        # 5. Lock implementation capacity in a usable selection-window week.
        if (lead.get('workshop_verified') and lead.get('reserved_start_week') is None
                and not _done(lid, lead, 'reserve')):
            st = _reserve_week(lead, obs, week, {})
            if st is not None:
                open_map = _dict(obs.get('implementation_open'))
                cap = _num(open_map.get(str(st)), 99)
                need = _units(lead)
                scarcity = _clamp((need + 3.0 - cap) / (need + 3.0), 0.0, 0.7)
                gain = potential * (0.30 + 0.30 * scarcity)
                if lead.get('launch_preference') == 'tight':
                    gain += potential * 0.16 + 4500.0
                gain += 2700.0 * (st - int(_num(lead.get('selection_week'), st)))
                out.append({'id': lid, 'action': 'reserve', 'start_week': int(st),
                            'gain': gain, 'fee': FEE['reserve'], 'hours': HOUR['reserve'],
                            'next_hours': 0, 'units': need, 'st_week': st, 'key': 'reserve'})
    return out


def _choose_nurture(obs, week, remaining, weekly_cap=None):
    cands = _nurture_candidates(obs, week)
    # Expected marginal profit per unit of scarce money / sales capacity.
    for c in cands:
        denom = c['fee'] + 1700.0 * c['hours'] + 900.0 * c['next_hours']
        c['density'] = c['gain'] / max(1.0, denom)
        if c['action'] == 'reserve':
            c['density'] *= 1.05
        if week >= 14 and c['action'] == 'triage':
            c['density'] *= 0.5
    cands.sort(key=lambda c: (-c['density'], -c['gain'], c['id']))
    # A finite 18-week wallet: pace commitments so late qualification and
    # capacity reservations remain affordable.
    weeks_left = max(1, 19 - week)
    if weekly_cap is None:
        front = 1.30 if week <= 9 else (1.15 if week <= 13 else 1.0)
        weekly_cap = max(9000.0, remaining / weeks_left * front)
    # Sales work gets only part of the joint weekly allowance; the rest is
    # reserved for one content campaign while acquisition still has value.
    share = 0.75 if week <= 14 else 0.92
    budget = min(weekly_cap * share, remaining)
    hours = max(0, int(_num(obs.get('available_sales_hours'), 0)))
    next_hours = max(0, int(_num(obs.get('next_week_sales_hours'), 0)))
    used = set()
    used_units = defaultdict(float)
    chosen = []
    for c in cands:
        if c['id'] in used:
            continue
        if c['gain'] < (1.10 if c['action'] in ('triage', 'brief', 'reserve') else 1.25) * c['fee']:
            continue
        if c['fee'] > budget or c['hours'] > hours or c['next_hours'] > next_hours:
            continue
        if c['action'] == 'reserve':
            st = c['st_week']
            cap = _num(_dict(obs.get('implementation_open')).get(str(st)), 0)
            if cap - used_units[st] < c['units']:
                continue
            used_units[st] += c['units']
        chosen.append(c)
        used.add(c['id'])
        budget -= c['fee']
        hours -= c['hours']
        next_hours -= c['next_hours']
        if hours <= 0 and next_hours <= 0:
            break
    actions = []
    for c in chosen:
        a = {'id': c['id'], 'action': c['action']}
        if c['action'] == 'brief':
            a['role'] = c['role']
            a['evidence'] = c['evidence']
        elif c['action'] == 'reserve':
            a['start_week'] = int(c['start_week'])
        actions.append(a)
    keys = [(c['id'], c['key']) for c in chosen]
    return actions, sum(c['fee'] for c in chosen), keys


# ---------- campaign selection ----------
def _campaign_context(obs, week, seg, role, ev, ch, bid):
    media = _dict(_dict(obs.get('media')).get(ch))
    market = _dict(_dict(obs.get('market')).get(seg))
    pulse = _dict(obs.get('pipeline_pulse'))
    cover = _dict(obs.get('partner_coverage'))
    comp = _dict(_dict(obs.get('competitor')).get(seg))
    cycle = _cycle_factor(obs, week)
    attention = _clamp(_num(media.get('attention_index'), 100), 45, 190)
    heat = _clamp(_num(market.get(role), 100), 45, 190)
    pp = _clamp(_num(pulse.get(seg), 100), 45, 190)
    pc = _clamp(_num(cover.get(seg), 100), 45, 190)
    copy = _clamp(_num(comp.get('copy_index'), 100), 45, 190)
    bundle = _clamp(_num(comp.get('bundle_index'), 100), 45, 190)
    matched = (ROLE_EVIDENCE.get(role) == ev)
    match_mult = 1.32 if matched else 0.80
    saturation = _clamp(1.0 - 0.70 * len(_S['seen_leads']) / 81.0, 0.30, 1.0)
    saturation2 = _clamp(1.0 - 0.35 * _S['total_new_accounts'] / 81.0, 0.50, 1.0)
    # Log expected number of new, reachable CRM accounts at index 100.
    lb = math.log(3.2)
    lb += 0.95 * math.log(attention / 100.0)
    lb += 0.85 * math.log(heat / 100.0)
    lb += 0.55 * math.log(pp / 100.0)
    lb += 0.35 * (cycle - 1.0)
    lb -= 0.45 * math.log(copy / 100.0)
    lb -= 0.22 * math.log(bundle / 100.0)
    lb += math.log(CHANNEL_PRIOR[ch])
    lb += math.log(match_mult)
    lb += math.log(RELEVANCE.get((seg, role, ev), 0.93))
    lb += math.log(saturation * saturation2)
    if ch == 'partner':
        lb += 0.65 * math.log(pc / 100.0)
    elif ch == 'clinic':
        lb += 0.12 * math.log(pp / 100.0)
    keys = ('seg:' + seg, 'role:' + role, 'ev:' + ev, 'ch:' + ch,
            'match:' + str(matched), 'segrole:' + seg + ':' + role,
            'rolev:' + role + ':' + ev, 'segev:' + seg + ':' + ev)
    combo = (seg, role, ev, ch)
    return {'logbase': lb, 'keys': keys, 'combo': combo, 'attention': attention,
            'heat': heat, 'pulse': pp, 'cover': pc, 'copy': copy, 'bundle': bundle,
            'cycle': cycle, 'matched': matched, 'seg': seg, 'role': role, 'ev': ev, 'ch': ch,
            'bid': bid}


def _pipeline_support_bonus(obs, week, seg, role, ev):
    # A campaign can also add a contact / evidence touch to already known accounts.
    total = 0.0
    for lid, lead in _dict(obs.get('leads')).items():
        if not isinstance(lead, dict) or lead.get('segment') != seg:
            continue
        if str(lid) in _S['delivery_status']:
            continue
        deadline = _deadline(lead, week)
        if deadline < week + 1:
            continue
        c = _dict(lead.get('committee'))
        if c.get(role) == 'support':
            continue
        if _done(str(lid), lead, 'brief_' + role):
            continue
        v = _net_contract(lead) * _quality(lead, obs, week, _cycle_factor(obs, week))
        w = 1.0
        if c.get(role) == 'concern':
            w = 1.25
        if _handoff_bonus(lead, role) > 1.0:
            w *= 1.2
        if ROLE_EVIDENCE[role] == ev:
            w *= 1.25
        total += w * v
    return total


def _choose_campaign(obs, week, left_budget, weekly_cap=None):
    if week > 12 or left_budget < 7900:
        return None
    media_all = _dict(obs.get('media'))
    t = 1 + len(_S['reports'])
    best = None
    # Mild uncertainty bonus avoids collapsing onto one noisy early combination.
    for seg in SEGMENTS:
        for role in ROLES:
            for ev in EVIDENCE:
                for ch in CHANNELS:
                    base = BASE_FEE[ch]
                    if left_budget < base + 1:
                        continue
                    media = _dict(media_all.get(ch))
                    ref = _clamp(_num(media.get('reference_yuan'), 4000), 500, 30000)
                    maxbid = min(_S['threshold_ratio'] * ref + 500.0, left_budget - base, max(0.0, (weekly_cap or 1e9) * 0.92 - base))
                    if maxbid < 0.85 * ref:
                        bid = 0.0
                        pwin = 0.0
                    else:
                        bid = maxbid
                        exp_thr = _S['threshold_ratio'] * ref
                        pwin = _clamp((bid - exp_thr) / max(800.0, 0.20 * ref) + 0.42, 0.05, 0.95)
                    ctx = _campaign_context(obs, week, seg, role, ev, ch, bid)
                    logyield = ctx['logbase'] + sum(_S['theta'][k] for k in ctx['keys'])
                    base_yield = _safe_exp(logyield)
                    bmult = _clamp(_S['boost_factor'] - 1.0, 0.15, 1.8)
                    boost_yield = base_yield * (1.0 + bmult * pwin)
                    # Expected incremental contribution of a selectively qualified new account.
                    lead_value = (_net_contract({'segment': seg, 'stores': 14}) * 0.25
                                  * SEGMENT_QUALITY[seg] * CHANNEL_QUALITY[ch])
                    if ctx['matched']:
                        lead_value *= 1.12
                    gross = boost_yield * lead_value
                    existing = 0.13 * _pipeline_support_bonus(obs, week, seg, role, ev)
                    expected_boost_cost = _S['threshold_ratio'] * ref * pwin
                    cost = base + expected_boost_cost
                    # If the boost is not worth its clearing price, submit a zero bid.
                    marginal = base_yield * bmult * pwin * lead_value
                    if bid > 0 and marginal < 0.45 * expected_boost_cost:
                        bid = 0.0
                        pwin = 0.0
                        cost = base
                        gross = base_yield * lead_value
                    saturation_penalty = 1.0 - 0.14 * max(0, week - 10)
                    score = (gross + existing) * max(0.35, saturation_penalty) - cost
                    n = _S['ncombo'][(seg, role, ev, ch)]
                    score += 0.075 * base_yield * lead_value * math.sqrt(math.log(t + 1) / (n + 1.0))
                    score += 70.0 * (1.0 / (1.0 + n))
                    if best is None or score > best[0]:
                        best = (score, seg, role, ev, ch, int(bid), ctx, cost)
    if best is None or best[0] < -500.0:
        return None
    score, seg, role, ev, ch, bid, ctx, cost = best
    # Budget pacing: avoid committing an expensive boost when projected value is thin.
    rem = _num(obs.get('remaining_yuan'), left_budget)
    weeks_left = max(1, 19 - week)
    if weekly_cap is not None:
        cap = max(9500.0, weekly_cap * 0.95)
        if base + int(bid) > cap or base + int(bid) > left_budget:
            bid = 0
            cost = BASE_FEE[ch]
    if base + int(bid) > left_budget:
        bid = 0
        cost = BASE_FEE[ch]
    if bid > 0 and BASE_FEE[ch] + bid + 300 > left_budget:
        bid = max(0, int(left_budget - BASE_FEE[ch] - 300))
    camp = {'segment': seg, 'role': role, 'evidence': ev, 'channel': ch, 'bid_yuan': int(bid)}
    ctx['bid'] = int(bid)
    ctx['ref'] = float(ref)
    _S['campaigns'][week] = ctx
    return camp


# ---------- entry point ----------
def _decide(obs):
    if not isinstance(obs, dict):
        return {}
    _update(obs)
    week = int(_num(obs.get('week'), 1))
    if week > 18:
        return {}
    remaining = _num(obs.get('remaining_yuan'), 0)
    weeks_left = max(1, 19 - week)
    # Flat-ish commitment pace with a modest early front-load. Keep a minimum
    # wallet for the remaining decision rounds (qualification/reservations).
    flat = 15000.0 if week <= 9 else (14000.0 if week <= 14 else 11000.0)
    # Adapt to observed commercial traction: weak receipts and weak campaign
    # response mean preserve the wallet; strong receipts justify acceleration.
    signed = sum(1 for st in _S['delivery_status'].values() if st in ('signed', 'accepted'))
    accepted = sum(1 for st in _S['delivery_status'].values() if st == 'accepted')
    avg_yield = (sum(r['new'] for r in _S['reports']) / max(1, len(_S['reports'])))
    if week >= 8:
        if accepted >= 2 or signed >= 4:
            flat *= 1.18
    if remaining < 40000:
        flat = min(flat, remaining / max(1.0, weeks_left - 1.0) * 1.25)
    reserve = 7200.0 * max(0, weeks_left - 2)
    weekly_cap = min(remaining, flat, max(7000.0, remaining - reserve))
    nurture, spent, submitted_keys = _choose_nurture(obs, week, remaining, weekly_cap)
    left = remaining - spent
    floor = 0.0
    if week <= 11:
        floor = min(4000.0, max(0.0, (12 - week) * 350.0))
    camp = _choose_campaign(obs, week, max(0.0, left - floor), weekly_cap)
    # Joint cap: validation counts the campaign's full bid ceiling.
    if camp is not None and BASE_FEE[camp['channel']] + camp['bid_yuan'] + spent > weekly_cap:
        camp['bid_yuan'] = max(0, int(weekly_cap - BASE_FEE[camp['channel']] - spent))
        _S['campaigns'][week]['bid'] = int(camp['bid_yuan'])
    # Hard final check against the current opening wallet. Drop the campaign
    # first, since follow-ups usually protect already incurred acquisition.
    if camp is not None:
        commitment = BASE_FEE[camp['channel']] + camp['bid_yuan'] + spent
        if commitment > remaining:
            bid = int(max(0, remaining - BASE_FEE[camp['channel']] - spent))
            if bid < camp['bid_yuan']:
                camp['bid_yuan'] = bid
                _S['campaigns'][week]['bid'] = bid
            if BASE_FEE[camp['channel']] + bid + spent > remaining:
                camp = None
                _S['campaigns'].pop(week, None)
    while nurture and sum(FEE[a['action']] for a in nurture) > remaining:
        nurture.pop()
    action = {}
    if camp is not None:
        action['campaign'] = camp
    if nurture:
        action['nurture'] = nurture
    # Final local legality check; returning an empty action is always valid.
    total = sum(FEE[a['action']] for a in nurture)
    hours = sum(HOUR[a['action']] for a in nurture)
    next_hours = sum(2 for a in nurture if a['action'] == 'pilot')
    ok = (total <= remaining + 1e-6 and hours <= _num(obs.get('available_sales_hours'), 0)
          and next_hours <= _num(obs.get('next_week_sales_hours'), 0))
    if camp is not None:
        ok = ok and (BASE_FEE[camp['channel']] + camp['bid_yuan'] + total <= remaining + 1e-6)
    ids = [a['id'] for a in nurture]
    ok = ok and len(ids) == len(set(ids)) and all(i in _dict(obs.get('leads')) for i in ids)
    # Explicit final check of every work-order precondition and implementation
    # slot. Any failure removes only the offending orders.
    leads = _dict(obs.get('leads'))
    open_map = _dict(obs.get('implementation_open'))
    used_units = defaultdict(float)
    good = []
    for a in nurture:
        L = _dict(leads.get(a['id']))
        key = a['action'] if a['action'] != 'brief' else 'brief_' + str(a.get('role'))
        if _num(_touches(L).get(key), 0) > 0 or (a['id'], key) in _S['submitted'] and False:
            continue
        if a['action'] == 'pilot':
            pending = int(_num(L.get('pilot_pending_until'), 0))
            if not L.get('workshop_verified') or pending >= week or L.get('pilot_result') is not None:
                continue
        elif a['action'] == 'reserve':
            st = int(_num(a.get('start_week'), 0))
            need = _units(L)
            if (not L.get('workshop_verified') or st < week + 1 or st > week + 4
                    or str(st) not in open_map
                    or _num(open_map[str(st)], 0) - used_units[st] < need):
                continue
            used_units[st] += need
        elif a['action'] == 'workshop':
            if L.get('workshop_verified'):
                continue
        elif a['action'] == 'brief':
            if a.get('role') not in ROLES or a.get('evidence') not in EVIDENCE:
                continue
        good.append(a)
    if len(good) != len(nurture):
        nurture = good
        action['nurture'] = nurture if nurture else []
        if not nurture:
            action.pop('nurture', None)
        total = sum(FEE[a['action']] for a in nurture)
        hours = sum(HOUR[a['action']] for a in nurture)
        next_hours = sum(2 for a in nurture if a['action'] == 'pilot')
        ok = (total <= remaining + 1e-6 and hours <= _num(obs.get('available_sales_hours'), 0)
              and next_hours <= _num(obs.get('next_week_sales_hours'), 0))
        if camp is not None:
            ok = ok and BASE_FEE[camp['channel']] + camp['bid_yuan'] + total <= remaining + 1e-6
    if ok:
        for a in nurture:
            key = a['action'] if a['action'] != 'brief' else 'brief_' + str(a.get('role'))
            _S['submitted'].add((a['id'], key))
        return action
    # If final validation failed, retain only the submitted keys for orders
    # that were actually accepted in the returned action.
    fallback = nurture if nurture and total <= remaining else []
    if fallback:
        for a in fallback:
            key = a['action'] if a['action'] != 'brief' else 'brief_' + str(a.get('role'))
            _S['submitted'].add((a['id'], key))
    return {'nurture': fallback} if fallback else {}


def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        # Never allow a malformed decision to invalidate the whole market run.
        return {}
