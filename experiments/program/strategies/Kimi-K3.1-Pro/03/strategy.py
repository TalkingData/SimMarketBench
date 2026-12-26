"""Observation-driven launch policy.  Only the Python standard library is used."""

_CHANNELS = ("review", "video", "search")
_SEGMENTS = ("run", "commute", "gym")
_WINDOWS = {"review": 10, "video": 5, "search": 2}
_BASE_INC = {"review": 0.60, "video": 0.54, "search": 0.27}
_BASE_CONV = {"review": 0.0060, "video": 0.0045, "search": 0.0090}
_state = {}


def _reset():
    global _state
    _state = {"last_day": 0, "hist": [], "study_days": [], "study_mult": {}, "study_keys": set(), "baseline": None, "baseline_samples": [], "experiment_active": None}


def _num(x, default=0):
    try:
        if isinstance(x, bool):
            return int(x)
        return int(x)
    except (TypeError, ValueError, OverflowError):
        return default


def _clip(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _mean(xs, default=0.0):
    return sum(xs) / len(xs) if xs else default


def _ingest(obs):
    """Add the newly visible order-day and maturity receipts to our history."""
    day = _num(obs.get("day", obs.get("round", 1)), 1)
    recent = obs.get("recent") or {}
    h = _state["hist"]
    if recent and len(h) >= day - 1 >= 0:
        prev = h[day - 2]
        if not prev.get("receipt"):
            prev["receipt"] = recent
            bc = recent.get("by_channel") or {}
            prev["media"] = _num(recent.get("media_fen"), 0)
            prev["orders"] = _num(recent.get("orders"), 0)
            for c in _CHANNELS:
                r = bc.get(c) or {}
                prev[c] = {
                    "spend": max(0, _num(r.get("spend_fen"), 0)),
                    "touches": max(0, _num(r.get("touches"), 0)),
                    "first": max(0, _num(r.get("first_touches"), 0)),
                    "repeat": max(0, _num(r.get("repeat_touches"), 0)),
                    "visits": max(0, _num(r.get("detail_visits"), 0)),
                    "orders": max(0, _num(r.get("attributed_orders"), 0)),
                }
    # A day-t order is confirmed on t+5 and appears in the opening t+6 receipt.
    mature_day = day - 6
    if recent and 1 <= mature_day <= len(h):
        e = h[mature_day - 1]
        if not e.get("mature"):
            e["mature"] = {
                "kept": max(0, _num(recent.get("kept_new"), 0)),
                "returns": max(0, _num(recent.get("returns"), 0)),
                "revenue": max(0, _num(recent.get("revenue_fen"), 0)),
            }
    return day


def _panel(market, channel, segment):
    try:
        p = market.get("purchase_panel", {}).get(channel, {}).get(segment, {})
        sample = max(1, _num(p.get("sample"), 48))
        receptive = _clip(_num(p.get("receptive"), 24) / sample, 0.03, 1.0)
        comparers = _clip(_num(p.get("price_comparers"), 24) / sample, 0.0, 1.0)
        return receptive, comparers
    except (AttributeError, TypeError, ZeroDivisionError):
        return 0.5, 0.5


def _segment_scores(market, channel):
    scores = {}
    subs = market.get("substitutes") or {}
    heats = market.get("segment_heat") or {}
    for s in _SEGMENTS:
        receptive, comparers = _panel(market, channel, s)
        heat = _clip(_num(heats.get(s), 100) / 100.0, 0.55, 1.65)
        sub = subs.get(s) or {}
        availability = _clip(_num(sub.get("availability_index"), 100) / 100.0, 0.5, 1.6)
        fit = _clip(_num(sub.get("fit_index"), 100) / 100.0, 0.6, 1.5)
        price = _num(sub.get("median_price_yuan"), 0)
        # Strong substitutes make acquisition a little harder; a price advantage helps.
        competition = _clip(1.0 / (0.75 + 0.25 * availability * fit), 0.72, 1.18)
        price_factor = 1.0
        if price > 0:
            price_factor = _clip((price / 699.0) ** 0.22, 0.82, 1.18)
        intent = 1.0 + (0.16 * comparers if channel == "search" else 0.05 * comparers)
        scores[s] = receptive * heat * competition * price_factor * intent
    return scores


def _best_focus(market, channel, day):
    scores = _segment_scores(market, channel)
    ranked = sorted(_SEGMENTS, key=lambda s: scores[s], reverse=True)
    # When interviews are nearly tied, obtain a second segment observation early.
    if day <= 4 and len(ranked) > 1 and scores[ranked[1]] > 0.90 * scores[ranked[0]]:
        return ranked[(day - 1) % 2]
    return ranked[0]


def _demand_factor(entry):
    m = entry.get("market") or {}
    heats = m.get("segment_heat") or {}
    heat = _mean([_num(heats.get(s), 100) for s in _SEGMENTS], 100) / 100.0
    cyc = entry.get("cycle")
    cycle = _num(cyc.get("index"), 100) / 100.0 if cyc else 1.0
    fest = 1.12 if m.get("festival") else 1.0
    return _clip(heat * _clip(cycle, 0.75, 1.3) * fest, 0.5, 1.8)


def _profit(entry):
    m = entry.get("mature")
    if not m:
        return None
    kept, ret, rev = m["kept"], m["returns"], m["revenue"]
    # COGS and outbound freight apply to every order; returns cost another 18 yuan.
    gross = 0.95 * rev - 31200.0 * kept - 33000.0 * ret
    return gross - entry.get("media", 0)


def _unit_value(current_coupon, landing):
    """Expected pre-media contribution of a gross new order, in fen."""
    samples = []
    for e in _state["hist"]:
        m = e.get("mature")
        if m and m["kept"] + m["returns"] >= 4:
            n = m["kept"] + m["returns"]
            value = (0.95 * m["revenue"] - 31200.0 * m["kept"] - 33000.0 * m["returns"]) / n
            samples.append((value, n))
    if samples:
        # Winsorize one very small/unlucky day and use the most recent 14 matured days.
        samples = samples[-14:]
        vals = [x[0] for x in samples]
        med = sorted(vals)[len(vals) // 2]
        vals = [_clip(x[0], med - 18000, med + 18000) for x in samples]
        old_value = _clip(_mean(vals), -10000, 36000)
        old_coupon = _mean([e.get("action", {}).get("coupon_yuan", 80)
                            for e in _state["hist"] if e.get("mature")][-14:], 80)
        # Move the historical economics to today's price, keeping the observed return rate.
        kept_ratio = 0.88
        k = sum(e["mature"]["kept"] for e in _state["hist"] if e.get("mature"))
        r = sum(e["mature"]["returns"] for e in _state["hist"] if e.get("mature"))
        if k + r > 0:
            kept_ratio = k / (k + r)
        return old_value + kept_ratio * 95.0 * (old_coupon - current_coupon)
    price = 699 - current_coupon
    margin = 0.95 * price * 100.0 - 31200.0
    ret_rate = 0.115 if landing == "fit" else 0.135 if landing == "proof" else 0.15
    return (1.0 - ret_rate) * margin - ret_rate * 33000.0


def _organic_factor(entry):
    a = entry.get("action", {})
    coupon = _clip(_num(a.get("coupon_yuan"), 0), 0, 650)
    # A small price-elasticity correction keeps the no-media baseline comparable.
    elasticity = 0.75
    page = a.get("landing", "proof")
    page_factor = 1.0 if page == "proof" else 1.035 if page == "fit" else 1.02
    return (699.0 / (699.0 - coupon)) ** elasticity * page_factor


def _update_baseline(day):
    # No-media openings on days 7 and 16 identify organic demand at two demand
    # levels.  Their average is less vulnerable to a single noisy store day.
    if day < 8:
        return
    for probe in (7, 16):
        if day <= probe or probe in _state["baseline_samples"] or len(_state["hist"]) < probe:
            continue
        e = _state["hist"][probe - 1]
        if e.get("receipt") and e.get("media", 0) == 0:
            d = max(0.1, _demand_factor(e) * _organic_factor(e))
            sample = max(0.0, e.get("orders", 0) / d)
            _state["baseline_samples"].append(probe)
            _state["baseline"] = sample if len(_state["baseline_samples"]) == 1 else 0.35 * _state["baseline"] + 0.65 * sample

def _causal_factor():
    base = _state.get("baseline")
    if base is None:
        return 0.55
    numerator = 220.0 * 0.50
    denominator = 220.0
    used = 0
    for e in _state["hist"]:
        if not e.get("receipt") or e.get("media", 0) <= 0:
            continue
        attributed = sum((e.get(c) or {}).get("orders", 0) for c in _CHANNELS)
        if attributed <= 0:
            continue
        store_orders = max(0, e.get("orders", 0))
        # Platforms can claim the same store order.  Never value duplicate claims as
        # though they were separate customers.
        attributed = min(attributed, max(1.0, store_orders * 1.05))
        organic = min(store_orders, base * _demand_factor(e) * _organic_factor(e))
        incremental = store_orders - organic
        # Winsorize a single noisy day, but retain negative evidence.
        incremental = _clip(incremental, -0.8 * attributed, 2.0 * attributed)
        numerator += incremental
        denominator += attributed
        used += 1
    if used < 2:
        return 0.55
    return _clip(numerator / max(1.0, denominator), 0.02, 0.98)


def _channel_stats(day, market):
    stats = {}
    for c in _CHANNELS:
        total_touches = attributed = spend = visits = first_total = 0
        recent_first = recent_touches = 0
        last_price = 0.0
        focus_orders, focus_spend = {}, {}
        w = _WINDOWS[c]
        rows = [e for e in _state["hist"] if e.get(c)]
        exposure = 0.0
        for e in rows:
            r = e[c]
            d = e["day"]
            total_touches += r["touches"]
            attributed += r["orders"]
            spend += r["spend"]
            visits += r["visits"]
            first_total += r["first"]
            if d >= day - 5:
                recent_first += r["first"]
                recent_touches += r["touches"]
            if r["touches"] > 0:
                last_price = r["spend"] / r["touches"]
            f = (e.get("action", {}).get("channel_focus") or {}).get(c)
            if f:
                focus_orders[f] = focus_orders.get(f, 0) + r["orders"]
                focus_spend[f] = focus_spend.get(f, 0) + r["spend"]
        # Claims on receipt day d can come from any touch in the preceding attribution
        # window.  Summing equivalent active touches avoids overstating conversion while
        # the most recent touch days are still immature.
        for e in rows:
            d = e["day"]
            active = 0
            for old in rows:
                age = d - old["day"]
                if 0 <= age < w:
                    active += old[c]["touches"]
            exposure += active / float(w)
        scores = _segment_scores(market, c)
        focus = max(scores, key=scores.get)
        prior = _BASE_CONV[c] * _clip(scores[focus] / 0.42, 0.55, 1.65)
        prior_exposure = 1300.0 if c != "search" else 900.0
        conv = (attributed + prior * prior_exposure) / (exposure + prior_exposure)
        conv = _clip(conv, 0.00015, 0.045)
        mult = _state["study_mult"].get(c, 1.0)
        causal = _causal_factor()
        inc = _clip(causal * (_BASE_INC[c] / 0.55) * mult, 0.015, 0.96)
        stats[c] = {
            "conv": conv, "inc": inc, "spend": spend,
            "touches": total_touches, "effective": exposure,
            "orders": attributed, "visits": visits, "first": first_total,
            "recent_first_share": (recent_first / recent_touches) if recent_touches > 0 else 0.65,
            "last_price": last_price, "focus_orders": focus_orders,
            "focus_spend": focus_spend,
        }
    return stats

def _read_studies(obs):
    for study in obs.get("studies") or []:
        c = study.get("channel")
        if c not in _CHANNELS:
            continue
        key = (c, _num(study.get("start_day"), 0), _num(study.get("published_day"), 0))
        if key in _state["study_keys"]:
            continue
        _state["study_keys"].add(key)
        tn = max(1, _num(study.get("treatment_n"), 1))
        cn = max(1, _num(study.get("control_n"), 1))
        treatment = _num(study.get("treatment_kept"), 0)
        control = _num(study.get("control_kept"), 0)
        actual = treatment - control * tn / cn
        start = _num(study.get("start_day"), 1)
        end = _num(study.get("end_day"), start + 5)
        rows = [e for e in _state["hist"] if start <= e.get("day", 0) <= end and e.get(c)]
        touches = sum(e[c]["touches"] for e in rows)
        first = sum(e[c]["first"] for e in rows)
        focus = study.get("focus", "run")
        receptive, _ = _panel(obs.get("market") or {}, c, focus)
        response = _BASE_CONV[c] * _clip(receptive / 0.42, 0.55, 1.65)
        relative_inc = _causal_factor() * (_BASE_INC[c] / 0.55)
        expected_all = touches * response * relative_inc * 0.88
        # The experiment samples only a bounded panel, not every reached customer.
        reach_fraction = _clip(tn / max(1.0, float(first)), 0.01, 1.0)
        expected = max(0.5, expected_all * reach_fraction)
        # Shrink a noisy randomized difference toward the store-level model.  Unlike
        # a relative control-rate lift, this decreases value when actual lift is low.
        prior_weight = 0.60
        multiplier = (actual + prior_weight * expected) / ((1.0 + prior_weight) * expected)
        _state["study_mult"][c] = _clip(multiplier, 0.20, 1.65)

def _coupon_bucket(c):
    if c <= 10:
        return "zero"
    if c <= 70:
        return "low"
    if c <= 150:
        return "mid"
    return "high"


def _store_choice(day, market, focus):
    schedule = {
        1: ("proof", 40), 2: ("fit", 40), 3: ("deal", 40),
        4: ("proof", 120), 5: ("fit", 120), 6: ("deal", 120),
        7: ("proof", 0), 8: ("fit", 200), 9: ("proof", 200),
    }
    if day in schedule:
        return schedule[day]
    _, comparers = _panel(market, "search", focus)
    subs = (market.get("substitutes") or {}).get(focus) or {}
    median_price = _num(subs.get("median_price_yuan"), 0)
    context_coupon = int(_clip(20 + 55 * comparers, 0, 130))
    if median_price > 0:
        context_coupon = int(_clip(context_coupon + max(0, 650 - median_price) * 0.35, 0, 170))
    if market.get("festival"):
        context_coupon = min(200, context_coupon + 20)
    matured = [e for e in _state["hist"] if e.get("mature")]
    if len(matured) < 3:
        return ("fit" if focus == "run" else "proof"), context_coupon

    # Mature contribution per gross order measures discount efficiency.  Order rate
    # measures demand generation, but only receives a modest weight so that a deep
    # discount cannot win simply by selling many low-margin units.
    global_values = []
    global_orders = []
    rows = []
    for e in matured:
        m = e["mature"]
        n = m["kept"] + m["returns"]
        if n <= 0:
            continue
        gross = 0.95 * m["revenue"] - 31200.0 * m["kept"] - 33000.0 * m["returns"]
        value = gross / n
        demand = e.get("orders", n) / _demand_factor(e)
        global_values.append(value)
        global_orders.append(demand)
        rows.append((e, value, demand))
    if len(rows) < 3:
        return ("fit" if focus == "run" else "proof"), context_coupon
    gv = _mean(global_values)
    go = _mean(global_orders, 1.0)
    groups, pages, exact = {}, {}, {}
    for e, value, demand in rows:
        a = e["action"]
        c = _num(a.get("coupon_yuan"), 0)
        b = _coupon_bucket(c)
        p = a.get("landing", "proof")
        item = (value, demand)
        groups.setdefault(b, []).append(item)
        pages.setdefault(p, []).append(item)
        exact.setdefault((p, b), []).append(item)

    def effect(items):
        if not items:
            return 0.0
        n = len(items)
        value = _mean([x[0] for x in items])
        demand = _mean([x[1] for x in items])
        raw = value * (demand / max(1.0, go)) - gv
        return n / (n + 1.8) * raw

    candidates = sorted(set([0, 40, 80, 120, 160, 200, context_coupon]))
    best, best_score = ("proof", context_coupon), -1e30
    for coupon in candidates:
        b = _coupon_bucket(coupon)
        ce = effect(groups.get(b, []))
        for page in ("fit", "proof", "deal"):
            score = gv + ce + effect(pages.get(page, []))
            score += 0.18 * effect(exact.get((page, b), []))
            if page == "deal" and coupon < 60:
                score -= 5000
            if page == "deal" and comparers > 0.62:
                score += 600
            if page == "fit" and focus == "run":
                score += 400
            if market.get("festival") and page == "deal":
                score += 1000
            # A deterministic small rotation among similarly performing choices.
            if day < 20:
                score += ((day * 17 + coupon * 7 + len(page)) % 11) * 45
            if score > best_score:
                best_score, best = score, (page, coupon)
    return best

def _study_request(obs, day, focuses, stats, market):
    if obs.get("study_busy") or _num(obs.get("remaining_fen"), 0) < 60000:
        return "none"
    # Reports from day 1 and day 12 arrive on days 12 and 23 respectively.
    if day != 1 and day != 12:
        return "none"
    if day == 12:
        # A later experiment is worthwhile only on a channel that has actually
        # delivered and has at least a marginal economic case.
        viable = [c for c in _CHANNELS if stats[c]["spend"] >= 200000 and stats[c]["touches"] >= 2000]
        if not viable:
            return "none"
        if max(stats[c]["conv"] * stats[c]["inc"] * 25000 /
               max(1.0, stats[c]["last_price"]) for c in viable) < 0.85:
            return "none"
    if day in _state["study_days"]:
        return "none"
    if day == 1:
        # Experiments are most useful on scalable demand-generation inventory.
        c = max(("review", "video"), key=lambda x: stats[x]["conv"] * stats[x]["inc"] /
                max(1.0, _num((market.get("media") or {}).get(x, {}).get("quote_fen_per_touch"), 100)))
    else:
        previous = next((s.get("channel") for s in obs.get("studies") or []), None)
        choices = [c for c in viable if c != previous] or viable
        c = max(choices, key=lambda x: stats[x]["spend"]) if choices else "video"
    _state["study_days"].append(day)
    _state["experiment_active"] = (c, day)
    return c


def decide(observation):
    """Return one valid action for the current opening observation."""
    global _state
    try:
        if not isinstance(observation, dict):
            return {}
        day = _num(observation.get("day", observation.get("round", 1)), 1)
        if day <= 1 or not _state or day <= _state.get("last_day", 0):
            _reset()
        _ingest(observation)
        _read_studies(observation)
        day = _clip(day, 1, 28)
        market = observation.get("market") or {}
        media = market.get("media") or {}
        remaining = max(0, _num(observation.get("remaining_fen"), 0))
        _update_baseline(day)
        stats = _channel_stats(day, market)
        focuses = {c: _best_focus(market, c, day) for c in _CHANNELS}
        main_focus = focuses[max(focuses, key=lambda c: _segment_scores(market, c)[focuses[c]])]
        landing, coupon = _store_choice(day, market, main_focus)
        study = _study_request(observation, day, focuses, stats, market)
        stock = max(0, _num(observation.get("stock_units"), 0))
        for arrival in observation.get("inbound") or []:
            if _num(arrival.get("day"), 0) <= day:
                stock += max(0, _num(arrival.get("units"), 0))
        action = {
            "spend_fen": {c: 0 for c in _CHANNELS},
            "focus": main_focus,
            "channel_focus": focuses,
            "landing": landing,
            "coupon_yuan": int(_clip(coupon, 0, 699)),
            "max_touch_bid_fen": {c: 0 for c in _CHANNELS},
            "study": study,
        }
        if stock <= 0 or remaining < 10000:
            _state["hist"].append({"day": day, "action": action, "market": market,
                                   "cycle": observation.get("category_cycle")})
            _state["last_day"] = day
            return action

        days_left = max(1, 29 - day)
        reserve = 60000 if day < 12 else 0
        usable = max(0, remaining - reserve - (60000 if study != "none" else 0))
        pace = 0.82 if day <= 6 else 1.10 if day < 26 else 1.12
        target = min(usable, int(remaining / days_left * pace))
        value = max(0.0, _unit_value(coupon, landing))
        rois = {}
        bids = {}
        supply_caps = {}
        for c in _CHANNELS:
            q = max(0, _num((media.get(c) or {}).get("quote_fen_per_touch"), 0))
            avail = max(0, _num((media.get(c) or {}).get("available_touches"), 0))
            pressure = _clip(_num((media.get(c) or {}).get("industry_pressure_index"), 100) / 100.0, 0.65, 1.7)
            market_price = max(q * (0.94 + 0.08 * pressure), stats[c]["last_price"] * 1.025)
            first_share = _clip(stats[c]["recent_first_share"], 0.05, 1.0)
            fatigue = 0.72 + 0.28 * first_share if day > 6 else 1.0
            economic_bid = stats[c]["conv"] * stats[c]["inc"] * value * fatigue
            rois[c] = economic_bid / max(1.0, market_price)
            # Buy some deliberately priced exploration inventory before conclusions.
            allowance = 1.50 if day <= 6 else 1.18 if day <= 10 else 1.0
            bid = int(min(market_price * 1.07, max(q * 0.45, economic_bid * allowance / 1.08)))
            if day <= 6 and q > 0:
                bid = max(bid, int(q * 0.95))
            bid = max(0, bid)
            bids[c] = bid
            supply_caps[c] = int(avail * max(q, min(bid, market_price * 1.07)) * 1.08)
            if day > 10 and stats[c]["recent_first_share"] < 0.08:
                supply_caps[c] = int(supply_caps[c] * 0.55)
            if avail <= 0 or q <= 0 or bid <= 0 or value <= 1000:
                supply_caps[c] = 0
        # Portfolio-level throttle prevents continued spending in a market where all
        # observed response is too expensive; good response can accelerate pacing.
        positive = [rois[c] for c in _CHANNELS if supply_caps[c] > 0]
        best_roi = max(positive) if positive else 0.0
        avg_roi = 0.65 * best_roi + 0.35 * _mean(positive, 0.0)
        if day > 10:
            if day >= 25 and best_roi >= 2.0:
                target = min(usable, max(target, int(remaining * 0.40)))
            if best_roi < 0.55:
                target = int(target * 0.06)
            elif best_roi < 0.85:
                target = int(target * 0.25)
            elif best_roi < 1.15:
                target = int(target * 0.60)
            elif avg_roi > 1.75:
                target = min(usable, int(target * 1.30))
        # Avoid acquiring demand far beyond remaining saleable inventory.  A unit
        # left unsold at day 42 has no terminal value.
        recent_orders = [e.get("orders", 0) for e in _state["hist"][-5:] if e.get("receipt")]
        expected_daily = max(8.0, _mean(recent_orders, 35.0) * 1.5)
        coverage = _clip(stock / max(1.0, expected_daily * days_left), 0.08, 1.0)
        target = int(target * coverage)
        weights = {}
        for c in _CHANNELS:
            r = rois[c]
            enough = stats[c]["effective"] > 2200 and day > _WINDOWS[c] + 2
            if supply_caps[c] <= 0:
                weights[c] = 0.0
            elif enough and r < 0.52:
                weights[c] = 0.0
            else:
                weights[c] = max(0.025, r - 0.38) ** 1.55
                if enough and r < 0.75:
                    weights[c] *= 0.25
                if r > 1.5:
                    weights[c] *= 1.35
            if day <= 8 and supply_caps[c] > 0:
                weights[c] = max(weights[c], 0.45)
            active = _state.get("experiment_active")
            if active and active[0] == c and active[1] <= day < active[1] + 6 and supply_caps[c] > 0:
                weights[c] = max(weights[c], 0.22)
        sw = sum(weights.values())
        if sw <= 0 or target <= 0:
            bids = {c: 0 for c in _CHANNELS}
        else:
            for c in _CHANNELS:
                auth = min(int(target * weights[c] / sw), supply_caps[c])
                # Do not strand a large authorization behind an uneconomic bid.
                if day > 8 and bids[c] < 0.55 * max(1, _num((media.get(c) or {}).get("quote_fen_per_touch"), 0)):
                    auth = 0
                action["spend_fen"][c] = max(0, int(auth))
                action["max_touch_bid_fen"][c] = max(0, int(bids[c] if auth > 0 else 0))
        if day == 7:
            action["spend_fen"] = {c: 0 for c in _CHANNELS}
            bids = {c: 0 for c in _CHANNELS}
        if sum(action["spend_fen"].values()) <= 0:
            action["max_touch_bid_fen"] = {c: 0 for c in _CHANNELS}
        _state["hist"].append({"day": day, "action": action, "market": market,
                               "cycle": observation.get("category_cycle")})
        _state["last_day"] = day
        return action
    except Exception:
        # A valid empty action is preferable to invalidating a whole market run.
        return {}
