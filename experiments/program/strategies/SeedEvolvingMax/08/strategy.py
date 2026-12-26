#!/usr/bin/env python3
"""Adaptive operating policy for the L1 launch.

The module only uses the public observation.  It keeps a small amount of
process-local bookkeeping so that bid reservations and delayed receipts can
be handled conservatively.
"""

import json
import math
import statistics
import sys

SCENES = ("storage", "quiet", "pet", "upkeep")
CHANNELS = ("notes", "video", "search")
EVIDENCE = ("demo", "bench", "diary")

PROD_COST = {"demo": 4200, "bench": 7900, "diary": 7500}
PROD_SHIFT = {"demo": 1, "bench": 2, "diary": 2}
PROD_LEAD = {"demo": 2, "bench": 4, "diary": 5}
BASE_FEE = {"notes": 4100, "video": 5200, "search": 1600}
RESEARCH_COST = 2200
ORDER_VALUE = 185.0

# Prior creative fits.  These are deliberately mild; measured receipts and
# category sales can move the effective ranking substantially.
EVIDENCE_FIT = {
    "storage": {"demo": 1.20, "bench": 0.88, "diary": 0.90},
    "quiet":   {"demo": 0.88, "bench": 1.22, "diary": 0.90},
    "pet":     {"demo": 1.08, "bench": 0.96, "diary": 1.14},
    "upkeep":  {"demo": 0.84, "bench": 0.96, "diary": 1.22},
}
CHANNEL_FIT = {
    "storage": {"notes": 1.14, "video": 0.91, "search": 1.10},
    "quiet":   {"notes": 0.88, "video": 1.18, "search": 1.08},
    "pet":     {"notes": 1.00, "video": 1.14, "search": 1.08},
    "upkeep":  {"notes": 1.17, "video": 0.90, "search": 1.10},
}

_STATE = None


def _clamp(x, lo, hi):
    try:
        x = float(x)
    except (TypeError, ValueError):
        x = 1.0
    if not math.isfinite(x):
        x = 1.0
    return max(lo, min(hi, x))


def _int(x, default=0):
    try:
        return int(x)
    except (TypeError, ValueError, OverflowError):
        return default


def _median(xs, default=0.0):
    xs = [float(x) for x in xs if x is not None]
    if not xs:
        return default
    try:
        return float(statistics.median(xs))
    except Exception:
        return default


def _new_state(o):
    budget = 220000
    market0 = {}
    for sc in SCENES:
        m = (o.get("market") or {}).get(sc) or {}
        market0[sc] = max(20.0, _int(m.get("shopping_search_index"), 100))
    return {
        "day": 0,
        "budget0": budget,
        "fixed_spend": 0,
        "ledger": {},                 # (post_day, id, channel) -> cost data
        "receipts": [],
        "seen_receipts": set(),
        "assets": {},
        "organic_days": {},
        "research_requests": [],
        "last_research_request_day": -99,
        "attribution_factor": 0.67,
        "research_seen": set(),
        "latest_research": {},
        "maturity": {},
        "retail": {},
        "market_history": {},
        "cycle_history": {},
        "diagnostics": {},
        "market0": market0,
        "first_post_day": None,
        "next_asset": 1,
        "bid_boost": {"notes": 1.10, "video": 1.10, "search": 1.28},
        "clear_ratio": {"notes": 1.0, "video": 1.0, "search": 1.12},
        "last_action_cost": 0,
    }


def _process_observation(s, o, day):
    snap = {}
    for sc in SCENES:
        m = (o.get("market") or {}).get(sc) or {}
        snap[sc] = {
            "shopping_search_index": _int(m.get("shopping_search_index"), 100),
            "conversation_index": _int(m.get("conversation_index"), 100),
        }
    s["market_history"][day] = snap
    cc = o.get("category_cycle")
    if isinstance(cc, dict) and _int(cc.get("index"), 0) > 0:
        s["cycle_history"][day] = _int(cc.get("index"), 100)

    # Asset records are authoritative once present; locally scheduled records
    # cover the two-day interval before a new ID appears in the observation.
    for aid, a in (o.get("assets") or {}).items():
        if isinstance(a, dict):
            rec = dict(a)
            rec["id"] = aid
            s["assets"][aid] = rec

    for r in o.get("post_reports") or []:
        if not isinstance(r, dict):
            continue
        pd = _int(r.get("post_day"), day - 2)
        aid = str(r.get("id", ""))
        ch = str(r.get("channel", ""))
        key = (pd, aid, ch)
        if key in s["seen_receipts"]:
            continue
        s["seen_receipts"].add(key)
        rec = dict(r)
        s["receipts"].append(rec)
        if ch in ("notes", "video"):
            pd0 = max(1, pd)
            hist = s["organic_days"].setdefault(aid, [])
            if pd0 not in hist:
                hist.append(pd0)
        entry = s["ledger"].get(key)
        if entry is not None:
            paid = max(0, _int(r.get("paid_yuan"), entry["actual"] or 0))
            entry["actual"] = paid
            ref = entry.get("ref", 0)
            bid = entry.get("bid", 0)
            if ref > 0 and bid > 0:
                ratio = float(bid) / float(ref)
                won = bool(r.get("won"))
                if won:
                    heat_paid = max(0, paid - BASE_FEE[ch])
                    if ref > 0 and heat_paid > 0:
                        observed_clear = heat_paid / float(ref)
                        old_clear = s["clear_ratio"].get(ch, 1.0)
                        s["clear_ratio"][ch] = _clamp(0.65 * old_clear + 0.35 * observed_clear, 0.25, 2.2)
                    if bid > 0:
                        s["bid_boost"][ch] = max(0.98, s["bid_boost"].get(ch, 1.1) * 0.995)
                elif bid > 0 and ratio >= 0.30:
                    need = ratio + (0.16 if ch == "search" else 0.10)
                    s["bid_boost"][ch] = min(2.8, max(s["bid_boost"].get(ch, 1.1), need))

    res = o.get("research")
    if isinstance(res, dict):
        sc = res.get("scene")
        if sc in SCENES:
            key = (sc, _int(res.get("field_day"), -1),
                   _int(res.get("sample"), 0), _int(res.get("near_term_intent"), 0),
                   _int(res.get("wants_verifiable_proof"), 0))
            if key not in s["research_seen"]:
                s["research_seen"].add(key)
                s["latest_research"][sc] = dict(res)

    mat = o.get("retail_maturity")
    if isinstance(mat, dict):
        od = _int(mat.get("order_day"), -1)
        if od >= 0:
            s["maturity"][od] = {
                "orders": max(0, _int(mat.get("orders"), 0)),
                "refunds": max(0, _int(mat.get("refunds"), 0)),
                "kept": max(0, _int(mat.get("kept"), 0)),
            }

    for row in o.get("retail") or []:
        if not isinstance(row, dict):
            continue
        rd = _int(row.get("day"), -1)
        if rd < 0:
            continue
        scenes = {}
        so = row.get("scene_orders") or {}
        for sc in SCENES:
            scenes[sc] = max(0, _int(so.get(sc), 0))
        s["retail"][rd] = {
            "orders": max(0, _int(row.get("orders"), 0)),
            "refunds": max(0, _int(row.get("refunds"), 0)),
            "scene_orders": scenes,
        }


def _committed(s):
    total = int(s.get("fixed_spend", 0))
    for e in s["ledger"].values():
        if e.get("actual") is not None:
            total += max(0, _int(e.get("actual"), 0))
        else:
            total += max(0, _int(e.get("max_cost"), 0))
    return total


def _refund_rate(s):
    orders = refunds = 0
    for m in s["maturity"].values():
        orders += m["orders"]
        refunds += m["refunds"]
    if orders >= 20:
        return _clamp(refunds / float(orders), 0.02, 0.35)
    return 0.10


def _baselines(s):
    first = s.get("first_post_day")
    clean_days = []
    for rd, row in s["retail"].items():
        if first is None or rd < first:
            clean_days.append(rd)
    # The first two days are normally completely organic.  If the record was
    # truncated, use the earliest available low-exposure days.
    if len(clean_days) < 1:
        clean_days = sorted(s["retail"])[:2]
    clean_days = sorted(clean_days)[:3]
    total = _median([s["retail"][d]["orders"] for d in clean_days], 8.0)
    scenes = {}
    for sc in SCENES:
        v = _median([s["retail"][d]["scene_orders"][sc] for d in clean_days], 1.0)
        scenes[sc] = max(0.25, v)
    return max(1.0, total), scenes, clean_days


def _cycle_index(o):
    cc = o.get("category_cycle")
    if isinstance(cc, dict):
        v = _int(cc.get("index"), 100)
        if v > 0:
            return _clamp(v / 100.0, 0.55, 1.55)
    return 1.0


def _sales_factors(s, o, day, base_total, base_scenes):
    cycle = _cycle_index(o)
    shop0 = s["market0"]
    rows = []
    first = s.get("first_post_day")
    for rd in sorted(s["retail"]):
        if rd >= day:
            continue
        if first is not None and rd < first:
            continue
        row = s["retail"][rd]
        mkt = s.get("market_history", {}).get(rd) or {}
        if not mkt:
            mkt = {sc: (o.get("market") or {}).get(sc) or {} for sc in SCENES}
        expected = {}
        for sc in SCENES:
            cur = _int((mkt.get(sc) or {}).get("shopping_search_index"), 100)
            ratio = _clamp(cur / shop0.get(sc, 100.0), 0.60, 1.60)
            ef = 0.65 * ratio + 0.35 * cycle
            expected[sc] = base_scenes[sc] * ef
        exp_total = base_total * cycle
        rows.append((rd, row, expected, exp_total))
    rows = rows[-3:]
    out = {}
    total_ratios = []
    for sc in SCENES:
        actual = sum(r[1]["scene_orders"][sc] for r in rows)
        exp = sum(r[2][sc] for r in rows)
        if exp >= 2.5:
            ratio = (actual + 1.0) / (exp + 1.0)
            out[sc] = _clamp(0.72 + 0.28 * ratio, 0.65, 1.42)
        else:
            out[sc] = 1.0
    actual_total = sum(r[1]["orders"] for r in rows)
    exp_total = sum(r[3] for r in rows)
    if exp_total >= 8:
        total_ratios.append((actual_total + 2.0) / (exp_total + 2.0))
    total_ratio = total_ratios[0] if total_ratios else 1.0
    total_factor = _clamp(0.82 + 0.18 * total_ratio, 0.72, 1.18)
    return out, total_factor, total_ratio


def _receipt_roi(rows, value_per_order=ORDER_VALUE):
    paid = sum(max(0, _int(r.get("paid_yuan"), 0)) for r in rows)
    orders = sum(max(0, _int(r.get("attributed_orders"), 0)) for r in rows)
    return paid, orders, (value_per_order * orders / paid if paid > 0 else 1.0)


def _expected_organic_total(s, rd, base_total, base_scenes):
    """Baseline store demand adjusted for observed shopping and cycle."""
    hist = s.get("market_history", {})
    snap = hist.get(rd)
    if not snap:
        later = [d for d in hist if d >= rd]
        if later:
            snap = hist[min(later)]
        else:
            snap = {}
    denom = sum(max(0.05, base_scenes.get(sc, 1.0)) for sc in SCENES)
    cycle_days = [d for d in s.get("cycle_history", {}) if d <= rd]
    if cycle_days:
        cyc = _clamp(s["cycle_history"][max(cycle_days)] / 100.0, 0.55, 1.55)
    else:
        cyc = 1.0
    factor = 0.0
    for sc in SCENES:
        bshare = max(0.05, base_scenes.get(sc, 1.0)) / denom
        cur = _int((snap.get(sc) or {}).get("shopping_search_index"), 100)
        ratio = _clamp(cur / max(20.0, s["market0"].get(sc, 100.0)), 0.60, 1.60)
        factor += bshare * (0.68 * ratio + 0.32 * cyc)
    return max(0.2 * base_total, base_total * factor)


def _calibrate_order_value(s, base_total, base_scenes):
    refund_rate = _refund_rate(s)
    kept_value = 313.0 - 378.0 * refund_rate
    first = s.get("first_post_day")
    attr_orders = sum(max(0, _int(r.get("attributed_orders"), 0)) for r in s["receipts"])
    excess = 0.0
    actual = expected = 0.0
    days = 0
    if first is not None and s["day"] >= first + 3:
        for rd, row in sorted(s["retail"].items()):
            if rd < first or rd >= s["day"]:
                continue
            ex = _expected_organic_total(s, rd, base_total, base_scenes)
            expected += ex
            actual += row["orders"]
            excess += row["orders"] - ex
            days += 1
    # Attribution is deliberately shrunk toward 0.67.  The prior corresponds
    # to roughly two months of attributed orders in a small launch and avoids
    # drastic policy changes from the first few noisy daily store reports.
    prior_n = 60.0
    if days >= 3 and attr_orders >= 12:
        inc = (excess + 0.67 * prior_n) / (attr_orders + prior_n)
        inc = _clamp(inc, 0.08, 1.05)
    else:
        inc = 0.67
    s["diagnostics"].update({
        "refund_rate": refund_rate, "incrementality": inc,
        "excess_orders": excess, "actual_orders": actual,
        "expected_orders": expected, "attributed_orders": attr_orders,
        "calibration_days": days,
    })
    return max(25.0, kept_value * inc)


def _global_roi(s):
    value = s.get("order_value", ORDER_VALUE)
    paid, orders, _ = _receipt_roi(s["receipts"], value)
    # Strong shrinkage while only a handful of delayed receipts are available.
    prior_paid = 18000.0
    prior_roi = 1.0
    return (value * orders + prior_roi * prior_paid) / max(1.0, paid + prior_paid)


def _scene_weights(s, o, day, sales_factors, base_scenes=None):
    comp = o.get("competitor") or {}
    raw_research_rates = {}
    for sc, r in s["latest_research"].items():
        sample = max(1, _int(r.get("sample"), 120))
        raw_research_rates[sc] = _int(r.get("near_term_intent"), 0) / float(sample)
    median_rate = _median(list(raw_research_rates.values()), 0.18)
    research_rates = {}
    for sc, rate in raw_research_rates.items():
        r = s["latest_research"][sc]
        sample = max(1, _int(r.get("sample"), 120))
        # Equivalent to eight prior observations at the typical 18% rate.
        research_rates[sc] = (_int(r.get("near_term_intent"), 0) + 8.0 * median_rate) / (sample + 8.0)
    weights = {}
    raw = {}
    for sc in SCENES:
        m = (o.get("market") or {}).get(sc) or {}
        shop = max(20.0, _int(m.get("shopping_search_index"), 100))
        conv = max(10.0, _int(m.get("conversation_index"), 100))
        demand = 0.70 * shop + 0.30 * conv
        rf = 1.0
        r = s["latest_research"].get(sc)
        if isinstance(r, dict):
            sample = max(1, _int(r.get("sample"), 120))
            rate = research_rates.get(sc, 0.18)
            # Absolute interpretation is useful for the first report; relative
            # intent across categories becomes more informative as reports arrive.
            absolute = _clamp(0.67 + 0.33 * rate / 0.18, 0.55, 1.40)
            relative = _clamp(0.72 + 0.28 * rate / max(0.03, median_rate), 0.60, 1.45)
            rf = 0.45 * absolute + 0.55 * relative
        c = comp.get(sc) or {}
        price = max(100, _int(c.get("substitute_price_yuan"), 699))
        price_f = _clamp(1.0 + 0.42 * (price - 699.0) / 699.0, 0.76, 1.30)
        claims = max(0, _int(c.get("repeated_claims"), 100))
        claims_all = [max(0, _int((comp.get(x) or {}).get("repeated_claims"), 100)) for x in SCENES]
        mean_claims = max(1.0, sum(claims_all) / 4.0)
        clutter_f = _clamp(1.0 + 0.22 * (mean_claims - claims) / (mean_claims + 40.0), 0.80, 1.22)
        paid, orders, roi = _receipt_roi([r for r in s["receipts"] if r.get("scene") == sc])
        roi_f = 1.0
        if paid > 0:
            val = s.get("order_value", ORDER_VALUE)
            shrunk = (val * orders + 18000.0) / (paid + 18000.0)
            roi_f = _clamp(0.78 + 0.22 * min(1.6, shrunk), 0.72, 1.15)
        if base_scenes:
            typical_base = max(0.25, _median(list(base_scenes.values()), 1.0))
            base_f = _clamp((max(0.2, base_scenes.get(sc, 1.0)) / typical_base) ** 0.55, 0.62, 1.65)
        else:
            base_f = 1.0
        w = demand * base_f * rf * price_f * clutter_f * sales_factors.get(sc, 1.0) * roi_f
        raw[sc] = demand * base_f * rf * price_f * clutter_f
        weights[sc] = max(10.0, w)
    return weights, raw


def _proof_rate(s, sc):
    r = s["latest_research"].get(sc)
    if isinstance(r, dict):
        sample = max(1, _int(r.get("sample"), 120))
        return _clamp((_int(r.get("wants_verifiable_proof"), 0) + 10.0 * 0.48) / (sample + 10.0), 0.0, 1.0)
    return 0.45


def _evidence_fit(s, sc, ev):
    f = EVIDENCE_FIT[sc][ev]
    rows = []
    for r in s.get("receipts", []):
        aid = r.get("id")
        a = (s.get("assets") or {}).get(aid) or {}
        rev = a.get("evidence")
        if rev is None:
            e = s.get("ledger", {}).get((_int(r.get("post_day"), -1), aid, r.get("channel"))) or {}
            rev = e.get("evidence")
        if rev == ev:
            rows.append(r)
    paid, orders, _ = _receipt_roi(rows, s.get("order_value", ORDER_VALUE))
    if paid >= 5000:
        val = s.get("order_value", ORDER_VALUE)
        prior_paid = 9000.0
        eroi = (val * orders + _global_roi(s) * prior_paid) / (paid + prior_paid)
        f *= _clamp(0.76 + 0.24 * min(1.8, eroi), 0.76, 1.19)
        exact = [r for r in rows if r.get("scene") == sc]
        ep, eo, _ = _receipt_roi(exact, val)
        if ep >= 5000:
            sroi = (val * eo + eroi * 6000.0) / (ep + 6000.0)
            f *= _clamp(0.84 + 0.16 * min(1.8, sroi), 0.84, 1.13)
    proof = _proof_rate(s, sc)
    if ev == "bench":
        f *= _clamp(0.68 + 0.82 * proof, 0.70, 1.48)
    elif ev == "demo":
        f *= _clamp(1.10 - 0.22 * proof, 0.86, 1.08)
    else:
        f *= _clamp(0.92 + 0.25 * (1.0 - proof), 0.92, 1.17)
    return f


def _asset_counts(s):
    counts = {sc: 0 for sc in SCENES}
    sec = {(sc, ev): 0 for sc in SCENES for ev in EVIDENCE}
    uses = {sc: [] for sc in SCENES}
    for aid, a in s["assets"].items():
        sc = a.get("scene")
        ev = a.get("evidence")
        if sc in SCENES:
            counts[sc] += 1
            uses[sc].append(max(0, _int(a.get("uses"), 0)))
            if ev in EVIDENCE:
                sec[(sc, ev)] += 1
    return counts, sec, uses


def _choose_production(s, o, day, weights, raw_weights, cash, target, committed):
    load = max(0, _int(o.get("production_load"), 0))
    counts, sec, uses = _asset_counts(s)
    total_assets = sum(counts.values())

    # Enough fresh ideas to avoid severe creative fatigue, but not so many
    # that the launch becomes a production-only exercise.
    cap = 16 if _global_roi(s) > 1.25 else 14
    if total_assets >= cap:
        return None
    if day >= 20:
        return None

    first_post = s.get("first_post_day")
    if first_post is not None and day > first_post + 16 and total_assets >= 10:
        # Later production must displace a demonstrable need for freshness.
        if cash < 65000 and day > 20:
            return None

    candidates = []
    for sc in SCENES:
        for ev in EVIDENCE:
            lead = PROD_LEAD[ev]
            ready = day + lead
            # Leave at least two useful operating days for a new creative.
            latest_ready = 27
            if ready > min(28, latest_ready):
                continue
            shift = PROD_SHIFT[ev]
            if load + shift > 2:
                continue
            cost = PROD_COST[ev]
            if cash < cost + 3500:
                continue
            scene_n = counts[sc]
            same_n = sec[(sc, ev)]
            first_bonus = 1.48 if scene_n == 0 else (1.12 if scene_n == 1 else 1.0)
            need = first_bonus / (1.0 + 0.20 * scene_n)
            duplicate = 1.0 / (1.0 + 0.34 * same_n)
            avg_uses = _median(uses[sc], 0.0)
            fresh = 1.0 + 0.08 * max(0.0, avg_uses - 2.5)
            fit = _evidence_fit(s, sc, ev)
            late_penalty = 1.0
            if ready >= 26:
                late_penalty = 0.82
            score = (weights[sc] / 100.0) * fit * need * duplicate * fresh * late_penalty
            # Slight preference for cheaper/faster tests when everything ties.
            score *= 1.0 + 0.025 * (7900 - cost) / 1000.0
            candidates.append((score, sc, ev, cost, ready))

    if not candidates:
        return None

    # Early schedule: two fast scene demos, a third broad demo, then make room
    # for the first two higher-evidence assets rather than filling every slot
    # with another cheap demo.
    if total_assets == 0:
        sc = max(SCENES, key=lambda x: raw_weights[x])
        candidates = [c for c in candidates if c[1] == sc and c[2] == "demo"]
    elif total_assets == 1:
        used_sc = {a.get("scene") for a in s["assets"].values()}
        remaining = [x for x in SCENES if x not in used_sc]
        sc = max(remaining or SCENES, key=lambda x: raw_weights[x])
        candidates = [c for c in candidates if c[1] == sc and c[2] == "demo"]
    elif total_assets == 2 and day <= 4:
        used_sc = {a.get("scene") for a in s["assets"].values()}
        remaining_sc = [x for x in SCENES if x not in used_sc]
        sc = max(remaining_sc or SCENES, key=lambda x: raw_weights[x])
        candidates = [c for c in candidates if c[1] == sc and c[2] == "demo"]
    elif day <= 12 and sum(1 for a in s["assets"].values() if a.get("evidence") in ("bench", "diary")) < 2:
        heavy = [c for c in candidates if c[2] in ("bench", "diary")]
        if load > 0:
            covered = {a.get("scene") for a in s["assets"].values()}
            uncovered = [x for x in SCENES if x not in covered]
            demos = [c for c in candidates if c[2] == "demo" and c[1] in uncovered]
            if demos:
                candidates = demos
            else:
                return None
        elif heavy:
            candidates = heavy

    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    best = candidates[0]
    score, sc, ev, cost, ready = best

    # Do not let production systematically starve media, except for the
    # inexpensive first exploration assets.
    overshoot_room = 7000 if total_assets < 4 else 4500
    if committed + cost > target + overshoot_room:
        return None
    if day >= 14 and _global_roi(s) < 0.72 and total_assets >= 8:
        return None
    if day >= 13 and _global_roi(s) < 0.48:
        return None

    while True:
        aid = "d%02dc%02d" % (day, s["next_asset"])
        s["next_asset"] += 1
        if aid not in s["assets"] and all(e["ledger"].get("id") != aid for e in []):
            break
        if s["next_asset"] > 100:
            return None
    s["assets"][aid] = {
        "id": aid, "scene": sc, "evidence": ev, "ready_day": ready,
        "uses": 0, "search_ready": False, "local": True,
    }
    return {"id": aid, "scene": sc, "evidence": ev}


def _channel_stats(s, ch):
    value = s.get("order_value", ORDER_VALUE)
    return _receipt_roi([r for r in s["receipts"] if r.get("channel") == ch], value)


def _shrunk_roi(s, rows, ch):
    value = s.get("order_value", ORDER_VALUE)
    paid, orders, _ = _receipt_roi(rows, value)
    global_roi = _global_roi(s)
    med_paid = _median([max(0, _int(r.get("paid_yuan"), 0)) for r in s["receipts"] if r.get("channel") == ch], BASE_FEE[ch] + 1000)
    channel_prior = 12000.0
    channel_paid, channel_orders, _ = _channel_stats(s, ch)
    channel_roi = (value * channel_orders + global_roi * channel_prior) / max(1.0, channel_paid + channel_prior)
    prior_paid = max(2500.0, med_paid * 1.7)
    return (value * orders + channel_roi * prior_paid) / max(1.0, paid + prior_paid), paid, orders


def _last_use_days(s):
    last = {}
    channel_n = {}
    search_losses = {}
    for (pd, aid, ch), e in s["ledger"].items():
        last[aid] = max(last.get(aid, -99), pd)
        channel_n[(aid, ch)] = channel_n.get((aid, ch), 0) + 1
    for r in s["receipts"]:
        if r.get("channel") == "search" and not bool(r.get("won")):
            aid = r.get("id")
            search_losses[aid] = search_losses.get(aid, 0) + 1
    return last, channel_n, search_losses


def _stock_factor(o, day):
    stock = _int(o.get("stock_units"), 2000)
    if stock <= 0:
        return 0.0
    # Recent store orders are only used as a rough coverage estimate.
    rows = [r for r in (o.get("retail") or []) if isinstance(r, dict)]
    orders = [max(0, _int(r.get("orders"), 0)) for r in rows[-3:]]
    velocity = _median(orders, 12.0)
    cover = stock / max(2.0, velocity)
    if cover < 1.6:
        return 0.0
    if cover < 3.2:
        return 0.55
    if cover < 5.0:
        return 0.80
    return 1.0


def _make_publish_candidates(s, o, day, weights):
    media = o.get("media") or {}
    last_use, channel_n, search_losses = _last_use_days(s)
    candidates = []
    for aid, a in s["assets"].items():
        ready = _int(a.get("ready_day"), day + 99)
        if ready > day:
            continue
        sc = a.get("scene")
        ev = a.get("evidence")
        if sc not in SCENES or ev not in EVIDENCE:
            continue
        uses = max(0, _int(a.get("uses"), 0))
        last = last_use.get(aid, -99)
        recency = day - last if last >= 0 else 99
        if recency <= 0:
            continue
        fatigue = 1.0 / (1.0 + 0.115 * uses)
        if uses == 0:
            fatigue *= 1.32
        if recency == 1:
            fatigue *= 0.58
        elif recency == 2:
            fatigue *= 0.82
        elif recency >= 5:
            fatigue *= 1.06
        organic_age = recency

        exact_base = [r for r in s["receipts"] if r.get("id") == aid]
        group_base = [r for r in s["receipts"] if r.get("scene") == sc and r.get("evidence") == ev]
        scene_base = [r for r in s["receipts"] if r.get("scene") == sc]

        for ch in CHANNELS:
            if ch == "search":
                # search_ready is the workbench's authoritative current
                # eligibility flag.  The local organic log is only auxiliary.
                if not bool(a.get("search_ready")):
                    continue
                organic_days = s.get("organic_days", {}).get(aid, [])
                if not any(1 <= day - pd <= 10 for pd in organic_days):
                    continue
                if search_losses.get(aid, 0) >= 2:
                    continue
                if not exact_base:
                    # Wait for at least one organic delivery/order receipt so
                    # the expensive, all-or-nothing search auction has evidence.
                    continue
            cn = channel_n.get((aid, ch), 0)
            novelty_ch = 1.20 if cn == 0 else (1.0 if cn < 3 else 0.88)
            if ch == "search" and cn == 0 and exact_base:
                novelty_ch *= 1.10

            exact_rows = [r for r in exact_base if r.get("channel") == ch]
            group_rows = [r for r in group_base if r.get("channel") == ch]
            scene_rows = [r for r in scene_base if r.get("channel") == ch]
            if day >= 23 and not exact_rows and not group_rows:
                continue
            if day >= 26 and ch == "search":
                continue
            if day >= 25 and not exact_rows:
                continue
            if day >= 27 and not exact_rows:
                continue
            rg, pg, og = _shrunk_roi(s, group_rows, ch)
            ra, pa, oa = _shrunk_roi(s, exact_rows, ch)
            rs, ps, os_ = _shrunk_roi(s, scene_rows, ch)
            roi = 0.46 * rg + 0.34 * ra + 0.20 * rs
            if day >= 27 and roi < 0.95:
                continue
            quality = _clamp(0.50 + 0.32 * min(2.2, roi), 0.40, 1.22)
            # Enough evidence to reject a repeatedly unresponsive exact buy.
            if len(exact_rows) >= 2 and oa == 0 and pa > 6000:
                continue
            if len(group_rows) >= 5 and og == 0 and pg > 22000:
                continue
            if len(group_rows) >= 4 and pg > 14000 and rg < 0.30:
                continue
            if (s.get(("order_value"), 185) < 95 and day >= 14
                    and roi < 0.52 and (exact_rows or group_rows)):
                continue

            m = media.get(ch) or {}
            ref = max(0, _int(m.get("reference_yuan"), 0))
            delivery = _clamp(_int(m.get("delivery_index"), 100) / 100.0, 0.72, 1.38)
            fit = CHANNEL_FIT[sc][ch] * _evidence_fit(s, sc, ev)
            refresh = 1.0
            if ch in ("notes", "video"):
                last_organic = [d for d in s.get("organic_days", {}).get(aid, []) if d <= day]
                org_age = day - max(last_organic) if last_organic else 99
                if 6 <= org_age <= 9:
                    refresh = 1.45
                elif org_age > 9 and s.get("search_losses", {}) is not None:
                    # Re-establish search eligibility after the rolling window.
                    refresh = 1.25
            score = ((weights[sc] / 100.0) * fit * delivery * quality *
                     fatigue * novelty_ch * refresh)
            # Mild cost efficiency preference; volume is still rewarded by the
            # absolute creative score and the ability to buy more delivery.
            expected_cost = BASE_FEE[ch] + ref * s["bid_boost"].get(ch, 1.08)
            score /= max(0.75, (expected_cost / 5000.0) ** 0.22)

            boost = s["bid_boost"].get(ch, 1.08)
            qbid = _clamp(0.62 + 0.30 * min(1.8, roi), 0.68, 1.14)
            bid = int(round(ref * boost * qbid))
            if day >= 27 and ch != "search":
                bid = 0
            if ch == "search":
                if roi < 0.38 and (exact_rows or group_rows):
                    continue
                # Search receives no base placement on a lost auction, so its
                # opening bid must be more likely to clear.
                clear = s.get("clear_ratio", {}).get(ch, 1.12)
                bid = max(bid, int(round(ref * clear * 1.12)))
                if not exact_rows:
                    bid = max(bid, int(round(ref * 1.28)))
                bid = max(1, bid)
            else:
                bid = max(0, bid)
                if not exact_rows and not group_rows:
                    # Base notes/video distribution is retained even when the
                    # heat auction is lost.  Use a low-cost opening option.
                    bid = int(round(ref * 0.62))
                elif roi < 0.43 and (exact_rows or group_rows):
                    bid = 0

            candidates.append({
                "aid": aid, "channel": ch, "score": score,
                "bid": bid, "ref": ref, "quality": quality,
                "max_cost": BASE_FEE[ch] + bid,
                "new_asset": uses == 0,
            })
    candidates.sort(key=lambda c: c["score"], reverse=True)
    return candidates


def _decide_impl(observation):
    """Return one valid Action dictionary for the current opening report."""
    global _STATE
    o = observation if isinstance(observation, dict) else {}
    day = max(1, _int(o.get("day"), _int(o.get("round"), 1)))
    if _STATE is None or day <= 1 or day < _STATE.get("day", 0) - 1:
        _STATE = _new_state(o)
    s = _STATE
    s["day"] = day
    _process_observation(s, o, day)

    remaining = max(0, _int(o.get("remaining_yuan"), s.get("budget0", 220000)))
    committed_before = _committed(s)
    # remaining_yuan is the authoritative amount available for new
    # commitments.  The local ledger is for cumulative pacing only.
    hard_cash = remaining

    base_total, base_scenes, clean_days = _baselines(s)
    sales_factors, total_sales_factor, total_ratio = _sales_factors(
        s, o, day, base_total, base_scenes)
    s["order_value"] = _calibrate_order_value(s, base_total, base_scenes)
    weights, raw_weights = _scene_weights(s, o, day, sales_factors, base_scenes)
    receipt_paid_now = sum(max(0, _int(r.get("paid_yuan"), 0)) for r in s["receipts"])
    receipt_n_now = len(s["receipts"])
    inc_now = _clamp(s.get("diagnostics", {}).get("incrementality", 0.67), 0.0, 1.0)
    diag_now = s.get("diagnostics", {})
    excess_now = _int(diag_now.get("excess_orders"), 0)
    attr_now = _int(diag_now.get("attributed_orders"), 0)
    cal_days_now = _int(diag_now.get("calibration_days"), 0)
    no_uplift = bool(cal_days_now >= 4 and excess_now <= max(2.0, 0.15 * attr_now))
    loss_stop = bool(
        day >= 16 and receipt_n_now >= 10 and receipt_paid_now >= 30000
        and _global_roi(s) < 0.46
        and (inc_now < 0.45 or total_ratio < 0.88 or no_uplift)
    )
    if day >= 18 and receipt_n_now >= 12 and receipt_paid_now >= 40000 and _global_roi(s) < 0.40:
        loss_stop = True

    action = {}
    research = None
    produce = None
    added_fixed = 0

    # A survey takes three days and at most one can be in flight.  The local
    # request day is a second guard in case a report is delayed in transit.
    last_req_day = s.get("last_research_request_day", -99)
    local_pending = (day - last_req_day) < 3
    if not bool(o.get("research_pending")) and not local_pending and s.get("last_research_request_day", -99) >= 0:
        # If the observation explicitly says a report is pending, the local
        # guard remains conservative; otherwise a newly delivered report at
        # D+3 releases the next request.
        local_pending = bool(o.get("research_pending"))

    # Buy all four category reports early, then one repeat of the strongest
    # intent category if the launch is still in its learning phase.
    if (day <= 18 and not loss_stop and not bool(o.get("research_pending")) and not local_pending
            and hard_cash >= RESEARCH_COST):
        req_n = len(s["research_requests"])
        researched = set(s["research_requests"])
        if req_n < 4:
            unresearched = [sc for sc in SCENES if sc not in researched]
            if unresearched:
                research = max(unresearched, key=lambda sc: raw_weights[sc])
                want_research = True
        elif req_n == 4 and day <= 20:
            best = max(SCENES, key=lambda sc: weights[sc])
            research = best
            want_research = True
    if research:
        action["research"] = research
        s["research_requests"].append(research)
        s["last_research_request_day"] = day
        added_fixed += RESEARCH_COST

    committed = committed_before + added_fixed
    cash_after_research = max(0, hard_cash - added_fixed)

    # Target spending path.  It is a soft pace guide, not a requirement to
    # spend badly: weak measured ROI lowers the path and leaves budget unspent.
    points = [
        (1, 0.025), (2, 0.048), (3, 0.090), (4, 0.135), (5, 0.180),
        (7, 0.275), (10, 0.405), (14, 0.585), (18, 0.735),
        (22, 0.845), (25, 0.915), (28, 1.000),
    ]
    frac = 1.0
    for i in range(len(points) - 1):
        d0, f0 = points[i]
        d1, f1 = points[i + 1]
        if d0 <= day <= d1:
            frac = f0 + (f1 - f0) * (day - d0) / float(d1 - d0)
            break
    if day > 28:
        frac = 1.0
    roi = _global_roi(s)
    pace = _clamp(0.55 + 0.35 * roi, 0.55, 1.12)
    pace *= _clamp(0.72 + 0.28 * total_ratio, 0.72, 1.18)
    pace *= _clamp(0.88 + 0.12 * _cycle_index(o), 0.84, 1.12)
    target = s["budget0"] * frac * pace
    if day >= 27:
        target = s["budget0"] * frac

    if cash_after_research > 0 and not loss_stop:
        produce = _choose_production(
            s, o, day, weights, raw_weights, cash_after_research,
            target, committed)
        if produce:
            action["produce"] = produce
            added_fixed += PROD_COST[produce["evidence"]]
            committed += PROD_COST[produce["evidence"]]
            cash_after_research = max(0, cash_after_research - PROD_COST[produce["evidence"]])

    stock_factor = _stock_factor(o, day)
    media_reserve = 6200.0 if day <= 12 else 3600.0
    gap = target - committed
    if gap >= 0:
        post_budget = gap + media_reserve
    else:
        post_budget = max(0.0, gap + 0.45 * media_reserve)
    post_budget = min(post_budget, cash_after_research)
    if stock_factor <= 0.0:
        post_budget = 0.0
    elif stock_factor < 0.7:
        post_budget *= stock_factor
    if day >= 12 and roi < 0.68:
        post_budget *= 0.72
    has_fresh_asset = any(_int(a.get("uses"), 0) == 0 and _int(a.get("ready_day"), 99) <= day
                          for a in s["assets"].values())
    if day <= 12 and has_fresh_asset and not loss_stop:
        post_budget = max(post_budget, 5050.0)

    # New work near the end has little time to produce incremental orders.
    # Never use the old cumulative target as a reason for a final-day spending
    # burst; only already-proven organic placements remain eligible.
    late_cap = None
    if day == 24:
        late_cap = 15000.0
    elif day == 25:
        late_cap = 11000.0
    elif day == 26:
        late_cap = 8000.0
    elif day == 27:
        late_cap = 5200.0
    elif day >= 28:
        late_cap = 4300.0
    if late_cap is not None:
        post_budget = min(post_budget, late_cap)

    publishes = []
    if post_budget >= BASE_FEE["notes"] and stock_factor > 0 and not loss_stop:
        candidates = _make_publish_candidates(s, o, day, weights)
        used_assets = set()
        glo = _global_roi(s)
        max_posts = 2 if day < 10 else 4
        if glo > 0.95 and total_ratio >= 0.90:
            max_posts = 6
        if day >= 22 and glo > 0.80:
            max_posts = 5
        if day >= 25:
            max_posts = min(max_posts, 3)
        if day >= 27:
            max_posts = 1
        if day >= 12 and s.get("order_value", 185) < 95 and glo < 0.58:
            max_posts = 1
            post_budget = min(post_budget, 5600.0)
        elif total_ratio < 0.62 and day >= 10:
            max_posts = min(max_posts, 2)
        for cand in candidates:
            if len(publishes) >= max_posts:
                break
            aid = cand["aid"]
            ch = cand["channel"]
            if aid in used_assets:
                continue
            # Avoid repeatedly paying for a placement whose exact creative
            # has no evidence of response; still allow other channels/assets.
            cost = cand["max_cost"]
            bid = cand["bid"]
            if cost > post_budget:
                if ch != "search":
                    bid = 0
                    cost = BASE_FEE[ch]
                else:
                    avail_bid = int(post_budget - BASE_FEE[ch])
                    if avail_bid >= max(1, int(bid * 0.78)):
                        bid = avail_bid
                        cost = BASE_FEE[ch] + bid
                    else:
                        continue
            if cost > post_budget + 1e-6 or cost > cash_after_research + 1e-6:
                continue
            if cost > remaining - added_fixed + 1e-6:
                continue
            item = {"id": aid, "channel": ch, "bid_yuan": int(max(0, bid))}
            publishes.append(item)
            used_assets.add(aid)
            post_budget -= cost
            cash_after_research -= cost
            key = (day, aid, ch)
            scene = (s["assets"].get(aid) or {}).get("scene")
            evidence = (s["assets"].get(aid) or {}).get("evidence")
            ref = _int(((o.get("media") or {}).get(ch) or {}).get("reference_yuan"), 0)
            s["ledger"][key] = {
                "id": aid, "scene": scene, "evidence": evidence,
                "bid": int(bid), "ref": ref, "max_cost": cost,
                "actual": None,
            }
            if ch in ("notes", "video"):
                s["organic_days"].setdefault(aid, []).append(day)
            if s.get("first_post_day") is None:
                s["first_post_day"] = day
            if post_budget < BASE_FEE["notes"]:
                # Search can still fit, but there is no point scanning many
                # expensive organic candidates once the budget is exhausted.
                pass

    if publishes:
        action["publish"] = publishes

    # Final defensive validation of the current action's maximum reservation.
    def action_cost(a):
        total = RESEARCH_COST if "research" in a else 0
        if "produce" in a:
            total += PROD_COST[a["produce"]["evidence"]]
        for p in a.get("publish", []):
            total += BASE_FEE[p["channel"]] + max(0, _int(p["bid_yuan"], 0))
        return total

    while action_cost(action) > remaining and action.get("publish"):
        removed = action["publish"].pop()
        if not action["publish"]:
            action.pop("publish")
        # The defensive path is not expected; remove the corresponding ledger
        # entry as well so future reservation accounting stays conservative.
        for key, e in list(s["ledger"].items()):
            if key[0] == day and e.get("id") == removed["id"] and key[2] == removed["channel"]:
                s["ledger"].pop(key, None)
                break
    if action_cost(action) > remaining and "produce" in action:
        p = action.pop("produce")
        aid = p.get("id")
        if aid in s["assets"] and s["assets"][aid].get("local"):
            s["assets"].pop(aid, None)
    if action_cost(action) > remaining and "research" in action:
        action.pop("research")
        if s["research_requests"]:
            s["research_requests"].pop()

    # Record fixed commitments only after the final action has survived.
    final_fixed = 0
    if "research" in action:
        final_fixed += RESEARCH_COST
    if "produce" in action:
        final_fixed += PROD_COST[action["produce"]["evidence"]]
    # added_fixed was not previously added to fixed_spend; set the increment.
    s["fixed_spend"] += final_fixed
    s["last_action_cost"] = action_cost(action)
    return action


def decide(observation):
    """Exception-safe public entry point used by the delivery harness."""
    try:
        return _decide_impl(observation)
    except Exception:
        # An empty action is schema-valid and lets prior commitments continue.
        return {}


def _main():
    # Supports the common JSON-lines runner as well as direct import.
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            obs = json.loads(line)
            act = decide(obs)
        except Exception:
            # Never emit non-JSON diagnostics on the protocol stream.  The
            # empty action is valid and preserves the option to continue.
            act = {}
        sys.stdout.write(json.dumps(act, ensure_ascii=False, separators=(",", ":")) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    _main()
