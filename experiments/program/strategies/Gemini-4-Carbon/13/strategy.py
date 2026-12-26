import math

SOURCES = ('campus', 'office', 'creator')
ROUTES = ('blank', 'course', 'project', 'library', 'draft')
NON_BLANK = ('course', 'project', 'library', 'draft')
PRIOR_BEST = ('course', 'project', 'draft')


class MarketController:
    def __init__(self):
        self.cohorts = {}
        self.daily_searches = {}
        self.daily_obs = {}
        self.last_day = 0
        # Balanced exploration design for Days 1..7 spanning [68, 128]
        self.init_prices = [88, 114, 68, 128, 96, 76, 106]

    def update_from_obs(self, obs):
        day = int(obs['round'])
        self.last_day = day
        self.daily_obs[day] = obs
        receipt = obs.get('receipt')
        if not receipt or day <= 1:
            return

        if 'searches' in receipt and isinstance(receipt['searches'], list):
            self.daily_searches[day - 1] = receipt['searches']

        for c in receipt.get('cohorts', []):
            r_day = c['registered_day']
            src = c['source']
            if src not in SOURCES:
                continue
            s_idx = SOURCES.index(src)
            key = (r_day, s_idx)
            prev = self.cohorts.get(key, {})
            merged = dict(prev)
            for k, v in c.items():
                if v is not None or k not in merged:
                    merged[k] = v
            merged['s_idx'] = s_idx
            if r_day in self.daily_obs:
                r_obs = self.daily_obs[r_day]
                rt = r_obs.get('rival_through_day', [0, 0, 0])
                merged['in_rival_reg'] = 1.0 if (rt[s_idx] > 0 and r_day <= rt[s_idx]) else 0.0
            if (r_day + 3) in self.daily_obs:
                rem_obs = self.daily_obs[r_day + 3]
                merged['opted_in'] = rem_obs['opted_in'][s_idx]
            sub_day = r_day + 7
            if sub_day in self.daily_obs:
                s_obs = self.daily_obs[sub_day]
                rt_s = s_obs.get('rival_through_day', [0, 0, 0])
                merged['in_rival_sub'] = 1.0 if (rt_s[s_idx] > 0 and sub_day <= rt_s[s_idx]) else 0.0
            elif r_day in self.daily_obs:
                rt = self.daily_obs[r_day].get('rival_through_day', [0, 0, 0])
                merged['in_rival_sub'] = 1.0 if (rt[s_idx] > 0 and sub_day <= rt[s_idx]) else 0.0
            self.cohorts[key] = merged

    def estimate_save_and_import_model(self):
        beta_imp = [0.18, 0.22, 0.18]
        route_scores = [{r: 0.42 for r in ROUTES} for _ in range(3)]
        for s in range(3):
            route_scores[s][PRIOR_BEST[s]] = 0.56

        # Estimate pooled price_save_slope using within-(source, route) centered regression first
        price_save_slope = 0.0
        groups = {}
        for c in self.cohorts.values():
            if c.get('registrations', 0) > 0 and c.get('saves') is not None:
                groups.setdefault((c['s_idx'], c['route']), []).append(c)

        # Two-pass alternating estimation: first fit routes & beta_imp, then centered price slope
        for _pass in range(2):
            for s in range(3):
                rows = [
                    c for (d, si), c in self.cohorts.items()
                    if si == s and c.get('registrations', 0) > 0 and c.get('saves') is not None
                ]
                if not rows:
                    continue

                prior_means = [0.40, 0.42, 0.42, 0.42, 0.42, 0.16]
                prior_means[ROUTES.index(PRIOR_BEST[s])] = 0.52
                search_rates_unassigned = {r: [] for r in NON_BLANK}
                search_rates_assigned = {r: [] for r in NON_BLANK}
                all_search_rates = []
                for c in rows:
                    d = c['registered_day']
                    N = c['registrations']
                    if d in self.daily_searches and N > 0:
                        sr = [cnt / N for cnt in self.daily_searches[d][s]]
                        all_search_rates.extend(sr)
                        for k_idx, r_name in enumerate(NON_BLANK):
                            if c['route'] == r_name:
                                search_rates_assigned[r_name].append(sr[k_idx])
                            else:
                                search_rates_unassigned[r_name].append(sr[k_idx])

                for r_name in NON_BLANK:
                    r_idx = ROUTES.index(r_name)
                    u_list = search_rates_unassigned[r_name]
                    a_list = search_rates_assigned[r_name]
                    if u_list:
                        avg_u = sum(u_list) / len(u_list)
                        prior_means[r_idx] = 0.36 + 0.65 * min(0.55, avg_u)
                        if a_list:
                            avg_a = sum(a_list) / len(a_list)
                            if avg_u - avg_a > 0.12:
                                prior_means[r_idx] += 0.10
                    elif a_list:
                        avg_a = sum(a_list) / len(a_list)
                        if avg_a > 0.25:
                            prior_means[r_idx] = 0.36 + 0.65 * min(0.55, avg_a)

                if all_search_rates and max(all_search_rates) < 0.085:
                    prior_means[0] = 0.54

                prior_prec = [12.0, 12.0, 12.0, 12.0, 12.0, 8.0]
                dim = 6
                A = [[0.0] * dim for _ in range(dim)]
                b = [0.0] * dim
                for j in range(dim):
                    A[j][j] = prior_prec[j]
                    b[j] = prior_prec[j] * prior_means[j]

                for c in rows:
                    N = float(c['registrations'])
                    px = (c['price_yuan'] - 100.0) / 100.0
                    y = (c['saves'] / N) - price_save_slope * px
                    r_idx = ROUTES.index(c['route'])
                    imp_f = c['imports'] / N
                    x = [0.0] * dim
                    x[r_idx] = 1.0
                    x[5] = imp_f
                    for i in range(dim):
                        if x[i] == 0.0:
                            continue
                        b[i] += N * x[i] * y
                        for j in range(dim):
                            A[i][j] += N * x[i] * x[j]

                theta = _solve_linear(A, b, prior_means)
                for r_idx, r_name in enumerate(ROUTES):
                    route_scores[s][r_name] = max(0.02, min(0.95, theta[r_idx]))
                beta_imp[s] = max(0.0, min(0.50, theta[5]))

            # Update price_save_slope using within-(s, route) centered price & import-adjusted saves
            if _pass == 0:
                num = 0.0
                den = 0.0
                for (s, r_name), glist in groups.items():
                    if len(glist) < 2:
                        continue
                    w_tot = sum(float(c['registrations']) for c in glist)
                    if w_tot <= 0:
                        continue
                    px_mean = sum(float(c['registrations']) * ((c['price_yuan'] - 100.0) / 100.0) for c in glist) / w_tot
                    y_mean = sum(float(c['registrations']) * ((c['saves'] / c['registrations']) - beta_imp[s] * (c['imports'] / c['registrations'])) for c in glist) / w_tot
                    for c in glist:
                        N = float(c['registrations'])
                        dx = ((c['price_yuan'] - 100.0) / 100.0) - px_mean
                        dy = ((c['saves'] / N) - beta_imp[s] * (c['imports'] / N)) - y_mean
                        num += N * dx * dy
                        den += N * dx * dx
                if den > 1.5:
                    raw_slope = num / (den + 1.5)
                    se = 0.48 / math.sqrt(den)
                    if raw_slope < -1.15 * se:
                        price_save_slope = max(-0.35, raw_slope)

        return route_scores, beta_imp, price_save_slope

    def choose_routes(self, day, regs, route_scores, beta_imp):
        if day == 1:
            return list(PRIOR_BEST)

        chosen = []
        for s in range(3):
            counts = {r: 0 for r in ROUTES}
            all_sr = []
            unassigned_sr = {}
            for (d, si), c in self.cohorts.items():
                if si == s and c.get('registrations', 0) > 0:
                    counts[c['route']] += c['registrations']
                    if d in self.daily_searches:
                        sr = [cnt / c['registrations'] for cnt in self.daily_searches[d][s]]
                        all_sr.extend(sr)
                        for k_idx, r_name in enumerate(NON_BLANK):
                            if c['route'] != r_name:
                                unassigned_sr.setdefault(r_name, []).append(sr[k_idx])

            if day == 2:
                best_u_r = None
                best_u_val = -1.0
                for r_name, vals in unassigned_sr.items():
                    v = sum(vals) / len(vals)
                    if v > best_u_val:
                        best_u_val = v
                        best_u_r = r_name
                d1_c = self.cohorts.get((1, s))
                assigned_sr = 0.0
                if d1_c and 1 in self.daily_searches and d1_c['registrations'] > 0 and d1_c['route'] in NON_BLANK:
                    assigned_sr = self.daily_searches[1][s][NON_BLANK.index(d1_c['route'])] / d1_c['registrations']
                if best_u_r and best_u_val > max(0.18, assigned_sr + 0.06):
                    chosen.append(best_u_r)
                    continue
                if d1_c and d1_c['registrations'] > 0:
                    N1 = d1_c['registrations']
                    adj_save = (d1_c['saves'] / N1) - beta_imp[s] * (d1_c['imports'] / N1)
                    if all_sr and max(all_sr) < 0.085 and adj_save < 0.52:
                        chosen.append('blank')
                        continue

            best_r = PRIOR_BEST[s]
            best_ucb = -1e9
            explore_w = 0.20 if day <= 5 else (0.06 if day <= 8 else 0.0)
            for r_name in ROUTES:
                if r_name == 'blank' and counts['blank'] == 0:
                    ucb_bonus = (explore_w * 0.45) if (all_sr and max(all_sr) < 0.085) else 0.0
                else:
                    n_r = counts[r_name]
                    u_vals = unassigned_sr.get(r_name, [0.0])
                    u_sr = sum(u_vals) / max(1, len(u_vals))
                    cand_ok = (n_r > 0) or (u_sr > 0.16) or (r_name == PRIOR_BEST[s])
                    ucb_bonus = (explore_w / math.sqrt(1.0 + n_r / 40.0)) if cand_ok else 0.0
                val = route_scores[s][r_name] + ucb_bonus
                if val > best_ucb:
                    best_ucb = val
                    best_r = r_name
            chosen.append(best_r)
        return chosen

    def estimate_reuse_and_reminder_model(self):
        gamma_save = [0.43, 0.46, 0.44]
        beta_rem = [0.20, 0.20, 0.20]

        raw_rem_ests = []
        rem_infos = []
        per_s_theta = []
        for s in range(3):
            rows = [
                c for (d, si), c in self.cohorts.items()
                if si == s and c.get('registrations', 0) > 0 and c.get('reuses') is not None
            ]
            if not rows:
                per_s_theta.append(None)
                continue
            # Tight physical anchor on intercept alpha_0 (~0.005 when 0 saves and 0 reminders) prevents collinearity drift
            prior_means = [0.005, 0.44, 0.14]
            prior_prec = [160.0, 14.0, 1.5]
            A = [[0.0] * 3 for _ in range(3)]
            b = [0.0] * 3
            for j in range(3):
                A[j][j] = prior_prec[j]
                b[j] = prior_prec[j] * prior_means[j]

            rm_vals = []
            n_tot = 0.0
            rem_tot = 0
            rem_reuse_tot = 0
            for c in rows:
                N = float(c['registrations'])
                y = c['reuses'] / N
                sv_f = c['saves'] / N
                rm_f = (c['reminders'] or 0) / N
                rm_vals.append(rm_f)
                n_tot += N
                x = [1.0, sv_f, rm_f]
                for i in range(3):
                    b[i] += N * x[i] * y
                    for j in range(3):
                        A[i][j] += N * x[i] * x[j]
                if (c.get('reminders') or 0) > 0 and c.get('reminded_reuses') is not None:
                    rem_tot += c['reminders']
                    rem_reuse_tot += c['reminded_reuses']

            theta = _solve_linear(A, b, prior_means)
            mean_rm = sum(rm_vals) / len(rm_vals)
            info_rm = n_tot * sum((v - mean_rm) ** 2 for v in rm_vals) / max(1, len(rm_vals))
            raw_rem_ests.append(theta[2])
            rem_infos.append(info_rm)
            per_s_theta.append((theta, rem_tot, rem_reuse_tot, info_rm))

        pooled_rem = None
        if sum(rem_infos) > 4.0:
            w_sum = sum(rem_infos)
            pooled_rem = sum(e * w for e, w in zip(raw_rem_ests, rem_infos)) / w_sum

        for s in range(3):
            item = per_s_theta[s]
            if item is None:
                continue
            theta, rem_tot, rem_reuse_tot, info_rm = item
            gamma_save[s] = max(0.05, min(0.95, theta[1]))
            est = theta[2]
            if pooled_rem is not None:
                # Strong pooling across sources when individual causal info_rm (~25 for 1 holdout day) is noisy
                alpha = info_rm / (info_rm + 35.0)
                est = alpha * est + (1.0 - alpha) * pooled_rem
            est_rem = max(0.0, min(0.60, est))
            if rem_tot >= 20:
                est_rem = min(est_rem, rem_reuse_tot / rem_tot)
            beta_rem[s] = est_rem

        return gamma_save, beta_rem

    def estimate_conversion_and_refund_model(self):
        sub_models = []
        refund_models = []
        all_sub_rows = [
            c for c in self.cohorts.values()
            if c.get('registrations', 0) > 0 and c.get('subscriptions') is not None
        ]
        distinct_prices = len(set(c['price_yuan'] for c in all_sub_rows))

        # Stage 1: Fit pooled concave quadratic-logit model across all 3 sources
        # Parameters: [b0_0, b0_1, b0_2, b_price, b_quad, b_rival]
        pooled_b_price = -1.35
        pooled_b_quad = -0.85
        pooled_b_rival = -0.35
        pooled_b0 = [-0.55, -0.25, -0.40]
        if all_sub_rows:
            pm6 = [-0.55, -0.25, -0.40, -1.35, -0.85, -0.35]
            pp6 = [0.8, 0.8, 0.8, 0.25, 1.20, 0.50]
            th6 = list(pm6)
            for _ in range(6):
                A6 = [[0.0] * 6 for _ in range(6)]
                g6 = [0.0] * 6
                for j in range(6):
                    A6[j][j] = pp6[j]
                    g6[j] = -pp6[j] * (th6[j] - pm6[j])
                for c in all_sub_rows:
                    s = c['s_idx']
                    N = float(c['registrations'])
                    reuses = float(c.get('reuses') or 0)
                    eff_n = max(1.0, reuses + 0.11 * max(0.0, N - reuses))
                    k_sub = min(eff_n * 0.96, float(c['subscriptions']))
                    p_norm = (c['price_yuan'] - 100.0) / 100.0
                    riv = 0.5 * (c.get('in_rival_reg', 0.0) + c.get('in_rival_sub', 0.0))
                    x = [0.0, 0.0, 0.0, p_norm, p_norm * p_norm, riv]
                    x[s] = 1.0
                    z = max(-15.0, min(15.0, sum(th6[j] * x[j] for j in range(6))))
                    mu = 1.0 / (1.0 + math.exp(-z))
                    w = eff_n * max(0.015, mu * (1.0 - mu))
                    err = k_sub - eff_n * mu
                    for i in range(6):
                        if x[i] == 0.0:
                            continue
                        g6[i] += err * x[i]
                        for j in range(6):
                            if x[j] != 0.0:
                                A6[i][j] += w * x[i] * x[j]
                step6 = _solve_linear(A6, g6, [0.0] * 6)
                for j in range(6):
                    th6[j] += step6[j]
            for s in range(3):
                pooled_b0[s] = max(-4.5, min(2.5, th6[s]))
            pooled_b_price = min(-0.20, max(-6.50, th6[3]))
            pooled_b_quad = min(-0.15, max(-4.00, th6[4]))
            pooled_b_rival = min(0.10, max(-2.00, th6[5]))

        # Stage 2: Fit per-source model [b0, b_price, b_quad, b_rival] anchored toward pooled curvature
        for s in range(3):
            rows = [
                c for (d, si), c in self.cohorts.items()
                if si == s and c.get('registrations', 0) > 0 and c.get('subscriptions') is not None
            ]
            prior_m = [pooled_b0[s], pooled_b_price + [-0.12, 0.12, 0.0][s], pooled_b_quad, pooled_b_rival]
            prior_p = [0.8, 1.4, 2.5, 1.5]

            theta = list(prior_m)
            if rows and distinct_prices >= 2:
                for _ in range(6):
                    A = [[0.0] * 4 for _ in range(4)]
                    g = [0.0] * 4
                    for j in range(4):
                        A[j][j] = prior_p[j]
                        g[j] = -prior_p[j] * (theta[j] - prior_m[j])
                    for c in rows:
                        N = float(c['registrations'])
                        reuses = float(c.get('reuses') or 0)
                        eff_n = max(1.0, reuses + 0.11 * max(0.0, N - reuses))
                        k_sub = min(eff_n * 0.96, float(c['subscriptions']))
                        p_norm = (c['price_yuan'] - 100.0) / 100.0
                        riv = 0.5 * (c.get('in_rival_reg', 0.0) + c.get('in_rival_sub', 0.0))
                        x = [1.0, p_norm, p_norm * p_norm, riv]
                        z = max(-15.0, min(15.0, sum(theta[j] * x[j] for j in range(4))))
                        mu = 1.0 / (1.0 + math.exp(-z))
                        w = eff_n * max(0.015, mu * (1.0 - mu))
                        err = k_sub - eff_n * mu
                        for i in range(4):
                            g[i] += err * x[i]
                            for j in range(4):
                                A[i][j] += w * x[i] * x[j]
                    step = _solve_linear(A, g, [0.0] * 4)
                    for j in range(4):
                        theta[j] += step[j]
                theta[1] = min(-0.20, max(-6.50, theta[1]))
                theta[2] = min(-0.15, max(-4.00, theta[2]))
                theta[3] = min(0.10, max(-2.00, theta[3]))
            sub_models.append(theta)

            ref_rows = [
                c for c in rows
                if c.get('refunds') is not None and (c.get('subscriptions') or 0) > 0
            ]
            p_ref_m = [0.10, 0.07]
            p_ref_p = [12.0, 15.0]
            A_r = [[p_ref_p[0], 0.0], [0.0, p_ref_p[1]]]
            b_r = [p_ref_p[0] * p_ref_m[0], p_ref_p[1] * p_ref_m[1]]
            for c in ref_rows:
                ns = float(c['subscriptions'])
                yr = c['refunds'] / ns
                px = max(0.0, (c['price_yuan'] - 80.0) / 100.0)
                xr = [1.0, px]
                for i in range(2):
                    b_r[i] += ns * xr[i] * yr
                    for j in range(2):
                        A_r[i][j] += ns * xr[i] * xr[j]
            th_r = _solve_linear(A_r, b_r, p_ref_m)
            th_r[0] = max(0.01, min(0.50, th_r[0]))
            th_r[1] = max(0.0, min(0.50, th_r[1]))
            refund_models.append(th_r)

        return distinct_prices, sub_models, refund_models

    def choose_price(self, day, regs, rt, routes, route_scores, price_save_slope, gamma_save, beta_rem, conv_pack):
        distinct_prices, sub_models, refund_models = conv_pack
        total_reg = sum(regs)

        # Before at least 2 distinct price points have reported subscriptions (Days 1..9)
        if distinct_prices < 2 or day <= 8:
            if day <= 7:
                base_p = self.init_prices[(day - 1) % len(self.init_prices)]
            elif day == 8:
                base_p = 92
            else:
                # Day 9: we have Day 1's conversion rate at p=88! Adapt directionally:
                d1_rows = [c for (d, _), c in self.cohorts.items() if d == 1 and c.get('subscriptions') is not None]
                tot_eff = sum(max(1.0, (c.get('reuses') or 0) + 0.11 * max(0, c['registrations'] - (c.get('reuses') or 0))) for c in d1_rows)
                tot_sub = sum(c['subscriptions'] for c in d1_rows)
                q1 = (tot_sub / tot_eff) if tot_eff > 0 else 0.30
                # Higher conversion at p=88 implies higher WTP; low conversion implies elastic/low WTP
                base_p = int(round(74 + 75.0 * min(0.55, max(0.05, q1))))

            if total_reg > 0:
                riv_share = sum(regs[s] for s in range(3) if rt[s] > 0 and day <= rt[s]) / total_reg
                if riv_share > 0.35:
                    base_p = max(52, int(round(base_p * (1.0 - 0.11 * riv_share))))
            if price_save_slope < -0.04 and base_p > 88:
                base_p = int(round(0.42 * base_p + 48))
            return max(35, int(base_p))

        obs_prices = [c['price_yuan'] for c in self.cohorts.values() if c.get('subscriptions') is not None]
        min_obs = min(obs_prices) if obs_prices else 68
        max_obs = max(obs_prices) if obs_prices else 128
        lo_bound = max(32, min_obs - (24 if day <= 12 else 36))
        hi_bound = min(245, max_obs + (38 if day <= 11 else 65))

        best_p = 99
        best_ev = -1e18
        for p in range(lo_bound, hi_bound + 1):
            p_norm = (p - 100.0) / 100.0
            p_sq = p_norm * p_norm
            ev = 0.0
            for s in range(3):
                if regs[s] <= 0:
                    continue
                in_r_reg = 1.0 if (rt[s] > 0 and day <= rt[s]) else 0.0
                in_r_sub = 1.0 if (rt[s] > 0 and (day + 7) <= rt[s]) else 0.0
                riv_exp = 0.5 * (in_r_reg + in_r_sub)

                p_sv = max(0.05, min(0.95, route_scores[s][routes[s]] + price_save_slope * p_norm))
                exp_rem_frac = 0.58 if (day + 3 <= 21 and beta_rem[s] > 0.045) else 0.0
                r_rate = max(0.02, min(0.95, gamma_save[s] * p_sv + beta_rem[s] * exp_rem_frac))
                eff_engaged_frac = r_rate + 0.11 * (1.0 - r_rate)

                th = sub_models[s]
                z = max(-15.0, min(15.0, th[0] + th[1] * p_norm + th[2] * p_sq + th[3] * riv_exp))
                q_eng = 1.0 / (1.0 + math.exp(-z))
                sub_prob = min(0.92, eff_engaged_frac * q_eng)

                th_r = refund_models[s]
                ref_prob = min(0.75, max(0.01, th_r[0] + th_r[1] * max(0.0, (p - 80.0) / 100.0)))
                net_margin = 96.0 * p * (1.0 - ref_prob) - 900.0
                ev += regs[s] * sub_prob * net_margin

            if ev > best_ev:
                best_ev = ev
                best_p = p

        return max(30, int(best_p))

    def allocate_budget(self, day, regs, slots, opted_in, cash_fen, price, rt, route_scores, beta_imp, gamma_save, beta_rem, conv_pack):
        _, sub_models, refund_models = conv_pack
        p_norm = (price - 100.0) / 100.0
        p_sq = p_norm * p_norm

        rem_mv = [0.0, 0.0, 0.0]
        imp_mv = [0.0, 0.0, 0.0]

        for s in range(3):
            th = sub_models[s]
            th_r = refund_models[s]

            in_r_reg = 1.0 if (rt[s] > 0 and day <= rt[s]) else 0.0
            in_r_sub = 1.0 if (rt[s] > 0 and (day + 7) <= rt[s]) else 0.0
            riv_today = 0.5 * (in_r_reg + in_r_sub)
            z_t = max(-15.0, min(15.0, th[0] + th[1] * p_norm + th[2] * p_sq + th[3] * riv_today))
            q_eng_t = 1.0 / (1.0 + math.exp(-z_t))
            ref_t = min(0.75, max(0.01, th_r[0] + th_r[1] * max(0.0, (price - 80.0) / 100.0)))
            margin_t = max(0.0, 96.0 * price * (1.0 - ref_t) - 900.0)
            dsub_dreuse_t = 0.89 * q_eng_t
            imp_mv[s] = beta_imp[s] * gamma_save[s] * dsub_dreuse_t * margin_t

            c_old = self.cohorts.get((day - 3, s))
            p_old = c_old['price_yuan'] if c_old else price
            p_old_norm = (p_old - 100.0) / 100.0
            p_old_sq = p_old_norm * p_old_norm
            in_r_old_reg = c_old.get('in_rival_reg', 0.0) if c_old else in_r_reg
            in_r_old_sub = 1.0 if (rt[s] > 0 and (day + 4) <= rt[s]) else 0.0
            riv_old = 0.5 * (in_r_old_reg + in_r_old_sub)
            z_o = max(-15.0, min(15.0, th[0] + th[1] * p_old_norm + th[2] * p_old_sq + th[3] * riv_old))
            q_eng_o = 1.0 / (1.0 + math.exp(-z_o))
            ref_o = min(0.75, max(0.01, th_r[0] + th_r[1] * max(0.0, (p_old - 80.0) / 100.0)))
            margin_o = max(0.0, 96.0 * p_old * (1.0 - ref_o) - 900.0)
            rem_mv[s] = beta_rem[s] * 0.89 * q_eng_o * margin_o

        imp_caps = [regs[0], regs[1], regs[2]]
        if day in (1, 2, 3):
            imp_caps[(day - 1) % 3] = 0

        rem_caps = [opted_in[0], opted_in[1], opted_in[2]]
        if day in (4, 5, 6):
            rem_caps[(day - 4) % 3] = 0
        elif day in (8, 9, 10):
            # Secondary causal check if reminder lift looks borderline (< 0.11)
            s_chk = (day - 8) % 3
            if beta_rem[s_chk] < 0.11:
                rem_caps[s_chk] = 0

        avail_cash = int(cash_fen)
        reminders = [0, 0, 0]
        imports = [0, 0, 0]
        if avail_cash <= 0:
            return imports, reminders

        rem_order = sorted(range(3), key=lambda s: rem_mv[s], reverse=True)
        for s in rem_order:
            if rem_mv[s] > 18.0 and beta_rem[s] > 0.045 and rem_caps[s] > 0 and avail_cash >= 12:
                cnt = min(rem_caps[s], opted_in[s], avail_cash // 12)
                reminders[s] = cnt
                avail_cash -= cnt * 12

        days_ahead = min(21 - day, max(2, 12 - day) if day < 12 else 3)
        est_daily_rem_cost = max(sum(opted_in), int(sum(regs) * 0.62)) * 12
        sub_fee_reserve = 0
        if day < 12 and avail_cash < 2500000:
            sub_fee_reserve = int(sum(regs) * 0.12 * 900 * min(3, max(0, 12 - max(8, day))))
        rem_reserve = est_daily_rem_cost * days_ahead + min(avail_cash // 3, sub_fee_reserve)
        spendable_for_imp = max(0, avail_cash - rem_reserve)

        est_daily_imp_cost = slots * 160
        scarcity_mult = 1.0
        if days_ahead > 0 and est_daily_imp_cost * (days_ahead + 1) > spendable_for_imp and spendable_for_imp > 0:
            daily_imp_budget = max(spendable_for_imp // (days_ahead + 1), min(spendable_for_imp, est_daily_imp_cost // 2))
            spendable_for_imp = min(spendable_for_imp, daily_imp_budget)
            scarcity_mult = 1.15

        rem_slots = int(slots)
        imp_order = sorted(range(3), key=lambda s: imp_mv[s], reverse=True)
        hurdle = 168.0 * scarcity_mult
        for s in imp_order:
            if imp_mv[s] > hurdle and beta_imp[s] > 0.045 and imp_caps[s] > 0 and rem_slots > 0 and spendable_for_imp >= 160:
                cnt = min(imp_caps[s], regs[s], rem_slots, spendable_for_imp // 160)
                imports[s] = cnt
                rem_slots -= cnt
                spendable_for_imp -= cnt * 160
                avail_cash -= cnt * 160

        excess = sum(imports) * 160 + sum(reminders) * 12 - cash_fen
        if excess > 0:
            for s in reversed(imp_order):
                if imports[s] > 0 and excess > 0:
                    cut = min(imports[s], (excess + 159) // 160)
                    imports[s] -= cut
                    excess -= cut * 160
            if excess > 0:
                for s in reversed(rem_order):
                    if reminders[s] > 0 and excess > 0:
                        cut = min(reminders[s], (excess + 11) // 12)
                        reminders[s] -= cut
                        excess -= cut * 12

        return imports, reminders


def _solve_linear(A, b, fallback):
    n = len(b)
    M = [list(A[i]) + [b[i]] for i in range(n)]
    for col in range(n):
        piv = col
        for r in range(col + 1, n):
            if abs(M[r][col]) > abs(M[piv][col]):
                piv = r
        if abs(M[piv][col]) < 1e-12:
            return list(fallback)
        M[col], M[piv] = M[piv], M[col]
        div = M[col][col]
        for j in range(col, n + 1):
            M[col][j] /= div
        for r in range(n):
            if r != col and M[r][col] != 0.0:
                factor = M[r][col]
                for j in range(col, n + 1):
                    M[r][j] -= factor * M[col][j]
    return [M[i][n] for i in range(n)]


_CTRL = None


def decide(observation):
    global _CTRL
    day = int(observation.get('round', 1))
    regs = [max(0, int(x)) for x in observation.get('registrations', [0, 0, 0])[:3]]
    slots = max(0, int(observation.get('import_slots', 0)))
    opted_in = [max(0, int(x)) for x in observation.get('opted_in', [0, 0, 0])[:3]]
    cash_fen = max(0, int(observation.get('cash_fen', 0)))
    rt = [max(0, int(x)) for x in observation.get('rival_through_day', [0, 0, 0])[:3]]

    try:
        if _CTRL is None or day == 1 or day <= _CTRL.last_day:
            _CTRL = MarketController()

        _CTRL.update_from_obs(observation)
        route_scores, beta_imp, price_save_slope = _CTRL.estimate_save_and_import_model()
        routes = _CTRL.choose_routes(day, regs, route_scores, beta_imp)
        gamma_save, beta_rem = _CTRL.estimate_reuse_and_reminder_model()
        conv_pack = _CTRL.estimate_conversion_and_refund_model()
        price = _CTRL.choose_price(day, regs, rt, routes, route_scores, price_save_slope, gamma_save, beta_rem, conv_pack)
        imports, reminders = _CTRL.allocate_budget(
            day, regs, slots, opted_in, cash_fen, price, rt,
            route_scores, beta_imp, gamma_save, beta_rem, conv_pack
        )
    except Exception:
        routes = list(PRIOR_BEST)
        reminders = [0, 0, 0]
        rem_cash = cash_fen
        for s in range(3):
            c = min(opted_in[s], rem_cash // 12)
            reminders[s] = c
            rem_cash -= c * 12
        imports = [0, 0, 0]
        price = 92

    MAX_INT = 9007199254740991
    routes_out = [r if r in ROUTES else 'blank' for r in (list(routes) + ['blank', 'blank', 'blank'])[:3]]
    imp_out = [max(0, min(MAX_INT, regs[s], int(imports[s]))) for s in range(3)]
    rem_out = [max(0, min(MAX_INT, opted_in[s], int(reminders[s]))) for s in range(3)]
    over_slots = sum(imp_out) - slots
    if over_slots > 0:
        for s in (2, 1, 0):
            if imp_out[s] > 0 and over_slots > 0:
                cut = min(imp_out[s], over_slots)
                imp_out[s] -= cut
                over_slots -= cut
    excess = sum(imp_out) * 160 + sum(rem_out) * 12 - cash_fen
    if excess > 0:
        for s in (2, 1, 0):
            if imp_out[s] > 0 and excess > 0:
                cut = min(imp_out[s], (excess + 159) // 160)
                imp_out[s] -= cut
                excess -= cut * 160
        if excess > 0:
            for s in (2, 1, 0):
                if rem_out[s] > 0 and excess > 0:
                    cut = min(rem_out[s], (excess + 11) // 12)
                    rem_out[s] -= cut
                    excess -= cut * 12
    price_out = max(1, min(MAX_INT, int(price)))

    return {
        'routes': routes_out,
        'imports': imp_out,
        'reminders': rem_out,
        'price_yuan': price_out,
    }
