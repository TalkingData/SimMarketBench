# Adaptive county-partner cultivation strategy (Python standard library only).
_S = None

def _i(x, d=0):
    try:
        return int(x)
    except Exception:
        return d

def _init(obs):
    global _S
    _S = {"cells": {}, "cs": {}, "search": {}, "eff": 2.5, "cm": 1.0, "coach_used": 0, "ma_prev": 0}
    for b in obs["board"]:
        pid = _i(b["partner_id"]); sec = b["sector"]; cid = _i(b["county_id"])
        hc = max(1, _i(b.get("historical_cases", 0)))
        hr = _i(b.get("historical_retained", 0)) / hc
        _S["cells"][(pid, sec)] = {
            "county": cid, "ratio": 1.3, "lo": 0.1, "hi": 0.0, "probes": 0,
            "cum_listed": 0, "cum_existing": 0, "ex_frac": 0.3,
            "last_places": 0, "last_cap": _i(b.get("declared_capacity", 0)),
            "pending": 0, "paused": 0, "managed_active": 0, "managed_orders": 0,
            "hist_ret": hr, "fill": 0.8, "coach_last": 0,
        }
        ck = (cid, sec)
        if ck not in _S["cs"]:
            ro = _i(b.get("recent_orders", 0)); ra = max(1, _i(b.get("recent_active", 1)))
            yact = max(1.0, min(15.0, ro / ra))
            _S["cs"][ck] = {"base_orders": max(0, ro),
                            "base_search": max(1, _i(b.get("search_index", 1))),
                            "cum_listed": 0, "yield": yact * 0.6, "y_active": yact}
        _S["search"].setdefault(ck, {})[_i(obs["round"])] = _i(b.get("search_index", 1))

def _update_ratio(st, f):
    r = st["ratio"]
    if f >= 0.95:
        st["hi"] = r if st["hi"] <= 0 else min(st["hi"], r)
        st["probes"] += 1
        step = max(0.04, 0.24 * (0.78 ** st["probes"]))
        nr = max(st["lo"] * 1.01, r * (1.0 - step))
    elif f >= 0.6:
        nr = r * 0.99
    elif f >= 0.35:
        st["lo"] = max(st["lo"], r); nr = r * 1.18
    else:
        st["lo"] = max(st["lo"], r)
        if st["hi"] > 0:
            nr = min(st["hi"] * 1.02, max(st["lo"] * 1.05, r * 1.4))
            st["probes"] += 2
        else:
            nr = r * 1.5
    st["ratio"] = max(0.1, min(8.0, nr))

def decide(obs):
    try:
        return _decide(obs)
    except Exception:
        return {"offers": []}

def _decide(obs):
    global _S
    r = _i(obs["round"]); board = obs["board"]
    if _S is None or r == 1:
        _init(obs)
    for b in board:
        ck = (_i(b["county_id"]), b["sector"])
        _S["search"].setdefault(ck, {})[r] = _i(b.get("search_index", 1))
    rec = obs.get("last_receipt")
    if rec and rec.get("cells"):
        pool_before = {ck: 300 - _S["cs"][ck]["cum_listed"] for ck in _S["cs"]}
        cap_tot = {}
        for b in board:
            ck = (_i(b["county_id"]), b["sector"])
            cap_tot[ck] = cap_tot.get(ck, 0) + _S["cells"][(_i(b["partner_id"]), b["sector"])]["last_cap"]
        ma = 0; paused_tot = 0; managed_tot = 0
        for c in rec["cells"]:
            key = (_i(c["partner_id"]), c["sector"])
            st = _S["cells"].get(key)
            if st is None:
                continue
            listed = _i(c.get("listed", 0)); ex = _i(c.get("existing", 0))
            st["cum_listed"] += listed; st["cum_existing"] += ex
            if listed > 0:
                st["ex_frac"] = 0.6 * st["ex_frac"] + 0.4 * (ex / listed)
            st["pending"] = _i(c.get("pending", 0))
            st["paused"] = _i(c.get("paused", 0))
            st["managed_active"] = _i(c.get("managed_active", 0))
            st["managed_orders"] = _i(c.get("managed_orders", 0))
            ma += st["managed_active"]; paused_tot += st["paused"]
            managed_tot += st["cum_listed"]
            ck = (st["county"], key[1])
            denom = min(st["last_places"], st["last_cap"])
            if denom > 0:
                f = listed / denom
                st["fill"] = 0.5 * st["fill"] + 0.5 * f
                pool_constrained = pool_before.get(ck, 300) < cap_tot.get(ck, 0)
                if not (pool_constrained and f < 0.5):
                    _update_ratio(st, f)
        p1 = _S["ma_prev"]
        if p1 > 0:
            if ma < 0.96 * p1:
                _S["cm"] = min(2.5, _S["cm"] + 0.25)
            elif ma > 1.02 * p1:
                _S["cm"] = max(0.25, _S["cm"] - 0.15)
        _S["ma_prev"] = ma
        if managed_tot > 0:
            pf = paused_tot / managed_tot
            if pf > 0.15:
                _S["cm"] = min(2.5, _S["cm"] + 0.3)
            elif pf < 0.04:
                _S["cm"] = max(0.25, _S["cm"] - 0.3)
    for ck in _S["cs"]:
        _S["cs"][ck]["cum_listed"] = sum(
            _S["cells"][k]["cum_listed"] for k in _S["cells"]
            if (_S["cells"][k]["county"], k[1]) == ck)
    if rec:
        seen = set()
        for b in board:
            ck = (_i(b["county_id"]), b["sector"])
            if ck in seen:
                continue
            seen.add(ck)
            cs = _S["cs"][ck]
            ro = _i(b.get("recent_orders", 0)); ra = max(1, _i(b.get("recent_active", 1)))
            cs["y_active"] = 0.5 * cs["y_active"] + 0.5 * max(1.0, min(20.0, ro / ra))
            mc = cs["cum_listed"]
            if mc > 0:
                s_prev = _S["search"].get(ck, {}).get(r - 1, cs["base_search"])
                base = cs["base_orders"] * (max(1, s_prev) / cs["base_search"])
                yobs = max(0.0, min(40.0, (ro - base) / mc))
                cs["yield"] = 0.55 * cs["yield"] + 0.45 * yobs
    remaining = 15 - r
    # ---- per-cell price / value ----
    info = {}
    for b in board:
        pid = _i(b["partner_id"]); sec = b["sector"]; cid = _i(b["county_id"])
        key = (pid, sec); ck = (cid, sec)
        st = _S["cells"][key]; cs = _S["cs"][ck]
        cap = _i(b.get("declared_capacity", 0)); rival = _i(b.get("rival_offer_fen", 0))
        eff_rival = max(rival, 800)
        ask = st["ratio"] * eff_rival
        mrate = st["managed_orders"] / max(1, st["managed_active"]) if st["managed_active"] > 0 else 0.0
        rate = max(cs["yield"], 0.5 * cs["y_active"], 0.6 * mrate)
        value_cap = 0.9 * rate * min(remaining, 7.0) * 640.0 * (1.0 - 0.5 * st["ex_frac"])
        if r == 1:
            value_cap = max(value_cap, 1.25 * eff_rival)
        elif r == 2:
            value_cap = max(value_cap, 1.1 * eff_rival)
        T = min(ask, value_cap)
        if T >= value_cap * 0.99:
            st["ratio"] = max(0.1, min(st["ratio"], value_cap / eff_rival))
        info[key] = {"cap": cap, "ck": ck, "T": T, "value": value_cap, "eff_rival": eff_rival}
    # ---- pool split weights (favor cost-effective cells) ----
    wtot = {}
    for b in board:
        pid = _i(b["partner_id"]); sec = b["sector"]; ck = (_i(b["county_id"]), sec)
        key = (pid, sec); st = _S["cells"][key]; d = info[key]
        ce = d["value"] / max(1.0, d["T"])
        ce = max(0.2, min(3.0, ce))
        w = d["cap"] * (0.5 + st["hist_ret"]) * (0.4 + st["fill"]) * (1.15 - st["ex_frac"]) * ce
        wtot[ck] = wtot.get(ck, 0.0) + max(0.01, w)
    rows = []
    for b in board:
        pid = _i(b["partner_id"]); sec = b["sector"]; cid = _i(b["county_id"])
        key = (pid, sec); ck = (cid, sec)
        st = _S["cells"][key]; cs = _S["cs"][ck]; d = info[key]
        cap = d["cap"]; pool_left = max(0, 300 - cs["cum_listed"])
        if cap <= 0 or pool_left <= 0:
            places = 0
        else:
            ce = max(0.2, min(3.0, d["value"] / max(1.0, d["T"])))
            w = max(0.01, cap * (0.5 + st["hist_ret"]) * (0.4 + st["fill"]) * (1.15 - st["ex_frac"]) * ce)
            share = pool_left if wtot[ck] <= 0 else int(pool_left * w / wtot[ck])
            places = min(cap, max(0, share), pool_left)
        T = d["T"]
        if d["value"] < 800.0:
            places = 0
        if places <= 0:
            L = F = R = 0
        else:
            L = int(round(0.55 * T / 100.0)) * 100
            F = int(round(0.20 * T / 100.0)) * 100
            R = int(round(0.25 * T / 100.0)) * 100
        st["last_cap"] = cap
        rows.append({"partner_id": pid, "sector": sec, "places": places,
                     "listing_fen": L, "first_fen": F, "retain_fen": R,
                     "coach_days": 0, "_ck": ck, "_key": key})
    # ---- coach allocation ----
    max_days = _i(obs.get("coach_days", 20)); cdf = _i(obs.get("coach_day_fen", 80000))
    days = {}; used = 0
    cm = _S["cm"]
    cap_total = int(max(50, min(260, 110 * cm)))
    room = max(0, cap_total - _S["coach_used"])
    if r == 1:
        for row in sorted(rows, key=lambda x: -x["places"]):
            if used >= min(6, max_days, room):
                break
            if row["places"] > 0:
                days[row["_key"]] = 1; used += 1
    else:
        eff_weeks = max(1.0, min(3.0, remaining - 1))
        cands = []
        for row in rows:
            st = _S["cells"][row["_key"]]; cs = _S["cs"][row["_ck"]]
            need = st["pending"]
            if need <= 0:
                continue
            rate = max(cs["yield"], 0.4 * cs["y_active"])
            rate = max(0.0, min(30.0, rate))
            rem = need; d = 0
            while rem > 0 and d < max_days:
                cov = min(14, rem)
                val = cov * rate * eff_weeks * 640.0 * 0.5 * cm
                cands.append((val, row["_key"]))
                rem -= 14; d += 1
        cands.sort(key=lambda x: -x[0])
        hedge = int(round(3 * cm)) if r <= 9 else 1
        hedge = max(0, min(hedge, room, max_days))
        for val, key in cands:
            if used >= max_days or used >= room:
                break
            if days.get(key, 0) >= max_days:
                continue
            if val >= 0.8 * cdf or used < hedge:
                days[key] = days.get(key, 0) + 1; used += 1
    for row in rows:
        row["coach_days"] = days.get(row["_key"], 0)
        _S["cells"][row["_key"]]["coach_last"] = row["coach_days"]
    _S["coach_used"] += used
    # ---- budget fit ----
    avail = _i(obs.get("available_fen", 0))
    def _total():
        return sum(x["places"] * (x["listing_fen"] + x["first_fen"] + x["retain_fen"]) + x["coach_days"] * cdf for x in rows)
    tot = _total()
    if tot > avail:
        # trim coach days first (lowest marginal value)
        for row in sorted(rows, key=lambda x: x["coach_days"]):
            while tot > avail and row["coach_days"] > 0:
                row["coach_days"] -= 1; tot = _total()
        # then scale places proportionally
        if tot > avail:
            offer_cost = sum(x["places"] * (x["listing_fen"] + x["first_fen"] + x["retain_fen"]) for x in rows)
            coach_cost = sum(x["coach_days"] * cdf for x in rows)
            budget_offers = max(0, avail - coach_cost)
            if offer_cost > 0:
                fac = budget_offers / offer_cost
                for row in rows:
                    row["places"] = int(row["places"] * fac)
            tot = _total()
            guard = 0
            while tot > avail and guard < 200000:
                big = max(rows, key=lambda x: x["places"] * (x["listing_fen"] + x["first_fen"] + x["retain_fen"]) + x["coach_days"] * cdf)
                if big["places"] > 0:
                    big["places"] -= 1
                elif big["coach_days"] > 0:
                    big["coach_days"] -= 1
                else:
                    break
                tot = _total(); guard += 1
    for row in rows:
        _S["cells"][row["_key"]]["last_places"] = row["places"]
    offers = []
    for row in rows:
        if row["places"] <= 0 and row["coach_days"] <= 0:
            continue
        offers.append({"partner_id": int(row["partner_id"]), "sector": row["sector"],
                       "places": int(row["places"]), "listing_fen": int(row["listing_fen"]),
                       "first_fen": int(row["first_fen"]), "retain_fen": int(row["retain_fen"]),
                       "coach_days": int(row["coach_days"])})
    return {"offers": offers}
