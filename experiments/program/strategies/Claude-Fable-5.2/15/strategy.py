import hashlib

MESSAGE_FEN = 35
WORKSHOP_FEN = 1200
WORK_FEN = 500

_STATE = None


def _init_state():
    global _STATE
    _STATE = {
        'fingerprint': None,
        'cached_round': 0,
        'cached_action': None,
        'prev_round': 0,
        'prev_invites': {},
        'prev_joined_int': {},
        'prev_joined_ext': {},
        'prev_recipients': 0,
        'global_bonus': 0,
        'staff_stall': {},
        'guest_stall': {},
        'handoff_sent': {},
        'handoff_last_round': {},
        'handoff_last_target': {},
        'review_granted': {},
        'last_workshop_round': {},
        'workshop_count': {},
    }


def _iv(x, default=0):
    try:
        return int(x)
    except Exception:
        return default


def _rv(row, idx, default=0):
    try:
        return int(row[idx])
    except Exception:
        return default


def _is_lost(project):
    for ev in (project.get('events') or []):
        try:
            for x in ev:
                if isinstance(x, str) and ('沿用' in x or '原工具' in x):
                    return True
        except Exception:
            pass
    return False


def _refused_for_version(project, version):
    out = set()
    for ev in (project.get('events') or []):
        try:
            mid = int(ev[1])
            ver = int(ev[3])
        except Exception:
            continue
        if ver != version:
            continue
        for x in ev:
            if isinstance(x, str) and ('改派' in x or '拒绝' in x or 'reassign' in x.lower()):
                if 1 <= mid <= 8:
                    out.add(mid)
                break
    return out


def _review_set(project):
    out = set()
    for x in (project.get('review_access') or []):
        try:
            out.add(int(x))
        except Exception:
            pass
    return out


def _stage_needs_handoff(stage):
    s = str(stage or '')
    if '待评审' in s or '已交付' in s or '退回' in s:
        return False
    return ('重新接手' in s) or ('待接手' in s)


def _stage_needs_review(stage):
    return '待评审' in str(stage or '')


def _build_info(pid, project, team, rnd):
    internal = []
    external = []
    by_mid = {}
    for row in (project.get('members') or []):
        mid = _rv(row, 0, -1)
        by_mid[mid] = row
        if 0 <= mid <= 5:
            internal.append(row)
        elif 6 <= mid <= 8:
            external.append(row)

    joined_int = [m for m in internal if _rv(m, 1) == 1]
    unjoined_int = [m for m in internal if _rv(m, 1) == 0]
    joined_ext = [m for m in external if _rv(m, 1) == 1]
    unjoined_ext = [m for m in external if _rv(m, 1) == 0]

    due = _iv(project.get('due'), _rv(team, 2, 12))
    wl = due - rnd + 1

    reviewer = project.get('reviewer')
    if reviewer is not None:
        reviewer = _iv(reviewer, -1)
        if reviewer < 6 or reviewer > 8:
            reviewer = None

    editor = project.get('editor')
    if editor is None:
        editor = -1
    else:
        editor = _iv(editor, -1)
        if editor < 1 or editor > 5:
            editor = -1

    version = _iv(project.get('version'), 1)
    auth = _review_set(project)
    granted = _STATE['review_granted'].get(pid, set()) if _STATE else set()
    auth |= set(granted)

    joined_ext_ids = set()
    joined_ext_slot_ids = set()
    joined_ext_next_ids = set()
    for m in joined_ext:
        mid = _rv(m, 0)
        joined_ext_ids.add(mid)
        if _rv(m, 5) > 0:
            joined_ext_slot_ids.add(mid)
        if _rv(m, 6) > 0:
            joined_ext_next_ids.add(mid)

    joined_int_slot_ids = set()
    joined_int_next_ids = set()
    for m in joined_int:
        mid = _rv(m, 0)
        if _rv(m, 5) > 0:
            joined_int_slot_ids.add(mid)
        if _rv(m, 6) > 0:
            joined_int_next_ids.add(mid)

    return {
        'pid': pid,
        'project': project,
        'team': team,
        'due': due,
        'weeks_left': wl,
        'signed': _rv(team, 9) == 1,
        'lost': _is_lost(project),
        'complete': bool(project.get('complete')),
        'edited': bool(project.get('edited')),
        'internal': internal,
        'external': external,
        'by_mid': by_mid,
        'joined_int': joined_int,
        'unjoined_int': unjoined_int,
        'joined_ext': joined_ext,
        'unjoined_ext': unjoined_ext,
        'joined_int_count': len(joined_int),
        'unjoined_int_count': len(unjoined_int),
        'joined_ext_count': len(joined_ext),
        'unjoined_ext_count': len(unjoined_ext),
        'joined_ext_ids': joined_ext_ids,
        'joined_ext_slot_ids': joined_ext_slot_ids,
        'joined_ext_next_ids': joined_ext_next_ids,
        'joined_int_slot_ids': joined_int_slot_ids,
        'joined_int_next_ids': joined_int_next_ids,
        'auth': auth,
        'reviewer': reviewer,
        'editor': editor,
        'stage': str(project.get('stage') or ''),
        'version': version,
        'refused': _refused_for_version(project, version),
        'team_joint': _rv(team, 7),
        'team_repeat': _rv(team, 8),
    }


def _update_stalls(infos, rnd, new_joins):
    st = _STATE
    if st.get('prev_round') == rnd - 1:
        prev_recip = st.get('prev_recipients', 0)
        if prev_recip > 0:
            rate = float(new_joins) / float(prev_recip)
            bonus = st.get('global_bonus', 0)
            if rate < 0.05:
                bonus = min(12, bonus + 4)
            elif rate < 0.12:
                bonus = min(12, bonus + 2)
            elif rate > 0.40:
                bonus = max(0, bonus - 2)
            else:
                bonus = max(0, bonus - 1) if rate > 0.25 else bonus
            st['global_bonus'] = int(bonus)

        for pid, info in infos.items():
            if info['signed'] or info['lost'] or info['complete']:
                st['staff_stall'][pid] = 0
                st['guest_stall'][pid] = 0
                continue

            before_i = st['prev_joined_int'].get(pid, info['joined_int_count'])
            before_e = st['prev_joined_ext'].get(pid, info['joined_ext_count'])
            inv = st['prev_invites'].get(pid)

            di = info['joined_int_count'] - before_i
            de = info['joined_ext_count'] - before_e
            if di > 0:
                st['staff_stall'][pid] = max(0, st['staff_stall'].get(pid, 0) - (1 if di == 1 else 2))
            if de > 0:
                st['guest_stall'][pid] = max(0, st['guest_stall'].get(pid, 0) - 1)

            if not inv:
                continue

            if inv.get('staff') and info['unjoined_int_count'] > 0 and di <= 0:
                st['staff_stall'][pid] = st['staff_stall'].get(pid, 0) + 1
            if inv.get('guest') and info['unjoined_ext_count'] > 0:
                extra = info['joined_ext_count'] <= before_e and info['joined_ext_slot_ids'] == set()
                if de <= 0 or not extra:
                    st['guest_stall'][pid] = st['guest_stall'].get(pid, 0) + 1


def _fingerprint(obs):
    h = hashlib.sha256()
    for t in (obs.get('teams') or []):
        h.update(('%d|%d|%d;' % (_rv(t, 0), _rv(t, 1), _rv(t, 2))).encode('utf-8'))
    for p in (obs.get('projects') or []):
        mids = ','.join(str(_rv(m, 0)) for m in (p.get('members') or []))
        s = '%d|%d|%s|%s|%s|%s;' % (
            _iv(p.get('id')),
            _iv(p.get('due')),
            str(p.get('kind') or ''),
            str(p.get('editor')),
            str(p.get('reviewer')),
            mids,
        )
        h.update(s.encode('utf-8'))
    return h.hexdigest()


def _agency_caps(infos):
    caps = {}
    for info in infos.values():
        for m in info['external']:
            a = _rv(m, 7)
            if a <= 0:
                continue
            c = _rv(m, 5)
            if a not in caps or c > caps[a]:
                caps[a] = c
    return caps


def _handoff_rank(info, m):
    mid = _rv(m, 0)
    ed = info['editor']
    return (
        1 if (ed is not None and mid == ed) else 0,
        _rv(m, 6) > 0,
        _rv(m, 5) > 0,
        _rv(m, 2),
        _rv(m, 4),
        -mid,
    )


def _review_rank(info, m):
    mid = _rv(m, 0)
    rev = info['reviewer']
    return (
        1 if (rev is not None and mid == rev) else 0,
        _rv(m, 5) > 0,
        _rv(m, 6) > 0,
        _rv(m, 2),
        _rv(m, 4),
        -mid,
    )

def _choose_handoff_member(info, rnd):
    if rnd <= 1:
        return None
    if not _stage_needs_handoff(info['stage']):
        return None
    internal = [m for m in info['internal'] if 1 <= _rv(m, 0) <= 5]
    if not internal:
        return None
    pid = info['pid']
    ver = info['version']
    key = (pid, ver)
    sent = _STATE['handoff_sent'].get(key, set())
    refused = info['refused']
    stage = info['stage']
    wl = info['weeks_left']

    if not sent and not refused and '重新接手' not in stage:
        ed = info['editor']
        if ed >= 1:
            em = info['by_mid'].get(ed)
            if em is not None and _rv(em, 1) == 1 and (_rv(em, 5) > 0 or _rv(em, 6) > 0):
                if wl > 2:
                    return None
                pool = [m for m in internal if _rv(m, 0) != ed]
                internal = pool if pool else internal

    joined = [
        m for m in internal
        if _rv(m, 1) == 1 and _rv(m, 0) not in refused and _rv(m, 0) not in sent
    ]
    if not joined:
        return None

    pool = [m for m in joined if _rv(m, 6) > 0]
    if not pool:
        if wl <= 1:
            pool = [m for m in joined if _rv(m, 5) > 0]
        elif wl <= 2 and '重新接手' in stage:
            pool = list(joined)
    if not pool:
        return None
    pool.sort(key=lambda m: _handoff_rank(info, m), reverse=True)
    return _rv(pool[0], 0)


def _choose_review_member(info, rnd, agency_used, agency_caps, allow_unjoined):
    exts = info['external']
    if not exts:
        return None
    eff = info['auth']
    avail = [m for m in exts if _rv(m, 0) not in eff]
    if not avail:
        return None
    joined = [m for m in avail if _rv(m, 1) == 1]
    if joined:
        pool = joined
    elif allow_unjoined:
        pool = avail
        rev = info['reviewer']
        if rev is not None:
            pool.sort(key=lambda m: (1 if _rv(m, 0) == rev else 0), reverse=True)
    else:
        return None
    pool.sort(key=lambda m: _review_rank(info, m), reverse=True)
    for m in pool:
        a = _rv(m, 7)
        if a > 0:
            cap = agency_caps.get(a, 0)
            if agency_used.get(a, 0) >= cap:
                continue
            agency_used[a] = agency_used.get(a, 0) + 1
        return _rv(m, 0)
    return None


def _review_need(info, rnd):
    if info['reviewer'] is None or info['signed'] or info['lost'] or info['complete']:
        return False
    eff = info['auth']
    wl = info['weeks_left']
    joined_auth = False
    joined_auth_slot = False
    for m in info['external']:
        mid = _rv(m, 0)
        if mid in eff and _rv(m, 1) == 1:
            joined_auth = True
            if _rv(m, 5) > 0 or _rv(m, 6) > 0:
                joined_auth_slot = True
    if not eff:
        return True
    if joined_auth_slot:
        return False
    if not joined_auth:
        if wl <= 3:
            return True
        if info['joined_ext_count'] > 0 and len(eff) < 2:
            return True
        return False
    if _stage_needs_review(info['stage']) and wl <= 2 and len(eff) < 2:
        return True
    return False


def _max_auth_for(info):
    wl = info['weeks_left']
    if wl <= 1:
        return 3
    if wl <= 2:
        return 2
    return 2 if info['joined_ext_count'] > 0 else 1


def _build_work_items(infos, rnd):
    caps = _agency_caps(infos)
    used = {}
    items = []
    ordered = sorted(infos.values(), key=lambda x: (x['weeks_left'], x['pid']))

    if rnd > 1:
        for info in ordered:
            if info['signed'] or info['lost'] or info['complete']:
                continue
            if not _stage_needs_handoff(info['stage']):
                continue
            mid = _choose_handoff_member(info, rnd)
            if mid is None:
                continue
            wl = info['weeks_left']
            pr = (40 - min(max(wl, 0), 40)) * 10 + 7
            if '重新接手' in info['stage']:
                pr += 5
            items.append({
                'row': [info['pid'], 'handoff', mid],
                'pid': info['pid'],
                'matter': 'handoff',
                'target': mid,
                'version': info['version'],
                'priority': pr,
            })

    for allow_unjoined in (False, True):
        for info in ordered:
            if info['signed'] or info['lost'] or info['complete']:
                continue
            if info['reviewer'] is None:
                continue
            if any(it['pid'] == info['pid'] and it['matter'] == 'review' for it in items):
                continue
            if not _review_need(info, rnd):
                continue
            if len(info['auth']) >= _max_auth_for(info):
                continue
            if allow_unjoined:
                if not info['external']:
                    continue
                eff = info['auth']
                has_joined = any(
                    _rv(m, 0) in eff and _rv(m, 1) == 1 for m in info['external']
                )
                if has_joined:
                    continue
                if info['weeks_left'] > 3 and rnd >= 3:
                    continue
            mid = _choose_review_member(info, rnd, used, caps, allow_unjoined)
            if mid is None:
                continue
            wl = info['weeks_left']
            pr = (40 - min(max(wl, 0), 40)) * 10 + 5
            if _stage_needs_review(info['stage']):
                pr += 8
            items.append({
                'row': [info['pid'], 'review', mid],
                'pid': info['pid'],
                'matter': 'review',
                'target': mid,
                'version': info['version'],
                'priority': pr,
            })

    return items


def _guest_need(info):
    return (
        info['reviewer'] is not None
        and info['joined_ext_count'] == 0
        and info['unjoined_ext_count'] > 0
    )


def _choose_audience(info, rnd, obs):
    if info['signed'] or info['lost']:
        return None
    staff_need = info['unjoined_int_count'] > 0
    guest_need = _guest_need(info)
    if not staff_need and not guest_need:
        return None
    if staff_need and guest_need:
        wl = info['weeks_left']
        if rnd == 2 or rnd == 5:
            return 'guest'
        if wl <= 2 and info['joined_ext_count'] == 0:
            return 'guest'
        if _STATE['guest_stall'].get(info['pid'], 0) >= 2 and wl <= 5:
            return 'guest'
        return 'staff'
    return 'staff' if staff_need else 'guest'


def _staff_reward(info, rnd, obs):
    wl = info['weeks_left']
    if wl <= 0:
        base = 28
    elif wl == 1:
        base = 34
    elif wl == 2:
        base = 28
    elif wl == 3:
        base = 24
    elif wl == 4:
        base = 21
    elif wl == 5:
        base = 19
    elif wl == 6:
        base = 17
    elif wl == 7:
        base = 16
    else:
        base = 15
    if info['joined_int_count'] <= 1:
        base += 5
    stall = _STATE['staff_stall'].get(info['pid'], 0)
    if stall > 0:
        base += min(20, 5 * stall)
    base += _STATE.get('global_bonus', 0)
    if obs.get('competitor_offer'):
        base += 5
    return int(max(0, min(52, base)))


def _guest_reward(info, rnd, obs):
    wl = info['weeks_left']
    if wl <= 0:
        base = 10
    elif wl == 1:
        base = 13
    elif wl == 2:
        base = 11
    elif wl == 3:
        base = 10
    else:
        base = 9
    stall = _STATE['guest_stall'].get(info['pid'], 0)
    if stall > 0:
        base += min(9, 3 * stall)
    base += _STATE.get('global_bonus', 0) // 2
    if obs.get('competitor_offer'):
        base += 2
    if info['joined_ext_count'] == 0:
        base += 1
    return int(max(0, min(20, base)))


def _want_workshop(info, rnd, obs, aud):
    if info['signed'] or info['lost'] or info['complete']:
        return False
    if _STATE['last_workshop_round'].get(info['pid']) == rnd - 1:
        return False
    cnt = _STATE['workshop_count'].get(info['pid'], 0)
    if cnt >= 3 and not obs.get('competitor_offer'):
        return False
    wl = info['weeks_left']
    unjoined = info['unjoined_int_count'] + info['unjoined_ext_count']
    if unjoined == 0:
        return False
    if wl <= 1:
        return True
    if rnd == 1 and wl <= 4:
        return True
    if _STATE['staff_stall'].get(info['pid'], 0) > 0 and wl <= 5:
        return True
    if _STATE['guest_stall'].get(info['pid'], 0) > 0 and aud == 'guest' and wl <= 5:
        return True
    if obs.get('competitor_offer') and wl <= 5:
        return True
    return False


def _choose_trigger(info, rnd, obs, aud, workshop):
    if aud != 'staff':
        return 'join'
    if obs.get('competitor_offer'):
        return 'join'
    if info['weeks_left'] <= 2:
        return 'join'
    if _STATE['staff_stall'].get(info['pid'], 0) > 0:
        return 'join'
    if workshop and info['joined_int_count'] >= 3 and info['weeks_left'] >= 3:
        return 'joint'
    return 'join'


def _make_batches(infos, rnd, obs):
    out = []
    for pid in sorted(infos):
        info = infos[pid]
        aud = _choose_audience(info, rnd, obs)
        if aud is None:
            continue
        if aud == 'staff':
            n = info['unjoined_int_count']
            reward = _staff_reward(info, rnd, obs)
        else:
            n = info['unjoined_ext_count']
            reward = _guest_reward(info, rnd, obs)
        if n <= 0:
            continue
        workshop = _want_workshop(info, rnd, obs, aud)
        trigger = _choose_trigger(info, rnd, obs, aud, workshop)
        wl = info['weeks_left']
        pr = (40 - min(max(wl, 0), 40)) * 100
        if aud == 'guest':
            pr += 20
        if info['joined_int_count'] <= 1:
            pr += 12
        if info['joined_ext_count'] == 0 and info['reviewer'] is not None:
            pr += 8
        if _STATE['staff_stall'].get(pid, 0) > 0:
            pr += 10
        if _STATE['guest_stall'].get(pid, 0) > 0:
            pr += 5
        maxcost = n * MESSAGE_FEN + n * reward * 100 + (WORKSHOP_FEN if workshop else 0)
        out.append({
            'pid': pid,
            'teams': [pid],
            'audience': aud,
            'trigger': trigger,
            'reward_yuan': int(reward),
            'workshop': bool(workshop),
            'n': n,
            'priority': pr,
            'raw_max': maxcost,
            'aud': aud,
        })
    return out


def _trim_to_budget(work_items, batches, cash_fen, rnd):
    reserve = min(cash_fen, 150000 * max(0, 8 - rnd))
    budget = cash_fen - reserve
    if budget < 0:
        budget = cash_fen

    work_sorted = sorted(
        work_items, key=lambda x: (x['priority'], -x['pid']), reverse=True
    )
    work_cost = len(work_sorted) * WORK_FEN
    if work_cost > budget:
        max_work = budget // WORK_FEN
        work_sorted = work_sorted[:max_work]
        work_cost = len(work_sorted) * WORK_FEN

    batch_sorted = sorted(
        batches, key=lambda x: (x['priority'], x['n'], -x['pid']), reverse=True
    )
    remain = budget - work_cost
    chosen = []
    for b in batch_sorted:
        n = b['n']
        ws = bool(b['workshop'])
        reward = int(b['reward_yuan'])
        min_cost = n * MESSAGE_FEN + (WORKSHOP_FEN if ws else 0)
        if min_cost > remain:
            if ws and n * MESSAGE_FEN <= remain:
                ws = False
                b['workshop'] = False
                min_cost = n * MESSAGE_FEN
            else:
                continue
        afford = (remain - min_cost) // (n * 100) if n > 0 else 0
        if afford < 0:
            continue
        floor = 3 if b['aud'] == 'staff' else 2
        if afford < min(reward, floor):
            continue
        if afford < reward:
            reward = int(afford)
            b['reward_yuan'] = reward
        cost = n * MESSAGE_FEN + n * reward * 100 + (WORKSHOP_FEN if ws else 0)
        if cost <= remain:
            remain -= cost
            chosen.append(b)
    return work_sorted, chosen


def _save_state(infos, work_items, batches, rnd):
    st = _STATE
    st['prev_round'] = rnd
    st['prev_invites'] = {}
    st['prev_joined_int'] = {pid: info['joined_int_count'] for pid, info in infos.items()}
    st['prev_joined_ext'] = {pid: info['joined_ext_count'] for pid, info in infos.items()}
    total_messages = 0
    for b in batches:
        pid = b['pid']
        n = b.get('n', 0)
        total_messages += max(0, n)
        if n > 0:
            ent = st['prev_invites'].setdefault(pid, {'staff': False, 'guest': False})
            if b['audience'] in ('staff', 'all'):
                ent['staff'] = True
            if b['audience'] in ('guest', 'all'):
                ent['guest'] = True
        if b['workshop']:
            st['last_workshop_round'][pid] = rnd
            st['workshop_count'][pid] = st['workshop_count'].get(pid, 0) + 1
    st['prev_recipients'] = total_messages
    for it in work_items:
        pid = it['pid']
        ver = it['version']
        if it['matter'] == 'handoff':
            key = (pid, ver)
            st['handoff_sent'].setdefault(key, set()).add(it['target'])
            st['handoff_last_round'][key] = rnd
            st['handoff_last_target'][key] = it['target']
        elif it['matter'] == 'review':
            st['review_granted'].setdefault(pid, set()).add(it['target'])


def decide(observation):
    global _STATE
    if _STATE is None:
        _init_state()
    if not isinstance(observation, dict):
        return {}
    rnd = _iv(observation.get('round'), 0)
    if rnd < 1 or rnd > 8:
        return {}

    fp = _fingerprint(observation)
    if _STATE.get('fingerprint') is None:
        _STATE['fingerprint'] = fp
    elif fp is not None and _STATE.get('fingerprint') != fp:
        _init_state()
        _STATE['fingerprint'] = fp

    if rnd == 1 and _STATE.get('prev_round', 0) not in (0, 1):
        _init_state()
        _STATE['fingerprint'] = fp

    if _STATE.get('cached_round') == rnd and _STATE.get('cached_action') is not None:
        return _STATE['cached_action']

    cash_fen = max(0, _iv(observation.get('cash_fen'), 0))
    teams = observation.get('teams') or []
    projects = observation.get('projects') or []
    teams_by_pid = {}
    for row in teams:
        teams_by_pid[_rv(row, 0)] = row

    infos = {}
    for p in projects:
        pid = _iv(p.get('id'), 0)
        if pid <= 0 or pid not in teams_by_pid:
            continue
        infos[pid] = _build_info(pid, p, teams_by_pid[pid], rnd)

    new_joins = 0
    if _STATE.get('prev_round') == rnd - 1:
        for pid, info in infos.items():
            new_joins += max(0, info['joined_int_count'] - _STATE['prev_joined_int'].get(pid, info['joined_int_count']))
            new_joins += max(0, info['joined_ext_count'] - _STATE['prev_joined_ext'].get(pid, info['joined_ext_count']))

    _update_stalls(infos, rnd, new_joins)
    work_items = _build_work_items(infos, rnd)
    batches = _make_batches(infos, rnd, observation)
    work_items, batches = _trim_to_budget(work_items, batches, cash_fen, rnd)

    action = {
        'batches': [
            {
                'teams': b['teams'],
                'audience': b['audience'],
                'trigger': b['trigger'],
                'reward_yuan': int(b['reward_yuan']),
                'workshop': bool(b['workshop']),
            }
            for b in sorted(batches, key=lambda x: x['pid'])
        ],
        'work': [it['row'] for it in work_items],
    }
    _save_state(infos, work_items, batches, rnd)
    _STATE['cached_round'] = rnd
    _STATE['cached_action'] = action
    return action
