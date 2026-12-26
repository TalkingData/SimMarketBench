# -*- coding: utf-8 -*-
"""Adaptive operating policy for the team-invitation market.

The policy is deliberately defensive: it only uses information present in the
opening observation, keeps a small amount of state between the eight calls,
learns from project-level outcomes, and never emits an action whose worst case
commitment exceeds the cash reported by the workbench.
"""
import copy
import math

_STATE = {}

# Reward grid used for exploitation.  The exploration arms below are slightly
# wider, which is useful before the response curve is known.
REWARDS = (0, 2, 3)
EXPLORE_REWARDS = (0, 2, 3)
ALL_REWARDS = tuple(sorted(set(REWARDS) | set(EXPLORE_REWARDS)))

# (audience, trigger, reward, workshop)
EXPLORE_ARMS = (
    ("staff", "join", 0, False),
    ("staff", "join", 3, False),
    ("staff", "joint", 3, False),
    ("staff", "joint", 3, False),
    ("staff", "joint", 3, False),
    ("all", "join", 0, False),
    ("all", "joint", 3, False),
    ("all", "joint", 6, False),
    ("all", "joint", 3, False),
    ("staff", "join", 0, True),
)

STAGES = ("待接手", "待评审", "退回在途", "待重新接手", "已交付", "其他")


def _sigmoid(z):
    if z >= 0.0:
        if z > 35.0:
            return 1.0
        return 1.0 / (1.0 + math.exp(-z))
    if z < -35.0:
        return 0.0
    ez = math.exp(z)
    return ez / (1.0 + ez)


def _dot(a, b):
    s = 0.0
    for x, y in zip(a, b):
        if x:
            s += x * y
    return s


def _kind_bucket(kind):
    text = str(kind)
    h = 0
    for i, ch in enumerate(text):
        h = (h * 131 + (i + 1) * ord(ch) + 17) & 0x7fffffff
    return h % 8


def _kind_vec(kind):
    v = [0.0] * 8
    v[_kind_bucket(kind)] = 1.0
    return v


def _stage_vec(stage):
    text = str(stage)
    try:
        i = STAGES.index(text)
    except ValueError:
        i = 5
    v = [0.0] * 6
    v[i] = 1.0
    return v


def _u01(pid, rnd, salt=0):
    x = (int(pid) * 2654435761 + int(rnd) * 40503 + int(salt) * 977 + 12345) & 0xffffffff
    x ^= x >> 16
    x = (x * 2246822519) & 0xffffffff
    x ^= x >> 13
    x = (x * 3266489917) & 0xffffffff
    x ^= x >> 16
    return (x & 0xffffffff) / 4294967296.0


def _event_text(e):
    try:
        return str(e[2])
    except Exception:
        return ""


def _is_lost(p):
    for e in p.get("events", []) or []:
        t = _event_text(e)
        if "沿用" in t or "原工具" in t:
            return True
    return False


def _is_signed(p, team):
    try:
        if int(p.get("seats", 0)) > 0:
            return True
    except Exception:
        pass
    try:
        if int(team[9]) == 1:
            return True
    except Exception:
        pass
    try:
        if int(p.get("ledger", [0, 0, 0])[0]) > 0:
            return True
    except Exception:
        pass
    return False


def _is_complete(p):
    if bool(p.get("complete", False)):
        return True
    return str(p.get("stage", "")) == "已交付"


def _members(p):
    out = {}
    for m in p.get("members", []) or []:
        try:
            if len(m) >= 8:
                out[int(m[0])] = m
        except Exception:
            continue
    return out


def _ctx(p, team, rnd, competitor):
    members = _members(p)
    staff = [m for mid, m in members.items() if mid <= 5]
    guests = [m for mid, m in members.items() if mid >= 6]
    joined_staff = sum(1 for m in staff if int(m[1]))
    joined_guest = sum(1 for m in guests if int(m[1]))
    try:
        active_staff = int(team[4])
        active_guest = int(team[5])
        joint = int(team[7])
        streak = int(team[8])
        joined_total = int(team[3])
    except Exception:
        active_staff = sum(1 for m in staff if int(m[2]))
        active_guest = sum(1 for m in guests if int(m[2]))
        joint = sum(1 for m in members.values() if int(m[3]) > 0)
        streak = 0
        joined_total = joined_staff + joined_guest
    if joined_total < joined_staff + joined_guest:
        joined_total = joined_staff + joined_guest
    hist = {}
    for h in p.get("history", []) or []:
        try:
            mid = int(h[1])
            hist[mid] = hist.get(mid, 0) + 1
        except Exception:
            pass
    contact = max(1, len(members))
    try:
        due = int(p.get("due", rnd))
    except Exception:
        due = rnd
    try:
        access = set(int(x) for x in (p.get("review_access", []) or []))
    except Exception:
        access = set()
    return {
        "members": members,
        "staff": staff,
        "guests": guests,
        "joined_staff": joined_staff,
        "joined_guest": joined_guest,
        "joined_total": joined_total,
        "active_staff": active_staff,
        "active_guest": active_guest,
        "joint": joint,
        "streak": streak,
        "contact": contact,
        "hist": hist,
        "due": due,
        "due_slack": due - rnd,
        "kind": p.get("kind", ""),
        "kind_vec": _kind_vec(p.get("kind", "")),
        "stage": str(p.get("stage", "")),
        "stage_vec": _stage_vec(p.get("stage", "")),
        "edited": 1.0 if bool(p.get("edited", False)) else 0.0,
        "complete": 1.0 if _is_complete(p) else 0.0,
        "needs_review": 1.0 if p.get("reviewer", None) is not None else 0.0,
        "access": access,
        "competitor": 1.0 if competitor else 0.0,
        "editor": p.get("editor", None),
        "reviewer": p.get("reviewer", None),
        "version": int(p.get("version", 1) or 1),
        "unjoined_staff": sum(1 for m in staff if not int(m[1])),
        "unjoined_guest": sum(1 for m in guests if not int(m[1])),
        "joined_frac": joined_total / float(contact),
        "active_frac": active_staff / float(max(1, len(staff))),
    }


def _join_x(c, m, tr):
    r = float(tr.get("reward", 0)) / 20.0
    invited = 1.0 if tr.get("invited", False) else 0.0
    joint = 1.0 if invited and tr.get("trigger", "join") == "joint" else 0.0
    ws = 1.0 if tr.get("workshop", False) else 0.0
    comp = c["competitor"]
    mid = int(m[0])
    x = [
        1.0, r, math.sqrt(max(r, 0.0)), joint, ws, comp,
        joint * r, ws * r, comp * r, invited,
        c["due_slack"] / 8.0, c["joined_frac"], c["active_frac"],
        math.log1p(max(0, int(m[4]))),
        math.log1p(c["hist"].get(mid, 0)),
        1.0 if c["editor"] == mid else 0.0,
        1.0 if c["reviewer"] == mid else 0.0,
        1.0 if mid >= 6 else 0.0,
        c["contact"] / 9.0,
    ]
    x.extend(c["kind_vec"])
    return x


def _activity_x(c, m, tr, is_new):
    ws = 1.0 if tr.get("workshop", False) else 0.0
    new = 1.0 if is_new else 0.0
    joint = 1.0 if is_new and tr.get("trigger", "join") == "joint" else 0.0
    r = float(tr.get("reward", 0)) / 20.0 if is_new else 0.0
    mid = int(m[0])
    x = [
        1.0, ws, new, joint, r, c["competitor"],
        math.log1p(c["joined_staff"]), math.log1p(c["active_staff"]),
        math.log1p(c["joint"]),
        1.0 if (not is_new and int(m[2])) else 0.0,
        1.0 if (not is_new and int(m[3]) > 0) else 0.0,
        math.log1p(max(0, int(m[4]))),
        math.log1p(c["hist"].get(mid, 0)),
        1.0 if mid >= 6 else 0.0,
        c["due_slack"] / 8.0,
    ]
    x.extend(c["kind_vec"])
    return x


def _contract_x(c, work_h, work_r):
    x = [
        1.0, c["due_slack"] / 8.0, 1.0 if c["due_slack"] <= 0 else 0.0,
        math.log1p(c["joined_staff"]), math.log1p(c["active_staff"]),
        math.log1p(c["joint"]), math.log1p(c["streak"]),
        c["edited"], c["complete"], c["needs_review"],
        len(c["access"]) / 3.0, 1.0 if work_h else 0.0,
        1.0 if work_r else 0.0, c["competitor"],
        math.log1p(c["active_guest"]), c["unjoined_staff"] / 5.0,
    ]
    x.extend(c["stage_vec"])
    x.extend(c["kind_vec"])
    return x


def _seat_x(c):
    return [1.0, float(c["joined_staff"]), float(c["active_staff"]),
            float(c["joint"]), float(c["active_guest"]),
            float(c["streak"]), c["edited"]]


def _prior(length, base):
    out = list(base)
    while len(out) < length:
        out.append(0.0)
    return out[:length]


JOIN_PRIOR = _prior(27, [-1.8, 0.5, 0.4, -0.2, 0.2, -0.5, 0.1, 0.1, 0.2,
                           0.2, 0.0, 0.0, 0.0, 0.1, 0.1, 0.2, 0.1, 0.0,
                           0.0])
JOIN_REG = _prior(27, [0.5, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0,
                       1.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0,
                       2.0])
ACTIVE_PRIOR = _prior(23, [0.2, 0.5, -0.4, 0.4, 0.1, -0.2, 0.1, 0.3,
                            0.2, 0.7, 0.5, 0.1, 0.1, 0.0, 0.0])
ACTIVE_REG = _prior(23, [0.5, 1.0, 1.0, 1.0, 1.0, 1.0, 2.0, 2.0, 2.0,
                         2.0, 2.0, 2.0, 2.0, 2.0, 2.0])
JOINT_PRIOR = _prior(23, [-1.0, 0.7, -0.3, 0.5, 0.1, -0.2, 0.1, 0.2,
                           0.4, 0.5, 0.8, 0.1, 0.1, 0.0, 0.0])
JOINT_REG = ACTIVE_REG
CONTRACT_PRIOR = _prior(30, [-2.6, 0.0, 1.0, 0.2, 0.5, 0.3, 0.2, 0.5,
                              0.7, 0.0, 0.1, 0.2, 0.2, -0.3, 0.1, -0.3])
CONTRACT_REG = _prior(30, [0.5, 1.0, 1.0, 2.0, 2.0, 2.0, 2.0, 2.0,
                            2.0, 2.0, 2.0, 1.0, 1.0, 1.0, 2.0, 2.0])
SEAT_PRIOR = [0.0, 0.2, 0.7, 0.1, 0.0, 0.0, 0.0]
SEAT_REG = [1.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0]


def _fit_logistic(records, prior, reg, iterations=6, initial=None):
    w = list(initial if initial is not None else prior)
    if not records:
        return w
    d = len(prior)
    for _ in range(iterations):
        g = [reg[i] * (w[i] - prior[i]) for i in range(d)]
        h = [reg[i] for i in range(d)]
        for x, y, wt in records:
            p = _sigmoid(_dot(x, w))
            dlt = wt * (p - y)
            q = wt * p * (1.0 - p)
            for i in range(d):
                xi = x[i]
                if xi:
                    g[i] += dlt * xi
                    h[i] += q * xi * xi
        for i in range(d):
            step = g[i] / h[i] if h[i] > 1e-9 else 0.0
            if step > 2.0:
                step = 2.0
            elif step < -2.0:
                step = -2.0
            w[i] -= 0.75 * step
    return w


def _solve_linear(a, b):
    n = len(b)
    a = [row[:] for row in a]
    b = b[:]
    for col in range(n):
        piv = col
        for r in range(col + 1, n):
            if abs(a[r][col]) > abs(a[piv][col]):
                piv = r
        if abs(a[piv][col]) < 1e-12:
            continue
        if piv != col:
            a[col], a[piv] = a[piv], a[col]
            b[col], b[piv] = b[piv], b[col]
        div = a[col][col]
        for j in range(col, n):
            a[col][j] /= div
        b[col] /= div
        for r in range(n):
            if r == col:
                continue
            f = a[r][col]
            if f == 0.0:
                continue
            for j in range(col, n):
                a[r][j] -= f * a[col][j]
            b[r] -= f * b[col]
    return b


def _fit_ridge(records, prior, reg):
    d = len(prior)
    a = [[0.0] * d for _ in range(d)]
    b = [0.0] * d
    for i in range(d):
        a[i][i] = reg[i]
        b[i] = reg[i] * prior[i]
    for x, y, wt in records:
        for i in range(d):
            xi = x[i]
            if xi == 0.0:
                continue
            b[i] += wt * xi * y
            for j in range(d):
                if x[j] != 0.0:
                    a[i][j] += wt * xi * x[j]
    return _solve_linear(a, b)


def _market_key(obs):
    """Stable identity for one market (the current file name may change)."""
    rows = []
    for p in obs.get("projects", []) or []:
        history = []
        for h in p.get("history", []) or []:
            try:
                history.append(tuple(h))
            except Exception:
                history.append(str(h))
        rows.append((p.get("id"), p.get("kind"), p.get("due"),
                     p.get("author"), p.get("editor"), p.get("reviewer"),
                     tuple(history), len(p.get("members", []) or [])))
    return tuple(rows)



def _default_treatment():
    return {"audience": "staff", "trigger": "join", "reward": 0,
            "workshop": False, "invited": False}


def _learn(st, prev, pmap, tmap, rnd, competitor):
    for pid, old in prev.get("projects", {}).items():
        p0 = old.get("p")
        p1 = pmap.get(pid)
        if p0 is None or p1 is None:
            continue
        t0 = old.get("team", [])
        t1 = tmap.get(pid, [])
        stat = st.setdefault("stats", {}).setdefault(pid, [0, 0, 0, 0])
        old_targets = set(old.get("targets", []))
        if old_targets:
            gained = sum(1 for mid in old_targets
                         if int(_members(p1).get(mid, [0, 0])[1]) and
                         not int(_members(p0).get(mid, [0, 0])[1]))
            stat[0] += 1
            stat[1] += len(old_targets)
            stat[2] += gained
            stat[3] = 0 if gained else stat[3] + 1
        c0 = _ctx(p0, t0, prev.get("round", rnd - 1), prev.get("competitor", False))
        m0 = c0["members"]
        m1 = _members(p1)
        tr = dict(old.get("treatment", _default_treatment()))
        targets = set(old.get("targets", []))
        for mid, row0 in m0.items():
            row1 = m1.get(mid)
            if row1 is None:
                continue
            was_joined = bool(int(row0[1]))
            joined_now = 1 if int(row1[1]) else 0
            t2 = dict(tr)
            t2["invited"] = mid in targets
            if mid not in targets:
                # An uninvited contact cannot respond to this project's reward
                # or trigger; do not contaminate the causal training sample.
                t2["reward"] = 0
                t2["trigger"] = "join"
            # Joining is observable only for people who were not joined before.
            if not was_joined:
                st["join_records"].append((_join_x(c0, row0, t2), joined_now, 1.0))
            if was_joined or joined_now:
                xa = _activity_x(c0, row0, t2, not was_joined)
                st["active_records"].append((xa, 1 if int(row1[2]) else 0, 1.0))
                st["joint_records"].append((xa, 1 if int(row1[3]) > 0 else 0, 1.0))
        # A project is at risk only while it is unfinished, unsigned and has
        # not adopted the old tool.  Use next week's state, as in prediction.
        at_risk = (not _is_signed(p0, t0) and not _is_lost(p0) and
                   not _is_complete(p0) and c0["due_slack"] >= 0)
        if at_risk:
            c1 = _ctx(p1, t1, rnd, competitor)
            wh, wr = old.get("work", (0, 0))
            y = 1.0 if _is_signed(p1, t1) else 0.0
            st["contract_records"].append((_contract_x(c1, wh, wr), y, 1.0))
        if _is_signed(p1, t1) and not _is_signed(p0, t0):
            c1 = _ctx(p1, t1, rnd, competitor)
            st["seat_records"].append((_seat_x(c1), int(p1.get("seats", 0) or 0), 1.0))
    for key in ("join_records", "active_records", "joint_records", "contract_records"):
        if len(st[key]) > 30000:
            st[key] = st[key][-30000:]



def _refusal(t):
    return ("改派" in t) or ("拒绝" in t)


def _done(t):
    return ("完成" in t) or ("办结" in t) or ("已修订" in t) or ("交付" in t)


def _handoff_request(t):
    if "评审" in t:
        return False
    return (("接手" in t) or ("转交" in t) or ("指派" in t) or ("交接" in t)) and not _done(t) and not _refusal(t)


def _handoff_state(p, version):
    active = set()
    attempted = set()
    saw = False
    for e in p.get("events", []) or []:
        try:
            if int(e[3]) != int(version):
                continue
            mid = int(e[1])
        except Exception:
            continue
        t = _event_text(e)
        if _refusal(t):
            active.discard(mid)
            attempted.add(mid)
            saw = True
        elif _done(t):
            active.clear()
            saw = True
        elif _handoff_request(t):
            active.add(mid)
            attempted.add(mid)
            saw = True
    return active, attempted


def _stage_handoff(stage):
    return ("接手" in stage) and ("评审" not in stage) and ("退回在途" not in stage)


def _stage_review(stage):
    return "评审" in stage


def _work_priority(c, p):
    slack = c["due_slack"]
    urgency = 1000.0 / float(max(1, slack + 2))
    value = 40.0 * c["active_staff"] + 25.0 * c["joint"] + 10.0 * c["streak"]
    if c["edited"]:
        value += 20.0
    return urgency + value


def _refusal_count(p, mid):
    n = 0
    for e in p.get("events", []) or []:
        try:
            if int(e[1]) == int(mid) and _refusal(_event_text(e)):
                n += 1
        except Exception:
            pass
    return n


def _build_work(pmap, tmap, ctxs, rnd, budget, invited=None):
    """Schedule notices that arrive next week.

    Only joined members with next-week capacity are useful recipients.  Review
    capacity is shared by institution and is therefore consumed globally.
    """
    candidates = []
    invited = invited or {}
    for pid, p in pmap.items():
        c = ctxs[pid]
        team = tmap.get(pid, [])
        if _is_signed(p, team) or _is_lost(p) or _is_complete(p) or c["due"] < rnd:
            continue
        stage = c["stage"]
        member_invited = invited.get(pid, set())
        pri = _work_priority(c, p)
        if _stage_handoff(stage) and c["due"] >= rnd + 1:
            active, attempted = _handoff_state(p, c["version"])
            valid = False
            for mid in active:
                m = c["members"].get(mid)
                if (m is not None and int(m[6]) > 0 and
                        (int(m[1]) or mid in member_invited)):
                    valid = True
            steps_after = 1 + (1 if c["needs_review"] else 0)
            urgent = (c["due"] - (rnd + 1)) <= steps_after
            if (not valid) or (urgent and len(active) < 2):
                best = None
                for mid, m in c["members"].items():
                    if mid < 1 or mid > 5 or mid in attempted:
                        continue
                    if int(m[6]) <= 0:
                        continue
                    if (not int(m[1]) and
                            not (mid in member_invited and c["due"] - rnd <= 1)):
                        continue
                    score = (3.0 * int(m[1]) + 2.0 * int(m[2]) + 2.0 * int(m[3]) +
                             2.0 * (1.0 if mid in member_invited else 0.0) +
                             1.5 * math.log1p(max(0, int(m[4]))) +
                             1.0 * math.log1p(c["hist"].get(mid, 0)) -
                             4.0 * _refusal_count(p, mid))
                    if mid == c["editor"]:
                        score += 4.0
                    if best is None or score > best[0]:
                        best = (score, mid)
                if best is not None:
                    candidates.append((pri, pid, "handoff", best[1], None))
        review_due = rnd + (1 if _stage_review(stage) else 2)
        if c["needs_review"] and not _is_complete(p) and c["due"] >= review_due:
            access = set(c["access"])
            valid_access = False
            for mid in access:
                m = c["members"].get(mid)
                if (m is not None and int(m[6]) > 0 and
                        (int(m[1]) or mid in member_invited)):
                    valid_access = True
            urgent = c["due"] - (rnd + 1) <= 0
            if (not valid_access) or (urgent and len(access) < 2):
                best = None
                for mid, m in c["members"].items():
                    if mid < 6 or mid in access:
                        continue
                    if int(m[6]) <= 0:
                        continue
                    if (not int(m[1]) and
                            not (mid in member_invited and c["due"] - rnd <= 1)):
                        continue
                    score = (2.0 * int(m[1]) + 2.0 * int(m[2]) + 2.0 * int(m[3]) +
                             2.0 * (1.0 if mid in member_invited else 0.0) +
                             1.5 * math.log1p(max(0, int(m[4]))) +
                             1.0 * math.log1p(c["hist"].get(mid, 0)) -
                             4.0 * _refusal_count(p, mid))
                    if mid == c["reviewer"]:
                        score += 4.0
                    if best is None or score > best[0]:
                        best = (score, mid, int(m[7]))
                if best is not None:
                    candidates.append((pri, pid, "review", best[1], best[2]))
    candidates.sort(key=lambda z: (-z[0], z[1], z[2]))
    rows = []
    flags = {}
    used = {}
    cost = 0
    seen = set()
    for pri, pid, kind, mid, inst in candidates:
        if cost + 500 > budget:
            continue
        key = (pid, kind)
        if key in seen:
            continue
        if kind == "review":
            m = ctxs[pid]["members"].get(mid)
            if m is None or int(m[6]) <= 0:
                continue
            quota = int(m[6])
            if used.get(inst, 0) >= quota:
                continue
            used[inst] = used.get(inst, 0) + 1
        rows.append([int(pid), kind, int(mid)])
        seen.add(key)
        f = flags.setdefault(pid, [0, 0])
        if kind == "handoff":
            f[0] = 1
        else:
            f[1] = 1
        cost += 500
    return rows, flags, cost



def _audiences(c):
    staff = c["unjoined_staff"]
    guest = c["unjoined_guest"]
    if staff and guest:
        return ("staff", "guest", "all")
    if staff:
        return ("staff",)
    if guest:
        return ("guest",)
    return ("staff",)


def _targets(c, audience):
    out = []
    for mid, m in c["members"].items():
        if int(m[1]):
            continue
        if audience == "staff" and mid > 5:
            continue
        if audience == "guest" and mid < 6:
            continue
        out.append(m)
    return out


def _heur_contract(c, wh, wr):
    z = -2.3
    z += 0.55 * math.log1p(c["active_staff"])
    z += 0.35 * math.log1p(c["joint"])
    z += 0.25 * min(c["streak"], 4)
    z += 0.6 * c["edited"] + 0.8 * c["complete"]
    z += 0.25 * (1.0 if wh else 0.0) + 0.25 * (1.0 if wr else 0.0)
    z += 0.15 * math.log1p(c["active_guest"])
    z -= 0.3 * c["competitor"]
    z -= 0.12 * c["unjoined_staff"]
    if c["due_slack"] <= 0:
        z += 0.5
    return _sigmoid(z)


def _prob(model, x):
    return _sigmoid(_dot(x, model))


def _prepare_eval(c, models):
    """Cache all member-level probabilities needed by the action grid."""
    data = {"base": {}, "new": {}}
    for workshop in (False, True):
        a_staff = 0.0
        a_guest = 0.0
        j_total = 0.0
        tr = {"reward": 0, "trigger": "join", "workshop": workshop,
              "invited": False}
        for mid, m in c["members"].items():
            if not int(m[1]):
                continue
            xa = _activity_x(c, m, tr, False)
            pa = _prob(models["active"], xa)
            pj = _prob(models["joint"], xa)
            if mid <= 5:
                a_staff += pa
            else:
                a_guest += pa
            j_total += pj
        data["base"][workshop] = (a_staff, a_guest, j_total)
    for mid, m in c["members"].items():
        if int(m[1]):
            continue
        for workshop in (False, True):
            for trigger in ("join", "joint"):
                for reward in ALL_REWARDS:
                    tr = {"reward": reward, "trigger": trigger,
                          "workshop": workshop, "invited": True}
                    pjoin = _prob(models["join"], _join_x(c, m, tr))
                    xa = _activity_x(c, m, tr, True)
                    pa = _prob(models["active"], xa)
                    pj = _prob(models["joint"], xa)
                    data["new"][(mid, workshop, trigger, reward)] = (pjoin, pa, pj)
    return data


def _eval_candidate(c, data, audience, trigger, reward, workshop, work, models):
    targets = _targets(c, audience) if audience is not None else []
    if workshop and (c["joined_staff"] < 2 or c["due_slack"] > 3):
        return (-10 ** 15, 0.0, 10 ** 15, targets,
                {"audience": audience or "staff", "trigger": trigger,
                 "reward": int(reward), "workshop": True, "invited": bool(targets)})
    wh, wr = work
    exp_join = 0.0
    exp_active_staff, exp_active_guest, exp_joint_total = data["base"][workshop]
    exp_joint_staff = 0.0
    joined_staff_gain = 0.0
    reward_qual = 0.0
    for m in targets:
        mid = int(m[0])
        pjoin, pa, pj = data["new"][(mid, workshop, trigger, reward)]
        exp_join += pjoin
        if mid <= 5:
            exp_active_staff += pjoin * pa
            exp_joint_staff += pjoin * pj
            joined_staff_gain += pjoin
        else:
            exp_active_guest += pjoin * pa
        exp_joint_total += pjoin * pj
        reward_qual += pjoin * (pj if trigger == "joint" else 1.0)
    c2 = dict(c)
    c2["joined_staff"] = c["joined_staff"] + joined_staff_gain
    c2["active_staff"] = exp_active_staff
    c2["joint"] = exp_joint_total
    c2["active_guest"] = exp_active_guest
    c2["streak"] = c["streak"] + 1 if exp_joint_total >= 2.0 else 0
    c2["unjoined_staff"] = max(0.0, c["unjoined_staff"] - joined_staff_gain)
    c2["due_slack"] = c["due_slack"] - 1
    p_model = _prob(models["contract"], _contract_x(c2, wh, wr))
    p_heur = _heur_contract(c2, wh, wr)
    p_contract = 0.5 * p_model + 0.5 * p_heur
    seat = _dot(_seat_x(c2), models["seat"])
    seat = min(float(max(1, len(c["staff"]))), max(0.0, seat))
    revenue = p_contract * seat * 5900.0
    n = len(targets)
    expected_cost = 35.0 * n + (1200.0 if workshop else 0.0)
    expected_cost += 100.0 * float(reward) * reward_qual
    if workshop:
        expected_cost += 700.0
    worst_cost = 35 * n + (1200 if workshop else 0) + 100 * int(reward) * n
    option = 350.0 * exp_join + 120.0 * exp_joint_total
    for m in targets:
        mid = int(m[0])
        pjoin = data["new"][(mid, workshop, trigger, reward)][0]
        if mid == c["editor"] and c["due_slack"] >= 1:
            option += 2600.0 * pjoin
        if mid == c["reviewer"] and c["needs_review"] and c["due_slack"] >= 2:
            option += 2200.0 * pjoin
    value = revenue + option - expected_cost
    tr = {"audience": audience or "staff", "trigger": trigger,
          "reward": int(reward), "workshop": bool(workshop),
          "invited": bool(n)}
    return value, expected_cost, worst_cost, targets, tr



def _explore_choice(c, pid, rnd, arm):
    audience, trigger, reward, workshop = arm
    # Exploration must stay inside the cached, conservative reward grid.
    reward = min(int(reward), max(REWARDS))
    if audience == "all" and not c["unjoined_guest"]:
        audience = "staff"
    if audience == "staff" and not c["unjoined_staff"]:
        audience = "guest" if c["unjoined_guest"] else "staff"
    if audience == "guest" and not c["unjoined_guest"]:
        audience = "staff"
    return audience, trigger, reward, workshop


def _choose_invites(pmap, tmap, ctxs, rnd, models, work_flags, st):
    choices = {}
    data_cache = {}
    for pid, p in pmap.items():
        c = ctxs[pid]
        team = tmap.get(pid, [])
        if (_is_signed(p, team) or _is_lost(p) or _is_complete(p) or
                c["due"] < rnd):
            continue
        work = work_flags.get(pid, (0, 0))
        data = _prepare_eval(c, models)
        data_cache[pid] = data
        none_value, _, _, _, _ = _eval_candidate(
            c, data, None, "join", 0, False, work, models)
        dry = int(st.get("stats", {}).get(pid, [0, 0, 0, 0])[3])
        dry_penalty = 250.0 * max(0, dry - 1)
        best = None
        for audience in _audiences(c):
            n = len(_targets(c, audience))
            for workshop in (False, True):
                if n == 0 and not workshop:
                    continue
                for trigger in ("join", "joint"):
                    for reward in REWARDS:
                        value, cost, worst, targets, tr = _eval_candidate(
                            c, data, audience, trigger, reward, workshop, work, models)
                        value -= dry_penalty
                        if best is None or value > best[0]:
                            best = (value, cost, worst, tr, targets)
        if best is not None and best[0] > none_value + 1.0:
            choices[pid] = {"value": best[0], "cost": best[1], "worst": best[2],
                            "tr": best[3], "targets": [int(m[0]) for m in best[4]],
                            "forced": False}
    # Stratified exploration: broad in round one, then a small persistent sample.
    frac = (1.0, 0.30, 0.14, 0.08, 0.05, 0.03, 0.02, 0.0)
    f = frac[min(max(rnd - 1, 0), 7)]
    order = sorted(pmap.keys(), key=lambda q: (ctxs[q]["due"], _kind_bucket(ctxs[q]["kind"]),
                                                 ctxs[q]["contact"], q))
    for pos, pid in enumerate(order):
        c = ctxs[pid]
        p = pmap[pid]
        team = tmap.get(pid, [])
        if _is_signed(p, team) or _is_lost(p) or _is_complete(p):
            continue
        dry = int(st.get("stats", {}).get(pid, [0, 0, 0, 0])[3])
        explore = (dry < 2 and
                   ((rnd == 1 and _u01(pid, rnd, 5) < 0.12) or
                    (rnd > 1 and _u01(pid, rnd, 7) < f * 0.5 and
                     c["due_slack"] > 0)))
        if not explore:
            continue
        if rnd == 1:
            arm = EXPLORE_ARMS[pos % len(EXPLORE_ARMS)]
        else:
            arm = EXPLORE_ARMS[int(_u01(pid, rnd, 11) * len(EXPLORE_ARMS)) % len(EXPLORE_ARMS)]
        audience, trigger, reward, workshop = _explore_choice(c, pid, rnd, arm)
        if workshop and (c["joined_staff"] < 2 or c["due_slack"] > 3):
            continue
        if not _targets(c, audience) and not workshop:
            continue
        data = data_cache.get(pid)
        if data is None:
            data = _prepare_eval(c, models)
        value, cost, worst, targets, tr = _eval_candidate(
            c, data, audience, trigger, reward, workshop,
            work_flags.get(pid, (0, 0)), models)
        if value + 2500.0 >= 0.0 or rnd == 1:
            choices[pid] = {"value": value + 2500.0, "cost": cost,
                            "worst": worst, "tr": tr,
                            "targets": [int(m[0]) for m in targets], "forced": True}
    return choices



def _snapshot(obs, pmap, tmap, selected, work_flags, rnd):
    projects = {}
    for pid, p in pmap.items():
        tr = selected.get(pid, {}).get("tr") if pid in selected else None
        if tr is None:
            tr = _default_treatment()
        targets = _targets(_ctx(p, tmap.get(pid, []), rnd, bool(obs.get("competitor_offer", False))),
                           tr.get("audience", "staff")) if tr.get("invited") else []
        projects[pid] = {
            "p": copy.deepcopy(p),
            "team": copy.deepcopy(tmap.get(pid, [])),
            "treatment": dict(tr),
            "targets": [int(m[0]) for m in targets],
            "work": tuple(work_flags.get(pid, (0, 0))),
        }
    return {"round": rnd, "competitor": bool(obs.get("competitor_offer", False)),
            "projects": projects}


def _batch_worst(batch, pmap):
    total = 0
    reward = int(batch.get("reward_yuan", 0))
    audience = batch.get("audience", "staff")
    for pid in batch.get("teams", []):
        p = pmap.get(int(pid))
        if p is None:
            continue
        n = 0
        for m in p.get("members", []) or []:
            try:
                mid, joined = int(m[0]), int(m[1])
            except Exception:
                continue
            if joined:
                continue
            if audience == "all" or (audience == "staff" and mid <= 5) or (audience == "guest" and mid >= 6):
                n += 1
        total += 35 * n + 100 * reward * n
    if batch.get("workshop", False):
        total += 1200 * len(batch.get("teams", []))
    return total


def _cash_clamp(action, pmap, cash):
    """Guarantee the contractual worst-case commitment never exceeds cash."""
    work = list(action.get("work", []))
    batches = [dict(b, teams=list(b.get("teams", []))) for b in action.get("batches", [])]
    total = sum(_batch_worst(b, pmap) for b in batches) + 500 * len(work)
    while total > cash and work:
        total -= 500
        work.pop()
    while total > cash and batches:
        # Prefer removing the batch with the largest commitment.
        i = max(range(len(batches)), key=lambda j: _batch_worst(batches[j], pmap))
        total -= _batch_worst(batches[i], pmap)
        batches.pop(i)
    out = {}
    if batches:
        out["batches"] = batches
    if work:
        out["work"] = work
    return out


def _decide_impl(observation):
    obs = observation or {}
    rnd = int(obs.get("round", 1) or 1)
    competitor = bool(obs.get("competitor_offer", False))
    pmap = {}
    for p in obs.get("projects", []) or []:
        try:
            pmap[int(p["id"])] = p
        except Exception:
            continue
    tmap = {}
    for t in obs.get("teams", []) or []:
        try:
            tmap[int(t[0])] = t
        except Exception:
            continue
    key = _market_key(obs)
    st = _STATE.setdefault(key, {
        "join_records": [], "active_records": [], "joint_records": [],
        "contract_records": [], "seat_records": [], "counts": {}, "prev": None,
        "stats": {},
        "models": {
            "join": list(JOIN_PRIOR), "active": list(ACTIVE_PRIOR),
            "joint": list(JOINT_PRIOR), "contract": list(CONTRACT_PRIOR),
            "seat": list(SEAT_PRIOR),
        },
    })
    if st.get("prev") is not None and int(st["prev"].get("round", 0)) >= rnd:
        st.update({"join_records": [], "active_records": [], "joint_records": [],
                   "contract_records": [], "seat_records": [], "prev": None,
                   "stats": {}})
        st["models"] = {"join": list(JOIN_PRIOR), "active": list(ACTIVE_PRIOR),
                         "joint": list(JOINT_PRIOR), "contract": list(CONTRACT_PRIOR),
                         "seat": list(SEAT_PRIOR)}
    if st.get("prev") is not None:
        _learn(st, st["prev"], pmap, tmap, rnd, competitor)
    st["models"]["join"] = _fit_logistic(st["join_records"], JOIN_PRIOR, JOIN_REG,
                                        initial=st["models"]["join"])
    st["models"]["active"] = _fit_logistic(st["active_records"], ACTIVE_PRIOR, ACTIVE_REG,
                                          initial=st["models"]["active"])
    st["models"]["joint"] = _fit_logistic(st["joint_records"], JOINT_PRIOR, JOINT_REG,
                                         initial=st["models"]["joint"])
    st["models"]["contract"] = _fit_logistic(st["contract_records"], CONTRACT_PRIOR,
                                               CONTRACT_REG, initial=st["models"]["contract"])
    st["models"]["seat"] = _fit_ridge(st["seat_records"], SEAT_PRIOR, SEAT_REG)
    ctxs = {pid: _ctx(p, tmap.get(pid, []), rnd, competitor) for pid, p in pmap.items()}
    cash = int(obs.get("cash_fen", 0) or 0)
    reserve = 0 if rnd >= 8 else min(cash // 20, 300000)
    budget = max(0, cash - reserve)
    invited = {pid: set(old.get("targets", [])) for pid, old in
               (st.get("prev") or {}).get("projects", {}).items()}
    pre_rows, pre_flags, pre_cost = _build_work(
        pmap, tmap, ctxs, rnd, budget, invited)
    remaining = max(0, budget - pre_cost)
    choices = _choose_invites(pmap, tmap, ctxs, rnd, st["models"], pre_flags, st)
    selected = {}
    # Forced exploration first, then highest estimated net value.
    ordered = sorted(choices.items(), key=lambda kv: (-kv[1]["value"], kv[0]))
    for pid, ch in ordered:
        cost = int(ch["worst"])
        if cost > remaining:
            continue
        selected[pid] = ch
        remaining -= cost
    current_targets = {pid: set(ch.get("targets", []))
                       for pid, ch in selected.items()}
    all_invited = {pid: set(invited.get(pid, set())) |
                         set(current_targets.get(pid, set()))
                   for pid in pmap}
    invite_worst = sum(int(ch["worst"]) for ch in selected.values())
    work_budget = max(0, budget - invite_worst)
    work_rows, work_flags, work_cost = _build_work(
        pmap, tmap, ctxs, rnd, work_budget, all_invited)
    filtered_work = []
    for row in work_rows:
        pid, kind, mid = row
        m = ctxs[pid]["members"].get(mid)
        current = selected.get(pid, {}).get("targets", [])
        if (m is not None and not int(m[1]) and mid not in current and
                mid not in invited.get(pid, set())):
            continue
        if m is None:
            continue
        if kind == "handoff" and not (1 <= mid <= 5):
            continue
        if kind == "review" and not (6 <= mid <= 8 and int(m[7]) > 0):
            continue
        filtered_work.append(row)
    work_rows = filtered_work
    work_flags = {}
    for pid, kind, mid in work_rows:
        f = work_flags.setdefault(pid, [0, 0])
        f[0 if kind == "handoff" else 1] = 1
    groups = {}
    for pid, ch in selected.items():
        tr = ch["tr"]
        k = (tr["audience"], tr["trigger"], int(tr["reward"]), bool(tr["workshop"]))
        groups.setdefault(k, []).append(int(pid))
    batches = []
    for k in sorted(groups):
        audience, trigger, reward, workshop = k
        batches.append({"teams": sorted(groups[k]), "audience": audience,
                        "trigger": trigger, "reward_yuan": int(reward),
                        "workshop": bool(workshop)})
    action = {}
    if batches:
        action["batches"] = batches
    if work_rows:
        action["work"] = work_rows
    action = _cash_clamp(action, pmap, cash)
    # Learn only from what was really submitted after the defensive cash clamp.
    actual_selected = {}
    for batch in action.get("batches", []):
        for pid in batch.get("teams", []):
            if int(pid) in selected:
                actual_selected[int(pid)] = selected[int(pid)]
    actual_work = {}
    for pid, kind, mid in action.get("work", []):
        flags = actual_work.setdefault(int(pid), [0, 0])
        flags[0 if kind == "handoff" else 1] = 1
    st["prev"] = _snapshot(obs, pmap, tmap, actual_selected, actual_work, rnd)
    return action


def decide(observation):
    """Return one valid weekly action; never propagate an internal failure."""
    try:
        action = _decide_impl(observation)
        return action if isinstance(action, dict) else {}
    except Exception:
        return {}
