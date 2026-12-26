import json
from collections import defaultdict

SEGMENTS = ('fast', 'dining', 'franchise')
ROLES = ('store', 'hq', 'finance')
CHANNELS = {'trade': 7800, 'clinic': 11500, 'partner': 9800}
BASE_FEE = {'fast': 22000, 'dining': 34000, 'franchise': 48500}
BASE_COST = {'fast': 8500, 'dining': 12800, 'franchise': 17300}
ACCESS_COST = 5300
DELAY_COST = 2700
FAIL_FACTOR = 0.57

COSTS = {'triage': 1100, 'workshop': 5200, 'pilot': 13500, 'brief': 2800, 'reserve': 3800}
HOURS = {'triage': 1, 'workshop': 2, 'pilot': 3, 'brief': 1, 'reserve': 1}
TOTAL_ACCOUNTS_PER_SEGMENT = 27
LAST_DECISION_WEEK = 18
LAST_CAMPAIGN_WEEK = 16
CAMPAIGN_SPEND_CAP = 180000

_STATE = {}


def _new_state(obs):
    _STATE.clear()
    _STATE.update({
        'run_round': obs.get('round'),
        'last_week': 0,
        'seen': {seg: set() for seg in SEGMENTS},
        'camp_stats': {seg: {'n': 0, 'new': 0, 'spend': 0} for seg in SEGMENTS},
        'campaign_spend': 0,
        'campaign_count': 0,
        'closed_ids': set(),
    })


def _ensure_state(obs):
    week = int(obs.get('week') or 1)
    rnd = obs.get('round')
    if (not _STATE or week <= int(_STATE.get('last_week', 0))):
        _new_state(obs)


def _leads(obs):
    raw = obs.get('leads') or {}
    out = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict):
                out.append((str(k), v))
    elif isinstance(raw, list):
        for i, v in enumerate(raw):
            if isinstance(v, dict):
                out.append((str(v.get('id', i)), v))
    return out


def _touches(lead):
    t = lead.get('touches') or {}
    return t if isinstance(t, dict) else {}


def _pilot_pending(lead, week):
    until = lead.get('pilot_pending_until')
    return isinstance(until, int) and until >= week


def _margin(lead):
    seg = lead.get('segment') or 'fast'
    stores = int(lead.get('stores') or 1)
    return (BASE_FEE.get(seg, 22000) + 900 * stores
            - BASE_COST.get(seg, 8500) - ACCESS_COST)


def _units(lead):
    u = lead.get('implementation_units')
    if isinstance(u, int) and u > 0:
        return u
    stores = int(lead.get('stores') or 1)
    return max(1, min(10, (stores + 1) // 2))


def _quality(lead, week):
    """Heuristic probability-ish score that the account signs and passes."""
    seg = lead.get('segment') or 'fast'
    score = 0.18
    score += {'fast': 0.03, 'dining': 0.06, 'franchise': 0.09}.get(seg, 0.03)

    margin = _margin(lead)
    if margin > 0:
        score += min(0.25, margin / 120000.0)

    committee = lead.get('committee') or {}
    for role in ROLES:
        v = committee.get(role)
        if v == 'support':
            score += 0.10
        elif v == 'concern':
            score -= 0.06
        elif v == 'unconfirmed':
            score += 0.02

    if lead.get('renewal_signal') == 'reported_offer':
        score += 0.10

    if lead.get('workshop_verified'):
        score += 0.12

    pr = lead.get('pilot_result')
    if pr == 'passed':
        score += 0.15
    elif pr == 'blocked':
        score -= 0.30

    diag = lead.get('diagnostic') or {}
    stage = str(diag.get('stage') or '').lower()
    if stage in ('hot', 'ready', 'decision', 'intent', 'qualified', 'evaluating',
                 'considering', 'interested', 'warm'):
        score += 0.08
    elif stage in ('cold', 'dormant', 'lost', 'nurture', 'unqualified'):
        score -= 0.10

    dw = diag.get('decision_in_weeks')
    if isinstance(dw, int):
        if dw <= 2:
            score += 0.08
        elif dw <= 4:
            score += 0.04
        elif dw > 10:
            score -= 0.03

    eng = int(lead.get('engagement') or 0)
    if eng >= 3:
        score += 0.08
    elif eng >= 2:
        score += 0.04
    elif eng <= 0:
        score -= 0.04

    if lead.get('selection_week') is not None:
        score += 0.04
    if lead.get('internal_handoffs'):
        score += 0.03

    return max(0.0, min(1.0, score))


def _can_triage(lead, week):
    t = _touches(lead)
    if int(t.get('triage', 0) or 0) > 0:
        return False
    if lead.get('diagnostic') is not None:
        return False
    if lead.get('workshop_verified'):
        return False
    if _pilot_pending(lead, week):
        return False
    if int(t.get('workshop', 0) or 0) > 0:
        return False
    return True


def _can_workshop(lead, week):
    t = _touches(lead)
    if lead.get('workshop_verified'):
        return False
    if int(t.get('workshop', 0) or 0) > 0:
        return False
    if int(t.get('triage', 0) or 0) > 0 and lead.get('diagnostic') is None:
        return False
    if _pilot_pending(lead, week):
        return False
    if lead.get('pilot_result') == 'blocked':
        return False
    return True


def _can_pilot(lead, week):
    t = _touches(lead)
    if not lead.get('workshop_verified'):
        return False
    if int(t.get('pilot', 0) or 0) > 0:
        return False
    if lead.get('pilot_result') in ('blocked', 'passed'):
        return False
    if _pilot_pending(lead, week):
        return False
    return True


def _can_reserve(lead):
    t = _touches(lead)
    if not lead.get('workshop_verified'):
        return False
    if int(t.get('reserve', 0) or 0) > 0:
        return False
    if lead.get('reserved_start_week') is not None:
        return False
    if lead.get('pilot_result') == 'blocked':
        return False
    return True


def _best_slot(obs, lead, units, capacity):
    week = int(obs.get('week') or 1)
    sel = lead.get('selection_week')
    if not isinstance(sel, int) or sel < week:
        return None
    lo = max(week + 1, sel)
    hi = min(week + 4, sel + 2)
    if lo > hi:
        return None
    for w in range(lo, hi + 1):
        cap = int(capacity.get(str(w), capacity.get(w, 0)) or 0)
        if cap >= units:
            return w
    return None


def _choose_channel(obs, segment, budget):
    media = obs.get('media') or {}
    coverage = float((obs.get('partner_coverage') or {}).get(segment, 100) or 100)
    best_ch = 'trade'
    best = -1.0
    for ch, fee in CHANNELS.items():
        if fee > budget:
            continue
        md = media.get(ch) or {}
        att = max(0.1, float(md.get('attention_index', 100) or 100) / 100.0)
        if ch == 'trade':
            prior = 1.0
        elif ch == 'clinic':
            prior = 1.25
        else:
            prior = 1.10 * (0.65 + 0.35 * coverage / 100.0)
        eff = att * prior / max(fee, 1)
        if eff > best:
            best = eff
            best_ch = ch
    return best_ch


def _choose_campaign(obs, week, remaining, state):
    if week > LAST_CAMPAIGN_WEEK or remaining <= 0:
        return None
    if state.get('campaign_spend', 0) >= CAMPAIGN_SPEND_CAP:
        return None

    market = obs.get('market') or {}
    pulse = obs.get('pipeline_pulse') or {}
    competitor = obs.get('competitor') or {}
    cycle = obs.get('category_cycle')
    cycle_factor = 1.0
    if isinstance(cycle, dict):
        try:
            cycle_factor = max(0.75, min(1.25, float(cycle.get('index', 100)) / 100.0))
        except Exception:
            cycle_factor = 1.0

    leads = _leads(obs)
    active_by_seg = {s: [] for s in SEGMENTS}
    for cid, lead in leads:
        seg = lead.get('segment')
        if seg in active_by_seg and cid not in state.get('closed_ids', set()):
            active_by_seg[seg].append(lead)

    scores = {}
    for seg in SEGMENTS:
        m = market.get(seg) or {}
        heat = sum(float(m.get(r, 100) or 100) for r in ROLES) / 300.0
        heat = max(0.35, heat)
        pulse_v = max(0.35, float(pulse.get(seg, 100) or 100) / 100.0)
        cp = competitor.get(seg) or {}
        bundle = float(cp.get('bundle_index', 100) or 100) / 100.0
        copy = float(cp.get('copy_index', 100) or 100) / 100.0
        comp = max(0.55, 1.15 - 0.10 * bundle - 0.05 * copy)

        known = active_by_seg[seg]
        if known:
            avg_stores = sum(int(x.get('stores') or 1) for x in known) / float(len(known))
        else:
            avg_stores = 5.0
        margin = BASE_FEE[seg] + 900.0 * avg_stores - BASE_COST[seg] - ACCESS_COST
        margin = max(1000.0, margin)

        st = state['camp_stats'][seg]
        yield_est = (st['new'] + 2.0) / (st['n'] + 1.0)
        seen_n = len(state['seen'][seg])
        if seen_n >= TOTAL_ACCOUNTS_PER_SEGMENT:
            scores[seg] = 0.0
            continue
        sat = max(0.0, (TOTAL_ACCOUNTS_PER_SEGMENT - seen_n) / float(TOTAL_ACCOUNTS_PER_SEGMENT)) ** 0.7
        expected_new = yield_est * sat
        scores[seg] = margin * expected_new * heat * pulse_v * comp * cycle_factor

    segment = max(SEGMENTS, key=lambda s: scores.get(s, -1.0))
    if scores.get(segment, -1.0) <= 0:
        return None

    m = market.get(segment) or {}
    role_prior = {'store': 0.98, 'hq': 1.02, 'finance': 1.0}
    role = max(ROLES, key=lambda r: float(m.get(r, 100) or 100) * role_prior[r])
    evidence = {'store': 'demo', 'hq': 'case', 'finance': 'worksheet'}.get(role, 'case')
    weeks_left = max(0, LAST_DECISION_WEEK - week)
    followup_floor = 4000 * weeks_left
    avail = remaining - followup_floor
    if avail <= 0:
        return None
    channel = _choose_channel(obs, segment, avail)
    fee = CHANNELS.get(channel, 7800)

    bid = 100 if avail >= fee + 100 else 0
    total = fee + bid
    if total > avail:
        return None
    if state.get('campaign_spend', 0) + total > CAMPAIGN_SPEND_CAP:
        return None

    if scores.get(segment, 0.0) < fee * 1.2:
        return None

    return {'segment': segment, 'role': role, 'evidence': evidence,
            'channel': channel, 'bid_yuan': int(bid)}

def _brief_target(lead):
    t = _touches(lead)
    comm = lead.get('committee') or {}
    declared = lead.get('declared_role')
    # First address explicit concerns.
    for r in ROLES:
        if comm.get(r) == 'concern' and int(t.get('brief_' + r, 0) or 0) == 0:
            return r
    # Then the declared role if not yet supportive.
    if declared in ROLES and comm.get(declared) != 'support':
        if int(t.get('brief_' + declared, 0) or 0) == 0:
            return declared
    # Then any role not yet known to support.
    for r in ROLES:
        if comm.get(r) in (None, 'unconfirmed'):
            if int(t.get('brief_' + r, 0) or 0) == 0:
                return r
    return None


def decide(observation):
    obs = observation or {}
    _ensure_state(obs)
    week = int(obs.get('week') or 1)
    _STATE['last_week'] = max(int(_STATE.get('last_week', 0)), week)
    if week > LAST_DECISION_WEEK:
        return {}

    # Update closed accounts.
    for d in (obs.get('deliveries') or []):
        try:
            if d.get('status') in ('signed', 'accepted', 'terminated', 'lost'):
                _STATE['closed_ids'].add(str(d.get('id')))
        except Exception:
            pass

    # Update seen-account sets and campaign report statistics.
    leads = _leads(obs)
    for cid, lead in leads:
        seg = lead.get('segment')
        if seg in SEGMENTS:
            _STATE['seen'][seg].add(cid)

    for rep in (obs.get('reports') or []):
        try:
            seg = rep.get('segment')
            if seg in _STATE['camp_stats']:
                st = _STATE['camp_stats'][seg]
                st['n'] += 1
                st['new'] += int(rep.get('new_crm_accounts') or 0)
                st['spend'] += int(rep.get('paid_yuan') or 0)
        except Exception:
            pass

    remaining = int(obs.get('remaining_yuan') or 0)
    hours = int(obs.get('available_sales_hours') or 0)
    next_hours = int(obs.get('next_week_sales_hours') or 0)

    action = {}
    budget = remaining
    hours_left = hours

    # Campaign first, but leave follow-up budget.
    campaign = _choose_campaign(obs, week, budget, _STATE)
    if campaign:
        fee = CHANNELS.get(campaign['channel'], 7800)
        total = fee + int(campaign['bid_yuan'])
        action['campaign'] = campaign
        budget -= total
        hours_left = hours  # campaign does not consume sales hours
        _STATE['campaign_spend'] = int(_STATE.get('campaign_spend', 0)) + total
        _STATE['campaign_count'] = int(_STATE.get('campaign_count', 0)) + 1

    # Prepare ranked leads.
    ranked = []
    for cid, lead in leads:
        if cid in _STATE.get('closed_ids', set()):
            continue
        q = _quality(lead, week)
        margin = _margin(lead)
        ranked.append((q * max(margin, 0), q, margin, cid, lead))
    ranked.sort(key=lambda x: (-x[0], -x[1], x[3]))

    used = set()
    nurture = []

    def add(cid, lead, entry, cost, h):
        nonlocal budget, hours_left
        if cid in used:
            return False
        if cost > budget or h > hours_left:
            return False
        if entry['action'] == 'pilot' and next_hours < 2:
            return False
        nurture.append(entry)
        used.add(cid)
        budget -= cost
        hours_left -= h
        return True

    # Local implementation capacity copy; never mutate the observation.
    capacity = {}
    for k, v in (obs.get('implementation_open') or {}).items():
        try:
            capacity[str(k)] = int(v)
        except Exception:
            pass

    # 1. Reserve implementation slots for workshop-verified, near-term decisions.
    reserve_count = 0
    for _, q, margin, cid, lead in ranked:
        if reserve_count >= 2:
            break
        if cid in used or not _can_reserve(lead):
            continue
        sel = lead.get('selection_week')
        if not isinstance(sel, int) or sel < week or sel > week + 4:
            continue
        strong = (q >= 0.40 or (margin >= 25000 and q >= 0.32)
                  or (lead.get('renewal_signal') == 'reported_offer' and q >= 0.30)
                  or lead.get('pilot_result') == 'passed')
        if not strong:
            continue
        units = _units(lead)
        slot = _best_slot(obs, lead, units, capacity)
        if slot is None:
            continue
        key = str(slot)
        if int(capacity.get(key, 0)) < units:
            continue
        if add(cid, lead, {'id': cid, 'action': 'reserve', 'start_week': int(slot)},
               COSTS['reserve'], HOURS['reserve']):
            reserve_count += 1
            capacity[key] = int(capacity.get(key, 0)) - units

    # 2. Pilot only for high-value, workshop-verified leads with a real trial need.
    pilot_count = 0
    for _, q, margin, cid, lead in ranked:
        if pilot_count >= 1:
            break
        if cid in used or not _can_pilot(lead, week):
            continue
        if margin < 18000 or q < 0.48:
            continue
        mig = lead.get('migration_request')
        if mig != 'store_trial' and not (q >= 0.72 and margin >= 26000
                                          and lead.get('renewal_signal') == 'reported_offer'):
            continue
        sel = lead.get('selection_week')
        if isinstance(sel, int) and sel <= week + 2:
            continue
        if add(cid, lead, {'id': cid, 'action': 'pilot'},
               COSTS['pilot'], HOURS['pilot']):
            pilot_count += 1

    # 3. Workshop for qualified or strongly signaled leads.
    workshop_count = 0
    for _, q, margin, cid, lead in ranked:
        if workshop_count >= 2:
            break
        if cid in used or not _can_workshop(lead, week):
            continue
        if _pilot_pending(lead, week):
            continue
        if lead.get('pilot_result') == 'blocked':
            continue
        diag = lead.get('diagnostic') or {}
        triaged = lead.get('diagnostic') is not None
        if triaged:
            if q < 0.36:
                continue
            stage = str(diag.get('stage') or '').lower()
            if stage in ('cold', 'dormant', 'lost', 'unqualified') and q < 0.50:
                continue
        else:
            committee = lead.get('committee') or {}
            supports = sum(1 for r in ROLES if committee.get(r) == 'support')
            strong = (supports >= 1 or int(lead.get('engagement') or 0) >= 2
                      or lead.get('renewal_signal') == 'reported_offer'
                      or lead.get('selection_week') is not None
                      or bool(lead.get('internal_handoffs')))
            if not strong or q < 0.48:
                continue
        if margin < 14000:
            continue
        seg = lead.get('segment') or 'fast'
        if seg == 'fast' and margin < 16000 and q < 0.55:
            continue
        if margin < 18000 and q < 0.50:
            continue
        if add(cid, lead, {'id': cid, 'action': 'workshop'},
               COSTS['workshop'], HOURS['workshop']):
            workshop_count += 1

    # 4. Triage unknown leads; cheap information gathering.
    triage_count = 0
    for _, q, margin, cid, lead in ranked:
        if triage_count >= 3:
            break
        if cid in used or not _can_triage(lead, week):
            continue
        if q < 0.18 or margin < 10000:
            continue
        if add(cid, lead, {'id': cid, 'action': 'triage'},
               COSTS['triage'], HOURS['triage']):
            triage_count += 1

    # 5. Brief: one high-value role-gap touch per week.
    brief_count = 0
    for _, q, margin, cid, lead in ranked:
        if brief_count >= 1:
            break
        if cid in used:
            continue
        if _pilot_pending(lead, week):
            continue
        if lead.get('pilot_result') == 'blocked':
            continue
        t = _touches(lead)
        if int(t.get('workshop', 0) or 0) > 0 and not lead.get('workshop_verified'):
            continue
        if int(t.get('triage', 0) or 0) > 0 and lead.get('diagnostic') is None:
            continue
        if margin < 18000 and q < 0.60:
            continue
        if q < 0.38:
            continue
        role = _brief_target(lead)
        if role is None:
            continue
        evidence = {'store': 'demo', 'hq': 'case', 'finance': 'worksheet'}.get(role, 'case')
        if add(cid, lead, {'id': cid, 'action': 'brief', 'role': role, 'evidence': evidence},
               COSTS['brief'], HOURS['brief']):
            brief_count += 1

    if nurture:
        action['nurture'] = nurture
    return action
