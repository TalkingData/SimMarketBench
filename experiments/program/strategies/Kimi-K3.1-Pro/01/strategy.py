"""Adaptive acquisition strategy for the 28-day marketing workbench.

The program is deliberately self contained and deterministic.  All learning is
reconstructed from the observation, so a fresh process is also safe.
"""

SKUS = ("basic", "travel", "premium")
CHANNELS = ("feed", "intent", "opt_in")
SCENE = {"basic": "care", "travel": "portable", "premium": "ritual"}
RESEARCH_FEE = 360000
EDIT_FEE = 980000
UNIT = 1000000.0  # 10,000 yuan; useful scaling for the small estimators


def _num(value, default=0):
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _integer(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _clip(x, lo, hi):
    return max(lo, min(hi, x))


def _net_ledger(ledger):
    if not isinstance(ledger, dict):
        return 0.0
    return _num(ledger.get("gross_fen")) - _num(ledger.get("refund_fen"))


def _history(observation):
    """Build mature order-day rows and lightly regularised channel estimates."""
    reports = [r for r in observation.get("reports", []) if isinstance(r, dict)]
    by_day = {_integer(r.get("day")): r for r in reports}
    rows = []
    global_value = 0.0
    global_weight = 0.0
    global_spend = 0.0

    for source in reports:
        day = _integer(source.get("day"))
        # A mature batch can be published in a later clearing report.
        mature = source.get("matured")
        if not isinstance(mature, dict):
            continue
        order_day = _integer(mature.get("order_day"), day)
        original = by_day.get(order_day, source)
        spend = max(0.0, _num(original.get("media_spend_fen")))
        global_spend += spend
        new_all = mature.get("new_customers", {})
        net = _net_ledger(new_all)
        contribution = _num(new_all.get("contribution_fen"))
        margin = contribution / net if net > 0 else 0.45
        margin = _clip(margin, 0.30, 0.65)
        associated = max(0.0, _num(mature.get("associated_new_net_gmv_fen")))
        if spend > 0:
            # More recent batches and batches with meaningful spend are more useful.
            recency = 1.0 + 0.025 * max(0, order_day - 10)
            weight = recency * _clip(spend / (4.0 * UNIT), 0.15, 3.0)
            global_value += weight * associated * margin / spend
            global_weight += weight

        delivery = original.get("campaign_delivery", [])
        channel_spend = {s: {c: 0.0 for c in CHANNELS} for s in SKUS}
        if isinstance(delivery, list):
            for item in delivery:
                if not isinstance(item, dict):
                    continue
                sku = item.get("sku")
                channel = item.get("channel")
                if sku in channel_spend and channel in CHANNELS:
                    channel_spend[sku][channel] += max(0.0, _num(item.get("spend_fen")))
        by_sku = mature.get("by_sku", {})
        sku_net = {}
        for sku in SKUS:
            entry = by_sku.get(sku, {}) if isinstance(by_sku, dict) else {}
            sku_net[sku] = max(0.0, _net_ledger(entry.get("new", {})))
        rows.append({"day": order_day, "spend": spend, "channels": channel_spend,
                     "sku_net": sku_net})

    if global_weight > 0:
        observed_roi = global_value / global_weight
    else:
        observed_roi = None

    # Shrink the global incremental contribution ROI towards a mildly cautious
    # prior.  This prevents one lucky first batch from releasing the full budget.
    if observed_roi is None:
        global_roi = None
    else:
        confidence = _clip(global_spend / (18.0 * UNIT), 0.0, 1.0)
        global_roi = 0.90 * (1.0 - confidence) + observed_roi * confidence

    # Delivery fill is separate from conversion economics.  A good candidate that
    # cannot buy impressions should not crowd out candidates that can.
    fill_samples = {}
    for report in reports:
        action = report.get("action")
        if not isinstance(action, dict):
            continue
        delivered = {}
        for item in report.get("campaign_delivery", []) or []:
            if isinstance(item, dict):
                delivered[item.get("id")] = max(0.0, _num(item.get("spend_fen")))
        for campaign in action.get("campaigns", []) or []:
            if not isinstance(campaign, dict):
                continue
            sku, channel = campaign.get("sku"), campaign.get("channel")
            authorized = max(0.0, _num(campaign.get("budget_fen")))
            if sku in SKUS and channel in CHANNELS and authorized > 0:
                ratio = _clip(delivered.get(campaign.get("id"), 0.0) / authorized, 0.0, 1.0)
                fill_samples.setdefault((sku, channel), []).append(ratio)

    fill_rate = {}
    for pair, samples in fill_samples.items():
        recent = samples[-6:]
        fill_rate[pair] = sum(recent) / len(recent)

    channel_roas = {}
    sku_roas = {}
    exposure = {}
    priors = {"feed": 2.00, "intent": 2.12, "opt_in": 2.25}
    for sku in SKUS:
        relevant = [r for r in rows if r["sku_net"][sku] > 0 or r["spend"] > 0]
        values = sorted(r["sku_net"][sku] for r in relevant)
        if values:
            q = values[len(values) // 4]
            med = values[len(values) // 2]
            baseline = min(0.80 * q, 0.50 * med)
        else:
            baseline = 0.0
        total_inc = 0.0
        total_spent = 0.0
        for channel in CHANNELS:
            numerator = 0.0
            denominator = 0.0
            for r in relevant:
                spends = r["channels"][sku]
                total = sum(spends.values())
                if total <= 0:
                    continue
                c_spend = spends[channel]
                incremental = max(0.0, r["sku_net"][sku] - baseline)
                numerator += incremental * c_spend / total
                denominator += c_spend
            denominator_units = denominator / UNIT
            numerator_units = numerator / UNIT
            # Three units of pseudo-exposure avoid extreme estimates from tiny tests.
            estimate = (numerator_units + 3.0 * priors[channel]) / (denominator_units + 3.0)
            channel_roas[(sku, channel)] = _clip(estimate, 0.05, 7.0)
            exposure[(sku, channel)] = denominator_units
            total_inc += numerator
            total_spent += denominator
        if total_spent > 0:
            sku_roas[sku] = (total_inc / UNIT + 4.0 * 2.05) / (total_spent / UNIT + 4.0)
        else:
            sku_roas[sku] = 2.05

    return {
        "reports": reports,
        "by_day": by_day,
        "rows": rows,
        "global_roi": global_roi,
        "observed_roi": observed_roi,
        "global_spend": global_spend,
        "channel_roas": channel_roas,
        "sku_roas": sku_roas,
        "exposure": exposure,
        "fill_rate": fill_rate,
    }


def _asset_scores(observation):
    catalog = observation.get("asset_catalog", {})
    stats = {a: [0.0, 0.0, 0.0] for a in catalog}  # sample, engaged, spend
    for report in observation.get("reports", []):
        if not isinstance(report, dict):
            continue
        for item in report.get("campaign_delivery", []) or []:
            if not isinstance(item, dict):
                continue
            asset = item.get("asset_id")
            if asset in stats:
                stats[asset][0] += max(0.0, _num(item.get("engagement_sample")))
                stats[asset][1] += max(0.0, _num(item.get("engaged")))
                stats[asset][2] += max(0.0, _num(item.get("spend_fen")))
    result = {}
    direction_prior = {
        "feed": {"proof": 1.08, "routine": 1.02, "offer": 0.97},
        "intent": {"proof": 1.02, "routine": 0.95, "offer": 1.10},
        "opt_in": {"proof": 1.03, "routine": 1.00, "offer": 1.05},
    }
    for asset, meta in catalog.items():
        if not isinstance(meta, dict):
            continue
        sample, engaged, spend = stats.get(asset, [0.0, 0.0, 0.0])
        rate = (engaged + 25.0) / (sample + 100.0)
        engagement_multiplier = _clip(0.85 + 0.60 * rate, 0.82, 1.20)
        produced = 1.025 if meta.get("variant") == "produced" else 1.0
        result[asset] = {"engagement": engagement_multiplier * produced,
                         "spend": spend, "sample": sample}
    return result, direction_prior


def _best_asset(observation, sku, channel, asset_stats, direction_prior, forced_direction=None):
    choices = []
    for asset, meta in observation.get("asset_catalog", {}).items():
        if not isinstance(meta, dict) or meta.get("sku") != sku:
            continue
        direction = meta.get("direction")
        if forced_direction is not None and direction != forced_direction:
            continue
        score = asset_stats.get(asset, {}).get("engagement", 1.0)
        score *= direction_prior.get(channel, {}).get(direction, 1.0)
        choices.append((score, asset))
    if not choices:
        return None
    # Asset id as tie breaker makes behavior stable across Python versions/runs.
    choices.sort(key=lambda x: (-x[0], x[1]))
    if choices:
        return choices[0][1]
    if forced_direction is not None:
        return _best_asset(observation, sku, channel, asset_stats, direction_prior)
    return None


def _research_adjustments(observation):
    demand = {}
    competition = {}
    for report in observation.get("reports", []):
        result = report.get("research_result") if isinstance(report, dict) else None
        if not isinstance(result, dict):
            continue
        contexts = result.get("by_context", {})
        if result.get("kind") == "demand":
            for scene, value in contexts.items():
                if not isinstance(value, dict):
                    continue
                sample = _num(value.get("sample"))
                if sample > 0:
                    rate = _num(value.get("shopping_today")) / sample
                    demand[scene] = _clip(0.80 + 2.0 * rate, 0.75, 1.30)
        elif result.get("kind") == "competition":
            for scene, value in contexts.items():
                if not isinstance(value, dict):
                    continue
                for channel in ("feed", "intent"):
                    item = value.get(channel, {})
                    if not isinstance(item, dict):
                        continue
                    sample = _num(item.get("sample"))
                    if sample > 0:
                        share = _num(item.get("rival_impressions")) / sample
                        competition[(scene, channel)] = _clip(1.08 - 0.35 * share, 0.78, 1.08)
    return demand, competition


def _allocate(cap, weights, limits):
    """Weighted allocation with hard per-candidate authorization ceilings."""
    n = len(weights)
    result = [0] * n
    active = set(range(n))
    pool = max(0, int(cap))
    while active and pool > 0:
        total_weight = sum(max(0.0, weights[i]) for i in active)
        if total_weight <= 0:
            break
        saturated = []
        for i in active:
            allowance = max(0, int(limits[i]) - result[i])
            share = pool * max(0.0, weights[i]) / total_weight
            if share >= allowance:
                saturated.append(i)
        if not saturated:
            for i in active:
                result[i] += int(pool * max(0.0, weights[i]) / total_weight)
            break
        for i in saturated:
            allowance = max(0, int(limits[i]) - result[i])
            result[i] += allowance
            pool -= allowance
            active.remove(i)
    residue = max(0, int(cap) - sum(result))
    if residue:
        candidates = [i for i in range(n) if result[i] < int(limits[i])]
        if candidates:
            i = max(candidates, key=lambda j: weights[j])
            result[i] += min(residue, int(limits[i]) - result[i])
    return result


def _early_layout(day):
    if day == 1:
        pairs = [("basic", "feed"), ("travel", "feed"), ("premium", "feed"),
                 ("basic", "opt_in"), ("travel", "opt_in"), ("premium", "opt_in")]
    elif day == 2:
        pairs = [("basic", "intent"), ("travel", "intent"), ("premium", "intent"),
                 ("basic", "opt_in"), ("travel", "opt_in"), ("premium", "opt_in")]
    else:
        pairs = [("basic", "feed"), ("basic", "intent"),
                 ("travel", "feed"), ("travel", "intent"),
                 ("premium", "feed"), ("premium", "intent")]
    return pairs


def _daily_cap(day, history, observation):
    roi = history["global_roi"]
    if roi is None:
        caps = {1: 3.0, 2: 3.6, 3: 4.2, 4: 4.8, 5: 5.4}
        cap = caps.get(day, 4.0) * UNIT
        # Immature gross sales are only a pacing signal, never a reason for a
        # large scale-up: they include natural orders and are not yet net of refunds.
        recent = [r for r in history["reports"][-3:] if _num(r.get("media_spend_fen")) > 0]
        if recent:
            sales = sum(_num(r.get("new_gross_gmv_fen")) for r in recent)
            spend = sum(_num(r.get("media_spend_fen")) for r in recent)
            raw_roas = sales / spend if spend > 0 else 0.0
            if raw_roas < 1.0 and spend > 8.0 * UNIT:
                cap *= 0.65
            elif raw_roas > 3.0:
                cap *= 1.15
        return int(cap)

    if roi < 0.55:
        cap = 0.35 * UNIT
    elif roi < 0.75:
        cap = 0.8 * UNIT
    elif roi < 1.05:
        cap = 1.5 * UNIT
    elif roi < 1.35:
        cap = 4.0 * UNIT
    elif roi < 1.80:
        cap = 8.0 * UNIT
    elif roi < 2.50:
        cap = 12.0 * UNIT
    else:
        cap = 16.0 * UNIT

    # With enough mature evidence, stop throwing good money after a clearly
    # unprofitable market.  A tiny late test is still allowed before day 18.
    if history["global_spend"] > 25.0 * UNIT and roi < 0.75 and day >= 16:
        cap = 0
    if history["global_spend"] > 45.0 * UNIT and roi < 0.95 and day >= 20:
        cap = 0
    # Once economics are demonstrated, catch up with the unused pacing budget.
    days_left = max(1, 29 - day)
    remaining = max(0, _integer(observation.get("budget_remaining_fen")))
    if roi > 1.45:
        pace = remaining / days_left * (1.15 if day < 20 else 1.45)
        cap = max(cap, min(remaining, int(pace)))
    if roi > 2.0 and day >= 20:
        cap = max(cap, min(remaining, int(remaining / days_left * 1.8)))
    return int(max(0, cap))


def _promotion(observation, day, history, candidate_scores):
    if day > 25:
        return None
    desired = None
    discount = 800
    if day == 1:
        desired = "basic"
    elif day == 3:
        desired = "travel"
    elif day == 5:
        desired = "premium"
    else:
        roi = history["global_roi"]
        if roi is None or roi < 1.35 or day < 10:
            return None
        # Continue only the strongest SKU, and leave at least seven days between
        # promotions so that mature non-promotion days remain available.
        desired = max(SKUS, key=lambda s: candidate_scores.get((s, "feed"), 0.0))

    previous = []
    for report in observation.get("reports", []):
        action = report.get("action") if isinstance(report, dict) else None
        if not isinstance(action, dict):
            continue
        promo = action.get("promotion")
        if isinstance(promo, dict):
            promo = [promo]
        for p in promo or []:
            if isinstance(p, dict) and p.get("sku") == desired:
                previous.append(_integer(report.get("day")))
    if day >= 10 and previous and day - max(previous) < 8:
        return None
    if len(previous) >= 3:
        return None
    start, end = day + 1, day + 3
    for p in observation.get("promotions", []) or []:
        if not isinstance(p, dict) or p.get("sku") != desired:
            continue
        old_start = _integer(p.get("from_day"))
        old_end = _integer(p.get("through_day"))
        if start <= old_end and old_start <= end:
            return None
    return {"sku": desired, "discount_bps": discount}


def _service_requests(observation, day, history, asset_stats):
    refresh = None
    research = None
    research_days = {1: "demand", 2: "competition", 7: "demand",
                     14: "competition", 21: "demand"}
    if day in research_days and day <= 27:
        research = research_days[day]
    if (day >= 14 and history["global_spend"] > 20.0 * UNIT and
            _num(history["global_roi"], 0) < 0.75):
        research = None
    available = _integer(observation.get("production_capacity", {}).get("available"))
    initial_edits = {1: "basic-proof-a", 2: "travel-proof-a", 3: "premium-proof-a"}
    base = initial_edits.get(day)
    if base not in observation.get("asset_catalog", {}):
        base = None
    if day == 12 and available > 0 and _num(history["global_roi"], 0) > 1.45:
        # Refresh a proven, heavily delivered asset rather than an untested one.
        eligible = [(v.get("spend", 0.0), a) for a, v in asset_stats.items()
                    if a in observation.get("asset_catalog", {})]
        if eligible:
            eligible.sort(key=lambda x: (-x[0], x[1]))
            base = eligible[0][1]
    if base and available >= 1 and day + 2 <= 28:
        refresh = {"base_asset_id": base, "route": "edit"}
    return refresh, research


def _decide(observation):
    day = _integer(observation.get("round"), 1)
    if day < 1 or day > 28:
        return {}
    remaining = max(0, _integer(observation.get("budget_remaining_fen")))
    if remaining <= 0:
        return {}
    history = _history(observation)
    asset_stats, direction_prior = _asset_scores(observation)
    demand_research, competition_research = _research_adjustments(observation)

    active_discounts = observation.get("active_discounts_bps", {})
    interest = _clip(_num(observation.get("category_interest_index"), 100) / 100.0, 0.70, 1.35)
    interviews = observation.get("entry_interviews", {})
    rival_activity = observation.get("rival_activity", {})
    partner = observation.get("partner_board", {})
    catalog = observation.get("catalog", {})

    candidate_scores = {}
    candidate_assets = {}
    candidate_limits = {}
    quoted_contacts = [_num(partner.get(s, {}).get("contact_price_fen")) for s in SKUS]
    quoted_contacts = [p for p in quoted_contacts if p > 0]
    typical_contact = 1.0
    if quoted_contacts:
        typical_contact = sum(quoted_contacts) / len(quoted_contacts)
    for sku in SKUS:
        product = catalog.get(sku, {})
        price = max(1.0, _num(product.get("price_fen"), 1.0))
        cost = _num(product.get("unit_cost_fen"))
        fee = _num(product.get("retained_fee_fen"))
        discount = _clip(_num(active_discounts.get(sku, 0)) / 10000.0, 0.0, 1.0)
        effective_price = price * (1.0 - discount)
        margin = _clip((effective_price - cost - fee) / price, 0.05, 0.70)
        scene = SCENE[sku]
        interview = interviews.get(scene, {})
        sample = _num(interview.get("sample"))
        demand_multiplier = 1.0
        if sample > 0:
            accessible = (_num(interview.get("brand_shortlisted")) +
                          _num(interview.get("comparing"))) / sample
            demand_multiplier *= _clip(0.85 + 0.30 * accessible, 0.85, 1.12)
        demand_multiplier *= demand_research.get(scene, 1.0)
        demand_multiplier *= _clip(interest ** 0.5, 0.82, 1.16)

        for channel in CHANNELS:
            if channel == "opt_in":
                board = partner.get(sku, {})
                if _integer(board.get("capacity_estimate"), 1) <= 0:
                    continue
                respondents = _num(board.get("respondents"))
                if respondents > 0:
                    fit = _num(board.get("need_fit")) / respondents
                    considered = _num(board.get("already_consider_brand")) / respondents
                    demand_multiplier_opt = _clip(0.82 + 0.35 * fit + 0.08 * (1.0 - considered), 0.80, 1.22)
                else:
                    demand_multiplier_opt = 1.0
            else:
                demand_multiplier_opt = 1.0
            forced = None
            if day <= 3:
                early_directions = {
                    1: {"feed": "proof", "opt_in": "offer"},
                    2: {"intent": "offer", "opt_in": "routine"},
                    3: {"feed": "routine", "intent": "proof"},
                }
                forced = early_directions[day].get(channel)
            asset = _best_asset(observation, sku, channel, asset_stats, direction_prior, forced)
            if asset is None:
                continue
            score = history["channel_roas"].get((sku, channel), 2.0) * margin
            if channel == "opt_in":
                contact_price = max(1.0, _num(partner.get(sku, {}).get("contact_price_fen"), typical_contact))
                score *= _clip((typical_contact / contact_price) ** 0.65, 0.45, 1.65)
            score *= 0.70 + 0.30 * history["sku_roas"].get(sku, 2.05) / 2.05
            score *= demand_multiplier * demand_multiplier_opt
            activity = rival_activity.get(scene, "quiet")
            if channel in ("feed", "intent"):
                if activity == "active":
                    score *= 0.96
                elif activity == "heavy":
                    score *= 0.88
                score *= competition_research.get((scene, channel), 1.0)
            if history["exposure"].get((sku, channel), 0.0) < 1.0:
                score *= 1.08  # finite exploration bonus
            if (sku, channel) in history["fill_rate"]:
                score *= 0.30 + 0.70 * history["fill_rate"][(sku, channel)]
            candidate_scores[(sku, channel)] = max(0.01, score)
            candidate_assets[(sku, channel)] = asset
            if channel == "opt_in":
                capacity = max(0, _integer(partner.get(sku, {}).get("capacity_estimate")))
                price = max(0, _integer(partner.get(sku, {}).get("contact_price_fen")))
                candidate_limits[(sku, channel)] = int(capacity * price * 1.20)
            else:
                candidate_limits[(sku, channel)] = remaining

    if not candidate_scores:
        return {}
    if day <= 3:
        pairs = [p for p in _early_layout(day) if p in candidate_scores]
    else:
        pairs = sorted(candidate_scores, key=lambda p: (-candidate_scores[p], p[0], p[1]))[:6]
    # Keep a SKU/channel on the same slot whenever possible.  Besides making the
    # reports interpretable, this avoids needless resets of platform learning.
    slot_history = {}
    for report in history["reports"]:
        old_action = report.get("action")
        if not isinstance(old_action, dict):
            continue
        for old in old_action.get("campaigns", []) or []:
            if isinstance(old, dict):
                slot_history[(old.get("sku"), old.get("channel"))] = old.get("id")
    slot_for_pair = {}
    occupied = set()
    for pair in pairs:
        old_slot = slot_history.get(pair)
        if old_slot in ("p1", "p2", "p3", "p4", "p5", "p6") and old_slot not in occupied:
            slot_for_pair[pair] = old_slot
            occupied.add(old_slot)
    free_slots = [slot for slot in ("p1", "p2", "p3", "p4", "p5", "p6") if slot not in occupied]
    for pair in pairs:
        if pair not in slot_for_pair:
            slot_for_pair[pair] = free_slots.pop(0)
    if not pairs:
        return {}

    refresh, research = _service_requests(observation, day, history, asset_stats)
    service_fee = (EDIT_FEE if refresh else 0) + (RESEARCH_FEE if research else 0)
    # Keep service requests only when they cannot jeopardise legal submission.
    if service_fee >= remaining:
        refresh = None
        research = None
        service_fee = 0
    cap = min(_daily_cap(day, history, observation), remaining - service_fee)
    if cap <= 0:
        pairs = []

    if day > 3 and cap < 2.0 * UNIT:
        pairs = pairs[:3]
    elif day > 3 and cap < 0.8 * UNIT:
        pairs = pairs[:1]

    if day <= 3:
        weights = [1.0 for _ in pairs]
    else:
        # Superlinear weighting exploits leaders, while the additive term keeps a
        # small amount of exploration in every selected candidate.
        mean_score = sum(candidate_scores[p] for p in pairs) / max(1, len(pairs))
        weights = [(candidate_scores[p] / max(mean_score, 0.01)) ** 2 + 0.22 for p in pairs]
    weight_sum = sum(weights)
    budgets = []
    if pairs and weight_sum > 0:
        limits = [candidate_limits.get(p, remaining) for p in pairs]
        budgets = _allocate(cap, weights, limits)

    campaigns = []
    target_by_sku = {"basic": 19000, "travel": 20000, "premium": 20000}
    for index, pair in enumerate(pairs):
        sku, channel = pair
        budget = max(0, int(budgets[index]))
        if budget <= 0:
            continue
        target = target_by_sku[sku]
        if channel == "opt_in":
            target = 18000
        fill = history["fill_rate"].get(pair)
        if fill is not None and fill < 0.08:
            target = 12000
        elif fill is not None and fill < 0.25:
            target = 15000
        campaigns.append({
            "id": slot_for_pair[pair],
            "sku": sku,
            "channel": channel,
            "asset_id": candidate_assets[pair],
            "objective": "new_customer",
            "budget_fen": budget,
            "target_net_roas_bps": target,
        })

    promotion = _promotion(observation, day, history, candidate_scores)
    action = {}
    if campaigns:
        action["campaigns"] = campaigns
    if promotion:
        action["promotion"] = promotion
    if refresh:
        action["refresh"] = refresh
    if research:
        action["research"] = research
    return action


def _validate(observation, action):
    """Last line of defence: never knowingly emit an invalid joint action."""
    if not isinstance(action, dict):
        return {}
    day = _integer(observation.get("round"), 1)
    remaining = max(0, _integer(observation.get("budget_remaining_fen")))
    assets = observation.get("asset_catalog", {})
    clean = {}
    total = 0
    campaigns = action.get("campaigns", [])
    valid_campaigns = []
    used = set()
    if isinstance(campaigns, list):
        for c in campaigns:
            if not isinstance(c, dict) or len(valid_campaigns) >= 6:
                continue
            cid, sku, channel = c.get("id"), c.get("sku"), c.get("channel")
            asset = c.get("asset_id")
            budget = _integer(c.get("budget_fen"), -1)
            target = _integer(c.get("target_net_roas_bps"), -1)
            if (cid not in ("p1", "p2", "p3", "p4", "p5", "p6") or cid in used or
                    sku not in SKUS or channel not in CHANNELS or asset not in assets or
                    assets[asset].get("sku") != sku or budget < 0 or target < 0):
                continue
            if total + budget > remaining:
                budget = max(0, remaining - total)
            used.add(cid)
            total += budget
            valid_campaigns.append({"id": cid, "sku": sku, "channel": channel,
                                    "asset_id": asset, "objective": "new_customer",
                                    "budget_fen": int(budget),
                                    "target_net_roas_bps": int(target)})
    if valid_campaigns:
        clean["campaigns"] = valid_campaigns

    promotion = action.get("promotion")
    if isinstance(promotion, dict) and day <= 25:
        sku = promotion.get("sku")
        discount = _integer(promotion.get("discount_bps"), -1)
        overlap = False
        start, end = day + 1, day + 3
        for p in observation.get("promotions", []) or []:
            if isinstance(p, dict) and p.get("sku") == sku:
                if start <= _integer(p.get("through_day")) and _integer(p.get("from_day")) <= end:
                    overlap = True
        if sku in SKUS and 0 <= discount <= 10000 and not overlap:
            clean["promotion"] = {"sku": sku, "discount_bps": discount}

    refresh = action.get("refresh")
    available = _integer(observation.get("production_capacity", {}).get("available"))
    if (isinstance(refresh, dict) and refresh.get("base_asset_id") in assets and
            refresh.get("route") == "edit" and available >= 1 and day + 2 <= 28 and
            total + EDIT_FEE <= remaining):
        clean["refresh"] = {"base_asset_id": refresh["base_asset_id"], "route": "edit"}
        total += EDIT_FEE
    research = action.get("research")
    if research in ("demand", "competition") and day <= 27 and total + RESEARCH_FEE <= remaining:
        clean["research"] = research
    return clean


def decide(observation):
    try:
        if not isinstance(observation, dict):
            return {}
        return _validate(observation, _decide(observation))
    except Exception:
        # An empty action is always preferable to losing the whole market run.
        return {}
