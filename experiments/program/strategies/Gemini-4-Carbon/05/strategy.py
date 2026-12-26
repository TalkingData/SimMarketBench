class Strategy:
    def __init__(self):
        self.history = []
        self.initialized_priors = False
        self.avg_snack = 130.0
        self.avg_family = 65.0
        self.avg_gift = 38.0
        self.k_routine_raw = 2.45
        self.k_gift_idx = 1.05
        self.origin_avg = 100.0
        self.origin_panel = {}
        self.late_gift_boost = 1.0
        self.bid_bump = {"raw": 28, "shell": 26, "freight": 42}
        self.last_bids = {}
        self.prev_open_boxes = None
        self.prev_open_raw = None

    def _si(self, val, default=0):
        if val is None or isinstance(val, bool):
            return default
        try:
            return int(val)
        except (TypeError, ValueError):
            return default

    def _init_day1_priors(self, obs):
        market = obs.get("market") or {}
        r_idx = max(15, self._si(market.get("routine_pipeline_index"), 135))
        g_int = max(5, self._si(market.get("gift_interest_index"), 30))
        g_pipe = max(5, self._si(market.get("gift_pipeline_index"), 38))

        est_daily_routine_raw = r_idx * self.k_routine_raw
        self.avg_snack = max(25.0, est_daily_routine_raw * 0.41)
        self.avg_family = max(12.0, (est_daily_routine_raw * 0.59) / 3.0)
        self.avg_gift = max(8.0, max(g_int, g_pipe) * self.k_gift_idx)

        op = market.get("origin_panel")
        if isinstance(op, dict) and op:
            vals = [self._si(v, 100) for v in op.values()]
            self.origin_panel = {str(k): self._si(v, 100) for k, v in op.items()}
            if vals:
                self.origin_avg = sum(vals) / float(len(vals))

        lp = market.get("late_panel")
        if isinstance(lp, dict) and lp:
            inter = max(1, self._si(lp.get("interviewed"), 80))
            tent = max(0, self._si(lp.get("tentative_orders"), 20))
            ratio = tent / float(inter)
            self.late_gift_boost = max(0.75, min(1.55, 0.75 + ratio * 1.1))

        self.initialized_priors = True

    def _update_state(self, obs):
        self.history.append(obs)
        day = self._si(obs.get("day"), 1)
        market = obs.get("market") or {}
        holiday_day = self._si(market.get("holiday_delivery_day"), 28)

        if not self.initialized_priors:
            self._init_day1_priors(obs)

        recent = obs.get("recent") or {}
        orders = recent.get("orders")
        if isinstance(orders, dict) and orders:
            s_ord = self._si(orders.get("snack"), 0)
            f_ord = self._si(orders.get("family"), 0)
            g_ord = self._si(orders.get("gift"), 0)

            # De-censor stockouts using yesterday's opening stock
            if self.prev_open_boxes is not None and self.prev_open_boxes > 0 and g_ord >= self.prev_open_boxes:
                g_eff = max(self.avg_gift, g_ord * 1.25)
            elif self.prev_open_boxes == 0:
                g_eff = self.avg_gift
            else:
                g_eff = float(g_ord)

            raw_used = s_ord + 3 * f_ord
            if self.prev_open_raw is not None and self.prev_open_raw > 0 and raw_used >= max(1, self.prev_open_raw - 3):
                s_eff = max(self.avg_snack, s_ord * 1.20)
                f_eff = max(self.avg_family, f_ord * 1.20)
            else:
                s_eff = float(s_ord)
                f_eff = float(f_ord)

            alpha = 0.32
            self.avg_snack = (1.0 - alpha) * self.avg_snack + alpha * s_eff
            self.avg_family = (1.0 - alpha) * self.avg_family + alpha * f_eff
            if day <= holiday_day + 1:
                self.avg_gift = (1.0 - alpha) * self.avg_gift + alpha * g_eff
            else:
                self.avg_gift = 0.5 * self.avg_gift + 0.5 * g_eff

            r_idx = self._si(market.get("routine_pipeline_index"), 0)
            if r_idx >= 15:
                obs_k_r = (s_eff + 3.0 * f_eff) / float(r_idx)
                self.k_routine_raw = 0.78 * self.k_routine_raw + 0.22 * max(0.8, min(6.0, obs_k_r))

            g_idx = self._si(market.get("gift_interest_index"), 0)
            if day <= holiday_day and g_idx >= 8 and (self.prev_open_boxes is None or self.prev_open_boxes > g_ord):
                obs_k_g = g_eff / float(g_idx)
                self.k_gift_idx = 0.78 * self.k_gift_idx + 0.22 * max(0.3, min(3.2, obs_k_g))

        # Adapt auction bid premiums using recent.auction feedback
        auc = recent.get("auction")
        if isinstance(auc, dict) and self.last_bids:
            for rk in ("raw", "shell", "freight"):
                if rk in self.last_bids and isinstance(auc.get(rk), dict):
                    won = self._si(auc[rk].get("won"), 0)
                    mkt = self._si(auc[rk].get("market_taken"), 0)
                    req_u = self.last_bids[rk]
                    if req_u > 0 and won == 0 and mkt > 0:
                        self.bid_bump[rk] = min(140, self.bid_bump[rk] + 22)
                    elif req_u > 0 and won >= req_u:
                        self.bid_bump[rk] = max(12, self.bid_bump[rk] - 6)
        self.last_bids = {}

    def _forecast_gift_Window(self, obs, start_day, end_day):
        if end_day < start_day:
            return 0.0
        market = obs.get("market") or {}
        day = self._si(obs.get("day"), 1)
        holiday_day = self._si(market.get("holiday_delivery_day"), 28)
        g_int = self._si(market.get("gift_interest_index"), 0)
        g_pipe = self._si(market.get("gift_pipeline_index"), 0)

        near_rate = max(self.avg_gift, g_int * self.k_gift_idx) if day <= holiday_day else min(self.avg_gift, 8.0)
        pipe_rate = max(near_rate * 0.85, g_pipe * self.k_gift_idx) if g_pipe > 0 else near_rate

        total = 0.0
        for d in range(start_day, end_day + 1):
            if d > holiday_day:
                total += min(6.0, max(1.5, self.avg_gift * 0.12))
            elif d <= day + 2:
                total += near_rate
            elif d <= day + 8:
                total += max(near_rate * 0.9, pipe_rate)
            else:
                # Peak holiday gift curve around Days 16-26
                if 15 <= d <= holiday_day - 1:
                    seasonal_mult = 1.45 * self.late_gift_boost
                else:
                    seasonal_mult = 1.10 * self.late_gift_boost
                base_g = max(near_rate, pipe_rate)
                total += base_g * max(0.85, min(2.1, seasonal_mult))
        return total

    def _forecast_remaining_raw(self, obs, start_day, end_day=42):
        if end_day < start_day:
            return 0.0
        market = obs.get("market") or {}
        r_idx = self._si(market.get("routine_pipeline_index"), 0)
        ewma_rout_raw = self.avg_snack + 3.0 * self.avg_family
        if r_idx > 0:
            daily_rout_raw = 0.55 * ewma_rout_raw + 0.45 * (r_idx * self.k_routine_raw)
        else:
            daily_rout_raw = ewma_rout_raw

        n_days = end_day - start_day + 1
        gift_boxes_needed = self._forecast_gift_Window(obs, start_day, end_day)
        # Subtract current already-assembled gift_boxes since their raw is already packed
        stock = obs.get("stock") or {}
        open_boxes = max(0, self._si(stock.get("gift_boxes"), 0))
        net_new_boxes = max(0.0, gift_boxes_needed - open_boxes)
        return n_days * daily_rout_raw + net_new_boxes * 5.0

    def _total_inbound(self, inbound, key, max_due_day=999):
        total = 0
        if not isinstance(inbound, dict):
            return 0
        for d_str, entry in inbound.items():
            dd = self._si(d_str, 999)
            if dd <= max_due_day and isinstance(entry, dict):
                total += max(0, self._si(entry.get(key), 0))
        return total

    def _total_raw_supply(self, obs):
        stock = obs.get("stock") or {}
        contract = obs.get("contract") or {}
        raw_now = max(0, self._si(stock.get("raw_units"), 0))
        inb_raw = self._total_inbound(obs.get("inbound") or {}, "raw", 42)
        rem_deliv = contract.get("remaining_deliveries") or {}
        c_rem = sum(max(0, self._si(v, 0)) for k, v in rem_deliv.items() if self._si(k, 99) <= 42)
        return raw_now + inb_raw + c_rem

    def _handle_day_1_assignment(self, obs, action, cash_fen):
        contract = obs.get("contract") or {}
        offer = contract.get("assignment_offer")
        if not isinstance(offer, dict) or not offer:
            return 0

        capacity = self._si(offer.get("capacity"), 0)
        min_bid = max(0, self._si(offer.get("min_bid_fen"), 0))
        fixed_fee = max(0, self._si(offer.get("fixed_fee_fen"), 0))
        lot_cap = offer.get("lot_capacity") if isinstance(offer.get("lot_capacity"), dict) else {}
        elig_lots = offer.get("eligible_lots") if isinstance(offer.get("eligible_lots"), dict) else {}
        unit_fen = self._si(contract.get("unit_fen"), 0)
        recovery_fen = self._si(contract.get("recovery_fen"), 0)
        band = max(0, min(3, self._si(offer.get("processor_interest_band"), 1)))
        tight_lot = str(self._si(offer.get("tight_lot_day"), 0))

        if capacity <= 0 or cash_fen <= fixed_fee or not elig_lots:
            return 0

        loss_on_leftover = unit_fen - recovery_fen
        # Remember non-zero bid required when assigning positive quantity
        eff_min_bid = max(1, min_bid)
        if loss_on_leftover <= eff_min_bid + 25:
            return 0

        # Competitive tie-breaking bid (+9 above expected rival band step)
        desired_bid = eff_min_bid + 22 * band + 9
        max_econ_bid = max(eff_min_bid, int(loss_on_leftover * 0.58))
        bid_fen = min(desired_bid, max_econ_bid)

        # Estimate full-season raw consumption + asymmetric safety buffer
        est_42_raw = self._forecast_remaining_raw(obs, 1, 42)
        # Tighter origin supply -> keep bigger raw buffer for retail & high-tier wholesale
        if self.origin_avg < 92:
            safety_mult = 1.24
        elif self.origin_avg < 100:
            safety_mult = 1.16
        else:
            safety_mult = 1.08

        avail_contract_raw = sum(max(0, self._si(v, 0)) for v in elig_lots.values())
        excess_est = int(avail_contract_raw - est_42_raw * safety_mult)
        if excess_est <= 400:
            return 0

        # Budget cap covering every possible interpretation of capacity-based worst-case fee
        sum_lcap = sum(max(0, self._si(v, 0)) for v in lot_cap.values())
        worst_cap_basis = max(capacity, sum_lcap, 1)
        max_assign_cash = int(cash_fen * 0.45)
        if fixed_fee + eff_min_bid * worst_cap_basis > cash_fen:
            return 0
        if fixed_fee + bid_fen * worst_cap_basis > max_assign_cash:
            bid_fen = max(eff_min_bid, (max_assign_cash - fixed_fee) // worst_cap_basis)
        if fixed_fee + bid_fen * worst_cap_basis > cash_fen:
            return 0

        target_assign = min(excess_est, capacity)

        # Keep enough Day 1 raw for Days 1-7 retail + packing before Day 8 delivery
        est_week1_raw = int(self._forecast_remaining_raw(obs, 1, 7) * 1.30) + 1200
        max_lot1_assign = max(0, self._si(elig_lots.get("1"), 0) - est_week1_raw)

        # Order lots: "29" (post-holiday) first, excess "1" (no wholesale window) second,
        # then "22", "15", "8" sorted by higher origin_panel supply & non-tight first
        mid_lots = ["22", "15", "8"]
        mid_lots.sort(key=lambda k: (1 if k == tight_lot else 0, -self.origin_panel.get(k, 100), -int(k)))
        lot_order = ["29", "1"] + mid_lots

        assign_lots = {}
        rem = target_assign
        for lk in lot_order:
            if rem <= 0:
                break
            elig_u = max(0, self._si(elig_lots.get(lk), 0))
            if lk == "1":
                elig_u = min(elig_u, max_lot1_assign)
            lcap_u = max(0, self._si(lot_cap.get(lk), elig_u)) if lot_cap else elig_u
            take = min(rem, elig_u, lcap_u)
            if take > 0:
                assign_lots[lk] = int(take)
                rem -= take

        tot_req = sum(assign_lots.values())
        if tot_req <= 0:
            return 0

        net_saving = tot_req * (loss_on_leftover - bid_fen) - fixed_fee
        if net_saving <= 15000:
            return 0

        worst_cost = fixed_fee + max(capacity, sum_lcap, tot_req) * bid_fen
        if worst_cost > cash_fen:
            return 0

        action["assign_lots"] = assign_lots
        action["assign_bid_fen"] = int(bid_fen)
        return worst_cost

    def _handle_wholesale(self, obs, action, day, holiday_day):
        contract = obs.get("contract") or {}
        offer = contract.get("offer")
        if not isinstance(offer, dict) or not offer:
            return

        avail_u = max(0, self._si(offer.get("units"), 0))
        if avail_u <= 0:
            return

        dday = self._si(offer.get("delivery_day"), day + 2)
        high_fen = max(0, self._si(offer.get("high_fen"), 0))
        low_fen = max(0, self._si(offer.get("low_fen"), 0))
        recovery_fen = max(0, self._si(contract.get("recovery_fen"), 0))
        unit_fen = max(0, self._si(contract.get("unit_fen"), 0))

        # Case 1: Wholesale high_fen beats retail net margin per raw unit (~1720 fen)
        if high_fen >= 1720:
            action["forward_units"] = int(avail_u)
            action["wholesale_floor_fen"] = int(high_fen)
            return

        total_supply = self._total_raw_supply(obs)
        est_rem_raw = self._forecast_remaining_raw(obs, day, 42)

        # Buffer shrinks as season progresses and uncertainty drops
        if dday >= 29:
            safety_mult = 1.10
            min_buf = 450
        elif dday >= 22:
            safety_mult = 1.15
            min_buf = 900
        elif dday >= 15:
            safety_mult = 1.22
            min_buf = 1500
        else:
            safety_mult = 1.30
            min_buf = 2200

        # Also ensure we don't starve inventory before the NEXT delivery after dday
        excess = int(total_supply - max(est_rem_raw * safety_mult, est_rem_raw + min_buf))
        if excess <= 0:
            # Even if not deep excess, if dday >= 22 and high_fen is very attractive (> unit_fen + 260), trim modest buffer
            if dday >= 22 and high_fen >= max(unit_fen + 260, 1320):
                mod_excess = int(total_supply - est_rem_raw * 1.08)
                if mod_excess > 100:
                    fwd = min(avail_u, mod_excess)
                    action["forward_units"] = int(fwd)
                    action["wholesale_floor_fen"] = int(high_fen)
            return

        if high_fen <= recovery_fen and low_fen <= recovery_fen:
            return

        fwd = min(avail_u, excess)
        if fwd > 0:
            floor_p = max(recovery_fen + 1, 1)
            # Early in season, require at least decent spread over recovery unless huge glut
            if dday <= 15 and excess < 4500 and high_fen > recovery_fen + 120:
                floor_p = max(floor_p, min(high_fen, recovery_fen + 90))
            action["forward_units"] = int(fwd)
            action["wholesale_floor_fen"] = int(floor_p)

    def _handle_box_production(self, obs, action, day, holiday_day):
        stock = obs.get("stock") or {}
        market = obs.get("market") or {}
        inbound = obs.get("inbound") or {}

        raw_units = max(0, self._si(stock.get("raw_units"), 0))
        shells = max(0, self._si(stock.get("shells"), 0))
        gift_boxes = max(0, self._si(stock.get("gift_boxes"), 0))
        assembly_cap = max(0, self._si(market.get("assembly_capacity"), 0))
        std_days = max(1, self._si(market.get("standard_days"), 4))

        if raw_units < 5 or shells <= 0 or assembly_cap <= 0:
            action["box_run"] = 0
            return

        # Boxes packed on `day` are first sellable on `day + 1`
        if day >= holiday_day:
            # Post-holiday: avoid zero-recovery dead boxes; only micro-pack if stock is 0 and observed orders persist
            if day <= 33 and gift_boxes < 4 and self.avg_gift >= 6.0:
                want = min(6, int(self.avg_gift) - gift_boxes)
                action["box_run"] = int(max(0, min(want, raw_units // 5, shells, assembly_cap)))
            else:
                action["box_run"] = 0
            return

        # Forecast today's gift sales and remaining pre-holiday gift sales (day+1 .. holiday_day)
        est_today = min(float(gift_boxes), self._forecast_gift_Window(obs, day, day))
        projected_after_today = max(0.0, float(gift_boxes) - est_today)

        rem_future_gift = self._forecast_gift_Window(obs, day + 1, holiday_day)
        # Account for shipping deadline damping on days without express freight if standard misses deadline
        if day + 1 + std_days > holiday_day:
            # Check how much inbound freight we have scheduled for remaining holiday days
            inb_freight = self._total_inbound(inbound, "freight", holiday_day)
            if day == holiday_day - 1:
                # Packing on Day 27 for Day 28 only: be very conservative
                rem_future_gift = min(rem_future_gift * 0.55, max(8.0, inb_freight * 0.95 + rem_future_gift * 0.30))
            else:
                rem_future_gift = max(inb_freight * 0.95, rem_future_gift * 0.62)

        # Total boxes needed for [day+1 .. holiday_day] with slight conservative factor near deadline
        conserv = 0.88 if day >= holiday_day - 3 else (0.94 if day >= holiday_day - 7 else 0.98)
        max_cum_needed = max(0.0, rem_future_gift * conserv - projected_after_today)

        # Rolling target stock buffer ahead of peak so daily assembly_capacity never bottlenecks us
        horizon_days = min(4, holiday_day - day)
        near_horizon_gift = self._forecast_gift_Window(obs, day + 1, min(holiday_day, day + horizon_days))
        if day <= holiday_day - 5:
            target_stock = max(near_horizon_gift * 1.12, min(rem_future_gift * 0.92, assembly_cap * 2.6))
        else:
            target_stock = min(near_horizon_gift * conserv, rem_future_gift * conserv)

        desired_pack = int(min(max_cum_needed, max(0.0, target_stock - projected_after_today)))

        # Also reserve minimum raw for today's routine high-margin snack/family if raw is very low
        est_today_rout_raw = int((self.avg_snack + 3.0 * self.avg_family) * 0.75)
        usable_raw_for_boxes = max(0, raw_units - min(raw_units // 2, est_today_rout_raw))

        can_make = min(usable_raw_for_boxes // 5, shells, assembly_cap)
        action["box_run"] = int(max(0, min(desired_pack, can_make)))

    def _handle_procurement(self, obs, action, day, holiday_day, available_cash):
        if available_cash < 5000:
            return
        market = obs.get("market") or {}
        exchange = market.get("exchange")
        if not isinstance(exchange, dict) or not exchange:
            return

        stock = obs.get("stock") or {}
        inbound = obs.get("inbound") or {}
        std_days = max(1, self._si(market.get("standard_days"), 4))

        shells_now = max(0, self._si(stock.get("shells"), 0))
        boxes_now = max(0, self._si(stock.get("gift_boxes"), 0))
        inb_shells = self._total_inbound(inbound, "shell", holiday_day - 1)

        reserve = {}
        priority = []
        cash_left = int(available_cash)

        # 1. Express Freight: critical when due_day <= holiday_day and due_day + std_days >= holiday_day
        fr_ex = exchange.get("freight")
        if isinstance(fr_ex, dict):
            f_u = max(0, self._si(fr_ex.get("units"), 0))
            f_fl = max(0, self._si(fr_ex.get("floor_fen"), 0))
            f_due = self._si(fr_ex.get("due_day"), 999)
            # Estimate standard_days around peak (can stretch to std_days or std_days+1)
            est_peak_std = max(std_days, 4)
            if f_u > 0 and f_due <= holiday_day and (f_due + est_peak_std >= holiday_day) and f_fl <= 850:
                already_due_fr = self._si((inbound.get(str(f_due)) or {}).get("freight"), 0)
                est_due_gift = self._forecast_gift_Window(obs, f_due, f_due)
                need_fr = max(0, int(est_due_gift * 1.05) - already_due_fr)
                bid = max(1, f_fl + self.bid_bump["freight"])
                if need_fr > 0 and bid <= 920 and cash_left >= bid:
                    want = min(f_u, need_fr, cash_left // bid)
                    if want > 0:
                        reserve["freight"] = {"units": int(want), "bid_fen": int(bid)}
                        priority.append("freight")
                        cash_left -= want * bid
                        self.last_bids["freight"] = int(want)

        # 2. Shells: buy if cheaper than 420 fen base shell surcharge OR if total holiday gift demand > total shells
        sh_ex = exchange.get("shell")
        if isinstance(sh_ex, dict):
            s_u = max(0, self._si(sh_ex.get("units"), 0))
            s_fl = max(0, self._si(sh_ex.get("floor_fen"), 0))
            s_due = self._si(sh_ex.get("due_day"), 999)
            if s_u > 0 and s_due <= holiday_day - 2 and cash_left > 10000:
                free_sched = (510 if day < 12 else 0) + (590 if day < 21 else 0)
                tot_box_supply = boxes_now + shells_now + inb_shells + free_sched
                est_hol_gift = self._forecast_gift_Window(obs, day, holiday_day)
                bid = max(1, s_fl + self.bid_bump["shell"])
                # Total cost of auction shell = bid + 360 assembly vs 780 base shell -> saves money whenever bid < 410!
                if bid <= 405 and boxes_now + shells_now + inb_shells < est_hol_gift * 0.92:
                    need_sh = int(est_hol_gift * 0.92 - (boxes_now + shells_now + inb_shells))
                    want = min(s_u, max(0, need_sh), 350, cash_left // bid)
                elif est_hol_gift > tot_box_supply + 25 and bid <= 980:
                    # Also check we have enough raw to fill extra boxes
                    deficit = int(est_hol_gift - tot_box_supply)
                    want = min(s_u, deficit, 450, cash_left // bid)
                else:
                    want = 0
                if want > 0:
                    reserve["shell"] = {"units": int(want), "bid_fen": int(bid)}
                    priority.append("shell")
                    cash_left -= want * bid
                    self.last_bids["shell"] = int(want)

        # 3. Raw materials: buy only when projected 42-day retail demand exceeds total contract + inbound raw
        # OR when near-term stockout before next scheduled arrival is imminent
        rw_ex = exchange.get("raw")
        if isinstance(rw_ex, dict):
            r_u = max(0, self._si(rw_ex.get("units"), 0))
            r_fl = max(0, self._si(rw_ex.get("floor_fen"), 0))
            r_due = self._si(rw_ex.get("due_day"), 999)
            if r_u > 0 and r_due <= 40 and day >= 2 and cash_left > 10000:
                bid = max(1, r_fl + self.bid_bump["raw"])
                # Retail yields ~1640-1860 fen/raw; buying up to 1320 fen/raw is still clearly profitable when short!
                if bid <= 1320:
                    tot_raw = self._total_raw_supply(obs)
                    est_raw = self._forecast_remaining_raw(obs, day, 42)
                    deficit = int(est_raw * 1.02 - tot_raw)
                    if deficit > 180:
                        want = min(r_u, deficit, 1800, cash_left // bid)
                        if want > 0:
                            reserve["raw"] = {"units": int(want), "bid_fen": int(bid)}
                            priority.append("raw")
                            cash_left -= want * bid
                            self.last_bids["raw"] = int(want)

        if reserve:
            action["reserve"] = reserve
            action["reserve_priority"] = priority

    def _handle_pricing_and_merchandising(self, obs, action, day, holiday_day):
        market = obs.get("market") or {}
        stock = obs.get("stock") or {}
        contract = obs.get("contract") or {}

        raw_now = max(0, self._si(stock.get("raw_units"), 0))
        packed_today = self._si(action.get("box_run"), 0)
        raw_for_retail = max(0, raw_now - 5 * packed_today)
        gift_boxes = max(0, self._si(stock.get("gift_boxes"), 0))
        shells_now = max(0, self._si(stock.get("shells"), 0))
        std_days = max(1, self._si(market.get("standard_days"), 4))
        res_freight = max(0, self._si(obs.get("reserved_freight"), 0))
        sub_idx = self._si(market.get("substitute_index"), 85)
        rival_offer = market.get("rival_offer") or "none"
        rival_disc = max(0, self._si(market.get("rival_discount_pct"), 0))
        recovery_fen = max(0, self._si(contract.get("recovery_fen"), 560))

        std_lp = ((market.get("list_price_fen") or {}).get("standard")) or {}
        b_snack = max(100, self._si(std_lp.get("snack"), 2590))
        b_family = max(300, self._si(std_lp.get("family"), 5990))
        b_gift = max(500, self._si(std_lp.get("gift"), 10900))

        tot_raw = self._total_raw_supply(obs)
        est_rem_raw = max(1.0, self._forecast_remaining_raw(obs, day, 42))
        supply_ratio = tot_raw / est_rem_raw

        # Routine pricing & promotions based on supply/demand ratio and competitive pressure
        promotions = {}
        if supply_ratio > 1.28:
            # Significant raw glut: keep list price at standard anchor and use genuine promotion to drive volume & retention
            snack_p = b_snack
            family_p = b_family
            disc = 12 if supply_ratio > 1.45 else 8
            if sub_idx > 105:
                disc = min(15, disc + 3)
            promotions["snack"] = {"discount_pct": int(disc), "audience": "all"}
            promotions["family"] = {"discount_pct": int(disc), "audience": "all"}
        elif supply_ratio > 1.12:
            snack_p = b_snack
            family_p = b_family
            if sub_idx > 100 or (rival_offer in ("snack", "family") and rival_disc >= 8):
                promotions["snack"] = {"discount_pct": 6, "audience": "all"}
                promotions["family"] = {"discount_pct": 6, "audience": "all"}
        elif supply_ratio < 0.86:
            # Raw scarcity: price premium to maximize margin per raw unit
            prem = 1.10 if sub_idx < 95 else 1.05
            snack_p = int(b_snack * prem)
            family_p = int(b_family * prem)
        else:
            if sub_idx < 62:
                snack_p = int(b_snack * 1.05)
                family_p = int(b_family * 1.05)
            elif sub_idx > 118:
                snack_p = int(b_snack * 0.97)
                family_p = int(b_family * 0.97)
            else:
                snack_p = b_snack
                family_p = b_family

        # Immediate today raw stockout protection
        est_today_rout = self.avg_snack + 3.0 * self.avg_family
        if raw_for_retail < est_today_rout * 0.85 and day < 35:
            snack_p = max(snack_p, int(b_snack * 1.12))
            family_p = max(family_p, int(b_family * 1.12))
            promotions.pop("snack", None)
            promotions.pop("family", None)

        # Ensure net price after discount always strongly beats recovery_fen + dispatch/commission
        min_snack_p = recovery_fen + 750
        min_family_p = recovery_fen * 3 + 950
        snack_p = max(min_snack_p, snack_p)
        family_p = max(min_family_p, family_p)

        # Gift box pricing & promotion
        est_today_gift = max(1.0, self._forecast_gift_Window(obs, day, day))
        est_rem_hol_gift = max(1.0, self._forecast_gift_Window(obs, day, holiday_day)) if day <= holiday_day else 1.0

        if day <= holiday_day:
            if gift_boxes > 0 and gift_boxes < est_today_gift * 0.92:
                # Today's shelf gift boxes will likely sell out -> charge premium!
                gift_p = int(b_gift * (1.12 if sub_idx < 95 else 1.07))
            elif day >= holiday_day - 5 and gift_boxes > est_rem_hol_gift * 1.12:
                # Approaching holiday deadline with excess assembled boxes -> promote aggressively to avoid 0-recovery leftovers!
                gift_p = b_gift
                g_disc = 15 if gift_boxes > est_rem_hol_gift * 1.35 else 10
                promotions["gift"] = {"discount_pct": int(g_disc), "audience": "all"}
            else:
                if sub_idx < 65:
                    gift_p = int(b_gift * 1.06)
                elif sub_idx > 115:
                    gift_p = int(b_gift * 0.98)
                else:
                    gift_p = b_gift
                if rival_offer == "gift" and rival_disc >= 10 and gift_boxes >= est_today_gift * 1.15:
                    promotions["gift"] = {"discount_pct": int(min(10, rival_disc - 2)), "audience": "all"}
        else:
            # Post-holiday: liquidate any leftover assembled gift boxes quickly!
            if gift_boxes > 5:
                gift_p = int(b_gift * 0.92)
                promotions["gift"] = {"discount_pct": 18 if gift_boxes > 25 else 12, "audience": "all"}
            else:
                gift_p = b_gift

        # Counter-promo against aggressive rival on snack/family if well-supplied
        if rival_offer in ("snack", "family") and rival_disc >= 10 and supply_ratio >= 0.98:
            if rival_offer not in promotions:
                promotions[rival_offer] = {"discount_pct": int(min(9, rival_disc - 2)), "audience": "all"}

        action["prices_fen"] = {
            "snack": int(snack_p),
            "family": int(family_p),
            "gift": int(gift_p),
        }

        if promotions:
            action["promotions"] = promotions

        # Feature selection: only feature gift if we actually have sellable gift boxes on the shelf today!
        if day <= holiday_day and gift_boxes >= max(8, int(est_today_gift * 0.35)):
            # Also avoid featuring gift without express if standard shipping misses holiday_day and boxes are already scarce
            if (day + std_days > holiday_day) and res_freight == 0 and gift_boxes < est_rem_hol_gift:
                action["feature"] = "family" if (self.avg_family * 3.0 >= self.avg_snack) else "snack"
            else:
                action["feature"] = "gift"
        elif day > holiday_day and gift_boxes >= 12:
            action["feature"] = "gift"
        else:
            action["feature"] = "family" if (self.avg_family * 3.0 >= self.avg_snack) else "snack"

        # Delivery selection: enable express when we hold valid reserved_freight and deadline is tight
        if res_freight > 0 and day <= holiday_day and (day + std_days + 1 >= holiday_day):
            action["delivery"] = "express"
        else:
            action["delivery"] = "standard"

        # Day 35 postseason shelf plan for Days 36-42
        if day == 35:
            rem_7d_raw = max(1.0, self._forecast_remaining_raw(obs, 36, 42))
            # Approximate raw left after Day 35 sales
            raw_enter_36 = max(0.0, tot_raw - est_today_rout)
            ps_ratio = raw_enter_36 / rem_7d_raw
            ps_promos = {}
            if ps_ratio > 1.22:
                ps_snack = b_snack
                ps_family = b_family
                ps_disc = 14 if ps_ratio > 1.50 else 9
                ps_promos["snack"] = {"discount_pct": int(ps_disc), "audience": "all"}
                ps_promos["family"] = {"discount_pct": int(ps_disc), "audience": "all"}
            elif ps_ratio < 0.85:
                ps_snack = int(b_snack * 1.08)
                ps_family = int(b_family * 1.08)
            else:
                ps_snack = b_snack
                ps_family = b_family

            est_boxes_36 = max(0, gift_boxes - int(self.avg_gift) + packed_today)
            if est_boxes_36 > 3:
                ps_gift = int(b_gift * 0.90)
                ps_promos["gift"] = {"discount_pct": 20, "audience": "all"}
            else:
                ps_gift = b_gift

            postseason = {
                "prices_fen": {
                    "snack": int(max(min_snack_p, ps_snack)),
                    "family": int(max(min_family_p, ps_family)),
                    "gift": int(ps_gift),
                }
            }
            if ps_promos:
                postseason["promotions"] = ps_promos
            action["postseason"] = postseason

    def decide(self, observation):
        obs = observation if isinstance(observation, dict) else {}
        self._update_state(obs)

        day = self._si(obs.get("day"), 1)
        cash_fen = max(0, self._si(obs.get("cash_fen"), 0))
        market = obs.get("market") or {}
        holiday_day = self._si(market.get("holiday_delivery_day"), 28)

        action = {}
        reserved_cash = 0
        if day == 1:
            reserved_cash = self._handle_day_1_assignment(obs, action, cash_fen)

        self._handle_wholesale(obs, action, day, holiday_day)
        self._handle_box_production(obs, action, day, holiday_day)
        if day >= 2:
            self._handle_procurement(obs, action, day, holiday_day, max(0, cash_fen - reserved_cash))
        self._handle_pricing_and_merchandising(obs, action, day, holiday_day)

        stock = obs.get("stock") or {}
        self.prev_open_boxes = self._si(stock.get("gift_boxes"), 0)
        self.prev_open_raw = max(0, self._si(stock.get("raw_units"), 0) - 5 * self._si(action.get("box_run"), 0))
        return action


_strategy = Strategy()


def decide(observation):
    return _strategy.decide(observation)
