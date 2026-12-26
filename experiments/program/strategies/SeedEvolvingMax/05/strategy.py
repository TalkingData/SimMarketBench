# Adaptive store strategy. Standard library only.
import math

_NAMES = ("snack", "family", "gift")
_RAW = {"snack": 1, "family": 3, "gift": 5}
_SHELL_ARRIVALS = {12: 510, 21: 590}
_K = {
    "snack": (0.25, 0.12, -1.55),
    "family": (0.15, 0.20, -1.55),
    "gift": (0.20, 0.35, -1.55),
}


def _i(x, default=0):
    try:
        if x is None:
            return int(default)
        return int(x)
    except Exception:
        return int(default)


def _f(x, default=0.0):
    try:
        if x is None:
            return float(default)
        return float(x)
    except Exception:
        return float(default)


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _day(obs):
    return _i(obs.get("day"), _i(obs.get("round"), 1))


def _std_prices(obs):
    m = obs.get("market") if isinstance(obs.get("market"), dict) else {}
    lp = m.get("list_price_fen") if isinstance(m.get("list_price_fen"), dict) else {}
    std = lp.get("standard") if isinstance(lp.get("standard"), dict) else {}
    fallback = {"snack": 2590, "family": 5990, "gift": 10900}
    out = {}
    for n in _NAMES:
        out[n] = max(1, _i(std.get(n), fallback[n]))
    return out


def _traffic(obs, name):
    m = obs.get("market") if isinstance(obs.get("market"), dict) else {}
    hp = m.get("household_panel") if isinstance(m.get("household_panel"), dict) else {}
    if name == "gift":
        a = _f(m.get("gift_interest_index"), 0)
        b = _f(m.get("gift_pipeline_index"), 0)
        if a <= 0 and b <= 0:
            a = _f(hp.get("gift_recent"), 0) * 5.0
            b = _f(hp.get("gift_tentative"), 0) * 5.0
        v = a + 0.30 * b
    else:
        v = _f(m.get("routine_pipeline_index"), 0)
        if v <= 0:
            v = _f(hp.get("routine_tentative"), 0) * 5.0
    cc = m.get("category_cycle")
    if not isinstance(cc, dict):
        cc = obs.get("category_cycle") if isinstance(obs.get("category_cycle"), dict) else {}
    if cc:
        cyc = _f(cc.get("index"), 100)
        if cyc > 0:
            v *= _clamp(0.75 + 0.0025 * (cyc - 100.0), 0.70, 1.30)
    return max(1.0, v)


def _solve3(a, b):
    # Gaussian elimination with partial pivoting; tiny fixed dimension.
    for k in range(3):
        p = max(range(k, 3), key=lambda r: abs(a[r][k]))
        if abs(a[p][k]) < 1e-9:
            continue
        if p != k:
            a[k], a[p] = a[p], a[k]
            b[k], b[p] = b[p], b[k]
        piv = a[k][k]
        for j in range(k, 3):
            a[k][j] /= piv
        b[k] /= piv
        for r in range(3):
            if r == k:
                continue
            z = a[r][k]
            if abs(z) < 1e-12:
                continue
            for j in range(k, 3):
                a[r][j] -= z * a[k][j]
            b[r] -= z * b[k]
    return [b[0], b[1], b[2]]


class Strategy:
    def __init__(self):
        self.ctx = {}
        self.records = {n: [] for n in _NAMES}
        self.k_ewma = {n: None for n in _NAMES}
        self.last_action = {}
        self.bid_mult = {"raw": 1.10, "shell": 1.10, "freight": 1.08}
        self.seen_days = set()
        self.last_recent_day = -1
        self.origin = {}
        self.abs_ewma = {n: None for n in _NAMES}

    def reset(self):
        self.__init__()

    def update_receipt(self, obs):
        recent = obs.get("recent")
        if not isinstance(recent, dict) or not recent:
            return
        rd = _i(recent.get("day"), 0)
        if rd <= 0 or rd == self.last_recent_day:
            return
        self.last_recent_day = rd
        ctx = self.ctx.get(rd, {})
        orders = recent.get("orders") if isinstance(recent.get("orders"), dict) else {}
        traffic = ctx.get("traffic", {})
        prices = ctx.get("effective", {})
        feature = ctx.get("feature", "snack")
        stock0 = ctx.get("stock", {})
        for n in _NAMES:
            q = max(0, _i(orders.get(n), 0))
            if not ctx:
                continue
            tr = max(1.0, _f(traffic.get(n), _traffic(obs, n)))
            # Censor obvious stock-out observations for demand estimation.
            censored = False
            if n == "gift":
                avail = _i(stock0.get("gift_boxes"), 0)
                if avail <= q and avail <= max(2, q):
                    censored = True
            else:
                raw0 = max(0, _i(stock0.get("raw_units"), 0))
                routine_q = q + (3 * max(0, _i(orders.get("family"), 0)) if n == "snack" else 0)
                if raw0 <= routine_q and q > 0:
                    censored = True
            # A sell-out is a lower bound on demand, not a missing observation.
            q_learn = float(q)
            if censored and q > 0:
                q_learn = q * 1.35 + 2.0
            if q > 0 or not censored:
                x = math.log(max(0.05, _f(prices.get(n), 0)) /
                             max(1.0, _f(ctx.get("std", {}).get(n), 1)))
                y = math.log((q_learn + 0.7) / tr)
                self.records[n].append((rd, x, 1.0 if feature == n else 0.0, y))
                if len(self.records[n]) > 120:
                    self.records[n] = self.records[n][-120:]
                k = q_learn / tr
                old = self.k_ewma[n]
                self.k_ewma[n] = k if old is None else 0.58 * old + 0.42 * k
                old_abs = self.abs_ewma[n]
                self.abs_ewma[n] = q_learn if old_abs is None else 0.50 * old_abs + 0.50 * q_learn
        # Auction learning. Full allocation suggests room to shade; losing suggests urgency.
        au = recent.get("auction")
        if isinstance(au, dict):
            prev_res = self.last_action.get("reserve", {})
            for r in ("raw", "shell", "freight"):
                if r not in prev_res or r not in au:
                    continue
                info = au.get(r)
                if not isinstance(info, dict):
                    continue
                won = max(0, _i(info.get("won"), 0))
                req = max(1, _i(prev_res.get(r, {}).get("units"), 1))
                if won == 0:
                    self.bid_mult[r] = min(1.85, self.bid_mult[r] * 1.10)
                elif won < req:
                    self.bid_mult[r] = min(1.85, self.bid_mult[r] * 1.045)
                else:
                    self.bid_mult[r] = max(1.0, self.bid_mult[r] * 0.965)

    def demand_model(self, obs, n):
        t = _day(obs)
        # coefficients: intercept, log price ratio, own feature
        prior_e = _K[n][2]
        A = [[0.0] * 3 for _ in range(3)]
        b = [0.0] * 3
        # Weak intercept prior; stronger elasticity and feature priors.
        lam = [0.08, 3.2, 2.2]
        prior = [math.log(max(0.01, _K[n][0])), prior_e, 0.30]
        for j in range(3):
            A[j][j] = lam[j]
            b[j] = lam[j] * prior[j]
        for rd, x, f, y in self.records.get(n, []):
            age = max(0, t - rd)
            w = 0.91 ** age
            z = (1.0, x, f)
            for j in range(3):
                for k in range(3):
                    A[j][k] += w * z[j] * z[k]
                b[j] += w * z[j] * y
        try:
            co = _solve3(A, b)
        except Exception:
            co = prior[:]
        co[1] = _clamp(co[1], -3.8, -0.35)
        co[2] = _clamp(co[2], 0.0, 0.85)
        return co

    def predicted_q(self, obs, n, price, std, feature=0, model=None):
        tr = _traffic(obs, n)
        co = model or self.demand_model(obs, n)
        x = math.log(max(1.0, float(price)) / max(1.0, float(std)))
        try:
            logq = co[0] + co[1] * x + co[2] * feature + math.log(tr)
            q = math.exp(_clamp(logq, -8.0, 12.0))
        except Exception:
            q = tr * _K[n][0]
        # Blend with observed traffic-normalized rate when available.
        k = self.k_ewma.get(n)
        if k is not None:
            xlast, flast = 0.0, 0.0
            if self.records.get(n):
                _, xlast, flast, _ = self.records[n][-1]
            dx = x - xlast
            df = feature - flast
            q2 = tr * k * math.exp(co[1] * dx + co[2] * df)
            q = 0.48 * q + 0.52 * q2
        if n == "gift" and _day(obs) >= 29 and self.abs_ewma.get(n) is not None:
            # After the holiday the intention index may be unavailable. Use
            # recent absolute orders, adjusted for any price/feature change.
            xlast, flast = 0.0, 0.0
            if self.records.get(n):
                _, xlast, flast, _ = self.records[n][-1]
            q_abs = self.abs_ewma[n] * math.exp(co[1] * (x - xlast) + co[2] * (feature - flast))
            if _day(obs) == 29:
                q = max(q, 0.32 * q_abs)
            else:
                q = 0.35 * q + 0.65 * q_abs
        return _clamp(q, 0.0, 5000.0)

    def initial_q(self, obs, n):
        tr = _traffic(obs, n)
        a, b, _ = _K[n]
        if n == "snack":
            return _clamp(tr * 0.18, 8, 300)
        if n == "family":
            return _clamp(tr * 0.11, 5, 220)
        return _clamp(tr * 0.16, 6, 350)

    def gift_future_factor(self, k, t):
        # After the deadline, qg already represents the weaker post-holiday
        # regime; do not apply the holiday collapse a second time.
        if t > 28:
            if k <= 35:
                return 0.97
            return 0.88
        if k <= 28:
            return 1.0
        if k <= 35:
            return _clamp(0.24 - 0.018 * (k - 28), 0.08, 0.24)
        return 0.10

    def build_projection(self, obs, qs, qf, qg, box_run, std, discounts, raw_value):
        t = _day(obs)
        horizon = 42
        stock = obs.get("stock") if isinstance(obs.get("stock"), dict) else {}
        contract = obs.get("contract") if isinstance(obs.get("contract"), dict) else {}
        inbound = obs.get("inbound") if isinstance(obs.get("inbound"), dict) else {}
        deliveries = contract.get("remaining_deliveries") if isinstance(contract.get("remaining_deliveries"), dict) else {}
        raw = max(0, _i(stock.get("raw_units"), 0))
        shells = max(0, _i(stock.get("shells"), 0))
        gifts = max(0, _i(stock.get("gift_boxes"), 0))
        rows = []
        for k in range(t, horizon + 1):
            if k > t:
                raw += max(0, _i(deliveries.get(str(k)), 0))
                ib = inbound.get(str(k)) if isinstance(inbound.get(str(k)), dict) else {}
                raw += max(0, _i(ib.get("raw"), 0))
                shells += max(0, _i(ib.get("shell"), 0))
                if k in _SHELL_ARRIVALS and t < k:
                    shells += _SHELL_ARRIVALS[k]
            gday = qg * self.gift_future_factor(k, t)
            if k > t and k <= 28:
                gday *= 1.04
            sold_g = min(max(0, gifts), max(0, gday))
            gifts -= sold_g
            p = 0
            if k < horizon:
                if k == t:
                    p = max(0, int(box_run))
                elif k <= 35:
                    # Forecast assembly needed for following sales. On day 35,
                    # one final batch must cover the fixed seven-day shelf.
                    if k == 35:
                        next_g = 0.0
                        for kk in range(36, 43):
                            next_g += qg * self.gift_future_factor(kk, t)
                        target = next_g * 1.08 + 1.5
                    else:
                        next_g = qg * self.gift_future_factor(k + 1, t)
                        target = next_g * 1.12 + 1.0
                    p = max(0, int(math.ceil(target - gifts)))
                    p = min(p, 1200)
            routine_raw = qs + 3.0 * qf
            raw -= routine_raw + 5.0 * p
            shells -= p
            # Boxing completes after today's orders and is available next day.
            gifts += p
            left = max(0, horizon - k)
            safety = routine_raw * (0.18 + 0.10 * min(2.5, left)) + 0.25 * 5.0 * p + min(15.0, 4.0 * left)
            rows.append({
                "day": k, "raw": raw, "shells": shells, "gifts": gifts,
                "p": p, "routine_raw": routine_raw, "safety": safety,
                "gday": gday,
            })
        return rows

    def run(self, obs):
        t = _day(obs)
        if t == 1 and self.seen_days:
            self.reset()
        self.seen_days.add(t)
        self.update_receipt(obs)
        m = obs.get("market") if isinstance(obs.get("market"), dict) else {}
        stock = obs.get("stock") if isinstance(obs.get("stock"), dict) else {}
        contract = obs.get("contract") if isinstance(obs.get("contract"), dict) else {}
        std = _std_prices(obs)
        cash = max(0, _i(obs.get("cash_fen"), 0))
        recovery = max(0, _i(contract.get("recovery_fen"), 0))
        raw_value = max(recovery, 1)
        models = {n: self.demand_model(obs, n) for n in _NAMES}

        # First-pass demand estimates; prices are optimized just below.
        q0 = {}
        for n in _NAMES:
            if self.k_ewma[n] is None and not self.records[n]:
                q0[n] = self.initial_q(obs, n)
            else:
                p0 = std[n]
                q0[n] = self.predicted_q(obs, n, p0, std[n], 0, models[n])

        # Replacement/opportunity value of one raw unit when stock is tight.
        # It is refined from current price netbacks below.
        list_prices = std
        net_before_raw = {}
        raw_values = []
        for n in _NAMES:
            p = list_prices[n]
            net = p - p // 20 - 460
            if n == "gift":
                net -= 780
            per = max(0.0, net / max(1, _RAW[n]))
            net_before_raw[n] = net
            raw_values.append(per)
        avg_raw_value = sum(raw_values) / 3.0
        # For retained long-contract fruit, unused units have recovery value.
        # Near-term scarcity raises the shadow value toward replacement cost.
        raw_opportunity = float(recovery)
        try:
            _stock0 = obs.get("stock") if isinstance(obs.get("stock"), dict) else {}
            _contract0 = contract
            _inbound0 = obs.get("inbound") if isinstance(obs.get("inbound"), dict) else {}
            _avail = max(0, _i(_stock0.get("raw_units"), 0))
            _del = _contract0.get("remaining_deliveries") if isinstance(_contract0.get("remaining_deliveries"), dict) else {}
            for _ds, _u in _del.items():
                if _i(_ds, 99) <= 42:
                    _avail += max(0, _i(_u, 0))
            for _ds, _res in _inbound0.items():
                if _i(_ds, 99) <= 42 and isinstance(_res, dict):
                    _avail += max(0, _i(_res.get("raw"), 0))
            _base_use = 0.0
            for _k in range(t, 43):
                _gf = 1.0 if _k <= 28 else (0.16 if _k <= 35 else 0.06)
                _base_use += q0["snack"] + 3.0 * q0["family"] + 5.0 * q0["gift"] * _gf
            if _base_use > _avail * 0.92:
                _scarcity = _clamp((_base_use / max(1.0, _avail) - 0.85) / 0.45, 0.0, 1.0)
                raw_opportunity = max(raw_opportunity, _scarcity * min(2200, avg_raw_value * 0.85))
        except Exception:
            pass

        if t == 1 and isinstance(contract.get("assignment_offer"), dict):
            _c0 = max(0, _i(contract.get("unit_fen"), 0))
            _b0 = max(1, _i(contract["assignment_offer"].get("min_bid_fen"), 1))
            raw_opportunity = max(raw_opportunity, max(0, _c0 - _b0))

        research = obs.get("research") if isinstance(obs.get("research"), dict) else {}
        deal_waiters = _i(research.get("deal_waiters"), 0)
        gift_within = _i(research.get("gift_within_week"), 0)
        rival_offer = m.get("rival_offer", "none")
        rival_disc = _i(m.get("rival_discount_pct"), 0)
        substitute = _i(m.get("substitute_index"), 90)

        deadline_now = _i(m.get("holiday_delivery_day"), 28)
        std_days_now = max(1, _i(m.get("standard_days"), 4))
        reserved_now = max(0, _i(obs.get("reserved_freight"), 0))
        gift_late_risk = (t <= deadline_now and t + std_days_now > deadline_now and
                          reserved_now < max(1.0, q0["gift"] * 0.80))

        # Choose discounts by one-period expected contribution.
        discounts = {}
        premiums = {}
        margins = {}
        for n in _NAMES:
            qbase = max(1.0, q0[n])
            if n == "gift":
                avail = max(0, _i(stock.get("gift_boxes"), 0))
                cover = avail / qbase
                remain_days = max(1, 28 - t + 1)
                excess = (t >= 24 and cover > remain_days * 1.15) or (t > 28 and cover > 7.0)
                sunk = excess
                mc = 460.0
                if not sunk:
                    mc += 5.0 * raw_opportunity + 780.0
                maxd = 18
                if excess:
                    maxd = 30 if t <= 28 else 55
                elif cover > 10 and t >= 20:
                    maxd = 24
            else:
                mc = 460.0 + _RAW[n] * raw_opportunity
                maxd = 22
            best = None
            for d in range(0, maxd + 1):
                p = std[n] * (100 - d) // 100
                if p <= 0:
                    continue
                comm = p // 20
                # Finished gifts already have raw and box costs sunk when clearing.
                extra = 0.0
                if n == "gift" and not (mc == 460.0):
                    extra = 0.0
                margin = p - comm - mc - extra
                if margin < 80:
                    continue
                q = self.predicted_q(obs, n, p, std[n], 0, models[n])
                # Favor sell-through where inventory cover is excessive, without
                # treating unsold raw as worthless (it has recovery value).
                score = q * margin
                if n == "gift" and mc == 460.0:
                    score *= 1.0 + min(0.55, max(0.0, cover - 4.0) * 0.035)
                if best is None or score > best[0]:
                    best = (score, d, p, margin, q)
            if best is None:
                d = 0
                p = std[n]
                margin = p - p // 20 - mc
            else:
                _, d, p, margin, _ = best
            # Small survey/cycle/rival adjustments.
            if deal_waiters >= 55:
                d += 2
            cyc = obs.get("category_cycle")
            if not isinstance(cyc, dict):
                cyc = m.get("category_cycle") if isinstance(m.get("category_cycle"), dict) else {}
            ci = _i(cyc.get("index"), 100) if cyc else 100
            if ci and ci < 82:
                d += 2
            elif ci and ci > 118:
                d = max(0, d - 2)
            if rival_offer == n and rival_disc > d and substitute >= 75:
                d = max(d, min(20, rival_disc))
            if n == "gift" and gift_within >= 90 and t < 25:
                d = max(0, d - 1)
            if n == "gift":
                avail = max(0, _i(stock.get("gift_boxes"), 0))
                if avail <= max(2, int(qbase * 1.2)):
                    d = max(0, d - 4)
                elif t > 28 and avail > qbase * 8:
                    d = max(d, 35)
            else:
                raw_avail = max(0, _i(stock.get("raw_units"), 0))
                routine_need = q0["snack"] + 3 * q0["family"]
                if raw_avail < max(1, routine_need) * 2.0:
                    d = max(0, d - 4)
            if n == "gift" and gift_late_risk:
                d = 0
            discounts[n] = int(_clamp(d, 0, 45))
            premiums[n] = 0
            if n == "gift" and gift_late_risk:
                premiums[n] = 5000 if reserved_now <= 0 else 120
            if discounts[n] == 0 and not gift_late_risk:
                if n == "gift":
                    avail_now = max(0, _i(stock.get("gift_boxes"), 0))
                    if t <= deadline_now and avail_now < qbase * 0.95:
                        premiums[n] = 10 if avail_now > qbase * 0.35 else 18
                else:
                    raw_now = max(0, _i(stock.get("raw_units"), 0))
                    routine_now = max(1.0, q0["snack"] + 3.0 * q0["family"])
                    if raw_now < routine_now * 2.2 and raw_opportunity > recovery + 80:
                        premiums[n] = 5 if raw_now > routine_now else 10
            p_eff = std[n] * (100 - discounts[n]) // 100
            if n == "gift":
                avail = max(0, _i(stock.get("gift_boxes"), 0))
                cover = avail / max(1.0, q0[n])
                remain_days2 = max(1, 28 - t + 1)
                excess2 = ((avail / max(1.0, q0[n])) > remain_days2 * 1.15 and t >= 24) or (t > 28 and avail > q0[n] * 7.0)
                if excess2:
                    mc2 = 460.0
                else:
                    mc2 = 460.0 + 5.0 * raw_opportunity + 780.0
            else:
                mc2 = 460.0 + _RAW[n] * raw_opportunity
            margins[n] = p_eff - p_eff // 20 - mc2

        effective = {n: (std[n] * (100 + premiums.get(n, 0)) // 100
                     if premiums.get(n, 0) > 0 else
                     std[n] * (100 - discounts[n]) // 100) for n in _NAMES}
        for n in _NAMES:
            if premiums.get(n, 0) > 0:
                margins[n] += effective[n] - std[n] * (100 - discounts[n]) // 100
        q = {}
        for n in _NAMES:
            q[n] = self.predicted_q(obs, n, effective[n], std[n], 0, models[n])
            if self.k_ewma[n] is None and not self.records[n]:
                q[n] = 0.65 * q[n] + 0.35 * q0[n]

        # Feature selection: compare expected contribution, with a raw-productivity
        # tilt when the raw pipeline is tight.
        raw_avail0 = max(0, _i(stock.get("raw_units"), 0))
        routine0 = max(1.0, q["snack"] + 3 * q["family"])
        raw_tight = raw_avail0 < routine0 * 5.0
        feature_scores = {}
        for n in _NAMES:
            if n == "gift" and _i(stock.get("gift_boxes"), 0) <= 0:
                feature_scores[n] = -1.0
                continue
            qf = self.predicted_q(obs, n, effective[n], std[n], 1, models[n])
            score = max(0.0, margins[n]) * qf
            if raw_tight:
                score /= (float(_RAW[n]) ** 0.55)
            if n == "gift" and t > 30 and _i(stock.get("gift_boxes"), 0) < 5:
                score *= 0.35
            feature_scores[n] = score
        if gift_late_risk:
            feature_scores["gift"] = -1.0
        feature = max(_NAMES, key=lambda n: feature_scores[n])
        if feature_scores[feature] <= 0:
            feature = "family" if q["family"] >= q["snack"] else "snack"

        # Assembly target. Production is capped by raw left for routine orders and
        # by expected sell-through over the remaining horizon.
        capacity = max(0, _i(m.get("assembly_capacity"), 100000))
        gift_stock = max(0, _i(stock.get("gift_boxes"), 0))
        qg = max(1.0, q["gift"])
        cover_target = 2.2
        gi = _f(m.get("gift_interest_index"), 0)
        gp = _f(m.get("gift_pipeline_index"), 0)
        if gp > gi * 1.12 and gp > 20:
            cover_target += 1.1
        if 23 <= t <= 28:
            cover_target = min(cover_target, 2.0)
        if t > 28:
            cover_target = 1.35
        tomorrow_g = qg * (1.0 + (0.30 if feature == "gift" else 0.0))
        desired = int(math.ceil(tomorrow_g * cover_target + 1.5 - gift_stock))
        future_g = 0.0
        for k in range(t + 1, 43):
            future_g += qg * self.gift_future_factor(k, t)
        sellthrough_cap = max(0, int(math.floor(future_g * 1.10 - gift_stock)))
        desired = min(desired, sellthrough_cap)
        if t >= 35:
            desired = min(desired, max(0, int(future_g - gift_stock)))
        raw_for_routine = routine0 * 1.35 + 40
        raw_available_for_box = max(0, int(raw_avail0 - raw_for_routine))
        desired = min(desired, raw_available_for_box // 5,
                      max(0, _i(stock.get("shells"), 0)), capacity)
        box_run = max(0, desired)

        rows = self.build_projection(obs, q["snack"], q["family"], qg,
                                box_run, std, discounts, raw_opportunity)
        by_day = {r["day"]: r for r in rows}

        action = {}
        promotions = {}
        for n in _NAMES:
            if discounts[n] > 0:
                promotions[n] = {"discount_pct": int(discounts[n]), "audience": "all"}
        if promotions:
            action["promotions"] = promotions
        premium_prices = {n: int(effective[n]) for n in _NAMES if premiums.get(n, 0) > 0 and discounts[n] == 0}
        if premium_prices:
            action["prices_fen"] = premium_prices
        action["feature"] = feature

        # Express freight already delivered is consumed on its valid day.
        reserved_freight = max(0, _i(obs.get("reserved_freight"), 0))
        std_days = max(1, _i(m.get("standard_days"), 4))
        deadline = _i(m.get("holiday_delivery_day"), 28)
        use_express = False
        if reserved_freight > 0 and t <= deadline and qg >= 1.5 and gift_stock > 0:
            if t + std_days > deadline - 1:
                use_express = True
        action["delivery"] = "express" if use_express else "standard"
        if box_run > 0:
            action["box_run"] = int(box_run)
        if t == 1 and not research:
            action["survey"] = True
        elif t in (8, 15, 22) and not obs.get("survey_busy"):
            action["survey"] = True

        # First-day assignment: remove only late-lot units that remain surplus
        # under a deliberately high demand scenario. Simulate latest lots first.
        assignment_reserve = 0
        if t == 1 and isinstance(contract.get("assignment_offer"), dict):
            offer = contract["assignment_offer"]
            c = max(0, _i(contract.get("unit_fen"), 0))
            fixed = max(0, _i(offer.get("fixed_fee_fen"), 0))
            min_bid = max(1, _i(offer.get("min_bid_fen"), 1))
            band = _clamp(_i(offer.get("processor_interest_band"), 0), 0, 3)
            eligible = offer.get("eligible_lots") if isinstance(offer.get("eligible_lots"), dict) else {}
            # Higher initial scenario for irreversible contract reduction.
            hr = max(1.20, 1.45 if _i(m.get("substitute_index"), 90) > 120 else 1.25)
            hq = {
                "snack": max(q["snack"], self.initial_q(obs, "snack")) * hr,
                "family": max(q["family"], self.initial_q(obs, "family")) * hr,
                "gift": max(qg, self.initial_q(obs, "gift")) * hr,
            }
            hrows = self.build_projection(obs, hq["snack"], hq["family"], hq["gift"],
                                     box_run, std, discounts, raw_opportunity)
            hb = {r["day"]: r["raw"] for r in hrows}
            hs = {r["day"]: r["safety"] for r in hrows}
            assigned_plan = {}
            total_req = 0
            # Cap the irreversible experiment to about one fifth of the contract.
            total_cap = int(_clamp(_i(contract.get("original_units"), 34200) * 0.38,
                                   5000, 14000))
            late = m.get("late_panel") if isinstance(m.get("late_panel"), dict) else {}
            interviewed = max(1, _i(late.get("interviewed"), 0))
            tentative = _i(late.get("tentative_orders"), 0)
            late_ratio = tentative / float(interviewed)
            if late_ratio > 0.25:
                late_factor = 1.0 - _clamp((late_ratio - 0.25) * 1.55, 0.0, 0.55)
                total_cap = int(total_cap * late_factor)
            origin = m.get("origin_panel") if isinstance(m.get("origin_panel"), dict) else {}
            vals = [_i(v, 100) for v in origin.values() if _i(v, 0) > 0]
            origin_avg = sum(vals) / len(vals) if vals else 100
            if origin_avg < 80:
                origin_factor_assign = _clamp(0.65 + 0.004375 * max(0.0, origin_avg), 0.65, 1.0)
                total_cap = int(total_cap * origin_factor_assign)
            elif origin_avg > 115:
                total_cap = int(total_cap * _clamp(1.0 + (origin_avg - 115) / 180.0, 1.0, 1.25))
            for d in (29, 22, 15, 8, 1):
                if total_req >= total_cap:
                    break
                elig = max(0, _i(eligible.get(str(d)), 0))
                if elig <= 0:
                    continue

                cap = min(elig, total_cap - total_req)
                future = [(k, hb[k] - hs[k]) for k in hb if k >= d]
                if not future:
                    continue
                slack = min(v for _, v in future)
                if d == 1:
                    # Preserve an extra 2,500 units for early demand and procurement delay.
                    avail_assign = max(0, int(math.floor((slack - 2500.0) * 0.58)))
                else:
                    avail_assign = max(0, int(math.floor(slack * 0.82)))
                want = min(cap, avail_assign)
                if d == 29:
                    want = min(cap, int(want * 1.10) + 50)
                if want <= 0:
                    continue
                assigned_plan[str(d)] = want
                total_req += want
                for k in list(hb.keys()):
                    if k >= d:
                        hb[k] -= want
            unit_margin_before_bid = max(50, c - recovery - 250)
            min_economic_units = int(fixed / float(unit_margin_before_bid)) + 25 if fixed > 0 else 1
            if total_req >= min_economic_units and c > recovery + min_bid + 20:
                # Fixed fee spread over the likely accepted quantity.
                fixed_per = fixed / max(500.0, total_req * 0.7)
                max_bid = int(c - recovery * 1.05 - fixed_per - 30)
                max_bid = max(0, max_bid)
                if max_bid >= min_bid:
                    frac = 0.52 + 0.065 * band
                    bid = int(round(max_bid * frac))
                    bid = max(min_bid, bid)
                    bid = min(bid, max_bid)
                    lot_caps = offer.get("lot_capacity") if isinstance(offer.get("lot_capacity"), dict) else {}
                    safe_plan = {}
                    max_fee_units = 0
                    for ds, qty in assigned_plan.items():
                        lc = max(0, _i(lot_caps.get(ds), qty))
                        max_acc = min(qty, lc)
                        if max_acc > 0:
                            safe_plan[ds] = qty
                            max_fee_units += max_acc
                    while safe_plan and fixed + max_fee_units * bid > cash:
                        # Reduce total quantity until the stated cash reserve fits.
                        ds = max(safe_plan, key=lambda x: int(x))
                        old = safe_plan[ds]
                        cut = max(1, old // 4)
                        if old <= cut:
                            del safe_plan[ds]
                        else:
                            safe_plan[ds] = old - cut
                        max_fee_units = 0
                        for ds2, qty2 in safe_plan.items():
                            max_fee_units += min(qty2, max(0, _i(lot_caps.get(ds2), qty2)))
                    if safe_plan and max_fee_units >= min_economic_units and fixed + max_fee_units * bid <= cash:
                        action["assign_lots"] = {k: int(v) for k, v in safe_plan.items()}
                        action["assign_bid_fen"] = int(bid)
                        assignment_reserve = fixed + max_fee_units * bid

        # Wholesale forwarding. One floor governs both tiers, so use either a
        # both-tier quantity or a high-tier-only floor, never an ambiguous mix.
        if isinstance(contract.get("offer"), dict):
            off = contract["offer"]
            units = max(0, _i(off.get("units"), 0))
            high = max(0, _i(off.get("high_fen"), 0))
            low = max(0, _i(off.get("low_fen"), 0))
            dday = _i(off.get("delivery_day"), t + 2)
            if units > 0 and high > 0:
                slack_vals = [r["raw"] - r["safety"] for r in rows if r["day"] >= dday]
                slack = max(0.0, min(slack_vals)) if slack_vals else 0.0
                surplus = int(min(units, math.floor(max(0.0, slack) * 0.90)))
                # Demand-weighted net value if the batch is actually needed.
                denom = sum(q[n] * _RAW[n] for n in _NAMES)
                if denom > 0:
                    vret = sum(max(0.0, margins[n] + _RAW[n] * raw_opportunity) * q[n]
                               for n in _NAMES) / denom
                else:
                    vret = avg_raw_value
                vret = max(recovery, min(3000, vret))
                Q = 0
                floor = 0
                if surplus > 0 and low >= recovery + 15:
                    Q = surplus
                    floor = low
                elif surplus > 0 and high >= recovery + 15:
                    Q = surplus
                    floor = low + 1
                # A high tier above retail raw value justifies offering the whole lot.
                if high >= vret and high > low:
                    if low >= vret:
                        Q = units
                        floor = low
                    elif low + 1 <= high:
                        Q = units
                        floor = low + 1
                elif low >= vret:
                    Q = units
                    floor = low
                if Q > 0 and floor <= high and (floor <= low or floor == low + 1):
                    action["forward_units"] = int(min(units, Q))
                    action["wholesale_floor_fen"] = int(max(0, floor))

        # Resource auctions. Compute a deficit for the actual due day, then bid
        # only up to conservative netback caps.
        ex = m.get("exchange") if isinstance(m.get("exchange"), dict) else {}
        requests = {}
        req_cost = {}
        cash_for_auction = max(0, cash - assignment_reserve)
        origin_factor = 1.0
        origin = m.get("origin_panel") if isinstance(m.get("origin_panel"), dict) else {}
        if origin:
            week_key = str(1 + 7 * min(4, max(0, (t - 1) // 7)))
            oval = _f(origin.get(week_key), 100)
            if oval > 0:
                origin_factor = _clamp(1.10 - 0.0010 * (oval - 100), 0.86, 1.16)
        # Raw netback cap from the best scalable product, leaving a contribution.
        raw_caps = []
        for n in _NAMES:
            p = effective[n]
            net = p - p // 20 - 460
            if n == "gift":
                net -= 780
            target = 260 if n != "family" else 360
            raw_caps.append(max(0.0, (net - target) / _RAW[n]))
        raw_cap = max(raw_caps) if raw_caps else 0
        raw_cap = min(raw_cap, 3200)
        raw_ex = ex.get("raw") if isinstance(ex.get("raw"), dict) else {}
        if raw_ex:
            due = _i(raw_ex.get("due_day"), t + 4)
            fl = max(0, _i(raw_ex.get("floor_fen"), 0))
            listed = max(0, _i(raw_ex.get("units"), 0))
            if due <= 41 and listed > 0:
                deficits = [r["safety"] - r["raw"] for r in rows if r["day"] >= due]
                need = max(0.0, max(deficits)) if deficits else 0.0
                need = int(math.ceil(need))
                if need >= 20 and fl <= raw_cap and raw_cap > 0:
                    urgency = 1.0
                    if any(r["raw"] < 0 for r in rows if t < r["day"] < min(due + 3, 42)):
                        urgency = 1.08
                    bid = int(math.ceil(fl * self.bid_mult["raw"] * origin_factor * urgency))
                    bid = max(fl, bid)
                    if bid <= raw_cap and cash_for_auction >= bid:
                        units = min(need, max(listed, 1))
                        units = max(1, units)
                        requests["raw"] = units
                        req_cost["raw"] = units * bid
                        self._raw_bid = bid
        # Shells: permit a high absolute bid because one shell unlocks a gift order,
        # but only buy for projected assembly before the deadline/postseason.
        shell_ex = ex.get("shell") if isinstance(ex.get("shell"), dict) else {}
        if shell_ex:
            due = _i(shell_ex.get("due_day"), t + 3)
            fl = max(0, _i(shell_ex.get("floor_fen"), 0))
            listed = max(0, _i(shell_ex.get("units"), 0))
            if due <= 35 and listed > 0:
                deficits = [max(0.0, -r["shells"]) + 12.0 for r in rows if r["day"] >= due]
                need = int(math.ceil(max(deficits))) if deficits else 0
                if need >= 15:
                    gp_eff = effective["gift"]
                    gift_cap = (gp_eff - gp_eff // 20 - 980 - 360
                                - 5 * raw_opportunity - 600)
                    if gift_cap > 0 and fl <= gift_cap:
                        bid = int(math.ceil(fl * self.bid_mult["shell"] * origin_factor))
                        bid = max(fl, bid)
                        bid = min(bid, int(gift_cap))
                        if cash_for_auction >= bid:
                            requests["shell"] = min(need, listed)
                            req_cost["shell"] = requests["shell"] * bid
                            self._shell_bid = bid
        # Freight is bought only when normal delivery would miss the gift cutoff.
        freight_ex = ex.get("freight") if isinstance(ex.get("freight"), dict) else {}
        if freight_ex and 15 <= t <= 27:
            due = _i(freight_ex.get("due_day"), t + 3)
            fl = max(0, _i(freight_ex.get("floor_fen"), 0))
            listed = max(0, _i(freight_ex.get("units"), 0))
            if due <= deadline and listed > 0 and due + std_days > deadline:
                need = int(math.ceil(qg * 1.15))
                need = min(need, listed, 500)
                if need > 0:
                    bid = int(math.ceil(fl * self.bid_mult["freight"]))
                    bid = max(fl, bid)
                    bid = min(bid, 1200)
                    if bid <= 1200 and cash_for_auction >= bid:
                        requests["freight"] = need
                        req_cost["freight"] = need * bid
                        self._freight_bid = bid

        # Fit requested quantities to cash. Preserve all three markets when their
        # combined desire is affordable; otherwise scale less urgent requests.
        if requests:
            total_cost = sum(req_cost.values())
            if total_cost > cash_for_auction and total_cost > 0:
                scale = cash_for_auction / float(total_cost)
                for r in list(requests):
                    requests[r] = int(requests[r] * scale)
                    if requests[r] <= 0:
                        del requests[r]
            reserve = {}
            priority = []
            remaining = cash_for_auction
            # Urgency: raw prevents routine stockouts, shells enable gift margin,
            # freight is optional conversion insurance.
            order = ["raw", "shell", "freight"]
            if "shell" in requests and "raw" not in requests:
                order = ["shell", "raw", "freight"]
            for r in order:
                if r not in requests:
                    continue
                bid = _i(getattr(self, "_" + r + "_bid", 0), 0)
                if bid <= 0:
                    continue
                u = min(requests[r], remaining // bid)
                if u > 0:
                    reserve[r] = {"units": int(u), "bid_fen": int(bid)}
                    remaining -= u * bid
                    priority.append(r)
            if reserve:
                action["reserve"] = reserve
                action["reserve_priority"] = priority

        # Postseason shelf is fixed for seven days, so avoid aggressive discounts
        # unless inventory needs clearing.
        if t == 35:
            ps_promos = {}
            for n in _NAMES:
                d = discounts[n]
                if n == "gift":
                    avail = max(0, _i(stock.get("gift_boxes"), 0))
                    if avail > qg * 5:
                        d = max(d, 30)
                    elif avail <= qg * 1.5:
                        d = min(d, 8)
                if d > 0:
                    ps_promos[n] = {"discount_pct": int(_clamp(d, 1, 45)), "audience": "all"}
            if ps_promos:
                action["postseason"] = {"promotions": ps_promos}
            else:
                action["postseason"] = {"prices_fen": std}

        # Store context for next day's receipts.
        tr = {n: _traffic(obs, n) for n in _NAMES}
        self.ctx[t] = {
            "traffic": tr, "effective": effective, "std": std,
            "feature": feature, "stock": dict(stock),
            "discounts": dict(discounts), "box_run": box_run,
        }
        if len(self.ctx) > 45:
            for old in sorted(self.ctx)[:-45]:
                del self.ctx[old]
        self.last_action = {"reserve": action.get("reserve", {})}
        return action


def decide(observation):
    global _STRATEGY
    try:
        _STRATEGY
    except NameError:
        _STRATEGY = Strategy()
    try:
        obs = observation if isinstance(observation, dict) else {}
        return _STRATEGY.run(obs)
    except Exception:
        # Last-resort valid ordinary shelf; never emit malformed fields.
        return {}
