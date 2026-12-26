"""Adaptive city merchant operations policy (standard library only)."""

# A little process-local learning is useful, but every decision is also
# reconstructible from the observation alone.
_memory = {"known": 0.80, "unknown": 0.50, "offers": [], "types": {}, "attempts": {}}


def _num(x, default=0):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else default


def _mid(band, default=0.0):
    if isinstance(band, list) and len(band) == 2:
        return (_num(band[0]) + _num(band[1])) / 2.0
    return default


def _area(district):
    try:
        n = int(str(district)[1:])
    except Exception:
        return 0
    return 0 if n <= 6 else (1 if n <= 12 else 2)


def _key(m):
    return (m.get("district"), m.get("slot"), m.get("category"))


def _available_capacity(m):
    """Expected weekly units not already committed to rival platforms."""
    cap = max(0, _num(m.get("weekly_capacity")))
    reserved = m.get("reserved_band")
    rival = m.get("rival_orders_band")
    if reserved is not None:
        other = _mid(reserved)
    elif rival is not None:
        other = _mid(rival)
    else:
        # Unreported shops are useful, but discount them for unknown sharing.
        other = 0.30 * cap
    return max(0.0, cap - other)


def _listing_factor(m, base=0.52):
    # Margin is not platform revenue.  It is only a signal that the shop will
    # keep listing after the two introductory subsidy weeks.
    margin = _num(m.get("unit_margin_fen"), 400)
    factor = base + max(-0.14, min(0.12, (margin - 350.0) / 5000.0))
    if m.get("status") == "expired":
        lifetime = _num(m.get("lifetime_orders"))
        if lifetime <= 0:
            factor *= 0.55
        else:
            factor *= 0.85
    return max(0.25, min(0.70, factor))


def _balanced_staffing(weights, current):
    """Integer 960-hour allocation, with a small operating floor per area."""
    floors = [24, 24, 24]
    remainder = 960 - sum(floors)
    weights = [max(1.0, float(x)) for x in weights]
    total = sum(weights)
    raw = [floors[i] + remainder * weights[i] / total for i in range(3)]
    target = [int(x) for x in raw]
    left = 960 - sum(target)
    order = sorted(range(3), key=lambda i: (raw[i] - target[i], weights[i]), reverse=True)
    for i in range(left):
        target[order[i % 3]] += 1
    # Do not churn staffing for tiny differences.
    if sum(max(0, target[i] - current[i]) for i in range(3)) < 20:
        return None
    return target


def decide(observation):
    global _memory
    try:
        r = int(observation.get("round", 1))
        if r == 1:
            _memory = {"known": 0.80, "unknown": 0.50, "offers": [], "types": {}, "attempts": {}}
        elif _memory.get("offers"):
            by_id = {m.get("id"): m for m in observation.get("merchants", [])}
            old = _memory["offers"]
            attempts = _memory.setdefault("attempts", {})
            for mid in old:
                key = str(mid)
                if by_id.get(mid, {}).get("joined"):
                    attempts.pop(key, None)
                else:
                    attempts[key] = min(4, int(attempts.get(key, 0)) + 1)
            types = _memory.get("types", {})
            for label in ("known", "unknown"):
                group = [mid for mid in old if types.get(str(mid)) == label]
                if len(group) >= 5:
                    success = sum(1 for mid in group if by_id.get(mid, {}).get("joined"))
                    measured = success / float(len(group))
                    _memory[label] = 0.60 * _memory.get(label, 0.5) + 0.40 * measured
    except Exception:
        r = 1

    merchants = observation.get("merchants", [])
    cells = observation.get("cells", [])
    staffing = list(observation.get("staffing", [320, 320, 320]))
    while len(staffing) < 3:
        staffing.append(320)
    staffing = [max(0, int(_num(x, 320))) for x in staffing[:3]]
    field_hours = max(0, int(_num(observation.get("field_hours"), 960)))
    max_shifts = min(80, max(0, int(_num(observation.get("dispatch_shifts"), 80))))
    known_acceptance = max(0.35, min(0.95, _memory.get("known", 0.80)))
    unknown_acceptance = max(0.12, min(0.75, _memory.get("unknown", 0.50)))

    quoted_bonuses = sorted(m.get("requested_bonus_yuan") for m in merchants
                            if isinstance(m.get("requested_bonus_yuan"), int)
                            and not isinstance(m.get("requested_bonus_yuan"), bool)
                            and m.get("requested_bonus_yuan") >= 0)
    market_bonus = quoted_bonuses[len(quoted_bonuses) // 2] if quoted_bonuses else 150

    # Last week's residual demand is the cleanest indicator of where a new
    # merchant creates orders rather than merely taking them from old shops.
    gaps = {}
    demand = {}
    cell_info = {}
    for c in cells:
        ck = (c.get("district"), c.get("slot"))
        scheduled = max(0, _num(c.get("scheduled_riders")))
        last_cap = max(0, _num(c.get("rider_capacity")))
        cats = {}
        for x in c.get("categories", []):
            k = (c.get("district"), c.get("slot"), x.get("category"))
            req = max(0, _num(x.get("requests")))
            stockout = max(0, _num(x.get("stockouts")))
            miss = max(0, _num(x.get("rider_misses")))
            delivered = max(0, _num(x.get("delivered")))
            stock = max(0, _num(x.get("scheduled_stock")))
            demand[k] = max(req, delivered + stockout + miss)
            # Current scheduled stock can reveal a new deficit even when the
            # handover week happened not to stock out.
            emerging = max(0, req - stock)
            gaps[k] = float(stockout) + 0.30 * emerging
            cats[x.get("category")] = {"baseline_gap": max(0, demand[k] - stock),
                "stock": stock, "req": demand[k],
                "stockout": stockout, "miss": miss,
                "delivered": delivered,
            }
        cell_info[ck] = {"scheduled": scheduled, "last_cap": last_cap, "cats": cats}

    # Learn how much of the apparently shareable capacity merchants actually
    # list.  Shrink the median toward a conservative prior for small samples.
    observed_ratios = []
    for m in merchants:
        listed = max(0, _num(m.get("last_listed_units")))
        cap = max(0, _num(m.get("weekly_capacity")))
        if m.get("joined") and m.get("status") == "active" and listed > 0 and cap >= 10:
            available = max(1.0, _available_capacity(m))
            observed_ratios.append(max(0.05, min(1.10, listed / available)))
    listing_base = 0.52
    if observed_ratios:
        observed_ratios.sort()
        med = observed_ratios[len(observed_ratios) // 2]
        weight = min(0.75, len(observed_ratios) / 30.0)
        listing_base = max(0.22, min(0.85, (1.0 - weight) * 0.52 + weight * med))

    # Recruited supply is not included in scheduled_stock.  Net it out before
    # interpreting a current stock deficit, otherwise a saturated niche keeps
    # attracting redundant offers week after week.
    current_recruited = {}
    newly_current = {}
    future_recruited = {}
    for m in merchants:
        if not m.get("joined"):
            continue
        k = _key(m)
        cap = _available_capacity(m)
        status = m.get("status")
        estimate = cap * _listing_factor(m, listing_base)
        if status == "active":
            aw = int(_num(m.get("activation_week")))
            listed = max(0, _num(m.get("last_listed_units")))
            if listed <= 0:
                if int(_num(m.get("activation_week"))) >= r and _num(m.get("last_orders")) <= 0:
                    listed = 0.80 * estimate
                else:
                    listed = max(0, _num(m.get("last_orders")))
            current_recruited[k] = current_recruited.get(k, 0.0) + listed
            if aw >= r:
                newly_current[k] = newly_current.get(k, 0.0) + listed
        elif status == "onboarding":
            aw = int(_num(m.get("activation_week"), r + 1))
            if aw <= r:
                current_recruited[k] = current_recruited.get(k, 0.0) + 0.80 * estimate
                newly_current[k] = newly_current.get(k, 0.0) + 0.80 * estimate
            elif aw == r + 1:
                future_recruited[k] = future_recruited.get(k, 0.0) + 0.60 * estimate

    # Rebuild the emerging part of each gap with all current recruited supply.
    for c in cells:
        for x in c.get("categories", []):
            k = (c.get("district"), c.get("slot"), x.get("category"))
            req = demand.get(k, 0.0)
            stock = max(0, _num(x.get("scheduled_stock")))
            stockout = max(0, _num(x.get("stockouts")))
            # A historical stockout already reflects stores active last week,
            # but not the cohort activating now.  The forward stock plan does
            # reflect neither original-store changes nor any recruited store.
            emerging = max(0.0, req - stock)
            historical_gap = max(0.0, stockout - newly_current.get(k, 0.0))
            forward_gap = max(0.0, emerging - current_recruited.get(k, 0.0))
            gaps[k] = max(0.0, max(historical_gap, forward_gap)
                          - future_recruited.get(k, 0.0))

    # Recruitment cannot monetize stock above realistic rider capacity.  Use
    # last week's misses as a discount, leaving newly added shifts to relieve
    # part of that constraint rather than treating supply as the only limit.
    rider_factor = {}
    for c in cells:
        ck = (c.get("district"), c.get("slot"))
        cap = max(0, _num(c.get("rider_capacity")))
        delivered = 0
        misses = 0
        for x in c.get("categories", []):
            delivered += max(0, _num(x.get("delivered")))
            misses += max(0, _num(x.get("rider_misses")))
        attempted = delivered + misses
        rider_factor[ck] = max(0.25, min(1.0, cap / float(attempted))) if attempted > cap and cap > 0 else 1.0
    for k in list(gaps):
        gaps[k] *= rider_factor.get((k[0], k[1]), 1.0)

    # Dispatch: estimate category-limited demand for riders, then buy only
    # shifts with at least 13 expected incremental deliveries (5*13 > 60).
    shift_options = []
    for ck, info in cell_info.items():
        estimated_need = 0.0
        direct_need = 0.0
        for cat, x in info["cats"].items():
            k = (ck[0], ck[1], cat)
            supply = x["stock"] + current_recruited.get(k, 0.0)
            estimated_need += min(float(x["req"]), supply)
            direct_need += x["delivered"] + x["miss"]
        # Blend the auditable last actual with the current stock-based plan.
        need = 0.45 * direct_need + 0.55 * estimated_need
        if direct_need > info["last_cap"] and info["last_cap"] > 0:
            need = max(need, 0.85 * direct_need)
        total_miss = sum(x["miss"] for x in info["cats"].values())
        # Never buy speculative capacity in a cell that already had ample
        # riders.  Otherwise require either observed misses or a stock-based
        # demand forecast exceeding this week's schedule.
        evidence = total_miss > 0 or estimated_need > info["scheduled"] + 10.0
        if info["last_cap"] >= direct_need and total_miss <= 0:
            evidence = False
        deficit = max(0.0, need - info["scheduled"]) if evidence else 0.0
        while deficit >= 13.0:
            units = min(20.0, deficit)
            shift_options.append((units, ck[0], ck[1]))
            deficit -= units
    shift_options.sort(key=lambda x: (-x[0], x[1], x[2]))
    available_yuan = max(0, int(_num(observation.get("available_cash_fen"))) // 100)
    buffer = min(5000, max(0, available_yuan // 20))
    max_shifts = min(max_shifts, max(0, (available_yuan - buffer) // 60))
    chosen_shifts = shift_options[:max_shifts]
    dispatch = []
    for units, district, slot in chosen_shifts:
        dispatch.append({"district": district, "slot": slot, "shifts": 1})
    # Coalesce entries for readability and to stay well below the item limit.
    merged = {}
    for d in dispatch:
        key = (d["district"], d["slot"])
        merged[key] = merged.get(key, 0) + 1
    dispatch = [{"district": k[0], "slot": k[1], "shifts": v}
                for k, v in sorted(merged.items())]
    dispatch_cost = 60 * sum(d["shifts"] for d in dispatch)

    # Leave a modest working-capital buffer for actual per-order rider fees.
    budget = max(0, available_yuan - dispatch_cost - buffer)

    support_items = []
    for m in merchants:
        if not m.get("joined"):
            continue
        mid = m.get("id")
        if not isinstance(mid, int):
            continue
        status = m.get("status")
        cap = _available_capacity(m)
        last_orders = max(0, _num(m.get("last_orders")))
        req = m.get("service_request", "none")
        kind = req if req in ("assortment", "picking") else None
        value = -1.0
        reason = 0
        baseline_gap = cell_info.get((m.get("district"), m.get("slot")), {}).get(
            "cats", {}).get(m.get("category"), {}).get("baseline_gap", 0.0)
        support_orders = min(max(last_orders, 0.45 * cap), baseline_gap)
        if status == "dormant":
            # Reactivation is immediate and usually the best use of field time.
            value = 5.0 * min(0.60 * cap, max(0.35 * cap, last_orders), baseline_gap) - 100.0
            reason = 4
        elif req in ("assortment", "picking"):
            value = 5.0 * min(max(10.0, 0.28 * max(last_orders, 0.45 * cap)), baseline_gap) - 100.0
            reason = 3
        elif status == "onboarding" and int(_num(m.get("activation_week"), r + 1)) <= r:
            value = 5.0 * min(0.22 * cap, baseline_gap) - 100.0
            reason = 2
        elif int(_num(m.get("contract_until"))) <= r and r < 12:
            # At the final opening there is no future renewal to protect.
            value = 3.0 * min(max(last_orders, 0.20 * cap), baseline_gap) - 100.0
            reason = 2
        elif last_orders <= 0 and status == "active":
            value = 2.0 * min(0.20 * cap, baseline_gap) - 100.0
            reason = 1
        if value > 20:
            hours = max(0, int(_num(m.get("support_hours"))))
            support_items.append({"id": mid, "hours": hours, "value": value,
                                  "kind": kind, "reason": reason,
                                  "area": _area(m.get("district")), "key": _key(m),
                                  "supply": max(0.0, min(support_orders, 0.35 * cap))})
    support_items.sort(key=lambda x: (-x["reason"], -x["value"] / max(1, x["hours"]), x["id"]))

    recruit_items = []
    if r <= 11:
        remaining_weeks = max(0.0, 11.5 - r)
        reserve_weeks = 2 if r <= 10 else 1
        for m in merchants:
            mid = m.get("id")
            if not isinstance(mid, int) or m.get("joined"):
                continue
            if m.get("status") not in ("prospect", "expired"):
                continue
            k = _key(m)
            gap = gaps.get(k, 0.0)
            cap = _available_capacity(m)
            if cap < 5 or gap < 4 or remaining_weeks <= 0:
                continue
            factor = _listing_factor(m, listing_base)
            has_quote = isinstance(m.get("requested_bonus_yuan"), int) and not isinstance(m.get("requested_bonus_yuan"), bool)
            acceptance = known_acceptance if has_quote else unknown_acceptance
            weekly = min(cap * factor, gap)
            attempts = int(_memory.get("attempts", {}).get(str(mid), 0))
            if attempts >= 3:
                continue
            requested = m.get("requested_bonus_yuan")
            if isinstance(requested, int) and not isinstance(requested, bool):
                bonus = max(0, requested)
                if attempts > 0:
                    bonus = int(bonus * (1.0 + 0.18 * attempts)) + 5 * attempts
                elif acceptance < 0.38 and bonus > 0:
                    bonus = int(bonus * 1.15) + 5
            else:
                quote_factor = 0.90 if r <= 7 else 0.75
                quote_factor *= 1.0 + 0.20 * attempts
                if acceptance < 0.30:
                    quote_factor *= 1.20
                bonus = max(0, int(market_bonus * min(1.60, quote_factor)))
            subsidy = 1
            orders = weekly * remaining_weeks
            # The 80 yuan visit is incurred even on failure; other costs and
            # operating contribution are weighted by expected acceptance.
            intro_subsidy = subsidy * weekly * min(2.0, remaining_weeks)
            expected = (acceptance * (5.0 * orders - 200.0 - bonus - intro_subsidy)
                        - 80.0)
            request = m.get("service_request", "none")
            matched_kind = request if request in ("assortment", "picking") else None
            # Onboarding support protects listing/continuation.  An explicit
            # matched request receives a larger benefit estimate.
            lift = 0.24 if matched_kind else 0.10
            support_gain = 5.0 * lift * weekly * min(4.0, remaining_weeks) - 100.0
            add_support = support_gain > 0 and weekly >= 8
            if add_support:
                expected += acceptance * support_gain
            # Require a margin of safety for shared-capacity and demand noise.
            if expected <= max(40.0, 0.08 * (bonus + 280.0)):
                continue
            hours = max(0, int(_num(m.get("visit_hours"))))
            support_hours = max(0, int(_num(m.get("support_hours")))) if add_support else 0
            worst_cost = 80 + 200 + bonus + subsidy * int(_num(m.get("weekly_capacity"))) * reserve_weeks
            if add_support:
                worst_cost += 100
            recruit_items.append({"id": mid, "hours": hours + support_hours, "value": expected,
                                  "bonus": bonus, "subsidy": subsidy,
                                  "cost": worst_cost, "area": _area(m.get("district")),
                                  "key": k, "supply": acceptance * weekly,
                                  "gap0": gap, "has_quote": has_quote,
                                  "support_kind": matched_kind if add_support else False,
                                  "weekly": weekly, "remaining_weeks": remaining_weeks,
                                  "acceptance": acceptance})
    recruit_items.sort(key=lambda x: (-x["value"] / max(1, x["hours"]), -x["value"], x["id"]))

    used = [0, 0, 0]
    spent = 0
    total_hours = 0
    support = []
    service = []
    recruit = []
    offered = []
    offer_types = {}

    def incremental_area_cost(area, hours):
        before = max(0, used[area] - staffing[area])
        after = max(0, used[area] + hours - staffing[area])
        return 20 * (after - before)

    # One ranking prevents a large onboarding/service cohort from crowding out
    # much more valuable recruitment merely because it was processed first.
    tasks = [(0, x) for x in support_items] + [(1, x) for x in recruit_items]
    tasks.sort(key=lambda tx: (-tx[1]["value"] / max(1, tx[1]["hours"]),
                               tx[0], -tx[1]["value"], tx[1]["id"]))
    for task_type, item in tasks:
        h = item["hours"]
        a = item["area"]
        if task_type == 1:
            residual = gaps.get(item["key"], 0.0)
            if residual < 4:
                continue
            actual_weekly = min(item["weekly"], residual)
            horizon = item["remaining_weeks"]
            acc = item["acceptance"]
            expected_now = acc * (5.0 * actual_weekly * horizon - 200.0
                                  - item["bonus"] - item["subsidy"] * actual_weekly * min(2.0, horizon)) - 80.0
            if expected_now <= 20.0:
                continue
            item["supply"] = min(item["supply"], acc * actual_weekly)
            base_cost = item["cost"]
        else:
            base_cost = 100
        borrowed_cost = incremental_area_cost(a, h)
        extra = base_cost + borrowed_cost
        if item["value"] <= borrowed_cost:
            continue
        if total_hours + h > field_hours or spent + extra > budget:
            continue
        used[a] += h
        total_hours += h
        spent += extra
        if task_type == 1:
            recruit.append({"merchant": item["id"], "bonus_yuan": int(item["bonus"]),
                            "per_order_yuan": int(item["subsidy"])})
            offered.append(item["id"])
            offer_types[str(item["id"])] = "known" if item["has_quote"] else "unknown"
            if item.get("support_kind") is not False:
                if item["support_kind"] in ("assortment", "picking"):
                    service.append({"merchant": item["id"], "kind": item["support_kind"]})
                else:
                    support.append(item["id"])
        else:
            if item["kind"]:
                service.append({"merchant": item["id"], "kind": item["kind"]})
            else:
                support.append(item["id"])
        gaps[item["key"]] = max(0.0, gaps.get(item["key"], 0.0) - item["supply"])

    action = {}
    if recruit:
        action["recruit"] = recruit
    if support:
        action["support"] = support
    if service:
        action["service"] = service
    if dispatch:
        action["dispatch"] = dispatch

    # Move next week's hours toward demonstrated economic activity.  This is
    # optional; omit it rather than endanger this week's cash validation.
    if r < 11:
        future_weights = []
        future_total = 0
        for a in range(3):
            remaining = sum(x["hours"] for x in recruit_items
                            if x["area"] == a and x["id"] not in offered
                            and gaps.get(x["key"], 0.0) >= 6)
            future_total += remaining
            # Preserve a reasonable share of current operational work and
            # allocate otherwise idle hours toward unfinished recruitment.
            future_weights.append(max(24, min(520, used[a] + 0.35 * remaining)))
        target = _balanced_staffing(future_weights, staffing) if future_total >= 40 else None
        if target is not None:
            moved = sum(max(0, target[i] - staffing[i]) for i in range(3))
            if spent + 3 * moved <= budget:
                action["staffing"] = target

    _memory["offers"] = offered
    _memory["types"] = offer_types
    return action
