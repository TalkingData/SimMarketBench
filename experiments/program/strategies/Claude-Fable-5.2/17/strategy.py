# -*- coding: utf-8 -*-
"""Adaptive two-sided incentive strategy for the ride-hailing pilot."""

import math

ZONES = ("residential", "business", "hub")
SLOTS = ("morning", "midday", "evening")
CELLS = tuple((z, s) for s in SLOTS for z in ZONES)
ZIDX = {z: i for i, z in enumerate(ZONES)}
SIDX = {s: i for i, s in enumerate(SLOTS)}

# Demand log model features:
# [log(search/100), rival_coupon/1000, metro, rail, road, weekend, coupon_eff/100]
DEM_PRIOR = (1.00, -0.15, -0.03, 0.12, -0.06, 0.00, 0.18)
DEM_SD    = (0.22,  0.22, 0.10, 0.12, 0.10, 0.08, 0.18)

# Supply log model features:
# [log(plans+1), rival_bonus/1000, bonus_eff/100, other_bonus_eff/100,
#  log(search/100), road, weekend]
SUP_PRIOR = (1.00, -0.12, 0.16, -0.03, 0.10, -0.03, 0.00)
SUP_SD    = (0.12,  0.22, 0.18,  0.12, 0.28,  0.10, 0.08)

SIGMA = 0.20
P_LEVELS = (0, 50, 100, 150, 200, 250, 300, 350, 400, 500, 600, 800, 1000)
Q_LEVELS = (0, 25, 50, 75, 100, 125, 150, 200, 250, 300, 400, 500, 600, 800)
COST_MARGIN = 0.40

_STATE = {}


def _reset():
    _STATE.clear()
    _STATE.update({
        "last_round": 0,
        "boards": {},
        "receipts": {},
        "actions": {},
        "dem_beta": list(DEM_PRIOR),
        "dem_se": list(DEM_SD),
        "dem_alpha": {},
        "sup_beta": list(SUP_PRIOR),
        "sup_se": list(SUP_SD),
        "sup_alpha": {},
        "k": 1.5,
        "k_slot": {s: 1.5 for s in SLOTS},
        "serve": 0.95,
        "covmax_p": 0.85,
        "covmax_q": 0.85,
    })


def _clamp(x, a, b):
    if x < a:
        return a
    if x > b:
        return b
    return x


def _median(vals):
    if not vals:
        return 0.0
    s = sorted(vals)
    n = len(s)
    if n % 2 == 1:
        return float(s[n // 2])
    return 0.5 * (s[n // 2 - 1] + s[n // 2])


def _weekend(day):
    return 1.0 if ((day - 1) % 7) >= 5 else 0.0


def _notice_bits(notice):
    return (
        1.0 if notice == "metro_service_change" else 0.0,
        1.0 if notice == "rail_arrivals" else 0.0,
        1.0 if notice == "roadworks" else 0.0,
    )


def _solve_linear(a, b):
    n = len(b)
    m = [list(a[i]) + [float(b[i])] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-15:
            continue
        if piv != col:
            m[col], m[piv] = m[piv], m[col]
        pv = m[col][col]
        for j in range(col, n + 1):
            m[col][j] /= pv
        for r in range(n):
            if r == col:
                continue
            f = m[r][col]
            if f == 0.0:
                continue
            for j in range(col, n + 1):
                m[r][j] -= f * m[col][j]
    return [m[i][n] for i in range(n)]


def _invert(a):
    n = len(a)
    m = [list(a[i]) + [1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-15:
            continue
        if piv != col:
            m[col], m[piv] = m[piv], m[col]
        pv = m[col][col]
        if abs(pv) < 1e-15:
            continue
        for j in range(2 * n):
            m[col][j] /= pv
        for r in range(n):
            if r == col:
                continue
            f = m[r][col]
            if f == 0.0:
                continue
            for j in range(2 * n):
                m[r][j] -= f * m[col][j]
    return [m[i][n:2 * n] for i in range(n)]


def _fit_panel(records, prior, sd):
    """Ridge regression with unpenalised cell fixed effects (within transform)."""
    p = len(prior)
    groups = {}
    for cell, y, x in records:
        groups.setdefault(cell, []).append((y, x))
    xtx = [[0.0] * p for _ in range(p)]
    xty = [0.0] * p
    moments = {}
    for cell, rows in groups.items():
        n = len(rows)
        my = sum(r[0] for r in rows) / n
        mx = [sum(r[1][j] for r in rows) / n for j in range(p)]
        moments[cell] = (my, mx, n)
        for y, x in rows:
            dy = y - my
            dx = [x[j] - mx[j] for j in range(p)]
            for i in range(p):
                if dx[i] == 0.0:
                    continue
                xty[i] += dx[i] * dy
                row = xtx[i]
                for j in range(p):
                    if dx[j] != 0.0:
                        row[j] += dx[i] * dx[j]
    sig2 = SIGMA * SIGMA
    for j in range(p):
        lam = sig2 / max(1e-12, sd[j] * sd[j])
        xtx[j][j] += lam
        xty[j] += lam * prior[j]
    beta = _solve_linear(xtx, xty)
    inv = _invert(xtx)
    se = [math.sqrt(max(0.0, inv[j][j] * sig2)) for j in range(p)]
    alpha = {}
    for cell, (my, mx, n) in moments.items():
        alpha[cell] = my - sum(beta[j] * mx[j] for j in range(p))
    return beta, se, alpha


def _current_offer(day, cell):
    return _STATE["actions"].get(day, {}).get(cell)


def _fit_models():
    days = sorted(_STATE["receipts"].keys())
    if not days:
        return
    covp = {}
    covq = {}
    for d in days:
        for c in CELLS:
            covp[(d, c)] = 0.85
            covq[(d, c)] = 0.85
    beta_d = list(DEM_PRIOR)
    se_d = list(DEM_SD)
    alpha_d = {}
    beta_s = list(SUP_PRIOR)
    se_s = list(SUP_SD)
    alpha_s = {}
    base_R = {}
    base_S = {}
    for _pass in range(3):
        qeff = {}
        for d in days:
            for c in CELLS:
                a = _current_offer(d, c)
                q = float(a.get("bonus_fen", 0) or 0) if a else 0.0
                qeff[(d, c)] = q * covq.get((d, c), 0.0)
        dem_recs = []
        sup_recs = []
        for d in days:
            board = _STATE["boards"].get(d, {})
            recs = _STATE["receipts"].get(d, {})
            wk = _weekend(d)
            for c in CELLS:
                row = board.get(c)
                rec = recs.get(c)
                if row is None or rec is None:
                    continue
                si = max(1.0, float(row.get("search_index", 100) or 100))
                m, rl, rd = _notice_bits(row.get("notice", "routine"))
                rival_c = float(row.get("rival_coupon_fen", 0) or 0) / 1000.0
                a = _current_offer(d, c)
                p = float(a.get("coupon_fen", 0) or 0) if a else 0.0
                peff = p * covp.get((d, c), 0.0)
                xd = [math.log(si / 100.0), rival_c, m, rl, rd, wk, peff / 100.0]
                yd = math.log(max(0.0, float(rec.get("requests", 0) or 0)) + 1.0)
                dem_recs.append((c, yd, xd))

                plans = float(row.get("driver_plans", 0) or 0)
                rival_b = float(row.get("rival_bonus_fen", 0) or 0) / 1000.0
                q = float(a.get("bonus_fen", 0) or 0) if a else 0.0
                qe = q * covq.get((d, c), 0.0)
                other = 0.0
                for z2 in ZONES:
                    if z2 != c[0]:
                        other += qeff.get((d, (z2, c[1])), 0.0)
                other /= 2.0
                xs = [math.log(plans + 1.0), rival_b, qe / 100.0, other / 100.0,
                      math.log(si / 100.0), rd, wk]
                ys = math.log(max(0.0, float(rec.get("online", 0) or 0)) + 1.0)
                sup_recs.append((c, ys, xs))
        beta_d, se_d, alpha_d = _fit_panel(dem_recs, DEM_PRIOR, DEM_SD)
        beta_s, se_s, alpha_s = _fit_panel(sup_recs, SUP_PRIOR, SUP_SD)
        base_R = {}
        base_S = {}
        for d in days:
            board = _STATE["boards"].get(d, {})
            recs = _STATE["receipts"].get(d, {})
            wk = _weekend(d)
            for c in CELLS:
                row = board.get(c)
                rec = recs.get(c)
                if row is None or rec is None:
                    continue
                si = max(1.0, float(row.get("search_index", 100) or 100))
                m, rl, rd = _notice_bits(row.get("notice", "routine"))
                rival_c = float(row.get("rival_coupon_fen", 0) or 0) / 1000.0
                xd0 = [math.log(si / 100.0), rival_c, m, rl, rd, wk, 0.0]
                lr = alpha_d.get(c, 0.0) + sum(beta_d[j] * xd0[j] for j in range(7))
                R0 = max(0.0, math.expm1(_clamp(lr, 0.0, 15.0)))
                plans = float(row.get("driver_plans", 0) or 0)
                rival_b = float(row.get("rival_bonus_fen", 0) or 0) / 1000.0
                xs0 = [math.log(plans + 1.0), rival_b, 0.0, 0.0,
                       math.log(si / 100.0), rd, wk]
                ls = alpha_s.get(c, 0.0) + sum(beta_s[j] * xs0[j] for j in range(7))
                S0 = max(0.0, math.expm1(_clamp(ls, 0.0, 15.0)))
                base_R[(d, c)] = R0
                base_S[(d, c)] = S0
                a = _current_offer(d, c) or {}
                p = float(a.get("coupon_fen", 0) or 0)
                q = float(a.get("bonus_fen", 0) or 0)
                rc = float(rec.get("coupon_reached", 0) or 0)
                rb = float(rec.get("bonus_reached", 0) or 0)
                covp[(d, c)] = min(1.0, rc / max(1.0, R0)) if p > 0 else 0.0
                covq[(d, c)] = min(1.0, rb / max(1.0, S0)) if q > 0 else 0.0
    _STATE["dem_beta"] = beta_d
    _STATE["dem_se"] = se_d
    _STATE["dem_alpha"] = alpha_d
    _STATE["sup_beta"] = beta_s
    _STATE["sup_se"] = se_s
    _STATE["sup_alpha"] = alpha_s

    # Effective maximum coverage (lower bound from what was actually reached).
    cp_obs = []
    cq_obs = []
    for d in days:
        recs = _STATE["receipts"].get(d, {})
        for c in CELLS:
            rec = recs.get(c)
            if rec is None:
                continue
            a = _current_offer(d, c) or {}
            p = float(a.get("coupon_fen", 0) or 0)
            q = float(a.get("bonus_fen", 0) or 0)
            if p > 0:
                rc = float(rec.get("coupon_reached", 0) or 0)
                R0 = base_R.get((d, c), 0.0)
                if rc > 0 and R0 > 0:
                    cp_obs.append(min(1.0, rc / R0))
            if q > 0:
                rb = float(rec.get("bonus_reached", 0) or 0)
                S0 = base_S.get((d, c), 0.0)
                if rb > 0 and S0 > 0:
                    cq_obs.append(min(1.0, rb / S0))
    # Coverage is limited by the approved count, not by the small probes
    # observed on days 2-3.  Keep a small operational margin below 100%.
    _STATE["covmax_p"] = 1.0
    _STATE["covmax_q"] = 1.0


def _update_match():
    all_ratio = []
    by_slot = {s: [] for s in SLOTS}
    comp_sum = 0.0
    matched_sum = 0.0
    for d, recs in _STATE["receipts"].items():
        for c, rec in recs.items():
            completed = float(rec.get("completed", 0) or 0)
            cancelled = float(rec.get("cancelled", 0) or 0)
            unmatched = float(rec.get("unmatched", 0) or 0)
            online = float(rec.get("online", 0) or 0)
            matched = completed + cancelled
            comp_sum += completed
            matched_sum += matched
            if online > 0 and unmatched > 0:
                ratio = matched / online
                if 0.05 < ratio < 10.0:
                    all_ratio.append(ratio)
                    by_slot[c[1]].append(ratio)
    kg = _clamp(_median(all_ratio) if all_ratio else 1.5, 0.3, 6.0)
    ks = {}
    for s in SLOTS:
        arr = by_slot[s]
        if len(arr) >= 3:
            ks[s] = _clamp(0.6 * _median(arr) + 0.4 * kg, 0.3, 6.0)
        else:
            ks[s] = kg
    _STATE["k"] = kg
    _STATE["k_slot"] = ks
    _STATE["serve"] = _clamp(comp_sum / matched_sum, 0.25, 1.0) if matched_sum > 10.0 else 0.95


def _baseline_today(round_no, obs):
    out = {}
    for row in obs.get("board", []):
        c = (row.get("zone"), row.get("slot"))
        if c[0] not in ZONES or c[1] not in SLOTS:
            continue
        si = max(1.0, float(row.get("search_index", 100) or 100))
        m, rl, rd = _notice_bits(row.get("notice", "routine"))
        wk = _weekend(round_no)
        rival_c = float(row.get("rival_coupon_fen", 0) or 0) / 1000.0
        xd = [math.log(si / 100.0), rival_c, m, rl, rd, wk, 0.0]
        lr = _STATE["dem_alpha"].get(c, 0.0) + sum(_STATE["dem_beta"][j] * xd[j] for j in range(7))
        R0 = max(0.0, math.expm1(_clamp(lr, 0.0, 15.0)))
        plans = max(0.0, float(row.get("driver_plans", 0) or 0))
        rival_b = float(row.get("rival_bonus_fen", 0) or 0) / 1000.0
        xs = [math.log(plans + 1.0), rival_b, 0.0, 0.0,
              math.log(si / 100.0), rd, wk]
        ls = _STATE["sup_alpha"].get(c, 0.0) + sum(_STATE["sup_beta"][j] * xs[j] for j in range(7))
        S0 = max(0.0, math.expm1(_clamp(ls, 0.0, 15.0)))
        k = _STATE["k_slot"].get(c[1], _STATE["k"])
        C0 = _STATE["serve"] * min(R0, k * S0)
        out[c] = {"R0": R0, "S0": S0, "C0": C0, "k": k, "plans": plans}
    return out


def _elasticity(mean, se, round_no):
    if round_no >= 10:
        z = 0.45
    elif round_no >= 7:
        z = 0.60
    else:
        z = 0.75
    return _clamp(mean - z * max(se, 0.015), 0.0, 0.80)


def _predict_cell(c, p, q, f, b, gp, gq, covp, covq, serve, other_q=0.0, g_other=0.0):
    R0 = b["R0"]
    S0 = b["S0"]
    C0 = b["C0"]
    k = b["k"]
    cp = f * covp if p > 0 else 0.0
    cq = f * covq if q > 0 else 0.0
    R = R0 * math.exp(min(2.5, gp * p * cp)) if R0 > 0.0 else 0.0
    sup_exp = gq * q * cq + g_other * other_q / 100.0
    S = S0 * math.exp(max(-2.5, min(2.5, sup_exp))) if S0 > 0.0 else 0.0
    comp = serve * min(R, k * S)
    cost = 0.0
    if p > 0:
        cost += p * cp * comp
    if q > 0:
        cost += q * cq * min(S, comp)
    profit = 700.0 * (comp - C0) - cost
    return profit, cost


def _build_options(base, round_no, obs):
    gp = _elasticity(_STATE["dem_beta"][6], _STATE["dem_se"][6], round_no) / 100.0
    gq = _elasticity(_STATE["sup_beta"][2], _STATE["sup_se"][2], round_no) / 100.0
    covp = _STATE["covmax_p"]
    covq = _STATE["covmax_q"]
    serve = _STATE["serve"]
    g_other = _STATE["sup_beta"][3] - 0.3 * _STATE["sup_se"][3]
    if g_other > 0.0:
        g_other = 0.0
    opts = {}
    for c, b in base.items():
        R0 = b["R0"]
        S0 = b["S0"]
        k = b["k"]
        cap = k * S0
        ol = [(0, 0, 0.0, 0.0)]
        # Coupon only when capacity clearly exceeds demand.
        if cap >= R0 * 1.20 and R0 > 1.0 and gp >= 0.0008:
            for p in P_LEVELS[1:]:
                profit, cost = _predict_cell(c, p, 0, 1.0, b, gp, gq, covp, covq, serve)
                if profit > 0.0 and cost > 0.0 and profit >= COST_MARGIN * cost and profit >= 5000.0:
                    ol.append((p, 0, cost, profit))
        # Bonus only when supply is clearly the bottleneck.
        if cap <= R0 / 1.20 and S0 > 1.0 and gq >= 0.0005 and g_other >= -0.15:
            for q in Q_LEVELS[1:]:
                profit, cost = _predict_cell(c, 0, q, 1.0, b, gp, gq, covp, covq, serve)
                # Cross-zone bonus externality: other zones in the same slot
                # lose drivers when this zone raises its bonus.
                if g_other < 0.0 and q > 0:
                    loss_mult = math.exp(max(-2.5, g_other * q / 100.0))
                    for z2 in ZONES:
                        if z2 == c[0]:
                            continue
                        b2 = base.get((z2, c[1]))
                        if b2 is None:
                            continue
                        c2_new = serve * min(b2["R0"], b2["k"] * b2["S0"] * loss_mult)
                        profit -= 0.35 * 700.0 * max(0.0, b2["C0"] - c2_new)
                if profit > 0.0 and cost > 0.0 and profit >= COST_MARGIN * cost and profit >= 5000.0:
                    ol.append((0, q, cost, profit))
        ol.sort(key=lambda o: (o[2], -o[3]))
        filtered = [ol[0]]
        best_profit = -1.0e30
        for o in ol[1:]:
            if o[3] > best_profit:
                filtered.append(o)
                best_profit = o[3]
        if len(filtered) > 1:
            opts[c] = filtered
    return opts

def _lambda_select(options, budget):
    cells = list(options.keys())
    if not cells or budget <= 0.0:
        return {}

    def pick(lam):
        total = 0.0
        sel = {}
        for c in cells:
            ol = options[c]
            bi = 0
            bv = 0.0
            for i in range(1, len(ol)):
                cost = ol[i][2]
                prof = ol[i][3]
                v = prof - lam * cost
                if v > bv:
                    bv = v
                    bi = i
            sel[c] = bi
            total += ol[bi][2]
        return total, sel

    hi = 0.0
    for c in cells:
        for o in options[c][1:]:
            if o[2] > 0.0 and o[3] > 0.0:
                hi = max(hi, o[3] / o[2])
    hi += 1e-6
    lo = 0.0
    for _ in range(50):
        mid = 0.5 * (lo + hi)
        tot, _ = pick(mid)
        if tot > budget:
            lo = mid
        else:
            hi = mid
    tot, sel = pick(hi)
    state = {c: (sel[c], 1.0) for c in cells}
    left = budget - tot
    if left > 1e-6:
        best = None
        for c in cells:
            i = sel[c]
            ol = options[c]
            base_cost = ol[i][2]
            base_prof = ol[i][3]
            for j in range(i + 1, len(ol)):
                cf = ol[j][2]
                pf = ol[j][3]
                if cf <= base_cost:
                    continue
                f = min(1.0, (base_cost + left) / cf)
                if f <= 0.0:
                    continue
                gain = f * pf - base_prof
                if gain > 0.0 and (best is None or gain > best[0]):
                    best = (gain, c, j, f)
        if best is not None:
            _, c, j, f = best
            state[c] = (j, f)
    return state


def _make_action(round_no, obs):
    base = _baseline_today(round_no, obs)
    if not base:
        return {}
    bal = float(obs.get("incentive_balance_fen", 0) or 0)
    avail = float(obs.get("available_fen", 0) or 0)
    rem = max(1, 15 - round_no)
    if round_no >= 14:
        cap = min(avail, bal)
    else:
        cap = min(avail, bal, max(bal * (1.25 / rem), 0.0))
    if cap <= 0.0:
        return {}
    options = _build_options(base, round_no, obs)
    sel = _lambda_select(options, cap)
    gp = _elasticity(_STATE["dem_beta"][6], _STATE["dem_se"][6], round_no) / 100.0
    gq = _elasticity(_STATE["sup_beta"][2], _STATE["sup_se"][2], round_no) / 100.0
    covp = _STATE["covmax_p"]
    covq = _STATE["covmax_q"]
    serve = _STATE["serve"]
    # Conservative cross-zone bonus competition: other zones in the same slot
    # can bid drivers away.  The fitted coefficient is usually negative.
    g_other = _STATE["sup_beta"][3] - 0.3 * _STATE["sup_se"][3]
    if g_other > 0.0:
        g_other = 0.0
    sel_q = {}
    for c, (idx, f) in sel.items():
        ol = options.get(c)
        if ol and idx > 0 and idx < len(ol):
            qv = ol[idx][1]
            if qv > 0:
                sel_q[c] = qv
    # With significant cross-zone competition, never run bonus campaigns in
    # more than one zone of the same time slot: that only bids up driver pay
    # without expanding total supply.
    if _STATE["sup_beta"][3] < -0.12 and len(sel_q) > 1:
        best_by_slot = {}
        for c, qv in sel_q.items():
            sl = c[1]
            b = base.get(c)
            if b is None:
                continue
            prof, _cost = _predict_cell(c, 0, qv, 1.0, b, gp, gq, covp, covq, serve)
            if sl not in best_by_slot or prof > best_by_slot[sl][0]:
                best_by_slot[sl] = (prof, c)
        keep = {v[1] for v in best_by_slot.values()}
        for c in list(sel_q.keys()):
            if c not in keep:
                sel.pop(c, None)
                del sel_q[c]
    offers = []
    for c, (idx, f) in sel.items():
        if f <= 0.0:
            continue
        ol = options.get(c)
        if not ol or idx <= 0 or idx >= len(ol):
            continue
        p, q, full_cost, full_prof = ol[idx]
        p = int(p)
        q = int(q)
        if p <= 0 and q <= 0:
            continue
        other_q = 0.0
        if q > 0:
            oq = [qv for cc, qv in sel_q.items() if cc != c and cc[1] == c[1]]
            if oq:
                other_q = sum(oq) / max(1, len(oq))
        profit, cost = _predict_cell(c, p, q, f, base[c], gp, gq, covp, covq, serve, other_q, g_other)
        if profit <= 0.0 or cost <= 1.0:
            continue
        mult = 1.15 if f >= 0.99 else 1.0
        if p > 0:
            cnt_p = int(math.ceil(f * max(1.0, base[c]["R0"]) * mult))
            cnt_p = max(0, min(cnt_p, 60000))
        else:
            cnt_p = 0
        if q > 0:
            cnt_q = int(math.ceil(f * max(1.0, base[c]["plans"]) * mult))
            cnt_q = max(0, min(cnt_q, 6000))
        else:
            cnt_q = 0
        if p * cnt_p + q * cnt_q <= 0:
            continue
        offers.append({
            "zone": c[0], "slot": c[1],
            "coupon_fen": p, "coupon_count": cnt_p,
            "bonus_fen": q, "bonus_count": cnt_q,
        })
    return _finalize(offers, obs, limit_override=cap)


def _finalize(offers, obs, limit_override=None):
    avail = int(obs.get("available_fen", 0) or 0)
    limit = max(0, int(avail * 0.98))
    if limit_override is not None:
        limit = min(limit, max(0, int(float(limit_override) * 0.98)))
    cleaned = []
    seen = set()
    for o in offers:
        c = (o.get("zone"), o.get("slot"))
        if c[0] not in ZONES or c[1] not in SLOTS or c in seen:
            continue
        seen.add(c)
        p = int(max(0, min(3200, o.get("coupon_fen", 0) or 0)))
        q = int(max(0, o.get("bonus_fen", 0) or 0))
        cp = int(max(0, o.get("coupon_count", 0) or 0))
        cq = int(max(0, o.get("bonus_count", 0) or 0))
        if p == 0:
            cp = 0
        if q == 0:
            cq = 0
        if p * cp + q * cq <= 0:
            continue
        cleaned.append({"zone": c[0], "slot": c[1],
                        "coupon_fen": p, "coupon_count": cp,
                        "bonus_fen": q, "bonus_count": cq})
    total = sum(o["coupon_fen"] * o["coupon_count"] + o["bonus_fen"] * o["bonus_count"] for o in cleaned)
    if total > limit and total > 0:
        scale = limit / float(total)
        for o in cleaned:
            o["coupon_count"] = int(math.floor(o["coupon_count"] * scale))
            o["bonus_count"] = int(math.floor(o["bonus_count"] * scale))
        cleaned = [o for o in cleaned if
                   (o["coupon_fen"] > 0 and o["coupon_count"] > 0) or
                   (o["bonus_fen"] > 0 and o["bonus_count"] > 0)]
    if not cleaned:
        return {}
    cleaned.sort(key=lambda o: (SIDX[o["slot"]], ZIDX[o["zone"]]))
    return {"offers": cleaned}


def _probe_action(round_no, obs):
    board = {}
    for row in obs.get("board", []):
        board[(row.get("zone"), row.get("slot"))] = row
    prev = _STATE["receipts"].get(round_no - 1, {})
    role_maps = {}
    for si, s in enumerate(SLOTS):
        zones = list(ZONES)
        # Rank zones by previous unmatched ratio; fall back to recent board data.
        scores = []
        for z in zones:
            c = (z, s)
            rec = prev.get(c)
            if rec is not None:
                req = float(rec.get("requests", 0) or 0)
                unm = float(rec.get("unmatched", 0) or 0)
                ratio = unm / max(1.0, req)
            else:
                row = board.get(c, {})
                req = float(row.get("recent_requests", 0) or 0)
                comp = float(row.get("recent_completed", 0) or 0)
                ratio = max(0.0, (req - comp) / max(1.0, req))
            scores.append((ratio, z))
        scores.sort(reverse=True)  # highest unmatched first
        # Rotate the rank assignment across slots so every zone gets both
        # probe types and control observations over the two days.
        rank = {}
        for ri, (_r, z) in enumerate(scores):
            rank[z] = (ri + si) % 3
        # rank 0 -> coupon, rank 1 -> bonus, rank 2 -> control on day 2;
        # day 3 shifts probes so no zone stays unprobed both days.
        if round_no == 2:
            coupon_rank, bonus_rank = 0, 1
        else:
            coupon_rank, bonus_rank = 1, 2
        for z in zones:
            role_maps[(z, s)] = "coupon" if rank[z] == coupon_rank else (
                "bonus" if rank[z] == bonus_rank else None)

    # Small exposure, large enough to be visible but cheap.
    if round_no == 2:
        coupon_face, coupon_n = 500, 90
        bonus_face, bonus_n = 300, 60
    else:
        coupon_face, coupon_n = 200, 130
        bonus_face, bonus_n = 600, 80
    offers = []
    for (z, s), role in role_maps.items():
        if role == "coupon":
            row = board.get((z, s), {})
            aud = max(300.0, float(row.get("recent_requests", 0) or 0))
            cnt = int(min(coupon_n, max(30, aud * 0.08)))
            offers.append({"zone": z, "slot": s,
                           "coupon_fen": int(coupon_face), "coupon_count": cnt,
                           "bonus_fen": 0, "bonus_count": 0})
        elif role == "bonus":
            row = board.get((z, s), {})
            plans = max(120.0, float(row.get("driver_plans", 0) or 0))
            cnt = int(min(bonus_n, max(25, plans * 0.10)))
            offers.append({"zone": z, "slot": s,
                           "coupon_fen": 0, "coupon_count": 0,
                           "bonus_fen": int(bonus_face), "bonus_count": cnt})
    return _finalize(offers, obs)

def decide(observation):
    """Entry point: called once per operating day with the opening observation."""
    r = int(observation.get("round", 1))
    if r <= 1:
        _reset()
        _STATE["last_round"] = 1
    else:
        _STATE["last_round"] = max(_STATE["last_round"], r)

    board_map = {}
    for row in observation.get("board", []):
        c = (row.get("zone"), row.get("slot"))
        board_map[c] = row
    _STATE["boards"][r] = board_map

    last = observation.get("last_receipt")
    if last is not None:
        cmap = {}
        for cell in last.get("cells", []):
            c = (cell.get("zone"), cell.get("slot"))
            cmap[c] = cell
        _STATE["receipts"][r - 1] = cmap

    if r <= 1:
        _STATE["actions"][r] = {}
        return {}

    _update_match()
    _fit_models()

    if r in (2, 3):
        action = _probe_action(r, observation)
    else:
        action = _make_action(r, observation)

    amap = {}
    for o in action.get("offers", []):
        amap[(o["zone"], o["slot"])] = o
    _STATE["actions"][r] = amap
    return action
