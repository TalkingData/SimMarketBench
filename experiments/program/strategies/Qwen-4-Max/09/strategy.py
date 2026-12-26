"""Hexu chain-restaurant acquisition policy, operating weeks 1-18.

Standard library only; no file/network/subprocess access. Process memory holds
the openings of the current operating record.
"""

REV_BASE = {'fast': 22000, 'dining': 34000, 'franchise': 48500}
DEL_BASE = {'fast': 8500, 'dining': 12800, 'franchise': 17300}
CH_BASE = {'trade': 7800, 'clinic': 11500, 'partner': 9800}
FEE = {'triage': 1100, 'workshop': 5200, 'pilot': 13500, 'brief': 2800, 'reserve': 3800}
UNIT = {'triage': 1, 'workshop': 2, 'pilot': 3, 'brief': 1, 'reserve': 1}
SEGS = ('fast', 'dining', 'franchise')
ROLES = ('store', 'hq', 'finance')
EVIDS = ('case', 'demo', 'worksheet')
CHANS = ('trade', 'clinic', 'partner')
ROLE_EV = {'store': 'demo', 'hq': 'case', 'finance': 'worksheet'}
SEG_W = {'fast': 0.55, 'dining': 0.85, 'franchise': 1.0}
LAST_WEEK = 18
MAX_SEL = 22
MAX_START = 22
BUDGET0 = 260000


def _isint(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _int(v, d=0):
    try:
        if isinstance(v, bool) or v is None:
            return d
        return int(v)
    except Exception:
        return d


def _num(v, d=0.0):
    try:
        if isinstance(v, bool) or v is None:
            return d
        return float(v)
    except Exception:
        return d


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


class _State(object):
    def __init__(self):
        self.reset()

    def reset(self):
        self.last_week = 0
        self.last_action = {}
        self.signed = {}
        self.lost = set()
        self.closed = set()
        self.realized = 0
        self.settled = set()
        self.campaign_weeks = []
        self.campaign_paid = 0
        self.seen_reports = set()
        self.new_per_campaign = []
        self.pilots_used = 0


_S = _State()


def _integration_cost(text):
    if not isinstance(text, str):
        return 3000
    t = text.lower()
    for k in ('high', 'heavy', 'complex', 'deep', 'hard', 'tier3', 'l3'):
        if k in t:
            return 5200
    for k in ('low', 'light', 'simple', 'basic', 'easy', 'tier1', 'l1'):
        if k in t:
            return 1300
    return 3000


def _stage_adj(text):
    if not isinstance(text, str):
        return 0.0
    t = text.lower()
    if any(k in t for k in ('ready', 'decision', 'shortlist', 'select', 'final', 'negoti')):
        return 0.10
    if any(k in t for k in ('stall', 'cold', 'paused', 'hold', 'churn', 'dormant')):
        return -0.28
    if any(k in t for k in ('evaluat', 'compar', 'active', 'warm', 'trial')):
        return 0.03
    return 0.0


def _touches(L):
    t = L.get('touches')
    return t if isinstance(t, dict) else {}


def _done(t, key):
    return key in t


def _pilot_busy(L, aid, week):
    t = _touches(L)
    ppu = _int(L.get('pilot_pending_until'), 0)
    if _done(t, 'pilot') and L.get('pilot_result') is None and ppu >= week:
        return True
    last = _S.last_action.get(aid)
    if last and last[1] == 'pilot' and week - last[0] < 2 and L.get('pilot_result') is None:
        return True
    return False


def _inflight(L, aid, week):
    """Conservative: a ticket submitted last week keeps the account busy."""
    last = _S.last_action.get(aid)
    if last and last[0] == week - 1:
        return True
    return False


def _update_memory(obs, week):
    for d in (obs.get('deliveries') or []):
        if not isinstance(d, dict):
            continue
        aid = d.get('id')
        st = d.get('status')
        if not isinstance(aid, str):
            continue
        if st == 'signed':
            _S.signed[aid] = _int(d.get('week'), week)
        elif st == 'lost':
            _S.lost.add(aid)
        elif st in ('accepted', 'terminated'):
            key = (aid, st, _int(d.get('week'), 0))
            if key not in _S.settled:
                _S.settled.add(key)
                _S.realized += _int(d.get('collected_yuan'), 0) - _int(d.get('delivery_yuan'), 0)
            _S.closed.add(aid)
    for r in (obs.get('reports') or []):
        if not isinstance(r, dict):
            continue
        key = (_int(r.get('week'), 0), str(r.get('segment')), str(r.get('channel')),
               str(r.get('role')), str(r.get('evidence')))
        if key in _S.seen_reports:
            continue
        _S.seen_reports.add(key)
        _S.campaign_paid += _int(r.get('paid_yuan'), 0)
        _S.new_per_campaign.append(_int(r.get('new_crm_accounts'), 0))


def _sel_estimate(L, aid, week):
    sel = L.get('selection_week')
    if _isint(sel):
        return sel, True
    diag = L.get('diagnostic')
    if isinstance(diag, dict):
        dw = diag.get('decision_in_weeks')
        if _isint(dw):
            anchor = week - 1
            last = _S.last_action.get(aid)
            if last and last[1] == 'triage':
                anchor = last[0]
            return anchor + dw, False
    return None, False


def _capacity(obs):
    cap = {}
    io = obs.get('implementation_open')
    if isinstance(io, dict):
        for k, v in io.items():
            try:
                cap[int(k)] = _int(v, 0)
            except Exception:
                continue
    return cap


def _build_info(aid, L, week):
    seg = L.get('segment')
    if seg not in SEGS:
        seg = 'fast'
    stores = max(1, _int(L.get('stores'), 3))
    t = _touches(L)
    diag = L.get('diagnostic') if isinstance(L.get('diagnostic'), dict) else {}
    integ = _integration_cost(diag.get('integration'))
    sel, sel_known = _sel_estimate(L, aid, week)
    ws = bool(L.get('workshop_verified'))
    rsw = L.get('reserved_start_week')
    reserved = _done(t, 'reserve') or _isint(rsw)
    com = L.get('committee') if isinstance(L.get('committee'), dict) else {}
    sup = sum(1 for r in ROLES if com.get(r) == 'support')
    con = sum(1 for r in ROLES if com.get(r) == 'concern')
    unc = sum(1 for r in ROLES if com.get(r) == 'unconfirmed')
    eng = _num(L.get('engagement'), 0.0)
    if eng > 10.0:
        eng /= 100.0
    pr = L.get('pilot_result')
    mig = L.get('migration_request')
    signed = aid in _S.signed
    p = 0.40
    if ws:
        p += 0.14
    p += 0.07 * sup - 0.12 * con - 0.03 * unc
    if pr == 'passed':
        p += 0.14
    elif pr == 'blocked':
        p -= 0.35
    p += _clamp((eng - 0.5) * 0.25, -0.08, 0.12)
    p += _stage_adj(diag.get('stage'))
    if L.get('renewal_signal') == 'reported_offer':
        p -= 0.04
    if mig == 'store_trial' and pr != 'passed':
        p -= 0.18
    if mig == 'documents' and not any(k.startswith('brief_') for k in t):
        p -= 0.10
    if reserved:
        p += 0.16
    if signed:
        p = 1.0
    p = _clamp(p, 0.03, 0.97)
    delay = 0
    if reserved and _isint(rsw) and sel is not None:
        delay = max(0, rsw - sel)
    elif signed and not reserved:
        delay = 2
    value = REV_BASE[seg] + 900 * stores - DEL_BASE[seg] - integ - 2700 * delay
    iu = L.get('implementation_units')
    units = _int(iu, 0) if _isint(iu) else 0
    est_units = units if units > 0 else max(2, min(6, 1 + stores // 3))
    need = 0.0
    if not reserved:
        need += FEE['reserve']
    if not ws:
        need += FEE['workshop']
    if mig == 'store_trial' and pr is None:
        need += FEE['pilot']
    if mig == 'documents' and not any(k.startswith('brief_') for k in t):
        need += FEE['brief']
    if con > 0 and ws and not any(k.startswith('brief_') for k in t):
        need += FEE['brief']
    net = value * p - need
    return {
        'id': aid, 'seg': seg, 'stores': stores, 'touches': t, 'ws': ws,
        'reserved': reserved, 'signed': signed,
        'lost': aid in _S.lost, 'closed': aid in _S.closed,
        'sel': sel, 'sel_known': sel_known, 'p': p, 'value': value,
        'ev': max(0.0, value) * p, 'net': net, 'units': units,
        'est_units': est_units, 'mig': mig, 'pilot_result': pr, 'com': com,
        'diag': diag, 'sup': sup, 'con': con, 'unc': unc,
        'launch': L.get('launch_preference'),
        'busy': _pilot_busy(L, aid, week),
        'dead': (aid in _S.lost) or (aid in _S.closed),
    }


def _reserve_slot(info, week, cap, used):
    sel = info['sel']
    if sel is None:
        if info['signed']:
            sel = _S.signed.get(info['id'], week)
        else:
            return None
    lo = max(sel, week + 1)
    hi = min(sel + 2, week + 4, MAX_START)
    if info['signed']:
        hi = min(hi, _S.signed.get(info['id'], week) + 2)
    if lo > hi:
        return None
    need = info['units'] if info['units'] > 0 else info['est_units']
    if need <= 0:
        return None
    for s in range(lo, hi + 1):
        avail = cap.get(s)
        if avail is None:
            continue
        if avail - used.get(s, 0) >= need:
            return s
    return None


def _brief_target(info):
    com = info['com']
    t = info['touches']
    order = []
    for r in ROLES:
        if _done(t, 'brief_' + r):
            continue
        st = com.get(r)
        if st == 'concern':
            order.append((0, ROLES.index(r), r))
        elif st == 'unconfirmed':
            order.append((1, ROLES.index(r), r))
    if not order:
        return None, None
    if info['mig'] == 'documents':
        for prio, idx, r in order:
            if r == 'finance':
                return r, 'worksheet'
        order.sort()
        return order[0][2], 'worksheet'
    order.sort()
    role = order[0][2]
    return role, ROLE_EV[role]


def _candidates(infos, week, cap):
    cands = []
    used = {}
    for info in sorted(infos, key=lambda i: -i['net']):
        aid = info['id']
        if info['dead']:
            continue
        t = info['touches']
        sel = info['sel']
        net = info['net']
        ev = info['ev']
        # ---- reserve: signed accounts first (certain revenue, avoids delay) ----
        if info['ws'] and not info['reserved'] and info['value'] > 4000:
            allow = False
            if info['signed']:
                allow = True
            elif info['pilot_result'] != 'blocked' and sel is not None and info['p'] >= 0.30:
                if week <= sel + 1 and sel - week <= 4:
                    allow = True
            if allow:
                slot = _reserve_slot(info, week, cap, used)
                if slot is not None:
                    used[slot] = used.get(slot, 0) + max(info['units'], info['est_units'])
                    pri = (300000 if info['signed'] else 200000) + ev / 40.0
                    if sel is not None and sel - week <= 1:
                        pri += 8000
                    cands.append((pri, aid, 'reserve', {'start_week': slot},
                                  FEE['reserve'], UNIT['reserve']))
        if info['signed'] or info['busy']:
            continue
        if sel is not None and (sel < week or sel > MAX_SEL):
            continue
        if net <= 0:
            continue
        # ---- required document brief ----
        if info['mig'] == 'documents' and week <= LAST_WEEK - 1:
            if sel is None or week + 1 <= sel:
                role, evd = _brief_target(info)
                if role is not None:
                    cands.append((150000 + ev / 60.0, aid, 'brief',
                                  {'role': role, 'evidence': evd}, FEE['brief'], UNIT['brief']))
        # ---- pilot when the client asked for a store trial ----
        if (info['mig'] == 'store_trial' and info['ws'] and not _done(t, 'pilot')
                and info['pilot_result'] is None and info['value'] >= 28000
                and _S.pilots_used < 2 and week <= LAST_WEEK - 2):
            if sel is None or week + 2 <= sel:
                cands.append((140000 + ev / 70.0, aid, 'pilot', {},
                              FEE['pilot'], UNIT['pilot']))
        # ---- workshop ----
        if not info['ws'] and not _done(t, 'workshop') and week <= LAST_WEEK - 1:
            if sel is None:
                ok = week <= 12 and (info['value'] >= 20000 or info['sup'] >= 2)
            else:
                ok = week + 1 <= sel <= min(MAX_SEL, week + 6)
            if ok:
                pri = 100000 + net / 40.0
                if sel is not None and sel - week <= 4:
                    pri += 6000
                cands.append((pri, aid, 'workshop', {}, FEE['workshop'], UNIT['workshop']))
        # ---- committee concern brief ----
        if week <= LAST_WEEK - 1 and (info['ws'] or _done(t, 'triage')):
            if sel is None or (week + 1 <= sel and sel - week <= 6):
                role, evd = _brief_target(info)
                if role is not None:
                    st = info['com'].get(role)
                    if st == 'concern':
                        cands.append((90000 + ev / 70.0, aid, 'brief',
                                      {'role': role, 'evidence': evd}, FEE['brief'], UNIT['brief']))
                    elif st == 'unconfirmed' and info['value'] > 24000:
                        cands.append((40000 + ev / 120.0, aid, 'brief',
                                      {'role': role, 'evidence': evd}, FEE['brief'], UNIT['brief']))
        # ---- triage screening ----
        if not _done(t, 'triage') and not info['diag'] and week <= 15 and sel is None:
            if info['value'] >= 12000:
                base = 95000 if info['value'] < 25000 else 45000
                cands.append((base + ev / 200.0, aid, 'triage', {},
                              FEE['triage'], UNIT['triage']))
    cands.sort(key=lambda c: -c[0])
    return cands


def _plan_nurture(cands, budget, hours, next_hours, week_cap):
    plan = []
    money = 0
    units = 0
    pilots = 0
    triages = 0
    taken = set()
    for pri, aid, act, extra, fee, u in cands:
        if aid in taken:
            continue
        if act == 'triage' and triages >= 2:
            continue
        if units + u > hours:
            continue
        if act == 'pilot' and (pilots + 1) * 2 > next_hours:
            continue
        if money + fee > budget:
            continue
        essential = (act == 'reserve' and pri >= 300000)
        if not essential and money + fee > week_cap:
            continue
        item = {'id': aid, 'action': act}
        item.update(extra)
        plan.append(item)
        taken.add(aid)
        money += fee
        units += u
        if act == 'pilot':
            pilots += 1
        if act == 'triage':
            triages += 1
    return plan, money


def _pick_campaign(obs, week, infos, budget):
    if budget < CH_BASE['trade']:
        return None
    market = obs.get('market') or {}
    pulse = obs.get('pipeline_pulse') or {}
    comp = obs.get('competitor') or {}
    media = obs.get('media') or {}
    cov = obs.get('partner_coverage') or {}
    cycle = obs.get('category_cycle') or {}
    clim = _clamp(_num(cycle.get('index'), 100.0) / 100.0, 0.85, 1.15)
    seg_count = {s: 0 for s in SEGS}
    for i in infos:
        if i['dead'] or i['signed'] or i['reserved']:
            continue
        s = i['sel']
        if s is not None and (s < week or s > MAX_SEL):
            continue
        seg_count[i['seg']] += 1
    best_seg, best_score = 'franchise', -1.0
    for s in SEGS:
        heat = _clamp(_num(pulse.get(s), 100.0) / 100.0, 0.5, 1.6)
        bundle = _num((comp.get(s) or {}).get('bundle_index'), 100.0) / 100.0
        copyi = _num((comp.get(s) or {}).get('copy_index'), 100.0) / 100.0
        thin = 1.0 / (1.0 + 0.6 * seg_count[s])
        sc = SEG_W[s] * heat * thin * clim
        sc /= max(0.6, 0.55 + 0.45 * bundle)
        sc /= max(0.7, 0.75 + 0.25 * copyi)
        if sc > best_score:
            best_score, best_seg = sc, s
    roles = market.get(best_seg) or {}
    best_role, best_heat = 'hq', -1.0
    for r in ROLES:
        h = _num(roles.get(r), 100.0)
        if best_seg == 'franchise' and r == 'finance':
            h *= 1.05
        if best_seg == 'fast' and r == 'store':
            h *= 1.05
        if h > best_heat:
            best_heat, best_role = h, r
    coverage = _clamp(_num(cov.get(best_seg), 100.0) / 100.0, 0.5, 1.6)
    best_ch, best_val = None, -1.0
    for ch in CHANS:
        if CH_BASE[ch] > budget:
            continue
        m = media.get(ch) or {}
        att = _clamp(_num(m.get('attention_index'), 100.0) / 100.0, 0.4, 2.0)
        ref = max(0.0, _num(m.get('reference_yuan'), 0.0))
        q = {'trade': 1.0, 'clinic': 1.18, 'partner': 1.05}[ch]
        if ch == 'partner':
            q *= coverage
        cost = CH_BASE[ch] + min(ref, 4000.0)
        val = att * q * 10000.0 / cost
        if val > best_val:
            best_val, best_ch = val, ch
    if best_ch is None:
        return None
    ref = max(0.0, _num((media.get(best_ch) or {}).get('reference_yuan'), 0.0))
    bid = int(min(round(ref * 1.2) + 150, 5000))
    if bid < 0:
        bid = 0
    while bid > 0 and CH_BASE[best_ch] + bid > budget:
        bid = max(0, bid - 400)
    if CH_BASE[best_ch] + bid > budget:
        return None
    return {'segment': best_seg, 'role': best_role, 'evidence': ROLE_EV[best_role],
            'channel': best_ch, 'bid_yuan': int(bid)}


def _validate(action, obs, leads):
    week = _int(obs.get('week'), 1)
    budget = _int(obs.get('remaining_yuan'), 0)
    hours = _int(obs.get('available_sales_hours'), 0)
    nhours = _int(obs.get('next_week_sales_hours'), 0)
    cap = _capacity(obs)
    out = {}
    spend = 0
    camp = action.get('campaign')
    if isinstance(camp, dict):
        ok = (camp.get('segment') in SEGS and camp.get('role') in ROLES
              and camp.get('evidence') in EVIDS and camp.get('channel') in CHANS
              and _isint(camp.get('bid_yuan')) and camp['bid_yuan'] >= 0)
        if ok and CH_BASE[camp['channel']] + camp['bid_yuan'] <= budget:
            out['campaign'] = {'segment': camp['segment'], 'role': camp['role'],
                               'evidence': camp['evidence'], 'channel': camp['channel'],
                               'bid_yuan': int(camp['bid_yuan'])}
            spend += CH_BASE[camp['channel']] + camp['bid_yuan']
    used_units = 0
    pilots = 0
    seen = set()
    used_cap = {}
    nurture = []
    for item in action.get('nurture', []):
        if not isinstance(item, dict):
            continue
        aid = item.get('id')
        act = item.get('action')
        if not isinstance(aid, str) or aid not in leads or aid in seen or act not in FEE:
            continue
        L = leads[aid]
        if not isinstance(L, dict):
            continue
        t = _touches(L)
        fee = FEE[act]
        u = UNIT[act]
        if spend + fee > budget or used_units + u > hours:
            continue
        busy = _pilot_busy(L, aid, week)
        if act == 'pilot':
            if (pilots + 1) * 2 > nhours:
                continue
            if not L.get('workshop_verified') or _done(t, 'pilot') or busy:
                continue
        elif act == 'workshop':
            if _done(t, 'workshop') or L.get('workshop_verified') or busy:
                continue
        elif act == 'triage':
            if _done(t, 'triage') or busy:
                continue
        elif act == 'brief':
            r = item.get('role')
            e = item.get('evidence')
            if r not in ROLES or e not in EVIDS or _done(t, 'brief_' + r) or busy:
                continue
        elif act == 'reserve':
            sw = item.get('start_week')
            if not _isint(sw):
                continue
            if _done(t, 'reserve') or _isint(L.get('reserved_start_week')):
                continue
            if not L.get('workshop_verified'):
                continue
            if not (week + 1 <= sw <= week + 4) or sw not in cap or sw > MAX_START:
                continue
            iu = L.get('implementation_units')
            if not _isint(iu) or iu <= 0:
                continue
            if cap[sw] - used_cap.get(sw, 0) < iu:
                continue
            used_cap[sw] = used_cap.get(sw, 0) + iu
        seen.add(aid)
        used_units += u
        spend += fee
        if act == 'pilot':
            pilots += 1
        clean = {'id': aid, 'action': act}
        if act == 'brief':
            clean['role'] = item['role']
            clean['evidence'] = item['evidence']
        if act == 'reserve':
            clean['start_week'] = int(item['start_week'])
        nurture.append(clean)
    if nurture:
        out['nurture'] = nurture
    return out


def _decide(obs):
    week = _int(obs.get('week'), 1)
    if week <= 1 or week < _S.last_week:
        _S.reset()
    _S.last_week = week
    if week > LAST_WEEK:
        return {}
    leads = obs.get('leads')
    if not isinstance(leads, dict):
        leads = {}
    _update_memory(obs, week)
    budget = _int(obs.get('remaining_yuan'), 0)
    hours = max(0, _int(obs.get('available_sales_hours'), 0))
    nhours = max(0, _int(obs.get('next_week_sales_hours'), 0))
    cap = _capacity(obs)
    infos = []
    for aid, L in leads.items():
        if not isinstance(L, dict):
            continue
        try:
            infos.append(_build_info(aid, L, week))
        except Exception:
            continue
    spent = max(0, BUDGET0 - budget)
    booked = 0.0
    pipeline = 0.0
    prospects = 0
    for i in infos:
        if i['dead']:
            continue
        if i['signed']:
            booked += max(0.0, i['value']) * 0.9
            continue
        s = i['sel']
        reachable = (s is None) or (week <= s <= MAX_SEL)
        if not reachable:
            continue
        if i['ws']:
            pipeline += max(0.0, i['net']) * 0.65
        if i['net'] > 0:
            prospects += 1
    headroom = _S.realized + booked + pipeline - spent
    weeks_left = max(1, LAST_WEEK - week + 1)
    week_cap = budget * 2.0 / weeks_left
    if week_cap < 9000:
        week_cap = 9000
    if week_cap > 26000:
        week_cap = 26000
    if headroom < -60000 and week > 8:
        week_cap = min(week_cap, 9000)
    week_cap = min(week_cap, budget)
    cands = _candidates(infos, week, cap)
    plan, spent_now = _plan_nurture(cands, budget, hours, nhours, week_cap)
    action = {}
    if plan:
        action['nurture'] = plan
    workable = 0
    for i in infos:
        if i['dead'] or i['signed'] or i['reserved']:
            continue
        sv = i['sel']
        if sv is not None and (sv < week or sv > MAX_SEL):
            continue
        if i['ws']:
            workable += 1
        elif i['value'] >= 14000 and (sv is None or week + 1 <= sv):
            workable += 1
    used_units = sum(UNIT[x['action']] for x in plan)
    avg_new = (sum(_S.new_per_campaign) / float(len(_S.new_per_campaign))) if _S.new_per_campaign else 2.0
    want = (week <= 10 and len(_S.campaign_weeks) < 3 and _S.campaign_paid < 36000
            and workable < 6 and used_units <= 3 and avg_new >= 0.8
            and budget - spent_now >= CH_BASE['trade'] + 6000)
    if want:
        camp_budget = budget - spent_now - 4000
        camp = _pick_campaign(obs, week, infos, camp_budget)
        if camp:
            action['campaign'] = camp
            _S.campaign_weeks.append(week)
    for item in plan:
        _S.last_action[item['id']] = (week, item['action'])
        if item['action'] == 'pilot':
            _S.pilots_used += 1
    return _validate(action, obs, leads)


def decide(observation):
    try:
        if not isinstance(observation, dict):
            return {}
        return _decide(observation)
    except Exception:
        return {}
