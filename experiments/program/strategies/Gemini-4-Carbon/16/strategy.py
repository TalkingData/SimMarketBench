import math

DISTRICTS = tuple(f'D{i:02d}' for i in range(1, 19))
SLOTS = ('day', 'night')
CATEGORIES = ('grocery', 'fresh', 'beverage', 'care', 'home', 'pet')


def _zone_of(district):
    return (int(district[1:]) - 1) // 6


class _StrategyEngine:
    def __init__(self):
        self.reset()

    def reset(self):
        self.last_round = 0
        self.known_quotes = {}
        self.last_offers = {}
        self.min_reject_eff = {}
        self.reject_counts = {}
        self.quote_outcomes = []
        self.unquoted_outcomes = []
        self.prev_cat_req = {}
        self.signed_terms = {}
        self.est_rep_rate = 0.24

    def _est_merchant_units(self, m):
        wcap = int(m['weekly_capacity'])
        if wcap <= 0:
            return 0.0
        rb = m.get('reserved_band')
        rib = m.get('rival_orders_band')
        if rb is not None and len(rb) == 2:
            res = 0.5 * (rb[0] + rb[1])
            cap_est = max(1.0, wcap - res)
        elif rib is not None and len(rib) == 2:
            res = 0.5 * (rib[0] + rib[1])
            cap_est = max(1.0, wcap - res)
        else:
            cap_est = max(1.0, wcap * 0.72)
        if m.get('joined') and m.get('status') == 'active' and m.get('last_listed_units', 0) > 0:
            raw_last = float(m['last_listed_units'])
            if m.get('service_request', 'none') != 'none' and int(m.get('last_support_week', 0)) != self.last_round - 1:
                raw_last = min(float(wcap), raw_last / 0.78)
            return 0.60 * raw_last + 0.40 * cap_est
        return cap_est

    def _update_learning(self, obs):
        rnd = int(obs['round'])
        if rnd == 1 or rnd <= self.last_round:
            self.reset()
        self.last_round = rnd

        rc = obs.get('last_receipt') or {}
        if rc.get('orders', 0) > 100:
            obs_rep = float(rc.get('repeat_orders', 0)) / float(rc['orders'])
            self.est_rep_rate = max(0.08, min(0.35, 0.5 * self.est_rep_rate + 0.5 * obs_rep))

        merchants = obs['merchants']
        m_by_id = {int(m['id']): m for m in merchants}
        for mid, m in m_by_id.items():
            qb = m.get('requested_bonus_yuan')
            if qb is not None:
                self.known_quotes[mid] = int(qb)

        if self.last_offers:
            for mid, info in self.last_offers.items():
                m = m_by_id.get(mid)
                if m is None:
                    continue
                b_off, p_off, q_ref, est_u = info
                eff_b = b_off + (p_off - 1) * (0.55 * m['weekly_capacity'])
                accepted = bool(m['joined'])
                if accepted:
                    self.signed_terms[mid] = (rnd - 1, b_off, p_off)
                else:
                    prev_min = self.min_reject_eff.get(mid, 0.0)
                    if eff_b > prev_min:
                        self.min_reject_eff[mid] = eff_b
                    self.reject_counts[mid] = self.reject_counts.get(mid, 0) + 1
                if q_ref is not None:
                    self.quote_outcomes.append((q_ref, eff_b, accepted))
                else:
                    self.unquoted_outcomes.append((m['weekly_capacity'], eff_b, accepted))
            self.last_offers = {}

    def _calibrated_quote_params(self):
        if not self.quote_outcomes:
            return None
        n = len(self.quote_outcomes)
        acc = sum(1 for _, _, ok in self.quote_outcomes if ok)
        acc_rate = acc / float(n)
        rej_ratios = []
        acc_ratios = []
        for q, eff, ok in self.quote_outcomes:
            r = (eff - 12.0) / max(25.0, float(q))
            if ok:
                acc_ratios.append(r)
            else:
                rej_ratios.append(r)
        if not rej_ratios:
            min_acc = min(acc_ratios) if acc_ratios else 1.05
            mult = max(1.00, min_acc - 0.03)
            pad = 2.0 if mult <= 1.015 else 8.0
            return mult, pad, max(0.90, acc_rate)
        rej_ratios.sort()
        max_rej = rej_ratios[min(len(rej_ratios) - 1, int(0.88 * len(rej_ratios)))]
        best_mult = max_rej + 0.045
        if acc_ratios:
            low_acc = sorted(r for r in acc_ratios if r > max_rej)
            if low_acc:
                cand = low_acc[min(len(low_acc) - 1, int(0.22 * len(low_acc)))]
                best_mult = 0.55 * best_mult + 0.45 * max(max_rej + 0.02, cand)
        if acc_rate < 0.50:
            best_mult = max(best_mult, max_rej + 0.09)
        mult = min(2.60, max(1.01, best_mult))
        pad = 28.0 if acc_rate < 0.68 else 14.0
        est_p = min(0.94, max(0.50, acc_rate + 0.18))
        return mult, pad, est_p

    def _estimate_unquoted_base(self, merchants):
        ratios = []
        fixed_vals = []
        for m in merchants:
            q = m.get('requested_bonus_yuan')
            if q is None:
                q = self.known_quotes.get(m['id'])
            if q is not None and m['weekly_capacity'] > 0:
                ratios.append(float(q) / float(m['weekly_capacity']))
                fixed_vals.append(float(q))
        if ratios:
            ratios.sort()
            fixed_vals.sort()
            med_ratio = ratios[int(0.53 * len(ratios))]
            med_abs = fixed_vals[int(0.53 * len(fixed_vals))]
            return med_ratio, med_abs
        if self.unquoted_outcomes:
            rejs = sorted(eff for _, eff, ok in self.unquoted_outcomes if not ok)
            accs = sorted(eff for _, eff, ok in self.unquoted_outcomes if ok)
            if rejs:
                base_v = rejs[int(0.8 * len(rejs))] * 1.12
                return base_v / 40.0, base_v
            if accs:
                base_v = accs[int(0.22 * len(accs))] * 0.95
                return base_v / 40.0, base_v
        return 11.0, 430.0

    def _price_merchant(self, m, rnd, calib, med_ratio, med_abs, cash_tight_factor, raw_val_yuan):
        mid = int(m['id'])
        wcap = int(m['weekly_capacity'])
        umargin = int(m['unit_margin_fen'])
        q = m.get('requested_bonus_yuan')
        if q is None:
            q = self.known_quotes.get(mid)

        per_ord = 1
        if umargin < 115 and rnd <= 10 and cash_tight_factor < 0.80:
            per_ord = 2
        elif cash_tight_factor > 1.35:
            per_ord = 0

        if calib is None:
            q_est = max(60.0, float(q) if q is not None else (0.45 * med_ratio * wcap + 0.55 * med_abs))
            wk_val = raw_val_yuan / max(1.0, 12.65 - (rnd + 1.35))
            rej_loss = 80.0 + wk_val
            ratio = rej_loss / q_est
            shade = min(0.165, max(0.015, 0.21 * (ratio / (ratio + 0.32))))
            mult = 1.04 + shade
            pad = 10.0 + 24.0 * (shade / 0.165)
            est_p = 0.83 + 0.11 * (shade / 0.165)
        else:
            mult, pad, est_p = calib

        if q is not None:
            target_eff = float(q) * mult + pad
            p_join = est_p
        else:
            est_q = 0.45 * (med_ratio * wcap) + 0.55 * med_abs
            target_eff = est_q * (mult + 0.035) + pad + 12.0
            p_join = max(0.42, est_p - 0.14)

        if mid in self.min_reject_eff:
            rej_cnt = self.reject_counts.get(mid, 1)
            bump = self.min_reject_eff[mid] * (1.13 + 0.04 * min(3, rej_cnt)) + 26.0
            if bump > target_eff:
                target_eff = bump
                p_join = max(0.40, p_join - 0.08 * rej_cnt)

        sub_offset = (per_ord - 1) * (0.50 * wcap)
        bonus_yuan = max(0, int(math.ceil(target_eff - sub_offset)))
        return bonus_yuan, per_ord, p_join, q

    def decide(self, obs):
        self._update_learning(obs)
        rnd = int(obs['round'])
        avail_cash = int(obs['available_cash_fen'])
        max_hours = int(obs['field_hours'])
        max_shifts = int(obs['dispatch_shifts'])
        cur_staff = [int(x) for x in obs['staffing']]
        merchants = obs['merchants']

        exp_req = {}
        fut_req_map = {}
        base_stock = {}
        sched_riders = {}
        cell_rider_tight_hist = {}
        rep_mult_eq = self.est_rep_rate / max(0.40, 1.0 - self.est_rep_rate)

        for cell in obs['cells']:
            d = cell['district']
            s = cell['slot']
            sched_riders[(d, s)] = int(cell['scheduled_riders'])
            tot_rm = 0
            tot_req = 0
            for cs in cell['categories']:
                c = cs['category']
                req_last = int(cs['requests'])
                so_last = int(cs['stockouts'])
                rm_last = int(cs['rider_misses'])
                st_sched = int(cs['scheduled_stock'])
                tot_rm += rm_last
                tot_req += req_last
                key = (d, s, c)
                prev_r = self.prev_cat_req.get(key, req_last)
                if rnd > 1 and prev_r > 0:
                    trend = max(0.90, min(1.20, req_last / float(prev_r)))
                else:
                    trend = 1.01
                est_r = req_last * (0.68 + 0.32 * trend)
                self.prev_cat_req[key] = req_last
                exp_req[key] = est_r
                # Steady-state future demand accounts for repeat orders unlocked once stockouts are filled
                unmet = so_last + 0.5 * rm_last
                fut_r = est_r + min(est_r * 0.36, unmet * rep_mult_eq * 0.85)
                fut_req_map[key] = max(est_r * 1.02, fut_r)
                base_stock[key] = float(st_sched)
            cell_rider_tight_hist[(d, s)] = (tot_rm > 0.08 * max(1, tot_req))

        cur_rec_stock = {k: 0.0 for k in exp_req}
        fut_rec_stock = {k: 0.0 for k in exp_req}
        for m in merchants:
            if not m['joined']:
                continue
            key = (m['district'], m['slot'], m['category'])
            u = self._est_merchant_units(m)
            st = m['status']
            if st == 'active' or (st == 'onboarding' and int(m['activation_week']) <= rnd):
                eff_u = u * (0.75 if m['service_request'] != 'none' else 1.0)
                cur_rec_stock[key] += eff_u
                fut_rec_stock[key] += u
            elif st == 'onboarding' and int(m['activation_week']) > rnd:
                fut_rec_stock[key] += u

        cur_gap = {}
        fut_gap = {}
        fut_surplus = {}
        cell_cur_want = {(d, s): 0.0 for d in DISTRICTS for s in SLOTS}
        cell_fut_want = {(d, s): 0.0 for d in DISTRICTS for s in SLOTS}
        for key, r_val in exp_req.items():
            d, s, c = key
            f_req = fut_req_map[key]
            c_sup = base_stock[key] + cur_rec_stock[key]
            f_sup = base_stock[key] + fut_rec_stock[key]
            cur_gap[key] = max(0.0, r_val - c_sup)
            fut_gap[key] = max(0.0, f_req - f_sup)
            fut_surplus[key] = max(0.0, f_sup - f_req)
            cell_cur_want[(d, s)] += min(r_val, c_sup)
            cell_fut_want[(d, s)] += min(f_req, f_sup)

        def calc_shift_need(want_map):
            need = 0.0
            for d in DISTRICTS:
                for s in SLOTS:
                    def_r = want_map[(d, s)] - sched_riders[(d, s)]
                    if def_r > 11.0:
                        need += def_r / 20.0
            return need

        est_cur_shift_need = calc_shift_need(cell_cur_want)
        est_fut_shift_need = calc_shift_need(cell_fut_want)

        def shift_order_margin_fen(shift_need):
            if max_shifts <= 0 or shift_need >= max_shifts * 0.96:
                return 0.0
            if shift_need >= max_shifts * 0.78:
                frac = (max_shifts * 0.96 - shift_need) / max(1.0, max_shifts * 0.18)
                return 175.0 * frac
            return 185.0

        cash_tight_factor = 32000000.0 / max(1000000.0, float(avail_cash))

        zone_hours = [0, 0, 0]
        reserved_fen = 0

        def marginal_borrow_fen(z, add_h):
            before = max(0, zone_hours[z] - cur_staff[z])
            after = max(0, zone_hours[z] + add_h - cur_staff[z])
            return (after - before) * 2000

        prelim_shifts = min(max_shifts, int(est_cur_shift_need + 4))
        dispatch_cash_reserve = min(avail_cash // 2, prelim_shifts * 6000)

        # 2. Positive-NPV Support & Matched Special Service Selection
        support_candidates = []
        rem_weeks_after = max(0, 12 - rnd)
        for m in merchants:
            if not m['joined']:
                continue
            mid = int(m['id'])
            d, s, c = m['district'], m['slot'], m['category']
            key = (d, s, c)
            z = _zone_of(d)
            sh = int(m['support_hours'])
            st = m['status']
            sreq = m['service_request']
            u = self._est_merchant_units(m)
            wcap = float(m['weekly_capacity'])
            if u <= 0:
                continue

            spare_r_now = max(0.0, sched_riders[(d, s)] - cell_cur_want[(d, s)])
            spare_r_fut = max(0.0, sched_riders[(d, s)] - cell_fut_want[(d, s)])
            sh_m_now = shift_order_margin_fen(est_cur_shift_need)
            sh_m_fut = shift_order_margin_fen(est_fut_shift_need)

            def value_orders(ord_cnt, spare_r, sh_m):
                free_o = min(ord_cnt, spare_r)
                sh_o = max(0.0, ord_cnt - free_o)
                rep_b = 1.10 if (rnd <= 8 and free_o > 0 and not cell_rider_tight_hist[(d, s)]) else 1.0
                return free_o * 500.0 * rep_b + sh_o * sh_m

            val_fen = 0.0
            gain_u = 0.0
            if st == 'dormant':
                gain_u = u
                exp_sell = min(u, cur_gap[key])
                est_prof = exp_sell * m['unit_margin_fen'] - u * 40.0 - 250.0
                keep_wks = 1.0 + (min(2.6, rem_weeks_after * 0.72) if est_prof >= 0 else 0.0)
                val_now = value_orders(exp_sell, spare_r_now, sh_m_now)
                val_fut = value_orders(min(u, fut_gap[key]), spare_r_fut, sh_m_fut) * (keep_wks - 1.0)
                val_fen = val_now + val_fut
            elif st == 'active':
                if sreq in ('assortment', 'picking'):
                    no_srv_u = 0.75 * u
                    with_srv_u = min(wcap, 1.25 * u + 3.0)
                    gain_u = max(0.0, with_srv_u - no_srv_u)
                else:
                    gain_u = max(0.0, min(wcap, 1.12 * u + 3.0) - u)
                imm_sell = min(gain_u, cur_gap[key])
                val_imm = value_orders(imm_sell, spare_r_now, sh_m_now)

                own_p = int(m['last_own_profit_fen'])
                at_risk = 0.0
                if int(m['contract_until']) <= rnd and own_p < 200 and rem_weeks_after >= 1:
                    at_risk = 0.90
                elif own_p < 0 and rem_weeks_after >= 1:
                    at_risk = 0.80
                elif sreq in ('assortment', 'picking') and own_p < 260 and rem_weeks_after >= 1:
                    at_risk = 0.35

                val_ret = 0.0
                if at_risk > 0.0:
                    non_redundant_u = max(0.0, u - fut_surplus[key])
                    if non_redundant_u > 2.0:
                        # Only retain if store can survive future weeks or remaining horizon is short
                        horizon = min(2.2, rem_weeks_after * 0.65) if own_p >= -180 else 0.95
                        val_ret = at_risk * value_orders(non_redundant_u, spare_r_fut, sh_m_fut) * horizon
                val_fen = val_imm + val_ret
            elif st == 'onboarding' and sreq in ('assortment', 'picking') and int(m['activation_week']) == rnd:
                no_srv_u = 0.75 * u
                with_srv_u = min(wcap, 1.25 * u + 3.0)
                gain_u = max(0.0, with_srv_u - no_srv_u)
                imm_sell = min(gain_u, cur_gap[key])
                val_fen = value_orders(imm_sell, spare_r_now, sh_m_now)

            if val_fen > 11200.0 + sh * 250.0:
                kind = sreq if sreq in ('assortment', 'picking') else 'support'
                score = (val_fen - 10000.0) / float(sh)
                support_candidates.append((score, val_fen, mid, z, sh, kind, key, u, gain_u, st))

        support_candidates.sort(key=lambda x: x[0], reverse=True)
        chosen_support, chosen_service = [], []
        for score, val_fen, mid, z, sh, kind, key, u, gain_u, st in support_candidates:
            if sum(zone_hours) + sh > max_hours:
                continue
            tot_cost = 10000 + marginal_borrow_fen(z, sh)
            if val_fen <= tot_cost + 1200 or reserved_fen + tot_cost > avail_cash - dispatch_cash_reserve:
                continue
            d, s, _ = key
            if st == 'dormant' and cur_gap[key] < 5.0 and fut_gap[key] < 6.0:
                continue
            if st != 'dormant' and cur_gap[key] < 3.0 and fut_surplus[key] >= u:
                continue
            zone_hours[z] += sh
            reserved_fen += tot_cost
            if kind == 'support':
                chosen_support.append(mid)
            else:
                chosen_service.append({'merchant': mid, 'kind': kind})
            used_c = min(gain_u, cur_gap[key])
            cur_gap[key] = max(0.0, cur_gap[key] - gain_u)
            if st == 'dormant':
                fut_gap[key] = max(0.0, fut_gap[key] - u)
                cell_fut_want[(d, s)] += min(u, used_c)
            cell_cur_want[(d, s)] += used_c
            est_cur_shift_need = calc_shift_need(cell_cur_want)

        # 3. Recruitment Optimization
        chosen_recruit = []
        if rnd <= 11:
            calib = self._calibrated_quote_params()
            med_ratio, med_abs = self._estimate_unquoted_base(merchants)
            sub_weeks = 2 if rnd <= 10 else 1
            exp_active_weeks = max(0.0, 12.65 - (rnd + 1.35))
            if rnd == 11:
                exp_active_weeks = 0.65

            rec_pool = []
            for m in merchants:
                if m['joined']:
                    continue
                d, s, c = m['district'], m['slot'], m['category']
                key = (d, s, c)
                if fut_gap[key] < 3.0:
                    continue
                u = self._est_merchant_units(m)
                if u <= 0:
                    continue
                prelim_sell = min(u, fut_gap[key])
                spare_r = max(0.0, sched_riders[(d, s)] - cell_fut_want[(d, s)])
                sh_m0 = shift_order_margin_fen(est_fut_shift_need) / 100.0
                prelim_wk_yuan = (min(prelim_sell, spare_r) * 5.0 + max(0.0, prelim_sell - spare_r) * sh_m0) * exp_active_weeks
                bonus, per_ord, p_join, q_ref = self._price_merchant(m, rnd, calib, med_ratio, med_abs, cash_tight_factor, prelim_wk_yuan)
                mid = int(m['id'])
                vh = int(m['visit_hours'])
                z = _zone_of(d)
                umarg = float(m['unit_margin_fen'])
                base_res = 28000 + bonus * 100 + per_ord * 100 * int(m['weekly_capacity']) * sub_weeks
                rep_ok = (rnd <= 6 and not cell_rider_tight_hist[(d, s)])
                rec_pool.append((mid, vh, z, umarg, base_res, rep_ok, key, (d, s), bonus, per_ord, p_join, q_ref, u))

            cash_cap_rec = avail_cash - dispatch_cash_reserve
            cash_w = 0.000035 * cash_tight_factor
            sub_cap_wks = 1.65 if rnd <= 10 else 0.65
            while rec_pool:
                rem_h = max_hours - (zone_hours[0] + zone_hours[1] + zone_hours[2])
                if rem_h <= 0:
                    break
                best_item = None
                best_idx = -1
                best_metric = 0.0
                sh_m = shift_order_margin_fen(est_fut_shift_need)
                next_pool = []
                for entry in rec_pool:
                    mid, vh, z, umarg, base_res, rep_ok, key, ds, b, p, pj, q, u = entry
                    if vh > rem_h:
                        continue
                    fg = fut_gap[key]
                    if fg < 3.0:
                        continue
                    b_fen = marginal_borrow_fen(z, vh) if (zone_hours[z] + vh > cur_staff[z]) else 0
                    res_cash = base_res + b_fen
                    if reserved_fen + res_cash > cash_cap_rec:
                        continue

                    sell = u if u < fg else fg
                    spare_r = sched_riders[ds] - cell_fut_want[ds]
                    if spare_r <= 0.0:
                        free_o = 0.0
                        shift_o = sell
                    elif sell <= spare_r:
                        free_o = sell
                        shift_o = 0.0
                    else:
                        free_o = spare_r
                        shift_o = sell - spare_r

                    gross_fen = free_o * (575.0 if (rep_ok and free_o > 0.0) else 500.0) + shift_o * sh_m
                    est_prof_nosub = sell * umarg - u * 40.0 - 250.0
                    if est_prof_nosub >= 200.0:
                        eff_wks = exp_active_weeks
                    elif est_prof_nosub >= 0.0:
                        eff_wks = (exp_active_weeks if exp_active_weeks < 4.0 else 4.0 + (exp_active_weeks - 4.0) * 0.45)
                    elif est_prof_nosub + sell * 100.0 * p >= 0.0:
                        eff_wks = exp_active_weeks if exp_active_weeks < 2.2 else 2.2
                    else:
                        eff_wks = exp_active_weeks if exp_active_weeks < 1.0 else 1.0

                    sub_wks_paid = eff_wks if eff_wks < sub_cap_wks else sub_cap_wks
                    net_fen = pj * (gross_fen * eff_wks - 20000.0 - b * 100.0 - p * 100.0 * sell * sub_wks_paid) - 8000.0 - b_fen
                    if net_fen > 2200.0:
                        next_pool.append(entry)
                        metric = net_fen / (vh + res_cash * cash_w)
                        if metric > best_metric:
                            best_metric = metric
                            best_idx = len(next_pool) - 1
                            best_item = (mid, b, p, pj, q, u, z, vh, res_cash, key, ds, sell, shift_o)

                if best_item is None:
                    break
                next_pool.pop(best_idx)
                rec_pool = next_pool
                mid, b, p, pj, q, u, z, vh, res_cash, key, ds, sell, sh_o = best_item
                zone_hours[z] += vh
                reserved_fen += res_cash
                chosen_recruit.append({'merchant': mid, 'bonus_yuan': int(b), 'per_order_yuan': int(p)})
                self.last_offers[mid] = (int(b), int(p), q, u)
                fut_gap[key] = max(0.0, fut_gap[key] - pj * u)
                cell_fut_want[ds] += pj * sell
                est_fut_shift_need += (pj * sh_o) * 0.05

        # 4. Mobile Dispatch Shifts
        cell_shifts = {(d, s): 0 for d in DISTRICTS for s in SLOTS}
        while sum(cell_shifts.values()) < max_shifts and reserved_fen + 6000 <= avail_cash:
            best_cell = None
            best_val = 0.0
            for d, s in cell_shifts:
                gain = min(20.0, max(0.0, cell_cur_want[(d, s)] - (sched_riders[(d, s)] + 20 * cell_shifts[(d, s)])))
                if gain > 10.5:
                    rep_b = 1.07 if (rnd <= 8 and est_cur_shift_need < max_shifts * 0.90) else 1.0
                    val = gain * 500.0 * rep_b
                    if val > best_val:
                        best_val, best_cell = val, (d, s)
            if best_cell is None or best_val <= 6050.0:
                break
            cell_shifts[best_cell] += 1
            reserved_fen += 6000

        chosen_dispatch = [{'district': d, 'slot': s, 'shifts': int(sh)} for (d, s), sh in sorted(cell_shifts.items()) if sh > 0]

        # 5. Next-Week Staffing
        chosen_staffing = None
        if rnd <= 11:
            proj = [0.0, 0.0, 0.0]
            rec_this = {item['merchant'] for item in chosen_recruit}
            for m in merchants:
                z = _zone_of(m['district'])
                key = (m['district'], m['slot'], m['category'])
                if m['joined']:
                    if m['status'] == 'dormant' and cur_gap[key] >= 5.0:
                        proj[z] += 0.65 * m['support_hours']
                    elif m['service_request'] != 'none' and cur_gap[key] >= 12.0:
                        proj[z] += 0.35 * m['support_hours']
                elif rnd <= 9:
                    if int(m['id']) in rec_this:
                        proj[z] += 0.16 * m['visit_hours']
                    elif fut_gap[key] >= 5.0:
                        proj[z] += 0.60 * m['visit_hours']
            target, tot_need = list(cur_staff), sum(proj)
            if tot_need > 960.0:
                target = [int(round(x * 960.0 / tot_need)) for x in proj]
            elif max(max(0, int(math.ceil(proj[z])) - cur_staff[z]) for z in range(3)) >= 8:
                for z_to in range(3):
                    want = max(0, int(math.ceil(proj[z_to])) - cur_staff[z_to])
                    for z_fr in range(3):
                        mv = min(want, max(0, cur_staff[z_fr] - int(math.ceil(proj[z_fr])) - 8))
                        if mv > 0:
                            target[z_to] += mv
                            target[z_fr] -= mv
                            want -= mv
            diff = 960 - sum(target)
            if diff != 0:
                target[max(range(3), key=lambda i: target[i] if diff < 0 else proj[i])] += diff
            target = [max(0, min(960, int(x))) for x in target]
            moved = sum(max(0, target[z] - cur_staff[z]) for z in range(3))
            if sum(target) == 960 and moved >= 8 and moved * 300 <= avail_cash - reserved_fen:
                chosen_staffing = target

        out = {}
        if chosen_recruit:
            out['recruit'] = chosen_recruit
        if chosen_support:
            out['support'] = chosen_support
        if chosen_service:
            out['service'] = chosen_service
        if chosen_dispatch:
            out['dispatch'] = chosen_dispatch
        if chosen_staffing:
            out['staffing'] = chosen_staffing
        clean_out = _sanitize_and_verify(obs, out)
        sent_mids = {r['merchant'] for r in clean_out.get('recruit', [])}
        self.last_offers = {k: v for k, v in self.last_offers.items() if k in sent_mids}
        return clean_out


def _sanitize_and_verify(obs, action):
    rnd, avail = int(obs['round']), int(obs['available_cash_fen'])
    max_h, max_sh = int(obs['field_hours']), int(obs['dispatch_shifts'])
    cur_staff = [int(x) for x in obs['staffing']]
    m_by_id = {int(m['id']): m for m in obs['merchants']}
    sub_wks = 2 if rnd <= 10 else (1 if rnd == 11 else 0)
    c_rec, c_srv, c_sup = [], [], []
    seen_rec, seen_sup = set(), set()
    for item in action.get('recruit', []):
        mid = int(item['merchant'])
        if not (1 <= mid <= 648) or mid in seen_rec or m_by_id[mid]['joined']:
            continue
        seen_rec.add(mid)
        c_rec.append({
            'merchant': mid,
            'bonus_yuan': max(0, int(item.get('bonus_yuan', 0))),
            'per_order_yuan': max(0, int(item.get('per_order_yuan', 0))),
        })
    for item in action.get('service', []):
        mid, kind = int(item['merchant']), str(item.get('kind', ''))
        if not (1 <= mid <= 648) or mid in seen_sup or kind not in ('assortment', 'picking'):
            continue
        if not m_by_id[mid]['joined'] and mid not in seen_rec:
            continue
        seen_sup.add(mid)
        c_srv.append({'merchant': mid, 'kind': kind})
    for mid_raw in action.get('support', []):
        mid = int(mid_raw)
        if not (1 <= mid <= 648) or mid in seen_sup:
            continue
        if not m_by_id[mid]['joined'] and mid not in seen_rec:
            continue
        seen_sup.add(mid)
        c_sup.append(mid)
    c_disp, seen_c, tot_sh = [], set(), 0
    for item in action.get('dispatch', []):
        d, s, sh = str(item['district']), str(item['slot']), int(item['shifts'])
        if d not in DISTRICTS or s not in SLOTS or (d, s) in seen_c or sh <= 0:
            continue
        sh = min(sh, 80, max_sh - tot_sh)
        if sh <= 0:
            continue
        seen_c.add((d, s))
        tot_sh += sh
        c_disp.append({'district': d, 'slot': s, 'shifts': sh})
    c_stf = None
    if 'staffing' in action and rnd <= 11:
        st = [int(x) for x in action['staffing']]
        if len(st) == 3 and all(0 <= x <= 960 for x in st) and sum(st) == 960:
            c_stf = st

    def calc():
        zh, cash = [0, 0, 0], 0
        rec_ids = {r['merchant'] for r in c_rec}
        for r in c_rec:
            m = m_by_id[r['merchant']]
            zh[_zone_of(m['district'])] += int(m['visit_hours'])
            cash += 8000 + 20000 + r['bonus_yuan'] * 100 + r['per_order_yuan'] * 100 * int(m['weekly_capacity']) * sub_wks
        for item in c_srv:
            m = m_by_id[item['merchant']]
            if m['joined'] or item['merchant'] in rec_ids:
                zh[_zone_of(m['district'])] += int(m['support_hours'])
                cash += 10000
        for mid in c_sup:
            m = m_by_id[mid]
            if m['joined'] or mid in rec_ids:
                zh[_zone_of(m['district'])] += int(m['support_hours'])
                cash += 10000
        cash += sum(max(0, zh[z] - cur_staff[z]) for z in range(3)) * 2000
        if c_stf is not None and rnd <= 11:
            cash += sum(max(0, c_stf[z] - cur_staff[z]) for z in range(3)) * 300
        cash += sum(d['shifts'] for d in c_disp) * 6000
        return sum(zh), cash

    while True:
        th, tc = calc()
        if th <= max_h and tc <= avail:
            break
        if tc > avail and c_stf is not None:
            c_stf = None
            continue
        if c_rec:
            c_rec.pop()
            continue
        if c_sup:
            c_sup.pop()
            continue
        if c_srv:
            c_srv.pop()
            continue
        if tc > avail and c_disp:
            if c_disp[-1]['shifts'] > 1:
                c_disp[-1]['shifts'] -= 1
            else:
                c_disp.pop()
            continue
        break

    out = {}
    if c_rec:
        out['recruit'] = c_rec
    if c_sup:
        out['support'] = c_sup
    if c_srv:
        out['service'] = c_srv
    if c_disp:
        out['dispatch'] = c_disp
    if c_stf is not None:
        out['staffing'] = c_stf
    return out


_ENGINE = _StrategyEngine()


def decide(observation):
    try:
        return _ENGINE.decide(observation)
    except Exception:
        return {}
