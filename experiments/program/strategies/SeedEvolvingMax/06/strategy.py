#!/usr/bin/env python3
"""Adaptive standard-library policy for the 42-day shoe launch.

The controller only uses the public observation and its own in-memory history.
All numbers are defensive because the runner may omit optional empty fields.
"""

import math

SEGS = ("stand", "walk", "office")
SHOES = ("flex", "support")
PAGES = ("look", "fit", "test")
SIZES = tuple(range(36, 44))
DAYS = 42
ARRIVAL_DAYS = (8, 15, 22, 29, 36)

# Product priors.  They are deliberately weak and are replaced by fit receipts.
SHOE_PRIOR = {
    "stand": {"flex": 0.94, "support": 1.13},
    "walk":  {"flex": 1.12, "support": 0.94},
    "office":{"flex": 1.08, "support": 0.98},
}
PAGE_PRIOR = {
    "stand": {"look": 0.94, "fit": 1.02, "test": 1.08},
    "walk":  {"look": 0.96, "fit": 1.00, "test": 1.08},
    "office":{"look": 1.10, "fit": 1.00, "test": 0.96},
}

S = None


def _num(x, default=0.0):
    try:
        if x is None:
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def _int(x, default=0):
    try:
        return int(x)
    except (TypeError, ValueError, OverflowError):
        return default


def _d(x, *keys):
    cur = x
    for k in keys:
        if not isinstance(cur, dict):
            return {}
        cur = cur.get(k)
    return cur if isinstance(cur, dict) else {}


def _g(x, *keys, **kw):
    default = kw.get("default", 0.0)
    cur = x
    for k in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k)
    if cur is None:
        return default
    return cur


def _sum_map(x, keys=SHOES):
    z = {}
    x = x if isinstance(x, dict) else {}
    for k in keys:
        z[k] = _num(x.get(k), 0.0)
    return z


def _new_state():
    return {
        "seen_days": set(),
        "actions": {},          # natural day -> submitted action
        "records": [],          # compact daily sales/finance records
        "seg_orders": {s: 0.0 for s in SEGS},
        "seg_order_days": {s: 0.0 for s in SEGS},
        "seg_paid": {s: 0.0 for s in SEGS},
        "seg_pool": {s: 0.0 for s in SEGS},
        "seg_other": {s: 0.0 for s in SEGS},
        "seg_brand": {s: 0.0 for s in SEGS},
        "conv": {"entries": 20.0, "orders": 2.0},  # weak 9% prior
        "coupon": {},           # coupon bucket -> [entries, orders]
        "coupon_seg": {},
        "combo": {},            # (seg,shoe,page,guide) -> [entries, orders]
        "fit": {},              # (seg,shoe) -> counts
        "fit_by_day": {},
        "size_fit": {h: {str(z): 0.0 for z in SIZES} for h in SHOES},
        "size_orders": {h: {str(z): 0.0 for z in SIZES} for h in SHOES},
        "last_fit_day": 0,
        "research_count": 0,
        "research_requests": 0,
        "research_seen": set(),
        "last_research_field": -1,
        "paid_bid": {s: 0 for s in SEGS},
        "paid_cap": {s: 0 for s in SEGS},
        "agency_bid": 0,
        "agency_req": 0,
        "agency_own": 0,
        "recent_agency": [],
        "last_obs": None,
        "last_action": {},
        "cum_net_fen": 0.0,
        "cum_gross": 0.0,
        "cum_orders": 0.0,
        "cum_entries": 0.0,
        "cum_kept": 0.0,
        "cum_refunds": 0.0,
        "cum_exchanges": 0.0,
        "history_stock": {},
        "arrival_est": {h: {str(z): 0.0 for z in SIZES} for h in SHOES},
        "day_index": 0,
        "last_coupon": 20,
        "explore_page": 0,
        "explore_shoe": 0,
        "pipeline": [],
        "last_day": 0,
        "calls": 0,
        "paid_history": {},
        "last_stock": None,
        "deplete": {h: {str(z): 0.5 for z in SIZES} for h in SHOES},
        "shoe_deplete": {h: 1.0 for h in SHOES},
        "visit_spend_fen": 0,
        "last_expedite": {},
        "paid_stats": {sg: {"clicks": 0.0, "orders": 0.0, "inc_orders": 0.0,
                             "spend_fen": 0.0, "days": 0.0} for sg in SEGS},
    }


def _fit_slot(st, seg, shoe):
    key = (seg, shoe)
    f = st["fit"].get(key)
    if f is None:
        f = {"n": 0.0, "kept": 0.0, "exchanged": 0.0, "refunded": 0.0,
             "size": 0.0, "width": 0.0, "use": 0.0, "change": 0.0,
             "final_n": 0.0, "final_kept": 0.0}
        st["fit"][key] = f
    return f


def _ingest_fittings(st, recent):
    rows = recent.get("fittings") if isinstance(recent, dict) else None
    if not isinstance(rows, list):
        return
    for row in rows:
        if not isinstance(row, dict):
            continue
        seg = row.get("segment")
        shoe = row.get("shoe")
        if seg not in SEGS or shoe not in SHOES:
            continue
        pairs = max(1.0, _num(row.get("pairs"), 1.0))
        attempt = _int(row.get("attempt"), 0)
        outcome = row.get("outcome", "")
        reason = row.get("reason", "")
        f = _fit_slot(st, seg, shoe)
        if attempt == 0:
            f["n"] += pairs
            if outcome == "kept":
                f["kept"] += pairs
            elif outcome == "exchanged":
                f["exchanged"] += pairs
            elif outcome == "refunded":
                f["refunded"] += pairs
            if reason in ("size", "width", "use", "change"):
                f[reason] += pairs
            try:
                size = str(int(row.get("size")))
            except (TypeError, ValueError):
                size = None
            if size in st["size_fit"][shoe]:
                st["size_fit"][shoe][size] += pairs
                if reason == "size" or outcome == "exchanged":
                    st["size_orders"][shoe][size] += 0.0  # already exposed
        elif attempt == 1:
            f["final_n"] += pairs
            if outcome == "kept":
                f["final_kept"] += pairs
        # Exposure by size is the best available proxy for size demand.  Keep a
        # separate cumulative count in size_fit (all first attempts).
        od = _int(row.get("order_day"), 0)
        st["last_fit_day"] = max(st["last_fit_day"], od)


def _ingest_receipt(st, obs):
    day = _int(obs.get("day"), 1)
    recent = obs.get("recent")
    if not isinstance(recent, dict) or not recent:
        return
    rday = _int(recent.get("day"), day - 1)
    if rday <= 0 or rday in st["seen_days"]:
        # Fittings might be absent on a repeated receipt, but there is nothing
        # new to learn from a duplicate.
        return
    st["seen_days"].add(rday)
    act = st["actions"].get(rday, {})
    aud = act.get("audience", "office")
    shoe = act.get("shoe", "flex")
    page = act.get("page", "look")
    guide = act.get("guide", "none")
    coupon = _int(act.get("coupon_yuan"), 0)

    orders = _num(recent.get("gross_orders"), 0)
    entries = _num(recent.get("store_entries"), 0)
    referred = _num(recent.get("referred_orders"), 0)
    consult = _num(recent.get("consultations"), 0)
    kept = _num(recent.get("kept"), 0)
    refunds = _num(recent.get("refunds"), 0)
    exchanges = _num(recent.get("exchanges"), 0)
    finance = _d(recent, "finance_fen")
    visit_fen = _num(finance.get("visit_fen"), 0)
    if visit_fen <= 0:
        visit_fen = _num(_d(obs, "discovery", "last_market").get("paid_fen"), 0)

    if entries > 0:
        # Referred visitors are separately generated; subtract their orders only
        # when they appear likely to be included in store_entries.  A conservative
        # shrinkage avoids overreacting to either convention.
        net_orders = max(0.0, orders)
        st["conv"]["entries"] += entries
        st["conv"]["orders"] += net_orders
        key = (aud, shoe, page, guide)
        c = st["combo"].get(key)
        if c is None:
            c = [8.0, 0.8]
            st["combo"][key] = c
        c[0] += entries
        c[1] += net_orders
        # Coupon response is stored as observed orders per entry.  Segments and
        # pages are accounted for later through a shrinkage model.
        bucket = _coupon_bucket(coupon)
        cp = st["coupon"].get(bucket)
        if cp is None:
            cp = [0.0, 0.0]
            st["coupon"][bucket] = cp
        cp[0] += entries
        cp[1] += net_orders
        cs = st["coupon_seg"].get((aud, bucket))
        if cs is None:
            cs = [0.0, 0.0]
            st["coupon_seg"][(aud, bucket)] = cs
        cs[0] += entries
        cs[1] += net_orders

    lm = _d(obs, "discovery", "last_market")
    if _int(lm.get("day"), rday) == rday:
        for s in SEGS:
            pool = _num(_d(lm, "pool").get(s), 0)
            brand = _num(_d(lm, "brand").get(s), 0)
            other = _num(_d(lm, "other").get(s), 0)
            so = _num(_d(lm, "store_orders").get(s), 0)
            st["seg_pool"][s] += pool
            st["seg_brand"][s] += brand
            st["seg_other"][s] += other
            if s == aud:
                st["seg_paid"][s] += brand
                st["seg_orders"][s] += so
                st["seg_order_days"][s] += 1.0

    aw = _d(recent, "agency_award")
    if aw:
        rec = {
            "turn": _int(aw.get("turn"), rday),
            "for_day": _int(aw.get("for_day"), rday + 1),
            "capacity": _num(aw.get("capacity"), 0),
            "requested": _num(aw.get("requested"), 0),
            "own": _num(aw.get("own"), 0),
            "rival": _num(aw.get("rival"), 0),
            "paid_fen": _num(aw.get("paid_fen"), 0),
            "bid": st["agency_bid"],
        }
        st["recent_agency"].append(rec)
        st["recent_agency"] = st["recent_agency"][-8:]
        st["agency_own"] = rec["own"]

    _ingest_fittings(st, recent)

    net = (
        _num(finance.get("gross_fen"), 0) - _num(finance.get("refund_fen"), 0)
        - _num(finance.get("goods_fen"), 0) - _num(finance.get("outbound_fen"), 0)
        - _num(finance.get("reverse_fen"), 0) - _num(finance.get("commission_fen"), 0)
        - _num(finance.get("consult_fen"), 0) - _num(finance.get("agency_fen"), 0)
        - _num(finance.get("expedite_fen"), 0) - _num(finance.get("research_fen"), 0)
        - _num(finance.get("visit_fen"), 0)
    )
    st["cum_net_fen"] += net
    st["cum_gross"] += _num(finance.get("gross_fen"), 0)
    st["cum_orders"] += orders
    st["cum_entries"] += entries
    st["cum_kept"] += kept
    st["cum_refunds"] += refunds
    st["cum_exchanges"] += exchanges
    st["records"].append({
        "day": rday, "aud": aud, "shoe": shoe, "page": page,
        "guide": guide, "coupon": coupon, "orders": orders,
        "entries": entries, "referred": referred, "kept": kept,
        "refunds": refunds, "exchanges": exchanges, "consult": consult,
        "visit_fen": visit_fen, "net_fen": net,
        "store_orders": {s: _num(_d(lm, "store_orders").get(s), 0) for s in SEGS},
        "brand": {s: _num(_d(lm, "brand").get(s), 0) for s in SEGS},
        "paid_fen": _num(lm.get("paid_fen"), visit_fen),
        "service": recent.get("service_slots", {}),
        "late": bool(_g(obs, "channel", "late_handover", default=False)),
    })
    st["records"] = st["records"][-42:]


def _coupon_bucket(c):
    c = max(0, _int(c, 0))
    if c < 5:
        return 0
    if c < 15:
        return 10
    if c < 25:
        return 20
    if c < 35:
        return 30
    if c < 50:
        return 40
    if c < 70:
        return 60
    return 80


def _research_update(st, obs):
    research = obs.get("research")
    if not isinstance(research, dict) or not research:
        return
    fd = _int(research.get("field_day"), 0)
    if fd > 0 and fd not in st["research_seen"]:
        st["research_seen"].add(fd)
        st["research_count"] += 1
        st["last_research_field"] = max(st["last_research_field"], fd)


def _seg_demand(st, obs):
    heat = _d(obs, "market", "segment_heat")
    intent = _d(obs, "discovery", "intent_index")
    enq = _d(obs, "channel", "enquiries")
    out = {}
    cycle = obs.get("category_cycle") if isinstance(obs.get("category_cycle"), dict) else {}
    cycle_index = max(60.0, min(150.0, _num(cycle.get("index"), 100.0)))
    cycle_factor = (cycle_index / 100.0) ** 0.30
    for s in SEGS:
        h = max(20.0, _num(heat.get(s), 100.0))
        it = max(20.0, _num(intent.get(s), 100.0))
        e = max(0.0, _num(enq.get(s), 0.0))
        # Three-day inquiry samples are noisy and partly duplicate heat.  Use
        # them only as a small independent signal.
        efix = (e + 8.0) ** 0.18
        value = (h / 100.0) ** 0.48 * (it / 100.0) ** 0.42 * efix * cycle_factor
        # Realized selected-segment orders are a useful but lagged signal.
        days = st["seg_order_days"].get(s, 0.0)
        if days >= 1:
            paid = st["seg_paid"].get(s, 0.0)
            orders = st["seg_orders"].get(s, 0.0)
            # Do not compare raw orders across different traffic levels; merely
            # shrink very strong observed order productivity into the score.
            if paid > 30 and orders > 0:
                per_visit = orders / max(1.0, paid)
                factor = min(1.22, max(0.82, 0.82 + 1.8 * per_visit))
                value *= factor
        out[s] = value
    # Keep relative values well behaved if one feed is absent or zero.
    vals = [v for v in out.values() if v > 0]
    if not vals:
        return {s: 1.0 for s in SEGS}
    mean = sum(vals) / len(vals)
    for s in SEGS:
        out[s] = max(0.65, min(1.45, out[s] / mean))
    return out


def _fit_quality(st, seg, shoe):
    f = st["fit"].get((seg, shoe))
    prior = SHOE_PRIOR.get(seg, {}).get(shoe, 1.0)
    if not f or f["n"] < 2:
        return prior, 0.0
    n = f["n"]
    # Exchanges are not failures: they preserve the order if the replacement
    # fits.  Count an exchanged order as 0.62 kept pending its second result.
    good = f["kept"] + 0.62 * f["exchanged"]
    if f["final_n"] > 0:
        # Replace the provisional exchange value with observed final outcomes
        # when available, without double counting first-attempt kept orders.
        final_rate = f["final_kept"] / f["final_n"]
        provisional = f["exchanged"]
        if provisional > 0:
            good = f["kept"] + provisional * final_rate
    q = (good + 4.0 * prior) / (n + 4.0)
    # Width/use problems are strong evidence that the shoe is wrong for this
    # segment even if a few customers eventually keep it.
    mismatch = (f["width"] + f["use"]) / max(1.0, n)
    q *= max(0.78, 1.0 - 0.30 * mismatch)
    return max(0.55, min(1.28, q)), min(1.0, n / 35.0)


def _page_scores(st, obs, seg, shoe):
    purpose = _d(obs, "channel", "inquiry_purpose", seg)
    sample = max(1.0, _num(purpose.get("sample"), 0.0))
    fitq = _num(purpose.get("fit_questions"), 0.0) / sample
    wearq = _num(purpose.get("wear_questions"), 0.0) / sample
    styleq = _num(purpose.get("style_questions"), 0.0) / sample
    scores = dict(PAGE_PRIOR.get(seg, PAGE_PRIOR["office"]))
    scores["fit"] *= 0.88 + 0.34 * min(1.0, fitq / 0.40)
    scores["test"] *= 0.88 + 0.32 * min(1.0, wearq / 0.45)
    scores["look"] *= 0.90 + 0.28 * min(1.0, styleq / 0.45)
    research = obs.get("research") if isinstance(obs.get("research"), dict) else {}
    bs = _d(research, "by_segment", seg)
    rs = max(1.0, _num(bs.get("sample"), 0.0))
    wide = _num(bs.get("wide_foot"), 0.0) / rs
    longw = _num(bs.get("long_walk"), 0.0) / rs
    if shoe == "support":
        scores["fit"] *= 1.0 + 0.10 * wide
        scores["test"] *= 1.0 + 0.05 * longw
    else:
        scores["test"] *= 1.0 + 0.10 * longw
        scores["fit"] *= 1.0 + 0.06 * wide
    # Learned page conversion is deliberately only a modest correction.
    for p in PAGES:
        entries = orders = 0.0
        for (sg, sh, pg, gu), c in st["combo"].items():
            if sg == seg and pg == p:
                entries += c[0]
                orders += c[1]
        if entries >= 45:
            rate = orders / entries
            global_rate = st_global_rate(st)
            ratio = max(0.72, min(1.38, rate / max(0.025, global_rate)))
            weight = min(0.52, entries / 1000.0)
            scores[p] *= (1.0 - weight) + weight * ratio
    return scores


def st_get_combo_items():
    # This tiny indirection keeps _page_scores easy to read and never exposes
    # mutable state outside this module.
    return S["combo"].items() if S is not None else []


def st_global_rate(st):
    e = max(1.0, st["conv"]["entries"])
    return st["conv"]["orders"] / e


def _stock_totals(obs):
    stock = _d(obs, "stock")
    totals = {}
    for h in SHOES:
        m = stock.get(h)
        if not isinstance(m, dict):
            m = {}
        totals[h] = sum(max(0.0, _num(m.get(str(z), m.get(z, 0)), 0.0)) for z in SIZES)
    return totals


def _update_stock_signals(st, obs, day):
    st.setdefault("deplete", {h: {str(z): 0.5 for z in SIZES} for h in SHOES})
    st.setdefault("shoe_deplete", {h: 1.0 for h in SHOES})
    st.setdefault("last_stock", None)
    """Use opening-to-opening stock decreases as early net sales signals.

    Regular-arrival days are skipped because batch sizes are not public.  On
    other days, returned pairs make this a conservative measure of outbound
    demand rather than an exact order count.
    """
    cur = _d(obs, "stock")
    prev = st.get("last_stock")
    arrival_today = day in ARRIVAL_DAYS
    if isinstance(prev, dict) and not arrival_today:
        for h in SHOES:
            for z in SIZES:
                key = str(z)
                a = max(0.0, _num(_d(prev, h).get(key), 0.0))
                b = max(0.0, _num(_d(cur, h).get(key), 0.0))
                decrease = max(0.0, a - b)
                if decrease > 0:
                    old = st["deplete"][h][key]
                    st["deplete"][h][key] = 0.82 * old + min(12.0, decrease)
                    st["shoe_deplete"][h] = 0.90 * st["shoe_deplete"][h] + 0.10 * decrease
    snap = {}
    for h in SHOES:
        snap[h] = {}
        for z in SIZES:
            snap[h][str(z)] = max(0, _int(_d(cur, h).get(str(z), _d(cur, h).get(z, 0)), 0))
    st["last_stock"] = snap


def _size_stock(obs, shoe, size):
    m = _d(obs, "stock", shoe)
    return max(0, _int(m.get(str(size), m.get(size, 0)), 0))


def _stock_factor(obs, shoe):
    stockm = _d(obs, "stock", shoe)
    if not stockm:
        return 0.55
    prior = {36: 0.035, 37: 0.065, 38: 0.110, 39: 0.165,
             40: 0.205, 41: 0.195, 42: 0.140, 43: 0.085}
    total_w = 0.0
    available = 0.0
    for z in SIZES:
        w = prior[z]
        # Slightly adapt to observed size depletion, capped to avoid one
        # stockout eliminating an otherwise viable shoe.
        n = max(0, _int(stockm.get(str(z), stockm.get(z, 0)), 0))
        available += w * min(1.0, n / 4.0)
        total_w += w
    score = available / max(0.001, total_w)
    totals = _stock_totals(obs).get(shoe, 0.0)
    if totals <= 0:
        return 0.15
    if totals < 6:
        score *= 0.65
    return max(0.15, min(1.0, 0.25 + 0.75 * score))


def _expected_salvage(obs, shoe):
    """Average marginal salvage; excess-tier value dominates overstock."""
    vals = []
    stockm = _d(obs, "stock", shoe)
    committed = _d(obs, "season", "committed_regular", shoe)
    day = _int(obs.get("day"), 1)
    future_fraction = max(0.0, (5 - sum(1 for a in ARRIVAL_DAYS if a <= day)) / 5.0)
    for z in SIZES:
        key = str(z)
        cap = max(0.0, _num(_d(obs, "season", "tradein_capacity", shoe).get(key), 0.0))
        first = max(0.0, _num(_d(obs, "season", "tradein_fen", shoe).get(key), 0.0))
        excess = max(0.0, _num(_d(obs, "season", "excess_tradein_fen", shoe).get(key), first))
        stock = max(0.0, _num(stockm.get(key, stockm.get(z, 0)), 0.0))
        stock += max(0.0, _num(committed.get(key), 0.0)) * future_fraction
        # If the high-buyback quota is already exhausted by expected stock,
        # the next sold pair merely avoids an excess-tier clearance unit.
        if stock > cap * 1.05:
            v = excess
        elif stock > cap * 0.70:
            frac = max(0.0, min(1.0, (stock - 0.70 * cap) / max(1.0, 0.35 * cap)))
            v = first * (1.0 - frac) + excess * frac
        else:
            v = first
        vals.append(v)
    return sum(vals) / len(vals) / 100.0


def _aftercare_rates(st, seg, shoe):
    f = st.get("fit", {}).get((seg, shoe))
    keep, returned, exchanged, second_refund = 0.80, 0.24, 0.16, 0.45
    if f and f.get("n", 0) >= 1:
        n = max(1.0, f["n"])
        ex = max(0.0, f.get("exchanged", 0.0))
        rf = max(0.0, f.get("refunded", 0.0))
        kept0 = max(0.0, f.get("kept", 0.0))
        if f.get("final_n", 0) >= 3:
            second_keep = f["final_kept"] / max(1.0, f["final_n"])
            second_refund = 1.0 - second_keep
        emp_keep = (kept0 + ex * (1.0 - second_refund)) / n
        keep = (8.0 * keep + n * emp_keep) / (8.0 + n)
        returned = (8.0 * returned + n * (ex + rf) / n) / (8.0 + n)
        exchanged = (8.0 * exchanged + ex) / (8.0 + n)
    return (max(0.35, min(0.95, keep)), max(0.05, min(0.65, returned)),
            max(0.02, min(0.45, exchanged)), max(0.15, min(0.85, second_refund)))


def _unit_economics(obs, shoe, coupon, seg=None, st=None):
    price = 299.0 if shoe == "flex" else 369.0
    cost = _num(_d(obs, "season", "standard_cost_fen").get(shoe),
                12600 if shoe == "flex" else 16800) / 100.0
    paid = max(0.0, price - coupon)
    salvage = _expected_salvage(obs, shoe)
    if st is not None and seg in SEGS:
        keep, returned, exr, second_refund = _aftercare_rates(st, seg, shoe)
    else:
        keep, returned, exr, second_refund = 0.80, 0.24, 0.16, 0.45
    # Each order gets an initial outbound shipment.  Returns pay reverse
    # freight; exchanges may also need a reshipment and a second return.
    logistics = 8.5 + 11.0 * (returned + exr * second_refund) + 8.5 * exr
    damage = 0.08 * returned
    salvage_loss = salvage * (keep + damage)
    value = keep * paid * 0.95 - logistics - salvage_loss
    return {"paid": paid, "cost": cost, "salvage": salvage, "value": value,
            "keep": keep, "returned": returned, "exchange_rate": exr,
            "logistics": logistics + salvage_loss}


def _coupon_multiplier(st, c, seg=None):
    c = max(0, min(100, _int(c, 0)))
    prior = ((c + 25.0) / 45.0) ** 0.22
    bucket = _coupon_bucket(c)
    corrected = False
    if seg in SEGS:
        cs = st.get("coupon_seg", {}).get((seg, bucket))
        if cs and cs[0] >= 70:
            be = bo = 0.0
            for (sg, sh, pg, gu), cc in st["combo"].items():
                if sg == seg:
                    be += cc[0]
                    bo += cc[1]
            base_rate = bo / max(1.0, be)
            observed = cs[1] / max(1.0, cs[0])
            ratio = max(0.70, min(1.35, observed / max(0.025, base_rate)))
            w = min(0.34, cs[0] / 1800.0)
            prior *= (1.0 - w) + w * ratio
            corrected = True
    cp = st["coupon"].get(bucket)
    if not corrected and cp and cp[0] >= 100:
        ratio = (cp[1] / cp[0]) / max(0.025, st_global_rate(st))
        ratio = max(0.70, min(1.35, ratio))
        w = min(0.26, cp[0] / 2600.0)
        prior *= (1.0 - w) + w * ratio
    return max(0.70, min(1.38, prior))


def _choose_coupon(st, obs, seg, shoe, pressure):
    day = _int(obs.get("day"), 1)
    # Balanced early price experiments while product fit is being learned.
    probe = {d: 20 for d in range(1, 13)}
    probe.update({14: 0, 16: 30, 18: 40, 20: 10, 22: 50})
    if day in probe:
        return probe[day]
    candidates = [0, 10, 20, 30, 40, 50, 60]
    if day >= 30 and pressure > 1.10:
        candidates += [70, 80]
    q = max(0.035, min(0.25, st_global_rate(st))) * _fit_quality(st, seg, shoe)[0]
    best_c, best_score = 20, -1e100
    rival = _int(_g(obs, "market", "rival_offer_yuan", default=0), 0)
    rival_shoe = _g(obs, "market", "rival_focus", default=None)
    for c in candidates:
        econ = _unit_economics(obs, shoe, c, seg, st)
        value = econ["value"]
        if pressure > 1.10:
            value += min(12.0, 5.0 * (pressure - 1.0))
        elif pressure < 0.75:
            value -= min(5.0, 3.0 * (0.8 - pressure))
        if day >= 36 and pressure > 1.25:
            value += min(18.0, 9.0 * (pressure - 1.15))
        score = q * _coupon_multiplier(st, c, seg) * max(8.0, value)
        if rival == c and rival > 0 and rival_shoe == shoe:
            score *= 1.01
        if c > 50 and day < 24:
            score *= 0.97
        if score > best_score:
            best_score, best_c = score, c
    if rival > best_c and rival <= 50 and day > 3 and rival_shoe == shoe:
        best_c = min(50, max(best_c, rival))
    return int(max(0, min(80 if pressure > 1.1 else 60, best_c)))


def _segment_conversion_factor(st, seg):
    entries = orders = 0.0
    for (sg, sh, pg, gu), c in st.get("combo", {}).items():
        if sg == seg:
            entries += max(0.0, c[0] - 8.0)
            orders += max(0.0, c[1] - 0.8)
    if entries < 80:
        return 1.0
    prior_rate = max(0.025, st_global_rate(st))
    smoothed = (orders + 100.0 * prior_rate) / (entries + 100.0)
    ratio = max(0.78, min(1.24, smoothed / prior_rate))
    weight = min(0.55, entries / 1400.0)
    return (1.0 - weight) + weight * ratio


def _choose_shoe_page_guide(st, obs, seg, day, forced_shoe=None, forced_page=None):
    heat = _d(obs, "market", "segment_heat")
    shoe_scores = {}
    for h in SHOES:
        q, confidence = _fit_quality(st, seg, h)
        stockf = _stock_factor(obs, h)
        # A low-stock shoe should not receive the main promotion.
        score = q * (0.35 + 0.65 * stockf)
        # Learned day-level conversion for this shoe and segment.
        entries = orders = 0.0
        for (sg, sh, pg, gu), c in st["combo"].items():
            if sg == seg and sh == h:
                entries += c[0]
                orders += c[1]
        if entries >= 45:
            rate = orders / entries
            ratio = max(0.78, min(1.25, rate / max(0.025, st_global_rate(st))))
            w = min(0.20, entries / 1800.0)
            score *= (1.0 - w) + w * ratio
        shoe_scores[h] = score
    # Deliberate early product exploration: test the non-prior shoe on one day
    # in each segment if its stock is healthy and no evidence is available.
    if day <= 12:
        for h in SHOES:
            n = st["fit"].get((seg, h), {}).get("n", 0.0)
            if n < 3:
                shoe_scores[h] *= 1.04
    shoe = max(SHOES, key=lambda h: shoe_scores[h])
    if forced_shoe in SHOES and _stock_factor(obs, forced_shoe) > 0.30:
        shoe = forced_shoe

    pages = _page_scores(st, obs, seg, shoe)
    if forced_page in PAGES:
        page = forced_page
    else:
        page = max(PAGES, key=lambda p: pages[p])
    # Small amount of page exploration while sample sizes are low.
    if day <= 15:
        for p in PAGES:
            n = sum(c[0] for (sg, sh, pg, gu), c in st["combo"].items() if sg == seg and pg == p)
            if n < 80:
                pages[p] *= 1.035
    if forced_page not in PAGES:
        page = max(PAGES, key=lambda p: pages[p])

    channel = obs.get("channel") if isinstance(obs.get("channel"), dict) else {}
    purpose = _d(channel, "inquiry_purpose", seg)
    sample = max(1.0, _num(purpose.get("sample"), 1.0))
    fit_share = _num(purpose.get("fit_questions"), 0.0) / sample
    slots = _num(channel.get("permanent_slots"), 0.0) + _num(channel.get("temp_slots"), 0.0)
    due = _num(channel.get("aftercare_due"), 0.0)
    late = bool(channel.get("late_handover", False))
    # Consultation is valuable when fit concerns are common and staff are not
    # overwhelmed.  Otherwise a chart preserves checkout capacity.
    research = obs.get("research") if isinstance(obs.get("research"), dict) else {}
    rs = _d(research, "by_segment", seg)
    rsample = max(1.0, _num(rs.get("sample"), 0.0))
    wide_share = _num(rs.get("wide_foot"), 0.0) / rsample if rs.get("sample") else 0.0
    if (fit_share >= 0.27 or wide_share >= 0.28) and slots >= max(8.0, due * 0.55):
        guide = "consult"
    elif fit_share >= 0.48 and not late:
        guide = "consult"
    else:
        guide = "chart"
    if day <= 3:
        guide = "consult" if fit_share >= 0.22 else "chart"
    return shoe, page, guide


def _inventory_pressure(st, obs, shoe=None):
    """Rough end-of-window supply/demand balance, higher means more excess."""
    day = _int(obs.get("day"), 1)
    totals = _stock_totals(obs)
    # Estimate remaining regular arrivals as equal fifths.  committed_regular is
    # the five-batch total and stock already includes arrivals through today.
    arrived = sum(1 for a in ARRIVAL_DAYS if a <= day)
    frac_remaining = max(0.0, (5 - arrived) / 5.0)
    committed = _d(obs, "season", "committed_regular")
    pressure = 1.0
    for h in ((shoe,) if shoe in SHOES else SHOES):
        reg = 0.0
        for z in SIZES:
            reg += _num(_d(committed, h).get(str(z), 0), 0)
        supply_future = reg * frac_remaining
        available = totals.get(h, 0) + supply_future
        # Daily cohort orders by shoe are not directly observed until fittings.
        # Use all recent orders and the selected-shoe history as a proxy.
        recent = st["records"][-7:]
        daily_orders = sum(r["orders"] for r in recent) / max(1.0, len(recent))
        share = 0.60 if h == shoe else 0.40
        for r in recent:
            if r.get("shoe") == h:
                share = 0.80
        remaining_days = max(1, 49 - day)
        demand = max(4.0, daily_orders) * share * remaining_days * 0.82
        ratio = available / max(1.0, demand)
        p = max(0.55, min(2.2, 0.72 + 0.32 * ratio))
        if h == shoe:
            pressure = p
    return pressure


def _choose_restock(st, obs):
    day = _int(obs.get("day"), 1)
    # Emergency-only expediting: limited quantities for nearly unavailable
    # sizes, and never just before a known regular arrival or late in window.
    if day > 39:
        return None
    next_arrival = next((a for a in ARRIVAL_DAYS if a > day), 99)
    if next_arrival <= day + 3:
        return None
    candidates = []
    for h in SHOES:
        for z in SIZES:
            key = str(z)
            stock = _size_stock(obs, h, z)
            avail = max(0, _int(_d(obs, "supply", h).get(key, _d(obs, "supply", h).get(z, 0)), 0))
            if avail <= 0:
                continue
            velocity = st["deplete"][h][key]
            reorder_point = 2 + int(min(6.0, 5.0 * velocity))
            if stock > reorder_point:
                continue
            if (velocity < 0.75 and stock > 1) or (stock > 2 and velocity < 1.10):
                continue
            last_ex = _int(st.get("last_expedite", {}).get(h + ":" + key), -99)
            if day - last_ex < 3:
                continue
            urgency = max(0, 3 - stock) + min(4.0, velocity)
            candidates.append((urgency, h, z, avail, stock))
    if candidates:
        candidates.sort(reverse=True)
        _, h, z, avail, stock = candidates[0]
        velocity = st["deplete"][h][str(z)]
        target = int(math.ceil(3.2 * velocity + 3.0))
        wanted = max(1, target - stock)
        pairs = min(avail, 10, wanted)
        if pairs > 0:
            return {"shoe": h, "size": int(z), "pairs": int(pairs)}
    return None
    day = _int(obs.get("day"), 1)
    if day > 42:
        return None
    supply = _d(obs, "supply")
    candidates = []
    for h in SHOES:
        stockm = _d(obs, "stock", h)
        supplym = _d(supply, h)
        fitn = sum(f["n"] for (sg, sh), f in st["fit"].items() if sh == h)
        for z in SIZES:
            key = str(z)
            avail = max(0, _int(supplym.get(key, supplym.get(z, 0)), 0))
            if avail <= 0:
                continue
            stock = max(0, _int(stockm.get(key, stockm.get(z, 0)), 0))
            # Demand-size weights come from actual first-attempt fittings.  If
            # unavailable, use a broad centred distribution plus buyback value
            # as a signal of retailer-known desirability.
            observed = st["size_fit"][h].get(key, 0.0)
            if fitn >= 12:
                w = (observed + 2.0) / (fitn + 16.0)
            else:
                center = {36: 0.025, 37: 0.055, 38: 0.105, 39: 0.17,
                          40: 0.22, 41: 0.20, 42: 0.14, 43: 0.085}.get(z, 0.08)
                w = center
            trade = _num(_d(obs, "season", "tradein_fen", h).get(key), 0.0)
            w *= 0.85 + 0.15 * min(1.25, trade / max(1.0, _num(_d(obs, "season", "standard_cost_fen").get(h), 12600) * 0.55))
            # Three-day pipeline; late expedites have fewer selling days.
            sell_days = max(0, 49 - (day + 3))
            if sell_days <= 0:
                continue
            expected_daily = max(0.15, _recent_daily_shoe_orders(st, h) * w * 2.8)
            expected_sales = expected_daily * min(sell_days, 12)
            cover = stock + expected_sales * 0.35
            shortage = expected_sales - stock
            cost = _num(_d(obs, "season", "standard_cost_fen").get(h), 12600 if h == "flex" else 16800) / 100.0
            salvage = _num(_d(obs, "season", "excess_tradein_fen", h).get(key), 0.0) / 100.0
            margin = (299 if h == "flex" else 369) * 0.95 - cost - 8.5 - 3.0
            urgency = shortage * max(40.0, margin - salvage)
            # Small early test order to learn supplier dynamics is not needed;
            # only order when a real shortage is projected.
            if shortage <= 0.7 and stock >= 2:
                continue
            score = urgency * (0.7 + min(1.0, avail) * 0.15)
            candidates.append((score, h, z, avail, shortage, expected_sales))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    score, h, z, avail, shortage, expected_sales = candidates[0]
    if score <= 0:
        return None
    pairs = int(min(avail, max(1.0, math.ceil(shortage + 0.8))))
    # Do not make a large speculative buy on a noisy early forecast.
    cap = 4 if day < 8 else (8 if day < 20 else 12)
    pairs = max(1, min(pairs, cap, avail))
    # Avoid repeated expedites for the same size unless it is still depleted.
    return {"shoe": h, "size": int(z), "pairs": pairs}


def _recent_daily_shoe_orders(st, shoe):
    recs = st["records"][-10:]
    if not recs:
        return 2.0 if shoe == "flex" else 1.6
    total = 0.0
    weight = 0.0
    for i, r in enumerate(reversed(recs)):
        w = 0.85 ** i
        # Selected-shoe days give a cleaner rate; other days still contain
        # secondary shoe orders and are downweighted.
        factor = 1.0 if r.get("shoe") == shoe else 0.28
        total += r["orders"] * factor * w
        weight += w
    return max(0.25, total / max(0.5, weight))


def _service_plan(st, obs):
    ch = obs.get("channel") if isinstance(obs.get("channel"), dict) else {}
    perm = max(0, _int(ch.get("permanent_slots"), 0))
    temp = max(0, _int(ch.get("temp_slots"), 0))
    total = perm + temp
    due = max(0, _int(ch.get("aftercare_due"), 0))
    late = bool(ch.get("late_handover", False))
    # Estimate how many due cases could request a size exchange.  Use recent
    # size reasons and exchanges, with a conservative prior.
    size_rate = 0.20
    nsum = 0.0
    sizes = 0.0
    for f in st["fit"].values():
        nsum += f["n"]
        sizes += f["size"]
    if nsum >= 10:
        size_rate = max(0.08, min(0.45, sizes / nsum))
    expected_ex = due * size_rate * 0.82
    if late:
        reserve = int(math.ceil(expected_ex * 1.18))
    else:
        # Unused exchange capacity transfers to pre-sales on early handover,
        # so a full reserve cannot displace checkout work on those days.
        reserve = total
    reserve = max(0, min(total, reserve))
    if total > 0 and reserve > 0:
        pct = min(100, int(math.ceil(100.0 * reserve / total)))
    else:
        pct = 0

    # Bid for tomorrow's capacity only when current workload suggests it can
    # be used.  The final day's shift still handles day-42 aftercare on day 43.
    tom = _d(ch, "tomorrow_agency")
    pool = max(0, _int(tom.get("pool_slots"), 0))
    minbid = max(0, _int(tom.get("min_yuan_per_slot"), 0))
    req = 0
    bid = 0
    day = _int(obs.get("day"), 1)
    if pool > 0 and day <= 42 and st["records"]:
        # Current utilization tells us whether more staff are valuable.
        recent = st["records"][-3:]
        unused = 0.0
        slots = 0.0
        checkout = 0.0
        for r in recent:
            ss = r.get("service") if isinstance(r.get("service"), dict) else {}
            u = _num(ss.get("unused_slots"), -1)
            if u >= 0:
                unused += u
                slots += max(1.0, _num(ss.get("permanent_slots"), 0) + _num(ss.get("temp_slots"), 0))
                checkout += _num(ss.get("checkout_slots"), 0)
        util = 1.0 - unused / slots if slots > 0 else 0.75
        tomorrow_due = max(0.0, due * 1.03 + max(0.0, _recent_order_trend(st)) * 0.35)
        desired = max(0.0, tomorrow_due * 0.62 + 8.0 + 0.45 * max(0.0, _recent_order_trend(st)))
        shortage = max(0.0, desired - (perm * 0.92 + temp * 0.25))
        if util > 0.72 or due > total * 0.72:
            shortage += max(2.0, tomorrow_due * 0.18)
        req = int(min(pool, math.ceil(shortage)))
        if day == 42:
            req = int(min(pool, max(req, math.ceil(due * 0.25))))
        # Avoid paying for a large block if recent staff sat idle.
        if slots > 0 and util < 0.40 and due < total * 0.45:
            req = 0
        if req > 0:
            bid = minbid + 1
            # Raise slightly after being materially under-awarded.
            if st["recent_agency"]:
                last = st["recent_agency"][-1]
                if last.get("own", 0) + 0.5 < min(req, last.get("requested", 0)) and last.get("capacity", 0) > 0:
                    bid = minbid + 3
            # A checkout bottleneck is worth solving aggressively, but never
            # pay an irrational per-slot price relative to order contribution.
            if checkout <= 0 and util > 0.9:
                bid = minbid + 4
            bid = min(bid, 80)
            if minbid + 1 > 80:
                req = 0
                bid = 0
    st["agency_req"] = req
    st["agency_bid"] = bid
    return pct, req, bid


def _recent_order_trend(st):
    recs = st["records"][-5:]
    if not recs:
        return 8.0
    return sum(r["orders"] for r in recs) / len(recs)


def _paid_conversion(st, seg, prior):
    """Shrink toward baseline-adjusted orders per paid first visit."""
    clicks = 0.0
    incremental = 0.0
    spend = 0.0
    baselines = []
    for r in st.get("records", [])[-21:]:
        if r.get("aud") != seg:
            v = _num(r.get("store_orders", {}).get(seg), -1)
            if v >= 0:
                baselines.append(v)
    baseline = 1.0
    if baselines:
        baselines.sort()
        core = baselines[1:-1] if len(baselines) >= 4 else baselines
        baseline = sum(core) / len(core)
    for r in st.get("records", [])[-21:]:
        if r.get("aud") != seg:
            continue
        b = _num(r.get("brand", {}).get(seg), 0.0)
        if b <= 0:
            continue
        clicks += b
        so = _num(r.get("store_orders", {}).get(seg), 0.0)
        incremental += max(0.0, so - baseline)
        spend += _num(r.get("paid_fen"), 0.0) / 100.0
    if clicks < 45:
        return prior, clicks, incremental, spend
    emp = min(0.35, incremental / clicks)
    w = min(0.62, clicks / 450.0)
    return (1.0 - w) * prior + w * emp, clicks, incremental, spend


def _paid_plan(st, obs, seg, shoe, coupon, pressure):
    day = _int(obs.get("day"), 1)
    disc = obs.get("discovery") if isinstance(obs.get("discovery"), dict) else {}
    floor = max(0, _int(_d(disc, "floor_yuan").get(seg), 0))
    wallet = max(0, _int(disc.get("wallet_fen"), 0)) / 100.0
    if floor <= 0 or wallet <= 0:
        return 0, 0
    global_rate = max(0.03, min(0.30, st_global_rate(st)))
    fitq = _fit_quality(st, seg, shoe)[0]
    prior_q = (0.85 * global_rate * fitq * _coupon_multiplier(st, coupon, seg)
               * _segment_conversion_factor(st, seg)
               * (0.30 + 0.70 * _stock_factor(obs, shoe)))
    q, clicks, inc_orders, paid_spend = _paid_conversion(st, seg, prior_q)
    econ = _unit_economics(obs, shoe, coupon, seg, st)
    # A paid visit has some organic-equivalent value but only incremental
    # conversions should set the bid.  The 0.72 shading protects against
    # overpaying in a second-price-like opaque auction.
    expected_order_value = max(35.0, econ["value"])
    max_value = q * expected_order_value
    # Bid well below point-estimate value because conversion and incrementality
    # are uncertain.  A small early exploration premium is the only exception.
    shading = 0.78 if day > 12 else 0.82
    ceiling = int(math.floor(max_value * shading + 0.5))
    ceiling = min(80, ceiling)
    exploration = day <= 16 and clicks < 120
    if floor > ceiling:
        if exploration and floor <= max_value * 1.50 and floor <= 40 and wallet >= floor:
            # Bounded learning sample; at most roughly 1,200 yuan on a segment.
            exploratory_cap = min(1200.0, wallet, max(float(floor), 20.0 * floor))
            return floor, int(math.floor(exploratory_cap))
        return 0, 0
    bid = max(floor, min(ceiling, 55))

    lm = _d(disc, "last_market")
    if _int(lm.get("day"), 0) == day - 1:
        pool = max(0, _int(_d(lm, "pool").get(seg), 0))
        own = max(0, _int(_d(lm, "brand").get(seg), 0))
        other = max(0, _int(_d(lm, "other").get(seg), 0))
        prev_bid = st["paid_bid"].get(seg, 0)
        if own <= 0 and pool > 0 and other >= pool * 0.8 and day > 2:
            bid = min(ceiling, prev_bid + 1 if prev_bid else floor)
        elif own > 0:
            # If we won, test a small reduction; raise only if allocation was
            # tiny relative to the available pool.
            if pool > 20 and own < pool * 0.12 and other > own:
                bid = min(ceiling, max(bid, prev_bid + 1))
            elif own >= pool * 0.30:
                bid = max(floor, min(bid, (prev_bid - 1) if prev_bid > floor else floor))
    # Budget cap: purchase at most a test-sized cohort early, then scale with
    # observed conversion and inventory-clearing need.
    if day <= 2:
        target_spend = min(1800.0, wallet)
    elif day <= 6:
        target_spend = min(3500.0, wallet)
    else:
        # Spend up to a fraction of expected daily gross profit.  Unspent
        # wallet is not a objective.
        daily_orders = _recent_order_trend(st)
        target_spend = min(wallet, max(800.0, daily_orders * expected_order_value * 1.1))
    if clicks >= 90 and inc_orders > 0.5:
        cac = paid_spend / max(0.1, inc_orders)
        if cac > expected_order_value * 1.15:
            target_spend *= 0.45
            bid = min(bid, floor)
        elif cac < expected_order_value * 0.55 and day >= 15 and st["seg_order_days"].get(seg, 0) >= 4:
            target_spend *= 1.80
            last_pool = max(0.0, _num(_d(lm, "pool").get(seg), 0.0))
            if last_pool > 0 and clicks >= 150:
                target_spend = max(target_spend, min(wallet, last_pool * max(bid, floor) * 0.70))
    elif clicks >= 120 and inc_orders <= 0.2:
        target_spend = min(target_spend, 600.0)
        bid = min(bid, floor)
    if day >= 40:
        target_spend *= 0.78
    if pressure > 1.20:
        target_spend *= min(1.45, 0.85 + 0.40 * pressure)
    elif pressure < 0.75:
        target_spend *= 0.72
    # If the calculated economic ceiling is exactly the floor and q is weak,
    # keep only a small exploratory allowance; never spend simply because the
    # platform has allocated a large promotional wallet.
    if max_value < floor * 0.90 and day > 8:
        target_spend = min(target_spend, 350.0)
        bid = min(bid, floor)
    cap = int(max(0, math.floor(target_spend)))
    cap = min(cap, int(wallet))
    if cap < bid:
        # A cap below one expected click is valid but useless; allow one or two
        # clicks only during exploration.
        if day <= 3 and wallet >= bid:
            cap = bid
        else:
            return 0, 0
    st["paid_bid"][seg] = bid
    st["paid_cap"][seg] = cap
    return bid, cap


def _safe_fallback(obs):
    """Always-valid low-risk action if malformed data triggers an exception."""
    a = {}
    try:
        day = _int(obs.get("day"), 1) if isinstance(obs, dict) else 1
        if day <= 42:
            a = {"audience": "walk", "shoe": "flex", "page": "test",
                 "guide": "chart", "coupon_yuan": 20,
                 "service": "exchange", "exchange_reserve_pct": 35,
                 "agency_slots": 0, "agency_bid_yuan": 0,
                 "visit_bid_yuan": 0, "visit_cap_yuan": 0}
    except Exception:
        return {}
    return a


def decide(observation):
    global S
    if not isinstance(observation, dict):
        return {}
    try:
        if S is None:
            S = _new_state()
        st = S
        obs = observation
        day = max(1, min(42, _int(obs.get("day"), 1)))
        if day == 1 and st.get("actions"):
            S = _new_state()
            st = S
        st["day_index"] = day
        st["calls"] = st.get("calls", 0) + 1
        st["last_obs"] = obs
        _ingest_receipt(st, obs)
        _research_update(st, obs)
        _update_stock_signals(st, obs, day)

        demand = _seg_demand(st, obs)
        # Explore all three segments early to overcome noisy intent samples.
        forced_shoe = None
        forced_page = None
        if day <= 12:
            rotation = (
                ("walk", "flex", "test"),
                ("stand", "support", "fit"),
                ("office", "flex", "look"),
                ("walk", "support", "look"),
                ("stand", "flex", "fit"),
                ("office", "support", "test"),
                ("walk", "flex", "fit"),
                ("stand", "support", "test"),
                ("office", "flex", "test"),
                ("walk", "support", "test"),
                ("stand", "flex", "look"),
                ("office", "support", "fit"),
            )
            seg, forced_shoe, forced_page = rotation[day - 1]
        else:
            seg_scores = {}
            for sg in SEGS:
                best_fit = 0.0
                for h in SHOES:
                    fq = _fit_quality(st, sg, h)[0]
                    sf = _stock_factor(obs, h)
                    best_fit = max(best_fit, fq * (0.55 + 0.45 * sf))
                floor = max(1, _int(_d(obs, "discovery", "floor_yuan").get(sg), 10))
                cheap = (10.0 / max(5, floor)) ** 0.12
                convf = _segment_conversion_factor(st, sg)
                seg_scores[sg] = demand[sg] * (0.72 + 0.28 * best_fit) * cheap * convf
            seg = max(SEGS, key=lambda sg: seg_scores[sg])

        shoe, page, guide = _choose_shoe_page_guide(st, obs, seg, day, forced_shoe, forced_page)
        pressure = _inventory_pressure(st, obs, shoe)
        coupon = _choose_coupon(st, obs, seg, shoe, pressure)
        reserve_pct, agency_slots, agency_bid = _service_plan(st, obs)
        visit_bid, visit_cap = _paid_plan(st, obs, seg, shoe, coupon, pressure)

        action = {
            "audience": seg,
            "shoe": shoe,
            "page": page,
            "guide": guide,
            "coupon_yuan": int(max(0, min(90, coupon))),
            "service": "exchange",
            "exchange_reserve_pct": int(reserve_pct),
            "agency_slots": int(max(0, agency_slots)),
            "agency_bid_yuan": int(max(0, agency_bid if agency_slots > 0 else 0)),
            "visit_bid_yuan": int(max(0, visit_bid)),
            "visit_cap_yuan": int(max(0, visit_cap)),
        }
        # Research is cheap relative to a wrong product/page fit.  Commission
        # two independent early samples, then stop to avoid diminishing value.
        busy = bool(obs.get("research_busy", False))
        may_research = (
            not busy and day <= 12 and st.get("research_requests", 0) < 2
            and (st.get("research_requests", 0) == 0 or st.get("research_count", 0) >= 1)
        )
        if may_research:
            action["research"] = True
        else:
            action["research"] = False
        restock = _choose_restock(st, obs)
        if action.get("research"):
            st["research_requests"] = st.get("research_requests", 0) + 1
        if restock:
            action["restock"] = restock
            st.setdefault("last_expedite", {})[restock["shoe"] + ":" + str(restock["size"])] = day
        st["actions"][day] = dict(action)
        st["last_action"] = dict(action)
        st["last_coupon"] = coupon
        return action
    except Exception as exc:
        try:
            if S is not None:
                S["error"] = type(exc).__name__ + ": " + str(exc)
            fb = _safe_fallback(observation)
            if S is not None:
                S["actions"][_int(observation.get("day"), 1)] = dict(fb)
            return fb
        except Exception:
            return {}
