"""Adaptive two-sided incentive policy for the 14-day city pilot.

Pure standard library.  One process = one independent market; decide() is
called once for each opening observation (rounds 1..14).
"""
from __future__ import annotations

import math

WEEKDAYS = 14
ZONES = ("residential", "business", "hub")
SLOTS = ("morning", "midday", "evening")
CELLS = tuple((z, s) for s in SLOTS for z in ZONES)
CONTRIB = 700.0  # fen per completed order
MAX_COUPON = 3200

ST = {
    "initialized": False,
    "last_round": 0,
    "last_action": None,
    "last_obs": None,
    "cells": {},
    "history": [],
    "cap_per_online": 1.8,
    "match_eff": 0.95,
    "cancel_rate": 0.10,
    "reach_c": 0.80,
    "reach_b": 0.85,
    "redeem_c": 0.70,
    "payout_b": 0.80,
    "bonus_per_trip": False,
    "lift_c_mult": 1.0,
    "lift_b_mult": 1.0,
    "roi_ema": 1.25,
    "spend_rate_ema": 0.50,
    "days_seen": 0,
}


def _i(x, default=0):
    try:
        v = int(x)
    except Exception:
        return default
    return v if v >= 0 else default


def _f(x, default=0.0):
    try:
        return float(x)
    except Exception:
        return default


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _median(vals):
    if not vals:
        return None
    a = sorted(vals)
    n = len(a)
    return a[n // 2] if n % 2 else 0.5 * (a[n // 2 - 1] + a[n // 2])


def _notice_factor(notice, zone):
    n = str(notice or "routine")
    if n == "rail_arrivals":
        return 1.18 if zone == "hub" else 1.02
    if n == "metro_service_change":
        return 0.92 if zone == "hub" else 1.04
    if n == "roadworks":
        return 0.88
    return 1.0


def _rival_demand_factor(rival_coupon_fen):
    return 1.0 / (1.0 + 0.10 * max(0.0, rival_coupon_fen) / 1000.0)


def _rival_bonus_factor(rival_bonus_fen):
    return 1.0 / (1.0 + 0.15 * max(0.0, rival_bonus_fen) / 1000.0)


def _prior_lift(face, rival, kind):
    """Prior incremental requests/online drivers per reached offer."""
    if face <= 0:
        return 0.0
    if kind == "coupon":
        base = 0.45 * (face / 500.0) ** 0.80
    else:
        base = 0.38 * (face / 500.0) ** 0.80
    if rival > face:
        base *= max(0.25, 1.0 - 0.00035 * (rival - face))
    elif rival < face:
        base *= 1.0 + 0.00010 * (face - rival)
    return _clamp(base, 0.0, 1.3)


def _match(req, online, cap_per_online, match_eff, cancel_rate):
    """Return (completed, unmatched, cancelled)."""
    if req <= 0 or online <= 0:
        return 0.0, max(0.0, req), 0.0
    cap = max(0.0, cap_per_online * online)
    matched = min(req, cap) * match_eff
    matched = min(matched, req)
    matched = max(0.0, matched)
    completed = matched * (1.0 - cancel_rate)
    cancelled = matched * cancel_rate
    unmatched = max(0.0, req - matched)
    return completed, unmatched, cancelled


def _row_by_key(obs):
    out = {}
    for row in obs.get("board") or []:
        z, s = row.get("zone"), row.get("slot")
        if (z, s) in CELLS and (z, s) not in out:
            out[(z, s)] = row
    return out


def _init_state(obs):
    board = _row_by_key(obs)
    cells = {}
    cap_vals = []
    cancel_vals = []
    for key in CELLS:
        row = board.get(key)
        if row is None:
            row = {"zone": key[0], "slot": key[1], "recent_requests": 80,
                   "recent_completed": 60, "recent_online": 40,
                   "recent_cancelled": 3, "search_index": 100,
                   "driver_plans": 40, "rival_coupon_fen": 500,
                   "rival_bonus_fen": 300, "notice": "routine"}
        req = _i(row.get("recent_requests"))
        comp = _i(row.get("recent_completed"))
        online = _i(row.get("recent_online"))
        cancel = _i(row.get("recent_cancelled"))
        plans = _i(row.get("driver_plans"))
        si = _i(row.get("search_index"), 100) / 100.0
        rc = _i(row.get("rival_coupon_fen"))
        rb = _i(row.get("rival_bonus_fen"))

        if req > 0:
            d = float(req)
        elif comp > 0:
            d = comp * 1.25
        else:
            d = max(25.0, 80.0 * si)
        d *= (0.80 + 0.20 * si)
        d *= _notice_factor(row.get("notice"), row.get("zone"))
        d *= _rival_demand_factor(rc)
        d = max(5.0, d)

        if online > 0:
            o = float(online)
        elif plans > 0:
            o = max(3.0, plans * 0.60)
        else:
            o = 12.0
        if plans > 0:
            o = 0.80 * o + 0.20 * max(1.0, plans * 0.60)
        o *= _rival_bonus_factor(rb)
        o = max(2.0, o)

        pool_c = max(15.0, d * 1.6, float(_i(row.get("recent_requests"))) * 1.2)
        pool_b = max(10.0, o * 2.2, plans * 0.8, online * 1.5)
        cells[key] = {
            "base_d": d, "base_o": o,
            "pool_c": pool_c, "pool_b": pool_b,
            "prev_row": dict(row),
            "prev_offer": {},
            "prev_receipt": None,
        }
        if online > 0:
            cap_vals.append((comp + cancel) / float(online))
        if comp + cancel > 0:
            cancel_vals.append(cancel / float(comp + cancel))

    med_cap = _median(cap_vals)
    if med_cap is not None:
        ST["cap_per_online"] = _clamp(med_cap, 0.8, 4.0)
    med_cancel = _median(cancel_vals)
    if med_cancel is not None:
        ST["cancel_rate"] = _clamp(med_cancel, 0.0, 0.45)
    ST["cells"] = cells
    ST["initialized"] = True
    ST["days_seen"] = 0


def _offer_for_action(action, key):
    for off in (action or {}).get("offers") or []:
        if (off.get("zone"), off.get("slot")) == key:
            return off
    return {}


def _update_from_receipt(obs):
    rec = obs.get("last_receipt")
    if not isinstance(rec, dict):
        return
    prev_action = ST.get("last_action") or {}
    prev_obs = ST.get("last_obs") or {}
    prev_board = _row_by_key(prev_obs)
    rec_cells = {(c.get("zone"), c.get("slot")): c for c in rec.get("cells") or []}
    prev_rows = {}
    for key, st in ST["cells"].items():
        prev_rows[key] = st.get("prev_row") or prev_board.get(key) or {}

    # Collect calibration observations before mutating baselines.
    lift_c_ratios = []
    lift_b_ratios = []
    reach_c_ratios = []
    reach_b_ratios = []
    redeem_c_ratios = []
    payout_b_ratios = []
    cap_obs = []
    match_ratios = []
    cancel_ratios = []
    total_application = 0.0
    total_actual_incentive = float(_i(rec.get("coupon_cost_fen")) + _i(rec.get("bonus_cost_fen")))
    baseline_completed_sum = 0.0

    for key, st in ST["cells"].items():
        rc = rec_cells.get(key)
        if not rc:
            continue
        row = prev_rows[key]
        off = _offer_for_action(prev_action, key)
        cf = _i(off.get("coupon_fen")); cc = _i(off.get("coupon_count"))
        bf = _i(off.get("bonus_fen")); bc = _i(off.get("bonus_count"))
        requests = float(_i(rc.get("requests")))
        online = float(_i(rc.get("online")))
        completed = float(_i(rc.get("completed")))
        unmatched = float(_i(rc.get("unmatched")))
        cancelled = float(_i(rc.get("cancelled")))
        c_appr = _i(rc.get("coupon_approved")); c_reach = _i(rc.get("coupon_reached"))
        c_cnt = _i(rc.get("coupon_count"))
        b_appr = _i(rc.get("bonus_approved")); b_reach = _i(rc.get("bonus_reached"))
        b_cnt = _i(rc.get("bonus_count"))

        base_d_old = float(st.get("base_d", max(1.0, requests)))
        base_o_old = float(st.get("base_o", max(1.0, online)))
        rival_c = _i(row.get("rival_coupon_fen"))
        rival_b = _i(row.get("rival_bonus_fen"))

        pred_lift_c = c_reach * _prior_lift(cf, rival_c, "coupon") * ST["lift_c_mult"]
        pred_lift_b = b_reach * _prior_lift(bf, rival_b, "bonus") * ST["lift_b_mult"]
        obs_lift_c = requests - base_d_old
        obs_lift_b = online - base_o_old
        if c_reach >= 5 and pred_lift_c > 1.0:
            lift_c_ratios.append(max(0.0, obs_lift_c) / pred_lift_c)
        if b_reach >= 5 and pred_lift_b > 0.5:
            lift_b_ratios.append(max(0.0, obs_lift_b) / pred_lift_b)

        if c_appr > 0 and c_reach > 0:
            reach_c_ratios.append(_clamp(c_reach / float(c_appr), 0.05, 1.0))
        if b_appr > 0 and b_reach > 0:
            reach_b_ratios.append(_clamp(b_reach / float(b_appr), 0.05, 1.0))
        if c_reach > 0:
            redeem_c_ratios.append(_clamp(c_cnt / float(c_reach), 0.03, 1.0))
        if b_reach > 0:
            payout_b_ratios.append(_clamp(b_cnt / float(b_reach), 0.03, 1.0))

        if online > 0:
            actual_matched = completed + cancelled
            if unmatched > 1.0:
                cap_obs.append(_clamp(actual_matched / online, 0.3, 6.0))
                pred_matched = max(1.0, ST["cap_per_online"] * online)
                match_ratios.append(_clamp(actual_matched / pred_matched, 0.3, 1.0))
            else:
                lb = actual_matched / online
                if lb > ST["cap_per_online"]:
                    cap_obs.append(min(6.0, lb * 1.15))
            if actual_matched > 0:
                cancel_ratios.append(_clamp(cancelled / actual_matched, 0.0, 0.5))

        # Updated baseline at last day's external conditions, after removing
        # estimated incentive lift.  Smooth heavily against model drift.
        base_d_obs = max(1.0, requests - pred_lift_c)
        base_o_obs = max(0.5, online - pred_lift_b)
        st["base_d"] = 0.55 * base_d_old + 0.45 * base_d_obs
        st["base_o"] = 0.55 * base_o_old + 0.45 * base_o_obs

        # Pools and last-day records.
        st["pool_c"] = max(st.get("pool_c", 10.0), c_reach * 1.15, st["base_d"] * 1.15)
        st["pool_b"] = max(st.get("pool_b", 10.0), b_reach * 1.15,
                           st["base_o"] * 1.8, _i(row.get("driver_plans")) * 0.7)
        st["prev_receipt"] = rc
        st["prev_offer"] = dict(off)
        total_application += cf * cc + bf * bc

        # baseline completed at last day's conditions
        bcomp, _, _ = _match(st["base_d"], st["base_o"], ST["cap_per_online"],
                             ST["match_eff"], ST["cancel_rate"])
        baseline_completed_sum += bcomp

    # Update global parameters with robust medians / EMAs.
    if cap_obs:
        v = _median(cap_obs)
        ST["cap_per_online"] = _clamp(0.70 * ST["cap_per_online"] + 0.30 * v, 0.8, 5.0)
    if match_ratios:
        v = _median(match_ratios)
        ST["match_eff"] = _clamp(0.75 * ST["match_eff"] + 0.25 * v, 0.55, 1.0)
    if cancel_ratios:
        v = _median(cancel_ratios)
        ST["cancel_rate"] = _clamp(0.75 * ST["cancel_rate"] + 0.25 * v, 0.0, 0.45)
    if reach_c_ratios:
        v = _median(reach_c_ratios)
        ST["reach_c"] = _clamp(0.70 * ST["reach_c"] + 0.30 * v, 0.10, 1.0)
    if reach_b_ratios:
        v = _median(reach_b_ratios)
        ST["reach_b"] = _clamp(0.70 * ST["reach_b"] + 0.30 * v, 0.10, 1.0)
    if redeem_c_ratios:
        v = _median(redeem_c_ratios)
        ST["redeem_c"] = _clamp(0.65 * ST["redeem_c"] + 0.35 * v, 0.05, 1.0)
    if payout_b_ratios:
        v = _median(payout_b_ratios)
        ST["payout_b"] = _clamp(0.65 * ST["payout_b"] + 0.35 * v, 0.05, 1.0)
    if lift_c_ratios:
        v = _median(lift_c_ratios)
        ST["lift_c_mult"] = _clamp(0.55 * ST["lift_c_mult"] + 0.45 * v, 0.15, 2.5)
    if lift_b_ratios:
        v = _median(lift_b_ratios)
        ST["lift_b_mult"] = _clamp(0.55 * ST["lift_b_mult"] + 0.45 * v, 0.15, 2.5)
    if total_application > 0:
        sr = _clamp(total_actual_incentive / total_application, 0.05, 1.0)
        ST["spend_rate_ema"] = _clamp(0.70 * ST["spend_rate_ema"] + 0.30 * sr, 0.10, 0.95)

    actual_completed_total = float(_i(rec.get("completed")))
    inc_est = max(0.0, actual_completed_total - baseline_completed_sum)
    if total_actual_incentive > 0:
        roi = _clamp(CONTRIB * inc_est / total_actual_incentive, 0.0, 5.0)
        ST["roi_ema"] = _clamp(0.70 * ST["roi_ema"] + 0.30 * roi, 0.0, 5.0)
    ST["days_seen"] += 1

    # Now carry each cell's baseline forward to the new day's external conditions.
    cur_board = _row_by_key(obs)
    for key, st in ST["cells"].items():
        cur = cur_board.get(key)
        prev = st.get("prev_row") or {}
        if cur is None:
            cur = prev
        cur_si = max(0.1, _i(cur.get("search_index"), 100) / 100.0)
        prev_si = max(0.1, _i(prev.get("search_index"), 100) / 100.0)
        search_ratio = _clamp((cur_si / prev_si) ** 0.70, 0.5, 2.0)
        n_ratio = _clamp(_notice_factor(cur.get("notice"), key[0]) /
                         max(0.5, _notice_factor(prev.get("notice"), key[0])), 0.6, 1.6)
        rc_cur = _i(cur.get("rival_coupon_fen")); rc_prev = _i(prev.get("rival_coupon_fen"))
        rd_ratio = _clamp(_rival_demand_factor(rc_cur) /
                          max(0.2, _rival_demand_factor(rc_prev)), 0.6, 1.5)
        st["base_d"] = max(1.0, st["base_d"] * search_ratio * n_ratio * rd_ratio)

        plans_cur = max(1, _i(cur.get("driver_plans")))
        plans_prev = max(1, _i(prev.get("driver_plans")))
        plan_ratio = _clamp((plans_cur / float(plans_prev)) ** 0.50, 0.5, 2.0)
        rb_cur = _i(cur.get("rival_bonus_fen")); rb_prev = _i(prev.get("rival_bonus_fen"))
        rb_ratio = _clamp(_rival_bonus_factor(rb_cur) /
                          max(0.2, _rival_bonus_factor(rb_prev)), 0.6, 1.5)
        st["base_o"] = max(0.5, st["base_o"] * plan_ratio * rb_ratio)
        st["prev_row"] = dict(cur)


def _probe_action(obs):
    rows = _row_by_key(obs)
    offers = []
    avail = _i(obs.get("available_fen"))
    bal = _i(obs.get("incentive_balance_fen"))
    cap = max(0, min(avail, bal, 20000))
    for idx, key in enumerate(CELLS):
        off = {"zone": key[0], "slot": key[1]}
        mode = idx % 3
        cost = 0
        if mode in (0, 2):
            off["coupon_fen"] = 100
            off["coupon_count"] = 10
            cost += 1000
        if mode in (1, 2):
            off["bonus_fen"] = 100
            off["bonus_count"] = 10
            cost += 1000
        if cost > 0 and cost <= cap:
            offers.append(off)
            cap -= cost
        if cap <= 0:
            break
    return {"offers": offers}


def _day2_action(obs):
    rows = _row_by_key(obs)
    avail = _i(obs.get("available_fen"))
    bal = _i(obs.get("incentive_balance_fen"))
    max_app = max(0, min(avail, bal, 800000))
    if max_app <= 0:
        return {"offers": []}
    raw = []
    for idx, key in enumerate(CELLS):
        row = rows.get(key, {})
        st = ST["cells"].get(key, {})
        pc = max(10.0, st.get("pool_c", 50.0))
        pb = max(8.0, st.get("pool_b", 40.0))
        cf = cc = bf = bc = 0
        m = idx % 9
        if m == 0:
            cf, cc = 500, max(1, int(pc * 0.20))
        elif m == 1:
            cf, cc = 300, max(1, int(pc * 0.30))
        elif m == 2:
            bf, bc = 500, max(1, int(pb * 0.20))
        elif m == 3:
            bf, bc = 300, max(1, int(pb * 0.30))
        elif m == 4:
            cf, cc = 400, max(1, int(pc * 0.15))
            bf, bc = 400, max(1, int(pb * 0.15))
        elif m == 5:
            cf, cc = 700, max(1, int(pc * 0.15))
        elif m == 6:
            bf, bc = 700, max(1, int(pb * 0.15))
        elif m == 7:
            cf, cc = 300, max(1, int(pc * 0.20))
            bf, bc = 300, max(1, int(pb * 0.20))
        if cf * cc + bf * bc > 0:
            raw.append([key, cf, cc, bf, bc])
    total = sum(x[1] * x[2] + x[3] * x[4] for x in raw)
    if total > max_app and total > 0:
        fac = max_app / float(total)
        for x in raw:
            x[2] = int(math.floor(x[2] * fac))
            x[4] = int(math.floor(x[4] * fac))
    offers = []
    spent = 0
    for key, cf, cc, bf, bc in raw:
        cost = cf * cc + bf * bc
        if cost <= 0 or spent + cost > max_app:
            continue
        off = {"zone": key[0], "slot": key[1]}
        if cf > 0 and cc > 0:
            off["coupon_fen"] = int(cf); off["coupon_count"] = int(cc)
        if bf > 0 and bc > 0:
            off["bonus_fen"] = int(bf); off["bonus_count"] = int(bc)
        offers.append(off); spent += cost
    return {"offers": offers}


def _daily_budget(obs):
    avail = _i(obs.get("available_fen"))
    bal = _i(obs.get("incentive_balance_fen"))
    rnd = _i(obs.get("round"), 1)
    rounds = max(1, _i(obs.get("rounds"), WEEKDAYS))
    left = max(1, rounds - rnd + 1)
    cash_cap = int(avail * 0.85)
    if rnd == 1:
        return min(cash_cap, bal, 20000)
    if rnd == 2:
        return min(cash_cap, bal, 800000)
    base_actual = bal / float(left)
    roi = ST.get("roi_ema", 1.2)
    if roi < 0.8:
        factor = 0.15
    elif roi < 1.1:
        factor = 0.40
    elif roi < 1.5:
        factor = 0.80
    elif roi < 2.0:
        factor = 1.10
    else:
        factor = 1.35
    if rnd == rounds:
        factor = max(factor, 1.5) if roi > 1.0 else 0.20
    desired_actual = base_actual * factor
    sr = max(0.15, min(0.90, ST.get("spend_rate_ema", 0.5)))
    b = int(desired_actual / sr)
    if rnd <= 5:
        b = max(b, 60000)
    return max(0, min(b, cash_cap, bal))


def _cell_frontier(row, st, global_budget):
    base_d = float(st.get("base_d", 50.0))
    base_o = float(st.get("base_o", 30.0))
    pool_c = max(10.0, float(st.get("pool_c", base_d * 1.5)))
    pool_b = max(8.0, float(st.get("pool_b", base_o * 2.0)), _i(row.get("driver_plans")) * 0.7)
    rc = _i(row.get("rival_coupon_fen"))
    rb = _i(row.get("rival_bonus_fen"))
    cap_po = ST["cap_per_online"]
    me = ST["match_eff"]
    cr = ST["cancel_rate"]
    reach_c = ST["reach_c"]
    reach_b = ST["reach_b"]
    redeem_c = ST["redeem_c"]
    payout_b = ST["payout_b"]
    lcm = ST["lift_c_mult"]
    lbm = ST["lift_b_mult"]
    base_comp, _, _ = _match(base_d, base_o, cap_po, me, cr)

    c_faces = sorted(set([0, 100, 200, 300, 400, 500, 600, 700] +
                         ([min(700, rc)] if 0 < rc <= 700 else [])))
    b_faces = sorted(set([0, 100, 200, 300, 400, 500, 600, 700] +
                         ([min(700, rb)] if 0 < rb <= 700 else [])))
    if (not ST["bonus_per_trip"]) and ST["roi_ema"] > 1.2 and cap_po * me * (1 - cr) >= 2.0:
        b_faces = sorted(set(b_faces + [900, 1200]))
    fracs = [0.0, 0.08, 0.15, 0.25, 0.35, 0.50, 0.70, 0.90, 1.0]
    opts = [(0.0, 0.0, 0, 0, 0, 0)]  # cost, value, cf, cc, bf, bc
    for cf in c_faces:
        c_counts = [0] if cf == 0 else sorted(set([max(1, int(round(pool_c * fr))) for fr in fracs[1:]]))
        for bf in b_faces:
            if cf == 0 and bf == 0:
                continue
            b_counts = [0] if bf == 0 else sorted(set([max(1, int(round(pool_b * fr))) for fr in fracs[1:]]))
            for cc in c_counts:
                for bc in b_counts:
                    if cc == 0 and bc == 0:
                        continue
                    cost = cf * cc + bf * bc
                    if cost > global_budget or cost <= 0:
                        continue
                    r_c = min(cc, pool_c) * reach_c if cf > 0 else 0.0
                    r_b = min(bc, pool_b) * reach_b if bf > 0 else 0.0
                    dq = r_c * _prior_lift(cf, rc, "coupon") * lcm
                    do = r_b * _prior_lift(bf, rb, "bonus") * lbm
                    req = base_d + dq
                    on = base_o + do
                    comp, _, _ = _match(req, on, cap_po, me, cr)
                    inc = max(0.0, comp - base_comp)
                    c_cnt = min(r_c * redeem_c, comp) if cf > 0 else 0.0
                    b_cnt = min(r_b * payout_b, comp) if bf > 0 else 0.0
                    actual_cost = cf * c_cnt + bf * b_cnt
                    value = CONTRIB * inc - actual_cost - 0.0005 * cost
                    if value > 0.0:
                        opts.append((float(cost), value, int(cf), int(cc), int(bf), int(bc)))
    # Pareto frontier by application cost.
    opts.sort(key=lambda x: (x[0], -x[1]))
    front = []
    best_v = -1.0
    for o in opts:
        if o[1] > best_v + 1e-9:
            front.append(o)
            best_v = o[1]
    return front


def _plan(obs, budget):
    rows = _row_by_key(obs)
    if budget <= 0:
        return []
    frontiers = []
    for key in CELLS:
        row = rows.get(key)
        if row is None:
            row = {"zone": key[0], "slot": key[1], "driver_plans": 40,
                   "rival_coupon_fen": 0, "rival_bonus_fen": 0}
        frontiers.append(_cell_frontier(row, ST["cells"].get(key, {}), budget))

    # Multiple-choice knapsack, discretized to <=220 budget units.
    units = min(220, max(1, budget // 5000))
    unit = max(1, budget // units)
    max_u = budget // unit
    neg = -1e100
    dp = [neg] * (max_u + 1)
    dp[0] = 0.0
    choices = []
    for front in frontiers:
        ndp = [neg] * (max_u + 1)
        ch = [None] * (max_u + 1)
        for b in range(max_u + 1):
            if dp[b] <= neg / 2:
                continue
            for o in front:
                cu = int(math.ceil(o[0] / unit)) if o[0] > 0 else 0
                nb = b + cu
                if nb <= max_u:
                    val = dp[b] + o[1]
                    if val > ndp[nb]:
                        ndp[nb] = val
                        ch[nb] = (b, o)
        dp = ndp
        choices.append(ch)
    best_b = 0
    best_val = dp[0]
    for b in range(1, max_u + 1):
        if dp[b] > best_val:
            best_val = dp[b]; best_b = b
    selected = []
    b = best_b
    for i in range(len(frontiers) - 1, -1, -1):
        item = choices[i][b]
        if item is None:
            # should not happen; fall back to zero option
            selected.append((0.0, 0.0, 0, 0, 0, 0))
            continue
        pb, o = item
        selected.append(o)
        b = pb
    selected.reverse()
    offers = []
    spent = 0
    for key, o in zip(CELLS, selected):
        cost, _, cf, cc, bf, bc = o
        if cf <= 0:
            cc = 0
        if bf <= 0:
            bc = 0
        while cc > 0 and spent + cf * cc + bf * bc > budget:
            cc -= 1
        while bc > 0 and spent + cf * cc + bf * bc > budget:
            bc -= 1
        cost2 = cf * cc + bf * bc
        if cost2 <= 0:
            continue
        off = {"zone": key[0], "slot": key[1]}
        if cf > 0 and cc > 0:
            off["coupon_fen"] = int(min(MAX_COUPON, cf))
            off["coupon_count"] = int(cc)
        if bf > 0 and bc > 0:
            off["bonus_fen"] = int(bf)
            off["bonus_count"] = int(bc)
        offers.append(off)
        spent += cost2
    return offers


def _explore_if_empty(obs, budget):
    """A tiny exploration offer when the calibrated planner is empty early on."""
    if budget < 20000:
        return []
    rows = _row_by_key(obs)
    offers = []
    spent = 0
    # Pick the two cells with largest baseline demand for small coupon/bonus probes.
    order = sorted(CELLS, key=lambda k: ST["cells"].get(k, {}).get("base_d", 0), reverse=True)
    for j, key in enumerate(order[:2]):
        st = ST["cells"].get(key, {})
        pc = max(5.0, st.get("pool_c", 20.0)); pb = max(5.0, st.get("pool_b", 15.0))
        if j == 0:
            cf, cc = 300, max(1, min(int(pc * 0.12), 20))
            bf, bc = 0, 0
        else:
            cf, cc = 0, 0
            bf, bc = 300, max(1, min(int(pb * 0.12), 20))
        cost = cf * cc + bf * bc
        if cost <= budget - spent:
            off = {"zone": key[0], "slot": key[1]}
            if cf: off["coupon_fen"] = cf; off["coupon_count"] = cc
            if bf: off["bonus_fen"] = bf; off["bonus_count"] = bc
            offers.append(off); spent += cost
    return offers


def decide(observation):
    if not isinstance(observation, dict):
        return {}
    rnd = _i(observation.get("round"), 1)
    if rnd == ST.get("last_round") and ST.get("last_action") is not None:
        return ST["last_action"]

    if not ST["initialized"]:
        _init_state(observation)
    else:
        _update_from_receipt(observation)

    if rnd == 1:
        action = _probe_action(observation)
    elif rnd == 2:
        action = _day2_action(observation)
    else:
        budget = _daily_budget(observation)
        offers = _plan(observation, budget)
        if not offers and rnd <= 5:
            offers = _explore_if_empty(observation, budget)
        action = {"offers": offers}

    # Final hard safety: integer types, unique cells, total application <= available and balance.
    avail = _i(observation.get("available_fen"))
    bal = _i(observation.get("incentive_balance_fen"))
    max_app = max(0, min(avail, bal))
    clean = []
    seen = set()
    spent = 0
    for off in action.get("offers") or []:
        key = (off.get("zone"), off.get("slot"))
        if key not in CELLS or key in seen:
            continue
        cf = _i(off.get("coupon_fen")); cc = _i(off.get("coupon_count"))
        bf = _i(off.get("bonus_fen")); bc = _i(off.get("bonus_count"))
        cf = min(cf, MAX_COUPON)
        cost = cf * cc + bf * bc
        while cost > 0 and spent + cost > max_app:
            if cc > 0 and cf > 0:
                cc -= 1
            elif bc > 0 and bf > 0:
                bc -= 1
            else:
                break
            cost = cf * cc + bf * bc
        if cost <= 0:
            continue
        clean_off = {"zone": key[0], "slot": key[1]}
        if cf > 0 and cc > 0:
            clean_off["coupon_fen"] = int(cf)
            clean_off["coupon_count"] = int(cc)
        if bf > 0 and bc > 0:
            clean_off["bonus_fen"] = int(bf)
            clean_off["bonus_count"] = int(bc)
        if "coupon_fen" not in clean_off and "bonus_fen" not in clean_off:
            continue
        clean.append(clean_off)
        seen.add(key)
        spent += cost
    action = {"offers": clean}
    ST["last_round"] = rnd
    ST["last_action"] = action
    ST["last_obs"] = observation
    return action
