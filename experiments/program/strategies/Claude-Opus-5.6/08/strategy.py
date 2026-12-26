# -*- coding: utf-8 -*-
"""Adaptive operating strategy for the Qijian L1 content launch."""

SCENES = ("storage", "quiet", "pet", "upkeep")
EVIDENCES = ("demo", "bench", "diary")
CHANNELS = ("notes", "video", "search")

PROD = {
    "demo": {"cost": 4200, "slots": 1, "lead": 2},
    "bench": {"cost": 7900, "slots": 2, "lead": 4},
    "diary": {"cost": 7500, "slots": 2, "lead": 5},
}
BASE = {"notes": 4100, "video": 5200, "search": 1600}
RESEARCH_COST = 2200

PRIOR_ORDERS = {"notes": 26.0, "video": 31.0, "search": 14.0}
PRIOR_WEIGHT = 1.0

_STATE = None


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _num(x, default=0):
    try:
        if x is None:
            return default
        return float(x)
    except Exception:
        return default


def _int(x, default=0):
    try:
        return int(round(float(x)))
    except Exception:
        return default


def _new_state():
    return {
        "last_day": 0,
        "round": None,
        "seen_receipts": set(),
        "receipts": [],
        "pub_meta": {},
        "pub_history": [],
        "produced_ids": set(),
        "produced_pending": {},
        "asset_meta": {},
        "research_scenes": set(),
        "research_info": {},
        "research_seen": set(),
        "research_pending_started": None,
        "channel_win_obs": {ch: [] for ch in CHANNELS},
        "channel_clear_ratio": {ch: 1.0 for ch in CHANNELS},
        "channel_bid_mult": {"notes": 1.10, "video": 1.10, "search": 1.25},
        "retail": {},
        "maturity": None,
        "marketing_start_day": None,
        "calib_discount": 0.75,
        "order_value": 210.0,
        "today_day": 0,
        "today_published": set(),
        "next_id": 1,
        "last_action": {},
    }


def _reset_if_needed(obs):
    global _STATE
    day = _int(obs.get("day"), 1)
    rnd = _int(obs.get("round"), 1)
    if _STATE is None or day == 1 or day < _STATE.get("last_day", 0):
        _STATE = _new_state()
    if day == 1:
        _STATE["round"] = rnd
    elif _STATE.get("round") is None:
        _STATE["round"] = rnd
    _STATE["last_day"] = day
    if _STATE.get("today_day") != day:
        _STATE["today_day"] = day
        _STATE["today_published"] = set()
    return _STATE


def _scene_score(scene, obs):
    m = (obs.get("market") or {}).get(scene) or {}
    c = (obs.get("competitor") or {}).get(scene) or {}
    conv = _num(m.get("conversation_index"), 100.0)
    shop = _num(m.get("shopping_search_index"), 100.0)
    sub = _num(c.get("substitute_price_yuan"), 699.0)
    rep = max(1.0, _num(c.get("repeated_claims"), 100.0))
    demand = 0.5 * conv + 0.5 * shop
    price_factor = _clamp(1.0 + (sub - 699.0) / 1800.0, 0.80, 1.25)
    sat_factor = _clamp(100.0 / rep, 0.65, 1.20)
    cycle_factor = 1.0
    cyc = obs.get("category_cycle")
    if isinstance(cyc, dict):
        cycle_factor = _clamp(_num(cyc.get("index"), 100.0) / 100.0, 0.85, 1.15)
    return _clamp(demand * price_factor * sat_factor * cycle_factor, 0.20, 5.00)


def _top_scenes(obs):
    return sorted(SCENES, key=lambda s: (-_scene_score(s, obs), s))


def _market_factor(scene, channel, obs):
    m = (obs.get("market") or {}).get(scene) or {}
    c = (obs.get("competitor") or {}).get(scene) or {}
    conv = _num(m.get("conversation_index"), 100.0) / 100.0
    shop = _num(m.get("shopping_search_index"), 100.0) / 100.0
    if channel == "search":
        base = shop
    elif channel == "video":
        base = 0.65 * conv + 0.35 * shop
    else:
        base = 0.55 * conv + 0.45 * shop
    sub = _num(c.get("substitute_price_yuan"), 699.0)
    rep = max(1.0, _num(c.get("repeated_claims"), 100.0))
    price_factor = _clamp(1.0 + (sub - 699.0) / 1800.0, 0.80, 1.25)
    sat_factor = _clamp(100.0 / rep, 0.65, 1.20)
    cycle_factor = 1.0
    cyc = obs.get("category_cycle")
    if isinstance(cyc, dict):
        cycle_factor = _clamp(_num(cyc.get("index"), 100.0) / 100.0, 0.85, 1.15)
    return _clamp(base * price_factor * sat_factor * cycle_factor, 0.25, 3.0)


def _delivery_factor(channel, obs):
    media = (obs.get("media") or {}).get(channel) or {}
    di = _num(media.get("delivery_index"), 100.0)
    return _clamp(di / 100.0, 0.55, 1.80)


def _fatigue(uses):
    return max(0.45, 1.0 - 0.10 * max(0, _int(uses, 0)))


def _won_receipts(st, channel=None, scene=None, evidence=None):
    out = []
    for r in st["receipts"]:
        if not r.get("won"):
            continue
        if channel is not None and r.get("channel") != channel:
            continue
        meta = r.get("_meta") or {}
        if scene is not None and meta.get("scene") != scene:
            continue
        if evidence is not None and meta.get("evidence") != evidence:
            continue
        out.append(r)
    return out


def _channel_base(st, channel):
    vals = []
    for r in _won_receipts(st, channel=channel):
        meta = r.get("_meta") or {}
        norm = _num(meta.get("norm"), 1.0)
        orders = _num(r.get("attributed_orders"), 0.0)
        if norm > 0 and orders >= 0:
            vals.append(orders / norm)
    prior = PRIOR_ORDERS.get(channel, 20.0)
    return (prior * PRIOR_WEIGHT + sum(vals)) / (PRIOR_WEIGHT + len(vals))


def _scene_multipliers(st):
    bases = {ch: _channel_base(st, ch) for ch in CHANNELS}
    sums = {s: [] for s in SCENES}
    for r in _won_receipts(st):
        meta = r.get("_meta") or {}
        scene = meta.get("scene")
        ch = r.get("channel")
        if scene not in sums or ch not in bases:
            continue
        denom = bases[ch] * max(0.01, _num(meta.get("norm"), 1.0))
        if denom > 0:
            sums[scene].append(max(0.0, _num(r.get("attributed_orders"), 0.0)) / denom)
    raw = {}
    for s in SCENES:
        vals = sums[s]
        raw[s] = (1.5 + sum(vals)) / (1.5 + len(vals))
    avg = sum(raw.values()) / len(SCENES)
    if avg <= 0:
        return {s: 1.0 for s in SCENES}
    return {s: _clamp(raw[s] / avg, 0.40, 2.50) for s in SCENES}


def _evidence_multipliers(st):
    bases = {ch: _channel_base(st, ch) for ch in CHANNELS}
    sums = {e: [] for e in EVIDENCES}
    for r in _won_receipts(st):
        meta = r.get("_meta") or {}
        ev = meta.get("evidence")
        ch = r.get("channel")
        if ev not in sums or ch not in bases:
            continue
        denom = bases[ch] * max(0.01, _num(meta.get("norm"), 1.0))
        if denom > 0:
            sums[ev].append(max(0.0, _num(r.get("attributed_orders"), 0.0)) / denom)
    raw = {}
    for e in EVIDENCES:
        vals = sums[e]
        raw[e] = (1.5 + sum(vals)) / (1.5 + len(vals))
    avg = sum(raw.values()) / len(EVIDENCES)
    if avg <= 0:
        return {e: 1.0 for e in EVIDENCES}
    return {e: _clamp(raw[e] / avg, 0.40, 2.50) for e in EVIDENCES}


def _win_prob(st, channel, bid, ref):
    bid = _num(bid, 0.0)
    ref = _num(ref, 0.0)
    if channel == "search" and bid <= 0:
        return 0.0
    if ref <= 0:
        prior = 0.75 if bid > 0 else 0.35
        ratio = 1.0 if bid > 0 else 0.0
    else:
        ratio = bid / ref
        if ratio >= 1.30:
            prior = 0.94
        elif ratio >= 1.15:
            prior = 0.88
        elif ratio >= 1.00:
            prior = 0.74
        elif ratio >= 0.90:
            prior = 0.46
        else:
            prior = 0.20
    obs = st["channel_win_obs"].get(channel, [])
    num = 0.0
    den = 0.0
    for r, w in obs[-8:]:
        if abs(r - ratio) <= 0.25:
            num += 1.0 if w else 0.0
            den += 1.0
    if den >= 2.0:
        emp = num / den
        prior = (prior * 2.0 + emp * den) / (2.0 + den)
    return _clamp(prior, 0.0, 0.98)


def _bid_for(st, channel, obs):
    media = (obs.get("media") or {}).get(channel) or {}
    ref = _num(media.get("reference_yuan"), 0.0)
    mult = _num(st["channel_bid_mult"].get(channel), 1.10)
    if channel == "search":
        if ref <= 0:
            return 1
        return max(1, _int(ref * mult, 1))
    if ref <= 0:
        return 0
    return max(0, _int(ref * mult, 0))


def _expected_bid_paid(st, channel, bid, ref, p):
    bid = _num(bid, 0.0)
    ref = _num(ref, 0.0)
    if bid <= 0 or p <= 0:
        return 0.0
    if ref <= 0:
        clear = bid * 0.5
    else:
        cr = _num(st["channel_clear_ratio"].get(channel), 1.0)
        clear = min(bid, ref * cr)
    return p * clear


def _expected_orders(st, scene, evidence, channel, uses, bid, obs, scene_mults, ev_mults):
    base = _channel_base(st, channel)
    sf = scene_mults.get(scene, 1.0)
    ef = ev_mults.get(evidence, 1.0)
    mf = _market_factor(scene, channel, obs)
    df = _delivery_factor(channel, obs)
    fat = _fatigue(uses)
    ref = _num(((obs.get("media") or {}).get(channel) or {}).get("reference_yuan"), 0.0)
    p = _win_prob(st, channel, bid, ref)
    core = base * sf * ef * mf * df * fat
    if channel in ("notes", "video"):
        return max(0.0, core * (p + (1.0 - p) * 0.25))
    return max(0.0, core * p)


def _search_eligible(aid, info, st, day):
    if "search_ready" in info:
        return bool(info.get("search_ready"))
    for h in st["pub_history"]:
        if h.get("id") == aid and h.get("channel") in ("notes", "video"):
            delta = day - _int(h.get("day"), 0)
            if 1 <= delta <= 10:
                return True
    return False


def _update_state(obs, st):
    day = _int(obs.get("day"), 1)
    assets = obs.get("assets") or {}
    for aid, info in assets.items():
        if not isinstance(info, dict):
            continue
        st["asset_meta"][aid] = dict(info)
        if aid in st["produced_pending"]:
            p = st["produced_pending"][aid]
            p["uses"] = _int(info.get("uses"), p.get("uses", 0))
            p["ready_day"] = _int(info.get("ready_day"), p.get("ready_day", day))

    for rec in (obs.get("post_reports") or []):
        if not isinstance(rec, dict):
            continue
        key = (_int(rec.get("post_day")), rec.get("id"), rec.get("channel"))
        if key in st["seen_receipts"]:
            continue
        st["seen_receipts"].add(key)
        meta = st["pub_meta"].get(key)
        if not meta:
            ai = st["asset_meta"].get(rec.get("id"), {})
            meta = {
                "scene": rec.get("scene") or ai.get("scene"),
                "evidence": ai.get("evidence"),
                "bid": 0,
                "ref": 0,
                "norm": 1.0,
                "uses_before": 0,
            }
        r2 = dict(rec)
        r2["_meta"] = dict(meta)
        st["receipts"].append(r2)

        ch = rec.get("channel")
        won = bool(rec.get("won"))
        if ch in CHANNELS:
            ref = _num(meta.get("ref"), 0.0)
            bid = _num(meta.get("bid"), 0.0)
            ratio = (bid / ref) if ref > 0 else (1.0 if bid > 0 else 0.0)
            st["channel_win_obs"][ch].append((ratio, won))
            if not won:
                if bid > 0:
                    inc = 0.10 if ch == "search" else 0.06
                    st["channel_bid_mult"][ch] = min(2.20, _num(st["channel_bid_mult"][ch], 1.10) + inc)
            else:
                paid = _num(rec.get("paid_yuan"), 0.0)
                bid_paid = max(0.0, paid - BASE[ch])
                if ref > 0 and bid > 0:
                    cr = _clamp(bid_paid / ref, 0.20, 1.50)
                    old = _num(st["channel_clear_ratio"].get(ch), 1.0)
                    st["channel_clear_ratio"][ch] = 0.70 * old + 0.30 * cr
                    if bid > ref * 1.03 and bid_paid < ref * 0.85:
                        st["channel_bid_mult"][ch] = max(1.00, _num(st["channel_bid_mult"][ch], 1.10) - 0.02)

    res = obs.get("research")
    if isinstance(res, dict):
        rkey = (_int(res.get("field_day")), res.get("scene"), _int(res.get("sample")), _int(res.get("near_term_intent")), _int(res.get("wants_verifiable_proof")))
        if rkey not in st["research_seen"]:
            st["research_seen"].add(rkey)
            scene = res.get("scene")
            sample = max(1, _int(res.get("sample"), 120))
            st["research_info"][scene] = {
                "intent_rate": _clamp(_int(res.get("near_term_intent"), 0) / float(sample), 0.0, 1.0),
                "proof_rate": _clamp(_int(res.get("wants_verifiable_proof"), 0) / float(sample), 0.0, 1.0),
                "field_day": _int(res.get("field_day"), 0),
            }

    if not obs.get("research_pending"):
        st["research_pending_started"] = None

    for r in (obs.get("retail") or []):
        if isinstance(r, dict):
            d = _int(r.get("day"), 0)
            if d > 0:
                st["retail"][d] = dict(r)

    mat = obs.get("retail_maturity")
    if isinstance(mat, dict):
        st["maturity"] = dict(mat)

    # Estimate contribution per attributed order from actual refunds.
    kept_value = 313.0
    if isinstance(st.get("maturity"), dict):
        orders_m = _int(st["maturity"].get("orders"), 0)
        refunds_m = _int(st["maturity"].get("refunds"), 0)
        if orders_m > 0:
            rr = _clamp(refunds_m / float(orders_m), 0.0, 0.50)
            kept_value = 313.0 - 378.0 * rr
    kept_value = _clamp(kept_value, 150.0, 310.0)

    # Calibrate attribution overlap against actual retail orders when possible.
    if st.get("marketing_start_day") is None and st["pub_history"]:
        st["marketing_start_day"] = min(_int(h.get("day"), day) for h in st["pub_history"])
    ms = st.get("marketing_start_day")
    if ms is not None and st["retail"]:
        clean = [r for d, r in st["retail"].items() if d < ms]
        baseline = None
        if clean:
            clean = sorted(clean, key=lambda r: _int(r.get("day"), 0))[-2:]
            baseline = sum(_num(r.get("orders"), 0.0) for r in clean) / max(1, len(clean))
        if baseline is not None:
            post_days = [d for d in st["retail"] if d > ms]
            if post_days:
                max_d = max(post_days)
                actual_cum = 0.0
                for d in post_days:
                    if d <= max_d:
                        actual_cum += max(0.0, _num(st["retail"][d].get("orders"), 0.0) - baseline)
                attr_cum = 0.0
                for r in st["receipts"]:
                    pd = _int(r.get("post_day"), 0)
                    if ms <= pd <= max_d - 1:
                        attr_cum += max(0.0, _num(r.get("attributed_orders"), 0.0))
                if attr_cum >= 20.0:
                    ratio = _clamp(actual_cum / attr_cum, 0.30, 1.00)
                    old = _num(st.get("calib_discount"), 0.75)
                    st["calib_discount"] = _clamp(0.80 * old + 0.20 * ratio, 0.35, 1.00)
    st["order_value"] = kept_value * _num(st.get("calib_discount"), 0.75)


def _make_prod_action(scene, evidence, obs, st):
    day = _int(obs.get("day"), 1)
    p = PROD[evidence]
    if day + p["lead"] > 28:
        return None
    load = _int(obs.get("production_load"), 0)
    if load + p["slots"] > 2:
        return None
    if _int(obs.get("remaining_yuan"), 0) < p["cost"]:
        return None
    existing = set((obs.get("assets") or {}).keys()) | set(st["produced_ids"])
    n = _int(st.get("next_id"), 1)
    while True:
        aid = "m%02d_%s_%s" % (n, scene[:3], evidence[:2])
        n += 1
        if aid not in existing:
            break
    st["next_id"] = n
    return {"id": aid, "scene": scene, "evidence": evidence}


def _has_combo(obs, st, scene, evidence, include_pending=True):
    for info in (obs.get("assets") or {}).values():
        if isinstance(info, dict) and info.get("scene") == scene and info.get("evidence") == evidence:
            if _int(info.get("ready_day"), 999) <= 28:
                return True
    if include_pending:
        for p in st["produced_pending"].values():
            if p.get("scene") == scene and p.get("evidence") == evidence and _int(p.get("ready_day"), 999) <= 28:
                return True
    return False


def _choose_research(obs, st, remaining, top_scenes):
    day = _int(obs.get("day"), 1)
    if day > 25 or obs.get("research_pending"):
        return None
    if remaining < RESEARCH_COST:
        return None
    if day == 1:
        for s in top_scenes:
            if s not in st["research_scenes"]:
                return s
    if day <= 6 and len(st["research_scenes"]) < 2 and remaining > 100000:
        for s in top_scenes:
            if s not in st["research_scenes"]:
                return s
    return None


def _choose_production(obs, st, remaining, top_scenes):
    day = _int(obs.get("day"), 1)
    if day > 28:
        return None
    load = _int(obs.get("production_load"), 0)
    assets = obs.get("assets") or {}

    # First four days: one demo per scene, prioritised by current market score.
    if day <= 6 and load + 1 <= 2:
        for s in top_scenes:
            if not _has_combo(obs, st, s, "demo"):
                if remaining >= PROD["demo"]["cost"]:
                    return _make_prod_action(s, "demo", obs, st)

    # Test one bench and one diary when the workshop is free.
    if 6 <= day <= 14 and load == 0 and remaining > 50000:
        if not any((isinstance(v, dict) and v.get("evidence") == "bench") for v in assets.values()) and not any(p.get("evidence") == "bench" for p in st["produced_pending"].values()):
            fit = {"quiet": 1.35, "pet": 1.15, "upkeep": 1.00, "storage": 0.65}
            best = None
            best_score = -1.0
            for s in top_scenes:
                sc = _scene_score(s, obs) * fit.get(s, 1.0)
                ri = st["research_info"].get(s)
                if ri and ri.get("proof_rate", 0) > 0.55 and ri.get("intent_rate", 0) > 0.20:
                    sc *= 1.20
                if sc > best_score:
                    best_score = sc
                    best = s
            if best is not None and remaining >= PROD["bench"]["cost"] + 3000:
                return _make_prod_action(best, "bench", obs, st)
        if not any((isinstance(v, dict) and v.get("evidence") == "diary") for v in assets.values()) and not any(p.get("evidence") == "diary" for p in st["produced_pending"].values()):
            fit = {"upkeep": 1.35, "pet": 1.20, "storage": 0.95, "quiet": 0.70}
            best = None
            best_score = -1.0
            for s in top_scenes:
                sc = _scene_score(s, obs) * fit.get(s, 1.0)
                ri = st["research_info"].get(s)
                if ri and ri.get("proof_rate", 0) > 0.55 and ri.get("intent_rate", 0) > 0.20:
                    sc *= 1.20
                if sc > best_score:
                    best_score = sc
                    best = s
            if best is not None and remaining >= PROD["diary"]["cost"] + 3000:
                return _make_prod_action(best, "diary", obs, st)

    # If an evidence form is clearly performing well, add one more of it for another top scene.
    if 10 <= day <= 22 and load == 0 and remaining > 80000:
        ev_m = _evidence_multipliers(st)
        best_ev = None
        if ev_m.get("bench", 1.0) >= 1.20 and ev_m.get("bench", 1.0) >= ev_m.get("diary", 1.0):
            best_ev = "bench"
        elif ev_m.get("diary", 1.0) >= 1.20:
            best_ev = "diary"
        if best_ev is not None:
            for s in top_scenes:
                if not _has_combo(obs, st, s, best_ev):
                    if remaining >= PROD[best_ev]["cost"] + 15000:
                        return _make_prod_action(s, best_ev, obs, st)

    # Refresh a heavily used top-scene demo when budget is healthy.
    if day <= 26 and load + 1 <= 2 and remaining > 60000:
        top = top_scenes[0]
        ready = []
        for aid, info in assets.items():
            if isinstance(info, dict) and info.get("scene") == top and info.get("evidence") == "demo" and _int(info.get("ready_day"), 999) <= day:
                ready.append(info)
        if ready:
            min_uses = min(_int(x.get("uses"), 0) for x in ready)
            fresh_ready = any(_int(x.get("uses"), 0) <= 1 for x in ready)
            if min_uses >= 3 and not fresh_ready and day % 3 == 0 and remaining >= PROD["demo"]["cost"] + 10000:
                return _make_prod_action(top, "demo", obs, st)
        elif remaining >= PROD["demo"]["cost"]:
            return _make_prod_action(top, "demo", obs, st)

    return None


def _generate_candidates(obs, st, top_scenes):
    day = _int(obs.get("day"), 1)
    assets = obs.get("assets") or {}
    scene_m = _scene_multipliers(st)
    ev_m = _evidence_multipliers(st)
    value = _num(st.get("order_value"), 210.0)
    cands = []
    for aid, info in assets.items():
        if not isinstance(info, dict):
            continue
        if _int(info.get("ready_day"), 999) > day:
            continue
        scene = info.get("scene")
        evidence = info.get("evidence")
        if scene not in SCENES or evidence not in EVIDENCES:
            continue
        uses = _int(info.get("uses"), 0)
        for ch in ("notes", "video"):
            bid = _bid_for(st, ch, obs)
            cands.append(_build_candidate(aid, scene, evidence, ch, uses, bid, obs, st, scene_m, ev_m, value))
        if _search_eligible(aid, info, st, day):
            bid = _bid_for(st, "search", obs)
            if bid >= 1:
                cands.append(_build_candidate(aid, scene, evidence, "search", uses, bid, obs, st, scene_m, ev_m, value))
    return cands


def _build_candidate(aid, scene, evidence, ch, uses, bid, obs, st, scene_m, ev_m, value):
    media = (obs.get("media") or {}).get(ch) or {}
    ref = _int(media.get("reference_yuan"), 0)
    p = _win_prob(st, ch, bid, ref)
    orders = _expected_orders(st, scene, evidence, ch, uses, bid, obs, scene_m, ev_m)
    exp_bid = _expected_bid_paid(st, ch, bid, ref, p)
    exp_cost = BASE[ch] + exp_bid
    raw_profit = value * orders - exp_cost
    bonus = 0.0
    if ch in CHANNELS:
        won_ch = len(_won_receipts(st, channel=ch))
        if _int(obs.get("day"), 1) <= 8:
            if won_ch == 0:
                bonus += 0.35 * exp_cost
            elif won_ch == 1:
                bonus += 0.15 * exp_cost
    if _int(obs.get("day"), 1) <= 10 and len(_won_receipts(st, scene=scene)) == 0:
        bonus += 0.10 * exp_cost
    if _int(obs.get("day"), 1) <= 12 and len(_won_receipts(st, evidence=evidence)) == 0:
        bonus += 0.10 * exp_cost
    commitment = BASE[ch] + max(0, bid)
    mf = _market_factor(scene, ch, obs)
    df = _delivery_factor(ch, obs)
    fat = _fatigue(uses)
    return {
        "id": aid,
        "scene": scene,
        "evidence": evidence,
        "channel": ch,
        "uses": uses,
        "bid": max(0, bid),
        "ref": ref,
        "commitment": commitment,
        "expected_cost": exp_cost,
        "expected_orders": orders,
        "raw_profit": raw_profit,
        "bonus": bonus,
        "score": (raw_profit + bonus) / max(1.0, commitment),
        "norm": max(0.01, mf * df * fat),
        "delivery_index": _num(media.get("delivery_index"), 100.0),
        "scene_score": _scene_score(scene, obs),
    }


def _select_publish(obs, st, remaining_after_fixed, fixed_cost, top_scenes):
    day = _int(obs.get("day"), 1)
    remaining = _int(obs.get("remaining_yuan"), 0)
    if remaining_after_fixed < 0:
        return []
    cands = _generate_candidates(obs, st, top_scenes)
    if not cands:
        return []

    days_left = max(1, 29 - day)
    avg = remaining_after_fixed / float(days_left)
    if day <= 7:
        cap = min(remaining_after_fixed, max(10500.0, avg * 1.15))
    elif day <= 24:
        cap = min(remaining_after_fixed, max(6500.0, avg * 1.10))
    else:
        cap = remaining_after_fixed

    # If media has been poor, slow down to limit further losses.
    total_paid = sum(max(0.0, _num(r.get("paid_yuan"), 0.0)) for r in st["receipts"])
    total_orders = sum(max(0.0, _num(r.get("attributed_orders"), 0.0)) for r in st["receipts"])
    value = _num(st.get("order_value"), 210.0)
    if len(st["receipts"]) >= 4 and total_paid > 0:
        roi = value * total_orders / total_paid
        if roi < 0.50:
            cap = min(cap, 2600.0)
        elif roi < 0.80:
            cap = min(cap, 4800.0)
        elif roi > 1.50:
            cap = min(remaining_after_fixed, cap * 1.20)

    # Sort by exploration-adjusted return per committed yuan.
    cands.sort(key=lambda c: (-c["score"], -c["raw_profit"], c["id"], c["channel"]))
    max_pubs = 2 if day <= 7 else (3 if day < 25 else 4)
    selected = []
    used_ids = set()
    used_scene_ch = set()
    spent_commit = 0.0
    exploration_phase = day <= 8

    for c in cands:
        if len(selected) >= max_pubs:
            break
        if c["id"] in used_ids:
            continue
        if (c["scene"], c["channel"]) in used_scene_ch:
            continue
        if spent_commit + c["commitment"] > cap + 1e-6:
            continue
        if fixed_cost + spent_commit + c["commitment"] > remaining + 1e-6:
            continue
        threshold = -0.30 * c["expected_cost"] if exploration_phase else 0.02 * c["expected_cost"]
        if c["raw_profit"] < threshold and not (exploration_phase and c["bonus"] > 0):
            continue
        selected.append(c)
        used_ids.add(c["id"])
        used_scene_ch.add((c["scene"], c["channel"]))
        spent_commit += c["commitment"]

    # Early exploration: make sure every channel is tested at least twice if feasible.
    if day <= 8:
        for ch in CHANNELS:
            if len(_won_receipts(st, channel=ch)) >= 2:
                continue
            if any(c["channel"] == ch for c in selected):
                continue
            if len(selected) >= max_pubs:
                break
            for c in cands:
                if c["channel"] != ch or c["id"] in used_ids or (c["scene"], c["channel"]) in used_scene_ch:
                    continue
                if spent_commit + c["commitment"] > cap + 1e-6:
                    continue
                if fixed_cost + spent_commit + c["commitment"] > remaining + 1e-6:
                    continue
                selected.append(c)
                used_ids.add(c["id"])
                used_scene_ch.add((c["scene"], c["channel"]))
                spent_commit += c["commitment"]
                break

    # If nothing was selected but ready assets exist, take one affordable positive-or-near-positive test.
    if not selected and day >= 3:
        for c in cands:
            if c["id"] in used_ids:
                continue
            if spent_commit + c["commitment"] > cap + 1e-6:
                continue
            if fixed_cost + spent_commit + c["commitment"] > remaining + 1e-6:
                continue
            if c["raw_profit"] < -0.40 * c["expected_cost"]:
                continue
            selected.append(c)
            used_ids.add(c["id"])
            spent_commit += c["commitment"]
            break

    return selected


def decide(observation):
    """Return the action dict for one opening decision."""
    if not isinstance(observation, dict):
        return {}
    st = _reset_if_needed(observation)
    _update_state(observation, st)

    day = _int(observation.get("day"), 1)
    remaining = _int(observation.get("remaining_yuan"), 0)
    top_scenes = _top_scenes(observation)

    prod_action = None
    research_scene = None
    fixed_cost = 0

    # Decide production first; it has lead-time and workshop-slot constraints.
    if remaining > 0:
        prod_action = _choose_production(observation, st, remaining, top_scenes)
        if prod_action is not None:
            fixed_cost += PROD[prod_action["evidence"]]["cost"]
    if remaining - fixed_cost >= RESEARCH_COST:
        research_scene = _choose_research(observation, st, remaining - fixed_cost, top_scenes)
        if research_scene is not None:
            fixed_cost += RESEARCH_COST

    # If fixed work leaves no room for any publication, prefer media over optional new work.
    if fixed_cost > remaining:
        prod_action = None
        research_scene = None
        fixed_cost = 0

    remaining_after_fixed = remaining - fixed_cost
    selected = _select_publish(observation, st, remaining_after_fixed, fixed_cost, top_scenes)

    # Final safety trim against budget and same-day asset uniqueness.
    used = set()
    safe = []
    total_commit = fixed_cost
    for c in selected:
        if c["id"] in used:
            continue
        if total_commit + c["commitment"] > remaining:
            continue
        safe.append(c)
        used.add(c["id"])
        total_commit += c["commitment"]
    selected = safe

    action = {}
    if prod_action is not None:
        action["produce"] = {
            "id": prod_action["id"],
            "scene": prod_action["scene"],
            "evidence": prod_action["evidence"],
        }
    if selected:
        action["publish"] = [
            {"id": c["id"], "channel": c["channel"], "bid_yuan": int(c["bid"])}
            for c in selected
        ]
    if research_scene is not None:
        action["research"] = research_scene

    # Record submitted work so later receipts can be linked to context.
    if prod_action is not None:
        p = PROD[prod_action["evidence"]]
        st["produced_ids"].add(prod_action["id"])
        st["produced_pending"][prod_action["id"]] = {
            "scene": prod_action["scene"],
            "evidence": prod_action["evidence"],
            "ready_day": day + p["lead"],
            "uses": 0,
        }
    if research_scene is not None:
        st["research_scenes"].add(research_scene)
        st["research_pending_started"] = day
    for c in selected:
        key = (day, c["id"], c["channel"])
        st["pub_meta"][key] = {
            "scene": c["scene"],
            "evidence": c["evidence"],
            "bid": c["bid"],
            "ref": c["ref"],
            "norm": c["norm"],
            "uses_before": c["uses"],
            "delivery_index": c["delivery_index"],
            "scene_score": c["scene_score"],
        }
        st["pub_history"].append({
            "day": day,
            "id": c["id"],
            "channel": c["channel"],
            "scene": c["scene"],
            "evidence": c["evidence"],
        })
        st["today_published"].add(c["id"])
        if st.get("marketing_start_day") is None:
            st["marketing_start_day"] = day
    st["last_action"] = action
    return action
