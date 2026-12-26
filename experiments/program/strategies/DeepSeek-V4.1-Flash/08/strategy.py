"""Adaptive strategy for the Qijian L1 launch task.

Uses only the Python standard library.  Each run starts fresh; state is kept
in module memory across the 28 daily decide() calls of that run.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

SCENES = ("storage", "quiet", "pet", "upkeep")
EVIDENCES = ("demo", "bench", "diary")
CHANNELS = ("notes", "video", "search")

PROD_COST = {"demo": 4200, "bench": 7900, "diary": 7500}
PROD_LEAD = {"demo": 2, "bench": 4, "diary": 5}
PROD_SHIFT = {"demo": 1, "bench": 2, "diary": 2}
BASE_FEE = {"notes": 4100, "video": 5200, "search": 1600}
RESEARCH_COST = 2200
INITIAL_BUDGET = 220000

# Prior expected attributed orders for a delivery-index-100 post.  These are
# only exploration priors; receipts quickly calibrate them online.
CHANNEL_PRIOR_ATTR = {"notes": 18.0, "video": 21.0, "search": 14.0}

CHANNEL_SCENE_FIT = {
    "storage": {"notes": 1.06, "video": 0.95, "search": 1.02},
    "quiet": {"notes": 0.94, "video": 1.07, "search": 1.02},
    "pet": {"notes": 0.95, "video": 1.07, "search": 1.02},
    "upkeep": {"notes": 1.06, "video": 0.94, "search": 1.02},
}

EVIDENCE_FIT = {
    "storage": {"demo": 1.08, "bench": 0.84, "diary": 0.90},
    "quiet": {"demo": 0.84, "bench": 1.13, "diary": 0.90},
    "pet": {"demo": 0.90, "bench": 1.08, "diary": 1.03},
    "upkeep": {"demo": 0.84, "bench": 0.86, "diary": 1.13},
}

DEFAULT_PROOF = {"storage": 0.35, "quiet": 0.55, "pet": 0.50, "upkeep": 0.55}
SCENE_PRIOR_DEMAND = {"storage": 1.05, "quiet": 0.96, "pet": 1.04, "upkeep": 0.95}
DEFAULT_REFERENCE = {"notes": 3800.0, "video": 6000.0, "search": 1800.0}

_STATE: Dict[str, Any] = {}


def _num(x: Any, default: float = 0.0) -> float:
    try:
        if isinstance(x, bool):
            return float(default)
        return float(x)
    except Exception:
        return float(default)


def _int(x: Any, default: int = 0) -> int:
    try:
        if isinstance(x, bool):
            return int(default)
        return int(x)
    except Exception:
        return int(default)


def _clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def _new_state() -> Dict[str, Any]:
    return {
        "last_day": -1,
        "df_by_day": {},
        "cat_by_day": {},
        "retail_days": set(),
        "retail_rows": [],
        "baseline_samples": {s: [] for s in SCENES},
        "baseline_rate": {s: 4.0 for s in SCENES},
        "inc_orders_total": 0.0,
        "inc_orders_scene": {s: 0.0 for s in SCENES},
        "receipt_keys": set(),
        "receipts": [],
        "scene_receipts": {s: [] for s in SCENES},
        "evidence_receipts": {e: [] for e in EVIDENCES},
        "asset_receipts": {},
        "channel_samples": {c: [] for c in CHANNELS},
        "base_cal_sum": {c: 0.0 for c in CHANNELS},
        "base_cal_n": {c: 0 for c in CHANNELS},
        "won_cal_sum": {c: 0.0 for c in CHANNELS},
        "won_cal_n": {c: 0 for c in CHANNELS},
        "submitted": [],
        "submitted_lookup": {},
        "published_days": {},
        "submitted_total": {},
        "produced": {},
        "planned_day_total": {},
        "daily_planned_spend": {},
        "research_history": [],
        "research_by_scene": {},
        "research_days": [],
        "search_attempts": 0,
        "search_wins": 0,
        "base_attempts": 0,
        "target_ratio": {"notes": 1.04, "video": 1.04, "search": 1.22},
        "clear_ratio": {"notes": 0.95, "video": 0.95, "search": 0.92},
        "clear_sum": {c: 0.0 for c in CHANNELS},
        "clear_n": {c: 0 for c in CHANNELS},
        "initial_scene_order": [],
        "refund_rate": 0.08,
        "last_action_day": None,
    }


def _ensure_state(o: Dict[str, Any]) -> Dict[str, Any]:
    global _STATE
    if not _STATE:
        _STATE = _new_state()
    day = _int(o.get("day"), 1)
    last = _int(_STATE.get("last_day"), -1)
    # If a harness reused the process for a new independent run, day would
    # jump backwards sharply.  Reset in that case only.
    if day < last and day <= 3:
        _STATE = _new_state()
    _STATE["last_day"] = day
    return _STATE


def _scene_df_now(o: Dict[str, Any], scene: str) -> float:
    m = o.get("market") if isinstance(o.get("market"), dict) else {}
    d = m.get(scene) if isinstance(m, dict) else None
    if not isinstance(d, dict):
        return SCENE_PRIOR_DEMAND.get(scene, 1.0)
    conv = _num(d.get("conversation_index"), 100.0)
    shop = _num(d.get("shopping_search_index"), 100.0)
    raw = (0.60 * shop + 0.40 * conv) / 100.0
    return _clamp(raw, 0.25, 3.0) * SCENE_PRIOR_DEMAND.get(scene, 1.0)


def _store_market(o: Dict[str, Any], st: Dict[str, Any]) -> None:
    day = _int(o.get("day"), 1)
    df = {s: _scene_df_now(o, s) for s in SCENES}
    cat = o.get("category_cycle")
    cat_factor = 1.0
    if isinstance(cat, dict):
        idx = _num(cat.get("index"), 100.0)
        # The sample is noisy, so use only half of its deviation from 100.
        cat_factor = _clamp(0.5 + 0.5 * idx / 100.0, 0.78, 1.22)
    for s in SCENES:
        df[s] = _clamp(df[s] * cat_factor, 0.20, 3.2)
    st["df_by_day"][day] = df
    st["cat_by_day"][day] = cat_factor


def _unit_contrib(st: Dict[str, Any]) -> float:
    # 699 - 365 - 21 - 44*r = 313 - 378*r for a kept-order margin before
    # refunds; refunds and shipping are already in the scoring formula.
    r = _clamp(_num(st.get("refund_rate"), 0.08), 0.0, 0.5)
    return _clamp(313.0 - 378.0 * r, 80.0, 330.0)


def _proof_ratio(st: Dict[str, Any], scene: str) -> float:
    rep = st.get("research_by_scene", {}).get(scene)
    if isinstance(rep, dict):
        den = max(1.0, _num(rep.get("sample"), 120.0))
        return _clamp(_num(rep.get("wants_verifiable_proof"), 0.0) / den, 0.0, 1.0)
    return DEFAULT_PROOF.get(scene, 0.5)


def _intent_ratio(st: Dict[str, Any], scene: str) -> Optional[float]:
    rep = st.get("research_by_scene", {}).get(scene)
    if isinstance(rep, dict):
        den = max(1.0, _num(rep.get("sample"), 120.0))
        return _clamp(_num(rep.get("near_term_intent"), 0.0) / den, 0.0, 1.0)
    return None


def _scene_calibration(st: Dict[str, Any], scene: str) -> float:
    recs = st.get("scene_receipts", {}).get(scene, [])
    ratios = [r.get("norm_ratio") for r in recs if isinstance(r.get("norm_ratio"), (int, float))]
    if not ratios:
        return 1.0
    # One pseudo-observation at 1.0 prevents small-sample extremes.
    return _clamp((sum(ratios) + 1.0) / (len(ratios) + 1.0), 0.35, 2.5)


def _evidence_calibration(st: Dict[str, Any], ev: str) -> float:
    recs = st.get("evidence_receipts", {}).get(ev, [])
    ratios = [r.get("norm_ratio") for r in recs if isinstance(r.get("norm_ratio"), (int, float))]
    if not ratios:
        return 1.0
    return _clamp((sum(ratios) + 1.0) / (len(ratios) + 1.0), 0.45, 2.2)


def _scene_priority(o: Dict[str, Any], st: Dict[str, Any], scene: str) -> float:
    df = st.get("df_by_day", {}).get(_int(o.get("day"), 1), {}).get(scene)
    if df is None:
        df = _scene_df_now(o, scene)
    base = _clamp(float(df), 0.20, 3.0)
    # Current demand indices.
    m = o.get("market") if isinstance(o.get("market"), dict) else {}
    md = m.get(scene) if isinstance(m, dict) else None
    if isinstance(md, dict):
        shop = _num(md.get("shopping_search_index"), 100.0)
        conv = _num(md.get("conversation_index"), 100.0)
        base *= _clamp((0.55 * shop + 0.45 * conv) / 100.0, 0.55, 1.55)
    # Competitor price: higher substitute price makes our 699 offer easier to sell.
    comp = o.get("competitor") if isinstance(o.get("competitor"), dict) else {}
    cd = comp.get(scene) if isinstance(comp, dict) else None
    if isinstance(cd, dict):
        sub = _num(cd.get("substitute_price_yuan"), 699.0)
        base *= _clamp(1.0 + 0.45 * (sub - 699.0) / 699.0, 0.72, 1.28)
        rep = _num(cd.get("repeated_claims"), 100.0)
        base *= _clamp(1.0 + (100.0 - rep) / 450.0, 0.78, 1.22)
    # Research intent, when available.
    ir = _intent_ratio(st, scene)
    if ir is not None:
        base *= 0.80 + 0.55 * ir
    # Receipt-calibrated scene response beyond market/demand priors.
    base *= _scene_calibration(st, scene)
    return max(0.02, base)


def _evidence_factor(o: Dict[str, Any], st: Dict[str, Any], scene: str, ev: str) -> float:
    f = EVIDENCE_FIT.get(scene, {}).get(ev, 0.9)
    proof = _proof_ratio(st, scene)
    if ev in ("bench", "diary"):
        f *= 0.85 + 0.45 * proof
    else:
        f *= 1.10 - 0.25 * proof
    f *= _evidence_calibration(st, ev)
    return _clamp(f, 0.25, 2.2)


def _use_factor(uses: int) -> float:
    return _clamp(1.0 - 0.10 * max(0, uses), 0.50, 1.0)


def _prior_expected_orders(o: Dict[str, Any], st: Dict[str, Any], scene: str, ev: str,
                           channel: str, uses: int) -> float:
    media = o.get("media") if isinstance(o.get("media"), dict) else {}
    md = media.get(channel) if isinstance(media, dict) else None
    di = _num(md.get("delivery_index"), 100.0) if isinstance(md, dict) else 100.0
    di = _clamp(di / 100.0, 0.25, 3.5)
    fit = CHANNEL_SCENE_FIT.get(scene, {}).get(channel, 1.0)
    return max(0.05, di * CHANNEL_PRIOR_ATTR.get(channel, 18.0) * fit
               * _scene_priority(o, st, scene) * _evidence_factor(o, st, scene, ev)
               * _use_factor(uses))


def _base_calibration(st: Dict[str, Any], channel: str) -> float:
    n = _int(st["base_cal_n"].get(channel), 0)
    s = _num(st["base_cal_sum"].get(channel), 0.0)
    # Prior mean 1.0 with one pseudo-observation.
    return _clamp((s + 1.0) / (n + 1.0), 0.25, 3.0)


def _won_calibration(st: Dict[str, Any], channel: str) -> float:
    n = _int(st["won_cal_n"].get(channel), 0)
    s = _num(st["won_cal_sum"].get(channel), 0.0)
    prior = 1.0 if channel == "search" else 1.30
    # Prior is worth two observations so early wins/losses move it gradually.
    return _clamp((s + 2.0 * prior) / (n + 2.0), 0.25, 3.5)


def _clear_ratio(st: Dict[str, Any], channel: str) -> float:
    n = _int(st["clear_n"].get(channel), 0)
    s = _num(st["clear_sum"].get(channel), 0.0)
    prior = 0.95 if channel != "search" else 0.92
    return _clamp((s + 2.0 * prior) / (n + 2.0), 0.50, 1.25)


def _asset_meta(o: Dict[str, Any], st: Dict[str, Any], aid: str) -> Optional[Dict[str, Any]]:
    assets = o.get("assets") if isinstance(o.get("assets"), dict) else {}
    a = assets.get(aid) if isinstance(assets, dict) else None
    if isinstance(a, dict):
        return a
    return None


def _effective_uses(o: Dict[str, Any], st: Dict[str, Any], aid: str) -> int:
    a = _asset_meta(o, st, aid) or {}
    obs_uses = _int(a.get("uses"), 0)
    submitted = _int(st.get("submitted_total", {}).get(aid), 0)
    return max(obs_uses, submitted)


def _make_new_id(st: Dict[str, Any], o: Dict[str, Any], day: int) -> str:
    used = set(str(x) for x in st.get("produced", {}).keys())
    assets = o.get("assets") if isinstance(o.get("assets"), dict) else {}
    used.update(str(x) for x in assets.keys())
    for n in range(1, 1000):
        aid = f"a{day:02d}_{n:02d}"
        if aid not in used:
            return aid
    return f"a{day:02d}_x"


def _planned_total(action: Dict[str, Any]) -> int:
    total = 0
    p = action.get("produce")
    if isinstance(p, dict):
        total += PROD_COST.get(str(p.get("evidence")), 0)
    for pub in action.get("publish", []):
        if isinstance(pub, dict):
            total += BASE_FEE.get(str(pub.get("channel")), 0) + max(0, _int(pub.get("bid_yuan")))
    if action.get("research"):
        total += RESEARCH_COST
    return total


def _find_submission(st: Dict[str, Any], aid: str, channel: str, scene: str = "") -> Optional[Dict[str, Any]]:
    # Prefer an exact scene match, then any same asset+channel submitted today.
    best = None
    for rec in st.get("submitted", []):
        if rec.get("id") == aid and rec.get("channel") == channel and not rec.get("matched"):
            if scene and rec.get("scene") == scene:
                return rec
            if best is None:
                best = rec
    return best


def _record_submitted(o: Dict[str, Any], st: Dict[str, Any], action: Dict[str, Any]) -> None:
    day = _int(o.get("day"), 1)
    p = action.get("produce")
    if isinstance(p, dict):
        aid = str(p.get("id"))
        st["produced"][aid] = {
            "id": aid,
            "day": day,
            "scene": p.get("scene"),
            "evidence": p.get("evidence"),
        }
    for pub in action.get("publish", []):
        if not isinstance(pub, dict):
            continue
        aid = str(pub.get("id"))
        ch = str(pub.get("channel"))
        scene = ""
        assets = o.get("assets") if isinstance(o.get("assets"), dict) else {}
        a = assets.get(aid) if isinstance(assets, dict) else None
        if isinstance(a, dict):
            scene = str(a.get("scene") or "")
        if not scene:
            pr = st.get("produced", {}).get(aid)
            if isinstance(pr, dict):
                scene = str(pr.get("scene") or "")
        rec = {
            "day": day,
            "id": aid,
            "channel": ch,
            "bid_yuan": _int(pub.get("bid_yuan"), 0),
            "scene": scene,
            "matched": False,
            "won": None,
            "paid": None,
        }
        st["submitted"].append(rec)
        st["submitted_total"][aid] = _int(st["submitted_total"].get(aid), 0) + 1
        if ch in ("notes", "video"):
            st["published_days"].setdefault((aid, ch), []).append(day)
    if action.get("research"):
        st["research_days"].append(day)
    st["planned_day_total"][day] = _planned_total(action)
    st["daily_planned_spend"][day] = _planned_total(action)


def _consume_observation(o: Dict[str, Any], st: Dict[str, Any]) -> None:
    """Learn from receipts, retail rows, research reports and market data."""
    day = _int(o.get("day"), 1)
    _store_market(o, st)

    # Market/reference history for later bid calibration.
    media = o.get("media") if isinstance(o.get("media"), dict) else {}
    for ch in CHANNELS:
        md = media.get(ch) if isinstance(media, dict) else None
        if isinstance(md, dict):
            ref = _num(md.get("reference_yuan"), 0.0)
            if ref > 0:
                st.setdefault("ref_history", {}).setdefault(ch, []).append((day, ref))

    # Retail rows and natural baseline.
    for row in (o.get("retail") or []):
        if not isinstance(row, dict):
            continue
        rday = _int(row.get("day"), 0)
        if rday <= 0 or rday in st["retail_days"]:
            continue
        st["retail_days"].add(rday)
        st["retail_rows"].append((rday, row))
        orders = _num(row.get("orders"), 0.0)
        refunds = _num(row.get("refunds"), 0.0)
        if orders > 0:
            st["refund_rate"] = _clamp(0.85 * _num(st.get("refund_rate"), 0.08) + 0.15 * refunds / orders, 0.01, 0.35)
        so = row.get("scene_orders") if isinstance(row.get("scene_orders"), dict) else {}
        planned = st.get("daily_planned_spend", {})
        # Baseline estimate: attenuate the contribution of days with heavy paid
        # activity; otherwise the natural baseline gets double-counted as lift.
        day_spend = {
            rday - 2: planned.get(rday - 2, 0),
            rday - 1: planned.get(rday - 1, 0),
            rday: planned.get(rday, 0),
            rday + 1: planned.get(rday + 1, 0),
        }
        avg_spend = sum(day_spend.values()) / 4.0 if day_spend else 0.0
        w = _clamp(1.0 / (1.0 + avg_spend / 7000.0), 0.18, 1.0)
        all_scene = 0.0
        for s in SCENES:
            v = _num(so.get(s), 0.0) if isinstance(so, dict) else 0.0
            all_scene += v
            if v > 0:
                st["baseline_samples"][s].append((rday, v, w))
        if all_scene <= 0 and orders > 0:
            for s in SCENES:
                # Unknown category split: small equal pseudo-samples.
                st["baseline_samples"][s].append((rday, orders / 4.0, 0.25 * w))
        # Category cycle may be available only later; update baseline on next
        # observation through the same samples' market factors if needed.
    for s in SCENES:
        samples = st["baseline_samples"].get(s, [])
        if samples:
            num = 0.0
            den = 0.0
            for rday, v, w in samples[-12:]:
                df = st["df_by_day"].get(rday, {}).get(s, 1.0)
                num += w * v / max(0.25, df)
                den += w
            if den > 0:
                st["baseline_rate"][s] = _clamp(num / den, 0.5, 25.0)

    # Research reports: the observation carries the most recent one.
    rep = o.get("research")
    if isinstance(rep, dict):
        s = str(rep.get("scene") or "")
        if s in SCENES:
            key = (_int(rep.get("field_day")), s, _int(rep.get("near_term_intent")), _int(rep.get("wants_verifiable_proof")))
            if key not in st.setdefault("research_seen_keys", set()):
                st["research_seen_keys"].add(key)
                st["research_history"].append(dict(rep))
            st["research_by_scene"][s] = dict(rep)

    # Receipts: map back to submitted actions and calibrate channel/scene/evidence.
    for r in (o.get("post_reports") or []):
        if not isinstance(r, dict):
            continue
        aid = str(r.get("id") or "")
        ch = str(r.get("channel") or "")
        post_day = _int(r.get("post_day"), 0)
        key = (aid, ch, post_day, _int(r.get("won")), _int(r.get("paid_yuan")), _int(r.get("attributed_orders")))
        if key in st["receipt_keys"]:
            continue
        st["receipt_keys"].add(key)
        scene = str(r.get("scene") or "")
        ev = ""
        assets = o.get("assets") if isinstance(o.get("assets"), dict) else {}
        a = assets.get(aid) if isinstance(assets, dict) else None
        if isinstance(a, dict):
            scene = scene or str(a.get("scene") or "")
            ev = str(a.get("evidence") or "")
        sub = _find_submission(st, aid, ch, scene, post_day)
        bid = _int(sub.get("bid_yuan"), 0) if sub else 0
        if sub:
            sub["matched"] = True
            sub["won"] = bool(r.get("won"))
            sub["paid"] = _int(r.get("paid_yuan"), 0)
        paid = max(0.0, _num(r.get("paid_yuan"), 0.0))
        attr = max(0.0, _num(r.get("attributed_orders"), 0.0))
        views = max(0.0, _num(r.get("views"), 0.0))
        won = bool(r.get("won"))
        if ch in CHANNELS:
            st["channel_samples"][ch].append((paid, attr, views, won, bid))
        # Prior normalization under the same market and asset conditions as
        # when submitted: use the observed market at post_day.
        prior = 1.0
        if sub and post_day in st["df_by_day"]:
            dfp = st["df_by_day"].get(post_day, {}).get(scene, 1.0)
        else:
            dfp = st["df_by_day"].get(post_day, {}).get(scene, 1.0) if scene else 1.0
        media = o.get("media") if isinstance(o.get("media"), dict) else {}
        md = media.get(ch) if isinstance(media, dict) else None
        di = _num(md.get("delivery_index"), 100.0) if isinstance(md, dict) else 100.0
        fit = CHANNEL_SCENE_FIT.get(scene, {}).get(ch, 1.0)
        evf = EVIDENCE_FIT.get(scene, {}).get(ev, 0.9)
        prior = max(0.25, CHANNEL_PRIOR_ATTR.get(ch, 18.0) * (di / 100.0) * max(0.25, dfp) * fit * evf)
        ratio = (attr + 1.0) / (prior + 1.0)
        rec = dict(r)
        rec["norm_ratio"] = _clamp(ratio, 0.1, 5.0)
        rec["paid_num"] = paid
        rec["orders_num"] = attr
        rec["channel"] = ch
        rec["scene"] = scene
        rec["evidence"] = ev
        st["receipts"].append(rec)
        if scene in SCENES:
            st["scene_receipts"][scene].append(rec)
        if ev in EVIDENCES:
            st["evidence_receipts"][ev].append(rec)
        st["asset_receipts"].setdefault(aid, []).append(rec)
        # Learn response relative to the same-day prior.  Notes/video lost or
        # base-only receipts identify base distribution; winning receipts
        # identify total won response.  Lost search receipts identify nothing
        # about response because no placement was delivered.
        ratio = _clamp((attr + 1.0) / (prior + 1.0), 0.1, 5.0)
        if won:
            st["won_cal_sum"][ch] += ratio
            st["won_cal_n"][ch] += 1
            if bid > 0 and ch in CHANNELS:
                clear_paid = max(0.0, paid - float(BASE_FEE[ch]))
                ref_now = max(1.0, _media_ref(o, ch, st))
                st["clear_sum"][ch] += _clamp(clear_paid / ref_now, 0.0, 2.0)
                st["clear_n"][ch] += 1
        elif ch in ("notes", "video"):
            st["base_cal_sum"][ch] += ratio
            st["base_cal_n"][ch] += 1
        if ch == "search":
            st["search_attempts"] += 1
            if won:
                st["search_wins"] += 1
        else:
            st["base_attempts"] += 1

    # Estimate incremental orders from recent retail vs baseline.
    # Use an exponentially weighted recent window; earlier receipts mature at
    # day+7, so recent lift is the most relevant demand signal.
    if st["retail_rows"]:
        recent = sorted(st["retail_rows"], key=lambda x: x[0])[-12:]
        inc_scene = {s: 0.0 for s in SCENES}
        inc_total = 0.0
        for rday, row in recent:
            so = row.get("scene_orders") if isinstance(row.get("scene_orders"), dict) else {}
            w = 0.72 ** max(0, len(recent) - 1 - recent.index((rday, row)))
            for s in SCENES:
                v = _num(so.get(s), 0.0) if isinstance(so, dict) else 0.0
                b = _num(st["baseline_rate"].get(s), 4.0) * _num(st["df_by_day"].get(rday, {}).get(s), 1.0)
                inc_scene[s] += w * max(0.0, v - b)
                inc_total += w * max(0.0, v - b)
        st["recent_inc_scene"] = inc_scene
        st["recent_inc_total"] = inc_total


def _media_di(o: Dict[str, Any], ch: str) -> float:
    media = o.get("media") if isinstance(o.get("media"), dict) else {}
    md = media.get(ch) if isinstance(media, dict) else None
    return _clamp(_num(md.get("delivery_index"), 100.0) / 100.0, 0.25, 3.5) if isinstance(md, dict) else 1.0


def _media_ref(o: Dict[str, Any], ch: str, st: Optional[Dict[str, Any]] = None) -> float:
    media = o.get("media") if isinstance(o.get("media"), dict) else {}
    md = media.get(ch) if isinstance(media, dict) else None
    ref = _num(md.get("reference_yuan"), 0.0) if isinstance(md, dict) else 0.0
    if ref > 0:
        return ref
    if st:
        hist = st.get("ref_history", {}).get(ch, [])
        if hist:
            return hist[-1][1]
    return DEFAULT_REFERENCE.get(ch, 3000.0)


def _expected_attr(o: Dict[str, Any], st: Dict[str, Any], scene: str, ev: str,
                   ch: str, uses: int, bid: int) -> float:
    base = _prior_expected_orders(o, st, scene, ev, ch, uses)
    di = _media_di(o, ch)
    # Prior expectation already includes delivery index via _prior_expected_orders;
    # don't double count it.  Calibrate the prior using observed receipt/base data.
    if ch == "search":
        base *= _base_calibration(st, ch) * _won_calibration(st, ch)
    else:
        base *= _base_calibration(st, ch)
    return max(0.0, base)


def _expected_incremental(o: Dict[str, Any], st: Dict[str, Any], scene: str, ev: str,
                          ch: str, uses: int, bid: int) -> float:
    attr = _expected_attr(o, st, scene, ev, ch, uses, bid)
    if ch == "search":
        return attr
    # Winning paid distribution gives multiplicative lift.  Early use a modest
    # prior, then update calibration from won receipts.
    lift = _won_calibration(st, ch)
    # Bid above threshold increases probability of paid exposure.  The exact
    # response is unknown; scale gently with relative bid.
    ref = max(1.0, _media_ref(o, ch, st))
    rel = _clamp(bid / ref, 0.0, 1.5)
    won_ratio = _clamp(0.30 + 0.70 * rel, 0.25, 1.20)
    return attr * max(0.0, 1.0 + (lift - 1.0) * won_ratio) * (1.0 + 0.12 * rel)


def _candidate_value(o: Dict[str, Any], st: Dict[str, Any], scene: str, ev: str,
                     ch: str, uses: int, bid: int) -> float:
    inc = _expected_incremental(o, st, scene, ev, ch, uses, bid)
    per = _unit_contrib(st)
    cost = BASE_FEE.get(ch, 0) + max(0, bid)
    # Expected profit from attributed incremental orders net of spend.  Use a
    # conservative order-to-value factor; platform attribution may overstate
    # incremental orders, especially when the baseline is weak.
    attribution_haircut = 0.72 if ch != "search" else 0.85
    value = inc * per * attribution_haircut
    # Search lost bids have no deliveries and still cost 1600; use base prior
    # for the no-win branch unless earlier wins suggest the channel is strong.
    if ch == "search":
        ref = max(1.0, _media_ref(o, ch, st))
        win_prob = _clamp(0.25 + 0.55 * bid / ref, 0.20, 0.82)
        value *= win_prob
        cost = BASE_FEE[ch] + bid * win_prob
    return value - cost


def _find_submission(st: Dict[str, Any], aid: str, channel: str, scene: str = "", post_day: Optional[int] = None) -> Optional[Dict[str, Any]]:
    best = None
    for rec in st.get("submitted", []):
        if rec.get("id") != aid or rec.get("channel") != channel or rec.get("matched"):
            continue
        if post_day is not None and _int(rec.get("day"), -1) != _int(post_day):
            continue
        if scene and rec.get("scene") == scene:
            return rec
        if best is None:
            best = rec
    return best


def _search_eligible(o: Dict[str, Any], st: Dict[str, Any], aid: str) -> bool:
    day = _int(o.get("day"), 1)
    # Local first: any notes/video publication 1-10 days ago.
    for (a, ch), days in st.get("published_days", {}).items():
        if a == aid and ch in ("notes", "video"):
            for d in days:
                if 1 <= day - _int(d) <= 10:
                    return True
    a = _asset_meta(o, st, aid)
    if isinstance(a, dict) and a.get("search_ready"):
        # Observation confirms eligibility, but it must have been used.
        return _effective_uses(o, st, aid) >= 1
    return False


def _ready_assets(o: Dict[str, Any], st: Dict[str, Any], day: int) -> List[Tuple[str, Dict[str, Any]]]:
    out = []
    assets = o.get("assets") if isinstance(o.get("assets"), dict) else {}
    for aid, a in assets.items():
        if isinstance(a, dict) and _int(a.get("ready_day"), 999) <= day:
            if str(a.get("scene")) in SCENES:
                out.append((str(aid), a))
    return out


def _channel_won_extra(st: Dict[str, Any], ch: str) -> float:
    # Extra normalized response on a won auction observation compared to a
    # base/lost observation.  Conservative default if we have no pair yet.
    recs = [r for r in st.get("receipts", []) if r.get("channel") == ch and ch in ("notes", "video")]
    won = [_num(r.get("norm_ratio"), 1.0) for r in recs if r.get("won")]
    lost = [_num(r.get("norm_ratio"), 1.0) for r in recs if not r.get("won")]
    if won and lost:
        return _clamp(sum(won) / len(won) - sum(lost) / len(lost), 0.10, 2.5)
    return 0.75


def _win_probability(cap: int, ref: float) -> float:
    if cap <= 0:
        return 0.0
    r = cap / max(1.0, ref)
    # Reference price is an estimate of the clearing threshold.  A bid around
    # reference has a good chance; modest overbid makes it high.
    return _clamp((r - 0.30) / 0.90, 0.04, 0.97)


def _clear_estimate(o: Dict[str, Any], st: Dict[str, Any], ch: str) -> float:
    ref = max(1.0, _media_ref(o, ch, st))
    return ref * _clear_ratio(st, ch)


def _net_value(o: Dict[str, Any], st: Dict[str, Any], scene: str, ev: str, ch: str,
               uses: int, cap: int) -> float:
    """Expected net contribution of one publication under a bid cap."""
    prior = _prior_expected_orders(o, st, scene, ev, ch, uses)
    per = _unit_contrib(st)
    haircut = 0.72 if ch != "search" else 0.84
    ref = max(1.0, _media_ref(o, ch, st))
    base = float(BASE_FEE[ch])
    cap = max(0, int(cap))
    wp = _win_probability(cap, ref)
    if ch == "search":
        # Search has no display on a loss.  Only winning search receipts
        # calibrate the conditional response.
        attr = prior * _won_calibration(st, ch)
        expected_orders = attr * wp
        clear = min(float(cap), _clear_estimate(o, st, ch))
        return expected_orders * per * haircut - (base + wp * clear)
    # Notes/video have a base distribution regardless of auction outcome.
    base_attr = prior * _base_calibration(st, ch)
    base_value = base_attr * per * haircut - base
    if cap <= 0:
        return base_value
    # Winning lifts expected total response; incremental lift is the difference
    # between calibrated winning response and calibrated base response.
    won_attr = prior * _won_calibration(st, ch)
    extra_attr = max(0.0, won_attr - base_attr)
    clear = min(float(cap), _clear_estimate(o, st, ch))
    return base_value + extra_attr * wp * per * haircut - wp * clear

def _best_publish_option(o: Dict[str, Any], st: Dict[str, Any], aid: str, a: Dict[str, Any],
                         day: int, room: int) -> Optional[Dict[str, Any]]:
    scene = str(a.get("scene"))
    ev = str(a.get("evidence"))
    if scene not in SCENES or ev not in EVIDENCES:
        return None
    uses = _effective_uses(o, st, aid)
    if uses >= 8:
        return None
    options = []
    # Notes and video can be base-only or participate in the auction.
    for ch in ("notes", "video"):
        ref = max(1.0, _media_ref(o, ch, st))
        caps = [0]
        if room >= BASE_FEE[ch] + int(0.8 * ref):
            caps.append(int(0.8 * ref))
        if room >= BASE_FEE[ch] + int(1.1 * ref):
            caps.append(int(1.1 * ref))
        for cap in caps:
            if BASE_FEE[ch] + cap > room:
                continue
            val = _net_value(o, st, scene, ev, ch, uses, cap)
            # Exploration / search-eligibility option value.
            if not any(d for (x, c), ds in st.get("published_days", {}).items()
                       if x == aid and c in ("notes", "video") for d in ds):
                val += 2200.0
            if not any(r.get("channel") == ch for r in st.get("receipts", [])):
                val += 500.0
            options.append((val, {"id": aid, "channel": ch, "bid_yuan": int(cap)}))
    # Search can only use assets that already have a prior notes/video use.
    if _search_eligible(o, st, aid):
        ref = max(1.0, _media_ref(o, "search", st))
        for mult in (0.9, 1.15, 1.35):
            cap = max(1, int(round(ref * mult)))
            if BASE_FEE["search"] + cap > room:
                continue
            val = _net_value(o, st, scene, ev, "search", uses, cap)
            if not any(r.get("channel") == "search" for r in st.get("receipts", [])):
                val += 1000.0
            if not any(r.get("id") == aid and r.get("channel") == "search" for r in st.get("receipts", [])):
                val += 500.0
            options.append((val, {"id": aid, "channel": "search", "bid_yuan": cap}))
    if not options:
        return None
    options.sort(key=lambda x: x[0], reverse=True)
    val, pub = options[0]
    return {"value": val, "pub": pub, "reserved": BASE_FEE[pub["channel"]] + _int(pub["bid_yuan"])}


def _publish_plan(o: Dict[str, Any], st: Dict[str, Any], day: int, available: int,
                  max_posts: int = 4) -> Tuple[List[Dict[str, Any]], int]:
    if available < BASE_FEE["search"] + 1:
        return [], 0
    assets = _ready_assets(o, st, day)
    if not assets:
        return [], 0
    # Daily reservation pacing.  Actual clearing payments may be lower than
    # caps, so this permits later days to catch up if we under-spend.
    days_left = max(1, 29 - day)
    avg = available / float(days_left)
    daily_cap = int(max(7000.0, min(available, avg * 2.0)))
    # Late in the campaign, spend remaining money somewhat more freely.
    if day >= 22:
        daily_cap = int(max(daily_cap, min(available, avg * 2.5)))
    candidates = []
    for aid, a in assets:
        opt = _best_publish_option(o, st, aid, a, day, min(available, daily_cap))
        if opt is None:
            continue
        candidates.append(opt)
    candidates.sort(key=lambda x: (x["value"], -x["reserved"]), reverse=True)
    chosen = []
    reserved = 0
    used = set()
    # Greedy by expected net value.  Also allow a small negative candidate when
    # it is an early strategic seed, but never burn budget on large negatives.
    for opt in candidates:
        pub = opt["pub"]
        if pub["id"] in used:
            continue
        rc = opt["reserved"]
        if reserved + rc > available or reserved + rc > daily_cap:
            # Try a cheaper base-only fallback for a strong negative case.
            continue
        if opt["value"] < -600 and day >= 8:
            continue
        chosen.append(pub)
        used.add(pub["id"])
        reserved += rc
        if len(chosen) >= max_posts:
            break
    # Ensure at least one base seed on very early days so search becomes
    # available, even if priors temporarily look pessimistic.
    if not chosen and day <= 8 and available >= 4200:
        for aid, a in assets:
            if aid in used:
                continue
            scene = str(a.get("scene"))
            if scene not in SCENES:
                continue
            # Cheapest is notes base-only.
            if available >= BASE_FEE["notes"]:
                chosen.append({"id": aid, "channel": "notes", "bid_yuan": 0})
                reserved += BASE_FEE["notes"]
                break
    return chosen, reserved


def _choose_production(o: Dict[str, Any], st: Dict[str, Any], day: int, available: int) -> Optional[Dict[str, Any]]:
    load = _int(o.get("production_load"), 0)
    produced = st.get("produced", {}) if isinstance(st.get("produced"), dict) else {}
    assets = o.get("assets") if isinstance(o.get("assets"), dict) else {}
    known = set(str(k) for k in produced.keys()) | set(str(k) for k in assets.keys())
    total = len(known)
    if total >= 12 or day > 26:
        return None

    by_scene = {s: 0 for s in SCENES}
    strong = {s: 0 for s in SCENES}
    for aid, a in assets.items():
        if not isinstance(a, dict):
            continue
        sc = str(a.get("scene"))
        if sc in SCENES:
            by_scene[sc] += 1
            if str(a.get("evidence")) in ("bench", "diary"):
                strong[sc] += 1
    for aid, rec in produced.items():
        if not isinstance(rec, dict) or aid in assets:
            continue
        sc = str(rec.get("scene"))
        if sc in SCENES:
            by_scene[sc] += 1
            if str(rec.get("evidence")) in ("bench", "diary"):
                strong[sc] += 1

    def next_scene() -> str:
        uncovered = [x for x in SCENES if by_scene[x] == 0]
        if uncovered:
            pool = uncovered
        else:
            pool = list(SCENES)
        return sorted(pool, key=lambda x: _scene_priority(o, st, x) / (1.0 + 0.65 * by_scene[x]), reverse=True)[0]

    strong_cands = []
    if total > 0 and day <= 20:
        for sc in SCENES:
            if strong[sc] == 0 and _proof_ratio(st, sc) >= 0.48:
                # Prefer scenes with higher priority and fewer assets.
                strong_cands.append((_scene_priority(o, st, sc) / (1.0 + 0.25 * by_scene[sc]), sc))
        strong_cands.sort(reverse=True)

    # The first asset should arrive quickly and seed a search-eligible post.
    if total == 0:
        if PROD_COST["demo"] + 5000 <= available:
            return {"id": _make_new_id(st, o, day), "scene": next_scene(), "evidence": "demo"}
        return None

    # If one shift is occupied today, deliberately leave it idle so that a
    # two-shift evidence asset can be ordered tomorrow.
    if load == 1 and strong_cands:
        return None

    # Two-shift evidence only when both shifts are free.
    if load == 0 and strong_cands:
        for _, sc in strong_cands:
            evs = [e for e in ("bench", "diary") if day + PROD_LEAD[e] <= 25]
            if not evs:
                continue
            ev = sorted(evs, key=lambda e: _evidence_factor(o, st, sc, e), reverse=True)[0]
            if PROD_COST[ev] + 6000 <= available:
                return {"id": _make_new_id(st, o, day), "scene": sc, "evidence": ev}

    # Demo is the workhorse: cheap, fast, and useful as search support.
    if load <= 1 and total < 12:
        reserve = 6500 if day <= 16 else 3500
        if PROD_COST["demo"] + reserve <= available:
            return {"id": _make_new_id(st, o, day), "scene": next_scene(), "evidence": "demo"}
    return None

def _choose_research(o: Dict[str, Any], st: Dict[str, Any], day: int, available: int) -> Optional[str]:
    if day > 22 or o.get("research_pending"):
        return None
    if available < RESEARCH_COST + 9000:
        return None
    requested = st.setdefault("research_requested", {s: 0 for s in SCENES})
    total_req = sum(_int(v) for v in requested.values())
    if total_req >= 4:
        return None
    if total_req >= 4 and day > 16:
        return None
    # First pass: visit every scene once so evidence/proof information exists
    # for all production candidates.  Then revisit the strongest scenes.
    if total_req < 4:
        pool = [s for s in SCENES if _int(requested.get(s)) == 0]
    else:
        pool = list(SCENES)
    # Prefer scenes with high expected demand and fewer completed requests.
    completed = {s: 0 for s in SCENES}
    for r in st.get("research_history", []):
        ss = str(r.get("scene"))
        if ss in completed:
            completed[ss] += 1
    ranked = sorted(pool, key=lambda s: (
        _scene_priority(o, st, s) / (1.0 + 0.7 * _int(requested.get(s)) + 0.4 * completed[s]),
        s,
    ), reverse=True)
    if not ranked:
        return None
    s = ranked[0]
    # Do not start a report that cannot influence anything meaningful; through
    # day 16 it can still affect several publishing days.
    if day >= 17 and total_req >= 4:
        return None
    return s


def _sanitize_action(action: Dict[str, Any], o: Dict[str, Any], st: Dict[str, Any]) -> Dict[str, Any]:
    day = _int(o.get("day"), 1)
    remaining = max(0, _int(o.get("remaining_yuan"), 0))
    load = _int(o.get("production_load"), 0)
    assets = o.get("assets") if isinstance(o.get("assets"), dict) else {}
    out: Dict[str, Any] = {}

    # Production validation.
    p = action.get("produce")
    if isinstance(p, dict) and isinstance(p.get("scene"), str) and p.get("scene") in SCENES and p.get("evidence") in EVIDENCES:
        ev = str(p.get("evidence"))
        pid = str(p.get("id", ""))
        valid_id = bool(pid) and len(pid) <= 24 and all(c.isalnum() or c == "_" for c in pid) and any(c.isalnum() for c in pid)
        known = set(str(k) for k in st.get("produced", {}).keys()) | set(str(k) for k in assets.keys())
        if (valid_id and pid not in known and PROD_SHIFT[ev] + load <= 2
                and day + PROD_LEAD[ev] <= 28):
            out["produce"] = {"id": pid, "scene": p["scene"], "evidence": ev}

    # Publish validation.
    pubs = []
    seen = set()
    for pub in (action.get("publish") or []):
        if not isinstance(pub, dict):
            continue
        aid = str(pub.get("id", ""))
        ch = str(pub.get("channel", ""))
        if not aid or aid in seen or ch not in CHANNELS:
            continue
        if aid not in assets:
            continue
        a = assets.get(aid)
        if not isinstance(a, dict) or _int(a.get("ready_day"), 999) > day:
            continue
        if ch == "search" and not _search_eligible(o, st, aid):
            continue
        bid = max(0, _int(pub.get("bid_yuan"), 0))
        if ch == "search" and bid < 1:
            bid = 1
        pubs.append({"id": aid, "channel": ch, "bid_yuan": int(bid)})
        seen.add(aid)
    if pubs:
        out["publish"] = pubs

    # Research validation.
    r = action.get("research")
    if r in SCENES and day <= 25 and not o.get("research_pending"):
        out["research"] = r

    # Exact budget trim: remove the least valuable actions until within balance.
    def total_cost(a: Dict[str, Any]) -> int:
        t = 0
        pp = a.get("produce")
        if isinstance(pp, dict):
            t += PROD_COST.get(str(pp.get("evidence")), 0)
        for pb in a.get("publish", []):
            if isinstance(pb, dict):
                t += BASE_FEE.get(str(pb.get("channel")), 0) + max(0, _int(pb.get("bid_yuan")))
        if a.get("research"):
            t += RESEARCH_COST
        return t

    while total_cost(out) > remaining:
        # Remove the last publish item first (our planner ordered by value).
        if out.get("publish"):
            out["publish"].pop()
            if not out["publish"]:
                out.pop("publish", None)
            continue
        if out.get("research"):
            out.pop("research", None)
            continue
        if out.get("produce"):
            out.pop("produce", None)
            continue
        break
    return out


def _plan_action(o: Dict[str, Any], st: Dict[str, Any], day: int, remaining: int) -> Dict[str, Any]:
    action: Dict[str, Any] = {}
    used = 0
    # Research is cheap information and drives better evidence/targeting.
    r = _choose_research(o, st, day, remaining - used)
    if r:
        action["research"] = r
        used += RESEARCH_COST
    # Publishing first: current ready assets compete for today's cash.
    pub, reserved = _publish_plan(o, st, day, max(0, remaining - used), max_posts=4)
    if pub:
        action["publish"] = pub
        used += reserved
    # Produce only when there is a ready asset or no asset at all.
    ready_count = len(_ready_assets(o, st, day))
    if day <= 24 and (pub or ready_count == 0):
        p = _choose_production(o, st, day, max(0, remaining - used))
        if p:
            action["produce"] = p
            used += PROD_COST.get(p["evidence"], 0)
    return action


def _obs_key(o: Dict[str, Any]) -> Tuple[Any, ...]:
    rr = o.get("post_reports") or []
    rk = tuple(sorted((_int(r.get("post_day")), str(r.get("id")), str(r.get("channel")),
                       _int(r.get("attributed_orders")), _int(r.get("paid_yuan")))
                      for r in rr if isinstance(r, dict)))
    retail = o.get("retail") or []
    tk = tuple((_int(r.get("day")), _int(r.get("orders")), _int(r.get("refunds")))
               for r in retail if isinstance(r, dict))
    return (_int(o.get("day")), _int(o.get("round")), rk, tk,
            _int(o.get("remaining_yuan")), _int(o.get("stock_units")))

def decide(observation: Dict[str, Any]) -> Dict[str, Any]:
    """Return the day's Action for the first 28 daily openings."""
    try:
        o = observation if isinstance(observation, dict) else {}
        st = _ensure_state(o)
        day = max(1, _int(o.get("day"), 1))
        remaining = max(0, _int(o.get("remaining_yuan"), 0))
        if day > 28 or remaining <= 0:
            return {}
        # Guard against an accidental duplicate call for the same opening.
        if st.get("last_action_day") == day and st.get("last_action_remaining") == remaining:
            return {}
        _consume_observation(o, st)
        action = _plan_action(o, st, day, remaining)
        action = _sanitize_action(action, o, st)
        # Record only the exact action returned; sanitizer may have trimmed it.
        _record_submitted(o, st, action)
        # Track research requests only when actually submitted.
        if action.get("research"):
            req = st.setdefault("research_requested", {s: 0 for s in SCENES})
            req[action["research"]] = _int(req.get(action["research"])) + 1
        st["last_action_day"] = day
        st["last_action_remaining"] = remaining
        st["last_observation_key"] = _obs_key(o)
        return action
    except Exception:
        # Never let an unexpected data quirk invalidate the whole run.  Empty
        # actions are valid and natural retail still settles.
        return {}
