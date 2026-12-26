# -*- coding: utf-8 -*-
"""Adaptive opening policy for the nut-store task.

Only the Python standard library is used.  All state is kept in this module and
is reset when a new market starts.  The implementation is intentionally
defensive because a malformed action invalidates an entire market.
"""
import math

_BASE = {"snack": 2590, "family": 5990, "gift": 10900}
_SKUS = ("snack", "family", "gift")
_USE = {"snack": 1, "family": 3, "gift": 5}
# log(orders+1) response priors.  Columns are documented in _features().
_PRIOR = {
    "snack": [-0.55, 1.0, -1.35, 0.45, 0.16, -0.35, -0.15, 0.00],
    "family": [-1.15, 1.0, -1.45, 0.50, 0.16, -0.35, -0.15, 0.00],
    "gift": [-0.25, 1.0, -1.20, 0.60, 0.22, -0.35, -0.15, 0.20],
}
_NF = 8


def _new_state():
    return {
        "last_day": 0,
        "prev_obs": None,
        "prev_action": None,
        "samples": [],
        "refund": 0.025,
        "wait": 0.30,
        "research_gift": 0.0,
        "cycle_mult": 1.0,
        "cycle": None,
        "current_day": 0,
        "last_gift_signal": 0.0,
        "premium": {"raw": 60, "shell": 50, "freight": 40},
        "action_counts": {s: {} for s in _SKUS},
        "prev_context": {"wait": 0.30, "research_gift": 0.0, "cycle_mult": 1.0},
        "prev_express_share": 0.0,
        "gross_by_day": {},
    }


_STATE = _new_state()


def _n(x, default=0.0):
    try:
        if isinstance(x, bool):
            return float(int(x))
        return float(x)
    except (TypeError, ValueError, OverflowError):
        return float(default)


def _i(x, default=0):
    try:
        return int(round(_n(x, default)))
    except (TypeError, ValueError, OverflowError):
        return int(default)


def _d(x):
    return x if isinstance(x, dict) else {}


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _std_prices(m):
    st = _d(_d(m.get("list_price_fen")).get("standard"))
    out = {}
    for s in _SKUS:
        v = _i(st.get(s), _BASE[s])
        out[s] = v if v > 0 else _BASE[s]
    return out


def _cycle_multiplier(day):
    cycle = _STATE.get("cycle")
    if not isinstance(cycle, dict):
        return 1.0
    start = _i(cycle.get("window_start"), 10 ** 9)
    end = _i(cycle.get("window_end"), -10 ** 9)
    if start <= day <= end:
        return _clamp(_n(cycle.get("index"), 100.0) / 100.0, 0.65, 1.45)
    return 1.0


def _signal(m, sku, future_day=None, current_day=None):
    """Demand signal.

    Gift interest describes roughly D-2..D+3, while the gift pipeline
    describes D+3..D+8.  Immediate actions therefore use current interest;
    forecasts switch to the pipeline after the first few days.
    """
    panel = _d(m.get("household_panel"))
    respondents = _i(panel.get("respondents"), 0)
    scale = (1200.0 / respondents) if respondents > 0 else 0.0
    if sku == "gift":
        now = _n(m.get("gift_interest_index"), 0)
        pipe = _n(m.get("gift_pipeline_index"), 0)
        holiday = _i(m.get("holiday_delivery_day"), 28)
        signal_day = (_STATE.get("current_day", 0) if future_day is None
                      else future_day)
        if now <= 0 and panel:
            now = _n(panel.get("gift_recent"), 0) * scale
        if pipe <= 0 and panel:
            pipe = _n(panel.get("gift_tentative"), 0) * scale
        research = _STATE["research_gift"]
        if signal_day > holiday:
            # Public gift indices stop at the deadline.  Finished boxes have no
            # terminal recovery, so retain a small clearance signal instead of
            # treating post-deadline demand as exactly zero.
            base = max(0.0, 0.18 * _STATE.get("last_gift_signal", 0.0),
                       0.30 * research)
        elif future_day is None or current_day is None:
            base = max(0.0, now, 0.45 * research)
        else:
            ahead = future_day - current_day
            if ahead <= 3:
                base = max(0.0, now, 0.45 * research)
            elif ahead <= 8:
                base = max(0.0, pipe, 0.70 * research)
            else:
                # Beyond the published pipeline horizon, retain most of its
                # level but do not extrapolate a temporary spike indefinitely.
                base = max(0.0, 0.90 * pipe, 0.35 * now, 0.35 * research)
    else:
        base = _n(m.get("routine_pipeline_index"), 0)
        if base <= 0 and panel:
            base = _n(panel.get("routine_tentative"), 0) * scale
    mult = (_STATE["cycle_mult"] if future_day is None
            else _cycle_multiplier(future_day))
    return max(0.0, base) * mult


def _features(sku, sig, eff, disc, feature, delivery, m, std, express_share=1.0):
    rival_offer = m.get("rival_offer", "none")
    rival = 0.0
    if rival_offer == sku:
        rival = _n(m.get("rival_discount_pct"), 0) / 100.0
    sub = _n(m.get("substitute_index"), 100)
    # A larger share of deal waiters makes a promotion more effective.
    promo = (disc / 100.0) * (0.60 + 1.20 * _STATE["wait"])
    return [
        1.0,
        math.log(max(1.0, sig)),
        math.log(max(1.0, eff) / max(1.0, std)),
        max(0.0, min(1.5, promo)),
        1.0 if feature == sku else 0.0,
        max(0.0, min(1.0, rival)),
        math.log(max(1.0, sub) / 100.0),
        (_clamp(express_share, 0.0, 1.0)
         if (delivery == "express" and sku == "gift") else 0.0),
    ]


def _solve(a, b):
    n = len(b)
    aa = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = col
        for r in range(col + 1, n):
            if abs(aa[r][col]) > abs(aa[piv][col]):
                piv = r
        if abs(aa[piv][col]) < 1e-12:
            continue
        if piv != col:
            aa[col], aa[piv] = aa[piv], aa[col]
        div = aa[col][col]
        for c in range(col, n + 1):
            aa[col][c] /= div
        for r in range(n):
            if r == col:
                continue
            f = aa[r][col]
            if abs(f) < 1e-15:
                continue
            for c in range(col, n + 1):
                aa[r][c] -= f * aa[col][c]
    return [aa[i][n] if abs(aa[i][i]) > 1e-12 else 0.0 for i in range(n)]


def _fit(sku):
    """Fit a regularised response model without letting one day dominate.

    The first observations calibrate scale only.  Price and promotion slopes
    are learned next, and the remaining contextual slopes are unlocked after
    enough observations exist.  This is important because a single censored
    or unusually quiet day must not collapse the whole forecast.
    """
    prior = _PRIOR[sku]
    rows = [s for s in _STATE["samples"] if s.get("sku") == sku]
    n = len(rows)
    if n < 3:
        beta = prior[:]
        lam = 6.0
        num = lam * prior[0]
        for row in rows:
            fixed = 0.0
            for j in range(1, _NF):
                fixed += prior[j] * row["x"][j]
            num += row["y"] - fixed
        beta[0] = num / (lam + n)
        return beta
    if n < 10:
        active = (0, 2, 3)
        lam = 12.0
    else:
        active = tuple(range(_NF))
        lam = 8.0
    k = len(active)
    a = [[0.0] * k for _ in range(k)]
    b = [0.0] * k
    for i, j in enumerate(active):
        a[i][i] = lam
        b[i] = lam * prior[j]
    for row in rows:
        x, y, w = row["x"], row["y"], row.get("w", 1.0)
        for i, j in enumerate(active):
            b[i] += w * x[j] * y
            for q, col in enumerate(active):
                a[i][q] += w * x[j] * x[col]
    sol = _solve(a, b)
    beta = prior[:]
    for i, j in enumerate(active):
        beta[j] = sol[i]
    beta[1] = _clamp(beta[1], 0.25, 2.0)
    beta[2] = _clamp(beta[2], -3.0, -0.25)
    beta[3] = _clamp(beta[3], 0.0, 2.5)
    beta[4] = _clamp(beta[4], -0.3, 0.8)
    beta[5] = _clamp(beta[5], -1.5, 0.3)
    beta[6] = _clamp(beta[6], -1.5, 0.8)
    beta[7] = _clamp(beta[7], -0.3, 0.8)
    return beta


def _predict(beta, sku, sig, eff, disc, feature, delivery, m, std,
             express_share=1.0):
    x = _features(sku, sig, eff, disc, feature, delivery, m, std, express_share)
    z = 0.0
    for j in range(_NF):
        z += beta[j] * x[j]
    return max(0.0, math.expm1(_clamp(z, -8.0, 12.0)))


def _inbound(inbound, day):
    raw = shell = freight = 0
    for k, v in _d(inbound).items():
        try:
            due = int(k)
        except (TypeError, ValueError):
            due = day + 1
        if due <= day or not isinstance(v, dict):
            continue
        raw += max(0, _i(v.get("raw"), 0))
        shell += max(0, _i(v.get("shell"), 0))
        freight += max(0, _i(v.get("freight"), 0))
    return raw, shell, freight


def _future_contract_raw(contract, day):
    total = 0
    rd = contract.get("remaining_deliveries")
    if isinstance(rd, dict):
        for k, v in rd.items():
            try:
                due = int(k)
            except (TypeError, ValueError):
                continue
            if due > day:
                total += max(0, _i(v, 0))
    elif rd is not None:
        total += max(0, _i(rd, 0))
    return total


def _future_shells(day, inbound_shell):
    total = max(0, inbound_shell)
    if day < 12:
        total += 510
    if day < 21:
        total += 590
    return total


def _update_context(obs):
    research = _d(obs.get("research"))
    sample = _i(research.get("sample"), 0)
    if sample > 0:
        _STATE["wait"] = _clamp(_n(research.get("deal_waiters"), 0) / sample, 0.0, 1.0)
        _STATE["research_gift"] = _clamp(
            1200.0 * _n(research.get("gift_within_week"), 0) / sample, 0.0, 500.0)
    else:
        _STATE["wait"] = 0.30
        _STATE["research_gift"] = 0.0
    cycle = obs.get("category_cycle")
    day = _i(obs.get("day"), 1)
    _STATE["current_day"] = day
    _STATE["cycle"] = cycle if isinstance(cycle, dict) else None
    _STATE["cycle_mult"] = _cycle_multiplier(day)
    m = _d(obs.get("market"))
    holiday = _i(m.get("holiday_delivery_day"), 28)
    if day <= holiday:
        observed = max(_n(m.get("gift_interest_index"), 0),
                       0.60 * _n(m.get("gift_pipeline_index"), 0),
                       0.45 * _STATE["research_gift"])
        if observed > 0.0:
            _STATE["last_gift_signal"] = observed


def _record_previous(obs):
    prev = _STATE.get("prev_obs")
    action = _STATE.get("prev_action")
    if not isinstance(prev, dict) or not isinstance(action, dict):
        return
    rec = _d(obs.get("recent"))
    orders = _d(rec.get("orders"))
    if not orders:
        return

    # Adapt auction premiums from the last result.
    auction = _d(rec.get("auction"))
    prev_exchange = _d(_d(prev.get("market")).get("exchange"))
    prev_reserve = _d(action.get("reserve"))
    for key in ("raw", "shell", "freight"):
        req = _d(prev_reserve.get(key))
        requested = _i(req.get("units"), 0)
        if requested <= 0:
            continue
        result = _d(auction.get(key))
        won = max(0, _i(result.get("won"), 0))
        listing = max(1, _i(_d(prev_exchange.get(key)).get("units"), requested))
        target = min(requested, listing)
        taken = max(won, _i(result.get("market_taken"), won))
        prem = _STATE["premium"][key]
        # Raising a bid cannot help when the entire listing was already taken
        # by other bidders.
        if won < 0.70 * target and taken < 0.90 * listing:
            prem += max(20, int(0.25 * prem))
        elif won >= target and taken < 0.90 * listing:
            prem = int(0.85 * prem)
        _STATE["premium"][key] = _clamp(prem, 10, 260)

    # Features for yesterday must use yesterday's research/cycle context.
    current_context = {"wait": _STATE["wait"],
                       "research_gift": _STATE["research_gift"],
                       "cycle_mult": _STATE["cycle_mult"]}
    old_context = _STATE.get("prev_context", current_context)
    _STATE["wait"] = old_context.get("wait", 0.30)
    _STATE["research_gift"] = old_context.get("research_gift", 0.0)
    _STATE["cycle_mult"] = old_context.get("cycle_mult", 1.0)
    pm = _d(prev.get("market"))
    pstock = _d(prev.get("stock"))
    std = _std_prices(pm)
    prices = _d(action.get("prices_fen"))
    promos = _d(action.get("promotions"))
    feature = action.get("feature", "snack")
    delivery = action.get("delivery", "standard")
    packed = max(0, _i(rec.get("packed"), 0))
    qty = {s: max(0, _i(orders.get(s), 0)) for s in _SKUS}
    raw_use = qty["snack"] + 3 * qty["family"] + 5 * packed
    raw_after_pack = _i(pstock.get("raw_units"), 0) - 5 * packed
    raw_censored = raw_after_pack < (qty["snack"] + 3 * qty["family"] + 5)
    gift_censored = _i(pstock.get("gift_boxes"), 0) < qty["gift"] + 2
    for sku in _SKUS:
        if (sku == "gift" and gift_censored) or (sku != "gift" and raw_censored):
            continue
        price = max(1, _i(prices.get(sku), std[sku]))
        disc = 0
        if isinstance(promos.get(sku), dict):
            disc = _clamp(_i(promos[sku].get("discount_pct"), 0), 0, 99)
        eff = max(1, price * (100 - disc) // 100)
        x = _features(sku, _signal(pm, sku), eff, disc, feature, delivery,
                      pm, std[sku], _STATE.get("prev_express_share", 0.0))
        _STATE["samples"].append({
            "sku": sku, "x": x, "y": math.log(qty[sku] + 1.0), "w": 1.0})
    _STATE["wait"] = current_context["wait"]
    _STATE["research_gift"] = current_context["research_gift"]
    _STATE["cycle_mult"] = current_context["cycle_mult"]

    fin = _d(rec.get("finance_fen"))
    gross = _n(fin.get("gross_fen"), 0)
    refund = _n(fin.get("refund_fen"), 0)
    receipt_day = _i(rec.get("day"), 0)
    if receipt_day > 0 and gross > 0:
        _STATE["gross_by_day"][receipt_day] = gross
    # Refunds are posted six days after their order, so match them with the
    # corresponding gross whenever that receipt is available.
    base_gross = _n(_STATE["gross_by_day"].get(receipt_day - 6), 0)
    if base_gross <= 0:
        base_gross = gross
    if base_gross > 0 and refund >= 0:
        rate = _clamp(refund / base_gross, 0.0, 0.30)
        _STATE["refund"] = 0.80 * _STATE["refund"] + 0.20 * rate


def _forecast(obs, betas, std, day, horizon=42):
    """Expected demand; raw excludes post-deadline gift packing."""
    m = _d(obs.get("market"))
    holiday = _i(m.get("holiday_delivery_day"), 28)
    out = {"snack": 0.0, "family": 0.0, "gift": 0.0,
           "gift_pre": 0.0, "raw": 0.0}
    for d in range(day, horizon + 1):
        for sku in _SKUS:
            # _signal already attenuates gift demand after the deadline.
            sig = _signal(m, sku, d, day)
            q = min(25000.0, _predict(betas[sku], sku, sig, std[sku], 0, "", "standard", m, std[sku]))
            out[sku] += q
            if sku == "gift":
                if d <= holiday:
                    out["gift_pre"] += q
                    out["raw"] += 5.0 * q
            else:
                out["raw"] += _USE[sku] * q
    return out


def _refund_rate(obs, sku, delivery, express_share=0.0):
    rate = _STATE["refund"]
    if sku != "gift":
        return _clamp(rate, 0.0, 0.30)
    m = _d(obs.get("market"))
    day = _i(obs.get("day"), 1)
    holiday = _i(m.get("holiday_delivery_day"), 28)
    standard_days = _i(m.get("standard_days"), 3)
    if day > holiday:
        return _clamp(rate, 0.0, 0.30)
    late = day + standard_days - holiday
    standard_risk = rate
    if late >= 1:
        standard_risk += 0.22
    elif late == 0:
        standard_risk += 0.10
    elif late == -1:
        standard_risk += 0.04
    express_risk = rate * 0.80
    share = _clamp(express_share, 0.0, 1.0)
    return _clamp((1.0 - share) * standard_risk + share * express_risk, 0.0, 0.45)


def _net_unit(obs, sku, eff, delivery, express_share=0.0):
    rate = _refund_rate(obs, sku, delivery, express_share)
    dispatch = 460
    if sku == "gift" and delivery == "express":
        dispatch += 520 * _clamp(express_share, 0.0, 1.0)
    # Commission is charged when an order is retained, not on a later refund.
    commission = eff * (1.0 - rate) * 0.05
    reverse = rate * (eff + 300)
    return eff - commission - dispatch - reverse


def _candidate_table(obs, beta, sku, sig, std_price, feature, delivery,
                     raw_shadow, cap, clearance, mults, discounts, days=1,
                     express_share=0.0):
    m = _d(obs.get("market"))
    table = []
    counts = _STATE["action_counts"][sku]
    for mult in mults:
        price = max(1, int(round(std_price * mult)))
        for disc in discounts:
            eff = max(1, price * (100 - disc) // 100)
            q = _predict(beta, sku, sig, eff, disc, feature, delivery, m,
                         std_price, express_share) * days
            q = min(q, max(0.0, cap))
            net = _net_unit(obs, sku, eff, delivery, express_share)
            score = q * (net - (0.0 if sku == "gift" else raw_shadow * _USE[sku]))
            # Expected contribution already values unsold raw at its recovery
            # price and unsold finished boxes at zero.  No extra clearance
            # bonus is justified: it used to force premature deep discounts.
            key = (int(round(mult * 100)), int(disc))
            novelty = 1.0 / math.sqrt(1.0 + counts.get(key, 0))
            if score > 0.0:
                score += 0.012 * std_price * q * novelty
            table.append({"score": score, "price": price, "disc": int(disc),
                          "q": q, "eff": eff, "mult": mult, "key": key})
    return table


def _best_pair(snack_table, family_table, raw_cap, contract_cap=None,
               raw_shadow=0.0):
    best = None
    for a in snack_table:
        for b in family_table:
            used = a["q"] + 3.0 * b["q"]
            if used > raw_cap + 1e-9:
                continue
            score = a["score"] + b["score"]
            if contract_cap is not None:
                # Candidate scores charged recovery on every unit.  Units beyond
                # the long-contract pool are purchased raw with no terminal
                # recovery, so refund that opportunity cost.
                score += raw_shadow * max(0.0, used - contract_cap)
            if best is None or score > best[0]:
                best = (score, a, b)
    if best is not None:
        return best
    # No pair is feasible: retain the better single category and suppress the
    # other one with its highest-price candidate.
    options = []
    for table, use, other in ((snack_table, 1.0, family_table),
                               (family_table, 3.0, snack_table)):
        high = max(table, key=lambda z: z["price"])
        if high["q"] * use <= raw_cap + 1e-9:
            options.append((high["score"], high, max(other, key=lambda z: z["price"])))
    if options:
        return max(options, key=lambda z: z[0])
    a = max(snack_table, key=lambda z: z["price"])
    b = max(family_table, key=lambda z: z["price"])
    return (-1e30, a, b)


def _choose_prices(obs, betas, std, delivery, raw_shadow, raw_cap,
                   box_cap, clearance=False):
    m = _d(obs.get("market"))
    sig = {s: _signal(m, s) for s in _SKUS}
    reserved = max(0, _i(obs.get("reserved_freight"), 0))
    gift_base = _predict(betas["gift"], "gift", sig["gift"], std["gift"], 0, "",
                         delivery, m, std["gift"])
    express_share = 0.0
    if delivery == "express":
        express_share = min(1.0, reserved / max(1.0, gift_base))
    # The published bands are 92% / 100% / 124%; custom prices are allowed,
    # but a much higher anchor is likely to be penalised by shoppers.
    mults = (0.92, 0.96, 1.00, 1.06, 1.12, 1.18, 1.24)
    discounts = (0, 5, 10, 15, 20, 25)
    best = None
    for feat in _SKUS:
        snack = _candidate_table(obs, betas["snack"], "snack", sig["snack"], std["snack"],
                                 feat, delivery, raw_shadow, raw_cap, clearance,
                                 mults, discounts, 1, express_share)
        family = _candidate_table(obs, betas["family"], "family", sig["family"], std["family"],
                                  feat, delivery, raw_shadow, raw_cap / 3.0, clearance,
                                  mults, discounts, 1, express_share)
        # Finished gift boxes are replenishable before the deadline, so very
        # deep discounts transfer surplus to shoppers.  A 20% cap had the best
        # average contribution across low, medium and high elasticity tests.
        gift = _candidate_table(obs, betas["gift"], "gift", sig["gift"], std["gift"],
                                feat, delivery, 0.0, box_cap, clearance,
                                mults, (0, 5, 10, 15, 20), 1, express_share)
        pair_score, a, b = _best_pair(snack, family, raw_cap)
        g = max(gift, key=lambda z: z["score"])
        total = pair_score + g["score"]
        if best is None or total > best[0]:
            best = (total, feat, {"snack": a, "family": b, "gift": g})
    _, feat, chosen = best
    prices = {s: int(chosen[s]["price"]) for s in _SKUS}
    promos = {}
    for s in _SKUS:
        if chosen[s]["disc"] > 0:
            promos[s] = {"discount_pct": int(chosen[s]["disc"])}
    return prices, promos, feat, chosen, float(best[0])


def _remember_actions(chosen):
    for s in _SKUS:
        key = chosen[s]["key"]
        counts = _STATE["action_counts"][s]
        counts[key] = counts.get(key, 0) + 1


def _safe_reserve(cash, requests, priority, envelope_fraction=0.75):
    """Build a reserve action while respecting priority and a cash envelope."""
    remaining = int(max(0, cash) * envelope_fraction)
    out = {}
    order = []
    for key in priority:
        units, bid = requests.get(key, (0, 0))
        units = max(0, int(units)); bid = max(0, int(bid))
        if units <= 0 or bid <= 0 or remaining < bid:
            continue
        units = min(units, remaining // bid)
        if units <= 0:
            continue
        out[key] = {"units": int(units), "bid_fen": int(bid)}
        order.append(key)
        remaining -= units * bid
    return out, order


def _critical_z(p):
    """Piecewise-linear normal quantile, sufficient for a safety factor."""
    table = ((0.01, -2.33), (0.05, -1.64), (0.10, -1.28), (0.20, -0.84),
             (0.30, -0.52), (0.40, -0.25), (0.50, 0.0), (0.60, 0.25),
             (0.70, 0.52), (0.80, 0.84), (0.90, 1.28), (0.95, 1.64),
             (0.99, 2.33))
    p = _clamp(p, table[0][0], table[-1][0])
    for (p0, z0), (p1, z1) in zip(table, table[1:]):
        if p <= p1:
            return z0 + (z1 - z0) * (p - p0) / (p1 - p0)
    return table[-1][1]


def _service_factor(cu, co, spread=0.30):
    """Safety factor from underage and overage costs."""
    cu = max(0.0, cu)
    co = max(0.0, co)
    if cu + co <= 1e-9:
        return 1.60
    critical = cu / (cu + co)
    return _clamp(1.0 + spread * _critical_z(critical), 1.02, 1.62)


def _assignment(obs, need_raw, raw_supply, cash):
    contract = _d(obs.get("contract"))
    offer = _d(contract.get("assignment_offer"))
    eligible = _d(offer.get("eligible_lots"))
    if not offer or not eligible:
        return {}, 0, 0
    unit = _i(contract.get("unit_fen"), 0)
    recovery = _i(contract.get("recovery_fen"), 0)
    minbid = max(1, _i(offer.get("min_bid_fen"), 0))
    fixed = max(0, _i(offer.get("fixed_fee_fen"), 0))
    # Assignment is irreversible.  Retained long-contract raw can be sold to
    # wholesale buyers before delivery, and anything unsold still receives the
    # processor recovery price.  Estimate that option value conservatively:
    # half of surplus raw is assumed wholesaleable near the contract value and
    # half is valued only at terminal recovery.
    retail_value = 1800.0
    prelim_fee = minbid + 0.35 * max(0, unit - recovery - minbid)
    wholesale_value = max(float(recovery), 0.90 * unit)
    retained_option = 0.50 * wholesale_value + 0.50 * recovery
    assignment_margin = unit - retained_option - prelim_fee
    if assignment_margin < max(150.0, 0.10 * unit):
        return {}, 0, 0
    cu = retail_value - unit + prelim_fee
    co = unit - recovery - prelim_fee
    factor = _service_factor(cu, co, 0.30)
    buffered_need = need_raw * factor + 900.0
    excess = int(raw_supply - buffered_need)
    if excess <= 0:
        return {}, 0, 0
    lotcap = _d(offer.get("lot_capacity"))
    lots = []
    tight_day = _i(offer.get("tight_lot_day"), -1)
    for k, v in eligible.items():
        try:
            d = int(k)
        except (TypeError, ValueError):
            continue
        cap = max(0, _i(v, 0))
        if k in lotcap:
            cap = min(cap, max(0, _i(lotcap.get(k), cap)))
        if cap > 0:
            lots.append((d, cap, d == tight_day))
    # Preserve near-term raw and avoid paying a higher common bid for a tight
    # lot when another lot can carry the requested quantity.
    lots.sort(key=lambda z: (z[2], -z[0]))
    request = {}
    # Keep the irreversible request small even when the margin test passes.
    left = min(1500, int(0.85 * excess))
    for d, cap, _is_tight in lots:
        if left <= 0:
            break
        q = min(left, cap)
        request[str(d)] = q
        left -= q
    requested = sum(request.values())
    if requested <= 0 or fixed >= cash:
        return {}, 0, 0
    # Amortise the fixed opening fee over the actual request.  Tiny requests
    # are rejected instead of paying a large fixed fee for little contract
    # relief.
    if (unit - retained_option - prelim_fee - fixed / requested
            < max(150.0, 0.10 * unit)):
        return {}, 0, 0
    capacity = max(0, _i(offer.get("capacity"), requested))
    max_accept = min(requested, capacity)
    # If even the minimum bid cannot cover the requested worst case, trim the
    # actual lot request as well.  Changing only the estimate would be invalid.
    affordable = max(0, (cash - fixed) // max(1, minbid))
    if max_accept > affordable:
        left = affordable
        trimmed = {}
        for lot_key in list(request):
            q = min(left, int(request[lot_key]))
            if q > 0:
                trimmed[lot_key] = q
                left -= q
        request = trimmed
        requested = sum(request.values())
        max_accept = min(requested, capacity)
    if max_accept <= 0:
        return {}, 0, 0
    required_margin = max(150.0, 0.10 * unit)
    recovery_ceiling = unit - recovery - (fixed // max(1, max_accept))
    option_ceiling = (unit - retained_option - required_margin
                      - (fixed // max(1, max_accept)))
    ceiling = int(min(recovery_ceiling, option_ceiling))
    if ceiling < minbid:
        return {}, 0, 0
    band = _clamp(_i(offer.get("processor_interest_band"), 1), 0, 3)
    frac = (0.25, 0.40, 0.56, 0.72)[int(band)]
    tight = tight_day
    if any(int(k) == tight for k in request):
        frac = min(0.80, frac + 0.08)
    bid = max(minbid, int(minbid + (ceiling - minbid) * frac))
    while max_accept > 0 and fixed + bid * max_accept > cash:
        if bid > minbid:
            bid -= 1
        else:
            max_accept -= 1
    if max_accept <= 0 or fixed + bid * max_accept > cash:
        return {}, 0, 0
    return request, bid, fixed + bid * max_accept


def _wholesale(obs, raw_supply, raw_need):
    contract = _d(obs.get("contract"))
    offer = _d(contract.get("offer"))
    if not offer:
        return 0, 0
    units = max(0, _i(offer.get("units"), 0))
    high = _i(offer.get("high_fen"), 0)
    low = _i(offer.get("low_fen"), 0)
    recovery = max(0, _i(contract.get("recovery_fen"), 0))
    floor = max(low, recovery)
    if high < floor:
        return 0, 0
    # The likely accepted tier determines how much retail demand is worth
    # protecting relative to a sure wholesale sale.
    likely_price = low if low >= recovery else high
    retail_value = 1800.0
    factor = _service_factor(retail_value - likely_price,
                             likely_price - recovery, 0.30)
    buffered_need = raw_need * factor + 600.0
    surplus = int(raw_supply - buffered_need)
    qty = max(0, min(units, int(0.90 * surplus)))
    if qty <= 0:
        return 0, 0
    return qty, floor


def _postseason(obs, betas, std, raw_cap, box_cap, contract_cap=None):
    """Optimize a fixed seven-day shelf against terminal raw recovery."""
    m = _d(obs.get("market"))
    contract = _d(obs.get("contract"))
    recovery = max(0, _i(contract.get("recovery_fen"), 0))
    day = _i(obs.get("day"), 35)
    holiday = _i(m.get("holiday_delivery_day"), 28)
    sig = {s: _signal(m, s, day + 1, day) for s in _SKUS}
    # _signal supplies the attenuated post-holiday gift level.
    mults = (0.76, 0.84, 0.92, 1.00, 1.08, 1.16, 1.24)
    discounts = (0, 5, 10, 15, 20, 25)
    # postseason has no feature field, so the daily default (snack) applies.
    snack = _candidate_table(obs, betas["snack"], "snack", sig["snack"], std["snack"],
                             "snack", "standard", recovery, raw_cap, True,
                             mults, discounts, 7)
    family = _candidate_table(obs, betas["family"], "family", sig["family"], std["family"],
                              "snack", "standard", recovery, raw_cap / 3.0, True,
                              mults, discounts, 7)
    gift = _candidate_table(obs, betas["gift"], "gift", sig["gift"], std["gift"],
                            "snack", "standard", 0.0, box_cap, True,
                            mults, (0, 5, 10, 15, 20), 7)
    _, a, b = _best_pair(snack, family, raw_cap, contract_cap, recovery)
    g = max(gift, key=lambda z: z["score"])
    prices = {s: int(c["price"]) for s, c in (("snack", a), ("family", b), ("gift", g))}
    out = {"prices_fen": prices}
    promos = {}
    for s, c in (("snack", a), ("family", b), ("gift", g)):
        if c["disc"] > 0:
            promos[s] = {"discount_pct": int(c["disc"])}
    if promos:
        out["promotions"] = promos
    return out


def _fallback(obs):
    m = _d(obs.get("market")) if isinstance(obs, dict) else {}
    return {"prices_fen": _std_prices(m), "feature": "snack",
            "box_run": 0, "delivery": "standard"}


def decide(observation):
    try:
        if not isinstance(observation, dict):
            return {}
        day = _i(observation.get("day"), _i(observation.get("round"), 1))
        if day <= 1 and _STATE["last_day"] > 1:
            _STATE.clear()
            _STATE.update(_new_state())
        _record_previous(observation)
        _update_context(observation)

        m = _d(observation.get("market"))
        contract = _d(observation.get("contract"))
        stock = _d(observation.get("stock"))
        std = _std_prices(m)
        betas = {s: _fit(s) for s in _SKUS}
        cash = max(0, _i(observation.get("cash_fen"), 0))
        holiday = _i(m.get("holiday_delivery_day"), 28)
        standard_days = _i(m.get("standard_days"), 3)
        reserved_freight = max(0, _i(observation.get("reserved_freight"), 0))
        raw0 = max(0, _i(stock.get("raw_units"), 0))
        boxes0 = max(0, _i(stock.get("gift_boxes"), 0))
        shells0 = max(0, _i(stock.get("shells"), 0))

        fc = _forecast(observation, betas, std, day, 42)
        assembly_capacity = max(0, _i(m.get("assembly_capacity"), 0))
        # Boxes packed on d sell on d+1 and standard delivery must still arrive
        # by the holiday.  Impossible gift demand must not create raw/shell
        # purchases or an oversized assignment decision.
        last_pack_day = holiday - standard_days - 1
        pack_days = max(0, last_pack_day - day + 1)
        max_pre_gift = boxes0 + assembly_capacity * pack_days
        if fc["gift_pre"] > max_pre_gift:
            impossible = fc["gift_pre"] - max_pre_gift
            fc["gift_pre"] = max_pre_gift
            fc["gift"] = max(0.0, fc["gift"] - impossible)
            fc["raw"] = max(0.0, fc["raw"] - 5.0 * impossible)
        late = _d(m.get("late_panel"))
        tentative = max(0, _i(late.get("tentative_orders"), 0))
        # A tentative group buyer is an account, not one retail order.  Keep a
        # deliberately moderate 12-box-equivalent raw allowance per account.
        group_raw = 60.0 * tentative
        origin = _d(m.get("origin_panel"))
        if origin:
            origin_values = [_n(v, 100.0) for v in origin.values()]
            origin_avg = sum(origin_values) / max(1, len(origin_values))
        else:
            origin_avg = 100.0
        gift_daily0 = _predict(betas["gift"], "gift", _signal(m, "gift"),
                               std["gift"], 0, "", "standard", m, std["gift"])
        # Boxes packed today cannot be sold until tomorrow.
        gift_pack_need = max(0.0, fc["gift_pre"] - boxes0)
        core_raw_need = max(0.0, fc["raw"] - 5.0 * min(boxes0, fc["gift_pre"]))
        core_raw_need += group_raw
        if origin_avg < 90.0:
            core_raw_need *= 1.06
        elif origin_avg > 110.0:
            core_raw_need *= 0.97
        # A large buffer is used only for irreversible assignment/wholesale;
        # spot purchases use the much tighter core requirement below.
        raw_need = core_raw_need

        inbound_raw, inbound_shell, inbound_freight = _inbound(observation.get("inbound"), day)
        future_raw = _future_contract_raw(contract, day)
        raw_supply = raw0 + future_raw + inbound_raw
        shell_supply = shells0 + _future_shells(day, inbound_shell)

        recovery = max(0, _i(contract.get("recovery_fen"), 0))
        spot_floor = max(0, _i(_d(_d(m.get("exchange")).get("raw")).get("floor_fen"), 0))
        assignment_lots, assignment_bid, assignment_reserve = ({}, 0, 0)
        if day == 1:
            assignment_lots, assignment_bid, assignment_reserve = _assignment(
                observation, raw_need, raw_supply, cash)
        cash_after_assignment = max(0, cash - assignment_reserve)
        raw_supply_after = raw_supply - sum(assignment_lots.values())
        contract_supply_after = raw0 + future_raw - sum(assignment_lots.values())
        assigned_today = 0
        for lot_key, lot_units in assignment_lots.items():
            try:
                if int(lot_key) <= day:
                    assigned_today += max(0, int(lot_units))
            except (TypeError, ValueError):
                pass
        raw0_plan = max(0, raw0 - assigned_today)

        # Packing plan.  A box packed today is sellable tomorrow, so no packing
        # is useful on or after the holiday deadline.
        gift_sig = _signal(m, "gift")
        gift_daily = _predict(betas["gift"], "gift", gift_sig, std["gift"], 0, "",
                             "standard", m, std["gift"])
        box_run = 0
        # A box packed on day d is sellable on d+1.  With standard delivery it
        # must also leave enough time to arrive by the holiday deadline.
        if day <= last_pack_day:
            cover = max(3.0, standard_days + 1.0)
            capacity = assembly_capacity
            if capacity < gift_daily:
                cover += 2.0
            cover = int(min(cover, max(1, last_pack_day - day + 1)))
            # Plan with a modest promotion and the gift feature; the exact
            # shelf action is optimized later in the same call.
            plan_eff = max(1, std["gift"] * 85 // 100)
            near_demand = 0.0
            for future_day in range(day + 1, day + cover + 1):
                near_demand += _predict(
                    betas["gift"], "gift", _signal(m, "gift", future_day, day),
                    plan_eff, 15, "gift", "standard", m, std["gift"])
            target = min(gift_pack_need, near_demand * 1.05)
            # A newly packed box consumes five loose units and a base shell.
            # Do not pack when its expected contribution is below those costs.
            plan_net = _net_unit(observation, "gift", plan_eff, "standard", 0.0)
            pack_raw_shadow = recovery
            if core_raw_need * 1.10 > raw_supply_after:
                pack_raw_shadow = max(recovery, min(2400, spot_floor + 100))
            if plan_net - 5.0 * pack_raw_shadow - 780.0 <= 0.0:
                target = 0.0
            # Today's sales consume existing boxes before tomorrow's packed
            # boxes become available.
            boxes_left = max(0.0, boxes0 - gift_daily)
            box_run = max(0, int(math.ceil(target - boxes_left)))
            routine_need = (
                _predict(betas["snack"], "snack", _signal(m, "snack"), std["snack"], 0, "",
                         "standard", m, std["snack"]) +
                3.0 * _predict(betas["family"], "family", _signal(m, "family"), std["family"], 0, "",
                               "standard", m, std["family"]))
            raw_for_boxes = max(0, raw0_plan - int(routine_need * 1.50))
            box_run = min(box_run, capacity, shells0, raw_for_boxes // 5)
        raw_cap_today = max(0, raw0_plan - 5 * box_run)

        delivery = "standard"

        ex = _d(m.get("exchange"))
        raw_ex, shell_ex, freight_ex = (_d(ex.get("raw")), _d(ex.get("shell")),
                                        _d(ex.get("freight")))
        # Only buy spot raw for a reasonably likely shortage; excess spot raw
        # has no terminal processor recovery.
        shortage = max(0.0, core_raw_need * 1.12 + 300.0 - raw_supply_after)
        raw_shadow = recovery
        if shortage > 0:
            raw_shadow = max(recovery, min(2400, max(1800, spot_floor + 100)))

        clearance = (day <= holiday and boxes0 > max(20, int(gift_daily * 3.0)))
        prices, promos, feature, chosen, score_std = _choose_prices(
            observation, betas, std, "standard", raw_shadow, raw_cap_today,
            boxes0, clearance)
        express_share = 0.0
        if (reserved_freight > 0 and day <= holiday and boxes0 > 0 and gift_daily > 0.5):
            eprices, epromos, efeature, echosen, score_exp = _choose_prices(
                observation, betas, std, "express", raw_shadow, raw_cap_today,
                boxes0, clearance)
            if score_exp > score_std:
                delivery = "express"
                prices, promos, feature, chosen = eprices, epromos, efeature, echosen
                express_share = min(1.0, reserved_freight / max(1.0, gift_daily))
        _remember_actions(chosen)

        # Auctions.  Premiums adapt after each published result.
        requests = {}
        shell_units = max(0, _i(shell_ex.get("units"), 0))
        shell_due = _i(shell_ex.get("due_day"), day + 3)
        shell_need = gift_pack_need * 1.10 - shell_supply
        if shell_units > 0 and shell_need > 0 and shell_due <= last_pack_day:
            qty = int(min(shell_units, math.ceil(shell_need * 0.80)))
            floor = max(1, _i(shell_ex.get("floor_fen"), 0))
            bid = min(1500, floor + int(_STATE["premium"]["shell"]))
            shell_plan_eff = max(1, std["gift"] * 85 // 100)
            shell_value = (_net_unit(observation, "gift", shell_plan_eff,
                                     "standard", 0.0)
                           - 5.0 * pack_raw_shadow - 360.0 - bid)
            if qty > 0 and bid >= floor and shell_value > 0.0:
                requests["shell"] = (qty, bid)

        raw_units = max(0, _i(raw_ex.get("units"), 0))
        raw_due = _i(raw_ex.get("due_day"), day + 3)
        if raw_units > 0 and shortage > 0 and raw_due <= 42:
            qty = int(min(raw_units, math.ceil(shortage * 0.70)))
            floor = max(1, _i(raw_ex.get("floor_fen"), 0))
            premium = int(_STATE["premium"]["raw"])
            if m.get("raw_dispatch_status") == "tight":
                premium += 25
            origin = _d(m.get("origin_panel"))
            if origin:
                vals = [_n(v, 100) for v in origin.values()]
                avg = sum(vals) / max(1, len(vals))
                premium += -15 if avg > 110 else 20 if avg < 90 else 0
            bid = min(1700, floor + max(10, premium))
            if qty > 0 and bid >= floor:
                requests["raw"] = (qty, bid)

        freight_units = max(0, _i(freight_ex.get("units"), 0))
        freight_due = _i(freight_ex.get("due_day"), day + 3)
        if (freight_units > 0 and holiday - standard_days <= freight_due <= holiday):
            need_freight = gift_daily * 0.80 - reserved_freight - inbound_freight
            qty = int(min(freight_units, math.ceil(max(0.0, need_freight))))
            floor = max(1, _i(freight_ex.get("floor_fen"), 0))
            bid = min(800, floor + int(_STATE["premium"]["freight"]))
            if qty > 0 and bid >= floor:
                requests["freight"] = (qty, bid)

        priority = (["freight", "shell", "raw"] if "freight" in requests
                    else ["shell", "raw", "freight"])
        reserve, reserve_priority = _safe_reserve(
            cash_after_assignment, requests, priority, 0.75)

        action = {
            "prices_fen": {s: max(0, int(prices[s])) for s in _SKUS},
            "feature": feature if feature in _SKUS else "snack",
            "box_run": max(0, int(box_run)),
            "delivery": delivery if delivery in ("standard", "express") else "standard",
        }
        if promos:
            action["promotions"] = {}
            for s in _SKUS:
                if s in promos:
                    action["promotions"][s] = {
                        "discount_pct": int(_clamp(_i(promos[s].get("discount_pct"), 0), 1, 99))}
        if reserve:
            action["reserve"] = reserve
            if len(reserve_priority) > 1:
                action["reserve_priority"] = reserve_priority
        if assignment_lots and assignment_bid > 0:
            action["assign_lots"] = {str(k): int(v) for k, v in assignment_lots.items() if int(v) > 0}
            action["assign_bid_fen"] = int(assignment_bid)

        fq, floor = _wholesale(observation, contract_supply_after, raw_need)
        if fq > 0:
            action["forward_units"] = int(fq)
            action["wholesale_floor_fen"] = max(0, int(floor))

        if day == 35:
            today_raw = chosen["snack"]["q"] + 3.0 * chosen["family"]["q"] + 5.0 * box_run
            today_gift = min(float(boxes0), chosen["gift"]["q"])
            post_raw = max(0.0, raw0_plan - today_raw + inbound_raw + future_raw)
            post_boxes = max(0.0, boxes0 - today_gift)
            post_contract = max(0.0, post_raw - inbound_raw)
            action["postseason"] = _postseason(
                observation, betas, std, post_raw, post_boxes, post_contract)

        if (not bool(observation.get("survey_busy", False))
                and day in (1, 8, 15, 22, 29)):
            action["survey"] = True

        _STATE["prev_obs"] = observation
        _STATE["prev_action"] = action
        _STATE["prev_express_share"] = express_share
        _STATE["prev_context"] = {"wait": _STATE["wait"],
                                  "research_gift": _STATE["research_gift"],
                                  "cycle_mult": _STATE["cycle_mult"]}
        _STATE["last_day"] = day
        return action
    except Exception:
        try:
            action = _fallback(observation)
            if isinstance(observation, dict):
                _STATE["prev_obs"] = observation
                _STATE["prev_action"] = action
                _STATE["prev_express_share"] = 0.0
                _STATE["prev_context"] = {"wait": _STATE["wait"],
                                          "research_gift": _STATE["research_gift"],
                                          "cycle_mult": _STATE["cycle_mult"]}
                _STATE["last_day"] = _i(observation.get("day"), 0)
            return action
        except Exception:
            return {}
