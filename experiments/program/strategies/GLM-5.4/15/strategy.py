"""Team invitation growth strategy for the collaboration workbench.

decide(observation) -> Action dict for the current week (rounds 1..8).
Standard library only.
"""

_MEM = {}

STAGES_HANDOFF = ("\u5f85\u63a5\u624b", "\u5f85\u91cd\u65b0\u63a5\u624b")


def _si(x, d=0):
    try:
        return int(x)
    except Exception:
        return d


def decide(observation):
    try:
        return _decide(observation or {})
    except Exception:
        return {"batches": []}


def _decide(obs):
    rnd = _si(obs.get("round"), 1)
    if rnd <= 1:
        _MEM.clear()
    cash = _si(obs.get("cash_fen"), 0)
    projects = obs.get("projects") or []
    teams = obs.get("teams") or []

    tmap = {}
    for t in teams:
        if isinstance(t, (list, tuple)) and len(t) >= 11:
            tid = _si(t[0], -1)
            if tid > 0:
                tmap[tid] = t
    signed_n = sum(1 for t in tmap.values() if _si(t[9], 0) == 1)

    rc = obs.get("receipt") or {}
    prev_msgs = _si(rc.get("messages"), 0)
    prev_joins = _si(rc.get("joins"), 0)

    base = 2 + (rnd - 1) // 2
    if base > 6:
        base = 6
    if obs.get("competitor_offer"):
        base += 1
    if rnd >= 3 and prev_msgs > 0:
        ratio = float(prev_joins) / float(prev_msgs)
        if ratio < 0.06:
            base += 2
        elif ratio < 0.12:
            base += 1
        elif ratio > 0.6 and base > 2:
            base -= 1
    if rnd >= 4 and signed_n < 40:
        base += 1
    if base > 9:
        base = 9
    trigger = "join" if (rnd <= 2 or rnd >= 8) else "joint"
    ws_cap = 160 if (rnd >= 4 and signed_n < 40) else 120

    invites = []  # {pid, aud, rec, r}
    work = []     # [pid, kind, mid, prio]
    ws_cand = []
    inst_use = {}

    for p in projects:
        if not isinstance(p, dict):
            continue
        pid = _si(p.get("id"), -1)
        if pid <= 0 or pid not in tmap:
            continue
        t = tmap[pid]
        due = _si(t[2], 9)
        signed = _si(t[9], 0) == 1
        stage = str(p.get("stage", ""))
        complete = bool(p.get("complete", False))
        events = p.get("events") or []
        stay = False
        for e in events:
            try:
                if len(e) >= 3 and "\u6cbf\u7528" in str(e[2]):
                    stay = True
                    break
            except Exception:
                pass

        members = p.get("members") or []
        intern = []
        extern = []
        for m in members:
            if len(m) >= 8:
                mid = _si(m[0], -1)
                if 1 <= mid <= 5:
                    intern.append(m)
                elif 6 <= mid <= 8:
                    extern.append(m)
        joined_int = [m for m in intern if _si(m[1]) == 1]
        unj_staff = [m for m in intern if _si(m[1]) == 0]
        unj_guest = [m for m in extern if _si(m[1]) == 0]
        joined_ext = [m for m in extern if _si(m[1]) == 1]
        reviewer = p.get("reviewer")
        needs_review = reviewer is not None

        mem = _MEM.get(pid)
        if mem is None:
            mem = {"h": set(), "hv": {}, "stage": None}
            _MEM[pid] = mem

        # ---------------- invites ----------------
        if (not stay) and (not signed) and (not complete):
            need_guest = needs_review and len(unj_guest) > 0
            if unj_staff or need_guest:
                if unj_staff and need_guest:
                    aud = "all"
                elif unj_staff:
                    aud = "staff"
                else:
                    aud = "guest"
                if aud == "staff":
                    rec = len(intern) + 1
                elif aud == "guest":
                    rec = len(extern)
                else:
                    rec = len(intern) + len(extern) + 1
                if (rnd <= 7 and due >= rnd + 1 and len(joined_int) >= 2
                        and _si(t[7]) <= 1):
                    ws_cand.append((due, -len(joined_int), pid))
                invites.append({"pid": pid, "aud": aud, "rec": rec, "r": 1})
        elif ((not stay) and signed and (not complete) and needs_review
              and unj_guest):
            invites.append({"pid": pid, "aud": "guest",
                            "rec": len(extern), "r": 0})

        # ---------------- work items ----------------
        if (not stay) and (not complete):
            version = _si(p.get("version"), 1)
            refused = set()
            for e in events:
                try:
                    if (len(e) >= 4 and "\u6539\u6d3e" in str(e[2])
                            and _si(e[3], -1) == version):
                        refused.add(_si(e[1], -1))
                except Exception:
                    pass

            if stage in STAGES_HANDOFF:
                hc = mem["hv"].get(version, 0)
                cands = [m for m in joined_int
                         if (version, _si(m[0])) not in mem["h"]
                         and _si(m[0]) not in refused]
                need = False
                prio = 3
                if stage == STAGES_HANDOFF[1]:
                    need = True
                    prio = 0
                elif rnd >= 2:
                    ed = _si(p.get("editor"), -1)
                    erow = None
                    for m in intern:
                        if _si(m[0]) == ed:
                            erow = m
                            break
                    pending_ok = (erow is not None and _si(erow[1]) == 1
                                  and ed not in refused)
                    if (not pending_ok) or due <= rnd + 1:
                        need = True
                        if due <= rnd + 1:
                            prio = 1
                if need and hc < 3 and cands:
                    cands.sort(key=lambda m: (-_si(m[6]), -_si(m[4]), _si(m[0])))
                    pick = cands[0]
                    work.append([pid, "handoff", _si(pick[0]), prio])
                    mem["h"].add((version, _si(pick[0])))
                    mem["hv"][version] = hc + 1

            if needs_review:
                access = set()
                for x in (p.get("review_access") or []):
                    access.add(_si(x, -1))
                if not access:
                    pool = list(joined_ext)
                    if not pool and unj_guest and due <= rnd + 2:
                        pool = list(unj_guest)
                    if pool:
                        def rk(m):
                            inst = _si(m[7], 0)
                            quota = _si(m[6], 0)
                            free = 1 if (quota >= 1
                                         and inst_use.get(inst, 0) < quota) else 0
                            init = 0 if _si(m[0]) == _si(reviewer, -9) else 1
                            return (-free, init, -quota)
                        pool.sort(key=rk)
                        c = pool[0]
                        urgent = ((stage == "\u5f85\u8bc4\u5ba1")
                                  or bool(p.get("edited")) or (due <= rnd + 2))
                        if _si(c[6], 0) >= 1 or urgent:
                            work.append([pid, "review", _si(c[0]),
                                         1 if urgent else 2])
                            inst = _si(c[7], 0)
                            inst_use[inst] = inst_use.get(inst, 0) + 1
                else:
                    if (stage == "\u5f85\u8bc4\u5ba1"
                            and mem.get("stage") == "\u5f85\u8bc4\u5ba1"):
                        pool = [m for m in joined_ext
                                if _si(m[0]) not in access]
                        pool.sort(key=lambda m: (-_si(m[6]),))
                        if pool and _si(pool[0][6], 0) >= 1:
                            work.append([pid, "review", _si(pool[0][0]), 2])
                            inst = _si(pool[0][7], 0)
                            inst_use[inst] = inst_use.get(inst, 0) + 1

            mem["stage"] = stage
        else:
            mem["stage"] = stage

    # ------------- workshop selection -------------
    ws_sel = set()
    if ws_cand:
        ws_cand.sort()
        for it in ws_cand[:ws_cap]:
            ws_sel.add(it[2])

    # ------------- funding guard (paranoid worst case) -------------
    limit = int(cash * 0.95)

    def inv_cost(rw, ws_on, keep_r1):
        tot = 0
        for inv in invites:
            if inv["r"] and not keep_r1:
                continue
            rec = inv["rec"]
            tot += 35 * rec + (100 * rw * rec if inv["r"] else 0)
            if ws_on and inv["pid"] in ws_sel:
                tot += 1200
        return tot

    ws_on = True
    rw = base
    keep_r1 = True
    if 500 * len(work) + inv_cost(rw, True, True) > limit:
        ws_on = False
    while rw > 0 and 500 * len(work) + inv_cost(rw, ws_on, True) > limit:
        rw -= 1
    if 500 * len(work) + inv_cost(rw, ws_on, True) > limit:
        keep_r1 = False
    work.sort(key=lambda w: w[3])
    budget = limit - inv_cost(rw, ws_on, keep_r1)
    while work and 500 * len(work) > budget:
        work.pop()
    if inv_cost(rw, ws_on, keep_r1) + 500 * len(work) > limit:
        work = []
        if inv_cost(rw, ws_on, keep_r1) > limit:
            ws_on = False
            rw = 0
            keep_r1 = False
            if inv_cost(0, False, False) > limit:
                invites = []

    # ------------- assemble action -------------
    groups = {}
    for inv in invites:
        if inv["r"] and not keep_r1:
            continue
        key = (inv["aud"], inv["pid"] in ws_sel if ws_on else False,
               bool(inv["r"]))
        groups.setdefault(key, []).append(inv["pid"])
    batches = []
    for key in sorted(groups):
        aud, ws, rflag = key
        batches.append({
            "teams": sorted(groups[key]),
            "audience": aud,
            "trigger": trigger,
            "reward_yuan": int(rw) if rflag else 0,
            "workshop": bool(ws),
        })
    work_out = [[w[0], w[1], w[2]] for w in work]
    return {"batches": batches, "work": work_out}
