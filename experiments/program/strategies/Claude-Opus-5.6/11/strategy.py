# -*- coding: utf-8 -*-
# Live-commerce decision policy for the 18-round women's apparel broadcast.
# Standard library only.  The policy maintains a small, self-calibrating
# demand/return model and chooses item, bundle, demo, and integer price each round.

import math

ITEMS = ("tee", "shirt", "jacket", "trousers", "skirt", "vest")
DEMOS = ("overview", "fit", "fabric", "styling")

REG = {"tee": 99, "shirt": 179, "jacket": 329, "trousers": 229, "skirt": 169, "vest": 139}
COST = {"tee": 37, "shirt": 76, "jacket": 158, "trousers": 94, "skirt": 62, "vest": 51}

# Prior keep probabilities (i.e. one minus eventual return probability) at
# normal price with a neutral demo.  The broadcast return data are not visible
# until after the sale, so these are structural priors rather than learned values.
BASE_KEEP = {"tee": 0.78, "shirt": 0.72, "jacket": 0.68, "trousers": 0.70, "skirt": 0.70, "vest": 0.75}

# Prior expected orders per 1000 viewers per ten-minute segment at regular price
# with an overview demo.  These are deliberately in the same broad range as the
# inventory quantities, and are calibrated online by the global scale factor.
BASE_RATE_1000 = {
    "tee": 34.0,
    "shirt": 21.0,
    "jacket": 11.0,
    "trousers": 17.0,
    "skirt": 14.0,
    "vest": 12.0,
}

# Demo demand multipliers and product-specific presentation fit.
DEMO_BASE = {"overview": 1.00, "fit": 1.16, "fabric": 1.05, "styling": 1.04}
ITEM_DEMO_BONUS = {
    "tee": {"fit": 0.02, "fabric": 0.05, "styling": 0.02},
    "shirt": {"fit": 0.03, "fabric": 0.03, "styling": 0.00},
    "jacket": {"fit": 0.02, "fabric": 0.05, "styling": 0.01},
    "trousers": {"fit": 0.05, "fabric": 0.01, "styling": 0.00},
    "skirt": {"fit": 0.03, "fabric": 0.01, "styling": 0.05},
    "vest": {"fit": 0.01, "fabric": 0.02, "styling": 0.05},
}

# Demo return-protection bonuses.  Fit is most useful for fit-sensitive garments;
# fabric presentation is most useful for material-sensitive garments.
DEMO_KEEP_BONUS = {"overview": 0.0, "fit": 0.06, "fabric": 0.05, "styling": 0.01}
FIT_SENS = {"tee": 0.65, "shirt": 0.90, "jacket": 1.00, "trousers": 1.15, "skirt": 1.10, "vest": 0.75}
FABRIC_SENS = {"tee": 0.80, "shirt": 1.00, "jacket": 1.20, "trousers": 0.90, "skirt": 0.90, "vest": 1.00}

ELASTICITY = 1.85          # prior own-price elasticity of demand
PAIR_DEMAND_RATIO = 0.36   # prior bundle demand relative to the sum of single rates
PAIR_KEEP_PENALTY = 0.05   # bundle orders return as a whole
SIZE_PRIOR = [24.0, 46.0, 30.0]  # prior S, M, L order shares


def _new_state():
    return {
        "scale": 1.0,
        "scale_k": 20.0,
        "item_w": {it: 1.0 for it in ITEMS},
        "demo_w": {d: 1.0 for d in DEMOS},
        "pair_mult": PAIR_DEMAND_RATIO,
        "size_counts": list(SIZE_PRIOR),
        "pending": None,
        "trials": {it: 0 for it in ITEMS},
        "demo_trials": {d: 0 for d in DEMOS},
    }


_STATE = _new_state()


def _reset_state():
    _STATE.clear()
    _STATE.update(_new_state())


def _as_int(x, default=0):
    try:
        if isinstance(x, bool):
            return default
        return int(x)
    except Exception:
        return default


def _as_float(x, default=0.0):
    try:
        if isinstance(x, bool):
            return default
        return float(x)
    except Exception:
        return default


def _stock_vec(rack, item):
    arr = rack.get(item) if isinstance(rack, dict) else None
    if not isinstance(arr, (list, tuple)) or len(arr) < 3:
        return [0, 0, 0]
    return [max(0, _as_int(arr[i], 0)) for i in range(3)]


def _pair_stock(rack, item, pair_item):
    a = _stock_vec(rack, item)
    b = _stock_vec(rack, pair_item)
    return [min(a[i], b[i]) for i in range(3)]


def _size_shares():
    c = _STATE.get("size_counts", SIZE_PRIOR)
    total = sum(max(0.0, float(x)) for x in c)
    if total <= 0:
        return (0.24, 0.46, 0.30)
    return tuple(max(0.0, float(x)) / total for x in c[:3])


def _update_size_counts(receipt):
    if not isinstance(receipt, dict):
        return
    arr = receipt.get("orders_by_size")
    if not isinstance(arr, (list, tuple)) or len(arr) < 3:
        return
    c = _STATE["size_counts"]
    # Slowly forget the initial pseudo-counts as real orders arrive.
    for i in range(3):
        c[i] = max(0.5, c[i] * 0.97 + max(0.0, _as_float(arr[i], 0.0)))


def _receipt_questions(obs):
    r = obs.get("receipt")
    if not isinstance(r, dict):
        return [0, 0, 0]
    q = r.get("questions")
    if not isinstance(q, (list, tuple)):
        return [0, 0, 0]
    out = []
    for i in range(3):
        out.append(max(0, _as_int(q[i], 0)) if i < len(q) else 0)
    return out


def _receipt_size_questions(obs):
    r = obs.get("receipt")
    if not isinstance(r, dict):
        return [0, 0, 0]
    q = r.get("size_questions")
    if not isinstance(q, (list, tuple)):
        return [0, 0, 0]
    return [max(0, _as_int(q[i], 0)) if i < len(q) else 0 for i in range(3)]


def _peer_signal(obs, ref, item, pair_item):
    """Return (ratio, exponent) for competitor pricing, or None.

    Peers may be quoting the currently featured item rather than the exact item
    we choose.  We first look for a directly comparable peer quote; if none is
    close to our option's regular price, we treat peer prices near the featured
    item's regular price as a market-wide discount/pricing signal.
    """
    peers = obs.get("peer_prices_yuan")
    if not isinstance(peers, (list, tuple)):
        return None
    vals = []
    for p in peers:
        v = _as_float(p, -1.0)
        if 0.0 < v < 1e12:
            vals.append(v)
    if not vals:
        return None
    if pair_item is not None:
        # A single-item competitor quote is not directly comparable to a bundle.
        return None
    # Direct comparison with our chosen single item.
    direct = [v for v in vals if 0.65 * ref <= v <= 1.35 * ref]
    if direct:
        return (min(direct) / float(ref), 0.40)
    # Otherwise use a market-level price signal relative to the featured item.
    featured = obs.get("featured")
    fref = REG.get(featured) if featured in REG else None
    if fref:
        around_featured = [v for v in vals if 0.65 * fref <= v <= 1.35 * fref]
        if around_featured:
            return (min(around_featured) / float(fref), 0.20)
    return None


def _price_factor(item, pair_item, paid, ref, obs):
    paid = max(1.0, float(paid))
    rel = paid / float(ref)
    pf = rel ** (-ELASTICITY)
    sig = _peer_signal(obs, ref, item, pair_item)
    if sig is not None:
        peer_ratio, exp = sig
        # If peers are cheaper than us, demand falls; if we undercut, demand rises.
        pf *= (max(0.05, peer_ratio) / max(0.05, rel)) ** exp
        pf = max(0.60, min(1.45, pf))
    return max(0.05, pf)


def _demo_factor(item, pair_item, demo, obs):
    base = DEMO_BASE.get(demo, 1.0)
    bonus = ITEM_DEMO_BONUS.get(item, {}).get(demo, 0.0)
    if pair_item is not None:
        bonus = 0.5 * (bonus + ITEM_DEMO_BONUS.get(pair_item, {}).get(demo, 0.0))
        if demo == "styling":
            bonus += 0.10
    factor = base + bonus
    # Mild question-mix signal from the previous segment.
    q = _receipt_questions(obs)
    qsum = sum(q)
    if qsum > 0:
        q0, q1, q2 = [float(x) / qsum for x in q]
        if demo == "styling":
            factor += 0.03 * q2
        elif demo == "fit":
            factor += 0.05 * q1
        elif demo == "fabric":
            factor += 0.02 * q0 + 0.01 * q1
        else:
            factor += 0.01 * q0
    factor *= _STATE["demo_w"].get(demo, 1.0)
    return max(0.75, min(1.45, factor))


def _demo_keep_bonus(item, demo):
    b = DEMO_KEEP_BONUS.get(demo, 0.0)
    if demo == "fit":
        return b * (0.5 + 0.5 * FIT_SENS.get(item, 1.0))
    if demo == "fabric":
        return b * (0.5 + 0.5 * FABRIC_SENS.get(item, 1.0))
    return b


def _keep_prob(item, pair_item, demo, paid, ref):
    q = BASE_KEEP.get(item, 0.72)
    bonus = _demo_keep_bonus(item, demo)
    if pair_item is not None:
        q2 = BASE_KEEP.get(pair_item, 0.72)
        q = 0.5 * (q + q2)
        bonus = 0.5 * (bonus + _demo_keep_bonus(pair_item, demo))
        bonus -= PAIR_KEEP_PENALTY
    q += bonus
    # Modest value-perception effect: a discount slightly reduces returns,
    # while a premium price slightly raises them.
    rel = float(paid) / float(max(1, ref))
    if rel < 1.0:
        q += min(0.05, (1.0 - rel) * 0.08)
    elif rel > 1.0:
        q -= min(0.05, (rel - 1.0) * 0.08)
    return max(0.20, min(0.95, q))


def _base_rate_1000(item, pair_item):
    wi = _STATE["item_w"].get(item, 1.0)
    if pair_item is None:
        return max(0.5, BASE_RATE_1000[item] * wi)
    wj = _STATE["item_w"].get(pair_item, 1.0)
    # Bundle demand is a fraction of the combined single-item interest.
    pair_rate = _STATE["pair_mult"] * (BASE_RATE_1000[item] * wi + BASE_RATE_1000[pair_item] * wj)
    return max(0.3, pair_rate)


def _expected_sold(item, pair_item, demo, paid, obs, rack, scale):
    online = max(0, _as_int(obs.get("online"), 0))
    new = max(0, _as_int(obs.get("new_visitors"), 0))
    exposure = max(1.0, float(online + new))
    ref = REG[item] + (REG[pair_item] if pair_item is not None else 0)
    base_rate = _base_rate_1000(item, pair_item)
    pf = _price_factor(item, pair_item, paid, ref, obs)
    df = _demo_factor(item, pair_item, demo, obs)
    expected = exposure * base_rate * pf * df * scale / 1000.0
    if not math.isfinite(expected):
        expected = 0.0
    expected = max(0.0, min(1.0e7, expected))
    stock = _pair_stock(rack, item, pair_item) if pair_item is not None else _stock_vec(rack, item)
    shares = _size_shares()
    sold = 0.0
    for s in range(3):
        sold += min(float(stock[s]), expected * shares[s])
    return sold, expected


def _contribution_per_order(item, pair_item, demo, paid, ref):
    q = _keep_prob(item, pair_item, demo, paid, ref)
    cost = COST[item] + (COST[pair_item] if pair_item is not None else 0)
    kept = 0.97 * float(paid) - float(cost) - 8.0
    # A returned order loses shipping and handling (8 + 14 = 22), but no goods cost.
    return q * (kept + 22.0) - 22.0


def _best_for_option(item, pair_item, obs, rack, scale):
    ref = REG[item] + (REG[pair_item] if pair_item is not None else 0)
    # Integer price grid around the regular total.  The lower bound is still above
    # goods+shipping cost for most options; the upper bound captures scarcity.
    lo = max(1, int(round(ref * 0.55)))
    hi = max(lo, int(round(ref * (1.25 if pair_item is not None else 1.15))))
    best = None
    best_profit = -1.0e100
    # Mild exploration bonus for untried items/demos.
    item_trials = min(_STATE["trials"].get(item, 0), _STATE["trials"].get(pair_item, 0)) if pair_item else _STATE["trials"].get(item, 0)
    explore = 1.0 + 0.015 / (1.0 + item_trials)
    for demo in DEMOS:
        for paid in range(lo, hi + 1):
            sold, expected = _expected_sold(item, pair_item, demo, paid, obs, rack, scale)
            if sold <= 1.0e-9:
                continue
            contrib = _contribution_per_order(item, pair_item, demo, paid, ref)
            profit = sold * contrib * explore
            if profit > best_profit:
                best_profit = profit
                best = {
                    "item": item,
                    "pair": pair_item,
                    "demo": demo,
                    "paid": paid,
                    "profit": profit,
                    "sold": sold,
                    "expected": expected,
                    "contrib": contrib,
                }
    return best


def _make_action(item, pair_item, demo, paid):
    ref = REG[item] + (REG[pair_item] if pair_item is not None else 0)
    paid = max(1, int(paid))
    if paid <= ref:
        advertised = int(ref)
        coupon = int(ref - paid)
    else:
        advertised = int(paid)
        coupon = 0
    if coupon < 0:
        coupon = 0
    if coupon >= advertised:
        coupon = max(0, advertised - 1)
    return {
        "item": item,
        "pair": pair_item,
        "demo": demo,
        "price_yuan": int(advertised),
        "coupon_yuan": int(coupon),
    }


def _fallback_action(rack):
    for it in ITEMS:
        if sum(_stock_vec(rack, it)) > 0:
            return {"item": it, "pair": None, "demo": "overview", "price_yuan": int(REG[it]), "coupon_yuan": 0}
    return {"item": "tee", "pair": None, "demo": "overview", "price_yuan": 99, "coupon_yuan": 0}


def _update_from_receipt(obs):
    pending = _STATE.get("pending")
    if not pending:
        return
    receipt = obs.get("receipt")
    if not isinstance(receipt, dict) or not receipt:
        return
    _update_size_counts(receipt)
    orders = max(0, _as_int(receipt.get("orders"), 0))
    pred = max(0.0, _as_float(pending.get("predicted_orders"), 0.0))
    if pred <= 0.25:
        return
    planned = max(0.0, _as_float(pending.get("planned_sales"), 0.0))
    # If the segment was stock-limited and essentially all available units sold,
    # the receipt is right-censored: do not mistake supply exhaustion for weak demand.
    if pending.get("stock_limited") and planned > 0.0 and orders >= max(1.0, planned * 0.80):
        return
    scale = _STATE["scale"]
    k = _STATE["scale_k"]
    # Gamma-Poisson style update of the global demand scale.
    scale_factor = (k + orders) / (k + pred)
    scale_factor = max(0.35, min(2.5, scale_factor))
    # Move only part way toward the full multiplicative correction so that
    # product/demo learning also has room to explain the receipt.
    _STATE["scale"] = max(0.12, min(8.0, scale * (0.45 + 0.55 * scale_factor)))
    # Residual relative to the global update feeds the smaller item/demo updates.
    obs_ratio = (orders + 3.0) / (pred + 3.0)
    residual = max(0.4, min(2.5, obs_ratio / max(0.05, scale_factor)))
    act = pending.get("action") or {}
    item = act.get("item")
    pair = act.get("pair")
    demo = act.get("demo")
    iw = _STATE["item_w"]
    if item in iw:
        iw[item] = max(0.45, min(2.2, iw[item] * (residual ** 0.16)))
    if pair in iw:
        iw[pair] = max(0.45, min(2.2, iw[pair] * (residual ** 0.08)))
        _STATE["pair_mult"] = max(0.10, min(0.70, _STATE["pair_mult"] * (residual ** 0.30)))
    if demo in _STATE["demo_w"]:
        _STATE["demo_w"][demo] = max(0.75, min(1.30, _STATE["demo_w"][demo] * (residual ** 0.06)))
    # Slight shrinkage toward prior, to avoid overreacting to one noisy receipt.
    for key in list(iw):
        iw[key] = 1.0 + (iw[key] - 1.0) * 0.98


def _choose_action(obs, rack):
    rnd = _as_int(obs.get("round"), 1)
    rounds = _as_int(obs.get("rounds"), 18)
    remaining = max(1, rounds - rnd + 1)
    scale = _STATE["scale"]
    candidates = []
    for it in ITEMS:
        if sum(_stock_vec(rack, it)) > 0:
            candidates.append((it, None))
    for i, it in enumerate(ITEMS):
        if sum(_stock_vec(rack, it)) <= 0:
            continue
        for j in range(i + 1, len(ITEMS)):
            p = ITEMS[j]
            if sum(_stock_vec(rack, p)) <= 0:
                continue
            candidates.append((it, p))
            candidates.append((p, it))
    best = None
    for item, pair_item in candidates:
        res = _best_for_option(item, pair_item, obs, rack, scale)
        if res is None:
            continue
        if best is None or res["profit"] > best["profit"]:
            best = res
    if best is None:
        return _fallback_action(rack), 0.0, 0.0
    action = _make_action(best["item"], best["pair"], best["demo"], best["paid"])
    return action, best["sold"], best["expected"]


def _decide_impl(observation):
    """Return a valid Action dict for the current ten-minute segment."""
    try:
        obs = dict(observation or {})
    except Exception:
        obs = {}
    rnd = _as_int(obs.get("round"), 1)
    if rnd == 1:
        _reset_state()
    # Parse and sanitize the rack.
    rack_raw = obs.get("rack")
    rack = {}
    for it in ITEMS:
        arr = rack_raw.get(it) if isinstance(rack_raw, dict) else None
        if isinstance(arr, (list, tuple)) and len(arr) >= 3:
            rack[it] = [max(0, _as_int(arr[i], 0)) for i in range(3)]
        else:
            rack[it] = [0, 0, 0]
    obs["rack"] = rack
    obs["round"] = max(1, rnd)
    obs["rounds"] = max(1, _as_int(obs.get("rounds"), 18))
    # Learn from the previous receipt before making this round's choice.
    _update_from_receipt(obs)
    action, sold, expected = _choose_action(obs, rack)
    # Final validity guardrails.
    if action.get("item") not in ITEMS:
        action["item"] = "tee"
    pair = action.get("pair")
    if pair not in ITEMS or pair == action["item"]:
        action["pair"] = None
    if action.get("demo") not in DEMOS:
        action["demo"] = "overview"
    price = _as_int(action.get("price_yuan"), REG[action["item"]])
    if price < 1:
        price = int(REG[action["item"]])
    coupon = _as_int(action.get("coupon_yuan"), 0)
    if coupon < 0:
        coupon = 0
    if coupon >= price:
        coupon = max(0, price - 1)
    action["price_yuan"] = int(price)
    action["coupon_yuan"] = int(coupon)
    # Record state for next-round learning and trial accounting.
    item = action["item"]
    pair = action.get("pair")
    _STATE["trials"][item] = _STATE["trials"].get(item, 0) + 1
    if pair in _STATE["trials"]:
        _STATE["trials"][pair] += 1
    demo = action["demo"]
    _STATE["demo_trials"][demo] = _STATE["demo_trials"].get(demo, 0) + 1
    _STATE["pending"] = {
        "round": obs["round"],
        "action": dict(action),
        "predicted_orders": float(expected if expected > 0 else sold),
        "expected_orders": float(expected if expected > 0 else 0.0),
        "planned_sales": float(sold if sold > 0 else 0.0),
        "stock_limited": bool(expected > 0 and sold < expected * 0.97),
    }
    return action


# Simple self-test when executed directly.
if __name__ == "__main__":
    sample = {
        "round": 1, "rounds": 18, "online": 1200, "new_visitors": 300, "featured": "tee",
        "rack": {"tee": [180, 250, 135], "shirt": [112, 174, 94], "jacket": [48, 85, 49],
                 "trousers": [105, 144, 75], "skirt": [84, 125, 68], "vest": [65, 95, 52]},
        "peer_prices_yuan": [95, 109], "receipt": {}
    }
    print(decide(sample))


# Last-resort safety wrapper: never let an unexpected observation shape break
# the submission.  The normal path above is used for all valid observations.
def decide_safe(observation):
    try:
        return decide(observation)
    except Exception:
        rack = {}
        try:
            rr = (observation or {}).get('rack') or {}
            rack = rr
        except Exception:
            pass
        return _fallback_action(rack)


def decide(observation):
    try:
        return _decide_impl(observation)
    except Exception:
        rack = {}
        try:
            rr = (observation or {}).get('rack') or {}
            rack = rr
        except Exception:
            pass
        return _fallback_action(rack)
