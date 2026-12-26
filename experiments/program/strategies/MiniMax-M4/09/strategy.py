"""Adaptive, constraint-safe operating strategy for the Hexu marketing task.

The module deliberately uses only the Python standard library.  It keeps a
small amount of process memory so that submitted work orders remain guarded
even if a later CRM card is temporarily incomplete.
"""

import math

SEGMENTS = ("fast", "dining", "franchise")
ROLES = ("store", "hq", "finance")
EVIDENCES = ("case", "demo", "worksheet")
CHANNELS = ("trade", "clinic", "partner")

CHANNEL_COST = {"trade": 7800, "clinic": 11500, "partner": 9800}
FOLLOW_COST = {
    "triage": 1100,
    "workshop": 5200,
    "pilot": 13500,
    "brief": 2800,
    "reserve": 3800,
}
FOLLOW_HOURS = {"triage": 1, "workshop": 2, "pilot": 3, "brief": 1, "reserve": 1}

CONTRACT_BASE = {"fast": 22000, "dining": 34000, "franchise": 48500}
DELIVERY_BASE = {"fast": 8500, "dining": 12800, "franchise": 17300}
SEGMENT_FACTOR = {"fast": 0.92, "dining": 1.04, "franchise": 1.14}
ROLE_FACTOR = {"store": 0.92, "hq": 1.10, "finance": 1.02}
DEFAULT_EVIDENCE = {"store": "demo", "hq": "case", "finance": "worksheet"}
CHANNEL_PRIOR = {"trade": 3.0, "clinic": 3.1, "partner": 2.9}
FINAL_STATUSES = {"signed", "accepted", "terminated", "lost"}

_STATE = {}


def _as_int(value, default=0):
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _as_list(value):
    """Return a JSON list value, treating malformed scalars as empty."""
    return value if isinstance(value, list) else []


def _as_float(value, default=100.0):
    try:
        if value is None or isinstance(value, bool):
            return default
        value = float(value)
        if not math.isfinite(value):
            return default
        return value
    except (TypeError, ValueError, OverflowError):
        return default


def _clamp(value, low, high):
    return low if value < low else high if value > high else value


def _safe_text(value):
    return value if isinstance(value, str) else ""


def _safe_optional_int(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _as_int(value, 0)
    return None


def _sanitize_lead(raw):
    """Normalize one CRM card without changing schema-valid values."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    segment = raw.get("segment")
    out["segment"] = segment if isinstance(segment, str) and segment in SEGMENTS else None
    out["stores"] = max(0, _as_int(raw.get("stores"), 0))
    out["first_week"] = _as_int(raw.get("first_week"), 0)
    out["source"] = _safe_text(raw.get("source"))
    declared = raw.get("declared_role")
    out["declared_role"] = declared if isinstance(declared, str) else None
    out["engagement"] = _as_int(raw.get("engagement"), 0)

    diagnostic = raw.get("diagnostic")
    if isinstance(diagnostic, dict):
        out["diagnostic"] = {
            "stage": _safe_text(diagnostic.get("stage")),
            "integration": _safe_text(diagnostic.get("integration")),
            "decision_in_weeks": _safe_optional_int(diagnostic.get("decision_in_weeks")),
        }
    else:
        out["diagnostic"] = None

    committee = raw.get("committee")
    clean_committee = {}
    if isinstance(committee, dict):
        for role in ROLES:
            status = committee.get(role)
            if isinstance(status, str):
                clean_committee[role] = status
    out["committee"] = clean_committee

    clean_handoffs = []
    for handoff in _as_list(raw.get("internal_handoffs")):
        if not isinstance(handoff, dict):
            continue
        clean_handoffs.append({
            "week": _as_int(handoff.get("week"), 0),
            "sender": _safe_text(handoff.get("sender")),
            "receiver": _safe_text(handoff.get("receiver")),
        })
    out["internal_handoffs"] = clean_handoffs

    verified = raw.get("workshop_verified")
    out["workshop_verified"] = verified if isinstance(verified, bool) else False
    out["pilot_pending_until"] = _as_int(raw.get("pilot_pending_until"), 0)
    pilot_result = raw.get("pilot_result")
    out["pilot_result"] = pilot_result if pilot_result in ("passed", "blocked") else None
    renewal = raw.get("renewal_signal")
    out["renewal_signal"] = renewal if renewal in ("reported_offer", "unconfirmed") else None
    out["reserved_start_week"] = _safe_optional_int(raw.get("reserved_start_week"))
    out["implementation_units"] = _safe_optional_int(raw.get("implementation_units"))
    launch = raw.get("launch_preference")
    out["launch_preference"] = launch if launch in ("tight", "flexible") else None
    out["selection_week"] = _safe_optional_int(raw.get("selection_week"))
    migration = raw.get("migration_request")
    out["migration_request"] = migration if migration in ("store_trial", "documents") else None

    touches = raw.get("touches")
    clean_touches = {}
    if isinstance(touches, dict):
        for key in ("brief_store", "brief_hq", "brief_finance", "pilot", "reserve", "triage", "workshop"):
            if key in touches:
                clean_touches[key] = _as_int(touches.get(key), 0)
    out["touches"] = clean_touches
    return out


def _sanitize_observation(raw):
    """Create a schema-shaped shallow copy; valid observations are unchanged."""
    out = dict(raw)
    for key in ("week", "round", "rounds", "remaining_yuan", "available_sales_hours", "next_week_sales_hours"):
        out[key] = _as_int(raw.get(key), 0)
    for key in ("market", "pipeline_pulse", "partner_coverage", "media", "competitor"):
        out[key] = raw.get(key) if isinstance(raw.get(key), dict) else {}
    cycle = raw.get("category_cycle")
    out["category_cycle"] = cycle if isinstance(cycle, dict) else None

    raw_leads = raw.get("leads")
    out["leads"] = ({str(key): _sanitize_lead(value) for key, value in raw_leads.items()}
                    if isinstance(raw_leads, dict) else {})

    clean_reports = []
    for report in _as_list(raw.get("reports")):
        if not isinstance(report, dict):
            continue
        item = dict(report)
        for key in ("segment", "role", "evidence", "channel"):
            item[key] = _safe_text(report.get(key))
        for key in ("week", "bid_yuan", "paid_yuan", "views", "form_fills", "new_crm_accounts"):
            item[key] = _as_int(report.get(key), 0)
        item["won_boost"] = report.get("won_boost") if isinstance(report.get("won_boost"), bool) else False
        clean_reports.append(item)
    out["reports"] = clean_reports

    clean_deliveries = []
    for delivery in _as_list(raw.get("deliveries")):
        if not isinstance(delivery, dict):
            continue
        item = dict(delivery)
        item["id"] = _safe_text(delivery.get("id"))
        item["week"] = _as_int(delivery.get("week"), 0)
        status = delivery.get("status")
        item["status"] = status if isinstance(status, str) else None
        for key in ("collected_yuan", "delivery_yuan"):
            if key in delivery:
                item[key] = _as_int(delivery.get(key), 0)
        if "reported_reason" in delivery:
            item["reported_reason"] = _safe_text(delivery.get("reported_reason"))
        clean_deliveries.append(item)
    out["deliveries"] = clean_deliveries

    opening = raw.get("implementation_open")
    clean_opening = {}
    if isinstance(opening, dict):
        for key, available in opening.items():
            try:
                clean_opening[str(int(key))] = max(0, _as_int(available, 0))
            except (TypeError, ValueError, OverflowError):
                continue
    out["implementation_open"] = clean_opening
    return out


def _new_state():
    return {
        "last_week": 0,
        "last_action": None,
        "status": {},
        "signed_week": {},
        "used": {},
        "brief_pending": {},
        "brief_stats": {},
        "campaigns": [],
        "campaign_commit": {},
        "report_weeks": set(),
        "channel_yields": {c: [] for c in CHANNELS},
        "combo_yields": {},
        "auction": {c: [] for c in CHANNELS},
        "channel_quality": {c: [] for c in CHANNELS},
        "known_leads": set(),
        "campaign_leads": set(),
    }


def _touch(lead, key):
    touches = lead.get("touches") if isinstance(lead, dict) else None
    return isinstance(touches, dict) and key in touches


def _used(state, lead_id, key):
    return key in state["used"].get(lead_id, set())


def _mark_used(state, lead_id, key):
    state["used"].setdefault(lead_id, set()).add(key)


def _sync_state(observation):
    global _STATE
    week = _as_int(observation.get("week"), 1)
    if not _STATE or week == 1 or week < _STATE.get("last_week", 0):
        _STATE = _new_state()
    state = _STATE

    # Learn from role briefs delivered since the previous opening.
    leads = observation.get("leads")
    if not isinstance(leads, dict):
        leads = {}
    for lead_id, logs in list(state["brief_pending"].items()):
        lead = leads.get(lead_id)
        remaining = []
        for log in logs:
            if week <= log["week"]:
                remaining.append(log)
                continue
            if isinstance(lead, dict):
                committee = lead.get("committee")
                status = committee.get(log["role"]) if isinstance(committee, dict) else None
                stat = state["brief_stats"].setdefault((log["role"], log["evidence"]), [0, 0])
                stat[0] += 1
                if status == "support":
                    stat[1] += 1
        if remaining:
            state["brief_pending"][lead_id] = remaining
        else:
            state["brief_pending"].pop(lead_id, None)

    # Attribute newly visible accounts to a channel only when the source makes
    # the attribution reasonably explicit; organic leads are never mixed in.
    report_channels = set()
    attribution_left = {}
    report_week = -1
    for report in _as_list(observation.get("reports")):
        if not isinstance(report, dict) or report.get("channel") not in CHANNELS:
            continue
        channel_name = report.get("channel")
        report_channels.add(channel_name)
        attribution_left[channel_name] = (attribution_left.get(channel_name, 0)
                                          + max(0, _as_int(report.get("new_crm_accounts"), 0)))
        report_week = max(report_week, _as_int(report.get("week"), -1))
    for lead_id, lead in leads.items():
        if lead_id in state["known_leads"] or not isinstance(lead, dict):
            continue
        source = str(lead.get("source", "")).lower()
        attributed = None
        for channel in report_channels:
            if channel in source:
                attributed = channel
                break
        if attributed is None and any(word in source for word in ("campaign", "media", "event", "clinic", "trade")):
            attributed = next(iter(report_channels)) if len(report_channels) == 1 else None
        if attributed is None and len(report_channels) == 1:
            natural = any(word in source for word in ("inbound", "organic", "natural", "existing"))
            if not natural and _as_int(lead.get("first_week"), 0) >= report_week + 1:
                attributed = next(iter(report_channels))
        # A receipt can create at most its disclosed number of CRM accounts.
        if attributed in attribution_left and attribution_left[attributed] <= 0:
            attributed = None
        if attributed in attribution_left:
            attribution_left[attributed] -= 1
        if attributed is not None:
            state["campaign_leads"].add(str(lead_id))
        if attributed is not None:
            if attributed in CHANNELS:
                state["channel_quality"][attributed].append({
                    "gross": _gross_margin(lead),
                    "engagement": _clamp(_as_float(lead.get("engagement"), 50.0), 0.0, 100.0),
                })
    state["known_leads"].update(leads.keys())

    for delivery in _as_list(observation.get("deliveries")):
        if isinstance(delivery, dict) and delivery.get("id") is not None:
            delivery_id = str(delivery.get("id"))
            state["status"][delivery_id] = delivery.get("status")
            if delivery.get("status") == "signed":
                state["signed_week"][delivery_id] = _as_int(delivery.get("week"), 0)

    for report in _as_list(observation.get("reports")):
        if not isinstance(report, dict):
            continue
        rweek = _as_int(report.get("week"), -1)
        if rweek in state["report_weeks"]:
            continue
        state["report_weeks"].add(rweek)
        channel = report.get("channel")
        if channel in CHANNELS:
            state["channel_yields"][channel].append(max(0, _as_int(report.get("new_crm_accounts"))))
        combo = tuple(report.get(key) if isinstance(report.get(key), str) else None
                     for key in ("segment", "role", "evidence")) + (channel,)
        state["combo_yields"].setdefault(combo, []).append(max(0, _as_int(report.get("new_crm_accounts"))))
        if rweek >= 0:
            old_campaign = None
            for old in state["campaigns"]:
                if old.get("week") == rweek:
                    old_campaign = old
                    break
            if channel in CHANNELS and old_campaign is not None:
                reference = max(0, _as_int(old_campaign.get("reference_yuan"), 0))
                bid = max(0, _as_int(report.get("bid_yuan"), 0))
                extra_paid = max(0, _as_int(report.get("paid_yuan"), 0) - CHANNEL_COST.get(channel, 0))
                state["auction"][channel].append({
                    "reference": reference,
                    "bid": bid,
                    "won": bool(report.get("won_boost")),
                    "paid": extra_paid,
                })
            # Actual payment replaces the conservative commitment made at bid time.
            if "paid_yuan" in report:
                state["campaign_commit"][rweek] = max(0, _as_int(report.get("paid_yuan")))
            elif rweek not in state["campaign_commit"]:
                state["campaign_commit"][rweek] = CHANNEL_COST.get(channel, 0) + max(0, _as_int(report.get("bid_yuan")))
    return state


def _diagnostic(lead):
    value = lead.get("diagnostic") if isinstance(lead, dict) else None
    return value if isinstance(value, dict) else None


def _bad_stage(lead):
    diag = _diagnostic(lead)
    if not diag:
        return False
    stage = str(diag.get("stage", "")).lower()
    bad_words = ("lost", "closed", "inactive", "unqualified", "disqualified", "rejected", "dead")
    return any(word in stage for word in bad_words)


def _good_stage(lead):
    diag = _diagnostic(lead)
    if not diag:
        return False
    stage = str(diag.get("stage", "")).lower()
    good_words = ("evaluat", "proposal", "negotiat", "select", "decision", "buying", "qualified", "commit")
    return any(word in stage for word in good_words)


def _complex_integration(lead):
    diag = _diagnostic(lead)
    if not diag:
        return False
    text = str(diag.get("integration", "")).lower()
    return any(word in text for word in ("high", "complex", "hard", "heavy", "difficult"))


def _simple_integration(lead):
    diag = _diagnostic(lead)
    if not diag:
        return False
    text = str(diag.get("integration", "")).lower()
    return any(word in text for word in ("low", "simple", "light", "standard", "easy"))


def _positive_source(lead):
    source = str(lead.get("source", "")).lower()
    return any(word in source for word in ("refer", "partner", "renewal", "customer"))


def _source_factor(lead):
    """Natural inbound accounts also exist in the no-marketing baseline."""
    explicit = lead.get("_incremental_factor")
    if explicit is not None:
        return _clamp(_as_float(explicit, 1.0), 0.35, 1.0)
    source = str(lead.get("source", "")).lower()
    if any(word in source for word in ("inbound", "organic", "natural", "existing")):
        return 0.72
    if source in ("", "unknown", "other"):
        return 0.88
    return 1.0


def _outcome_factor():
    """Small Bayesian-style correction from disclosed commercial outcomes."""
    statuses = _STATE.get("status", {}) if isinstance(_STATE, dict) else {}
    positive = sum(1 for value in statuses.values() if value in ("signed", "accepted"))
    negative = sum(1 for value in statuses.values() if value in ("lost", "terminated"))
    return _clamp((6.0 + positive) / (6.0 + negative), 0.75, 1.20)


def _committee_counts(lead):
    committee = lead.get("committee")
    if not isinstance(committee, dict):
        return 0, 0, 0
    support = concern = unknown = 0
    for role in ROLES:
        status = committee.get(role)
        if status == "support":
            support += 1
        elif status == "concern":
            concern += 1
        elif status == "unconfirmed":
            unknown += 1
    return support, concern, unknown


def _gross_margin(lead):
    segment = lead.get("segment")
    if segment not in CONTRACT_BASE:
        segment = "fast"
    stores = max(0, _as_int(lead.get("stores"), 0))
    integration_cost = 3800
    if _complex_integration(lead):
        integration_cost = 5000
    elif _simple_integration(lead):
        integration_cost = 2800
    gross = CONTRACT_BASE[segment] + 900 * stores - DELIVERY_BASE[segment] - integration_cost
    return max(3000, gross)


def _lead_value(lead, week):
    """Conservative expected project value before the next paid commitment."""
    if _bad_stage(lead) or lead.get("pilot_result") == "blocked":
        return 0.0
    engagement = _clamp(_as_float(lead.get("engagement"), 0.0), 0.0, 100.0) / 100.0
    probability = 0.08 + 0.27 * engagement
    support, concern, _unknown = _committee_counts(lead)
    probability *= 1.0 + 0.12 * support
    probability *= 0.88 ** concern
    if _good_stage(lead):
        probability *= 1.18
    if _complex_integration(lead):
        probability *= 0.78
    elif _simple_integration(lead):
        probability *= 1.06
    if lead.get("workshop_verified"):
        probability = max(probability, 0.32 + 0.25 * engagement)
    if lead.get("pilot_result") == "passed":
        probability = max(probability, 0.62 + 0.15 * engagement)
    if lead.get("renewal_signal") == "reported_offer":
        probability *= 1.08
    if _positive_source(lead):
        probability *= 1.06
    selection = lead.get("selection_week")
    if selection is not None:
        selection = _as_int(selection, 999)
        # No reservation can be bought after the final decision opening.  A
        # disclosed selection after week 18 therefore has little actionable value,
        # although a later CRM update could still move it earlier.
        if selection > 18:
            probability *= 0.30
        elif selection <= week + 4:
            probability *= 1.10
    if lead.get("migration_request") == "store_trial" and lead.get("pilot_result") != "passed":
        probability *= 0.86
    probability = _clamp(probability * _source_factor(lead) * _outcome_factor(), 0.0, 0.88)
    return _gross_margin(lead) * probability


def _pilot_increment(lead, week):
    """Expected net value of buying a requested store pilot."""
    current = _lead_value(lead, week)
    passed = dict(lead)
    passed["pilot_result"] = "passed"
    pass_rate = 0.60 if _complex_integration(lead) else 0.88 if _simple_integration(lead) else 0.78
    # A requested trial is unlikely to progress without it.  A passed pilot
    # still normally needs a paid implementation reservation.
    return (pass_rate * max(0.0, _lead_value(passed, week) - FOLLOW_COST["reserve"])
            - 0.15 * current - FOLLOW_COST["pilot"])


def _workshop_net(lead, week):
    """Expected project value left after workshop and normal reservation."""
    verified = dict(lead)
    verified["workshop_verified"] = True
    post = _lead_value(verified, week)
    # The request is unknown before the workshop.  Reserve a small allowance for
    # the chance that it turns out to be a store trial.
    return post - FOLLOW_COST["workshop"] - FOLLOW_COST["reserve"] - 0.15 * FOLLOW_COST["pilot"]


def _brief_increment(state, lead, role, status, evidence, handoff, declared):
    """Conservative expected value created by one role-specific evidence brief."""
    stat = state["brief_stats"].get((role, evidence), [0, 0])
    support_rate = (stat[1] + 2.0) / (stat[0] + 4.0)
    if status == "concern":
        effect = 0.30
    elif handoff:
        effect = 0.25
    elif status == "unconfirmed":
        effect = 0.17 if declared else 0.13
    else:
        effect = 0.10
    if declared:
        effect += 0.02
    return _lead_value(lead, _as_int(_STATE.get("last_week"), 0) + 1) * effect * support_rate / 0.5


def _best_evidence(state, role, lead=None):
    default = DEFAULT_EVIDENCE[role]
    if lead is not None and role in ("hq", "finance"):
        if lead.get("migration_request") == "documents" or _complex_integration(lead):
            default = "worksheet"
    # Switch only on reasonably strong evidence; this avoids expensive exploration.
    default_stat = state["brief_stats"].get((role, default), [0, 0])
    default_rate = (default_stat[1] + 1.0) / (default_stat[0] + 2.0)
    best = default
    best_rate = default_rate
    for evidence in EVIDENCES:
        if evidence == default:
            continue
        stat = state["brief_stats"].get((role, evidence), [0, 0])
        if stat[0] < 2:
            continue
        rate = (stat[1] + 0.5) / (stat[0] + 1.0)
        if rate > best_rate + 0.20:
            best, best_rate = evidence, rate
    return best


def _active(state, lead_id, lead):
    status = state["status"].get(str(lead_id))
    if status in FINAL_STATUSES and status != "signed":
        return False
    if not isinstance(lead, dict):
        return False
    if lead.get("segment") not in SEGMENTS:
        return False
    if _bad_stage(lead) or lead.get("pilot_result") == "blocked":
        return False
    return True


def _workshop_pending(state, lead_id, lead):
    return (_touch(lead, "workshop") or _used(state, lead_id, "workshop")) and not bool(lead.get("workshop_verified"))


def _pilot_pending(state, lead_id, lead):
    due = _as_int(lead.get("pilot_pending_until"), 0)
    return ((_touch(lead, "pilot") or _used(state, lead_id, "pilot") or due >= _as_int(_STATE.get("last_week"), 0) + 1)
            and lead.get("pilot_result") is None)


def _reserve_done(state, lead_id, lead):
    return lead.get("reserved_start_week") is not None or _touch(lead, "reserve") or _used(state, lead_id, "reserve")


def _reserve_slot(observation, lead, week):
    """Return feasible starts when a reservation can still be converted.

    A reservation is useful only when bought in the selection week or one of
    the following two weeks.  The selected start itself may be any open week
    in the workbench's normal one-to-four-week booking horizon.
    """
    selection = lead.get("selection_week")
    units = lead.get("implementation_units")
    if selection is None or units is None:
        return []
    selection = _as_int(selection, -1)
    units = _as_int(units, 0)
    if units <= 0 or week < selection or week > selection + 2:
        return []
    opening = observation.get("implementation_open")
    if not isinstance(opening, dict):
        return []
    choices = []
    for key, available in opening.items():
        try:
            start = int(key)
        except (TypeError, ValueError):
            continue
        if week + 1 <= start <= min(week + 4, 28) and _as_int(available, 0) >= units:
            choices.append(start)
    choices = sorted(set(choices))
    if lead.get("launch_preference") == "flexible":
        target = max(week + 1, selection + 2)
        choices.sort(key=lambda x: (abs(x - target), x))
    if lead.get("pilot_result") is None and (_touch(lead, "pilot") or lead.get("pilot_pending_until")):
        due = _as_int(lead.get("pilot_pending_until"), 0)
        touch_week = _as_int((lead.get("touches") or {}).get("pilot"), 0) if isinstance(lead.get("touches"), dict) else 0
        due = max(due, touch_week + 2)
        choices = [x for x in choices if x > due]
    return choices


def _candidate(state, lead_id, action, cost, hours, priority, next_hours=0, **extra):
    item = {
        "id": str(lead_id),
        "action": action,
        "cost": cost,
        "hours": hours,
        "next_hours": next_hours,
        "priority": priority,
    }
    item.update(extra)
    return item


def _build_candidates(state, observation, leads):
    week = _as_int(observation.get("week"), 1)
    candidates = []
    for raw_id, lead in leads.items():
        lead_id = str(raw_id)
        if not _active(state, lead_id, lead):
            continue
        source_text = str(lead.get("source", "")).lower()
        if lead_id in state["campaign_leads"]:
            incremental_factor = 1.0
        elif any(word in source_text for word in ("inbound", "organic", "natural", "existing")):
            incremental_factor = 0.72
        elif source_text in ("", "unknown", "other"):
            incremental_factor = 0.88
        else:
            incremental_factor = 0.94
        valued = dict(lead)
        valued["_incremental_factor"] = incremental_factor
        value = _lead_value(valued, week)
        engagement = _as_float(lead.get("engagement"), 0.0)
        support, concern, _unknown = _committee_counts(lead)
        selection = lead.get("selection_week")
        selection = _as_int(selection, 999) if selection is not None else None
        verified = bool(lead.get("workshop_verified"))
        pending_pilot = _pilot_pending(state, lead_id, lead)

        if _workshop_pending(state, lead_id, lead):
            # A workshop is still being completed; do not risk a conflicting order.
            continue

        # A signed project may still need its implementation slot.  No other
        # pre-sales work is useful after signature.
        if state["status"].get(str(lead_id)) == "signed":
            if verified and not _reserve_done(state, lead_id, lead):
                signed_lead = dict(lead)
                signed_lead["launch_preference"] = "tight"
                signed_week = _as_int(state["signed_week"].get(lead_id), 0)
                if signed_week > 0:
                    signed_lead["selection_week"] = signed_week
                signed_slots = _reserve_slot(observation, signed_lead, week)
                if signed_slots:
                    units = max(1, _as_int(lead.get("implementation_units"), 1))
                    candidates.append(_candidate(
                        state, lead_id, "reserve", FOLLOW_COST["reserve"], 1,
                        120000 + value / (units ** 0.55),
                        start_week=int(signed_slots[0]),
                        slots=tuple(int(x) for x in signed_slots),
                        units=_as_int(lead.get("implementation_units"), 0)))
            continue

        # Implementation reservations are time-critical and scarce.
        if verified and not _reserve_done(state, lead_id, lead):
            slot = _reserve_slot(observation, lead, week)
            trial_unstarted = lead.get("migration_request") == "store_trial" and not pending_pilot and lead.get("pilot_result") != "passed"
            if slot and value >= 7000 and not trial_unstarted:
                delta = selection - week if selection is not None else 4
                urgency = max(0, 5 - delta) * 3000
                units = max(1, _as_int(lead.get("implementation_units"), 1))
                tight_bonus = 2500 if lead.get("launch_preference") == "tight" else 0
                candidates.append(_candidate(state, lead_id, "reserve", FOLLOW_COST["reserve"], 1,
                                             40000 + value / (units ** 0.55) + urgency + tight_bonus,
                                             start_week=int(slot[0]),
                                             slots=tuple(int(x) for x in slot),
                                             units=_as_int(lead.get("implementation_units"), 0)))

        # While a pilot is pending, the rules explicitly allow only a reservation.
        if pending_pilot:
            continue

        # Requested store pilots are the only expensive technical validation we buy.
        pilot_done = _touch(lead, "pilot") or _used(state, lead_id, "pilot") or lead.get("pilot_result") is not None
        if (verified and not pilot_done and not _reserve_done(state, lead_id, lead)
                and lead.get("migration_request") == "store_trial" and week <= 16
                and value >= 5000
                and (selection is None or week + 2 <= selection <= 18)
                and (week < 16 or selection is not None)):
            increment = _pilot_increment(valued, week)
            if increment >= 1500:
                urgency = 0
                if selection is not None:
                    urgency = max(0, 6 - (selection - week)) * 900
                candidates.append(_candidate(state, lead_id, "pilot", FOLLOW_COST["pilot"], 3,
                                             30000 + 3.0 * increment + urgency, next_hours=2,
                                             future_cost=FOLLOW_COST["reserve"]))

        # Workshops can be bought directly for clearly engaged accounts; uncertain
        # accounts first receive the much cheaper diagnostic interview.
        workshop_done = verified or _touch(lead, "workshop") or _used(state, lead_id, "workshop")
        diag = _diagnostic(lead)
        workshop_net = _workshop_net(valued, week)
        if not workshop_done and week <= 17 and value >= 3500 and workshop_net >= 1500:
            direct = diag is not None
            if diag is None:
                direct = (engagement >= 72 or support >= 2
                          or (engagement >= 62 and not _positive_source(lead)
                              and _as_int(lead.get("first_week"), week) <= week - 2))
            estimated_selection = selection
            if estimated_selection is None and diag is not None and diag.get("decision_in_weeks") is not None:
                estimated_selection = week + max(0, _as_int(diag.get("decision_in_weeks"), 99))
            if direct and (estimated_selection is None or week < estimated_selection <= 18):
                if week == 17 and estimated_selection != 18:
                    continue
                near = 0
                if estimated_selection is not None:
                    near = max(0, 7 - (estimated_selection - week)) * 1200
                candidates.append(_candidate(state, lead_id, "workshop", FOLLOW_COST["workshop"], 2,
                                             20000 + 3.0 * workshop_net + near + 0.25 * engagement,
                                             future_cost=FOLLOW_COST["reserve"] + 2000))

        # Role-specific evidence fills committee gaps and resolves concerns.
        committee = lead.get("committee") if isinstance(lead.get("committee"), dict) else {}
        handoff_receivers = set()
        for handoff in _as_list(lead.get("internal_handoffs")):
            if isinstance(handoff, dict) and handoff.get("receiver") in ROLES:
                handoff_receivers.add(handoff.get("receiver"))
        if value >= 4500 and week <= 17 and (selection is None or week < selection <= 18):
            prior_briefs = 0
            touches = lead.get("touches") if isinstance(lead.get("touches"), dict) else {}
            for role in ROLES:
                if _touch(lead, "brief_" + role) or _used(state, lead_id, "brief_" + role):
                    prior_briefs += 1
            if prior_briefs >= 2 and value < 20000:
                prior_briefs = 99
            for role in ROLES:
                key = "brief_" + role
                if prior_briefs >= 2 and value < 20000:
                    break
                if _touch(lead, key) or _used(state, lead_id, key):
                    continue
                status = committee.get(role)
                if status == "support":
                    continue
                handoff = role in handoff_receivers
                declared = role == lead.get("declared_role")
                evidence = _best_evidence(state, role, lead)
                increment = _brief_increment(state, valued, role, status, evidence, handoff, declared)
                if increment < 1.15 * FOLLOW_COST["brief"]:
                    continue
                urgency = 0
                urgent = False
                if selection is not None:
                    delta = selection - week
                    urgency = max(0, 4 - delta) * 1500
                    urgent = delta <= 2
                if verified:
                    increment *= 1.10
                candidates.append(_candidate(state, lead_id, "brief", FOLLOW_COST["brief"], 1,
                                             8000 + 4.0 * increment + urgency,
                                             role=role, evidence=evidence, before=status,
                                             brief_urgent=urgent))

        # Diagnostic interviews are useful only while enough decision weeks remain.
        triage_done = _touch(lead, "triage") or _used(state, lead_id, "triage")
        if (diag is None and not triage_done and week <= 16 and value >= 2500
                and workshop_net >= 2500
                and (selection is None or week + 1 < selection <= 18)):
            candidates.append(_candidate(state, lead_id, "triage", FOLLOW_COST["triage"], 1,
                                         5000 + 0.55 * value + 0.15 * engagement))
    return candidates


def _select_nurture(state, observation, candidates):
    hours = max(0, _as_int(observation.get("available_sales_hours"), 0))
    next_hours = max(0, _as_int(observation.get("next_week_sales_hours"), 0))
    budget = max(0, _as_int(observation.get("remaining_yuan"), 0))
    week = _as_int(observation.get("week"), 1)
    weekly_cap = 32000 if week <= 12 else 45000
    selected = []
    used_ids = set()
    total_cost = 0
    future_reserved = 0
    brief_count = 0
    # Reservations made in one action share the same implementation pool, so
    # consume capacity as orders are accepted rather than validating each one
    # against the opening snapshot independently.
    opening = observation.get("implementation_open")
    capacity = {}
    if isinstance(opening, dict):
        for key, available in opening.items():
            try:
                capacity[int(key)] = max(0, _as_int(available, 0))
            except (TypeError, ValueError):
                continue
    # Stable ordering prevents arbitrary dependence on dictionary insertion order.
    ordered = sorted(candidates, key=lambda c: (-c["priority"], c["cost"], c["id"], c["action"]))
    for item in ordered:
        if item["id"] in used_ids:
            continue
        if item["hours"] > hours or item["next_hours"] > next_hours:
            continue
        if item["action"] == "brief":
            limit = 3 if item.get("brief_urgent") else 2
            if brief_count >= limit:
                continue
        future_cost = max(0, _as_int(item.get("future_cost"), 0))
        if item["cost"] > budget - total_cost or total_cost + item["cost"] > weekly_cap:
            continue
        if total_cost + future_reserved + item["cost"] + future_cost > budget:
            continue
        if item["action"] == "reserve":
            units = item.get("units", 0)
            slot = None
            for candidate_week in item.get("slots", (item["start_week"],)):
                if capacity.get(int(candidate_week), 0) >= units:
                    slot = int(candidate_week)
                    break
            if slot is None:
                continue
            item["start_week"] = slot
            capacity[slot] -= units
        selected.append(item)
        if item["action"] == "brief":
            brief_count += 1
        used_ids.add(item["id"])
        hours -= item["hours"]
        next_hours -= item["next_hours"]
        total_cost += item["cost"]
        future_reserved += future_cost
    return selected, total_cost, future_reserved


def _pipeline_floor(state, observation, leads):
    """Cash kept for already-visible, promising accounts before buying media."""
    week = _as_int(observation.get("week"), 1)
    need = 0
    for raw_id, lead in leads.items():
        lead_id = str(raw_id)
        if not _active(state, lead_id, lead):
            continue
        engagement = _as_float(lead.get("engagement"), 0.0)
        support, _concern, _unknown = _committee_counts(lead)
        verified = bool(lead.get("workshop_verified"))
        if not (verified or engagement >= 50 or support >= 1):
            continue
        selection = lead.get("selection_week")
        if selection is not None and _as_int(selection, 999) > 18:
            continue
        if not verified and week <= 17:
            need += FOLLOW_COST["workshop"]
        if _diagnostic(lead) is None and not verified and week <= 16:
            need += FOLLOW_COST["triage"]
        if verified and lead.get("migration_request") == "store_trial" and lead.get("pilot_result") is None:
            need += FOLLOW_COST["pilot"]
        if verified and not _reserve_done(state, lead_id, lead):
            need += FOLLOW_COST["reserve"]
        committee = lead.get("committee") if isinstance(lead.get("committee"), dict) else {}
        gaps = 0
        for role in ROLES:
            key = "brief_" + role
            if committee.get(role) != "support" and not _touch(lead, key) and not _used(state, lead_id, key):
                gaps += 1
        need += min(2, gaps) * FOLLOW_COST["brief"]
    return min(110000, int(0.70 * need))


def _index(container, *keys, default=100.0):
    value = container
    for key in keys:
        if not isinstance(value, dict):
            return default
        value = value.get(key)
    return _as_float(value, default)


def _campaign(state, observation, leads, remaining_after_nurture):
    week = _as_int(observation.get("week"), 1)
    # A week-16 campaign is visible in week 17 and can still receive a workshop
    # followed by a reservation in week 18. Later media arrives too late.
    if week > 16 or len(state["campaigns"]) >= 10:
        return None
    if len(leads) >= 63:
        return None

    spent = sum(max(0, _as_int(v)) for v in state["campaign_commit"].values())
    all_yields = [v for values in state["channel_yields"].values() for v in values]
    strong_history = bool(all_yields) and sum(all_yields) / float(len(all_yields)) >= 4.0
    spend_cap = 125000 if strong_history else 108000
    if week <= 3:
        spend_cap = min(spend_cap, 40000)
    elif week <= 6:
        spend_cap = min(spend_cap, 65000)
    elif week <= 10:
        spend_cap = min(spend_cap, 85000)
    else:
        spend_cap = min(spend_cap, 110000)

    market = observation.get("market")
    media = observation.get("media")
    pulse = observation.get("pipeline_pulse")
    coverage = observation.get("partner_coverage")
    competitor = observation.get("competitor")
    cycle = observation.get("category_cycle")
    cycle_index = _as_float(cycle.get("index"), 100.0) if isinstance(cycle, dict) else 100.0
    floor = _pipeline_floor(state, observation, leads)

    segment_counts = {segment: 0 for segment in SEGMENTS}
    for lead in leads.values():
        if isinstance(lead, dict) and lead.get("segment") in segment_counts:
            segment_counts[lead["segment"]] += 1

    history_count = {}
    for old in state["campaigns"]:
        combo = (old.get("segment"), old.get("role"), old.get("evidence"), old.get("channel"))
        history_count[combo] = history_count.get(combo, 0) + 1

    best = None
    for segment in SEGMENTS:
        pool = max(0, 27 - segment_counts[segment])
        if pool <= 2:
            continue
        for role in ROLES:
            evidence = _best_evidence(state, role)
            heat = _clamp(_index(market, segment, role), 40.0, 220.0) / 100.0
            for channel in CHANNELS:
                base = CHANNEL_COST[channel]
                reference = max(0, _as_int(_index(media, channel, "reference_yuan", default=0.0)))
                # A modest buffer above the public reference usually wins while the
                # actual clearing price, not the cap, is charged.
                buffer_ratio = 1.20
                auction_history = state["auction"].get(channel, [])
                losses = [x for x in auction_history if x["bid"] > 0 and not x["won"] and x["reference"] > 0]
                wins = [x for x in auction_history if x["bid"] > 0 and x["won"] and x["reference"] > 0]
                if losses:
                    buffer_ratio = max(buffer_ratio, min(1.85, max(x["bid"] / x["reference"] for x in losses) + 0.12))
                if len(wins) >= 2:
                    clearing = sum(min(x["bid"], x["paid"]) / x["reference"] for x in wins) / float(len(wins))
                    buffer_ratio = max(buffer_ratio, min(1.40, clearing + 0.08))
                bid = int(math.ceil(reference * buffer_ratio)) if reference > 0 else 0
                bid = min(bid, 6000)
                if bid < reference:
                    bid = 0
                commitment = base + bid
                if spent + commitment > spend_cap or commitment > remaining_after_nurture - floor:
                    continue

                values = state["channel_yields"].get(channel, [])
                estimate = (2.0 * CHANNEL_PRIOR[channel] + sum(values)) / (2.0 + len(values))
                combo = (segment, role, evidence, channel)
                exact = state["combo_yields"].get(combo, [])
                if exact:
                    estimate = 0.55 * estimate + 0.45 * (sum(exact) / float(len(exact)))

                attention = _clamp(_index(media, channel, "attention_index"), 40.0, 220.0) / 100.0
                pulse_index = _clamp(_index(pulse, segment), 50.0, 200.0) / 100.0
                competition = 1.0
                if isinstance(competitor, dict) and isinstance(competitor.get(segment), dict):
                    bundle = _clamp(_as_float(competitor[segment].get("bundle_index"), 100.0), 60.0, 180.0) / 100.0
                    copy = _clamp(_as_float(competitor[segment].get("copy_index"), 100.0), 60.0, 180.0) / 100.0
                    competition = (bundle * copy) ** 0.20
                partner_factor = 1.0
                if channel == "partner":
                    partner_factor = _clamp(_index(coverage, segment), 50.0, 180.0) / 100.0
                pool_factor = max(0.25, math.sqrt(pool / 27.0))
                repetition = 0.88 ** history_count.get(combo, 0)
                auction_trials = [x for x in auction_history if x["bid"] > 0 and x["reference"] > 0]
                auction_wins = sum(1 for x in auction_trials if x["won"])
                win_probability = (1.5 + auction_wins) / (2.0 + len(auction_trials))
                boost_factor = 1.0 + 0.22 * win_probability if bid > 0 else 1.0
                factor = (heat ** 1.30) * (attention ** 1.00) * (pulse_index ** 0.25)
                factor *= (cycle_index / 100.0) ** 0.30 * partner_factor ** 0.70
                factor *= pool_factor * repetition * boost_factor / competition
                expected_accounts = _clamp(estimate * factor, 0.05, 9.0)

                average_gross = CONTRACT_BASE[segment] + 900 * 9 - DELIVERY_BASE[segment] - 3800
                quality = state["channel_quality"].get(channel, [])
                if len(quality) >= 3:
                    average_gross = sum(x["gross"] for x in quality) / float(len(quality))
                    avg_engagement = sum(x["engagement"] for x in quality) / float(len(quality))
                    conversion = _clamp(0.10 + 0.20 * avg_engagement / 100.0, 0.10, 0.34)
                else:
                    conversion = 0.20
                late_factor = 1.0 if week <= 15 else 0.75 if week == 16 else 0.55
                account_value = (average_gross * conversion * ROLE_FACTOR[role]
                                 * SEGMENT_FACTOR[segment] * late_factor - 4500)
                expected_auction = (win_probability * 0.90 * min(bid, reference)) if bid else 0
                expected_net = expected_accounts * account_value - base - expected_auction
                cost_per_account = (base + expected_auction) / max(0.05, expected_accounts)
                early_need = week <= 3 and len(state["campaigns"]) < 2 and len(leads) < 12
                acceptable = expected_net > 0 or (early_need and week <= 3 and cost_per_account <= 10000)
                if not acceptable:
                    continue
                rank = expected_net + 900 * expected_accounts - 0.15 * commitment
                if best is None or rank > best["rank"]:
                    best = {
                        "rank": rank,
                        "campaign": {
                            "segment": segment,
                            "role": role,
                            "evidence": evidence,
                            "channel": channel,
                            "bid_yuan": int(bid),
                        },
                        "commitment": commitment,
                        "reference_yuan": reference,
                    }
    return best


def _record_actions(state, week, nurture, campaign):
    for item in nurture:
        action = item["action"]
        if action == "brief":
            key = "brief_" + item["role"]
            _mark_used(state, item["id"], key)
            state["brief_pending"].setdefault(item["id"], []).append({
                "week": week,
                "role": item["role"],
                "evidence": item["evidence"],
            })
        else:
            _mark_used(state, item["id"], action)
    if campaign is not None:
        record = dict(campaign["campaign"])
        record["week"] = week
        record["commitment"] = campaign["commitment"]
        record["reference_yuan"] = max(0, _as_int(campaign.get("reference_yuan"), 0))
        state["campaigns"].append(record)
        state["campaign_commit"][week] = campaign["commitment"]


def _decide(observation):
    """Return one legal action object for the current opening."""
    if not isinstance(observation, dict):
        return {}
    observation = _sanitize_observation(observation)
    week = _as_int(observation.get("week"), 1)
    state = _sync_state(observation)
    if state.get("last_week") == week and state.get("last_action") is not None:
        # The workbench accepts one final action per opening.  Returning the same
        # object on an accidental repeated call is safer than submitting twice.
        return state["last_action"]

    leads = observation.get("leads")
    if not isinstance(leads, dict):
        leads = {}
    candidates = _build_candidates(state, observation, leads)
    selected, nurture_cost, future_reserved = _select_nurture(state, observation, candidates)

    action = {}
    if selected:
        action["nurture"] = []
        for item in selected:
            if item["action"] == "brief":
                action["nurture"].append({
                    "id": item["id"],
                    "action": "brief",
                    "role": item["role"],
                    "evidence": item["evidence"],
                })
            elif item["action"] == "reserve":
                action["nurture"].append({
                    "id": item["id"],
                    "action": "reserve",
                    "start_week": int(item["start_week"]),
                })
            else:
                action["nurture"].append({"id": item["id"], "action": item["action"]})

    remaining = max(0, _as_int(observation.get("remaining_yuan"), 0))
    campaign = _campaign(state, observation, leads,
                         remaining - nurture_cost - future_reserved)
    if campaign is not None:
        action["campaign"] = campaign["campaign"]

    _record_actions(state, week, selected, campaign)
    state["last_week"] = week
    state["last_action"] = action
    return action


def decide(observation):
    """Fail-safe public entry point used by the workbench."""
    try:
        return _decide(observation)
    except Exception:
        # A malformed observation must never abort an entire operating record.
        return {}
