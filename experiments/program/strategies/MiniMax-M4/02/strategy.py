# Adaptive appliance-cleaning operating strategy.
# Standard library only.  decide() performs no I/O and keeps only small in-memory
# summaries, so it is safe under the delivery sandbox.

REGIONS = ("north", "east", "south", "west")
CHANNELS = ("platform", "voucher", "community", "crm")
SERVICES = ("ac", "hood", "home")
BASE = {"ac": 18900, "hood": 24900, "home": 54900}
UNITS = {"ac": 3, "hood": 4, "home": 7}
MATERIAL = {"ac": 1800, "hood": 2400, "home": 4500}
FEE = {"platform": 0.10, "voucher": 0.08, "community": 0.04, "crm": 0.0}
SHARED_RATE = (1600, 1780, 1960)
FLEX_RATE = (1800, 2500, 3500)
CORE_PIECE = (550, 730, 910)
CORE_GUARANTEE = (16500, 18700, 20900)
PARTNER_GUARANTEE = (14000, 18000, 22000)
AUDIT_COST = 18000

_STATE = {"last_round": None, "last_action": {}, "history": {},
          "staff_request": {}, "staff_fail": {}, "property_factor": {}}


def _i(x, default=0):
    try:
        return int(x)
    except (TypeError, ValueError, OverflowError):
        return default


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError, OverflowError):
        return default


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _reputation(region):
    value = _f(region.get("reputation"), 0.5)
    if value > 1.0:
        value /= 100.0
    return _clamp(value, 0.0, 1.0)


def _recent(region, key):
    rec = region.get("recent", {})
    return _i(rec.get(key, 0)) if isinstance(rec, dict) else 0


def _offer(region, channel, key, default=0):
    offers = region.get("ad_offers", {})
    if not isinstance(offers, dict):
        return default
    item = offers.get(channel, {})
    return _i(item.get(key), default) if isinstance(item, dict) else default


def _staff(region):
    staff = region.get("staff", [])
    if not isinstance(staff, list):
        return 0, 0
    return (_i(staff[0]) if len(staff) > 0 else 0,
            _i(staff[1]) if len(staff) > 1 else 0)


def _run_jobs(bits, units, travel=1):
    """Maximum jobs in free runs, allowing one travel half-hour between jobs."""
    if not isinstance(bits, str):
        return 0
    total = 0
    run = 0
    for ch in bits + "0":
        if ch == "1":
            run += 1
            continue
        if run:
            total += (run + travel) // (units + travel)
        run = 0
    return total


def _shared_capacity(region, service, worker=None, saturdays_only=False,
                     start_day=None, end_day=None):
    """Count schedulable jobs in the displayed shared roster."""
    total = 0
    roster = region.get("shared_roster", {})
    if not isinstance(roster, dict):
        return 0
    need_hood = service != "ac"
    for day_key, workers in roster.items():
        try:
            day = int(day_key)
        except (TypeError, ValueError):
            continue
        if start_day is not None and day < start_day:
            continue
        if end_day is not None and day > end_day:
            continue
        if saturdays_only and (day - 1) % 7 != 5:
            continue
        if not isinstance(workers, list):
            continue
        for idx, person in enumerate(workers):
            if worker is not None and idx != worker:
                continue
            if not isinstance(person, dict):
                continue
            if need_hood and not bool(person.get("can_hood")):
                continue
            total += _run_jobs(person.get("free_slots", ""), UNITS[service], 1)
    return total


def _contract_capacity(region, service):
    """Conservative contracted capacity not represented in the shared roster."""
    core, partner = _staff(region)
    per_day = _run_jobs("11111111", UNITS[service], 1)
    # Ten weekdays in the displayed horizon.  Weekend remainder is published.
    jobs = core * 10 * per_day
    jobs += _i(region.get("free_weekend_units")) // UNITS[service]
    return jobs


def _ordinary_shared_capacity(region, service, start_day, end_day):
    """Shared jobs for ordinary channels, excluding contract reservations."""
    total = 0
    roster = region.get("shared_roster", {})
    reserved = region.get("reserved_saturdays", {})
    if not isinstance(roster, dict):
        return 0
    if not isinstance(reserved, dict):
        reserved = {}
    for day_key, workers in roster.items():
        try:
            day = int(day_key)
        except (TypeError, ValueError):
            continue
        if day < start_day or day > end_day or not isinstance(workers, list):
            continue
        for idx, person in enumerate(workers):
            if not isinstance(person, dict):
                continue
            if idx == 0 and (str(day) in reserved or day in reserved):
                continue
            if service != "ac" and not bool(person.get("can_hood")):
                continue
            total += _run_jobs(person.get("free_slots", ""), UNITS[service], 1)
    return total


def _near_capacity(region, service, day, days, include_reserved=False):
    """Jobs plausibly serviceable during this decision's operating window."""
    end_day = day + max(1, days) - 1
    if include_reserved:
        shared = _shared_capacity(region, service, start_day=day, end_day=end_day)
    else:
        shared = _ordinary_shared_capacity(region, service, day, end_day)
    core, _partner = _staff(region)
    per_day = _run_jobs("11111111", UNITS[service], 1)
    weekdays = sum(1 for d in range(day, end_day + 1) if (d - 1) % 7 < 5)
    weekend_days = max(1, days) - weekdays
    fixed = int(core * weekdays * per_day * 0.60)
    weekend_jobs = int(_i(region.get("free_weekend_units")) * weekend_days / 4.0 /
                       UNITS[service])
    return shared + fixed + weekend_jobs


def _period_revenue(rec, action):
    """Estimate gross revenue from completed service mix and the prior quotes."""
    if not isinstance(rec, dict):
        return 0, 0, {}
    counts = {s: _i(rec.get("service_" + s)) for s in SERVICES}
    actual = sum(_i(rec.get("receipts_fen_" + c)) for c in CHANNELS)
    if sum(counts.values()) <= 0:
        return 0, actual, {c: 0 for c in CHANNELS}
    q = _i(action.get("quote"), 10000) if isinstance(action, dict) else 10000
    vq = _i(action.get("voucher_quote"), q) if isinstance(action, dict) else q
    completed = {c: _i(rec.get("completed_" + c)) for c in CHANNELS}
    total_completed = sum(completed.values())
    voucher_share = (completed["voucher"] / float(total_completed)
                    if total_completed else 0.15)
    voucher_share = _clamp(voucher_share, 0.0, 1.0)
    gross = 0
    for s in SERVICES:
        blended = voucher_share * vq + (1.0 - voucher_share) * q
        gross += int(counts[s] * BASE[s] * blended / 10000.0)
    by_channel = {}
    for c in CHANNELS:
        by_channel[c] = (int(gross * completed[c] / float(total_completed))
                         if total_completed else 0)
    return gross, actual, by_channel


def _summarize(region, rec, action, days):
    gross, actual, by_channel = _period_revenue(rec, action)
    return {
        "day": 0, "days": days, "action": dict(action) if isinstance(action, dict) else {},
        "rec": dict(rec) if isinstance(rec, dict) else {},
        "est_rev": gross, "receipts": actual, "channel_est": by_channel,
        "shared_dispatch": _i(region.get("shared_dispatch_fen_per_halfhour")),
    }


def _reset_state():
    _STATE["last_round"] = None
    _STATE["last_action"] = {}
    _STATE["history"] = {r: [] for r in REGIONS}
    _STATE["staff_request"] = {}
    _STATE["staff_fail"] = {}
    _STATE["property_factor"] = {}


def _update(observation):
    round_no = _i(observation.get("round"), 1)
    last = _STATE.get("last_round")
    if (last is None or round_no < last or
            (round_no == 1 and last not in (None, 1))):
        _reset_state()
        last = None
    if round_no == last:
        return
    regions = observation.get("regions", {})
    for name in REGIONS:
        region = regions.get(name, {}) if isinstance(regions, dict) else {}
        rec = region.get("recent", {}) if isinstance(region, dict) else {}
        prior = _STATE["last_action"].get(name)
        if prior is not None or (isinstance(rec, dict) and rec):
            days = 3 if (round_no - 1) % 2 == 1 else 4
            item = _summarize(region if isinstance(region, dict) else {}, rec, prior, days)
            item["day"] = _i(observation.get("day"), 1) - days
            _STATE["history"][name].append(item)
            if len(_STATE["history"][name]) > 64:
                del _STATE["history"][name][:-64]
            # A guarantee in the receipt is the reliable proof that the previous
            # monthly application produced at least one signed worker.
            old_request = _STATE["staff_request"].get(name)
            if isinstance(old_request, list) and old_request[0] + old_request[1] > 0:
                signed = (_i(rec.get("core_guarantee_fen")) +
                          _i(rec.get("partner_guarantee_fen"))) > 0
                if signed:
                    _STATE["staff_fail"][name] = 0
                else:
                    _STATE["staff_fail"][name] = _i(_STATE["staff_fail"].get(name)) + 1
            # Learn from property auctions: a submitted bid followed by no win
            # means the offer was too low; a win means it was sufficient.
            if isinstance(prior, dict) and _i(prior.get("property_bid_fen")) > 0:
                factor = _f(_STATE["property_factor"].get(name), 1.0)
                if _i(rec.get("property_won")) > 0:
                    factor = max(0.75, factor * 0.92)
                else:
                    factor = min(2.60, factor * 1.30)
                _STATE["property_factor"][name] = factor
    _STATE["last_round"] = round_no


def _aggregate(history, channel=None, service=None, since_day=None):
    out = {"spend": 0, "completed": 0, "kept": 0, "refund": 0,
           "receipts": 0, "cost": 0, "no_slot": 0, "booked": 0,
           "contacts": 0, "qualified": 0, "impressions": 0, "area_views": 0,
           "issued": 0, "expired": 0, "travel": 0, "no_show": 0,
           "est_rev": 0, "entry": 0, "days": 0, "periods": 0,
           "ac": 0, "hood": 0, "home": 0}
    channels = (channel,) if channel else CHANNELS
    for h in history:
        if since_day is not None and h.get("day", 0) < since_day:
            continue
        action = h.get("action", {})
        if service is not None:
            products = action.get("products", {})
            promoted = action.get("service")
            if channel and isinstance(products, dict):
                promoted = products.get(channel, promoted)
            if promoted != service:
                continue
        rec = h.get("rec", {})
        out["periods"] += 1
        out["days"] += _i(h.get("days"), 3)
        if channel in (None, "community"):
            out["entry"] += _i(rec.get("property_entry_fen"))
        out["issued"] += _i(rec.get("issued_voucher"))
        out["expired"] += _i(rec.get("expired_voucher"))
        for s in SERVICES:
            out[s] += _i(rec.get("service_" + s))
        if channel and service is not None:
            arm_quote = _i(action.get("voucher_quote" if channel == "voucher"
                                      else "quote"), 10000)
            out["est_rev"] += (_i(rec.get("completed_" + channel)) *
                                BASE[service] * arm_quote // 10000)
        elif channel:
            out["est_rev"] += _i(h.get("channel_est", {}).get(channel))
        else:
            out["est_rev"] += _i(h.get("est_rev"))
        for c in channels:
            out["spend"] += _i(rec.get("spend_fen_" + c))
            out["completed"] += _i(rec.get("completed_" + c))
            out["kept"] += _i(rec.get("kept_" + c))
            out["refund"] += _i(rec.get("refund_" + c))
            out["receipts"] += _i(rec.get("receipts_fen_" + c))
            out["cost"] += _i(rec.get("cost_fen_" + c))
            out["no_slot"] += _i(rec.get("no_slot_" + c))
            out["booked"] += _i(rec.get("booked_" + c))
            out["contacts"] += _i(rec.get("contacts_" + c))
            out["qualified"] += _i(rec.get("qualified_" + c))
            out["impressions"] += _i(rec.get("impressions_" + c))
            out["area_views"] += _i(rec.get("area_views_" + c))
            out["travel"] += _i(rec.get("travel_units_" + c))
            out["no_show"] += _i(rec.get("no_show_" + c))
    # Receipts lag completion.  Use them once they cover most estimated gross;
    # otherwise the service-mix estimate is the less biased interim measure.
    if service is None and out["receipts"] >= 0.70 * out["est_rev"]:
        out["revenue"] = out["receipts"]
    else:
        # Receipts are not broken down by service.  Service-arm comparisons
        # therefore use quote-based revenue and actual channel cost.
        out["revenue"] = out["est_rev"]
    return out


def _audit_signals(observation, name):
    sig = {"price": 0, "slot": 0, "service": 0, "trust": 0, "noneed": 0,
           "sampled": 0, "last_day": -1}
    audits = observation.get("audits", [])
    if not isinstance(audits, list):
        return sig
    words = {
        "price": ("price", "cost", "expensive", "cheap", "价", "贵", "优惠", "折扣", "预算"),
        "slot": ("slot", "time", "schedule", "weekend", "档", "排班", "时间", "周末", "预约", "上门"),
        "service": ("service", "item", "ac", "hood", "home", "品类", "项目", "挂机", "油烟", "双机", "空调"),
        "trust": ("trust", "reputation", "review", "brand", "口碑", "信任", "评价", "品牌"),
        "noneed": ("need", "demand", "not_needed", "需求", "不需要", "暂无", "没需求"),
    }
    for audit in audits:
        if not isinstance(audit, dict) or audit.get("region") != name:
            continue
        published = _i(audit.get("published_day"))
        sig["last_day"] = max(sig["last_day"], published)
        sig["sampled"] += _i(audit.get("sampled"))
        reasons = audit.get("reasons", {})
        if not isinstance(reasons, dict):
            continue
        for key, value in reasons.items():
            text = str(key).lower()
            count = _i(value)
            for kind, keys in words.items():
                if any(word in text for word in keys):
                    sig[kind] += count
                    break
    return sig


def _pay_choice(region, history, available):
    signal = None
    for h in reversed(history):
        rec = h.get("rec", {})
        if "rival_pay_signal" in rec:
            signal = _clamp(_i(rec.get("rival_pay_signal")), 0, 2)
            break
    # Tier 0 is cheapest.  Escalate only after persistent missed appointments,
    # when paying more may improve access to scarce flex technicians.
    pay = 0
    recent = _aggregate(history[-4:])
    if recent["no_slot"] >= 12:
        pay = 2
    elif recent["no_slot"] >= 5:
        pay = 1
    if available < 3000000:
        pay = 0
    return int(_clamp(pay, 0, 2)), signal


def _choose_service(region, history, observation, name, channel="platform"):
    audit = _audit_signals(observation, name)
    heat = _i(region.get("heat"), 100)
    scores = {}
    # Priors express contribution per operating day before a channel has data.
    # Home earns the most per technician half-hour; community and CRM tend to
    # convert better on a single, familiar appliance.
    prior_day = {
        "platform": {"ac": 7000, "hood": 9000, "home": 12000},
        "voucher": {"ac": 6500, "hood": 8500, "home": 11000},
        "community": {"ac": 6500, "hood": 7500, "home": 8500},
        "crm": {"ac": 7000, "hood": 8000, "home": 9000},
    }[channel]
    for service in SERVICES:
        arm = _aggregate(history, channel, service)
        net = arm["revenue"] - arm["cost"] - arm["spend"] - arm["entry"]
        score = (net + prior_day[service] * 4.0) / (arm["days"] + 4.0)
        if arm["periods"]:
            score -= 2500.0 * arm["no_slot"] / float(arm["periods"])
            if arm["contacts"] >= 8 and arm["booked"] == 0:
                score *= 0.55
        capacity = _shared_capacity(region, service) + _contract_capacity(region, service)
        round_no = _i(observation.get("round"), 1)
        days = 3 if round_no % 2 == 1 else 4
        near = _near_capacity(region, service, _i(observation.get("day"), 1), days)
        if near <= 0:
            score *= 0.03
        elif near < 2:
            score *= 0.45
        if capacity <= 0:
            score *= 0.15
        elif capacity < 3:
            score *= 0.70
        scores[service] = score
    # Stability: retain the previous promoted service for a short test unless it
    # cannot be served now or the channel has a meaningful negative result.
    if history:
        prior_action = history[-1].get("action", {})
        prior_products = prior_action.get("products", {})
        prior_service = prior_action.get("service")
        if isinstance(prior_products, dict):
            prior_service = prior_products.get(channel, prior_service)
        prior_arm = _aggregate(history, channel, prior_service)
        round_no = _i(observation.get("round"), 1)
        days = 3 if round_no % 2 == 1 else 4
        prior_near = _near_capacity(region, prior_service,
                                    _i(observation.get("day"), 1), days)
        bad_arm = (prior_arm["completed"] >= 3 and
                   prior_arm["revenue"] - prior_arm["cost"] -
                   prior_arm["spend"] - prior_arm["entry"] < 0)
        if prior_service in scores and prior_near > 0 and not bad_arm:
            scores[prior_service] *= 1.35
    # A low-heat area usually converts more reliably on a single appliance.
    if heat < 70:
        scores["ac"] *= 1.10
        scores["home"] *= 0.90
    if audit["sampled"] and audit["service"] * 4 > audit["sampled"]:
        # The advertised item is mismatched; rotate away from the current arm.
        current = history[-1].get("action", {}).get("service") if history else None
        products = history[-1].get("action", {}).get("products", {}) if history else {}
        if isinstance(products, dict):
            current = products.get(channel, current)
        if current in scores:
            scores[current] *= 0.70
    # Deterministic, short exploration prevents a channel from being locked into
    # a poor prior forever.  It is based only on the public round and region.
    explore = (_i(observation.get("round"), 1) + REGIONS.index(name) +
               CHANNELS.index(channel)) % 9
    if explore == 0 and not history:
        scores["ac"] *= 1.06
    elif explore == 4 and not history:
        scores["hood"] *= 1.06
    return max(SERVICES, key=lambda svc: scores[svc])


def _choose_quotes(region, history, observation, name, service):
    rival = _i(region.get("rival_quote"), 10000)
    if rival <= 0:
        rival = 10000
    rival = _clamp(rival, 7000, 13000)
    heat = _i(region.get("heat"), 100)
    reputation = _reputation(region)
    audit = _audit_signals(observation, name)
    cycle = observation.get("category_cycle")
    index = _i(cycle.get("index"), 100) if isinstance(cycle, dict) else 100
    q = rival - 100
    if reputation < 0.40:
        q -= 300
    elif reputation > 0.75:
        q += 200
    if heat > 115:
        q += 200
    elif heat < 80:
        q -= 200
    if index > 120:
        q += 100
    elif index < 80:
        q -= 100
    if audit["sampled"] and audit["price"] * 6 > audit["sampled"]:
        q -= 300
    total = _aggregate(history[-6:])
    platform = _aggregate(history[-6:], "platform")
    if total["no_slot"] > max(2, total["completed"] // 4):
        q += 300
    if platform["impressions"] >= 1500:
        contact_rate = platform["contacts"] / float(platform["impressions"])
        if contact_rate < 0.0005:
            q -= 300
    if platform["contacts"] >= 6:
        if platform["qualified"] * 10 < platform["contacts"] * 4:
            q -= 200
        elif platform["qualified"] and platform["booked"] * 10 < platform["qualified"] * 2:
            q -= 200
    q = _clamp(q, rival - 1200, rival + 800)
    q = _clamp(q, 7500, 12000)
    q = int(q // 50 * 50)
    if history:
        old_q = _i(history[-1].get("action", {}).get("quote"), q)
        if abs(old_q - q) <= 200:
            q = old_q
        else:
            q = int((old_q + q) // 2 // 50 * 50)
    vq = q - 700
    voucher_stats = _aggregate(history[-6:], "voucher")
    pending = _i(region.get("vouchers"))
    if pending > 10:
        vq = q - 250
    elif pending > 5:
        vq = q - 450
    if voucher_stats["contacts"] >= 5 and voucher_stats["issued"] == 0:
        vq -= 250
    if audit["sampled"] and audit["price"] * 6 > audit["sampled"]:
        vq -= 200
    vq = int(_clamp(vq, 7000, q) // 50 * 50)
    return q, vq


def _prior_cost(service, quote, channel, pay, dispatch, travel):
    price = BASE[service] * quote // 10000
    if channel == "community":
        labor = SHARED_RATE[pay] + dispatch // 3
    else:
        labor = SHARED_RATE[pay] + dispatch
    return (price * FEE[channel] + MATERIAL[service] +
            int((UNITS[service] + travel) * labor))


def _economics(region, history, channel, service, quote, pay):
    agg = _aggregate(history, channel)
    dispatch = _i(region.get("shared_dispatch_fen_per_halfhour"))
    travel = (agg["travel"] / float(agg["completed"])
              if agg["completed"] else (0.15 if channel == "community" else 0.5))
    travel = _clamp(travel, 0.0, 1.5)
    prior_cost = _prior_cost(service, quote, channel, pay, dispatch, travel)
    prior_rev = BASE[service] * quote // 10000 * 95 // 100
    n = agg["completed"]
    weight = 3.0
    rev_job = (agg["revenue"] + prior_rev * weight) / (n + weight)
    cost_job = (agg["cost"] + prior_cost * weight) / (n + weight)
    margin = max(500, int(rev_job - cost_job))
    return agg, margin, max(1, int(cost_job))


def _ad_budget(region, history, observation, channel, service, quote, pay,
               voucher_cap, valid_days, near_capacity=0, region_name=None,
               days=3):
    agg, margin, _ = _economics(region, history, channel, service, quote, pay)
    no_slot = _aggregate(history[-4:])["no_slot"]
    net_value = (agg["revenue"] - agg["cost"] - agg["spend"] -
                 agg["entry"])
    test_cap = {"platform": 30000, "voucher": 22000,
                "community": 12000, "crm": 8000}[channel]
    cycle = observation.get("category_cycle")
    index = _i(cycle.get("index"), 100) if isinstance(cycle, dict) else 100
    heat = _i(region.get("heat"), 100)
    if channel in ("platform", "voucher"):
        floor = _offer(region, channel, "floor_cpm_fen")
        supply = _offer(region, channel, "daily_impressions")
        if floor <= 0 or supply <= 0 or (channel == "voucher" and voucher_cap <= 0):
            return 0, 0
        # Smoothed funnel value per thousand impressions.
        # Area-page views are weaker than consultations, but are useful when a
        # market has impressions and no contacts yet.
        contact_rate = ((agg["contacts"] + 0.20 * agg["area_views"] + 4.0) /
                        (agg["impressions"] + 2000.0))
        qualify_rate = (agg["qualified"] + 2.0) / (agg["contacts"] + 4.0)
        book_rate = (agg["booked"] + 1.0) / (agg["qualified"] + 3.0)
        complete_rate = (agg["completed"] + 1.0) / (agg["booked"] + 2.0)
        keep_rate = (agg["kept"] + 1.0) / (agg["completed"] + 2.0)
        value_pm = (contact_rate * qualify_rate * book_rate * complete_rate *
                    keep_rate * 1000.0 * margin)
        previous = history[-1].get("action", {}) if history else {}
        prev_max = _i(previous.get("max_cpm_fen", {}).get(channel)) if isinstance(previous, dict) else 0
        if agg["impressions"] >= 100:
            actual_cpm = agg["spend"] * 1000.0 / agg["impressions"]
            if isinstance(previous, dict) and previous.get("audience") == "intent":
                actual_cpm *= 2.0 / 3.0
            bid = max(floor, int(actual_cpm * 1.15))
        else:
            bid = max(floor, int(floor * 1.5))
        last_rec = history[-1].get("rec", {}) if history else {}
        last_budget = _i(previous.get("budget", {}).get(channel)) if isinstance(previous, dict) else 0
        if (_i(last_rec.get("impressions_" + channel)) == 0 and prev_max > 0 and
                last_budget > 0):
            bid = max(bid, int(prev_max * 1.5))
        # The default auction cap is 18,000 fen, but never bid below a published
        # floor: doing so guarantees zero impressions.
        bid = min(bid, max(18000, floor))
        if agg["impressions"] >= 500 or not history:
            bid = min(bid, max(floor, int(value_pm * 1.25)))
        roi = value_pm / float(max(1, bid))
        if not history:
            target = 1000 if channel == "platform" else 600
        elif agg["impressions"] < 200 and agg["contacts"] == 0:
            target = 700 if channel == "platform" else 400
        elif roi >= 4.0:
            target = 6000
        elif roi >= 2.0:
            target = 4000
        elif roi >= 1.2:
            target = 2500
        elif roi >= 0.8:
            target = 1200
        elif roi >= 0.5:
            target = 500
        else:
            target = 250
        if index > 120:
            target = int(target * 1.10)
        elif index < 80:
            target = int(target * 0.90)
        if heat > 115:
            target = int(target * 1.10)
        elif heat < 80:
            target = int(target * 0.85)
        if channel == "voucher":
            pending = _i(region.get("vouchers"))
            if pending > 12:
                target = int(target * 0.35)
            elif pending > 5:
                target = int(target * 0.65)
        # Hard evidence gates: exploration is bounded, and expansion requires
        # observed positive contribution rather than a favourable prior alone.
        reprobe = ((_i(observation.get("round"), 1) + REGIONS.index(region_name) +
                    CHANNELS.index(channel)) % 4 == 0) if region_name in REGIONS else False
        if agg["completed"] >= 3:
            if net_value <= 0:
                target = 300 if reprobe else 0
            else:
                realized_roi = net_value / float(max(1, agg["spend"] + agg["entry"]))
                target = min(target, 6000 if realized_roi >= 1.0 else
                             4000 if realized_roi >= 0.5 else
                             2500 if realized_roi >= 0.2 else 1200)
        elif agg["spend"] >= test_cap and agg["completed"] == 0:
            target = 300 if reprobe else 0
        elif agg["impressions"] >= 1500 and agg["contacts"] == 0:
            target = 300 if reprobe else 0
        elif agg["contacts"] >= 10 and agg["qualified"] < 2:
            target = 300 if reprobe else 0
        elif agg["qualified"] >= 10 and agg["booked"] < 2:
            target = 300 if reprobe else 0
        if no_slot > max(2, agg["completed"] // 3):
            target = int(target * 0.65)
        total_recent = _aggregate(history[-6:])
        if total_recent["completed"] >= 4:
            bad = total_recent["refund"] + total_recent["no_show"]
            if bad * 5 > total_recent["completed"]:
                target = int(target * 0.60)
        if region_name is not None:
            audit = _audit_signals(observation, region_name)
            if audit["sampled"] and audit["noneed"] * 4 > audit["sampled"]:
                target = int(target * 0.60)
        if channel == "voucher" and voucher_cap > 0:
            sale_rate = (agg["issued"] + 0.5) / (agg["impressions"] + 1000.0)
            target = min(target, int(voucher_cap / max(sale_rate, 0.00005)))
        target = min(target, supply)
        # Do not buy more demand than the current operating window can absorb.
        # The funnel estimate is smoothed, and pending vouchers also need room.
        expected_jobs = (contact_rate * qualify_rate * book_rate * target)
        pending = _i(region.get("vouchers")) if channel == "voucher" else 0
        room = max(0, near_capacity - pending // max(1, valid_days))
        if expected_jobs > room and expected_jobs > 0:
            target = int(target * room / expected_jobs)
        budget = target * bid // 1000
        budget = min(budget, 20000 if channel == "platform" else 16000)
        return int(max(0, budget)), int(max(0, bid))

    daily_max = _offer(region, channel, "daily_max_fen")
    if daily_max <= 0:
        return 0, 0
    jobs = max(agg["completed"], agg["kept"])
    if jobs:
        reprobe = ((_i(observation.get("round"), 1) + REGIONS.index(region_name) +
                    CHANNELS.index(channel)) % 4 == 0) if region_name in REGIONS else False
        if net_value <= 0 and agg["spend"] >= test_cap:
            return (min(daily_max, 300) if reprobe else 0), 0
        cac = agg["spend"] / float(jobs)
        ratio = cac / float(margin)
        if ratio < 0.12:
            budget = daily_max
        elif ratio < 0.25:
            budget = int(daily_max * 0.75)
        elif ratio < 0.40:
            budget = int(daily_max * 0.45)
        elif ratio < 0.60:
            budget = int(daily_max * 0.20)
        else:
            budget = 0
    else:
        reprobe = ((_i(observation.get("round"), 1) + REGIONS.index(region_name) +
                    CHANNELS.index(channel)) % 4 == 0) if region_name in REGIONS else False
        if agg["spend"] >= test_cap or (agg["spend"] > 0 and agg["contacts"] == 0):
            budget = min(daily_max, 300) if reprobe else 0
        elif agg["contacts"] > 0:
            budget = min(daily_max, 600)
        elif channel == "community":
            budget = min(daily_max, 1000)
        else:
            budget = min(daily_max, 800) if _i(region.get("customers")) >= 5 else 0
    if no_slot > max(2, jobs // 3):
        budget = int(budget * 0.60)
    total_recent = _aggregate(history[-6:])
    if total_recent["completed"] >= 4:
        bad = total_recent["refund"] + total_recent["no_show"]
        if bad * 5 > total_recent["completed"]:
            budget = int(budget * 0.60)
    if region_name is not None:
        audit = _audit_signals(observation, region_name)
        if audit["sampled"] and audit["noneed"] * 4 > audit["sampled"]:
            budget = int(budget * 0.60)
    return int(max(0, min(budget, daily_max))), 0


def _voucher_settings(region, history, service, audit):
    capacity = _shared_capacity(region, service) + _contract_capacity(region, service)
    pending = _i(region.get("vouchers"))
    recent = _aggregate(history[-4:])
    constrained = recent["no_slot"] > 0 or capacity < 6 or pending > capacity // 3
    valid_days = 21 if constrained else 14
    # Vouchers may consume roughly one third of the schedulable jobs.
    room = int(capacity * 0.35) - pending
    if room <= 0:
        cap = 0
    else:
        cap = (room + valid_days - 1) // valid_days
    cap = int(_clamp(cap, 0, 4))
    weekend = _i(region.get("free_weekend_units"))
    if audit["sampled"] and audit["slot"] * 5 > audit["sampled"]:
        early = 80
    elif weekend >= 10 * UNITS[service]:
        early = 70
    elif weekend >= 4 * UNITS[service]:
        early = 50
    else:
        early = 30
    if recent["no_slot"] > 0:
        early = max(early, 65)
    return valid_days, cap, int(_clamp(early, 0, 100))


def _audience_choice(name, history):
    # A small initial experiment, followed by within-region comparison.
    initial = "intent" if name in ("east", "west") else "broad"
    stats = {"broad": [0, 0, 0, 0], "intent": [0, 0, 0, 0]}
    for h in history:
        action = h.get("action", {})
        audience = action.get("audience", "broad")
        if audience not in stats:
            continue
        rec = h.get("rec", {})
        stats[audience][0] += _i(rec.get("impressions_platform"))
        stats[audience][1] += _i(rec.get("qualified_platform"))
        stats[audience][2] += _i(rec.get("booked_platform"))
        stats[audience][3] += _i(rec.get("spend_fen_platform"))
    if stats["broad"][3] < 5000 or stats["intent"][3] < 5000:
        return initial
    broad = (stats["broad"][2] + 0.5) / (stats["broad"][3] + 5000.0)
    intent = (stats["intent"][2] + 0.5) / (stats["intent"][3] + 5000.0)
    return "intent" if intent > broad * 1.05 else "broad"


def _staff_request(name, region, history, observation, service, pay, signal,
                   available):
    if not bool(observation.get("monthly")):
        return None
    day = _i(observation.get("day"), 1)
    recent = _aggregate(history, since_day=day - 28)
    if not recent["periods"]:
        request = [0, 0, 0]
        _STATE["staff_request"][name] = list(request)
        return request
    units = recent["ac"] * 3 + recent["hood"] * 4 + recent["home"] * 7
    demand = units / float(max(1, recent["days"]))
    no_slot = recent["no_slot"]
    shared_jobs = _shared_capacity(region, service)
    shared_units = shared_jobs * UNITS[service] / 14.0
    core, partner = _staff(region)
    dispatch = _i(region.get("shared_dispatch_fen_per_halfhour"))
    shared_rate = SHARED_RATE[pay] + dispatch
    flex_rate = FLEX_RATE[pay]

    # Previous unsuccessful applications are counted from guarantee receipts.
    failures = _i(_STATE["staff_fail"].get(name))

    core_n = 0
    partner_n = 0
    if demand >= 8.0 and no_slot >= 8:
        core_n = 1
    uncovered = demand - shared_units * 0.70
    if demand >= 12.0 and uncovered > 9.0 and no_slot >= 6:
        core_n = max(core_n, 1)
    if demand >= 18.0 and no_slot >= 14:
        core_n = max(core_n, 2)
    if demand >= 30.0 and no_slot >= 20:
        core_n = max(core_n, 3)
    # At high utilization a fixed team can beat a heavily surcharged shared pool.
    tier_guess = 1
    utilization = min(8.0, demand / float(max(1, core_n)))
    core_unit_cost = (CORE_GUARANTEE[tier_guess] + CORE_PIECE[pay] * utilization) / max(1.0, utilization)
    if (demand >= 12.0 and no_slot >= 6 and
            core_unit_cost < min(shared_rate, flex_rate) * 1.10):
        core_n = max(core_n, 1)
    weekend = _i(region.get("free_weekend_units"))
    if demand >= 8.0 and no_slot >= 6 and weekend < 4 * UNITS[service]:
        partner_n = 1
    # Applications are for the new 28-day contract, so workers from the
    # expiring contract must not be subtracted from the available vacancies.
    core_n = int(_clamp(core_n, 0, 3))
    partner_n = int(_clamp(partner_n, 0, 2))

    remaining = max(0, 183 - day)
    if remaining < 28:
        # A 28-day guarantee would be paid in full for at most 14 operating
        # days, so never start a new fixed contract in the final month.
        core_n = 0
        partner_n = 0
    tier = 1
    if failures >= 1 or signal == 2:
        tier = 2
    if available < 6000000:
        tier = 0
    request = [core_n, partner_n, tier]
    _STATE["staff_request"][name] = list(request)
    return request


def _property_offer(region, observation, service, quote, pay, available, media,
                    factor=1.0):
    day = _i(observation.get("day"), 1)
    if (day - 1) % 14 != 0 or media <= 0 or day > 155:
        return 0, False
    contract = region.get("property_contract", {})
    if isinstance(contract, dict) and contract and _i(contract.get("owner"), 1) == 0:
        if _i(contract.get("until"), 0) >= day:
            return 0, False
    recruiting = region.get("property_recruiting", {})
    if not isinstance(recruiting, dict):
        return 0, False
    demand = _i(recruiting.get("ac_estimate")) + _i(recruiting.get("hood_estimate"))
    fee = _i(recruiting.get("recruiting_fee_fen"))
    if demand < 10 or available < 3000000 or media < 3000000:
        return 0, False
    dispatch = _i(region.get("shared_dispatch_fen_per_halfhour"))
    best_value = 0
    reserved = region.get("reserved_saturdays", {})
    if not isinstance(reserved, dict):
        reserved = {}
    roster = region.get("shared_roster", {})
    if not isinstance(roster, dict):
        roster = {}
    for candidate in SERVICES:
        capacity = 0
        for day_key, workers in roster.items():
            try:
                roster_day = int(day_key)
            except (TypeError, ValueError):
                continue
            if (roster_day - 1) % 7 != 5:
                continue
            if str(roster_day) in reserved or roster_day in reserved:
                continue
            if not isinstance(workers, list) or not workers:
                continue
            person = workers[0]
            if not isinstance(person, dict):
                continue
            if candidate != "ac" and not bool(person.get("can_hood")):
                continue
            capacity += _run_jobs(person.get("free_slots", ""), UNITS[candidate], 1)
        if capacity <= 0:
            continue
        jobs = min(capacity, max(1, demand // 4))
        cost = _prior_cost(candidate, quote, "community", pay, dispatch, 0.1)
        revenue = BASE[candidate] * quote // 10000 * 96 // 100
        margin = max(0, revenue - cost)
        # Include a small allowance for ordinary community activity at the site.
        value = jobs * margin + min(2, demand // 10) * margin
        best_value = max(best_value, value)
    if best_value <= 0:
        return 0, False
    bid_cap = 12000 if factor < 1.5 else 30000
    bid = int(_clamp(best_value * 0.12 * factor, 3000, bid_cap))
    recruit = fee > 0 and best_value > fee + bid
    if not recruit:
        return bid, False
    return bid, True


def _audit_wanted(name, region, history, observation, available):
    day = _i(observation.get("day"), 1)
    published = observation.get("audits", [])
    if isinstance(published, list) and len(published) >= 4:
        return False
    audit = _audit_signals(observation, name)
    if audit["last_day"] >= 0 and audit["last_day"] >= day - 28:
        return False
    if _i(observation.get("round"), 1) == 1:
        # Two districts provide a useful contrast without spending the entire
        # research budget before any demand has been observed.
        return name in ("north", "east") and available >= 3000000
    total = _aggregate(history[-6:])
    platform = _aggregate(history[-6:], "platform")
    troubled = ((platform["contacts"] >= 8 and platform["booked"] == 0) or
                (platform["impressions"] >= 3000 and platform["contacts"] == 0) or
                (total["completed"] >= 5 and total["refund"] * 4 > total["completed"]))
    return bool(troubled and available >= 3000000)


def _staff_cost(plans):
    total = 0
    for plan in plans.values():
        staff = plan.get("staff")
        if not isinstance(staff, list):
            continue
        tier = _clamp(_i(staff[2]), 0, 2)
        total += _i(staff[0]) * CORE_GUARANTEE[tier] * 28
        total += _i(staff[1]) * PARTNER_GUARANTEE[tier] * 4
    return total


def decide(observation):
    """Return one structurally valid Action for the current opening report."""
    if not isinstance(observation, dict):
        return {}
    regions = observation.get("regions", {})
    if not isinstance(regions, dict):
        return {}
    for name in REGIONS:
        if not isinstance(regions.get(name), dict):
            return {}
    _update(observation)
    round_no = _i(observation.get("round"), 1)
    days = 3 if round_no % 2 == 1 else 4
    finance = observation.get("finance", {})
    if not isinstance(finance, dict):
        finance = {}
    available = _i(finance.get("available_fen"), _i(finance.get("cash_fen")))
    media = _i(observation.get("media_remaining_fen"))

    plans = {}
    for name in REGIONS:
        region = regions[name]
        history = _STATE["history"][name]
        audit = _audit_signals(observation, name)
        channel_service = {c: _choose_service(region, history, observation, name, c)
                           for c in CHANNELS}
        service = channel_service["platform"]
        quote, voucher_quote = _choose_quotes(region, history, observation, name, service)
        pay, signal = _pay_choice(region, history, available)
        valid_days, cap, early = _voucher_settings(
            region, history, channel_service["voucher"], audit)
        operating_day = _i(observation.get("day"), 1)
        if operating_day + valid_days >= 183:
            # A voucher must expire before the operating cutoff, not on/after it.
            valid_days = 7
        if operating_day >= 176:
            # The last two openings cannot safely sell and redeem new vouchers.
            cap = 0
        budget = {}
        bids = {}
        for channel in CHANNELS:
            channel_quote = voucher_quote if channel == "voucher" else quote
            promoted = channel_service[channel]
            near_capacity = _near_capacity(region, promoted,
                                           _i(observation.get("day"), 1), days,
                                           include_reserved=(channel == "community"))
            amount, bid = _ad_budget(region, history, observation, channel, promoted,
                                     channel_quote, pay, cap, valid_days, near_capacity)
            budget[channel] = int(max(0, amount))
            if bid > 0:
                bids[channel] = int(bid)
        plan = {
            "budget": budget,
            "service": service,
            "quote": int(quote),
            "voucher_quote": int(voucher_quote),
            "valid_days": int(valid_days),
            "cap": int(cap),
            "early": int(early),
            "pay": int(pay),
            "staff": _staff_request(name, region, history, observation, service,
                                    pay, signal, available),
            "audience": _audience_choice(name, history),
        }
        if (_i(region.get("free_weekend_units")) <
                4 * UNITS[channel_service["voucher"]]):
            plan["voucher_days"] = "weekday"
        products = {c: svc for c, svc in channel_service.items() if svc != service}
        if products:
            plan["products"] = products
        if bids:
            plan["max_cpm_fen"] = bids
        bid, recruit = _property_offer(region, observation, service, quote, pay,
                                       available, media,
                                       _f(_STATE["property_factor"].get(name), 1.0))
        if bid > 0:
            plan["property_bid_fen"] = int(bid)
            plan["property_recruitment"] = bool(recruit)
        if _audit_wanted(name, region, history, observation, available):
            plan["audit"] = True
        plans[name] = plan

    if (_i(observation.get("day"), 1) - 1) % 14 == 0:
        ranked = []
        for name, plan in plans.items():
            if plan.get("property_bid_fen", 0) > 0:
                recruiting = regions[name].get("property_recruiting", {})
                if not isinstance(recruiting, dict):
                    recruiting = {}
                ranked.append((_i(recruiting.get("ac_estimate")) +
                               _i(recruiting.get("hood_estimate")), name))
        ranked.sort(reverse=True)
        for _demand, name in ranked[2:]:
            plans[name].pop("property_bid_fen", None)
            plans[name].pop("property_recruitment", None)

    # Net-asset stop loss.  Receivables are included because settlement lags
    # service by a few days; held cash is already reflected in cash_fen.
    if round_no >= 6:
        pending_vouchers = sum(_i(regions[n].get("vouchers")) for n in REGIONS)
        net_assets = (_i(finance.get("cash_fen")) +
                      _i(finance.get("receivable_fen")) -
                      min(pending_vouchers, 150) * 9000 - 10000000)
        if net_assets < -500000:
            for plan in plans.values():
                for channel in CHANNELS:
                    plan["budget"][channel] = 0
                plan.pop("audit", None)
                plan.pop("property_bid_fen", None)
                plan.pop("property_recruitment", None)
                if isinstance(plan.get("staff"), list):
                    plan["staff"] = [0, 0, 0]
        elif net_assets < -150000:
            for plan in plans.values():
                for channel in CHANNELS:
                    plan["budget"][channel] = int(plan["budget"][channel] * 0.5)
                plan.pop("audit", None)
                plan.pop("property_bid_fen", None)
                plan.pop("property_recruitment", None)
                if isinstance(plan.get("staff"), list):
                    plan["staff"] = [0, 0, 0]

    # Unified promotion-cap constraint.  Property fees and all daily authorizations
    # share the same half-year allowance.
    property_cost = 0
    for name, plan in plans.items():
        if plan.get("property_bid_fen", 0) > 0:
            property_cost += plan["property_bid_fen"]
            if plan.get("property_recruitment"):
                property_cost += _i(regions[name].get("property_recruiting", {}).get("recruiting_fee_fen"))
    marketing = sum(sum(p["budget"].values()) for p in plans.values()) * days
    if property_cost > media:
        for plan in plans.values():
            plan.pop("property_bid_fen", None)
            plan.pop("property_recruitment", None)
        property_cost = 0
    media_left = max(0, media - property_cost)
    if marketing > media_left and marketing > 0:
        scale = media_left / float(marketing)
        for plan in plans.values():
            for channel in CHANNELS:
                plan["budget"][channel] = int(plan["budget"][channel] * scale)
        marketing = sum(sum(p["budget"].values()) for p in plans.values()) * days

    # Cash constraint: retain working capital for held orders and payroll.
    pending_vouchers = sum(_i(regions[n].get("vouchers")) for n in REGIONS)
    voucher_reserve = min(1500000, pending_vouchers * 12000)
    due_by_day = finance.get("due_by_day_fen", {})
    due_soon = 0
    if isinstance(due_by_day, dict):
        current_day = _i(observation.get("day"), 1)
        for due_day, amount in due_by_day.items():
            try:
                due_number = int(due_day)
            except (TypeError, ValueError):
                continue
            if current_day <= due_number <= current_day + 7:
                # The schema permits either sign: positive entries are pending
                # settlements to collect, while negative entries are net cash
                # outflows.  Only the latter reduce spendable cash.
                due_soon += max(0, -_i(amount))
    payment_reserve = min(due_soon, max(0, available // 2))
    reserve = (max(1500000, min(3000000, available // 5)) +
               voucher_reserve + payment_reserve)
    spendable = max(0, available - reserve)
    staff_cost = _staff_cost(plans)
    if staff_cost > int(spendable * 0.60):
        for plan in plans.values():
            if isinstance(plan.get("staff"), list):
                plan["staff"] = [0, 0, 0]
        staff_cost = 0
    audit_cost = sum(AUDIT_COST for p in plans.values() if p.get("audit"))
    non_marketing = staff_cost + property_cost + audit_cost
    if non_marketing > spendable:
        # Research is the first reversible commitment to drop, then property.
        for plan in plans.values():
            plan.pop("audit", None)
        audit_cost = 0
        non_marketing = staff_cost + property_cost
    if non_marketing > spendable:
        for plan in plans.values():
            plan.pop("property_bid_fen", None)
            plan.pop("property_recruitment", None)
        property_cost = 0
        non_marketing = staff_cost
    if staff_cost > spendable:
        for plan in plans.values():
            if isinstance(plan.get("staff"), list):
                plan["staff"] = [0, 0, 0]
        staff_cost = 0
        non_marketing = 0
    cash_left = max(0, spendable - non_marketing)
    if marketing > cash_left and marketing > 0:
        scale = cash_left / float(marketing)
        for plan in plans.values():
            for channel in CHANNELS:
                plan["budget"][channel] = int(plan["budget"][channel] * scale)

    # Remove now-useless optional bid caps and retain only JSON-native values.
    for plan in plans.values():
        if "max_cpm_fen" in plan:
            useful = {c: v for c, v in plan["max_cpm_fen"].items()
                      if plan["budget"].get(c, 0) > 0 and v > 0}
            if useful:
                plan["max_cpm_fen"] = useful
            else:
                plan.pop("max_cpm_fen", None)
    for name, plan in plans.items():
        if isinstance(plan.get("staff"), list):
            _STATE["staff_request"][name] = list(plan["staff"])
    _STATE["last_action"] = {name: dict(plan) for name, plan in plans.items()}
    return plans
