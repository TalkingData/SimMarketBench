# -*- coding: utf-8 -*-
"""Adaptive new-customer acquisition controller.

The module deliberately uses only the documented observation.  All returned
objects are rebuilt from scratch and checked against the action constraints.
"""

import math

SKUS = ("basic", "travel", "premium")
CHANNELS = ("feed", "intent", "opt_in")
SCENE = {"basic": "care", "travel": "portable", "premium": "ritual"}
SLOT = {"basic": ("p1", "p2"), "travel": ("p3", "p4"), "premium": ("p5", "p6")}
BASE_ASSET = {
    ("basic", "feed"): "basic-proof-a",
    ("basic", "intent"): "basic-offer-a",
    ("basic", "opt_in"): "basic-offer-b",
    ("travel", "feed"): "travel-routine-a",
    ("travel", "intent"): "travel-proof-b",
    ("travel", "opt_in"): "travel-offer-a",
    ("premium", "feed"): "premium-proof-a",
    ("premium", "intent"): "premium-offer-a",
    ("premium", "opt_in"): "premium-routine-b",
}
ROUTE_FEE = {"edit": 980000, "reshoot": 2880000}
RESEARCH_FEE = 360000

# Memory is only a convenience; all business data is also reconstructed from
# reports, so a re-initialized process still behaves sensibly.
_MEM = {"promo_result": {}, "last_day": 0}


def _f(x, default=0.0):
    try:
        v = float(x)
        if math.isfinite(v):
            return v
    except (TypeError, ValueError):
        pass
    return default


def _i(x, default=0):
    try:
        return int(x)
    except (TypeError, ValueError):
        return default


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _median(vals, default=1.0):
    a = sorted(float(v) for v in vals if math.isfinite(float(v)))
    if not a:
        return default
    n = len(a)
    return a[n // 2] if n % 2 else 0.5 * (a[n // 2 - 1] + a[n // 2])


def _weighted_median(vals, default=1.0):
    # Values here are already aggregated; ordinary median is sufficient.
    return _median(vals, default)


def _solve_linear(a, b):
    """Small dense Gaussian solve with pivot protection."""
    n = len(b)
    m = [list(a[i]) + [float(b[i])] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-10:
            return None
        m[col], m[piv] = m[piv], m[col]
        pv = m[col][col]
        for j in range(col, n + 1):
            m[col][j] /= pv
        for r in range(n):
            if r == col:
                continue
            fac = m[r][col]
            if abs(fac) < 1e-15:
                continue
            for j in range(col, n + 1):
                m[r][j] -= fac * m[col][j]
    return [m[i][n] for i in range(n)]


def _ridge_fit(points, priors, lambdas):
    """y = intercept(optional) + sum beta_j*x_j, weighted ridge.

    points: (weight, x list, y).  priors/lambdas include the intercept as the
    first coefficient when an intercept is desired.
    """
    k = len(priors)
    a = [[0.0] * k for _ in range(k)]
    b = [0.0] * k
    for w, x, y in points:
        if len(x) != k:
            continue
        for j in range(k):
            b[j] += w * x[j] * y
            for h in range(k):
                a[j][h] += w * x[j] * x[h]
    for j in range(k):
        a[j][j] += lambdas[j]
        b[j] += lambdas[j] * priors[j]
    ans = _solve_linear(a, b)
    if ans is None:
        return list(priors)
    return ans


def _historical(obs):
    """Index published receipts and matured order-day ledgers."""
    reports = obs.get("reports") or []
    by_day = {}
    actions = {}
    for rep in reports:
        if not isinstance(rep, dict):
            continue
        day = _i(rep.get("day"))
        if day > 0:
            by_day[day] = rep
            act = rep.get("action")
            if isinstance(act, dict):
                actions[day] = act

    delivery = []
    spend_day = {}
    sku_spend_day = {}
    chan_spend_day = {}
    asset_use = {}
    for day, rep in by_day.items():
        sp = _i(rep.get("media_spend_fen"))
        spend_day[day] = sp
        act_campaigns = ((actions.get(day) or {}).get("campaigns") or [])
        act_by_id = {c.get("id"): c for c in act_campaigns if isinstance(c, dict)}
        rows = rep.get("campaign_delivery") or []
        for row in rows:
            if not isinstance(row, dict):
                continue
            c = act_by_id.get(row.get("id"), {})
            sku = row.get("sku") or c.get("sku")
            chan = row.get("channel") or c.get("channel")
            asset = row.get("asset_id") or c.get("asset_id")
            sp2 = _i(row.get("spend_fen"))
            imp = _i(row.get("impressions"))
            item = {
                "day": day, "id": row.get("id"), "sku": sku,
                "channel": chan, "asset": asset, "spend": sp2,
                "impressions": imp,
                "sample": _i(row.get("engagement_sample")),
                "engaged": _i(row.get("engaged")),
            }
            delivery.append(item)
            if sku in SKUS:
                sku_spend_day[day] = sku_spend_day.get(day, {})
                sku_spend_day[day][sku] = sku_spend_day[day].get(sku, 0) + sp2
            if chan in CHANNELS:
                chan_spend_day[day] = chan_spend_day.get(day, {})
                chan_spend_day[day][chan] = chan_spend_day[day].get(chan, 0) + sp2
            if asset:
                z = asset_use.setdefault(asset, {"days": 0, "spend": 0, "last": 0})
                z["spend"] += sp2
                z["last"] = max(z["last"], day)
        # Delivery rows can be absent for zero-delivery plans.  The action is
        # still useful for continuity and for detecting target inactivity.
        for c in act_campaigns:
            if isinstance(c, dict) and c.get("asset_id"):
                asset = c["asset_id"]
                z = asset_use.setdefault(asset, {"days": 0, "spend": 0, "last": 0})
                if z["last"] != day:
                    z["days"] += 1
                    z["last"] = day

    matured = {}
    for day, rep in by_day.items():
        mat = rep.get("matured")
        if not isinstance(mat, dict):
            continue
        od = _i(mat.get("order_day"))
        if od <= 0:
            continue
        rec = {"report_day": day, "data": mat}
        matured[od] = rec

    research = []
    for day, rep in by_day.items():
        rr = rep.get("research_result")
        if isinstance(rr, dict):
            research.append(rr)

    return {
        "reports": by_day, "actions": actions, "delivery": delivery,
        "spend_day": spend_day, "sku_spend_day": sku_spend_day,
        "chan_spend_day": chan_spend_day, "matured": matured,
        "research": research, "asset_use": asset_use,
    }


def _ledger(mat, sku=None):
    if sku is None:
        return mat.get("new_customers") or {}
    try:
        return ((mat.get("by_sku") or {}).get(sku) or {}).get("new") or {}
    except AttributeError:
        return {}


def _ledger_values(led):
    gross = _i(led.get("gross_fen"))
    refund = _i(led.get("refund_fen"))
    net = gross - refund
    fee = _i(led.get("channel_fee_fen"))
    cost = _i(led.get("cost_fen"))
    contrib = _i(led.get("contribution_fen"), net - fee - cost)
    signed = _i(led.get("signed_orders"))
    kept = _i(led.get("kept_orders"))
    return {"gross": gross, "refund": refund, "net": net, "fee": fee,
            "cost": cost, "contrib": contrib, "signed": signed, "kept": kept}


def _unit_economics(obs, hist, sku, discount_bps):
    """Expected contribution ratio at the current price and observed refunds."""
    cat = (obs.get("catalog") or {}).get(sku) or {}
    price = _i(cat.get("price_fen"), {"basic": 5900, "travel": 2990, "premium": 9900}[sku])
    fee = _i(cat.get("retained_fee_fen"), {"basic": 295, "travel": 150, "premium": 495}[sku])
    cost = _i(cat.get("unit_cost_fen"), {"basic": 2180, "travel": 1190, "premium": 4150}[sku])
    price = max(1, int(round(price * (10000 - discount_bps) / 10000.0)))

    signed = kept = 0
    net = 0
    contrib = 0
    for od, rec in hist["matured"].items():
        v = _ledger_values(_ledger(rec["data"], sku))
        signed += v["signed"]
        kept += v["kept"]
        net += v["net"]
        contrib += v["contrib"]
    q = 0.82
    if signed >= 8:
        q = _clamp(float(kept) / max(1, signed), 0.55, 0.98)
    # If actual aggregate economics imply a materially different realization,
    # blend that information in as well.
    if signed >= 8 and net > 0 and contrib > -10**12:
        m_hist = _clamp(contrib / float(net), 0.10, 0.70)
        # Convert the observed margin ratio to an approximate q and use it only
        # as a mild correction; direct catalog costs are more reliable.
        be_q = (cost / float(max(1, price))) if price else 0.7
        implied_q = (cost / max(1.0, price - fee - m_hist * price))
        if 0.50 <= implied_q <= 0.99:
            q = 0.65 * q + 0.35 * implied_q

    net_per_signed = q * price
    fee_per_signed = q * fee
    contribution_per_signed = net_per_signed - fee_per_signed - cost
    m = contribution_per_signed / max(1.0, net_per_signed)
    if m < 0.12 or m > 0.72:
        m = {"basic": 0.49, "travel": 0.46, "premium": 0.44}[sku]
    return {"m": m, "be_roas": 1.0 / max(0.12, m),
            "contribution_per_order": max(0.0, contribution_per_signed),
            "price": price, "q": q}


def _demand_signals(obs, hist, day):
    entry = obs.get("entry_interviews") or {}
    raw = {}
    for sku in SKUS:
        scene = SCENE[sku]
        e = entry.get(scene) or {}
        n = _i(e.get("sample"))
        if n > 0:
            short = _f(e.get("brand_shortlisted")) / n
            comp = _f(e.get("comparing")) / n
            other = _f(e.get("other_preferred")) / n
            raw[sku] = 0.55 * short + 0.28 * comp - 0.20 * other
        else:
            raw[sku] = 0.0
    center = _median(list(raw.values()), 0.0)
    rel = {}
    for sku in SKUS:
        if all(_i((entry.get(SCENE[s]) or {}).get("sample")) > 0 for s in SKUS):
            rel[sku] = _clamp(0.90 + 1.15 * (raw[sku] - center), 0.72, 1.30)
        else:
            rel[sku] = 1.0

    # Same-day measured demand research is more direct than opening interviews.
    recent_demand = {}
    for rr in hist["research"]:
        if rr.get("kind") != "demand":
            continue
        md = _i(rr.get("measured_day"))
        if day - md > 5:
            continue
        for scene, val in (rr.get("by_context") or {}).items():
            n = _i((val or {}).get("sample"))
            shopping = _i((val or {}).get("shopping_today"))
            if n > 0:
                age = max(0, day - md)
                recent_demand[scene] = (shopping / float(n), 0.75 ** age)
    for sku in SKUS:
        z = recent_demand.get(SCENE[sku])
        if z:
            rate, w = z
            # Typical shopping_today rates are modest; use a gentle relative
            # adjustment rather than assuming a scale.
            mult = _clamp(0.82 + 0.90 * rate, 0.85, 1.22)
            rel[sku] *= (1.0 - 0.35 * w) + 0.35 * w * mult

    idx = _f(obs.get("category_interest_index"), 100.0) / 100.0
    cyc = obs.get("category_cycle")
    if isinstance(cyc, dict):
        ci = _f(cyc.get("index"), 100.0) / 100.0
        idx = 0.75 * idx + 0.25 * ci
    market = _clamp(0.80 * idx + 0.20, 0.72, 1.22)

    rival = obs.get("rival_activity") or {}
    rival_mult = {"quiet": 1.04, "normal": 1.0, "active": 0.94, "heavy": 0.86}
    scene_rival = {}
    for sku in SKUS:
        scene = SCENE[sku]
        scene_rival[sku] = rival_mult.get(str(rival.get(scene)), 1.0)

    # Latest competitive exposure sample.
    comp_mult = {}
    for rr in reversed(hist["research"]):
        if rr.get("kind") != "competition":
            continue
        if day - _i(rr.get("measured_day")) > 5:
            continue
        for scene, chans in (rr.get("by_context") or {}).items():
            for chan in ("feed", "intent"):
                z = (chans or {}).get(chan) or {}
                n = _i(z.get("sample"))
                rn = _i(z.get("rival_impressions"))
                if n >= 20:
                    share = rn / float(n)
                    comp_mult[(scene, chan)] = _clamp(1.10 - 0.30 * share, 0.82, 1.08)
        break

    # Latest publicly posted channel prices, relative within each scene.
    prices = {}
    for rep in hist["reports"].values():
        pm = rep.get("public_market") or {}
        cp = pm.get("channel_prices_fen") or {}
        if cp:
            prices = cp
    price_mult = {}
    for sku in SKUS:
        scene = SCENE[sku]
        vals = {}
        for chan in ("feed", "intent"):
            v = _f((prices.get(chan) or {}).get(scene))
            if v > 0:
                vals[chan] = v
        med = _median(list(vals.values()), 0.0)
        for chan, v in vals.items():
            if med > 0:
                price_mult[(sku, chan)] = _clamp((med / v) ** 0.22, 0.82, 1.20)
    return {"sku": rel, "market": market, "rival": scene_rival,
            "comp": comp_mult, "price": price_mult}


def _creative_stats(hist, day):
    """Empirical engagement-per-yuan with hierarchical shrinkage."""
    rows = []
    all_rates = []
    chan_rates = {}
    for r in hist["delivery"]:
        if r["day"] >= day:
            continue
        if r["spend"] <= 0 or r["impressions"] <= 0:
            continue
        w = 0.88 ** max(0, day - r["day"])
        rate = None
        if r["sample"] > 0:
            rate = _clamp(r["engaged"] / float(r["sample"]), 0.0, 1.0)
            all_rates.append(rate)
            key = (r["sku"], r["channel"])
            chan_rates.setdefault(key, []).append(rate)
        rows.append((r, w, rate))
    global_rate = _median(all_rates, 0.25)
    chan_median = {k: _median(v, global_rate) for k, v in chan_rates.items()}

    agg = {}
    cand_agg = {}
    for r, w, rate in rows:
        key = (r["sku"], r["channel"], r["asset"])
        a = agg.setdefault(key, {"spend": 0.0, "imp": 0.0, "sample": 0.0,
                                 "engaged": 0.0, "dayset": set(), "last": 0})
        a["spend"] += w * r["spend"]
        a["imp"] += w * r["impressions"]
        a["sample"] += w * r["sample"]
        a["engaged"] += w * r["engaged"]
        a["dayset"].add(r["day"])
        a["last"] = max(a["last"], r["day"])
        ckey = (r["sku"], r["channel"])
        c = cand_agg.setdefault(ckey, {"spend": 0.0, "imp": 0.0,
                                      "sample": 0.0, "engaged": 0.0})
        c["spend"] += w * r["spend"]
        c["imp"] += w * r["impressions"]
        c["sample"] += w * r["sample"]
        c["engaged"] += w * r["engaged"]

    def efficiency(a, prior_rate):
        spend = a["spend"]
        imp = a["imp"]
        if spend <= 0 or imp <= 0:
            return None
        sample = a["sample"]
        engaged = a["engaged"]
        rate = (engaged + 40.0 * prior_rate) / (sample + 40.0)
        # Estimated processed contacts per yuan.  The common sampling fraction
        # cancels when ratios are compared.
        return max(1e-12, rate * imp / spend)

    cand_eff = {}
    for key, c in cand_agg.items():
        pr = chan_median.get(key, global_rate)
        e = efficiency(c, pr)
        if e is not None:
            cand_eff[key] = e
    med_eff = _median(list(cand_eff.values()), 1.0)
    if med_eff <= 0:
        med_eff = 1.0

    asset_eff = {}
    for key, a in agg.items():
        pr = chan_median.get((key[0], key[1]), global_rate)
        e = efficiency(a, pr)
        if e is not None:
            asset_eff[key] = e / med_eff
    return {"asset_ratio": asset_eff, "cand_ratio": cand_eff,
            "median_eff": med_eff, "agg": agg}


def _promo_active_for_sku(hist, sku, day):
    for bd, act in hist["actions"].items():
        ps = act.get("promotion") or []
        if isinstance(ps, dict):
            ps = [ps]
        for p in ps:
            if isinstance(p, dict) and p.get("sku") == sku:
                if bd + 1 <= day <= bd + 3:
                    return True
    return False


def _control_order_days(hist):
    """Days with deliberately zero authorized advertising."""
    out = []
    for day, act in hist["actions"].items():
        cs = act.get("campaigns") or []
        if isinstance(cs, dict):
            cs = [cs]
        authorized = 0
        for c in cs:
            if isinstance(c, dict):
                authorized += max(0, _i(c.get("budget_fen")))
        if authorized == 0 and hist["spend_day"].get(day, 0) == 0:
            # Only scheduled probes count; an empty action on day 28 or a
            # fallback after an exception is not a planned baseline.
            if day in (8, 15, 22):
                out.append(day)
    return sorted(set(out))


def _response_estimates(obs, hist, day, econ):
    """Hierarchical response estimates for nine SKU/channel pairs.

    The dependent variable is actual matured new-customer contribution, not
    attributed GMV.  Spends and contribution are both expressed in million
    fen, so a slope near one means one contribution fen per advertising fen.
    """
    pair_spend = {}
    for r in hist["delivery"]:
        if r.get("sku") in SKUS and r.get("channel") in CHANNELS:
            key = (r["day"], r["sku"], r["channel"])
            pair_spend[key] = pair_spend.get(key, 0.0) + r["spend"]

    sku_r = {}
    pair_r = {}
    baselines = {}
    all_points = {}
    controls = _control_order_days(hist)
    control_values = {}
    for cday in controls:
        rec = hist["matured"].get(cday)
        if not rec:
            continue
        for sku in SKUS:
            raw = _ledger(rec["data"], sku)
            if isinstance(raw, dict):
                control_values.setdefault(sku, []).append(
                    _ledger_values(raw)["contrib"] / 1_000_000.0)
    control_base = {sku: _median(control_values.get(sku, []), None)
                    if control_values.get(sku) else None for sku in SKUS}
    for sku in SKUS:
        pts = []
        for od, rec in hist["matured"].items():
            if od > day - 4:
                continue
            raw = _ledger(rec["data"], sku)
            if not isinstance(raw, dict):
                continue
            # Promotion days identify a different price regime.  They are
            # evaluated separately and excluded from the advertising slope.
            if _promo_active_for_sku(hist, sku, od):
                continue
            led = _ledger_values(raw)
            x = [1.0]
            for chan in CHANNELS:
                x.append(pair_spend.get((od, sku, chan), 0.0) / 1_000_000.0)
            y = led["contrib"] / 1_000_000.0
            w = 0.94 ** max(0, day - od)
            pts.append((w, x, y))
        all_points[sku] = pts
        ys = [p[2] for p in pts]
        prior_b = _median(ys, 0.0)
        # A moderately strong prior prevents sparse channel columns from
        # producing wild recommendations.  The intercept is only weakly
        # shrunk toward the observed median.
        cb = control_base.get(sku)
        if cb is not None:
            prior_b = cb
        priors = [prior_b, 0.90, 0.90, 0.90]
        intercept_lambda = 18.0 if cb is not None else 2.0
        beta = _ridge_fit(pts, priors, [intercept_lambda, 5.0, 5.0, 5.0])
        base = max(0.0, cb if cb is not None else beta[0])
        baselines[sku] = base
        n = len(pts)
        vals = []
        for j, chan in enumerate(CHANNELS):
            raw_b = beta[j + 1]
            # Ridge estimates are stabilized further with a conservative
            # standard-error-style discount as evidence accumulates.
            uncertainty = 0.22 / math.sqrt(n + 2.0)
            low = max(0.0, raw_b - uncertainty)
            val = _clamp(raw_b, 0.0, 2.5)
            low = _clamp(low, 0.0, 2.5)
            pair_r[(sku, chan)] = {"r": val, "r_low": low, "n": n}
            vals.append(val)
        r = sum(vals) / len(vals)
        r_low = sum(pair_r[(sku, c)]["r_low"] for c in CHANNELS) / len(CHANNELS)
        sku_r[sku] = {"r": r, "r_low": r_low, "n": n, "baseline": base}

    # Attributed GMV ROAS is retained as an auction-difficulty and target
    # sanity signal, not treated as incremental sales.
    total_sp = total_attr = 0.0
    for od, rec in hist["matured"].items():
        sp = hist["spend_day"].get(od, 0)
        if sp <= 0:
            continue
        mat = rec["data"]
        a = _i(mat.get("associated_new_net_gmv_fen"), -1)
        if a < 0:
            continue
        total_sp += sp
        total_attr += a
    roas = total_attr / total_sp if total_sp > 0 else None

    # Compare actual new contribution with the control-derived natural level.
    # Promotion days are excluded from *media* efficiency because their lift
    # and margin change would otherwise be misattributed to advertising.
    inc_contrib = 0.0
    inc_sp = 0.0
    recent_contrib = 0.0
    recent_spend = 0.0
    for od, rec in hist["matured"].items():
        sp = hist["spend_day"].get(od, 0)
        if sp <= 0:
            continue
        if any(_promo_active_for_sku(hist, sku, od) for sku in SKUS):
            continue
        mat = rec["data"]
        actual = 0.0
        any_led = False
        for sku in SKUS:
            raw = _ledger(mat, sku)
            if isinstance(raw, dict):
                actual += _ledger_values(raw)["contrib"] / 1_000_000.0
                any_led = True
        if not any_led:
            continue
        natural = sum(baselines.values())
        delta = actual - natural
        sp_m = sp / 1_000_000.0
        inc_contrib += delta
        inc_sp += sp_m
        if od >= day - 10:
            recent_contrib += delta
            recent_spend += sp_m
    service_fees = 0.0
    for rep in hist["reports"].values():
        service_fees += _i(rep.get("service_fee_fen")) / 1_000_000.0
    have_control = any(sku in control_values for sku in SKUS)
    perf = None
    if inc_sp > 0 and have_control:
        # Equivalent of 50k yuan of neutral prior evidence.  Production and
        # research fees are real acquisition costs and must be covered too.
        prior_sp = 5.0
        # Sunk production/research fees must not distort forward media
        # marginal decisions; they are still included in final scoring.
        perf = (inc_contrib + prior_sp) / (inc_sp + prior_sp)
        perf = _clamp(perf, -1.0, 3.0)

    recent_perf = None
    if recent_spend >= 1.0 and have_control:
        recent_perf = recent_contrib / recent_spend
    usable = [sku_r[s] for s in SKUS if sku_r[s]["n"] >= 4]
    marginal = marginal_low = None
    if usable:
        weights = [min(12, z["n"]) for z in usable]
        marginal = sum(z["r"] * w for z, w in zip(usable, weights)) / sum(weights)
        marginal_low = sum(z["r_low"] * w for z, w in zip(usable, weights)) / sum(weights)

    # Keep the old channel key for compatibility with the scoring code; it is
    # now derived from pair-level contribution and typical margins.
    chan_R = {}
    for chan in CHANNELS:
        vals = []
        for sku in SKUS:
            m = max(0.25, econ[sku]["m"])
            vals.append(pair_r[(sku, chan)]["r"] / m)
        chan_R[chan] = sum(vals) / len(vals)

    return {"sku": sku_r, "pair_r": pair_r, "chan_R": chan_R,
            "perf": perf, "recent_perf": recent_perf, "roas": roas, "marginal": marginal,
            "marginal_low": marginal_low,
            "matured_days": len(hist["matured"])}


def _promo_intervals(obs, hist):
    intervals = []
    for p in obs.get("promotions") or []:
        if isinstance(p, dict):
            intervals.append((p.get("sku"), _i(p.get("from_day")), _i(p.get("through_day"))))
    for day, act in hist["actions"].items():
        ps = act.get("promotion") or []
        if isinstance(ps, dict):
            ps = [ps]
        for p in ps:
            if isinstance(p, dict):
                intervals.append((p.get("sku"), day + 1, day + 3))
    return intervals


def _promo_results(obs, hist, day, econ):
    """Evaluate completed three-day tests using matured per-SKU orders."""
    results = dict(_MEM.get("promo_result", {}))
    intervals = []
    for book_day, act in hist["actions"].items():
        ps = act.get("promotion") or []
        if isinstance(ps, dict):
            ps = [ps]
        for p in ps:
            if isinstance(p, dict):
                intervals.append((book_day, p.get("sku"), _i(p.get("discount_bps"))))
    for book_day, sku, disc in intervals:
        key = "%s:%s:%s" % (book_day, sku, disc)
        if key in results:
            continue
        first, last = book_day + 1, book_day + 3
        # Need every promotion day matured.  Order day k appears in an opening
        # report at approximately k+5, so require day >= last+5.
        if day < last + 5:
            continue
        promo_orders, promo_contrib, npro = [], [], 0
        base_orders, base_contrib = [], []
        for od in range(max(1, first - 6), min(day - 1, last + 4) + 1):
            rec = hist["matured"].get(od)
            if not rec:
                continue
            v = _ledger_values(_ledger(rec["data"], sku))
            if v["signed"] <= 0:
                continue
            if first <= od <= last:
                promo_orders.append(v["signed"])
                promo_contrib.append(v["contrib"])
                npro += 1
            elif od < first or od > last:
                # Exclude other promotion intervals from the baseline.
                another = False
                for bd2, s2, d2 in intervals:
                    if s2 == sku and bd2 != book_day and bd2 + 1 <= od <= bd2 + 3:
                        another = True
                if not another:
                    base_orders.append(v["signed"])
                    base_contrib.append(v["contrib"])
        if npro < 2 or len(base_orders) < 3:
            continue
        po = sum(promo_orders) / float(len(promo_orders))
        bo = _median(base_orders, po)
        pc = sum(promo_contrib) / float(len(promo_contrib))
        bc = _median(base_contrib, pc)
        lift = po / max(1.0, bo) - 1.0
        contrib_lift = pc / max(1.0, bc) - 1.0 if bc > 0 else -1.0
        # Required unit lift to compensate for lower margin, using observed
        # current economics as an approximation.
        e = econ.get(sku) or {}
        m0 = max(0.2, e.get("m", 0.47))
        price0 = max(1.0, e.get("price", 5900) / max(0.01, 1.0 - disc / 10000.0))
        q = e.get("q", 0.82)
        fee = (obs.get("catalog") or {}).get(sku, {}).get("retained_fee_fen", 295)
        cost = (obs.get("catalog") or {}).get(sku, {}).get("unit_cost_fen", 2180)
        m1 = max(0.1, (q * price0 * (1 - disc / 10000.0) - q * fee - cost) /
                 max(1.0, q * price0 * (1 - disc / 10000.0)))
        required = m0 / m1 - 1.0
        success = lift > required * 1.10 + 0.02 and contrib_lift > 0.0
        results[key] = {"sku": sku, "discount": disc, "lift": lift,
                        "contrib_lift": contrib_lift, "success": success}
    _MEM["promo_result"] = results
    return results


def _choose_promotion(obs, hist, day, econ, est):
    if day > 25 or day < 12:
        return []
    if est.get("perf") is not None and est["perf"] < 0.88:
        return []
    # A new three-day interval D+1..D+3 must not cover a baseline day.
    for cday in (8, 15, 22):
        if day + 1 <= cday <= day + 3:
            return []
    existing = _promo_intervals(obs, hist)
    # At most one promotion experiment at a time.  Successful SKUs may repeat
    # after evaluation; failed SKUs are not repeatedly subsidized.
    for sku, first, last in existing:
        if first <= day + 3 and last >= day + 1:
            return []
    results = _promo_results(obs, hist, day, econ)
    tested = {}
    for key, r in results.items():
        tested.setdefault(r["sku"], []).append(r)
    pending = False
    for bd, act in hist["actions"].items():
        ps = act.get("promotion") or []
        if isinstance(ps, dict):
            ps = [ps]
        if ps and day < bd + 8:
            pending = True
    if pending:
        return []

    successful = [s for s, rs in tested.items() if any(r["success"] for r in rs)]
    failed = [s for s, rs in tested.items() if rs and not any(r["success"] for r in rs)]
    if successful:
        # Repeat only the proven 5% pulse, and only while paid acquisition is
        # not in severe distress.
        if est["perf"] is not None and est["perf"] < 0.45:
            return []
        candidates = successful
        disc = 500
    else:
        if day < 7 or day > 22:
            return []
        candidates = [s for s in SKUS if s not in failed]
        if not candidates:
            return []
        # Do not start more than three tests; one per SKU.
        if len(tested) >= 3:
            return []
        disc = 500
    rank = []
    for sku in candidates:
        r = est["sku"][sku]["r"]
        demand = _demand_signals(obs, hist, day, )["sku"][sku]
        rank.append((r * 0.6 + demand * 0.4, sku))
    rank.sort(reverse=True)
    if not rank:
        return []
    sku = rank[0][1]
    return [{"sku": sku, "discount_bps": disc}]


def _asset_tenure(hist, day, slot, asset, chan):
    n = 0
    for d in range(day - 1, max(0, day - 12) - 1, -1):
        act = hist["actions"].get(d) or {}
        cs = act.get("campaigns") or []
        found = None
        for c in cs:
            if isinstance(c, dict) and c.get("id") == slot:
                found = c
                break
        if found and found.get("asset_id") == asset and found.get("channel") == chan:
            n += 1
        else:
            break
    return n


def _choose_asset(obs, hist, day, sku, chan, stats, yesterday, slot):
    catalog = obs.get("asset_catalog") or {}
    current = None
    if yesterday:
        for c in yesterday.get("campaigns") or []:
            if isinstance(c, dict) and c.get("id") == slot:
                current = c
                break
    cur_asset = current.get("asset_id") if current else None
    if cur_asset in catalog and (catalog.get(cur_asset) or {}).get("sku") == sku:
        tenure = _asset_tenure(hist, day, slot, cur_asset, chan)
        if tenure < 2:
            return cur_asset

    primary = slot in ("p1", "p3", "p5")
    if primary and day >= 4:
        for aid, meta in catalog.items():
            if not isinstance(meta, dict) or meta.get("sku") != sku:
                continue
            if meta.get("route") not in ("edit", "reshoot"):
                continue
            use = hist["asset_use"].get(aid)
            if ((not use or (use.get("spend", 0) <= 0 and use.get("days", 0) < 2))
                    and meta.get("available_day", 1) <= day):
                return aid

    ratios = stats["asset_ratio"]
    agg = stats["agg"]
    candidates = []
    for aid, a in catalog.items():
        if not isinstance(a, dict) or a.get("sku") != sku:
            continue
        direction = a.get("direction")
        prior = {"feed": {"proof": 1.05, "routine": 1.00, "offer": 0.92},
                 "intent": {"offer": 1.07, "proof": 1.00, "routine": 0.93},
                 "opt_in": {"offer": 1.04, "routine": 1.02, "proof": 0.98}}.get(chan, {}).get(direction, 1.0)
        route = a.get("route")
        if route == "edit":
            prior *= 1.025
        elif route == "reshoot":
            prior *= 1.06
        ratio = ratios.get((sku, chan, aid))
        if ratio is None:
            # Untried creative gets a bounded exploration bonus, with a small
            # preference for versions a then b on the very first day.
            score = prior * 1.10
            if day == 1 and aid.endswith("-b"):
                score *= 0.97
        else:
            score = prior * _clamp(0.72 + 0.30 * ratio, 0.78, 1.30)
            if aid == cur_asset:
                score *= 1.13
            if (agg.get((sku, chan, aid)) or {}).get("last", 0) >= day - 2:
                score *= 1.02
        candidates.append((score, aid))
    if not candidates:
        fallback = BASE_ASSET.get((sku, chan))
        if fallback in catalog and (catalog.get(fallback) or {}).get("sku") == sku:
            return fallback
        return next((a for a, v in catalog.items() if isinstance(v, dict) and v.get("sku") == sku), "")
    candidates.sort(reverse=True)
    return candidates[0][1]


def _choose_production(obs, hist, day, stats, est, budget):
    if day < 12 or day > 23:
        return []
    if est.get("perf") is None or est["perf"] < 0.90:
        return []
    cap = _i((obs.get("production_capacity") or {}).get("available"), 0)
    catalog = obs.get("asset_catalog") or {}
    # Four modest edits in total: two after the initial creative screen and up
    # to two after the produced versions have had time to prove themselves.
    prior_jobs = 0
    prior_fee = 0
    for act in hist["actions"].values():
        rs = act.get("refresh") or []
        if isinstance(rs, dict):
            rs = [rs]
        for r in rs:
            if isinstance(r, dict):
                prior_jobs += 1
                prior_fee += ROUTE_FEE.get(r.get("route"), 980000)
    if prior_jobs >= 6 or prior_fee >= 6_000_000:
        return []
    if prior_jobs >= 4 and (day < 10 or est.get("perf") is None or est["perf"] < 0.95):
        return []
    if day >= 11 and est["perf"] is not None and est["perf"] < 0.85:
        return []
    if cap < 1:
        return []
    if day + 2 > _i(obs.get("rounds"), 28):
        return []
    if budget < 2 * 980000 + RESEARCH_FEE:
        return []

    # Find the best-tested base creative for each SKU, prioritizing SKUs with
    # better estimated contribution response.
    choices = []
    catalog = obs.get("asset_catalog") or {}
    for sku in SKUS:
        best = None
        for aid, a in catalog.items():
            if a.get("sku") != sku or a.get("route") not in ("initial", "edit"):
                continue
            ratio = 1.0
            rs = [v for (s, c, asset), v in stats["asset_ratio"].items()
                  if s == sku and asset == aid]
            if rs:
                ratio = sum(rs) / len(rs)
            score = ratio * (0.7 + 0.3 * est["sku"][sku]["r"])
            if best is None or score > best[0]:
                best = (score, aid)
        if best:
            choices.append((best[0], sku, best[1]))
    choices.sort(reverse=True)
    jobs = []
    used = 0
    chosen_assets = set()
    for score, sku, aid in choices:
        if used >= cap or len(jobs) >= 2:
            break
        if aid in chosen_assets:
            continue
        # At least one day of observations for the initial selection.
        if day <= 4 and hist["asset_use"].get(aid, {}).get("spend", 0) <= 0:
            continue
        if budget - sum(ROUTE_FEE[j["route"]] for j in jobs) < 980000 + RESEARCH_FEE:
            continue
        jobs.append({"base_asset_id": aid, "route": "edit"})
        chosen_assets.add(aid)
        used += 1
        if prior_jobs + len(jobs) >= 6:
            break
    return jobs


def _research_choice(obs, hist, day):
    if day >= 27 or day > 26:
        return None
    if day not in (1, 7, 13, 19, 25):
        return None
    rival = obs.get("rival_activity") or {}
    heavy = sum(1 for v in rival.values() if v in ("heavy", "active"))
    if day in (7, 19, 25) and heavy >= 1:
        return "competition"
    if day == 13:
        return "competition"
    return "demand"


def _yesterday(hist, day):
    return hist["actions"].get(day - 1) or {}


def _allocate(obs, hist, day, selected, scores, econ, est, stats, media_budget):
    """Return campaign objects and actual authorized total."""
    if not selected or media_budget <= 0:
        return []
    weights = {}
    for key in selected:
        sc = max(0.35, scores.get(key, 1.0))
        weights[key] = sc ** 1.35

    # Estimated partner contact capacity acts as a soft authorization cap.
    caps = {}
    board = obs.get("partner_board") or {}
    for sku, chan in selected:
        if chan != "opt_in":
            continue
        p = board.get(sku) or {}
        price = _i(p.get("contact_price_fen"))
        cap = _i(p.get("capacity_estimate"))
        if price > 0 and cap > 0:
            caps[(sku, chan)] = max(150000, int(price * cap * 1.15))

    # Water-filling: fix any candidate above its cap, redistribute the rest.
    # This is O(n^2) with n <= 6 and never iterates over individual fen.
    alloc = {}
    active = list(selected)
    remaining = float(media_budget)
    while active:
        wsum = sum(weights[k] for k in active) or 1.0
        over = []
        provisional = {}
        for k in active:
            v = remaining * weights[k] / wsum
            provisional[k] = v
            if k in caps and v > caps[k]:
                over.append(k)
        if not over:
            for k in active:
                alloc[k] = max(0.0, provisional[k])
            break
        for k in over:
            alloc[k] = float(caps[k])
            remaining -= float(caps[k])
        active = [k for k in active if k not in over]
        if remaining < 0:
            # Numerical edge case only; scale fixed caps down if necessary.
            total_fixed = sum(alloc.values())
            if total_fixed > media_budget and total_fixed > 0:
                fac = media_budget / total_fixed
                for k in alloc:
                    alloc[k] *= fac
            remaining = 0.0
        if not active:
            break

    floors = {k: max(0, int(alloc.get(k, 0.0))) for k in selected}
    # Use largest remainders for at most one extra fen per candidate.  Any
    # residual caused by floating point is assigned in bulk, never in a loop
    # over the number of fen.
    residual = int(media_budget) - sum(floors.values())
    if residual > 0 and selected:
        frac_order = sorted(selected,
                            key=lambda k: alloc.get(k, 0.0) - floors[k],
                            reverse=True)
        q, r = divmod(residual, len(selected))
        for i, k in enumerate(frac_order):
            floors[k] += q + (1 if i < r else 0)

    yesterday = _yesterday(hist, day)
    used_slots = set()
    slot_for = {}
    # Preserve slot identity whenever possible to retain learning continuity.
    for key in selected:
        sku = key[0]
        candidates = list(SLOT[sku])
        old_slot = None
        for c in yesterday.get("campaigns") or []:
            if isinstance(c, dict) and (c.get("sku"), c.get("channel")) == key:
                if c.get("id") in candidates and c.get("id") not in used_slots:
                    old_slot = c.get("id")
                    break
        if old_slot is None:
            old_slot = next((sl for sl in candidates if sl not in used_slots), None)
        if old_slot is None:
            old_slot = next(("p%d" % j for j in range(1, 7)
                             if "p%d" % j not in used_slots), None)
        if old_slot is not None:
            slot_for[key] = old_slot
            used_slots.add(old_slot)

    old_target = {}
    old_asset = {}
    for c in yesterday.get("campaigns") or []:
        if isinstance(c, dict):
            key = (c.get("sku"), c.get("channel"))
            old_target[key] = _i(c.get("target_net_roas_bps"))
            old_asset[c.get("id")] = c.get("asset_id")

    # Prior-day actual spend by slot, used for target relief.
    prev_spend = {}
    prev_imp = {}
    if day > 1:
        rep = hist["reports"].get(day - 1) or {}
        for row in rep.get("campaign_delivery") or []:
            if isinstance(row, dict):
                sid = row.get("id")
                prev_spend[sid] = prev_spend.get(sid, 0) + _i(row.get("spend_fen"))
                prev_imp[sid] = prev_imp.get(sid, 0) + _i(row.get("impressions"))

    campaigns = []
    for key in selected:
        sku, chan = key
        budget = int(floors.get(key, 0))
        if budget < 1:
            continue
        slot = slot_for.get(key)
        if slot is None:
            continue
        asset = _choose_asset(obs, hist, day, sku, chan, stats, yesterday, slot)
        if asset not in (obs.get("asset_catalog") or {}):
            continue
        e = econ[sku]
        be = e["be_roas"]
        prev_t = old_target.get(key, 0)
        is_new_key = key not in incumbent_keys(yesterday)
        # Early exploration should not be choked by an overconfident ROAS
        # floor.  Afterwards target modestly above estimated cash break-even.
        if day <= 5 or is_new_key or len(hist["matured"]) < 2:
            target = 0
        else:
            margin = e["m"]
            # Attribution includes some non-incremental sales, so retain a
            # safety premium over accounting break-even.
            safety = 1.08
            if est.get("roas") is not None:
                observed = est["roas"]
                if observed < be:
                    safety = 1.00
                elif observed > 1.8 * be:
                    safety = 1.14
            target = int(round(be * safety * 100.0) * 100)
            if est.get("perf") is not None and est["perf"] < 0.65:
                target = int(target * 1.06)
            if est.get("perf") is not None and est["perf"] > 1.20:
                target = int(target * 0.98)
            if prev_spend.get(slot, 0) == 0 or prev_imp.get(slot, 0) == 0:
                # No delivery: progressively relax the constraint.  Zero means
                # no minimum, allowing the budget to probe the auction.
                target = 0
        target = int(_clamp(target, 0, 45000))
        campaigns.append({
            "id": slot, "sku": sku, "channel": chan, "asset_id": asset,
            "objective": "new_customer", "budget_fen": budget,
            "target_net_roas_bps": target,
        })
    return campaigns


def incumbent_keys(yesterday):
    out = set()
    for c in yesterday.get("campaigns") or []:
        if isinstance(c, dict):
            out.add((c.get("sku"), c.get("channel")))
    return out


def _decide_impl(observation):
    obs = observation if isinstance(observation, dict) else {}
    day = _i(obs.get("round"), _MEM.get("last_day", 1))
    if day == 1 and (not (obs.get("reports") or []) or _MEM.get("last_day", 0) > 1):
        _MEM["promo_result"] = {}
    day = max(1, min(28, day))
    _MEM["last_day"] = day
    rounds = _i(obs.get("rounds"), 28)
    budget = max(0, _i(obs.get("budget_remaining_fen")))
    hist = _historical(obs)

    discounts = obs.get("active_discounts_bps") or {}
    econ = {sku: _unit_economics(obs, hist, sku, _i(discounts.get(sku))) for sku in SKUS}
    signals = _demand_signals(obs, hist, day)
    est = _response_estimates(obs, hist, day, econ)
    stats = _creative_stats(hist, day)
    severe_stop = (day >= 20 and est.get("perf") is not None
                   and est["perf"] < 0.55
                   and (est.get("recent_perf") is None or est["recent_perf"] < 0.75))

    research = _research_choice(obs, hist, day) if (budget >= RESEARCH_FEE and day not in (8, 15, 22) and not severe_stop) else None
    research_fee = RESEARCH_FEE if research else 0

    # Initial production choice is made after two full days of delivery data.
    production = []
    # Compute a provisional media envelope so production cannot crowd out the
    # entire day's controlled experiment.
    media_cap_before = max(0, budget - research_fee)
    production = [] if (day in (8, 15, 22) or severe_stop) else _choose_production(
        obs, hist, day, stats, est, budget - research_fee)
    production_fee = sum(ROUTE_FEE.get(r.get("route"), 980000) for r in production)
    if production_fee + research_fee > budget:
        production = []
        production_fee = 0
    media_budget = max(0, budget - research_fee - production_fee)

    # Total desired daily media authorization.  Actual spend can be lower.
    remaining_days = max(1, rounds - day + 1)
    fair = media_budget / float(remaining_days)
    perf = est["perf"]
    if day <= 2:
        desired = min(4_200_000.0, media_budget)
    elif day <= 6:
        desired = min(5_200_000.0, media_budget)
    elif perf is None:
        desired = min(6_500_000.0, media_budget)
    elif perf < 0.45:
        desired = min(900_000.0, media_budget)
    elif perf < 0.70:
        desired = min(2_000_000.0, media_budget)
    elif perf < 0.90:
        desired = min(4_000_000.0, media_budget)
    elif perf < 1.05:
        desired = min(8_000_000.0, media_budget)
    elif perf < 1.20:
        desired = min(15_000_000.0, media_budget)
    elif perf < 1.40:
        desired = min(24_000_000.0, media_budget)
    else:
        desired = min(32_000_000.0, media_budget)

    # Category demand shifts desired spending modestly.
    desired *= _clamp(signals["market"], 0.85, 1.15)
    if day >= 9 and est.get("marginal") is not None:
        mr = est.get("marginal", est["marginal"])
        # Mild adjustment; hard shutdown is handled by the separately shrunk
        # global performance estimate.  Never confuse sparse data with zero
        # response before every channel has had a fair sample.
        inc_factor = _clamp(0.65 + 0.55 * (mr - 0.85), 0.40, 1.35)
        desired *= inc_factor
        if est.get("marginal_low", 1.0) < 0.20 and day >= 13:
            desired *= 0.70

    # Ramp constraint based on recent actual delivery, except during the
    # deliberate initial screen.  This prevents one noisy receipt from causing
    # a huge budget jump.
    if day >= 8:
        recent_sp = []
        for d in range(max(1, day - 3), day):
            recent_sp.append(hist["spend_day"].get(d, 0))
        ref = _median(recent_sp, 0.0)
        if ref > 0:
            rp = est.get("recent_perf")
            ramp = 1.55 if (perf is not None and perf > 1.12) else 1.35
            if rp is not None and rp < 0.70:
                ramp = 1.05
            desired = min(desired, max(3_500_000.0, ref * ramp))
        rp = est.get("recent_perf")
        if rp is not None and day >= 13:
            if rp < 0.35:
                desired *= 0.55
            elif rp < 0.70:
                desired *= 0.75
            elif rp > 1.30 and (perf or 0) > 1.0:
                desired *= 1.15

    # Reserve a little room for rounding; all authorizations are integer fen.
    desired = min(float(media_budget), desired)
    desired_i = int(desired)

    # Candidate scoring and portfolio construction.
    board = obs.get("partner_board") or {}
    yesterday = _yesterday(hist, day)
    incumbent = set()
    for c in yesterday.get("campaigns") or []:
        if isinstance(c, dict):
            incumbent.add((c.get("sku"), c.get("channel")))

    scores = {}
    sample_spend = {}
    for r in hist["delivery"]:
        if r["day"] < day - 4:
            continue
        key = (r["sku"], r["channel"])
        sample_spend[key] = sample_spend.get(key, 0) + r["spend"]

    for sku in SKUS:
        for chan in CHANNELS:
            key = (sku, chan)
            base = 1.0
            base *= 0.80 + 0.28 * signals["sku"][sku]
            base *= signals["rival"][sku]
            base *= signals["price"].get((sku, chan), 1.0)
            base *= signals["comp"].get((SCENE[sku], chan), 1.0)
            # Margin structure: travel has slightly less absolute contribution
            # per retained order, premium more but a narrower audience.
            base *= {"basic": 1.04, "travel": 0.96, "premium": 0.97}[sku]
            rr = est["sku"][sku]["r"]
            if est["sku"][sku]["n"] >= 4:
                base *= _clamp((rr / 0.85) ** 0.65, 0.58, 1.65)
            pr = est.get("pair_r", {}).get(key)
            if pr is not None and pr.get("n", 0) >= 5:
                base *= _clamp((pr["r"] / 0.65) ** 0.55, 0.55, 1.75)
            cr = est["chan_R"].get(chan, 2.2)
            if len([p for p in hist["matured"].values()]) >= 5:
                m = max(0.25, econ[sku]["m"])
                base *= _clamp((m * cr / 1.0) ** 0.45, 0.70, 1.42)
            ratio = stats["cand_ratio"].get(key)
            if ratio is not None and ratio > 0:
                # cand_ratio is absolute efficiency, not normalized; derive a
                # relative comparison from the median across candidates.
                rel = ratio / max(1e-12, stats["median_eff"])
                base *= _clamp(rel ** 0.22, 0.80, 1.22)
            if chan == "opt_in":
                p = board.get(sku) or {}
                n = _i(p.get("respondents"))
                if n > 0:
                    need = _i(p.get("need_fit")) / float(n)
                    consider = _i(p.get("already_consider_brand")) / float(n)
                    base *= _clamp(0.84 + 0.36 * need + 0.12 * consider, 0.82, 1.22)
                price = _i(p.get("contact_price_fen"))
                cpo = max(100.0, econ[sku]["contribution_per_order"])
                if price > 0:
                    base *= _clamp((0.18 * cpo / price) ** 0.18, 0.82, 1.18)
                cap = _i(p.get("capacity_estimate"))
                if cap <= 0:
                    base *= 0.55
            pr_n = ((est.get("pair_r", {}).get(key) or {}).get("n", 0))
            if day <= 10 or pr_n < 10:
                h = (day // 2) * 17 + SKUS.index(sku) * 7 + CHANNELS.index(chan) * 13
                pulse = (0.78, 1.00, 1.24)[h % 3]
                base *= pulse
            if key in incumbent:
                base *= 1.10
            spent = sample_spend.get(key, 0)
            if spent <= 0:
                base *= 1.20
            elif spent < 500000:
                base *= 1.10
            scores[key] = max(0.05, base)

    # Initial coverage is deliberate: all SKUs receive feed plus one direct
    # channel; the third channel gets tested on day 3/4.
    selected = []
    if day == 1:
        selected = [("basic", "feed"), ("basic", "opt_in"),
                    ("travel", "feed"), ("travel", "opt_in"),
                    ("premium", "feed"), ("premium", "opt_in")]
    elif day == 2:
        selected = [("basic", "feed"), ("basic", "intent"),
                    ("travel", "feed"), ("travel", "intent"),
                    ("premium", "feed"), ("premium", "intent")]
    else:
        ranked = sorted(scores, key=lambda k: scores[k], reverse=True)
        max_plans = 6
        if perf is not None and perf < 0.55 and day >= 10:
            max_plans = 2
        elif day >= 14 and est.get("recent_perf") is not None and est["recent_perf"] < 0.75:
            max_plans = 3
        elif perf is not None and perf < 0.85 and day >= 12:
            max_plans = 4
        if day >= 26:
            max_plans = min(max_plans, 3)
        elif day >= 24:
            max_plans = min(max_plans, 4)
        chosen = []
        if 3 <= day <= 7:
            for sku in SKUS:
                sku_opts = sorted([k for k in ranked if k[0] == sku],
                                  key=lambda k: scores[k], reverse=True)
                if sku_opts:
                    chosen.append(sku_opts[0])
        for key in ranked:
            if len(chosen) >= max_plans:
                break
            if day >= 24:
                pr = est.get("pair_r", {}).get(key) or {}
                if pr.get("n", 0) < 4 and key not in incumbent:
                    continue
            if key not in chosen:
                chosen.append(key)
        if 3 <= day <= 4:
            for sku in SKUS:
                for chan in CHANNELS:
                    key = (sku, chan)
                    if sample_spend.get(key, 0) == 0 and key not in chosen and len(chosen) < 6:
                        chosen.append(key)
        selected = chosen[:max_plans]

    # If desired media is tiny, avoid six sub-scale authorizations.
    if desired_i < 1_200_000 and len(selected) > 3:
        selected = sorted(selected, key=lambda k: scores[k], reverse=True)[:3]
    if desired_i < 450000 and len(selected) > 1:
        selected = sorted(selected, key=lambda k: scores[k], reverse=True)[:1]

    if day in (8, 15, 22) or severe_stop:
        desired_i = 0
        selected = []
    campaigns = _allocate(obs, hist, day, selected, scores, econ, est,
                          stats, desired_i)

    # Final defensive budget reconciliation.
    camp_sum = sum(max(0, _i(c.get("budget_fen"))) for c in campaigns)
    if camp_sum + production_fee + research_fee > budget:
        excess = camp_sum + production_fee + research_fee - budget
        for c in sorted(campaigns, key=lambda z: z["budget_fen"], reverse=True):
            if excess <= 0:
                break
            take = min(excess, c["budget_fen"])
            c["budget_fen"] -= take
            excess -= take
        campaigns = [c for c in campaigns if c["budget_fen"] > 0]

    action = {"campaigns": campaigns}
    if production:
        action["refresh"] = production
    if research:
        action["research"] = research
    try:
        promo = _choose_promotion(obs, hist, day, econ, est)
        if promo and budget > 0:
            action["promotion"] = promo
    except Exception:
        # Promotions are optional; never jeopardize an otherwise valid action.
        pass
    return action



def decide(observation):
    """Public entry point: any unexpected data issue becomes a valid no-op."""
    try:
        return _decide_impl(observation)
    except Exception:
        try:
            day = _i((observation or {}).get("round"), _MEM.get("last_day", 1))
            # A no-op is always valid; never emit a partially built action.
            return {"campaigns": []}
        except Exception:
            return {}
