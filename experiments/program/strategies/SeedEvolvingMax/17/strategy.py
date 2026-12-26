"""Adaptive two-sided incentive policy for the 14-day ride-hailing task.

Only the Python standard library is used.  The module keeps a small amount of
in-process history so that each receipt can be compared with the action and the
opening conditions that produced it.
"""

import math

ZONES = ("residential", "business", "hub")
SLOTS = ("morning", "midday", "evening")
ZI = {z: i for i, z in enumerate(ZONES)}
SI = {s: i for i, s in enumerate(SLOTS)}
KEYS = [(s, z) for s in SLOTS for z in ZONES]  # approval/order convention

MEM = None


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _log(x):
    return math.log(max(1e-9, x))


def _key(row):
    return (row.get("slot"), row.get("zone"))


def _empty_mem():
    return {
        "started": False,
        "observations": {},
        "actions": {},
        "records": {},
        "ingested": set(),
        "kc": 0.10,
        "kb": 0.12,
        "pc": 0.35,
        "pb": 0.35,
        "pc_bands": [0.10, 0.14, 0.18],
        "pb_bands": [0.24, 0.30, 0.36],
        "plan_conversion": 0.85,
        "cost_bias": 1.10,
        "last_fit_day": 0,
        "day_costs": {},
        "chosen": {},
    }


def _board_map(obs):
    ans = {}
    for row in obs.get("board", []):
        ans[_key(row)] = row
    return ans


def _receipt_map(receipt):
    ans = {}
    if not receipt:
        return ans
    for row in receipt.get("cells", []):
        ans[_key(row)] = row
    return ans


def _action_map(action):
    ans = {}
    if not action:
        return ans
    for row in action.get("offers", []):
        ans[(row.get("slot"), row.get("zone"))] = row
    return ans


def _action_at(day, key):
    if not MEM:
        return None
    return MEM["actions"].get(day, {}).get(key)


def _safe_int(x, default=0):
    try:
        return int(x)
    except Exception:
        return default


def _tight_from_recent(row, receipt=None):
    """Pre-action supply tightness in [0,1], inferred from prior outcomes."""
    if not row:
        return 0.5
    r = max(1.0, float(_safe_int(row.get("recent_requests"))))
    c = float(_safe_int(row.get("recent_completed")))
    x = float(_safe_int(row.get("recent_cancelled")))
    u = max(0.0, r - c - x)
    ur = _clamp(u / (0.20 * r), 0.0, 1.0)
    xr = _clamp(x / (0.08 * r), 0.0, 1.0)
    pickup = 0.0
    if receipt is not None:
        try:
            pickup = max(0.0, float(receipt.get("mean_pickup_minutes", 0.0)))
        except Exception:
            pickup = 0.0
    pr = _clamp(pickup / 10.0, 0.0, 1.0)
    tight = 0.65 * ur + 0.20 * xr + 0.15 * pr
    notice = row.get("notice", "routine")
    if notice == "roadworks":
        tight += 0.12
    elif notice == "metro_service_change":
        tight += 0.06
    if notice == "rail_arrivals" and row.get("zone") == "hub":
        tight += 0.04
    return _clamp(tight, 0.0, 1.0)


def _context_multipliers(tight):
    # Coupons create more completed rides when spare driver capacity exists.
    mc = 0.32 + 0.68 * (1.0 - tight)
    # Driver incentives matter most where requests are going unmatched.
    mb = 0.28 + 1.15 * tight
    return mc, mb


def _h(face):
    # Diminishing response to the face value; scale is 100 fen.
    return _log(1.0 + max(0, int(face)) / 100.0)


def _coverage(count, base):
    if count <= 0 or base <= 0:
        return 0.0
    return _clamp(float(count) / float(max(1.0, base)), 0.0, 1.0)


def _external_log_adjust(cur, prev):
    """Small day-over-day adjustment for observed external market conditions."""
    if not cur:
        return 0.0
    if not prev:
        # The handoff record is described as a normal-baseline record.  Search
        # above/below 100 therefore gives a useful first-day correction.
        try:
            s = float(cur.get("search_index", 100))
            return _clamp(0.35 * _log(max(1.0, s) / 100.0), -0.30, 0.30)
        except Exception:
            return 0.0
    try:
        ds = _log(max(1.0, float(cur.get("search_index", 100))) /
                  max(1.0, float(prev.get("search_index", 100))))
    except Exception:
        ds = 0.0
    try:
        dp = _log(max(1.0, float(cur.get("driver_plans", 1))) /
                  max(1.0, float(prev.get("driver_plans", 1))))
    except Exception:
        dp = 0.0
    try:
        drc = (float(cur.get("rival_coupon_fen", 0)) -
               float(prev.get("rival_coupon_fen", 0))) / 1000.0
        drb = (float(cur.get("rival_bonus_fen", 0)) -
               float(prev.get("rival_bonus_fen", 0))) / 1000.0
    except Exception:
        drc = drb = 0.0
    tight = _tight_from_recent(cur)
    ans = 0.45 * _clamp(ds, -0.8, 0.8)
    ans += (0.08 + 0.14 * tight) * _clamp(dp, -0.8, 0.8)
    ans -= 0.13 * _clamp(drc, -2.0, 2.0)
    ans -= (0.05 + 0.08 * tight) * _clamp(drb, -2.0, 2.0)
    return _clamp(ans, -0.35, 0.35)


def _action_faces(action):
    if not action:
        return 0, 0, 0, 0
    fc = _safe_int(action.get("coupon_fen"))
    nc = _safe_int(action.get("coupon_count"))
    fb = _safe_int(action.get("bonus_fen"))
    nb = _safe_int(action.get("bonus_count"))
    if fc <= 0 or nc <= 0:
        fc = nc = 0
    if fb <= 0 or nb <= 0:
        fb = nb = 0
    return fc, nc, fb, nb


def _pred_g(kc, kb, fc, nc, fb, nb, row, tight=None):
    if tight is None:
        tight = _tight_from_recent(row)
    mc, mb = _context_multipliers(tight)
    rbase = max(20.0, float(_safe_int(row.get("recent_requests"), 100)))
    obase = max(10.0, float(_safe_int(row.get("recent_online"), 30)))
    xc = _coverage(nc, rbase) * _h(fc) * mc if fc else 0.0
    xb = _coverage(nb, obase) * _h(fb) * mb if fb else 0.0
    return _clamp(kc * xc + kb * xb, 0.0, 0.55), xc, xb


def _record_context(rec):
    row = rec.get("actual") or rec.get("cur") or {}
    out = rec.get("out") or {}
    return _tight_from_recent(row, out)


def _build_records(obs):
    """Turn each newly available receipt into a compact training record."""
    global MEM
    if MEM is None:
        MEM = _empty_mem()
    receipt = obs.get("last_receipt")
    if not receipt:
        return
    day = _safe_int(receipt.get("day"), obs.get("round", 1) - 1)
    if day <= 0 or day in MEM["ingested"]:
        return
    prev_obs = MEM["observations"].get(day)
    prev_board = _board_map(prev_obs) if prev_obs else {}
    prevprev_obs = MEM["observations"].get(day - 1)
    prevprev_board = _board_map(prevprev_obs) if prevprev_obs else {}
    current_board = _board_map(obs)
    outs = _receipt_map(receipt)
    acts = MEM["actions"].get(day, {})
    rows = {}
    for key in KEYS:
        # The current opening board's recent_* fields independently repeat the
        # prior-day operating data and are a useful fallback after a restart.
        cur = prev_board.get(key) or current_board.get(key) or {}
        prev = prevprev_board.get(key)
        out = outs.get(key, {})
        act = acts.get(key)
        if not any(_action_faces(act)):
            rec_act = {}
            qc0 = _safe_int(out.get("coupon_count"))
            bc0 = _safe_int(out.get("bonus_count"))
            cc0 = _safe_int(out.get("coupon_cost_fen"))
            cb0 = _safe_int(out.get("bonus_cost_fen"))
            if qc0 > 0 and cc0 > 0:
                rec_act["coupon_fen"] = cc0 // qc0
                rec_act["coupon_count"] = _safe_int(out.get("coupon_approved"), qc0)
            if bc0 > 0 and cb0 > 0:
                rec_act["bonus_fen"] = cb0 // bc0
                rec_act["bonus_count"] = _safe_int(out.get("bonus_approved"), bc0)
            if rec_act:
                act = rec_act
        actual = dict(cur)
        actual["recent_requests"] = out.get("requests", cur.get("recent_requests"))
        actual["recent_online"] = out.get("online", cur.get("recent_online"))
        actual["recent_completed"] = out.get("completed", cur.get("recent_completed"))
        actual["recent_cancelled"] = out.get("cancelled", cur.get("recent_cancelled"))
        actual["unmatched"] = out.get("unmatched", 0)
        rows[key] = {"cur": cur, "prev": prev, "out": out, "action": act,
                     "actual": actual,
                     "prev_completed": _safe_int(cur.get("recent_completed"))}
    MEM["records"][day] = rows
    MEM["ingested"].add(day)
    MEM["day_costs"][day] = (_safe_int(receipt.get("coupon_cost_fen")) +
                             _safe_int(receipt.get("bonus_cost_fen")))


def _fit_response():
    """Regularized within-day fit of completion response to both incentives.

    Day fixed effects are removed by subtracting each day's cross-cell means.
    This makes the estimate robust to weather, weekday and citywide shocks.
    """
    global MEM
    if not MEM or not MEM["records"]:
        return
    kc = MEM["kc"]
    kb = MEM["kb"]
    samples = []

    for day in sorted(MEM["records"]):
        rows = MEM["records"][day]
        vals = []
        for key in KEYS:
            rec = rows.get(key)
            if not rec:
                continue
            cur = rec.get("cur") or {}
            out = rec.get("out") or {}
            if not cur or not out:
                continue
            C = _safe_int(out.get("completed"), _safe_int(cur.get("recent_completed")))
            prevC = max(0, _safe_int(rec.get("prev_completed", cur.get("recent_completed"))))
            if C <= 0 and prevC <= 0:
                continue
            prev_act = _action_at(day - 1, key)
            gprev = 0.0
            if prev_act:
                pfc, pnc, pfb, pnb = _action_faces(prev_act)
                prev_row = {}
                prev_rec = MEM["records"].get(day - 1, {}).get(key)
                if prev_rec:
                    prev_row = prev_rec.get("actual") or prev_rec.get("cur") or {}
                else:
                    prev_obs = MEM["observations"].get(day - 1)
                    if prev_obs:
                        prev_row = _board_map(prev_obs).get(key, {})
                if prev_row:
                    tight_prev = _tight_from_recent(
                        prev_row, (prev_rec or {}).get("out"))
                    gprev, _, _ = _pred_g(kc, kb, pfc, pnc, pfb, pnb,
                                          prev_row, tight_prev)
            ext = _external_log_adjust(cur, rec.get("prev"))
            notice_now = _notice_demand(cur)
            notice_prev = _notice_demand(rec.get("prev")) if rec.get("prev") else 1.0
            ext += 0.65 * _clamp(_log(notice_now / max(0.5, notice_prev)), -0.8, 0.8)
            y = (_log(C + 0.75) - _log(prevC + 0.75) - ext + gprev)
            fc, nc, fb, nb = _action_faces(rec.get("action"))
            tight = _record_context(rec)
            actual = rec.get("actual") or cur
            g, xc, xb = _pred_g(kc, kb, fc, nc, fb, nb, actual, tight)
            w = _clamp(_log(prevC + 5.0) / 7.0, 0.25, 1.35)
            vals.append((y, xc, xb, w, C, fc, nc, fb, nb))
        if len(vals) < 4:
            continue
        sw = sum(v[3] for v in vals)
        my = sum(v[0] * v[3] for v in vals) / sw
        mxc = sum(v[1] * v[3] for v in vals) / sw
        mxb = sum(v[2] * v[3] for v in vals) / sw
        for y, xc, xb, w, C, fc, nc, fb, nb in vals:
            samples.append((y - my, xc - mxc, xb - mxb, w))

    # Coupled ridge updates with positive prior means.  The prior is deliberately
    # weak enough for a few days of data to move it, but prevents a noisy first
    # receipt from causing extreme bids.
    lam_c = 24.0
    lam_b = 24.0
    mu_c = 0.10
    mu_b = 0.12
    for _ in range(60):
        nc_num = 0.0
        nc_den = 0.0
        nb_num = 0.0
        nb_den = 0.0
        for y, xc, xb, w in samples:
            nc_num += w * xc * (y - kb * xb)
            nc_den += w * xc * xc
            nb_num += w * xb * (y - kc * xc)
            nb_den += w * xb * xb
        new_kc = max(0.025, min(0.45, (nc_num + lam_c * mu_c) / (nc_den + lam_c)))
        new_kb = max(0.025, min(0.45, (nb_num + lam_b * mu_b) / (nb_den + lam_b)))
        if abs(new_kc - kc) + abs(new_kb - kb) < 1e-7:
            kc, kb = new_kc, new_kb
            break
        kc, kb = new_kc, new_kb
    MEM["kc"] = kc
    MEM["kb"] = kb

    # Learn redeemed coupons/rewards per completed ride at full coverage.
    pc_num = 0.35 * 500.0
    pc_den = 500.0
    pb_num = 0.35 * 500.0
    pb_den = 500.0
    pcn = [0.0, 0.0, 0.0]
    pcd = [0.0, 0.0, 0.0]
    pbn = [0.0, 0.0, 0.0]
    pbd = [0.0, 0.0, 0.0]
    for day, rows in MEM["records"].items():
        for key, rec in rows.items():
            cur = rec.get("actual") or rec.get("cur") or {}
            out = rec.get("out") or {}
            act = rec.get("action") or {}
            C = float(_safe_int(out.get("completed")))
            if C <= 0:
                continue
            fc, nc, fb, nb = _action_faces(act)
            rbase = max(20.0, float(_safe_int(cur.get("recent_requests"), 100)))
            obase = max(10.0, float(_safe_int(cur.get("recent_online"), 30)))
            if fc > 0 and nc > 0:
                cov = _coverage(nc, rbase)
                if cov > 0.05:
                    q = float(_safe_int(out.get("coupon_count")))
                    den = C * cov
                    pc_num += q
                    pc_den += den
                    bi = 0 if fc <= 150 else (1 if fc <= 300 else 2)
                    pcn[bi] += q
                    pcd[bi] += den
            if fb > 0 and nb > 0:
                cov = _coverage(nb, obase)
                if cov > 0.05:
                    q = float(_safe_int(out.get("bonus_count")))
                    den = C * cov
                    pb_num += q
                    pb_den += den
                    bi = 0 if fb <= 150 else (1 if fb <= 300 else 2)
                    pbn[bi] += q
                    pbd[bi] += den
    if pc_den > 1:
        MEM["pc"] = _clamp(pc_num / pc_den, 0.025, 1.10)
    if pb_den > 1:
        MEM["pb"] = _clamp(pb_num / pb_den, 0.025, 2.00)
    for bi in range(3):
        cprior = MEM["pc"] * (0.82 + 0.22 * bi)
        bprior = MEM["pb"] * (0.82 + 0.22 * bi)
        MEM["pc_bands"][bi] = _clamp((pcn[bi] + 180.0 * cprior) / (pcd[bi] + 180.0), 0.015, 1.10)
        MEM["pb_bands"][bi] = _clamp((pbn[bi] + 180.0 * bprior) / (pbd[bi] + 180.0), 0.015, 2.00)
    pn = 12.0 * 0.85
    pd = 12.0
    for rows in MEM["records"].values():
        for rec in rows.values():
            cur = rec.get("cur") or {}
            out = rec.get("out") or {}
            plans = float(_safe_int(cur.get("driver_plans")))
            online = float(_safe_int(out.get("online")))
            if plans > 0 and online > 0:
                pn += online
                pd += plans
    if pd > 12:
        MEM["plan_conversion"] = _clamp(pn / pd, 0.35, 1.15)
    MEM["last_fit_day"] = max(MEM["records"]) if MEM["records"] else 0


def _same_week_baseline(day, key, today_s):
    if not MEM or day < 1:
        return None
    rec = MEM["records"].get(day, {}).get(key)
    if not rec:
        return None
    out = rec.get("out") or {}
    cur = rec.get("cur") or {}
    C = _safe_int(out.get("completed"))
    if C <= 0:
        return None
    fc, nc, fb, nb = _action_faces(rec.get("action"))
    tight = _record_context(rec)
    actual = rec.get("actual") or cur
    g, _, _ = _pred_g(MEM["kc"], MEM["kb"], fc, nc, fb, nb, actual, tight)
    try:
        old_s = float(cur.get("search_index", 100))
        ds = _clamp(_log(max(1.0, today_s) / max(1.0, old_s)), -0.8, 0.8)
    except Exception:
        ds = 0.0
    return C / math.exp(g) * math.exp(0.40 * ds)


def _notice_demand(row):
    notice = row.get("notice", "routine") if row else "routine"
    zone = row.get("zone", "") if row else ""
    if notice == "rail_arrivals":
        return 1.30 if zone == "hub" else 1.06
    if notice == "metro_service_change":
        return 1.12
    if notice == "roadworks":
        return 0.96
    return 1.0


def _baselines(obs, row, key):
    r = int(obs.get("round", 1))
    prev_obs = MEM["observations"].get(r - 1)
    prev_row = _board_map(prev_obs).get(key) if prev_obs else None
    ext = _external_log_adjust(row, prev_row)
    recent_c = max(0, _safe_int(row.get("recent_completed")))
    recent_r = max(1, _safe_int(row.get("recent_requests"), 100))
    recent_o = max(1, _safe_int(row.get("recent_online"), 30))

    gprev = 0.0
    prev_act = _action_at(r - 1, key)
    if prev_act:
        fc, nc, fb, nb = _action_faces(prev_act)
        gprev, _, _ = _pred_g(MEM["kc"], MEM["kb"], fc, nc, fb, nb, row)
    c_anchor = recent_c / math.exp(_clamp(gprev, 0.0, 0.55))
    c0 = c_anchor * math.exp(ext)

    if r >= 8:
        try:
            today_s = float(row.get("search_index", 100))
        except Exception:
            today_s = 100.0
        wc = _same_week_baseline(r - 7, key, today_s)
        if wc is not None and wc > 0:
            c0 = 0.70 * c0 + 0.30 * wc
    nt = _notice_demand(row)
    nprior = _notice_demand(prev_row) if prev_row else 1.0
    c0 *= (nt / max(0.5, nprior)) ** 0.65
    if c0 <= 0:
        c0 = max(1.0, float(recent_c))
    c0 = _clamp(c0, 0.15 * max(1.0, recent_c), 5.0 * max(1.0, recent_c))

    # Request and online baselines are used only to size application counts and
    # coverage.  They need not be as precise as the completion baseline.
    rgprev = 0.0
    if prev_act:
        fc, nc, fb, nb = _action_faces(prev_act)
        if fc:
            _, xc, _ = _pred_g(MEM["kc"], MEM["kb"], fc, nc, 0, 0, row)
            rgprev = _clamp(MEM["kc"] * xc, 0.0, 0.40)
    try:
        ds = _log(max(1.0, float(row.get("search_index", 100))) /
                  max(1.0, float(prev_row.get("search_index", 100)))) if prev_row else 0.0
    except Exception:
        ds = 0.0
    r0 = recent_r / math.exp(rgprev) * math.exp(_clamp(0.60 * ds, -0.40, 0.40))
    r0 *= (nt / max(0.5, nprior)) ** 0.80
    r0 = max(20.0, min(60000.0, r0))

    plans_today = _safe_int(row.get("driver_plans"), 0)
    if plans_today > 0:
        o0 = plans_today * MEM.get("plan_conversion", 0.85)
    else:
        o0 = float(recent_o)
    o0 = max(10.0, min(6000.0, o0))
    return c0, r0, o0


def _candidate(fc, fb, uc, ub, c0, r0, o0, tight, day, pc, pb):
    if fc <= 0:
        nc = 0
        uc = 0.0
    else:
        nc = max(1, int(math.ceil(r0 * uc * 1.15)))
    if fb <= 0:
        nb = 0
        ub = 0.0
    else:
        nb = max(1, int(math.ceil(o0 * ub * 1.15)))
    covc = _coverage(nc, r0)
    covb = _coverage(nb, o0)
    mc, mb = _context_multipliers(tight)
    xc = covc * _h(fc) * mc if fc else 0.0
    xb = covb * _h(fb) * mb if fb else 0.0
    g = _clamp(MEM["kc"] * xc + MEM["kb"] * xb, 0.0, 0.55)
    c1 = c0 * math.exp(g)
    # Bonuses can restore rides that the multiplicative completion model
    # cannot represent when the baseline is nearly zero because of shortages.
    gb = MEM["kb"] * xb if fb else 0.0
    unmet = max(0.0, r0 - c0)
    if fb and unmet > 0:
        recovery = 0.60 * unmet * (1.0 - math.exp(-max(0.0, gb)))
        c1 += recovery * math.exp(MEM["kc"] * xc)
        cap1 = max(c0 * math.exp(g), 0.985 * r0 * math.exp(MEM["kc"] * xc))
        c1 = min(c1, cap1)
    inc = max(0.0, c1 - c0)
    face_redeem = _clamp((max(fc, 1) / 240.0) ** 0.10, 0.85, 1.20) if fc else 1.0
    qc = min(float(nc), c1 * covc * pc * face_redeem) if fc else 0.0
    # A driver can sometimes complete more than one rewarded trip.  The learned
    # pb ratio and a conservative multiple of approved notifications allow it.
    qb = min(float(nb), c1 * covb * pb) if fb else 0.0
    if fc:
        bi = 0 if fc <= 150 else (1 if fc <= 300 else 2)
        rate_c = MEM.get("pc_bands", [pc, pc, pc])[bi]
        qc = min(float(nc), c1 * covc * rate_c)
    if fb:
        bi = 0 if fb <= 150 else (1 if fb <= 300 else 2)
        rate_b = MEM.get("pb_bands", [pb, pb, pb])[bi]
        qb = min(float(nb), c1 * covb * rate_b)
    cost = fc * qc + fb * qb
    app = fc * nc + fb * nb
    discount = 1.0
    net = 700.0 * inc * discount - 1.04 * cost
    return {
        "fc": int(fc), "nc": int(nc), "fb": int(fb), "nb": int(nb),
        "covc": covc, "covb": covb, "c1": c1, "inc": inc,
        "qc": qc, "qb": qb, "cost": cost, "app": app,
        "net": net,
    }


def _face_list(day):
    if day <= 4:
        vals = (60, 120, 180, 240, 300, 380)
    elif day <= 8:
        vals = (60, 120, 180, 240, 300, 380, 460, 550)
    else:
        vals = (60, 100, 150, 200, 250, 300, 360, 430, 500, 600, 750, 900)
    return vals


def _options(day):
    faces = _face_list(day)
    ans_c = [(0, 0.0)] + [(f, u) for f in faces for u in (0.50, 1.0)]
    ans_b = [(0, 0.0)] + [(f, u) for f in faces for u in (0.50, 1.0)]
    return ans_c, ans_b


def _best_for_shadow(cands, shadow):
    best = None
    best_score = 0.0  # no activity has score zero
    for cand in cands:
        score = cand["net"] - shadow * cand["cost"]
        if score > best_score + 1e-9:
            best_score = score
            best = cand
    return best


def _choose_model_actions(obs, contexts, daily_cap):
    day = int(obs.get("round", 1))
    ans_c, ans_b = _options(day)
    per_cell = {}
    for key in KEYS:
        ctx = contexts[key]
        c0, r0, o0, tight = ctx
        cands = []
        for fc, uc in ans_c:
            for fb, ub in ans_b:
                if fc and fb and uc < 1.0 and ub < 1.0:
                    continue
                cands.append(_candidate(fc, fb, uc, ub, c0, r0, o0, tight,
                                         day, MEM["pc"], MEM["pb"]))
        per_cell[key] = cands

    # lambda is the shadow price of the day's self-imposed incentive pacing
    # constraint.  At zero budget pressure we simply maximize expected net.
    chosen = {}
    total_cost = 0.0
    for key in KEYS:
        cand = _best_for_shadow(per_cell[key], 0.0)
        if cand is not None:
            chosen[key] = cand
            total_cost += cand["cost"]
    if total_cost <= daily_cap:
        return chosen

    lo, hi = 0.0, 20.0
    best_feasible = None
    best_value = -1e100
    for _ in range(22):
        mid = 0.5 * (lo + hi)
        trial = {}
        cost = 0.0
        value = 0.0
        for key in KEYS:
            cand = _best_for_shadow(per_cell[key], mid)
            if cand is not None:
                trial[key] = cand
                cost += cand["cost"]
                value += cand["net"]
        if cost <= daily_cap:
            hi = mid
            if value > best_value:
                best_value = value
                best_feasible = trial
        else:
            lo = mid
    if best_feasible is None:
        # Very conservative fallback: highest expected net-per-cost action only.
        trial = {}
        cost = 0.0
        ranked = []
        for key, cands in per_cell.items():
            for cand in cands:
                if cand["cost"] > 1:
                    ranked.append((cand["net"] / cand["cost"], key, cand))
        ranked.sort(key=lambda x: x[0], reverse=True)
        for ratio, key, cand in ranked:
            if key in trial:
                continue
            if cost + cand["cost"] <= daily_cap:
                trial[key] = cand
                cost += cand["cost"]
        return trial
    return best_feasible


def _forced_candidate(kind, level, c0, r0, o0, tight, day):
    if kind == "control":
        return _candidate(0, 0, 0, 0, c0, r0, o0, tight, day, MEM["pc"], MEM["pb"])
    if kind == "coupon":
        faces = (100, 200, 300)
        f = faces[level % 3]
        return _candidate(f, 0, 1.0, 0.0, c0, r0, o0, tight, day,
                          MEM["pc"], MEM["pb"])
    faces = (150, 300, 450)
    f = faces[level % 3]
    return _candidate(0, f, 0.0, 1.0, c0, r0, o0, tight, day,
                      MEM["pc"], MEM["pb"])


def _apply_application_cap(chosen, available, incentive_balance):
    """Shrink integer counts, never faces, if application commitments are high."""
    cap = max(0, min(_safe_int(available), _safe_int(incentive_balance)))
    app = 0
    for cand in chosen.values():
        app += int(cand["fc"]) * int(cand["nc"])
        app += int(cand["fb"]) * int(cand["nb"])
    if app <= cap:
        return chosen
    if app <= 0 or cap <= 0:
        return {}
    scale = float(cap) / float(app)
    ans = {}
    for key, cand in chosen.items():
        nc = int(math.floor(int(cand["nc"]) * scale)) if cand["fc"] else 0
        nb = int(math.floor(int(cand["nb"]) * scale)) if cand["fb"] else 0
        if nc <= 0 and nb <= 0:
            continue
        new = dict(cand)
        new["nc"] = nc
        new["nb"] = nb
        new["app"] = int(cand["fc"]) * nc + int(cand["fb"]) * nb
        ans[key] = new
    if not ans and cap > 0:
        cheapest = None
        for key, cand in chosen.items():
            for kind, face in (("c", cand["fc"]), ("b", cand["fb"])):
                if face > 0 and face <= cap:
                    if cheapest is None or face < cheapest[0]:
                        cheapest = (face, key, kind, cand)
        if cheapest is not None:
            face, key, kind, cand = cheapest
            new = dict(cand)
            new["nc"] = 1 if kind == "c" else 0
            new["nb"] = 1 if kind == "b" else 0
            ans[key] = new
    return ans


def _to_action(chosen):
    offers = []
    for slot, zone in KEYS:
        cand = chosen.get((slot, zone))
        if not cand:
            continue
        fc, nc = int(cand["fc"]), int(cand["nc"])
        fb, nb = int(cand["fb"]), int(cand["nb"])
        if fc <= 0 or nc <= 0:
            fc = nc = 0
        if fb <= 0 or nb <= 0:
            fb = nb = 0
        if not ((fc and nc) or (fb and nb)):
            continue
        row = {"zone": zone, "slot": slot}
        if fc and nc:
            row["coupon_fen"] = fc
            row["coupon_count"] = nc
        if fb and nb:
            row["bonus_fen"] = fb
            row["bonus_count"] = nb
        offers.append(row)
    return {"offers": offers}


def _remember_action(day, action):
    MEM["actions"][day] = _action_map(action)
    MEM["chosen"][day] = action


def _decide(observation):
    """Return one valid Action for the current opening observation."""
    global MEM
    obs = observation if isinstance(observation, dict) else {}
    day = _safe_int(obs.get("round"), 1)
    if day <= 0:
        day = 1
    if MEM is None or (day == 1 and MEM.get("started")):
        MEM = _empty_mem()
    if MEM is None:
        MEM = _empty_mem()
    MEM["started"] = True

    # Ingest the latest receipt before fitting.  _build_records uses the saved
    # opening board and the exact action from the preceding decision.
    _build_records(obs)
    if MEM["records"]:
        _fit_response()

    boards = _board_map(obs)
    receipt_map = _receipt_map(obs.get("last_receipt"))
    contexts = {}
    for key in KEYS:
        row = boards.get(key, {})
        tight = _tight_from_recent(row, receipt_map.get(key))
        c0, r0, o0 = _baselines(obs, row, key)
        contexts[key] = (c0, r0, o0, tight)

    balance = max(0, _safe_int(obs.get("incentive_balance_fen"), 0))
    days_left = max(1, _safe_int(obs.get("rounds"), 14) - day + 1)
    base_allowance = float(balance) / float(days_left)
    if days_left <= 2:
        daily_cap = float(balance)
    else:
        factor = 1.45 if day <= 10 else 1.70
        daily_cap = min(float(balance), factor * base_allowance)
        # A small absolute experiments budget is useful while the response is
        # unknown, but never exceeds the actual remaining balance.
        if day <= 5:
            daily_cap = max(daily_cap, min(float(balance), 350000.0))
        daily_cap = min(daily_cap, float(balance))

    chosen = {}
    if day <= 3:
        # Balanced within-slot Latin square: each slot has one control, one
        # coupon-only cell and one bonus-only cell.  Roles rotate daily; face
        # levels rotate across slots and days.
        for slot in SLOTS:
            si = SI[slot]
            for zone in ZONES:
                zi = ZI[zone]
                key = (slot, zone)
                role = (zi + si + day - 1) % 3
                c0, r0, o0, tight = contexts[key]
                if role == 0:
                    kind = "control"
                elif role == 1:
                    kind = "coupon"
                else:
                    kind = "bonus"
                level = (2 * si + zi + day - 1) % 3
                cand = _forced_candidate(kind, level, c0, r0, o0, tight, day)
                if kind != "control":
                    chosen[key] = cand
        # If expected redemptions are exceptionally large, scale experimental
        # counts proportionally rather than exceeding the pacing allowance.
        total_cost = sum(c["cost"] for c in chosen.values())
        if total_cost > daily_cap and total_cost > 0:
            factor = _clamp(daily_cap / total_cost, 0.05, 1.0)
            shrunk = {}
            for key, cand in chosen.items():
                c0, r0, o0, tight = contexts[key]
                fc, fb = cand["fc"], cand["fb"]
                if fc:
                    nc = max(1, int(cand["nc"] * factor))
                    ub = _coverage(nc, r0)
                    new = _candidate(fc, 0, ub, 0.0, c0, r0, o0, tight,
                                     day, MEM["pc"], MEM["pb"])
                else:
                    nb = max(1, int(cand["nb"] * factor))
                    ub = _coverage(nb, o0)
                    new = _candidate(0, fb, 0.0, ub, c0, r0, o0, tight,
                                     day, MEM["pc"], MEM["pb"])
                shrunk[key] = new
            chosen = shrunk
    else:
        chosen = _choose_model_actions(obs, contexts, daily_cap)
        if 4 <= day <= 8:
            # Each slot has one coupon-only and one bonus-only cell; the third
            # remains flexible.  Rotating zones prevents fixed-zone confounding.
            for slot in SLOTS:
                shift = day % 3
                order = ZONES[shift:] + ZONES[:shift]
                for j, zone in enumerate(order[:2]):
                    key = (slot, zone)
                    c0, r0, o0, tight = contexts[key]
                    old = chosen.get(key)
                    if j == 0:
                        face = old.get("fc", 0) if old else 0
                        if face <= 0:
                            face = 200
                        chosen[key] = _candidate(
                            face, 0, 1.0, 0.0, c0, r0, o0, tight,
                            day, MEM["pc"], MEM["pb"])
                    else:
                        face = old.get("fb", 0) if old else 0
                        if face <= 0:
                            face = 250
                        chosen[key] = _candidate(
                            0, face, 0.0, 1.0, c0, r0, o0, tight,
                            day, MEM["pc"], MEM["pb"])

    chosen = _apply_application_cap(
        chosen, obs.get("available_fen", 0),
        obs.get("incentive_balance_fen", 0))
    action = _to_action(chosen)
    MEM["observations"][day] = obs
    MEM["last_day"] = day
    _remember_action(day, action)
    return action


def decide(observation):
    """Fail safe to a legal no-activity action on unexpected bad data."""
    try:
        return _decide(observation)
    except Exception:
        return {"offers": []}
