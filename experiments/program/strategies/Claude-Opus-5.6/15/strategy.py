STATE = {}

STAFF_LEVELS = [2, 5, 10, 20]
DEFAULT_STAFF_REWARD = 8
GUEST_BASE_REWARD = 1
GUEST_REVIEW_REWARD = 3


def _old_tool(p):
    for ev in p.get("events", []):
        for cell in ev:
            s = str(cell).lower()
            if ("沿用" in s or "原工具" in s or "old_tool" in s
                    or "legacy" in s):
                return True
    return False


def _refused_members(p):
    out = set()
    for ev in p.get("events", []):
        if len(ev) >= 3:
            s = str(ev[2]).lower()
            if ("改派" in s or "拒绝" in s or "退回" in s
                    or "refuse" in s or "reassign" in s or "return" in s):
                try:
                    out.add(int(ev[1]))
                except Exception:
                    pass
    return out


def _unjoined(members, lo, hi):
    return [m for m in members if lo <= m[0] <= hi and m[1] == 0]


def _joined(members, lo, hi):
    return [m for m in members if lo <= m[0] <= hi and m[1] == 1]


def _choose_staff_reward(tid, rnd, comp, stats, conv):
    # Round 1: explore four reward levels on comparable random cohorts.
    if rnd <= 1:
        return STAFF_LEVELS[(tid - 1) % len(STAFF_LEVELS)]
    if not stats or sum(v[0] for v in stats.values()) < 10:
        return DEFAULT_STAFF_REWARD
    best_r = None
    best_val = -10 ** 18
    for r in STAFF_LEVELS:
        inv, jo = stats.get(r, [0, 0])
        if inv <= 0:
            continue
        rate = jo / float(inv)
        val = rate * 59.0 * conv - r
        if val > best_val:
            best_val = val
            best_r = r
    if best_r is None:
        best_r = DEFAULT_STAFF_REWARD
    # Defend against a competitor promotion by moving one level up.
    if comp:
        higher = [x for x in STAFF_LEVELS if x > best_r]
        if higher:
            best_r = higher[0]
    return int(best_r)


def _want_workshop(p, team_row, rnd, comp):
    if p.get("complete") or _old_tool(p):
        return False
    members = p.get("members", [])
    total_internal = sum(1 for m in members if 0 <= m[0] <= 5)
    if total_internal < 3:
        return False
    if int(team_row[8]) >= 2:
        return False
    due = int(p.get("due", 9))
    if not (rnd <= 3 or due <= rnd + 2):
        return False
    if comp and total_internal < 4:
        return False
    return True


def _pick_handoff(p, rnd, attempts):
    version = int(p.get("version", 1))
    refused = _refused_members(p)
    cur = [x for x in attempts if x[0] == version]
    members = p.get("members", [])
    cands = []
    for m in members:
        mid = int(m[0])
        if not (1 <= mid <= 5):
            continue
        if mid in refused:
            continue
        if [version, mid] in cur:
            continue
        score = 0
        if mid == p.get("editor"):
            score += 100 if rnd <= 2 else 30
        if m[1] == 1:
            score += 50
        if m[6] == 1:
            score += 20
        if m[5] == 1:
            score += 10
        score += 3 * int(m[4])
        cands.append((score, mid))
    if not cands:
        return None, cur
    cands.sort(reverse=True)
    mid = cands[0][1]
    cur.append([version, mid])
    return mid, cur


def _pick_review(p, rnd, attempts, need_pre):
    members = p.get("members", [])
    access = set(int(x) for x in (p.get("review_access") or []))
    reviewer = p.get("reviewer")
    stage = p.get("stage", "")
    joined_ext = _joined(members, 6, 8)
    ready = False
    for m in joined_ext:
        if int(m[0]) in access and (int(m[5]) == 1 or int(m[6]) == 1):
            ready = True
            break
    if stage == "待评审":
        need = not ready
    else:
        need = need_pre and not joined_ext
    if not need:
        return None
    cands = []
    for m in members:
        mid = int(m[0])
        if not (6 <= mid <= 8):
            continue
        if mid in access:
            continue
        key = "%d:%d" % (int(p["id"]), mid)
        last = attempts.get(key)
        if last is not None and rnd - last < 2:
            continue
        score = 0
        if mid == reviewer:
            score += 100
        if m[1] == 1:
            score += 50
        if m[6] == 1:
            score += 20
        if m[5] == 1:
            score += 10
        score += 3 * int(m[4])
        g = int(m[7])
        if g > 0:
            cands.append((score, mid, g))
    if not cands:
        return None
    cands.sort(reverse=True)
    return cands[0]


def _recipient_count(p, audience):
    members = p.get("members", [])
    if audience == "staff":
        return len(_unjoined(members, 1, 5))
    if audience == "guest":
        return len(_unjoined(members, 6, 8))
    return len(_unjoined(members, 1, 8))


def decide(observation):
    state = STATE
    rnd = int(observation.get("round", 1))
    teams = observation.get("teams", [])
    projects = {int(p["id"]): p for p in observation.get("projects", [])}
    cash_fen = int(observation.get("cash_fen", 0) or 0)
    comp = bool(observation.get("competitor_offer", False))
    receipt = observation.get("receipt") or {}

    prev_teams = state.get("prev_teams", {})
    prev_actions = state.get("prev_actions", {})
    stats = state.setdefault("staff_stats", {})
    last_round = state.get("last_round")

    # Update reward-response statistics from the previous week's action.
    if last_round is None or rnd > last_round:
        if receipt:
            state["total_seats"] = state.get("total_seats", 0) + int(receipt.get("seats", 0) or 0)
        for t in teams:
            tid = int(t[0])
            p = projects.get(tid)
            if p is None:
                continue
            old = prev_teams.get(tid)
            act = prev_actions.get(tid)
            if not old or not act:
                continue
            new_staff = 0
            for m in p.get("members", []):
                mid = int(m[0])
                if 1 <= mid <= 5 and m[1] == 1 and old.get(mid, 0) == 0:
                    new_staff += 1
            inv = int(act.get("staff_invited", 0) or 0)
            reward = act.get("reward")
            if inv > 0 and reward is not None:
                arr = stats.setdefault(int(reward), [0, 0])
                arr[0] += inv
                arr[1] += new_staff

    total_joined_internal = 0
    for p in projects.values():
        total_joined_internal += sum(1 for m in p.get("members", []) if 0 <= m[0] <= 5 and m[1] == 1)
    total_seats = state.get("total_seats", 0)
    conv = (total_seats + 0.55 * 20.0) / float(max(1, total_joined_internal) + 20.0)
    conv = max(0.25, min(0.85, conv))

    team_actions = []
    work = []
    handoff_attempts = state.setdefault("handoff_attempts", {})
    review_attempts = state.setdefault("review_attempts", {})

    for t in teams:
        tid = int(t[0])
        p = projects.get(tid)
        if p is None:
            continue
        signed = int(t[9]) == 1 or int(p.get("seats", 0) or 0) > 0
        old = _old_tool(p)
        members = p.get("members", [])
        unj_staff = _unjoined(members, 1, 5)
        unj_guest = _unjoined(members, 6, 8)
        joined_guest = _joined(members, 6, 8)
        reviewer_needed = p.get("reviewer") is not None
        stage = p.get("stage", "")
        due = int(p.get("due", 9))

        # Invitation batch for teams that can still buy seats.
        if not signed and not old and (unj_staff or unj_guest):
            staff_reward = _choose_staff_reward(tid, rnd, comp, stats, conv)
            if reviewer_needed and not joined_guest and (stage == "待评审" or due <= rnd + 2):
                audience = "all" if unj_staff else "guest"
                reward = min(staff_reward, 10) if unj_staff else GUEST_REVIEW_REWARD
            elif unj_staff:
                audience = "staff"
                reward = staff_reward
            else:
                audience = "guest"
                reward = GUEST_REVIEW_REWARD if (reviewer_needed and not joined_guest) else GUEST_BASE_REWARD
            if audience == "all":
                reward = min(int(reward), 10)
            else:
                reward = int(reward)
            ws = _want_workshop(p, t, rnd, comp)
            team_actions.append({
                "tid": tid, "audience": audience, "trigger": "join",
                "reward": reward, "workshop": bool(ws),
            })
        elif not signed and not old:
            # Everyone has joined, but a workshop can still build repeat collaboration.
            ws = _want_workshop(p, t, rnd, comp)
            if ws:
                team_actions.append({
                    "tid": tid, "audience": "staff", "trigger": "join",
                    "reward": 0, "workshop": True,
                })

        # File workflow: handoff.
        if (not old) and (not p.get("complete")) and stage in ("待接手", "待重新接手"):
            attempts = handoff_attempts.get(tid, [])
            mid, attempts = _pick_handoff(p, rnd, attempts)
            handoff_attempts[tid] = attempts
            if mid is not None:
                work.append([tid, "handoff", mid])

    # File workflow: review permissions, respecting shared institution capacity.
    inst_cap = {}
    for p in projects.values():
        for m in p.get("members", []):
            if 6 <= m[0] <= 8:
                g = int(m[7])
                if g > 0:
                    cap = max(int(m[5]), int(m[6]))
                    if cap > inst_cap.get(g, 0):
                        inst_cap[g] = cap

    review_cands = []
    for tid, p in projects.items():
        if _old_tool(p) or p.get("complete") or p.get("reviewer") is None:
            continue
        stage = p.get("stage", "")
        if stage not in ("待接手", "待重新接手", "待评审"):
            continue
        due = int(p.get("due", 9))
        need_pre = due <= rnd + 3
        picked = _pick_review(p, rnd, review_attempts, need_pre)
        if not picked:
            continue
        score, mid, g = picked
        members = p.get("members", [])
        total_internal = sum(1 for m in members if 0 <= m[0] <= 5)
        joined_internal = sum(1 for m in members if 0 <= m[0] <= 5 and m[1] == 1)
        signed = int(projects[tid].get("seats", 0) or 0) > 0
        prio = (100 if stage == "待评审" else 0) + (60 if signed else 0)
        prio += (20 - max(0, due - rnd)) * 3 + total_internal * 2 + joined_internal * 2
        review_cands.append((prio, tid, mid, g))
    review_cands.sort(reverse=True)
    used_inst = {}
    for prio, tid, mid, g in review_cands:
        allow = max(1, inst_cap.get(g, 0)) * 2
        if used_inst.get(g, 0) >= allow:
            continue
        used_inst[g] = used_inst.get(g, 0) + 1
        work.append([tid, "review", mid])
        review_attempts["%d:%d" % (tid, mid)] = rnd

    # Cost control. The contract checks the maximum bonus commitment and fees.
    def total_cost():
        cost = 0
        for a in team_actions:
            p = projects.get(a["tid"])
            if p is None:
                continue
            n = _recipient_count(p, a["audience"])
            cost += n * 35
            cost += n * int(a["reward"]) * 100
            if a["workshop"]:
                cost += 1200
        cost += len(work) * 500
        return cost

    if total_cost() > cash_fen:
        for a in team_actions:
            a["workshop"] = False
    if total_cost() > cash_fen:
        for a in team_actions:
            if a["reward"] > 1:
                a["reward"] = 1
    if total_cost() > cash_fen:
        while work and total_cost() > cash_fen:
            work.pop()
    if total_cost() > cash_fen:
        team_actions = [a for a in team_actions if _recipient_count(projects[a["tid"]], a["audience"]) > 0]
        while team_actions and total_cost() > cash_fen:
            team_actions.pop()

    # Group teams with identical batch parameters to keep the action compact.
    groups = {}
    for a in team_actions:
        key = (a["audience"], a["trigger"], int(a["reward"]), bool(a["workshop"]))
        groups.setdefault(key, []).append(a["tid"])
    batches = []
    for key in sorted(groups):
        audience, trigger, reward, workshop = key
        batches.append({
            "teams": sorted(groups[key]),
            "audience": audience,
            "trigger": trigger,
            "reward_yuan": reward,
            "workshop": workshop,
        })

    # Remember what was sent so next call can measure reward response and avoid
    # duplicate handoff/review attempts.
    state["prev_teams"] = {}
    for tid, p in projects.items():
        state["prev_teams"][tid] = {int(m[0]): int(m[1]) for m in p.get("members", [])}
    prev_actions = {}
    for a in team_actions:
        p = projects.get(a["tid"])
        if p is None:
            continue
        staff_invited = 0
        if a["audience"] in ("staff", "all"):
            staff_invited = len(_unjoined(p.get("members", []), 1, 5))
        prev_actions[a["tid"]] = {
            "staff_invited": staff_invited,
            "reward": int(a["reward"]),
            "audience": a["audience"],
        }
    state["prev_actions"] = prev_actions
    state["last_round"] = rnd

    return {"batches": batches, "work": work}
