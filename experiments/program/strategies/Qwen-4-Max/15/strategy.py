"""Team-invitation growth policy for the collaboration-tool market.

Standard library only.  decide(observation) -> action dict.

Money model (fen): message 35, workshop 1200, handoff/review 500 each,
seat net income 5900 per internal seat.  Rewards are paid per qualifying
recipient, so the maximum commitment is reward * recipients.

Design
------
* Round 1 is a randomized experiment: reward ladder 0/10/20/35, claim
  trigger (join vs joint), workshop A/B at two reward levels, and a
  randomized audience choice (staff vs all) for spaces with guests.
* Later rounds exploit the best measured arm (join counts valued through a
  globally estimated eventual-sign probability, costs taken exactly from
  per-project ledgers), keep a single-factor exploration slice, and fall
  back to zero-reward invites when no arm has positive measured value.
* The file pipeline is kept moving: handoff notices arrive the next week,
  so targets need next-week availability; review access is a durable
  investment, never re-requested for the same member, and prioritized by
  joined guests and published agency quota.
* Spaces that already signed or confirmed the legacy tool get no spend.
* A strict budget guard keeps the maximum commitment inside available cash.
"""

_MSG = 35
_WS = 1200
_WORK = 500
_SEAT = 5900
_MAXR = 55

_ST = None


def _state():
    global _ST
    if _ST is None:
        _ST = {
            "prev": None,
            "stats": {},
            "hist": {},
            "sentpv": {},
            "refused": set(),
            "review_req": set(),
            "churn": set(),
            "seeded": set(),
            "best": (10, "join", False, False),
            "ws_good": False,
            "ws_broad": False,
            "ws_gain": 0.0,
            "explore_off": False,
            "invite_off": False,
            "work_off": False,
            "signed_n": 0,
            "psign": 0.55,
            "round": 1,
            "due": {},
            "streak1": {},
        }
    return _ST


def _i(x, d=0):
    try:
        return int(x)
    except Exception:
        return d


def _find(members, idx):
    for m in members:
        if m and m[0] == idx:
            return m
    return None


def _scan_events(st, p):
    pid = p["id"]
    for e in p.get("events") or []:
        try:
            s = str(e[2])
        except Exception:
            continue
        if ("沿用" in s) or ("原工具" in s):
            st["churn"].add(pid)
        if "改派" in s:
            st["refused"].add((pid, _i(e[1], -1)))


def _snap(p, t):
    js = jg = 0
    for m in p.get("members") or []:
        if len(m) > 1 and m[1] == 1:
            if 1 <= m[0] <= 5:
                js += 1
            elif m[0] >= 6:
                jg += 1
    led = p.get("ledger") or [0, 0, 0]
    return {
        "js": js, "jg": jg,
        "joint": _i(t[7]) if t else 0,
        "streak": _i(t[8]) if t else 0,
        "signed": _i(t[9]) if t else 0,
        "seats": _i(p.get("seats", 0)),
        "done": 1 if p.get("complete") else 0,
        "l0": _i(led[0]) if len(led) > 0 else 0,
        "l1": _i(led[1]) if len(led) > 1 else 0,
        "l2": _i(led[2]) if len(led) > 2 else 0,
    }


def _learn(st, projects, teams):
    prev = st["prev"]
    if not prev:
        return
    cur = {}
    for p in projects:
        cur[p["id"]] = p
    costrows = []
    for pid, plan in prev["plans"].items():
        p = cur.get(pid)
        before = prev["snap"].get(pid)
        if p is None or before is None:
            continue
        now = _snap(p, teams.get(pid))
        djs = max(0, now["js"] - before["js"])
        djg = max(0, now["jg"] - before["jg"])
        h = st["hist"].get(pid)
        if h is None:
            h = {"inv": 0, "joins": 0}
            st["hist"][pid] = h
        if plan["nrec"] > 0:
            h["inv"] += 1
            h["joins"] += djs + djg
        key = plan["key"]
        s = st["stats"].get(key)
        if s is None:
            s = {"n": 0, "inv": 0, "sj": 0, "gj": 0, "joint": 0, "j2": 0,
                 "contracts": 0, "seats": 0, "cost": 0, "income": 0,
                 "sjo": 0, "gjo": 0, "done": 0}
            st["stats"][key] = s
        s["n"] += 1
        s["inv"] += plan["nrec"]
        s["sj"] += djs
        s["gj"] += djg
        if now["signed"] == 0:
            s["sjo"] += djs
            s["gjo"] += djg
        s["done"] += max(0, now["done"] - before["done"])
        s["joint"] += now["joint"]
        if now["streak"] >= 2 and before["streak"] < 2:
            s["j2"] += 1
        s["contracts"] += max(0, now["signed"] - before["signed"])
        s["seats"] += max(0, now["seats"] - before["seats"])
        cled = max(0, (now["l1"] - before["l1"]) + (now["l2"] - before["l2"]))
        cmod = _MSG * plan["nrec"] + _WORK * plan["nwork"]
        if plan["ws"]:
            cmod += _WS
        if plan["trigger"] == "join":
            qual = djs + djg
        else:
            qual = min(djs + djg, now["joint"])
        cmod += plan["reward"] * 100 * qual
        costrows.append((s, cled, cmod))
        s["income"] += max(0, now["l0"] - before["l0"])
    tl = sum(c for _, c, _ in costrows)
    tm = sum(m for _, _, m in costrows)
    use_model = (tl <= 0 and tm > 0)
    for s, cled, cmod in costrows:
        s["cost"] += cmod if use_model else cled
    engaged = 0
    signed = 0
    st["signed_n"] = 0
    for p in projects:
        sn = _snap(p, teams.get(p["id"]))
        if sn["js"] + sn["jg"] >= 1:
            engaged += 1
        if sn["signed"] == 1:
            signed += 1
    st["signed_n"] = signed
    total_joins = 0
    for p in projects:
        sn = _snap(p, teams.get(p["id"]))
        total_joins += sn["js"] + sn["jg"]
    if st.get("invite_off") and signed == 0 and total_joins == 0 and st["round"] >= 3:
        st["work_off"] = True
    elif signed > 0 or total_joins > 0:
        st["work_off"] = False
    lag = 1.35 if st["round"] <= 4 else 1.1
    q = 1.0 * signed / max(1, engaged)
    q = max(0.15, min(0.95, lag * q))
    st["psign"] = q
    vi = _SEAT * q
    vg = 1000.0
    scores = {}
    for key, s in st["stats"].items():
        n = s["n"]
        if n <= 0:
            continue
        value = vi * s["sj"] + vg * s["gj"] + 200 * s["joint"] + 400 * s["j2"]
        scores[key] = (value - s["cost"]) / 100.0 / n
    if scores:
        base = scores.get((10, "join", False, False))
        if base is None:
            base = sum(scores.values()) / len(scores)
        best = None
        bestv = None
        for key, sc in scores.items():
            if key[0] > _MAXR:
                continue
            n = st["stats"][key]["n"]
            w = n / (n + 40.0)
            adj = sc * w + base * (1.0 - w)
            if bestv is None or adj > bestv:
                bestv = adj
                best = key
        if best is not None:
            if bestv < 0:
                st["best"] = (0, "join", False, False)
                st["ws_good"] = False
                st["ws_broad"] = False
                st["explore_off"] = True
                z = scores.get((0, "join", False, False))
                st["invite_off"] = (z is not None and z < 0)
            else:
                st["best"] = best
                st["explore_off"] = False
                st["invite_off"] = False
        gains = []
        need = 1.5
        ws_pos = False
        for rr in (10, 20):
            ka = (rr, "join", True, False)
            kb = (rr, "join", False, False)
            a = scores.get(ka)
            b = scores.get(kb)
            if a is None or b is None:
                continue
            sa = st["stats"][ka]
            sb = st["stats"][kb]
            na = sa["n"]
            nb = sb["n"]
            if na < 15 or nb < 15:
                continue
            gains.append(a - b)
            if a > 0:
                ws_pos = True
            ma = (sa["sj"] + sa["gj"]) / float(na)
            mb = (sb["sj"] + sb["gj"]) / float(nb)
            se = (vi + vg) / 100.0 * ((ma / na + mb / nb) ** 0.5)
            need = max(need, 2.0 * se)
        if gains:
            g = sum(gains) / len(gains)
            st["ws_gain"] = g
            st["ws_good"] = (g > need) and ws_pos
            st["ws_broad"] = (g > max(6.0, 2.0 * need)) and ws_pos


def _pick_editor(st, p, staff, pend, need_joined=True):
    pid = p["id"]
    used = set(m for m, _ in pend)
    best = None
    bestsc = 0.0
    for m in staff:
        idx = m[0]
        if idx in used or (pid, idx) in st["refused"]:
            continue
        joined = m[1] == 1
        avail = (len(m) > 6 and m[6] >= 1) or (m[5] >= 1)
        if need_joined and not joined:
            continue
        if not joined and not avail:
            continue
        sc = 1.0
        if joined:
            sc += 100
        if len(m) > 6 and m[6] >= 1:
            sc += 40
        if m[5] >= 1:
            sc += 12
        if m[2] == 1:
            sc += 15
        sc += 6 * min(m[4], 5)
        if idx == p.get("editor"):
            sc += 5
        if sc > bestsc:
            bestsc = sc
            best = idx
    return best


def _pick_reviewer(st, p, guests, access, caps):
    pid = p["id"]
    best = None
    bestsc = 0.0
    for m in guests:
        idx = m[0]
        if idx in access or (pid, idx) in st["refused"] or (pid, idx) in st["review_req"]:
            continue
        agency = m[7] if len(m) > 7 else 0
        cap = caps.get(agency, 0)
        sc = 1.0
        if m[1] == 1:
            sc += 100
        sc += 8 * min(cap, 4)
        if m[2] == 1:
            sc += 10
        sc += 5 * min(m[4], 5)
        if idx == p.get("reviewer"):
            sc += 10
        if sc > bestsc:
            bestsc = sc
            best = (idx, agency)
    if best is None:
        return None
    caps[best[1]] = max(0, caps.get(best[1], 0) - 1)
    st["review_req"].add((pid, best[0]))
    return best[0]


def _plan_work(st, p, rnd, caps):
    pid = p["id"]
    acts = []
    stage = str(p.get("stage", ""))
    if p.get("complete") or stage == "已交付":
        return acts
    ver = _i(p.get("version", 1), 1)
    mem = p.get("members") or []
    staff = [m for m in mem if 1 <= m[0] <= 5]
    guests = [m for m in mem if 6 <= m[0] <= 8]
    need_review = p.get("reviewer") is not None
    jg_any = any(m[1] == 1 for m in guests)
    js_any = any(m[1] == 1 for m in staff)
    hand_stage = ("待接手" in stage) or ("重新" in stage) or ("待" in stage and "评审" not in stage)
    rev_stage = "评审" in stage
    if stage not in ("待接手", "待评审", "退回在途", "待重新接手", "已交付"):
        if p.get("edited") and need_review:
            rev_stage = True
            hand_stage = False
        elif not p.get("edited"):
            hand_stage = True
    if pid not in st["seeded"]:
        st["seeded"].add(pid)
        ed = p.get("editor")
        if isinstance(ed, int) and 1 <= ed <= 5:
            st["sentpv"].setdefault((pid, "handoff", ver), []).append((ed, 0))
    if hand_stage and staff and rnd == 1:
        if js_any:
            pend0 = st["sentpv"].get((pid, "handoff", ver), [])
            tgt = _pick_editor(st, p, staff, pend0, True)
            if tgt is not None:
                acts.append((pid, "handoff", tgt, ver))
        return acts
    if hand_stage and staff:
        pend = st["sentpv"].get((pid, "handoff", ver), [])
        alive = False
        stuck = True
        lastr = 0
        for midx, r in pend:
            lastr = max(lastr, r)
            m = _find(staff, midx)
            if m is None or (pid, midx) in st["refused"]:
                continue
            if m[1] == 1:
                alive = True
                if m[5] >= 1 or (len(m) > 6 and m[6] >= 1):
                    stuck = False
        send = False
        if not pend:
            send = True
        elif not alive:
            send = True
        elif stuck and (rnd - lastr) >= 2:
            send = True
        if send:
            tgt = _pick_editor(st, p, staff, pend)
            if tgt is not None:
                acts.append((pid, "handoff", tgt, ver))
    if need_review and guests:
        access = set(p.get("review_access") or [])
        if rev_stage:
            ok = False
            for midx in access:
                m = _find(guests, midx)
                if m is not None and m[1] == 1 and m[5] > 0 and (pid, midx) not in st["refused"]:
                    ok = True
                    break
            if not ok:
                tgt = _pick_reviewer(st, p, guests, access, caps)
                if tgt is not None:
                    acts.append((pid, "review", tgt, ver))
        elif rnd <= 4 and not access and (jg_any or js_any):
            tgt = _pick_reviewer(st, p, guests, access, caps)
            if tgt is not None:
                acts.append((pid, "review", tgt, ver))
    return acts


def _policy(st, pid, due, rnd, hopeless, has_guests):
    if hopeless:
        return (0, "join", False, False)
    if rnd <= 1:
        arms = [(0, "join", False), (10, "join", False), (20, "join", False),
                (35, "join", False), (10, "joint", False), (10, "join", True),
                (20, "join", True)]
        r, trg, ws = arms[pid % 7]
        return (r, trg, ws, bool(has_guests and pid % 2 == 0))
    r, trg, ws, ua = st["best"]
    if st["ws_good"] and due <= rnd + 1:
        ws = True
    if st["ws_good"] and st["streak1"].get(pid) and due <= rnd + 2:
        ws = True
    if st.get("ws_broad") and st.get("need_ws", {}).get(pid):
        ws = True
    if (not st["explore_off"]) and pid % 7 == (rnd % 7):
        opts = [(min(_MAXR, r + 8), trg, ws, ua),
                (max(0, r - 6), trg, ws, ua),
                (r, "joint" if trg == "join" else "join", ws, ua),
                (r, trg, not ws, ua)]
        return opts[(pid // 7 + rnd) % 4]
    return (r, trg, ws, ua)


def _decide(obs):
    st = _state()
    rnd = _i(obs.get("round", 1), 1)
    cash = _i(obs.get("cash_fen", 0))
    comp = bool(obs.get("competitor_offer", False))
    raw = obs.get("projects") or []
    if cash < 1000 or not raw:
        return {"batches": [], "work": []}
    projects = []
    for p in raw:
        if not isinstance(p, dict) or "id" not in p:
            continue
        ms = []
        for m in p.get("members") or []:
            if not m:
                continue
            m = list(m)
            if len(m) < 8:
                m = m + [0] * (8 - len(m))
            ms.append(m)
        p["members"] = ms
        projects.append(p)
    if not projects:
        return {"batches": [], "work": []}
    teams = {}
    for row in obs.get("teams") or []:
        if not row:
            continue
        r = list(row) + [0] * (11 - len(row)) if len(row) < 11 else list(row)
        teams[r[0]] = r
    st["round"] = rnd
    if rnd >= 2:
        _learn(st, projects, teams)
    for p in projects:
        _scan_events(st, p)
    st["due"] = {}
    st["streak1"] = {}
    for pid, t in teams.items():
        st["due"][pid] = _i(t[2], 9)
        if _i(t[8]) == 1:
            st["streak1"][pid] = True
    st["need_ws"] = {}
    for p in projects:
        t = teams.get(p["id"])
        if t is None:
            continue
        js = sum(1 for m in p.get("members") or [] if 1 <= m[0] <= 5 and m[1] == 1)
        if js >= 1 and _i(t[8]) <= 1:
            st["need_ws"][p["id"]] = True
    caps = {}
    for p in projects:
        for m in p.get("members") or []:
            if m[0] >= 6 and len(m) > 7 and m[7] > 0:
                a = m[7]
                c = max(m[5], m[6] if len(m) > 6 else 0)
                if c > caps.get(a, 0):
                    caps[a] = c
    order = sorted(projects, key=lambda p: (_i((teams.get(p["id"]) or [0, 0, 9])[2], 9), p["id"]))
    plans = {}
    snaps = {}
    work = []
    groups = {}
    ws_only = []
    for p in order:
        pid = p["id"]
        t = teams.get(pid)
        if t is None:
            continue
        snaps[pid] = _snap(p, t)
        signed = _i(t[9]) == 1
        dead = signed or (pid in st["churn"])
        mem = p.get("members") or []
        staff = [m for m in mem if 1 <= m[0] <= 5]
        guests = [m for m in mem if 6 <= m[0] <= 8]
        ns = sum(1 for m in staff if m[1] == 0)
        js_n = sum(1 for m in staff if m[1] == 1)
        ng = sum(1 for m in guests if m[1] == 0)
        jg = sum(1 for m in guests if m[1] == 1)
        need_review = p.get("reviewer") is not None
        nwork = 0
        if not dead and not st["work_off"]:
            acts = _plan_work(st, p, rnd, caps)
            work.extend(acts)
            nwork = len(acts)
        if dead or st["invite_off"]:
            continue
        due = _i(t[2], 9)
        h = st["hist"].get(pid) or {"inv": 0, "joins": 0}
        hopeless = (rnd >= 6 and h["inv"] >= 4 and h["joins"] == 0)
        if ns == 0:
            if need_review and jg == 0 and ng > 0:
                aud, nrec = "guest", ng
                r, trg, ws, ua = _policy(st, pid, due, rnd, hopeless, False)
            else:
                if (not signed) and _i(t[8]) <= 1 and due <= rnd + 2:
                    if st["ws_good"]:
                        ws_only.append(pid)
                    elif st["signed_n"] > 0 and js_n >= 1 and len(ws_only) < 80:
                        ws_only.append(pid)
                continue
        else:
            r, trg, ws, ua = _policy(st, pid, due, rnd, hopeless, ng > 0)
            if need_review and jg == 0 and ng > 0:
                aud, nrec = "all", ns + ng
            elif ua and ng > 0:
                aud, nrec = "all", ns + ng
            else:
                aud, nrec = "staff", ns
        if comp and not hopeless:
            r += 3
        if ns == 1 and r > 6:
            r -= 5
        if aud == "guest" and r > 10:
            r = 10
        if due < rnd:
            r = r // 2
        elif due <= rnd + 1 and not hopeless:
            r += 4
        r = int(max(0, min(_MAXR, r)))
        if aud == "staff":
            ncap = len(staff)
        elif aud == "guest":
            ncap = len(guests)
        else:
            ncap = len(staff) + len(guests)
        key = (r, trg, bool(ws), aud == "all")
        plans[pid] = {"key": key, "nrec": nrec, "ncap": max(nrec, ncap + 1),
                      "reward": r, "trigger": trg, "ws": bool(ws), "nwork": nwork}
        groups.setdefault((aud, trg, r, bool(ws)), []).append(pid)
    ws_only = [pid for pid in ws_only if pid not in plans]
    if ws_only:
        groups.setdefault(("staff", "join", 0, True), []).extend(ws_only)
        for pid in ws_only:
            plans[pid] = {"key": (0, "join", True, False), "nrec": 0, "ncap": 5,
                          "reward": 0, "trigger": "join", "ws": True, "nwork": 0}

    def total_cost():
        c = _WORK * len(work)
        for (aud, trg, r, ws), ids in groups.items():
            n = 0
            for pid in ids:
                n += plans[pid].get("ncap", plans[pid]["nrec"])
            c += _MSG * n + r * 100 * n + (_WS * len(ids) if ws else 0)
        return c

    budget = max(0, cash - 5000)
    if total_cost() > budget:
        for gk in list(groups.keys()):
            if gk[3]:
                ids = groups.pop(gk)
                nk = (gk[0], gk[1], gk[2], False)
                groups.setdefault(nk, []).extend(ids)
                for pid in ids:
                    plans[pid]["ws"] = False
                    k = plans[pid]["key"]
                    plans[pid]["key"] = (k[0], k[1], False, k[3])
    while total_cost() > budget:
        mx = 0
        for gk in groups:
            mx = max(mx, gk[2])
        if mx <= 0:
            break
        newr = max(0, mx - max(1, mx // 4))
        ng = {}
        for (aud, trg, r, ws), ids in groups.items():
            rr = newr if r == mx else r
            ng.setdefault((aud, trg, rr, ws), []).extend(ids)
            if r == mx:
                for pid in ids:
                    plans[pid]["reward"] = rr
                    k = plans[pid]["key"]
                    plans[pid]["key"] = (rr, k[1], k[2], k[3])
        groups = ng
    while total_cost() > budget and groups:
        gk = max(groups.keys(), key=lambda k: (k[2], len(groups[k])))
        ids = groups[gk]
        pid = ids.pop()
        del plans[pid]
        if not ids:
            del groups[gk]
    while _WORK * len(work) > budget and work:
        work.pop()
    wseen = set()
    wout = []
    for (pid, task, midx, ver) in work:
        if (pid, task) in wseen:
            continue
        wseen.add((pid, task))
        st["sentpv"].setdefault((pid, task, ver), []).append((midx, rnd))
        wout.append([pid, task, midx])
    batches = []
    used = set()
    for (aud, trg, r, ws), ids in groups.items():
        ids2 = [i for i in sorted(ids) if i not in used]
        used.update(ids2)
        if not ids2:
            continue
        batches.append({"teams": ids2, "audience": aud, "trigger": trg,
                        "reward_yuan": int(r), "workshop": bool(ws)})
    st["prev"] = {"plans": plans, "snap": snaps}
    return {"batches": batches, "work": wout}


def decide(observation):
    try:
        if isinstance(observation, (str, bytes)):
            import json
            observation = json.loads(observation)
        if not isinstance(observation, dict):
            return {}
        r = _i(observation.get("round", 1), 1)
        st = _state()
        if r < st.get("round", 1):
            global _ST
            _ST = None
        return _decide(observation)
    except Exception:
        return {"batches": [], "work": []}
