# Adaptive team-growth policy for the eight-week collaboration market.
# Standard library only.  The public observation is deliberately treated as
# untrusted data: all IDs are checked against the actual project record.

import math
import random

CASH_RESERVE_FEN = 1_000_000       # keep 10,000 yuan for later opportunities
WEEK_CAP_FEN = 6_000_000           # maximum *maximum commitment* per round
REWARD_CHOICES = (0, 3, 8, 15, 25, 40)


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _has(text, words):
    text = str(text)
    return any(w in text for w in words)


class Brain:
    def __init__(self):
        self.reset()

    def reset(self):
        self.round = 0
        self.prev = None
        self.last_round = 0
        self.last_action = None
        self.join_stats = {}
        self.arm_stats = {}
        self.exposure = {}
        self.last_handoff = {}
        self.last_review = {}
        self.last_reward = {}
        self.last_new_joins = {}
        self.handoff_target = {}
        self.review_target = {}
        self.sent_work = set()
        self.refused = {}
        self.initial_arm = {}
        self.base_ledger = {}
        self.team_response = {}
        self.sign_bias = 0.0
        self.pred_q = {}
        self.calibrated = set()
        self.ws_r1 = {False: [0, 0, 0], True: [0, 0, 0]}
        self.rng = random.Random(20260509)

    # ---------- observation helpers ----------

    @staticmethod
    def members(p):
        out = {}
        for row in p.get("members", []):
            if isinstance(row, list) and len(row) >= 8:
                out[int(row[0])] = row
        return out

    @staticmethod
    def team_row(obs, tid):
        # The contract says rows are ordered by ID, but do not rely on that.
        for t in obs.get("teams", []):
            if int(t[0]) == tid:
                return t
        return None

    @staticmethod
    def is_lost(p):
        if _has(p.get("stage", ""), ("沿用原工具", "原工具", "不购买", "流失")):
            return True
        for e in p.get("events", []):
            if len(e) >= 3 and _has(e[2], ("沿用原工具", "原工具", "不购买", "确认流失")):
                return True
        return False

    @staticmethod
    def is_signed(p, t):
        if int(t[9] or 0) == 1 or int(p.get("seats", 0) or 0) > 0:
            return True
        led = p.get("ledger") or [0, 0, 0]
        return int(led[0] or 0) > 0

    def project_spend(self, p):
        led = p.get("ledger") or [0, 0, 0]
        tid = int(p["id"])
        bs, br = self.base_ledger.get(tid, (0, 0))
        try:
            return max(0, int(led[1] or 0) - bs) + max(0, int(led[2] or 0) - br)
        except Exception:
            return 0

    def refusals(self, p):
        tid = int(p["id"])
        rs = self.refused.setdefault(tid, set())
        for e in p.get("events", []):
            if len(e) < 3:
                continue
            mid = int(e[1])
            text = str(e[2])
            if _has(text, ("改派", "拒绝", "拒单", "无法承接", "不愿承接")):
                rs.add(mid)
        return rs

    @staticmethod
    def history_bonus(p, mid):
        """Count visibly successful prior actions by this contact."""
        score = 0.0
        for h in p.get("history", []):
            if len(h) < 4 or int(h[1]) != mid:
                continue
            op = str(h[2])
            if _has(op, ("完成", "交付", "修订", "评审通过", "接受", "办结")):
                score += 0.7
            if _has(op, ("改派", "拒绝", "退回", "延期")):
                score -= 0.8
        for e in p.get("events", []):
            if len(e) >= 3 and int(e[1]) == mid:
                op = str(e[2])
                if _has(op, ("完成", "交付", "通过", "办结", "已修订")):
                    score += 0.5
                if _has(op, ("改派", "拒绝", "退回")):
                    score -= 0.4
        return score

    # ---------- learning ----------

    def learn_from_previous(self, obs):
        prev = self.prev
        if not prev or int(obs.get("round", 1)) != prev["round"] + 1:
            return
        projects = {int(p["id"]): p for p in obs.get("projects", [])}
        teams = {int(t[0]): t for t in obs.get("teams", [])}
        for tid, info in prev["invites"].items():
            p = projects.get(tid)
            if p is None:
                continue
            mm = self.members(p)
            for role, ids in (("staff", info.get("staff", [])),
                              ("guest", info.get("guest", []))):
                joined = 0
                for mid in ids:
                    row = mm.get(mid)
                    if row is not None and int(row[1]) == 1:
                        joined += 1
                        ex = self.exposure.setdefault(tid, {}).setdefault(str(mid), 0)
                        # Exposure was incremented when the invitation was sent.
                key = (role, int(info["reward"]), str(info["trigger"]))
                s = self.join_stats.setdefault(key, [0, 0])
                s[0] += len(ids)
                s[1] += joined
                # Pool across triggers for the reward curve as well.
                pk = (role, int(info["reward"]), "*")
                ps = self.join_stats.setdefault(pk, [0, 0])
                ps[0] += len(ids)
                ps[1] += joined
            t = teams.get(tid)
            if t is not None and prev.get("round") == 1:
                z0 = self.ws_r1.setdefault(bool(info["workshop"]), [0, 0, 0])
                z0[0] += 1
                z0[1] += int(t[7] or 0)
                z0[2] += 1 if int(t[8] or 0) >= 2 else 0
            if t is not None:
                key2 = (int(info["reward"]), str(info["trigger"]),
                        bool(info["workshop"]))
                a = self.arm_stats.setdefault(key2, [0, 0, 0, 0, 0])
                a[0] += 1
                a[1] += int(t[7] or 0)
                a[2] += 1 if int(t[8] or 0) >= 2 else 0
                a[3] += 1 if int(t[9] or 0) == 1 else 0
                a[4] += 1 if self.is_lost(p) else 0

    def p_join(self, role, reward, trigger, avg_exposure):
        # Weak behavioural prior; observed first-round outcomes quickly dominate.
        prior = 0.075 + 0.34 * (1.0 - math.exp(-float(reward) / 18.0))
        if trigger == "joint":
            prior *= 0.91
        key = (role, int(reward), str(trigger))
        n, k = self.join_stats.get(key, (0, 0))
        if n < 30:
            n2, k2 = self.join_stats.get((role, int(reward), "*"), (0, 0))
            if n2 > n:
                n, k = n2, k2
        strength = 24.0
        p = (k + strength * prior) / (n + strength)
        # Remaining non-responders are a selected, harder-to-convince pool.
        factor = 1.0 / (1.0 + 0.16 * min(4.0, max(0.0, avg_exposure)))
        return _clamp(p * factor, 0.005, 0.95)

    def workshop_lift(self):
        a = self.ws_r1.get(True, [0, 0, 0])
        b = self.ws_r1.get(False, [0, 0, 0])
        if a[0] >= 60 and b[0] >= 60:
            return 0.35 * (a[1] / a[0] - b[1] / b[0]) + 0.65 * (a[2] / a[0] - b[2] / b[0])
        # Later observational cells are only a secondary signal.
        yes = [v for (r, tr, w), v in self.arm_stats.items() if w]
        no = [v for (r, tr, w), v in self.arm_stats.items() if not w]
        if not yes or not no:
            return 0.25
        ny = sum(v[0] for v in yes)
        nn = sum(v[0] for v in no)
        if ny < 20 or nn < 20:
            return 0.25
        jy = sum(v[1] for v in yes) / max(1, ny)
        jn = sum(v[1] for v in no) / max(1, nn)
        return _clamp(jy - jn, -1.0, 3.0)

    # ---------- team valuation ----------

    @staticmethod
    def counts(p, t):
        mm = Brain.members(p)
        staff = [m for mid, m in mm.items() if 0 <= mid <= 5]
        guests = [m for mid, m in mm.items() if 6 <= mid <= 8]
        joined_staff = sum(1 for m in staff if int(m[1]) == 1)
        joined_guests = sum(1 for m in guests if int(m[1]) == 1)
        unjoined_staff = [int(m[0]) for m in staff if 1 <= int(m[0]) <= 5 and not int(m[1])]
        unjoined_guests = [int(m[0]) for m in guests if 6 <= int(m[0]) <= 8 and not int(m[1])]
        return staff, guests, joined_staff, joined_guests, unjoined_staff, unjoined_guests

    def sign_probability(self, p, t, r, competitor):
        joined_staff = sum(1 for m in p.get("members", [])
                           if 0 <= int(m[0]) <= 5 and int(m[1]) == 1)
        joint = int(t[7] or 0)
        streak = int(t[8] or 0)
        q = 0.10
        q += 0.035 * min(4, joined_staff)
        q += 0.055 * min(3, joint)
        if streak >= 1:
            q += 0.08
        if streak >= 2:
            q += 0.14
        if streak >= 4:
            q += 0.06
        if p.get("edited"):
            q += 0.07
        if p.get("complete") or str(p.get("stage", "")) == "已交付":
            q += 0.22
        due = int(t[2] or p.get("due", 9))
        if due <= r + 1:
            q += 0.035
        if due < r:
            q -= 0.04
        if competitor:
            q -= 0.025
        tid0 = int(p["id"])
        resp = self.team_response.get(tid0)
        if resp is not None:
            seen0, joined0 = resp
            if seen0 >= 3:
                rate0 = joined0 / seen0
                q += _clamp((rate0 - 0.25) * 0.16, -0.035, 0.060)
        q += self.sign_bias
        spend_yuan = self.project_spend(p) / 100.0
        nstaff = max(2, sum(1 for m in p.get("members", []) if 0 <= int(m[0]) <= 5))
        if spend_yuan > 2.0 * 59.0 * nstaff:
            q -= 0.05
        return _clamp(q, 0.025, 0.88)

    # ---------- file work ----------

    @staticmethod
    def pending_or_recent(state_map, tid, r, cooldown=2):
        last = state_map.get(tid, -99)
        return r - last < cooldown

    def choose_handoff(self, p, r):
        tid = int(p["id"])
        if p.get("complete") or str(p.get("stage", "")) == "已交付":
            return None
        stage = str(p.get("stage", ""))
        if stage in ("待评审", "退回在途"):
            return None
        if p.get("edited") and stage != "待重新接手":
            return None
        if stage not in ("待接手", "待重新接手"):
            return None
        due = int(p.get("due", 9))
        # At the opening handover the named initial editor already holds the
        # pending item.  Model that as a free week-0 assignment rather than
        # buying a duplicate notification to the same person.
        if r == 1 and tid not in self.handoff_target and p.get("editor") is not None:
            self.last_handoff[tid] = 1
            self.handoff_target[tid] = int(p["editor"])
            self.sent_work.add(("handoff", tid, int(p["editor"]), int(p.get("version", 1))))
        last = self.last_handoff.get(tid, -99)
        age = r - last
        previous = self.handoff_target.get(tid)
        initial_pending = (r == 1 and previous == p.get("editor") and last == 1)
        if initial_pending:
            old = self.members(p).get(previous)
            if old is not None and (int(old[5] or 0) > 0 or int(old[6] or 0) > 0):
                if self.history_bonus(p, previous) > -2.0:
                    return None
        if age < 2 and not initial_pending:
            rs = self.refusals(p)
            if previous is None or previous not in rs:
                old = self.members(p).get(previous)
                # An unjoined recipient cannot have processed the delivered
                # item, so do not wait through another cooldown week.
                if (stage == "待重新接手" or
                        (old is not None and (int(old[1] or 0) == 0 or
                         (int(old[5] or 0) == 0 and int(old[6] or 0) == 0)))):
                    pass
                else:
                    urgent = due <= r + 1
                    if not urgent:
                        return None
                    if old is not None and int(old[5] or 0) > 0:
                        return None
        mm = self.members(p)
        rs = self.refusals(p)
        editor = p.get("editor")
        self.sent_work.add(("handoff", tid, int(previous), int(p.get("version", 1)))) if previous is not None else None
        best, best_score = None, -1e99
        for mid in range(1, 6):
            m = mm.get(mid)
            if m is None:
                continue
            score = 0.0
            score += 5.0 * math.log1p(max(0, int(m[4])))
            score += 5.5 if int(m[1]) == 1 else 0.0
            score += 7.0 if int(m[6]) > 0 else -5.0
            score += 0.8 if int(m[5]) > 0 else 0.0
            score += self.history_bonus(p, mid)
            if editor is not None and mid == int(editor):
                score += 1.2
            if ("handoff", tid, mid, int(p.get("version", 1))) in self.sent_work:
                continue
            if mid in rs:
                score -= 18.0
            if previous is not None and mid == previous and age <= 3:
                # Same version + matter + recipient is delivered only once.
                # Prefer a fresh assignee unless the old one explicitly asked
                # for reassignment (in which case the refusal penalty dominates).
                score -= 10.0
            if int(m[5]) == 0 and int(m[6]) == 0:
                score -= 2.0
            if score > best_score:
                best, best_score = mid, score
        return best
    def review_needed_now(self, p, t, r):
        if p.get("complete") or str(p.get("stage", "")) == "已交付":
            return False
        if p.get("reviewer") is None:
            return False
        stage = str(p.get("stage", ""))
        if stage == "退回在途":
            return False
        access = [int(x) for x in p.get("review_access", [])]
        mm = self.members(p)
        rs = self.refusals(p)
        viable_access = [mid for mid in access if mid in mm and mid not in rs]
        # Persistent authorization normally covers every later version.
        if viable_access:
            due = int(t[2] or p.get("due", 9))
            age = r - self.last_review.get(int(p["id"]), -99)
            joined = [mid for mid in viable_access if int(mm[mid][1]) == 1]
            # Rescue a stalled review by authorizing a second institution or
            # reviewer, but do not duplicate an already working channel.
            if age >= 2 and stage == "待评审" and due <= r + 4:
                return True
            if not joined and age >= 1:
                # A second external contact provides redundancy across the
                # shared agency schedule and costs only five yuan.
                return True
            if stage == "待评审":
                available = any(int(mm[mid][5] or 0) > 0 or int(mm[mid][6] or 0) > 0
                                for mid in viable_access)
                if not available:
                    return True
            return False
        # No useful authorization yet: secure it as early as possible.  The
        # five-yuan permission persists and pending versions are forwarded.
        return True
    def choose_reviewer(self, p, agency_used, agency_cap):
        tid = int(p["id"])
        mm = self.members(p)
        rs = self.refusals(p)
        access = {int(x) for x in p.get("review_access", [])}
        previous = self.review_target.get(tid)
        candidates = []
        for mid in range(6, 9):
            m = mm.get(mid)
            if m is None or mid in access:
                continue
            if ("review", tid, mid, int(p.get("version", 1))) in self.sent_work:
                continue
            agency = int(m[7] or 0)
            cap = max(0, agency_cap.get(agency, int(m[5] or 0)))
            used = agency_used.get(agency, 0)
            if agency > 0 and used >= cap:
                continue
            score = 0.0
            score += 4.5 * math.log1p(max(0, int(m[4])))
            score += 5.0 if int(m[1]) == 1 else 0.0
            score += 2.5 if int(m[5]) > 0 else 0.0
            score += 0.5 * min(5, int(m[5]))
            score += self.history_bonus(p, mid)
            if p.get("reviewer") is not None and mid == int(p["reviewer"]):
                score += 1.5
            if mid in rs:
                score -= 18.0
            if previous == mid:
                score -= 1.0
            if agency > 0:
                score -= 1.2 * used / max(1, cap)
            candidates.append((score, mid, agency))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        score, mid, agency = candidates[0]
        return mid, agency
    # ---------- main decision ----------

    def decide(self, obs):
        r = int(obs.get("round", 1))
        if r == 1 and self.round != 0:
            self.reset()
        elif r < self.round:
            self.reset()
        if self.last_action is not None and self.last_round == r:
            return self.last_action
        if r > 1:
            self.learn_from_previous(obs)
        self.round = r
        self.last_round = r

        projects = sorted(obs.get("projects", []), key=lambda p: int(p["id"]))
        for bp in projects:
            bl = bp.get("ledger") or [0, 0, 0]
            self.base_ledger.setdefault(int(bp["id"]), (int(bl[1] or 0), int(bl[2] or 0)))
        teams = {int(t[0]): t for t in obs.get("teams", [])}
        if r > 1 and self.pred_q:
            outcomes = []
            for bp in projects:
                tid = int(bp["id"])
                if tid not in self.pred_q or tid in self.calibrated:
                    continue
                bt = teams.get(tid)
                if bt is None:
                    continue
                signed = self.is_signed(bp, bt)
                lost = self.is_lost(bp)
                if signed or lost or int(bt[2] or 9) < r:
                    outcomes.append((self.pred_q[tid], 1.0 if signed and not lost else 0.0))
                    self.calibrated.add(tid)
            if len(outcomes) >= 8:
                err = sum(y - q0 for q0, y in outcomes) / len(outcomes)
                self.sign_bias = _clamp(0.65 * self.sign_bias + 0.35 * err, -0.20, 0.25)
        self.pred_q = {}
        self.calibrated = set()
        self.ws_r1 = {False: [0, 0, 0], True: [0, 0, 0]}
        competitor = bool(obs.get("competitor_offer", False))
        cash = max(0, int(obs.get("cash_fen", 0)))
        reserve = min(CASH_RESERVE_FEN, cash // 5)
        limit = min(WEEK_CAP_FEN, max(0, cash - reserve))
        if r >= 8:
            limit = cash
        elif r == 7:
            limit = min(WEEK_CAP_FEN, max(0, cash - 200000))

        # Build the shared agency capacity table.  The same agency appears on
        # many project rows; use the smallest reported value as a safe estimate.
        agency_cap = {}
        for p in projects:
            for m in p.get("members", []):
                mid = int(m[0])
                if 6 <= mid <= 8 and int(m[7] or 0) > 0:
                    a = int(m[7])
                    v = max(0, int(m[5] or 0))
                    if a not in agency_cap:
                        agency_cap[a] = v
                    else:
                        agency_cap[a] = min(agency_cap[a], v)
        agency_used = {}
        work = []
        work_cost = 0
        reserved_work_msg = 0
        work_keys = set()
        skipped = set()

        # Essential file work gets first claim on the budget.  Review requests
        # are sorted by delivery urgency and engagement before shared slots are
        # allocated.
        handoffs = []
        reviews = []
        for p in projects:
            tid = int(p["id"])
            t = teams.get(tid)
            if t is None:
                continue
            if self.is_lost(p) or self.is_signed(p, t):
                skipped.add(tid)
                continue
            mid = self.choose_handoff(p, r)
            if mid is not None:
                due = int(t[2] or 9)
                urgency = 20.0 - 2.0 * (due - r)
                urgency += 2.0 * int(t[7] or 0) + 0.7 * int(t[8] or 0)
                handoffs.append((urgency, tid, mid))
            if self.review_needed_now(p, t, r):
                due = int(t[2] or 9)
                urgency = 30.0 - 2.5 * (due - r)
                urgency += 4.0 if p.get("edited") else 0.0
                urgency += 1.5 * int(t[7] or 0)
                reviews.append((urgency, tid))

        handoffs.sort(reverse=True)
        pmap_all = {int(p["id"]): p for p in projects}
        def assignee_msg_fee(tid, kind, mid):
            mrow = self.members(pmap_all[tid]).get(mid)
            if mrow is None or int(mrow[1]) == 1:
                return 0
            if kind == "handoff":
                n = sum(1 for x in pmap_all[tid].get("members", [])
                        if 1 <= int(x[0]) <= 5 and int(x[1]) == 0)
            else:
                n = sum(1 for x in pmap_all[tid].get("members", [])
                        if 6 <= int(x[0]) <= 8 and int(x[1]) == 0)
            return 35 * n

        for _, tid, mid in handoffs:
            key = (tid, "handoff")
            fee = assignee_msg_fee(tid, "handoff", mid)
            if key in work_keys or work_cost + 500 + reserved_work_msg + fee > limit:
                continue
            work.append([tid, "handoff", mid])
            work_keys.add(key)
            work_cost += 500
            reserved_work_msg += fee
            self.last_handoff[tid] = r
            self.handoff_target[tid] = mid
            self.sent_work.add(("handoff", tid, mid, int(pmap_all[tid].get("version", 1))))

        reviews.sort(reverse=True)
        for _, tid in reviews:
            if (tid, "review") in work_keys:
                continue
            p = next((x for x in projects if int(x["id"]) == tid), None)
            if p is None:
                continue
            if self.pending_or_recent(self.last_review, tid, r, 2):
                rs = self.refusals(p)
                prev = self.review_target.get(tid)
                if prev is None or prev not in rs:
                    continue
            choice = self.choose_reviewer(p, agency_used, agency_cap)
            if choice is None:
                continue
            mid, agency = choice
            fee = assignee_msg_fee(tid, "review", mid)
            if work_cost + 500 + reserved_work_msg + fee > limit:
                continue
            work.append([tid, "review", mid])
            work_keys.add((tid, "review"))
            work_cost += 500
            reserved_work_msg += fee
            agency_used[agency] = agency_used.get(agency, 0) + 1
            self.last_review[tid] = r
            self.review_target[tid] = mid
            self.sent_work.add(("review", tid, mid, int(pmap_all[tid].get("version", 1))))

        # An unjoined assignee must receive this week's invitation, otherwise
        # the paid handoff/review notification cannot be acted upon.
        need_staff, need_guest = set(), set()
        for tid, kind, mid in work:
            mrow = self.members(pmap_all[tid]).get(mid)
            if mrow is not None and int(mrow[1]) == 0:
                (need_staff if kind == "handoff" else need_guest).add(tid)
        # Existing notifications also need a joined recipient.  In particular,
        # the opening editor is assigned before week 1 without a new work row.
        for bp in projects:
            tid = int(bp["id"])
            if bp.get("complete") or str(bp.get("stage", "")) == "已交付":
                continue
            stage = str(bp.get("stage", ""))
            mm = self.members(bp)
            rs = self.refusals(bp)
            if stage in ("待接手", "待重新接手"):
                pending = self.handoff_target.get(tid, bp.get("editor"))
                if pending is not None and int(pending) not in rs:
                    mrow = mm.get(int(pending))
                    if mrow is not None and int(mrow[1]) == 0:
                        need_staff.add(tid)
            for mid0 in bp.get("review_access", []):
                mrow = mm.get(int(mid0))
                if mrow is not None and int(mrow[1]) == 0 and int(mid0) not in rs:
                    need_guest.add(tid)

        # Generate one possible invitation/workshop decision per project.
        candidates = []
        for p in projects:
            tid = int(p["id"])
            if tid in skipped:
                continue
            t = teams.get(tid)
            if t is None:
                continue
            staff, guests, js, jg, us, ug = self.counts(p, t)
            if not us and not ug:
                continue
            joined_staff = js
            joint = int(t[7] or 0)
            streak = int(t[8] or 0)
            due = int(t[2] or 9)
            edited = bool(p.get("edited"))
            complete = bool(p.get("complete"))
            q = self.sign_probability(p, t, r, competitor)
            nstaff = max(2, len(staff))
            team_revenue = 5900 * nstaff
            spend = self.project_spend(p)
            spend_ratio = spend / max(1.0, team_revenue)

            # First round is a stratified randomized willingness experiment.
            if r == 1:
                seed = (tid * 1103515245 + 12345) & 0xffffffff
                z = random.Random(seed)
                if tid in need_guest:
                    choices = (0, 0, 3, 3, 8, 8, 15)
                else:
                    choices = (0, 0, 3, 8, 15, 25)
                reward = choices[z.randrange(len(choices))]
                if due <= 4:
                    reward = max(reward, 8)
                trigger = "joint" if reward > 0 and z.random() < 0.5 else "join"
                workshop = z.random() < 0.5 or due <= 4
                if tid in need_staff and tid in need_guest and us and ug:
                    audience = "all"
                elif tid in need_staff and us:
                    audience = "staff"
                elif tid in need_guest and ug:
                    audience = "guest"
                elif tid in need_guest and ug:
                    audience = "guest"
                else:
                    audience = "staff" if us else "guest"
                priority = 100.0 + q
                self.initial_arm[tid] = (reward, trigger, workshop, audience)
            else:
                exp_s = 0.0
                exp_g = 0.0
                ex = self.exposure.setdefault(tid, {})
                if us:
                    exp_s = sum(ex.get(str(mid), 0) for mid in us) / len(us)
                if ug:
                    exp_g = sum(ex.get(str(mid), 0) for mid in ug) / len(ug)

                # Low-engagement teams get a limited number of broad invites;
                # engaged or progressing teams continue through their roster.
                staff_needed = bool(us)
                if joined_staff < 3:
                    staff_needed = True
                elif joint > 0 or streak > 0 or edited or complete or due <= r + 2:
                    staff_needed = True
                elif exp_s >= 2.2 or spend_ratio > 0.32:
                    staff_needed = False
                if due < r - 2 and joint == 0 and not edited:
                    staff_needed = False

                guest_needed = bool(ug)
                needs_reviewer = p.get("reviewer") is not None and not p.get("review_access")
                if needs_reviewer and (due <= r + 4 or r <= 3 or edited):
                    guest_needed = True
                elif jg > 0 or joint >= 2 or edited:
                    guest_needed = True
                elif exp_g >= 1.5:
                    guest_needed = False
                else:
                    # A zero/low-cost organic invitation can still be useful.
                    guest_needed = r <= 2 and q > 0.18

                if joined_staff <= 2:
                    v_staff = 5900.0 * (0.24 + 0.42 * q)
                else:
                    v_staff = 5900.0 * (0.12 + 0.30 * q)
                v_guest = 1700.0 * (0.12 + 0.25 * q)
                no_joined_reviewer = False
                if p.get("reviewer") is not None:
                    authorized = [int(x) for x in p.get("review_access", [])]
                    no_joined_reviewer = not any(
                        int(self.members(p).get(mid, [0, 0])[1]) == 1
                        for mid in authorized)
                if no_joined_reviewer and (p.get("edited") or due <= r + 3):
                    v_guest = max(v_guest, 12000.0 * (0.20 + 0.40 * q))
                if complete:
                    v_staff *= 1.15
                    v_guest *= 1.10

                use_joint = bool(r >= 3 and joint >= 1 and joined_staff >= 3 and (streak >= 1 or edited) and self.workshop_lift() >= 0.0)

                def best_reward(role, ids, exp, value, needed):
                    if not needed or not ids:
                        return None
                    best = None
                    for reward in REWARD_CHOICES:
                        if reward > 25 and q < 0.10 and joined_staff >= 4:
                            continue
                        offer_trigger = "joint" if use_joint and reward > 0 else "join"
                        pj = self.p_join(role, reward, offer_trigger, exp)
                        # Join rewards pay every expected join; joint rewards
                        # pay only the subset completing shared work.
                        qual_rate = 0.62 if offer_trigger == "joint" else 1.0
                        net = len(ids) * (pj * value - 100.0 * reward * pj * qual_rate - 35.0)
                        # Small exploration bonus for under-sampled cells.
                        n = self.join_stats.get((role, reward, "*"), (0, 0))[0]
                        if r == 2 and n < 80:
                            net += 20.0 * math.sqrt(max(0, 80 - n) / 80.0)
                        if best is None or net > best[0]:
                            best = (net, reward, pj)
                    if best is None:
                        return None
                    net, reward, pj = best
                    # Do not spend on clearly negative expected-value cold lists.
                    if net < -80.0 and exp > 0.5:
                        return None
                    if net < -600.0:
                        return None
                    # Escalate for a proven-engaged project whose remaining
                    # contacts have resisted earlier offers.
                    prev_r = int(self.last_reward.get(tid, 0))
                    if exp >= 1.2 and q >= 0.43 and prev_r > 0 and reward < prev_r:
                        reward = min(40, prev_r + (3 if self.last_new_joins.get(tid, 0) == 0 else 0))
                    return reward

                if tid in need_staff and us:
                    staff_needed = True
                if tid in need_guest and ug:
                    guest_needed = True
                rs = best_reward("staff", us, exp_s, v_staff, staff_needed)
                rg = best_reward("guest", ug, exp_g, v_guest, guest_needed)
                if tid in need_staff and us and rs is None:
                    rs = 0
                if tid in need_guest and ug and rg is None:
                    rg = 0
                if rs is None and rg is None:
                    continue
                if rs is not None and rg is not None:
                    if abs(rs - rg) <= 4:
                        audience = "all"
                        reward = max(rs, rg)
                    elif joined_staff < 3 or q > 0.42:
                        audience = "staff"
                        reward = rs
                    else:
                        audience = "guest"
                        reward = rg
                elif rs is not None:
                    audience = "staff"
                    reward = rs
                else:
                    audience = "guest"
                    reward = rg
                # Preserve the role needed by this week's file workflow.
                if tid in need_staff and us and audience == "guest":
                    audience = "staff"
                    reward = max(0, rs if rs is not None else reward)
                if tid in need_guest and ug and audience == "staff":
                    audience = "guest"
                    reward = max(0, rg if rg is not None else reward)
                if ((tid in need_staff and us) or (tid in need_guest and ug)) and audience != "all":
                    if tid in need_staff and tid in need_guest and us and ug:
                        audience = "all"
                        reward = max(reward, rs or 0, rg or 0)

                trigger = "joint" if use_joint and reward > 0 else "join"

                ws = False
                active_window = (due >= r - 1 or joint > 0 or edited or streak > 0)
                if (not complete and active_window and
                        (joined_staff + jg >= 2 or q >= 0.22 or
                         tid in need_staff or tid in need_guest)):
                    ws = True
                if complete and q >= 0.30 and streak < 3 and due >= r:
                    ws = True
                if self.workshop_lift() <= -0.50 and q < 0.20 and joint < 1:
                    ws = False

                urgency = 0.0
                urgency += 8.0 * q
                urgency += 3.0 * min(3, joined_staff)
                urgency += 2.0 * min(4, joint)
                urgency += 1.5 * min(4, streak)
                urgency += 3.0 if edited else 0.0
                urgency += 2.0 if complete else 0.0
                urgency += max(0.0, 4.0 - 0.7 * (due - r))
                urgency -= 2.0 * max(0, spend_ratio - 0.35)
                priority = urgency

            if r > 1:
                old_info = (self.prev or {}).get("invites", {}).get(tid)
                if old_info:
                    mm_now = self.members(p)
                    ids0 = old_info.get("staff", []) + old_info.get("guest", [])
                    joined0 = sum(1 for mid in ids0 if int(mm_now.get(mid, [0, 0])[1]) == 1)
                    old_resp = self.team_response.get(tid, (0, 0))
                    self.team_response[tid] = (old_resp[0] + len(ids0), old_resp[1] + joined0)
            self.pred_q[tid] = q

            # Per-team safety cap on cumulative acquisition spend.  Essential
            # file work was already scheduled separately.
            mandatory_team = tid in need_staff or tid in need_guest
            if r > 1 and not mandatory_team and spend_ratio > (0.85 if q > 0.45 else 0.48):
                continue
            recipients = (us if audience in ("staff", "all") else []) + \
                          (ug if audience in ("guest", "all") else [])
            if not recipients:
                continue
            candidates.append({
                "tid": tid, "audience": audience, "trigger": trigger,
                "reward": int(reward), "workshop": bool(workshop if r == 1 else ws),
                "us": us, "ug": ug, "recipients": recipients,
                "priority": priority, "q": q,
                "mandatory": tid in need_staff or tid in need_guest,
            })

        self.debug_need = (set(need_staff), set(need_guest))
        self.debug_candidates = {c["tid"]: dict(c) for c in candidates}
        candidates.sort(key=lambda x: (0 if x.get("mandatory") else 1,
                                       -x["priority"], x["tid"]))
        remaining = max(0, limit - work_cost)
        chosen = []
        for c in candidates:
            def cost(reward, ws):
                n = len(c["recipients"])
                return n * 35 + (1200 if ws else 0) + n * 100 * int(reward)
            reward = c["reward"]
            ws = c["workshop"]
            if cost(reward, ws) > remaining:
                # First drop the workshop, then reduce reward to zero.  Never
                # invalidate the round merely because a desired offer is big.
                if ws and cost(reward, False) <= remaining:
                    ws = False
                else:
                    if cost(0, ws) <= remaining:
                        reward = 0
                    elif cost(0, False) <= remaining:
                        reward, ws = 0, False
                    else:
                        continue
            actual_cost = cost(reward, ws)
            if actual_cost > remaining:
                continue
            remaining -= actual_cost
            c["reward"], c["workshop"] = reward, ws
            if reward == 0:
                c["trigger"] = "join"
            chosen.append(c)

        self.debug_chosen = {c["tid"]: dict(c) for c in chosen}
        self.debug_remaining = remaining

        # Record invitations for next week's member-level learning.
        invites = {}
        for c in chosen:
            tid = c["tid"]
            ex = self.exposure.setdefault(tid, {})
            for mid in c["recipients"]:
                key = str(mid)
                ex[key] = ex.get(key, 0) + 1
            invites[tid] = {
                "reward": c["reward"], "trigger": c["trigger"],
                "workshop": c["workshop"],
                "staff": [mid for mid in c["us"] if mid in c["recipients"]],
                "guest": [mid for mid in c["ug"] if mid in c["recipients"]],
            }
            self.last_reward[tid] = c["reward"]
            t = teams[tid]
            self.last_new_joins[tid] = int(t[6] or 0)

        groups = {}
        for c in chosen:
            key = (c["audience"], c["trigger"], c["reward"], c["workshop"])
            groups.setdefault(key, []).append(c["tid"])
        batches = []
        for (audience, trigger, reward, ws), ids in sorted(groups.items(), key=lambda kv: str(kv[0])):
            if not ids:
                continue
            b = {"teams": sorted(ids), "audience": audience,
                 "trigger": trigger, "reward_yuan": int(reward),
                 "workshop": bool(ws)}
            batches.append(b)

        action = {}
        if batches:
            action["batches"] = batches
        if work:
            action["work"] = work
        if not action:
            action = {"batches": [], "work": []}

        self.prev = {"round": r, "invites": invites}
        self.last_action = action
        return action


brain = Brain()


def decide(observation):
    """Entry point expected by the delivery harness."""
    try:
        return brain.decide(observation)
    except Exception:
        # A valid no-op is vastly better than an invalid/missing market.  Keep
        # the exception invisible to the harness and preserve prior state.
        return {"batches": [], "work": []}
