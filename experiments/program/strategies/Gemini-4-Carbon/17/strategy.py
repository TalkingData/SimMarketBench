import math

ZONES = ('residential', 'business', 'hub')
SLOTS = ('morning', 'midday', 'evening')


def _clip(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def _sig(x):
    if x >= 0.0:
        if x > 40.0:
            return 1.0
        return 1.0 / (1.0 + math.exp(-x))
    else:
        if x < -40.0:
            return 0.0
        z = math.exp(x)
        return z / (1.0 + z)


CANON_OPEN = {
    ('residential', 'morning'): 4400.0, ('business', 'morning'): 1650.0, ('hub', 'morning'): 2800.0,
    ('residential', 'midday'): 2050.0,  ('business', 'midday'): 3400.0,  ('hub', 'midday'): 2800.0,
    ('residential', 'evening'): 2400.0, ('business', 'evening'): 4550.0, ('hub', 'evening'): 3400.0,
}


class RideHailingStrategy:
    def __init__(self):
        self.reset()

    def reset(self):
        self.prev_obs = None
        self.prev_offers = None
        self.history = []
        self.handover_board = None

        self.open_base = dict(CANON_OPEN)
        self.open_obs_w = {(z, s): 0.0 for z in ZONES for s in SLOTS}
        self.open_scale = 1.0

        self.notice_dem_mult = {
            'routine': 1.0,
            'metro_service_change': 1.25,
            'rail_arrivals': 1.33,
            'roadworks': 0.97,
        }
        self.notice_spd_mult = {
            'routine': 1.0,
            'metro_service_change': 0.96,
            'rail_arrivals': 0.95,
            'roadworks': 0.74,
        }
        self.notice_logit_r = {
            'routine': 0.0,
            'metro_service_change': 0.20,
            'rail_arrivals': 0.20,
            'roadworks': 0.0,
        }

        self.lr0_global = -0.55
        self.ld0_global = -0.25
        self.lr0_off = {(z, s): 0.0 for z in ZONES for s in SLOTS}
        self.ld0_off = {(z, s): 0.0 for z in ZONES for s in SLOTS}

        self.beta_c = 0.0025
        self.beta_rc = 0.0020
        self.beta_b = 0.0025
        self.beta_rb = 0.0020
        self.cross_beta = 0.0014

        self.driver_cap = 2.05
        self.match_smooth = 0.88
        self.hard_cap_weight = 0.0
        self.bonus_redeem_gamma = 1.22
        self.cand_scale = {(z, s): 1.0 for z in ZONES for s in SLOTS}
        self.cand_scale_w = {(z, s): 0.0 for z in ZONES for s in SLOTS}
        self.global_cand_scale = 1.0

        self.dest_probs = [
            [[0.19, 0.59, 0.22], [0.17, 0.63, 0.20], [0.27, 0.53, 0.20]],
            [[0.34, 0.41, 0.25], [0.30, 0.45, 0.25], [0.33, 0.43, 0.24]],
            [[0.57, 0.21, 0.22], [0.63, 0.17, 0.20], [0.57, 0.23, 0.20]],
        ]
        self.cancel_c0 = 0.028
        self.cancel_c1 = 0.023
        self.eta_base = 2.9
        self.eta_util_k = 5.1
        self.eta_dens_k = 165.0

    def _calibrate_day1_from_handover(self, obs):
        self.handover_board = {(r['zone'], r['slot']): r for r in obs['board']}
        cap_ests = []
        for (z, s), r in self.handover_board.items():
            req = r['recent_requests']
            comp = r['recent_completed']
            canc = r['recent_cancelled']
            onl = max(1, r['recent_online'])
            matched = comp + canc
            unm = max(0, req - matched)
            if req > 30 and unm >= 0.05 * req:
                lo, hi = 0.85, 4.8
                for _ in range(16):
                    mid = 0.5 * (lo + hi)
                    s_eff = mid * onl
                    pred_m = s_eff * (1.0 - math.exp(-req / max(1.0, self.match_smooth * s_eff)))
                    if pred_m < matched:
                        lo = mid
                    else:
                        hi = mid
                cap_ests.append(0.5 * (lo + hi))
        if cap_ests:
            med_cap = sorted(cap_ests)[len(cap_ests) // 2]
            self.driver_cap = _clip(0.20 * self.driver_cap + 0.80 * med_cap, 1.0, 4.5)

    def _pred_matched(self, req, s_eff):
        if req <= 0.0:
            return 0.0
        m_smooth = s_eff * (1.0 - math.exp(-req / max(1.0, self.match_smooth * s_eff)))
        if m_smooth > req:
            m_smooth = req
        if self.hard_cap_weight <= 0.01:
            return m_smooth
        m_hard = req if req < s_eff else s_eff
        return (1.0 - self.hard_cap_weight) * m_smooth + self.hard_cap_weight * m_hard

    def _update_models(self):
        if not self.history:
            return

        open_ratios = []
        cand_ratios = []
        gamma_ests = []
        for obs_t, off_t, rec_t in self.history:
            bmap = {(r['zone'], r['slot']): r for r in obs_t['board']}
            for c in rec_t['cells']:
                z, s = c['zone'], c['slot']
                br = bmap[(z, s)]
                off = off_t.get((z, s), {'coupon_fen': 0, 'bonus_fen': 0})
                cf = off['coupon_fen'] if c['coupon_approved'] > 0 else 0
                bf = off['bonus_fen'] if c['bonus_approved'] > 0 else 0

                si_f = max(0.3, br['search_index'] / 100.0) * self.notice_dem_mult.get(br['notice'], 1.0)
                if cf > 0 and c['coupon_approved'] > 0:
                    if 15 < c['coupon_reached'] < c['coupon_approved']:
                        norm_open = c['coupon_reached'] / si_f
                        w = self.open_obs_w[(z, s)]
                        self.open_base[(z, s)] = norm_open if w == 0.0 else (w * self.open_base[(z, s)] + 2.0 * norm_open) / (w + 2.0)
                        self.open_obs_w[(z, s)] = w + 2.0
                        open_ratios.append(norm_open / CANON_OPEN[(z, s)])
                    elif c['coupon_reached'] / si_f > self.open_base[(z, s)]:
                        self.open_base[(z, s)] = max(self.open_base[(z, s)], c['coupon_reached'] / si_f)

                dp = max(100.0, float(br['driver_plans']))
                if bf > 0 and c['bonus_approved'] > 0:
                    if 15 < c['bonus_reached'] < c['bonus_approved']:
                        ratio = c['bonus_reached'] / dp
                        w = self.cand_scale_w[(z, s)]
                        self.cand_scale[(z, s)] = _clip(ratio if w == 0.0 else (w * self.cand_scale[(z, s)] + 2.0 * ratio) / (w + 2.0), 0.45, 2.2)
                        self.cand_scale_w[(z, s)] = w + 2.0
                        cand_ratios.append(ratio)
                        if c['online'] >= 25 and c['completed'] >= 15:
                            lam = c['completed'] / c['online']
                            p_ge1_obs = _clip(c['bonus_count'] / c['online'], 0.05, 0.992)
                            if lam > 0.15:
                                g_est = -math.log(1.0 - p_ge1_obs) / lam
                                gamma_ests.append(_clip(g_est, 0.65, 3.20))
                    elif c['bonus_reached'] / dp > self.cand_scale[(z, s)]:
                        self.cand_scale[(z, s)] = _clip(c['bonus_reached'] / dp, 0.45, 2.2)

        if open_ratios:
            open_ratios.sort()
            self.open_scale = _clip(open_ratios[len(open_ratios) // 2], 0.40, 2.20)
        if cand_ratios:
            cand_ratios.sort()
            self.global_cand_scale = _clip(cand_ratios[len(cand_ratios) // 2], 0.55, 1.80)
            for k in self.cand_scale:
                if self.cand_scale_w[k] == 0.0:
                    self.cand_scale[k] = self.global_cand_scale
        if gamma_ests:
            self.bonus_redeem_gamma = _clip(0.25 * self.bonus_redeem_gamma + 0.75 * (sum(gamma_ests) / len(gamma_ests)), 0.75, 3.00)

        # 2. Fit driver_cap, hard_cap_weight, and roadworks speed multiplier
        all_m_samples = []
        for obs_t, off_t, rec_t in self.history:
            bmap = {(r['zone'], r['slot']): r for r in obs_t['board']}
            for c in rec_t['cells']:
                req = c['requests']
                matched = req - c['unmatched']
                onl = max(1, c['online'])
                notice = bmap[(c['zone'], c['slot'])]['notice']
                if req >= 25:
                    all_m_samples.append((req, matched, onl, notice, c['unmatched']))

        unm_samples = [x for x in all_m_samples if x[4] > 2 or x[1] / x[2] > 0.80 * self.driver_cap]
        if unm_samples:
            best_cap = self.driver_cap
            best_hcw = self.hard_cap_weight
            best_loss = 1e18
            rw_m = self.notice_spd_mult['roadworks']
            for hcw in (0.0, 0.5, 1.0):
                for cap_i in range(95, 431, 5):
                    cap_c = cap_i * 0.01
                    loss = 8.0 * ((cap_c - 2.05) ** 2) + 2.0 * (hcw * hcw)
                    for req, matched, onl, notice, unm in all_m_samples:
                        ns = rw_m if notice == 'roadworks' else self.notice_spd_mult.get(notice, 1.0)
                        s_eff = onl * cap_c * ns
                        ms = min(float(req), s_eff * (1.0 - math.exp(-req / max(1.0, self.match_smooth * s_eff))))
                        mh = min(float(req), s_eff)
                        pred_m = (1.0 - hcw) * ms + hcw * mh
                        w_u = 3.5 if unm >= 0.03 * req else 0.8
                        err = (pred_m - matched) / max(20.0, float(req))
                        loss += w_u * 300.0 * err * err
                    if loss < best_loss:
                        best_loss = loss
                        best_cap = cap_c
                        best_hcw = hcw
            self.driver_cap = best_cap
            self.hard_cap_weight = best_hcw

            rw_samples = [x for x in unm_samples if x[3] == 'roadworks' and x[4] >= 5]
            if rw_samples:
                best_rw = rw_m
                best_rw_loss = 1e18
                for rw_i in range(52, 96, 3):
                    rw_c = rw_i * 0.01
                    loss = 6.0 * ((rw_c - 0.74) ** 2)
                    for req, matched, onl, notice, unm in rw_samples:
                        s_eff = onl * self.driver_cap * rw_c
                        pred_m = self._pred_matched(float(req), s_eff)
                        err = (pred_m - matched) / max(20.0, float(req))
                        loss += 500.0 * err * err
                    if loss < best_rw_loss:
                        best_rw_loss = loss
                        best_rw = rw_c
                self.notice_spd_mult['roadworks'] = best_rw

        # 3. Fit pickup ETA model & cancellation curve from observed mean_pickup_minutes
        eta_pts = []
        canc_pts = []
        for obs_t, off_t, rec_t in self.history:
            bmap = {(r['zone'], r['slot']): r for r in obs_t['board']}
            for c in rec_t['cells']:
                matched = c['requests'] - c['unmatched']
                if matched >= 25 and c['mean_pickup_minutes'] > 0:
                    onl = max(1, c['online'])
                    ns = self.notice_spd_mult.get(bmap[(c['zone'], c['slot'])]['notice'], 1.0)
                    util = matched / max(1.0, onl * self.driver_cap * ns)
                    eta_pts.append((c['mean_pickup_minutes'] * ns, util, onl))
                    canc_pts.append((c['cancelled'] / matched, c['mean_pickup_minutes']))
        if len(eta_pts) >= 5:
            # Fit eta*ns - 165/sqrt(onl) ~= eta_base + eta_util_k * util^1.45
            sx = sy = sxx = sxy = 0.0
            for et_ns, util, onl in eta_pts:
                x = util ** 1.45
                y = max(1.0, et_ns - self.eta_dens_k / math.sqrt(max(20.0, float(onl))))
                sx += x; sy += y; sxx += x * x; sxy += x * y
            np_w = 3.0
            sx += np_w * 0.5; sy += np_w * (2.9 + 5.1 * 0.5)
            sxx += np_w * 0.35; sxy += np_w * (0.5 * (2.9 + 5.1 * 0.5) + 5.1 * 0.1)
            nt = len(eta_pts) + np_w
            den = nt * sxx - sx * sx
            if den > 1e-6:
                self.eta_util_k = _clip((nt * sxy - sx * sy) / den, 1.5, 11.0)
                self.eta_base = _clip((sy - self.eta_util_k * sx) / nt, 1.5, 6.0)
        if len(canc_pts) >= 4:
            s_x = s_y = s_xx = s_xy = 0.0
            for cr, eta in canc_pts:
                x = max(0.0, eta - 3.2)
                s_x += x; s_y += cr; s_xx += x * x; s_xy += x * cr
            n_p = 3.0
            s_x += n_p * 2.0; s_y += n_p * (0.028 + 0.023 * 2.0)
            s_xx += n_p * 5.0; s_xy += n_p * (2.0 * (0.028 + 0.023 * 2.0) + 0.023 * 1.0)
            n_tot = len(canc_pts) + n_p
            denom = n_tot * s_xx - s_x * s_x
            if denom > 1e-6:
                self.cancel_c1 = _clip((n_tot * s_xy - s_x * s_y) / denom, 0.002, 0.08)
                self.cancel_c0 = _clip((s_y - self.cancel_c1 * s_x) / n_tot, 0.005, 0.22)

        # 4. Unconfounded Rider Conversion Fit
        r_rows = []
        n_days = len(self.history)
        for d_idx, (obs_t, off_t, rec_t) in enumerate(self.history):
            recency_w = 0.72 + 0.28 * ((d_idx + 1) / n_days)
            bmap = {(r['zone'], r['slot']): r for r in obs_t['board']}
            for c in rec_t['cells']:
                z, s = c['zone'], c['slot']
                br = bmap[(z, s)]
                off = off_t.get((z, s), {'coupon_fen': 0, 'bonus_fen': 0})
                cf = off['coupon_fen'] if c['coupon_approved'] > 0 else 0
                rc = br['rival_coupon_fen']
                notice = br['notice']
                si_f = max(0.3, br['search_index'] / 100.0) * self.notice_dem_mult.get(notice, 1.0)
                exact_M = float(c['coupon_reached']) if (cf > 0 and 15 < c['coupon_reached'] < c['coupon_approved']) else None
                has_verified_M = (exact_M is not None) or (self.open_obs_w[(z, s)] > 0.0)
                p_robs = None
                if cf > 0 and c['coupon_reached'] >= 25 and c['completed'] >= 15 and c['requests'] > 0:
                    fulfill = c['completed'] / c['requests']
                    if fulfill >= 0.15:
                        p_robs = _clip((c['coupon_count'] / c['coupon_reached']) / fulfill, 0.005, 0.995)
                r_rows.append((z, s, cf, rc, notice, si_f, exact_M, has_verified_M, c['coupon_reached'], c['requests'], p_robs, recency_w))

        for _it in range(6):
            best_lr0 = self.lr0_global
            best_err = 1e18
            for l_i in range(-210, 131, 4):
                l0 = l_i * 0.01
                err = (0.7 / max(1.0, 0.5 * n_days)) * ((l0 + 0.55) ** 2)
                for z, s, cf, rc, notice, si_f, exact_M, has_vM, r_c, req, p_robs, rw in r_rows:
                    base_l = l0 + self.lr0_off[(z, s)] - self.beta_rc * rc + self.notice_logit_r.get(notice, 0.0)
                    p0 = _sig(base_l)
                    p1 = _sig(base_l + self.beta_c * cf) if cf > 0 else p0
                    if p_robs is not None:
                        err += rw * 90.0 * ((p1 - p_robs) ** 2)
                    if has_vM:
                        M_use = exact_M if exact_M is not None else self.open_base[(z, s)] * si_f
                        pred_req = max(0.0, M_use - r_c) * p0 + r_c * p1
                        rel_e = (pred_req - req) / max(35.0, float(req))
                        err += rw * 24.0 * rel_e * rel_e
                if err < best_err:
                    best_err = err
                    best_lr0 = l0
            self.lr0_global = best_lr0

            best_bc = self.beta_c
            best_err = 1e18
            for bc_i in range(0, 56, 1):
                bc = bc_i * 0.0001
                err = (16000.0 / max(1.0, 0.65 * n_days)) * ((bc - 0.0024) ** 2)
                for z, s, cf, rc, notice, si_f, exact_M, has_vM, r_c, req, p_robs, rw in r_rows:
                    base_l = self.lr0_global + self.lr0_off[(z, s)] - self.beta_rc * rc + self.notice_logit_r.get(notice, 0.0)
                    p0 = _sig(base_l)
                    p1 = _sig(base_l + bc * cf) if cf > 0 else p0
                    if p_robs is not None:
                        err += rw * 110.0 * ((p1 - p_robs) ** 2)
                    if has_vM:
                        M_use = exact_M if exact_M is not None else self.open_base[(z, s)] * si_f
                        pred_req = max(0.0, M_use - r_c) * p0 + r_c * p1
                        rel_e = (pred_req - req) / max(35.0, float(req))
                        err += rw * 24.0 * rel_e * rel_e
                if err < best_err:
                    best_err = err
                    best_bc = bc
            self.beta_c = best_bc

            best_brc = self.beta_rc
            best_err = 1e18
            for brc_i in range(0, 50, 2):
                brc = brc_i * 0.0001
                err = 60000.0 * ((brc - 0.80 * self.beta_c) ** 2)
                for z, s, cf, rc, notice, si_f, exact_M, has_vM, r_c, req, p_robs, rw in r_rows:
                    base_l = self.lr0_global + self.lr0_off[(z, s)] - brc * rc + self.notice_logit_r.get(notice, 0.0)
                    p0 = _sig(base_l)
                    p1 = _sig(base_l + self.beta_c * cf) if cf > 0 else p0
                    if p_robs is not None:
                        err += rw * 80.0 * ((p1 - p_robs) ** 2)
                    if has_vM:
                        M_use = exact_M if exact_M is not None else self.open_base[(z, s)] * si_f
                        pred_req = max(0.0, M_use - r_c) * p0 + r_c * p1
                        rel_e = (pred_req - req) / max(35.0, float(req))
                        err += rw * 22.0 * rel_e * rel_e
                if err < best_err:
                    best_err = err
                    best_brc = brc
            self.beta_rc = best_brc

        for z in ZONES:
            for s in SLOTS:
                if self.open_obs_w[(z, s)] == 0.0:
                    imps = []
                    for rz, rs, cf, rc, notice, si_f, exact_M, has_vM, r_c, req, p_robs, rw in r_rows:
                        if rz == z and rs == s:
                            base_l = self.lr0_global - self.beta_rc * rc + self.notice_logit_r.get(notice, 0.0)
                            p0 = _sig(base_l)
                            p1 = _sig(base_l + self.beta_c * cf) if cf > 0 else p0
                            m_imp = max(float(r_c), (req - r_c * (p1 - p0)) / max(0.04, p0))
                            imps.append(m_imp / si_f)
                    prior_m = CANON_OPEN[(z, s)] * self.open_scale
                    if imps:
                        avg_m = sum(imps[-3:]) / len(imps[-3:])
                        self.open_base[(z, s)] = _clip(0.25 * prior_m + 0.75 * avg_m, 300.0, 16000.0)
                    else:
                        self.open_base[(z, s)] = prior_m
                else:
                    c_rows = [row for row in r_rows if row[0] == z and row[1] == s]
                    best_off = 0.0
                    best_e = 1e18
                    for o_i in range(-30, 31, 3):
                        off_v = o_i * 0.01
                        e = 14.0 * off_v * off_v
                        for _, _, cf, rc, notice, si_f, exact_M, has_vM, r_c, req, p_robs, rw in c_rows:
                            bl = self.lr0_global + off_v - self.beta_rc * rc + self.notice_logit_r.get(notice, 0.0)
                            p0 = _sig(bl)
                            p1 = _sig(bl + self.beta_c * cf) if cf > 0 else p0
                            if p_robs is not None:
                                e += rw * 50.0 * ((p1 - p_robs) ** 2)
                            M_u = exact_M if exact_M is not None else self.open_base[(z, s)] * si_f
                            pe = ((max(0.0, M_u - r_c) * p0 + r_c * p1) - req) / max(35.0, float(req))
                            e += rw * 15.0 * pe * pe
                        if e < best_e:
                            best_e = e
                            best_off = off_v
                    self.lr0_off[(z, s)] = best_off

        # 5. Unconfounded Driver Participation Fit
        d_rows = []
        for d_idx, (obs_t, off_t, rec_t) in enumerate(self.history):
            recency_w = 0.72 + 0.28 * ((d_idx + 1) / n_days)
            bmap = {(r['zone'], r['slot']): r for r in obs_t['board']}
            for c in rec_t['cells']:
                z, s = c['zone'], c['slot']
                br = bmap[(z, s)]
                off = off_t.get((z, s), {'coupon_fen': 0, 'bonus_fen': 0})
                bf = off['bonus_fen'] if c['bonus_approved'] > 0 else 0
                rb = br['rival_bonus_fen']
                dp = max(100.0, float(br['driver_plans']))
                exact_Md = float(c['bonus_reached']) if (bf > 0 and 15 < c['bonus_reached'] < c['bonus_approved']) else None
                has_vMd = (exact_Md is not None) or (self.cand_scale_w[(z, s)] > 0.0)
                pd_obs = None
                pd_w = 0.0
                if exact_Md is not None and exact_Md >= 25:
                    pd_obs = _clip(c['online'] / exact_Md, 0.005, 0.995)
                    pd_w = 100.0
                elif bf > 0 and c['bonus_reached'] >= 25 and c['online'] > 0 and c['completed'] >= 15:
                    p_ge1 = 1.0 - math.exp(-self.bonus_redeem_gamma * (c['completed'] / c['online']))
                    if p_ge1 >= 0.22:
                        pd_obs = _clip((c['bonus_count'] / c['bonus_reached']) / p_ge1, 0.005, 0.995)
                        pd_w = 60.0
                d_rows.append((z, s, bf, rb, dp, exact_Md, has_vMd, c['bonus_reached'], c['online'], pd_obs, pd_w, recency_w))

        for _it in range(5):
            best_ld0 = self.ld0_global
            best_err = 1e18
            for ld_i in range(-180, 151, 4):
                ld = ld_i * 0.01
                err = (0.7 / max(1.0, 0.5 * n_days)) * ((ld + 0.25) ** 2)
                for z, s, bf, rb, dp, exact_Md, has_vMd, r_b, onl, pd_obs, pd_w, rw in d_rows:
                    base_l = ld - self.beta_rb * rb
                    pd0 = _sig(base_l)
                    pd1 = _sig(base_l + self.beta_b * bf) if bf > 0 else pd0
                    if pd_obs is not None:
                        err += rw * pd_w * ((pd1 - pd_obs) ** 2)
                    if has_vMd:
                        Md = exact_Md if exact_Md is not None else max(float(r_b), dp * self.cand_scale[(z, s)])
                        pred_onl = max(0.0, Md - r_b) * pd0 + r_b * pd1
                        rel_e = (pred_onl - onl) / max(25.0, float(onl))
                        err += rw * (25.0 if exact_Md is not None else 8.0) * rel_e * rel_e
                if err < best_err:
                    best_err = err
                    best_ld0 = ld
            self.ld0_global = best_ld0

            best_bb = self.beta_b
            best_err = 1e18
            for bb_i in range(0, 56, 1):
                bb = bb_i * 0.0001
                err = (16000.0 / max(1.0, 0.65 * n_days)) * ((bb - 0.0025) ** 2)
                for z, s, bf, rb, dp, exact_Md, has_vMd, r_b, onl, pd_obs, pd_w, rw in d_rows:
                    base_l = self.ld0_global - self.beta_rb * rb
                    pd0 = _sig(base_l)
                    pd1 = _sig(base_l + bb * bf) if bf > 0 else pd0
                    if pd_obs is not None:
                        err += rw * (pd_w * 1.15) * ((pd1 - pd_obs) ** 2)
                    if has_vMd:
                        Md = exact_Md if exact_Md is not None else max(float(r_b), dp * self.cand_scale[(z, s)])
                        pred_onl = max(0.0, Md - r_b) * pd0 + r_b * pd1
                        rel_e = (pred_onl - onl) / max(25.0, float(onl))
                        err += rw * (25.0 if exact_Md is not None else 8.0) * rel_e * rel_e
                if err < best_err:
                    best_err = err
                    best_bb = bb
            self.beta_b = best_bb

            best_brb = self.beta_rb
            best_err = 1e18
            for brb_i in range(0, 50, 2):
                brb = brb_i * 0.0001
                err = 60000.0 * ((brb - 0.80 * self.beta_b) ** 2)
                for z, s, bf, rb, dp, exact_Md, has_vMd, r_b, onl, pd_obs, pd_w, rw in d_rows:
                    base_l = self.ld0_global - brb * rb
                    pd0 = _sig(base_l)
                    pd1 = _sig(base_l + self.beta_b * bf) if bf > 0 else pd0
                    if pd_obs is not None:
                        err += rw * pd_w * ((pd1 - pd_obs) ** 2)
                    if has_vMd:
                        Md = exact_Md if exact_Md is not None else max(float(r_b), dp * self.cand_scale[(z, s)])
                        pred_onl = max(0.0, Md - r_b) * pd0 + r_b * pd1
                        rel_e = (pred_onl - onl) / max(25.0, float(onl))
                        err += rw * (22.0 if exact_Md is not None else 8.0) * rel_e * rel_e
                if err < best_err:
                    best_err = err
                    best_brb = brb
            self.beta_rb = best_brb

        for z in ZONES:
            for s in SLOTS:
                if self.cand_scale_w[(z, s)] == 0.0:
                    imps = []
                    for rz, rs, bf, rb, dp, exact_Md, has_vMd, r_b, onl, pd_obs, pd_w, rw in d_rows:
                        if rz == z and rs == s:
                            bl = self.ld0_global - self.beta_rb * rb
                            pd0 = _sig(bl)
                            pd1 = _sig(bl + self.beta_b * bf) if bf > 0 else pd0
                            md_imp = max(float(r_b), (onl - r_b * (pd1 - pd0)) / max(0.06, pd0))
                            imps.append(md_imp / dp)
                    if imps:
                        avg_cs = sum(imps[-3:]) / len(imps[-3:])
                        self.cand_scale[(z, s)] = _clip(0.35 * self.global_cand_scale + 0.65 * avg_cs, 0.50, 1.90)

    def _eval_cell_supply_match(self, req, req_r, r_c, cf, online, r_b, on_r, bf, ns):
        if req <= 0.1:
            return 0.0, 0.0, 0.0
        eff_cap = online * self.driver_cap * ns
        matched = self._pred_matched(req, eff_cap)
        util = matched / max(1.0, eff_cap)
        eta = (self.eta_base + self.eta_util_k * (util ** 1.45) + self.eta_dens_k / math.sqrt(max(20.0, online))) / ns
        c_prob = _clip(self.cancel_c0 + self.cancel_c1 * max(0.0, eta - 3.2), 0.015, 0.52)
        completed = matched * (1.0 - c_prob)

        c_cost = 0.0
        if r_c > 0.0 and completed > 0.0 and cf > 0:
            c_red = completed * (req_r / req)
            if c_red > r_c:
                c_red = r_c
            if c_red > completed:
                c_red = completed
            c_cost = c_red * cf

        b_cost = 0.0
        if on_r > 0.0 and completed > 0.0 and bf > 0:
            p_ge1 = 1.0 - math.exp(-self.bonus_redeem_gamma * (completed / max(1.0, online)))
            b_red = on_r * p_ge1
            if b_red > r_b:
                b_red = r_b
            if b_red > completed:
                b_red = completed
            b_cost = b_red * bf

        return completed, c_cost, b_cost

    def _prepare_day_cache(self, board_map):
        cache = {}
        tot_plans_m = sum(board_map[(z, 'morning')]['driver_plans'] for z in ZONES)
        scale_carry = max(0.35, tot_plans_m / 5700.0)
        init_carry = [2350.0 * scale_carry, 1900.0 * scale_carry, 1650.0 * scale_carry]
        if self.history:
            last_rec = self.history[-1][2]
            ev_arr = {c['zone']: float(c['arrivals']) for c in last_rec.get('cells', ()) if c.get('slot') == 'evening'}
            tot_arr = sum(ev_arr.values())
            if tot_arr > 50.0:
                tot_pool = sum(init_carry)
                for zi, z in enumerate(ZONES):
                    share = 0.60 * (ev_arr.get(z, 0.0) / tot_arr) + 0.40 * (init_carry[zi] / tot_pool)
                    init_carry[zi] = tot_pool * share
        for si, s in enumerate(SLOTS):
            for zi, z in enumerate(ZONES):
                br = board_map[(z, s)]
                notice = br['notice']
                si_f = max(0.3, br['search_index'] / 100.0) * self.notice_dem_mult.get(notice, 1.0)
                openers = self.open_base[(z, s)] * si_f
                # Blend slightly with recent_requests anchor if recent_requests had no coupon
                base_lr = self.lr0_global + self.lr0_off[(z, s)] - self.beta_rc * br['rival_coupon_fen'] + self.notice_logit_r.get(notice, 0.0)
                pr0 = _sig(base_lr)
                base_ld = self.ld0_global + self.ld0_off[(z, s)] - self.beta_rb * br['rival_bonus_fen']
                pd0 = _sig(base_ld)
                cache[(si, zi)] = {
                    'dp': float(br['driver_plans']),
                    'rb': float(br['rival_bonus_fen']),
                    'openers': openers,
                    'pr0': pr0,
                    'base_lr': base_lr,
                    'pd0': pd0,
                    'base_ld': base_ld,
                    'ns': self.notice_spd_mult.get(notice, 1.0),
                    'cs': _clip(self.cand_scale[(z, s)], 0.60, 1.55),
                }
        return init_carry, cache

    def _sim_from_slot(self, start_si, carry_in, cache, offers_grid):
        carry = [carry_in[0], carry_in[1], carry_in[2]]
        tot_comp = 0.0
        tot_spend = 0.0
        for si in range(start_si, 3):
            slot_off = offers_grid[si]
            attract = [0.0, 0.0, 0.0]
            for zi in range(3):
                cf, cc, bf, bc = slot_off[zi]
                info = cache[(si, zi)]
                if bf > 0 and bc > 0:
                    cov = bc / max(1.0, info['dp'])
                    if cov > 1.0:
                        cov = 1.0
                    attract[zi] = bf * cov - 0.75 * info['rb']
                else:
                    attract[zi] = -0.75 * info['rb']

            new_pool = [carry[0], carry[1], carry[2]]
            for zf in range(3):
                sw = 0.0
                af = attract[zf]
                ws = []
                for zt in range(3):
                    if zt == zf:
                        continue
                    w = 0.23 * _sig(self.cross_beta * (attract[zt] - af - 160.0))
                    ws.append((zt, w))
                    sw += w
                if sw > 0.005:
                    tot_mv = sw if sw < 0.45 else 0.45
                    sc = tot_mv / sw
                    cf_z = carry[zf]
                    for zt, w in ws:
                        mv = cf_z * w * sc
                        new_pool[zf] -= mv
                        new_pool[zt] += mv

            next_carry = [0.0, 0.0, 0.0]
            dp_mat = self.dest_probs[si]
            inv_cap = 1.0 / max(0.8, 0.65 * self.driver_cap)
            for zi in range(3):
                cf, cc, bf, bc = slot_off[zi]
                info = cache[(si, zi)]
                pool_z = new_pool[zi] if new_pool[zi] > 150.0 else 150.0
                cand_d = (0.51 * info['dp'] + 0.49 * pool_z) * info['cs']
                if bf > 0 and bc > 0:
                    r_b = cand_d if bc > cand_d else float(bc)
                    pd1 = _sig(info['base_ld'] + self.beta_b * bf)
                    on_r = r_b * pd1
                    online = (cand_d - r_b) * info['pd0'] + on_r
                else:
                    r_b = 0.0
                    on_r = 0.0
                    online = cand_d * info['pd0']
                if online < 1.0:
                    online = 1.0

                openers = info['openers']
                if cf > 0 and cc > 0:
                    r_c = openers if cc > openers else float(cc)
                    pr1 = _sig(info['base_lr'] + self.beta_c * cf)
                    req_r = r_c * pr1
                    req = (openers - r_c) * info['pr0'] + req_r
                else:
                    r_c = 0.0
                    req_r = 0.0
                    req = openers * info['pr0']

                comp, c_cost, b_cost = self._eval_cell_supply_match(req, req_r, r_c, cf, online, r_b, on_r, bf, info['ns'])
                tot_comp += comp
                tot_spend += c_cost + b_cost

                if si < 2:
                    busy = comp * inv_cap
                    if busy > new_pool[zi]:
                        busy = new_pool[zi]
                    next_carry[zi] += new_pool[zi] - busy
                    probs = dp_mat[zi]
                    next_carry[0] += busy * probs[0]
                    next_carry[1] += busy * probs[1]
                    next_carry[2] += busy * probs[2]
            carry = next_carry
        return tot_comp, tot_spend

    def _get_carry_at_slot(self, target_si, init_carry, cache, offers_grid):
        carry = [init_carry[0], init_carry[1], init_carry[2]]
        for si in range(target_si):
            slot_off = offers_grid[si]
            attract = [0.0, 0.0, 0.0]
            for zi in range(3):
                cf, cc, bf, bc = slot_off[zi]
                info = cache[(si, zi)]
                if bf > 0 and bc > 0:
                    cov = min(1.0, bc / max(1.0, info['dp']))
                    attract[zi] = bf * cov - 0.75 * info['rb']
                else:
                    attract[zi] = -0.75 * info['rb']
            new_pool = [carry[0], carry[1], carry[2]]
            for zf in range(3):
                sw = 0.0
                ws = []
                af = attract[zf]
                for zt in range(3):
                    if zt == zf:
                        continue
                    w = 0.23 * _sig(self.cross_beta * (attract[zt] - af - 160.0))
                    ws.append((zt, w))
                    sw += w
                if sw > 0.005:
                    sc = min(0.45, sw) / sw
                    for zt, w in ws:
                        mv = carry[zf] * w * sc
                        new_pool[zf] -= mv
                        new_pool[zt] += mv
            next_carry = [0.0, 0.0, 0.0]
            dp_mat = self.dest_probs[si]
            inv_cap = 1.0 / max(0.8, 0.65 * self.driver_cap)
            for zi in range(3):
                cf, cc, bf, bc = slot_off[zi]
                info = cache[(si, zi)]
                cand_d = (0.51 * info['dp'] + 0.49 * max(150.0, new_pool[zi])) * info['cs']
                if bf > 0 and bc > 0:
                    r_b = min(cand_d, float(bc))
                    on_r = r_b * _sig(info['base_ld'] + self.beta_b * bf)
                    online = max(1.0, (cand_d - r_b) * info['pd0'] + on_r)
                else:
                    r_b = 0.0
                    on_r = 0.0
                    online = max(1.0, cand_d * info['pd0'])
                openers = info['openers']
                if cf > 0 and cc > 0:
                    r_c = min(openers, float(cc))
                    req_r = r_c * _sig(info['base_lr'] + self.beta_c * cf)
                    req = (openers - r_c) * info['pr0'] + req_r
                else:
                    r_c = 0.0
                    req_r = 0.0
                    req = openers * info['pr0']
                comp, _, _ = self._eval_cell_supply_match(req, req_r, r_c, cf, online, r_b, on_r, bf, info['ns'])
                busy = min(new_pool[zi], comp * inv_cap)
                next_carry[zi] += new_pool[zi] - busy
                probs = dp_mat[zi]
                next_carry[0] += busy * probs[0]
                next_carry[1] += busy * probs[1]
                next_carry[2] += busy * probs[2]
            carry = next_carry
        return carry

    def _optimize_day(self, board_map, lam, unit_margin, max_commit, max_cf):
        init_carry, cache = self._prepare_day_cache(board_map)
        grid = [[(0, 0, 0, 0) for _ in range(3)] for _ in range(3)]
        tot_commit = 0

        cf_cap = min(max_cf, max(80, int(0.80 * unit_margin)))
        c_coarse = [cf for cf in (0, 100, 180, 260, 350, 450, 560) if cf <= cf_cap]
        b_coarse = (0, 120, 220, 330, 460, 620, 800, 1000)
        q_fine = (0.30, 0.60, 0.90, 1.05)

        w_spend = 1.0 + lam
        for _pass in range(2):
            for si in range(3):
                carry_s = self._get_carry_at_slot(si, init_carry, cache, grid)
                for zi in range(3):
                    info = cache[(si, zi)]
                    est_M = info['openers']
                    est_Md = max(200.0, info['dp'] * info['cs'])

                    old_cell = grid[si][zi]
                    old_commit_cell = old_cell[0] * old_cell[1] + old_cell[2] * old_cell[3]
                    base_commit = tot_commit - old_commit_cell

                    grid[si][zi] = (0, 0, 0, 0)
                    c0, sp0 = self._sim_from_slot(si, carry_s, cache, grid)
                    best_val = unit_margin * c0 - w_spend * sp0
                    best_cell = (0, 0, 0, 0)

                    top_pairs = []
                    if _pass == 0:
                        cc_full = max(1, int(round(est_M * 0.96)))
                        cc_half = max(1, int(round(est_M * 0.48)))
                        bc_full = max(1, int(round(est_Md * 0.96)))
                        bc_half = max(1, int(round(est_Md * 0.48)))
                        for cf in c_coarse:
                            c_opts = ((0, 0),) if cf == 0 else ((cf, cc_full), (cf, cc_half))
                            for bf in b_coarse:
                                if cf == 0 and bf == 0:
                                    continue
                                b_opts = ((0, 0),) if bf == 0 else ((bf, bc_full),) if cf > 0 else ((bf, bc_full), (bf, bc_half))
                                for c_f, c_c in c_opts:
                                    for b_f, b_c in b_opts:
                                        if base_commit + c_f * c_c + b_f * b_c > max_commit:
                                            continue
                                        grid[si][zi] = (c_f, c_c, b_f, b_c)
                                        comp, sp = self._sim_from_slot(si, carry_s, cache, grid)
                                        val = unit_margin * comp - w_spend * sp
                                        if val > best_val:
                                            best_val = val
                                            best_cell = (c_f, c_c, b_f, b_c)
                                        top_pairs.append((val, c_f, b_f))
                    else:
                        if base_commit + old_commit_cell <= max_commit and old_cell != (0, 0, 0, 0):
                            grid[si][zi] = old_cell
                            comp, sp = self._sim_from_slot(si, carry_s, cache, grid)
                            val = unit_margin * comp - w_spend * sp
                            if val > best_val:
                                best_val = val
                                best_cell = old_cell
                            top_pairs.append((val, old_cell[0], old_cell[2]))

                    # Stage 2: Fine face-value & quota refinement around top 2 (cf, bf) pairs
                    top_pairs.sort(reverse=True)
                    ref_cfs = {0, best_cell[0]}
                    ref_bfs = {0, best_cell[2]}
                    for _, cf_p, bf_p in top_pairs[:2]:
                        for d_c in (-40, 0, 40):
                            if 60 <= cf_p + d_c <= cf_cap:
                                ref_cfs.add(cf_p + d_c)
                        for d_b in (-50, 0, 50):
                            if 80 <= bf_p + d_b <= 1150:
                                ref_bfs.add(bf_p + d_b)

                    for cf in ref_cfs:
                        c_qs = (0,) if cf == 0 else tuple(max(1, int(round(est_M * q))) for q in q_fine)
                        for bf in ref_bfs:
                            if cf == 0 and bf == 0:
                                continue
                            b_qs = (0,) if bf == 0 else tuple(max(1, int(round(est_Md * q))) for q in q_fine)
                            for cc in c_qs:
                                for bc in b_qs:
                                    if base_commit + cf * cc + bf * bc > max_commit:
                                        continue
                                    grid[si][zi] = (cf, cc, bf, bc)
                                    comp, sp = self._sim_from_slot(si, carry_s, cache, grid)
                                    val = unit_margin * comp - w_spend * sp
                                    if val > best_val:
                                        best_val = val
                                        best_cell = (cf, cc, bf, bc)

                    grid[si][zi] = best_cell
                    tot_commit = base_commit + best_cell[0] * best_cell[1] + best_cell[2] * best_cell[3]

        _, tot_spend = self._sim_from_slot(0, init_carry, cache, grid)
        out_map = {(ZONES[zi], SLOTS[si]): grid[si][zi] for si in range(3) for zi in range(3)}
        return out_map, tot_spend

    def _day1_action(self, obs, board_map, max_cf):
        avail = int(obs['available_fen'])
        inc_bal = int(obs['incentive_balance_fen'])
        safe_cash = max(0, avail - 1200000) if avail > 2500000 else avail
        max_commit = min(safe_cash if safe_cash > 0 else avail, inc_bal)

        offers_map = {(z, s): [0, 0, 0, 0] for z in ZONES for s in SLOTS}
        supply_tight = []
        spare_sup = []
        for z in ZONES:
            for s in SLOTS:
                r = board_map[(z, s)]
                req = max(1, r['recent_requests'])
                matched = r['recent_completed'] + r['recent_cancelled']
                unm = max(0, req - matched)
                onl = max(1, r['recent_online'])
                unm_rate = unm / req
                load = r['recent_completed'] / onl
                # Avoid rival_coupon/bonus collinearity so probes orthogonally span rival prices
                supply_tight.append((unm_rate + 0.16 * load, z, s))
                spare_sup.append(((1.0 - unm_rate) - 0.25 * load, z, s))
        supply_tight.sort(reverse=True)
        spare_sup.sort(reverse=True)

        for idx in range(2):
            _, z, s = spare_sup[idx]
            offers_map[(z, s)][0] = min(max_cf, 260 if idx == 0 else 190)
            offers_map[(z, s)][1] = 650
        for idx in range(2, 5):
            _, z, s = spare_sup[idx]
            offers_map[(z, s)][0] = min(max_cf, 20)
            offers_map[(z, s)][1] = 15000

        for idx in range(2):
            _, z, s = supply_tight[idx]
            offers_map[(z, s)][2] = 280 if idx == 0 else 200
            offers_map[(z, s)][3] = 600
        for idx in range(6, 9):
            _, z, s = supply_tight[idx]
            if offers_map[(z, s)][2] == 0:
                offers_map[(z, s)][2] = 20
                offers_map[(z, s)][3] = 5800

        tot_c = sum(v[0] * v[1] + v[2] * v[3] for v in offers_map.values())
        if tot_c > max_commit and tot_c > 0:
            sc = max_commit / tot_c
            for v in offers_map.values():
                v[1] = int(v[1] * sc)
                v[3] = int(v[3] * sc)
        return self._format_offers({k: tuple(v) for k, v in offers_map.items()}, avail, max_cf)

    def _format_offers(self, offers_map, available_fen, max_cf):
        offers = []
        tot_commit = 0
        for s in SLOTS:
            for z in ZONES:
                cf, cc, bf, bc = offers_map.get((z, s), (0, 0, 0, 0))
                cf = max(0, min(int(max_cf), int(cf)))
                cc = max(0, int(cc)) if cf > 0 else 0
                bf = max(0, int(bf))
                bc = max(0, int(bc)) if bf > 0 else 0
                if cf == 0:
                    cc = 0
                if bf == 0:
                    bc = 0
                if cf > 0 or bf > 0:
                    offers.append({
                        'zone': z,
                        'slot': s,
                        'coupon_fen': cf,
                        'coupon_count': cc,
                        'bonus_fen': bf,
                        'bonus_count': bc,
                    })
                    tot_commit += cf * cc + bf * bc
        if tot_commit > available_fen and tot_commit > 0:
            sc = available_fen / tot_commit
            clean = []
            for row in offers:
                row['coupon_count'] = int(row['coupon_count'] * sc)
                row['bonus_count'] = int(row['bonus_count'] * sc)
                if row['coupon_count'] == 0:
                    row['coupon_fen'] = 0
                if row['bonus_count'] == 0:
                    row['bonus_fen'] = 0
                if row['coupon_fen'] > 0 or row['bonus_fen'] > 0:
                    clean.append(row)
            offers = clean
        return {'offers': offers}

    def decide(self, obs):
        rnd = int(obs['round'])
        if rnd == 1 or (self.prev_obs is not None and rnd <= int(self.prev_obs.get('round', 0))):
            self.reset()
            self._calibrate_day1_from_handover(obs)
        elif obs.get('last_receipt') is not None and self.prev_obs is not None:
            self.history.append((self.prev_obs, self.prev_offers, obs['last_receipt']))
            self._update_models()

        tariff = obs['tariff']
        fare_fen = int(tariff['fare_fen'])
        max_cf = min(3200, fare_fen)
        unit_margin = float(fare_fen - int(tariff['driver_base_fen']) - int(tariff['service_cost_fen']))
        avail = int(obs['available_fen'])
        inc_bal = int(obs['incentive_balance_fen'])
        board_map = {(r['zone'], r['slot']): r for r in obs['board']}

        if avail <= 0 or inc_bal <= 0 or unit_margin <= 0:
            act = {'offers': []}
        elif rnd == 1:
            act = self._day1_action(obs, board_map, max_cf)
        else:
            rem_days = max(1, int(obs['rounds']) - rnd + 1)
            safe_cash = max(0, avail - 1100000) if avail > 2400000 else avail
            max_commit = min(safe_cash if safe_cash > 0 else avail, inc_bal)

            eff_days = max(0.58, 0.80 * rem_days - 0.16)
            avg_si = sum(r['search_index'] * self.notice_dem_mult.get(r['notice'], 1.0) for r in obs['board']) / 900.0
            target_spend = (inc_bal / eff_days) * _clip(avg_si, 0.80, 1.35)
            # Calibrated robustness margin prevents burning cash on thin/noisy cells
            lam_min = 0.12 if rnd == 2 else (0.09 if rnd == 3 else 0.06)

            chosen_map, spend0 = self._optimize_day(board_map, lam_min, unit_margin, max_commit, max_cf)
            if spend0 > target_spend * 1.08:
                lo_lam, hi_lam = lam_min, 2.5
                for _ in range(3):
                    mid_lam = 0.5 * (lo_lam + hi_lam)
                    cand_map, sp = self._optimize_day(board_map, mid_lam, unit_margin, max_commit, max_cf)
                    chosen_map = cand_map
                    if sp > target_spend:
                        lo_lam = mid_lam
                    else:
                        hi_lam = mid_lam

            if rnd == 2:
                cur_commit = sum(v[0] * v[1] + v[2] * v[3] for v in chosen_map.values())
                probed_c = 0
                for z in ZONES:
                    for s in SLOTS:
                        if probed_c < 2 and self.open_obs_w[(z, s)] == 0.0 and chosen_map[(z, s)][0] == 0:
                            if cur_commit + 20 * 14000 <= max_commit:
                                cf, cc, bf, bc = chosen_map[(z, s)]
                                chosen_map[(z, s)] = (min(max_cf, 20), 14000, bf, bc)
                                cur_commit += 20 * 14000
                                probed_c += 1

            act = self._format_offers(chosen_map, avail, max_cf)

        self.prev_obs = obs
        self.prev_offers = {
            (r['zone'], r['slot']): {
                'coupon_fen': r.get('coupon_fen', 0),
                'coupon_count': r.get('coupon_count', 0),
                'bonus_fen': r.get('bonus_fen', 0),
                'bonus_count': r.get('bonus_count', 0),
            }
            for r in act.get('offers', [])
        }
        return act


_CONTROLLER = RideHailingStrategy()


def decide(observation):
    return _CONTROLLER.decide(observation)


def make_agent():
    ctrl = RideHailingStrategy()
    return ctrl.decide
