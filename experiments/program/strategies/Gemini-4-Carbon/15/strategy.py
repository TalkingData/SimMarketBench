import math
from collections import defaultdict


class MarketingStrategy:
    def __init__(self):
        self.prev_obs = None
        self.prev_team_batch = {}
        self.sent_handoffs = {}  # (pid, version, mid) -> round_sent
        self.sent_reviews = set()  # (pid, mid)
        self.no_join_streak = defaultdict(int)  # pid -> consecutive invited rounds with 0 joins
        self.initial_editor_has_file = None  # auto-detected at round 2
        self.handoff_event_names = set()

        # Online empirical response tracking: key = (trigger, reward_yuan, workshop, comp_offer)
        self.staff_stats = defaultdict(lambda: [0, 0, 0, 0])  # [exposed, joined, paid, joint_new]
        self.guest_stats = defaultdict(lambda: [0, 0])  # [exposed, joined]
        self.organic_staff = [0, 0]  # [exposed, joined]

        # Workshop causal uplift estimates (Bayesian Shrinkage)
        self.ws_joint_prior_n = 16.0
        self.ws_joint_uplift_sum = 16.0 * 0.18
        self.ws_joint_weight = 16.0

        self.ws_active_uplift_sum = 16.0 * 0.12
        self.ws_active_weight = 16.0

        # Seat active vs joined weight (0 = all joined internal, 1 = only active internal)
        self.seat_active_w_sum = 6.0 * 0.35
        self.seat_active_w_cnt = 6.0

        # Conversion tracking among settled projects
        self.settled_signed = 7.0
        self.settled_total = 10.0

    @staticmethod
    def _is_refusal(ev_name):
        s = str(ev_name)
        return ("改派" in s) or ("拒" in s)

    @staticmethod
    def _is_churned(events):
        for ev in events:
            if len(ev) >= 3 and "沿用原工具" in str(ev[2]):
                return True
        return False

    def _is_file_handoff_event(self, ev_name):
        s = str(ev_name)
        if s in self.handoff_event_names:
            return True
        if self._is_refusal(s) or ("沿用" in s) or ("退" in s) or ("审" in s):
            return False
        for bad in ("邀", "加入", "辅导", "签", "订单", "席位"):
            if bad in s:
                return False
        for good in ("接手", "转交", "转", "派", "发", "送", "交接", "待修"):
            if good in s:
                return True
        return False

    def _update_from_transition(self, obs):
        prev = self.prev_obs
        if prev is None:
            return

        r_prev = int(prev.get("round", 1))
        comp_prev = bool(prev.get("competitor_offer", False))
        prev_teams = {int(t[0]): t for t in prev.get("teams", [])}
        curr_teams = {int(t[0]): t for t in obs.get("teams", [])}
        prev_projs = {int(p["id"]): p for p in prev.get("projects", [])}
        curr_projs = {int(p["id"]): p for p in obs.get("projects", [])}

        # 1. Learn exact event strings produced by our handoffs & detect initial_editor_has_file in round 2
        if int(obs.get("round", 0)) == 2:
            for (pid, ver, mid), r_sent in self.sent_handoffs.items():
                if r_sent == 1 and pid in curr_projs:
                    cp = curr_projs[pid]
                    pp = prev_projs.get(pid)
                    prev_len = len(pp.get("events", [])) if pp else 0
                    for ev in cp.get("events", [])[prev_len:]:
                        if len(ev) >= 4 and int(ev[1]) == mid and int(ev[3]) == ver:
                            if not self._is_refusal(ev[2]) and "沿用" not in str(ev[2]):
                                # If project not yet edited, this event is delivery/receipt
                                if not cp.get("edited", False):
                                    self.handoff_event_names.add(str(ev[2]))

            # Check if un-arranged initial editors processed or refused files in week 1
            elig_cnt = 0
            acted_cnt = 0
            for pid, cp in curr_projs.items():
                pp = prev_projs.get(pid)
                if not pp:
                    continue
                ed = int(pp.get("editor", -1))
                if (pid, 1, ed) in self.sent_handoffs:
                    continue
                pm_map = {int(m[0]): m for m in pp.get("members", [])}
                cm_map = {int(m[0]): m for m in cp.get("members", [])}
                if ed in pm_map and ed in cm_map:
                    # Joined in week 1 and had week 1 schedule
                    if int(pm_map[ed][1]) == 0 and int(cm_map[ed][1]) == 1 and int(pm_map[ed][5]) >= 1 and int(pm_map[ed][4]) >= 1:
                        # Exclude if client explicitly logged a week-1 transfer from lead
                        elig_cnt += 1
                        if cp.get("edited", False) or cp.get("stage") not in ("待接手",):
                            acted_cnt += 1
                        else:
                            for ev in cp.get("events", []):
                                if len(ev) >= 4 and int(ev[1]) == ed and self._is_refusal(ev[2]):
                                    acted_cnt += 1
                                    break
            if elig_cnt >= 4:
                self.initial_editor_has_file = (acted_cnt >= max(2, int(0.25 * elig_cnt)))

        # 2. Track per-team join, joint work, workshop uplift, seat active ratio, and conversion
        ws_true_joint = []
        ws_false_joint = []
        ws_true_act = []
        ws_false_act = []

        for pid, cp in curr_projs.items():
            pp = prev_projs.get(pid)
            pt = prev_teams.get(pid)
            ct = curr_teams.get(pid)
            if not pp or not pt or not ct:
                continue

            was_signed = (int(pt[9]) == 1) or (int(pp.get("seats", 0)) > 0)
            now_signed = (int(ct[9]) == 1) or (int(cp.get("seats", 0)) > 0)
            was_churned = self._is_churned(pp.get("events", []))
            now_churned = self._is_churned(cp.get("events", []))

            if not was_signed and not was_churned:
                if now_signed:
                    self.settled_signed += 1.0
                    self.settled_total += 1.0
                    seats = int(cp.get("seats", 0))
                    j_int = sum(1 for m in cp.get("members", []) if int(m[0]) <= 5 and int(m[1]) == 1)
                    a_int = max(1, int(ct[4]))
                    if j_int > a_int and seats > 0:
                        w_obs = max(0.0, min(1.0, (j_int - seats) / float(j_int - a_int)))
                        self.seat_active_w_sum += w_obs
                        self.seat_active_w_cnt += 1.0
                elif now_churned:
                    self.settled_total += 1.0

            pm_map = {int(m[0]): m for m in pp.get("members", [])}
            cm_map = {int(m[0]): m for m in cp.get("members", [])}

            binfo = self.prev_team_batch.get(pid)
            if binfo is not None:
                aud = binfo["audience"]
                trig = binfo["trigger"]
                rew = binfo["reward_yuan"]
                ws = binfo["workshop"]
                arm = binfo.get("arm", "")

                if aud in ("staff", "all"):
                    exp_i = 0
                    join_i = 0
                    paid_i = 0
                    jnt_i = 0
                    for mid, pm in pm_map.items():
                        if 1 <= mid <= 5 and int(pm[1]) == 0:
                            exp_i += 1
                            cm = cm_map.get(mid)
                            if cm and int(cm[1]) == 1:
                                join_i += 1
                                if int(cm[3]) > 0:
                                    jnt_i += 1
                                if trig == "join" or int(cm[3]) > 0:
                                    paid_i += 1
                    if exp_i > 0:
                        st = self.staff_stats[(trig, rew, ws, comp_prev)]
                        st[0] += exp_i
                        st[1] += join_i
                        st[2] += paid_i
                        st[3] += jnt_i
                        if rew > 0:
                            if join_i == 0:
                                self.no_join_streak[pid] += 1
                            else:
                                self.no_join_streak[pid] = 0

                if aud in ("guest", "all"):
                    exp_g = 0
                    join_g = 0
                    for mid, pm in pm_map.items():
                        if 6 <= mid <= 8 and int(pm[1]) == 0:
                            exp_g += 1
                            cm = cm_map.get(mid)
                            if cm and int(cm[1]) == 1:
                                join_g += 1
                    if exp_g > 0:
                        gt = self.guest_stats[(trig, rew, ws, comp_prev)]
                        gt[0] += exp_g
                        gt[1] += join_g

                # Matched arm comparison in round 2 (arm_ws1 vs arm_ws0) or similar multi-member teams
                already_j = sum(1 for m in pp.get("members", []) if int(m[0]) <= 5 and int(m[1]) == 1)
                act_rate = float(ct[4]) / float(max(1, sum(1 for m in cp.get("members", []) if int(m[0]) <= 5 and int(m[1]) == 1)))
                did_joint = 1.0 if int(ct[7]) >= 2 else 0.0
                if arm == "r1_ws1":
                    ws_true_joint.append(did_joint)
                    ws_true_act.append(act_rate)
                elif arm == "r1_ws0":
                    ws_false_joint.append(did_joint)
                    ws_false_act.append(act_rate)
                elif r_prev >= 2 and already_j >= 2:
                    if ws:
                        ws_true_joint.append(did_joint)
                        ws_true_act.append(act_rate)
                    else:
                        ws_false_joint.append(did_joint)
                        ws_false_act.append(act_rate)
            else:
                if not was_signed and not was_churned:
                    for mid, pm in pm_map.items():
                        if 1 <= mid <= 5 and int(pm[1]) == 0:
                            self.organic_staff[0] += 1
                            cm = cm_map.get(mid)
                            if cm and int(cm[1]) == 1:
                                self.organic_staff[1] += 1

        if len(ws_true_joint) >= 4 and len(ws_false_joint) >= 4:
            n_eff = float(min(len(ws_true_joint), len(ws_false_joint)))
            diff_j = (sum(ws_true_joint) / len(ws_true_joint)) - (sum(ws_false_joint) / len(ws_false_joint))
            diff_a = (sum(ws_true_act) / len(ws_true_act)) - (sum(ws_false_act) / len(ws_false_act))
            self.ws_joint_uplift_sum += n_eff * max(-0.05, min(0.65, diff_j))
            self.ws_joint_weight += n_eff
            self.ws_active_uplift_sum += n_eff * max(-0.05, min(0.55, diff_a))
            self.ws_active_weight += n_eff

    def _predict_staff_response(self, trig, rew, ws, comp):
        # Smooth parametric prior blended with empirical observations via kernel weighting
        comp_pen = -0.38 if comp else 0.0
        ws_bon = 0.18 if ws else 0.0
        eff_rew = float(rew) * (0.76 if trig == "joint" else 1.0)
        # Logistic prior for join probability
        logit_prior = -1.75 + 0.145 * min(eff_rew, 16.0) + 0.065 * max(0.0, eff_rew - 16.0) + comp_pen + ws_bon
        p_join_prior = 1.0 / (1.0 + math.exp(-logit_prior))

        if trig == "joint":
            p_joint_cond_prior = min(0.88, 0.52 + 0.012 * min(rew, 25) + (0.18 if ws else 0.0))
            p_paid_prior = p_join_prior * p_joint_cond_prior
            p_jnt_prior = p_paid_prior
        else:
            p_joint_cond_prior = min(0.82, 0.34 + 0.005 * min(rew, 25) + (0.20 if ws else 0.0))
            p_paid_prior = p_join_prior
            p_jnt_prior = p_join_prior * p_joint_cond_prior

        if not self.staff_stats:
            return p_join_prior, p_paid_prior, p_jnt_prior

        # Kernel-weighted empirical interpolation across observed (trig_k, rew_k, ws_k, comp_k)
        w_prior = 18.0
        sum_w = w_prior
        sum_join = w_prior * p_join_prior
        sum_paid = w_prior * p_paid_prior
        sum_jnt = w_prior * p_jnt_prior

        for (tk, rk, wsk, ck), (exp_n, jn_n, pd_n, jt_n) in self.staff_stats.items():
            if exp_n <= 0:
                continue
            dist = abs(float(rew) - float(rk)) / 6.5
            if tk != trig:
                dist += 1.15
            if wsk != ws:
                dist += 0.85
            if ck != comp:
                dist += 0.90
            kern = math.exp(-0.5 * dist * dist)
            if kern < 0.04:
                continue
            w = float(exp_n) * kern
            # Shift empirical point slightly by prior slope for reward difference
            obs_j = float(jn_n) / float(exp_n)
            obs_pd = float(pd_n) / float(exp_n)
            obs_jt = float(jt_n) / float(exp_n)

            # Adjust for difference between target (trig, rew, ws, comp) and observed (tk, rk, wsk, ck)
            eff_rk = float(rk) * (0.76 if tk == "joint" else 1.0)
            lp_k = -1.75 + 0.145 * min(eff_rk, 16.0) + 0.065 * max(0.0, eff_rk - 16.0) + (-0.38 if ck else 0.0) + (0.18 if wsk else 0.0)
            pj_k = 1.0 / (1.0 + math.exp(-lp_k))
            delta_j = p_join_prior - pj_k
            adj_j = max(0.01, min(0.96, obs_j + 0.55 * delta_j))

            if trig == "join":
                adj_pd = adj_j
            else:
                cond_jt = (obs_jt / max(0.05, obs_j)) if jn_n >= 3 else p_joint_cond_prior
                if tk != "joint":
                    cond_jt = min(0.90, cond_jt + 0.14)
                if ws and not wsk:
                    cond_jt = min(0.92, cond_jt + self.ws_joint_uplift())
                elif wsk and not ws:
                    cond_jt = max(0.10, cond_jt - self.ws_joint_uplift())
                adj_pd = max(0.01, min(adj_j, adj_j * cond_jt))

            cond_jnt = (obs_jt / max(0.05, obs_j)) if jn_n >= 3 else p_joint_cond_prior
            if trig == "joint" and tk != "joint":
                cond_jnt = min(0.90, cond_jnt + 0.14)
            elif trig != "joint" and tk == "joint":
                cond_jnt = max(0.08, cond_jnt - 0.14)
            if ws and not wsk:
                cond_jnt = min(0.92, cond_jnt + self.ws_joint_uplift())
            elif wsk and not ws:
                cond_jnt = max(0.08, cond_jnt - self.ws_joint_uplift())
            adj_jt = max(0.0, min(adj_j, adj_j * cond_jnt))

            sum_w += w
            sum_join += w * adj_j
            sum_paid += w * adj_pd
            sum_jnt += w * adj_jt

        return sum_join / sum_w, sum_paid / sum_w, sum_jnt / sum_w

    def ws_joint_uplift(self):
        return max(0.0, self.ws_joint_uplift_sum / max(1.0, self.ws_joint_weight))

    def ws_active_uplift(self):
        return max(0.0, self.ws_active_uplift_sum / max(1.0, self.ws_active_weight))

    def seat_active_weight(self):
        return max(0.0, min(1.0, self.seat_active_w_sum / max(1.0, self.seat_active_w_cnt)))

    def base_conv_rate(self):
        return max(0.38, min(0.88, self.settled_signed / max(1.0, self.settled_total)))

    def _project_conv_potential(self, p, team, r):
        due = int(p["due"])
        wks = due - r
        base = self.base_conv_rate()
        if p.get("complete", False) or p.get("stage") == "已交付":
            conv = base + 0.18
        elif p.get("stage") == "待评审":
            conv = base + (0.08 if wks >= 1 else -0.05)
        else:
            need_wks = 2 if (p.get("reviewer") is not None) else 1
            if wks >= need_wks + 1:
                conv = base + 0.04
            elif wks == need_wks:
                conv = base - 0.04
            elif wks == need_wks - 1:
                conv = base - 0.18
            else:
                conv = base - 0.36
        consec = int(team[8])
        if consec >= 2:
            conv += 0.10
        elif consec == 1:
            conv += 0.04
        return max(0.10, min(0.93, conv))

    @staticmethod
    def _calc_action_max_cost_fen(batches, work, projs_by_id):
        cost = 500 * len(work)
        for b in batches:
            teams = b.get("teams", [])
            aud = b.get("audience", "staff")
            rew = int(b.get("reward_yuan", 0))
            ws = bool(b.get("workshop", False))
            if ws:
                cost += 1200 * len(teams)
            per_rec = 35 + 100 * rew
            for tid in teams:
                p = projs_by_id.get(tid)
                if not p:
                    continue
                for m in p.get("members", []):
                    if int(m[1]) == 0:
                        mid = int(m[0])
                        if aud == "all" or (aud == "staff" and mid <= 5) or (aud == "guest" and mid >= 6):
                            cost += per_rec
        return cost

    def decide(self, observation):
        r = int(observation.get("round", 1))
        if r < 1 or r > 8:
            return {}
        if r == 1:
            self.__init__()

        self._update_from_transition(observation)

        cash_fen = int(observation.get("cash_fen", 0))
        comp_offer = bool(observation.get("competitor_offer", False))
        teams_list = observation.get("teams", [])
        projs_list = observation.get("projects", [])

        teams_by_id = {int(t[0]): t for t in teams_list}
        projs_by_id = {int(p["id"]): p for p in projs_list}

        # Track global shared external agency quotas (current week col 5, next week col 6)
        agency_curr = {}
        agency_next = {}
        for p in projs_list:
            for m in p.get("members", []):
                ag = int(m[7])
                if ag > 0 and ag not in agency_curr:
                    agency_curr[ag] = int(m[5])
                    agency_next[ag] = int(m[6])

        # Deduct already-authorized active待评审 projects from agency_curr
        for p in projs_list:
            pid = int(p["id"])
            t = teams_by_id.get(pid)
            if not t or int(t[9]) == 1 or int(p.get("seats", 0)) > 0 or self._is_churned(p.get("events", [])):
                continue
            if p.get("stage") == "待评审" and p.get("review_access"):
                m_map = {int(m[0]): m for m in p.get("members", [])}
                for rid in p.get("review_access", []):
                    rm = m_map.get(int(rid))
                    if rm and int(rm[1]) == 1:
                        ag = int(rm[7])
                        if ag in agency_curr and agency_curr[ag] > 0:
                            agency_curr[ag] -= 1
                            break

        # Active projects eligible for operations
        active_pids = []
        conv_map = {}
        for p in projs_list:
            pid = int(p["id"])
            t = teams_by_id.get(pid)
            if not t:
                continue
            signed = (int(t[9]) == 1) or (int(p.get("seats", 0)) > 0) or (int(p.get("ledger", [0])[0]) > 0)
            if signed or self._is_churned(p.get("events", [])):
                continue
            conv = self._project_conv_potential(p, t, r)
            conv_map[pid] = conv
            active_pids.append(pid)

        # Sort by urgency and contract value for work & quota allocation
        def work_prio_key(pid):
            p = projs_by_id[pid]
            t = teams_by_id[pid]
            due = int(p["due"])
            has_rev = 0 if (p.get("reviewer") is not None) else 1
            tot_int = int(t[1]) - int(t[10])
            return (due, has_rev, -tot_int, pid)

        active_pids_sorted = sorted(active_pids, key=work_prio_key)

        work_candidates = []  # (priority_score, [pid, kind, mid])
        urgent_staff_invite_needed = set()
        urgent_guest_invite_needed = set()

        for pid in active_pids_sorted:
            p = projs_by_id[pid]
            t = teams_by_id[pid]
            conv = conv_map[pid]
            if p.get("complete", False) or p.get("stage") == "已交付":
                continue
            if conv < 0.16:
                continue

            due = int(p["due"])
            wks = due - r
            ver = int(p.get("version", 1))
            stage = str(p.get("stage", ""))
            members = p.get("members", [])
            m_map = {int(m[0]): m for m in members}
            tot_int = sum(1 for m in members if int(m[0]) <= 5)
            proj_val = conv * tot_int * 59.0

            # Pre-campaign history analysis
            hist_pos = set()
            hist_neg = set()
            fname = p.get("file")
            for h in p.get("history", []):
                if len(h) >= 4:
                    h_mid = int(h[1])
                    h_op = str(h[2])
                    if self._is_refusal(h_op) or ("退" in h_op):
                        hist_neg.add(h_mid)
                    elif h[3] == fname:
                        hist_pos.add(h_mid)

            events = p.get("events", [])
            refused_cur_v = set()
            refused_any = set()
            received_cur_v = set()
            for ev in events:
                if len(ev) >= 4:
                    emid = int(ev[1])
                    ename = str(ev[2])
                    ever = int(ev[3])
                    if self._is_refusal(ename):
                        refused_any.add(emid)
                        if ever == ver:
                            refused_cur_v.add(emid)
                    elif ever == ver and 1 <= emid <= 5 and stage in ("待接手", "待重新接手"):
                        if self._is_file_handoff_event(ename):
                            received_cur_v.add(emid)

            for (spid, sver, smid) in self.sent_handoffs:
                if spid == pid and sver == ver:
                    received_cur_v.add(smid)

            pending_valid = set(received_cur_v) - refused_cur_v
            if ver == 1 and stage == "待接手" and self.initial_editor_has_file is True:
                ed0 = int(p.get("editor", -1))
                if ed0 in m_map and ed0 not in refused_cur_v:
                    pending_valid.add(ed0)

            # Check if an internal editor is poised to finish editing THIS week r or on time in r+1
            editor_finishes_this_week = False
            handoff_covered = False
            need_wks_after_edit = 1 if (p.get("reviewer") is not None) else 0

            for pmid in pending_valid:
                pm = m_map.get(pmid)
                if not pm:
                    continue
                r_sent = self.sent_handoffs.get((pid, ver, pmid), 0)
                arrived_now = (r_sent < r)
                if int(pm[1]) == 1:
                    if arrived_now and int(pm[5]) >= 1:
                        editor_finishes_this_week = True
                        handoff_covered = True
                        break
                    if int(pm[6]) >= 1 and (r + 1 + need_wks_after_edit <= max(due, r + 1)):
                        handoff_covered = True

            # --- A. HANDOFF DECISION ---
            if stage in ("待接手", "待重新接手") and not handoff_covered:
                # Round 1 wait-for-join rule: wait 1 week unless project is urgent
                do_handoff_now = True
                if r == 1:
                    req_wks = 2 if (p.get("reviewer") is not None) else 1
                    if due >= req_wks + 3:
                        do_handoff_now = False

                if do_handoff_now:
                    best_m = None
                    best_sc = -1e9
                    for m in members:
                        mid = int(m[0])
                        if not (1 <= mid <= 5):
                            continue
                        if mid in received_cur_v or mid in refused_cur_v:
                            continue
                        joined = int(m[1]) == 1
                        avail_next = int(m[6]) >= 1
                        exp = int(m[4])

                        # In rounds 2..7, avoid sending to unjoined or unavailable unless urgent
                        if not avail_next and r < 8:
                            continue
                        if not joined and r >= 2 and wks > (2 + need_wks_after_edit) and r < 7:
                            # Check if any other internal member is joined; if not, only force when getting close
                            continue

                        sc = 0.0
                        sc += 120.0 if joined else -25.0
                        sc += 85.0 if avail_next else -40.0
                        sc += 16.0 * min(exp, 6) if exp > 0 else -18.0
                        if mid == int(p.get("editor", -1)):
                            sc += 24.0
                        if mid in hist_pos:
                            sc += 18.0
                        if mid in hist_neg or mid in refused_any:
                            sc -= 75.0
                        if int(m[2]) == 1:
                            sc += 10.0
                        if sc > best_sc:
                            best_sc = sc
                            best_m = m

                    if best_m is not None and best_sc > -60.0:
                        bmid = int(best_m[0])
                        prio = proj_val + (80.0 if wks <= 2 else 0.0) + (0.2 * best_sc)
                        work_candidates.append((prio, [pid, "handoff", bmid]))
                        if int(best_m[1]) == 0:
                            urgent_staff_invite_needed.add(pid)

            # --- B. EXTERNAL REVIEW DECISION ---
            if p.get("reviewer") is not None:
                rev_acc = set(int(x) for x in p.get("review_access", []))
                # Check if an authorized reviewer is ALREADY viable
                has_viable_rev = False
                for rid in rev_acc:
                    rm = m_map.get(rid)
                    if not rm:
                        continue
                    ag = int(rm[7])
                    q_ok = (agency_curr.get(ag, 0) > 0 or agency_next.get(ag, 0) > 0)
                    if int(rm[1]) == 1 and (q_ok or (stage != "待评审" and not editor_finishes_this_week)):
                        has_viable_rev = True
                        if editor_finishes_this_week and agency_next.get(ag, 0) > 0:
                            agency_next[ag] -= 1
                        break

                if not has_viable_rev:
                    # Grant review now if: stage=='待评审', editor finishes this week, r==8 (last chance!), or r==1 & due==3
                    need_rev_now = (
                        stage == "待评审"
                        or editor_finishes_this_week
                        or r == 8
                        or (r == 1 and due <= 3)
                        or (len(rev_acc) == 0 and wks <= 2 and any(int(m[0]) >= 6 and int(m[1]) == 1 for m in members))
                    )
                    if need_rev_now:
                        best_rm = None
                        best_rsc = -1e9
                        for m in members:
                            mid = int(m[0])
                            if not (6 <= mid <= 8) or mid in rev_acc:
                                continue
                            joined = int(m[1]) == 1
                            ag = int(m[7])
                            rem_q = agency_next.get(ag, int(m[6]))
                            exp = int(m[4])

                            if not joined and not (stage == "待评审" or r == 8 or wks <= 2 or (r == 1 and due <= 3)):
                                continue
                            if rem_q <= 0 and r < 8:
                                continue

                            rsc = 0.0
                            rsc += 130.0 if joined else -20.0
                            rsc += (75.0 + 4.0 * min(rem_q, 12)) if rem_q > 0 else -70.0
                            rsc += 14.0 * min(exp, 6) if exp > 0 else -12.0
                            if mid == int(p.get("reviewer", -1)):
                                rsc += 24.0
                            if int(m[2]) == 1:
                                rsc += 10.0
                            if rsc > best_rsc:
                                best_rsc = rsc
                                best_rm = m

                        if best_rm is not None and best_rsc > -65.0:
                            rmid = int(best_rm[0])
                            ag = int(best_rm[7])
                            if agency_next.get(ag, 0) > 0:
                                agency_next[ag] -= 1
                            prio = proj_val + (100.0 if stage == "待评审" or r == 8 else 30.0) + 0.2 * best_rsc
                            work_candidates.append((prio, [pid, "review", rmid]))
                            if int(best_rm[1]) == 0:
                                urgent_guest_invite_needed.add(pid)

        # --- C. BATCH INVITE & WORKSHOP DECISIONS ---
        # Group projects into batches keyed by (audience, trigger, reward_yuan, workshop, arm_tag)
        batch_assignments = {}  # pid -> dict(audience, trigger, reward_yuan, workshop, surplus, arm)

        if r == 1:
            # Round 1: Urgent projects get strong immediate acquisition; due >= 5 stratified across 6 clean arms
            r1_pool_staff = []
            r1_pool_all = []
            comp_bump = 2 if comp_offer else 0

            for pid in active_pids:
                p = projs_by_id[pid]
                t = teams_by_id[pid]
                due = int(p["due"])
                members = p.get("members", [])
                tot_int = sum(1 for m in members if int(m[0]) <= 5)
                unj_int = sum(1 for m in members if 1 <= int(m[0]) <= 5 and int(m[1]) == 0)
                unj_gst = sum(1 for m in members if 6 <= int(m[0]) <= 8 and int(m[1]) == 0)
                need_gst = (p.get("reviewer") is not None) and (unj_gst > 0) and (
                    len(p.get("review_access", [])) == 0 or due <= 5 or pid in urgent_guest_invite_needed
                )
                if unj_int == 0 and not need_gst:
                    continue
                aud = "all" if (need_gst and unj_int > 0) else ("guest" if need_gst else "staff")

                if due <= 3:
                    batch_assignments[pid] = {
                        "audience": aud,
                        "trigger": "join",
                        "reward_yuan": 18 + comp_bump,
                        "workshop": True,
                        "surplus": 120.0,
                        "arm": "r1_urg3",
                    }
                elif due == 4:
                    batch_assignments[pid] = {
                        "audience": aud,
                        "trigger": "join",
                        "reward_yuan": 14 + comp_bump,
                        "workshop": (tot_int >= 5),
                        "surplus": 90.0,
                        "arm": "r1_urg4",
                    }
                else:
                    if aud == "staff":
                        r1_pool_staff.append((due, -tot_int, pid))
                    else:
                        r1_pool_all.append((due, -tot_int, pid))

            # 6 balanced calibration arms (exact matched ws0 vs ws1 at 12 + comp_bump)
            arms_6 = [
                ("join", 6 + comp_bump, False, "r1_j6"),
                ("join", 12 + comp_bump, False, "r1_ws0"),
                ("join", 20 + comp_bump, False, "r1_j20"),
                ("joint", 10 + comp_bump, False, "r1_jt10"),
                ("joint", 18 + comp_bump, False, "r1_jt18"),
                ("join", 12 + comp_bump, True, "r1_ws1"),
            ]
            r1_pool_staff.sort()
            for idx, (_, _, pid) in enumerate(r1_pool_staff):
                trig, rew, ws, arm_name = arms_6[idx % 6]
                batch_assignments[pid] = {
                    "audience": "staff",
                    "trigger": trig,
                    "reward_yuan": rew,
                    "workshop": ws,
                    "surplus": 55.0,
                    "arm": arm_name,
                }
            r1_pool_all.sort()
            # For 'all' (has external reviewer needed), favor 'join' arms so external reviewer joins reliably
            arms_all = [
                ("join", 8 + comp_bump, False, "r1_all8"),
                ("join", 12 + comp_bump, False, "r1_ws0"),
                ("join", 18 + comp_bump, False, "r1_all18"),
                ("joint", 14 + comp_bump, False, "r1_alljt14"),
                ("join", 12 + comp_bump, True, "r1_ws1"),
            ]
            for idx, (_, _, pid) in enumerate(r1_pool_all):
                trig, rew, ws, arm_name = arms_all[idx % len(arms_all)]
                batch_assignments[pid] = {
                    "audience": "all",
                    "trigger": trig,
                    "reward_yuan": rew,
                    "workshop": ws,
                    "surplus": 65.0,
                    "arm": arm_name,
                }
        else:
            # Rounds 2..8: Maximize per-project expected net profit using calibrated response curves
            reward_grid = [4, 6, 8, 10, 12, 15, 18, 22, 26]
            ws_j_up = self.ws_joint_uplift()
            ws_a_up = self.ws_active_uplift()
            seat_w = self.seat_active_weight()

            # Precompute staff predictions on grid to keep runtime < 10 ms
            pred_cache = {}
            for trig in ("join", "joint"):
                for rew in reward_grid:
                    for ws in (False, True):
                        pred_cache[(trig, rew, ws)] = self._predict_staff_response(trig, rew, ws, comp_offer)

            for pid in active_pids:
                p = projs_by_id[pid]
                t = teams_by_id[pid]
                conv = conv_map[pid]
                if conv < 0.20:
                    continue

                due = int(p["due"])
                wks = due - r
                consec = int(t[8])
                last_act_int = int(t[4])
                members = p.get("members", [])

                tot_int = sum(1 for m in members if int(m[0]) <= 5)
                unj_int = sum(1 for m in members if 1 <= int(m[0]) <= 5 and int(m[1]) == 0)
                joined_int = tot_int - unj_int
                unj_gst = sum(1 for m in members if 6 <= int(m[0]) <= 8 and int(m[1]) == 0)

                # Does this project still need an external reviewer to join?
                has_joined_viable_guest = False
                if p.get("reviewer") is not None and not p.get("complete", False):
                    rev_acc = set(int(x) for x in p.get("review_access", []))
                    for m in members:
                        if int(m[0]) >= 6 and int(m[1]) == 1:
                            ag = int(m[7])
                            if (int(m[0]) in rev_acc or len(rev_acc) == 0) and (int(m[5]) + int(m[6]) > 0 or r == 8):
                                has_joined_viable_guest = True
                                break
                need_gst = (
                    (p.get("reviewer") is not None)
                    and (not p.get("complete", False))
                    and (unj_gst > 0)
                    and (not has_joined_viable_guest or pid in urgent_guest_invite_needed)
                )

                # Workshop standalone value for already-joined members
                val_joint_week = 0.0
                if consec < 2 and wks >= 0:
                    val_joint_week = conv * tot_int * 59.0 * (0.16 if consec == 1 else 0.11)
                    if comp_offer and wks <= 2:
                        val_joint_week *= 1.25
                inactive_gap = max(0, joined_int - last_act_int)
                val_act_seats = inactive_gap * seat_w * conv * 59.0 * (0.55 if wks <= 2 else 0.25)
                ws_gross_val = (ws_j_up * val_joint_week + ws_a_up * val_act_seats) if joined_int >= 2 else (ws_j_up * val_joint_week * 0.5)

                # Case 1: All internal staff ALREADY joined, no guest needed -> check workshop-only batch!
                if unj_int == 0 and not need_gst:
                    ws_net = ws_gross_val - 12.0
                    if ws_net > 3.5 and joined_int >= 3 and wks in (0, 1, 2):
                        batch_assignments[pid] = {
                            "audience": "staff",
                            "trigger": "join",
                            "reward_yuan": 0,
                            "workshop": True,
                            "surplus": ws_net,
                            "arm": "ws_only",
                        }
                    continue

                # Case 2: Only external guest needed (all internal staff joined)
                if unj_int == 0 and need_gst:
                    # Value of unblocking external review on the whole team contract
                    v_guest = conv * joined_int * 59.0 * (0.45 if p.get("stage") == "待评审" or wks <= 2 else 0.28)
                    best_rew = 12 + (4 if comp_offer else 0) + (4 if p.get("stage") == "待评审" or wks <= 1 else 0)
                    surplus_g = unj_gst * (0.35 * v_guest - 0.35 - 0.35 * best_rew)
                    if surplus_g > 1.0 or pid in urgent_guest_invite_needed:
                        batch_assignments[pid] = {
                            "audience": "guest",
                            "trigger": "join",
                            "reward_yuan": min(24, best_rew),
                            "workshop": False,
                            "surplus": max(5.0, surplus_g),
                            "arm": "guest_only",
                        }
                    continue

                # Case 3: Internal staff (and optionally guest) invites
                aud = "all" if need_gst else "staff"
                has_joined_avail_editor = any(
                    1 <= int(m[0]) <= 5 and int(m[1]) == 1 and (int(m[5]) + int(m[6]) > 0) for m in members
                )
                need_editor_online = (
                    (not p.get("complete", False))
                    and p.get("stage") in ("待接手", "待重新接手")
                    and (not has_joined_avail_editor or pid in urgent_staff_invite_needed)
                )

                seat_capture = 0.86 if wks >= 1 else (0.72 if wks == 0 else 0.55)
                v_join = conv * 59.0 * seat_capture
                if need_editor_online:
                    v_join += 26.0 if wks <= 2 else 14.0
                if joined_int == 1:
                    v_join += 18.0
                elif joined_int == 2 and consec < 2:
                    v_join += 9.0

                v_jnt_bonus = 0.0
                if consec < 2 and wks >= 0:
                    v_jnt_bonus = 14.0 if consec == 1 else 10.0
                v_jnt_bonus += 59.0 * conv * seat_w * 0.22

                # Fatigue discount for repeated non-responders
                streak = self.no_join_streak.get(pid, 0)
                fatigue = (0.62 ** max(0, streak - 1)) if streak >= 2 else 1.0
                if pid in urgent_staff_invite_needed or pid in urgent_guest_invite_needed:
                    fatigue = max(fatigue, 0.75)

                force_join_trig = (
                    need_gst and (p.get("stage") == "待评审" or wks <= 2)
                ) or (need_editor_online and wks <= 2)

                best_cfg = None
                best_surp = 0.5  # Require strictly positive expected surplus

                for trig in (("join",) if force_join_trig else ("join", "joint")):
                    for rew in reward_grid:
                        for ws in (False, True):
                            p_j, p_pd, p_jt = pred_cache[(trig, rew, ws)]
                            p_j *= fatigue
                            p_pd *= fatigue
                            p_jt *= fatigue

                            staff_surp = unj_int * (p_j * v_join + p_jt * v_jnt_bonus - 0.35 - p_pd * rew)
                            gst_surp = 0.0
                            if need_gst:
                                v_g = conv * tot_int * 59.0 * 0.25
                                gst_surp = unj_gst * (p_j * 0.85 * v_g - 0.35 - p_pd * 0.85 * rew)
                            ws_surp = (ws_gross_val - 12.0) if ws else 0.0

                            tot_surp = staff_surp + gst_surp + ws_surp
                            if tot_surp > best_surp:
                                best_surp = tot_surp
                                best_cfg = (trig, rew, ws)

                if best_cfg is not None:
                    trig, rew, ws = best_cfg
                    batch_assignments[pid] = {
                        "audience": aud,
                        "trigger": trig,
                        "reward_yuan": int(rew),
                        "workshop": bool(ws),
                        "surplus": best_surp,
                        "arm": "opt",
                    }

        # --- D. STRICT BUDGET (`cash_fen`) ENFORCEMENT & VALIDATION ---
        # Sort work candidates by priority descending, deduplicate (pid, kind)
        work_candidates.sort(key=lambda x: x[0], reverse=True)
        selected_work = []
        seen_work = set()
        for prio, w_item in work_candidates:
            pid, kind, mid = int(w_item[0]), str(w_item[1]), int(w_item[2])
            if (pid, kind) in seen_work:
                continue
            p = projs_by_id.get(pid)
            if not p:
                continue
            m_ids = {int(m[0]) for m in p.get("members", [])}
            if mid not in m_ids:
                continue
            if kind == "handoff" and not (1 <= mid <= 5):
                continue
            if kind == "review" and not (6 <= mid <= 8):
                continue
            seen_work.add((pid, kind))
            selected_work.append((prio, [pid, kind, mid]))

        def build_batches_from_map(bmap):
            grouped = defaultdict(list)
            for pid, cfg in sorted(bmap.items()):
                key = (cfg["audience"], cfg["trigger"], int(cfg["reward_yuan"]), bool(cfg["workshop"]))
                grouped[key].append(int(pid))
            out = []
            for (aud, trig, rew, ws), tids in grouped.items():
                if tids:
                    out.append({
                        "teams": tids,
                        "audience": aud,
                        "trigger": trig,
                        "reward_yuan": rew,
                        "workshop": ws,
                    })
            return out

        # Iteratively prune if worst-case commitment exceeds cash_fen
        work_only_list = [w for _, w in selected_work]
        batches_list = build_batches_from_map(batch_assignments)
        max_cost = self._calc_action_max_cost_fen(batches_list, work_only_list, projs_by_id)

        if max_cost > cash_fen:
            # Step 1: Turn off workshops starting from lowest surplus
            ws_pids = sorted(
                [pid for pid, cfg in batch_assignments.items() if cfg["workshop"]],
                key=lambda pid: batch_assignments[pid]["surplus"],
            )
            for pid in ws_pids:
                if max_cost <= cash_fen:
                    break
                cfg = batch_assignments[pid]
                if cfg["reward_yuan"] == 0 and cfg["arm"] == "ws_only":
                    del batch_assignments[pid]
                else:
                    cfg["workshop"] = False
                batches_list = build_batches_from_map(batch_assignments)
                max_cost = self._calc_action_max_cost_fen(batches_list, work_only_list, projs_by_id)

        if max_cost > cash_fen:
            # Step 2: Scale down reward_yuan across batches until affordable
            for scale in (0.75, 0.55, 0.35, 0.20, 0.0):
                if max_cost <= cash_fen:
                    break
                for pid, cfg in list(batch_assignments.items()):
                    cfg["reward_yuan"] = int(cfg["reward_yuan"] * scale)
                batches_list = build_batches_from_map(batch_assignments)
                max_cost = self._calc_action_max_cost_fen(batches_list, work_only_list, projs_by_id)

        if max_cost > cash_fen:
            # Step 3: Drop lowest-surplus batch teams one by one
            pids_by_surp = sorted(batch_assignments.keys(), key=lambda pid: batch_assignments[pid]["surplus"])
            for pid in pids_by_surp:
                if max_cost <= cash_fen:
                    break
                del batch_assignments[pid]
                batches_list = build_batches_from_map(batch_assignments)
                max_cost = self._calc_action_max_cost_fen(batches_list, work_only_list, projs_by_id)

        if max_cost > cash_fen:
            # Step 4: Keep only highest-priority work items that fit in cash_fen
            batch_assignments.clear()
            batches_list = []
            max_k = max(0, cash_fen // 500)
            selected_work = selected_work[:max_k]
            work_only_list = [w for _, w in selected_work]

        # Record state for next round's transition update
        self.prev_obs = observation
        self.prev_team_batch = dict(batch_assignments)
        for w in work_only_list:
            pid, kind, mid = w[0], w[1], w[2]
            if kind == "handoff":
                ver = int(projs_by_id[pid].get("version", 1))
                self.sent_handoffs[(pid, ver, mid)] = r
            elif kind == "review":
                self.sent_reviews.add((pid, mid))

        action = {}
        if batches_list:
            action["batches"] = batches_list
        if work_only_list:
            action["work"] = work_only_list
        return action


_ENGINE = MarketingStrategy()


def decide(observation):
    try:
        if not isinstance(observation, dict):
            return {}
        return _ENGINE.decide(observation)
    except Exception:
        return {}
