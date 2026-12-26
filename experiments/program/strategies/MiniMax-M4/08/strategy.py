# -*- coding: utf-8 -*-
"""Adaptive launch-content strategy for the L1 rental cleaning market.

The program is deliberately self contained: it uses only observations delivered to
``decide`` and keeps a small online model in process memory.  All monetary values
are yuan and all returned bids are integers.
"""

import copy
import math

SCENES = ("storage", "quiet", "pet", "upkeep")
EVIDENCES = ("demo", "bench", "diary")
CHANNELS = ("notes", "video", "search")

PROD_COST = {"demo": 4200, "bench": 7900, "diary": 7500}
PROD_LEAD = {"demo": 2, "bench": 4, "diary": 5}
PROD_SHIFT = {"demo": 1, "bench": 2, "diary": 2}
CHANNEL_BASE = {"notes": 4100, "video": 5200, "search": 1600}
RESEARCH_COST = 2200
INITIAL_BUDGET = 220000

# Attribute-normalised order priors.  They are intentionally modest and are
# quickly overwhelmed by receipts.
ORDER_PRIOR = {
    "notes": {False: 11.0, True: 21.0},
    "video": {False: 13.0, True: 25.0},
    "search": {False: 0.0, True: 18.0},
}

# Subject-matter fit before the market tells us anything else.
EVIDENCE_MATCH = {
    "storage": {"demo": 1.00, "bench": 0.78, "diary": 0.86},
    "quiet": {"demo": 0.74, "bench": 1.12, "diary": 0.80},
    "pet": {"demo": 0.94, "bench": 0.78, "diary": 1.08},
    "upkeep": {"demo": 0.76, "bench": 0.88, "diary": 1.12},
}

# Format fit before receipts: demonstrations are naturally visual, while tests
# and diaries carry more detail in a note.  Values are deliberately mild.
CHANNEL_EVIDENCE_MATCH = {
    "notes": {"demo": 0.90, "bench": 1.08, "diary": 1.10},
    "video": {"demo": 1.18, "bench": 0.96, "diary": 0.93},
    "search": {"demo": 1.00, "bench": 1.04, "diary": 1.02},
}

# A smooth spending ceiling.  It is a pacing device, not a requirement to spend.
SPEND_CURVE = (
    (1, 12000.0), (4, 40000.0), (7, 65000.0), (10, 90000.0),
    (14, 125000.0), (18, 155000.0), (22, 185000.0),
    (25, 205000.0), (28, 220000.0),
)

_STATES = {}


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _as_int(x, default=0):
    try:
        return int(x)
    except (TypeError, ValueError):
        return default


def _as_float(x, default=0.0):
    try:
        x = float(x)
        if math.isfinite(x):
            return x
    except (TypeError, ValueError):
        pass
    return default


def _median(values):
    vals = sorted(values)
    n = len(vals)
    if not n:
        return None
    if n & 1:
        return vals[n // 2]
    return 0.5 * (vals[n // 2 - 1] + vals[n // 2])


def _sigmoid(x):
    if x >= 20:
        return 1.0
    if x <= -20:
        return 0.0
    return 1.0 / (1.0 + math.exp(-x))


def _new_state(round_no):
    return {
        "round": round_no,
        "last_day": 0,
        "assets": {},
        "production": {},
        "posts": {},
        "post_keys": {},
        "reports": {},
        "stats": {},
        "asset_perf": {},
        "asset_history": {},
        "fatigue_pairs": [],
        "auction": {c: [] for c in CHANNELS},
        "retail": {},
        "market": {},
        "category": {},
        "research": {},
        "research_requests": {},
        "maturity": {},
        "current": {},
        "asset_counter": 0,
    }


def _state_for(obs):
    round_no = _as_int(obs.get("round"), 1)
    day = _as_int(obs.get("day"), 1)
    # ``round`` is an opening/period counter and may advance every day.  The
    # business record therefore lives in one process-wide slot; a repeated or
    # decreasing natural day is the unambiguous boundary of a new record.
    st = _STATES.get("current")
    if st is None or day <= st["last_day"]:
        st = _new_state(round_no)
        _STATES["current"] = st
    st["last_day"] = day
    st["current"] = obs
    return st


def _market_factor(st, scene, day):
    """Observable demand/competition factor, before learned response."""
    cur = st["current"]
    snapshot = st["market"].get(day) or {}
    m = snapshot.get("market") or cur.get("market") or {}
    c = snapshot.get("competitor") or cur.get("competitor") or {}
    sm = m.get(scene, {}) if isinstance(m, dict) else {}
    cc = c.get(scene, {}) if isinstance(c, dict) else {}
    if not cc:
        cc = (cur.get("competitor") or {}).get(scene, {})
    shop = _clamp(_as_float(sm.get("shopping_search_index"), 100.0) / 100.0, 0.25, 4.0)
    conv = _clamp(_as_float(sm.get("conversation_index"), 100.0) / 100.0, 0.25, 4.0)
    cat = st["category"].get(day)
    if cat is None:
        cyc = cur.get("category_cycle") or {}
        cat = _as_float(cyc.get("index"), 100.0)
    cat = _clamp(_as_float(cat, 100.0) / 100.0, 0.25, 4.0)
    price = _clamp(_as_float(cc.get("substitute_price_yuan"), 699.0) / 699.0, 0.4, 2.5)
    repeat = _clamp(_as_float(cc.get("repeated_claims"), 100.0) / 100.0, 0.25, 4.0)
    factor = (shop ** 0.75) * (conv ** 0.15) * (cat ** 0.25)
    factor *= (price ** 0.30) * ((1.0 / repeat) ** 0.25)
    return _clamp(factor, 0.30, 3.20)


def _research_rates(st, scene):
    """Shrink noisy survey proportions toward neutral priors."""
    intent_num = 16.0       # 40 people at 40%
    proof_num = 18.0        # 40 people at 45%
    sample = 40.0
    day = _as_int(st["current"].get("day"), 1)
    for key, r in st["research"].items():
        if r.get("scene") != scene:
            continue
        n = max(1.0, _as_float(r.get("sample"), 120.0))
        age = max(0, day - _as_int(r.get("field_day"), day))
        w = 0.90 ** age
        intent_num += w * _as_float(r.get("near_term_intent"), 0.0)
        proof_num += w * _as_float(r.get("wants_verifiable_proof"), 0.0)
        sample += w * n
    return _clamp(intent_num / sample, 0.05, 0.95), _clamp(proof_num / sample, 0.05, 0.95)


def _scene_factor(st, scene, day=None):
    if day is None:
        day = _as_int(st["current"].get("day"), 1)
    intent, proof = _research_rates(st, scene)
    research = ((intent / 0.40) ** 0.60) * (0.85 + 0.30 * proof)
    return _clamp(_market_factor(st, scene, day) * research, 0.30, 3.00)


def _evidence_factor(st, scene, evidence):
    intent, proof = _research_rates(st, scene)
    match = EVIDENCE_MATCH[scene][evidence]
    if evidence == "demo":
        proof_mult = 1.05 - 0.30 * proof
    elif evidence == "bench":
        proof_mult = 0.80 + 0.55 * proof
    else:
        proof_mult = 0.82 + 0.50 * proof
    return _clamp(match * proof_mult, 0.40, 1.90)


def _evidence_repetition_factor(st, scene, evidence):
    """Generic demonstrations suffer more when the same claims are crowded."""
    cur = st["current"]
    cc = (cur.get("competitor") or {}).get(scene, {})
    repeat = _clamp(_as_float(cc.get("repeated_claims"), 100.0) / 100.0,
                    0.25, 4.0)
    if evidence == "demo":
        return repeat ** -0.18
    if evidence == "bench":
        return repeat ** 0.08
    return repeat ** 0.04


def _channel_signal_factor(st, scene, channel):
    """Different fields consume discussion and shopping intent differently."""
    cur = st["current"]
    sm = (cur.get("market") or {}).get(scene, {})
    shop = _clamp(_as_float(sm.get("shopping_search_index"), 100.0) / 100.0,
                  0.25, 4.0)
    conv = _clamp(_as_float(sm.get("conversation_index"), 100.0) / 100.0,
                  0.25, 4.0)
    if channel == "video":
        value = conv ** 0.25
    elif channel == "search":
        value = shop ** 0.30
    else:
        value = shop ** 0.10
    return _clamp(value, 0.60, 1.60)


def _delivery_factor(st, channel):
    media = st["current"].get("media") or {}
    x = _as_float((media.get(channel) or {}).get("delivery_index"), 100.0) / 100.0
    return _clamp(x, 0.30, 3.00)


def _context_factor(st, scene, evidence, channel, day=None):
    # Market/channel signals are read from the posting-day snapshot.  The
    # optional day argument is retained for records created after posting.
    if day is None:
        day = _as_int(st["current"].get("day"), 1)
    return (_scene_factor(st, scene, day) * _evidence_factor(st, scene, evidence)
            * _evidence_repetition_factor(st, scene, evidence)
            * _delivery_factor(st, channel)
            * _channel_signal_factor(st, scene, channel)
            * CHANNEL_EVIDENCE_MATCH[channel][evidence])


def _order_value(st):
    orders = 0.0
    kept = 0.0
    for b in st["maturity"].values():
        orders += _as_float(b.get("orders"), 0.0)
        kept += _as_float(b.get("kept"), 0.0)
    retention = (kept + 90.0) / (orders + 100.0)
    retention = _clamp(retention, 0.50, 0.99)
    # 699-365-21 for a kept order; a refund loses 21+44.
    return 378.0 * retention - 65.0


def _first_post_day(st, scene):
    days = []
    for p in st["posts"].values():
        if p.get("scene") == scene:
            days.append(_as_int(p.get("day"), 999))
    return min(days) if days else None


def _baseline_rate(st, scene):
    """Natural scene orders divided by observable demand, using pre-content days."""
    first = _first_post_day(st, scene)
    rates = []
    all_rates = []
    for d, row in sorted(st["retail"].items()):
        so = row.get("scene_orders") or {}
        orders = _as_float(so.get(scene), 0.0)
        rate = orders / max(0.05, _market_factor(st, scene, d))
        all_rates.append(rate)
        if first is None or d < first:
            rates.append(rate)
    if rates:
        return max(0.0, _median(rates))
    if all_rates:
        # No clean pre-period: use the earliest observation conservatively.
        return max(0.0, all_rates[0] * 0.70)
    return None


def _ingest(st, obs):
    day = _as_int(obs.get("day"), 1)
    st["market"][day] = {
        "market": obs.get("market") or {},
        "competitor": obs.get("competitor") or {},
    }
    cyc = obs.get("category_cycle")
    if isinstance(cyc, dict):
        st["category"][day] = _as_float(cyc.get("index"), 100.0)

    for aid, a in (obs.get("assets") or {}).items():
        old = st["assets"].get(aid, {})
        item = dict(old)
        item.update(a if isinstance(a, dict) else {})
        item["id"] = aid
        st["assets"][aid] = item

    for row in (obs.get("retail") or []):
        if isinstance(row, dict):
            st["retail"][_as_int(row.get("day"), -1)] = row

    mat = obs.get("retail_maturity")
    if isinstance(mat, dict):
        st["maturity"][_as_int(mat.get("order_day"), -1)] = mat

    research = obs.get("research")
    if isinstance(research, dict):
        key = (_as_int(research.get("field_day"), -1), research.get("scene"))
        st["research"][key] = dict(research)


def _stat_add(st, key, value):
    s = st["stats"].get(key)
    if s is None:
        s = [0.0, 0.0, 0.0, 0.0]
        st["stats"][key] = s
    s[0] += 1.0
    s[1] += value


def _freshness(st, uses):
    """Diminishing response from reuse, learned from within-asset receipts."""
    prior = math.log(0.90)
    pairs = st.get("fatigue_pairs", [])
    if pairs:
        observed = _median(pairs)
        slope = (3.0 * prior + len(pairs) * observed) / (3.0 + len(pairs))
    else:
        slope = prior
    slope = _clamp(slope, -0.70, 0.0)
    return _clamp(math.exp(slope * max(0, uses)), 0.20, 1.0)


def _record_fatigue(st, aid, uses, norm_orders, prior):
    if prior <= 0.0:
        return
    ratio = _clamp(norm_orders / prior, 0.05, 4.0)
    current = math.log(ratio)
    history = st["asset_history"].setdefault(aid, [])
    for old_uses, old_value in history:
        delta = uses - old_uses
        if delta == 0:
            continue
        slope = (current - old_value) / float(delta)
        if -1.20 <= slope <= 0.30:
            st["fatigue_pairs"].append(_clamp(slope, -1.20, 0.30))
    history.append((uses, current))
    if len(history) > 12:
        del history[:-12]


def _stock_factor(st, day):
    """Fraction of predicted demand that can actually be fulfilled."""
    cur = st["current"]
    stock = max(0, _as_int(cur.get("stock_units"), 0))
    # Day-15 replenishment is already included in the reported stock on that
    # opening; it must not be anticipated on earlier days.
    rows = [r for d, r in sorted(st["retail"].items()) if d < day][-4:]
    if not rows:
        return 1.0
    average = sum(max(0.0, _as_float(r.get("orders"), 0.0)) for r in rows) / len(rows)
    projected = max(30.0, 3.0 * average)
    return _clamp(stock / projected, 0.0, 1.0)


def _record_asset_performance(st, aid, channel, won, norm_orders):
    prior = ORDER_PRIOR[channel][bool(won)]
    if prior <= 0.0:
        return
    perf = st["asset_perf"].get(aid)
    if perf is None:
        perf = [0.0, 0.0]
        st["asset_perf"][aid] = perf
    perf[0] += _clamp(norm_orders / prior, 0.0, 4.0)
    perf[1] += 1.0


def _asset_multiplier(st, aid):
    perf = st["asset_perf"].get(aid)
    if not perf:
        return 1.0
    return _clamp((perf[0] + 3.0) / (perf[1] + 3.0), 0.20, 3.00)


def _report_context(st, obs, rep):
    """Posting-time context and use count recorded with a publication."""
    aid = rep.get("id")
    channel = rep.get("channel")
    key = (aid, channel, _as_int(rep.get("post_day"), -1))
    rec = st["post_keys"].get(key)
    asset = st["assets"].get(aid, {})
    evidence = (rec or {}).get("evidence") or asset.get("evidence")
    if evidence not in EVIDENCES:
        evidence = "demo"
    if rec is None:
        ctx = _context_factor(st, rep.get("scene"), evidence, channel)
        ref = _as_float(((obs.get("media") or {}).get(channel) or {}).get(
            "reference_yuan"), 0.0)
        uses = _as_int(asset.get("uses"), 0)
    else:
        ctx = _as_float(rec.get("ctx"), 1.0)
        ref = _as_float(rec.get("ref"), 0.0)
        uses = _as_int(rec.get("uses"), 0)
    return rec, evidence, max(0.05, ctx), ref, uses


def _recalibrate_reports(st):
    """Calibrate platform attribution against store lift without double count.

    Receipts cover the posting day and the following day.  Reports on adjacent
    days therefore form an overlapping cluster.  For each cluster we estimate
    the signed store lift over the union of those windows, shrink the raw
    platform attribution towards it, and distribute the result in proportion
    to raw attribution.  Raw attribution remains an upper bound: it may count
    one order several times, but it is still the best relative signal.
    """
    valid = [r for r in st["reports"].values()
             if r.get("channel") in CHANNELS and r.get("scene") in SCENES]
    adjusted = {id(r): 0.0 for r in valid}
    by_scene = {}
    for r in valid:
        by_scene.setdefault(r.get("scene"), []).append(r)

    for scene, rows in by_scene.items():
        rows.sort(key=lambda r: (_as_int(r.get("post_day"), 0),
                                 str(r.get("id")), str(r.get("channel"))))
        base = _baseline_rate(st, scene)
        clusters = []
        for r in rows:
            pday = _as_int(r.get("post_day"), -1)
            if clusters and pday <= clusters[-1][1]:
                clusters[-1][0].append(r)
                clusters[-1][1] = max(clusters[-1][1], pday + 1)
            else:
                clusters.append([[r], pday + 1])

        for members, _end in clusters:
            raw = [max(0.0, _as_float(r.get("attributed_orders"), 0.0))
                   for r in members]
            raw_total = sum(raw)
            if raw_total <= 0.0:
                continue
            if base is None:
                factor = 0.75
            else:
                first = min(_as_int(r.get("post_day"), 0) for r in members)
                last = max(_as_int(r.get("post_day"), 0) + 1 for r in members)
                observed = 0.0
                expected = 0.0
                days_used = 0
                for d in range(first, last + 1):
                    retail = st["retail"].get(d)
                    if retail is None:
                        continue
                    observed += _as_float(
                        (retail.get("scene_orders") or {}).get(scene), 0.0)
                    expected += base * _market_factor(st, scene, d)
                    days_used += 1
                if not days_used:
                    factor = 0.75
                else:
                    # Sum before truncation: independent positive and negative
                    # daily errors should cancel.  A small allowance avoids
                    # treating ordinary order noise as content lift.
                    allowance = 0.50 * math.sqrt(max(expected, 0.0) + 1.0)
                    lift = max(0.0, observed - expected - allowance)
                    # Bayesian ratio prior: five credited orders in eight raw
                    # orders.  It matters only while evidence is sparse.
                    factor = (lift + 5.0) / (raw_total + 8.0)
                    factor = _clamp(factor, 0.10, 1.0)
            total_adjusted = raw_total * factor
            for r, w in zip(members, raw):
                adjusted[id(r)] = total_adjusted * w / raw_total

    # Rebuild response statistics because a later overlapping receipt can revise
    # the calibrated value of an earlier one.
    st["stats"] = {}
    st["asset_perf"] = {}
    st["asset_history"] = {}
    st["fatigue_pairs"] = []
    valid.sort(key=lambda r: (_as_int(r.get("post_day"), 0), str(r.get("id")),
                              str(r.get("channel"))))
    for r in valid:
        value = adjusted[id(r)]
        r["adjusted_orders"] = value
        channel = r.get("channel")
        won = bool(r.get("won"))
        ctx = max(0.05, _as_float(r.get("ctx"), 1.0))
        norm = value / ctx
        _stat_add(st, (channel, won), norm)
        _stat_add(st, (r.get("scene"), channel, won), norm)
        _stat_add(st, (r.get("evidence"), channel, won), norm)
        _stat_add(st, (r.get("scene"), r.get("evidence"), channel, won), norm)
        _record_asset_performance(st, r.get("id"), channel, won, norm)
        _record_fatigue(st, r.get("id"), _as_int(r.get("uses"), 0), norm,
                        ORDER_PRIOR[channel][bool(won)])


def _process_reports(st, obs):
    reports = obs.get("post_reports") or []
    fresh = []
    for rep in reports:
        if not isinstance(rep, dict):
            continue
        key = (rep.get("id"), rep.get("channel"), _as_int(rep.get("post_day"), -1))
        if key in st["reports"]:
            continue
        fresh.append((key, rep))
    if not fresh:
        return

    for key, rep in fresh:
        channel = rep.get("channel")
        scene = rep.get("scene")
        out = dict(rep)
        if channel not in CHANNELS or scene not in SCENES:
            st["reports"][key] = out
            continue
        rec, evidence, ctx, ref, uses = _report_context(st, obs, rep)
        out["evidence"] = evidence
        out["ctx"] = ctx
        out["uses"] = uses
        out["adjusted_orders"] = 0.0
        st["reports"][key] = out

        # Auction observations are independent of order calibration and are
        # recorded exactly once when the receipt first arrives.
        bid = (rec or {}).get("bid")
        paid = _as_float(rep.get("paid_yuan"), 0.0)
        if bid is not None and ref > 0.0:
            ratio = _as_float(bid, 0.0) / ref
            clear_ratio = 0.0
            if bool(rep.get("won")):
                clear_ratio = max(0.0, paid - CHANNEL_BASE[channel]) / ref
            st["auction"][channel].append({
                "ratio": ratio, "won": bool(rep.get("won")),
                "clear": clear_ratio, "bid": _as_int(bid, 0), "ref": ref,
                "paid": paid,
            })
    _recalibrate_reports(st)


def _blend(st, key, prior, weight):
    s = st["stats"].get(key)
    if not s:
        return prior
    return (prior * weight + s[1]) / (weight + s[0])


def _predicted_norm(st, scene, evidence, channel, won):
    prior = ORDER_PRIOR[channel][bool(won)]
    if prior <= 0.0:
        return 0.0
    value = _blend(st, (channel, won), prior, 4.0)
    value = _blend(st, (scene, channel, won), value, 3.0)
    value = _blend(st, (evidence, channel, won), value, 3.0)
    value = _blend(st, (scene, evidence, channel, won), value, 3.0)
    return max(0.0, value)


def _win_probability(st, channel, ratio):
    prior = _sigmoid((ratio - 1.0) / 0.16)
    weighted = 0.0
    wins = 0.0
    for o in st["auction"][channel]:
        x = (o["ratio"] - ratio) / 0.18
        w = math.exp(-x * x)
        weighted += w
        if o["won"]:
            wins += w
    return _clamp((2.0 * prior + wins) / (2.0 + weighted), 0.0, 1.0), weighted


def _clearing_ratio(st, channel, ratio):
    if ratio <= 0.0:
        return 0.0
    prior = min(ratio, 0.95)
    weighted = 0.0
    clears = 0.0
    for o in st["auction"][channel]:
        if not o["won"]:
            continue
        x = (o["ratio"] - ratio) / 0.22
        w = math.exp(-x * x)
        weighted += w
        clears += w * o["clear"]
    value = (1.5 * prior + clears) / (1.5 + weighted)
    return _clamp(value, 0.0, ratio)


def _channel_candidate(st, scene, evidence, channel, asset_id=None,
                       uses=0, search_ready=False, first_post=False,
                       first_search=False, horizon_day=None):
    """Best bid and expected marginal contribution for one asset/channel."""
    cur = st["current"]
    media = (cur.get("media") or {}).get(channel) or {}
    ref = max(0.0, _as_float(media.get("reference_yuan"), 0.0))
    ctx = _context_factor(st, scene, evidence, channel)
    mult = _asset_multiplier(st, asset_id) if asset_id is not None else 1.0
    freshness = _freshness(st, uses)
    inventory = _stock_factor(st, _as_int(cur.get("day"), 1))
    lost_orders = _predicted_norm(st, scene, evidence, channel, False) * ctx * mult * freshness
    won_orders = _predicted_norm(st, scene, evidence, channel, True) * ctx * mult * freshness
    value = _order_value(st)

    if channel == "search":
        ratios = (0.70, 0.85, 1.00, 1.15, 1.30, 1.50, 1.80, 2.20)
    else:
        ratios = (0.0, 0.50, 0.70, 0.85, 1.00, 1.15, 1.30, 1.50, 1.80)

    best = None
    for ratio in ratios:
        if ref > 0.0:
            bid = int(round(ratio * ref))
        else:
            bid = 0
        if channel == "search" and bid < 1:
            bid = 1
        effective_ratio = (bid / ref) if ref > 0.0 else (1.0 if bid else 0.0)
        pwin, nearby = _win_probability(st, channel, effective_ratio)
        clear = _clearing_ratio(st, channel, effective_ratio) * ref
        expected_orders = ((1.0 - pwin) * lost_orders + pwin * won_orders) * inventory
        paid = CHANNEL_BASE[channel] + pwin * clear
        net = expected_orders * value - paid

        # Small value for learning an auction and for the long-tail/search
        # option created by a first organic publication.
        net += 220.0 / math.sqrt(1.0 + nearby)
        if channel == "notes":
            # Notes have a modest long-tail beyond the two-day receipt window.
            net += 0.12 * expected_orders * value
        if first_post and channel in ("notes", "video"):
            net += 700.0
        if first_search and channel == "search":
            net += 600.0

        item = {
            "channel": channel, "bid": int(bid), "net": net,
            "cost": CHANNEL_BASE[channel] + int(bid), "orders": expected_orders,
            "pwin": pwin,
        }
        if best is None or item["net"] > best["net"]:
            best = item
    return best


def _asset_uses(st, aid, obs):
    a = st["assets"].get(aid, {})
    observed = _as_int((obs.get("assets") or {}).get(aid, {}).get("uses"), 0)
    submitted = 0
    for key, p in st["posts"].items():
        if p.get("id") != aid:
            continue
        if p.get("channel") != "search":
            submitted += 1
        else:
            rep = st["reports"].get(key)
            if rep is not None and bool(rep.get("won")):
                submitted += 1
    return max(observed, submitted)


def _has_post(st, aid, channel=None):
    for p in st["posts"].values():
        if p.get("id") == aid and (channel is None or p.get("channel") == channel):
            return True
    return False


def _report_count(st, scene=None, evidence=None, channel=None):
    n = 0
    for r in st["reports"].values():
        if scene is not None and r.get("scene") != scene:
            continue
        if evidence is not None and r.get("evidence") != evidence:
            continue
        if channel is not None and r.get("channel") != channel:
            continue
        n += 1
    return n


def _spend_target(day):
    if day <= SPEND_CURVE[0][0]:
        return SPEND_CURVE[0][1]
    for (d0, v0), (d1, v1) in zip(SPEND_CURVE, SPEND_CURVE[1:]):
        if d0 <= day <= d1:
            return v0 + (v1 - v0) * (day - d0) / float(d1 - d0)
    return SPEND_CURVE[-1][1]


def _new_asset_id(st, day, scene, evidence):
    base = "d%02d_%s_%s" % (day, scene, evidence)
    aid = base
    n = 1
    while aid in st["assets"] or aid in st["production"]:
        suffix = "_%d" % n
        aid = (base[:24 - len(suffix)] + suffix)
        n += 1
    return aid


def _realized_summary(st):
    """Recent calibrated receipt economics used as a circuit breaker."""
    rows = sorted(st["reports"].values(),
                  key=lambda r: (_as_int(r.get("post_day"), 0),
                                 str(r.get("id")), str(r.get("channel"))))
    value = _order_value(st)
    # A lost search auction has no display and therefore says nothing about
    # content conversion.  It remains in the auction model, but must not trip
    # the content/production circuit breaker.
    nets = [max(0.0, _as_float(r.get("adjusted_orders"), 0.0)) * value
            - _as_float(r.get("paid_yuan"), 0.0) for r in rows
            if not (r.get("channel") == "search" and not bool(r.get("won")))]
    recent = nets[-6:]
    average = (sum(recent) / len(recent)) if recent else 0.0
    streak = 0
    for x in reversed(nets):
        if x < -500.0:
            streak += 1
        else:
            break
    return {"count": len(nets), "recent": recent, "average": average,
            "streak": streak, "last": nets[-1] if nets else 0.0}


def _marketing_health(st):
    """Return (allow_production, publication_margin)."""
    s = _realized_summary(st)
    count = s["count"]
    if s["streak"] >= 2:
        return False, 1800.0
    if count >= 2 and s["average"] < -1200.0:
        return False, 1500.0
    if count >= 4 and s["average"] < -600.0:
        return False, 1000.0
    if count >= 6 and s["average"] < 0.0:
        return False, 600.0
    if count >= 3 and s["average"] < 800.0:
        return True, 500.0
    return True, 0.0


def _asset_has_organic_report(st, aid):
    for key, rep in st["reports"].items():
        if rep.get("id") == aid and rep.get("channel") in ("notes", "video"):
            return True
    return False


def _production_utility(st, scene, evidence, day):
    """Expected lifetime value of a new asset, net of its production cost."""
    ready = day + PROD_LEAD[evidence]
    horizon = _clamp((29 - ready) / 3.0, 0.0, 1.0)
    if horizon <= 0.0:
        return -1e9
    candidates = []
    for ch in ("notes", "video"):
        candidates.append(_channel_candidate(st, scene, evidence, ch, uses=0,
                                             first_post=True))
    search = _channel_candidate(st, scene, evidence, "search", uses=1,
                                search_ready=True, first_search=True)
    organic = sorted((max(0.0, c["net"]) for c in candidates), reverse=True)
    lifetime = organic[0] + 0.65 * organic[1] + 0.80 * max(0.0, search["net"])
    lifetime *= horizon

    same_scene = sum(1 for a in st["assets"].values() if a.get("scene") == scene)
    same_combo = sum(1 for a in st["assets"].values()
                     if a.get("scene") == scene and a.get("evidence") == evidence)
    n_reports = _report_count(st, scene, evidence)
    exploration = 1200.0 / (1.0 + n_reports)
    if same_scene == 0:
        exploration += 700.0
    saturation = (0.84 ** same_scene) * (0.90 ** same_combo)
    return (lifetime + exploration) * saturation - PROD_COST[evidence]


def _choose_production(st, obs, day, load, budget):
    if day > 26 or budget < 4200:
        return None
    assets = st["assets"]

    allow_production, _margin = _marketing_health(st)
    if not allow_production:
        return None

    # Sequential pilot: build one asset for the strongest observable concern,
    # observe it, and only then expand.  This caps downside in a market where
    # content simply does not convert.
    if not assets:
        scene = max(SCENES, key=lambda x: _scene_factor(st, x, day))
        options = []
        for evidence in EVIDENCES:
            if (day + PROD_LEAD[evidence] <= 28
                    and load + PROD_SHIFT[evidence] <= 2
                    and PROD_COST[evidence] <= budget):
                options.append((_production_utility(st, scene, evidence, day),
                                scene, evidence))
        if options:
            options.sort(reverse=True)
            return options[0][1], options[0][2]
        return None

    # Do not build a parallel inventory before the first receipt, and never
    # stack more than one ready-but-unpublished asset.
    if _report_count(st) == 0:
        return None
    if len(assets) == 1:
        covered = set(a.get("scene") for a in assets.values())
        options = []
        for scene in SCENES:
            if scene in covered:
                continue
            for evidence in EVIDENCES:
                if (day + PROD_LEAD[evidence] <= 28
                        and load + PROD_SHIFT[evidence] <= 2
                        and PROD_COST[evidence] <= budget):
                    options.append((_production_utility(st, scene, evidence, day),
                                    scene, evidence))
        if options:
            options.sort(reverse=True)
            return options[0][1], options[0][2]
        return None
    unpublished = 0
    for aid, a in assets.items():
        if _as_int(a.get("ready_day"), 99) <= day and not _has_post(st, aid):
            unpublished += 1
    if unpublished >= 1 or len(assets) >= 14:
        return None

    feasible = []
    future_heavy = []
    for scene in SCENES:
        for evidence in EVIDENCES:
            if day + PROD_LEAD[evidence] > 28:
                continue
            utility = _production_utility(st, scene, evidence, day)
            if load + PROD_SHIFT[evidence] <= 2:
                feasible.append((utility, scene, evidence))
            elif PROD_SHIFT[evidence] == 2 and load > 0:
                # Leaving today's slot empty makes a two-shift job possible
                # tomorrow; compare that option with another quick demo.
                future_heavy.append((utility - 350.0, scene, evidence))
    if not feasible:
        return None
    feasible.sort(reverse=True)
    best = feasible[0]
    if future_heavy:
        future_heavy.sort(reverse=True)
        if future_heavy[0][0] > best[0] + 900.0:
            return None
    utility, scene, evidence = best
    cost = PROD_COST[evidence]
    if utility <= 0.0 or cost > budget:
        return None
    return scene, evidence


def _choose_research(st, obs, day, budget):
    if day > 25 or budget < RESEARCH_COST:
        return None
    if bool(obs.get("research_pending")):
        return None
    for until in st["research_requests"].values():
        if day < until:
            return None
    researched = set(r.get("scene") for r in st["research"].values())
    requested = set(st["research_requests"].keys())
    known = researched | requested
    if not known:
        summary = _realized_summary(st)
        if summary["count"] < 1 or summary["last"] < -500.0:
            return None
        return max(SCENES, key=lambda x: _scene_factor(st, x, day))
    allow_production, _margin = _marketing_health(st)
    if not allow_production:
        return None
    remaining = [x for x in SCENES if x not in known]
    if remaining:
        remaining.sort(key=lambda x: _scene_factor(st, x, day), reverse=True)
        return remaining[0]
    # A refresh is expensive; reserve it for a clearly successful late launch.
    if (not st.get("research_refresh") and day >= 17
            and _realized_summary(st)["average"] > 2500.0):
        return max(SCENES, key=lambda x: _scene_factor(st, x, day))
    return None


def _publication_candidates(st, obs, day):
    result = []
    for aid, a in st["assets"].items():
        if _as_int(a.get("ready_day"), 99) > day:
            continue
        scene = a.get("scene")
        evidence = a.get("evidence")
        if scene not in SCENES or evidence not in EVIDENCES:
            continue
        uses = _asset_uses(st, aid, obs)
        search_ready = bool((obs.get("assets") or {}).get(aid, {}).get(
            "search_ready", a.get("search_ready", False)))
        first = not _has_post(st, aid)
        if not first and not _asset_has_organic_report(st, aid):
            # Repeating an asset before seeing its first receipt adds cost but
            # no information.  The initial market pilot is the sole exception.
            continue
        options = []
        for channel in ("notes", "video"):
            c = _channel_candidate(st, scene, evidence, channel, aid, uses,
                                   search_ready, first_post=first)
            options.append(c)
        if search_ready and _asset_has_organic_report(st, aid):
            c = _channel_candidate(st, scene, evidence, "search", aid, uses,
                                   search_ready, first_search=not _has_post(st, aid, "search"))
            options.append(c)
        if not options:
            continue
        options.sort(key=lambda x: x["net"], reverse=True)
        best = options[0]
        # The first two assets form the minimum market pilot.  Afterwards a
        # newly produced asset must have a positive publication expectation.
        forced = first and len(st["assets"]) <= 1
        # Under-explored scene/evidence/channel combinations receive a modest
        # UCB-like bonus, which fades after two receipts.
        n_exact = _report_count(st, scene, evidence, best["channel"])
        bonus = 900.0 / (1.0 + n_exact)
        best = dict(best)
        best["id"] = aid
        best["scene"] = scene
        best["evidence"] = evidence
        best["uses"] = uses
        best["utility"] = best["net"] + bonus + (1200.0 if forced else 0.0)
        best["forced"] = forced
        result.append(best)
    result.sort(key=lambda x: x["utility"], reverse=True)
    return result


def _record_post(st, day, item):
    aid = item["id"]
    channel = item["channel"]
    key = (aid, channel, day)
    rec = {
        "id": aid, "channel": channel, "day": day, "bid": item["bid"],
        "scene": item["scene"], "evidence": item["evidence"],
        "ref": _as_float(((st["current"].get("media") or {}).get(channel) or {}).get(
            "reference_yuan"), 0.0),
        "ctx": _context_factor(st, item["scene"], item["evidence"], channel, day),
        "uses": _as_int(item.get("uses"), 0),
    }
    st["posts"][key] = rec
    st["post_keys"][key] = rec


def _valid_action(action, observation, previous_state):
    """Independent last-line validation against the published workbench rules."""
    if not isinstance(action, dict):
        return False
    if set(action) - {"produce", "publish", "research"}:
        return False
    day = _as_int(observation.get("day"), 1)
    remaining = _as_int(observation.get("remaining_yuan"), -1)
    if remaining < 0:
        return False
    reserve = 0

    if "produce" in action:
        q = action["produce"]
        if not isinstance(q, dict) or set(q) != {"id", "scene", "evidence"}:
            return False
        aid, scene, evidence = q.get("id"), q.get("scene"), q.get("evidence")
        if scene not in SCENES or evidence not in EVIDENCES:
            return False
        if not isinstance(aid, str) or not (1 <= len(aid) <= 24):
            return False
        if any(ch != "_" and not (ch.isascii() and ch.isalnum()) for ch in aid):
            return False
        if not any(ch.isascii() and ch.isalnum() for ch in aid):
            return False
        known = set((observation.get("assets") or {}).keys())
        if isinstance(previous_state, dict):
            known |= set(previous_state.get("assets", {}).keys())
            known |= set(previous_state.get("production", {}).keys())
        if aid in known:
            return False
        if (_as_int(observation.get("production_load"), 0)
                + PROD_SHIFT[evidence] > 2):
            return False
        if day + PROD_LEAD[evidence] > 28:
            return False
        reserve += PROD_COST[evidence]

    if "research" in action:
        scene = action["research"]
        if scene not in SCENES or day > 25:
            return False
        if bool(observation.get("research_pending")):
            return False
        reserve += RESEARCH_COST

    if "publish" in action:
        rows = action["publish"]
        if not isinstance(rows, list):
            return False
        assets = observation.get("assets") or {}
        used = set()
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"id", "channel", "bid_yuan"}:
                return False
            aid, channel, bid = row.get("id"), row.get("channel"), row.get("bid_yuan")
            if channel not in CHANNELS or aid not in assets or aid in used:
                return False
            if isinstance(bid, bool) or not isinstance(bid, int) or bid < 0:
                return False
            asset = assets.get(aid) or {}
            if _as_int(asset.get("ready_day"), 9999) > day:
                return False
            if channel == "search":
                if bid < 1 or not bool(asset.get("search_ready")):
                    return False
            used.add(aid)
            reserve += CHANNEL_BASE[channel] + bid
    return reserve <= remaining


def decide(observation):
    """Return one valid opening action; never raise into the workbench."""
    if not isinstance(observation, dict):
        return {}
    # Decisions mutate the online model.  Keep a cheap snapshot so a surprising
    # report cannot leave half-recorded work that was never actually submitted.
    backup = copy.deepcopy(_STATES.get("current"))
    day = _as_int(observation.get("day"), 1)
    # A repeated/decreasing day starts a fresh business record.  The old state
    # is irrelevant both for ID validation and for rollback after a failure.
    if backup is not None and _as_int(backup.get("last_day"), 0) >= day:
        backup = None
    try:
        action = _decide_impl(observation)
        if _valid_action(action, observation, backup):
            return action
    except Exception:
        # A malformed or surprising report must not invalidate the remaining
        # business record.  An empty action is always legal.
        pass
    # No action was submitted, so none of its tentative model mutations may
    # survive.  This also covers a defensive validation failure.
    if backup is None:
        _STATES.pop("current", None)
    else:
        _STATES["current"] = backup
    return {}


def _decide_impl(observation):
    st = _state_for(observation)
    _ingest(st, observation)
    _process_reports(st, observation)

    day = _as_int(observation.get("day"), 1)
    remaining = max(0, _as_int(observation.get("remaining_yuan"), 0))
    load = _clamp(_as_int(observation.get("production_load"), 0), 0, 2)
    spent = max(0.0, INITIAL_BUDGET - float(remaining))
    # Catch-up room is allowed, but a single opening cannot consume the whole
    # remaining budget merely because early experiments were unprofitable.
    spend_cap = max(10000.0, _spend_target(day) - spent)
    if day >= 27:
        spend_cap = max(spend_cap, float(remaining))
    spend_cap = min(spend_cap, float(remaining))
    committed = 0.0
    action = {}

    research = _choose_research(st, observation, day, spend_cap - committed)
    if research is not None:
        action["research"] = research
        committed += RESEARCH_COST
        if research in st["research_requests"]:
            st["research_refresh"] = True
        st["research_requests"][research] = day + 3

    production = _choose_production(st, observation, day, load,
                                    spend_cap - committed)
    if production is not None:
        scene, evidence = production
        aid = _new_asset_id(st, day, scene, evidence)
        action["produce"] = {"id": aid, "scene": scene, "evidence": evidence}
        committed += PROD_COST[evidence]
        st["production"][aid] = {
            "id": aid, "scene": scene, "evidence": evidence,
            "ready_day": day + PROD_LEAD[evidence], "ordered_day": day,
        }
        st["assets"][aid] = dict(st["production"][aid])

    publications = []
    _allow_production, publication_margin = _marketing_health(st)
    scene_today = {}
    chosen_ids = set()
    for item in _publication_candidates(st, observation, day):
        if item["id"] in chosen_ids:
            continue
        cost = float(item["cost"])
        if committed + cost > spend_cap + 1e-9 or cost > remaining - committed:
            continue
        if not item["forced"] and item["net"] <= publication_margin:
            continue
        # Several assets in one concern on one day increasingly overlap.
        overlap = scene_today.get(item["scene"], 0)
        if overlap >= 2 and not item["forced"]:
            continue
        publications.append({
            "id": item["id"], "channel": item["channel"],
            "bid_yuan": int(item["bid"]),
        })
        chosen_ids.add(item["id"])
        scene_today[item["scene"]] = overlap + 1
        committed += cost
        _record_post(st, day, item)
        if len(publications) >= 7:
            break
    if publications:
        action["publish"] = publications

    # Final defensive validation of the reserved amount.  If a malformed
    # observation ever caused an over-commit, drop optional work rather than
    # risking an invalid business record.
    reserve = 0
    if "produce" in action:
        reserve += PROD_COST[action["produce"]["evidence"]]
    if "research" in action:
        reserve += RESEARCH_COST
    for p in action.get("publish", []):
        reserve += CHANNEL_BASE[p["channel"]] + int(p["bid_yuan"])
    if reserve > remaining:
        # Reaching this branch means a surprising report defeated the earlier
        # checks.  Raise so the public transaction wrapper rolls back every
        # tentative production/publication record before returning {}.
        raise ValueError("reserved action exceeds opening balance")
    return action
