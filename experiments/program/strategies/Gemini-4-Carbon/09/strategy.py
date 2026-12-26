SEGMENTS = ('fast', 'dining', 'franchise')
ROLES = ('store', 'hq', 'finance')
EVIDENCES = ('case', 'demo', 'worksheet')
CHANNELS = ('trade', 'clinic', 'partner')

CHANNEL_BASE = {'trade': 7800, 'clinic': 11500, 'partner': 9800}
NURTURE_COST = {'triage': 1100, 'workshop': 5200, 'pilot': 13500, 'brief': 2800, 'reserve': 3800}
NURTURE_HOURS = {'triage': 1, 'workshop': 2, 'pilot': 3, 'brief': 1, 'reserve': 1}

BASE_REV = {'fast': 22000, 'dining': 34000, 'franchise': 48500}
BASE_DELIV = {'fast': 8500, 'dining': 12800, 'franchise': 17300}
ROLE_BEST_EVIDENCE = {'store': 'demo', 'hq': 'case', 'finance': 'worksheet'}


class _StrategyEngine:
    def __init__(self):
        self.reset()

    def reset(self):
        self.last_week = 0
        self.closed_ids = set()
        self.submitted_touches = {}
        self.pilot_submitted_week = {}
        self.diag_tracker = {}
        self.campaign_history = []
        self.combo_counts = {}
        self.bid_mult = {'trade': 1.08, 'clinic': 1.08, 'partner': 1.08}
        self.seen_accounts_by_seg = {'fast': set(), 'dining': set(), 'franchise': set()}
        self.camp_runs = 0
        self.camp_new_accts = 0
        self.camp_spend = 0
        self.signed_count = 0
        self.lost_count = 0
        self.accepted_count = 0
        self.terminated_count = 0
        self.seen_delivery_keys = set()
        self.cap_samples = []

    def _ingest_observation(self, obs):
        week = int(obs.get('week', 1))
        rnd = int(obs.get('round', week))
        if week == 1 or rnd == 1 or week <= self.last_week:
            self.reset()
        self.last_week = week

        impl_open = obs.get('implementation_open') or {}
        if impl_open:
            vals = [int(v) for v in impl_open.values()]
            self.cap_samples.append(sum(vals) / float(len(vals)))

        for d in obs.get('deliveries') or []:
            lid = d.get('id')
            st = d.get('status')
            dw = d.get('week')
            if lid and st in ('signed', 'accepted', 'terminated', 'lost'):
                self.closed_ids.add(lid)
                dkey = (lid, st, dw)
                if dkey not in self.seen_delivery_keys:
                    self.seen_delivery_keys.add(dkey)
                    if st == 'signed':
                        self.signed_count += 1
                    elif st == 'lost':
                        self.lost_count += 1
                    elif st == 'accepted':
                        self.accepted_count += 1
                    elif st == 'terminated':
                        self.terminated_count += 1

        leads = obs.get('leads') or {}
        for lid, lead in leads.items():
            seg = lead.get('segment')
            if seg in self.seen_accounts_by_seg:
                self.seen_accounts_by_seg[seg].add(lid)
            diag = lead.get('diagnostic')
            if isinstance(diag, dict):
                st = str(diag.get('stage') or '').lower()
                if st in ('closed', 'lost', 'signed', 'terminated', 'accepted', 'disqualified', 'dead', 'inactive'):
                    self.closed_ids.add(lid)
                diw = diag.get('decision_in_weeks')
                if isinstance(diw, int):
                    if lid not in self.diag_tracker:
                        t_wk = (lead.get('touches') or {}).get('triage')
                        ref_wk = (t_wk + 1) if (isinstance(t_wk, int) and t_wk > 0 and t_wk < week) else week
                        self.diag_tracker[lid] = {'ref_week': ref_wk, 'init_diw': diw, 'dynamic': False}
                    else:
                        tr = self.diag_tracker[lid]
                        if diw != tr['init_diw']:
                            tr['dynamic'] = True

        media = obs.get('media') or {}
        for rep in obs.get('reports') or []:
            ch = rep.get('channel')
            if ch not in CHANNELS:
                continue
            won = bool(rep.get('won_boost'))
            bid = int(rep.get('bid_yuan', 0))
            paid = int(rep.get('paid_yuan', CHANNEL_BASE[ch]))
            n_new = int(rep.get('new_crm_accounts', 0))
            self.camp_runs += 1
            self.camp_new_accts += n_new
            self.camp_spend += paid

            base = CHANNEL_BASE[ch]
            thresh_paid = max(0, paid - base)
            ref_now = int((media.get(ch) or {}).get('reference_yuan') or 2500)
            if won and thresh_paid > 0 and ref_now > 0:
                obs_ratio = thresh_paid / max(500.0, float(ref_now))
                target = min(1.38, max(0.92, obs_ratio + 0.06))
                self.bid_mult[ch] = 0.60 * self.bid_mult[ch] + 0.40 * target
            elif not won and bid > 0:
                self.bid_mult[ch] = min(1.42, self.bid_mult[ch] + 0.10)

    def _avg_impl_cap(self, obs):
        impl_open = obs.get('implementation_open') or {}
        cur = 3.5
        if impl_open:
            vals = [int(v) for v in impl_open.values()]
            cur = sum(vals) / float(len(vals))
        if self.cap_samples:
            hist = sum(self.cap_samples) / float(len(self.cap_samples))
            return 0.55 * cur + 0.45 * hist
        return cur

    def _has_touch(self, lid, lead, touch_key):
        touches = lead.get('touches') or {}
        if (touches.get(touch_key) or 0) > 0:
            return True
        if touch_key in self.submitted_touches.get(lid, set()):
            return True
        if touch_key == 'reserve' and lead.get('reserved_start_week') is not None:
            return True
        if touch_key == 'workshop' and lead.get('workshop_verified'):
            return True
        if touch_key == 'pilot' and (lead.get('pilot_result') is not None or (lead.get('pilot_pending_until') or 0) > 0):
            return True
        return False

    def _is_pilot_pending(self, week, lid, lead):
        if lead.get('pilot_result') is not None:
            return False
        ppu = lead.get('pilot_pending_until') or 0
        if ppu > week:
            return True
        touches = lead.get('touches') or {}
        p_week = touches.get('pilot') or self.pilot_submitted_week.get(lid, 0)
        if p_week and week < p_week + 2:
            return True
        if ppu == week and p_week:
            return True
        return False

    def _est_selection_week(self, week, lid, lead):
        sw = lead.get('selection_week')
        if isinstance(sw, int) and sw >= 1:
            return sw
        diag = lead.get('diagnostic')
        if isinstance(diag, dict):
            diw = diag.get('decision_in_weeks')
            if isinstance(diw, int) and diw >= 0:
                tr = self.diag_tracker.get(lid)
                if tr and not tr['dynamic']:
                    return tr['ref_week'] + diw
                return week + diw
        return None

    def _lead_gross_margin(self, lead):
        seg = lead.get('segment', 'fast')
        if seg not in BASE_REV:
            seg = 'fast'
        stores = int(lead.get('stores') or 8)
        rev = BASE_REV[seg] + 900 * stores
        diag = lead.get('diagnostic')
        integ = 'medium'
        if isinstance(diag, dict) and diag.get('integration'):
            integ = str(diag.get('integration')).lower()
        integ_cost = 2600
        if 'low' in integ or 'light' in integ or 'simple' in integ:
            integ_cost = 1300
        elif 'high' in integ or 'heavy' in integ or 'complex' in integ:
            integ_cost = 4700
        return rev - (BASE_DELIV[seg] + integ_cost)

    def _choose_brief_target(self, lid, lead, margin):
        comm = lead.get('committee') or {}
        mig = lead.get('migration_request')
        ws_done = bool(lead.get('workshop_verified'))
        eng = int(50 if lead.get('engagement') is None else lead.get('engagement'))
        handoffs = lead.get('internal_handoffs') or []
        recent_receivers = [h.get('receiver') for h in handoffs if h.get('receiver') in ROLES]

        best_role = None
        best_score = -1.0
        for r in ROLES:
            if self._has_touch(lid, lead, 'brief_' + r):
                continue
            status = comm.get(r)
            sc = 0.0
            if status == 'concern':
                sc = 115.0
            elif ws_done and mig == 'documents' and r in ('finance', 'hq') and status != 'support':
                sc = 82.0 if r == 'finance' else 54.0
            elif ws_done and margin >= 38000 and eng < 82 and status in ('unconfirmed', None):
                if r in recent_receivers or r == 'finance':
                    sc = 48.0

            if sc > 0:
                if r in recent_receivers:
                    sc += 14.0
                if r == 'finance' and mig == 'documents':
                    sc += 20.0
            if sc > best_score:
                best_score = sc
                best_role = r

        if best_role is None or best_score < 45.0:
            return None, None, 0.0

        ev = ROLE_BEST_EVIDENCE[best_role]
        if mig == 'documents' and best_role in ('finance', 'hq'):
            ev = 'worksheet'
        elif best_role == 'store' and mig == 'store_trial':
            ev = 'demo'
        return best_role, ev, best_score

    def _choose_reserve_week(self, week, lid, lead, impl_avail, tight_cap):
        units = lead.get('implementation_units')
        if not isinstance(units, int) or units <= 0:
            units = 1
        est_sel = self._est_selection_week(week, lid, lead)
        if est_sel is None:
            return None, 0.0
        if est_sel < week or est_sel > 27:
            return None, 0.0

        pref = lead.get('launch_preference')
        candidates = []
        for sw in range(week + 1, min(29, week + 5)):
            cap = impl_avail.get(str(sw), 0)
            if cap < units:
                continue
            if not (est_sel <= sw <= est_sel + 2):
                continue
            delay = sw - est_sel
            sc = 118.0 - 16.0 * delay
            if delay == 1 and sw >= week + 2 and pref != 'tight':
                sc += 18.0
            if pref == 'tight' and delay <= 1:
                sc += 25.0
            if cap <= units or tight_cap:
                sc += 32.0
            candidates.append((sc, sw))

        if not candidates:
            return None, 0.0
        candidates.sort(reverse=True)
        best_sc, best_sw = candidates[0]

        urgency = 1.0
        if est_sel <= week + 2:
            urgency += 0.55
        if pref == 'tight':
            urgency += 0.42
        if tight_cap:
            urgency += 0.58
        return best_sw, best_sc * urgency

    def _build_nurture_candidates(self, obs, budget_cap):
        week = int(obs['week'])
        leads = obs.get('leads') or {}
        impl_open = dict(obs.get('implementation_open') or {})
        avg_cap = self._avg_impl_cap(obs)
        tight_cap = avg_cap <= 2.35
        sum_near_cap = sum(int(v) for v in impl_open.values()) if impl_open else 14
        max_sel_cutoff = 24 if (tight_cap and sum_near_cap <= 5) else (25 if tight_cap else 27)

        win_rate_adj = 1.0
        tot_decided = self.signed_count + self.lost_count
        if tot_decided >= 4:
            emp_wr = (self.signed_count + 2.0) / (tot_decided + 4.0)
            win_rate_adj = max(0.68, min(1.16, emp_wr / 0.48))

        unreserved_verified = sum(
            1 for lid, l in leads.items()
            if lid not in self.closed_ids
            and l.get('workshop_verified')
            and not self._has_touch(lid, l, 'reserve')
        )

        candidates = []
        for lid, lead in leads.items():
            if lid in self.closed_ids:
                continue
            if lead.get('pilot_result') == 'blocked':
                continue

            est_sel = self._est_selection_week(week, lid, lead)
            has_rsw = lead.get('reserved_start_week') is not None or self._has_touch(lid, lead, 'reserve')
            cutoff = 27 if has_rsw else max_sel_cutoff
            if est_sel is not None and (est_sel < week or est_sel > cutoff):
                continue

            margin = self._lead_gross_margin(lead)
            eng = int(50 if lead.get('engagement') is None else lead.get('engagement'))
            headroom = 1.06 if eng < 78 else (0.92 if eng < 90 else 0.76)
            eff_margin = margin * win_rate_adj * headroom
            if lead.get('renewal_signal') == 'reported_offer':
                eff_margin *= 0.93
            concerns_cnt = sum(1 for v in (lead.get('committee') or {}).values() if v == 'concern')

            pilot_pending = self._is_pilot_pending(week, lid, lead)
            ws_done = bool(lead.get('workshop_verified'))
            mig = lead.get('migration_request')
            pilot_done = lead.get('pilot_result') == 'passed' or self._has_touch(lid, lead, 'pilot')

            if ws_done and not has_rsw:
                unpiloted_trial = (mig == 'store_trial' and not pilot_done)
                allow_res = True
                if unpiloted_trial:
                    if est_sel is None or est_sel >= week + 2:
                        allow_res = tight_cap and margin >= 35000
                    elif margin < 32000:
                        allow_res = False
                min_res_margin = 21000 if tight_cap else 23500
                if allow_res and margin >= min_res_margin:
                    sw, r_score = self._choose_reserve_week(week, lid, lead, impl_open, tight_cap)
                    if sw is not None:
                        delay_saved = 9200.0 if tight_cap else 3200.0
                        if lead.get('launch_preference') == 'tight':
                            delay_saved += 4500.0
                        ev_gain = 0.19 * eff_margin + delay_saved + 16.0 * r_score - NURTURE_COST['reserve']
                        if ev_gain > 2000:
                            candidates.append({
                                'priority': ev_gain / NURTURE_HOURS['reserve'],
                                'ev_gain': ev_gain,
                                'id': lid,
                                'item': {'id': lid, 'action': 'reserve', 'start_week': int(sw)},
                                'cost': NURTURE_COST['reserve'],
                                'h_this': NURTURE_HOURS['reserve'],
                                'h_next': 0,
                                'units': int(lead.get('implementation_units') or 1),
                            })

            if pilot_pending:
                continue

            if ws_done and not self._has_touch(lid, lead, 'pilot'):
                time_ok = (est_sel is None and week <= 15) or (est_sel is not None and week + 2 <= est_sel <= cutoff)
                diag = lead.get('diagnostic') if isinstance(lead.get('diagnostic'), dict) else {}
                integ_str = str(diag.get('integration') or '').lower()
                wants_pilot = (mig == 'store_trial' and margin >= 25500) or ('high' in integ_str and margin >= 44000)
                if time_ok and wants_pilot:
                    boost = 0.48 if mig == 'store_trial' else 0.31
                    ev_gain = boost * eff_margin - NURTURE_COST['pilot']
                    if est_sel is not None and est_sel <= week + 3:
                        ev_gain += 3800
                    if ev_gain > 1800:
                        candidates.append({
                            'priority': ev_gain / 2.05,
                            'ev_gain': ev_gain,
                            'id': lid,
                            'item': {'id': lid, 'action': 'pilot'},
                            'cost': NURTURE_COST['pilot'],
                            'h_this': NURTURE_HOURS['pilot'],
                            'h_next': 2,
                            'units': 0,
                        })

            if not ws_done and not self._has_touch(lid, lead, 'workshop'):
                time_ok = (est_sel is None and week <= 16) or (est_sel is not None and week + 1 <= est_sel <= cutoff)
                min_ws_margin = 31500 if tight_cap else 24500
                if tight_cap and (unreserved_verified >= max(3, sum_near_cap - 1)):
                    min_ws_margin = 39000
                if tight_cap and int(lead.get('stores') or 8) >= 24 and avg_cap < 2.2:
                    min_ws_margin = 47000
                if time_ok and margin >= min_ws_margin:
                    ev_gain = 0.28 * eff_margin - NURTURE_COST['workshop']
                    if est_sel is not None and week + 1 <= est_sel <= week + 4:
                        ev_gain += 3400
                    if concerns_cnt >= 2 and margin < 33000:
                        ev_gain -= 3200
                    if tight_cap and int(lead.get('stores') or 8) < 14:
                        ev_gain += 1800
                    if ev_gain > 2300:
                        candidates.append({
                            'priority': ev_gain / NURTURE_HOURS['workshop'],
                            'ev_gain': ev_gain,
                            'id': lid,
                            'item': {'id': lid, 'action': 'workshop'},
                            'cost': NURTURE_COST['workshop'],
                            'h_this': NURTURE_HOURS['workshop'],
                            'h_next': 0,
                            'units': 0,
                        })

            b_role, b_ev, b_sc = self._choose_brief_target(lid, lead, margin)
            if b_role is not None:
                time_ok = (est_sel is None and week <= 16) or (est_sel is not None and week + 1 <= est_sel <= cutoff)
                comm_status = (lead.get('committee') or {}).get(b_role)
                allow_brief = False
                if ws_done and margin >= 23500:
                    allow_brief = True
                elif comm_status == 'concern' and margin >= (34000 if tight_cap else 27500) and (not tight_cap or self._has_touch(lid, lead, 'workshop')):
                    allow_brief = True
                if time_ok and allow_brief:
                    if comm_status == 'concern':
                        boost = 0.26
                    elif mig == 'documents' and b_ev == 'worksheet':
                        boost = 0.17
                    else:
                        boost = 0.10
                    ev_gain = boost * eff_margin - NURTURE_COST['brief']
                    if comm_status == 'concern':
                        ev_gain += 2200
                    if ev_gain > 1900:
                        candidates.append({
                            'priority': ev_gain / NURTURE_HOURS['brief'],
                            'ev_gain': ev_gain,
                            'id': lid,
                            'item': {'id': lid, 'action': 'brief', 'role': b_role, 'evidence': b_ev},
                            'cost': NURTURE_COST['brief'],
                            'h_this': NURTURE_HOURS['brief'],
                            'h_next': 0,
                            'units': 0,
                        })

        candidates.sort(key=lambda x: (x['priority'], x['ev_gain']), reverse=True)

        avail_h = int(obs.get('available_sales_hours') or 0)
        next_h = int(obs.get('next_week_sales_hours') or 0)
        used_h = 0
        used_next_h = 0
        used_cost = 0
        used_leads = set()
        impl_rem = {str(k): int(v) for k, v in impl_open.items()}
        chosen = []

        for cand in candidates:
            lid = cand['id']
            if lid in used_leads:
                continue
            if used_cost + cand['cost'] > budget_cap:
                continue
            if used_h + cand['h_this'] > avail_h:
                continue
            if used_next_h + cand['h_next'] > next_h:
                continue
            item = cand['item']
            if item['action'] == 'reserve':
                sw_key = str(item['start_week'])
                u = max(1, cand['units'])
                if impl_rem.get(sw_key, 0) < u:
                    continue
                impl_rem[sw_key] -= u
            used_leads.add(lid)
            used_cost += cand['cost']
            used_h += cand['h_this']
            used_next_h += cand['h_next']
            chosen.append(item)

        return chosen, used_cost, used_h

    def _choose_campaign(self, obs, avail_budget, high_val_unworked):
        week = int(obs['week'])
        avg_cap = self._avg_impl_cap(obs)
        tight_cap = avg_cap <= 2.35
        max_camp_week = 10 if tight_cap else 14
        if week > max_camp_week:
            return None
        if high_val_unworked >= (4 if tight_cap else 9) and week >= 5:
            return None
        if week >= 11 and high_val_unworked >= (3 if tight_cap else 6):
            return None

        emp_yield_mult = 1.0
        if self.camp_runs >= 2:
            avg_new = (self.camp_new_accts + 3.6) / (self.camp_runs + 1.5)
            emp_yield_mult = max(0.38, min(1.38, avg_new / 2.45))

        win_rate_adj = 1.0
        tot_decided = self.signed_count + self.lost_count
        if tot_decided >= 3:
            emp_wr = (self.signed_count + 1.5) / (tot_decided + 3.2)
            win_rate_adj = max(0.62, min(1.22, emp_wr / 0.48))

        market = obs.get('market') or {}
        pulse = obs.get('pipeline_pulse') or {}
        partner_cov = obs.get('partner_coverage') or {}
        media = obs.get('media') or {}
        comp = obs.get('competitor') or {}
        cycle = obs.get('category_cycle')
        cycle_idx = int(cycle.get('index', 100)) if isinstance(cycle, dict) else 100

        seg_base_val = {'franchise': 44500.0, 'dining': 31000.0, 'fast': 16500.0}
        if tight_cap:
            seg_base_val = {'franchise': 39500.0, 'dining': 29500.0, 'fast': 13500.0}

        best_campaign = None
        best_net_ev = 2200.0 if week <= 9 else 4200.0
        if tight_cap:
            best_net_ev += 1800.0

        for seg in SEGMENTS:
            rem_pool = max(0, 27 - len(self.seen_accounts_by_seg.get(seg, set())))
            if rem_pool <= 2:
                continue
            pool_factor = pow(rem_pool / 27.0, 0.85)
            p_idx = float(pulse.get(seg, 100)) / 100.0
            c_info = comp.get(seg) or {}
            c_press = (float(c_info.get('bundle_index', 100)) + float(c_info.get('copy_index', 100))) / 200.0
            comp_factor = max(0.78, min(1.18, 1.12 - 0.16 * (c_press - 1.0)))

            for role in ROLES:
                m_idx = float((market.get(seg) or {}).get(role, 100)) / 100.0
                ev = ROLE_BEST_EVIDENCE[role]

                for ch in CHANNELS:
                    base_fee = CHANNEL_BASE[ch]
                    m_ch = media.get(ch) or {}
                    att = float(m_ch.get('attention_index', 100)) / 100.0
                    ref_y = int(m_ch.get('reference_yuan', 2500))

                    ch_fit = att
                    if ch == 'partner':
                        pcov = float(partner_cov.get(seg, 100)) / 100.0
                        ch_fit *= (0.50 + 0.50 * pcov)
                    elif ch == 'clinic':
                        if seg in ('franchise', 'dining'):
                            ch_fit *= 1.08
                    elif ch == 'trade':
                        if seg == 'fast':
                            ch_fit *= 1.05

                    used_cnt = self.combo_counts.get((seg, role, ch), 0)
                    novelty = pow(0.86, used_cnt)
                    time_decay = 1.0 if week <= 8 else max(0.45, 1.0 - 0.085 * (week - 8))
                    cyc_factor = max(0.85, min(1.15, cycle_idx / 100.0))

                    est_leads_base = (
                        2.0 * emp_yield_mult * pool_factor * m_idx * p_idx
                        * ch_fit * comp_factor * novelty * cyc_factor
                    )
                    conv_prob = 0.35 * win_rate_adj * time_decay
                    net_val_per_lead = max(3000.0, seg_base_val[seg] * conv_prob - 2400.0)

                    for use_boost in (True, False):
                        if use_boost:
                            bid = int(round(ref_y * self.bid_mult[ch]))
                            bid = max(500, min(5500, bid))
                        else:
                            bid = 0

                        commit_cost = base_fee + bid
                        if commit_cost > avail_budget:
                            continue
                        if avail_budget - commit_cost < 12000 and high_val_unworked >= 3:
                            continue

                        est_leads = est_leads_base * (1.52 if use_boost else 1.0)
                        exp_spend = base_fee + (int(0.90 * bid) if use_boost else 0)
                        net_ev = est_leads * net_val_per_lead - exp_spend
                        if net_ev > best_net_ev:
                            best_net_ev = net_ev
                            best_campaign = {
                                'segment': seg,
                                'role': role,
                                'evidence': ev,
                                'channel': ch,
                                'bid_yuan': int(bid),
                            }

        return best_campaign

    def _sanitize_action(self, obs, action):
        if not isinstance(action, dict):
            return {}
        week = int(obs.get('week', 1))
        rem_yuan = int(obs.get('remaining_yuan', 0))
        avail_h = int(obs.get('available_sales_hours', 0))
        next_h = int(obs.get('next_week_sales_hours', 0))
        leads = obs.get('leads') or {}
        impl_open = {str(k): int(v) for k, v in (obs.get('implementation_open') or {}).items()}

        clean = {}
        cost_used = 0
        h_used = 0
        nh_used = 0
        seen_ids = set()

        valid_nurture = []
        for item in action.get('nurture') or []:
            if not isinstance(item, dict):
                continue
            lid = item.get('id')
            act = item.get('action')
            if not isinstance(lid, str) or lid not in leads or lid in seen_ids or lid in self.closed_ids:
                continue
            if act not in NURTURE_COST:
                continue
            lead = leads[lid]
            if self._is_pilot_pending(week, lid, lead) and act != 'reserve':
                continue

            c = NURTURE_COST[act]
            h = NURTURE_HOURS[act]
            nh = 2 if act == 'pilot' else 0
            if cost_used + c > rem_yuan or h_used + h > avail_h or nh_used + nh > next_h:
                continue

            if act in ('triage', 'workshop', 'pilot'):
                if self._has_touch(lid, lead, act):
                    continue
                if act == 'pilot' and not lead.get('workshop_verified', False):
                    continue
                clean_item = {'id': lid, 'action': act}
            elif act == 'brief':
                r = item.get('role')
                ev = item.get('evidence')
                if r not in ROLES or ev not in EVIDENCES:
                    continue
                if self._has_touch(lid, lead, 'brief_' + r):
                    continue
                clean_item = {'id': lid, 'action': 'brief', 'role': r, 'evidence': ev}
            elif act == 'reserve':
                sw = item.get('start_week')
                if type(sw) is not int:
                    continue
                if not lead.get('workshop_verified', False) or self._has_touch(lid, lead, 'reserve'):
                    continue
                if not (week + 1 <= sw <= week + 4):
                    continue
                sw_key = str(sw)
                units = lead.get('implementation_units')
                if not isinstance(units, int) or units <= 0:
                    units = 1
                if sw_key not in impl_open or impl_open[sw_key] < units:
                    continue
                impl_open[sw_key] -= units
                clean_item = {'id': lid, 'action': 'reserve', 'start_week': sw}
            else:
                continue

            seen_ids.add(lid)
            cost_used += c
            h_used += h
            nh_used += nh
            valid_nurture.append(clean_item)

        if valid_nurture:
            clean['nurture'] = valid_nurture

        camp = action.get('campaign')
        if isinstance(camp, dict):
            seg = camp.get('segment')
            role = camp.get('role')
            ev = camp.get('evidence')
            ch = camp.get('channel')
            bid = camp.get('bid_yuan')
            if (
                seg in SEGMENTS
                and role in ROLES
                and ev in EVIDENCES
                and ch in CHANNELS
                and type(bid) is int
                and bid >= 0
            ):
                c_cost = CHANNEL_BASE[ch] + bid
                if cost_used + c_cost <= rem_yuan:
                    clean['campaign'] = {
                        'segment': seg,
                        'role': role,
                        'evidence': ev,
                        'channel': ch,
                        'bid_yuan': bid,
                    }

        return clean

    def _record_submitted(self, week, clean_action):
        camp = clean_action.get('campaign')
        if camp:
            key = (camp['segment'], camp['role'], camp['channel'])
            self.combo_counts[key] = self.combo_counts.get(key, 0) + 1
            self.campaign_history.append((week, camp))
        for item in clean_action.get('nurture') or []:
            lid = item['id']
            act = item['action']
            s = self.submitted_touches.setdefault(lid, set())
            if act == 'brief':
                s.add('brief_' + item['role'])
            else:
                s.add(act)
            if act == 'pilot':
                self.pilot_submitted_week[lid] = week

    def decide(self, observation):
        if not isinstance(observation, dict):
            return {}
        self._ingest_observation(observation)
        week = int(observation.get('week', 1))
        if week < 1 or week > 18:
            return {}

        rem_yuan = int(observation.get('remaining_yuan', 0))
        leads = observation.get('leads') or {}

        high_val_unworked = 0
        for lid, lead in leads.items():
            if lid not in self.closed_ids and not lead.get('workshop_verified'):
                if self._lead_gross_margin(lead) >= 27000:
                    high_val_unworked += 1

        nurture_list, nurture_cost, _ = self._build_nurture_candidates(observation, rem_yuan)
        avail_for_campaign = rem_yuan - nurture_cost
        campaign = self._choose_campaign(observation, avail_for_campaign, high_val_unworked)

        if campaign is None and week <= 10 and high_val_unworked <= 3 and rem_yuan >= 15000:
            reserve_for_camp = min(rem_yuan, 14500)
            n_list2, n_cost2, _ = self._build_nurture_candidates(observation, max(0, rem_yuan - reserve_for_camp))
            camp2 = self._choose_campaign(observation, rem_yuan - n_cost2, high_val_unworked)
            if camp2 is not None:
                nurture_list = n_list2
                campaign = camp2

        raw_action = {}
        if campaign is not None:
            raw_action['campaign'] = campaign
        if nurture_list:
            raw_action['nurture'] = nurture_list

        clean_action = self._sanitize_action(observation, raw_action)
        self._record_submitted(week, clean_action)
        return clean_action


_ENGINE = _StrategyEngine()


def decide(observation):
    try:
        return _ENGINE.decide(observation)
    except Exception:
        return {}
