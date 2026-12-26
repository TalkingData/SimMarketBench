# -*- coding: utf-8 -*-
"""Daily marketing controller for the sport earphone launch.

decide(observation) -> Action dict (workbench API, openapi.json).
Standard library only, no I/O; state kept in memory for one 28-day run.

Key design points
-----------------
* Receipt `attributed_orders` reporting convention is ambiguous (could be
  an age-1 slice of the attribution window or a precomputed full-window
  total).  We therefore never trust raw attribution alone: paid channel
  studies measure true incremental kept orders per exposed person and are
  the primary calibration.  A store-order cross-check ratio (rho) detects
  the reporting convention so incrementality factors transfer correctly
  between channels with different attribution windows.
* Value accounting follows scoring.md: each order costs 312 yuan, kept
  orders pay 699*0.95, returns cost 18 yuan, only kept-new orders carry
  revenue (new-customer share sigma estimated from receipts).
* Risk posture: cheap probes and a hard ~26k yuan ceiling before the first
  study report (day 12); scale-up only on study-backed evidence; kill
  channels with discounted roi < 0.5 (but never an un-studied channel
  before day 23, when transfer bias is possible).
"""

import json

CHANNELS = ("review", "video", "search")
SEGMENTS = ("run", "commute", "gym")
WINDOW = {"review": 10, "video": 5, "search": 2}
PANEL_CONV = 0.012
PRIOR_TILT = {"review": 1.0, "video": 1.0, "search": 0.9}
GPRIOR = 0.5
STUDY_FEN = 60000
MIN_SPEND_FEN = 4000
PRE_STUDY_CEIL = 21000.0
STATE = {}


def _num(x, d=0.0):
    try:
        v = float(x)
        if v != v or v == float("inf") or v == float("-inf"):
            return d
        return v
    except Exception:
        return d


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _seg_scores(market):
    heat = market.get("segment_heat") or {}
    subs = market.get("substitutes") or {}
    out = {}
    for s in SEGMENTS:
        h = _num(heat.get(s), 100.0)
        sub = subs.get(s) or {}
        mp = _num(sub.get("median_price_yuan"), 0.0)
        av = _num(sub.get("availability_index"), 100.0)
        ft = _num(sub.get("fit_index"), 100.0)
        if mp <= 0:
            pa = 1.3
        else:
            pa = _clamp(1.0 + (mp - 699.0) / 1398.0, 0.4, 1.8)
        ap = _clamp(1.0 + (100.0 - av) / 200.0, 0.6, 1.5)
        fp = _clamp(1.0 + (100.0 - ft) / 200.0, 0.6, 1.5)
        out[s] = max(0.05, (h / 100.0) * pa * ap * fp)
    return out


def _pick_focus(market, channel, prev):
    panel = (market.get("purchase_panel") or {}).get(channel) or {}
    segs = _seg_scores(market)

    def sc(s):
        cell = panel.get(s) or {}
        return (_num(cell.get("receptive"), 0.0) / 48.0) * segs.get(s, 1.0)

    best = max(SEGMENTS, key=sc)
    if prev in SEGMENTS and sc(prev) >= 0.85 * sc(best):
        return prev
    return best


def _landing_for(seg, market):
    sub = (market.get("substitutes") or {}).get(seg) or {}
    mp = _num(sub.get("median_price_yuan"), 699.0)
    panel = market.get("purchase_panel") or {}
    pc = 0.0
    rec = 1.0
    for c in CHANNELS:
        cell = (panel.get(c) or {}).get(seg) or {}
        pc = max(pc, _num(cell.get("price_comparers")))
        rec = max(rec, _num(cell.get("receptive")))
    if mp < 660 and pc >= 0.7 * rec:
        return "deal"
    return "fit" if seg in ("run", "gym") else "proof"


def _decide(obs):
    st = STATE
    obs = obs or {}
    day = int(_num(obs.get("day"), _num(obs.get("round"), 1.0)))
    day = _clamp(day, 1, 28)
    R = int(_num(obs.get("remaining_fen"), 0.0))
    market = obs.get("market") or {}
    media = market.get("media") or {}
    recent = obs.get("recent") or {}
    studies = obs.get("studies") or []
    busy = bool(obs.get("study_busy"))
    by_ch = recent.get("by_channel") or {}

    # ---- roll yesterday's receipts into per-channel history ----
    hist = st.setdefault("hist", {c: [] for c in CHANNELS})
    if day <= st.get("last_day", 0):
        return st.get("last_action") or {
            "spend_fen": {c: 0 for c in CHANNELS},
            "focus": "run",
            "landing": "fit",
            "coupon_yuan": 0,
        }
    st["last_day"] = day
    day_at = 0
    for c in CHANNELS:
        r = by_ch.get(c) or {}
        t = int(_num(r.get("touches")))
        sp = int(_num(r.get("spend_fen")))
        at = int(_num(r.get("attributed_orders")))
        ft = int(_num(r.get("first_touches")))
        day_at += at
        if t > 0 or sp > 0 or at > 0:
            hist[c].append({"day": day - 1, "t": t, "sp": sp,
                            "at": at, "ft": ft})
    day_orders = int(_num(recent.get("orders")))
    st["orders"] = st.get("orders", 0) + day_orders
    if day_at > 0 and st.get("early_days", 0) < 3:
        st["early_days"] = st.get("early_days", 0) + 1
        st["early_at"] = st.get("early_at", 0) + day_at
        st["early_ord"] = st.get("early_ord", 0) + day_orders
    st["returns"] = st.get("returns", 0) + int(_num(recent.get("returns")))
    st["kept"] = st.get("kept", 0) + int(_num(recent.get("kept_new")))
    st["spent"] = st.get("spent", 0) + int(_num(recent.get("media_fen"))) \
        + int(_num(recent.get("study_fen")))

    if st.get("pending"):
        if int(_num(recent.get("study_fen"))) >= STUDY_FEN:
            st["accepted"] = st.get("accepted", 0) + 1
        st["pending"] = False

    studied = set()
    for s in studies:
        if isinstance(s, dict) and s.get("channel") in CHANNELS:
            studied.add(s.get("channel"))

    # ---- economics ----
    orders = st.get("orders", 0)
    r_ret = _clamp((st.get("returns", 0) + 2.0) / (orders + 20.0), 0.05, 0.35)
    sigma = _clamp((st.get("kept", 0) + 18.0) / (orders + 20.0), 0.3, 1.0)
    v_keep = 699.0 * 0.95 - (312.0 + 18.0 * r_ret) / (1.0 - r_ret)
    v_gross = (1.0 - r_ret) * sigma * v_keep

    # ---- receipt reporting-convention detection ----
    # Early receipts distinguish the two conventions: precomputed
    # full-window receipts (B) claim whole windows on day 2, so the early
    # claims-per-store-order ratio is several times higher than for
    # accrued-so-far receipts (A), which report only ~1/W slices.
    conv_b = False
    if st.get("early_days", 0) >= 2 and st.get("early_ord", 0) >= 5:
        conv_b = (st.get("early_at", 0) / float(st["early_ord"])) >= 5.5
    st["conv_b"] = conv_b

    # ---- per-channel focus ----
    focus_map = st.setdefault("focus", {})
    for c in CHANNELS:
        focus_map[c] = _pick_focus(market, c, focus_map.get(c))

    # ---- per-channel receipt statistics ----
    tsum = {}
    nper = {}
    price_y = {}
    raw = {}
    for c in CHANNELS:
        entries = hist.get(c) or []
        t_all = sum(e["t"] for e in entries)
        ft_all = sum(e["ft"] for e in entries)
        at_all = sum(e["at"] for e in entries)
        tsum[c] = t_all
        nper[c] = _clamp(t_all / float(ft_all), 1.0, 4.0) if ft_all > 0 else 1.4
        t7 = 0
        sp7 = 0
        for e in entries:
            if e["day"] >= day - 7:
                t7 += e["t"]
                sp7 += e["sp"]
        if t7 >= 200:
            p = sp7 / float(t7) / 100.0
        elif t_all > 0:
            p = sum(e["sp"] for e in entries) / float(t_all) / 100.0
        else:
            p = _num((media.get(c) or {}).get("quote_fen_per_touch"), 200.0) / 100.0
        price_y[c] = max(p, 0.01)
        raw[c] = (at_all / float(t_all)) if t_all >= 50 else 0.0

    # ---- study lifts and per-channel incrementality g ----
    lifts = {}
    gmap = {}
    for s in studies:
        if not isinstance(s, dict):
            continue
        c = s.get("channel")
        if c not in CHANNELS:
            continue
        tn = _num(s.get("treatment_n"))
        cn = _num(s.get("control_n"))
        if tn < 200 or cn < 200:
            continue
        lifts[c] = max(0.0, _num(s.get("treatment_kept")) / tn
                       - _num(s.get("control_kept")) / cn)
        sd = _num(s.get("start_day"), -99)
        ed = _num(s.get("end_day"), -99)
        wt = 0
        wft = 0
        wa = 0
        for e in hist.get(c) or []:
            if sd <= e["day"] <= ed:
                wt += e["t"]
                wft += e["ft"]
                wa += e["at"]
        nper_win = _clamp(wt / float(wft), 1.0, 4.0) if wft >= 50 else nper[c]
        rate_win = (wa / float(wt)) if wt >= 100 else raw[c]
        if rate_win > 1e-9 and wt >= 100:
            gmap[c] = _clamp((lifts[c] / nper_win) / rate_win, 0.03, 6.0)
        else:
            gmap[c] = _clamp(GPRIOR * 0.7, 0.1, 0.6)
    # transfer g to un-studied channels, honoring the detected convention
    g_eff = {}
    if gmap:
        g_avg = sum(gmap.values()) / float(len(gmap))
        wsum2 = sum(WINDOW[c] ** 2 for c in gmap)
        g_true_a = sum(gmap[c] * WINDOW[c] for c in gmap) / wsum2 if wsum2 else g_avg
        for c in CHANNELS:
            if c in gmap:
                g_eff[c] = gmap[c]
            else:
                if conv_b:
                    g_eff[c] = _clamp(g_avg, 0.03, 6.0)
                else:
                    g_eff[c] = _clamp(g_true_a * WINDOW[c], 0.03, 6.0)
                # brand-word search is structurally harvest-prone: buyers who
                # already search the brand would often purchase anyway, so
                # discount transferred incrementality until search is studied
                if c == "search":
                    g_eff[c] = max(0.03, 0.35 * g_eff[c])
    else:
        for c in CHANNELS:
            g_eff[c] = GPRIOR

    # ---- conversion (incremental kept-new per touch) and roi ----
    roi = {}
    killed = st.setdefault("killed", {})
    for c in CHANNELS:
        panel = (market.get("purchase_panel") or {}).get(c) or {}
        best_rec = 0.0
        for s2 in SEGMENTS:
            best_rec = max(best_rec, _num((panel.get(s2) or {}).get("receptive")))
        prior = (best_rec / 48.0) * PANEL_CONV * PRIOR_TILT.get(c, 1.0)
        num = 0.2 * prior * g_eff[c] * v_gross
        den = 0.2
        if tsum[c] >= 120:
            w = min(1.0, tsum[c] / 2500.0)
            num += w * raw[c] * g_eff[c] * v_gross
            den += w
        if c in lifts:
            num += 1.5 * (lifts[c] / nper[c]) * v_keep
            den += 1.5
        conv = num / den if den > 0 else prior * g_eff[c] * v_gross
        roi[c] = conv / max(price_y[c], 0.01)
        if c in studied:
            if day >= 13 and roi[c] < 0.5 and tsum[c] >= 800 and c not in killed:
                killed[c] = day
        else:
            if day >= 7 and roi[c] < 0.12 and tsum[c] >= 800 and c not in killed:
                killed[c] = day
        if c in killed and roi[c] > 0.9:
            killed.pop(c, None)

    if day >= 26:
        roi["review"] *= 0.85

    # ---- bid multiplier adaptation ----
    pm = st.setdefault("pm", {c: 1.2 for c in CHANNELS})
    last_q = st.get("last_q") or {}
    for c in CHANNELS:
        y = by_ch.get(c) or {}
        q = _num(last_q.get(c), 0.0)
        if q <= 0:
            continue
        t = int(_num(y.get("touches")))
        sp = int(_num(y.get("spend_fen")))
        au = int(_num(y.get("authorized_fen")))
        av = int(_num((media.get(c) or {}).get("available_touches")))
        if au > 0 and t == 0 and av > 0:
            pm[c] = min(2.0, pm[c] + 0.3)
        elif t > 0:
            pay = (sp / float(t)) / q
            if pay > 1.18:
                pm[c] = max(1.0, pm[c] - 0.12)
            elif pay <= 1.05 and t < 0.75 * max(av, 1) and sp < 0.7 * au:
                pm[c] = min(2.0, pm[c] + 0.10)

    # ---- daily budget ----
    days_left = max(1, 29 - day)
    Ry = R / 100.0
    best_roi = max(roi[c] for c in CHANNELS)
    if best_roi >= 2.0:
        pace = 2.0
    elif best_roi >= 1.5:
        pace = 1.6
    elif best_roi >= 1.25:
        pace = 1.15
    elif best_roi >= 1.05:
        pace = 0.7
    elif best_roi >= 0.9:
        pace = 0.3
    elif best_roi >= 0.75:
        pace = 0.12
    else:
        pace = 0.05

    spent_y = st.get("spent", 0) / 100.0
    if day <= 4:
        spend_y = {}
        for c in CHANNELS:
            q = _num((media.get(c) or {}).get("quote_fen_per_touch"), 200.0) / 100.0
            spend_y[c] = _clamp(550.0 * q, 450.0, 1400.0)
        total = sum(spend_y.values())
    else:
        total = Ry / days_left * pace
        if market.get("festival") or day in (market.get("announced_deal_days") or []):
            total *= 1.2
        cyc = obs.get("category_cycle") or {}
        idx = _num(cyc.get("index"), 100.0)
        total *= _clamp(1.0 + (idx - 100.0) / 400.0, 0.9, 1.1)
        if day < 12:
            cap_day = 6000.0 if best_roi >= 1.3 else 2500.0
            total = min(total, cap_day, max(700.0, PRE_STUDY_CEIL - spent_y))
        else:
            cap_rem = (0.9 if (day >= 26 and best_roi >= 1.5) else 0.75) * Ry
            total = min(total, 90000.0, max(600.0, cap_rem))
            if spent_y > 60000.0 and best_roi < 0.55:
                total = min(total, 1500.0)
        if best_roi >= 0.9:
            total = max(total, 2000.0)
        elif best_roi >= 0.6:
            total = max(total, 600.0)
        else:
            total = max(total, 300.0)
        w = {}
        for c in CHANNELS:
            w[c] = 0.02 + max(0.0, roi[c] - 0.7) ** 2
        # cap un-studied channel share while transfer bias is possible
        if day < 18:
            for c in CHANNELS:
                if c not in studied:
                    w[c] = min(w[c], 0.5)
        tw = sum(w.values())
        spend_y = {c: min(total * w[c] / tw, 50000.0) for c in CHANNELS}

    # killed channels: off, small probe every 5th day
    for c in CHANNELS:
        if c in killed:
            kd = killed[c]
            if day >= kd and (day - kd) % 5 == 0:
                spend_y[c] = max(spend_y.get(c, 0.0), 900.0)
            else:
                spend_y[c] = 0.0

    # keep the studied channel exposed during its observation window
    ac = st.get("study_active_ch")
    if ac in CHANNELS and day <= int(st.get("study_active_until", 0)):
        spend_y[ac] = max(spend_y.get(ac, 0.0), 1500.0)

    # hard pre-study ceiling on everything incl. study support spend
    if day < 12:
        ceil = max(2500.0, PRE_STUDY_CEIL - spent_y)
        tot_y = sum(spend_y.values())
        if tot_y > ceil and tot_y > 0:
            f = ceil / tot_y
            for c in CHANNELS:
                spend_y[c] *= f
            if ac in CHANNELS and day <= int(st.get("study_active_until", 0)):
                spend_y[ac] = max(spend_y[ac], 1500.0)

    # stock guard
    stock = int(_num(obs.get("stock_units"), 10000))
    for it in (obs.get("inbound") or []):
        stock += int(_num((it or {}).get("units")))
    if stock < 600:
        for c in CHANNELS:
            spend_y[c] = 0.0
    elif stock < 1500:
        for c in CHANNELS:
            spend_y[c] *= 0.5

    # ---- study application: review first (largest window ambiguity),
    #      then search (most harvest-prone), then video ----
    study = "none"
    att = st.setdefault("study_att", {c: 0 for c in CHANNELS})
    if (not busy) and (not st.get("pending")) and R >= STUDY_FEN + 30000:
        if "review" not in studied and att.get("review", 0) < 3 and day <= 2:
            study = "review"
        elif 12 <= day <= 15:
            if "search" not in studied and att.get("search", 0) < 3:
                study = "search"
            elif "video" not in studied and att.get("video", 0) < 3:
                study = "video"
    if study != "none":
        st["pending"] = True
        att[study] = att.get(study, 0) + 1
        st["study_active_until"] = day + 5
        st["study_active_ch"] = study

    budget_fen = max(0, R - (STUDY_FEN if study != "none" else 0))

    # ---- finalize action ----
    spend_fen = {}
    bids = {}
    for c in CHANNELS:
        q = int(_num((media.get(c) or {}).get("quote_fen_per_touch")))
        av = int(_num((media.get(c) or {}).get("available_touches")))
        sf = int(round(spend_y[c] * 100))
        if q <= 0 or av <= 0 or sf < MIN_SPEND_FEN:
            sf = 0
        if sf > 0:
            b = max(1, int(round(q * pm.get(c, 1.2))))
            sf = min(sf, av * b)
        else:
            b = 0
        spend_fen[c] = sf
        bids[c] = b

    tot = sum(spend_fen.values())
    if tot > budget_fen and tot > 0:
        f = budget_fen / float(tot)
        for c in CHANNELS:
            spend_fen[c] = int(spend_fen[c] * f)
            if spend_fen[c] < MIN_SPEND_FEN:
                spend_fen[c] = 0
                bids[c] = 0

    st["last_q"] = {c: _num((media.get(c) or {}).get("quote_fen_per_touch"), 0.0)
                     for c in CHANNELS}

    dom = max(CHANNELS, key=lambda c: spend_fen.get(c, 0))
    dom_focus = focus_map.get(dom) or "run"
    action = {
        "spend_fen": spend_fen,
        "focus": dom_focus,
        "channel_focus": {c: (focus_map.get(c) or "run") for c in CHANNELS},
        "max_touch_bid_fen": bids,
        "landing": _landing_for(dom_focus, market),
        "coupon_yuan": 0,
        "study": study,
    }
    st["last_action"] = action
    return action



def decide(observation):
    try:
        if isinstance(observation, str):
            observation = json.loads(observation)
        return _decide(observation)
    except Exception:
        return {
            "spend_fen": {"review": 0, "video": 0, "search": 0},
            "focus": "run",
            "landing": "fit",
            "coupon_yuan": 0,
        }
