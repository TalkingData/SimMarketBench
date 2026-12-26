import math

_STATE = {}


def _i(x, d=0):
    try:
        return int(x)
    except Exception:
        return d


def _has_abandon(proj):
    for ev in proj.get('events', []):
        if len(ev) >= 3:
            s = str(ev[2])
            if '沿用' in s or '原工具' in s:
                return True
    return False


def _is_active(team, proj):
    if team is not None and len(team) > 9 and _i(team[9]) == 1:
        return False
    if _i(proj.get('seats'), 0) > 0:
        return False
    if _has_abandon(proj):
        return False
    return True


def _joined_internal(proj):
    out = set()
    for m in proj.get('members', []):
        if len(m) >= 8 and 1 <= _i(m[0]) <= 5 and _i(m[1]) == 1:
            out.add(_i(m[0]))
    return out


def _current_version(proj):
    return max(1, _i(proj.get('version'), 1))


def _init_state(obs):
    rnd = _i(obs.get('round'), 1)
    _STATE.clear()
    _STATE.update({
        'round': rnd,
        'base': 2,
        'invite': {},
        'stale': {},
        'handoff': {},
        'review': {},
    })


def _reward(proj, team, rnd, competitor, base, stale, n_unjoined):
    due = _i(proj.get('due'), _i(team[2], 9) if team and len(team) > 2 else 9)
    w = due - rnd
    if w <= 0:
        r = max(2, base)
    elif w == 1:
        r = 10
    elif w == 2:
        r = 6
    elif w == 3:
        r = 4
    else:
        r = base
    if w <= 2 and n_unjoined >= 3:
        r += 1
    if competitor:
        r += 2
    r += 2 * min(3, stale)
    if r < 0:
        r = 0
    if r > 20:
        r = 20
    return int(r)


def _agency_caps(projects):
    now = {}
    nxt = {}
    for p in projects.values():
        for m in p.get('members', []):
            if len(m) >= 8 and _i(m[0]) >= 6:
                a = _i(m[7])
                if a > 0:
                    now[a] = max(now.get(a, 0), _i(m[5]))
                    nxt[a] = max(nxt.get(a, 0), _i(m[6]))
    return now, nxt

def _members_by_id(proj):
    d = {}
    for m in proj.get('members', []):
        if len(m) >= 8:
            d[_i(m[0])] = m
    return d


def _stage_kind(proj):
    if proj.get('complete'):
        return 'complete'
    s = str(proj.get('stage', ''))
    sl = s.lower()
    if ('已交付' in s) or ('complete' in sl) or ('done' in sl):
        return 'complete'
    if ('退回' in s) or ('return' in sl):
        return 'return'
    if ('重新' in s) or ('reassign' in sl) or ('rehandoff' in sl):
        return 'rehandoff'
    if ('评审' in s) or ('review' in sl):
        return 'review'
    if ('接手' in s) or ('handoff' in sl):
        return 'handoff'
    if proj.get('edited'):
        if proj.get('reviewer') is not None:
            return 'review'
        return 'complete'
    return 'handoff'


def _last_refused_mid(proj, version):
    for ev in reversed(proj.get('events', [])):
        if len(ev) >= 4 and _i(ev[3]) == version:
            s = str(ev[2])
            sl = s.lower()
            if ('改派' in s) or ('拒绝' in s) or ('refuse' in sl) or ('decline' in sl) or ('reassign' in sl):
                return _i(ev[1], -1)
    return -1


def _event_handoff_mids(proj, version):
    out = set()
    for ev in proj.get('events', []):
        if len(ev) >= 4 and _i(ev[3]) == version:
            s = str(ev[2])
            sl = s.lower()
            if ('改派' in s) or ('拒绝' in s):
                continue
            if ('handoff' in sl) or ('指派' in s) or ('通知接手' in s) or ('安排接手' in s) or ('交接' in s):
                out.add(_i(ev[1]))
    return out


def _agency_current_caps(projects):
    caps = {}
    for p in projects.values():
        for m in p.get('members', []):
            if len(m) >= 8 and 6 <= _i(m[0]) <= 8:
                a = _i(m[7])
                if a > 0:
                    v = _i(m[5])
                    if a in caps:
                        caps[a] = min(caps[a], v)
                    else:
                        caps[a] = v
    return caps


def _handoff_candidate(proj, prev_mids=None, refused_mid=-1):
    mems = _members_by_id(proj)
    prev_mids = prev_mids or set()
    best = None
    for mid in range(1, 6):
        m = mems.get(mid)
        if m is None:
            continue
        hist = min(_i(m[4]), 8)
        joined = _i(m[1])
        cur = _i(m[5])
        nxt = _i(m[6])
        score = 0
        score += 55 if nxt > 0 else 0
        score += 25 if cur > 0 else 0
        score += 10 * hist
        score += 18 if joined == 1 else 0
        score += 6 if _i(m[2]) == 1 else 0
        score += 3 * min(_i(m[3]), 3)
        if mid == _i(proj.get('editor'), -1):
            score += 20
        if mid == refused_mid:
            score -= 80
        if mid in prev_mids:
            score -= 12
        if hist == 0:
            score -= 8
        item = (score, hist, nxt, cur, -mid, mid)
        if best is None or item > best:
            best = item
    if best is None:
        return None
    return best[-1]


def _review_candidate(proj, agency_avail, exclude_mids=None):
    mems = _members_by_id(proj)
    exclude_mids = set(exclude_mids or [])
    best = None
    for mid in range(6, 9):
        m = mems.get(mid)
        if m is None or mid in exclude_mids:
            continue
        agency = _i(m[7])
        if agency <= 0 or agency_avail.get(agency, 0) <= 0:
            continue
        hist = min(_i(m[4]), 8)
        joined = _i(m[1])
        cur = _i(m[5])
        nxt = _i(m[6])
        score = 0
        score += 40 if cur > 0 else 0
        score += 15 if nxt > 0 else 0
        score += 12 * hist
        score += 35 if joined == 1 else 0
        score += 6 if _i(m[2]) == 1 else 0
        if mid == _i(proj.get('reviewer'), -1):
            score += 30
        if hist == 0:
            score -= 5
        item = (score, joined, hist, cur, nxt, -mid, mid, agency)
        if best is None or item > best:
            best = item
    if best is None:
        return None
    return best[-2], best[-1]

def _event_text(ev):
    return ' '.join(str(x) for x in ev)


def _event_kind(ev):
    s = _event_text(ev)
    sl = s.lower()
    if ('评审' in s) or ('review' in sl):
        return 'review'
    if ('接手' in s) or ('handoff' in sl) or ('修订' in s) or ('edit' in sl):
        return 'handoff'
    return ''


def _is_refusal_event(ev):
    s = _event_text(ev)
    sl = s.lower()
    return ('改派' in s) or ('拒绝' in s) or ('refuse' in sl) or ('decline' in sl) or ('reassign' in sl)


def _is_abandon_event(ev):
    s = _event_text(ev)
    sl = s.lower()
    return ('沿用' in s) or ('原工具' in s) or ('original tool' in sl) or ('stay' in sl and 'tool' in sl)


def _event_week(ev):
    return _i(ev[0], 0) if len(ev) else 0


def _event_mid(ev):
    return _i(ev[1], -1) if len(ev) > 1 else -1


def _event_version(ev):
    return _i(ev[3], 0) if len(ev) > 3 else 0


def _refused_mid_for_version(proj, version):
    for ev in reversed(proj.get('events', [])):
        if _event_version(ev) == version and _is_refusal_event(ev):
            return _event_mid(ev)
    return -1


def _tried_handoff_mids_for_version(proj, version):
    out = set()
    for ev in proj.get('events', []):
        if _event_kind(ev) == 'handoff' and _event_version(ev) == version:
            mid = _event_mid(ev)
            if 1 <= mid <= 5:
                out.add(mid)
    return out


def _tried_review_mids_for_version(proj, version):
    out = set()
    for ev in proj.get('events', []):
        if _event_kind(ev) == 'review' and _event_version(ev) == version:
            mid = _event_mid(ev)
            if 6 <= mid <= 8:
                out.add(mid)
    return out


def _agency_next_caps(projects):
    caps = {}
    for p in projects.values():
        for m in p.get('members', []):
            if len(m) >= 8 and 6 <= _i(m[0]) <= 8:
                a = _i(m[7])
                if a > 0:
                    v = _i(m[6])
                    if a in caps:
                        caps[a] = min(caps[a], v)
                    else:
                        caps[a] = v
    return caps


def _choose_untried_handoff(proj, tried, refused_mid=-1):
    mems = _members_by_id(proj)
    tried = set(tried or [])
    best = None
    for mid in range(1, 6):
        if mid in tried:
            continue
        m = mems.get(mid)
        if m is None:
            continue
        hist = min(_i(m[4]), 8)
        joined = _i(m[1])
        cur = _i(m[5])
        nxt = _i(m[6])
        score = 0
        score += 65 if nxt > 0 else 0
        score += 32 if cur > 0 else 0
        score += 10 * hist
        score += 22 if joined == 1 else 0
        score += 5 if _i(m[2]) == 1 else 0
        score += 3 * min(_i(m[3]), 3)
        if mid == _i(proj.get('editor'), -1):
            score += 28
        if mid == refused_mid:
            score -= 120
        if hist == 0:
            score -= 6
        item = (score, joined, hist, nxt, cur, -mid, mid)
        if best is None or item > best:
            best = item
    if best is None:
        return None
    return best[-1]


def _choose_review_candidate(proj, exclude_mids, agency_caps, prefer_next=True):
    mems = _members_by_id(proj)
    exclude = set(exclude_mids or [])
    best = None
    for mid in range(6, 9):
        if mid in exclude:
            continue
        m = mems.get(mid)
        if m is None:
            continue
        agency = _i(m[7])
        if agency <= 0:
            continue
        cap = _i(agency_caps.get(agency, 0))
        hist = min(_i(m[4]), 8)
        joined = _i(m[1])
        cur = _i(m[5])
        nxt = _i(m[6])
        score = 0
        score += 80 if cap > 0 else 0
        score += 55 if joined == 1 else 0
        if prefer_next:
            score += 45 if nxt > 0 else 0
        else:
            score += 45 if cur > 0 else 0
        score += 20 if cur > 0 else 0
        score += 10 * hist
        score += 5 if _i(m[2]) == 1 else 0
        if mid == _i(proj.get('reviewer'), -1):
            score += 35
        if hist == 0:
            score -= 4
        item = (score, joined, hist, nxt, cur, -mid, mid, agency, cap)
        if best is None or item > best:
            best = item
    if best is None:
        return None
    return best[-3], best[-2], best[-1]

def _count_internal_members(proj):
    total = 0
    joined = 0
    for m in proj.get('members', []):
        if len(m) >= 8:
            mid = _i(m[0])
            if 0 <= mid <= 5:
                total += 1
                if _i(m[1]) == 1:
                    joined += 1
    return total, joined


def _count_unjoined(proj):
    internal = 0
    external = 0
    for m in proj.get('members', []):
        if len(m) < 8 or _i(m[1]) == 1:
            continue
        mid = _i(m[0])
        if 0 <= mid <= 5:
            internal += 1
        elif 6 <= mid <= 8:
            external += 1
    return internal, external


def _any_joined_external(proj):
    for m in proj.get('members', []):
        if len(m) >= 8 and 6 <= _i(m[0]) <= 8 and _i(m[1]) == 1:
            return True
    return False


def _reviewer_needed(proj):
    if proj.get('complete'):
        return False
    if proj.get('reviewer') is None:
        return False
    if proj.get('edited') and _stage_kind(proj) == 'complete':
        return False
    return True


def _invite_reward(proj, team, rnd, competitor, stale, internal_unjoined, guest_only):
    due = _i(proj.get('due'), _i(team[2], 9) if team and len(team) > 2 else 9)
    w = due - rnd
    if guest_only:
        r = 2 + 2 * min(stale, 3)
        if w <= 1:
            r += 5
        elif w == 2:
            r += 2
        if competitor:
            r += 1
        return int(max(0, min(12, r)))
    r = 3 + 2 * min(stale, 3)
    if competitor:
        r += 2
    if w <= 0:
        r += 9
    elif w == 1:
        r += 9
    elif w == 2:
        r += 6
    elif w == 3:
        r += 3
    if stale == 0 and w <= 2:
        r += 2
    if internal_unjoined >= 3:
        r += 1
    total_internal, joined_internal = _count_internal_members(proj)
    if total_internal and joined_internal * 2 < total_internal and w <= 2:
        r += 1
    if rnd == 1 and w <= 2:
        r += 2
    return int(max(0, min(30, r)))


def _handoff_ranked(proj, tried, refused_mid):
    mems = _members_by_id(proj)
    tried = set(tried or [])
    out = []
    for mid in range(1, 6):
        m = mems.get(mid)
        if m is None or mid in tried:
            continue
        nxt = _i(m[6])
        if nxt <= 0:
            continue
        cur = _i(m[5])
        joined = _i(m[1])
        hist = min(_i(m[4]), 8)
        score = 0
        score += 70 if joined == 1 else 0
        score += 25 if cur > 0 else 0
        score += 12 * hist
        score += 8 if _i(m[2]) == 1 else 0
        score += 3 * min(_i(m[3]), 3)
        if mid == _i(proj.get('editor'), -1):
            score += 30
        if mid == refused_mid:
            score -= 120
        if hist == 0:
            score -= 6
        out.append((score, joined, hist, nxt, cur, -mid, mid))
    out.sort(reverse=True)
    return [x[-1] for x in out]


def _review_refused_mids(proj, version):
    out = set()
    for ev in proj.get('events', []):
        if _event_kind(ev) == 'review' and _event_version(ev) == version and _is_refusal_event(ev):
            out.add(_event_mid(ev))
    return out


def _review_ranked(proj, tried, excluded, agency_rem):
    mems = _members_by_id(proj)
    skip = set(tried or []) | set(excluded or [])
    out = []
    for mid in range(6, 9):
        if mid in skip:
            continue
        m = mems.get(mid)
        if m is None:
            continue
        agency = _i(m[7])
        if agency <= 0 or agency_rem.get(agency, 0) <= 0:
            continue
        nxt = _i(m[6])
        if nxt <= 0:
            continue
        cur = _i(m[5])
        joined = _i(m[1])
        hist = min(_i(m[4]), 8)
        score = 0
        score += 80 if joined == 1 else 0
        score += 45 if nxt > 0 else 0
        score += 20 if cur > 0 else 0
        score += 12 * hist
        score += 6 if _i(m[2]) == 1 else 0
        if mid == _i(proj.get('reviewer'), -1):
            score += 35
        if hist == 0:
            score -= 4
        out.append((score, joined, hist, nxt, cur, -mid, mid, agency))
    out.sort(reverse=True)
    return out


def _is_active_team(team, proj):
    if team is not None and len(team) > 9 and _i(team[9]) == 1:
        return False
    if _i(proj.get('seats'), 0) > 0:
        return False
    if _has_abandon(proj):
        return False
    return True


def _team_join_snapshot(team):
    if team is not None and len(team) > 3:
        return _i(team[3])
    return 0


def _apply_last_invites(teams, projects):
    prev = _STATE.get('last_invites', {})
    old_stale = _STATE.get('stale', {})
    new_stale = {}
    for tid, val in old_stale.items():
        new_stale[tid] = val
    for tid, meta in prev.items():
        team = teams.get(tid)
        proj = projects.get(tid)
        if team is None or proj is None or not _is_active_team(team, proj):
            new_stale.pop(tid, None)
            continue
        if _team_join_snapshot(team) <= _i(meta.get('joined'), 0):
            new_stale[tid] = _i(old_stale.get(tid), 0) + 1
        else:
            new_stale[tid] = 0
    _STATE['stale'] = new_stale


def _should_workshop(team, proj, rnd):
    if not _is_active_team(team, proj):
        return False
    due = _i(proj.get('due'), _i(team[2], 9) if team and len(team) > 2 else 9)
    w = due - rnd
    if w < 0 or w > 2:
        return False
    joined_total = 0
    for m in proj.get('members', []):
        if len(m) >= 8 and _i(m[1]) == 1:
            joined_total += 1
    if joined_total >= 2:
        return True
    return False


def _plan_invitations(active_ids, teams, projects, rnd, competitor):
    decisions = []
    stale_map = _STATE.get('stale', {})
    for pid in active_ids:
        team = teams[pid]
        proj = projects[pid]
        internal_unjoined, external_unjoined = _count_unjoined(proj)
        if internal_unjoined <= 0 and external_unjoined <= 0:
            continue
        review_need = _reviewer_needed(proj)
        any_ext = _any_joined_external(proj)
        audience = None
        guest_only = False
        if internal_unjoined > 0:
            audience = 'staff'
            if external_unjoined > 0 and review_need and not any_ext:
                audience = 'all'
        else:
            if external_unjoined > 0 and review_need and not any_ext:
                audience = 'guest'
                guest_only = True
            else:
                continue
        if audience is None:
            continue
        joined_now = _team_join_snapshot(team)
        r = _invite_reward(proj, team, rnd, competitor, _i(stale_map.get(pid), 0), internal_unjoined, guest_only)
        decisions.append((pid, audience, 'join', r, False))
    return decisions


def _plan_work(active_ids, teams, projects, rnd):
    work = []
    state_h = _STATE.setdefault('handoff', {})
    state_r = _STATE.setdefault('review', {})
    order = sorted(active_ids, key=lambda pid: (
        _i(projects[pid].get('due'), 9),
        -_count_internal_members(projects[pid])[0],
        pid,
    ))
    # Handoff attempts.
    for pid in order:
        proj = projects[pid]
        if proj.get('complete'):
            continue
        stage = _stage_kind(proj)
        if stage not in ('handoff', 'rehandoff'):
            continue
        version = _current_version(proj)
        ev_tried = _tried_handoff_mids_for_version(proj, version)
        hrec = state_h.get(pid, {})
        state_tried = set()
        if _i(hrec.get('version'), 0) == version:
            state_tried = set(hrec.get('mids', []))
        tried = set(ev_tried) | state_tried
        refused = _refused_mid_for_version(proj, version)
        ranked = _handoff_ranked(proj, tried, refused)
        if not ranked:
            continue
        due = _i(proj.get('due'), _i(teams[pid][2], 9))
        w = due - rnd
        joined_pool = []
        unjoined_pool = []
        mems = _members_by_id(proj)
        for mid in ranked:
            m = mems.get(mid)
            if m is not None and _i(m[1]) == 1:
                joined_pool.append(mid)
            else:
                unjoined_pool.append(mid)
        last_week = -99
        last_version = 0
        if hrec:
            last_week = _i(hrec.get('last_week'), -99)
            last_version = _i(hrec.get('version'), 0)
        pending_last = (last_week == rnd - 1 and last_version == version)
        should = False
        if refused >= 0 and refused in tried:
            should = True
        elif joined_pool:
            if not pending_last:
                should = True
            elif w <= 1:
                should = True
        elif w <= 2:
            should = True
        if should:
            choice = None
            if joined_pool:
                choice = joined_pool[0]
            elif w <= 2:
                choice = unjoined_pool[0] if unjoined_pool else None
            if choice is not None:
                work.append([pid, 'handoff', choice])
                mids = list(state_tried)
                mids.append(choice)
                state_h[pid] = {'version': version, 'mids': mids, 'last_week': rnd}
    # Review permissions.
    agency_rem = _agency_next_caps(projects)
    for pid in order:
        proj = projects[pid]
        if not _reviewer_needed(proj):
            continue
        stage = _stage_kind(proj)
        version = _current_version(proj)
        access = set(_i(x) for x in proj.get('review_access', []))
        refused_mids = _review_refused_mids(proj, version)
        ev_tried = _tried_review_mids_for_version(proj, version)
        rrec = state_r.get(pid, {})
        state_tried = set()
        if _i(rrec.get('version'), 0) == version:
            state_tried = set(rrec.get('mids', []))
        tried = set(ev_tried) | state_tried
        mems = _members_by_id(proj)
        access_suitable = False
        for mid in access:
            if mid in refused_mids:
                continue
            m = mems.get(mid)
            if m is not None and _i(m[1]) == 1 and _i(m[6]) > 0:
                access_suitable = True
                break
        last_week = -99
        last_version = 0
        if rrec:
            last_week = _i(rrec.get('last_week'), -99)
            last_version = _i(rrec.get('version'), 0)
        pending_last = (last_week == rnd - 1 and last_version == version)
        due = _i(proj.get('due'), _i(teams[pid][2], 9))
        w = due - rnd
        should = False
        if stage == 'review':
            if not access_suitable:
                should = True
            elif refused_mids:
                should = True
            elif pending_last and w <= 1:
                should = True
            elif not pending_last and last_week <= rnd - 2:
                should = True
        elif stage in ('handoff', 'rehandoff'):
            planned_handoff = any(row[0] == pid and row[1] == 'handoff' for row in work)
            if w <= 2 and (planned_handoff or version in tried):
                if not access and not pending_last:
                    should = True
                elif pending_last and w <= 1:
                    should = True
        if not should:
            continue
        ranked = _review_ranked(proj, tried | access, refused_mids, agency_rem)
        if not ranked:
            continue
        choice = None
        for item in ranked:
            mid = item[-2]
            agency = item[-1]
            if agency_rem.get(agency, 0) > 0:
                choice = (mid, agency)
                break
        if choice is None:
            continue
        mid, agency = choice
        work.append([pid, 'review', mid])
        agency_rem[agency] = _i(agency_rem.get(agency), 1) - 1
        mids = list(state_tried)
        mids.append(mid)
        state_r[pid] = {'version': version, 'mids': mids, 'last_week': rnd}
    return work

def _eligible_count(proj, audience):
    iun, eun = _count_unjoined(proj)
    if audience == 'staff':
        return iun
    if audience == 'guest':
        return eun
    return iun + eun


def _active_projects(teams, projects):
    out = []
    for pid in sorted(projects):
        proj = projects[pid]
        team = teams.get(pid)
        if _is_active_team(team, proj):
            out.append(pid)
    return out


def _agency_next_remaining(projects):
    vals = {}
    for p in projects.values():
        for m in p.get('members', []):
            if len(m) >= 8 and 6 <= _i(m[0]) <= 8:
                a = _i(m[7])
                if a > 0:
                    v = _i(m[6])
                    if v > vals.get(a, -1):
                        vals[a] = v
    return vals


def _usable_review_access(proj, agency_rem):
    mems = _members_by_id(proj)
    good = []
    for x in proj.get('review_access', []):
        mid = _i(x)
        m = mems.get(mid)
        if m is None:
            continue
        if _i(m[1]) != 1:
            continue
        a = _i(m[7])
        if a <= 0:
            continue
        if _i(m[6]) <= 0:
            continue
        if agency_rem.get(a, 0) <= 0:
            continue
        good.append(mid)
    return good


def _rank_review_candidates(proj, exclude, agency_rem):
    mems = _members_by_id(proj)
    skip = set(exclude or [])
    joined = []
    unjoined = []
    for mid in range(6, 9):
        if mid in skip:
            continue
        m = mems.get(mid)
        if m is None:
            continue
        a = _i(m[7])
        if a <= 0 or agency_rem.get(a, 0) <= 0 or _i(m[6]) <= 0:
            continue
        hist = min(_i(m[4]), 8)
        j = _i(m[1])
        cur = _i(m[5])
        nxt = _i(m[6])
        score = 0
        score += 90 if j == 1 else 0
        score += 15 if cur > 0 else 0
        score += 12 * hist
        score += 5 if _i(m[2]) == 1 else 0
        score += 3 * min(_i(m[3]), 3)
        if mid == _i(proj.get('reviewer'), -1):
            score += 25
        if hist == 0:
            score -= 3
        item = (score, j, hist, cur, nxt, -mid, mid, a)
        if j == 1:
            joined.append(item)
        else:
            unjoined.append(item)
    joined.sort(reverse=True)
    unjoined.sort(reverse=True)
    return joined, unjoined


def _rank_handoff_candidates_v2(proj, exclude, agency_rem=None):
    mems = _members_by_id(proj)
    skip = set(exclude or [])
    joined = []
    unjoined = []
    for mid in range(1, 6):
        if mid in skip:
            continue
        m = mems.get(mid)
        if m is None:
            continue
        nxt = _i(m[6])
        if nxt <= 0:
            continue
        cur = _i(m[5])
        j = _i(m[1])
        hist = min(_i(m[4]), 8)
        score = 0
        score += 85 if j == 1 else 0
        score += 25 if cur > 0 else 0
        score += 12 * hist
        score += 5 if _i(m[2]) == 1 else 0
        score += 3 * min(_i(m[3]), 3)
        if mid == _i(proj.get('editor'), -1):
            score += 30
        if hist == 0:
            score -= 4
        item = (score, j, hist, cur, nxt, -mid, mid)
        if j == 1:
            joined.append(item)
        else:
            unjoined.append(item)
    joined.sort(reverse=True)
    unjoined.sort(reverse=True)
    return [x[-1] for x in joined], [x[-1] for x in unjoined]


def _review_needed_v2(proj):
    if proj.get('complete'):
        return False
    if proj.get('reviewer') is None:
        return False
    st = _stage_kind(proj)
    if st == 'complete':
        return False
    return True


def _plan_work_v2(active_ids, teams, projects, rnd):
    work = []
    need_guest_invite = set()
    agency_rem = _agency_next_remaining(projects)
    hstate = _STATE.setdefault('handoff', {})
    rstate = _STATE.setdefault('review', {})
    order = sorted(active_ids, key=lambda pid: (
        _i(projects[pid].get('due'), 9),
        -_count_internal_members(projects[pid])[0],
        pid,
    ))
    # Handoffs first, because external review can be prepared simultaneously.
    for pid in order:
        proj = projects[pid]
        if proj.get('complete'):
            continue
        st = _stage_kind(proj)
        if st not in ('handoff', 'rehandoff'):
            continue
        version = _current_version(proj)
        rec = hstate.get(pid, {})
        tried = set()
        last_week = -99
        if _i(rec.get('version'), 0) == version:
            tried = set(rec.get('mids', []))
            last_week = _i(rec.get('last_week'), -99)
        refused = _last_refused_mid(proj, version)
        refused_in_tried = refused > 0 and refused in tried
        if last_week == rnd - 1 and not refused_in_tried:
            continue
        due = _i(proj.get('due'), _i(teams[pid][2], 9))
        w = due - rnd
        joined_c, unjoined_c = _rank_handoff_candidates_v2(proj, tried)
        if not joined_c and not unjoined_c:
            continue
        if joined_c and w <= 2:
            choice = joined_c[0]
        elif w <= 2 and unjoined_c:
            choice = unjoined_c[0]
        else:
            continue
        work.append([pid, 'handoff', choice])
        if _i(rec.get('version'), 0) != version:
            tried = set()
        tried.add(choice)
        hstate[pid] = {'version': version, 'mids': list(tried), 'last_week': rnd}
    # Review permissions.
    for pid in order:
        proj = projects[pid]
        if not _review_needed_v2(proj):
            continue
        version = _current_version(proj)
        st = _stage_kind(proj)
        access = set(_i(x) for x in proj.get('review_access', []))
        rec = rstate.get(pid, {})
        tried = set()
        last_week = -99
        if _i(rec.get('version'), 0) == version:
            tried = set(rec.get('mids', []))
            last_week = _i(rec.get('last_week'), -99)
        if last_week == rnd - 1:
            continue
        usable = _usable_review_access(proj, agency_rem)
        due = _i(proj.get('due'), _i(teams[pid][2], 9))
        w = due - rnd
        need_new = False
        require_joined = True
        if st == 'review':
            if not usable:
                need_new = True
        elif st in ('handoff', 'rehandoff'):
            if not usable and w <= 2:
                need_new = True
        elif st == 'return':
            if not usable and w <= 1:
                need_new = True
        if not need_new:
            continue
        excl = access | tried
        joined_r, unjoined_r = _rank_review_candidates(proj, excl, agency_rem)
        if joined_r:
            item = joined_r[0]
        elif (st == 'review' and w <= 1) or (st != 'review' and w <= 1):
            # For urgent projects, prepare permission for an external still to join.
            if unjoined_r:
                item = unjoined_r[0]
                require_joined = False
            else:
                continue
        else:
            continue
        mid = item[-2]
        agency = item[-1]
        if agency_rem.get(agency, 0) <= 0:
            continue
        work.append([pid, 'review', mid])
        if not require_joined:
            need_guest_invite.add(pid)
        agency_rem[agency] = agency_rem.get(agency, 1) - 1
        if _i(rec.get('version'), 0) != version:
            tried = set()
        tried.add(mid)
        rstate[pid] = {'version': version, 'mids': list(tried), 'last_week': rnd}
    return work, need_guest_invite


def _plan_workshops_v2(active_ids, teams, projects, rnd):
    out = set()
    ws = _STATE.setdefault('workshop', {})
    for pid in active_ids:
        proj = projects[pid]
        iun, eun = _count_unjoined(proj)
        if iun + eun <= 0:
            continue
        due = _i(proj.get('due'), _i(teams[pid][2], 9))
        w = due - rnd
        if w > 2 or w < -1:
            continue
        rec = ws.get(pid, {})
        cnt = _i(rec.get('count'), 0)
        if cnt >= 2 or _i(rec.get('last_week'), -99) == rnd - 1:
            continue
        joined = 0
        for m in proj.get('members', []):
            if len(m) >= 8 and 0 <= _i(m[0]) <= 5 and _i(m[1]) == 1:
                joined += 1
        if iun >= 2 or w <= 1 or (joined >= 2 and iun + eun > 0):
            out.add(pid)
            ws[pid] = {'count': cnt + 1, 'last_week': rnd}
    return out

def _plan_invites_v2(active_ids, teams, projects, rnd, competitor, need_guest_invite):
    sin = _STATE.get('stale_in', {})
    sex = _STATE.get('stale_ex', {})
    out = {}
    for pid in active_ids:
        proj = projects[pid]
        team = teams[pid]
        iun, eun = _count_unjoined(proj)
        if iun <= 0 and eun <= 0:
            continue
        due = _i(proj.get('due'), _i(team[2], 9))
        w = due - rnd
        review_need = _review_needed_v2(proj)
        agency_rem = _agency_next_remaining(projects)
        usable = _usable_review_access(proj, agency_rem)
        all_joined_ext = _has_usable_joined_external(proj)
        need_ext = False
        if eun > 0 and review_need:
            if not usable and not all_joined_ext:
                if pid in need_guest_invite or w <= 2 or rnd >= 2:
                    need_ext = True
        if pid in need_guest_invite:
            need_ext = True
        aud = None
        if iun > 0 and need_ext:
            aud = 'all'
        elif iun > 0:
            aud = 'staff'
        elif need_ext:
            aud = 'guest'
        if aud is None:
            continue
        if aud == 'guest':
            stale = _i(sex.get(pid), 0)
            reward = _guest_offer(w, stale, competitor)
        elif aud == 'staff':
            stale = _i(sin.get(pid), 0)
            reward = _internal_offer(w, stale, competitor, iun)
        else:
            stale = max(_i(sin.get(pid), 0), _i(sex.get(pid), 0))
            reward = max(_internal_offer(w, stale, competitor, iun), _guest_offer(w, stale, competitor))
        out[pid] = {
            'aud': aud,
            'trigger': 'join',
            'reward': int(max(0, min(30, reward))),
            'iun': iun,
            'eun': eun,
            'w': w,
        }
    return out


def _update_last_invites(invites):
    _STATE['last_inv'] = {
        pid: {'aud': rec['aud'], 'iun': rec['iun'], 'eun': rec['eun']}
        for pid, rec in invites.items()
    }


def _build_batches(invites, workshops, projects):
    grouped = {}
    used = set()
    for pid, rec in invites.items():
        key = (rec['aud'], rec['trigger'], int(rec['reward']), bool(pid in workshops))
        grouped.setdefault(key, []).append(pid)
        used.add(pid)
    for pid in sorted(workshops):
        if pid in used:
            continue
        proj = projects[pid]
        iun, eun = _count_unjoined(proj)
        if iun == 0:
            aud = 'staff'
        elif eun == 0:
            aud = 'guest'
        else:
            aud = 'staff'
        key = (aud, 'join', 0, True)
        grouped.setdefault(key, []).append(pid)
        used.add(pid)
    batches = []
    for (aud, trigger, reward, ws), teams_list in sorted(grouped.items(), key=lambda kv: (kv[0][2], kv[0][0], kv[0][1], kv[0][3])):
        batches.append({
            'teams': sorted(teams_list),
            'audience': aud,
            'trigger': trigger,
            'reward_yuan': int(reward),
            'workshop': bool(ws),
        })
    return batches


def _action_cost(batches, work, projects):
    cost = 0
    byid = projects
    for b in batches:
        aud = b.get('audience', 'staff')
        reward = _i(b.get('reward_yuan'), 0)
        ws = 1200 if b.get('workshop') else 0
        for pid in b.get('teams', []):
            proj = byid.get(pid)
            if proj is None:
                continue
            n = _eligible_count(proj, aud)
            cost += 35 * n
            cost += reward * 100 * n
            cost += ws
    cost += 500 * len(work)
    return cost


def _trim_rewards_to_cash(batches, work, projects, cash):
    def cost_with_cap(cap):
        tmp = []
        for b in batches:
            nb = dict(b)
            nb['reward_yuan'] = min(_i(nb.get('reward_yuan'), 0), cap)
            tmp.append(nb)
        return tmp, _action_cost(tmp, work, projects)
    _, c0 = cost_with_cap(0)
    if c0 > cash:
        return batches, work, False
    hi = max([_i(b.get('reward_yuan'), 0) for b in batches] + [0])
    lo = 0
    best = None
    bestcap = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        tmp, c = cost_with_cap(mid)
        if c <= cash:
            best = tmp
            bestcap = mid
            lo = mid + 1
        else:
            hi = mid - 1
    if best is None:
        best, _ = cost_with_cap(0)
        bestcap = 0
    return best, work, True


def _ensure_fixed_fit(batches, work, projects, cash):
    # Drop lowest-priority fixed components if absolutely necessary.
    batches = [dict(b) for b in batches]
    work = [list(w) for w in work]
    while _action_cost(batches, work, projects) > cash:
        if work:
            work.pop()
            continue
        if batches:
            # Remove a team from a workshop batch or drop empty batch.
            idx = len(batches) - 1
            b = batches[idx]
            if b.get('teams'):
                b['teams'] = b['teams'][:-1]
            if not b.get('teams'):
                batches.pop()
            continue
        break
    return batches, work


def _decide_impl(observation):
    obs = observation or {}
    rnd = _i(obs.get('round'), 1)
    if rnd <= 1 or _i(_STATE.get('round'), 0) != rnd:
        if rnd <= 1 or not _STATE:
            _reset_state_v2(obs)
        else:
            _STATE['round'] = rnd
    teams = {}
    projects = {}
    for t in obs.get('teams', []):
        if len(t) >= 11:
            teams[_i(t[0])] = t
    for p in obs.get('projects', []):
        if isinstance(p, dict):
            projects[_i(p.get('id'))] = p
    if rnd > 1:
        _update_stale_v2(projects)
    active_ids = _active_projects(teams, projects)
    competitor = bool(obs.get('competitor_offer'))
    work, need_guest_invite = _plan_work_v2(active_ids, teams, projects, rnd)
    workshops = _plan_workshops_v2(active_ids, teams, projects, rnd)
    invites = _plan_invites_v2(active_ids, teams, projects, rnd, competitor, need_guest_invite)
    _update_last_invites(invites)
    batches = _build_batches(invites, workshops, projects)
    cash = max(0, _i(obs.get('cash_fen'), 0))
    batches, work = _ensure_fixed_fit(batches, work, projects, cash)
    batches, work, ok = _trim_rewards_to_cash(batches, work, projects, cash)
    if not ok:
        batches, work = _ensure_fixed_fit(batches, work, projects, cash)
        batches, work, ok = _trim_rewards_to_cash(batches, work, projects, cash)
        if not ok:
            batches, work = _ensure_fixed_fit(batches, work, projects, cash)
            batches, work, _ = _trim_rewards_to_cash(batches, work, projects, cash)
    action = {'batches': batches, 'work': work}
    return action

def _reset_state_v2(obs):
    _STATE.clear()
    _STATE.update({
        'round': _i(obs.get('round'), 1),
        'stale_in': {},
        'stale_ex': {},
        'last_inv': {},
        'handoff': {},
        'review': {},
    })


def _update_stale_v2(projects):
    sin = _STATE.setdefault('stale_in', {})
    sex = _STATE.setdefault('stale_ex', {})
    prev = _STATE.get('last_inv', {})
    for pid, rec in list(prev.items()):
        proj = projects.get(pid)
        if proj is None or _has_abandon(proj) or _i(proj.get('seats'), 0) > 0:
            sin.pop(pid, None)
            sex.pop(pid, None)
            continue
        iun, eun = _count_unjoined(proj)
        aud = rec.get('aud', '')
        if aud in ('staff', 'all'):
            old = _i(rec.get('iun'), iun)
            gain = max(0, old - iun)
            cur = _i(sin.get(pid), 0)
            if gain == 0:
                sin[pid] = min(8, cur + 1)
            elif old > 0 and gain * 2 >= old:
                sin[pid] = 0
            else:
                sin[pid] = cur
        if aud in ('guest', 'all'):
            old = _i(rec.get('eun'), eun)
            gain = max(0, old - eun)
            cur = _i(sex.get(pid), 0)
            if gain == 0:
                sex[pid] = min(8, cur + 1)
            elif old > 0 and gain * 2 >= old:
                sex[pid] = 0
            else:
                sex[pid] = cur

def _internal_offer(w, stale, competitor, iun):
    if w <= 0:
        r = 24
    elif w == 1:
        r = 18
    elif w == 2:
        r = 14
    elif w == 3:
        r = 9
    else:
        r = 4
    stale = _i(stale)
    if stale == 1:
        r = max(r, 9)
    elif stale == 2:
        r = max(r, 16)
    elif stale >= 3:
        r = max(r, 24)
    if competitor:
        r += 2
    if _i(iun) >= 3 and w <= 2:
        r += 1
    return int(max(0, min(30, r)))


def _guest_offer(w, stale, competitor):
    if w <= 0:
        r = 12
    elif w == 1:
        r = 10
    elif w == 2:
        r = 7
    elif w == 3:
        r = 4
    else:
        r = 2
    stale = _i(stale)
    if stale == 1:
        r = max(r, 5)
    elif stale == 2:
        r = max(r, 10)
    elif stale >= 3:
        r = max(r, 16)
    if competitor:
        r += 1
    return int(max(0, min(20, r)))


def _has_usable_joined_external(proj):
    for m in proj.get('members', []):
        if len(m) >= 8 and 6 <= _i(m[0]) <= 8 and _i(m[1]) == 1:
            if _i(m[5]) > 0 or _i(m[6]) > 0:
                return True
    return False


def _plan_invitations_v2(active_ids, teams, projects, rnd, competitor):
    decisions = {}
    sin = _STATE.get('stale_in', {})
    sex = _STATE.get('stale_ex', {})
    for pid in active_ids:
        proj = projects[pid]
        iun, eun = _count_unjoined(proj)
        if iun == 0 and eun == 0:
            continue
        review_need = _reviewer_needed(proj)
        usable_ext = _has_usable_joined_external(proj)
        aud = None
        if iun > 0:
            if review_need and eun > 0 and not usable_ext:
                aud = 'all'
            else:
                aud = 'staff'
        elif eun > 0 and review_need and not usable_ext:
            aud = 'guest'
        if aud is None:
            continue
        due = _i(proj.get('due'), _i(teams[pid][2], 9))
        w = due - rnd
        if aud == 'staff':
            reward = _internal_offer(w, _i(sin.get(pid), 0), competitor, iun)
        elif aud == 'guest':
            reward = _guest_offer(w, _i(sex.get(pid), 0), competitor)
        else:
            stale = max(_i(sin.get(pid), 0), _i(sex.get(pid), 0))
            reward = max(_internal_offer(w, stale, competitor, iun), _guest_offer(w, stale, competitor))
        decisions[pid] = {'audience': aud, 'trigger': 'join', 'reward': int(reward), 'workshop': False}
    return decisions


def _workshop_needed(team, proj, rnd, competitor):
    if not _is_active_team(team, proj):
        return False
    due = _i(proj.get('due'), _i(team[2], 9) if team and len(team) > 2 else 9)
    w = due - rnd
    if w < -2 or w > 3:
        return False
    if w <= 2:
        return True
    if w == 3 and competitor:
        return True
    return False


def _handoff_ranked_v2(proj, tried, refused_mid):
    mems = _members_by_id(proj)
    tried = set(tried or [])
    joined = []
    unjoined = []
    for mid in range(1, 6):
        if mid in tried or mid == refused_mid:
            continue
        m = mems.get(mid)
        if m is None or _i(m[6]) <= 0:
            continue
        cur = _i(m[5])
        j = _i(m[1])
        hist = min(_i(m[4]), 8)
        score = 0
        score += 80 if j == 1 else 0
        score += 30 if cur > 0 else 0
        score += 14 * hist
        score += 8 if _i(m[2]) == 1 else 0
        score += 3 * min(_i(m[3]), 3)
        if mid == _i(proj.get('editor'), -1):
            score += 35
        if hist == 0:
            score -= 5
        item = (score, j, hist, _i(m[6]), cur, -mid, mid)
        if j == 1:
            joined.append(item)
        else:
            unjoined.append(item)
    joined.sort(reverse=True)
    unjoined.sort(reverse=True)
    return [x[-1] for x in joined], [x[-1] for x in unjoined]


def decide(observation):
    try:
        return _decide_impl(observation)
    except Exception:
        return {'batches': [], 'work': []}
