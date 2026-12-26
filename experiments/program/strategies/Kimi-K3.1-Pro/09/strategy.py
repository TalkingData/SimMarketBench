"""Adaptive content-acquisition and account-development policy for Hexu.

Only observation data and Python's standard library are used.  The live opening
limits are treated as authoritative; local accounting is used solely to choose
between opportunities, never to enlarge those limits.
"""

SEGMENTS = ("fast", "dining", "franchise")
ROLES = ("store", "hq", "finance")
BASE_FEE = {"trade": 7800, "clinic": 11500, "partner": 9800}
FOLLOW_FEE = {"triage": 1100, "workshop": 5200, "pilot": 13500,
              "brief": 2800, "reserve": 3800}
HOURS = {"triage": 1, "workshop": 2, "pilot": 3, "brief": 1, "reserve": 1}
# Contract revenue less base delivery cost, before store and access charges.
BASE_MARGIN = {"fast": 13500, "dining": 21200, "franchise": 31200}
EVIDENCE = {"store": "demo", "hq": "case", "finance": "worksheet"}
ROLE_FIT = {
    "fast": {"store": 1.16, "hq": 1.04, "finance": 0.83},
    "dining": {"store": 1.00, "hq": 1.16, "finance": 0.94},
    "franchise": {"store": 0.80, "hq": 1.17, "finance": 1.10},
}
ORGANIC = ("organic", "natural", "inbound", "walkin", "walk_in",
           "existing", "baseline", "direct", "自然", "原有")
CHANNEL_WORDS = ("trade", "clinic", "partner", "campaign", "content",
                 "media", "event", "专题", "诊所", "专场")


def _fresh_state():
    return {
        "last_week": 0, "seen": set(), "marketed": set(),
        "terminal": set(), "signed": set(), "reports": [],
        "campaigns": [], "committed": 0, "last_campaign_week": -9,
    }


_S = _fresh_state()


def _num(mapping, key, default=0):
    try:
        value = mapping.get(key, default)
        return default if value is None else value
    except Exception:
        return default


def _index(mapping, key, default=100.0):
    try:
        value = mapping.get(key, default)
        return float(default if value is None else value)
    except Exception:
        return float(default)


def _touch(lead, name):
    touches = lead.get("touches") or {}
    try:
        return int(touches.get(name, 0) or 0)
    except Exception:
        return 0


def _organic(lead):
    source = str(lead.get("source", "")).lower()
    return any(word in source for word in ORGANIC)


def _marketed(account_id, lead):
    if account_id in _S["marketed"]:
        return True
    source = str(lead.get("source", "")).lower()
    return any(word in source for word in CHANNEL_WORDS)


def _margin(lead):
    segment = lead.get("segment", "fast")
    stores = max(1, int(_num(lead, "stores", 1)))
    # Expected access cost and a modest allowance for delivery slippage.
    return BASE_MARGIN.get(segment, 13500) + 900 * stores - 4300


def _quality(account_id, lead, week):
    """A ranking score, not a probability; larger means better expected value."""
    margin = _margin(lead)
    engagement = float(_num(lead, "engagement", 0))
    score = margin / 1000.0 + min(engagement, 150.0) * 0.22
    if _marketed(account_id, lead):
        score += 24.0
    elif _organic(lead):
        score -= 55.0
    segment = lead.get("segment")
    if segment == "franchise":
        score += 10.0
    elif segment == "dining":
        score += 4.0
    diagnostic = lead.get("diagnostic") or {}
    stage = str(diagnostic.get("stage", "")).lower()
    if any(x in stage for x in ("ready", "selected", "purchase", "commit", "决策", "采购")):
        score += 25.0
    elif any(x in stage for x in ("evaluat", "valid", "qualified", "active", "评估", "核验")):
        score += 15.0
    elif any(x in stage for x in ("dormant", "stalled", "unfit", "lost", "停滞", "流失")):
        score -= 55.0
    decision = diagnostic.get("decision_in_weeks")
    if isinstance(decision, int):
        if decision <= 1:
            score += 24.0
        elif decision <= 3:
            score += 17.0
        elif decision <= 6:
            score += 8.0
        elif decision > 12:
            score -= 22.0
        # A workshop must leave time to brief, reserve and deliver.
        if week + decision > 28:
            score -= 50.0
    committee = lead.get("committee") or {}
    for role in ROLES:
        signal = str(committee.get(role, "")).lower()
        weight = 1.25 if role in ("hq", "finance") else 1.0
        if signal == "support":
            score += 5.0 * weight
        elif signal == "concern":
            score -= 2.0 * weight
        elif signal == "unconfirmed":
            score -= 1.0 * weight
    if lead.get("renewal_signal") == "reported_offer":
        score += 3.0  # A concrete competitive event, but also a reason to act now.
    selection = lead.get("selection_week")
    if isinstance(selection, int):
        distance = selection - week
        if distance < 0:
            score -= 20.0
        elif distance <= 2:
            score += 18.0
        elif distance <= 5:
            score += 8.0
        if selection > 27:
            score -= 60.0
    return score


def _ingest(observation, leads, week):
    """Learn channel yields and attribute newly visible companies to campaigns."""
    reports = observation.get("reports") or []
    for report in reports:
        signature = (report.get("week"), report.get("segment"), report.get("role"),
                     report.get("channel"), report.get("paid_yuan"),
                     report.get("new_crm_accounts"))
        if not any((r.get("week"), r.get("segment"), r.get("role"), r.get("channel"),
                    r.get("paid_yuan"), r.get("new_crm_accounts")) == signature
                   for r in _S["reports"]):
            _S["reports"].append(dict(report))
    # Sources normally identify the channel directly.  The receipt/first_week
    # fallback also handles anonymized source labels without counting old leads.
    new_items = [(aid, lead) for aid, lead in leads.items() if aid not in _S["seen"]]
    for aid, lead in new_items:
        source = str(lead.get("source", "")).lower()
        if any(word in source for word in CHANNEL_WORDS):
            _S["marketed"].add(aid)
    for report in reports:
        target_week = int(_num(report, "week", -1)) + 1
        eligible = [(aid, lead) for aid, lead in new_items
                    if lead.get("segment") == report.get("segment")
                    and int(_num(lead, "first_week", -1)) == target_week
                    and not _organic(lead)]
        eligible.sort(key=lambda item: float(_num(item[1], "engagement", 0)), reverse=True)
        count = min(len(eligible), max(0, int(_num(report, "new_crm_accounts", 0))))
        for aid, _ in eligible[:count]:
            _S["marketed"].add(aid)
    for event in observation.get("deliveries") or []:
        aid = event.get("id")
        status = event.get("status")
        if not aid:
            continue
        if status in ("lost", "terminated", "accepted"):
            _S["terminal"].add(aid)
        elif status == "signed":
            _S["signed"].add(aid)
            _S["terminal"].discard(aid)
    _S["seen"].update(leads.keys())


def _pilot_pending(lead, week):
    until = lead.get("pilot_pending_until")
    return (lead.get("pilot_result") is None and isinstance(until, int)
            and _touch(lead, "pilot") > 0 and week < until)


def _brief_target(lead):
    """Return the most useful untouched role/evidence pair, if any."""
    committee = lead.get("committee") or {}
    touches = lead.get("touches") or {}
    declared = lead.get("declared_role") if lead.get("declared_role") in ROLES else None
    handoff_roles = []
    for handoff in reversed((lead.get("internal_handoffs") or [])[-3:]):
        role = handoff.get("receiver")
        if role in ROLES and role not in handoff_roles:
            handoff_roles.append(role)
    candidates = []
    for role in ROLES:
        if int(touches.get("brief_" + role, 0) or 0):
            continue
        signal = str(committee.get(role, "")).lower()
        value = 0.0
        if signal == "concern":
            value += 34.0
        elif signal == "unconfirmed":
            value += 17.0
        elif signal == "support":
            value -= 14.0
        else:
            value += 4.0
        if role in handoff_roles:
            value += 24.0
        if role == declared:
            value += 10.0
        segment = lead.get("segment")
        if role == "hq" and segment in ("dining", "franchise"):
            value += 8.0
        if role == "finance" and segment == "franchise":
            value += 10.0
        if role == "store" and segment == "fast":
            value += 7.0
        if lead.get("migration_request") == "documents" and role == "finance":
            value += 36.0
        if lead.get("migration_request") == "store_trial" and role == "store":
            value += 10.0
        candidates.append((value, role))
    if not candidates:
        return None
    value, role = max(candidates)
    # Do not buy content for an already supportive, low-need buying committee.
    if value < 12.0:
        return None
    return value, role, EVIDENCE[role]


def _reserve_choice(lead, week, capacity):
    selection = lead.get("selection_week")
    if not isinstance(selection, int):
        return None
    units = lead.get("implementation_units")
    if not isinstance(units, int) or units <= 0:
        return None
    choices = []
    for raw_start, raw_remaining in capacity.items():
        try:
            start = int(raw_start)
            remaining = int(raw_remaining)
        except (TypeError, ValueError):
            continue
        if not (week + 1 <= start <= week + 4):
            continue
        # Only the selection week and following two weeks are convertible.
        if not (selection <= start <= selection + 2):
            continue
        if start > 28 or remaining < units:
            continue
        delay_cost = max(0, start - selection)
        # Tight launches strongly favor the earliest date.  Flexible projects
        # still favor early delivery because each delayed week costs 2,700 yuan.
        preference_penalty = 0 if lead.get("launch_preference") != "flexible" else delay_cost
        choices.append((delay_cost, preference_penalty, start, units))
    if not choices:
        return None
    _, _, start, units = min(choices)
    return start, units


def _followups(observation, leads, week):
    remaining = max(0, int(_num(observation, "remaining_yuan", 0)))
    hours = max(0, int(_num(observation, "available_sales_hours", 0)))
    next_hours = max(0, int(_num(observation, "next_week_sales_hours", 0)))
    capacity = dict(observation.get("implementation_open") or {})
    selected = []
    used_accounts = set()

    def eligible_base(aid, lead):
        if aid in used_accounts or aid in _S["terminal"] or aid in _S["signed"]:
            return False
        if _organic(lead) and aid not in _S["marketed"]:
            return False
        return True

    def add(aid, action, role=None, evidence=None, start_week=None):
        nonlocal remaining, hours
        cost = FOLLOW_FEE[action]
        need = HOURS[action]
        if cost > remaining or need > hours:
            return False
        item = {"id": aid, "action": action}
        if action == "brief":
            item["role"] = role
            item["evidence"] = evidence
        elif action == "reserve":
            item["start_week"] = int(start_week)
        selected.append(item)
        used_accounts.add(aid)
        remaining -= cost
        hours -= need
        return True

    # Reservations are perishable: an otherwise good project can miss its only
    # convertible start window while other work consumes the week.
    reserves = []
    for aid, lead in leads.items():
        if not eligible_base(aid, lead) or not lead.get("workshop_verified"):
            continue
        if _touch(lead, "reserve") or lead.get("reserved_start_week") is not None:
            continue
        if lead.get("pilot_result") == "blocked":
            continue
        choice = _reserve_choice(lead, week, capacity)
        if choice is None:
            continue
        start, units = choice
        selection = lead.get("selection_week", start)
        urgency = max(0, start - week)
        priority = 2000.0 + _quality(aid, lead, week) - 35.0 * urgency
        if isinstance(selection, int) and selection < week:
            priority -= 30.0
        reserves.append((priority, aid, lead, start, units))
    reserves.sort(key=lambda item: (item[0], item[1]), reverse=True)
    for _, aid, lead, start, units in reserves:
        # Recheck capacity after earlier reservations in this same submission.
        choice = _reserve_choice(lead, week, capacity)
        if choice is None:
            continue
        start, units = choice
        if add(aid, "reserve", start_week=start):
            for key in list(capacity):
                try:
                    if int(key) == start:
                        capacity[key] = int(capacity[key]) - units
                except (TypeError, ValueError):
                    pass

    candidates = []
    for aid, lead in leads.items():
        if not eligible_base(aid, lead):
            continue
        pending = _pilot_pending(lead, week)
        # During a pilot no new work except reserve (handled above) is legal.
        if pending:
            continue
        quality = _quality(aid, lead, week)
        workshop_done = bool(lead.get("workshop_verified"))
        pilot_done = _touch(lead, "pilot") > 0
        selection = lead.get("selection_week")
        imminent = isinstance(selection, int) and 0 <= selection - week <= 3

        if workshop_done and not pilot_done and lead.get("pilot_result") is None and week <= 17:
            diagnostic = lead.get("diagnostic") or {}
            integration = str(diagnostic.get("integration", "")).lower()
            requested = lead.get("migration_request") == "store_trial"
            difficult = any(x in integration for x in ("complex", "high", "legacy", "custom", "复杂", "高"))
            # A pilot is expensive; volunteer only for large, technically risky
            # projects, but always respect an explicit store-trial request.
            if requested or (difficult and _margin(lead) >= 33000):
                if next_hours >= 2:
                    deadline = 0 if not isinstance(selection, int) else selection - week
                    priority = 1420.0 + quality - max(0, deadline - 2) * 8.0
                    if not requested:
                        priority -= 180.0
                    candidates.append((priority, aid, "pilot", lead, None))

        if (not workshop_done and not _touch(lead, "workshop")
                and _touch(lead, "triage") and week <= 17):
            diagnostic = lead.get("diagnostic") or {}
            stage = str(diagnostic.get("stage", "")).lower()
            bad = any(x in stage for x in ("dormant", "unfit", "lost", "disqual", "停滞", "流失"))
            decision = diagnostic.get("decision_in_weeks")
            too_late = isinstance(decision, int) and week + decision > 28
            if not bad and not too_late and quality > 12.0:
                candidates.append((1030.0 + quality, aid, "workshop", lead, None))

        if workshop_done:
            target = _brief_target(lead)
            if target is not None:
                brief_value, role, evidence = target
                # Urgent committee gaps precede routine workshops; optional
                # support-building briefs follow them.
                priority = 780.0 + quality + brief_value
                if imminent:
                    priority += 240.0
                if lead.get("migration_request") == "documents" and role == "finance":
                    priority += 180.0
                candidates.append((priority, aid, "brief", lead, (role, evidence)))

        if not _touch(lead, "triage") and not workshop_done and week <= 15:
            # Early triage creates the next week's qualified workshop pool.
            candidates.append((540.0 + quality, aid, "triage", lead, None))

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    for _, aid, action, lead, extra in candidates:
        if aid in used_accounts:
            continue
        if action == "pilot" and next_hours < 2:
            continue
        if action == "brief":
            add(aid, action, role=extra[0], evidence=extra[1])
        else:
            add(aid, action)
    return selected, remaining


def _campaign_performance(segment, role, channel):
    """Smoothed accounts per 10k yuan, with form fills as a weak signal."""
    exact_n = exact_value = 0.0
    broad_n = broad_value = 0.0
    for r in _S["reports"]:
        paid = max(1.0, float(_num(r, "paid_yuan", BASE_FEE.get(channel, 9000))))
        value = (float(_num(r, "new_crm_accounts", 0)) +
                 0.16 * float(_num(r, "form_fills", 0))) * 10000.0 / paid
        if r.get("segment") == segment and r.get("channel") == channel:
            broad_n += 1.0
            broad_value += value
            if r.get("role") == role:
                exact_n += 1.0
                exact_value += value
    if exact_n:
        return exact_value / exact_n, exact_n
    if broad_n:
        return broad_value / broad_n, broad_n
    return None, 0.0


def _campaign(observation, leads, week, budget):
    if week > 14 or budget < min(BASE_FEE.values()):
        return None
    if len(_S["campaigns"]) >= 13 or _S["committed"] >= 112000:
        return None
    # Once a large qualified pool exists, use money and staff to convert it.
    active = []
    for aid, lead in leads.items():
        if aid not in _S["terminal"] and _marketed(aid, lead):
            active.append((aid, lead))
    under_served = sum(1 for aid, lead in active
                       if not lead.get("workshop_verified") and not _touch(lead, "triage"))
    unreserved = sum(1 for aid, lead in active
                     if lead.get("workshop_verified") and not _touch(lead, "reserve"))
    if week > 6 and under_served + unreserved >= 13:
        return None
    if week > 10 and under_served + unreserved >= 8:
        return None

    # Protect near-term conversion spend for the visible pipeline.
    protected = 0
    ranked = sorted(active, key=lambda item: _quality(item[0], item[1], week), reverse=True)
    for aid, lead in ranked[:14]:
        if lead.get("workshop_verified"):
            if not _touch(lead, "reserve"):
                protected += FOLLOW_FEE["reserve"]
            if lead.get("migration_request") == "store_trial" and not _touch(lead, "pilot"):
                protected += FOLLOW_FEE["pilot"]
        elif _touch(lead, "triage"):
            protected += FOLLOW_FEE["workshop"] + FOLLOW_FEE["reserve"]
        else:
            protected += FOLLOW_FEE["triage"]
    protected = min(protected, 68000)

    market = observation.get("market") or {}
    pulse = observation.get("pipeline_pulse") or {}
    coverage = observation.get("partner_coverage") or {}
    competitor = observation.get("competitor") or {}
    media = observation.get("media") or {}
    counts = {segment: 0 for segment in SEGMENTS}
    for aid, lead in active:
        if lead.get("segment") in counts:
            counts[lead.get("segment")] += 1
    previous_by_segment = {segment: 0 for segment in SEGMENTS}
    for c in _S["campaigns"]:
        previous_by_segment[c["segment"]] += 1

    best = None
    for segment in SEGMENTS:
        seg_market = market.get(segment) or {}
        segment_heat = _index(pulse, segment, 100.0)
        comp = competitor.get(segment) or {}
        copy = _index(comp, "copy_index", 100.0)
        saturation = max(0.20, 1.0 - counts[segment] / 31.0)
        # Franchise has the strongest unit economics, dining next.  Fast is
        # still selected when its observed demand is materially stronger.
        economics = {"fast": 0.86, "dining": 1.10, "franchise": 1.32}[segment]
        for role in ROLES:
            heat = _index(seg_market, role, 100.0)
            demand = max(0.35, heat / 100.0) * max(0.40, segment_heat / 100.0)
            demand *= max(0.70, 1.12 - copy / 700.0)
            for channel in ("trade", "clinic", "partner"):
                base = BASE_FEE[channel]
                if budget < base:
                    continue
                md = media.get(channel) or {}
                attention = _index(md, "attention_index", 100.0)
                channel_factor = max(0.50, attention / 100.0)
                if channel == "trade":
                    channel_factor *= 1.13
                elif channel == "clinic":
                    channel_factor *= 0.91
                else:
                    channel_factor *= max(0.55, _index(coverage, segment, 100.0) / 100.0)
                perf, n = _campaign_performance(segment, role, channel)
                # Prior roughly one to two useful new accounts per event.
                acquisition = perf if perf is not None else {"trade": 1.30, "clinic": 0.94, "partner": 1.08}[channel]
                confidence = n / (n + 2.0)
                acquisition = confidence * acquisition + (1.0 - confidence) * 1.10
                novelty = 1.0 + (0.10 if not n else 0.0)
                repeat = 1.0 / (1.0 + 0.10 * previous_by_segment[segment])
                value = (economics * demand * ROLE_FIT[segment][role] * saturation *
                         channel_factor * acquisition * novelty * repeat * 10000.0 / base)
                # Deterministic tie breaking, with a very small rotation bonus
                # preventing an early noisy receipt from freezing the mix.
                value += ((week + SEGMENTS.index(segment) + ROLES.index(role)) % 5) * 0.006
                reference = max(0, int(_num(md, "reference_yuan", 0)))
                # Buy position when demand and expected yield justify it.  A
                # failed bid costs nothing beyond base, but its cap is committed.
                bid = min(6500, reference) if value >= 0.90 and reference > 0 else 0
                if _S["committed"] + base + bid > 112000:
                    bid = 0
                if base + bid > budget:
                    bid = max(0, min(bid, budget - base))
                if base + bid > budget:
                    continue
                if base + bid > max(0, int(_num(observation, "remaining_yuan", 0)) - protected) and week > 3:
                    # Try the unboosted delivery before discarding the event.
                    if base > int(_num(observation, "remaining_yuan", 0)) - protected:
                        continue
                    bid = 0
                key = (value, -base, segment, role, channel)
                if best is None or key > best[0]:
                    best = (key, {
                        "segment": segment, "role": role, "evidence": EVIDENCE[role],
                        "channel": channel, "bid_yuan": int(bid),
                    })
    if best is None:
        return None
    campaign = best[1]
    # Stop persistently unproductive acquisition, but always allow each segment
    # and channel enough trials to move beyond a single noisy report.
    if len(_S["reports"]) >= 5 and week > 7:
        recent = sorted(_S["reports"], key=lambda r: int(_num(r, "week", 0)))[-3:]
        if recent and sum(int(_num(r, "new_crm_accounts", 0)) for r in recent) == 0:
            if counts[campaign["segment"]] >= 8:
                return None
    _S["campaigns"].append(dict(campaign))
    _S["committed"] += BASE_FEE[campaign["channel"]] + campaign["bid_yuan"]
    _S["last_campaign_week"] = week
    return campaign


def decide(observation):
    """Return one valid Action for the current opening observation."""
    global _S
    try:
        if not isinstance(observation, dict):
            return {}
        week = int(observation.get("week", observation.get("round", 1)) or 1)
        if week <= _S["last_week"]:
            _S = _fresh_state()
        leads = observation.get("leads") or {}
        if not isinstance(leads, dict):
            return {}
        _ingest(observation, leads, week)
        nurture, budget = _followups(observation, leads, week)
        campaign = _campaign(observation, leads, week, budget)
        action = {}
        if campaign is not None:
            action["campaign"] = campaign
        if nurture:
            action["nurture"] = nurture
        _S["last_week"] = week
        return action
    except Exception:
        # An empty action is explicitly valid and preferable to invalidating the
        # whole market run because of an unexpected optional report field.
        return {}
