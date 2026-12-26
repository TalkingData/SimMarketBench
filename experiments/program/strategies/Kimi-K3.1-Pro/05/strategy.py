"""Adaptive, standard-library policy for the seasonal nut store."""

_S = {
    "gift_sales": None, "routine_sales": None, "snack_sales": None, "family_sales": None, "gift_ratio": 0.72,
    "routine_ratio": 0.72, "stockout_boost": 1.0, "last_day": 0, "last_index": {},
    "last_prices": {}, "gift_stockouts": 0, "auction_bias": {"raw": 0.0, "shell": 0.0, "freight": 0.0}, "last_reserve": {}, "price_bias": {"snack": 0, "family": 0, "gift": 0}, "history": []
}


def _num(x, default=0):
    try:
        if isinstance(x, bool):
            return default
        return int(x)
    except (TypeError, ValueError, OverflowError):
        return default


def _nonneg(x, default=0):
    return max(0, _num(x, default))


def _price(base, pct):
    return max(0, int(_nonneg(base) * pct / 100.0))


def _update(obs, day):
    r = obs.get("recent") or {}
    if not isinstance(r, dict) or not r:
        return
    orders = r.get("orders") or {}
    gift = _nonneg(orders.get("gift"))
    snack = _nonneg(orders.get("snack"))
    family = _nonneg(orders.get("family"))
    routine = snack + family
    old_s = _S["snack_sales"]
    old_f = _S["family_sales"]
    _S["snack_sales"] = snack if old_s is None else 0.75 * old_s + 0.25 * snack
    _S["family_sales"] = family if old_f is None else 0.75 * old_f + 0.25 * family
    current_stock = obs.get("stock") or {}
    if not isinstance(current_stock, dict):
        current_stock = {}
    available_gift = gift + _nonneg(current_stock.get("gift_boxes"))
    if gift >= 8 and gift >= 0.94 * available_gift:
        _S["stockout_boost"] = min(1.8, _S["stockout_boost"] * 1.22)
    else:
        _S["stockout_boost"] = max(1.0, _S["stockout_boost"] * 0.90)
    # Learn only the direction of auction pressure. A total loss with other
    # winners raises later bids gradually; a full win relaxes the premium.
    auction = r.get("auction") or {}
    previous_bids = _S.get("last_reserve") or {}
    if isinstance(auction, dict):
        for key in ("raw", "shell", "freight"):
            result = auction.get(key) or {}
            requested = (previous_bids.get(key) or {}).get("units", 0)
            won = _nonneg(result.get("won"))
            market_taken = _nonneg(result.get("market_taken"))
            bias = _S["auction_bias"].get(key, 0.0)
            if requested > 0 and won == 0 and market_taken > 0:
                bias = min(0.36, bias + 0.075)
            elif requested > 0 and won >= requested:
                bias = max(0.0, bias - 0.018)
            _S["auction_bias"][key] = bias
    old_g = _S["gift_sales"]
    old_r = _S["routine_sales"]
    _S["gift_sales"] = gift if old_g is None else 0.68 * old_g + 0.32 * gift
    _S["routine_sales"] = routine if old_r is None else 0.68 * old_r + 0.32 * routine
    idx = _S.get("last_index") or {}
    gi = _nonneg(idx.get("gift"))
    ri = _nonneg(idx.get("routine"))
    if gi >= 4 and gift > 0:
        ratio = gift / (gi * 20.0 / 6.0)
        ratio = min(2.2, max(0.20, ratio))
        _S["gift_ratio"] = 0.80 * _S["gift_ratio"] + 0.20 * ratio
    if ri >= 4 and routine > 0:
        ratio = routine / (ri * 20.0 / 6.0)
        ratio = min(2.2, max(0.20, ratio))
        _S["routine_ratio"] = 0.80 * _S["routine_ratio"] + 0.20 * ratio
    _S["history"].append((day, gift, routine))
    if len(_S["history"]) > 12:
        _S["history"] = _S["history"][-12:]


def decide(observation):
    """Return one valid action; all learned state remains inside this process."""
    obs = observation if isinstance(observation, dict) else {}
    day = max(1, min(35, _num(obs.get("day", obs.get("round", 1)), 1)))
    market = obs.get("market") or {}
    stock = obs.get("stock") or {}
    contract = obs.get("contract") or {}
    if not isinstance(market, dict): market = {}
    if not isinstance(stock, dict): stock = {}
    if not isinstance(contract, dict): contract = {}
    _update(obs, day)

    lists = market.get("list_price_fen") or {}
    standard = lists.get("standard") or {}
    if not isinstance(standard, dict): standard = {}
    bases = {"snack": _nonneg(standard.get("snack", 2590)),
             "family": _nonneg(standard.get("family", 5990)),
             "gift": _nonneg(standard.get("gift", 10900))}
    gift_index = _nonneg(market.get("gift_interest_index"))
    pipe_index = _nonneg(market.get("gift_pipeline_index"))
    routine_index = _nonneg(market.get("routine_pipeline_index"))
    substitute = _nonneg(market.get("substitute_index"), 80)
    holiday = _nonneg(market.get("holiday_delivery_day"), 28) or 28

    # Convert the six-day household intention panels to calibrated daily sales.
    g_panel = gift_index * 20.0 / 6.0 * _S["gift_ratio"]
    p_panel = pipe_index * 20.0 / 6.0 * _S["gift_ratio"]
    if _S["gift_sales"] is not None:
        g_daily = 0.52 * _S["gift_sales"] + 0.48 * max(g_panel, 0.65 * p_panel)
    else:
        g_daily = max(g_panel, 0.60 * p_panel)
    if gift_index == 0 and day > holiday:
        g_daily = max(2.0, 0.85 * (_S["gift_sales"] or 12.0))
    g_daily *= _S["stockout_boost"]
    g_daily = min(1000.0, max(3.0, g_daily))
    r_panel = routine_index * 20.0 / 6.0 * _S["routine_ratio"]
    if _S["routine_sales"] is not None:
        r_daily = 0.58 * _S["routine_sales"] + 0.42 * r_panel
    else:
        r_daily = r_panel
    r_daily = min(1800.0, max(35.0, r_daily))

    # Pricing: modest premiums in scarce/high-interest periods, targeted cuts
    # when rivals or end-of-season inventory make volume more valuable.
    mult = {"snack": 100, "family": 100, "gift": 100}
    discounts = {"snack": 0, "family": 0, "gift": 0}
    rival = market.get("rival_offer", "none")
    rival_cut = min(20, _nonneg(market.get("rival_discount_pct")))
    research = obs.get("research") or {}
    deal_share = 0.25
    if isinstance(research, dict) and _nonneg(research.get("sample")) > 0:
        deal_share = _nonneg(research.get("deal_waiters")) / float(_nonneg(research.get("sample")))
    if substitute > 108:
        mult["snack"] = 98; mult["family"] = 98; mult["gift"] = 99
    elif substitute < 62:
        mult["snack"] = 102; mult["family"] = 102
    if day >= 12 and day <= holiday - 4 and gift_index >= 48:
        mult["gift"] = 114 if gift_index < 85 else 124
    if day >= holiday - 3 and day <= holiday:
        mult["gift"] = 100
        discounts["gift"] = 5 if deal_share < 0.42 else 8
    if rival in mult and rival_cut:
        discounts[rival] = max(discounts[rival], min(10, max(3, rival_cut // 2)))
    if deal_share > 0.48 and day <= holiday:
        discounts["snack"] = max(discounts["snack"], 4)

    gift_boxes = _nonneg(stock.get("gift_boxes"))
    raw = _nonneg(stock.get("raw_units"))
    shells = _nonneg(stock.get("shells"))
    if day <= holiday and gift_boxes > max(100, g_daily * 5):
        mult["gift"] = min(mult["gift"], 97)
        discounts["gift"] = max(discounts["gift"], 4)
    if day > holiday:
        feature = "snack"
        mult["gift"] = 96
        if gift_boxes > max(35, int(g_daily * 5)):
            mult["gift"] = 92
            discounts["gift"] = max(discounts["gift"], 8)
        if day >= 31:
            discounts["snack"] = max(discounts["snack"], 4)
            discounts["family"] = max(discounts["family"], 5)
    elif day >= 8 or pipe_index >= 45:
        feature = "gift"
    else:
        feature = "snack"
        # Family packs use more raw per order but generally earn more gross
        # contribution; feature them when receipts show a healthy mix.
        fs = _S["family_sales"]
        ss = _S["snack_sales"]
        if fs is not None and ss is not None and fs > ss * 0.42:
            feature = "family"

    prices = {k: _price(bases[k], mult[k]) for k in bases}
    promotions = {k: {"discount_pct": int(v), "audience": "all"}
                  for k, v in discounts.items() if v > 0}
    action = {"prices_fen": prices, "feature": feature,
              "box_run": 0, "delivery": "standard", "survey": False}
    if promotions:
        action["promotions"] = promotions

    # Assembly targets cover several days before the peak and shrink promptly
    # after the deadline, avoiding unrecoverable finished-box inventory.
    capacity = _nonneg(market.get("assembly_capacity"))
    if day <= 7:
        cover = 2.4
    elif day <= 17:
        cover = 3.8
    elif day <= holiday - 5:
        cover = 4.5
    elif day <= holiday:
        cover = 2.0
    elif day <= 32:
        cover = 1.5
    else:
        cover = max(0.8, (42 - day) / 4.0)
    future_gift = max(g_daily, p_panel * (0.85 if day < holiday else 0.35))
    target = int((0.55 * g_daily + 0.45 * future_gift) * cover + 12)
    if day > holiday:
        target = int(g_daily * cover + 5)
    if day <= holiday - 4 and pipe_index >= 65:
        target = int(target * 1.15)
    box_need = max(0, target - gift_boxes)
    box_run = min(box_need, capacity, shells, raw // 5)
    if day == 35:
        box_run = min(box_run, max(0, int(g_daily * 6.5 + 4) - gift_boxes))
    action["box_run"] = int(max(0, box_run))
    if feature == "gift" and gift_boxes + box_run < max(2, int(g_daily * 0.35)):
        action["feature"] = "family" if (_S["family_sales"] or 0) > 0.30 * (_S["snack_sales"] or 1) else "snack"

    # Timed freight is bought three days ahead and used only near the cutoff.
    reserved_freight = _nonneg(obs.get("reserved_freight"))
    standard_days = _nonneg(market.get("standard_days"), 5)
    if reserved_freight and day <= holiday and day >= holiday - 9:
        recent_finance = (obs.get("recent") or {}).get("finance_fen") or {}
        gross_recent = _nonneg(recent_finance.get("gross_fen"))
        refund_recent = _nonneg(recent_finance.get("refund_fen"))
        refund_pressure = gross_recent > 0 and refund_recent * 20 > gross_recent
        arrival = day + standard_days
        if arrival > holiday or (arrival == holiday and refund_pressure):
            action["delivery"] = "express"

    # A few surveys are inexpensive compared with a single assembly mistake.
    if day in (1, 10, 20) and not bool(obs.get("survey_busy")):
        action["survey"] = True

    inbound = obs.get("inbound") or {}
    if not isinstance(inbound, dict): inbound = {}
    incoming = {"raw": 0, "shell": 0, "freight": 0}
    for due, lot in inbound.items():
        if not isinstance(lot, dict): continue
        for key in incoming:
            incoming[key] += _nonneg(lot.get(key))
    remaining = contract.get("remaining_deliveries") or {}
    if not isinstance(remaining, dict): remaining = {}
    remaining_raw = sum(_nonneg(v) for v in remaining.values())

    # Integrated demand estimate. Six-day intention panels are useful for
    # timing, but must not be extrapolated as a full-season sales forecast.
    observed_g = _S["gift_sales"] if _S["gift_sales"] is not None else g_daily
    observed_r = _S["routine_sales"] if _S["routine_sales"] is not None else r_daily
    gift_rate = min(450.0, max(2.0, 0.65 * observed_g + 0.35 * g_daily))
    routine_rate = min(700.0, max(15.0, 0.75 * observed_r + 0.25 * r_daily))
    gift_need = 0.0
    routine_days = 0.0
    for t in range(day, 43):
        if t <= holiday:
            weight = 1.0
        elif t <= 35:
            weight = 0.32
        else:
            weight = 0.18
        gift_need += gift_rate * weight
        routine_days += 1.0 if t <= 35 else 0.70
    gift_need = min(10000.0, gift_need)
    days_left = max(1, 42 - day + 1)
    # A regular order averages about two raw units; postseason sales taper.
    routine_raw_need = routine_rate * routine_days * 1.9
    unboxed_gift_need = max(0.0, gift_need - gift_boxes)
    raw_need = routine_raw_need + unboxed_gift_need * 5.0

    # Wholesale is limited to surplus. Later windows use better information and
    # can liquidate the whole offered lot; early windows retain a safety buffer.
    offer = contract.get("offer")
    if isinstance(offer, dict) and offer:
        offered = _nonneg(offer.get("units"))
        high = _nonneg(offer.get("high_fen"))
        low = _nonneg(offer.get("low_fen"))
        recovery = _nonneg(contract.get("recovery_fen"))
        supply = raw + incoming["raw"] + remaining_raw
        surplus = int(supply - raw_need - max(350, 1.2 * routine_rate))
        fraction = 0.55 if day <= 6 else (0.75 if day <= 13 else 1.0)
        forward = min(offered, max(0, int(surplus * fraction)))
        if day >= 27 and surplus > 0:
            forward = min(offered, max(forward, int(surplus)))
        if forward > 0 and high >= recovery:
            floor = low if low >= recovery else high
            action["forward_units"] = int(forward)
            action["wholesale_floor_fen"] = int(max(0, floor))

    # On day one, assign only part of the post-peak lot. Its information value
    # is low, while pre-holiday lots can earn several times their recovery.
    assignment = contract.get("assignment_offer")
    if day == 1 and isinstance(assignment, dict):
        unit = _nonneg(contract.get("unit_fen"))
        recovery = _nonneg(contract.get("recovery_fen"))
        saving = unit - recovery
        minimum = _nonneg(assignment.get("min_bid_fen"))
        eligible = assignment.get("eligible_lots") or {}
        if not isinstance(eligible, dict):
            eligible = {}
        if saving > minimum + 20 and isinstance(eligible, dict):
            late = _nonneg(eligible.get("29"))
            late_info = market.get("late_panel") or {}
            interviewed = _nonneg(late_info.get("interviewed"))
            tentative = _nonneg(late_info.get("tentative_orders"))
            if interviewed > 0:
                late_share = tentative / float(interviewed)
                if late_share >= 0.55:
                    late = int(late * 0.35)
                elif late_share >= 0.35:
                    late = int(late * 0.70)
            if late > 0:
                band = _nonneg(assignment.get("processor_interest_band"))
                bid = max(minimum, int(saving * (0.20 + 0.025 * band)))
                bid = min(bid, max(minimum, saving - 25))
                cash = _nonneg(obs.get("cash_fen"))
                fixed = _nonneg(assignment.get("fixed_fee_fen"))
                lot_caps = assignment.get("lot_capacity") or {}
                if not isinstance(lot_caps, dict):
                    lot_caps = {}
                lot_cap = lot_caps.get("29", late)
                cap = min(late, _nonneg(lot_cap, late))
                if cash > fixed and cap > 0:
                    bid = min(bid, (cash - fixed) // cap)
                if bid >= minimum and bid > 0 and fixed + bid * cap <= cash:
                    action["assign_lots"] = {"29": late}
                    action["assign_bid_fen"] = int(bid)

    # Cash-capped reserve bids. No speculative raw or packaging is bought when
    # projected contract supply and existing materials already cover demand.
    exchange = market.get("exchange") or {}
    if not isinstance(exchange, dict): exchange = {}
    cash = _nonneg(obs.get("cash_fen"))
    if "assign_lots" in action:
        ao = contract.get("assignment_offer") or {}
        ao_caps = ao.get("lot_capacity") or {}
        if not isinstance(ao_caps, dict):
            ao_caps = {}
        lc = ao_caps.get("29", 0)
        assigned_cap = min(_nonneg(action["assign_lots"].get("29")), _nonneg(lc))
        cash = max(0, cash - _nonneg(ao.get("fixed_fee_fen")) - assigned_cap * _nonneg(action.get("assign_bid_fen")))
    candidates = {}

    # Rolling-horizon packaging coverage. Each auction is independent, so
    # unmet quantities include already-won inbound lots and shrink after wins.
    shell_q = exchange.get("shell") or {}
    shell_due = _nonneg(shell_q.get("due_day"))
    shell_floor = _nonneg(shell_q.get("floor_fen"))
    shell_supply = shells + incoming["shell"]
    assembly_left = max(0.0, unboxed_gift_need)
    shell_short = int(max(0, min(assembly_left, gift_rate * (8.0 if day < holiday else 4.0)) + gift_rate * 1.5 - shell_supply))
    if (shell_short > 0 and shell_due > day and shell_due <= min(35, holiday + 3) and
            _nonneg(shell_q.get("units")) > 0 and shell_floor <= min(1050, max(500, int(prices["gift"] * 0.08)))):
        units = min(_nonneg(shell_q.get("units")), shell_short)
        bid = max(1, int(shell_floor * (1.06 + _S["auction_bias"].get("shell", 0.0))) + 2)
        if bid <= min(1150, max(550, int(prices["gift"] * 0.09))):
            candidates["shell"] = (units, bid)

    # Buy raw only for an operating deficit over the next two weeks, not for
    # a noisy whole-season panel extrapolation. Contract deliveries are safe
    # supply; terminal recovery makes speculative leftovers expensive.
    raw_q = exchange.get("raw") or {}
    raw_due = _nonneg(raw_q.get("due_day"))
    raw_floor = _nonneg(raw_q.get("floor_fen"))
    raw_supply = raw + incoming["raw"] + remaining_raw
    horizon = 12 if day <= 20 else 9
    near_need = routine_rate * horizon * 1.9 + max(0.0, gift_rate * min(horizon, holiday-day+1) - gift_boxes) * 5.0
    raw_short = int(max(0, near_need + 2 * routine_rate - raw_supply))
    unit_contract = _nonneg(contract.get("unit_fen"), 800)
    # Maximum extra raw bid supported by routine retail economics. Snack and
    # family contributions per raw unit are far above normal auction floors;
    # the cap still tightens automatically for unusually low list prices.
    snack_net = prices["snack"] * 0.90 - 460 - 100
    family_net = (prices["family"] * 0.90 - 460 - 100) / 3.0
    retail_raw_value = min(snack_net, family_net)
    raw_ceiling = max(500, min(1450, int(retail_raw_value * 0.55)))
    # A late arriving lot cannot rescue pre-holiday gift stockouts. Buy it
    # only for a measured routine deficit, never for the whole gift shortfall.
    if raw_due > holiday:
        raw_short = int(max(0, routine_rate * min(12, 43-raw_due) * 1.9 - raw - incoming["raw"]))
        raw_short = min(raw_short, int(routine_rate * 4.0))
    else:
        convertible = max(0, shell_supply - gift_boxes) * 5
        gift_part = min(raw_short, int(max(0, near_need - routine_rate * horizon * 1.9)))
        raw_short = max(0, min(raw_short, int(routine_rate * horizon * 1.9 + min(gift_part, convertible))))
    if (raw_short > 0 and raw_due > day and raw_due <= 36 and
            _nonneg(raw_q.get("units")) > 0 and raw_floor <= raw_ceiling):
        units = min(_nonneg(raw_q.get("units")), raw_short)
        premium = 1.09 if market.get("raw_dispatch_status") == "tight" else 1.04
        bid = max(1, int(raw_floor * (premium + _S["auction_bias"].get("raw", 0.0))) + 2)
        if bid <= raw_ceiling + 80:
            candidates["raw"] = (units, bid)

    freight_q = exchange.get("freight") or {}
    freight_due = _nonneg(freight_q.get("due_day"))
    freight_floor = _nonneg(freight_q.get("floor_fen"))
    if (holiday - 10 <= freight_due <= holiday and day < freight_due and
            freight_due + standard_days > holiday and
            _nonneg(freight_q.get("units")) > 0 and freight_floor <= 650):
        units = min(_nonneg(freight_q.get("units")), max(0, int(gift_rate * 0.60 + 1) - incoming["freight"]))
        bid = max(1, int(freight_floor * (1.06 + _S["auction_bias"].get("freight", 0.0))) + 2)
        if bid <= 720:
            candidates["freight"] = (units, bid)

    reserve = {}
    priority = []
    for key in ("shell", "raw", "freight"):
        if key not in candidates: continue
        units, bid = candidates[key]
        units = min(units, cash // bid) if bid > 0 else 0
        if units > 0:
            reserve[key] = {"units": int(units), "bid_fen": int(bid)}
            priority.append(key)
            cash -= units * bid
    if reserve:
        action["reserve"] = reserve
        action["reserve_priority"] = priority

    if day == 35:
        # The final-week plan is explicit so the store never falls back to an
        # unsuitable gift-focused shelf after decisions end.
        routine_left = max(1.0, r_daily)
        raw_pressure = raw > routine_left * 22.0
        post_prices = {"snack": _price(bases["snack"], 98 if raw_pressure else 100),
                       "family": _price(bases["family"], 98 if raw_pressure else 100),
                       "gift": _price(bases["gift"], 96 if gift_boxes < g_daily * 5 else 90)}
        post_promos = {}
        if raw_pressure:
            post_promos["snack"] = {"discount_pct": 3, "audience": "all"}
            post_promos["family"] = {"discount_pct": 3, "audience": "all"}
        if gift_boxes > g_daily * 2:
            post_promos["gift"] = {"discount_pct": 8, "audience": "all"}
        action["postseason"] = {"prices_fen": post_prices, "promotions": post_promos}

    _S["last_reserve"] = action.get("reserve", {})
    _S["last_day"] = day
    _S["last_index"] = {"gift": gift_index, "routine": routine_index}
    _S["last_prices"] = prices
    return action
