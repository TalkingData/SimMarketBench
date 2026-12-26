"""Adaptive, cash-safe operating policy for the appliance cleaning market."""

_REGIONS = ("north", "east", "south", "west")
_CHANNELS = ("platform", "voucher", "community", "crm")
_STATE = {"round": 0, "day": 0, "regions": {}}


def _clip(x, lo, hi):
    return max(lo, min(hi, x))


def _num(d, key, default=0):
    try:
        v = d.get(key, default)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else default
    except Exception:
        return default


def _reset_region():
    return {"mult": {c: 1.0 for c in _CHANNELS}, "units_day": 0.0,
            "seen": False, "quote": 10000}


def _learn(r, rs, period_days):
    """Update slow-moving channel and workload estimates from the latest receipt."""
    recent = r.get("recent") or {}
    if not isinstance(recent, dict) or not recent:
        return
    units = (3 * _num(recent, "service_ac") + 4 * _num(recent, "service_hood")
             + 7 * _num(recent, "service_home"))
    ud = units / max(1, period_days)
    rs["units_day"] = ud if not rs["seen"] else 0.55 * rs["units_day"] + 0.45 * ud
    rs["seen"] = True
    booked_all = sum(_num(recent, "booked_" + c) for c in _CHANNELS)
    failed_all = sum(_num(recent, "no_slot_" + c) for c in _CHANNELS)
    congested = failed_all > max(2, 0.35 * booked_all)
    for c in _CHANNELS:
        spend = _num(recent, "spend_fen_" + c)
        booked = _num(recent, "booked_" + c)
        if spend < 500:
            continue
        m = rs["mult"][c]
        if booked == 0:
            m *= 0.58
        else:
            cpa = spend / booked
            if cpa > 24000:
                m *= 0.60
            elif cpa > 15000:
                m *= 0.82
            elif cpa < 7500 and not congested:
                m *= 1.20
            elif cpa < 12000:
                m *= 1.07
        rs["mult"][c] = _clip(m, 0.18, 2.25)


def _decide(obs):
    if not isinstance(obs, dict):
        return {}
    rnd = int(obs.get("round", 1))
    day = int(obs.get("day", 1))
    if rnd <= 1 and _STATE["round"] > 1:
        _STATE["regions"] = {}
    if rnd <= _STATE["round"] and day <= _STATE["day"] and _STATE["round"]:
        # A fresh market should never inherit workload or channel multipliers.
        _STATE["regions"] = {}
    previous_day = _STATE["day"]
    period_days = max(1, day - previous_day) if previous_day else (3 if day % 7 == 1 else 4)
    _STATE["round"] = rnd
    _STATE["day"] = day
    finance = obs.get("finance") or {}
    available = max(0, int(_num(finance, "available_fen")))
    media = max(0, int(_num(obs, "media_remaining_fen")))
    monthly = bool(obs.get("monthly"))
    tender_day = day % 14 == 1 and day <= 169
    remaining_days = max(1, 183 - day)
    regions = obs.get("regions") or {}

    # Learn before constructing this round's plans.
    for name in _REGIONS:
        r = regions.get(name) or {}
        rs = _STATE["regions"].setdefault(name, _reset_region())
        _learn(r, rs, period_days)

    # A signing round may use at most about half of free cash for guarantees.
    # This leaves liquidity for materials, piece wages, advertising and receivable lags.
    guarantee_tier = 1 if available >= 45000 else 0
    guarantee_cost = ((16500, 18700, 20900)[guarantee_tier] * 28
                      + (14000, 18000, 22000)[guarantee_tier] * 4)
    per_region_signing_cash = available * 0.56 / 4
    desired = {}
    for name in _REGIONS:
        r = regions.get(name) or {}
        rs = _STATE["regions"][name]
        recent = r.get("recent") or {}
        if not rs["seen"]:
            n = 2
        else:
            # Six half-hours/day is a prudent 75% utilization target.
            n = int((rs["units_day"] + 5.7) // 6)
            n = _clip(n, 0, 3)
            booked = sum(_num(recent, "booked_" + c) for c in _CHANNELS)
            failed = sum(_num(recent, "no_slot_" + c) for c in _CHANNELS)
            if failed > max(2, booked * 0.30) and rs["units_day"] > 4:
                n = min(3, n + 1)
            if rs["units_day"] > 2 and n == 0:
                n = 1
        if day > 141:
            n = 0
        partner = 1 if day <= 141 and (not rs["seen"] or rs["units_day"] > 2.0
                                      or bool(r.get("property_contract"))) else 0
        if monthly:
            while n and n * (16500, 18700, 20900)[guarantee_tier] * 28 + partner * (14000, 18000, 22000)[guarantee_tier] * 4 > per_region_signing_cash:
                n -= 1
            if partner and n * (16500, 18700, 20900)[guarantee_tier] * 28 + partner * (14000, 18000, 22000)[guarantee_tier] * 4 > per_region_signing_cash:
                partner = 0
        else:
            n = partner = 0
        desired[name] = (int(n), int(partner))

    # Nominal total is about 1,800 yuan/day across all districts. Remaining media
    # and cash impose lower limits; profitable channels may grow via multipliers.
    nominal_daily = 180000.0
    media_scale = _clip((media * 0.91 / remaining_days) / nominal_daily, 0.0, 1.0)
    cash_scale = _clip((available - 8000) / 35000.0, 0.0, 1.0)
    if day >= 181:
        media_scale = 0.0
    action = {}
    for name in _REGIONS:
        r = regions.get(name) or {}
        if not isinstance(r, dict):
            r = {}
        rs = _STATE["regions"][name]
        recent = r.get("recent") or {}
        rival = int(_num(r, "rival_quote", 10000))
        quote = int(_clip(int(rival * 0.98), 9000, 11200))
        contacts = sum(_num(recent, "contacts_" + c) for c in _CHANNELS)
        qualified = sum(_num(recent, "qualified_" + c) for c in _CHANNELS)
        booked = sum(_num(recent, "booked_" + c) for c in _CHANNELS)
        failed = sum(_num(recent, "no_slot_" + c) for c in _CHANNELS)
        if contacts >= 8 and qualified < contacts * 0.35:
            quote -= 250
        if failed > max(3, booked * 0.45) and booked > 3:
            quote += 150
        quote = int(_clip(quote, 8800, 11400))
        rs["quote"] = quote
        voucher_quote = int(_clip(quote - 550, 8500, 10800))

        staff_now = r.get("staff") or [0, 0]
        core_now = int(staff_now[0]) if len(staff_now) > 0 else 0
        voucher_liability = int(_num(r, "vouchers"))
        congestion = failed > max(2, booked * 0.40)
        capacity_scale = 1.0
        if congestion:
            capacity_scale = 0.52 if failed < max(5, booked) else 0.28
        if voucher_liability > max(14, core_now * 13):
            capacity_scale = min(capacity_scale, 0.48)
        scale = media_scale * cash_scale * capacity_scale
        base = {"platform": 18000, "voucher": 12500,
                "community": 7500, "crm": 4500}
        offers = r.get("ad_offers") or {}
        budgets = {}
        cpm = {}
        for c in _CHANNELS:
            offer = offers.get(c) or {}
            if c in ("platform", "voucher"):
                floor = max(0, int(_num(offer, "floor_cpm_fen", 18000)))
                supply = max(0, int(_num(offer, "daily_impressions")))
                supply_cap = int(supply * floor * 1.06 / 1000) + 1
                cpm[c] = int(floor * 1.06) + 1
            else:
                supply_cap = max(0, int(_num(offer, "daily_max_fen")))
            value = base[c] * rs["mult"][c] * scale
            if c == "voucher" and (day > 174 or voucher_liability > max(18, core_now * 15)):
                value = 0.0
            if c == "crm" and int(_num(r, "customers")) <= 0:
                value = 0.0
            budgets[c] = int(max(0, min(value, supply_cap)))

        if day > 174:
            cap = 0
        elif congestion or voucher_liability > max(14, core_now * 13):
            cap = 1 if voucher_liability < 8 else 0
        else:
            cap = 6 if day < 160 else 4
        n, partner = desired[name]
        plan = {
            "budget": budgets,
            "service": "home",
            "quote": quote,
            "voucher_quote": voucher_quote,
            "valid_days": 7 if day >= 160 else 14,
            "cap": int(cap),
            "early": 65,
            "pay": 0,
            "staff": [n, partner, guarantee_tier] if monthly else None,
            "products": {"community": "ac"},
            "voucher_days": "any",
            "max_cpm_fen": cpm,
            "audience": "broad",
            "property_recruitment": bool(tender_day and available > 12000 and scale > 0.15)
        }
        if tender_day and available > 15000 and media > 30000:
            contract = r.get("property_contract") or {}
            if contract.get("owner", 1) != 0:
                est = r.get("property_recruiting") or {}
                ac_est = _num(est, "ac_estimate")
                hood_est = _num(est, "hood_estimate")
                value = 0.20 * (ac_est * 13000 + hood_est * 17000)
                bid = int(_clip(value, 30000, 150000))
                bid = int(min(bid, available * 0.08, media * 0.045))
                if bid > 0:
                    plan["property_bid_fen"] = bid
        action[name] = plan
    return action


def decide(observation):
    """Return one valid final action; an empty action is the safe fallback."""
    try:
        return _decide(observation)
    except Exception:
        return {}
