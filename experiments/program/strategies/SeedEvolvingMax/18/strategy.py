"""Adaptive county service-provider strategy (Python standard library only).

The strategy treats each provider/sector row as a small acquisition problem.  It
uses public capacity and demand data for the initial prior, then uses the weekly
receipts to learn acceptance, first-week activation, three-week retention, the
stock of existing merchants, and the order yield of managed merchants.
"""

import math

_RESET_VERSION = 20
_N = 300.0                 # merchants per county/sector in the project
_ORDER_MARGIN = 640.0      # fen per verified order: 740 - 100
_MAX_INT = 9007199254740991


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _sigmoid(x):
    if x < -35.0:
        return 0.0
    if x > 35.0:
        return 1.0
    return 1.0 / (1.0 + math.exp(-x))


def _logit(p):
    p = _clamp(float(p), 0.005, 0.995)
    return math.log(p / (1.0 - p))


def _key(pid, sector):
    return (int(pid), sector)


class _Brain:
    def __init__(self):
        self.version = _RESET_VERSION
        self.round = 0
        self.weeks = {}
        self.cells = {}
        self.points = []
        self.b0 = 0.35
        self.b1 = 4.5
        self.rival_med = 5000.0
        self.global_d = 2.0
        self.county_listed = {}
        self.coach_restore = 0.25
        self.last_receipt_week = 0
        self.f_b = 0.0
        self.r_b = 0.0
        self.f_center = 0.30
        self.r_center = 0.30
        self.acq_records = []
        self.ret_records = []
        self.mode_stats = {}

    # ---------- initialization / prior ----------
    def cell(self, row):
        k = _key(row["partner_id"], row["sector"])
        cs = self.cells.get(k)
        if cs is None:
            hn = float(max(0, int(row.get("historical_cases", 0))))
            retained_h = float(max(0, int(row.get("historical_retained", 0))))
            hr = (retained_h + 12.0 * 0.43) / (hn + 12.0)
            hr = _clamp(hr, 0.03, 0.90)
            pF0 = _clamp(0.43 + 0.62 * hr, 0.43, 0.93)
            p30 = _clamp(hr / pF0, 0.12, 0.88)
            cs = {
                "key": k,
                "county": int(row.get("county_id", 0)),
                "hr": hr,
                "pF0": pF0,
                "p30": p30,
                "pF": pF0,
                "p3": p30,
                "n": 0,
                "existing_n": 0,
                "first_n": 0,
                "first_orders_n": 0,
                "due_n": 0,
                "retained_n": 0,
                "existing_rate": 0.50,
                "y0": pF0 * 2.0 * 0.85,
                "have_y0": False,
                "old_y": None,
                "base_avg": None,
                "acc_bias": 0.0,
                "last": None,
                "coach_days": 0,
                "helped": 0,
                "restored": 0,
                "helped_n": 0,
                "restored_n": 0,
            }
            self.cells[k] = cs
        return cs

    # ---------- receiving last week's receipt ----------
    def ingest(self, obs):
        receipt = obs.get("last_receipt")
        if not receipt:
            return
        w = int(receipt.get("week", 0))
        if w <= 0 or w == self.last_receipt_week:
            return
        self.last_receipt_week = w
        # Outcome learning remains useful even if a harness reloaded the module
        # between calls; only reward/acceptance attribution needs prior metadata.
        prev = self.weeks.get(w)
        prev_actions = prev.get("meta", {}) if prev is not None else {}
        board_now = {_key(b["partner_id"], b["sector"]): b for b in obs.get("board", [])}

        # Global coach restoration rate, shrunk toward a weak prior.
        helped_all = sum(max(0, int(c.get("helped", 0))) for c in receipt.get("cells", []))
        restored_all = sum(max(0, int(c.get("restored", 0))) for c in receipt.get("cells", []))
        if helped_all > 0:
            r_obs = (restored_all + 2.0 * 0.25) / (helped_all + 2.0)
            self.coach_restore = 0.65 * self.coach_restore + 0.35 * r_obs
            self.coach_restore = _clamp(self.coach_restore, 0.03, 0.80)

        for c in receipt.get("cells", []):
            k = _key(c["partner_id"], c["sector"])
            # Make sure the prior exists even if the board row was unusual.
            brow = board_now.get(k)
            if brow is not None:
                cs = self.cell(brow)
            else:
                cs = self.cells.get(k)
            if cs is None:
                continue
            meta = prev_actions.get(k)
            n = max(0, int(c.get("listed", 0)))
            existing = max(0, int(c.get("existing", 0)))
            first = max(0, int(c.get("first", 0)))
            fo = max(0, int(c.get("first_orders", 0)))
            due = max(0, int(c.get("due", 0)))
            retained = max(0, int(c.get("retained", 0)))
            mo = max(0, int(c.get("managed_orders", 0)))
            ma = max(0, int(c.get("managed_active", 0)))

            old_n = cs["n"]
            old_orders = max(0, mo - fo)
            if old_n > 0:
                y_old = old_orders / float(old_n)
                if cs["old_y"] is None:
                    cs["old_y"] = y_old
                else:
                    # Repeated aggregate cohorts are correlated; use a moderate EWMA.
                    a = _clamp(old_n / (old_n + 25.0), 0.25, 0.55)
                    cs["old_y"] = (1.0 - a) * cs["old_y"] + a * y_old
                cs["old_y"] = _clamp(cs["old_y"], 0.0, 20.0)

            cs["n"] = old_n + n
            cs["existing_n"] += existing
            cs["first_n"] += first
            cs["first_orders_n"] += fo
            cs["due_n"] += due
            cs["retained_n"] += retained
            if n > 0:
                # Weak pseudo-counts prevent one small cohort from moving far.
                cs["existing_rate"] = (cs["existing_n"] + 4.0 * 0.50) / (cs["n"] + 4.0)
                cs["pF"] = (cs["first_n"] + 8.0 * cs["pF0"]) / (cs["n"] + 8.0)
                prior_y = max(0.05, cs["pF0"] * self.global_d * 0.85)
                cs["y0"] = (cs["first_orders_n"] + 4.0 * prior_y) / (cs["n"] + 4.0)
                cs["have_y0"] = True
            if due > 0:
                cs["p3"] = (cs["retained_n"] + 5.0 * cs["p30"]) / (cs["due_n"] + 5.0)
            cs["pF"] = _clamp(cs["pF"], 0.015, 0.98)
            cs["p3"] = _clamp(cs["p3"], 0.03, 0.98)

            if meta is not None and n > 0:
                mi = int(meta.get("mode", 0))
                st = self.mode_stats.setdefault(mi, {"n": 0, "existing": 0})
                st["n"] += n
                st["existing"] += existing
                ref0 = max(1.0, float(meta.get("ref", self.rival_med)))
                fx = math.log1p(max(0.0, float(meta.get("F", 0))) / ref0)
                self.acq_records.append((n, first, _logit(cs["pF0"]), fx))
            if due > 0:
                old = self.weeks.get(w - 2, {}).get("meta", {}).get(k)
                if old is not None:
                    ref0 = max(1.0, float(old.get("ref", self.rival_med)))
                    rx = math.log1p(max(0.0, float(old.get("R", 0))) / ref0)
                    self.ret_records.append((due, retained, _logit(cs["p30"]), rx))

            # Non-managed merchants provide a rough organic baseline.  The
            # denominator is all not-yet-managed merchants in this county/sector.
            if brow is not None:
                total_orders = max(0, int(brow.get("recent_orders", 0)))
                total_active = max(0, int(brow.get("recent_active", 0)))
                cs["last_total_orders"] = total_orders
                cs["last_managed_orders"] = mo
                non_orders = max(0, total_orders - mo)
                non_active = max(0, total_active - ma)
                # Store raw values; the combined pass below subtracts both
                # providers' managed orders before setting the shared baseline.
                cs["raw_non_orders"] = non_orders
                cs["non_active"] = non_active
                cs["non_orders"] = non_orders

            cs["last"] = c
            cs["coach_days"] = int(meta.get("coach_days", 0)) if meta else 0
            helped_now = max(0, int(c.get("helped", 0)))
            restored_now = min(helped_now, max(0, int(c.get("restored", 0))))
            cs["helped"] = helped_now
            cs["restored"] = restored_now
            cs["helped_n"] = cs.get("helped_n", 0) + helped_now
            cs["restored_n"] = cs.get("restored_n", 0) + restored_now

            county = cs["county"]
            ck = (county, k[1])
            self.county_listed[ck] = self.county_listed.get(ck, 0) + n

            # Acceptance observation from the action submitted in week w.
            if meta is not None and n >= 0:
                raw_quota = int(meta.get("places", meta.get("cap", 0)))
                if raw_quota <= 0:
                    continue
                quota = max(1, raw_quota)
                cap = max(quota, int(meta.get("declared", meta.get("cap", quota))))
                if meta.get("x", 0.0) > 0.05:
                    y = _clamp(n / float(cap), 0.0, 1.0)
                    # Reaching the quota means desired intake may have been
                    # larger; it is not an exact uncensored acceptance rate.
                    censored = n >= quota
                    self.points.append({
                        "x": float(meta["x"]),
                        "y": y,
                        "w": w,
                        "cap": cap,
                        "quota": quota,
                        "cell": k,
                        "censored": censored,
                    })

        # Re-estimate the organic baseline using the combined managed stock of
        # both providers in each county/sector.  The board duplicates the same
        # county totals on both rows.
        groups = {}
        for k, cs in self.cells.items():
            if cs.get("last_total_orders") is None:
                continue
            ck = (cs["county"], k[1])
            groups.setdefault(ck, []).append(cs)
        for ck, css in groups.items():
            total_orders = max(0, int(css[0].get("last_total_orders", 0)))
            managed_orders = sum(max(0, int(cs.get("last_managed_orders", 0))) for cs in css)
            listed_total = sum(max(0, int(cs["n"])) for cs in css)
            unmanaged_orders = max(0, total_orders - managed_orders)
            remaining = max(1.0, _N - listed_total)
            base_avg = unmanaged_orders / remaining
            for cs in css:
                if cs["base_avg"] is None:
                    cs["base_avg"] = base_avg
                else:
                    cs["base_avg"] = 0.35 * cs["base_avg"] + 0.65 * base_avg
                cs["base_avg"] = _clamp(cs["base_avg"], 0.0, 20.0)

        self.fit_incentives()
        self.fit_acceptance()

    @staticmethod
    def _fit_slope(records, prior_strength=8.0):
        # eta = intercept + b*x; Newton updates for a two-parameter binomial GLM.
        if len(records) < 4:
            return 0.0, 0.30
        a = 0.0
        b = 0.0
        xs = [r[3] for r in records]
        center = sum(xs) / float(len(xs))
        for it in range(18):
            ga = 10.0 * a
            gb = prior_strength * b
            haa = 10.0
            hab = 0.0
            hbb = prior_strength
            for n, y, base, x in records:
                xc = x - center
                eta = _clamp(base + a + b * xc, -12.0, 12.0)
                p = _sigmoid(eta)
                wt = max(0.0, n * p * (1.0 - p))
                ga += n * p - y
                gb += (n * p - y) * xc
                haa += wt
                hab += wt * xc
                hbb += wt * xc * xc
            det = haa * hbb - hab * hab
            if det < 1e-8:
                break
            da = (hbb * ga - hab * gb) / det
            db = (haa * gb - hab * ga) / det
            a = _clamp(a - da, -2.5, 2.5)
            b = _clamp(b - db, -7.0, 7.0)
            if abs(da) + abs(db) < 1e-5:
                break
        return b, center

    def fit_incentives(self):
        if len(self.acq_records) >= 6:
            b, center = self._fit_slope(self.acq_records, 10.0)
            self.f_b = 0.55 * self.f_b + 0.45 * b
            self.f_center = center
        if len(self.ret_records) >= 5:
            b, center = self._fit_slope(self.ret_records, 12.0)
            self.r_b = 0.50 * self.r_b + 0.50 * b
            self.r_center = center
        self.f_b = _clamp(self.f_b, -5.0, 6.0)
        self.r_b = _clamp(self.r_b, -5.0, 6.0)

    def offer_pF(self, cs, F, ref):
        base = _clamp(cs.get("pF", cs["pF0"]), 0.02, 0.96)
        x = math.log1p(max(0.0, float(F)) / max(1.0, float(ref)))
        eta = _logit(base) + self.f_b * (x - self.f_center)
        return _clamp(_sigmoid(eta), 0.015, 0.97)

    def offer_p3(self, cs, R, ref):
        base = _clamp(cs.get("p3", cs["p30"]), 0.03, 0.96)
        x = math.log1p(max(0.0, float(R)) / max(1.0, float(ref)))
        eta = _logit(base) + self.r_b * (x - self.r_center)
        return _clamp(_sigmoid(eta), 0.02, 0.97)

    def fit_acceptance(self):
        """Regularized one-dimensional logistic acceptance curve.

        A small grid is deterministic and avoids numerical optimizer failures.
        Censored capacity-full observations exert only one-sided pressure.
        """
        pts = self.points[-192:]
        if len(pts) < 3:
            return
        best = None
        # b0: logit acceptance at expected compensation equal to the rival.
        for ib0 in range(-8, 9):
            b0 = ib0 * 0.25
            for ib1 in range(4, 21):
                b1 = ib1 * 0.5
                loss = 1.8 * (b0 - 0.35) ** 2 + 0.55 * (b1 - 4.5) ** 2
                for p in pts:
                    z = b0 + b1 * math.log(max(0.08, p["x"]))
                    pred = _sigmoid(z)
                    y = p["y"]
                    wgt = _clamp(p["cap"] / 15.0, 0.5, 3.0)
                    if p["censored"]:
                        # n==quota only proves acceptance was at least this high.
                        if pred < y:
                            loss += wgt * (y - pred) ** 2
                    else:
                        yy = _clamp(y, 0.015, 0.985)
                        loss += wgt * (yy - pred) ** 2
                if best is None or loss < best[0]:
                    best = (loss, b0, b1)
        if best is not None:
            _, b0, b1 = best
            # Slow global updates reduce oscillation from small weekly samples.
            self.b0 = 0.55 * self.b0 + 0.45 * b0
            self.b1 = 0.55 * self.b1 + 0.45 * b1
            self.b0 = _clamp(self.b0, -1.5, 1.5)
            self.b1 = _clamp(self.b1, 1.0, 9.5)

        # Per-provider/sector residual intercept, shrunk according to volume.
        by_cell = {}
        for p in pts:
            by_cell.setdefault(p["cell"], []).append(p)
        for k, ps in by_cell.items():
            cs = self.cells.get(k)
            if cs is None:
                continue
            num = 0.0
            den = 0.0
            for p in ps[-10:]:
                pred = _sigmoid(self.b0 + self.b1 * math.log(max(0.08, p["x"])))
                y = _clamp(p["y"], 0.03, 0.97)
                residual = math.log(y / (1.0 - y)) - math.log(pred / (1.0 - pred))
                w = min(8.0, max(0.5, p["cap"] / 10.0))
                num += w * residual
                den += w
            if den > 0:
                raw = _clamp(num / den, -1.8, 1.8)
                shrink = den / (den + 12.0)
                target = _clamp(shrink * raw, -1.25, 1.25)
                cs["acc_bias"] = 0.55 * cs["acc_bias"] + 0.45 * target

    def acceptance(self, cs, x):
        z = self.b0 + self.b1 * math.log(max(0.08, x)) + cs.get("acc_bias", 0.0)
        return _sigmoid(z)

    # ---------- weekly value model ----------
    def demand_values(self, obs):
        board = obs.get("board", [])
        rivals = [max(0, int(b.get("rival_offer_fen", 0))) for b in board]
        pos = sorted(v for v in rivals if v > 0)
        if pos:
            med = pos[len(pos) // 2]
            self.rival_med = 0.7 * self.rival_med + 0.3 * float(med) if self.round > 1 else float(med)
        total_o = sum(max(0, int(b.get("recent_orders", 0))) for b in board)
        total_a = sum(max(0, int(b.get("recent_active", 0))) for b in board)
        if total_a > 0:
            gd = total_o / float(total_a)
            self.global_d = 0.65 * self.global_d + 0.35 * gd if self.round > 1 else gd
        searches = sorted(max(1, int(b.get("search_index", 100))) for b in board)
        search_med = searches[len(searches) // 2] if searches else 100
        return max(100.0, self.rival_med), _clamp(self.global_d, 0.15, 20.0), max(1.0, search_med)

    def case_value(self, cs, b, d, search_med, rnd, pF_offer=None, pR_offer=None, mode=None):
        orders = max(0, int(b.get("recent_orders", 0)))
        active = max(0, int(b.get("recent_active", 0)))
        # Empirical Bayes shrinkage of orders per active merchant.
        di = (orders + 10.0 * d) / (active + 10.0)
        di = _clamp(di, 0.10, 20.0)

        search = max(1, int(b.get("search_index", search_med)))
        sf = _clamp(0.78 + 0.22 * search / search_med, 0.65, 1.35)

        pF = cs["pF"]
        pR = _clamp(pF * cs["p3"], 0.01, 0.90)
        efrac = _clamp(cs["existing_rate"], 0.0, 1.0)
        if mode is not None:
            st = self.mode_stats.get(int(mode))
            if st and st.get("n", 0) >= 20:
                mode_rate = (st["existing"] + 8.0 * 0.50) / (st["n"] + 8.0)
                w = min(0.40, st["n"] / 250.0)
                efrac = (1.0 - w) * efrac + w * mode_rate

        # Organic orders per average merchant and, more importantly, per
        # already-active existing merchant likely to be selected by a provider.
        if cs.get("base_avg") is None:
            base_avg = orders / _N
        else:
            base_avg = cs["base_avg"]
        base_existing = _clamp(1.85 * base_avg, 0.10 * di, di)
        baseline = efrac * base_existing

        if cs["have_y0"]:
            y0 = max(0.0, cs["y0"])
        else:
            y0 = max(0.05, pF * di * 0.85)
        y0_inc = max(0.015, y0 - baseline)

        if cs["old_y"] is not None:
            yf = max(0.0, cs["old_y"])
        else:
            yf = max(0.03, 0.88 * pR * di + 0.035)
        yf_inc = max(0.010, yf - 0.82 * baseline)

        horizon = max(1, 15 - rnd)  # listing week through operating week 14
        decay = _clamp(0.80 + 0.19 * cs["p3"], 0.82, 0.95)
        if horizon > 1:
            future_sum = (1.0 - decay ** (horizon - 1)) / (1.0 - decay)
        else:
            future_sum = 0.0
        if pF_offer is not None and pF > 0:
            f_ratio = _clamp(pF_offer / pF, 0.55, 1.80) ** 0.35
        else:
            f_ratio = 1.0
        if pR_offer is not None and pR > 0:
            r_ratio = _clamp(pR_offer / pR, 0.55, 1.80) ** 0.50
        else:
            r_ratio = 1.0
        expected_orders = y0_inc * f_ratio + yf_inc * future_sum * r_ratio
        value = _ORDER_MARGIN * expected_orders * sf

        # A modest uncertainty haircut avoids bidding aggressively on a very
        # small first receipt.  It is reduced as cohort evidence accumulates.
        evidence = min(1.0, cs["n"] / 45.0)
        haircut = 0.80 + 0.12 * evidence
        value *= haircut
        return max(0.0, value), di, pF, pR

    # ---------- reward package candidates ----------
    @staticmethod
    def modes():
        # share of expected compensation in listing/first/retain awards;
        # final two numbers are weak prior outcome-effort multipliers.
        return [
            (0.60, 0.15, 0.25, 1.00, 1.03),
            (0.75, 0.10, 0.15, 0.99, 0.99),
            (0.50, 0.20, 0.30, 1.03, 1.06),
            (0.55, 0.30, 0.15, 1.06, 0.99),
            (0.55, 0.10, 0.35, 0.99, 1.10),
            (0.75, 0.25, 0.00, 1.04, 0.90),
            (0.88, 0.12, 0.00, 1.02, 0.90),
            (1.00, 0.00, 0.00, 0.97, 0.91),
        ]

    def make_package(self, ref, x, pF, pR, mode, value, cs=None):
        sL, sF, sR, fmul, rmul = mode
        c = max(0.0, x * ref)
        pFm = _clamp(pF * fmul, 0.015, 0.97)
        pRm = _clamp(pR * rmul, 0.008, 0.90)
        L = int(round(sL * c))
        F = int(round(sF * c / pFm)) if sF > 0 else 0
        R = int(round(sR * c / pRm)) if sR > 0 else 0
        # Low-probability bonuses can otherwise create enormous nominal
        # reservations.  These caps rarely bind for ordinary retention rates.
        F = min(F, int(3.0 * ref + 1500.0))
        R = min(R, int(5.0 * ref + 2500.0))
        L = max(0, L)
        F = max(0, F)
        R = max(0, R)
        if cs is not None:
            p3base = _clamp(pR / max(0.02, pF), 0.03, 0.95)
            for _ in range(3):
                pFm = self.offer_pF(cs, F, ref)
                pRm = _clamp(pFm * self.offer_p3(cs, R, ref), 0.008, 0.90)
                if sF > 0:
                    F = max(0, int(round(sF * c / pFm)))
                if sR > 0:
                    R = max(0, int(round(sR * c / pRm)))
            F = min(F, int(3.0 * ref + 1500.0))
            R = min(R, int(5.0 * ref + 2500.0))
        L = min(_MAX_INT, max(0, int(L)))
        F = min(_MAX_INT, max(0, int(F)))
        R = min(_MAX_INT, max(0, int(R)))
        actual_c = L + pFm * F + pRm * R
        return L, F, R, actual_c, pFm, pRm


    def probe_offers(self, obs, budget, rival_ref, demand, search_med):
        rnd = int(obs.get('round', self.round))
        rows = []
        quotas = {1: 20, 2: 18, 3: 14}
        ratios = [0.85, 1.00, 1.15, 1.30, 1.45, 1.08]
        board = obs.get('board', [])
        for bi, b in enumerate(board):
            cs = self.cell(b)
            cap = max(0, int(b.get('declared_capacity', 0)))
            if cap <= 0:
                continue
            county = int(b.get('county_id', 0))
            remaining = max(0, int(_N - self.county_listed.get((county, b['sector']), 0)))
            cap_eff = min(cap, remaining)
            if cap_eff <= 0:
                continue
            k = _key(b['partner_id'], b['sector'])
            if 'probe_mode' not in cs:
                cs['probe_mode'] = bi % len(self.modes())
            mi = cs['probe_mode']
            if rnd == 2:
                prev = self.weeks.get(1, {}).get('meta', {}).get(k)
                x = _clamp(2.10 - float(prev['x']), 0.78, 1.48) if prev and prev.get('x', 0) > 0 else ratios[(bi + 2) % 6]
            else:
                x = ratios[(bi + (rnd - 1) * 2) % 6]
            rival = max(0, int(b.get('rival_offer_fen', 0)))
            ref = float(rival) if rival > 0 else rival_ref
            # Limit the cost of information if a public quote is an extreme
            # outlier; later rounds are constrained by measured case value.
            ref = min(ref, 15000.0)
            value, di, pF, pR = self.case_value(cs, b, demand, search_med, rnd)
            L, F, R, actual_c, pFm, pRm = self.make_package(ref, x, pF, pR, self.modes()[mi], value, cs)
            if L + F + R <= 0:
                continue
            ax = actual_c / max(ref, 1.0)
            acc = self.acceptance(cs, ax)
            places = min(cap_eff, quotas.get(rnd, 10) + int(b['partner_id']) % 3)
            reserve_per = L + F + R
            score = 1.0 + 0.15 * acc + 0.02 * min(20, cap_eff)
            rows.append({'cs':cs, 'b':b, 'cap':places, 'ref':ref, 'L':L, 'F':F, 'R':R,
                'x':ax, 'actual_c':actual_c, 'acc':acc, 'expected_n':places*acc,
                'profit':score, 'reserve_per':reserve_per, 'score':score,
                'roi_reserve':score/max(1.0,reserve_per), 'mode':mi,
                'pF':pFm, 'pR':pRm, 'value':value, 'probe':True})
        total = sum(r['cap'] * r['reserve_per'] for r in rows)
        if total <= budget:
            return rows
        rows.sort(key=lambda z: z['roi_reserve'], reverse=True)
        chosen = []
        left = float(budget)
        for r in rows:
            per = r['reserve_per']
            if per <= 0 or left < per:
                continue
            places = min(r['cap'], max(2, int(left // max(1.0, per * max(1, len(rows))))))
            places = min(places, int(left // per))
            if places <= 0:
                continue
            r = dict(r)
            r['cap'] = places
            chosen.append(r)
            left -= places * per
        return chosen

    def choose_offers(self, obs, budget, rival_ref, demand, search_med):
        rnd = int(obs.get("round", self.round))
        if rnd <= 2:
            return self.probe_offers(obs, budget, rival_ref, demand, search_med)
        rows = []
        board = obs.get("board", [])
        for b in board:
            cs = self.cell(b)
            cap = max(0, int(b.get("declared_capacity", 0)))
            if cap <= 0:
                continue
            county = int(b.get("county_id", 0))
            sector = b["sector"]
            listed_county = self.county_listed.get((county, sector), 0)
            remaining = max(0, int(_N - listed_county))
            cap_eff = min(cap, remaining)
            if cap_eff <= 0:
                continue

            value, di, pF, pR = self.case_value(cs, b, demand, search_med, rnd)
            rival = max(0, int(b.get("rival_offer_fen", 0)))
            ref = float(rival) if rival > 0 else rival_ref
            best = None
            # Search expected compensation relative to the public rival offer.
            # The upper bound is deliberately value-aware.
            xmax = min(2.30, max(0.55, value / max(ref, 1.0) * 1.15))
            xmax = _clamp(xmax, 0.45, 2.30)
            for mi, mode in enumerate(self.modes()):
                # Listing-only and unusual mixes are retained as candidates,
                # but the balanced package is a weak tie-breaking prior.
                for j in range(0, 39):
                    x = 0.25 + j * 0.05
                    if x > xmax + 1e-9:
                        break
                    L, F, R, actual_c, pFm, pRm = self.make_package(
                        ref, x, pF, pR, mode, value, cs
                    )
                    if L + F + R <= 0:
                        continue
                    if actual_c >= value * 1.02:
                        continue
                    ax = actual_c / max(ref, 1.0)
                    acc = self.acceptance(cs, ax)
                    expected_n = cap_eff * acc
                    if expected_n < 0.05:
                        continue
                    _, _, _, fmul, rmul = mode
                    vmode, _, _, _ = self.case_value(
                        cs, b, demand, search_med, rnd, pFm, pRm, mi
                    )
                    vmode *= 1.0 + 0.015 * (fmul - 1.0) + 0.035 * (rmul - 1.0)
                    profit = expected_n * (vmode - actual_c)
                    if profit <= 0:
                        continue
                    tie = 0.5 if mi == 0 else 0.0
                    score = profit + tie
                    if best is None or score > best["score"]:
                        reserve_per = L + F + R
                        best = {
                            "cs": cs, "b": b, "cap": cap_eff, "ref": ref,
                            "L": L, "F": F, "R": R, "x": ax,
                            "actual_c": actual_c, "acc": acc,
                            "expected_n": expected_n, "profit": profit,
                            "reserve_per": reserve_per, "score": score,
                            "mode": mi, "pF": pFm, "pR": pRm,
                            "value": value,
                        }
            if best is not None:
                best["roi_reserve"] = best["profit"] / max(1.0, best["reserve_per"])
                rows.append(best)

        total_reserve = sum(r["cap"] * r["reserve_per"] for r in rows)
        if total_reserve <= budget:
            chosen = rows
        else:
            # Under cash pressure, prefer expected profit per reserved fen.
            rows.sort(key=lambda z: (z["roi_reserve"], z["profit"]), reverse=True)
            chosen = []
            left = float(budget)
            for r in rows:
                per = r["reserve_per"]
                if per <= 0 or left < per:
                    continue
                full = r["cap"] * per
                if full <= left:
                    places = r["cap"]
                else:
                    places = int(left // per)
                if places <= 0:
                    continue
                r = dict(r)
                r["cap"] = places
                chosen.append(r)
                left -= places * per
                if left <= 0:
                    break
        return chosen

    # ---------- coaching ----------
    def coach_plan(self, obs, budget):
        days_available = max(0, int(obs.get("coach_days", 20)))
        day_cost = max(0, int(obs.get("coach_day_fen", 80000)))
        if days_available <= 0 or day_cost <= 0:
            return [], 0
        rnd = int(obs.get("round", self.round))
        receipt = obs.get("last_receipt")
        last_cells = {}
        if receipt:
            last_cells = {_key(c["partner_id"], c["sector"]): c for c in receipt.get("cells", [])}

        # Week one has no pending stock.  A modest broad training allocation
        # creates early evidence and may improve all subsequent cohorts.
        if rnd == 1 or not last_cells:
            board = obs.get("board", [])
            ranked = []
            for b in board:
                cs = self.cell(b)
                cap = max(0, int(b.get("declared_capacity", 0)))
                score = cap * (1.0 + cs["hr"])
                ranked.append((score, b))
            ranked.sort(key=lambda z: z[0], reverse=True)
            days = min(days_available, 20)
            alloc = {}
            # One day per row first, then extra days to the highest-volume rows.
            for _, b in ranked:
                if days <= 0:
                    break
                k = _key(b["partner_id"], b["sector"])
                alloc[k] = alloc.get(k, 0) + 1
                days -= 1
            i = 0
            while days > 0 and ranked:
                b = ranked[i % len(ranked)][1]
                k = _key(b["partner_id"], b["sector"])
                alloc[k] = alloc.get(k, 0) + 1
                days -= 1
                i += 1
            out = []
            for b in board:
                k = _key(b["partner_id"], b["sector"])
                dd = alloc.get(k, 0)
                if dd > 0:
                    out.append({"partner_id": k[0], "sector": k[1], "coach_days": int(dd)})
            usable = min(sum(x["coach_days"] for x in out), int(max(0, budget) // day_cost))
            if usable < sum(x["coach_days"] for x in out):
                # Remove whole days deterministically if cash is unusually tight.
                left = usable
                newout = []
                for x in out:
                    take = min(x["coach_days"], left)
                    if take:
                        y = dict(x)
                        y["coach_days"] = int(take)
                        newout.append(y)
                        left -= take
                out = newout
            return out, sum(x["coach_days"] for x in out) * day_cost

        candidates = []
        H = max(1, 15 - rnd)
        for b in obs.get("board", []):
            k = _key(b["partner_id"], b["sector"])
            c = last_cells.get(k)
            if c is None:
                continue
            q = max(0, int(c.get("pending", 0)))
            if q <= 0:
                continue
            cs = self.cell(b)
            porders = max(0, int(c.get("pending_orders", 0)))
            pactive = max(0, int(c.get("pending_active", 0)))
            di = max(0.2, float(self.global_d))
            if porders > 0:
                orders_per_pending = porders / float(q)
            else:
                orders_per_pending = di * max(0.08, pactive / float(q))
            potential = max(0.12 * di, 0.55 * float(cs.get("old_y") or 0.0),
                            0.55 * cs.get("pF", 0.5) * di)
            paused_ratio = _clamp(max(0, int(c.get("pending_paused", 0))) / float(q), 0.0, 1.0)
            orders_per_pending = max(orders_per_pending, potential * paused_ratio * 0.70)
            orders_per_pending = _clamp(orders_per_pending, 0.0, 12.0)
            paused = max(0, int(c.get("pending_paused", 0)))
            pending_existing = _clamp(max(0, int(c.get("pending_existing", 0))), 0, q)
            new_share = 1.0 - pending_existing / float(q)
            incremental_factor = 0.65 + 0.35 * new_share
            risk = _clamp(paused / float(q), 0.0, 1.0)
            # Restoration data plus prevention of likely pauses.  Early weeks
            # receive a small team-training bonus as well.
            helped_n = int(cs.get("helped_n", 0))
            if helped_n > 0:
                local_restore = (cs["restored_n"] + 5.0 * self.coach_restore) / (helped_n + 5.0)
            else:
                local_restore = self.coach_restore
            local_restore = _clamp(local_restore, 0.03, 0.80)
            uplift = 0.32 + 0.50 * local_restore + 0.16 * risk
            horizon_value = min(H, 12)
            training_bonus = 22000.0 if rnd <= 4 else 0.0
            max_days = (q + 13) // 14
            for day in range(max_days):
                helped = min(14, q - 14 * day)
                gross = helped * orders_per_pending * _ORDER_MARGIN * horizon_value * uplift * incremental_factor
                net = gross + training_bonus - day_cost
                if net > 0 or rnd <= 10:
                    candidates.append({
                        "k": k, "day_index": day + 1, "net": net,
                        "gross": gross, "training": training_bonus,
                    })
        candidates.sort(key=lambda z: z["net"], reverse=True)
        selected = {}
        used = 0
        cash_days = int(max(0, budget) // max(1, day_cost))
        for z in candidates:
            if used >= days_available or used >= cash_days:
                break
            k = z["k"]
            selected[k] = selected.get(k, 0) + 1
            used += 1
        out = []
        for b in obs.get("board", []):
            k = _key(b["partner_id"], b["sector"])
            dd = selected.get(k, 0)
            if dd:
                out.append({"partner_id": k[0], "sector": k[1], "coach_days": int(dd)})
        return out, used * day_cost

    # ---------- main entry ----------
    def decide(self, obs):
        rnd = int(obs.get("round", 1))
        if rnd == 1 or (self.round and rnd <= self.round):
            self.__init__()
        self.round = rnd
        self.ingest(obs)

        available = max(0, int(obs.get("available_fen", 0)))
        office = max(0, int(obs.get("weekly_cost_fen", 600000)))
        order_cost = max(0, int(obs.get("order_cost_fen", 100)))
        board = obs.get("board", [])
        county_week_orders = {}
        for b in board:
            ck = (int(b.get("county_id", 0)), b["sector"])
            county_week_orders[ck] = max(0, int(b.get("recent_orders", 0)))
        estimated_orders = sum(county_week_orders.values())
        # Keep enough liquidity for this week's unavoidable office/fulfilment
        # charges; the remainder is safe for new reward reservations.
        unavoidable = office + int(estimated_orders * order_cost * 1.08)
        safety = min(0.12 * available, float(unavoidable + 50000))
        spend_cap = max(0.0, available - safety)

        rival_ref, demand, search_med = self.demand_values(obs)

        # First plan coaching, then offers.  Both share the same reservation
        # budget and are combined row-by-row below.
        coach_rows, coach_cost = self.coach_plan(obs, min(spend_cap, available))
        if coach_cost > spend_cap:
            coach_rows, coach_cost = [], 0
        offer_budget = max(0.0, spend_cap - coach_cost)
        offers = self.choose_offers(obs, offer_budget, rival_ref, demand, search_med)

        action_rows = {}
        meta = {}
        pool_priority = {}
        total_reserve = 0
        total_coach_days = 0
        day_cost = max(0, int(obs.get("coach_day_fen", 80000)))

        def ensure(pid, sector):
            k = (int(pid), sector)
            if k not in action_rows:
                action_rows[k] = {
                    "partner_id": int(pid), "sector": sector,
                    "places": 0, "listing_fen": 0, "first_fen": 0,
                    "retain_fen": 0, "coach_days": 0,
                }
            return action_rows[k]

        for c in coach_rows:
            row = ensure(c["partner_id"], c["sector"])
            row["coach_days"] = int(c["coach_days"])
            total_coach_days += row["coach_days"]
            total_reserve += row["coach_days"] * day_cost

        for o in offers:
            row = ensure(o["b"]["partner_id"], o["b"]["sector"])
            row["places"] = int(o["cap"])
            row["listing_fen"] = int(o["L"])
            row["first_fen"] = int(o["F"])
            row["retain_fen"] = int(o["R"])
            per = row["places"] * (row["listing_fen"] + row["first_fen"] + row["retain_fen"])
            total_reserve += per
            k = (row["partner_id"], row["sector"])
            pool_priority[k] = o["profit"] / max(1, o["cap"])
            meta[k] = {
                "places": row["places"], "cap": o["cap"],
                "declared": int(o["b"].get("declared_capacity", o["cap"])),
                "x": o["x"],
                "coach_days": row["coach_days"], "mode": o["mode"],
                "pF": o["pF"], "pR": o["pR"], "value": o["value"],
                "L": o["L"], "F": o["F"], "R": o["R"], "ref": o["ref"],
            }

        # The 300 merchants in a county/sector are shared by its two providers.
        # Reduce current quotas jointly if accumulated placements approach it.
        pool_remaining = {}
        for b in board:
            ck = (int(b.get("county_id", 0)), b["sector"])
            pool_remaining[ck] = max(0, int(_N - self.county_listed.get(ck, 0)))
        for row in sorted(action_rows.values(), key=lambda z: -pool_priority.get((z["partner_id"], z["sector"]), 0.0)):
            if row["places"] <= 0:
                continue
            b = next((z for z in board if z["partner_id"] == row["partner_id"] and z["sector"] == row["sector"]), None)
            if b is None:
                continue
            ck = (int(b.get("county_id", 0)), row["sector"])
            left = pool_remaining.get(ck, 0)
            take = min(row["places"], left)
            if take != row["places"]:
                per = row["listing_fen"] + row["first_fen"] + row["retain_fen"]
                total_reserve -= (row["places"] - take) * per
                row["places"] = take
                k = (row["partner_id"], row["sector"])
                if k in meta:
                    meta[k]["places"] = take
                    meta[k]["cap"] = take
            pool_remaining[ck] = left - take

        # Hard final budget enforcement.  This is deliberately simple and
        # guarantees the exact contract inequality even under odd observations.
        rows_list = list(action_rows.values())
        for row in rows_list:
            if total_reserve <= available:
                break
            per_place = row["listing_fen"] + row["first_fen"] + row["retain_fen"]
            old_places = row["places"]
            if old_places > 0 and per_place > 0:
                excess = total_reserve - available
                reduce_n = min(old_places, int(math.ceil(excess / float(per_place))))
                row["places"] = max(0, old_places - reduce_n)
                total_reserve -= (old_places - row["places"]) * per_place
                k = (row["partner_id"], row["sector"])
                if k in meta:
                    meta[k]["places"] = row["places"]
                    meta[k]["cap"] = row["places"]
        # Coaching should already fit; remove days only as a last resort.
        for row in rows_list:
            if total_reserve <= available:
                break
            dd = row["coach_days"]
            if dd > 0 and day_cost > 0:
                reduce_d = min(dd, int(math.ceil((total_reserve - available) / float(day_cost))))
                row["coach_days"] = dd - reduce_d
                total_reserve -= reduce_d * day_cost
                k = (row["partner_id"], row["sector"])
                if k in meta:
                    meta[k]["coach_days"] = row["coach_days"]

        # Drop wholly empty rows.  All emitted numeric values are JSON ints.
        out = []
        for row in rows_list:
            if row["places"] > 0 or row["coach_days"] > 0:
                if row["places"] <= 0:
                    row["places"] = 0
                for field in ("places", "listing_fen", "first_fen", "retain_fen", "coach_days"):
                    row[field] = min(_MAX_INT, max(0, int(row[field])))
                out.append(row)
        if total_coach_days > int(obs.get("coach_days", 20)):
            # Defensive; coach_plan already enforces this.
            raise RuntimeError("coach day accounting error")
        if total_reserve > available:
            return {}

        action = {"offers": out} if out else {}
        self.weeks[rnd] = {"obs": obs, "meta": meta, "action": action}
        # Bound memory if a harness calls beyond round 12 in tests.
        if len(self.weeks) > 18:
            for old in sorted(self.weeks)[:-18]:
                self.weeks.pop(old, None)
        return action


_BRAIN = None


def reset():
    global _BRAIN
    _BRAIN = _Brain()


def decide(observation):
    global _BRAIN
    if _BRAIN is None or _BRAIN.version != _RESET_VERSION:
        _BRAIN = _Brain()
    return _BRAIN.decide(observation)
