import math


class _OnlineModel:
    def __init__(self):
        self.cal_updates = {0: {}, 1: {}}
        self.cal_rivals = {0: {}, 1: {}}
        self.cal_latest = {0: {}, 1: {}}

        self.user_serial = [0] * 10001
        self.user_listens = [0] * 10001
        self.user_paid_listens = [0] * 10001
        self.user_last_paid_listen = [-99] * 10001
        self.user_buys = [0] * 10001
        self.user_refunds = [0] * 10001
        self.user_msgs_sent = [0] * 10001
        self.user_msgs_ignored = [0] * 10001
        self.user_disc_sum = [0] * 10001
        self.user_last_msg_w = [-99] * 10001
        self.user_trial_listen_w = [-99] * 10001
        self.user_eng = [0.30] * 10001
        self.user_alive = [0.80] * 10001
        self.user_psens = [0.50] * 10001
        self.user_tier = [1] * 10001
        self.user_ref_disc = [0.0] * 10001

        self.org_strata = {}
        self.msg1_strata = {}
        for t in (0, 1, 2):
            for g in (1, 2, 3, 4):
                self.org_strata[(t, g)] = [0.0, 0.0]
                self.msg1_strata[(t, g)] = [0.0, 0.0]

        self.hist_m2_tier = {0: [0.0, 0.0, 0.0, 0.0], 1: [0.0, 0.0, 0.0, 0.0], 2: [0.0, 0.0, 0.0, 0.0]}
        self.live_disc_cell = {}

        self.refund_obs = []
        self.opt_obs = []
        self.insub_lis_msg0 = [0.0, 0.0]
        self.insub_lis_msg1 = [0.0, 0.0]
        self.sub_lis_all = [0.0, 0.0]

        self.live_trial_sent = [0.0, 0.0]
        self.post_trial_obs = {1: [0.0, 0.0], 2: [0.0, 0.0]}
        self.live_theme_stats = {
            'upd_rel_backlog': [0.0, 0.0],
            'upd_cont_backlog': [0.0, 0.0],
        }

        self.org_rate = {}
        self.msg0_lift = 0.045
        self.t0_msg_lift = 0.012
        self.t0_disc_slope = 0.004
        self.disc_slope = 0.016
        self.theme_match_bonus = 0.016
        self.theme_mismatch_pen = -0.018
        self.prefer_cont_on_backlog = False
        self.refund_base = 0.030
        self.refund_slope = 0.008
        self.optout_base = 0.030
        self.optout_mismatch = 0.020
        self.optout_consec = 0.022
        self.optout_insub = 0.012
        self.trial_listen_p = 0.50
        self.trial_post_conv1 = 0.14
        self.trial_post_conv2 = 0.04
        self.insub_wakeup_lift = 0.18
        self.sub_listen_rate = 0.48
        self.has_hist_trials = False

        self.prev_listeners = {}
        self.prev_updates = (0, 0)
        self.prev_latest = (10, 10)

    @staticmethod
    def _gap_bin(g):
        if g <= 1:
            return 1
        if g == 2:
            return 2
        if g <= 5:
            return 3
        return 4

    def _compute_user_profiles(self):
        max_l = max(4, max(self.user_listens))
        for uid in range(1, 10001):
            nl = self.user_listens[uid]
            nb = self.user_buys[uid]
            n_ign = self.user_msgs_ignored[uid]
            if nl == 0 and nb == 0:
                tier = 0
                alive = 0.44 * pow(0.60, min(6, n_ign))
                eng = 0.24 * alive
            else:
                alive = max(0.35, 0.97 * pow(0.84, max(0, n_ign - 2)))
                ls = min(1.0, nl / (0.60 * max_l))
                bs = min(1.0, nb / 2.5)
                eng = alive * (0.18 + 0.50 * ls + 0.32 * bs)
                if self.user_refunds[uid] > nb:
                    eng *= 0.68
                tier = 2 if (nl >= 4 or nb >= 2) else 1

            self.user_tier[uid] = tier
            self.user_alive[uid] = max(0.02, min(0.99, alive))
            self.user_eng[uid] = max(0.02, min(0.95, eng))
            if nb > 0:
                avg_d = self.user_disc_sum[uid] / nb
                ps = 0.36 + min(0.56, avg_d / 18.0)
            else:
                ps = 0.50
            self.user_psens[uid] = max(0.15, min(0.95, ps))

    def ingest_round1_history(self, obs):
        cal = obs.get('past_calendar') or []
        prev_lat = [None, None]
        for row in cal:
            w, l0, l1, r0, r1 = row
            self.cal_latest[0][w] = l0
            self.cal_latest[1][w] = l1
            self.cal_rivals[0][w] = int(r0)
            self.cal_rivals[1][w] = int(r1)
            if prev_lat[0] is None:
                self.cal_updates[0][w] = 1
                self.cal_updates[1][w] = 1
            else:
                self.cal_updates[0][w] = 1 if l0 > prev_lat[0] else 0
                self.cal_updates[1][w] = 1 if l1 > prev_lat[1] else 0
            prev_lat = [l0, l1]

        for row in (obs.get('listeners') or []):
            uid, s, ll, prog, sub_u, auth, _ = row
            self.user_serial[uid] = s

        by_user = {}
        for row in (obs.get('history') or []):
            uid, w, lep, msg, paid, ref, dis = row
            by_user.setdefault(uid, {})[w] = (lep, msg, paid, ref, dis)

        # Single causal pass (strictly pre-week-w tier to prevent lookahead bias)
        for uid in range(1, 10001):
            rmap = by_user.get(uid)
            if not rmap:
                self.org_strata[(0, 4)][1] += 12.0
                continue
            nl = 0
            nb = 0
            sub_u = -99
            last_lis = -15
            last_paid_lis = -99
            last_trial_w = -99
            auth = 1
            for w in range(-15, 1):
                r = rmap.get(w)
                if w <= -12 and r is not None and r[0] > 0 and r[2] == 0 and r[1] != 2 and sub_u < w:
                    sub_u = w
                in_sub = (sub_u >= w)
                tier_w = 0 if (nl == 0 and nb == 0) else (2 if (nl >= 4 or nb >= 2) else 1)
                gap = w - last_lis
                paid_gap = (w - last_paid_lis) if last_paid_lis > -50 else 16
                lep, msg, paid, ref, dis = r if r is not None else (0, 0, 0, 0, 0)

                if w >= -11 and auth == 1:
                    if msg > 0:
                        consec = 1 if self.user_last_msg_w[uid] == w - 1 else 0
                        self.opt_obs.append((0, 1 if in_sub else 0, consec, 1 if dis else 0))
                    if paid > 0:
                        self.refund_obs.append((max(0, min(28, 29 - paid)), 1 if ref else 0))

                    trial_listen_here = (msg == 2 and (not in_sub) and paid == 0 and lep > 0)
                    if not in_sub:
                        bought = 1.0 if (paid > 0 and ref == 0) else 0.0
                        if msg == 0:
                            if last_trial_w == w - 1:
                                self.post_trial_obs[1][0] += bought
                                self.post_trial_obs[1][1] += 1.0
                            elif last_trial_w == w - 2:
                                self.post_trial_obs[2][0] += bought
                                self.post_trial_obs[2][1] += 1.0
                            else:
                                gb = self._gap_bin(paid_gap if paid_gap <= 12 else max(gap, 6))
                                acc = self.org_strata[(tier_w, gb)]
                                acc[0] += bought
                                acc[1] += 1.0
                        elif msg == 1:
                            gb = self._gap_bin(max(2, paid_gap if paid_gap <= 12 else max(gap, 6)))
                            acc = self.msg1_strata[(tier_w, gb)]
                            acc[0] += bought
                            acc[1] += 1.0
                        elif msg == 2:
                            hm2 = self.hist_m2_tier[tier_w]
                            hm2[0] += bought
                            hm2[1] += 1.0
                            if trial_listen_here:
                                hm2[2] += 1.0
                            if paid > 0:
                                hm2[3] += max(0, min(28, 29 - paid))
                    else:
                        self.sub_lis_all[0] += (1.0 if lep > 0 else 0.0)
                        self.sub_lis_all[1] += 1.0
                        if gap >= 2:
                            if msg == 0:
                                self.insub_lis_msg0[0] += (1.0 if lep > 0 else 0.0)
                                self.insub_lis_msg0[1] += 1.0
                            else:
                                self.insub_lis_msg1[0] += (1.0 if lep > 0 else 0.0)
                                self.insub_lis_msg1[1] += 1.0

                if msg > 0:
                    self.user_msgs_sent[uid] += 1
                    self.user_last_msg_w[uid] = w
                    if (not in_sub) and paid == 0 and lep == 0:
                        self.user_msgs_ignored[uid] += 1
                if paid > 0:
                    if ref == 0:
                        sub_u = w + 3
                        in_sub = True
                        nb += 1
                        self.user_buys[uid] += 1
                        d_obs = max(0, min(28, 29 - paid))
                        self.user_disc_sum[uid] += d_obs
                        self.user_ref_disc[uid] = 0.6 * self.user_ref_disc[uid] + 0.4 * d_obs
                    else:
                        self.user_refunds[uid] += 1
                if lep > 0:
                    nl += 1
                    self.user_listens[uid] += 1
                    last_lis = w
                    if in_sub:
                        self.user_paid_listens[uid] += 1
                        last_paid_lis = w
                        self.user_last_paid_listen[uid] = w
                    elif msg == 2 and paid == 0:
                        last_trial_w = w
                        self.user_trial_listen_w[uid] = w
                if dis:
                    auth = 0

        tot_tl = self.hist_m2_tier[0][2] + self.hist_m2_tier[1][2] + self.hist_m2_tier[2][2]
        self.has_hist_trials = (tot_tl >= 15)
        self._compute_user_profiles()
        self.refit_parameters(1)

    def ingest_live_events(self, obs):
        w_prev = obs['round'] - 1
        upd_prev = self.prev_updates
        lat_prev = self.prev_latest
        ev_map = {row[0]: row for row in (obs.get('events') or [])}

        for uid, prev_row in self.prev_listeners.items():
            _, s, ll_prev, prog_prev, sub_prev, auth_prev, _ = prev_row
            if auth_prev != 1:
                continue
            in_sub_prev = (sub_prev >= w_prev)
            gap_prev = w_prev - ll_prev
            paid_ll = self.user_last_paid_listen[uid]
            paid_gap = (w_prev - paid_ll) if paid_ll > -50 else 16
            gb = self._gap_bin(max(2, paid_gap if paid_gap <= 12 else max(gap_prev, 6)))
            tier = self.user_tier[uid]
            ev = ev_map.get(uid)

            sent = mrel = tr = disc = lis = paid = ref = dis = 0
            if ev is not None:
                _, sent, mrel, tr, disc, lis, _, paid, ref, dis = ev

            bought = 1.0 if (paid > 0 and ref == 0) else 0.0
            if sent:
                self.user_msgs_sent[uid] += 1
                consec = 1 if self.user_last_msg_w[uid] == w_prev - 1 else 0
                mismatch = 1 if (mrel and not upd_prev[s]) else 0
                self.opt_obs.append((mismatch, 1 if in_sub_prev else 0, consec, 1 if dis else 0))
                if (not in_sub_prev) and paid == 0 and lis == 0:
                    self.user_msgs_ignored[uid] += 1
                if tr and not in_sub_prev:
                    if tier >= 1:
                        self.live_trial_sent[0] += (1.0 if lis else 0.0)
                        self.live_trial_sent[1] += 1.0
                elif not in_sub_prev:
                    db = 0 if disc == 0 else (1 if disc <= 7 else (2 if disc <= 13 else 3))
                    acc = self.live_disc_cell.setdefault((tier, gb, db), [0.0, 0.0, 0.0])
                    acc[0] += bought
                    acc[1] += 1.0
                    acc[2] += disc
                    if disc == 0:
                        self.msg1_strata[(tier, gb)][0] += bought
                        self.msg1_strata[(tier, gb)][1] += 1.0
                    if upd_prev[s] == 1 and tier >= 1 and (lat_prev[s] - prog_prev) >= 3:
                        k = 'upd_rel_backlog' if mrel else 'upd_cont_backlog'
                        self.live_theme_stats[k][0] += bought
                        self.live_theme_stats[k][1] += 1.0
                elif in_sub_prev and gap_prev >= 2:
                    self.insub_lis_msg1[0] += (1.0 if lis else 0.0)
                    self.insub_lis_msg1[1] += 1.0
                self.user_last_msg_w[uid] = w_prev
            else:
                if not in_sub_prev:
                    tw = self.user_trial_listen_w[uid]
                    if tw == w_prev - 1:
                        self.post_trial_obs[1][0] += bought
                        self.post_trial_obs[1][1] += 1.0
                    elif tw == w_prev - 2:
                        self.post_trial_obs[2][0] += bought
                        self.post_trial_obs[2][1] += 1.0
                    else:
                        gb_org = self._gap_bin(paid_gap if paid_gap <= 12 else max(gap_prev, 6))
                        self.org_strata[(tier, gb_org)][0] += bought
                        self.org_strata[(tier, gb_org)][1] += 1.0
                else:
                    self.sub_lis_all[0] += (1.0 if lis else 0.0)
                    self.sub_lis_all[1] += 1.0
                    if gap_prev >= 2:
                        self.insub_lis_msg0[0] += (1.0 if lis else 0.0)
                        self.insub_lis_msg0[1] += 1.0

            if paid > 0:
                self.refund_obs.append((disc, 1 if ref else 0))
                if ref == 0:
                    self.user_buys[uid] += 1
                    self.user_disc_sum[uid] += disc
                    self.user_ref_disc[uid] = 0.6 * self.user_ref_disc[uid] + 0.4 * disc
                else:
                    self.user_refunds[uid] += 1
            if lis:
                self.user_listens[uid] += 1
                if in_sub_prev or (paid > 0 and ref == 0):
                    self.user_paid_listens[uid] += 1
                    self.user_last_paid_listen[uid] = w_prev
                elif tr:
                    self.user_trial_listen_w[uid] = w_prev

        self._compute_user_profiles()
        self.refit_parameters(obs['round'])

    def refit_parameters(self, round_num):
        prior_rates = {
            (0, 1): 0.015, (0, 2): 0.008, (0, 3): 0.005, (0, 4): 0.004,
            (1, 1): 0.22, (1, 2): 0.14, (1, 3): 0.048, (1, 4): 0.010,
            (2, 1): 0.36, (2, 2): 0.19, (2, 3): 0.068, (2, 4): 0.015,
        }
        for key, pr in prior_rates.items():
            b, n = self.org_strata[key]
            self.org_rate[key] = (b + 10.0 * pr) / (n + 10.0)

        # Active tier (1, 2) message lift
        w_sum = 0.0
        lift_sum = 0.0
        for t in (1, 2):
            for g in (2, 3, 4):
                b1, n1 = self.msg1_strata[(t, g)]
                if n1 >= 5.0:
                    r_m1 = b1 / n1
                    r_org = self.org_rate[(t, g)]
                    scale = (0.85 if t == 1 else 1.22) * (1.0 if g == 2 else (0.76 if g == 3 else 0.50))
                    lift_sum += n1 * ((r_m1 - r_org) / max(0.25, scale))
                    w_sum += n1
        if w_sum >= 20.0:
            raw_mlift = lift_sum / w_sum
            shr = min(0.92, w_sum / (w_sum + 65.0))
            self.msg0_lift = max(0.0, min(0.16, (1.0 - shr) * 0.042 + shr * raw_mlift))

        # Tier 0 causal message lift & discount slope
        b0_m1, n0_m1 = self.msg1_strata[(0, 4)]
        r0_org = self.org_rate[(0, 4)]
        if n0_m1 >= 50.0:
            self.t0_msg_lift = max(0.0, min(0.08, (b0_m1 / n0_m1) - r0_org))

        # Trial listen & post-trial conversion
        if self.live_trial_sent[1] >= 12.0:
            emp_tl = self.live_trial_sent[0] / self.live_trial_sent[1]
            w_tl = min(0.92, self.live_trial_sent[1] / (self.live_trial_sent[1] + 22.0))
            self.trial_listen_p = (1.0 - w_tl) * 0.50 + w_tl * max(0.05, min(0.92, emp_tl))
        elif self.has_hist_trials:
            self.trial_listen_p = 0.52

        b_pt1, n_pt1 = self.post_trial_obs[1]
        if n_pt1 >= 8.0:
            emp_pt1 = b_pt1 / n_pt1
            w_pt = min(0.94, n_pt1 / (n_pt1 + 15.0))
            self.trial_post_conv1 = max(0.004, min(0.55, (1.0 - w_pt) * 0.14 + w_pt * emp_pt1))
        b_pt2, n_pt2 = self.post_trial_obs[2]
        if n_pt2 >= 8.0:
            emp_pt2 = b_pt2 / n_pt2
            w_pt2 = min(0.90, n_pt2 / (n_pt2 + 18.0))
            self.trial_post_conv2 = max(0.002, min(0.30, (1.0 - w_pt2) * (0.28 * self.trial_post_conv1) + w_pt2 * emp_pt2))
        else:
            self.trial_post_conv2 = 0.28 * self.trial_post_conv1

        # Tier 0 historical discount slope
        b2_0, n2_0, tl2_0, ds2_0 = self.hist_m2_tier[0]
        if n2_0 >= 100.0:
            est_tr0 = (tl2_0 / max(0.22, 0.65 * self.trial_listen_p)) if tl2_0 > 0 else 0.0
            est_disc_n0 = max(30.0, n2_0 - min(0.55 * n2_0, est_tr0))
            r2_0 = b2_0 / est_disc_n0
            r1_0 = (b0_m1 / n0_m1) if n0_m1 >= 30.0 else r0_org
            md0 = max(5.0, ds2_0 / max(1.0, b2_0)) if b2_0 >= 5.0 else 8.5
            hist_s0 = max(0.0, (r2_0 - r1_0) / md0)
        else:
            hist_s0 = 0.003

        # Live Tier 0 discount slope update
        s0_d0 = self.live_disc_cell.get((0, 4, 0))
        r0_base = (s0_d0[0] / s0_d0[1]) if (s0_d0 and s0_d0[1] >= 15.0) else ((b0_m1 / n0_m1) if n0_m1 >= 30.0 else r0_org)
        w0_live = 0.0
        s0_live_acc = 0.0
        for db in (1, 2, 3):
            sd = self.live_disc_cell.get((0, 4, db))
            if sd and sd[1] >= 20.0:
                rd = sd[0] / sd[1]
                md = max(2.0, sd[2] / sd[1])
                s0_live_acc += sd[1] * max(0.0, (rd - r0_base) / md)
                w0_live += sd[1]
        if w0_live >= 25.0:
            lw0 = min(0.85, w0_live / (w0_live + 80.0))
            self.t0_disc_slope = lw0 * (s0_live_acc / w0_live) + (1.0 - lw0) * hist_s0
        else:
            self.t0_disc_slope = hist_s0

        # Active Tier (1, 2) discount slope
        b2_a = self.hist_m2_tier[1][0] + self.hist_m2_tier[2][0]
        n2_a = self.hist_m2_tier[1][1] + self.hist_m2_tier[2][1]
        tl2_a = self.hist_m2_tier[1][2] + self.hist_m2_tier[2][2]
        ds2_a = self.hist_m2_tier[1][3] + self.hist_m2_tier[2][3]
        hist_slope = None
        if n2_a >= 40.0:
            est_trials = (tl2_a / max(0.30, self.trial_listen_p)) if tl2_a > 0 else 0.0
            est_disc_sent = max(20.0, n2_a - min(0.65 * n2_a, est_trials))
            rate_disc = b2_a / est_disc_sent
            mean_d = max(4.5, ds2_a / max(1.0, b2_a)) if b2_a >= 5.0 else 8.5
            m1_b = sum(self.msg1_strata[(t, g)][0] for t in (1, 2) for g in (2, 3, 4))
            m1_n = sum(self.msg1_strata[(t, g)][1] for t in (1, 2) for g in (2, 3, 4))
            if m1_n >= 20.0:
                hist_slope = max(0.0, (rate_disc - (m1_b / m1_n)) / mean_d)

        live_w = 0.0
        live_s_acc = 0.0
        for t in (1, 2):
            for g in (2, 3, 4):
                s0 = self.live_disc_cell.get((t, g, 0))
                if s0 and s0[1] >= 10.0:
                    r0 = s0[0] / s0[1]
                    n0 = s0[1]
                else:
                    m1b, m1n = self.msg1_strata[(t, g)]
                    if m1n < 15.0:
                        continue
                    r0 = m1b / m1n
                    n0 = m1n
                for db in (1, 2, 3):
                    sd = self.live_disc_cell.get((t, g, db))
                    if sd and sd[1] >= 10.0:
                        rd = sd[0] / sd[1]
                        md = max(2.0, sd[2] / sd[1])
                        sl_cell = (rd - r0) / md
                        norm = (0.88 if t == 1 else 1.22) * (1.0 if g == 2 else (0.78 if g == 3 else 0.52))
                        wt = min(n0, sd[1])
                        live_s_acc += wt * (sl_cell / max(0.28, norm))
                        live_w += wt

        live_slope = max(0.0, live_s_acc / live_w) if live_w >= 18.0 else None
        if live_slope is not None and hist_slope is not None:
            lw = min(0.88, live_w / (live_w + 55.0))
            raw_ds = lw * live_slope + (1.0 - lw) * hist_slope
        elif live_slope is not None:
            lw = min(0.85, live_w / (live_w + 45.0))
            raw_ds = lw * live_slope + (1.0 - lw) * 0.015
        elif hist_slope is not None:
            raw_ds = 0.78 * hist_slope + 0.22 * 0.015
        else:
            raw_ds = 0.015
        self.disc_slope = max(0.0005, min(0.040, raw_ds * 1.15))

        if len(self.refund_obs) >= 20:
            n = len(self.refund_obs)
            md = sum(d for d, _ in self.refund_obs) / n
            mr = sum(r for _, r in self.refund_obs) / n
            cov = sum((d - md) * (r - mr) for d, r in self.refund_obs)
            var = sum((d - md) * (d - md) for d, _ in self.refund_obs)
            if var > 20.0:
                sl = max(0.0, min(0.035, cov / var))
                self.refund_slope = sl
                self.refund_base = max(0.008, min(0.25, mr - sl * md))
            else:
                self.refund_base = max(0.008, min(0.25, mr))

        if len(self.opt_obs) >= 30:
            base_rows = [x[3] for x in self.opt_obs if x[0] == 0 and x[2] == 0]
            if len(base_rows) >= 20:
                self.optout_base = max(0.005, min(0.15, sum(base_rows) / len(base_rows)))
            mm_rows = [x[3] for x in self.opt_obs if x[0] == 1]
            if len(mm_rows) >= 12:
                self.optout_mismatch = max(0.0, min(0.08, (sum(mm_rows) / len(mm_rows)) - self.optout_base))
            cs_rows = [x[3] for x in self.opt_obs if x[2] == 1]
            if len(cs_rows) >= 12:
                self.optout_consec = max(0.005, min(0.08, (sum(cs_rows) / len(cs_rows)) - self.optout_base))

        if self.sub_lis_all[1] >= 40.0:
            self.sub_listen_rate = max(0.15, min(0.88, self.sub_lis_all[0] / self.sub_lis_all[1]))
        if self.insub_lis_msg0[1] >= 20.0 and self.insub_lis_msg1[1] >= 12.0:
            r0_l = self.insub_lis_msg0[0] / self.insub_lis_msg0[1]
            r1_l = self.insub_lis_msg1[0] / self.insub_lis_msg1[1]
            self.insub_wakeup_lift = max(0.0, min(0.45, r1_l - r0_l))

        rc = self.live_theme_stats['upd_cont_backlog']
        rr = self.live_theme_stats['upd_rel_backlog']
        if rc[1] >= 20.0 and rr[1] >= 20.0:
            self.prefer_cont_on_backlog = ((rc[0] / rc[1]) > (rr[0] / rr[1]) + 0.01)

    def decide(self, obs):
        w = obs['round']
        if w == 1:
            self.ingest_round1_history(obs)
        else:
            self.ingest_live_events(obs)

        u0, u1 = obs['updates']
        r0, r1 = obs['rival_releases']
        l0, l1 = obs['latest']
        upds = (1 if u0 else 0, 1 if u1 else 0)
        rivs = (1 if r0 else 0, 1 if r1 else 0)
        lats = (l0, l1)
        self.prev_updates = upds
        self.prev_latest = lats

        # Immediate Round-1+ guardrail against pure zero-lift markets
        if self.msg0_lift < 0.015 and self.disc_slope < 0.006 and self.trial_post_conv1 < 0.042:
            self.prev_listeners = {row[0]: row for row in obs['listeners']}
            return {}

        rem_act = max(0, obs['rounds'] - w)
        rem_settle = 13 - w
        sub_weeks_here = min(4, rem_settle)
        has_post_sub = (w + 4 <= 12)

        disc_grid = (0, 2, 4, 6, 8, 10, 12, 14, 16, 19, 22)

        exp_d0 = 60 if w == 1 else 0
        exp_d6 = 60 if w == 1 else 0
        exp_d12 = 60 if w == 1 else 0
        probe_tr = 75 if (w == 1 and not self.has_hist_trials) else 0
        probe_backlog_cont = 35 if w <= 2 else 0

        trial_conf = 1.0 if (self.has_hist_trials or self.post_trial_obs[1][1] >= 15.0) else (0.78 if w >= 3 else 0.45)
        rev0_net = (1.0 - self.refund_base) * 2784.0

        batches_map = {}
        new_prev = {}

        for row in obs['listeners']:
            uid, s, last_listen, prog, sub_until, auth, contactable = row
            new_prev[uid] = row
            if not contactable or auth != 1:
                continue

            tier = self.user_tier[uid]
            alive = self.user_alive[uid]
            eng = self.user_eng[uid]
            psens = self.user_psens[uid]
            if alive < 0.14:
                continue

            gap = max(2, w - last_listen)
            paid_ll = self.user_last_paid_listen[uid]
            paid_gap = max(2, w - paid_ll) if paid_ll > -50 else 16
            lat = lats[s]
            upd = upds[s]
            riv = rivs[s]
            backlog = max(0, lat - prog)
            unread = 1 if backlog > 0 else 0
            consec = 1 if self.user_last_msg_w[uid] == w - 1 else 0
            in_sub = (sub_until >= w)

            auth_val = (22.0 + 155.0 * eng + 65.0 * min(3, self.user_buys[uid])) * (0.35 + 0.09 * rem_act)

            if in_sub:
                if sub_until == w and w <= 8 and tier >= 1 and not consec:
                    mtype = 'release' if (upd == 1 and backlog <= 2) else 'continue'
                    p_opt = min(0.45, self.optout_base + self.optout_insub)
                    r_rec1 = self.org_rate[(tier, 1)] * (0.65 + 0.70 * eng / max(0.15, 0.30 if tier == 1 else 0.55))
                    r_dorm = self.org_rate[(tier, self._gap_bin(paid_gap + 1))]
                    delta_renew = max(0.0, r_rec1 - r_dorm) * self.insub_wakeup_lift
                    ev_insub = delta_renew * rev0_net - self.insub_wakeup_lift * 45.0 - 38.0 - p_opt * auth_val
                    if ev_insub > 20.0:
                        batches_map.setdefault((mtype, False, 0), []).append(uid)
                continue

            gb = self._gap_bin(paid_gap if paid_gap <= 12 else max(gap, 6))
            base_stratum = self.org_rate[(tier, gb)]
            if tier == 0:
                ind_mult = pow(0.65, min(5, self.user_msgs_ignored[uid]))
            else:
                tier_norm = 0.38 if tier == 1 else 0.65
                ind_mult = max(0.30, min(1.85, eng / tier_norm))
            ctx_mult = (1.14 if (upd or unread) else 0.76) * (0.85 if riv else 1.0)

            tw = self.user_trial_listen_w[uid]
            if tw == w - 1:
                org_p = min(0.75, base_stratum * ind_mult * ctx_mult + self.trial_post_conv1 * (0.55 + 0.75 * eng))
            elif tw == w - 2:
                org_p = min(0.75, base_stratum * ind_mult * ctx_mult + self.trial_post_conv2 * (0.55 + 0.75 * eng))
            else:
                org_p = min(0.75, max(0.0, base_stratum * ind_mult * ctx_mult))

            gb_next = self._gap_bin(min(16, paid_gap + 1))
            org_next_w = min(0.60, self.org_rate[(tier, gb_next)] * ind_mult)
            n_cover_future = min(3, max(0, 12 - w))
            p_pull_forward = 1.0 - pow(1.0 - org_next_w, n_cover_future)

            p_lis_sub = min(0.92, max(0.12, self.sub_listen_rate * (0.55 + 0.75 * eng) * (1.10 if unread else 0.82)))
            if has_post_sub:
                r_after_sub = min(0.65, self.org_rate[(max(1, tier), 1)] * ind_mult * 0.75)
                v_after_sub = r_after_sub * (rev0_net - 2.2 * p_lis_sub * 45.0)
            else:
                v_after_sub = 0.0

            v_inc_sub = v_after_sub - p_pull_forward * (rev0_net - 2.0 * p_lis_sub * 45.0) - sub_weeks_here * p_lis_sub * 45.0

            if upd == 0:
                mtype = 'continue'
                good_theme = (unread == 1)
            else:
                if backlog >= 3 and self.prefer_cont_on_backlog:
                    mtype = 'continue'
                elif backlog >= 3 and probe_backlog_cont > 0 and (uid & 1) == 0:
                    mtype = 'continue'
                    probe_backlog_cont -= 1
                else:
                    mtype = 'release'
                good_theme = True

            t_bonus = self.theme_match_bonus if good_theme else self.theme_mismatch_pen
            p_opt = min(0.45, self.optout_base + (self.optout_consec if consec else 0.0))
            opt_cost = p_opt * auth_val

            gap_decay = pow(0.86, max(0, min(6, gap - 2)))
            consec_mult = 0.58 if consec else 1.0

            best_ev = 12.0
            best_choice = None

            ref_d_mem = self.user_ref_disc[uid]
            # S-curve / propensity attenuation on extreme flat tail
            prop_curve = 0.55 + 0.45 * min(1.65, math.sqrt(max(0.0005, org_p) / 0.030))

            for d in disc_grid:
                eff_d = max(0.0, d - 0.18 * ref_d_mem) if ref_d_mem > 0 else float(d)
                if tier == 0:
                    ign_pen = pow(0.62, min(5, self.user_msgs_ignored[uid]))
                    lift = (self.t0_msg_lift + 0.35 * t_bonus + self.t0_disc_slope * eff_d) * ign_pen * consec_mult
                else:
                    lift = (self.msg0_lift * (0.45 + 0.90 * eng) + t_bonus * alive + self.disc_slope * eff_d * alive * (0.40 + 0.90 * psens)) * gap_decay * prop_curve * consec_mult
                if riv:
                    lift *= 0.85
                lift = max(0.0, lift)
                p_buy = min(0.90, org_p + lift)

                p_ref = min(0.65, self.refund_base + self.refund_slope * d)
                rev_d = (1.0 - p_ref) * (29 - d) * 96.0

                ev_d = (p_buy * rev_d - org_p * rev0_net) + (p_buy - org_p) * v_inc_sub - 38.0 - opt_cost
                if ev_d > best_ev:
                    best_ev = ev_d
                    best_choice = (mtype, False, d)

            if gap >= 3 and tier >= 1 and rem_settle >= 2:
                p_tl = min(0.95, max(0.08, self.trial_listen_p * (0.55 + 0.72 * eng) * (0.90 if riv else 1.0)))
                pt_conv1 = min(0.70, max(0.0, self.trial_post_conv1 * (0.55 + 0.80 * eng)))
                pt_conv2 = min(0.50, max(0.0, self.trial_post_conv2 * (0.55 + 0.80 * eng))) if rem_settle >= 3 else 0.0
                p_post_total = p_tl * min(0.80, pt_conv1 + (1.0 - pt_conv1) * pt_conv2)

                followup_val = 0.0
                if w + 2 <= 8 and self.msg0_lift > 0.02:
                    followup_val = p_tl * (1.0 - pt_conv1) * 0.05 * rev0_net

                sub_w_next = min(4, max(1, rem_settle - 1))
                net_sub_val_next = rev0_net - sub_w_next * p_lis_sub * 45.0 + (0.5 * v_after_sub if (w + 5 <= 12) else 0.0)
                base_no_trial = (org_p + (1.0 - org_p) * org_next_w * 0.75) * net_sub_val_next

                ev_tr = trial_conf * ((p_post_total * net_sub_val_next + followup_val) - base_no_trial - p_tl * 45.0) - 165.0 - 38.0 - opt_cost
                if ev_tr > best_ev:
                    best_ev = ev_tr
                    best_choice = (mtype, True, 0)

            if w == 1 and tier >= 1 and not consec and eng >= 0.25:
                if probe_tr > 0 and gap >= 3 and best_choice is None:
                    best_choice = (mtype, True, 0)
                    probe_tr -= 1
                elif (uid % 13) == 0:
                    if exp_d0 > 0:
                        best_choice = (mtype, False, 0)
                        exp_d0 -= 1
                    elif exp_d6 > 0:
                        best_choice = (mtype, False, 6)
                        exp_d6 -= 1
                    elif exp_d12 > 0:
                        best_choice = (mtype, False, 12)
                        exp_d12 -= 1

            if best_choice is not None:
                batches_map.setdefault(best_choice, []).append(uid)

        self.prev_listeners = new_prev

        batches = []
        for (mtype, trial, disc), ids in batches_map.items():
            if not ids:
                continue
            b = {'ids': ids}
            if mtype != 'continue':
                b['message'] = mtype
            if trial:
                b['trial'] = True
            if disc != 0:
                b['discount_yuan'] = int(disc)
            batches.append(b)

        return {'batches': batches} if batches else {}


_MODEL = None


def decide(observation):
    global _MODEL
    if _MODEL is None or observation.get('round') == 1:
        _MODEL = _OnlineModel()
    return _MODEL.decide(observation)
