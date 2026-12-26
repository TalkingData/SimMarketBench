# -*- coding: utf-8 -*-
"""Adaptive, cash-safe operating strategy for the Nanchuang fan market."""

import copy
import math
import statistics

REGULAR_PRICE = 29900
DEFAULT_COST = 15400
BASE_NATIONAL_WEEKLY = 14000.0

_STATE = {}


def _reset():
    _STATE.clear()
    _STATE.update({
        "last_week": 0,
        "last_slot": None,
        "prev": None,
        "hist": {},
        "price_obs": {},
        "price_slopes": [],
        "aware": {},
        "aware_wave": None,
        "media_mult": 1.0,
        "media_spent": 0,
        "media_spend_prov": {},
        "media_controls": [],
        "media_lifts": [],
        "media_wave_spend": 0,
        "aware_se": {},
        "aware_raw": {},
        "aware_n": {},
        "return_rate": 0.05,
        "credit_orig": {},
        "credit_bad": {},
        "pending_credit": {},
        "pending_bids": {},
        "auction_losses": {},
        "awards": {},
        "dealer_hist": {},
        "calib": 1.0,
        "warm_hist": {},
        "prior_snapshot": {},
    })


_reset()


def _i(x, default=0):
    try:
        if isinstance(x, bool):
            return default
        return int(x)
    except (TypeError, ValueError, OverflowError):
        return default


def _f(x, default=0.0):
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return default
        return v
    except (TypeError, ValueError, OverflowError):
        return default


def _clip(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def _province(key):
    return str(key).split("/", 1)[0]


def _kind(stock):
    s = str(stock).rsplit("/", 1)[-1]
    if "电商" in s:
        return "ecom"
    if "连锁" in s:
        return "chain"
    if "县域" in s or "县" in s:
        return "county"
    return "other"


def _channel_kind(channel):
    c = str(channel)
    if c == "未访问":
        return None
    if "核心" in c or "专区" in c:
        return "premium"
    if "县域" in c:
        return "county"
    if "连锁" in c or "到家" in c:
        return "chain"
    if "商城" in c or "内容" in c or "旗舰" in c:
        return "ecom"
    if "经销" in c:
        return "dealer"
    return "other"


def _season(p):
    return 0.45 + 1.30 * _clip(p, 0.0, 1.0)


def _aw_factor(a):
    return 0.30 + 0.70 * math.sqrt(_clip(a, 0.0, 1.0))


def _price_factor(price, competitor):
    p = max(5000.0, float(price))
    f = (REGULAR_PRICE / p) ** 2.2
    if competitor > 0:
        f *= _clip(competitor / float(REGULAR_PRICE), 0.72, 1.22)
    return f


def _media_type_weight(name):
    n = str(name)
    if "搜索" in n:
        return 1.30
    if "频道" in n:
        return 1.15
    if "测评" in n:
        return 1.20
    if "直播" in n:
        return 1.05
    if "体验" in n:
        return 1.25
    if "卖场" in n:
        return 0.95
    if "短视频" in n or "信息流" in n:
        return 0.90
    if "图文" in n:
        return 0.80
    if "通勤" in n:
        return 0.70
    return 1.0


def _research_info(obs, province):
    """Return channel shares and quiet-premium fraction for one province."""
    default = {"ecom": 0.46, "chain": 0.27, "county": 0.15,
               "premium": 0.05, "dealer": 0.07, "other": 0.0}
    q = 0.35
    mr = obs.get("market_research")
    if not isinstance(mr, dict):
        return default, q
    byp = mr.get("by_province")
    if not isinstance(byp, dict):
        return default, q
    d = byp.get(province)
    if not isinstance(d, dict):
        return default, q
    visits = dict((k, 0.0) for k in default)
    total = 0.0
    q_num = 0.0
    q_den = 0.0
    layers = d.get("layers")
    if isinstance(layers, dict):
        for layer in layers.values():
            if not isinstance(layer, dict):
                continue
            ss = _i(layer.get("sample_size"))
            q_den += max(0, ss)
            q_num += _clip(_i(layer.get("quiet_premium_chosen")), 0, max(0, ss))
            cv = layer.get("channel_visits")
            if isinstance(cv, dict):
                for ch, n in cv.items():
                    k = _channel_kind(ch)
                    if k is None:
                        continue
                    v = max(0.0, _f(n))
                    visits[k] = visits.get(k, 0.0) + v
                    total += v
    if q_den > 0:
        q = _clip(q_num / q_den, 0.02, 0.98)
    smooth = 60.0
    shares = {}
    denom = total + smooth
    for k, dv in default.items():
        shares[k] = (visits.get(k, 0.0) + smooth * dv) / denom
    return shares, q


def _awareness(obs, province, listed):
    if province in _STATE["aware"]:
        return _STATE["aware"][province]
    mr = obs.get("market_research")
    if isinstance(mr, dict):
        byp = mr.get("by_province")
        if isinstance(byp, dict):
            d = byp.get(province)
            if isinstance(d, dict):
                ba = d.get("brand_awareness")
                if isinstance(ba, dict):
                    n = _i(ba.get("sample_n"))
                    r = _i(ba.get("recognized_n"))
                    if n > 0:
                        return _clip(r / float(n), 0.0, 1.0)
    return 0.18 if listed > 0 else 0.05


def _macro_factor(obs):
    vals = obs.get("macro_indicators")
    if not isinstance(vals, list) or not vals:
        return 1.0
    best = None
    for x in vals:
        if not isinstance(x, dict):
            continue
        key = (_i(x.get("readable_at")), _i(x.get("published_at")))
        if best is None or key >= best[0]:
            best = (key, _f(x.get("value"), 100.0))
    if best is None:
        return 1.0
    v = best[1]
    if v > 20:
        v /= 100.0
    return _clip(v, 0.65, 1.25)


def _competitor_price(obs, province):
    prices = obs.get("public_competitor_prices")
    if not isinstance(prices, dict):
        return REGULAR_PRICE
    for brand, byp in prices.items():
        if "远岚" not in str(brand) or not isinstance(byp, dict):
            continue
        v = _i(byp.get(province), REGULAR_PRICE)
        return v if v > 0 else REGULAR_PRICE
    return REGULAR_PRICE


def _warm_at(obs, province, lag):
    """Outlook published `lag` weeks before the requested operating week."""
    week = _i(obs.get("week"), 1)
    target = week - lag
    best = None
    for hw, value in _STATE["warm_hist"].get(province, []):
        if hw <= target and (best is None or hw > best[0]):
            best = (hw, value)
    if best is not None:
        return best[1]
    warm = obs.get("warm_outlook")
    return _f(warm.get(province)) if isinstance(warm, dict) else 0.0


def _outlet_maps(obs):
    by_stock = {}
    listed_pk = {}
    signed_pk = {}
    outlets = obs.get("outlets")
    if not isinstance(outlets, dict):
        return by_stock, listed_pk, signed_pk
    for key, o in outlets.items():
        if not isinstance(o, dict):
            continue
        stock = str(o.get("stock", ""))
        p = str(o.get("province") or _province(key))
        k = _kind(stock)
        by_stock.setdefault(stock, []).append((key, o))
        listed_pk[(p, k)] = listed_pk.get((p, k), 0) + _i(o.get("listed"))
        signed_pk[(p, k)] = signed_pk.get((p, k), 0) + _i(o.get("signed"))
    return by_stock, listed_pk, signed_pk


def _update_from_receipt(obs):
    prev = _STATE.get("prev")
    receipt = obs.get("last_receipt")
    if not isinstance(prev, dict) or not isinstance(receipt, dict):
        return
    if _i(receipt.get("week"), -1) != _i(prev.get("week"), -2):
        return

    prev_terms = prev.get("retail_terms") if isinstance(prev.get("retail_terms"), dict) else {}
    cur_terms = obs.get("retail_terms") if isinstance(obs.get("retail_terms"), dict) else {}
    prev_stocks = prev.get("stocks") if isinstance(prev.get("stocks"), dict) else {}
    prev_outlets, _, _ = _outlet_maps(prev)
    cap = {}
    for term in prev_terms.values():
        if isinstance(term, dict):
            s = str(term.get("stock", ""))
            cap[s] = cap.get(s, 0) + max(0, _i(term.get("weekly_limit")))

    signed = receipt.get("signed_by_channel")
    signed = signed if isinstance(signed, dict) else {}
    wholesale_receipt = receipt.get("wholesale_sold_units")
    wholesale_receipt = wholesale_receipt if isinstance(wholesale_receipt, dict) else {}
    per_stock = {}
    for key, units in signed.items():
        term = prev_terms.get(key) or cur_terms.get(key)
        if not isinstance(term, dict):
            continue
        stock = str(term.get("stock", ""))
        per_stock[stock] = per_stock.get(stock, 0) + max(0, _i(units))

    warm_prev = prev.get("warm_outlook") if isinstance(prev.get("warm_outlook"), dict) else {}
    byp = prev.get("provinces") if isinstance(prev.get("provinces"), dict) else {}
    p_obs = {}
    for stock, units in per_stock.items():
        st = prev_stocks.get(stock)
        if not isinstance(st, dict):
            continue
        p = _province(stock)
        k = _kind(stock)
        free = max(0, _i(st.get("free_units")))
        listed = 0
        stocked = 0
        onhand = 0
        for _, o in prev_outlets.get(stock, []):
            listed += max(0, _i(o.get("listed")))
            stocked += max(0, _i(o.get("stocked")))
            onhand += max(0, _i(o.get("free_on_hand")))
        store_ok = True
        if k in ("chain", "county") and listed > 0:
            store_ok = stocked >= max(1, int(0.8 * listed)) and onhand > 0
        available = free + (onhand if k in ("chain", "county") else 0)
        c = cap.get(stock, 0)
        sold_total = units + (_i(wholesale_receipt.get(p)) if k == "ecom" else 0)
        uncens = (c > 0 and available > 0 and store_ok and
                  units < 0.92 * c and sold_total < 0.88 * available)
        price = REGULAR_PRICE
        for key, term in prev_terms.items():
            if isinstance(term, dict) and str(term.get("stock", "")) == stock:
                price = _i(term.get("price_fen"), REGULAR_PRICE)
                break
        listed_now = 0
        for _, o in _outlet_maps(prev)[0].get(stock, []):
            listed_now += max(0, _i(o.get("listed")))
        entry = {
            "week": _i(prev.get("week")),
            "units": units,
            "uncens": bool(uncens),
            "price": price,
            "warm": _warm_at(prev, p, 2),
            "aware": _awareness(prev, p, listed_now),
            "competitor": _competitor_price(prev, p),
            "prior": 0.0,
            "listed": listed_now,
            "kind": k,
            "cap": c,
        }
        snapshot = _STATE["prior_snapshot"].get(stock)
        if isinstance(snapshot, tuple) and snapshot[0] == entry["week"]:
            entry["prior"] = _f(snapshot[1])
        _STATE["hist"].setdefault(stock, []).append(entry)
        if len(_STATE["hist"][stock]) > 16:
            _STATE["hist"][stock] = _STATE["hist"][stock][-16:]
        p_obs.setdefault(p, []).append(entry)

    # Province-level observations are used only for a conservative price elasticity estimate.
    for p, entries in p_obs.items():
        active = [e for e in entries if e["cap"] > 0]
        if not active:
            continue
        units = sum(e["units"] for e in active)
        price_num = sum(e["price"] * max(1, e["units"]) for e in active)
        price_den = sum(max(1, e["units"]) for e in active)
        po = {
            "week": _i(prev.get("week")), "units": units,
            "price": price_num / float(price_den),
            "competitor": sum(e.get("competitor", REGULAR_PRICE) * max(1, e["units"]) for e in active) / float(price_den),
            "aware": sum(e["aware"] * max(1, e["units"]) for e in active) / float(price_den),
            "warm": sum(e["warm"] for e in active) / len(active),
            "uncens": all(e["uncens"] for e in active),
        }
        arr = _STATE["price_obs"].setdefault(p, [])
        if arr and arr[-1]["week"] == po["week"]:
            arr[-1] = po
        else:
            arr.append(po)
        arr[:] = arr[-12:]
        if len(arr) >= 2:
            a, b = arr[-2], arr[-1]
            if a["uncens"] and b["uncens"] and a["price"] > 0 and b["price"] > 0:
                dp = math.log(b["price"] / a["price"])
                if abs(dp) > 0.025:
                    adj_a = a["units"] * _season(b["warm"]) / max(0.1, _season(a["warm"]))
                    adj_a *= _price_factor(a["price"], b.get("competitor", REGULAR_PRICE)) / max(0.05, _price_factor(a["price"], a.get("competitor", REGULAR_PRICE)))
                    adj_a *= _aw_factor(b.get("aware", 0.1)) / max(0.05, _aw_factor(a.get("aware", 0.1)))
                    slope = math.log((b["units"] + 1.0) / (adj_a + 1.0)) / dp
                    if -10.0 < slope < 1.0:
                        _STATE["price_slopes"].append(slope)
    _STATE["price_slopes"][:] = _STATE["price_slopes"][-160:]

    total_signed = sum(max(0, _i(v)) for v in signed.values())
    req = receipt.get("returns_requested")
    if total_signed > 0 and isinstance(req, dict):
        requested = sum(max(0, _i(v)) for v in req.values())
        rate = _clip(requested / float(total_signed), 0.0, 0.30)
        _STATE["return_rate"] = 0.65 * _STATE["return_rate"] + 0.35 * rate

    media_paid = receipt.get("media_paid_fen")
    if isinstance(media_paid, dict):
        for key, paid in media_paid.items():
            amount = max(0, _i(paid))
            _STATE["media_spent"] += amount
            _STATE["media_wave_spend"] += amount
            p = _province(key)
            _STATE["media_spend_prov"][p] = _STATE["media_spend_prov"].get(p, 0) + amount

    settle = receipt.get("credit_settlement")
    if isinstance(settle, dict):
        for p, x in settle.items():
            if isinstance(x, dict):
                _STATE["credit_bad"][p] = _STATE["credit_bad"].get(p, 0) + max(0, _i(x.get("written_off_fen")))

    bids = receipt.get("premium_bids")
    if isinstance(bids, dict):
        for p, x in bids.items():
            if not isinstance(x, dict):
                continue
            old = _STATE["pending_bids"].get(p, {})
            if bool(x.get("won")):
                _STATE["awards"][p] = {
                    "opens": _i(old.get("opens")), "last": _i(old.get("last")),
                    "index": _i(old.get("index"), 100),
                }
            else:
                _STATE["auction_losses"][p] = _STATE["auction_losses"].get(p, 0) + 1

    wholesale = receipt.get("wholesale_sold_units")
    if isinstance(wholesale, dict):
        for p, u in wholesale.items():
            _STATE["dealer_hist"].setdefault(p, []).append(max(0, _i(u)))
            _STATE["dealer_hist"][p][:] = _STATE["dealer_hist"][p][-8:]


def _media_control_set(obs):
    """Stable, medium-sized provinces used as no-media controls."""
    names = sorted((obs.get("provinces") or {}).keys())
    if len(names) <= 8:
        return set(names[-2:])
    return set(names[2::5][:7])


def _update_research(obs):
    mr = obs.get("market_research")
    if not isinstance(mr, dict):
        return
    wave = _i(mr.get("published_week"), -1)
    if wave < 0 or wave == _STATE["aware_wave"]:
        return
    byp = mr.get("by_province")
    if not isinstance(byp, dict):
        return
    old = dict(_STATE["aware_raw"])
    old_se = dict(_STATE["aware_se"])
    new = {}
    new_se = {}
    new_n = {}
    for p, d in byp.items():
        if not isinstance(d, dict):
            continue
        ba = d.get("brand_awareness")
        if isinstance(ba, dict):
            n = _i(ba.get("sample_n"))
            r = _i(ba.get("recognized_n"))
            if n > 0:
                level = _clip(r / float(n), 0.0, 1.0)
                new[p] = level
                new_n[p] = n
                new_se[p] = math.sqrt(max(1e-9, level * (1.0 - level)) / float(n))
    controls = set(_STATE["media_controls"])
    if not controls:
        controls = _media_control_set(obs)
        _STATE["media_controls"] = sorted(controls)
    spent = dict(_STATE["media_spend_prov"])
    pops = obs.get("provinces") if isinstance(obs.get("provinces"), dict) else {}
    if old and new:
        t_num = t_den = c_num = c_den = 0.0
        t_var = c_var = 0.0
        for p in set(old).intersection(new):
            w = max(1.0, _f(pops.get(p), 1.0))
            delta = new[p] - old[p]
            variance = old_se.get(p, 0.05) ** 2 + new_se[p] ** 2
            if spent.get(p, 0) > 0 and p not in controls:
                t_num += w * delta
                t_den += w
                t_var += (w * w) * variance
            elif p in controls and spent.get(p, 0) == 0:
                c_num += w * delta
                c_den += w
                c_var += (w * w) * variance
        if t_den > 0 and c_den > 0:
            lift = t_num / t_den - c_num / c_den
            se = math.sqrt(t_var / (t_den * t_den) + c_var / (c_den * c_den))
            lower = lift - 0.80 * se
            _STATE["media_lifts"].append((lift, se))
            _STATE["media_lifts"][:] = _STATE["media_lifts"][-8:]
            # Only scale after the uncertainty-adjusted lift is clearly positive.
            if lower > 0.012:
                _STATE["media_mult"] = min(2.0, _STATE["media_mult"] * 1.35)
            elif lower > 0.004:
                _STATE["media_mult"] = min(2.0, _STATE["media_mult"] * 1.12)
            elif lower < -0.004:
                _STATE["media_mult"] = max(0.15, _STATE["media_mult"] * 0.55)
            else:
                _STATE["media_mult"] = max(0.15, _STATE["media_mult"] * 0.85)
    if new:
        for p, level in new.items():
            n = float(new_n.get(p, 1))
            if p in _STATE["aware"]:
                pseudo = 150.0
                level = (level * n + _STATE["aware"][p] * pseudo) / (n + pseudo)
            _STATE["aware"][p] = _clip(level, 0.0, 1.0)
        _STATE["aware_raw"].update(new)
        _STATE["aware_n"].update(new_n)
        _STATE["aware_se"].update(new_se)
    _STATE["media_spend_prov"] = {}
    _STATE["media_wave_spend"] = 0
    _STATE["aware_wave"] = wave


def _observed_rate(stock, prior, current, listed_now):
    entries = _STATE["hist"].get(stock, [])
    if not entries:
        return prior, 0.0
    vals = []
    weights = []
    n_unc = 0
    for e in entries[-6:]:
        age = max(0, current["week"] - e["week"])
        w = 0.72 ** age
        u = float(e["units"])
        u *= _season(current["warm"]) / max(0.1, _season(e["warm"]))
        u *= _price_factor(current["price"], current["competitor"]) / max(0.05, _price_factor(e["price"], e.get("competitor", current["competitor"])))
        u *= _aw_factor(current["aware"]) / max(0.05, _aw_factor(e["aware"]))
        if e["kind"] in ("chain", "county"):
            u *= (listed_now + 3.0) / (e["listed"] + 3.0)
        if e["uncens"]:
            vals.append(u)
            weights.append(w)
            n_unc += 1
    if vals:
        obs_rate = sum(v * w for v, w in zip(vals, weights)) / sum(weights)
        blend = n_unc / (n_unc + 2.5)
        return blend * obs_rate + (1.0 - blend) * prior, float(n_unc)
    lower = max(float(e["units"]) for e in entries[-4:])
    estimate = max(1.30 * lower, 0.50 * prior)
    return 0.50 * estimate + 0.50 * prior, 0.5


def _display_cost(obs, withdrawals):
    total = 0
    outlets = obs.get("outlets")
    if not isinstance(outlets, dict):
        return 0
    for key, o in outlets.items():
        if not isinstance(o, dict):
            continue
        keep = max(0, _i(o.get("listed")) - max(0, _i(withdrawals.get(key))))
        total += keep * max(0, _i(o.get("display_fee_fen")))
    return total


def _action_cost(obs, action):
    cost = 0
    stocks = obs.get("stocks") if isinstance(obs.get("stocks"), dict) else {}
    for stock, q in (action.get("buy") or {}).items():
        st = stocks.get(stock, {})
        cost += max(0, _i(q)) * max(0, _i(st.get("unit_price_fen"), DEFAULT_COST))
    outlets = obs.get("outlets") if isinstance(obs.get("outlets"), dict) else {}
    for key, x in (action.get("outlets") or {}).items():
        o = outlets.get(key, {})
        cost += max(0, _i(x.get("list"))) * max(0, _i(o.get("listing_fee_fen")))
    media = obs.get("media") if isinstance(obs.get("media"), dict) else {}
    for key, q in (action.get("media") or {}).items():
        m = media.get(key, {})
        cost += max(0, _i(q)) * max(0, _i(m.get("price_fen")))
    auctions = obs.get("premium_auctions") if isinstance(obs.get("premium_auctions"), dict) else {}
    for p, bid in (action.get("premium_bids") or {}).items():
        a = auctions.get(p, {})
        cost += max(0, _i(bid)) + max(0, _i(a.get("deposit_fen")))
    cost += _display_cost(obs, {k: v.get("withdraw", 0) for k, v in (action.get("outlets") or {}).items()})
    return cost


def _choose_price(obs, p, q, fee, return_rate, clearance, elasticity, unit_cost, allow_premium):
    far = _competitor_price(obs, p)
    terms = obs.get("promotion_terms") if isinstance(obs.get("promotion_terms"), dict) else {}
    lo = max(1, _i(terms.get("min_price_fen"), 1))
    hi = _i(terms.get("max_price_fen"), REGULAR_PRICE)
    if hi < lo:
        return REGULAR_PRICE
    allowance = 1000 + int(3000 * q)
    maxp = min(34900, far + allowance) if far > 0 else REGULAR_PRICE + allowance
    if not allow_premium:
        maxp = min(maxp, REGULAR_PRICE)
    maxp = max(maxp, 27900)
    minp = 27900
    if q < 0.15 or far < 27900:
        minp = 26900
    if clearance >= 1.5:
        minp = 24900
    if clearance >= 2.5:
        minp = 22900
    minp = max(lo, minp)
    maxp = min(hi, max(maxp, minp))
    candidates = list(range(minp, maxp + 1, 1000))
    if REGULAR_PRICE >= minp and REGULAR_PRICE <= maxp:
        candidates.append(REGULAR_PRICE)
    if not candidates:
        return _clip(REGULAR_PRICE, lo, hi)
    best = candidates[0]
    best_v = -1.0
    for price in candidates:
        # Inventory cost is avoidable while replenishing, but sunk when clearing excess stock.
        cost_weight = 0.0 if clearance >= 1.15 else 1.0
        net = price - fee - price * return_rate - cost_weight * unit_cost
        demand = (REGULAR_PRICE / float(price)) ** elasticity
        # A small differentiation bonus prevents needless price wars when the quiet feature is valued.
        differentiation = 1.0 + 0.10 * q * min(2.0, max(0.0, (price - far) / 3000.0))
        value = net * demand * differentiation
        if value > best_v:
            best_v = value
            best = price
    return int(_clip(best, lo, hi))


def _decide(obs):
    week = _i(obs.get("week"), 1)
    weeks = _i(obs.get("weeks"), 53)
    cash = max(0, _i(obs.get("cash_fen")))
    media_budget = max(0, _i(obs.get("media_budget_fen")))
    provinces = obs.get("provinces") if isinstance(obs.get("provinces"), dict) else {}
    province_names = list(provinces.keys())
    stocks = obs.get("stocks") if isinstance(obs.get("stocks"), dict) else {}
    outlets = obs.get("outlets") if isinstance(obs.get("outlets"), dict) else {}
    retail_terms = obs.get("retail_terms") if isinstance(obs.get("retail_terms"), dict) else {}
    warm = obs.get("warm_outlook") if isinstance(obs.get("warm_outlook"), dict) else {}
    for p in province_names:
        arr = _STATE["warm_hist"].setdefault(p, [])
        arr.append((week, _f(warm.get(p))))
        arr[:] = arr[-10:]
    warm_now = {p: _warm_at(obs, p, 2) for p in province_names}
    warm_next = {p: _warm_at(obs, p, 1) for p in province_names}
    warm_future = {p: _f(warm.get(p)) for p in province_names}

    _update_from_receipt(obs)
    _update_research(obs)
    awards = obs.get("premium_awards")
    if isinstance(awards, list):
        for award in awards:
            if not isinstance(award, dict):
                continue
            if "南窗" not in str(award.get("winner", "")):
                continue
            ap = str(award.get("province", ""))
            if ap:
                _STATE["awards"][ap] = {
                    "opens": _i(award.get("opens_week")),
                    "last": _i(award.get("last_week")),
                    "index": _i(_STATE["pending_bids"].get(ap, {}).get("index"), 100),
                }
    outlet_by_stock, listed_pk, signed_pk = _outlet_maps(obs)

    pop_total = sum(max(1.0, _f(v)) for v in provinces.values()) or 1.0
    macro = _macro_factor(obs)

    # Current direct price, fee and contract capacity by province and stock.
    price_by_p = {}
    fee_by_p = {}
    cap_by_stock = {}
    premium_cap = {}
    for key, term in retail_terms.items():
        if not isinstance(term, dict):
            continue
        p = _province(key)
        stock = str(term.get("stock", ""))
        lim = max(0, _i(term.get("weekly_limit")))
        price = max(1, _i(term.get("price_fen"), REGULAR_PRICE))
        fee = max(0, _i(term.get("fee_fen")))
        cap_by_stock[stock] = cap_by_stock.get(stock, 0) + lim
        if "核心" in str(key) or "专区" in str(key):
            premium_cap[p] = premium_cap.get(p, 0) + lim
        w = max(1, lim)
        price_by_p[p] = price_by_p.get(p, 0) + price * w
        fee_by_p[p] = fee_by_p.get(p, 0) + fee * w
    for p in province_names:
        if p not in price_by_p:
            price_by_p[p] = REGULAR_PRICE
            fee_by_p[p] = 2000
    for p in list(price_by_p):
        den = 0
        for key, term in retail_terms.items():
            if isinstance(term, dict) and _province(key) == p:
                den += max(1, _i(term.get("weekly_limit")))
        if den:
            price_by_p[p] /= float(den)
            fee_by_p[p] /= float(den)

    research = {}
    quiet = {}
    aware = {}
    for p in province_names:
        research[p], quiet[p] = _research_info(obs, p)
        listed = listed_pk.get((p, "chain"), 0) + listed_pk.get((p, "county"), 0)
        aware[p] = _awareness(obs, p, listed)

    # Raw prior demand by stock.  It is deliberately modest and is calibrated by uncensored sales.
    raw_prior = {}
    total_prior = {}
    for stock, st in stocks.items():
        if not isinstance(st, dict):
            continue
        p = _province(stock)
        if p not in provinces:
            continue
        k = _kind(stock)
        popshare = max(1.0, _f(provinces.get(p))) / pop_total
        w = warm_now.get(p, 0.0)
        price = price_by_p.get(p, REGULAR_PRICE)
        far = _competitor_price(obs, p)
        total = BASE_NATIONAL_WEEKLY * popshare * _season(w) * _aw_factor(aware[p])
        total *= (0.70 + 0.60 * quiet[p]) * macro * _price_factor(price, far)
        total_prior[p] = total
        if k == "ecom":
            avail = 1.0
            share = research[p]["ecom"]
        elif k == "chain":
            avail = min(1.0, listed_pk.get((p, "chain"), 0) / 12.0)
            share = research[p]["chain"]
            award = _STATE["awards"].get(p)
            if award and _i(award.get("opens")) <= week + 3 and week <= _i(award.get("last")):
                share += research[p]["premium"] * _clip(_i(award.get("index"), 100) / 100.0, 0.4, 2.5)
        elif k == "county":
            avail = min(1.0, listed_pk.get((p, "county"), 0) / 12.0)
            share = research[p]["county"]
        else:
            avail = 0.5
            share = 0.02
        raw_prior[stock] = total * share * avail
        _STATE["prior_snapshot"][stock] = (week, raw_prior[stock])

    # Calibrate the national scale with recent observations that were not stock constrained.
    obs_sum = 0.0
    prior_sum = 0.0
    for stock, entries in _STATE["hist"].items():
        if stock not in raw_prior:
            continue
        good = [e for e in entries[-3:] if e["uncens"]]
        if not good:
            continue
        obs_sum += sum(e["units"] for e in good)
        stock_prior = sum(e.get("prior", 0.0) for e in good)
        if stock_prior <= 0:
            stock_prior = raw_prior[stock] * len(good)
        prior_sum += stock_prior
    if prior_sum > 0 and obs_sum > 0:
        target = _clip(obs_sum / prior_sum, 0.15, 8.0)
        _STATE["calib"] = 0.55 * _STATE["calib"] + 0.45 * target
    calib = _STATE["calib"]

    rates = {}
    rate_p = {}
    rate_kind = {}
    for stock, st in stocks.items():
        if not isinstance(st, dict) or stock not in raw_prior:
            continue
        p = _province(stock)
        k = _kind(stock)
        prior = raw_prior[stock] * calib
        current = {
            "week": week, "warm": warm_now.get(p, 0.0), "aware": aware[p],
            "price": price_by_p.get(p, REGULAR_PRICE),
            "competitor": _competitor_price(obs, p),
        }
        listed_now = sum(max(0, _i(o.get("listed"))) for _, o in outlet_by_stock.get(stock, []))
        r, n = _observed_rate(stock, prior, current, listed_now)
        # Respect observable contract capacity; a zero-cap pool should not be stocked for direct sales.
        if stock in cap_by_stock:
            # A pool without direct contract capacity cannot sell direct.  E-commerce may
            # still serve dealers, which is handled separately below.
            r = min(r, cap_by_stock[stock] * 1.15)
        elif k != "ecom":
            r = 0.0
        rates[stock] = max(0.0, r)
        rate_p[p] = rate_p.get(p, 0.0) + rates[stock]
        rate_kind[(p, k)] = rates[stock]

    # Direct contribution margins.
    return_rate = _STATE["return_rate"]
    net_margin = {}
    unit_cost_by_p = {}
    for stock, st in stocks.items():
        if isinstance(st, dict):
            p = _province(stock)
            c = max(1, _i(st.get("unit_price_fen"), DEFAULT_COST))
            unit_cost_by_p[p] = min(unit_cost_by_p.get(p, c), c)
    for p in province_names:
        price = price_by_p.get(p, REGULAR_PRICE)
        fee = fee_by_p.get(p, 2000)
        net_margin[p] = max(0.0, price - fee - price * return_rate -
                            unit_cost_by_p.get(p, DEFAULT_COST))

    # Store productivity and expansion economics.
    yield_num = 0.0
    yield_den = 0.0
    group_yield = {}
    for stock, entries in _STATE["hist"].items():
        k = _kind(stock)
        if k not in ("chain", "county"):
            continue
        good = [e for e in entries[-5:] if e["uncens"] and e["listed"] > 0]
        if not good:
            continue
        u = sum(e["units"] for e in good)
        l = sum(e["listed"] for e in good)
        yield_num += u
        yield_den += l
        group_yield[stock] = u / float(l)
    global_yield = yield_num / yield_den if yield_den > 0 else 1.5
    remaining = max(0, weeks - week + 1)

    # Performance-based withdrawal, followed by a hard cash safety withdrawal if necessary.
    withdraw = {}
    if week > 10:
        for key, o in outlets.items():
            if not isinstance(o, dict):
                continue
            listed = max(0, _i(o.get("listed")))
            if listed <= 0:
                continue
            stock = str(o.get("stock", ""))
            p = str(o.get("province") or _province(key))
            if stock not in group_yield:
                continue
            y = 0.65 * group_yield[stock] + 0.35 * global_yield
            contribution = y * remaining * net_margin.get(p, 0.0)
            future_fee = max(0, _i(o.get("display_fee_fen"))) * remaining
            if contribution < 0.70 * future_fee:
                withdraw[key] = min(listed, max(1, int(math.ceil(listed * 0.35))))

    display = _display_cost(obs, withdraw)
    if display > cash:
        need = display - cash
        candidates = []
        for key, o in outlets.items():
            if not isinstance(o, dict):
                continue
            listed = max(0, _i(o.get("listed")))
            fee = max(0, _i(o.get("display_fee_fen")))
            if listed <= 0 or fee <= 0:
                continue
            stock = str(o.get("stock", ""))
            score = group_yield.get(stock, global_yield) / float(fee)
            candidates.append((score, key, listed, fee))
        candidates.sort()
        for _, key, listed, fee in candidates:
            if need <= 0:
                break
            already = withdraw.get(key, 0)
            q = min(listed - already, int(math.ceil(need / float(fee))))
            if q > 0:
                withdraw[key] = already + q
                need -= q * fee
        display = _display_cost(obs, withdraw)

    action = {"outlets": {}}
    for key, q in withdraw.items():
        if q > 0:
            action["outlets"][key] = {"withdraw": int(q)}

    cash_left = max(0, cash - display)

    # Core-zone auctions: value is based on incremental premium traffic and current chain presence.
    auctions = obs.get("premium_auctions") if isinstance(obs.get("premium_auctions"), dict) else {}
    if auctions and cash_left > 0:
        auction_budget = int(cash_left * 0.18)
        choices = []
        for p, a in auctions.items():
            if not isinstance(a, dict) or p not in provinces:
                continue
            floor = max(0, _i(a.get("floor_fen")))
            deposit = max(0, _i(a.get("deposit_fen")))
            index = max(1, _i(a.get("last_event_index"), 100))
            chain_rate = rate_kind.get((p, "chain"), 0.0)
            listed = listed_pk.get((p, "chain"), 0)
            base_premium = total_prior.get(p, 0.0) * research[p]["premium"] * min(1.0, listed / 12.0)
            units = max(0.55 * chain_rate, base_premium) * _clip(index / 100.0, 0.3, 3.0)
            if premium_cap.get(p, 0) > 0:
                units = min(units, premium_cap[p])
            value = units * 8.0 * net_margin.get(p, 0.0)
            max_bid = int(0.60 * value)
            if max_bid <= floor:
                continue
            losses = _STATE["auction_losses"].get(p, 0)
            mult = 1.08 + 0.10 * min(2, losses)
            if value > 3.0 * max(1, floor):
                mult += 0.04
            bid = min(max_bid, int(floor * mult) + 1)
            bid = max(bid, floor + 1)
            choices.append((value / float(max(1, floor + deposit)), p, bid, deposit))
        choices.sort(reverse=True)
        bids = {}
        spent = 0
        for _, p, bid, deposit in choices:
            cost = bid + deposit
            if cost <= auction_budget - spent and len(bids) < 14:
                bids[p] = int(bid)
                spent += cost
                old = _STATE["pending_bids"].get(p, {})
                _STATE["pending_bids"][p] = {
                    "opens": _i(auctions[p].get("opens_week")),
                    "last": _i(auctions[p].get("last_week")),
                    "index": _i(auctions[p].get("last_event_index"), 100),
                    "round": week,
                }
        if bids:
            action["premium_bids"] = bids
            cash_left -= spent

    # Outlet signing is free; listing is rationed by expected lifetime contribution.
    economics = {}
    for key, o in outlets.items():
        if not isinstance(o, dict):
            continue
        stock = str(o.get("stock", ""))
        p = str(o.get("province") or _province(key))
        y = 0.65 * group_yield.get(stock, global_yield) + 0.35 * global_yield
        contribution = y * remaining * 0.80 * net_margin.get(p, 0.0)
        cost = max(0, _i(o.get("listing_fee_fen"))) + max(0, _i(o.get("display_fee_fen"))) * remaining
        economics[key] = contribution / float(cost) if cost > 0 else 5.0

    ratios = list(economics.values())
    avg_ratio = sum(ratios) / len(ratios) if ratios else 1.0
    target_total = int(_clip(500 + 700 * avg_ratio, 650, 2200))
    if week > 38:
        target_total = min(target_total, 900)

    weights = {}
    wsum = 0.0
    for key, o in outlets.items():
        if not isinstance(o, dict):
            continue
        p = str(o.get("province") or _province(key))
        k = _kind(str(o.get("stock", "")))
        pop = max(1.0, _f(provinces.get(p), 1.0))
        share = research.get(p, {}).get(k, 0.1)
        w = (pop / 10000000.0) ** 0.75 * (share + 0.04) * (0.65 + 0.55 * warm_future.get(p, 0.0))
        weights[key] = w
        wsum += w

    list_candidates = []
    for key, o in outlets.items():
        if not isinstance(o, dict):
            continue
        signed = max(0, _i(o.get("signed")))
        listed = max(0, _i(o.get("listed")))
        pending = max(0, _i(o.get("pending_listing")))
        rem_candidates = max(0, _i(o.get("remaining_candidates")))
        order_limit = max(0, _i(o.get("new_order_limit")))
        x = action["outlets"].setdefault(key, {})
        # Listing already-signed stores is considered first; signing is added afterwards.
        if key in withdraw or week > 44:
            continue
        eligible = max(0, signed - listed - pending)
        if eligible <= 0 or order_limit <= 0:
            continue
        target = int(target_total * weights.get(key, 0.0) / wsum) if wsum > 0 else 0
        target = max(target, min(signed, 8))
        need = max(0, target - listed - pending)
        ratio = economics.get(key, 0.0)
        if ratio < 1.05:
            continue
        # Never list beyond the provincial target merely because a store is signed.
        # Existing trial outlets still receive a small option value through the target floor.
        if signed > 0 and ratio > 0.50 and listed + pending < target:
            need = max(need, min(eligible, target - listed - pending))
        if avg_ratio < 0.55:
            need = 0
        if need <= 0:
            continue
        order_left = max(0, order_limit - int(action["outlets"][key].get("sign", 0)))
        desired = min(need, max(1, int(math.ceil(need * 0.40))), eligible, order_left)
        if desired <= 0:
            action["outlets"][key].pop("sign", None) if not action["outlets"][key].get("sign") else None
            continue
        list_candidates.append((ratio, key, desired))

    list_candidates.sort(reverse=True)
    list_budget = int(cash_left * 0.15)
    listing_spend = 0
    for ratio, key, desired in list_candidates:
        o = outlets[key]
        fee = max(0, _i(o.get("listing_fee_fen")))
        if fee <= 0:
            q = desired
        else:
            q = min(desired, (list_budget - listing_spend) // fee)
        if q > 0:
            action["outlets"][key]["list"] = int(q)
            listing_spend += q * fee
    cash_left = max(0, cash_left - listing_spend)
    for key, o in outlets.items():
        if not isinstance(o, dict) or key in withdraw:
            continue
        rem_candidates = max(0, _i(o.get("remaining_candidates")))
        order_limit = max(0, _i(o.get("new_order_limit")))
        used = max(0, _i((action["outlets"].get(key) or {}).get("list")))
        q = min(rem_candidates, max(0, order_limit - used))
        if q > 0:
            action["outlets"].setdefault(key, {})["sign"] = int(q)

    # Wholesale and credit.  Dealer sales use the province e-commerce pool.
    ecom_stock = {}
    for stock in stocks:
        p = _province(stock)
        if _kind(stock) == "ecom" and p in provinces:
            ecom_stock[p] = stock
    requests = obs.get("dealer_requests") if isinstance(obs.get("dealer_requests"), dict) else {}
    offers = obs.get("dealer_offers") if isinstance(obs.get("dealer_offers"), dict) else {}
    credits = obs.get("credit_offers") if isinstance(obs.get("credit_offers"), dict) else {}
    dealer_limits = {}
    credit_units = {}
    dealer_rate = {}
    for p in province_names:
        if p in offers:
            dealer_limits[p] = 0
    total_orig = sum(_STATE["credit_orig"].values())
    total_bad = sum(_STATE["credit_bad"].values())
    global_default = (total_bad + 0.10 * 300000.0) / (total_orig + 300000.0)
    for p in province_names:
        stock = ecom_stock.get(p)
        if stock is None:
            continue
        st = stocks.get(stock, {})
        free = max(0, _i(st.get("free_units")))
        direct_rate = rates.get(stock, 0.0)
        cost = max(1, _i(st.get("unit_price_fen"), DEFAULT_COST))
        request = max(0, _i(requests.get(p)))
        if request <= 0:
            continue
        available = max(0, int(free - 0.8 * direct_rate))
        if week >= 45:
            available = max(0, int(free - 0.3 * direct_rate))
        if available <= 0:
            continue
        offer = offers.get(p) if isinstance(offers.get(p), dict) else {}
        cash_price = max(0, _i(offer.get("unit_price_fen")))
        cash_max = max(0, _i(offer.get("max_units")))
        credit = credits.get(p) if isinstance(credits.get(p), dict) else {}
        credit_price = max(0, _i(credit.get("unit_price_fen")))
        credit_max = max(0, _i(credit.get("max_units")))
        due = _i(credit.get("due_week"), 999)
        excess = max(0, free - 3.0 * direct_rate)
        direct_net = net_margin.get(p, 0.0)
        min_margin = 2500
        if excess > 0 or week >= 45:
            min_margin = 500
        if cash < 5000000:
            min_margin = min(min_margin, 1000)
        direct_cap = cap_by_stock.get(stock, 0)
        headroom = 1.0 if direct_cap <= 0 else _clip(1.0 - direct_rate / float(direct_cap), 0.0, 1.0)
        opportunity = 0.80 * direct_net * headroom
        # Units above a protected direct-sales reserve have no direct opportunity cost.
        surplus = max(0, int(free - 1.25 * direct_rate))
        cash_contribution = cash_price - cost
        cash_ok = cash_contribution >= max(min_margin, opportunity)
        cash_surplus_ok = cash_contribution >= min_margin and surplus > 0

        orig = _STATE["credit_orig"].get(p, 0)
        bad = _STATE["credit_bad"].get(p, 0)
        default = (bad + global_default * 200000.0) / (orig + 200000.0)
        expected_credit = credit_price * (1.0 - _clip(default, 0.0, 0.95))
        credit_contribution = expected_credit - cost
        credit_ok = (due <= weeks + 8 and
                     credit_contribution >= max(min_margin, opportunity))
        credit_surplus_ok = (due <= weeks + 8 and
                             credit_contribution >= min_margin and surplus > 0)
        use_credit = ((credit_ok and (not cash_ok or expected_credit >= cash_price)) or
                      (credit_surplus_ok and not cash_ok and not cash_surplus_ok) or
                      (credit_surplus_ok and cash_surplus_ok and expected_credit >= cash_price))
        if use_credit:
            history_n = len(_STATE["dealer_hist"].get(p, []))
            frac = 0.35 if history_n < 2 else 0.60
            if bad > 0:
                frac = 0.20
            credit_available = available if credit_ok else min(available, surplus)
            q = min(request, credit_max, credit_available,
                    max(1, int(math.ceil(credit_max * frac))))
            if q > 0:
                credit_units[p] = int(q)
                available -= q
                amount = q * credit_price
                _STATE["credit_orig"][p] = orig + amount
        if (cash_ok or cash_surplus_ok) and available > 0:
            cash_available = available if cash_ok else min(available, surplus)
            q = min(request - credit_units.get(p, 0), cash_max, cash_available)
            if q > 0:
                dealer_limits[p] = int(q)
        accepted = credit_units.get(p, 0) + dealer_limits.get(p, 0)
        potential = 0
        if cash_ok:
            potential = max(potential, min(request, cash_max))
        if credit_ok:
            potential = max(potential, min(request, credit_max))
        if potential > 0:
            dealer_rate[p] = 0.60 * potential
        if accepted > 0:
            dealer_rate[p] = max(dealer_rate.get(p, 0.0), 0.50 * accepted)
    if dealer_limits:
        action["dealer_limits"] = dealer_limits
    if credit_units:
        action["credit_units"] = credit_units

    # Inventory targets and orders.
    orders = {}
    position_by_p = {}
    for stock, st in stocks.items():
        if not isinstance(st, dict) or stock not in rates:
            continue
        p = _province(stock)
        k = _kind(stock)
        rate = rates[stock]
        if k == "ecom":
            rate += dealer_rate.get(p, 0.0)
        free = max(0, _i(st.get("free_units")))
        transit = max(0, _i(st.get("in_transit_units")))
        onhand = 0
        deficit = 0
        for _, o in outlet_by_stock.get(stock, []):
            listed = max(0, _i(o.get("listed")))
            target = min(listed, max(0, _i(o.get("stocking_target"))))
            per = max(0, _i(o.get("units_per_outlet")))
            oh = max(0, _i(o.get("free_on_hand")))
            onhand += oh
            deficit += max(0, target * per - oh)
        position = free + transit + onhand
        position_by_p[p] = position_by_p.get(p, 0) + position
        future_factor = _season(warm_future.get(p, 0.0)) / max(0.1, _season(warm_now.get(p, 0.0)))
        order_rate = rate * _clip(future_factor, 0.55, 1.80)
        lead = max(0, _i(st.get("lead_weeks")))
        sales_weeks = weeks - (week + lead) + 1
        if sales_weeks <= 0:
            continue
        cover = lead + 2.5
        if week > 40:
            cover = lead + 1.6
        if week > 48:
            cover = lead + 1.0
        cover = min(cover, sales_weeks)
        safety = 0.25 * order_rate * math.sqrt(lead + 1.0)
        if sales_weeks <= 2 or week >= 48:
            safety = 0.0
        store_buffer = 20.0 if week < 40 and order_rate >= 2.0 else 0.0
        desired = order_rate * cover + safety + min(deficit, order_rate * 2.0 + store_buffer)
        if week <= 2 and k in ("chain", "county"):
            desired = min(desired, order_rate * 2.0 + min(deficit, order_rate + 10.0))
        order = int(math.floor(desired - position))
        max_buy = max(0, _i(st.get("max_buy_units")))
        order = min(order, max_buy)
        if order > 0:
            unit_cost = max(1, _i(st.get("unit_price_fen"), DEFAULT_COST))
            urgency = (order_rate + 0.05 * deficit) / (position + 1.0)
            value = urgency * max(1.0, net_margin.get(p, 10000.0)) / unit_cost
            orders[stock] = (value, order, unit_cost)

    # Media: start with a small controlled experiment.  Actual payments and subsequent
    # awareness waves determine whether the budget is expanded or shut down.
    media = obs.get("media") if isinstance(obs.get("media"), dict) else {}
    if not _STATE["media_controls"]:
        _STATE["media_controls"] = sorted(_media_control_set(obs))
    controls = set(_STATE["media_controls"])
    if media and cash_left > 0 and week <= 47 and media_budget > 0:
        if week <= 12:
            media_rate = 0.0012
        elif week <= 35:
            media_rate = 0.0003
        elif week <= 42:
            media_rate = 0.0007
        else:
            media_rate = 0.0003
        spend = int(min(media_budget, cash_left) * media_rate * _STATE["media_mult"])
        spend = min(spend, int(cash_left * 0.03))
        if spend >= 10000:
            weighted = []
            wsum_media = 0.0
            for key, m in media.items():
                if not isinstance(m, dict):
                    continue
                p = _province(key)
                if p not in provinces or p in controls:
                    continue
                price = max(0, _i(m.get("price_fen")))
                max_contacts = max(0, _i(m.get("max_contacts")))
                if max_contacts <= 0:
                    continue
                rate = rate_p.get(p, 0.0)
                popshare = max(1.0, _f(provinces.get(p))) / pop_total
                potential = rate + 60.0 * popshare
                gap = 1.0 - min(0.95, aware.get(p, 0.05))
                warmf = 0.60 + 0.80 * warm_future.get(p, 0.0)
                coverage = position_by_p.get(p, 0.0) / max(1.0, rate)
                covf = 1.0 if coverage >= 1.0 else 0.35
                mtype = str(key).split("/", 1)[-1]
                w = potential * gap * warmf * covf * _media_type_weight(mtype)
                w /= math.sqrt(max(1.0, float(price)))
                weighted.append((w, key, price, max_contacts))
                wsum_media += w
            # Concentrate an exploratory budget; broaden it only after positive evidence.
            weighted.sort(reverse=True)
            active_n = 8 if _STATE["media_mult"] < 1.5 else (16 if _STATE["media_mult"] < 3.0 else len(weighted))
            weighted = weighted[:active_n]
            wsum_media = sum(x[0] for x in weighted)
            media_action = {}
            if wsum_media > 0:
                cap_spend = max(20000, int(spend * 0.30))
                for w, key, price, max_contacts in weighted:
                    alloc = int(spend * w / wsum_media)
                    alloc = min(alloc, cap_spend)
                    if price <= 0:
                        q = max_contacts
                    else:
                        q = min(max_contacts, alloc // price)
                    if q > 0:
                        media_action[key] = int(q)
            media_cost = sum(q * max(0, _i(media[k].get("price_fen"))) for k, q in media_action.items())
            if media_action and media_cost <= media_budget and media_cost <= cash_left:
                action["media"] = media_action
                cash_left -= media_cost

    # Purchases use most, but not all, remaining cash and are prioritized by stockout urgency.
    if orders and cash_left > 0:
        buy_budget = int(max(0, cash_left - 3 * display) * 0.85)
        buy = {}
        spent = 0
        for stock, item in sorted(orders.items(), key=lambda x: x[1][0], reverse=True):
            _, order, unit_cost = item
            q = min(order, (buy_budget - spent) // unit_cost)
            if q > 0:
                buy[stock] = int(q)
                spent += q * unit_cost
                pp = _province(stock)
                position_by_p[pp] = position_by_p.get(pp, 0) + q
        if buy:
            action["buy"] = buy

    # Next-week direct prices.  The final operating week cannot accept a promotion.
    if week < weeks:
        slopes = _STATE["price_slopes"]
        if len(slopes) >= 4:
            measured = _clip(-statistics.median(slopes[-80:]), 0.8, 5.0)
        else:
            measured = None
        promotion = {}
        future_rate_p = {}
        for stock, r in rates.items():
            pp = _province(stock)
            ff = _season(warm_next.get(pp, 0.0)) / max(0.1, _season(warm_now.get(pp, 0.0)))
            future_rate_p[pp] = future_rate_p.get(pp, 0.0) + r * _clip(ff, 0.55, 1.80)
        for pp, r in dealer_rate.items():
            ff = _season(warm_next.get(pp, 0.0)) / max(0.1, _season(warm_now.get(pp, 0.0)))
            future_rate_p[pp] = future_rate_p.get(pp, 0.0) + r * _clip(ff, 0.55, 1.80)
        cost_by_p = {}
        for stock, st in stocks.items():
            if isinstance(st, dict):
                p = _province(stock)
                c = max(1, _i(st.get("unit_price_fen"), DEFAULT_COST))
                cost_by_p[p] = min(cost_by_p.get(p, c), c)
        for p in province_names:
            prior_e = 3.0 - 1.8 * quiet.get(p, 0.35)
            elasticity = prior_e if measured is None else 0.55 * prior_e + 0.45 * measured
            elasticity = _clip(elasticity, 0.9, 4.5)
            rem_rate = max(1.0, future_rate_p.get(p, 0.0))
            clearance = position_by_p.get(p, 0.0) / (rem_rate * max(1, remaining))
            allow_premium = len(slopes) >= 4 or quiet.get(p, 0.35) >= 0.55
            price = _choose_price(obs, p, quiet.get(p, 0.35), fee_by_p.get(p, 2000),
                                  return_rate, clearance, elasticity,
                                  cost_by_p.get(p, DEFAULT_COST), allow_premium)
            if price != REGULAR_PRICE:
                promotion[p] = int(price)
        if promotion:
            action["promotion"] = promotion

    # Remove empty outlet entries and perform an exact final cash check.
    action["outlets"] = {k: v for k, v in action["outlets"].items() if v}
    if not action["outlets"]:
        action.pop("outlets", None)

    # Trim optional commitments in reverse strategic priority if arithmetic ever exceeds cash.
    for field in ("buy", "media", "premium_bids"):
        while _action_cost(obs, action) > cash and action.get(field):
            keys = list(action[field].keys())
            key = keys[-1]
            action[field].pop(key, None)
            if not action[field]:
                action.pop(field, None)
    while _action_cost(obs, action) > cash:
        changed = False
        for key in list((action.get("outlets") or {}).keys()):
            x = action["outlets"][key]
            if x.get("list", 0) > 0:
                x["list"] -= 1
                changed = True
                if x["list"] <= 0:
                    x.pop("list", None)
                break
        if not changed:
            break
    action["outlets"] = {k: v for k, v in (action.get("outlets") or {}).items() if v}
    if not action.get("outlets"):
        action.pop("outlets", None)

    # Never retain a caller-owned mutable reference: a harness may reuse/update the object.
    try:
        _STATE["prev"] = copy.deepcopy(obs)
    except Exception:
        _STATE["prev"] = dict(obs)
    _STATE["last_week"] = week
    _STATE["last_slot"] = obs.get("slot")
    return action


def decide(observation):
    """Return one JSON-serializable action for the current opening observation."""
    try:
        if not isinstance(observation, dict):
            return {}
        week = _i(observation.get("week"), 1)
        slot = observation.get("slot")
        if week <= _STATE.get("last_week", 0) or (week == 1 and _STATE.get("last_week", 0) > 1):
            _reset()
        return _decide(observation)
    except Exception:
        # A last-resort valid action: withdraw stores if mandatory display fees exceed cash.
        try:
            cash = max(0, _i(observation.get("cash_fen")))
            result = {}
            outlets = observation.get("outlets")
            if isinstance(outlets, dict):
                cost = 0
                for o in outlets.values():
                    if isinstance(o, dict):
                        cost += max(0, _i(o.get("listed"))) * max(0, _i(o.get("display_fee_fen")))
                if cost > cash:
                    need = cost - cash
                    result["outlets"] = {}
                    for key, o in outlets.items():
                        if not isinstance(o, dict):
                            continue
                        fee = max(0, _i(o.get("display_fee_fen")))
                        listed = max(0, _i(o.get("listed")))
                        if fee > 0 and listed > 0 and need > 0:
                            q = min(listed, int(math.ceil(need / float(fee))))
                            result["outlets"][key] = {"withdraw": int(q)}
                            need -= q * fee
            return result
        except Exception:
            return {}
