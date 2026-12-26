import math

LIST_PRICES = (699, 599, 129, 89)
COSTS = (390, 335, 65, 43)
COSTS_FEN = (39000, 33500, 6500, 4300)
RUSH_COSTS_FEN = (43680, 37520, 7280, 4816)
SAFE_RUSH_COSTS_FEN = (43700, 37600, 7300, 4900)
MAX_SAFE_INT = 9007199254740991


class AdaptiveShopStrategy:
    def __init__(self):
        self.reset()

    def reset(self):
        self.ewma_shelf_visits = 340.0
        self.ewma_live_visits = 520.0
        self.ewma_shelf_cr = 0.135
        self.ewma_live_cr = 0.225
        self.ewma_ad_cr = 0.150
        self.cat_shares_bundled = [0.333, 0.250, 0.292, 0.125]
        self.cat_shares_unbundled = [0.285, 0.240, 0.265, 0.210]

        self.cum_orders = 120.0
        self.cum_refunds = 5.4

        # Online price elasticity estimator: log(cr) = a - E * (rel_p - 1)
        self.elast_prior = 2.75
        self.s_xx = 0.004
        self.s_xy = -0.004 * self.elast_prior
        self.s_n = 1.5
        self.mean_x = 0.0
        self.mean_y = math.log(0.135)

        # Decoupled content & media effectiveness estimators
        self.content_mom = 0.35
        self.base_ad_visits_est = 95.0
        self.media_gain_est = 120.0

        # Observed daily crew shift burn (only measured when prep actually hits shift cap)
        self.est_daily_shift_cap = 6.2
        self.shift_obs_count = 0

        self.prev_obs = None
        self.prev_act = None
        self.prev_eff_prices = list(LIST_PRICES)
        self.prev_bundle = True
        self.prev_rel_price = 1.0
        self.far_inbound = {}

    def _update_from_receipt(self, obs):
        d = int(obs['round'])
        rec = obs.get('receipt') or {}
        if d <= 1 or not rec or self.prev_obs is None:
            return

        y_day = d - 1
        orders = rec.get('orders', [0, 0, 0, 0])
        refunds = rec.get('refund_orders', [0, 0, 0, 0])
        entry_v = rec.get('entry_visits', [0, 0, 0])
        entry_o = rec.get('entry_orders', [0, 0, 0])
        sellout = rec.get('session_sellout', [False, False, False, False])
        live_h = int(rec.get('live_hours', 0))
        cont_h = int(rec.get('content_hours', 0))
        reg_conf = rec.get('regular_confirmed', [0, 0, 0, 0])
        rush_conf = rec.get('rush_confirmed', [0, 0, 0, 0])

        if (d - 1) // 7 == (y_day - 1) // 7:
            prev_crew = int(self.prev_obs.get('crew_hours', 40))
            cur_crew = int(obs.get('crew_hours', 0))
            burned = prev_crew - cur_crew
            cur_prep = int(obs.get('prepared_hours', 0))
            prep_burned = burned - live_h - cont_h
            if cur_crew > 0 and cur_prep < 10 and prep_burned > 0:
                if self.shift_obs_count == 0:
                    self.est_daily_shift_cap = float(burned)
                else:
                    self.est_daily_shift_cap = 0.55 * self.est_daily_shift_cap + 0.45 * float(burned)
                self.shift_obs_count += 1

        prev_lead = int(self.prev_obs.get('lead_days', 4))
        arr_reg = y_day + prev_lead
        if any(x > 0 for x in reg_conf):
            cur = self.far_inbound.setdefault(arr_reg, [0, 0, 0, 0])
            for i in range(4):
                cur[i] += int(reg_conf[i])
        if any(x > 0 for x in rush_conf):
            rl = 2 if (y_day % 2 == 0) else 3
            cur = self.far_inbound.setdefault(y_day + rl, [0, 0, 0, 0])
            for i in range(4):
                cur[i] += int(rush_conf[i])

        self.cum_orders += sum(orders)
        self.cum_refunds += sum(refunds)

        y_dow = (y_day - 1) % 7
        y_wk = float(self.prev_obs.get('weekend_outlook', 1.0))
        season = (1.18 * y_wk) if y_dow in (4, 5, 6) else (0.93 + 0.07 * y_wk)
        season = max(0.65, min(1.65, season))

        if entry_v[0] > 0:
            norm_sv = entry_v[0] / season
            self.ewma_shelf_visits = 0.68 * self.ewma_shelf_visits + 0.32 * norm_sv

        if live_h > 0 and entry_v[1] > 0:
            arr_res = int(rec.get('reservation_arrivals', 0))
            org_lv = max(20.0, (entry_v[1] - arr_res) / season) * (5.0 / max(2.0, float(live_h)))
            self.ewma_live_visits = 0.68 * self.ewma_live_visits + 0.32 * org_lv

        any_sellout = any(sellout)
        rel_p = self.prev_rel_price
        est_e = self.get_elasticity()
        price_mult = max(0.20, min(2.20, math.exp(-est_e * (rel_p - 1.0))))

        if not any_sellout and entry_v[0] >= 25 and entry_o[0] > 0:
            obs_cr0 = entry_o[0] / float(entry_v[0])
            norm_cr0 = obs_cr0 / price_mult
            self.ewma_shelf_cr = 0.72 * self.ewma_shelf_cr + 0.28 * max(0.03, min(0.45, norm_cr0))

            x = rel_p - 1.0
            y = math.log(max(0.01, obs_cr0))
            self.s_n += 1.0
            dx = x - self.mean_x
            self.mean_x += dx / self.s_n
            dy = y - self.mean_y
            self.mean_y += dy / self.s_n
            self.s_xx += dx * (x - self.mean_x)
            self.s_xy += dx * (y - self.mean_y)

        if not any_sellout and live_h > 0 and entry_v[1] >= 40:
            arr_res = int(rec.get('reservation_arrivals', 0))
            res_ord = int(rec.get('reservation_orders_estimate', 0))
            non_res_v = max(20, entry_v[1] - arr_res)
            non_res_o = max(0, entry_o[1] - res_ord)
            obs_cr1 = non_res_o / float(non_res_v)
            norm_cr1 = obs_cr1 / price_mult
            self.ewma_live_cr = 0.75 * self.ewma_live_cr + 0.25 * max(0.05, min(0.55, norm_cr1))

        if not any_sellout and entry_v[2] >= 15:
            obs_cr2 = entry_o[2] / float(entry_v[2])
            norm_cr2 = obs_cr2 / price_mult
            self.ewma_ad_cr = 0.75 * self.ewma_ad_cr + 0.25 * max(0.03, min(0.45, norm_cr2))

        tot_o = sum(orders)
        if not any_sellout and tot_o >= 18:
            target = self.cat_shares_bundled if self.prev_bundle else self.cat_shares_unbundled
            for i in range(4):
                target[i] = 0.80 * target[i] + 0.20 * (orders[i] / float(tot_o))
            s_t = sum(target)
            for i in range(4):
                target[i] /= s_t

        prev_mom = self.content_mom
        if cont_h > 0:
            new_mom = 0.68 * prev_mom + 0.34 * (cont_h / 3.0)
        else:
            new_mom = 0.76 * prev_mom

        prev_media = int((self.prev_act or {}).get('media', 0))
        prev_q = float(self.prev_obs.get('media_quote_index', 100))
        m_scale = prev_media / max(100.0, prev_q * 13.0)
        f_m = math.log1p(m_scale * (1.0 + 0.35 * new_mom))
        norm_ad_v = entry_v[2] / season

        if prev_media == 0:
            if new_mom > 0.06:
                est_base = norm_ad_v / new_mom
                self.base_ad_visits_est = 0.50 * self.base_ad_visits_est + 0.50 * max(0.0, min(260.0, est_base))
        elif f_m > 0.05:
            baseline_c = self.base_ad_visits_est * new_mom
            implied_gain = max(0.0, (norm_ad_v - baseline_c) / f_m)
            w = min(0.55, 0.25 + 0.35 * f_m)
            self.media_gain_est = (1.0 - w) * self.media_gain_est + w * min(550.0, implied_gain)

        self.content_mom = new_mom

    def get_elasticity(self):
        if self.s_xx <= 1e-6:
            return self.elast_prior
        return max(1.40, min(5.40, -self.s_xy / self.s_xx))

    def get_refund_rate(self):
        return max(0.01, min(0.24, self.cum_refunds / max(50.0, self.cum_orders)))

    def _peer_anchors(self, obs):
        peers = obs.get('peer_prices') or []
        if not peers:
            return [float(x) for x in LIST_PRICES]
        anchors = []
        for i in range(4):
            vals = [float(p[i]) for p in peers if len(p) > i]
            if not vals:
                anchors.append(float(LIST_PRICES[i]))
            else:
                p_avg = sum(vals) / len(vals)
                anchors.append(0.75 * p_avg + 0.25 * float(LIST_PRICES[i]))
        return anchors

    def _simulate_week_crew_ok(self, d, week_end, sessions_in_week, crew_h, prep_h, shift_cap):
        rem_crew = int(crew_h)
        cur_prep = int(prep_h)
        s_set = set(sessions_in_week)
        cap = int(math.ceil(shift_cap))
        for day in range(d, week_end + 1):
            if day in s_set:
                lh = min(5, rem_crew)
                if lh < 4:
                    return False, rem_crew
                rem_crew -= lh
                cur_prep = 0
                p_add = min(max(0, cap - lh), rem_crew, 10 - cur_prep)
                rem_crew -= p_add
                cur_prep += p_add
            else:
                p_add = min(cap, rem_crew, 10 - cur_prep)
                rem_crew -= p_add
                cur_prep += p_add
        return True, rem_crew

    def _expected_daily_item_demand(self, obs, target_day, is_live, rel_price, bundle_flag):
        wk = float(obs.get('weekend_outlook', 1.0))
        dow = (target_day - 1) % 7
        season = (1.18 * wk) if dow in (4, 5, 6) else (0.93 + 0.07 * wk)
        e = self.get_elasticity()
        pm = max(0.25, min(2.0, math.exp(-e * (rel_price - 1.0))))

        v_shelf = self.ewma_shelf_visits * season
        v_ad = (self.base_ad_visits_est * max(0.20, self.content_mom) + 0.16 * self.media_gain_est) * season
        tot_orders = v_shelf * self.ewma_shelf_cr * pm + v_ad * self.ewma_ad_cr * pm

        if is_live:
            peers = obs.get('peer_sessions') or []
            p_cnt = sum(1 for ps in peers if target_day in ps)
            comp = max(0.70, 1.0 - 0.055 * p_cnt)
            v_live = self.ewma_live_visits * season * comp
            res_groups = float((obs.get('reservations') or {}).get(str(target_day), 0))
            if res_groups <= 0 and target_day > int(obs['round']):
                res_groups = 40.0
            tot_orders += v_live * self.ewma_live_cr * pm + res_groups * 0.72 * min(0.85, 0.48 * pm)

        shares = self.cat_shares_bundled if bundle_flag else self.cat_shares_unbundled
        cat_o = [tot_orders * shares[i] for i in range(4)]
        item_d = [
            cat_o[0],
            cat_o[1],
            cat_o[2],
            cat_o[3] + (cat_o[0] if bundle_flag else 0.0),
        ]
        return item_d, tot_orders

    def _plan_future_sessions(self, obs):
        d = int(obs['round'])
        cur_sessions = set(int(x) for x in (obs.get('sessions') or []))
        ann_prices = obs.get('announced_prices') or {}
        peers = obs.get('peer_sessions') or []
        crew_h = int(obs.get('crew_hours', 0))
        prep_h = int(obs.get('prepared_hours', 0))

        planned = set(cur_sessions)
        cur_w = (d - 1) // 7
        week_end = min(42, (cur_w + 1) * 7)
        this_week_sessions = sorted(s for s in planned if d <= s <= week_end)

        safe_shift = round(self.est_daily_shift_cap) if self.shift_obs_count >= 1 else 7.0

        cancel_day = 0
        ok_now, _ = self._simulate_week_crew_ok(d, week_end, this_week_sessions, crew_h, prep_h, safe_shift)
        if not ok_now and len(this_week_sessions) > 1:
            cands = [s for s in this_week_sessions if s > d and str(s) not in ann_prices]
            if cands:
                res_map = obs.get('reservations') or {}
                cands.sort(key=lambda s: (res_map.get(str(s), 0), -s))
                cancel_day = cands[0]
                planned.discard(cancel_day)
                this_week_sessions.remove(cancel_day)

        for w in range(cur_w, 6):
            w_start = w * 7 + 1
            w_end = min(42, (w + 1) * 7)
            if w_end <= d:
                continue
            in_w = sorted(s for s in planned if w_start <= s <= w_end)
            if w == cur_w:
                target_cnt = 3
            else:
                target_cnt = 3 if safe_shift <= 6.8 else 2

            while len(in_w) < target_cnt:
                best_day = 0
                best_val = -1e9
                for cand in range(max(d + 1, w_start), w_end + 1):
                    if cand in planned:
                        continue
                    min_gap = min([abs(cand - s) for s in planned] + [99])
                    if min_gap < 2:
                        continue
                    if w == cur_w:
                        trial = sorted(in_w + [cand])
                        ok_c, _ = self._simulate_week_crew_ok(d, w_end, trial, crew_h, prep_h, safe_shift)
                        if not ok_c:
                            continue
                    dow = (cand - 1) % 7
                    wk_bonus = 1.26 if dow in (5, 6) else (1.18 if dow == 4 else (1.06 if dow == 2 else 0.94))
                    p_cnt = sum(1 for ps in peers if cand in ps)
                    comp_mult = 1.0 - 0.06 * p_cnt
                    lead = cand - d
                    lead_bonus = 1.08 if 2 <= lead <= 5 else (1.02 if lead <= 7 else 0.92)
                    val = wk_bonus * comp_mult * lead_bonus
                    if val > best_val:
                        best_val = val
                        best_day = cand
                if best_day == 0:
                    break
                planned.add(best_day)
                in_w.append(best_day)
                in_w.sort()

        unannounced = sorted(s for s in planned if s not in cur_sessions and d < s <= min(42, d + 6))
        announce_day = unannounced[0] if unannounced else 0
        ann_w = (announce_day - 1) // 7 if announce_day > 0 else 0
        ann_w_start = ann_w * 7 + 1
        ann_w_end = min(42, (ann_w + 1) * 7)
        ann_w_count = sum(1 for s in cur_sessions if ann_w_start <= s <= ann_w_end)
        keep_cancellable = (announce_day > 0 and ann_w_count >= 2 and (self.shift_obs_count == 0 or safe_shift >= 6.8))
        return planned, announce_day, cancel_day, keep_cancellable

    def _compute_optimal_prices(self, obs, planned_sessions, bundle_flag):
        d = int(obs['round'])
        stock = obs['stock']
        inbound = obs['inbound']
        anchors = self._peer_anchors(obs)
        e = self.get_elasticity()
        r = self.get_refund_rate()

        tot_supply = [int(x) for x in stock]
        for k in range(min(7, len(inbound))):
            if d + 1 + k <= 42:
                for i in range(4):
                    tot_supply[i] += int(inbound[k][i])
        for f_day, vec in self.far_inbound.items():
            if d + 7 < f_day <= 42:
                for i in range(4):
                    tot_supply[i] += int(vec[i])

        rem_dem = [1.0, 1.0, 1.0, 1.0]
        for tau in range(d, 43):
            is_l = (tau in planned_sessions) or (tau > d + 7 and ((tau - 1) % 7 in (2, 5, 6)))
            id_vec, _ = self._expected_daily_item_demand(obs, tau, is_l, 1.0, bundle_flag)
            for i in range(4):
                rem_dem[i] += id_vec[i]

        lead = max(1, int(obs.get('lead_days', 4)))
        short_supply = [int(x) for x in stock]
        for k in range(min(lead - 1, len(inbound))):
            for i in range(4):
                short_supply[i] += int(inbound[k][i])
        short_dem = [0.5, 0.5, 0.5, 0.5]
        for tau in range(d, min(43, d + lead)):
            id_vec, _ = self._expected_daily_item_demand(obs, tau, tau in planned_sessions, 1.0, bundle_flag)
            for i in range(4):
                short_dem[i] += id_vec[i]

        prices = [0, 0, 0, 0]
        fee_ship = 16.0 * (1.0 + r) / max(0.5, 1.0 - r)

        for i in range(4):
            overstock_ratio = tot_supply[i] / max(1.0, rem_dem[i])
            if overstock_ratio > 1.05:
                late_weight = min(1.0, max(0.25, (d - 12) / 22.0)) * min(1.0, (overstock_ratio - 1.0) * 1.8)
                c_opp = COSTS[i] * (1.0 - 0.14 * late_weight)
            else:
                c_opp = float(COSTS[i])

            if i == 0 and bundle_flag:
                item_ship = fee_ship * 0.85
            elif i == 3 and bundle_flag:
                item_ship = fee_ship * 0.35
            else:
                item_ship = fee_ship

            base_floor = (c_opp + item_ship) / 0.97
            raw_p = base_floor + anchors[i] / e

            scarcity = short_supply[i] / max(1.0, short_dem[i])
            if scarcity < 0.82:
                raw_p *= min(1.10, 1.0 + 0.11 * (0.82 - scarcity))
            elif overstock_ratio > 1.15 and d >= 24:
                disc = min(0.16, 0.06 * (overstock_ratio - 1.08) * ((d - 20) / 16.0))
                raw_p *= (1.0 - disc)

            salvage_floor = int(math.ceil((0.90 * COSTS[i] + item_ship + 8.0) / 0.97))
            normal_min = int(round(min(anchors[i], LIST_PRICES[i]) * (0.79 if d >= 26 else 0.85)))
            low_bound = max(salvage_floor, normal_min)
            high_bound = int(round(max(anchors[i], LIST_PRICES[i]) * 1.08))
            prices[i] = max(low_bound, min(high_bound, int(round(raw_p))))

        if d == 2 and (d not in (obs.get('sessions') or [])):
            prices = [max(1, int(round(p * 0.94))) for p in prices]
        elif d == 4 and (d not in (obs.get('sessions') or [])):
            prices = [max(1, int(round(p * 1.04))) for p in prices]
        elif d == 5 and (d not in (obs.get('sessions') or [])):
            prices = [max(1, int(round(p * 0.96))) for p in prices]

        return prices, tot_supply, rem_dem

    def decide(self, obs):
        if int(obs.get('round', 1)) == 1:
            self.reset()
        self._update_from_receipt(obs)

        d = int(obs['round'])
        stock = [int(x) for x in obs['stock']]
        inbound = obs['inbound']
        supplier = [int(x) for x in obs['supplier']]
        expedited = [int(x) for x in obs['expedited']]
        sessions = [int(x) for x in (obs.get('sessions') or [])]
        ann_prices = obs.get('announced_prices') or {}
        cash_fen = int(obs['cash_fen'])
        crew_h = int(obs.get('crew_hours', 0))
        prep_h = int(obs.get('prepared_hours', 0))

        is_today_sched = (d in sessions)
        est_tent_today = 55.0 if is_today_sched else 22.0
        if stock[3] < max(10, int(est_tent_today * 1.15)) and stock[0] > stock[3]:
            bundle_flag = False
        else:
            bundle_flag = True

        planned_sessions, announce_day, cancel_day, keep_cancellable = self._plan_future_sessions(obs)

        cur_w = (d - 1) // 7
        week_end = min(42, (cur_w + 1) * 7)
        rem_planned_this_week = sorted(s for s in planned_sessions if d < s <= week_end and s != cancel_day)

        if is_today_sched:
            live_today = (crew_h > 0)
        else:
            has_stock = (stock[0] + stock[1] >= 25 and stock[2] + stock[3] >= 35)
            if (d == week_end) and crew_h >= 3 and has_stock:
                live_today = True
                planned_sessions.add(d)
            elif (d == week_end - 1) and not rem_planned_this_week and crew_h >= 12 and has_stock:
                live_today = True
                planned_sessions.add(d)
            else:
                live_today = False

        prices, tot_supply, rem_dem = self._compute_optimal_prices(obs, planned_sessions, bundle_flag)
        anchors = self._peer_anchors(obs)

        cap_today = ann_prices.get(str(d))
        eff_today = [min(prices[i], int(cap_today[i])) if cap_today else prices[i] for i in range(4)]
        rel_p_today = sum(eff_today[i] / max(1.0, anchors[i]) for i in range(4)) / 4.0

        offer_prices = None
        if announce_day > 0 and not keep_cancellable:
            offer_prices = []
            for i in range(4):
                salv_f = int(math.ceil((COSTS[i] + 20.0) / 0.97))
                op = max(salv_f, int(round(prices[i] * 0.975)))
                offer_prices.append(op)
            if not live_today and not cap_today:
                prices = [int(round(prices[i] * 1.015)) for i in range(4)]
                eff_today = list(prices)
                rel_p_today = sum(eff_today[i] / max(1.0, anchors[i]) for i in range(4)) / 4.0

        lead = max(1, int(obs.get('lead_days', 4)))
        t_reg = d + lead
        rush_lead = 2 if (d % 2 == 0) else 3
        t_rush = d + rush_lead

        inb_by_day = {}
        for k in range(min(7, len(inbound))):
            inb_by_day[d + 1 + k] = [int(x) for x in inbound[k]]
        for f_day, vec in self.far_inbound.items():
            if f_day > d + 7:
                inb_by_day[f_day] = list(vec)

        daily_dem = {}
        for tau in range(d, 43):
            cap_tau = ann_prices.get(str(tau))
            p_tau = [min(prices[i], int(cap_tau[i])) if cap_tau else prices[i] for i in range(4)]
            rp_tau = sum(p_tau[i] / max(1.0, anchors[i]) for i in range(4)) / 4.0
            is_l = (tau in planned_sessions) or (tau > d + 7 and ((tau - 1) % 7 in (2, 5, 6)))
            id_vec, _ = self._expected_daily_item_demand(obs, tau, is_l, rp_tau, bundle_flag)
            daily_dem[tau] = id_vec

        buy_req = [0, 0, 0, 0]
        rush_req = [0, 0, 0, 0]

        for i in range(4):
            if t_rush <= 40 and t_rush < t_reg:
                sim_s = float(stock[i])
                for tau in range(d, t_rush):
                    if tau > d:
                        sim_s += inb_by_day.get(tau, [0, 0, 0, 0])[i]
                    sim_s = max(0.0, sim_s - daily_dem[tau][i])

                s_enter = sim_s
                sim_s += inb_by_day.get(t_rush, [0, 0, 0, 0])[i]
                shortfall = 0.0
                for tau in range(t_rush, min(43, t_reg)):
                    if tau > t_rush:
                        sim_s += inb_by_day.get(tau, [0, 0, 0, 0])[i]
                    need = daily_dem[tau][i] * (1.12 if tau in planned_sessions else 1.05)
                    if sim_s < need:
                        shortfall += (need - sim_s)
                        sim_s = 0.0
                    else:
                        sim_s -= need

                rem_d_rush = sum(daily_dem[tau][i] for tau in range(t_rush, 43))
                post_inb = sum(inb_by_day.get(tau, [0, 0, 0, 0])[i] for tau in range(t_rush, 43))
                max_horizon_rush = max(0.0, rem_d_rush * 0.94 - (s_enter + post_inb))
                r_qty = int(round(min(shortfall, max_horizon_rush)))
                if r_qty >= 2:
                    rush_req[i] = min(r_qty, supplier[i], expedited[i])

            if t_reg <= 41:
                sim_s = float(stock[i])
                for tau in range(d, t_reg):
                    if tau > d:
                        add_inb = inb_by_day.get(tau, [0, 0, 0, 0])[i]
                        if tau == t_rush:
                            add_inb += rush_req[i]
                        sim_s += add_inb
                    sim_s = max(0.0, sim_s - daily_dem[tau][i])

                post_treg_inb = sum(inb_by_day.get(tau, [0, 0, 0, 0])[i] for tau in range(t_reg, 43))
                if t_rush >= t_reg:
                    post_treg_inb += rush_req[i]

                avail_at_treg = sim_s + post_treg_inb
                cover_span = max(5, lead + 1) if t_reg <= 32 else 4
                cover_end = min(42, t_reg + cover_span)
                win_dem = sum(daily_dem[tau][i] for tau in range(t_reg, cover_end + 1))
                safety_mult = 1.24 if t_reg <= 28 else (1.12 if t_reg <= 34 else 0.95)
                target_win = win_dem * safety_mult

                rem_h_dem = sum(daily_dem[tau][i] for tau in range(t_reg, 43))
                if t_reg <= 32:
                    h_taper = 1.04
                elif t_reg <= 37:
                    h_taper = 0.97 - 0.016 * (t_reg - 32)
                else:
                    h_taper = 0.88 - 0.025 * (t_reg - 37)
                horizon_cap = rem_h_dem * h_taper

                desired = min(target_win, horizon_cap) - avail_at_treg
                b_qty = max(0, int(round(desired)))
                buy_req[i] = min(b_qty, max(0, supplier[i] - rush_req[i]))

        r_rate = self.get_refund_rate()
        shares_now = self.cat_shares_bundled if bundle_flag else self.cat_shares_unbundled
        avg_order_margin = 0.0
        for i in range(4):
            if i == 0 and bundle_flag:
                p_o = eff_today[0] + eff_today[3]
                c_o = COSTS[0] + COSTS[3]
            else:
                p_o = eff_today[i]
                c_o = COSTS[i]
            m_i = (1.0 - r_rate) * (0.97 * p_o - c_o) - 16.0 * (1.0 + r_rate)
            avg_order_margin += shares_now[i] * m_i

        safe_shift = round(self.est_daily_shift_cap) if self.shift_obs_count >= 1 else 7.0
        lh_today = min(5, crew_h) if live_today else 0
        crew_after_live_and_cont = crew_h - lh_today - 3
        if crew_after_live_and_cont >= 0:
            prep_after = (0 if lh_today > 0 else prep_h) + min(
                max(0, int(math.ceil(safe_shift)) - lh_today - 3),
                crew_after_live_and_cont,
                10 - (0 if lh_today > 0 else prep_h),
            )
            crew_rem_tom = crew_after_live_and_cont - (prep_after - (0 if lh_today > 0 else prep_h))
            ok_with_content, _ = self._simulate_week_crew_ok(
                d + 1, week_end, rem_planned_this_week, crew_rem_tom, prep_after, safe_shift
            )
        else:
            ok_with_content = False

        stock_healthy = (stock[0] + stock[1] >= 35 and stock[2] >= 25 and (not bundle_flag or stock[3] >= 30))
        est_content_orders = 0.72 * max(15.0, self.base_ad_visits_est) * self.ewma_ad_cr
        want_content = (
            d <= 38
            and stock_healthy
            and ok_with_content
            and self.content_mom < 0.65
            and (est_content_orders * avg_order_margin > 950.0 or d == 1)
        )

        dow = (d - 1) % 7
        is_baseline_probe_day = (not live_today) and (d in (2, 8, 15, 22, 29))
        wk = float(obs.get('weekend_outlook', 1.0))
        season = (1.18 * wk) if dow in (4, 5, 6) else (0.93 + 0.07 * wk)
        quote = float(obs.get('media_quote_index', 100))
        pm_today = max(0.25, min(2.0, math.exp(-self.get_elasticity() * (rel_p_today - 1.0))))

        eff_mom = self.content_mom * 0.72 + (0.32 if want_content else 0.0)
        k_scale = (1.0 + 0.35 * eff_mom) / max(100.0, quote * 13.0)
        conv_per_ad_visit = self.ewma_ad_cr * pm_today + (0.32 * self.ewma_live_cr * pm_today if live_today else 0.0)

        if is_baseline_probe_day or not stock_healthy or avg_order_margin <= 25.0 or k_scale <= 0:
            media_yuan = 0
        elif d == 1:
            media_yuan = 500
        else:
            numer = season * self.media_gain_est * conv_per_ad_visit * avg_order_margin * k_scale
            hurdle = 1.28 if live_today else 1.58
            opt_m = (numer / hurdle - 1.0) / k_scale
            _, base_orders_today = self._expected_daily_item_demand(obs, d, live_today, rel_p_today, bundle_flag)
            max_orders_from_stock = min(
                stock[0] / max(0.05, shares_now[0]),
                stock[1] / max(0.05, shares_now[1]),
                stock[2] / max(0.05, shares_now[2]),
                stock[3] / max(0.05, shares_now[3] + (shares_now[0] if bundle_flag else 0.0)),
            )
            spare_order_cap = max(0.0, max_orders_from_stock * 0.94 - base_orders_today)
            if spare_order_cap <= 3.0:
                media_yuan = 0
            else:
                gain_scale = min(1.5, max(0.4, self.media_gain_est / 140.0))
                cap_m = int((3800 if live_today else 850) * gain_scale)
                media_yuan = max(0, min(cap_m, int(round(opt_m))))

        reserve_req = [0, 0, 0, 0]
        if cap_today and not live_today and d < 42:
            for i in range(4):
                if int(cap_today[i]) < prices[i] * 0.93 and stock[i] < daily_dem[d][i] * 2.2:
                    reserve_req[i] = max(0, int(stock[i] * 0.5))

        payouts = obs.get('payouts_fen') or []
        inflow_3d = sum(int(x) for x in payouts[:3])
        usable_cash_fen = max(0, cash_fen - 500)
        soft_budget_fen = usable_cash_fen
        if cash_fen + inflow_3d < 4800000:
            soft_budget_fen = max(0, min(usable_cash_fen, int(usable_cash_fen * 0.65)))

        rem_hard = usable_cash_fen
        rem_soft = soft_budget_fen

        final_rush = [0, 0, 0, 0]
        item_order_prio = sorted(
            range(4),
            key=lambda i: ((eff_today[i] * 0.97 - COSTS[i]) / COSTS[i]) * (1.5 if (i == 3 and bundle_flag) else 1.0),
            reverse=True,
        )
        for i in item_order_prio:
            if rush_req[i] > 0:
                uc = SAFE_RUSH_COSTS_FEN[i]
                can_q = min(rush_req[i], rem_hard // uc)
                final_rush[i] = int(can_q)
                rem_hard -= final_rush[i] * uc
                rem_soft = max(0, rem_soft - final_rush[i] * uc)

        final_buy = [0, 0, 0, 0]
        for i in range(4):
            buy_req[i] = min(buy_req[i], max(0, supplier[i] - final_rush[i]))

        tot_buy_fen = sum(buy_req[i] * COSTS_FEN[i] for i in range(4))
        budget_for_buy = rem_hard if any(stock[i] < daily_dem[d][i] * 2.0 for i in range(4)) else rem_soft
        if tot_buy_fen <= budget_for_buy:
            final_buy = list(buy_req)
            rem_hard -= tot_buy_fen
            rem_soft = max(0, rem_soft - tot_buy_fen)
        elif budget_for_buy > 0 and tot_buy_fen > 0:
            scale = budget_for_buy / float(tot_buy_fen)
            for i in item_order_prio:
                uc = COSTS_FEN[i]
                q = min(buy_req[i], int(buy_req[i] * scale), rem_hard // uc)
                final_buy[i] = max(0, int(q))
                rem_hard -= final_buy[i] * uc
                rem_soft = max(0, rem_soft - final_buy[i] * uc)

        final_content = False
        if want_content and rem_soft >= 80000 and rem_hard >= 80000:
            final_content = True
            rem_hard -= 80000
            rem_soft -= 80000

        final_media = 0
        if media_yuan > 0 and rem_soft >= 10000 and rem_hard >= 10000:
            final_media = min(int(media_yuan), rem_soft // 100, rem_hard // 100)
            rem_hard -= final_media * 100

        raw_action = {
            'prices': prices,
            'buy': final_buy,
            'rush': final_rush,
            'reserve': reserve_req,
            'live': bool(live_today),
            'content': bool(final_content),
            'bundle': bool(bundle_flag),
            'media': int(final_media),
        }
        if cancel_day > 0:
            raw_action['cancel'] = int(cancel_day)
        if announce_day > 0:
            raw_action['announce'] = int(announce_day)
            if offer_prices is not None:
                raw_action['offer_prices'] = offer_prices

        safe_action = self._sanitize_action(obs, raw_action)

        self.prev_obs = obs
        self.prev_act = safe_action
        self.prev_eff_prices = eff_today
        self.prev_bundle = safe_action['bundle']
        self.prev_rel_price = rel_p_today
        return safe_action

    def _sanitize_action(self, obs, act):
        d = int(obs['round'])
        cash_fen = int(obs['cash_fen'])
        stock = [int(x) for x in obs['stock']]
        supplier = [int(x) for x in obs['supplier']]
        expedited = [int(x) for x in obs['expedited']]
        sessions = set(int(x) for x in (obs.get('sessions') or []))
        ann_prices = obs.get('announced_prices') or {}

        out = {}
        p = act.get('prices', list(LIST_PRICES))
        out['prices'] = [int(max(1, min(MAX_SAFE_INT, int(p[i])))) for i in range(4)]

        res = act.get('reserve', [0, 0, 0, 0])
        out['reserve'] = [int(max(0, min(stock[i], int(res[i])))) for i in range(4)]

        out['live'] = True if bool(act.get('live', d in sessions)) else False
        out['bundle'] = True if bool(act.get('bundle', True)) else False

        c_day = int(act.get('cancel', 0))
        if d < c_day <= 42 and c_day in sessions and str(c_day) not in ann_prices:
            out['cancel'] = int(c_day)
            eff_sessions = sessions - {c_day}
        else:
            eff_sessions = set(sessions)

        a_day = int(act.get('announce', 0))
        if d < a_day <= 42 and a_day not in eff_sessions and str(a_day) not in ann_prices:
            out['announce'] = int(a_day)
            if 'offer_prices' in act and act['offer_prices'] is not None:
                op = act['offer_prices']
                if len(op) == 4:
                    out['offer_prices'] = [int(max(1, min(MAX_SAFE_INT, int(op[i])))) for i in range(4)]

        if cash_fen <= 0:
            out['buy'] = [0, 0, 0, 0]
            out['rush'] = [0, 0, 0, 0]
            out['content'] = False
            out['media'] = 0
            return out

        buy = [int(max(0, min(supplier[i], int(act.get('buy', [0, 0, 0, 0])[i])))) for i in range(4)]
        rush = [
            int(max(0, min(max(0, supplier[i] - buy[i]), expedited[i], int(act.get('rush', [0, 0, 0, 0])[i]))))
            for i in range(4)
        ]
        content = True if bool(act.get('content', False)) else False
        media = int(max(0, int(act.get('media', 0))))

        def total_cost_fen(b_vec, r_vec, c_flag, m_val):
            return (
                sum(b_vec[i] * COSTS_FEN[i] for i in range(4))
                + sum(r_vec[i] * SAFE_RUSH_COSTS_FEN[i] for i in range(4))
                + (80000 if c_flag else 0)
                + m_val * 100
            )

        if total_cost_fen(buy, rush, content, media) > cash_fen:
            over = total_cost_fen(buy, rush, content, media) - cash_fen
            trim_m = min(media, (over + 99) // 100)
            media -= int(trim_m)
        if total_cost_fen(buy, rush, content, media) > cash_fen and content:
            content = False
        while total_cost_fen(buy, rush, content, media) > cash_fen and any(x > 0 for x in buy):
            for i in range(4):
                if buy[i] > 0:
                    buy[i] = max(0, buy[i] - max(1, buy[i] // 5))
        while total_cost_fen(buy, rush, content, media) > cash_fen and any(x > 0 for x in rush):
            for i in range(4):
                if rush[i] > 0:
                    rush[i] = max(0, rush[i] - max(1, rush[i] // 5))
        if total_cost_fen(buy, rush, content, media) > cash_fen:
            buy = [0, 0, 0, 0]
            rush = [0, 0, 0, 0]
            content = False
            media = 0

        out['buy'] = buy
        out['rush'] = rush
        out['content'] = content
        out['media'] = media
        return out


_STRATEGY = AdaptiveShopStrategy()


def decide(observation):
    return _STRATEGY.decide(observation)
