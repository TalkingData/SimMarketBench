# -*- coding: utf-8 -*-
"""Adaptive creator-marketing strategy for the commuter backpack task.

Standard library only.  State is kept in-process across the 35 daily calls.
"""

import math

CREATORS = (
    "tech_lab", "desk_tech", "weekday_style", "capsule_style",
    "city_ride", "weekend_trip", "rail_trip", "office_notes",
)
BRIEFS = ("device", "outfit", "ride", "packing", "organize")

PRICE = 399.0
GOODS = 178.0
DISPATCH = 8.70
COMMISSION_RATE = 0.05
REVERSE_FEE = 9.0
KEEP_PROFIT = PRICE - GOODS - DISPATCH - PRICE * COMMISSION_RATE      # 192.35
REFUND_LOSS = GOODS + DISPATCH + REVERSE_FEE                         # 195.70
PRESALE_KEEP = PRICE - GOODS - 24.0 - DISPATCH - PRICE * COMMISSION_RATE - 36.0
PRESALE_REFUND = GOODS + 24.0 + DISPATCH + REVERSE_FEE
INITIAL_BUDGET = 420000.0

PRIOR_REFUND = 0.22
DEFAULT_CONV = 0.012
EXPLORE_POSTS = 8
EXPLORE_SPEND = 260000.0
MAX_TOTAL_POSTS = 26
MAX_POSTS_PER_CREATOR = 5
MAX_BOOKINGS_PER_DAY = 4
MIN_RESERVE = 800.0

LAG_WEIGHTS = (0.25, 0.20, 0.15, 0.12, 0.09, 0.07, 0.05, 0.04, 0.03)
LAG_CUM = []
_acc = 0.0
for _w in LAG_WEIGHTS:
    _acc += _w
    LAG_CUM.append(_acc)

FIT = {
    "tech": {"device": 1.00, "organize": 0.72, "packing": 0.58,
             "outfit": 0.50, "ride": 0.46},
    "style": {"outfit": 1.00, "packing": 0.72, "organize": 0.66,
              "ride": 0.56, "device": 0.50},
    "ride": {"ride": 1.00, "packing": 0.66, "outfit": 0.64,
             "device": 0.55, "organize": 0.46},
    "travel": {"packing": 1.00, "outfit": 0.70, "device": 0.60,
               "organize": 0.56, "ride": 0.50},
    "office": {"organize": 1.00, "outfit": 0.72, "device": 0.66,
               "packing": 0.56, "ride": 0.42},
}
CREATOR_GROUP = {
    "tech_lab": "tech", "desk_tech": "tech",
    "weekday_style": "style", "capsule_style": "style",
    "city_ride": "ride",
    "weekend_trip": "travel", "rail_trip": "travel",
    "office_notes": "office",
}
NATURAL_BRIEF = {
    "tech": "device", "style": "outfit", "ride": "ride",
    "travel": "packing", "office": "organize",
}

STATE = None


def _clip(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _num(x, default=0.0):
    try:
        if x is None or isinstance(x, bool):
            return float(default)
        return float(x)
    except Exception:
        return float(default)


def _int(x, default=0):
    try:
        if x is None or isinstance(x, bool):
            return int(default)
        return int(round(float(x)))
    except Exception:
        return int(default)


def _median(vals):
    if not vals:
        return 0.0
    v = sorted(vals)
    n = len(v)
    if n % 2:
        return v[n // 2]
    return 0.5 * (v[n // 2 - 1] + v[n // 2])


def _group(creator, category=""):
    if creator in CREATOR_GROUP:
        return CREATOR_GROUP[creator]
    s = (str(creator) + " " + str(category)).lower()
    if any(k in s for k in ("tech", "digit", "数码", "科技", "电子")):
        return "tech"
    if any(k in s for k in ("style", "outfit", "fashion", "穿搭", "时尚")):
        return "style"
    if any(k in s for k in ("ride", "cycle", "bike", "骑行", "单车")):
        return "ride"
    if any(k in s for k in ("travel", "trip", "pack", "旅行", "旅游")):
        return "travel"
    if any(k in s for k in ("office", "work", "职场", "办公", "通勤")):
        return "office"
    return "style"


def _card(obs, c):
    try:
        return (obs.get("creators") or {}).get(c) or {}
    except Exception:
        return {}


def _prior_views(obs, c):
    card = _card(obs, c)
    aud = _num(card.get("audience_estimate"), 1000.0)
    pav = _num(card.get("prior_avg_views"), aud * 0.35)
    ratios = []
    for x in CREATORS:
        k = _card(obs, x)
        a = _num(k.get("audience_estimate"), 0.0)
        p = _num(k.get("prior_avg_views"), 0.0)
        if a > 1.0 and p > 1.0:
            ratios.append(p / a)
    r = _clip(_median(ratios), 0.05, 1.0) if ratios else 0.35
    return max(100.0, 0.85 * pav + 0.15 * aud * r)


def _save_mult(obs):
    vals = []
    for c in CREATORS:
        v = _num(_card(obs, c).get("prior_saves_per_1000_views"), 0.0)
        if v > 0.0:
            vals.append(v)
    med = _median(vals)
    out = {}
    for c in CREATORS:
        v = _num(_card(obs, c).get("prior_saves_per_1000_views"), 0.0)
        if med > 0.0 and v > 0.0:
            out[c] = _clip((v / med) ** 0.25, 0.80, 1.25)
        else:
            out[c] = 1.0
    return out


def _demand_factor(obs):
    m = obs.get("market") or {}
    def avg(key):
        d = m.get(key) or {}
        if not isinstance(d, dict) or not d:
            return 100.0
        vals = [_num(d.get(b), 100.0) for b in BRIEFS if d.get(b) is not None]
        return sum(vals) / len(vals) if vals else 100.0
    return _clip(
        0.50 * avg("shopping_index") / 100.0
        + 0.30 * avg("scene_index") / 100.0
        + 0.20 * avg("feed_index") / 100.0,
        0.50, 1.80,
    )


def _brief_mults(obs, brief):
    m = obs.get("market") or {}
    spon = _num((m.get("sponsored_index") or {}).get(brief), 100.0)
    feed = _num((m.get("feed_index") or {}).get(brief), 100.0)
    scene = _num((m.get("scene_index") or {}).get(brief), 100.0)
    shop = _num((m.get("shopping_index") or {}).get(brief), 100.0)
    vm = 0.45 * spon / 100.0 + 0.30 * feed / 100.0 + 0.25 * scene / 100.0
    cm = 0.60 * shop / 100.0 + 0.22 * scene / 100.0 + 0.18 * feed / 100.0
    cyc = obs.get("category_cycle")
    if isinstance(cyc, dict):
        idx = _num(cyc.get("index"), 100.0)
        f = _clip(0.60 + 0.40 * idx / 100.0, 0.75, 1.25)
        vm *= f
        cm *= f
    subs = (m.get("substitute_yuan") or {})
    sv = [v for v in (_num(x, 0.0) for x in subs.values()) if v > 0.0]
    if sv:
        avg_sub = sum(sv) / len(sv)
        cm *= _clip(1.0 + (avg_sub - PRICE) / 1400.0, 0.82, 1.18)
    cp = obs.get("comparison_panel") or {}
    sampled = _num(cp.get("sampled"), 0.0)
    if sampled >= 20.0:
        share = _num(cp.get("brand"), 0.0) / sampled
        cm *= _clip(1.0 + 0.4 * (share / 0.30 - 1.0), 0.85, 1.15)
    return _clip(vm, 0.50, 1.80), _clip(cm, 0.50, 1.80)


def _panel_quality(p, refs):
    sr = max(1.0, _num(p.get("surveyed"), 1.0))
    ir = (max(0.0, _num(p.get("intending"), 0.0)) + 1.5) / (sr + 15.0)
    dr = (max(0.0, _num(p.get("opened_details"), 0.0)) + 1.5) / (sr + 15.0)
    ri, rd = refs
    q = 0.65 * ir / max(0.01, ri) + 0.35 * dr / max(0.01, rd)
    return _clip(q, 0.25, 2.50)


def _panel_refs(panels):
    if len(panels) >= 3:
        a, b = [], []
        for p in panels:
            sr = max(1.0, _num(p.get("surveyed"), 1.0))
            a.append((max(0.0, _num(p.get("intending"), 0.0)) + 1.5) / (sr + 15.0))
            b.append((max(0.0, _num(p.get("opened_details"), 0.0)) + 1.5) / (sr + 15.0))
        return max(0.01, _median(a)), max(0.01, _median(b))
    return 0.10, 0.08


def _maturity(post_day, yesterday):
    lag = min(yesterday, 49) - post_day
    if lag <= 0:
        return 0.0
    if lag >= 9:
        return 1.0
    return LAG_CUM[lag - 1]


def _window_mult(slot_day):
    return _maturity(slot_day, 49)

def _reset(obs):
    global STATE
    STATE = {
        "posts": {},
        "panels": {},
        "claims": {c: 0.0 for c in CREATORS},
        "orders_by_day": {},
        "refund_orders": 0.0,
        "refund_returns": 0.0,
        "last_recent_day": 0,
        "pending": {},
        "outbid": {c: 0 for c in CREATORS},
        "presale_signed": 0,
        "presale_count": 0,
    }


def _key(creator, brief, day):
    return (str(creator), str(brief), int(day))


def _merge_post(c, b, d):
    if not c or not b or d <= 0:
        return
    k = _key(c, b, d)
    if k not in STATE["posts"]:
        STATE["posts"][k] = {"creator": c, "brief": b, "day": int(d)}


def _update(obs):
    global STATE
    day = _int(obs.get("day"), 1)
    if STATE is None or day == 1 or day < _int(STATE.get("seen_day"), 0):
        _reset(obs)
    STATE["seen_day"] = day

    for p in (obs.get("ongoing") or []):
        _merge_post(p.get("creator"), p.get("brief"), _int(p.get("day"), 0))

    for p in (obs.get("post_panels") or []):
        c = p.get("creator")
        b = p.get("brief")
        d = _int(p.get("post_day"), 0)
        if not c or not b or d <= 0:
            continue
        k = _key(c, b, d)
        STATE["panels"][k] = p
        _merge_post(c, b, d)

    pr = obs.get("presale_receipt")
    if isinstance(pr, dict):
        for row in (pr.get("signed") or []):
            if row.get("creator") and _int(row.get("slot_day"), 0) > 0:
                STATE["presale_signed"] += 1
        # Only count each signed row once; receipts are daily and preserve
        # historical signed rows only for the previous day.

    rec = obs.get("recent") or {}
    if isinstance(rec, dict) and rec:
        t = _int(rec.get("day"), day - 1)
        if t > _int(STATE.get("last_recent_day"), 0):
            pending = STATE.get("pending") or {}
            contracts = rec.get("contracts") or {}
            for c, result in contracts.items():
                prop = pending.pop(c, None)
                if result == "outbid":
                    STATE["outbid"][c] = STATE["outbid"].get(c, 0) + 1
                if prop is not None and result in ("signed", "renewed"):
                    _merge_post(c, prop.get("brief"), _int(prop.get("slot_day"), 0))

            byc = rec.get("by_creator") or {}
            for c in CREATORS:
                row = byc.get(c) or {}
                STATE["claims"][c] = STATE["claims"].get(c, 0.0) + max(
                    0.0, _num(row.get("attribution_claims"), 0.0)
                )

            orders = max(0.0, _num(rec.get("orders"), 0.0))
            returns = max(0.0, _num(rec.get("returns"), 0.0))
            STATE["orders_by_day"][t] = orders
            prev = STATE["orders_by_day"].get(t - 6)
            if prev is not None and prev > 0.0:
                STATE["refund_orders"] += prev
                STATE["refund_returns"] += returns
            STATE["last_recent_day"] = t


def _refund_rate():
    w = 30.0
    prior = PRIOR_REFUND
    orders = STATE.get("refund_orders", 0.0)
    returns = STATE.get("refund_returns", 0.0)
    r = (returns + prior * w) / (orders + w) if orders + w > 0.0 else prior
    return _clip(r, 0.03, 0.60)


def _view_ratio(obs, c):
    prior = _prior_views(obs, c)
    total_ratio = 2.0
    n = 2.0
    for k, p in STATE.get("panels", {}).items():
        if p.get("creator") != c:
            continue
        gv = max(0.0, _num(p.get("gross_views"), 0.0))
        if prior > 1.0 and gv > 0.0:
            total_ratio += _clip(gv / prior, 0.10, 5.0)
            n += 1.0
    return _clip(total_ratio / n, 0.15, 4.0)


def _post_views(obs, post):
    c = post.get("creator")
    k = _key(c, post.get("brief"), post.get("day"))
    p = STATE.get("panels", {}).get(k)
    if isinstance(p, dict):
        gv = max(0.0, _num(p.get("gross_views"), 0.0))
        if gv > 0.0:
            return gv
    return _prior_views(obs, c) * _view_ratio(obs, c)


def _mature_views(obs, day):
    yesterday = day - 1
    per_c = {c: 0.0 for c in CREATORS}
    total = 0.0
    for post in STATE.get("posts", {}).values():
        c = post.get("creator")
        d = _int(post.get("day"), 0)
        if c not in per_c or d <= 0:
            continue
        m = _maturity(d, yesterday)
        if m <= 0.0:
            continue
        v = _post_views(obs, post) * m
        per_c[c] += v
        total += v
    return per_c, total


def _prior_conv(obs):
    """Calibrate an opening conversion prior from the ask structure."""
    vals = []
    margin = (1.0 - PRIOR_REFUND) * KEEP_PROFIT - PRIOR_REFUND * REFUND_LOSS
    for c in CREATORS:
        card = _card(obs, c)
        ask = _num(card.get("ask_yuan"), 0.0)
        pv = _prior_views(obs, c)
        if ask > 0.0 and pv > 20.0 and margin > 5.0:
            x = ask / (pv * margin)
            if 0.0002 <= x <= 0.20:
                vals.append(x)
    if vals:
        return _clip(0.95 * _median(vals), 0.0006, 0.045)
    return DEFAULT_CONV


def _panel_quality_for(creator, refs, panels):
    mine = [p for p in panels if p.get("creator") == creator]
    if not mine:
        return 1.0
    total, wsum = 0.0, 0.0
    for i, p in enumerate(mine):
        q = _panel_quality(p, refs)
        w = 1.0 + 0.15 * i
        total += q * w
        wsum += w
    return _clip(total / wsum, 0.30, 2.20) if wsum > 0.0 else 1.0


def _rates(obs, day):
    per_mv, total_mv = _mature_views(obs, day)
    saves = _save_mult(obs)
    prior0 = _prior_conv(obs)
    panels = list(STATE.get("panels", {}).values())
    refs = _panel_refs(panels)
    k = 6000.0
    rates = {}
    for c in CREATORS:
        prior = prior0 * saves.get(c, 1.0)
        cv = 0.0
        for p in STATE.get("posts", {}).values():
            if p.get("creator") == c:
                cv += _post_views(obs, p)
        q = _panel_quality_for(c, refs, panels) if cv > 0.0 else 1.0
        qw = 1.0 / (1.0 + cv / 4000.0)
        prior *= (1.0 + (q - 1.0) * qw)
        mv = per_mv.get(c, 0.0)
        claims = STATE["claims"].get(c, 0.0)
        rates[c] = _clip((claims + k * prior) / (mv + k), 0.0002, 0.12)
    global_prior = prior0 * sum(saves.values()) / max(1, len(saves))
    global_rate = _clip(
        (sum(STATE["claims"].values()) + k * global_prior) / (total_mv + k),
        0.0002, 0.12,
    )
    return rates, global_rate, per_mv, total_mv


def _cust_state(obs):
    day = _int(obs.get("day"), 1)
    rates, global_rate, per_mv, total_mv = _rates(obs, day)
    refund = _refund_rate()
    margin = (1.0 - refund) * KEEP_PROFIT - refund * REFUND_LOSS
    return {
        "day": day,
        "rates": rates,
        "global_rate": global_rate,
        "per_mv": per_mv,
        "total_mv": total_mv,
        "refund": refund,
        "margin": margin,
        "saves": _save_mult(obs),
    }


def _sat(obs, c, extra_views):
    card = _card(obs, c)
    aud = max(1000.0, _num(card.get("audience_estimate"), 2000.0))
    # Use predicted total views of all known posts, not only matured views.
    cv = 0.0
    for post in STATE.get("posts", {}).values():
        if post.get("creator") == c:
            cv += _post_views(obs, post)
    cv += max(0.0, extra_views)
    return _clip(1.0 / (1.0 + 0.60 * cv / aud), 0.18, 1.0)


def _predict(obs, c, b, cs, extra_views=0.0):
    card = _card(obs, c)
    group = _group(c, card.get("category", ""))
    fit = FIT.get(group, {}).get(b, 0.55)
    vm, cm = _brief_mults(obs, b)
    pv = _prior_views(obs, c) * _view_ratio(obs, c) * vm * (0.85 + 0.15 * fit)
    aud = _num(card.get("audience_estimate"), 0.0)
    if aud > 0.0:
        pv = min(pv, max(1500.0, 8.0 * aud))
    pv = max(50.0, pv)
    conv = cs["rates"].get(c, cs["global_rate"]) * cm * fit
    sat = _sat(obs, c, extra_views)
    orders = max(0.0, pv * conv * sat)
    return {"views": pv, "orders": orders, "fit": fit, "conv": conv, "sat": sat}


def _best_brief(obs, c, cs, extra_views=0.0):
    group = _group(c, _card(obs, c).get("category", ""))
    natural = NATURAL_BRIEF.get(group, "device")
    best_b = natural
    best_p = None
    best_score = -1.0
    for b in BRIEFS:
        p = _predict(obs, c, b, cs, extra_views)
        s = p["orders"]
        if b == natural:
            s *= 1.03
        if s > best_score:
            best_score = s
            best_b = b
            best_p = p
    if best_p is None:
        best_p = _predict(obs, c, natural, cs, extra_views)
    return best_b, best_p

def _post_counts():
    counts = {c: 0 for c in CREATORS}
    cats = {g: 0 for g in ("tech", "style", "ride", "travel", "office")}
    for post in STATE.get("posts", {}).values():
        c = post.get("creator")
        if c in counts:
            counts[c] += 1
        g = _group(c or "", "")
        cats[g] = cats.get(g, 0) + 1
    for c in (STATE.get("pending") or {}):
        if c in counts:
            counts[c] += 1
        cats[_group(c, "")] = cats.get(_group(c, ""), 0) + 1
    return counts, cats


def _priority(net, cost, slot, day, group, counts, cats, learning):
    if net <= 0.0 or cost <= 0.0:
        return -1.0
    p = net / math.sqrt(max(1000.0, cost))
    if slot and slot > day:
        p /= 1.0 + 0.02 * max(0, slot - day)
    if learning:
        p *= 0.55 ** min(6, cats.get(group, 0))
        p *= 0.70 ** min(4, len([1 for k in STATE.get("posts", {}) if k[0] == group]))
    else:
        p *= 0.88 ** min(6, cats.get(group, 0))
    return p


def _make_candidates(obs, cs, learning, req_ratio):
    day = _int(obs.get("day"), 1)
    counts, cats = _post_counts()
    creators = obs.get("creators") or {}
    margin = cs["margin"]
    out = []

    stock = _num(obs.get("stock_units"), 0.0)
    future_stock = 3000.0 if day < 22 else 0.0
    if stock + future_stock < 120.0:
        return out

    held_options = sum(
        1 for c in CREATORS if isinstance((creators.get(c) or {}).get("option"), dict)
    )

    for c in CREATORS:
        card = creators.get(c) or {}
        group = _group(c, card.get("category", ""))
        if counts.get(c, 0) >= MAX_POSTS_PER_CREATOR:
            continue
        if c in (STATE.get("pending") or {}):
            continue
        if learning and cats.get(group, 0) >= 1:
            continue

        # ---- Exercise a held renewal right ----
        opt = card.get("option")
        if isinstance(opt, dict):
            od = _int(opt.get("day"), 0)
            op = _int(opt.get("open_day"), 0)
            ex = _int(opt.get("expires"), 0)
            strike = _int(opt.get("strike_yuan"), 0)
            if 0 < od <= 42 and op <= day <= ex and strike > 0:
                brief, pred = _best_brief(obs, c, cs, 0.0)
                ev = pred["orders"] * _window_mult(od) * margin
                if ev > strike * 1.15 and ev > 0.0:
                    net = ev - strike
                    pri = _priority(net, strike, od, day, group, counts, cats, learning)
                    if pri > 0.0:
                        out.append({
                            "kind": "renew", "creator": c, "brief": brief,
                            "deal": "renew", "bid": int(strike),
                            "immediate": float(strike), "slot": od,
                            "ev": ev, "net": net, "priority": pri * 1.25,
                        })

        # ---- New first-slot contract ----
        slot = card.get("slot_day")
        if slot is None:
            continue
        sd = _int(slot, 0)
        if not (day < sd <= 42):
            continue
        ask = _int(card.get("ask_yuan"), 0)
        if ask <= 0:
            continue
        brief, pred = _best_brief(obs, c, cs, 0.0)
        ev = pred["orders"] * _window_mult(sd) * margin
        if ev <= 0.0:
            continue
        outbid = STATE.get("outbid", {}).get(c, 0)
        desired = ask
        if outbid > 0:
            desired = int(math.ceil(ask * (1.0 + min(0.20, 0.045 * outbid))))
        max_bid = int(math.floor(ev / max(0.5, req_ratio)))
        if max_bid < ask:
            continue
        bid = int(min(max_bid, max(ask, desired)))
        net = ev - bid
        if net <= 0.0:
            continue
        pri = _priority(net, bid, sd, day, group, counts, cats, learning)
        if pri > 0.0:
            out.append({
                "kind": "single", "creator": c, "brief": brief,
                "deal": "single", "bid": int(bid),
                "immediate": float(bid), "slot": sd,
                "ev": ev, "net": net, "priority": pri,
            })

        # ---- Option for a second slot: only with real evidence ----
        od2 = card.get("option_day")
        ofee = _int(card.get("option_fee_yuan"), 0)
        ostrike = _int(card.get("option_strike_yuan"), 0)
        if (
            not learning
            and card.get("option") is None
            and od2 is not None
            and ofee >= 0 and ostrike > 0
            and held_options < 2
            and cs["per_mv"].get(c, 0.0) >= 1500.0
            and STATE.get("claims", {}).get(c, 0.0) >= 3.0
        ):
            od2i = _int(od2, 0)
            if sd < od2i <= 42:
                brief2, pred2 = _best_brief(obs, c, cs, pred["views"])
                ev2 = pred2["orders"] * _window_mult(od2i) * margin
                strike_ok = ostrike <= 0.90 * ev2
                option_value = 0.55 * max(0.0, ev2 - ostrike) - ofee
                if strike_ok and option_value > 800.0:
                    total_cost = float(bid + ofee)
                    combined_net = net + option_value
                    pri = _priority(
                        combined_net, total_cost, sd, day, group, counts, cats, learning
                    )
                    if pri > 0.0:
                        out.append({
                            "kind": "option", "creator": c, "brief": brief,
                            "deal": "option", "bid": int(bid),
                            "immediate": total_cost, "slot": sd,
                            "ev": ev, "net": combined_net, "priority": pri,
                        })
    return out


def _fallback_explore(obs, cs, learning, selected, used, budget_left, post_cap):
    if not learning or selected or budget_left <= 2000.0:
        return None
    day = _int(obs.get("day"), 1)
    total_now = len(STATE.get("posts", {})) + len(STATE.get("pending", {})) + len(selected)
    if total_now >= post_cap or day > 20:
        return None
    creators = obs.get("creators") or {}
    counts, cats = _post_counts()
    pending_keys = set((STATE.get("pending") or {}).keys())
    best = None
    best_score = 0.0
    for c in CREATORS:
        if c in used or c in pending_keys or counts.get(c, 0) > 0:
            continue
        card = creators.get(c) or {}
        if cats.get(_group(c, card.get("category", "")), 0) > 0:
            continue
        slot = card.get("slot_day")
        ask = _int(card.get("ask_yuan"), 0)
        if slot is None or ask <= 0:
            continue
        sd = _int(slot, 0)
        if not (day < sd <= 42) or ask > budget_left:
            continue
        brief, pred = _best_brief(obs, c, cs, 0.0)
        wm = _window_mult(sd)
        ev = pred["orders"] * wm * cs["margin"]
        score = (pred["orders"] * wm) / max(1000.0, float(ask))
        score /= 1.0 + 0.02 * max(0, sd - day)
        score *= 1.0 / (1.0 + ask / 150000.0)
        if score > best_score and ev > 0.0:
            best_score = score
            best = {
                "kind": "explore", "creator": c, "brief": brief,
                "deal": "single", "bid": int(ask),
                "immediate": float(ask), "slot": sd,
                "ev": ev, "net": ev - ask, "priority": score,
            }
    return best


def _best_presale(obs, cs, excluded, budget_left):
    day = _int(obs.get("day"), 1)
    if day - _int(STATE.get("presale_last_day"), -99) < 2:
        return None
    if _num(obs.get("presale_capacity"), 0.0) <= 0.0:
        return None
    if len(STATE.get("panels", {})) < 2:
        return None
    creators = obs.get("creators") or {}
    refund_pre = _clip(cs["refund"] + 0.08, 0.10, 0.55)
    best = None
    best_score = 0.0
    for c in CREATORS:
        if c in excluded:
            continue
        card = creators.get(c) or {}
        ps = card.get("presale")
        if not isinstance(ps, dict):
            continue
        psd = _int(ps.get("day"), 0)
        units = _int(ps.get("units"), 0)
        guarantee = _num(ps.get("guarantee_yuan"), 0.0)
        comm = _num(ps.get("commission_yuan"), 36.0)
        if not (day < psd <= 42) or units <= 0 or guarantee <= 0.0:
            continue
        if cs["per_mv"].get(c, 0.0) < 1800.0 or STATE.get("claims", {}).get(c, 0.0) < 4.0:
            continue
        lock = guarantee + units * comm
        if lock > max(0.0, budget_left - MIN_RESERVE):
            continue
        brief, pred = _best_brief(obs, c, cs, 0.0)
        gross = pred["orders"] * _window_mult(psd) * 0.85
        if gross <= 0.0:
            continue
        capped = min(float(units), gross)
        kept = capped * (1.0 - refund_pre)
        refunded = capped - kept
        ev = kept * PRESALE_KEEP - refunded * PRESALE_REFUND - guarantee
        lcb = 0.60 * ev - 0.20 * guarantee
        if ev > max(2500.0, 0.15 * guarantee) and lcb > 0.0 and capped >= max(2.0, 0.12 * units):
            score = ev / math.sqrt(max(1000.0, lock))
            if score > best_score:
                best_score = score
                best = {
                    "creator": c, "brief": brief, "slot": psd,
                    "lock": lock, "ev": ev,
                }
    return best

def _select_actions(obs, cs, learning, req_ratio):
    day = _int(obs.get("day"), 1)
    remaining = max(0.0, _num(obs.get("remaining_fen"), 0.0) / 100.0)
    total_posts = len(STATE.get("posts", {})) + len(STATE.get("pending", {}))
    cands = _make_candidates(obs, cs, learning, req_ratio)
    cands.sort(key=lambda x: x.get("priority", 0.0), reverse=True)

    selected = []
    used = set()
    spent_today = 0.0
    if learning:
        post_cap = EXPLORE_POSTS
        budget_cap = min(max(0.0, EXPLORE_SPEND - (INITIAL_BUDGET - remaining)), remaining)
    else:
        post_cap = MAX_TOTAL_POSTS
        budget_cap = remaining
    budget_cap = max(0.0, budget_cap - MIN_RESERVE)

    chosen_groups = set()
    for cand in cands:
        c = cand.get("creator")
        if not c or c in used:
            continue
        grp = _group(c, _card(obs, c).get("category", ""))
        if learning and grp in chosen_groups:
            continue
        if total_posts + len(selected) >= post_cap:
            break
        if len(selected) >= MAX_BOOKINGS_PER_DAY:
            break
        cost = max(0.0, _num(cand.get("immediate"), 0.0))
        if cost <= 0.0 or spent_today + cost > budget_cap:
            continue
        selected.append(cand)
        used.add(c)
        chosen_groups.add(grp)
        spent_today += cost

    if learning and not selected:
        fb = _fallback_explore(
            obs, cs, learning, selected, used,
            max(0.0, budget_cap - spent_today), post_cap,
        )
        if fb is not None:
            selected.append(fb)
            used.add(fb["creator"])
            spent_today += _num(fb.get("immediate"), 0.0)

    book = []
    for cand in selected:
        deal = cand.get("deal", "single")
        if deal not in ("single", "option", "renew"):
            deal = "single"
        book.append({
            "creator": cand["creator"],
            "brief": cand["brief"],
            "deal": deal,
            "bid_yuan": int(max(0, _int(cand.get("bid"), 0))),
        })

    presale = None
    if not learning and day <= 32:
        ps = _best_presale(
            obs, cs, used,
            max(0.0, remaining - spent_today - MIN_RESERVE),
        )
        if ps is not None:
            presale = {"creator": ps["creator"], "brief": ps["brief"]}
    return book, presale


def decide(observation):
    try:
        obs = observation if isinstance(observation, dict) else {}
        _update(obs)
        day = _int(obs.get("day"), 1)
        if day < 1 or day > 35:
            return {}
        cs = _cust_state(obs)
        if cs["margin"] <= 12.0:
            return {}

        # Switch from exploration to scaling as soon as one genuine audience
        # panel or a small number of attributed orders are visible.
        has_signal = len(STATE.get("panels", {})) >= 2 or sum(STATE.get("claims", {}).values()) >= 8.0
        learning = not has_signal
        req_ratio = 1.03 if learning else 1.00
        if not learning and cs["global_rate"] > 0.012 and cs["refund"] < 0.30:
            req_ratio = 0.97

        book, presale = _select_actions(obs, cs, learning, req_ratio)
        action = {}
        if book:
            action["book"] = book
            creators = obs.get("creators") or {}
            pending = STATE.setdefault("pending", {})
            for b in book:
                c = b.get("creator")
                if not c:
                    continue
                card = creators.get(c) or {}
                sd = _int(card.get("slot_day"), 0)
                if b.get("deal") == "renew":
                    opt = card.get("option")
                    if isinstance(opt, dict):
                        sd = _int(opt.get("day"), sd)
                if sd > 0:
                    pending[c] = {
                        "brief": b.get("brief"),
                        "deal": b.get("deal"),
                        "slot_day": sd,
                    }
        if presale:
            action["presale"] = presale
            STATE["presale_last_day"] = day
        return action
    except Exception:
        return {}
