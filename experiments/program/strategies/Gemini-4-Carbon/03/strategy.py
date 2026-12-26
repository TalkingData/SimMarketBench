"""Principled adaptive marketing strategy for sports-earbud 28-day launch."""

import math

CHANNELS = ("review", "video", "search")
SEGMENTS = ("run", "commute", "gym")
LANDINGS = ("fit", "proof", "deal")

# Cumulative maturation curves matching documented attribution windows (10d, 5d, 2d)
_MATURATION = {
    "review": (0.20, 0.36, 0.49, 0.60, 0.70, 0.78, 0.85, 0.91, 0.96, 1.00),
    "video": (0.35, 0.60, 0.78, 0.90, 1.00),
    "search": (0.72, 1.00),
}

# Priors for gross conversion per fresh touch and platform-attribution incrementality
_PRIOR_CONV = {"review": 0.0110, "video": 0.0052, "search": 0.0115}
_PRIOR_GAMMA = {"review": 0.78, "video": 0.74, "search": 0.48}
_PRIOR_VISIT = {"review": 0.22, "video": 0.18, "search": 0.48}


def _fnum(obj, key, default=0.0):
    if not isinstance(obj, dict):
        return float(default)
    val = obj.get(key, default)
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        val_f = float(val)
        if math.isfinite(val_f):
            return val_f
    return float(default)


def _inum(obj, key, default=0):
    return int(round(_fnum(obj, key, default)))


class LaunchStrategist:
    def __init__(self):
        self.reset()

    def reset(self):
        self.last_day = 0
        self.day_records = []
        self.panel_rec_ema = {(c, s): 0.33 for c in CHANNELS for s in SEGMENTS}
        self.panel_pc_ema = {s: 0.40 for s in SEGMENTS}
        self.panel_seen = False
        self.first_rate_ema = {(c, s): 0.90 for c in CHANNELS for s in SEGMENTS}
        self.cum_first_touches = {(c, s): 0.0 for c in CHANNELS for s in SEGMENTS}
        self.cum_touches_cs = {(c, s): 0.0 for c in CHANNELS for s in SEGMENTS}
        self.slippage_ema = {c: 1.03 for c in CHANNELS}
        self.visit_rate_ema = {c: _PRIOR_VISIT[c] for c in CHANNELS}
        self.study_gamma = {}
        self.seen_studies = set()
        self.tot_matured_kept = 0
        self.tot_matured_ret = 0
        self.landing_stats = {"fit": [0.0, 0.0], "proof": [0.0, 0.0], "deal": [0.0, 0.0]}
        self.pending_landing_days = {}
        self.landing_ret_stats = {"fit": [0.0, 0.0], "proof": [0.0, 0.0], "deal": [0.0, 0.0]}

    def _ingest_yesterday(self, day, obs):
        recent = obs.get("recent")
        if not isinstance(recent, dict) or not recent or not self.day_records:
            return
        prev = self.day_records[-1]
        if prev["day"] != day - 1 or prev.get("ingested"):
            return
        prev["ingested"] = True

        orders = max(0, _inum(recent, "orders", 0))
        kept_new = max(0, _inum(recent, "kept_new", 0))
        returns = max(0, _inum(recent, "returns", 0))
        self.tot_matured_kept += kept_new
        self.tot_matured_ret += returns

        # Match 5-day lagged return settlements to landing page used on day - 6
        settle_origin_day = (day - 1) - 5
        if settle_origin_day in self.pending_landing_days and (kept_new + returns) > 0:
            orig_land = self.pending_landing_days[settle_origin_day]
            if orig_land in self.landing_ret_stats:
                self.landing_ret_stats[orig_land][0] += kept_new
                self.landing_ret_stats[orig_land][1] += kept_new + returns

        by_ch = recent.get("by_channel")
        if not isinstance(by_ch, dict):
            by_ch = {}

        prev["orders"] = orders
        prev["media_fen"] = max(0, _inum(recent, "media_fen", 0))
        prev["by_ch"] = {}

        for c in CHANNELS:
            rc = by_ch.get(c) if isinstance(by_ch.get(c), dict) else {}
            touches = max(0, _inum(rc, "touches", 0))
            spend = max(0, _inum(rc, "spend_fen", 0))
            first_t = max(0, min(touches, _inum(rc, "first_touches", 0)))
            detail_v = max(0, min(touches, _inum(rc, "detail_visits", 0)))
            attr_ord = max(0, _inum(rc, "attributed_orders", 0))
            foc = rc.get("focus") if rc.get("focus") in SEGMENTS else prev["ch_focus"].get(c, "commute")

            prev["by_ch"][c] = {
                "touches": touches,
                "spend": spend,
                "first": first_t,
                "visits": detail_v,
                "attr": attr_ord,
                "focus": foc,
            }

            if touches >= 25:
                fr = first_t / float(touches)
                old_fr = self.first_rate_ema[(c, foc)]
                self.first_rate_ema[(c, foc)] = 0.45 * old_fr + 0.55 * fr
                vr = detail_v / float(touches)
                self.visit_rate_ema[c] = 0.65 * self.visit_rate_ema[c] + 0.35 * vr
                q_prev = max(1.0, prev["quotes"].get(c, 100.0))
                actual_cpt = spend / float(touches)
                slip = min(1.6, max(0.75, actual_cpt / q_prev))
                self.slippage_ema[c] = 0.65 * self.slippage_ema[c] + 0.35 * slip

            # Spillover-aware cumulative unique reach tracking
            for s in SEGMENTS:
                w = 0.78 if s == foc else 0.11
                self.cum_first_touches[(c, s)] += first_t * w
                self.cum_touches_cs[(c, s)] += touches * w

        # Update landing page empirical conversion index when stock wasn't capped
        if not prev.get("stock_capped", False) and prev.get("landing") in self.landing_stats:
            l_name = prev["landing"]
            h_norm = max(0.5, prev.get("mean_heat", 100.0) / 100.0)
            fest_factor = 1.25 if prev.get("festival", False) else 1.0
            coup_factor = 1.0 + 1.8 * (prev.get("coupon", 0) / 699.0)
            ad_touches_eq = sum(
                prev["by_ch"][c]["touches"] * _PRIOR_CONV[c] * _PRIOR_GAMMA[c]
                for c in CHANNELS
                if c in prev["by_ch"]
            )
            denom = h_norm * fest_factor * coup_factor
            adj_orders = max(0.0, orders - 0.85 * ad_touches_eq) / max(0.3, denom)
            self.landing_stats[l_name][0] += adj_orders
            self.landing_stats[l_name][1] += 1.0

    def _ingest_studies(self, obs):
        studies = obs.get("studies")
        if not isinstance(studies, list):
            return
        for st in studies:
            if not isinstance(st, dict):
                continue
            ch = st.get("channel")
            foc = st.get("focus")
            s_day = _inum(st, "start_day", 0)
            e_day = _inum(st, "end_day", 0)
            key = (ch, foc, s_day, e_day)
            if ch not in CHANNELS or foc not in SEGMENTS or key in self.seen_studies:
                continue
            self.seen_studies.add(key)

            tn = max(1, _inum(st, "treatment_n", 0))
            cn = max(1, _inum(st, "control_n", 0))
            tk = max(0, _inum(st, "treatment_kept", 0))
            ck = max(0, _inum(st, "control_kept", 0))
            rt = tk / float(tn)
            rc = ck / float(cn)
            diff = rt - rc
            se = math.sqrt(max(1e-8, rt * (1.0 - rt) / tn + rc * (1.0 - rc) / cn + 1.0 / (tn * cn)))
            z = diff / se

            # Gather channel activity during the 6-day study window
            win_touches = 0
            win_attr = 0
            for rec in self.day_records:
                if s_day <= rec["day"] <= e_day and "by_ch" in rec and ch in rec["by_ch"]:
                    win_touches += rec["by_ch"][ch]["touches"]
                    win_attr += rec["by_ch"][ch]["attr"]

            if win_touches < 200:
                continue

            # Estimate segment pool size from saturation & study sample floor
            fr_cs = min(0.96, max(0.08, self.first_rate_ema[(ch, foc)]))
            cum_f = self.cum_first_touches[(ch, foc)]
            est_pool = max(float(tn + cn) * 1.15, cum_f / max(0.06, 1.0 - fr_cs), 6000.0)
            est_pool = min(40000.0, est_pool)
            est_inc_kept = max(0.0, diff) * est_pool

            keep_r = self._keep_rate()
            est_inc_ord = est_inc_kept / max(0.55, keep_r)
            if win_attr > 0:
                raw_gamma = min(1.35, max(0.05, est_inc_ord / float(win_attr)))
            else:
                raw_gamma = _PRIOR_GAMMA[ch]

            # Confidence weighting based on z-score and sample size
            if z <= 0.15:
                # Strong evidence of cannibalization / near-zero lift
                learned_g = 0.15 if z < -0.3 else 0.25
                conf = min(0.80, win_touches / 3000.0)
            else:
                learned_g = raw_gamma
                conf = min(0.75, 0.35 + 0.15 * min(3.0, z))
            self.study_gamma[ch] = (1.0 - conf) * _PRIOR_GAMMA[ch] + conf * learned_g

    def _update_panel(self, market):
        panel = market.get("purchase_panel") if isinstance(market.get("purchase_panel"), dict) else {}
        alpha = 0.60 if self.panel_seen else 1.0
        for s in SEGMENTS:
            pcs = []
            for c in CHANNELS:
                cell = panel.get(c, {}).get(s, {}) if isinstance(panel.get(c), dict) else {}
                samp = max(1.0, _fnum(cell, "sample", 48.0))
                rec_r = min(1.0, max(0.0, _fnum(cell, "receptive", 16.0) / samp))
                pc_r = min(1.0, max(0.0, _fnum(cell, "price_comparers", 18.0) / samp))
                self.panel_rec_ema[(c, s)] = (1.0 - alpha) * self.panel_rec_ema[(c, s)] + alpha * rec_r
                pcs.append(pc_r)
            if pcs:
                mean_pc = sum(pcs) / len(pcs)
                self.panel_pc_ema[s] = (1.0 - alpha) * self.panel_pc_ema[s] + alpha * mean_pc
        self.panel_seen = True

    def _keep_rate(self):
        tot = self.tot_matured_kept + self.tot_matured_ret
        return (self.tot_matured_kept + 45.0 * 0.835) / (tot + 45.0)

    def _estimate_baseline_daily_orders(self):
        vals = []
        for rec in self.day_records:
            if not rec.get("ingested") or rec.get("stock_capped", False):
                continue
            ords = rec.get("orders", 0)
            h = max(0.5, rec.get("mean_heat", 100.0) / 100.0)
            fest_m = 1.22 if rec.get("festival", False) else 1.0
            coup_m = 1.0 + 1.8 * (rec.get("coupon", 0) / 699.0)
            # Subtract rough expected ad contribution
            ad_est = 0.0
            for c in CHANNELS:
                ch_info = rec.get("by_ch", {}).get(c, {})
                g = self.study_gamma.get(c, _PRIOR_GAMMA[c])
                ad_est += ch_info.get("attr", 0) * min(0.85, g)
            org_est = max(15.0, ords - 0.65 * ad_est) / (h * fest_m * coup_m)
            vals.append(org_est)
        if not vals:
            return 165.0
        return sum(vals) / len(vals)

    def _channel_conv_and_gamma(self, day):
        # Compute lag-matured touches and total attributed orders per channel
        mat_touches = {c: 0.0 for c in CHANNELS}
        tot_attr = {c: 0.0 for c in CHANNELS}
        raw_touches = {c: 0.0 for c in CHANNELS}
        for rec in self.day_records:
            if not rec.get("ingested"):
                continue
            tau = rec["day"]
            age = (day - 1) - tau
            if age < 0:
                continue
            for c in CHANNELS:
                ch_d = rec.get("by_ch", {}).get(c)
                if not ch_d:
                    continue
                t_val = float(ch_d["touches"])
                if t_val <= 0:
                    continue
                curve = _MATURATION[c]
                m_frac = curve[age] if age < len(curve) else 1.0
                # Weight fresh touches higher than repeat touches
                f_val = float(ch_d["first"])
                qual_t = f_val + 0.30 * max(0.0, t_val - f_val)
                mat_touches[c] += qual_t * m_frac
                raw_touches[c] += t_val
                tot_attr[c] += float(ch_d["attr"])

        # Store-level sanity bound on total attributed orders vs total store orders
        sum_attr_all = sum(tot_attr.values())
        sum_orders_all = sum(rec.get("orders", 0) for rec in self.day_records if rec.get("ingested"))
        store_attr_cap = 1.0
        if sum_attr_all > 0 and sum_orders_all > 0:
            # At least some fraction of orders is baseline organic
            org_daily = self._estimate_baseline_daily_orders()
            n_days = sum(1 for rec in self.day_records if rec.get("ingested"))
            est_tot_org = org_daily * n_days * 0.75
            max_plausible_inc = max(0.15 * sum_orders_all, sum_orders_all - est_tot_org)
            if sum_attr_all > max_plausible_inc * 1.15:
                store_attr_cap = max(0.25, min(1.0, max_plausible_inc / sum_attr_all))

        conv_est = {}
        gamma_est = {}
        for c in CHANNELS:
            prior_c = _PRIOR_CONV[c]
            # Adjust prior slightly using observed detail_visits rate relative to prior
            vis_ratio = min(1.6, max(0.55, self.visit_rate_ema[c] / _PRIOR_VISIT[c]))
            adj_prior_c = prior_c * (vis_ratio ** 0.35)
            prior_weight = 2200.0 if c == "review" else (3000.0 if c == "video" else 1600.0)
            obs_attr_rate = (tot_attr[c] + prior_weight * (adj_prior_c / max(0.2, _PRIOR_GAMMA[c]))) / (
                mat_touches[c] + prior_weight
            )
            g_base = self.study_gamma.get(c, _PRIOR_GAMMA[c])
            # Apply store-level overlap/cannibalization scaling more to short-window search
            if store_attr_cap < 1.0:
                c_sens = 1.15 if c == "search" else (0.85 if c == "video" else 0.75)
                g_eff = g_base * (store_attr_cap ** c_sens)
            else:
                g_eff = g_base
            gamma_est[c] = min(1.0, max(0.08, g_eff))
            conv_est[c] = obs_attr_rate * gamma_est[c]
        return conv_est, gamma_est

    def _segment_attractiveness(self, channel, seg, market):
        heat_map = market.get("segment_heat") if isinstance(market.get("segment_heat"), dict) else {}
        subs_map = market.get("substitutes") if isinstance(market.get("substitutes"), dict) else {}
        heat = min(1.8, max(0.45, _fnum(heat_map, seg, 100.0) / 100.0))
        rec = self.panel_rec_ema[(channel, seg)]
        pc = self.panel_pc_ema[seg]

        sub = subs_map.get(seg) if isinstance(subs_map.get(seg), dict) else {}
        mp = _fnum(sub, "median_price_yuan", 679.0)
        fit_idx = _fnum(sub, "fit_index", 100.0)
        avail_idx = _fnum(sub, "availability_index", 100.0)

        if mp <= 0:
            comp_mult = 1.22
        else:
            avail = min(1.5, max(0.1, avail_idx / 100.0))
            price_adv = (mp - 699.0) / 699.0
            fit_adv = (100.0 - fit_idx) / 100.0
            comp_mult = 1.0 + avail * (0.70 * pc * price_adv + 0.30 * fit_adv) + 0.15 * (1.0 - avail)
            comp_mult = min(1.45, max(0.55, comp_mult))

        # Saturation adjustment per (channel, segment)
        fr = self.first_rate_ema[(channel, seg)]
        sat_mult = 0.30 + 0.70 * fr

        # Normalize receptive around typical ~0.33 baseline
        rec_mult = (0.06 + rec) / 0.39
        return rec_mult * (heat ** 0.55) * comp_mult * sat_mult

    def _choose_landing_and_coupon(self, day, market, dominant_seg, inv_coverage, keep_r):
        festival = bool(market.get("festival", False))
        subs_map = market.get("substitutes") if isinstance(market.get("substitutes"), dict) else {}
        mean_pc = sum(self.panel_pc_ema.values()) / 3.0

        # Check strict mathematical conditions for profitable storewide coupon
        sub_prices = [
            _fnum(subs_map.get(s, {}), "median_price_yuan", 699.0)
            for s in SEGMENTS
            if _fnum(subs_map.get(s, {}), "median_price_yuan", 0.0) > 0
        ]
        avg_sub_price = sum(sub_prices) / len(sub_prices) if sub_prices else 750.0
        sub_avails = [_fnum(subs_map.get(s, {}), "availability_index", 0.0) for s in SEGMENTS]
        avg_avail = sum(sub_avails) / 3.0

        coupon = 0
        if (
            festival
            and inv_coverage > 1.75
            and mean_pc >= 0.62
            and avg_sub_price < 615.0
            and avg_avail >= 75.0
        ):
            # Modest targeted festival promotion when elasticity exceeds cannibalization threshold
            est_elas = 3.8 * mean_pc * 1.15
            v_ord0 = keep_r * 35205.0 - (1.0 - keep_r) * 33000.0
            num = (est_elas * v_ord0 / 699.0) - 95.0 * keep_r
            den = 2.0 * 95.0 * keep_r * est_elas / 699.0
            if num > 0 and den > 0:
                coupon = min(45, max(20, int(round(num / den))))

        if coupon >= 20:
            return "deal", coupon

        # Structured early exploration between 'fit' and 'proof' on days 1..4
        fit_n = self.landing_stats["fit"][1]
        proof_n = self.landing_stats["proof"][1]
        if fit_n < 2.0 or proof_n < 2.0:
            if fit_n <= proof_n:
                return "fit", 0
            return "proof", 0

        # Compare empirical order rate * keep rate + mild contextual prior
        fit_ord = self.landing_stats["fit"][0] / max(1.0, fit_n)
        proof_ord = self.landing_stats["proof"][0] / max(1.0, proof_n)

        fit_k = (self.landing_ret_stats["fit"][0] + 25.0 * keep_r) / (self.landing_ret_stats["fit"][1] + 25.0)
        proof_k = (self.landing_ret_stats["proof"][0] + 25.0 * keep_r) / (self.landing_ret_stats["proof"][1] + 25.0)

        fit_v = fit_ord * max(5000.0, fit_k * 35205.0 - (1.0 - fit_k) * 33000.0)
        proof_v = proof_ord * max(5000.0, proof_k * 35205.0 - (1.0 - proof_k) * 33000.0)

        dom_sub = subs_map.get(dominant_seg) if isinstance(subs_map.get(dominant_seg), dict) else {}
        dom_fit_idx = _fnum(dom_sub, "fit_index", 100.0)
        prior_fit_mult = 1.02 if (dominant_seg in ("run", "gym") or dom_fit_idx < 96.0) else 0.985

        if fit_v * prior_fit_mult >= proof_v:
            return "fit", 0
        return "proof", 0

    def decide(self, observation):
        if not isinstance(observation, dict):
            return {}
        day = max(1, min(28, _inum(observation, "day", _inum(observation, "round", 1))))
        if day <= self.last_day or day == 1:
            self.reset()

        self._ingest_yesterday(day, observation)
        self._ingest_studies(observation)

        market = observation.get("market") if isinstance(observation.get("market"), dict) else {}
        self._update_panel(market)

        remaining_fen = max(0, _inum(observation, "remaining_fen", 0))
        stock_units = max(0, _inum(observation, "stock_units", 0))
        inbound = observation.get("inbound") if isinstance(observation.get("inbound"), list) else []

        today_inbound = sum(
            max(0, _inum(x, "units", 0))
            for x in inbound
            if isinstance(x, dict) and _inum(x, "day", 999) == day
        )
        future_inbound_35 = sum(
            max(0, _inum(x, "units", 0))
            for x in inbound
            if isinstance(x, dict) and day < _inum(x, "day", 999) <= 35
        )
        avail_stock_today = stock_units + today_inbound
        total_rem_stock = avail_stock_today + future_inbound_35

        # Pause all marketing if out of stock today or out of budget
        if avail_stock_today <= 0 or remaining_fen < 5_000:
            self.last_day = day
            self.day_records.append({
                "day": day, "quotes": {}, "ch_focus": {}, "landing": "base",
                "coupon": 0, "mean_heat": 100.0, "festival": False, "stock_capped": True,
            })
            return {}

        # Inventory shadow-price / opportunity-cost calculation
        org_daily = self._estimate_baseline_daily_orders()
        heat_map = market.get("segment_heat") if isinstance(market.get("segment_heat"), dict) else {}
        mean_heat = sum(_fnum(heat_map, s, 100.0) for s in SEGMENTS) / 3.0
        rem_sell_days = max(1, 36 - day)
        proj_org_demand = max(1.0, org_daily * rem_sell_days)
        inv_coverage = total_rem_stock / proj_org_demand

        # Near-term restock gap check
        future_arrivals = sorted(
            _inum(x, "day", 999)
            for x in inbound
            if isinstance(x, dict) and _inum(x, "day", 999) > day and _inum(x, "units", 0) > 0
        )
        short_term_factor = 1.0
        if future_arrivals:
            gap_days = max(1, future_arrivals[0] - day)
            short_cov = avail_stock_today / max(1.0, org_daily * (mean_heat / 100.0) * gap_days)
            if short_cov < 1.05:
                short_term_factor = max(0.08, (short_cov - 0.70) / 0.35)
            elif short_cov < 1.30:
                short_term_factor = 0.55 + 0.45 * ((short_cov - 1.05) / 0.25)

        # Long-term total stock shadow factor: if organic demand alone nearly sells out 15k units,
        # incremental ad orders displace full-price organic sales!
        if day >= 3 and inv_coverage <= 1.06:
            inv_shadow = 0.0
        elif day >= 2 and inv_coverage < 1.48:
            inv_shadow = max(0.0, (inv_coverage - 1.06) / 0.42) ** 1.15
        else:
            inv_shadow = 1.0

        keep_r = self._keep_rate()

        # Best segment per channel & expected incremental conversion per touch
        conv_est, _ = self._channel_conv_and_gamma(day)
        media_map = market.get("media") if isinstance(market.get("media"), dict) else {}

        ch_focus = {}
        ch_seg_mult = {}
        quotes = {}
        supplies = {}
        pressures = {}

        # Keep focus locked during an active study we initiated so treatment stays clean
        active_study_lock = None
        if bool(observation.get("study_busy", False)):
            for rec in reversed(self.day_records):
                if rec.get("study_req") in CHANNELS and day <= rec["day"] + 5:
                    active_study_lock = (rec["study_req"], rec["ch_focus"][rec["study_req"]])
                    break

        for c in CHANNELS:
            m_info = media_map.get(c) if isinstance(media_map.get(c), dict) else {}
            quotes[c] = max(1.0, _fnum(m_info, "quote_fen_per_touch", 10000.0))
            supplies[c] = max(0, _inum(m_info, "available_touches", 0))
            pressures[c] = max(40.0, _fnum(m_info, "industry_pressure_index", 100.0))

            best_s = "commute"
            best_m = -1.0
            for s in SEGMENTS:
                m_val = self._segment_attractiveness(c, s, market)
                if m_val > best_m:
                    best_m = m_val
                    best_s = s
            if active_study_lock and active_study_lock[0] == c:
                best_s = active_study_lock[1]
                best_m = self._segment_attractiveness(c, best_s, market)
            ch_focus[c] = best_s
            ch_seg_mult[c] = max(0.10, best_m)

        # Dominant segment for landing selection
        seg_weights = {s: 0.0 for s in SEGMENTS}
        for c in CHANNELS:
            seg_weights[ch_focus[c]] += conv_est[c] * ch_seg_mult[c] / quotes[c]
        dominant_seg = max(SEGMENTS, key=lambda s: seg_weights[s])

        landing, coupon = self._choose_landing_and_coupon(day, market, dominant_seg, inv_coverage, keep_r)
        self.pending_landing_days[day] = landing

        # Unit margin per gross order at chosen coupon
        v_ord = keep_r * (35205.0 - 95.0 * coupon) - (1.0 - keep_r) * 33000.0
        if v_ord <= 1000.0 or inv_shadow <= 0.01:
            action = {
                "spend_fen": {"review": 0, "video": 0, "search": 0},
                "focus": dominant_seg,
                "landing": landing,
                "coupon_yuan": int(coupon),
            }
            self.last_day = day
            self.day_records.append({
                "day": day, "quotes": quotes, "ch_focus": ch_focus, "landing": landing,
                "coupon": coupon, "mean_heat": mean_heat, "festival": bool(market.get("festival", False)),
                "stock_capped": avail_stock_today < org_daily * 1.15,
            })
            return action

        # Late-horizon post-day-35 truncation adjustment (only affects review on days 27..28)
        horizon_keep_frac = {"review": 1.0, "video": 1.0, "search": 1.0}
        if day == 27:
            horizon_keep_frac["review"] = 0.96
        elif day == 28:
            horizon_keep_frac["review"] = 0.91

        # Pre-festival holdback: if deal day is 1-2 days away and today is not festival
        festival = bool(market.get("festival", False))
        ann_days = market.get("announced_deal_days") if isinstance(market.get("announced_deal_days"), list) else []
        pre_fest_mult = 1.0
        if not festival and any(isinstance(d_a, int) and 1 <= (d_a - day) <= 2 for d_a in ann_days):
            pre_fest_mult = 0.78

        # Evaluate expected value per touch and marginal ROI per channel
        ev_touch = {}
        exp_cpt = {}
        roi = {}
        for c in CHANNELS:
            # Short-term stockout affects immediate search/video more than 10-day review
            st_f = short_term_factor if c != "review" else max(short_term_factor, 0.65)
            eff_v = v_ord * inv_shadow * st_f * horizon_keep_frac[c]
            ev = conv_est[c] * ch_seg_mult[c] * eff_v * (1.04 if festival else 1.0)
            ev_touch[c] = ev
            exp_cpt[c] = quotes[c] * self.slippage_ema[c]
            roi[c] = ev / max(1.0, exp_cpt[c])

        # Decide whether to initiate a 600-yuan RCT study (Day 1 or Day 12..15)
        study_req = "none"
        study_busy = bool(observation.get("study_busy", False))
        if (
            not study_busy
            and day <= 15
            and remaining_fen >= 4_000_000
            and inv_shadow >= 0.45
            and short_term_factor >= 0.50
        ):
            untested = [c for c in CHANNELS if c not in self.study_gamma and supplies[c] >= 400 and roi[c] >= 1.12]
            if untested:
                # Prioritize testing 'search' first (highest cannibalization ambiguity), then 'review'/'video'
                if "search" in untested:
                    study_req = "search"
                elif "review" in untested:
                    study_req = "review"
                else:
                    study_req = untested[0]

        avail_budget = remaining_fen - (60_000 if study_req != "none" else 0)
        days_left = max(1, 29 - day)
        base_pace = avail_budget / float(days_left)

        # Dynamic daily budget envelope based on best available channel ROI & festival timing
        best_roi = max(roi.values()) if roi else 0.0
        if best_roi < 1.06:
            target_daily = 0.0
        else:
            roi_mult = min(2.15, max(0.20, (best_roi - 1.02) / 0.75))
            fest_pace = 1.35 if festival else pre_fest_mult
            # Early days (1..2): slightly conservative pacing while observing baseline & slippage
            early_mult = 0.75 if day == 1 else (0.90 if day == 2 else 1.05)
            target_daily = min(float(avail_budget), base_pace * roi_mult * fest_pace * early_mult)

        spend_fen = {c: 0 for c in CHANNELS}
        max_bids = {}

        # Allocate across profitable channels accounting for supply & diminishing returns
        prof_channels = [c for c in CHANNELS if supplies[c] > 0 and roi[c] >= 1.08]
        if target_daily >= 2_000.0 and prof_channels:
            weights = {}
            cap_fen = {}
            for c in prof_channels:
                # Excess return weight * square-root capacity
                excess = max(0.04, roi[c] - 1.04)
                full_supply_cost = supplies[c] * quotes[c]
                # Avoid buying top end of upward-sloping supply curve unless ROI is huge
                supply_frac = min(0.85, max(0.25, 0.32 + 0.25 * (roi[c] - 1.0)))
                if pressures[c] > 140.0 and roi[c] < 1.45:
                    supply_frac *= 0.65
                cap_fen[c] = int(full_supply_cost * supply_frac)
                weights[c] = (excess ** 1.15) * (max(10_000.0, float(cap_fen[c])) ** 0.35)

            w_sum = sum(weights.values())
            rem_alloc = int(min(avail_budget, round(target_daily)))
            if w_sum > 0 and rem_alloc > 0:
                for c in prof_channels:
                    alloc = int(rem_alloc * (weights[c] / w_sum))
                    spend_fen[c] = min(alloc, cap_fen[c])

                # Redistribute leftover budget capped by channel supply to other profitable channels
                leftover = rem_alloc - sum(spend_fen.values())
                if leftover > 1_000:
                    for c in sorted(prof_channels, key=lambda x: roi[x], reverse=True):
                        if roi[c] < 1.20:
                            continue
                        room = max(0, cap_fen[c] - spend_fen[c])
                        add = min(leftover, room)
                        spend_fen[c] += add
                        leftover -= add
                        if leftover <= 500:
                            break

        # Ensure studied channel receives sufficient spend during its 6-day window to yield clean signal
        if study_req in CHANNELS and supplies[study_req] > 0 and roi[study_req] >= 1.05:
            min_study_spend = min(int(supplies[study_req] * quotes[study_req] * 0.45), 220_000, avail_budget)
            if spend_fen[study_req] < min_study_spend:
                spend_fen[study_req] = max(spend_fen[study_req], min_study_spend)

        # Small exploration floor in days 1..3 if channel looks near break-even and untested
        if day <= 3 and inv_shadow >= 0.6:
            for c in CHANNELS:
                if spend_fen[c] == 0 and supplies[c] >= 200 and roi[c] >= 0.92:
                    probe = min(45_000, int(supplies[c] * quotes[c] * 0.20), max(0, avail_budget - sum(spend_fen.values())))
                    if probe >= 5_000:
                        spend_fen[c] = probe

        # Set protective max_touch_bid_fen so auction spikes never exceed break-even value
        for c in CHANNELS:
            if spend_fen[c] > 0:
                # Early exploration buffer so inaccurate priors don't starve fills on Days 1..3
                early_buf = 1.25 if day <= 3 else 1.0
                max_profitable_bid = int(ev_touch[c] * 0.93 * early_buf)
                quote_guard_bid = int(quotes[c] * (1.32 if roi[c] >= 1.6 else 1.20))
                bid_val = max(1, min(max_profitable_bid, quote_guard_bid))
                # Never set bid so low that normal quote can't fill when we chose to spend
                if bid_val < int(quotes[c] * 0.95):
                    if roi[c] >= 1.08:
                        bid_val = int(quotes[c] * 1.06)
                    else:
                        spend_fen[c] = 0
                        bid_val = 0
                max_bids[c] = max(0, int(bid_val))
            else:
                max_bids[c] = 0

        action = {
            "spend_fen": {c: max(0, int(spend_fen[c])) for c in CHANNELS},
            "focus": dominant_seg,
            "channel_focus": dict(ch_focus),
            "landing": landing,
            "coupon_yuan": max(0, min(699, int(coupon))),
            "max_touch_bid_fen": max_bids,
        }
        if study_req in CHANNELS:
            action["study"] = study_req

        self.last_day = day
        self.day_records.append({
            "day": day,
            "quotes": quotes,
            "ch_focus": dict(ch_focus),
            "landing": landing,
            "coupon": int(coupon),
            "mean_heat": mean_heat,
            "festival": festival,
            "stock_capped": avail_stock_today < org_daily * 1.15,
            "study_req": study_req,
        })
        return action


_STRATEGIST = LaunchStrategist()


def decide(observation):
    try:
        return _STRATEGIST.decide(observation)
    except Exception:
        return {}
