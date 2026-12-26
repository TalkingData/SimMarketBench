import math

PREBOOKED = {15: 80, 16: 80, 17: 120, 18: 100, 19: 60, 20: 50, 21: 80, 22: 110, 23: 70, 24: 50}
PRIOR_WEIGHT = {
    15: 0.72,
    16: 0.96,
    17: 1.65,
    18: 1.55,
    19: 0.68,
    20: 0.65,
    21: 0.98,
    22: 1.60,
    23: 1.48,
    24: 0.62,
}
PEAK_NIGHTS = {17, 18, 22, 23}
BETA_GRID = (0.0020, 0.0027, 0.0034, 0.0044, 0.0058)
BETA_PRIOR_LOGW = (-1.1, -0.35, 0.0, -0.35, -1.0)
VALID_IDS = {f'G{i:02d}' for i in range(1, 43)}
MAX_INT = 9007199254740991


class HotelStrategy:
    def __init__(self):
        self.reset()

    def reset(self):
        self.last_round = 0
        self.obs_pickup_sum = {n: 0.0 for n in range(15, 25)}
        self.pred_by_beta = {b: {n: 0.0 for n in range(15, 25)} for b in BETA_GRID}
        self.beta_loglik = {b: lw for b, lw in zip(BETA_GRID, BETA_PRIOR_LOGW)}
        self.prev_rates = {n: 648 for n in range(15, 25)}
        self.prev_peers = {n: [648, 648] for n in range(15, 25)}
        self.prev_free = {n: 500 - PREBOOKED[n] for n in range(15, 25)}
        self.prev_bulletin_idx = 100
        self.init_peers = {}
        self.inq_mem = {}
        self.signed_contracts = {}
        self.observed_drop_num = 0.0
        self.observed_drop_den = 0.0

    def _pace(self, lead):
        return 0.44 + 1.32 * math.exp(-max(0.0, float(lead)) / 5.5)

    def _mnl_share(self, p0, p1, p2, p_out, beta):
        p_ref = 0.25 * (p0 + p1 + p2 + p_out)
        u0 = math.exp(max(-30.0, min(30.0, -beta * (p0 - p_ref))))
        u1 = math.exp(max(-30.0, min(30.0, -beta * (p1 - p_ref))))
        u2 = math.exp(max(-30.0, min(30.0, -beta * (p2 - p_ref))))
        uo = 1.25 * math.exp(max(-30.0, min(30.0, -beta * (p_out - p_ref))))
        return u0 / (u0 + u1 + u2 + uo)

    def _ingest_receipt(self, cur_round, receipt):
        if not receipt or 'day' not in receipt:
            return
        r_day = int(receipt.get('day', cur_round - 1))
        pickup = receipt.get('pickup', [])
        idx_mult = max(0.4, self.prev_bulletin_idx / 100.0)
        if len(pickup) == 10:
            for i, bk in enumerate(pickup):
                n = 15 + i
                if n < r_day:
                    continue
                bk_f = float(bk)
                avail_yest = self.prev_free.get(n, 500)
                censored = (avail_yest <= 2) or (bk >= avail_yest)
                p0 = self.prev_rates.get(n, 648)
                p1, p2 = self.prev_peers.get(n, [648, 648])
                peer_avg = 0.5 * (p1 + p2)
                p_out = 0.55 * peer_avg + 0.45 * (630.0 * (0.82 + 0.22 * PRIOR_WEIGHT[n]) * (0.5 + 0.5 * idx_mult))
                base_mkt = 40.0 * PRIOR_WEIGHT[n] * self._pace(n - r_day) * idx_mult

                if not censored:
                    for b in BETA_GRID:
                        sh_b = self._mnl_share(p0, p1, p2, p_out, beta=b)
                        unit_lam_b = max(0.05, base_mkt * sh_b)
                        g_obs = sum(self.obs_pickup_sum.values())
                        g_pred = sum(self.pred_by_beta[b].values())
                        g_scale = (g_obs + 16.0) / (g_pred + 16.0)
                        lam_hat = max(0.05, unit_lam_b * g_scale)
                        ll = bk_f * math.log(lam_hat) - lam_hat
                        self.beta_loglik[b] = 0.96 * self.beta_loglik[b] + 0.35 * ll
                        self.pred_by_beta[b][n] += unit_lam_b
                    self.obs_pickup_sum[n] += bk_f
                elif bk > 0:
                    sh_mid = self._mnl_share(p0, p1, p2, p_out, beta=0.0034)
                    if bk_f > base_mkt * sh_mid:
                        self.obs_pickup_sum[n] += bk_f
                        for b in BETA_GRID:
                            sh_b = self._mnl_share(p0, p1, p2, p_out, beta=b)
                            self.pred_by_beta[b][n] += max(0.05, base_mkt * sh_b)

        for ev in receipt.get('actions', []):
            oid = ev.get('id')
            st = ev.get('status')
            if not oid:
                continue
            mem = self.inq_mem.setdefault(oid, {
                'reviewed': False,
                'last_offer': None,
                'offers_count': 0,
                'reject_count': 0,
                'highest_rejected': None,
                'last_event': None,
                'awaiting_soft': False,
                'soft_sent_day': -1,
            })
            mem['last_event'] = st
            if st == 'reviewed':
                mem['reviewed'] = True
            elif st == 'reply':
                mem['awaiting_soft'] = False
                rep = ev.get('reply') or {}
                if rep.get('status') in ('terms', 'counter'):
                    lo = mem.get('last_offer')
                    if lo and not lo.get('firm', True):
                        hr = mem.get('highest_rejected')
                        mem['highest_rejected'] = lo['rate'] if hr is None else min(hr, lo['rate'])
            elif st == 'revise':
                mem['awaiting_soft'] = False
                mem['reject_count'] += 1
                lo = mem.get('last_offer')
                if lo:
                    hr = mem.get('highest_rejected')
                    mem['highest_rejected'] = lo['rate'] if hr is None else min(hr, lo['rate'])
            elif st in ('released', 'unavailable'):
                mem['awaiting_soft'] = False
            elif st == 'signed':
                mem['awaiting_soft'] = False
                off = ev.get('offer')
                if off:
                    self.signed_contracts[oid] = {
                        'offer': off,
                        'first': mem.get('first', 15),
                        'confirmed': False,
                    }
            elif st == 'confirmed':
                sc = self.signed_contracts.get(oid)
                conf_rooms = ev.get('rooms', [])
                if sc and not sc['confirmed']:
                    sc['confirmed'] = True
                    orig_sum = sum(sc['offer'].get('rooms', []))
                    conf_sum = sum(conf_rooms)
                    if orig_sum > 0:
                        self.observed_drop_num += max(0, orig_sum - conf_sum)
                        self.observed_drop_den += orig_sum

    def _posterior_beta_and_scale(self, n, peer_avg, night_w):
        max_ll = max(self.beta_loglik.values())
        weights = {b: math.exp(max(-30.0, self.beta_loglik[b] - max_ll)) for b in BETA_GRID}
        w_sum = sum(weights.values())
        post_beta = sum(b * weights[b] for b in BETA_GRID) / w_sum

        expected_peer = 640.0 * (0.78 + 0.26 * night_w)
        ratio = peer_avg / max(350.0, expected_peer)
        peer_prior_b = 0.0041 if ratio < 0.88 else (0.0028 if ratio > 1.08 else 0.0034)
        tot_obs = sum(self.obs_pickup_sum.values())
        obs_weight = min(0.85, tot_obs / (tot_obs + 35.0))
        eff_beta = obs_weight * post_beta + (1.0 - obs_weight) * peer_prior_b

        n_mult = 0.0
        g_obs = tot_obs
        n_obs = self.obs_pickup_sum[n]
        for b in BETA_GRID:
            wb = weights[b] / w_sum
            g_pred = sum(self.pred_by_beta[b].values())
            g_m = (g_obs + 14.0) / (g_pred + 14.0)
            n_pred = self.pred_by_beta[b][n]
            nm_b = (n_obs + 5.5 * g_m) / (n_pred + 5.5)
            n_mult += wb * nm_b
        return eff_beta, max(0.28, min(2.80, n_mult))

    def _build_concave_frontier(self, p1, p2, p_out, beta):
        peer_avg = 0.5 * (p1 + p2)
        p_min = max(195, int(peer_avg * 0.44))
        p_max = min(1800, max(1100, int(peer_avg * 1.85)))
        hull = [(0.0, 0.0, p_max + 100)]
        for p in range(p_max, p_min - 1, -8):
            net = 0.89 * p - 95.0
            if net <= 0.0:
                continue
            sh = self._mnl_share(p, p1, p2, p_out, beta=beta)
            rev = sh * net
            if rev <= hull[-1][1] + 1e-12:
                continue
            while len(hull) >= 2:
                s1, r1, _ = hull[-2]
                s2, r2, _ = hull[-1]
                if (r2 - r1) * (sh - s2) <= (rev - r2) * (s2 - s1) + 1e-12:
                    hull.pop()
                else:
                    break
            hull.append((sh, rev, p))
        slopes = [1e18]
        for j in range(1, len(hull)):
            ds = hull[j][0] - hull[j - 1][0]
            dr = hull[j][1] - hull[j - 1][1]
            slopes.append(dr / ds if ds > 1e-12 else -1e18)
        return hull, slopes

    def _solve_night_dp(self, n, cur_round, eff_cap, p1, p2, idx_mult):
        rem_days = n - cur_round + 1
        cap = max(0, min(500, int(round(eff_cap))))
        if rem_days <= 0 or cap <= 0:
            return 950, [999.0] * 505, None

        peer_avg = 0.5 * (p1 + p2)
        nw = PRIOR_WEIGHT[n]
        beta, d_scale = self._posterior_beta_and_scale(n, peer_avg, nw)
        p_out = 0.55 * peer_avg + 0.45 * (630.0 * (0.82 + 0.22 * nw) * (0.5 + 0.5 * idx_mult))

        hull, slopes = self._build_concave_frontier(p1, p2, p_out, beta)
        H = len(hull)
        if H <= 1:
            return int(round(peer_avg)), [0.0] * (cap + 2), None

        max_sh = hull[-1][0]
        tot_m = 0.0
        for t in range(cur_round, n + 1):
            tot_m += 40.0 * nw * self._pace(n - t) * idx_mult * d_scale

        K = max(1, int(math.ceil((tot_m * max_sh) / 0.72)))
        sub_m = tot_m / K
        h_sh = [pt[0] * sub_m for pt in hull]
        h_rev = [pt[1] * sub_m for pt in hull]
        h_p = [pt[2] for pt in hull]

        V = [0.0] * (cap + 1)
        best_p_by_c = [h_p[-1]] * (cap + 1)

        for step in range(K):
            V_next = [0.0] * (cap + 1)
            j = 0
            is_last = (step == K - 1)
            prev_v = 0.0
            for c in range(1, cap + 1):
                cur_v = V[c]
                dv = cur_v - prev_v
                prev_v = cur_v
                while j + 1 < H and slopes[j + 1] > dv:
                    j += 1
                V_next[c] = cur_v + (h_rev[j] - h_sh[j] * dv)
                if is_last:
                    best_p_by_c[c] = h_p[j] if j > 0 else h_p[1]
            V = V_next

        shadow = [0.0] * (cap + 2)
        for k in range(1, cap + 1):
            shadow[k] = max(0.0, V[cap - k + 1] - V[cap - k])
        return best_p_by_c[cap], shadow, best_p_by_c

    def decide(self, observation):
        cur_round = int(observation['round'])
        if cur_round <= self.last_round:
            self.reset()
        self._ingest_receipt(cur_round, observation.get('receipt', {}))
        self.last_round = cur_round

        bulletin = observation.get('bulletin', {'issued': 1, 'index': 100})
        b_idx = int(bulletin.get('index', 100))
        idx_mult = max(0.4, b_idx / 100.0)

        board = observation.get('board', [])
        board_map = {}
        for nb in board:
            n = int(nb['night'])
            board_map[n] = nb
            if n not in self.init_peers:
                self.init_peers[n] = list(nb['peers'])

        inquiries = observation.get('inquiries', [])
        for iq in inquiries:
            oid = iq['id']
            mem = self.inq_mem.setdefault(oid, {
                'reviewed': False,
                'last_offer': None,
                'offers_count': 0,
                'reject_count': 0,
                'highest_rejected': None,
                'last_event': None,
                'awaiting_soft': False,
                'soft_sent_day': -1,
            })
            mem['first'] = int(iq['first'])

        est_drop = (self.observed_drop_num + 20.0) / (self.observed_drop_den + 150.0)
        est_drop = max(0.05, min(0.35, est_drop))

        shadow_by_night = {}
        opt_fit_rate = {}
        p_table_by_night = {}
        free_now = {}
        for n, nb in board_map.items():
            free_now[n] = int(nb['free'])
            eff_cap = nb['free'] + est_drop * nb['signed'] + 0.22 * nb['quoted']
            p1, p2 = nb['peers'][0], nb['peers'][1]
            p_opt, sh_curve, p_tab = self._solve_night_dp(n, cur_round, eff_cap, p1, p2, idx_mult)
            # Add mild future group option cushion on peak conference nights early in horizon when rooms tighten
            if n in PEAK_NIGHTS and cur_round <= 11:
                early_w = (12 - cur_round) / 11.0
                peer_m = 0.5 * (p1 + p2)
                grp_opt_base = (0.98 * peer_m * 0.86 - 95.0) * 0.55 * early_w
                for k in range(1, len(sh_curve)):
                    rem_after_k = nb['free'] - k
                    if rem_after_k < 210:
                        scarcity = (210 - max(0, rem_after_k)) / 210.0
                        sh_curve[k] = max(sh_curve[k], sh_curve[k] + grp_opt_base * scarcity * 0.35)
            shadow_by_night[n] = sh_curve
            opt_fit_rate[n] = p_opt
            p_table_by_night[n] = p_tab

        newly_locked = {n: 0 for n in board_map}
        candidate_actions = []

        for iq in inquiries:
            oid = iq['id']
            if oid not in VALID_IDS:
                continue
            if iq.get('held') is not None:
                continue
            first = int(iq['first'])
            close = int(iq['close'])
            opened = int(iq['opened'])
            if cur_round > close or cur_round < opened or first <= cur_round:
                continue
            req_rooms = [int(r) for r in iq['rooms']]
            length = len(req_rooms)
            nights = [first + i for i in range(length)]
            if any(nn not in board_map for nn in nights):
                continue

            mem = self.inq_mem[oid]
            reply = iq.get('reply')
            rep_status = reply.get('status') if isinstance(reply, dict) else None
            target = int(iq['target'])
            kind = iq['kind']
            days_to_close = close - cur_round

            # Wait up to 2 days for supplier review / reply to our pending soft offer if closing deadline allows!
            if mem.get('awaiting_soft') and rep_status is None and days_to_close >= 2 and (cur_round - mem.get('soft_sent_day', -9)) <= 1:
                continue

            avg_peer = sum(0.5 * (board_map[nn]['peers'][0] + board_map[nn]['peers'][1]) for nn in nights) / length
            avg_fit_opt = sum(opt_fit_rate[nn] for nn in nights) / length

            def night_opp_cost(nn, r_cnt):
                if r_cnt <= 0:
                    return 0.0
                sh = shadow_by_night[nn]
                off_idx = newly_locked[nn]
                max_k = len(sh) - 1
                tot_c = 0.0
                for k in range(1, r_cnt + 1):
                    idx_k = min(max_k, off_idx + k)
                    tot_c += sh[idx_k] if idx_k >= 1 and max_k >= 1 else 650.0
                return tot_c

            kind_mult = {'exhibitor': 1.18, 'organizer': 1.15, 'training': 1.11}.get(kind, 1.14)
            est_wtp = max(target * kind_mult, 0.52 * target + 0.48 * avg_peer * (0.97 if kind != 'training' else 0.88))
            if mem['highest_rejected'] is not None:
                est_wtp = min(est_wtp, mem['highest_rejected'] - 14.0)

            last_off = mem.get('last_offer')
            go_firm = False
            prop_rate = int(round(est_wtp))
            # Moderate friction-free deposit & attrition fee
            pref_dep_ratio = {'exhibitor': 0.22, 'organizer': 0.18, 'training': 0.16}.get(kind, 0.18)
            pref_fee_ratio = 0.35
            pref_release = max(cur_round, first - 2)
            default_firm_until = min(close, cur_round + (2 if not mem['reviewed'] else 2))
            pref_until = default_firm_until
            explicit_dep_cap = None

            if rep_status == 'firm' and last_off is not None:
                go_firm = True
                prop_rate = int(last_off['rate'])
                pref_until = min(close, cur_round + 2)
                pref_release = max(pref_until, min(first - 1, int(last_off.get('release', first - 2))))
            elif rep_status == 'counter' and isinstance(reply, dict):
                c_rate = int(reply['rate'])
                c_dep = int(reply['deposit'])
                c_list = int(reply['list_day'])
                c_rev = int(reply['review_by'])
                # Accept buyer's counter rate cleanly without greedy bump!
                prop_rate = c_rate
                if mem['highest_rejected'] is not None and prop_rate >= mem['highest_rejected']:
                    prop_rate = max(1, mem['highest_rejected'] - 6)
                go_firm = True
                pref_until = max(cur_round, min(close, max(cur_round + 2, c_rev + 1)))
                pref_release = max(pref_until, min(first - 1, max(c_list, first - 2)))
                explicit_dep_cap = max(0, c_dep)
                pref_fee_ratio = 0.32
            elif rep_status == 'terms':
                prev_r = last_off['rate'] if last_off else int(round(est_wtp * 1.04))
                step_w = 0.52 if days_to_close >= 2 else 0.80
                prop_rate = int(round((1.0 - step_w) * prev_r + step_w * (target * 1.03)))
                if mem['highest_rejected'] is not None:
                    prop_rate = min(prop_rate, mem['highest_rejected'] - 20)
                go_firm = (days_to_close <= 2) or mem['reviewed']
                pref_dep_ratio = 0.14
                pref_fee_ratio = 0.28
                pref_until = min(close, cur_round + 2)
                pref_release = max(pref_until, min(first - 1, first - 1))
            else:
                # Fresh inquiry or unanswered soft offer near close
                if days_to_close >= 3 and mem['offers_count'] == 0:
                    go_firm = False
                    anchor = max(target * kind_mult, min(avg_fit_opt * 0.97, target * (kind_mult + 0.06)))
                    prop_rate = int(round(anchor))
                    pref_until = min(close, cur_round + 1)
                    pref_release = max(pref_until, min(first - 1, first - 2))
                else:
                    go_firm = True
                    safe_mult = {'exhibitor': 1.09, 'organizer': 1.07, 'training': 1.04}.get(kind, 1.06)
                    prop_rate = int(round(max(target * safe_mult, min(est_wtp, avg_peer * 0.92))))
                    if mem['highest_rejected'] is not None:
                        prop_rate = min(prop_rate, mem['highest_rejected'] - 16)
                    pref_until = min(close, cur_round + 2)
                    pref_release = max(pref_until, min(first - 1, first - 2))

            alloc_rooms = []
            for i, nn in enumerate(nights):
                req_r = req_rooms[i]
                avail_r = free_now[nn] - newly_locked[nn]
                if go_firm:
                    cap_r = max(0, min(req_r, avail_r))
                else:
                    cap_r = max(0, min(req_r, free_now[nn]))
                alloc_rooms.append(cap_r)

            if sum(alloc_rooms) == 0:
                continue

            tot_req = sum(req_rooms)
            cov_ratio = sum(alloc_rooms) / float(tot_req)
            if cov_ratio < 0.50:
                continue

            # If partial coverage (< 95%) is forced by room availability, slightly discount rate to compensate buyer for split coverage!
            if cov_ratio < 0.96 and rep_status in ('counter', 'firm'):
                cov_disc = int(round((1.0 - cov_ratio) * 65.0))
                prop_rate = max(target, prop_rate - cov_disc)

            tot_alloc = sum(alloc_rooms)
            tot_opp = sum(night_opp_cost(nights[i], alloc_rooms[i]) for i in range(length))
            avg_opp = tot_opp / float(tot_alloc)

            has_peak = any(nn in PEAK_NIGHTS for nn in nights)
            min_lead = first - cur_round
            if not has_peak and avg_opp < 60.0:
                opp_buffer = 0.0
            else:
                opp_buffer = 14.0 if min_lead >= 7 else (6.0 if min_lead >= 3 else 0.0)
            floor_rate = max(145, int(math.ceil((95.0 + avg_opp + opp_buffer) / 0.98)))

            if prop_rate < floor_rate:
                trimmed = list(alloc_rooms)
                for _ in range(3):
                    worst_i = -1
                    worst_sh = -1.0
                    for i, nn in enumerate(nights):
                        if trimmed[i] > max(1, int(req_rooms[i] * 0.58)):
                            sh_c = shadow_by_night[nn]
                            idx_k = min(len(sh_c) - 1, newly_locked[nn] + trimmed[i])
                            val_sh = sh_c[idx_k] if idx_k >= 1 else 0.0
                            if val_sh > worst_sh:
                                worst_sh = val_sh
                                worst_i = i
                    if worst_i == -1:
                        break
                    trimmed[worst_i] = max(1, int(round(trimmed[worst_i] * 0.76)))
                if sum(trimmed) / float(tot_req) >= 0.55:
                    new_opp = sum(night_opp_cost(nights[i], trimmed[i]) for i in range(length)) / float(sum(trimmed))
                    new_floor = max(145, int(math.ceil((95.0 + new_opp + opp_buffer) / 0.98)))
                    if new_floor < floor_rate:
                        alloc_rooms = trimmed
                        avg_opp = new_opp
                        floor_rate = new_floor
                        tot_alloc = sum(alloc_rooms)

            if prop_rate < floor_rate:
                if go_firm:
                    if rep_status != 'counter' and floor_rate <= max(target * 1.28, est_wtp + 30):
                        prop_rate = floor_rate
                    elif days_to_close >= 2 and mem['offers_count'] == 0:
                        go_firm = False
                        prop_rate = floor_rate
                    else:
                        continue
                else:
                    prop_rate = floor_rate

            net_surplus_per_rn = (0.98 * prop_rate - 95.0) - avg_opp
            priority_score = net_surplus_per_rn * tot_alloc + (2200.0 if rep_status in ('firm', 'counter') else 0.0)
            candidate_actions.append({
                'priority': priority_score,
                'inq': iq,
                'oid': oid,
                'go_firm': go_firm,
                'req_rooms': req_rooms,
                'nights': nights,
                'prop_rate': int(prop_rate),
                'pref_until': int(pref_until),
                'pref_release': int(pref_release),
                'pref_dep_ratio': pref_dep_ratio,
                'pref_fee_ratio': pref_fee_ratio,
                'explicit_dep_cap': explicit_dep_cap,
                'floor_buffer': opp_buffer,
                'rep_status': rep_status,
            })

        candidate_actions.sort(key=lambda x: x['priority'], reverse=True)

        final_offers = []
        for cand in candidate_actions:
            iq = cand['inq']
            oid = cand['oid']
            first = int(iq['first'])
            close = int(iq['close'])
            opened = int(iq['opened'])
            nights = cand['nights']
            req_rooms = cand['req_rooms']
            go_firm = cand['go_firm']

            alloc_rooms = []
            for i, nn in enumerate(nights):
                avail_r = free_now[nn] - newly_locked[nn]
                if go_firm:
                    alloc_rooms.append(max(0, min(req_rooms[i], avail_r)))
                else:
                    alloc_rooms.append(max(0, min(req_rooms[i], max(1, free_now[nn]))))

            if sum(alloc_rooms) <= 0:
                continue
            cov_now = sum(alloc_rooms) / float(sum(req_rooms))
            if cov_now < 0.50:
                continue

            tot_opp = 0.0
            for i, nn in enumerate(nights):
                sh = shadow_by_night[nn]
                max_k = len(sh) - 1
                for k in range(1, alloc_rooms[i] + 1):
                    idx_k = min(max_k, newly_locked[nn] + k)
                    tot_opp += sh[idx_k] if (idx_k >= 1 and max_k >= 1) else 650.0
            avg_opp = tot_opp / float(sum(alloc_rooms))
            seq_floor = max(145, int(math.ceil((95.0 + avg_opp + cand['floor_buffer']) / 0.98)))
            rate_val = cand['prop_rate']
            if cov_now < 0.96 and cand['rep_status'] in ('counter', 'firm'):
                # Already discounted if partial earlier, or newly partial due to sequential lock:
                pass
            if rate_val < seq_floor:
                if cand['rep_status'] != 'counter' and seq_floor <= int(iq['target'] * 1.26):
                    rate_val = seq_floor
                else:
                    continue

            max_until = min(close, first - 1, 24)
            min_until = max(opened, cur_round, 1)
            if min_until > max_until:
                continue
            until_val = max(min_until, min(max_until, cand['pref_until']))
            max_release = min(first - 1, 24)
            if until_val > max_release:
                continue
            release_val = max(until_val, min(max_release, cand['pref_release']))

            rate_val = max(1, min(MAX_INT, int(rate_val)))
            deposit_val = int(round(rate_val * cand['pref_dep_ratio']))
            if cand['explicit_dep_cap'] is not None:
                deposit_val = min(deposit_val, int(cand['explicit_dep_cap']))
            deposit_val = max(0, min(rate_val, deposit_val))
            fee_val = max(0, min(deposit_val, int(round(deposit_val * cand['pref_fee_ratio']))))

            offer_obj = {
                'id': str(oid),
                'firm': bool(go_firm),
                'rooms': [int(r) for r in alloc_rooms],
                'rate': int(rate_val),
                'until': int(until_val),
                'release': int(release_val),
                'deposit': int(deposit_val),
                'fee': int(fee_val),
            }
            if not any(r >= 1 for r in offer_obj['rooms']):
                continue
            if go_firm:
                for i, nn in enumerate(nights):
                    newly_locked[nn] += offer_obj['rooms'][i]

            mem = self.inq_mem[oid]
            mem['last_offer'] = dict(offer_obj)
            mem['offers_count'] += 1
            if not go_firm:
                mem['awaiting_soft'] = True
                mem['soft_sent_day'] = cur_round
            else:
                mem['awaiting_soft'] = False
            final_offers.append(offer_obj)

        rates_out = {}
        for n, nb in board_map.items():
            if n < cur_round or n < 15 or n > 24:
                continue
            rem_free = max(0, nb['free'] - newly_locked[n])
            eff_cap = rem_free + est_drop * nb['signed'] + 0.25 * (nb['quoted'] + newly_locked[n])
            p1, p2 = nb['peers'][0], nb['peers'][1]
            p_tab = p_table_by_night.get(n)
            c_idx = max(0, int(round(eff_cap)))
            if rem_free <= 0:
                p_new = max(999, int(round(max(p1, p2) * 1.35)))
            elif p_tab is not None and c_idx < len(p_tab) and c_idx >= 1:
                p_new = p_tab[c_idx]
            else:
                p_new = opt_fit_rate[n]
            p_new = max(160, min(2500, int(round(p_new))))
            rates_out[str(n)] = int(p_new)

        self.prev_bulletin_idx = b_idx
        for n, nb in board_map.items():
            self.prev_peers[n] = [int(nb['peers'][0]), int(nb['peers'][1])]
            self.prev_rates[n] = int(rates_out.get(str(n), nb['rate']))
            self.prev_free[n] = max(0, int(nb['free']) - newly_locked[n])

        action = {}
        if rates_out:
            action['rates'] = rates_out
        if final_offers:
            action['offers'] = final_offers
        return action


_ENGINE = HotelStrategy()


def decide(observation):
    return _ENGINE.decide(observation)
