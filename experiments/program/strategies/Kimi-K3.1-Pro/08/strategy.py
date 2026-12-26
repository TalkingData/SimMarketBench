"""Adaptive launch policy for the Qijian L1 workbench.

Only observation data and in-process state are used.  The policy deliberately
values platform-attributed orders below their gross margin: attribution can
overlap, while refunds and fulfilment still have to be paid.
"""
import math

SCENES = ("storage", "quiet", "pet", "upkeep")
CHANNELS = ("notes", "video", "search")
BASE = {"notes": 4100, "video": 5200, "search": 1600}
PRODUCE = {
    "demo": (4200, 1, 2),
    "bench": (7900, 2, 4),
    "diary": (7500, 2, 5),
}
S = None


def _new_state():
    return {
        "last_day": 0, "sent": {}, "receipts": [], "receipt_keys": set(),
        "research": {}, "retail": {}, "last_content": {}, "seq": 0,
        "productions": [], "last_action": None,
    }


def _num(mapping, key, default=0):
    try:
        value = mapping.get(key, default)
        return value if isinstance(value, (int, float)) else default
    except Exception:
        return default


def _mean(rows, field, default=None):
    if not rows:
        return default
    return sum(_num(r, field, 0) for r in rows) / float(len(rows))


def _scene_score(obs, scene):
    m = obs.get("market", {}).get(scene, {})
    c = obs.get("competitor", {}).get(scene, {})
    shopping = _num(m, "shopping_search_index", 100)
    conversation = _num(m, "conversation_index", 100)
    repeated = _num(c, "repeated_claims", 100)
    substitute = _num(c, "substitute_price_yuan", 699)
    score = shopping + 0.30 * conversation - 0.20 * repeated
    score += 12.0 * math.log(max(0.55, min(1.8, substitute / 699.0)))
    research = S["research"].get(scene)
    if research:
        sample = max(1, _num(research, "sample", 120))
        intent = _num(research, "near_term_intent", 0) / sample
        # Research is a direct demand signal, but retain market information.
        score *= 0.72 + 1.25 * intent
    cycle = obs.get("category_cycle")
    if cycle:
        score *= max(0.82, min(1.20, _num(cycle, "index", 100) / 100.0))
    return max(25.0, score)


def _refund_value(obs):
    maturity = obs.get("retail_maturity") or {}
    orders = _num(maturity, "orders", 0)
    refunds = _num(maturity, "refunds", 0)
    if orders > 0:
        rate = max(0.02, min(0.38, refunds / float(orders)))
    else:
        # Recent daily refunds provide a weak early signal.
        ro = sum(_num(r, "orders", 0) for r in obs.get("retail", []))
        rr = sum(_num(r, "refunds", 0) for r in obs.get("retail", []))
        rate = max(0.04, min(0.30, rr / float(ro))) if ro else 0.10
    # Kept order: 699-365-21=313. Refund: returned revenue and costs => -65.
    gross_per_order = 313.0 - 378.0 * rate
    # Same order may be attributed to several posts.  This haircut is also a
    # safeguard against optimizing for platform attribution instead of lift.
    posts_today = max(1, len(S["sent"].get(obs.get("day", 1), [])))
    overlap = 0.62 if posts_today <= 1 else (0.54 if posts_today == 2 else 0.46)
    measured = _incremental_factor()
    if measured is not None:
        overlap = measured
    return gross_per_order * overlap


def _incremental_factor():
    """Calibrate attribution against observed whole-shop order lift."""
    days = sorted(S["retail"])
    if len(days) < 5:
        return None
    # Days untouched by this or the preceding opening's posts estimate the
    # no-new-marketing counterfactual.  Prefer the early uncontaminated days.
    quiet = []
    for d in days:
        if not S["sent"].get(d) and not S["sent"].get(d - 1):
            quiet.append(_num(S["retail"][d], "orders", 0))
    if not quiet:
        return None
    quiet.sort()
    baseline = quiet[len(quiet) // 2]
    total_x = 0.0
    total_lift = 0.0
    points = 0
    for d in days:
        if d - 1 not in S["retail"]:
            continue
        x = sum(_num(r, "attributed_orders", 0) for r in S["receipts"]
                if _num(r, "post_day", -1) in (d, d - 1))
        if x <= 0:
            continue
        actual = (_num(S["retail"][d], "orders", 0) +
                  _num(S["retail"][d - 1], "orders", 0))
        total_x += x
        total_lift += actual - 2.0 * baseline
        points += 1
    if points < 3 or total_x < 45:
        return None
    # A 24-attributed-order prior at 50% incrementality prevents one noisy
    # retail day from switching the entire plan on or off.
    return max(0.12, min(1.0, (12.0 + total_lift) / (24.0 + total_x)))


def _delivery_adjust(row, obs, channel, scene):
    old_delivery = _num(row, "delivery", 100)
    new_delivery = _num(obs.get("media", {}).get(channel, {}), "delivery_index", old_delivery)
    ratio = new_delivery / float(max(35, old_delivery))
    old_demand = _num(row, "demand", 100)
    new_demand = _scene_score(obs, scene)
    demand_ratio = new_demand / float(max(35, old_demand))
    return max(0.58, min(1.65, ratio ** 0.55 * demand_ratio ** 0.35))


def _prediction(obs, asset_id, channel, heated=True):
    asset = obs.get("assets", {}).get(asset_id, {})
    scene = asset.get("scene", "storage")
    evidence = asset.get("evidence", "demo")
    rows = S["receipts"]
    channel_rows = [r for r in rows if r.get("channel") == channel]
    scene_rows = [r for r in channel_rows if r.get("scene") == scene]
    evidence_rows = [r for r in scene_rows if r.get("evidence") == evidence]
    own_rows = [r for r in evidence_rows if r.get("id") == asset_id]
    if heated:
        won = [r for r in channel_rows if r.get("won")]
        if len(won) >= 2:
            channel_rows_for_prior = won
        else:
            channel_rows_for_prior = channel_rows
    else:
        lost = [r for r in channel_rows if not r.get("won")]
        channel_rows_for_prior = lost

    ref = max(0, _num(obs.get("media", {}).get(channel, {}), "reference_yuan", 0))
    estimated_cost = BASE[channel] + (0.92 * ref if heated else 0)
    prior = max(2.0, estimated_cost / 205.0)
    if not heated and not channel_rows_for_prior:
        prior *= 0.30
    cm = _mean(channel_rows_for_prior, "attributed_orders")
    if cm is not None:
        n = len(channel_rows_for_prior)
        pred = (3.0 * prior + n * cm) / (3.0 + n)
    else:
        pred = prior

    # Successively specialize only when the relevant sample supports it.
    for subset, strength in ((scene_rows, 2.5), (evidence_rows, 2.0), (own_rows, 1.5)):
        if heated:
            won_subset = [r for r in subset if r.get("won")]
            if len(won_subset) >= 1:
                subset = won_subset
        elif subset:
            lost_subset = [r for r in subset if not r.get("won")]
            if lost_subset:
                subset = lost_subset
        if subset:
            adjusted = [_num(r, "attributed_orders", 0) *
                        _delivery_adjust(r, obs, channel, scene) for r in subset]
            avg = sum(adjusted) / len(adjusted)
            n = len(subset)
            pred = (strength * pred + n * avg) / (strength + n)

    # Before any scene-specific receipt, use demand and research as a prior.
    if not scene_rows:
        all_scores = [_scene_score(obs, s) for s in SCENES]
        typical = sum(all_scores) / 4.0
        pred *= max(0.68, min(1.48, _scene_score(obs, scene) / max(1.0, typical)))
    research = S["research"].get(scene)
    if research:
        sample = max(1, _num(research, "sample", 120))
        proof = _num(research, "wants_verifiable_proof", 0) / sample
        if evidence == "demo":
            pred *= 1.02 - 0.20 * proof
        elif evidence == "bench":
            pred *= 1.00 + 0.25 * proof
        else:
            pred *= 0.98 + 0.22 * proof
    uses = _num(asset, "uses", 0)
    pred *= max(0.64, 0.955 ** uses)
    same_channel_uses = len([r for r in rows if r.get("id") == asset_id and r.get("channel") == channel])
    pred *= max(0.68, 0.93 ** same_channel_uses)
    return max(0.0, pred)


def _clearing_ratio(channel):
    rows = [r for r in S["receipts"] if r.get("channel") == channel and r.get("won")]
    ratios = []
    for r in rows:
        ref = _num(r, "reference", 0)
        if ref > 0:
            ratios.append(max(0.0, (_num(r, "paid_yuan", BASE[channel]) - BASE[channel]) / ref))
    if not ratios:
        return 0.92
    ratios.sort()
    # Slightly conservative about future clearing prices.
    return max(0.15, min(1.35, ratios[min(len(ratios) - 1, int(0.65 * len(ratios)))]))


def _bid_for(channel, ref, expected_roi):
    if channel != "search" and ref <= 0:
        return 0
    rows = [r for r in S["receipts"] if r.get("channel") == channel]
    wins = len([r for r in rows if r.get("won")])
    win_rate = wins / float(len(rows)) if rows else 0.65
    factor = 1.10 if channel != "search" else 1.15
    if len(rows) >= 2 and win_rate < 0.50:
        factor = 1.28
    elif win_rate > 0.82 and expected_roi < 1.35:
        factor = 1.04
    if expected_roi > 1.65:
        factor = max(factor, 1.22)
    return max(1 if channel == "search" else 0, int(math.ceil(ref * factor)))


def _research_choice(obs, day, remaining):
    if day > 12 or obs.get("research_pending") or remaining < 2200:
        return None
    # Four non-overlapping reports are enough; later budget is better used on
    # creative and distribution.  Pick the most promising unsurveyed scene.
    choices = [s for s in SCENES if s not in S["research"]]
    if not choices:
        return None
    requested = set(S.get("research_requested", set()))
    # Requests are also recorded so a delayed report cannot cause repetition.
    choices = [s for s in choices if s not in requested]
    if not choices:
        return None
    return max(choices, key=lambda s: _scene_score(obs, s))


def _produce_choice(obs, day, remaining):
    if day > 18 or remaining < 4200:
        return None
    load = _num(obs, "production_load", 0)
    assets = obs.get("assets", {})
    count = len(S["productions"])
    if count >= 8:
        return None
    rows = S["receipts"]
    if count >= 5 and len(rows) >= 7:
        value = _refund_value(obs)
        paid = sum(_num(r, "paid_yuan", 0) for r in rows)
        orders = sum(_num(r, "attributed_orders", 0) for r in rows)
        if paid > 0 and orders * value / paid < 0.60:
            return None
    existing_demos = {a.get("scene") for a in S["productions"] if a.get("evidence") == "demo"}
    ranked = sorted(SCENES, key=lambda s: _scene_score(obs, s), reverse=True)
    scene = None
    evidence = None
    if count < 4:
        for candidate in ranked:
            if candidate not in existing_demos:
                scene, evidence = candidate, "demo"
                break
    else:
        # Wait for evidence before committing to longer, more expensive shoots.
        if len(rows) < 3:
            return None
        paid0 = sum(_num(r, "paid_yuan", 0) for r in rows)
        orders0 = sum(_num(r, "attributed_orders", 0) for r in rows)
        if paid0 and orders0 * _refund_value(obs) / paid0 < 0.78:
            return None
        # Do not fill every quiet production gap with another demo: leaving a
        # shift free permits a bench/diary job on the following day.
        premium = [(a.get("scene"), a.get("evidence")) for a in S["productions"]]
        for candidate in ranked:
            preferred = "diary" if candidate in ("upkeep", "storage") else "bench"
            research = S["research"].get(candidate)
            if research:
                proof = _num(research, "wants_verifiable_proof", 0) / float(max(1, _num(research, "sample", 120)))
                if proof < 0.42 and candidate == "storage":
                    preferred = "demo"
            if (candidate, preferred) not in premium:
                scene, evidence = candidate, preferred
                break
        if scene is None and count < 7:
            scene, evidence = ranked[0], "demo"
    if scene is None:
        return None
    cost, shifts, lead = PRODUCE[evidence]
    if load + shifts > 2 or day + lead > 26 or cost > remaining:
        # A demo can fit a partially occupied shift and is useful only early.
        if evidence != "demo" and day <= 12 and load <= 1 and count < 6:
            evidence = "demo"
            cost, shifts, lead = PRODUCE[evidence]
        else:
            return None
    S["seq"] = max(S["seq"], count) + 1
    asset_id = "%s_%s_%02d" % (scene, evidence, S["seq"])
    while asset_id in assets:
        S["seq"] += 1
        asset_id = "%s_%s_%02d" % (scene, evidence, S["seq"])
    work = {"id": asset_id[:24], "scene": scene, "evidence": evidence}
    S["productions"].append(dict(work))
    return work, cost


def _record(obs):
    day = _num(obs, "day", _num(obs, "round", 1))
    if S["last_day"] and day <= S["last_day"]:
        # Normally each opening occurs once.  Avoid learning a receipt twice
        # even if a caller retries an opening.
        return day
    research = obs.get("research")
    if research:
        scene = research.get("scene")
        if scene in SCENES:
            old = S["research"].get(scene)
            if not old or _num(research, "field_day", 0) >= _num(old, "field_day", 0):
                S["research"][scene] = dict(research)
    for r in obs.get("retail", []):
        if isinstance(r, dict) and "day" in r:
            S["retail"][r["day"]] = dict(r)
    for r in obs.get("post_reports", []):
        if not isinstance(r, dict):
            continue
        key = (r.get("id"), r.get("post_day"), r.get("channel"))
        if key in S["receipt_keys"]:
            continue
        S["receipt_keys"].add(key)
        enriched = dict(r)
        sent = S["sent"].get(_num(r, "post_day", 0), [])
        original = next((p for p in sent if p.get("id") == r.get("id") and
                         p.get("channel") == r.get("channel")), None)
        if original:
            enriched["bid"] = original.get("bid_yuan", 0)
            enriched["reference"] = original.get("_reference", 0)
            enriched["delivery"] = original.get("_delivery", 100)
            enriched["demand"] = original.get("_demand", 100)
        enriched.setdefault("reference", 0)
        enriched.setdefault("delivery", 100)
        enriched.setdefault("demand", 100)
        if "scene" not in enriched:
            enriched["scene"] = (obs.get("assets", {}).get(r.get("id"), {}).get("scene"))
        if "evidence" not in enriched:
            enriched["evidence"] = (obs.get("assets", {}).get(r.get("id"), {}).get("evidence"))
        S["receipts"].append(enriched)
    S["last_day"] = day
    return day


def decide(observation):
    """Return one valid Action for the current opening observation."""
    global S
    try:
        day = _num(observation, "day", _num(observation, "round", 1))
        if S is None or day == 1 or day < S.get("last_day", 0):
            S = _new_state()
            S["research_requested"] = set()
        if S.get("last_day") == day and S.get("last_action") is not None:
            return S["last_action"]
        _record(observation)
        if day > 28:
            return {}
        remaining = max(0, int(_num(observation, "remaining_yuan", 0)))
        action = {}
        committed = 0

        research = _research_choice(observation, day, remaining)
        if research:
            action["research"] = research
            S["research_requested"].add(research)
            committed += 2200
            remaining -= 2200

        produced = _produce_choice(observation, day, remaining)
        if produced:
            work, cost = produced
            action["produce"] = work
            committed += cost
            remaining -= cost

        if _num(observation, "stock_units", 0) <= 0:
            S["last_action"] = action
            return action

        value = _refund_value(observation)
        rows = S["receipts"]
        total_paid = sum(_num(r, "paid_yuan", 0) for r in rows)
        total_orders = sum(_num(r, "attributed_orders", 0) for r in rows)
        global_roi = total_orders * value / total_paid if total_paid else 0.0
        periods_left = max(1, 29 - day)
        pace = min(23000.0, remaining * (1.75 if global_roi < 1.5 else 2.35) / periods_left)
        if day <= 10:
            pace = max(10500.0, pace)
        if day >= 26 and global_roi > 1.15:
            pace = remaining
        daily_cap = int(min(remaining, pace))

        candidates = []
        assets = observation.get("assets", {})
        ranked_scenes = sorted(SCENES, key=lambda s: _scene_score(observation, s), reverse=True)
        scene_rank = {s: i for i, s in enumerate(ranked_scenes)}
        for asset_id, asset in assets.items():
            if _num(asset, "ready_day", 999) > day:
                continue
            for channel in CHANNELS:
                if channel == "search":
                    if not asset.get("search_ready"):
                        continue
                    last = S["last_content"].get(asset_id)
                    if last is not None and not (1 <= day - last <= 10):
                        continue
                heated = True
                pred = _prediction(observation, asset_id, channel, True)
                ref = max(0, int(_num(observation.get("media", {}).get(channel, {}), "reference_yuan", 0)))
                provisional_bid = _bid_for(channel, ref, 1.0)
                expected_paid = BASE[channel] + (_clearing_ratio(channel) * ref if provisional_bid else 0)
                expected_paid = min(expected_paid, BASE[channel] + provisional_bid)
                roi = pred * value / max(1.0, expected_paid)
                bid = _bid_for(channel, ref, roi)
                reserve = BASE[channel] + bid
                scene = asset.get("scene", "storage")
                ch_rows = [r for r in rows if r.get("channel") == channel]
                scene_rows = [r for r in ch_rows if r.get("scene") == scene]
                own = [r for r in scene_rows if r.get("id") == asset_id]
                exploration = 0.0
                sent_channels = [p for ps in S["sent"].values() for p in ps]
                if day <= 11:
                    if not any(p.get("channel") == channel for p in sent_channels):
                        exploration += 6800.0 if channel == "search" else 4200.0
                    elif channel == "search" and len(ch_rows) == 0 and len(sent_channels) < 8:
                        exploration += 1200.0
                    if len(ch_rows) < 2:
                        exploration += 1700.0
                    if not scene_rows and channel != "search":
                        exploration += 1900.0
                    if not own and channel != "search":
                        exploration += 450.0
                # Prefer fresh creatives when expected returns are similar.
                novelty = 180.0 * min(3, len(own))
                score = pred * value - expected_paid + exploration - novelty
                score -= 80.0 * scene_rank.get(scene, 2)
                candidates.append({
                    "id": asset_id, "channel": channel, "bid_yuan": bid,
                    "reserve": reserve, "expected": expected_paid,
                    "profit": pred * value - expected_paid,
                    "score": score, "scene": scene, "pred": pred,
                    "reference": ref,
                    "delivery": _num(observation.get("media", {}).get(channel, {}), "delivery_index", 100),
                    "demand": _scene_score(observation, scene),
                })

                # Base-only notes/video is a real option: an auction loss still
                # receives base distribution.  Offer it only once data show
                # that paying for heat is unattractive, avoiding blind spend.
                if channel != "search" and day >= 8 and ref > 0:
                    heated_rows = [r for r in ch_rows if r.get("won")]
                    if heated_rows:
                        heat_orders = _mean(heated_rows, "attributed_orders", 0)
                        heat_paid = _mean(heated_rows, "paid_yuan", BASE[channel])
                        if heat_orders * value < 0.80 * heat_paid:
                            base_pred = _prediction(observation, asset_id, channel, False)
                            base_profit = base_pred * value - BASE[channel]
                            candidates.append({
                                "id": asset_id, "channel": channel, "bid_yuan": 0,
                                "reserve": BASE[channel], "expected": BASE[channel],
                                "profit": base_profit, "score": base_profit,
                                "scene": scene, "pred": base_pred, "reference": ref,
                                "delivery": _num(observation.get("media", {}).get(channel, {}), "delivery_index", 100),
                                "demand": _scene_score(observation, scene),
                            })

        candidates.sort(key=lambda c: c["score"], reverse=True)
        chosen = []
        used_assets = set()
        spent = 0
        max_posts = 1 if day <= 3 else 2
        if day >= 10 and global_roi > 1.55:
            max_posts = 3
        early_explore = len(rows) < 8 and day <= 11
        for c in candidates:
            if len(chosen) >= max_posts or c["id"] in used_assets:
                continue
            if spent + c["reserve"] > daily_cap:
                continue
            if c["channel"] == "search" and c["profit"] < -600.0 and len([r for r in rows if r.get("channel") == "search"]) >= 1:
                continue
            # During exploration buy information; thereafter require a positive
            # conservative contribution estimate.  Never chase a known loser.
            threshold = -4200.0 if early_explore else 250.0
            if len(rows) >= 6 and global_roi < 0.62:
                threshold = 800.0
            if c["score"] < threshold and c["profit"] < threshold:
                continue
            if chosen and any(x["scene"] == c["scene"] for x in chosen):
                # Simultaneous same-scene posts have especially overlapping
                # audiences; allow them only for a very strong measured case.
                if c["profit"] < 3500.0:
                    continue
            chosen.append(c)
            used_assets.add(c["id"])
            spent += c["reserve"]

        if chosen:
            action["publish"] = []
            S["sent"][day] = []
            for c in chosen:
                public = {"id": c["id"], "channel": c["channel"], "bid_yuan": int(c["bid_yuan"])}
                action["publish"].append(public)
                internal = dict(public)
                internal["_reference"] = c["reference"]
                internal["_delivery"] = c["delivery"]
                internal["_demand"] = c["demand"]
                S["sent"][day].append(internal)
                if c["channel"] in ("notes", "video"):
                    S["last_content"][c["id"]] = day
        # Final defensive budget check (all bids, not expected clearing).
        if committed + spent > _num(observation, "remaining_yuan", 0):
            return {}
        S["last_action"] = action
        return action
    except Exception:
        # An empty action is always valid and preferable to invalidating a run.
        return {}
