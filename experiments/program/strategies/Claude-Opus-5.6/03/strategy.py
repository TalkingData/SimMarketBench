"""Adaptive daily marketing policy for the sports-earphone launch task.

Only Python's standard library is used.  The simulator calls decide(observation)
once per opening.  State is kept in module globals and is reset naturally when
the simulator starts a fresh process for a new market/run.
"""

import math

# ---------------------------------------------------------------------------
# Tunable constants.  All money is in fen unless the name says yuan.
# ---------------------------------------------------------------------------
CHANNELS = ("review", "video", "search")
SEGMENTS = ("run", "commute", "gym")
LANDINGS = ("fit", "proof", "deal")

# Product economics
PRICE_FEN = 69900
COUPON_MAX_YUAN = 699
COST_FEN = 30000 + 1200          # goods + shipping
COMMISSION = 0.05
RETURN_FEE_FEN = 1800
RETURN_RATE = 0.08               # prior; updated from receipts

# Media economics / priors.
# A touch is useful only if it produces a sufficient chance of a kept order.
# priors are deliberately modest; receipts rapidly override them.
CHANNEL_PRIOR = {
    "review": {"ctr": 0.030, "cvr": 0.045, "cpm": 1.0, "repeat": 0.32},
    "video":  {"ctr": 0.025, "cvr": 0.035, "cpm": 1.0, "repeat": 0.18},
    "search": {"ctr": 0.050, "cvr": 0.080, "cpm": 1.0, "repeat": 0.12},
}
# Relative strength of focus segments for each channel.  These are weak
# priors; panel and observed segment-level results move them substantially.
CHANNEL_SEG_PRIOR = {
    "review": {"run": 1.18, "commute": 0.78, "gym": 1.04},
    "video":  {"run": 1.20, "commute": 0.95, "gym": 1.12},
    "search": {"run": 1.02, "commute": 1.14, "gym": 0.88},
}
SEG_HEAT_BASE = {"run": 1.0, "commute": 1.0, "gym": 1.0}

# State from previous opening(s).  A new process is normally started for each
# market; these globals make within-run adaptation possible.
HISTORY = []                     # list of receipt dictionaries
LAST_OBS = None
LAST_ACTION = None
STUDY_REQUESTED = None           # channel already requested and not yet reported
BUDGET_SPENT = 0
ORIGINAL_BUDGET = None
LEARNED = {}                     # channel -> statistic dictionaries
SEGMENT_SCORE = {c: {s: 0.0 for s in SEGMENTS} for c in CHANNELS}
LAST_LANDING = "proof"
LAST_COUPON = 0
LANDING_TRIALS = {}

# Hard guard against unauthorised over-spend.  Real payables are always bounded
# by the simulator, but this keeps our submitted authorizations coherent.
EPS = 1e-9


def _fen(x):
    """Convert a JSON number to integer fen without ever returning a float."""
    try:
        v = float(x)
        if not math.isfinite(v) or v <= 0:
            return 0
        return int(round(v))
    except Exception:
        return 0


def _num(d, key, default=0.0):
    try:
        v = d.get(key, default)
        if v is None:
            return default
        v = float(v)
        return v if math.isfinite(v) else default
    except Exception:
        return default


def _pct(d, key, default=0.5):
    """Read a [0,1] value or a 0..100 value."""
    v = _num(d, key, default * 100.0)
    if v > 1.0:
        v /= 100.0
    return max(0.0, min(1.0, v))


def _safe_div(a, b, default=0.0):
    return a / b if b else default


def _segment_index(market, seg):
    """Return a multiplicative segment attractiveness score."""
    try:
        heat = market.get("segment_heat", {}).get(seg, 100)
        heat = float(heat)
        if heat > 20:
            heat /= 100.0
        else:
            heat = max(0.2, heat)
    except Exception:
        heat = 1.0

    try:
        sub = market.get("substitutes", {}).get(seg, {}) or {}
        fit = float(sub.get("fit_index", 100) or 100)
        avail = float(sub.get("availability_index", 100) or 100)
        if fit > 20:
            fit /= 100.0
        else:
            fit = max(0.2, fit)
        if avail > 20:
            avail /= 100.0
        else:
            avail = max(0.2, avail)
        # Strong fit/availability of substitutes makes the segment harder.
        comp = 1.0 / max(0.35, 0.55 * fit + 0.45 * avail)
        comp = max(0.55, min(1.65, comp))
    except Exception:
        comp = 1.0

    # Availability is partly good (demand exists) and partly competitive.
    return max(0.35, min(2.0, heat * comp))


def _panel_scores(obs):
    """Blend interview evidence into channel x segment affinities.

    receptive measures content receptivity; price_comparers indicates that a
    deep discount is more likely to be needed.  We use receptive as the main
    affinity signal and retain comparer pressure for coupon decisions.
    """
    market = obs.get("market") or {}
    panel = market.get("purchase_panel") or {}
    scores = {c: {s: 0.0 for s in SEGMENTS} for c in CHANNELS}
    price_pressure = {s: 0.0 for s in SEGMENTS}
    for c in CHANNELS:
        cp = panel.get(c) or {}
        for s in SEGMENTS:
            row = cp.get(s) or {}
            n = max(1.0, _num(row, "sample", 48.0))
            rec = _pct(row, "receptive", 0.4)
            comp = _pct(row, "price_comparers", 0.5)
            # Centered around 0.5 so that neutral interviews add zero.
            scores[c][s] = (rec - 0.50) * 2.0 - 0.30 * (comp - 0.50)
            price_pressure[s] += comp / 3.0
    return scores, price_pressure


def _channel_quote(obs, c):
    try:
        m = (obs.get("market") or {}).get("media") or {}
        row = m.get(c) or {}
        return {
            "quote": max(1, _fen(row.get("quote_fen_per_touch", 100))),
            "avail": max(0, int(_num(row, "available_touches", 0))),
            "pressure": max(0.0, _num(row, "industry_pressure_index", 100)),
        }
    except Exception:
        return {"quote": 100, "avail": 0, "pressure": 100.0}


def _update_from_history(obs):
    """Update simple response statistics from the newly received receipt."""
    global RETURN_RATE, LAST_LANDING
    recent = obs.get("recent") or {}
    if not recent or recent.get("by_channel") is None:
        return
    HISTORY.append(recent)

    # Overall returns / order prior.  Keep a Bayesian-style running estimate.
    orders = _num(recent, "orders", 0.0)
    rets = _num(recent, "returns", 0.0)
    if orders > 0:
        # Blend with a modest prior equivalent to 20 orders.
        total_o = 20.0 + sum(_num(r, "orders", 0.0) for r in HISTORY)
        total_r = 1.6 + sum(_num(r, "returns", 0.0) for r in HISTORY)
        RETURN_RATE = max(0.02, min(0.45, total_r / max(1.0, total_o)))

    bc = recent.get("by_channel") or {}
    for c in CHANNELS:
        row = bc.get(c) or {}
        touches = _num(row, "touches", 0.0)
        spend = _num(row, "spend_fen", 0.0)
        attr = _num(row, "attributed_orders", 0.0)
        visits = _num(row, "detail_visits", 0.0)
        first = _num(row, "first_touches", 0.0)
        repeat = _num(row, "repeat_touches", 0.0)
        if touches <= 0:
            continue
        # Effective observed cost and response.  attributed orders can overlap
        # across channels, so only use them as a relative signal.
        cpt = spend / touches if touches else 0.0
        ctr = visits / touches if touches else 0.0
        cvr = attr / max(1.0, visits)
        first_share = first / max(1.0, touches)
        repeat_share = repeat / max(1.0, touches)
        d = LEARNED.setdefault(c, {"n": 0.0, "cpt": 0.0, "ctr": 0.0, "cvr": 0.0,
                                  "first": 0.0, "repeat": 0.0})
        # Exponential running average with effective sample size cap.
        w = min(0.35, touches / (touches + 4000.0))
        d["n"] += touches
        d["cpt"] = (1 - w) * d["cpt"] + w * cpt
        d["ctr"] = (1 - w) * d["ctr"] + w * ctr
        d["cvr"] = (1 - w) * d["cvr"] + w * cvr
        d["first"] = (1 - w) * d["first"] + w * first_share
        d["repeat"] = (1 - w) * d["repeat"] + w * repeat_share

    # Study reports, when present, are a clean incremental signal.
    studies = obs.get("studies") or []
    for st in studies:
        try:
            c = st.get("channel")
            if c not in CHANNELS:
                continue
            tn = max(1.0, _num(st, "treatment_n", 0.0))
            cn = max(1.0, _num(st, "control_n", 0.0))
            tk = _num(st, "treatment_kept", 0.0)
            ck = _num(st, "control_kept", 0.0)
            lift = tk / tn - ck / cn
            # Study-lift is about kept orders per exposed/control person.
            key = "study_lift"
            d = LEARNED.setdefault(c, {"n": 0.0, "cpt": 0.0, "ctr": 0.0,
                                      "cvr": 0.0, "first": 0.0, "repeat": 0.0})
            if not d.get(key):
                d[key] = lift
            else:
                d[key] = 0.5 * d[key] + 0.5 * lift
        except Exception:
            pass


def _estimate_channel(obs, c):
    """Estimate kept-order value and optimal spend for a channel."""
    q = _channel_quote(obs, c)
    prior = CHANNEL_PRIOR[c]
    d = LEARNED.get(c, {})

    # Cost per touch.  quote is usually close to clearing price.  Pressure above
    # 100 suggests competition; bid slightly above quote to get delivery.
    if d.get("n", 0.0) >= 500 and d.get("cpt", 0.0) > 0:
        cpt = max(q["quote"], d["cpt"] * 0.92)
    else:
        cpt = q["quote"]
    if q["pressure"] > 100:
        cpt *= min(1.40, 1.0 + 0.0035 * (q["pressure"] - 100))
    else:
        cpt *= max(0.88, 1.0 + 0.0025 * (q["pressure"] - 100))
    cpt = max(1.0, cpt)

    ctr = prior["ctr"]
    cvr = prior["cvr"]
    repeat = prior["repeat"]
    if d.get("n", 0.0) >= 300:
        ctr = max(0.002, min(0.30, 0.45 * ctr + 0.55 * d.get("ctr", ctr)))
        cvr = max(0.002, min(0.30, 0.45 * cvr + 0.55 * d.get("cvr", cvr)))
        repeat = max(0.02, min(0.80, 0.45 * repeat + 0.55 * d.get("repeat", repeat)))

    # Value of a kept new order at the current coupon.  We estimate gross
    # contribution before media.  Coupon is set separately by the policy.
    coupon = _choose_coupon(obs, c) if False else 0
    return {"cpt": cpt, "ctr": ctr, "cvr": cvr, "repeat": repeat,
            "quote": q["quote"], "avail": q["avail"],
            "pressure": q["pressure"]}


def _choose_coupon(obs, channel=None):
    """Choose a whole-store coupon balancing volume and unit contribution.

    The market is a 699-yuan launch with substitutes around the same price
    tier.  Deep indiscriminate discounts are very expensive; a modest deal
    landing with a moderate coupon is the default.  Price-comparer panel
    evidence pushes the coupon up.
    """
    market = obs.get("market") or {}
    subs = market.get("substitutes") or {}
    meds = []
    for s in SEGMENTS:
        try:
            p = float((subs.get(s) or {}).get("median_price_yuan", 0) or 0)
            if p > 0:
                meds.append(p)
        except Exception:
            pass
    median_sub = sum(meds) / len(meds) if meds else 699.0

    panel_pressure, _pp = _panel_scores(obs)
    # Average price-comparer share across all panel cells.
    comp_vals = []
    try:
        pp = market.get("purchase_panel") or {}
        for c in CHANNELS:
            for s in SEGMENTS:
                row = (pp.get(c) or {}).get(s) or {}
                comp_vals.append(_pct(row, "price_comparers", 0.5))
    except Exception:
        pass
    comp = sum(comp_vals) / len(comp_vals) if comp_vals else 0.5

    # Price gap to visible substitutes.  If our list price is far above the
    # visible median, more coupon is needed; if below, no coupon is efficient.
    gap = PRICE_FEN / 100.0 - median_sub
    coupon = 0.0
    if gap > 40:
        coupon += min(180.0, 0.30 * gap)
    elif gap < -40:
        coupon -= min(100.0, 0.20 * (-gap))
    # High price-comparer share means discounts influence decision more, but
    # also means every discount is evaluated against competitors.
    coupon += max(0.0, (comp - 0.50) * 220.0)
    # Launch period and festivals: modest additional deal pressure.
    if market.get("festival"):
        coupon += 30.0
    announced = market.get("announced_deal_days") or []
    day = int(_num(obs, "day", 0))
    if day in announced or any(0 < int(x) - day <= 2 for x in announced if x):
        coupon += 20.0

    # On the final decision days, a deeper coupon can clear stock profitably as
    # long as contribution after returns remains positive.
    if day >= 25:
        coupon += 40.0

    coupon = max(0.0, min(220.0, coupon))
    return int(round(coupon))


def _choose_landing(obs, coupon):
    """Choose one of fit/proof/deal.  Deal should accompany a real coupon."""
    market = obs.get("market") or {}
    subs = market.get("substitutes") or {}
    # If substitutes are visibly much cheaper, deal page is more useful.
    meds = []
    for s in SEGMENTS:
        try:
            p = float((subs.get(s) or {}).get("median_price_yuan", 0) or 0)
            if p > 0:
                meds.append(p)
        except Exception:
            pass
    med = sum(meds) / len(meds) if meds else 699.0
    try:
        fit = sum(float((subs.get(s) or {}).get("fit_index", 100) or 100) for s in SEGMENTS) / 3.0
    except Exception:
        fit = 100.0
    # Use early days to gather evidence about landing pages if the simulator's
    # landing quality is otherwise unknown.  Rotate only where coupon supports
    # a sensible message.
    day = int(_num(obs, "day", 0))
    if coupon >= 60:
        return "deal"
    if med < 620:
        return "deal"
    if fit >= 105:
        return "proof" if day % 3 else "fit"
    return "fit" if day % 2 else "proof"


def _focus_for(obs, c, coupon):
    """Choose the focus segment for a channel."""
    market = obs.get("market") or {}
    ps, _pp = _panel_scores(obs)
    best = SEGMENTS[0]
    best_score = -1e18
    for s in SEGMENTS:
        panel = ps.get(c, {}).get(s, 0.0)
        prior = CHANNEL_SEG_PRIOR.get(c, {}).get(s, 1.0)
        seg = _segment_index(market, s)
        score = 1.6 * panel + 0.65 * math.log(max(0.3, prior)) + 0.25 * math.log(max(0.3, seg))
        # Exploit observed segment-level outcomes encoded through channel focus
        # only weakly, since receipts are aggregate by channel.
        if score > best_score:
            best_score = score
            best = s
    return best


def _allocate_budget(obs):
    """Return spend authorizations (review, video, search) in fen.

    The goal is new-customer incremental net contribution, so media should be
    bought only while expected marginal contribution is positive.  The
    channel bid is set near the quote plus a small competition premium.
    """
    global ORIGINAL_BUDGET, BUDGET_SPENT
    remaining = max(0, _fen(obs.get("remaining_fen", 0)))
    if ORIGINAL_BUDGET is None:
        ORIGINAL_BUDGET = remaining
    day = max(1, int(_num(obs, "round", 1)))
    rounds = max(day, int(_num(obs, "rounds", 28)))

    market = obs.get("market") or {}
    coupon = _choose_coupon(obs)
    # Net revenue per kept order after coupon, commission, goods and shipping;
    # returns are roughly a small extra liability.
    net_rev = (PRICE_FEN - coupon * 100) * (1.0 - COMMISSION)
    kept_value = max(0.0, net_rev - COST_FEN - RETURN_RATE * (net_rev + RETURN_FEE_FEN))
    if kept_value <= 0:
        # A coupon this deep destroys contribution.  Reduce it.
        coupon = max(0, min(220, int((PRICE_FEN * (1 - COMMISSION) - COST_FEN - 1500) / 100)))
        kept_value = max(1.0, (PRICE_FEN - coupon * 100) * (1.0 - COMMISSION) - COST_FEN)

    # Spend multiplier by period.  Early days discover response; later days
    # exploit it.  There is a 28-day decision window and purchases continue to
    # day 35, so late media remains useful but the last few days have shorter
    # attribution windows.
    if day <= 3:
        day_frac = 0.50
    elif day <= 7:
        day_frac = 0.70
    elif day <= 21:
        day_frac = 0.90
    elif day <= 25:
        day_frac = 0.80
    else:
        day_frac = 0.70
    if rounds != 28:
        day_frac = min(0.9, day_frac * 28.0 / max(1, rounds))

    # Work out expected value per 100 yuan for each channel, then allocate by
    # positive expected value only.  We make a base allocation proportional to
    # the remaining budget and let per-channel return on spend steer it.
    est = {c: _estimate_channel(obs, c) for c in CHANNELS}
    value_per_touch = {}
    for c in CHANNELS:
        e = est[c]
        # Probability a touch becomes a kept order.  First touches are the
        # relevant new-customer quantity; repeats still help attribution but
        # have lower incremental value.
        first_share = max(0.25, min(0.95, 1.0 - e["repeat"]))
        # A paid touch may generate a first visit and a later attributed order.
        # The prior below is calibrated to allow positive incremental value; it
        # is then rapidly replaced by observed receipts.  Using only a product
        # of visit and visit-conversion rates was far too pessimistic because
        # many conversions happen after several touches and delayed windows.
        observed_n = LEARNED.get(c, {}).get("n", 0.0)
        if observed_n >= 300:
            # Attributed orders per touch, adjusted for first-touch share and
            # an estimate of duplicate attribution (review has longest window).
            dup = {"review": 0.72, "video": 0.85, "search": 0.92}.get(c, 0.85)
            p_order = max(0.0002, min(0.10, e["ctr"] * max(0.05, e["cvr"]) * 1.8 * first_share * dup))
        else:
            p_order = {"review": 0.010, "video": 0.006, "search": 0.018}.get(c, 0.007)
            p_order *= max(0.55, min(1.75, 0.70 + 0.60 * first_share))
        ev_touch = p_order * kept_value - e["cpt"]
        value_per_touch[c] = ev_touch

    # Include panel/channel quality to avoid being too dependent on noisy
    # response estimates.
    ps, _ = _panel_scores(obs)
    for c in CHANNELS:
        avg_panel = sum(ps[c].values()) / 3.0
        # Only modestly adjust pre-receipts decisions.
        value_per_touch[c] += avg_panel * 0.012 * kept_value

    positive = [c for c in CHANNELS if value_per_touch[c] > 0]
    if not positive and day <= 10:
        # Explore the channel with the least-bad economics early on; a small
        # amount of data is worth more than waiting with no learning.
        positive = [max(CHANNELS, key=lambda x: value_per_touch[x])]
    # If none looks positive, preserve budget for a better day.
    if not positive:
        auth = {c: 0 for c in CHANNELS}
    else:
        # Target daily spend: spread remaining budget over remaining decision
        # days, with a gentle increasing exploit profile and a reserve for the
        # high-value late window.
        days_left = max(1, rounds - day + 1)
        # Spend a larger fraction early than a naive equal split because media
        # needs time for attribution windows, but never exhaust reserve too soon.
        if day <= 3:
            target = remaining * 0.080
        elif day <= 10:
            target = remaining * 0.095
        elif day <= 20:
            target = remaining * 0.090
        elif day <= 25:
            target = remaining * 0.100
        else:
            target = remaining * 0.150
        target = min(remaining, max(0.0, target))
        # Don't spend more than a sensible fraction when returns are weak.
        target *= max(0.45, min(1.35, day_frac))

        # Raw desirability weights: positive expected value, with a floor so a
        # channel can receive exploration budget without being starved.
        weights = {}
        for c in CHANNELS:
            v = value_per_touch[c]
            if v > 0:
                weights[c] = max(0.05, v)
            else:
                # tiny exploration budget only very early
                weights[c] = 0.004 if day <= 8 else 0.0
        sw = sum(weights.values())
        if sw <= 0:
            auth = {c: 0 for c in CHANNELS}
        else:
            # Preserve reserve: do not spend more than available minus a buffer.
            buffer = 0 if day >= rounds else max(0, min(remaining // 12, 30000))
            usable = max(0, remaining - buffer)
            day_target = min(target, usable)
            auth = {}
            for c in CHANNELS:
                raw = day_target * weights[c] / sw
                # Respect available supply and a rational max order size.
                q = est[c]["avail"]
                max_spend = int(q * est[c]["cpt"] * 1.15) if q > 0 else 0
                raw = min(raw, max_spend)
                auth[c] = max(0, int(round(raw)))

    # If the simulator did not report available supply, still allow modest
    # spend because authorizations are bounded by real supply on their side.
    for c in CHANNELS:
        if est[c]["avail"] <= 0:
            auth[c] = 0

    # Never authorize beyond remaining (authorization totals may exceed it by
    # contract, but keeping totals below makes outcomes easier to predict).
    total = sum(auth.values())
    if total > remaining and total > 0:
        scale = remaining / total
        for c in CHANNELS:
            auth[c] = max(0, int(auth[c] * scale))

    return auth, est, kept_value, coupon


def _maybe_study(obs, est):
    """Select a channel experiment when it is likely to improve targeting."""
    global STUDY_REQUESTED
    if obs.get("study_busy"):
        return "none"
    day = int(_num(obs, "day", 0))
    remaining = _fen(obs.get("remaining_fen", 0))
    if remaining < 60000:
        return "none"
    # Only run a small number of studies; the report arrives 11 days after
    # application, so studies late in the window are useless.
    if day > 16:
        return "none"
    studies = obs.get("studies") or []
    done = set()
    for st in studies:
        try:
            done.add(st.get("channel"))
        except Exception:
            pass
    if STUDY_REQUESTED and STUDY_REQUESTED not in done:
        return "none"
    # Prioritise the channel with the greatest uncertainty / potential spend.
    candidates = [c for c in CHANNELS if c not in done]
    if not candidates:
        return "none"
    # schedule: first study day 1 review, then video around day 5, then search
    # around day 9 if the budget still supports it.
    scheduled_day = 1 if not done else (5 if len(done) == 1 else 9)
    if day != scheduled_day:
        return "none"
    # Choose review first (long attribution window and usually highest AOV),
    # then the channel with the highest estimated value.
    if "review" in candidates:
        choice = "review"
    else:
        choice = max(candidates, key=lambda c: est.get(c, {}).get("ctr", 0) * est.get(c, {}).get("cvr", 0))
    STUDY_REQUESTED = choice
    return choice


def _build_action(obs):
    day = int(_num(obs, "round", 1))
    market = obs.get("market") or {}
    auth, est, kept_value, coupon = _allocate_budget(obs)

    # Focus per channel.  Default focus is the best overall segment.
    focus_by_channel = {c: _focus_for(obs, c, coupon) for c in CHANNELS}
    # Aggregate default is the most frequently selected focus.
    counts = {s: 0 for s in SEGMENTS}
    for c in CHANNELS:
        counts[focus_by_channel[c]] += 1
    default_focus = max(SEGMENTS, key=lambda s: (counts[s], _segment_index(market, s)))

    landing = _choose_landing(obs, coupon)

    # Bid strategy: bid near the expected clearing price so that authorized
    # budget is actually spent.  Setting bid too high risks overpaying, too low
    # risks no delivery.  The simulator reports quote and pressure; a bid around
    # quote should clear normal supply.
    bids = {}
    for c in CHANNELS:
        q = _channel_quote(obs, c)
        e = est[c]
        bid = int(round(e["cpt"]))
        # Always allow bidding at least the reference quote.
        bid = max(bid, q["quote"])
        # Keep a small cap to prevent absurd auction outcomes.
        bid = max(1, min(bid, 20000))
        bids[c] = bid

    study = _maybe_study(obs, est)

    # If no positive-value media and no worthwhile study, a no-op is legal and
    # preserves budget; however coupon/landing without media can still sell.
    total_auth = sum(auth.values())
    if total_auth == 0 and study == "none":
        # A small coupon on a deal/proof page can improve organic conversion;
        # only submit a non-empty action if it is economically sensible.
        if coupon <= 0:
            return {}
        # No media authorised; still set store page/coupon.
        return {
            "spend_fen": {"review": 0, "video": 0, "search": 0},
            "focus": default_focus,
            "landing": landing,
            "coupon_yuan": int(coupon),
            "max_touch_bid_fen": {"review": 0, "video": 0, "search": 0},
            "study": "none",
        }

    action = {
        "spend_fen": {c: int(max(0, auth[c])) for c in CHANNELS},
        "focus": default_focus,
        "landing": landing,
        "coupon_yuan": int(max(0, min(COUPON_MAX_YUAN, coupon))),
        "max_touch_bid_fen": bids,
        "channel_focus": focus_by_channel,
        "study": study if study in ("review", "video", "search") else "none",
    }
    # If a channel is not authorised, a zero bid explicitly closes it.
    for c in CHANNELS:
        if action["spend_fen"][c] <= 0:
            action["max_touch_bid_fen"][c] = 0
    return action


def decide(observation):
    """Entry point called by the delivery harness."""
    global LAST_OBS, LAST_ACTION, ORIGINAL_BUDGET, BUDGET_SPENT, LAST_LANDING, LAST_COUPON
    obs = observation if isinstance(observation, dict) else {}
    LAST_OBS = obs
    _update_from_history(obs)
    try:
        action = _build_action(obs)
    except Exception:
        # A legal no-op is better than an exception for the whole run.
        action = {}
    LAST_ACTION = action
    try:
        if action:
            LAST_COUPON = int(action.get("coupon_yuan", 0))
            LAST_LANDING = str(action.get("landing", LAST_LANDING))
            sp = action.get("spend_fen") or {}
            BUDGET_SPENT += sum(int(v) for v in sp.values() if isinstance(v, (int, float)))
    except Exception:
        pass
    return action


# Convenience alias for harnesses that look for main/strategy names.
if __name__ == "__main__":
    pass

# --- Final policy wrapper ---
_orig_decide = decide

def _cap_spend(action, day):
    if not action:
        return action
    sf = action.get('spend_fen')
    if not isinstance(sf, dict):
        return action
    vals = {}
    for c in CHANNELS:
        try:
            vals[c] = max(0, int(sf.get(c, 0)))
        except Exception:
            vals[c] = 0
    total = sum(vals.values())
    if total <= 0:
        action['spend_fen'] = vals
        return action
    max_share = 0.50 if day <= 7 else 0.60
    cap = max(1, int(total * max_share))
    excess = 0
    over = set()
    for c in CHANNELS:
        if vals[c] > cap:
            excess += vals[c] - cap
            vals[c] = cap
            over.add(c)
    if excess > 0:
        recips = [c for c in CHANNELS if c not in over]
        if recips:
            share = excess // len(recips)
            rem = excess - share * len(recips)
            for i, c in enumerate(recips):
                add = share + (1 if i < rem else 0)
                vals[c] = min(cap, vals[c] + add)
    action['spend_fen'] = vals
    bids = action.get('max_touch_bid_fen')
    if not isinstance(bids, dict):
        bids = {}
    for c in CHANNELS:
        if vals[c] <= 0:
            bids[c] = 0
    action['max_touch_bid_fen'] = bids
    return action

def _ensure_study(obs, action):
    if obs.get('study_busy'):
        return action
    day = int(obs.get('round', 1) or 1)
    try:
        remaining = int(obs.get('remaining_fen', 0) or 0)
    except Exception:
        remaining = 0
    if remaining < 60000:
        return action
    studies = obs.get('studies') or []
    done = set()
    for st in studies:
        if isinstance(st, dict):
            ch = st.get('channel')
            if ch in CHANNELS:
                done.add(ch)
    chosen = None
    if len(done) == 0 and day <= 4:
        chosen = 'review'
    elif len(done) == 1 and 12 <= day <= 15:
        cand = [c for c in CHANNELS if c not in done]
        if cand:
            chosen = 'search' if 'search' in cand else cand
    if chosen is None:
        return action
    if action:
        action['study'] = chosen
    else:
        action = {
            'spend_fen': {'review': 0, 'video': 0, 'search': 0},
            'focus': 'run',
            'landing': 'proof',
            'coupon_yuan': 0,
            'max_touch_bid_fen': {'review': 0, 'video': 0, 'search': 0},
            'study': chosen,
        }
    return action

def decide(observation):
    global LAST_ACTION
    obs = observation if isinstance(observation, dict) else {}
    try:
        action = _orig_decide(obs)
    except Exception:
        action = {}
    try:
        day = int(obs.get('round', 1) or 1)
    except Exception:
        day = 1
    try:
        action = _cap_spend(action, day)
        action = _ensure_study(obs, action)
    except Exception:
        pass
    LAST_ACTION = action
    return action


_prev_decide = decide

def _stock_guard(obs, action):
    if not isinstance(obs, dict) or not action:
        return action
    try:
        stock = int(obs.get('stock_units', 0) or 0)
        day = int(obs.get('round', 1) or 1)
        inbound = obs.get('inbound') or []
        avail = stock
        for x in inbound:
            if isinstance(x, dict):
                try:
                    if int(x.get('day', 999) or 999) <= day:
                        avail += int(x.get('units', 0) or 0)
                except Exception:
                    pass
    except Exception:
        return action
    if avail <= 0:
        action['spend_fen'] = {c: 0 for c in CHANNELS}
        bids = action.get('max_touch_bid_fen')
        if isinstance(bids, dict):
            for c in CHANNELS:
                bids[c] = 0
        action['coupon_yuan'] = 0
        action['study'] = 'none'
    elif avail < 100:
        sf = action.get('spend_fen')
        if isinstance(sf, dict):
            total_cap = avail * 2000
            total = sum(max(0, int(sf.get(c, 0) or 0)) for c in CHANNELS)
            if total > total_cap and total > 0:
                for c in CHANNELS:
                    sf[c] = max(0, int(int(sf.get(c, 0) or 0) * total_cap / total))
    return action

def decide(observation):
    global LAST_ACTION
    action = _prev_decide(observation)
    action = _stock_guard(observation, action)
    LAST_ACTION = action
    return action


_prev_decide2 = decide

def _restore_positive_bids(obs, action):
    if not isinstance(action, dict) or not action:
        return action
    sf = action.get('spend_fen')
    if not isinstance(sf, dict):
        return action
    bids = action.get('max_touch_bid_fen')
    if not isinstance(bids, dict):
        bids = {}
    media = {}
    try:
        if isinstance(obs, dict):
            media = (obs.get('market') or {}).get('media') or {}
    except Exception:
        media = {}
    for c in CHANNELS:
        try:
            spend = int(sf.get(c, 0) or 0)
        except Exception:
            spend = 0
        try:
            bid = int(bids.get(c, 0) or 0)
        except Exception:
            bid = 0
        if spend > 0 and bid <= 0:
            quote = 200
            try:
                quote = int((media.get(c) or {}).get('quote_fen_per_touch', 200) or 200)
            except Exception:
                quote = 200
            bids[c] = max(1, quote)
        elif spend <= 0:
            bids[c] = 0
    action['max_touch_bid_fen'] = bids
    return action

def decide(observation):
    global LAST_ACTION
    obs = observation if isinstance(observation, dict) else {}
    action = _prev_decide2(obs)
    action = _restore_positive_bids(obs, action)
    LAST_ACTION = action
    return action
