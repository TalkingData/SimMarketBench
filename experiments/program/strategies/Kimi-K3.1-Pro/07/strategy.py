"""Adaptive, budget-safe creator selection for the commuter backpack project.

Only the Python standard library is used.  All learning state lives in this
process; decide() is deterministic for a given observation and history.
"""
import math

_NATIVE = {
    "tech_lab": "device", "desk_tech": "device",
    "weekday_style": "outfit", "capsule_style": "outfit",
    "city_ride": "ride", "weekend_trip": "packing",
    "rail_trip": "packing", "office_notes": "organize",
}
_CREATORS = tuple(_NATIVE)
_BRIEFS = ("device", "outfit", "ride", "packing", "organize")
_S = None


def _fresh():
    return {
        "last_day": 0, "orders": {}, "order_seen": set(),
        "returns": 0, "natural": [], "natural_index": [],
        "inc_orders": 0.0, "inc_claims": 0.0,
        "claims": {c: 0.0 for c in _CREATORS},
        "all_claims": 0.0, "panels": {}, "pubs": {},
        "outbid": {c: 0 for c in _CREATORS},
        "signed_cost": {c: 0 for c in _CREATORS},
        "unproven_spend": 0, "presales": set(),
        "pending": None, "research_key": None,
        "overlaps": {}, "prev_shopping": 100.0,
    }


def _num(x, default=0.0):
    try:
        if x is None:
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def _clip(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _mean(xs, default=0.0):
    return sum(xs) / len(xs) if xs else default


def _market_factor(obs, name, brief, power=0.55):
    value = _num(obs.get("market", {}).get(name, {}).get(brief), 100.0)
    return _clip((max(25.0, value) / 100.0) ** power, 0.72, 1.35)


def _process(obs):
    """Ingest each opening exactly once.  Receipts are delayed by design."""
    global _S
    if _S is None:
        _S = _fresh()
    day = int(_num(obs.get("day"), 1))
    if day == 1 and _S["last_day"] not in (0, 1) and not (obs.get("recent") or {}):
        _S = _fresh()
    s = _S
    if s["last_day"] == day:
        return
    s["last_day"] = day
    recent = obs.get("recent") or {}
    rday = int(_num(recent.get("day"), day - 1))

    # Resolve yesterday's proposals using the slot snapshots saved then.
    contracts = recent.get("contracts") or {}
    pending = s.get("pending") or {}
    proposals = pending.get("proposals", {})
    for c, result in contracts.items():
        p = proposals.get(c)
        if result == "outbid":
            s["outbid"][c] = min(4, s["outbid"].get(c, 0) + 1)
        if result in ("signed", "renewed") and p:
            slot = p.get("slot")
            if slot is not None:
                key = (c, int(slot), p.get("brief", _NATIVE.get(c, "device")))
                s["pubs"][key] = {"creator": c, "post_day": int(slot),
                                  "brief": p.get("brief", _NATIVE.get(c, "device")),
                                  "views": 0}
            cost = int(_num(p.get("cost"), 0))
            s["signed_cost"][c] = s["signed_cost"].get(c, 0) + cost
            if c not in s["panels"]:
                s["unproven_spend"] += cost
        if result == "presale_signed":
            s["presales"].add(c)

    by_creator = recent.get("by_creator") or {}
    day_claims = 0.0
    for c, row in by_creator.items():
        if c not in _NATIVE:
            continue
        claims = _num(row.get("attribution_claims"), 0.0)
        s["claims"][c] = s["claims"].get(c, 0.0) + claims
        s["all_claims"] += claims
        day_claims += claims
        pubs = int(_num(row.get("publications"), 0))
        # A panel will supply the exact brief and views later.  This fallback
        # record is useful for frequency control before that panel arrives.
        if pubs and not any(k[0] == c and k[1] == rday for k in s["pubs"]):
            key = (c, rday, _NATIVE[c])
            s["pubs"][key] = {"creator": c, "post_day": rday,
                              "brief": _NATIVE[c], "views": 0}

    if rday not in s["order_seen"] and "orders" in recent:
        orders = _num(recent.get("orders"), 0.0)
        s["orders"][rday] = orders
        s["order_seen"].add(rday)
        s["returns"] += _num(recent.get("returns"), 0.0)
        # Content goes live after that day's purchasing.  Thus the publication
        # day itself is still a clean natural-demand observation.
        had_live_post = any(int(k[1]) < rday for k in s["pubs"])
        if not had_live_post and len(s["natural"]) < 12:
            s["natural"].append(orders)
            s["natural_index"].append(s.get("prev_shopping", 100.0))
        elif day_claims > 0 and s["natural"]:
            base = _mean(s["natural"])
            base_idx = max(40.0, _mean(s["natural_index"], 100.0))
            natural_now = base * s.get("prev_shopping", 100.0) / base_idx
            s["inc_orders"] += max(0.0, orders - natural_now)
            s["inc_claims"] += day_claims

    # Add every free post panel once; retain it even after it leaves the
    # rolling fourteen-day list.
    for p in obs.get("post_panels") or []:
        c = p.get("creator")
        if c not in _NATIVE:
            continue
        pd = int(_num(p.get("post_day"), 0))
        brief = p.get("brief") if p.get("brief") in _BRIEFS else _NATIVE[c]
        key = (c, pd, brief)
        if key in s["panels"]:
            continue
        row = {"creator": c, "post_day": pd, "brief": brief,
               "views": _num(p.get("gross_views"), 0.0),
               "surveyed": _num(p.get("surveyed"), 0.0),
               "opened": _num(p.get("opened_details"), 0.0),
               "intending": _num(p.get("intending"), 0.0)}
        s["panels"][key] = row
        s["pubs"][key] = dict(row)

    # Ongoing cards also protect against accidentally double-booking a date.
    for p in obs.get("ongoing") or []:
        c = p.get("creator")
        if c not in _NATIVE:
            continue
        pd = int(_num(p.get("day"), 0))
        brief = p.get("brief") if p.get("brief") in _BRIEFS else _NATIVE[c]
        key = (c, pd, brief)
        if key not in s["pubs"]:
            s["pubs"][key] = {"creator": c, "post_day": pd,
                              "brief": brief, "views": 0}

    research = obs.get("research") or {}
    if research:
        creators = tuple(research.get("creators") or ())
        fday = research.get("field_day")
        rkey = (creators, fday)
        if rkey != s.get("research_key") and len(creators) == 2:
            sample = _num(research.get("sample"), 0.0)
            if sample > 0:
                pair = tuple(sorted(creators))
                s["overlaps"][pair] = _clip(
                    _num(research.get("both_follow"), 0.0) / sample, 0.0, 1.0)
            s["research_key"] = rkey

    shopping = obs.get("market", {}).get("shopping_index", {})
    vals = [_num(shopping.get(b), 100.0) for b in _BRIEFS]
    s["prev_shopping"] = _mean(vals, 100.0)


def _refund_rate():
    s = _S
    if not s["order_seen"]:
        return 0.15
    last = max(s["order_seen"])
    mature = sum(v for d, v in s["orders"].items() if d <= last - 6)
    # Beta-like shrinkage prevents one early refund from shutting down all
    # acquisition.  Returns are not counted until their settlement receipt.
    return _clip((s["returns"] + 3.0) / (mature + 20.0), 0.04, 0.38)


def _incrementality():
    s = _S
    # Actual orders net of a no-post baseline identify both duplicate claims
    # and orders that would have happened naturally.  Twenty pseudo-claims
    # stabilize the first few days.
    return _clip((s["inc_orders"] + 7.0) / (s["inc_claims"] + 20.0),
                 0.16, 1.0)


def _model(obs):
    """Return incremental-order rates and expected views by creator."""
    s = _S
    day = int(_num(obs.get("day"), 1))
    factor = _incrementality()
    eq = {c: 0.0 for c in _CREATORS}
    actual_views = {c: 0.0 for c in _CREATORS}
    panel_n = {c: 0 for c in _CREATORS}
    opens, intents, surveyed = 0.0, 0.0, 0.0
    for p in s["panels"].values():
        c = p["creator"]
        v = max(0.0, p["views"])
        actual_views[c] += v
        panel_n[c] += 1
        elapsed = max(0, day - int(p["post_day"]) - 1)
        # Most purchases arrive in the first several days, while attribution
        # can continue for nine.  Equivalent mature views avoid treating a
        # brand-new post as a failed one.
        maturity = (0.25, 0.45, 0.60, 0.72, 0.82, 0.89, 0.94, 0.98, 1.0)[min(8, max(0, elapsed - 1))]
        eq[c] += v * maturity
        surveyed += p["surveyed"]
        opens += p["opened"]
        intents += p["intending"]
    eq_total = sum(eq.values())
    base = (s["all_claims"] * factor + 0.0115 * 18000.0) / (eq_total + 18000.0)
    base = _clip(base, 0.0025, 0.030)
    cards = obs.get("creators") or {}
    save_values = [_num(cards.get(c, {}).get("prior_saves_per_1000_views"), 30.0)
                   for c in _CREATORS]
    typical_save = max(5.0, _mean(save_values, 30.0))
    q, views, proven = {}, {}, {}
    for c in _CREATORS:
        card = cards.get(c, {})
        save = _num(card.get("prior_saves_per_1000_views"), typical_save)
        engagement = _clip((max(3.0, save) / typical_save) ** 0.62, 0.55, 1.55)
        prior = base * engagement
        own_panels = [p for p in s["panels"].values() if p["creator"] == c]
        ns = sum(p["surveyed"] for p in own_panels)
        if ns >= 40 and surveyed > 0:
            detail = sum(p["opened"] for p in own_panels) / ns
            market_detail = opens / surveyed
            intent = sum(p["intending"] for p in own_panels) / ns
            market_intent = intents / surveyed
            signal = (detail / max(.08, market_detail)) ** .20
            signal *= (intent / max(.08, market_intent)) ** .12
            prior *= _clip(signal, .70, 1.40)
        q[c] = _clip((s["claims"].get(c, 0.0) * factor + prior * 4500.0) /
                     (eq[c] + 4500.0), 0.0012, 0.042)
        pv = _num(card.get("prior_avg_views"), 0.0)
        if pv <= 0:
            pv = _num(card.get("audience_estimate"), 4000.0) * 0.45
        # One prior observation plus all actual panels; no noisy hand-picked
        # creator constants are required.
        views[c] = max(200.0, (pv + actual_views[c]) / (1 + panel_n[c]))
        proven[c] = panel_n[c] > 0
    return q, views, proven, eq


def _best_brief(obs, creator):
    """Native expertise is the default; switch only for a clear market win."""
    native = _NATIVE[creator]
    market = obs.get("market", {})
    feed = market.get("feed_index", {})
    shop = market.get("shopping_index", {})
    def strength(b):
        f = _num(feed.get(b), 100.0)
        sh = _num(shop.get(b), 100.0)
        return math.sqrt(max(20.0, f) * max(20.0, sh))
    native_score = strength(native)
    best = max(_BRIEFS, key=strength)
    # Off-category content receives an expertise penalty below, so a small
    # index difference is not enough to justify switching.
    if best != native and strength(best) > native_score * 1.24:
        return best
    return native


def _forecast(obs, c, brief, slot, q, views, repeat=None):
    day = int(_num(obs.get("day"), 1))
    if repeat is None:
        previous = [p for p in _S["pubs"].values()
                    if p["creator"] == c and int(p["post_day"]) < slot]
        repeat = len(previous)
        recent = sum(1 for p in previous if slot - int(p["post_day"]) <= 8)
    else:
        recent = 0
    fatigue = 0.88 ** repeat
    if recent:
        fatigue *= 0.88 ** recent
    active_other = len(set((p["creator"], p["post_day"]) for p in _S["pubs"].values()
                           if p["creator"] != c and 0 <= slot - int(p["post_day"]) <= 8))
    fatigue *= max(0.72, 0.975 ** active_other)
    # A paid overlap report identifies intersection / union for a pair.  Use
    # it only when both creators have recently live content.
    for other in set(p["creator"] for p in _S["pubs"].values()
                     if p["creator"] != c and 0 <= slot - int(p["post_day"]) <= 8):
        pair = tuple(sorted((c, other)))
        if pair in _S["overlaps"]:
            fatigue *= 1.0 - 0.45 * _S["overlaps"][pair]
    feed = _market_factor(obs, "feed_index", brief, 0.35)
    shopping = _market_factor(obs, "shopping_index", brief, 0.35)
    cycle = obs.get("category_cycle") or {}
    cyc = _clip((_num(cycle.get("index"), 100.0) / 100.0) ** 0.35, 0.82, 1.18)
    expertise = 1.0 if brief == _NATIVE[c] else 0.84
    horizon = _clip((49 - slot) / 9.0, 0.0, 1.0)
    if day < 22 and slot < 22 and _num(obs.get("stock_units"), 0) < 100:
        horizon = 0.0
    stock = _num(obs.get("stock_units"), 0)
    if stock < 60 and slot >= 22 and day >= 22:
        horizon *= 0.20
    elif stock < 1500:
        # Near sell-out, incremental orders increasingly replace orders that
        # the natural path would have made anyway.
        horizon *= _clip(stock / 1500.0, 0.20, 1.0)
    expected_views = views[c] * feed * fatigue * expertise
    orders = expected_views * q[c] * shopping * cyc * horizon
    return max(0.0, orders), expected_views


def _decide(obs):
    global _S
    if not isinstance(obs, dict):
        return {}
    _process(obs)
    s = _S
    day = int(_num(obs.get("day"), 1))
    if day > 35:
        return {}
    cards = obs.get("creators") or {}
    remaining = int(_num(obs.get("remaining_fen"), 0)) // 100
    if remaining <= 0:
        return {}
    q, views, proven, eq = _model(obs)
    refund = _refund_rate()
    normal_unit = 192.35 - 388.05 * refund
    custom_unit = 132.35 - 352.05 * refund
    normal_unit = max(25.0, normal_unit)
    custom_unit = max(15.0, custom_unit)
    action = {}
    book = []
    pending_proposals = {}

    # First honor valuable exercisable options.  Their price is already fixed,
    # so they do not need a competitive markup.
    renewals = []
    for c in _CREATORS:
        card = cards.get(c) or {}
        op = card.get("option")
        if not isinstance(op, dict):
            continue
        if not (int(_num(op.get("open_day"), 999)) <= day <=
                int(_num(op.get("expires"), -1))):
            continue
        slot = int(_num(op.get("day"), 0))
        strike = int(_num(op.get("strike_yuan"), 0))
        if slot <= day or strike < 0 or strike > remaining:
            continue
        brief = _best_brief(obs, c)
        orders, _ = _forecast(obs, c, brief, slot, q, views)
        value = orders * normal_unit
        threshold = 1.035 if day == int(_num(op.get("expires"), day)) else 1.10
        # The first free panel normally arrives before the option deadline.
        # Do not double an unvalidated acquisition merely because its strike
        # looks cheap relative to noisy priors.
        if not proven[c]:
            threshold += 0.20
            if day != int(_num(op.get("expires"), day)) or value < strike * 1.35:
                continue
        if value >= strike * threshold and value - strike > 300:
            renewals.append((value - strike, c, brief, slot, strike, value))
    renewals.sort(reverse=True)
    for profit, c, brief, slot, strike, value in renewals[:2]:
        if strike > remaining:
            continue
        book.append({"creator": c, "brief": brief, "deal": "renew",
                     "bid_yuan": int(strike)})
        pending_proposals[c] = {"brief": brief, "slot": slot, "cost": strike}
        remaining -= strike

    # Rank available first slots by expected net contribution.  A bounded
    # exploration allowance buys information on the first two creators; later
    # trials must clear a progressively stricter economic hurdle.
    candidates = []
    unproven_signed = sum(1 for c in _CREATORS
                          if s["signed_cost"].get(c, 0) > 0 and eq[c] < 3500)
    for c in _CREATORS:
        if c in pending_proposals:
            continue
        card = cards.get(c) or {}
        ask = card.get("ask_yuan")
        slot = card.get("slot_day")
        if ask is None or slot is None:
            continue
        ask = int(_num(ask, -1))
        slot = int(_num(slot, 0))
        if ask < 0 or slot <= day or slot > 42:
            continue
        # Do not buy a separate first deal while an option on the same creator
        # is waiting for its exercise window.
        if isinstance(card.get("option"), dict):
            continue
        brief = _best_brief(obs, c)
        orders, expected_views = _forecast(obs, c, brief, slot, q, views)
        value = orders * normal_unit
        # When validated demand makes a quoted custom session clearly more
        # profitable, reserve this creator for it instead of consuming the
        # mutually exclusive ordinary proposal first.
        pc = card.get("presale")
        if proven[c] and eq[c] > 3500 and isinstance(pc, dict):
            pday = int(_num(pc.get("day"), 0))
            units = int(_num(pc.get("units"), 0))
            guarantee = int(_num(pc.get("guarantee_yuan"), 0))
            commission = int(_num(pc.get("commission_yuan"), 36))
            if (day < pday <= 42 and 0 < units <= int(_num(obs.get("presale_capacity"), 0))
                    and guarantee + units * commission <= remaining):
                po, _ = _forecast(obs, c, brief, pday, q, views)
                pp = min(units, po * 1.32) * custom_unit - guarantee
                if pp > max(800.0, guarantee * .16, value * 1.12):
                    continue
        markup = 1.02 + 0.035 * s["outbid"].get(c, 0)
        target = max(ask, int(math.ceil(ask * markup)))
        if target > int(ask * 1.25) + 1:
            target = int(ask * 1.25) + 1
        known = proven[c] and eq[c] > 3500
        if not known and unproven_signed >= 2 and day <= 6:
            # Sequential trials avoid committing four or more unknowns before
            # the two-day delayed audience panels become available.
            continue
        if known:
            hurdle = 1.14
        elif day <= 8 and unproven_signed < 1 and s["unproven_spend"] < 55000:
            hurdle = 0.68
        elif day <= 10 and unproven_signed < 5 and s["unproven_spend"] < 125000:
            hurdle = 0.92
        else:
            hurdle = 1.04
        if day > 31:
            hurdle = max(hurdle, 1.18 if known else 1.30)
        if target > remaining or value < target * hurdle:
            continue
        if not known and target > 48000:
            continue
        if len(s["pubs"]) >= 24 and not known:
            continue

        deal = "single"
        extra = 0
        option_day = card.get("option_day")
        fee = int(_num(card.get("option_fee_yuan"), 0))
        strike = int(_num(card.get("option_strike_yuan"), 0))
        if option_day is not None and fee > 0 and strike >= 0 and day <= 27:
            od = int(_num(option_day, 0))
            if slot < od <= 42:
                orders2, _ = _forecast(obs, c, brief, od, q, views, repeat=1)
                second_value = orders2 * normal_unit
                option_value = max(0.0, second_value - strike) * 0.62 - fee
                if (option_value > 0 and second_value > strike * 1.12 and
                        fee <= max(1200, value * 0.12) and
                        target + fee <= remaining):
                    deal = "option"
                    extra = fee
        score = value - target - extra
        # Early trials are ranked primarily by information-adjusted return;
        # mature candidates are ranked by expected absolute profit.
        rank = score + (0.10 * value if known else 0.04 * value)
        candidates.append((rank, value / max(1, target + extra), c, brief,
                           slot, target, deal, extra, value))
    candidates.sort(reverse=True)
    daily_cap = 2 if len(book) == 0 else 1
    if day >= 12:
        daily_cap = 2
    chosen = []
    unknown_today = 0
    for row in candidates:
        if len(chosen) >= daily_cap:
            break
        rank, ratio, c, brief, slot, bid, deal, extra, value = row
        if bid + extra > remaining:
            continue
        # Avoid spending the final reserve on a marginal, unproven proposal.
        if not proven[c] and bid + extra > remaining - 1200 and day > 5:
            continue
        if day > 1 and not known and unknown_today >= 1:
            continue
        if day > 1 and not known:
            unknown_today += 1
        book.append({"creator": c, "brief": brief, "deal": deal,
                     "bid_yuan": int(bid)})
        pending_proposals[c] = {"brief": brief, "slot": slot,
                                "cost": bid + extra}
        remaining -= bid + extra
        chosen.append(c)

    # One inexpensive early overlap study is enough to improve portfolio
    # diversification.  It is deliberately not repeated throughout the season.
    survey_pair = None
    if (day == 1 and not obs.get("research_busy") and not s["overlaps"] and
            remaining >= 1350):
        pool = list(chosen)
        if len(pool) < 2:
            pool = [r[2] for r in candidates[:2]]
        if len(pool) >= 2 and pool[0] != pool[1]:
            survey_pair = pool[:2]
            action["survey"] = survey_pair
            remaining -= 1350

    # Custom sessions use separate capacity but have lower unit economics.
    # Reserve the contractual maximum commission, not merely expected sales.
    presale_choices = []
    capacity = int(_num(obs.get("presale_capacity"), 0))
    for c in _CREATORS:
        if c in pending_proposals or c in s["presales"]:
            continue
        card = cards.get(c) or {}
        p = card.get("presale")
        if not isinstance(p, dict):
            continue
        slot = int(_num(p.get("day"), 0))
        units = int(_num(p.get("units"), 0))
        guarantee = int(_num(p.get("guarantee_yuan"), 0))
        commission = int(_num(p.get("commission_yuan"), 36))
        if (slot <= day or slot > 42 or units <= 0 or units > capacity or
                guarantee < 0 or commission < 0):
            continue
        reserve = guarantee + units * commission
        if reserve > remaining:
            continue
        brief = _best_brief(obs, c)
        normal_orders, _ = _forecast(obs, c, brief, slot, q, views)
        # The dedicated purchase window is five days and tends to contain
        # higher-intent viewers than an ordinary nine-day attribution tail.
        expected = min(units, normal_orders * 1.32)
        revenue_value = expected * custom_unit
        profit = revenue_value - guarantee
        enough_evidence = proven[c] or (day >= 9 and len(s["panels"]) >= 3)
        if (enough_evidence and expected >= units * 0.35 and
                profit > max(800.0, guarantee * 0.25)):
            presale_choices.append((profit, c, brief, reserve, slot))
        elif guarantee <= 2500 and expected >= units * 0.48 and profit > 500:
            presale_choices.append((profit, c, brief, reserve, slot))
    if presale_choices:
        presale_choices.sort(reverse=True)
        profit, c, brief, reserve, slot = presale_choices[0]
        action["presale"] = {"creator": c, "brief": brief}
        pending_proposals[c] = {"brief": brief, "slot": slot, "cost": 0}
        remaining -= reserve

    if book:
        action["book"] = book
    s["pending"] = {"proposals": pending_proposals}
    return action


def decide(observation):
    """Public entry point.  A malformed report must never invalidate a run."""
    try:
        return _decide(observation)
    except Exception:
        # Empty actions are explicitly valid and already-signed content still
        # runs.  This guard also keeps stdout reserved for the host interface.
        return {}
