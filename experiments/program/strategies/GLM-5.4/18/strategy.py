import json

_S = {"cum": {}, "last": {}, "gp3": None}


def _decide(obs):
    rnd = int(obs.get("round", 1))
    board = obs.get("board") or []
    avail = int(obs.get("available_fen", 0))
    coach_cap = int(obs.get("coach_days", 0))
    coach_fen = int(obs.get("coach_day_fen", 80000))
    cum = _S["cum"]

    if _S["gp3"] is None:
        hc = 0
        hr = 0
        for row in board:
            hc += int(row.get("historical_cases", 0) or 0)
            hr += int(row.get("historical_retained", 0) or 0)
        _S["gp3"] = max(0.05, min(0.85, hr / hc)) if hc > 0 else 0.30

    lr = obs.get("last_receipt") or None
    if lr:
        for c in lr.get("cells", []):
            key = (int(c.get("partner_id", 0)), str(c.get("sector", "")))
            d = cum.setdefault(key, {"listed": 0, "ex": 0, "first": 0, "fo": 0,
                                     "due": 0, "ret": 0, "helped": 0, "restored": 0,
                                     "pend": 0, "po": 0, "wk_listed": 0,
                                     "mo": 0, "ma": 0})
            d["listed"] += int(c.get("listed", 0))
            d["wk_listed"] = int(c.get("listed", 0))
            d["ex"] += int(c.get("existing", 0))
            d["first"] += int(c.get("first", 0))
            d["fo"] += int(c.get("first_orders", 0))
            d["due"] += int(c.get("due", 0))
            d["ret"] += int(c.get("retained", 0))
            d["helped"] += int(c.get("helped", 0))
            d["restored"] += int(c.get("restored", 0))
            d["pend"] = int(c.get("pending", 0))
            d["po"] = int(c.get("pending_orders", 0))
            d["mo"] = int(c.get("managed_orders", 0))
            d["ma"] = int(c.get("managed_active", 0))

    tl = sum(d["listed"] for d in cum.values())
    tf = sum(d["first"] for d in cum.values())
    td = sum(d["due"] for d in cum.values())
    tr = sum(d["ret"] for d in cum.values())
    gp1 = 0.45 if tl < 20 else max(0.05, min(0.95, tf / tl))
    if td >= 15:
        _S["gp3"] = max(0.05, min(0.85, tr / td))
    gp3 = _S["gp3"]

    weeks_op = 15 - rnd
    listed_cs = {}
    for (p, s), d in cum.items():
        ck = ((p - 1) // 2 + 1, s)
        listed_cs[ck] = listed_cs.get(ck, 0) + d["listed"]

    rows = []
    for row in board:
        pid = int(row.get("partner_id", 0))
        sec = str(row.get("sector", ""))
        county = int(row.get("county_id", 0) or ((pid - 1) // 2 + 1))
        key = (pid, sec)
        cap = int(row.get("declared_capacity", 0) or 0)
        rival = int(row.get("rival_offer_fen", 0) or 0)
        ro = int(row.get("recent_orders", 0) or 0)
        ra = int(row.get("recent_active", 0) or 0)
        d = cum.get(key)
        p1, p3r, exr, fo = gp1, gp3, 0.35, None
        if d and d["listed"] >= 8:
            p1 = max(0.05, min(0.95, d["first"] / d["listed"]))
            fo = max(0.05, d["fo"] / d["listed"])
            exr = min(1.0, d["ex"] / d["listed"])
        if d and d["due"] >= 10:
            p3r = max(0.05, min(0.85, d["ret"] / d["due"]))
        if fo is not None:
            if d["ma"] >= 10:
                steady = max(0.05, d["mo"] / d["ma"])
            else:
                steady = fo * 0.75 / max(0.05, p1)
            base = fo + p1 * steady * (weeks_op - 1)
        else:
            intensity = ro / max(1, ra)
            pw = max(0.10, min(1.5, 0.375 * intensity))
            base = pw * weeks_op
        inc = base * (1.0 - 0.6 * exr)
        V = int(640 * inc)
        if V < 1000:
            rows.append({"key": key, "pid": pid, "sec": sec, "V": V,
                         "per": 3, "places": 0, "coach": 0,
                         "l": 1, "f": 1, "r": 1})
            continue
        comp = False
        if rival > 0:
            T = min(int(V * 0.78), int(rival * 1.05))
            comp = int(rival * 1.05) <= int(V * 0.78)
        else:
            T = int(V * 0.55)
        prev = _S["last"].get(key)
        if prev and prev.get("places", 0) > 0 and d is not None:
            fill = d["wk_listed"] / prev["places"]
            if fill < 0.4:
                T = int(T * 1.25)
            elif fill < 0.8:
                T = int(T * 1.10)
            elif fill >= 0.99:
                T = int(T * 0.95)
        T = min(T, int(V * 0.85))
        if T < 400:
            rows.append({"key": key, "pid": pid, "sec": sec, "V": V,
                         "per": 3, "places": 0, "coach": 0,
                         "l": 1, "f": 1, "r": 1})
            continue
        p1q = max(0.15, p1)
        p3q = max(0.10, p3r)
        if comp:
            sh_l, sh_f, sh_r = 0.40, 0.275, 0.325
        else:
            sh_l, sh_f, sh_r = 0.25, 0.35, 0.40
        listing = max(1, int(round(T * sh_l)))
        first = min(3 * T, max(1, int(round(T * sh_f / p1q))))
        retain = min(3 * T, max(1, int(round(T * sh_r / (p1q * p3q)))))
        p1p = min(0.92, p1q * 1.25 + 0.05)
        p3p = min(0.92, p3q * 1.25 + 0.05)
        cost_p = listing + p1p * first + p1p * p3p * retain
        limit = 0.90 * V
        if cost_p > limit > 0:
            sc = limit / cost_p
            listing = max(1, int(listing * sc))
            first = max(1, int(first * sc))
            retain = max(1, int(retain * sc))
        per = listing + first + retain
        rows.append({"key": key, "pid": pid, "sec": sec, "cap": cap,
                     "county": county, "V": V, "l": listing, "f": first,
                     "r": retain, "per": per, "places": cap, "coach": 0})

    remaining = {}
    for r in sorted(rows, key=lambda x: -x["V"]):
        if r["places"] <= 0:
            continue
        ck = (r.get("county", 0), r["sec"])
        if ck not in remaining:
            remaining[ck] = max(0, 300 - listed_cs.get(ck, 0))
        g = min(r["places"], remaining[ck])
        r["places"] = g
        remaining[ck] -= g

    th = sum(d["helped"] for d in cum.values())
    trs = sum(d["restored"] for d in cum.values())
    coach_budget = min(coach_cap, 2) if rnd >= 2 else 0
    if th >= 60 and trs < 0.10 * th:
        coach_budget = 0
    coach_total = 0
    cand = []
    for r in rows:
        d = cum.get(r["key"])
        if d and d["pend"] > 0 and d["po"] >= 35:
            cand.append((d["po"], r))
    cand.sort(key=lambda x: -x[0])
    for po, r in cand:
        if coach_total >= coach_budget:
            break
        g = min(2, coach_budget - coach_total)
        r["coach"] = g
        coach_total += g

    eff_avail = max(0, avail - 500000)

    def commit():
        return sum(x["places"] * x["per"] + x["coach"] * coach_fen for x in rows)

    order = sorted(rows, key=lambda x: x["V"])
    idx = 0
    guard = 0
    while commit() > eff_avail and idx < len(order) and guard < 300000:
        r = order[idx]
        if r["places"] > 0:
            r["places"] -= 1
        else:
            idx += 1
        guard += 1
    for r in sorted(rows, key=lambda x: x["V"]):
        while commit() > eff_avail and r["coach"] > 0:
            r["coach"] -= 1

    offers = []
    for r in rows:
        _S["last"][r["key"]] = {"places": r["places"]}
        if r["places"] <= 0 and r["coach"] <= 0:
            continue
        offers.append({"partner_id": r["pid"], "sector": r["sec"],
                       "places": int(r["places"]),
                       "listing_fen": int(r["l"]), "first_fen": int(r["f"]),
                       "retain_fen": int(r["r"]), "coach_days": int(r["coach"])})
    return {"offers": offers}


def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        return {}
