# -*- coding: utf-8 -*-
"""Adaptive strategy for the nuts gift shop (35-day season, 24k households)."""

STD_PRICE = {"snack": 2590, "family": 5990, "gift": 10900}

_S = {"burn": None, "gift": None, "orders": None, "rev": None, "last_day": -1}


def _g(o, *ks, **kw):
    d = kw.get("default", 0)
    cur = o
    for k in ks:
        if not isinstance(cur, dict):
            return d
        cur = cur.get(k)
        if cur is None:
            return d
    return cur


def _ema(old, x, a=0.35):
    if old is None:
        return float(x)
    return (1.0 - a) * old + a * float(x)


def decide(observation):
    try:
        return _decide(observation or {})
    except Exception:
        return {}


def _decide(obs):
    day = int(_g(obs, "day", default=1) or 1)
    rounds = int(_g(obs, "rounds", default=35) or 35)
    market = _g(obs, "market", default={}) or {}
    contract = _g(obs, "contract", default={}) or {}
    recent = _g(obs, "recent", default={}) or {}
    holiday = int(_g(market, "holiday_delivery_day", default=28) or 28)
    std_days = int(_g(market, "standard_days", default=4) or 4)
    cash = int(_g(obs, "cash_fen", default=0) or 0)
    reserved = int(_g(obs, "reserved_freight", default=0) or 0)
    stock = _g(obs, "stock", default={}) or {}
    raw = int(_g(stock, "raw_units", default=0) or 0)
    boxes = int(_g(stock, "gift_boxes", default=0) or 0)
    shells = int(_g(stock, "shells", default=0) or 0)

    # ---------- learn from yesterday's receipt ----------
    rday = int(_g(recent, "day", default=-1))
    if rday == day - 1 and _S["last_day"] != day:
        orders = _g(recent, "orders", default={}) or {}
        osn = int(_g(orders, "snack", default=0) or 0)
        ofam = int(_g(orders, "family", default=0) or 0)
        ogft = int(_g(orders, "gift", default=0) or 0)
        burn = osn + 3 * ofam + 5 * ogft
        _S["burn"] = _ema(_S["burn"], burn)
        _S["gift"] = _ema(_S["gift"], ogft)
        _S["orders"] = _ema(_S["orders"], osn + ofam + ogft)
        gross = int(_g(recent, "finance_fen", "gross_fen", default=0) or 0)
        if burn > 0 and gross > 0:
            _S["rev"] = _ema(_S["rev"], gross / float(burn), 0.3)
    _S["last_day"] = day

    # ---------- supply ----------
    pend_raw = 0
    rd = _g(contract, "remaining_deliveries", default={}) or {}
    if isinstance(rd, dict):
        for k, v in rd.items():
            try:
                if int(k) >= day:
                    pend_raw += int(v)
            except Exception:
                pass
    inb_raw = 0
    inb_shell = 0
    inb = _g(obs, "inbound", default={}) or {}
    if isinstance(inb, dict):
        for k, v in inb.items():
            try:
                if int(k) >= day:
                    inb_raw += int(_g(v, "raw", default=0) or 0)
                    inb_shell += int(_g(v, "shell", default=0) or 0)
            except Exception:
                pass
    total_raw = raw + pend_raw + inb_raw

    # ---------- demand projection ----------
    gi = int(_g(market, "gift_interest_index", default=0) or 0)
    gpi = int(_g(market, "gift_pipeline_index", default=0) or 0)
    rpi = int(_g(market, "routine_pipeline_index", default=0) or 0)
    if _S["gift"] is None:
        exp_gift = gi * 1.2 + gpi * 0.5
    else:
        exp_gift = _S["gift"]
        if gpi > 0:
            exp_gift = max(exp_gift, 0.55 * exp_gift + 0.45 * gpi * 0.9)
    exp_gift = max(0.0, exp_gift)
    if _S["burn"] is None:
        exp_burn = rpi * 2.5 + exp_gift * 5.0
    else:
        exp_burn = _S["burn"]
    exp_burn = max(1.0, exp_burn)
    rev = _S["rev"] if _S["rev"] else 2200.0
    remain = max(1, 43 - day)
    proj = exp_burn * remain
    coverage = total_raw / max(1.0, proj)

    # gift selling status
    gdl = max(0, holiday - std_days - day + 1)          # days left to sell gift via standard
    blocked = (gdl <= 0 and day <= holiday)             # standard cannot arrive by deadline
    clearance = (day > holiday)                         # after deadline: clear leftover boxes
    can_express = (reserved > 0 and blocked and day <= holiday - 1 and boxes > 0)

    # ---------- prices ----------
    if coverage > 1.6:
        m = 0.86
    elif coverage > 1.3:
        m = 0.90
    elif coverage > 1.0:
        m = 0.96
    elif coverage > 0.8:
        m = 1.0
    elif coverage > 0.6:
        m = 1.08
    else:
        m = 1.18
    mult = {"snack": m, "family": m, "gift": m}
    gift_promo = 0
    if clearance:
        if boxes > 150:
            mult["gift"] = 0.60
            gift_promo = 20
        elif boxes > 40:
            mult["gift"] = 0.70
            gift_promo = 14
        elif boxes > 0:
            mult["gift"] = 0.85
            gift_promo = 8
        else:
            mult["gift"] = 1.30
    elif blocked and not can_express:
        mult["gift"] = 1.15
    else:
        if gdl > 0:
            need = max(1.0, exp_gift * min(gdl, 8))
            bc = boxes / need
            if bc > 2.0:
                mult["gift"] *= 0.85
                gift_promo = 10
            elif bc > 1.4:
                mult["gift"] *= 0.93
            elif bc < 0.5:
                mult["gift"] *= 1.15
    prices = {k: max(100, int(STD_PRICE[k] * mult[k])) for k in ("snack", "family", "gift")}
    action = {"prices_fen": prices}

    # ---------- feature ----------
    if (clearance or gdl > 0 or can_express) and boxes > 0 and mult["gift"] < 3.0:
        action["feature"] = "gift"
    elif coverage > 1.2:
        action["feature"] = "family"
    else:
        action["feature"] = "snack"

    # ---------- promotions ----------
    promos = {}
    if coverage > 1.6:
        promos["snack"] = {"discount_pct": 15}
        promos["family"] = {"discount_pct": 15}
    elif coverage > 1.3:
        promos["snack"] = {"discount_pct": 10}
        promos["family"] = {"discount_pct": 10}
    if gift_promo > 0:
        promos["gift"] = {"discount_pct": gift_promo}
    if promos:
        action["promotions"] = promos

    # ---------- packing ----------
    cap = int(_g(market, "assembly_capacity", default=0) or 0)
    peg = max(exp_gift, gpi * 0.30, gi * 0.25)
    if gdl >= 2 and cap > 0 and shells > 0 and peg >= 2.0:
        need = peg * min(gdl, 6) * 1.15 - boxes
        season_need = peg * gdl * 1.2 - boxes
        pack = int(min(need, season_need))
        pack = min(pack, shells, cap)
        routine_keep = max(0.0, exp_burn - 5.0 * exp_gift) * 2.0
        avail = raw - routine_keep
        pack = min(pack, int(avail // 5)) if avail >= 5 else 0
        if pack > 0:
            action["box_run"] = int(pack)

    # ---------- delivery ----------
    if can_express:
        action["delivery"] = "express"

    # ---------- wholesale forwarding ----------
    offer = _g(contract, "offer", default=None)
    if isinstance(offer, dict) and offer:
        ou = int(_g(offer, "units", default=0) or 0)
        hi = int(_g(offer, "high_fen", default=0) or 0)
        lo = int(_g(offer, "low_fen", default=0) or 0)
        rec = int(_g(contract, "recovery_fen", default=0) or 0)
        net_retail = rev * 0.92 - 260.0
        fwd = 0
        floor = 0
        if ou > 0:
            if lo > 0 and lo >= net_retail and lo >= rec:
                fwd = ou
                floor = lo
            else:
                excess = total_raw - proj * 1.15
                fwd = int(min(ou, max(0, excess)))
                if lo > rec:
                    floor = lo
                elif hi > rec:
                    floor = hi
            if fwd > 0 and floor > 0:
                action["forward_units"] = int(fwd)
                action["wholesale_floor_fen"] = int(floor)

    budget = float(cash)

    # ---------- day-1 contract assignment (drop surplus, latest lots first) ----------
    if day == 1:
        ao = _g(contract, "assignment_offer", default=None)
        if isinstance(ao, dict) and ao:
            minb = int(_g(ao, "min_bid_fen", default=0) or 0)
            fixed = int(_g(ao, "fixed_fee_fen", default=0) or 0)
            band = int(_g(ao, "processor_interest_band", default=0) or 0)
            unit = int(_g(contract, "unit_fen", default=0) or 0)
            rec = int(_g(contract, "recovery_fen", default=0) or 0)
            elig = _g(ao, "eligible_lots", default={}) or {}
            lotcap = _g(ao, "lot_capacity", default={}) or {}
            capt = int(_g(ao, "capacity", default=0) or 0)
            gain = unit - rec
            bid = minb + max(5, band * 30)
            if gain > 120 and bid < gain * 0.7:
                keep = proj * 1.35 + 1500.0
                rem = total_raw - keep
                lots = {}
                if isinstance(elig, dict):
                    for lk in sorted(elig.keys(), key=lambda x: -int(x)):
                        if rem <= 0:
                            break
                        el = int(_g(elig, lk, default=0) or 0)
                        lc = int(_g(lotcap, lk, default=0) or 0)
                        lim = min(el, lc) if lc > 0 else el
                        take = int(min(lim, max(0, rem)))
                        if take > 0:
                            lots[lk] = take
                            rem -= take
                req = sum(lots.values())
                if req > 0:
                    maxacc = min(req, capt) if capt > 0 else req
                    worst = fixed + bid * maxacc
                    if worst <= budget - 3000000:
                        action["assign_lots"] = lots
                        action["assign_bid_fen"] = int(bid)
                        budget -= worst

    # ---------- procurement ----------
    ex = _g(market, "exchange", default={}) or {}
    reserve = {}
    # express freight slots for the blocked pre-deadline window
    ef = _g(ex, "freight", default=None)
    if isinstance(ef, dict):
        units = int(_g(ef, "units", default=0) or 0)
        fl = int(_g(ef, "floor_fen", default=0) or 0)
        due = int(_g(ef, "due_day", default=99) or 99)
        if (units > 0 and 0 <= fl < 3000
                and holiday - std_days < due <= holiday - 1 and day <= holiday - std_days):
            want = int(min(units, max(3, int(max(exp_gift, gpi * 0.3) * 1.4))))
            bidp = int(fl * 1.15) + 1
            afford = int(budget // (bidp)) if bidp > 0 else 0
            want = min(want, afford)
            if want > 0:
                reserve["freight"] = {"units": int(want), "bid_fen": int(bidp)}
                budget -= want * bidp
    # shells for gift season
    es = _g(ex, "shell", default=None)
    if isinstance(es, dict):
        units = int(_g(es, "units", default=0) or 0)
        fl = int(_g(es, "floor_fen", default=0) or 0)
        due = int(_g(es, "due_day", default=99) or 99)
        if units > 0 and gdl > 0 and due <= holiday - std_days - 1 and 0 <= fl < 2600:
            season_gift = max(exp_gift, gpi * 0.3) * gdl * 1.1
            short = season_gift - (boxes + shells + inb_shell)
            if short > 40:
                want = int(min(units, short))
                bidp = int(fl * 1.12) + 1
                afford = int(budget // bidp) if bidp > 0 else 0
                want = min(want, afford)
                if want > 0:
                    reserve["shell"] = {"units": int(want), "bid_fen": int(bidp)}
                    budget -= want * bidp
    # raw nuts (opportunistic, only when cheap vs retail value)
    er = _g(ex, "raw", default=None)
    if isinstance(er, dict):
        units = int(_g(er, "units", default=0) or 0)
        fl = int(_g(er, "floor_fen", default=0) or 0)
        due = int(_g(er, "due_day", default=99) or 99)
        deficit = proj * 1.1 - total_raw
        if units > 0 and due <= 36 and deficit > 300 and 0 <= fl < rev * 0.62:
            want = int(min(deficit, units))
            if day <= 2:
                want = min(want, 4000)
            afford = int(budget // (fl + 1)) if fl + 1 > 0 else 0
            want = min(want, afford)
            if want > 0:
                reserve["raw"] = {"units": int(want), "bid_fen": int(fl + 1)}
                budget -= want * (fl + 1)
    if reserve:
        action["reserve"] = reserve
        action["reserve_priority"] = [k for k in ("freight", "shell", "raw") if k in reserve]

    # ---------- postseason shelf plan (day 35) ----------
    if day == 35 or (rounds and day == rounds):
        pp = {}
        pg = {}
        for k in ("snack", "family"):
            if coverage > 1.5:
                pp[k] = int(STD_PRICE[k] * 0.84)
                pg[k] = {"discount_pct": 15}
            elif coverage > 1.15:
                pp[k] = int(STD_PRICE[k] * 0.90)
                pg[k] = {"discount_pct": 10}
            elif coverage > 0.85:
                pp[k] = int(STD_PRICE[k] * 0.96)
            else:
                pp[k] = int(STD_PRICE[k] * 1.05)
        if boxes > 0:
            if boxes > 100:
                pp["gift"] = int(STD_PRICE["gift"] * 0.60)
                pg["gift"] = {"discount_pct": 20}
            else:
                pp["gift"] = int(STD_PRICE["gift"] * 0.72)
                pg["gift"] = {"discount_pct": 12}
        else:
            pp["gift"] = int(STD_PRICE["gift"] * 1.30)
        post = {"prices_fen": pp}
        if pg:
            post["promotions"] = pg
        action["postseason"] = post

    return action
