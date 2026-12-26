"""Adaptive three-store group-buying policy (standard library only)."""

import math

_MEALS = ("lunch", "dinner", "party")
_STORES = ("office", "mall", "street")
_CONTENT = {"lunch": "menu", "dinner": "visit", "party": "occasion"}
_REGULAR = {"lunch": 49, "dinner": 109, "party": 189}
_OPEN_PRICE = {"lunch": 45, "dinner": 99, "party": 179}
_COST = {"lunch": 21.0, "dinner": 48.0, "party": 88.0}
_SEATS = {"lunch": 1, "dinner": 2, "party": 4}
_FLOOR = {"lunch": 29, "dinner": 61, "party": 105}
_PRIOR_SALES = {"lunch": 75.0, "dinner": 45.0, "party": 28.0}
_MEDIA = (0, 100, 200, 350, 500, 700, 900, 1200, 1500, 1900, 2400, 3000, 4000, 5000)

_S = {
    "last": None,
    "ingested": 0,
    "records": [],
    "batches": {},
    "disp_ratio": 0.35,
}


def _num(x, default=0.0):
    try:
        v = float(x)
        return v if math.isfinite(v) else default
    except Exception:
        return default


def _clip(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _ingest(obs):
    """Learn from yesterday without ever making an invalid response fatal."""
    r = int(_num(obs.get("round", 1), 1))
    receipt = obs.get("receipt") or {}
    if not isinstance(receipt, dict):
        receipt = {}
    project_seats = 0.0
    for b in receipt.get("batches") or []:
        if isinstance(b, dict):
            try:
                issue = int(b.get("issue_day"))
                old = _S["batches"].get(issue, {})
                dr = max(0.0, _num(b.get("redeemed", 0)) - _num(old.get("redeemed", 0)))
                dp = max(0.0, _num(b.get("repeat_orders", 0)) - _num(old.get("repeat_orders", 0)))
                project_seats += dr * _SEATS.get(b.get("meal", "lunch"), 1) + dp
                _S["batches"][issue] = b
            except Exception:
                pass

    last = _S.get("last")
    if last and _S.get("ingested", 0) != r and r == last["round"] + 1:
        sold = max(0, int(_num(receipt.get("sold", 0), 0)))
        rec = dict(last)
        rec["sold"] = sold
        rec["capped"] = last["limit"] > 0 and sold >= last["limit"]
        # A deliberately closed batch says nothing about customer demand.
        if last["limit"] > 0:
            _S["records"].append(rec)
            if len(_S["records"]) > 60:
                _S["records"] = _S["records"][-60:]
        visits = sum(max(0, int(_num(v, 0))) for v in (receipt.get("visits") or []))
        displaced = sum(max(0, int(_num(v, 0))) for row in (receipt.get("displaced") or []) for v in (row if isinstance(row, list) else [row]))
        repeats = max(0, int(_num(receipt.get("repeat_orders", 0), 0)))
        used = project_seats
        if used <= 0:
            used = visits * 2.0 + repeats
        if used > 0:
            sample = _clip(displaced / float(used), 0.0, 1.0)
            _S["disp_ratio"] = 0.7 * _S["disp_ratio"] + 0.3 * sample
        _S["ingested"] = r


def _forecast(obs):
    raw = obs.get("seat_forecast") or []
    by_store = [0.0, 0.0, 0.0]
    try:
        for day in raw[:4]:
            for s in range(3):
                vals = day[s]
                by_store[s] += max(0.0, _num(vals[0])) + max(0.0, _num(vals[1]))
    except Exception:
        pass
    if sum(by_store) <= 0:
        # Missing reports get a conservative fallback; explicit zero seats do not.
        if not raw:
            return [800.0, 800.0, 800.0]
        return [0.0, 0.0, 0.0]
    return by_store


def _active_seats(round_no):
    single = [0.0, 0.0, 0.0]
    network = 0.0
    for day, b in _S["batches"].items():
        try:
            if day + 4 < round_no:
                continue
            sold = max(0, _num(b.get("sold", 0)))
            done = max(0, _num(b.get("redeemed", 0)))
            done += max(0, _num(b.get("full_refunds", 0)))
            done += max(0, _num(b.get("expired_refunds", 0)))
            remaining = max(0.0, sold - done)
            meal = b.get("meal", "lunch")
            size = _SEATS.get(meal, 1)
            # Not every unredeemed voucher ultimately attends.
            seats = remaining * size * 0.80
            if b.get("network"):
                network += seats
            else:
                st = b.get("store", "office")
                if st in _STORES:
                    single[_STORES.index(st)] += seats
        except Exception:
            pass
    return single, network


def _issue_limit(obs, meal, store, network, forecasts, active_single, active_network):
    q = 0.80
    total = sum(forecasts)
    if network:
        available = 0.94 * total - sum(active_single) - active_network
    else:
        si = _STORES.index(store)
        share = forecasts[si] / total if total > 0 else 1.0 / 3.0
        available = 0.94 * forecasts[si] - active_single[si] - active_network * share
    n = int(max(0.0, available) / max(0.2, q * _SEATS[meal]))
    return max(0, min(2000, n))


def _price_candidates(obs, meal, round_no):
    regular = _REGULAR[meal]
    opening = _OPEN_PRICE[meal]
    vals = [regular, opening, (regular + opening) // 2]
    try:
        i = _MEALS.index(meal)
        through = int(_num((obs.get("peer_through_day") or [0, 0, 0])[i], 0))
        peer = int(_num((obs.get("peer_prices_yuan") or [regular] * 3)[i], regular))
        if through >= round_no and peer > 0:
            p = max(_FLOOR[meal], min(regular, peer))
            vals.extend((p, max(_FLOOR[meal], p - 1)))
    except Exception:
        pass
    return sorted(set(max(1, int(v)) for v in vals))


def _quality(meal, network, round_no):
    """Posterior redemption, repeat and relocation estimates."""
    sold = red = reps = 0.0
    sold_n = red_n = cross_n = 0.0
    for day, b in _S["batches"].items():
        if b.get("meal") != meal:
            continue
        try:
            so = max(0.0, _num(b.get("sold", 0)))
            re = max(0.0, _num(b.get("redeemed", 0)))
            settled = so <= re + _num(b.get("full_refunds", 0)) + _num(b.get("expired_refunds", 0)) + 0.01
            if so > 0 and (settled or day + 5 < round_no):
                sold += so
                red += min(so, re)
                reps += max(0.0, _num(b.get("repeat_orders", 0)))
            if so > 0 and bool(b.get("network")) == network:
                sold_n += so
                red_n += min(so, re)
                cross_n += max(0.0, _num(b.get("cross_store_fen", 0))) / 100.0
        except Exception:
            pass
    prior_q = 0.82 if network else 0.74
    if sold > 0:
        q = (red + 12.0 * prior_q) / (sold + 12.0)
    else:
        q = prior_q
    if sold_n >= 20:
        qn = (red_n + 12.0 * prior_q) / (sold_n + 12.0)
        q = 0.55 * q + 0.45 * qn
    repeat = (reps + 20.0 * 0.15) / (red + 20.0) if red > 0 else 0.15
    if network and red_n > 5:
        cross = cross_n / red_n
        cross = 0.65 * cross + 0.35 * 5.6
    else:
        cross = 5.6 if network else 0.0
    return _clip(q, 0.20, 0.97), _clip(repeat, 0.0, 0.70), _clip(cross, 0.0, 16.0)


def _predict_sales(meal, store, price, network, media, obs):
    heats = obs.get("district_index") or [100, 100, 100]
    try:
        heat = _clip(_num(heats[_STORES.index(store)], 100.0), 20.0, 300.0)
    except Exception:
        heat = 100.0
    if media <= 0:
        vals = [x["sold"] for x in _S["records"] if x["meal"] == meal and x["media"] == 0]
        return (sum(vals) / len(vals)) if vals else 0.0

    estimates = []
    weights = []
    records = [x for x in _S["records"] if x["meal"] == meal and x["media"] > 0]
    for x in records[-7:]:
        age = max(0, int(_num(obs.get("round", 1), 1)) - x["round"])
        base = x["sold"] * (1.10 if x.get("capped") else 1.0)
        v = base * (media / float(x["media"])) ** 0.65
        v *= _clip((heat / max(20.0, x["heat"])) ** 0.80, 0.45, 2.2)
        v *= _clip((x["price"] / float(price)) ** 1.60, 0.40, 2.4)
        if x["network"] != network:
            v *= 1.04 if network else 0.97
        estimates.append(v)
        weights.append(1.0 / (1.0 + 0.16 * age))

    # Weak prior avoids both premature abandonment and overconfident extrapolation.
    prior = _PRIOR_SALES[meal] * (media / 800.0) ** 0.65
    prior *= (heat / 100.0) ** 0.80
    prior *= (_OPEN_PRICE[meal] / float(price)) ** 1.60
    estimates.append(prior)
    weights.append(0.32 if records else 1.0)
    return max(0.0, sum(v * w for v, w in zip(estimates, weights)) / sum(weights))


def _unit_value(meal, price, network, round_no):
    q, repeat, cross = _quality(meal, network, round_no)
    disp = _clip(_S["disp_ratio"], 0.0, 1.0)
    voucher = 0.96 * price - _COST[meal] - cross - 12.0 * _SEATS[meal] * disp
    revisit = repeat * (22.0 - 12.0 * disp)
    return q * max(-50.0, voucher + revisit)


def _choose(obs):
    round_no = int(_num(obs.get("round", 1), 1))
    forecasts = _forecast(obs)
    active_single, active_network = _active_seats(round_no)
    heats = obs.get("district_index") or [100, 100, 100]

    # A common-budget, common-seat-capacity experiment for each product.
    if round_no <= 3:
        meal = _MEALS[round_no - 1]
        store = max(_STORES, key=lambda s: _num(heats[_STORES.index(s)], 100.0))
        network = meal != "lunch"
        price = _price_candidates(obs, meal, round_no)[0]
        # Use the opening reference price unless a live peer requires a lower one.
        pcs = _price_candidates(obs, meal, round_no)
        price = min(pcs, key=lambda p: (abs(p - _OPEN_PRICE[meal]), p))
        limit = _issue_limit(obs, meal, store, network, forecasts, active_single, active_network)
        return {"store": store, "meal": meal, "content": _CONTENT[meal],
                "price_yuan": int(price), "media_yuan": 800 if limit else 0,
                "limit": int(limit), "network": bool(network)}

    best = None
    last_used = {}
    for x in _S["records"]:
        last_used[x["meal"]] = max(last_used.get(x["meal"], 0), x["round"])
    for meal in _MEALS:
        for store in _STORES:
            heat = _clip(_num(heats[_STORES.index(store)], 100.0), 20.0, 300.0)
            for network in (False, True):
                limit = _issue_limit(obs, meal, store, network, forecasts, active_single, active_network)
                if limit <= 0:
                    continue
                for price in _price_candidates(obs, meal, round_no):
                    unit = _unit_value(meal, price, network, round_no)
                    for media in _MEDIA:
                        demand = _predict_sales(meal, store, price, network, media, obs)
                        sold = min(float(limit), demand)
                        net = sold * unit - media
                        # Small information bonus for a product not tested recently.
                        age = round_no - last_used.get(meal, 0)
                        bonus = 1.10 if age >= 6 else 1.0
                        objective = net * bonus
                        # Prefer not to relocate low-margin meals when nearly tied.
                        objective -= (0.25 if network and meal == "lunch" else 0.0)
                        key = (objective, net, -media)
                        if best is None or key > best[0]:
                            best = (key, {"store": store, "meal": meal,
                                    "content": _CONTENT[meal], "price_yuan": int(price),
                                    "media_yuan": int(media), "limit": int(limit),
                                    "network": bool(network)})
    if best is None:
        return {"store": "office", "meal": "lunch", "content": "menu",
                "price_yuan": 49, "media_yuan": 0, "limit": 0, "network": False}
    action = best[1]
    # If every forecast looks unprofitable, use a cheap live test rather than
    # repeatedly committing a large budget on the strength of a stale prior.
    if best[0][1] < 0 and round_no <= 14 and action["media_yuan"] > 200:
        action["media_yuan"] = 200
    # Avoid abrupt extrapolation from one excellent day.
    last = _S.get("last")
    if last and action["media_yuan"] > 0:
        ceiling = max(500, int(last["media"] * 1.8 + 100))
        action["media_yuan"] = min(action["media_yuan"], ceiling)
    return action


def decide(observation):
    """Return one schema-valid Action; all monetary outputs are integer yuan."""
    try:
        if not isinstance(observation, dict):
            raise ValueError("observation must be an object")
        _ingest(observation)
        action = _choose(observation)
        cash_yuan = max(0, int(_num(observation.get("cash_fen", 0), 0)) // 100)
        # Preserve a small operating buffer for kitchen and displacement receipts.
        spendable = cash_yuan if cash_yuan < 1500 else cash_yuan - 800
        action["media_yuan"] = max(0, min(int(action["media_yuan"]), spendable))
        action["price_yuan"] = max(1, int(action["price_yuan"]))
        action["limit"] = max(0, int(action["limit"]))
        action["network"] = bool(action["network"])
        _S["last"] = {
            "round": int(_num(observation.get("round", 1), 1)),
            "store": action["store"], "meal": action["meal"],
            "price": action["price_yuan"], "media": action["media_yuan"],
            "limit": action["limit"], "network": action["network"],
            "heat": _num((observation.get("district_index") or [100, 100, 100])[_STORES.index(action["store"])], 100.0),
        }
        return action
    except Exception:
        # Schema-valid and cash-safe even if a report is unexpectedly malformed.
        return {"store": "office", "meal": "lunch", "content": "menu",
                "price_yuan": 49, "media_yuan": 0, "limit": 0, "network": False}
