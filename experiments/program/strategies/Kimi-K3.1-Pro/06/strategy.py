"""Adaptive, inventory-aware policy for the six-week footwear shop.
Only the Python standard library is used.  All learning is in memory.
"""

_SEG = ("stand", "walk", "office")
_SHOE = ("flex", "support")
_PAGE = ("look", "fit", "test")
_PRICE = {"flex": 29900, "support": 36900}
_COST = {"flex": 12600, "support": 16800}
_state = {"last_day": 0, "history": [], "actions": [], "research_days": []}


def _num(x, default=0):
    try:
        if isinstance(x, bool):
            return default
        return int(x)
    except (TypeError, ValueError, OverflowError):
        return default


def _map(x):
    return x if isinstance(x, dict) else {}


def _sizes(x):
    return _map(x)


def _stock_total(obs, shoe=None):
    stock = _map(obs.get("stock"))
    shoes = (shoe,) if shoe in _SHOE else _SHOE
    return sum(max(0, _num(_sizes(stock.get(s)).get(str(z))))
               for s in shoes for z in range(36, 44))


def _reset():
    _state["last_day"] = 0
    _state["history"] = []
    _state["actions"] = []
    _state["research_days"] = []


def _record(obs, day):
    """Join yesterday's receipts to the action which generated them."""
    recent = _map(obs.get("recent"))
    if not recent or not _state["actions"]:
        return
    action = _state["actions"][-1]
    disc = _map(obs.get("discovery"))
    last = _map(disc.get("last_market"))
    orders_by_segment = _map(last.get("store_orders"))
    entries = _num(recent.get("store_entries"))
    orders = _num(recent.get("gross_orders"))
    fin = _map(recent.get("finance_fen"))
    row = {
        "day": day - 1, "action": action, "entries": entries,
        "orders": orders, "kept": _num(recent.get("kept")),
        "refunds": _num(recent.get("refunds")),
        "exchanges": _num(recent.get("exchanges")),
        "gross": _num(fin.get("gross_fen")),
        "visit": _num(fin.get("visit_fen")),
        "paid_visits": _num(_map(last.get("brand")).get(action.get("audience"))),
        "rival_visits": _num(_map(last.get("other")).get(action.get("audience"))),
        "pool_visits": _num(_map(last.get("pool")).get(action.get("audience"))),
        "seg_orders": {s: _num(orders_by_segment.get(s)) for s in _SEG},
        "reasons": {k: _num(_map(recent.get("reasons")).get(k))
                    for k in ("size", "width", "use", "change")},
        "fittings": recent.get("fittings") if isinstance(recent.get("fittings"), list) else [],
        "agency": _map(recent.get("agency_award")),
        "unused": _num(_map(recent.get("service_slots")).get("unused_slots")),
    }
    _state["history"].append(row)
    if len(_state["history"]) > 50:
        del _state["history"][0]


def _segment_scores(obs):
    market = _map(obs.get("market"))
    channel = _map(obs.get("channel"))
    disc = _map(obs.get("discovery"))
    heat = _map(market.get("segment_heat"))
    enq = _map(channel.get("enquiries"))
    intent = _map(disc.get("intent_index"))
    result = {}
    cycle = _map(obs.get("category_cycle"))
    cycle_factor = max(.65, min(1.45, _num(cycle.get("index"), 100) / 100.0)) if cycle else 1.0
    for seg in _SEG:
        h = max(20, _num(heat.get(seg), 100))
        e = max(0, _num(enq.get(seg)))
        it = max(20, _num(intent.get(seg), 100))
        result[seg] = (e + 5.0) * (h / 100.0) ** .30 * (it / 100.0) ** .65 * cycle_factor
        focused = [r for r in _state["history"] if r["action"].get("audience") == seg]
        entries = sum(max(0, r["entries"]) for r in focused)
        orders = sum(max(0, r["seg_orders"].get(seg)) for r in focused)
        if focused:
            # store_orders attributes natural, referral and paid orders by the
            # customer's segment.  Conversion on promoted days is therefore a
            # much better signal than absolute orders (which mechanically favor
            # whichever audience has historically been promoted).
            conv = (orders + 6.0) / (entries + 75.0)
            public_rate = .065 + .00045 * max(0, it - 80)
            weight = min(.82, entries / 220.0)
            rate = weight * conv + (1.0 - weight) * public_rate
            result[seg] *= rate / .08
            if entries < 120 and _state["last_day"] < 24:
                result[seg] *= 1.0 + .10 * (120.0 - entries) / 120.0
        else:
            result[seg] *= 1.12
    return result
def _conversion(key=None, value=None, rows=None, prior=80.0):
    rows = _state["history"] if rows is None else rows
    selected = [r for r in rows if key is None or r["action"].get(key) == value]
    entries = sum(max(0, r["entries"]) for r in selected)
    orders = sum(max(0, r["orders"]) for r in selected)
    return min(.38, (orders + 8.0) / (entries + prior)), entries, orders


def _recovery(obs, shoe):
    season = _map(obs.get("season"))
    preferred = _sizes(_map(season.get("tradein_fen")).get(shoe))
    excess = _sizes(_map(season.get("excess_tradein_fen")).get(shoe))
    capacities = _sizes(_map(season.get("tradein_capacity")).get(shoe))
    stock = _sizes(_map(obs.get("stock")).get(shoe))
    total = 0
    amount = 0
    fallback = []
    for z in range(36, 44):
        k = str(z)
        n = max(0, _num(stock.get(k)))
        hi = _num(preferred.get(k), _num(excess.get(k), int(_COST[shoe] * .55)))
        lo = _num(excess.get(k), hi)
        if hi > 0:
            fallback.append(hi)
        cap = max(0, _num(capacities.get(k)))
        preferred_n = min(n, cap)
        total += n
        amount += preferred_n * hi + (n - preferred_n) * lo
    if total:
        return amount / total
    return sum(fallback) / len(fallback) if fallback else _COST[shoe] * .55
def _unit_value(obs, shoe, stats, coupon=0, existing=True):
    price = _PRICE[shoe] - coupon * 100
    st = stats[shoe]
    keep = min(.95, max(.10, st["keep"]))
    recovery = _recovery(obs, shoe) if existing else _COST[shoe] + 650
    # For committed inventory, a sale displaces clearance recovery rather than
    # creating a new procurement obligation.  Blend in replacement cost when
    # stock is scarce, since then a sale may require a future replenishment.
    if existing:
        scarcity = max(0.0, min(1.0, 1.0 - _stock_total(obs, shoe) / 140.0))
        recovery = recovery * (1.0 - scarcity) + (_COST[shoe] + 650.0) * scarcity
    return (keep * (price * .95 - recovery) - 850.0
            - (1.0 - keep) * 1100.0 - st["size"] * 1400.0) / 100.0


def _product_stats():
    """Observed eventual outcomes, deliberately shrunk toward healthy priors."""
    out = {}
    for shoe in _SHOE:
        attempts = final = kept = size = bad = 0
        for row in _state["history"]:
            recency = .5 if row["day"] < _state["last_day"] - 20 else 1.0
            for f in row["fittings"]:
                if not isinstance(f, dict) or f.get("shoe") != shoe:
                    continue
                p = max(0, _num(f.get("pairs"))) * recency
                outcome = f.get("outcome")
                attempts += p
                if f.get("reason") == "size":
                    size += p
                # An exchange is an intermediate event; counting it again as a
                # final return would double count the same original order.
                if outcome in ("kept", "refunded"):
                    final += p
                    if outcome == "kept":
                        kept += p
                    else:
                        bad += p
        out[shoe] = {"n": final, "keep": (kept + 70.0) / (final + 100.0),
                     "size": (size + 18.0) / (attempts + 100.0),
                     "bad": (bad + 30.0) / (final + 100.0)}
    return out


def _choose_shoe(obs, seg, stats):
    best = None
    for shoe in _SHOE:
        available = _stock_total(obs, shoe)
        if available <= 0:
            continue
        conv, entries, orders = _conversion("shoe", shoe, prior=110.0)
        value = _unit_value(obs, shoe, stats)
        fit = 1.0
        if seg == "stand":
            fit = 1.08 if shoe == "support" else .98
        elif seg == "walk":
            fit = 1.04 if shoe == "flex" else 1.0
        else:
            fit = 1.03 if shoe == "flex" else 1.0
        coverage = min(1.0, available / 45.0)
        score = conv * value * fit * (.80 + .20 * coverage)
        # Small uncertainty bonus early, not enough to override a stockout.
        if entries < 180:
            score *= 1.0 + .06 * (180.0 - entries) / 180.0
        if best is None or score > best[0]:
            best = (score, shoe)
    return best[1] if best else "flex"

def _choose_page(obs, seg, day):
    purposes = _map(_map(obs.get("channel")).get("inquiry_purpose"))
    p = _map(purposes.get(seg))
    sample = max(1, _num(p.get("sample")))
    shares = {
        "fit": _num(p.get("fit_questions")) / sample,
        "test": _num(p.get("wear_questions")) / sample,
        "look": _num(p.get("style_questions")) / sample,
    }
    if day <= 6:
        return ("test", "fit", "look", "fit", "look", "test")[day - 1]
    best = None
    for page in _PAGE:
        conv, entries, orders = _conversion("page", page, prior=65.0)
        # Inquiry topics are a useful prior, while actual conversion gets most
        # of the weight once receipts arrive.
        prior = .065 + .105 * shares[page]
        weight = min(.78, entries / 180.0)
        score = weight * conv + (1.0 - weight) * prior
        if entries < 80 and day < 18:
            score += .006 * (80.0 - entries) / 80.0
        if best is None or score > best[0]:
            best = (score, page)
    return best[1]


def _choose_coupon(obs, day, shoe, stats):
    if day <= 7:
        return 0
    # Controlled small tests before allowing noisy data to select a discount.
    if day in (8, 11):
        return 10
    if day in (9, 12):
        return 20
    if day == 10:
        return 0
    rival_offer = max(0, _num(_map(obs.get("market")).get("rival_offer_yuan")))
    candidates = [0, 10, 20]
    if rival_offer >= 30 or (day >= 34 and _stock_total(obs) > 220):
        candidates.append(30)
    best = None
    for coupon in candidates:
        rows = _state["history"]
        selected = []
        for r in rows:
            c = _num(r["action"].get("coupon_yuan"))
            bucket = 0 if c == 0 else (10 if c <= 15 else (20 if c <= 25 else 30))
            if bucket == coupon:
                selected.append(r)
        conv, entries, orders = _conversion(rows=selected, prior=100.0)
        value = _unit_value(obs, shoe, stats, coupon)
        score = conv * value
        # Continue only very cheap exploration of untested discount levels.
        if day < 22 and entries < 100:
            score *= 1.025
        if best is None or score > best[0]:
            best = (score, coupon)
    return best[1] if best and best[0] > 0 else 0

def _restock(obs, day, shoe, seg):
    if day > 42:
        return None
    # If the alternate shoe is nearly unavailable, restoring a size there can
    # be more useful than topping up an already healthy primary display.
    other = "support" if shoe == "flex" else "flex"
    if _stock_total(obs, other) < 8 and _stock_total(obs, shoe) > 24:
        shoe = other
    supply = _map(obs.get("supply"))
    stock = _map(obs.get("stock"))
    season = _map(obs.get("season"))
    trade = _sizes(_map(season.get("tradein_fen")).get(shoe))
    excess = _sizes(_map(season.get("excess_tradein_fen")).get(shoe))
    cap = _sizes(_map(season.get("tradein_capacity")).get(shoe))
    committed = _sizes(_map(season.get("committed_regular")).get(shoe))
    recent_rows = _state["history"][-12:]
    demand = 0.0
    count = 0
    for row in recent_rows:
        if row["action"].get("shoe") == shoe:
            demand += row["orders"]
            count += 1
    daily = demand / count if count else _stock_total(obs, shoe) / 170.0 + 0.5
    remaining = max(0, 49 - (day + 3))
    factor = min(12.0, 4.0 + remaining * 0.25)
    # Infer size mix from both originally tried and replacement sizes.  The
    # prior prevents a handful of fittings from eliminating an extreme size.
    prior_mix = {36: .55, 37: .9, 38: 1.25, 39: 1.35,
                 40: 1.2, 41: .95, 42: .7, 43: .45}
    actual = {z: 0.0 for z in range(36, 44)}
    for row in _state["history"]:
        for f in row["fittings"]:
            if not isinstance(f, dict) or f.get("shoe") != shoe:
                continue
            p = max(0, _num(f.get("pairs")))
            z = _num(f.get("size"))
            if z in actual:
                actual[z] += p
            sent = _num(f.get("sent_size"))
            if sent in actual:
                actual[sent] += .5 * p
    total_actual = sum(actual.values())
    mix_weight = min(.75, total_actual / 100.0)
    weights = {}
    for z in range(36, 44):
        observed_mix = actual[z] / total_actual * 7.35 if total_actual else prior_mix[z]
        weights[z] = (1.0 - mix_weight) * prior_mix[z] + mix_weight * observed_mix
    candidates = []
    for z in range(36, 44):
        k = str(z)
        have = max(0, _num(_sizes(stock.get(shoe)).get(k)))
        sup = max(0, _num(_sizes(supply.get(shoe)).get(k)))
        if sup <= 0:
            continue
        target = max(.7, daily * factor * weights[z] / 7.35)
        # A fast order arrives on day+3.  Credit contracted regular deliveries
        # expected during its coverage window, avoiding duplicate size stock.
        regular_credit = 0.0
        total_contract = max(0, _num(committed.get(k)))
        for arrival in (8, 15, 22, 29, 36):
            if day + 3 <= arrival <= day + factor:
                regular_credit += total_contract / 5.0
        need = max(0, int(target - regular_credit + .8) - have)
        if have == 0 and daily > .4:
            need = max(need, min(2 if day > 35 else 4, sup))
        if need <= 0:
            continue
        preferred = _num(trade.get(k), _num(excess.get(k), 6000))
        excess_value = _num(excess.get(k), preferred)
        capacity = max(0, _num(cap.get(k)))
        # Recovery on the marginal pair, including pairs beyond preferred cap.
        value = preferred if have < capacity else excess_value
        recover = value / max(1.0, _COST[shoe] + 650.0)
        if recover < .24 and day > 18:
            continue
        urgency = (target - have) / max(1.0, target) + .08 * weights[z]
        if have == 0:
            urgency += 1.0
        if day > 32:
            # Only true shortages are worth rushing in the final selling week.
            if have > max(1, daily * 2.0):
                continue
            urgency -= .25
        candidates.append((urgency, z, min(sup, need, 24)))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    _, z, pairs = candidates[0]
    return {"shoe": shoe, "size": z, "pairs": int(pairs)} if pairs >= 1 else None

def _media(obs, day, seg, stats, shoe):
    if day > 42:
        return 0, 0
    disc = _map(obs.get("discovery"))
    floor = max(0, _num(_map(disc.get("floor_yuan")).get(seg)))
    wallet = max(0, _num(disc.get("wallet_fen"), 28000000))
    if floor <= 0 or wallet < floor * 100:
        return 0, 0
    value = max(0.0, _unit_value(obs, shoe, stats))
    same = [r for r in _state["history"] if r["action"].get("audience") == seg
            and _num(r["action"].get("visit_bid_yuan")) > 0]
    paid_rows = [r for r in same if r["paid_visits"] > 0]
    organic = [r for r in _state["history"]
               if r["action"].get("audience") == seg and r["paid_visits"] == 0]
    base_conv = _conversion(rows=organic, prior=70.0)[0]
    conv = .085
    visits = sum(r["paid_visits"] for r in paid_rows)
    if paid_rows:
        incremental = 0.0
        for r in paid_rows:
            n = r["paid_visits"]
            organic_entries = max(0, r["entries"] - n)
            incremental += r["orders"] - organic_entries * base_conv
        conv = min(.24, max(.008, (max(0.0, incremental) + 3.4) / (visits + 40.0)))
    allowable = value * conv
    ceiling = int(allowable * .86)
    exploring = day <= 6 or (not paid_rows and day <= 12)
    bid = min(floor + 1, ceiling)
    if exploring and floor <= 42:
        bid = floor + 1
        ceiling = max(ceiling, bid)
    elif ceiling >= floor:
        bid = max(floor + 1, min(ceiling, int(floor * 1.08)))
    # A lost competitive auction is information.  Walk bids upward gradually,
    # never beyond the measured per-order contribution ceiling.
    if same:
        last = same[-1]
        old = _num(last["action"].get("visit_bid_yuan"))
        if last["paid_visits"] == 0 and last["rival_visits"] > 0:
            raised = old + max(2, old // 5)
            if ceiling >= raised or (exploring and raised <= 44):
                bid = max(bid, raised)
    if bid < floor or bid <= 0:
        return 0, 0
    cap = min(1600 if day <= 7 else 3200, int(wallet / 100 * .055))
    if exploring and allowable < floor:
        cap = min(cap, 350)
    if visits >= 150 and conv <= .012:
        return 0, 0
    if visits > 100 and conv < .035:
        cap = min(cap, 450)
    if day > 38:
        cap = int(cap * .85)
    if cap < bid:
        return 0, 0
    return int(bid), int(cap)

def _agency(obs, day, aftercare):
    if day > 42:
        return 0, 0
    channel = _map(obs.get("channel"))
    tomorrow = _map(channel.get("tomorrow_agency"))
    pool = max(0, _num(tomorrow.get("pool_slots")))
    floor = max(0, _num(tomorrow.get("min_yuan_per_slot")))
    permanent = max(0, _num(channel.get("permanent_slots")))
    rows = _state["history"][-5:]
    expected_consult = (sum(r["entries"] for r in rows) / len(rows) * .10) if rows else 3.0
    expected_due = aftercare
    if rows:
        expected_due = max(aftercare, sum(r["orders"] for r in rows) / len(rows) * .65)
    desired = int(expected_due * .32 + expected_consult + 2)
    if rows:
        unused = sum(r.get("unused", 0) for r in rows) / len(rows)
        if unused >= 2:
            desired -= int(unused * .65)
    shortage = max(0, desired - permanent)
    if shortage <= 0 or pool <= 0:
        return 0, 0
    slots = min(pool, shortage, 6 if day < 30 else 4)
    bid = min(floor + 1, 36)
    award = _map(_map(obs.get("recent")).get("agency_award"))
    if award and _num(award.get("requested")) > 0 and _num(award.get("own")) == 0:
        # Raise after a loss, but do not buy labor at an implausible price.
        old_action = _state["actions"][-1] if _state["actions"] else {}
        old = max(floor, _num(old_action.get("agency_bid_yuan")))
        bid = min(42, max(bid, old + 3))
    if slots <= 0 or bid < floor:
        return 0, 0
    return int(slots), int(bid)

def decide(observation):
    """Return one valid Action dictionary for the current opening report."""
    try:
        obs = observation if isinstance(observation, dict) else {}
        day = max(1, min(42, _num(obs.get("day"), _num(obs.get("round"), 1))))
        if day <= _state["last_day"] or (day == 1 and _state["last_day"]):
            _reset()
        _record(obs, day)
        _state["last_day"] = day

        stats = _product_stats()
        scores = _segment_scores(obs)
        seg = max(_SEG, key=lambda s: scores[s])
        # Initial balanced exploration prevents a single noisy enquiry report from
        # locking the whole season onto one audience.
        if day <= 6 or 13 <= day <= 15:
            seg = _SEG[((day - 1) if day <= 6 else (day - 13)) % 3]
        shoe = _choose_shoe(obs, seg, stats)
        if day <= 6:
            wanted = ("support", "flex", "flex", "flex", "support", "support")[day - 1]
            if _stock_total(obs, wanted) > 0:
                shoe = wanted
        page = _choose_page(obs, seg, day)
        channel = _map(obs.get("channel"))
        aftercare = max(0, _num(channel.get("aftercare_due")))
        permanent = max(0, _num(channel.get("permanent_slots")))
        temp = max(0, _num(channel.get("temp_slots")))
        capacity = permanent + temp
        purposes = _map(channel.get("inquiry_purpose"))
        pp = _map(purposes.get(seg))
        sample = max(1, _num(pp.get("sample")))
        fit_share = _num(pp.get("fit_questions")) / sample
        wide_share = 0.25
        research = _map(obs.get("research"))
        rr = _map(_map(research.get("by_segment")).get(seg))
        if _num(rr.get("sample")) > 0:
            wide_share = _num(rr.get("wide_foot")) / _num(rr.get("sample"))

        guide = "chart"
        if capacity >= 5 and (fit_share >= .32 or wide_share >= .34) and aftercare < capacity * 1.6:
            guide = "consult"
        if capacity <= 2 and aftercare > 0:
            guide = "chart"
        service = "exchange" if _stock_total(obs) > 5 else "refund"
        # Enough reserved capacity for plausible size exchanges; early handover
        # releases unused capacity, whereas late handover makes over-reserving costly.
        if capacity <= 0:
            reserve = 0
        elif aftercare <= 0:
            reserve = 0 if channel.get("late_handover") else 12
        else:
            reserve = min(65, max(12, int(100.0 * (aftercare * stats[shoe]["size"] + 0.5) / capacity)))
            if channel.get("late_handover"):
                reserve = min(reserve, 45)
            else:
                reserve = min(70, reserve + 8)

        coupon = _choose_coupon(obs, day, shoe, stats)

        research_flag = False
        busy = bool(obs.get("research_busy"))
        if not busy and not research and day in (1, 12, 25):
            research_flag = True
        elif not busy and day <= 4 and not _state["research_days"]:
            research_flag = True
        if research_flag:
            _state["research_days"].append(day)

        agency_slots, agency_bid = _agency(obs, day, aftercare)
        visit_bid, visit_cap = _media(obs, day, seg, stats, shoe)
        action = {
            "audience": seg, "shoe": shoe, "page": page, "guide": guide,
            "coupon_yuan": int(coupon), "service": service,
            "exchange_reserve_pct": int(reserve),
            "agency_slots": agency_slots, "agency_bid_yuan": agency_bid,
            "visit_bid_yuan": visit_bid, "visit_cap_yuan": visit_cap,
            "research": bool(research_flag),
        }
        reorder = _restock(obs, day, shoe, seg)
        if reorder:
            action["restock"] = reorder
        _state["actions"].append(action)
        return action
    except Exception:
        # A schema-valid, zero-spend fallback is always preferable to an invalid run.
        return {"audience": "office", "shoe": "flex", "page": "fit",
                "guide": "chart", "coupon_yuan": 0, "service": "refund",
                "exchange_reserve_pct": 30, "agency_slots": 0,
                "agency_bid_yuan": 0, "visit_bid_yuan": 0,
                "visit_cap_yuan": 0, "research": False}
