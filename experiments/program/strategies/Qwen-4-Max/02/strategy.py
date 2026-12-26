"""Adaptive scheduling strategy for the appliance deep-cleaning business.

Only the Python standard library is used.  ``decide(observation)`` returns a
workbench action dict.  All numbers are integer fen / basis points.
"""

REGIONS = ("north", "east", "south", "west")
CHANNELS = ("platform", "voucher", "community", "crm")
BASE_FEN = {"ac": 18900, "hood": 24900, "home": 54900}
MAT_FEN = {"ac": 1800, "hood": 2400, "home": 4500}
UNITS = {"ac": 3, "hood": 4, "home": 7}
FEE = {"platform": 0.10, "voucher": 0.08, "community": 0.04, "crm": 0.0}
SHARED_BASE = (1600, 1780, 1960)
CORE_GUAR = (16500, 18700, 20900)
CORE_PIECE = (550, 730, 910)
PART_GUAR = (14000, 18000, 22000)
DEF_CPB = {"platform": 4200.0, "voucher": 3200.0, "community": 2200.0, "crm": 1400.0}
SHARE = {"crm": 0.55, "community": 0.55, "voucher": 0.45, "platform": 1.0}
END_DAY = 182

MEM = {"ready": False, "r": {}, "ab_pick": None, "ab": {}}


def _i(d, k, dv=0):
    if not isinstance(d, dict):
        return dv
    v = d.get(k, dv)
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return int(v)
    return dv


def _f(d, k, dv=0.0):
    if not isinstance(d, dict):
        return dv
    v = d.get(k, dv)
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    return dv


def _clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def _new_state(reg):
    rq = _i(reg, "rival_quote", 10000)
    if rq <= 0:
        rq = 10000
    q = int(_clamp(rq - 200, 9000, 11200))
    return {
        "quote": q,
        "vquote": max(8000, q - 500),
        "service": "home",
        "pay": 0,
        "guar": 0,
        "core": 1,
        "partner": 1,
        "req_core": 0,
        "mult": {c: 1.0 for c in CHANNELS},
        "cpb": dict(DEF_CPB),
        "net": {c: 0.0 for c in CHANNELS},
        "nsr": 0.0,
        "fill": 0.6,
        "units_avg": 6.0,
        "flex": 8.0,
        "core_util": 0.7,
        "target": 0.0,
        "tscale": 1.0,
        "cap": 3,
        "early": 80,
        "vdays": "any",
        "bid": 50000,
        "bid_last": 0,
        "won": 0,
        "tenders": 0,
        "bad": 0,
        "cpm_mult": 1.2,
        "audience": "broad",
        "zero_book": 0,
        "refund": 0.0,
    }


def _theo_net(st, ch, service, dispatch):
    """Theoretical contribution per job before marketing (fen)."""
    price = BASE_FEN[service] * st["quote"] / 10000.0
    if ch == "voucher":
        price = BASE_FEN[service] * st["vquote"] / 10000.0
    rate = SHARED_BASE[st["pay"]]
    sur = dispatch if ch in ("platform", "voucher", "crm") else dispatch / 3.0
    units = UNITS[service]
    labor = (units + 0.6) * (rate + sur)
    return price * (1.0 - FEE[ch]) - MAT_FEN[service] - labor


def _update(st, reg, days_last, dispatch):
    rec = reg.get("recent") or {}
    if not isinstance(rec, dict) or not rec:
        return
    days_last = max(1, days_last)
    booked = {c: _i(rec, "booked_" + c) for c in CHANNELS}
    noslot = {c: _i(rec, "no_slot_" + c) for c in CHANNELS}
    comp = {c: _i(rec, "completed_" + c) for c in CHANNELS}
    kept = {c: _i(rec, "kept_" + c) for c in CHANNELS}
    ref = {c: _i(rec, "refund_" + c) for c in CHANNELS}
    spend = {c: _i(rec, "spend_fen_" + c) for c in CHANNELS}
    rev = {c: _i(rec, "receipts_fen_" + c) for c in CHANNELS}
    cost = {c: _i(rec, "cost_fen_" + c) for c in CHANNELS}
    tb = sum(booked.values())
    tn = sum(noslot.values())
    tc = sum(comp.values())
    tk = sum(kept.values())
    tr = sum(ref.values())
    nsr = tn / float(max(1, tb + tn))
    st["nsr"] = 0.5 * st["nsr"] + 0.5 * nsr
    st["refund"] = 0.6 * st["refund"] + 0.4 * (tr / float(max(1, tk + tr)))
    sa = _i(rec, "service_ac")
    sh = _i(rec, "service_hood")
    sm = _i(rec, "service_home")
    if sa + sh + sm > 0:
        ua = (3.0 * sa + 4.0 * sh + 7.0 * sm) / float(sa + sh + sm)
        st["units_avg"] = 0.5 * st["units_avg"] + 0.5 * _clamp(ua, 3.0, 7.0)
    jf = _i(rec, "jobs_flex")
    if jf > 0 or tc > 0:
        fu = _clamp(jf * st["units_avg"] / days_last, 0.0, 24.0)
        st["flex"] = 0.6 * st["flex"] + 0.4 * fu
    core_n = 0
    stf = reg.get("staff")
    if isinstance(stf, (list, tuple)) and stf:
        core_n = _i({"v": stf[0]}, "v", 0)
    if core_n > 0:
        cap_jobs = core_n * days_last * 8.0 / max(3.0, st["units_avg"])
        u = _i(rec, "jobs_core") / max(1.0, cap_jobs)
        st["core_util"] = 0.5 * st["core_util"] + 0.5 * _clamp(u, 0.0, 1.5)
    for c in CHANNELS:
        if booked[c] >= 2:
            obs_cpb = spend[c] / float(booked[c])
            st["cpb"][c] = _clamp(0.55 * st["cpb"][c] + 0.45 * obs_cpb, 200.0, 60000.0)
            st["zero_book"] = 0
        elif spend[c] > 500:
            st["cpb"][c] = _clamp(st["cpb"][c] * 1.5, 200.0, 60000.0)
        net_obs = 0.0
        if comp[c] >= 2:
            net_obs = (rev[c] - cost[c]) / float(comp[c])
        theo = _theo_net(st, c, st["service"], dispatch)
        if net_obs > 0:
            st["net"][c] = 0.5 * net_obs + 0.5 * theo
        else:
            st["net"][c] = theo
        net = max(1.0, st["net"][c])
        roi = net / max(200.0, st["cpb"][c])
        m = st["mult"][c]
        if spend[c] > 500 and booked[c] == 0:
            m *= 0.55
        elif roi < 1.15:
            m *= 0.65
        elif roi < 1.7:
            m *= 0.9
        elif roi > 3.0:
            m *= 1.12
        elif roi > 2.2:
            m *= 1.05
        st["mult"][c] = _clamp(m, 0.03, 2.5)
    if st["target"] > 0:
        fill = tb / float(max(1.0, st["target"]))
        st["fill"] = 0.5 * st["fill"] + 0.5 * _clamp(fill, 0.0, 2.0)
    if st["nsr"] > 0.15:
        st["tscale"] = _clamp(st["tscale"] * 0.85, 0.35, 2.6)
        st["quote"] = int(_clamp(st["quote"] + 250, 8500, 13500))
        st["bad"] += 1
    elif st["fill"] > 0.9 and st["nsr"] < 0.04:
        st["tscale"] = _clamp(st["tscale"] * 1.18, 0.35, 2.6)
        st["quote"] = int(_clamp(st["quote"] + 200, 8500, 13500))
        st["bad"] = 0
    elif st["fill"] < 0.55:
        st["quote"] = int(_clamp(st["quote"] - 200, 8500, 13500))
        st["bad"] = 0
    else:
        st["bad"] = 0
    rq = _i(reg, "rival_quote", 10000)
    if rq > 0 and st["quote"] > rq + 1500 and st["fill"] < 0.8:
        st["quote"] = int(_clamp(rq + 1000, 8500, 13500))
    st["vquote"] = int(_clamp(st["quote"] - 500, 8000, 13000))
    if st["bad"] >= 3 and st["service"] == "home":
        st["service"] = "ac"
        st["bad"] = 0
    if st["refund"] > 0.25 and st["pay"] < 2:
        st["pay"] += 1
    rps = _i(rec, "rival_pay_signal", 0)
    if st["nsr"] > 0.25 and rps >= 1 and st["pay"] < 1:
        st["pay"] = 1
    issued = _i(rec, "issued_voucher")
    expired = _i(rec, "expired_voucher")
    if issued > 0 and expired / float(issued) > 0.25:
        st["cap"] = max(0, int(st["cap"] * 0.7))
    if _i(rec, "no_slot_voucher") > max(2, 0.3 * max(1, booked["voucher"])):
        st["vdays"] = "weekday"
    elif st["nsr"] < 0.08:
        st["vdays"] = "any"
    if _i(rec, "property_won") > 0:
        st["won"] += 1
    if st["bid_last"] > 0:
        st["tenders"] += 1
        if _i(rec, "property_won") > 0:
            st["bid"] = int(_clamp(st["bid"] * 0.85, 12000, 300000))
        else:
            st["bid"] = int(_clamp(st["bid"] * 1.4, 12000, 300000))
        st["bid_last"] = 0


def _runs(free):
    out = []
    c = 0
    for ch in str(free):
        if ch == "1":
            c += 1
        else:
            if c:
                out.append(c)
            c = 0
    if c:
        out.append(c)
    return out


def _shared_units(reg, day, days, service):
    """Average usable shared half-hours per day over the coming period."""
    roster = reg.get("shared_roster") or {}
    if not isinstance(roster, dict):
        return 0.0
    need = 4 if service in ("hood", "home") else 3
    tot = 0.0
    for k in range(day, day + days):
        arr = roster.get(str(k))
        if not isinstance(arr, list):
            continue
        for t in arr:
            if not isinstance(t, dict):
                continue
            if need >= 4 and not t.get("can_hood", True):
                continue
            u = sum(r for r in _runs(t.get("free_slots", "")) if r >= need)
            if u > 0:
                tot += max(0.0, u - 0.7)
    return tot / float(max(1, days))


def _capacity(st, reg, day, days):
    """Estimated deliverable half-hours per day for the region."""
    sh = _shared_units(reg, day, days, st["service"])
    core = st["core"] * 8.0
    flex = _clamp(st["flex"], 0.0, 24.0)
    sat = 0
    for k in range(day, day + days):
        if (k - 1) % 7 == 5:
            sat += 1
    part = st["partner"] * 8.0 * sat / float(max(1, days))
    return sh + core + flex + part


def _audit_shares(obs):
    out = {}
    arr = obs.get("audits")
    if not isinstance(arr, list):
        return out
    for a in arr:
        if not isinstance(a, dict):
            continue
        rk = a.get("region")
        if rk not in REGIONS:
            continue
        reasons = a.get("reasons") or {}
        if not isinstance(reasons, dict):
            continue
        tot = 0
        b = {"price": 0, "slot": 0, "trust": 0, "need": 0, "rival": 0, "other": 0}
        for k, v in reasons.items():
            if not isinstance(v, (int, float)):
                continue
            v = int(v)
            tot += v
            kl = str(k).lower()
            if any(s in kl for s in ("price", "cost", "expens", "budget", "\u4ef7", "\u8d35")):
                b["price"] += v
            elif any(s in kl for s in ("slot", "sched", "time", "wait", "queue", "\u6863", "\u65f6\u95f4", "\u6392")):
                b["slot"] += v
            elif any(s in kl for s in ("trust", "reput", "qualit", "review", "\u53e3\u7891", "\u4fe1\u4efb", "\u8d28\u91cf")):
                b["trust"] += v
            elif any(s in kl for s in ("need", "device", "demand", "\u9700\u6c42", "\u8bbe\u5907")):
                b["need"] += v
            elif any(s in kl for s in ("rival", "compet", "other", "\u540c\u884c", "\u5176\u4ed6")):
                b["rival"] += v
            else:
                b["other"] += v
        if tot > 0:
            key = (rk, _i(a, "published_day"))
            out[key] = {k: v / float(tot) for k, v in b.items()}
    return out


def _apply_audit(st, sh):
    if sh.get("price", 0) > 0.34:
        st["quote"] = int(_clamp(st["quote"] - 450, 8500, 13500))
        st["vquote"] = int(_clamp(st["quote"] - 600, 8000, 13000))
    if sh.get("slot", 0) > 0.30:
        st["tscale"] = _clamp(st["tscale"] * 0.85, 0.35, 2.6)
        if st["pay"] < 1:
            st["pay"] = 1
        st["want_core"] = min(3, st["core"] + 1)
    if sh.get("trust", 0) > 0.30 and st["pay"] < 2:
        st["pay"] += 1
    if sh.get("rival", 0) > 0.34:
        st["quote"] = int(_clamp(st["quote"] - 300, 8500, 13500))
    if sh.get("need", 0) > 0.45 and st["service"] == "home":
        st["service"] = "ac"


def _staff_request(st, reg, rnd, avail):
    """Decide monthly hiring: (core, partner, guarantee tier)."""
    if rnd <= 1:
        core, part = 1, 1
    else:
        core = st["core"]
        if st.get("want_core"):
            core = max(core, st["want_core"])
            st["want_core"] = 0
        if st["nsr"] > 0.12 or st["fill"] > 0.95:
            core = min(3, core + 1)
        elif st["core_util"] < 0.45 and st["fill"] < 0.8:
            core = max(0, core - 1)
        part = st["partner"]
        fw = _i(reg, "free_weekend_units")
        if st["nsr"] > 0.10 or fw < 16:
            part = min(2, max(1, part))
        elif st["core_util"] < 0.45 and st["fill"] < 0.7:
            part = 0
        if st["req_core"] > st["core"] and st["guar"] < 2:
            st["guar"] += 1
        elif st["req_core"] <= st["core"] and st["core_util"] > 0.85 and st["guar"] > 0:
            st["guar"] -= 1
    g = st["guar"]
    while core > 0 and (core * CORE_GUAR[g] * 28 + part * PART_GUAR[g] * 4) > 0.30 * avail:
        if part > 0:
            part -= 1
        else:
            core -= 1
    while part > 0 and (core * CORE_GUAR[g] * 28 + part * PART_GUAR[g] * 4) > 0.30 * avail:
        part -= 1
    st["req_core"] = core
    st["req_partner"] = part
    return [int(core), int(part), int(g)]


def _region_plan(st, reg, obs, days, rnd, monthly, avail):
    day = _i(obs, "day", 1)
    service = st["service"]
    cap_units = _capacity(st, reg, day, days)
    eff = max(3.0, st["units_avg"]) + 0.6
    target_day = cap_units / eff * 0.95
    st["target"] = target_day * days
    offers = reg.get("ad_offers") or {}
    budgets = {}
    remaining = max(0.0, target_day * st["tscale"])
    if rnd <= 2:
        remaining = max(remaining, 2.0)
    order = ("crm", "community", "voucher", "platform")
    alloc = {}
    for c in order:
        off = offers.get(c) or {}
        cpb = max(200.0, st["cpb"][c])
        if c in ("community", "crm"):
            supply_jobs = _i(off, "daily_max_fen") / cpb
        else:
            supply_jobs = remaining * 1.0
        want = min(remaining, supply_jobs)
        if c == "voucher":
            want = min(want, remaining * 0.55)
        if c == "platform" and rnd <= 2:
            want = max(want, min(remaining, 1.5))
        a = max(0.0, want) * st["mult"][c]
        alloc[c] = a
        remaining = max(0.0, remaining - a)
    for c in order:
        off = offers.get(c) or {}
        spend = alloc[c] * max(200.0, st["cpb"][c])
        if c in ("community", "crm"):
            spend = min(spend, float(_i(off, "daily_max_fen")))
        else:
            imp = _i(off, "daily_impressions")
            floor = _i(off, "floor_cpm_fen", 3000)
            cpm = max(1.0, floor * st["cpm_mult"])
            spend = min(spend, imp * cpm / 1000.0)
        budgets[c] = int(max(0, round(spend)))
    vjobs = alloc["voucher"]
    backlog = _i(reg, "vouchers")
    cap = int(round(vjobs))
    if backlog > max(3.0, target_day * 5.0):
        cap = 0
    cap = int(_clamp(cap, 0, 40))
    st["cap"] = cap
    plan = {
        "budget": budgets,
        "service": service,
        "quote": int(st["quote"]),
        "voucher_quote": int(st["vquote"]),
        "valid_days": 21,
        "cap": cap,
        "early": 100 if st["partner"] > 0 else 70,
        "pay": int(st["pay"]),
        "staff": None,
        "voucher_days": st["vdays"],
        "audience": st["audience"],
        "max_cpm_fen": {},
        "property_recruitment": True,
    }
    for c in ("platform", "voucher"):
        off = offers.get(c) or {}
        floor = _i(off, "floor_cpm_fen", 3000)
        plan["max_cpm_fen"][c] = int(max(0, round(floor * st["cpm_mult"])))
    if monthly:
        plan["staff"] = _staff_request(st, reg, rnd, avail)
    if st.get("comm_event"):
        plan["community_event"] = {
            "site": int(_clamp(_i(reg, "tender_site"), 0, 74)),
            "lead_days": 2,
            "minimum": 0,
            "slots": int(_clamp(round(target_day * days), 1, 40)),
        }
    return plan


def _period_days(rnd):
    return 3 if (rnd % 2 == 1) else 4


def _reset(obs):
    MEM["r"] = {}
    MEM["ready"] = True
    MEM["seen_audit"] = set()
    MEM["last_day"] = 0
    MEM["last_days"] = 3
    MEM["ab_idx"] = 0
    regs = obs.get("regions") or {}
    for k in REGIONS:
        reg = regs.get(k) or {}
        MEM["r"][k] = _new_state(reg)


def _ev_property(st, reg, avail, media):
    pr = reg.get("property_recruiting") or {}
    ac = _i(pr, "ac_estimate")
    hd = _i(pr, "hood_estimate")
    hh = _i(pr, "households_estimate")
    leads = max(0, min(hh if hh > 0 else (ac + hd), ac + hd))
    jobs = _clamp(leads * 0.10, 0.0, 40.0)
    net = _theo_net(st, "community", st["service"], _i(reg, "shared_dispatch_fen_per_halfhour", 300))
    net = max(8000.0, net)
    ev = jobs * net
    ceiling = int(min(0.40 * ev, 0.12 * max(0, avail), 0.06 * max(0, media), 260000))
    return max(0, ceiling)


def _validate(action, obs, monthly, tender_open):
    if not isinstance(action, dict):
        return {}
    if not action:
        return {}
    regs = obs.get("regions") or {}
    out = {}
    for k in REGIONS:
        p = action.get(k)
        if not isinstance(p, dict):
            return {}
        q = {}
        b = p.get("budget") or {}
        q["budget"] = {c: max(0, int(b.get(c, 0))) for c in CHANNELS}
        svc = p.get("service", "ac")
        q["service"] = svc if svc in ("ac", "hood", "home") else "ac"
        q["quote"] = max(0, int(p.get("quote", 10000)))
        q["voucher_quote"] = max(0, int(p.get("voucher_quote", 10000)))
        vd = int(p.get("valid_days", 14))
        q["valid_days"] = vd if vd in (7, 14, 21) else 14
        q["cap"] = max(0, int(p.get("cap", 0)))
        q["early"] = int(_clamp(int(p.get("early", 0)), 0, 100))
        q["pay"] = int(_clamp(int(p.get("pay", 0)), 0, 2))
        sf = p.get("staff")
        if monthly:
            if isinstance(sf, (list, tuple)) and len(sf) == 3:
                q["staff"] = [max(0, int(sf[0])), max(0, int(sf[1])), int(_clamp(int(sf[2]), 0, 2))]
            else:
                q["staff"] = [0, 0, 0]
        else:
            q["staff"] = None
        if isinstance(p.get("audit"), bool):
            q["audit"] = p["audit"]
        pr = p.get("products")
        if isinstance(pr, dict) and pr:
            pp = {c: v for c, v in pr.items() if c in CHANNELS and v in ("ac", "hood", "home")}
            if pp:
                q["products"] = pp
        vdd = p.get("voucher_days")
        if vdd in ("weekday", "weekend", "any"):
            q["voucher_days"] = vdd
        ce = p.get("community_event")
        if isinstance(ce, dict) and all(x in ce for x in ("site", "lead_days", "minimum", "slots")):
            q["community_event"] = {
                "site": int(_clamp(int(ce["site"]), 0, 74)),
                "lead_days": int(_clamp(int(ce["lead_days"]), 1, 7)),
                "minimum": max(0, int(ce["minimum"])),
                "slots": max(0, int(ce["slots"])),
            }
        mc = p.get("max_cpm_fen")
        if isinstance(mc, dict) and mc:
            mm = {c: max(0, int(mc[c])) for c in ("platform", "voucher") if c in mc}
            if mm:
                q["max_cpm_fen"] = mm
        aud = p.get("audience")
        if aud in ("broad", "intent"):
            q["audience"] = aud
        bid = int(p.get("property_bid_fen", 0))
        if tender_open and bid > 0:
            q["property_bid_fen"] = bid
        if isinstance(p.get("property_recruitment"), bool):
            q["property_recruitment"] = p["property_recruitment"]
        out[k] = q
    return out


def _fallback(obs, monthly):
    regs = obs.get("regions") or {}
    out = {}
    for k in REGIONS:
        reg = regs.get(k) or {}
        rq = _i(reg, "rival_quote", 10000) or 10000
        out[k] = {
            "budget": {"platform": 0, "voucher": 0, "community": 0, "crm": 0},
            "service": "ac",
            "quote": int(rq),
            "voucher_quote": int(rq),
            "valid_days": 14,
            "cap": 0,
            "early": 0,
            "pay": 0,
            "staff": [0, 0, 0] if monthly else None,
        }
    return out


def decide(observation):
    try:
        if not isinstance(observation, dict):
            return {}
        obs = observation
        rnd = _i(obs, "round", 1)
        day = _i(obs, "day", 1)
        if rnd <= 1 or not MEM.get("ready"):
            _reset(obs)
        monthly = bool(obs.get("monthly", False))
        tender_open = ((day - 1) % 14 == 0)
        fin = obs.get("finance") or {}
        avail = max(0, _i(fin, "available_fen"))
        media = max(0, _i(obs, "media_remaining_fen"))
        days = _period_days(rnd)
        days_last = MEM.get("last_days", 3)
        regs = obs.get("regions") or {}
        aud_shares = _audit_shares(obs)
        seen = MEM.setdefault("seen_audit", set())
        plans = {}
        total_staff_cost = 0
        for k in REGIONS:
            reg = regs.get(k) or {}
            st = MEM["r"].get(k)
            if st is None:
                st = _new_state(reg)
                MEM["r"][k] = st
            stf = reg.get("staff")
            if isinstance(stf, (list, tuple)) and len(stf) >= 2:
                st["core"] = max(0, int(stf[0]))
                st["partner"] = max(0, int(stf[1]))
            dispatch = _i(reg, "shared_dispatch_fen_per_halfhour", 300)
            if rnd > 1:
                _update(st, reg, days_last, dispatch)
            for (rk, pd), sh in aud_shares.items():
                if rk == k and (rk, pd) not in seen:
                    seen.add((rk, pd))
                    _apply_audit(st, sh)
            if st["core"] == 0 and st["partner"] == 0 and st["flex"] < 3.0:
                st["flex"] = 3.0
            plans[k] = _region_plan(st, reg, obs, days, rnd, monthly, avail)
            sf = plans[k].get("staff")
            if monthly and isinstance(sf, list):
                total_staff_cost += sf[0] * CORE_GUAR[sf[2]] * 28 + sf[1] * PART_GUAR[sf[2]] * 4
        # global pacing of marketing authorisations
        total_daily = sum(sum(p["budget"].values()) for p in plans.values())
        want = total_daily * days
        rounds_left = max(1, 52 - rnd + 1)
        media_allow = max(0.0, media * min(1.0, 2.2 / rounds_left) - 20000.0)
        reserve = total_staff_cost + 300000
        cash_allow = max(0.0, (avail - reserve) * 0.55)
        limit = min(media_allow, cash_allow)
        if want > 0 and limit < want:
            scale = max(0.0, limit / want)
            for p in plans.values():
                p["budget"] = {c: int(p["budget"][c] * scale) for c in CHANNELS}
        # audits: cheap diagnostics, a few per market
        audit_budget = max(0, avail - total_staff_cost - 400000)
        n_audit = 0
        if rnd in (2, 3, 12, 24, 36) and audit_budget >= 18000:
            for k in REGIONS:
                st = MEM["r"][k]
                poor = st["fill"] < 0.75 or st["nsr"] > 0.12 or rnd in (2, 3)
                if poor and audit_budget >= 18000 * (n_audit + 1):
                    plans[k]["audit"] = True
                    n_audit += 1
        # property tenders
        if tender_open:
            for k in REGIONS:
                reg = regs.get(k) or {}
                st = MEM["r"][k]
                pc = reg.get("property_contract") or {}
                if isinstance(pc, dict) and pc.get("owner") == 0 and _i(pc, "until") >= day + 3:
                    continue
                ceiling = _ev_property(st, reg, avail, media)
                bid = int(min(st["bid"], ceiling))
                fee = _i((reg.get("property_recruiting") or {}), "recruiting_fee_fen", 8500)
                if bid > 0 and avail > bid + fee + 250000 and media > bid + fee + 100000:
                    plans[k]["property_bid_fen"] = bid
                    plans[k]["property_recruitment"] = True
                    st["bid_last"] = bid
                    avail -= bid + fee
                else:
                    plans[k]["property_recruitment"] = False
        MEM["last_days"] = days
        MEM["last_day"] = day
        act = _validate(plans, obs, monthly, tender_open)
        if not act:
            return {}
        import json as _json
        if len(_json.dumps(act)) > 240000:
            return _fallback(obs, monthly)
        return act
    except Exception:
        try:
            return _fallback(observation if isinstance(observation, dict) else {},
                             bool((observation or {}).get("monthly", False)))
        except Exception:
            return {}


# --------------------------------------------------------------------------
# refined planning layer (overrides the bootstrap versions above)
# --------------------------------------------------------------------------

_update_base = _update


def _shared_units(reg, day, days, service):
    """Usable shared half-hours per day.  Runs >= 3 count: a double-machine
    booking that does not fit is re-confirmed as a single service."""
    roster = reg.get("shared_roster") or {}
    if not isinstance(roster, dict):
        return 0.0
    tot = 0.0
    for k in range(day, day + days):
        arr = roster.get(str(k))
        if not isinstance(arr, list):
            continue
        for t in arr:
            if not isinstance(t, dict):
                continue
            runs = [r for r in _runs(t.get("free_slots", "")) if r >= 3]
            if not runs:
                continue
            hood = bool(t.get("can_hood", True))
            u = sum(runs) - 0.5 * len(runs)
            if not hood:
                u *= 0.85
            tot += max(0.0, u)
    return tot / float(max(1, days))


def _aud_stats(st):
    return st.setdefault("aud_stats", {"broad": [0.0, 0], "intent": [0.0, 0]})


def _update(st, reg, days_last, dispatch):
    _update_base(st, reg, days_last, dispatch)
    rec = reg.get("recent") or {}
    if not isinstance(rec, dict) or not rec:
        return
    stats = _aud_stats(st)
    used = st.get("aud_used", "broad")
    stats[used][0] += float(_i(rec, "spend_fen_platform"))
    stats[used][1] += _i(rec, "booked_platform")
    b, i = stats["broad"], stats["intent"]
    cb = b[0] / b[1] if b[1] >= 4 else None
    ci = i[0] / i[1] if i[1] >= 4 else None
    if cb is not None and ci is not None:
        best = "broad" if cb <= ci else "intent"
        other = "intent" if best == "broad" else "broad"
        st["audience"] = other if (st.get("aud_flip", 0) % 7 == 6) else best
        st["aud_flip"] = st.get("aud_flip", 0) + 1
    elif b[0] < 30000.0:
        st["audience"] = "broad"
    elif i[0] < 30000.0:
        st["audience"] = "intent"
    else:
        st["audience"] = "broad" if (cb or 1e9) <= (ci or 1e9) else "intent"
    # voucher ticket-size fallback when group-buy converts far worse
    pb = _i(rec, "booked_platform")
    vb = _i(rec, "booked_voucher")
    if pb >= 3 and vb >= 1 and st["cpb"]["voucher"] > 1.9 * st["cpb"]["platform"]:
        st["v_product"] = "ac"
    elif st["cpb"]["voucher"] < 1.2 * st["cpb"]["platform"]:
        st["v_product"] = None
    # community registrations blocked by a default minimum threshold
    if (_i(rec, "contacts_community") >= 3 and _i(rec, "booked_community") == 0
            and _i(rec, "no_slot_community") == 0):
        st["comm_event"] = True
    elif _i(rec, "booked_community") > 0:
        st["comm_event"] = False
    # allow returning to the double-machine lead product once slots are free
    if st["service"] == "ac" and st["nsr"] < 0.05 and st["fill"] > 0.9:
        st["service"] = "home"


def _region_plan(st, reg, obs, days, rnd, monthly, avail):
    day = _i(obs, "day", 1)
    service = st["service"]
    cap_units = _capacity(st, reg, day, days)
    eff = max(3.0, st["units_avg"]) + 0.6
    target_day = cap_units / eff
    st["target"] = target_day * days
    offers = reg.get("ad_offers") or {}
    stats = _aud_stats(st)
    aud = st.get("audience", "broad")
    st["aud_used"] = aud
    cpb = dict(st["cpb"])
    s = stats.get(aud)
    if s and s[1] >= 3:
        cpb["platform"] = _clamp(s[0] / s[1], 200.0, 60000.0)
    target = max(0.0, target_day * st["tscale"] * 1.10)
    if rnd <= 2:
        target = max(target, 2.5)
    shares = {"crm": 0.35, "community": 0.35, "voucher": 0.25, "platform": 0.30}
    alloc = {}
    rem = target
    for c in ("crm", "community", "voucher", "platform"):
        off = offers.get(c) or {}
        rate = max(200.0, cpb[c])
        if c in ("community", "crm"):
            supply = _i(off, "daily_max_fen") / rate
        else:
            supply = _i(off, "daily_impressions") * max(1.0, _i(off, "floor_cpm_fen", 3000) * st["cpm_mult"]) / 1000.0 / rate
        want = min(rem, target * shares[c] * st["mult"][c], supply)
        if rnd <= 4 and c in ("platform", "voucher"):
            want = max(want, min(rem, target * 0.15, supply))
        want = max(0.0, want)
        alloc[c] = want
        rem = max(0.0, rem - want)
    if rem > 0.01:
        for c in ("platform", "voucher", "community", "crm"):
            off = offers.get(c) or {}
            rate = max(200.0, cpb[c])
            if c in ("community", "crm"):
                supply = _i(off, "daily_max_fen") / rate
            else:
                supply = _i(off, "daily_impressions") * max(1.0, _i(off, "floor_cpm_fen", 3000) * st["cpm_mult"]) / 1000.0 / rate
            add = max(0.0, min(rem, supply - alloc[c]) * st["mult"][c])
            alloc[c] += add
            rem = max(0.0, rem - add)
            if rem <= 0.01:
                break
    budgets = {}
    for c in CHANNELS:
        off = offers.get(c) or {}
        spend = alloc[c] * max(200.0, cpb[c])
        if c in ("community", "crm"):
            spend = min(spend, float(_i(off, "daily_max_fen")))
        else:
            cpm = max(1.0, _i(off, "floor_cpm_fen", 3000) * st["cpm_mult"])
            spend = min(spend, _i(off, "daily_impressions") * cpm / 1000.0)
        budgets[c] = int(max(0, round(spend)))
    backlog = _i(reg, "vouchers")
    cap = int(round(alloc["voucher"]))
    if backlog > max(4.0, target_day * 6.0):
        cap = 0
    cap = int(_clamp(cap, 0, 40))
    st["cap"] = cap
    fw = _i(reg, "free_weekend_units")
    early = 100 if fw >= 24 else (70 if fw >= 8 else 30)
    plan = {
        "budget": budgets,
        "service": service,
        "quote": int(st["quote"]),
        "voucher_quote": int(st["vquote"]),
        "valid_days": 21,
        "cap": cap,
        "early": early,
        "pay": int(st["pay"]),
        "staff": None,
        "voucher_days": st["vdays"],
        "audience": aud,
        "max_cpm_fen": {},
        "property_recruitment": True,
    }
    if st.get("v_product"):
        plan["products"] = {"voucher": st["v_product"]}
    for c in ("platform", "voucher"):
        off = offers.get(c) or {}
        floor = _i(off, "floor_cpm_fen", 3000)
        plan["max_cpm_fen"][c] = int(max(0, round(floor * st["cpm_mult"])))
    if monthly:
        plan["staff"] = _staff_request(st, reg, rnd, avail)
    if st.get("comm_event"):
        plan["community_event"] = {
            "site": int(_clamp(_i(reg, "tender_site"), 0, 74)),
            "lead_days": 2,
            "minimum": 0,
            "slots": int(_clamp(round(target_day * days) + 2, 1, 40)),
        }
    return plan


# --------------------------------------------------------------------------
# final planning layer
# --------------------------------------------------------------------------

_update_v2 = _update


def _update(st, reg, days_last, dispatch):
    _update_v2(st, reg, days_last, dispatch)
    rec = reg.get("recent") or {}
    if not isinstance(rec, dict) or not rec:
        return
    days_last = max(1, days_last)
    # discover flex capacity: observed usage is a floor, grow while constrained
    obs_flex = _i(rec, "jobs_flex") * st["units_avg"] / days_last
    if st["nsr"] > 0.15:
        st["flex"] = _clamp(max(obs_flex * 0.9, st["flex"] * 0.8), 0.0, 24.0)
    elif st["fill"] > 0.85 and st["nsr"] < 0.08:
        st["flex"] = _clamp(max(obs_flex, st["flex"] * 1.25 + 1.5), 0.0, 24.0)
    else:
        st["flex"] = _clamp(max(obs_flex, st["flex"] * 0.95), 0.0, 24.0)
    # cpm headroom: budgets are the real spend control, caps only gate supply
    for c in ("platform", "voucher"):
        imp = _i(rec, "impressions_" + c)
        spend = _i(rec, "spend_fen_" + c)
        if spend > 2000 and imp == 0:
            st["cpm_mult"] = _clamp(st["cpm_mult"] * 1.35, 1.0, 4.0)
        elif imp > 0:
            real = spend * 1000.0 / imp
            floor = _i((reg.get("ad_offers") or {}).get(c) or {}, "floor_cpm_fen", 3000)
            if floor > 0 and real > 0.92 * floor * st["cpm_mult"]:
                st["cpm_mult"] = _clamp(st["cpm_mult"] * 1.15, 1.0, 4.0)
    if st["cpm_mult"] < 1.6:
        st["cpm_mult"] = 1.6
    # a rival holding the tender site blocks our default community activity
    pc = reg.get("property_contract") or {}
    st["own_contract"] = bool(isinstance(pc, dict) and pc.get("owner") == 0)
    st["rival_contract"] = bool(isinstance(pc, dict) and pc.get("owner") == 1)


def _supply_jobs(off, c, rate, cpm_mult):
    if c in ("community", "crm"):
        return _i(off, "daily_max_fen") / rate
    cpm = max(1.0, _i(off, "floor_cpm_fen", 3000) * cpm_mult)
    return _i(off, "daily_impressions") * cpm / 1000.0 / rate


def _region_plan(st, reg, obs, days, rnd, monthly, avail):
    day = _i(obs, "day", 1)
    service = st["service"]
    cap_units = _capacity(st, reg, day, days)
    eff = max(3.0, st["units_avg"]) + 0.6
    target_day = cap_units / eff
    st["target"] = target_day * days
    offers = reg.get("ad_offers") or {}
    stats = _aud_stats(st)
    aud = st.get("audience", "broad")
    st["aud_used"] = aud
    cpb = dict(st["cpb"])
    s = stats.get(aud)
    if s and s[1] >= 3:
        cpb["platform"] = _clamp(s[0] / s[1], 200.0, 60000.0)
    probe = rnd <= 4
    target = max(0.0, target_day * st["tscale"] * (1.30 if probe else 1.08))
    if probe:
        target = max(target, 5.0)
    heat = _i(reg, "heat", 100)
    hb = st.get("heat_base")
    if hb is None or hb <= 0:
        st["heat_base"] = max(1, heat)
        hb = st["heat_base"]
    else:
        st["heat_base"] = int(0.8 * hb + 0.2 * max(1, heat))
    hs = _clamp(heat / float(max(1, hb)), 0.85, 1.2)
    target *= hs
    shares = {"crm": 0.40, "community": 0.40, "voucher": 0.30, "platform": 0.35}
    order = ("crm", "community", "voucher", "platform")
    alloc = {}
    rem = target
    for c in order:
        off = offers.get(c) or {}
        rate = max(200.0, cpb[c])
        supply = _supply_jobs(off, c, rate, st["cpm_mult"])
        want = min(rem, target * shares[c] * st["mult"][c], supply)
        if probe:
            want = max(want, min(rem, target * 0.18, supply))
        want = max(0.0, want)
        alloc[c] = want
        rem = max(0.0, rem - want)
    if rem > 0.01:
        for c in ("crm", "community", "voucher", "platform"):
            off = offers.get(c) or {}
            rate = max(200.0, cpb[c])
            supply = _supply_jobs(off, c, rate, st["cpm_mult"])
            add = max(0.0, min(rem, supply - alloc[c]) * st["mult"][c])
            alloc[c] += add
            rem = max(0.0, rem - add)
            if rem <= 0.01:
                break
    budgets = {}
    for c in CHANNELS:
        off = offers.get(c) or {}
        spend = alloc[c] * max(200.0, cpb[c])
        if c in ("community", "crm"):
            spend = min(spend, float(_i(off, "daily_max_fen")))
        else:
            cpm = max(1.0, _i(off, "floor_cpm_fen", 3000) * st["cpm_mult"])
            spend = min(spend, _i(off, "daily_impressions") * cpm / 1000.0)
            if probe:
                spend = max(spend, min(6000.0 if c == "platform" else 4000.0,
                                       _i(off, "daily_impressions") * cpm / 1000.0))
        budgets[c] = int(max(0, round(spend)))
    backlog = _i(reg, "vouchers")
    cap = int(round(alloc["voucher"]))
    if probe:
        cap = max(cap, 2)
    if backlog > max(4.0, target_day * 6.0):
        cap = 0
    cap = int(_clamp(cap, 0, 40))
    st["cap"] = cap
    fw = _i(reg, "free_weekend_units")
    early = 100 if fw >= 24 else (70 if fw >= 8 else 30)
    plan = {
        "budget": budgets,
        "service": service,
        "quote": int(st["quote"]),
        "voucher_quote": int(st["vquote"]),
        "valid_days": 21,
        "cap": cap,
        "early": early,
        "pay": int(st["pay"]),
        "staff": None,
        "voucher_days": st["vdays"],
        "audience": aud,
        "max_cpm_fen": {},
        "property_recruitment": True,
    }
    if st.get("v_product"):
        plan["products"] = {"voucher": st["v_product"]}
    for c in ("platform", "voucher"):
        floor = _i((offers.get(c) or {}), "floor_cpm_fen", 3000)
        plan["max_cpm_fen"][c] = int(max(0, round(floor * st["cpm_mult"])))
    if monthly:
        plan["staff"] = _staff_request(st, reg, rnd, avail)
    if st.get("comm_event") and not st.get("own_contract"):
        site = _i(reg, "tender_site", 0)
        if st.get("rival_contract"):
            site = (site + 11) % 75
        plan["community_event"] = {
            "site": int(_clamp(site, 0, 74)),
            "lead_days": 2,
            "minimum": 0,
            "slots": int(_clamp(round(target_day * days) + 2, 1, 40)),
        }
    return plan


def _ev_property(st, reg, avail, media):
    pr = reg.get("property_recruiting") or {}
    ac = _i(pr, "ac_estimate")
    hd = _i(pr, "hood_estimate")
    hh = _i(pr, "households_estimate")
    leads = max(0, min(hh if hh > 0 else (ac + hd), ac + hd))
    jobs = _clamp(leads * 0.14, 0.0, 60.0)
    net = _theo_net(st, "community", st["service"], _i(reg, "shared_dispatch_fen_per_halfhour", 300))
    net = max(8000.0, net)
    ev = jobs * net
    return int(max(0, min(0.45 * ev, 0.12 * max(0, avail), 0.05 * max(0, media), 320000)))


# --------------------------------------------------------------------------
# v4: allocation / pricing safeguards
# --------------------------------------------------------------------------

_update_v3 = _update
_region_plan_v3 = _region_plan


def _update(st, reg, days_last, dispatch):
    _update_v3(st, reg, days_last, dispatch)
    rec = reg.get("recent") or {}
    if not isinstance(rec, dict) or not rec:
        return
    mix = st.setdefault("mix", {"ac": 0, "hood": 0, "home": 0})
    for s in ("ac", "hood", "home"):
        mix[s] += _i(rec, "service_" + s)
    tot = mix["ac"] + mix["hood"] + mix["home"]
    if tot >= 12:
        if mix["home"] / float(tot) < 0.22:
            st["service"] = "ac"
        elif mix["home"] / float(tot) > 0.40:
            st["service"] = "home"
    # keep the price inside a competitive band around the rival quote
    rq = _i(reg, "rival_quote", 10000) or 10000
    lo = max(8500, rq - 1600)
    hi = min(12500, rq + 1200)
    if hi < lo:
        hi = lo
    st["quote"] = int(_clamp(st["quote"], lo, hi))
    st["vquote"] = int(_clamp(st["quote"] - 500, max(8000, lo - 700), hi))
    # demand throttle must never strangle the business
    st["tscale"] = _clamp(st["tscale"], 0.60, 2.20)
    # piece-rate tier: pay more only when it buys capacity or reduces refunds
    rep = _f(reg, "reputation", 0.8)
    if st["pay"] >= 1 and st["nsr"] < 0.05 and st["refund"] < 0.08:
        st["pay"] -= 1
    if st["pay"] == 2 and not (st["refund"] > 0.28 and rep < 0.75):
        st["pay"] = 1


def _region_plan(st, reg, obs, days, rnd, monthly, avail):
    plan = _region_plan_v3(st, reg, obs, days, rnd, monthly, avail)
    day = _i(obs, "day", 1)
    offers = reg.get("ad_offers") or {}
    target_day = st["target"] / float(max(1, days))
    probe = rnd <= 4
    target = max(0.0, target_day * st["tscale"] * (1.25 if probe else 1.06))
    if probe:
        target = max(target, 5.0)
    stats = _aud_stats(st)
    aud = plan.get("audience", "broad")
    cpb = dict(st["cpb"])
    s = stats.get(aud)
    if s and s[1] >= 3:
        cpb["platform"] = _clamp(s[0] / s[1], 200.0, 60000.0)
    eff = {}
    supply = {}
    for c in CHANNELS:
        off = offers.get(c) or {}
        rate = max(200.0, cpb[c])
        net = max(500.0, st["net"][c] or _theo_net(st, c, st["service"],
                 _i(reg, "shared_dispatch_fen_per_halfhour", 300)))
        eff[c] = net / rate
        supply[c] = _supply_jobs(off, c, rate, st["cpm_mult"])
    # efficiency weighted shares, tempered by the learned channel multiplier
    w = {}
    for c in CHANNELS:
        base = {"crm": 1.0, "community": 1.0, "voucher": 0.75, "platform": 0.75}[c]
        w[c] = max(0.02, base * st["mult"][c] * _clamp(eff[c] / 6.0, 0.25, 2.5))
    tw = sum(w.values()) or 1.0
    alloc = {c: min(target * w[c] / tw, supply[c]) for c in CHANNELS}
    # keep paid channels alive for learning / supply hedging while they pay off
    for c in ("platform", "voucher"):
        if st["mult"][c] >= 0.30:
            floor = min(target * (0.16 if probe else 0.12), supply[c])
            alloc[c] = max(alloc[c], floor)
    used = sum(alloc.values())
    if used > target and used > 0:
        k = target / used
        alloc = {c: alloc[c] * k for c in CHANNELS}
    rem = max(0.0, target - sum(alloc.values()))
    for c in sorted(CHANNELS, key=lambda x: -eff[x] * st["mult"][x]):
        if rem <= 0.01:
            break
        add = min(rem, max(0.0, supply[c] - alloc[c]))
        alloc[c] += add
        rem -= add
    budgets = {}
    for c in CHANNELS:
        off = offers.get(c) or {}
        spend = alloc[c] * max(200.0, cpb[c])
        if c in ("community", "crm"):
            spend = min(spend, float(_i(off, "daily_max_fen")))
        else:
            cpm = max(1.0, _i(off, "floor_cpm_fen", 3000) * st["cpm_mult"])
            ceiling = _i(off, "daily_impressions") * cpm / 1000.0
            spend = min(spend, ceiling)
            if probe:
                spend = max(spend, min(6000.0 if c == "platform" else 4000.0, ceiling))
        budgets[c] = int(max(0, round(spend)))
    # horizon taper: stop buying long-dated demand at the very end
    if day + days > 176:
        f = 0.35 if day + days <= 182 else 0.0
        budgets["platform"] = int(budgets["platform"] * f)
        budgets["voucher"] = int(budgets["voucher"] * f)
    plan["budget"] = budgets
    cap = int(round(alloc["voucher"]))
    if probe:
        cap = max(cap, 2)
    if _i(reg, "vouchers") > max(4.0, target_day * 6.0):
        cap = 0
    if day + days > 176:
        cap = int(cap * 0.4)
    plan["cap"] = int(_clamp(cap, 0, 40))
    st["cap"] = plan["cap"]
    return plan


# --------------------------------------------------------------------------
# v5: capacity-first staffing and scarcity pricing
# --------------------------------------------------------------------------

_update_v4 = _update
_region_plan_v4 = _region_plan
_staff_request_v1 = _staff_request


def _update(st, reg, days_last, dispatch):
    _update_v4(st, reg, days_last, dispatch)
    rec = reg.get("recent") or {}
    if not isinstance(rec, dict) or not rec:
        return
    # scarce slots + healthy refunds => push the price toward the top of band
    rq = _i(reg, "rival_quote", 10000) or 10000
    if st["nsr"] > 0.10 and st["fill"] > 0.85 and st["refund"] < 0.12:
        st["quote"] = int(_clamp(st["quote"] + 350, max(8500, rq - 1600), min(14000, rq + 2500)))
        st["vquote"] = int(_clamp(st["quote"] - 500, 8000, 13500))
    # flex pool: three technicians a day is the hard ceiling (24 half-hours)
    if st["nsr"] > 0.10 and st["fill"] > 0.8:
        st["flex"] = _clamp(st["flex"] * 1.35 + 2.0, 0.0, 24.0)


def _staff_request(st, reg, rnd, avail):
    share = max(0.0, avail) / 4.0
    if rnd <= 1:
        core, part = 2, 0
        g = 0
    else:
        core = st["core"]
        if st.get("want_core"):
            core = max(core, st["want_core"])
            st["want_core"] = 0
        if st["nsr"] > 0.10 or st["fill"] > 0.90:
            core = min(3, core + 1)
        elif st["core_util"] < 0.50 and st["fill"] < 0.80:
            core = max(0, core - 1)
        part = st["partner"]
        fw = _i(reg, "free_weekend_units")
        if st["nsr"] > 0.12 and fw < 24 and core >= 2:
            part = min(2, part + 1)
        elif st["core_util"] < 0.55 or st["fill"] < 0.7:
            part = 0
        g = st["guar"]
        rps = _i(rec_signal(reg), "v", 0)
        if st.get("req_core", 0) > st["core"] and (rps >= 1 or st["nsr"] > 0.2):
            g = min(2, g + 1)
        elif st["core_util"] > 0.85 and st.get("req_core", 0) <= st["core"] and rps == 0:
            g = max(0, g - 1)
    cost = core * CORE_GUAR[g] * 28 + part * PART_GUAR[g] * 4
    while cost > 0.34 * share and (core > 0 or part > 0):
        if part > 0:
            part -= 1
        elif core > 0:
            core -= 1
        cost = core * CORE_GUAR[g] * 28 + part * PART_GUAR[g] * 4
    st["req_core"] = core
    st["req_partner"] = part
    st["guar"] = g
    return [int(core), int(part), int(g)]


def rec_signal(reg):
    r = reg.get("recent") or {}
    return {"v": _i(r, "rival_pay_signal", 0)}


def _region_plan(st, reg, obs, days, rnd, monthly, avail):
    plan = _region_plan_v4(st, reg, obs, days, rnd, monthly, avail)
    if monthly:
        plan["staff"] = _staff_request(st, reg, rnd, avail)
    fw = _i(reg, "free_weekend_units")
    plan["early"] = 100 if (fw >= 16 or st["partner"] > 0) else 55
    if st["nsr"] > 0.20:
        plan["early"] = max(plan["early"], 80)
    return plan


# --------------------------------------------------------------------------
# v6: idempotent staffing decision with a capacity-friendly cash guard
# --------------------------------------------------------------------------

_staff_request_v5 = _staff_request


def _staff_request(st, reg, rnd, avail):
    cached = st.get("staff_cache")
    if isinstance(cached, dict) and cached.get("rnd") == rnd:
        return list(cached["val"])
    share = max(0.0, avail) / 4.0
    if rnd <= 1:
        core, part, g = 2, 0, 0
    else:
        core = st["core"]
        if st.get("want_core"):
            core = max(core, st["want_core"])
            st["want_core"] = 0
        if st["nsr"] > 0.10 or st["fill"] > 0.90 or st["core_util"] > 0.80:
            core = min(3, core + 1)
        elif st["core_util"] < 0.50 and st["fill"] < 0.80:
            core = max(0, core - 1)
        part = st["partner"]
        fw = _i(reg, "free_weekend_units")
        if st["nsr"] > 0.12 and fw < 24 and core >= 2:
            part = min(2, part + 1)
        elif st["core_util"] < 0.55 or st["fill"] < 0.70:
            part = 0
        g = st["guar"]
        rps = _i(reg.get("recent") or {}, "rival_pay_signal", 0)
        if st.get("req_core", 0) > st["core"] and (rps >= 1 or st["nsr"] > 0.20):
            g = min(2, g + 1)
        elif st["core_util"] > 0.85 and st.get("req_core", 0) <= st["core"] and rps == 0:
            g = max(0, g - 1)
    limit = 0.55 * share
    cost = core * CORE_GUAR[g] * 28 + part * PART_GUAR[g] * 4
    while cost > limit and (core > 0 or part > 0):
        if part > 0:
            part -= 1
        elif core > 0:
            core -= 1
        cost = core * CORE_GUAR[g] * 28 + part * PART_GUAR[g] * 4
    st["req_core"] = core
    st["req_partner"] = part
    st["guar"] = g
    val = [int(core), int(part), int(g)]
    st["staff_cache"] = {"rnd": rnd, "val": list(val)}
    return val


# --------------------------------------------------------------------------
# v7: anti-collapse exploration safeguards
# --------------------------------------------------------------------------

_update_v6 = _update


def _update(st, reg, days_last, dispatch):
    prev_cpb = dict(st["cpb"])
    prev_mult = dict(st["mult"])
    _update_v6(st, reg, days_last, dispatch)
    rec = reg.get("recent") or {}
    if not isinstance(rec, dict) or not rec:
        return
    total_spend = 0
    for c in CHANNELS:
        spend = _i(rec, "spend_fen_" + c)
        booked = _i(rec, "booked_" + c)
        total_spend += spend
        if booked == 0 and spend > 500:
            factor = 1.20 if spend < 4000 else 1.35
            st["cpb"][c] = _clamp(prev_cpb[c] * factor, 200.0, 60000.0)
    # barely invested last period: reopen the channels so learning continues
    if total_spend < 2500:
        for c in CHANNELS:
            st["mult"][c] = _clamp(prev_mult[c] * 0.80 + 0.20, 0.05, 2.5)


_decide_v6 = decide


def _headroom(plan, reg, c):
    off = (reg.get("ad_offers") or {}).get(c) or {}
    if c in ("community", "crm"):
        return max(0, _i(off, "daily_max_fen") - plan["budget"].get(c, 0))
    cpm = max(1, _i((plan.get("max_cpm_fen") or {}), c, 3600))
    ceiling = int(_i(off, "daily_impressions") * cpm / 1000)
    return max(0, ceiling - plan["budget"].get(c, 0))


def decide(observation):
    act = _decide_v6(observation)
    try:
        if not isinstance(act, dict) or not act or not isinstance(observation, dict):
            return act
        obs = observation
        rnd = _i(obs, "round", 1)
        day = _i(obs, "day", 1)
        fin = obs.get("finance") or {}
        avail = max(0, _i(fin, "available_fen"))
        media = max(0, _i(obs, "media_remaining_fen"))
        regs = obs.get("regions") or {}
        # limit lifetime diagnostic spend
        used = MEM.get("audit_count", 0)
        for k in REGIONS:
            p = act.get(k) or {}
            if p.get("audit"):
                if used >= 6:
                    p.pop("audit", None)
                else:
                    used += 1
        MEM["audit_count"] = used
        # keep a trickle of demand discovery alive in every region
        if day <= 172 and avail > 800000 and media > 150000:
            floor = 1200
            for k in REGIONS:
                p = act.get(k)
                reg = regs.get(k) or {}
                if not isinstance(p, dict) or not isinstance(reg, dict):
                    continue
                cur = sum(p["budget"].values())
                if cur >= floor:
                    continue
                need = floor - cur
                heads = {c: _headroom(p, reg, c) for c in CHANNELS}
                for c in ("crm", "community", "platform", "voucher"):
                    if need <= 0:
                        break
                    add = min(need, heads[c])
                    if add > 0:
                        p["budget"][c] = int(p["budget"].get(c, 0) + add)
                        need -= add
        return act
    except Exception:
        return act


# --------------------------------------------------------------------------
# v8: fill idle capacity and follow the industry cycle
# --------------------------------------------------------------------------

_update_v7 = _update
_region_plan_v7 = _region_plan


def _update(st, reg, days_last, dispatch):
    _update_v7(st, reg, days_last, dispatch)
    rec = reg.get("recent") or {}
    if not isinstance(rec, dict) or not rec:
        return
    # idle technicians and free slots: buy more demand instead of only cutting price
    if st["fill"] < 0.62 and st["nsr"] < 0.06:
        st["tscale"] = _clamp(st["tscale"] * 1.16, 0.60, 2.20)
    elif st["fill"] < 0.40 and st["nsr"] < 0.10:
        st["tscale"] = _clamp(st["tscale"] * 1.10, 0.60, 2.20)


def _region_plan(st, reg, obs, days, rnd, monthly, avail):
    plan = _region_plan_v7(st, reg, obs, days, rnd, monthly, avail)
    cyc = obs.get("category_cycle")
    if isinstance(cyc, dict):
        idx = _i(cyc, "index", 100)
        if idx > 0:
            k = _clamp(1.0 + (idx - 100) / 400.0, 0.88, 1.15)
            if abs(k - 1.0) > 0.02:
                plan["budget"] = {c: int(plan["budget"][c] * k) for c in CHANNELS}
    return plan


# --------------------------------------------------------------------------
# v9: guarantee-tier discipline and adaptive group-buy discount
# --------------------------------------------------------------------------

_update_v8 = _update


def _update(st, reg, days_last, dispatch):
    _update_v8(st, reg, days_last, dispatch)
    rec = reg.get("recent") or {}
    if not isinstance(rec, dict) or not rec:
        return
    # a richer guarantee only helps while we actually struggle to sign staff
    if st["guar"] > 0 and st["core_util"] > 0.78 and st["nsr"] < 0.08:
        st["guar"] -= 1
    # group-buy ticket: discount deeper only when its return lags the platform
    roi_v = st["net"]["voucher"] / max(200.0, st["cpb"]["voucher"])
    roi_p = st["net"]["platform"] / max(200.0, st["cpb"]["platform"])
    disc = 500
    if roi_v < 0.85 * roi_p:
        disc = 900
    elif roi_v > 1.25 * roi_p:
        disc = 350
    st["vquote"] = int(_clamp(st["quote"] - disc, 8000, 13500))


# --------------------------------------------------------------------------
# v10: never buy group-buy exposure that cannot be sold (and vice versa)
# --------------------------------------------------------------------------

_decide_v9 = decide


def decide(observation):
    act = _decide_v9(observation)
    try:
        if not isinstance(act, dict) or not act:
            return act
        for k in REGIONS:
            p = act.get(k)
            if not isinstance(p, dict):
                continue
            b = p.get("budget")
            if not isinstance(b, dict):
                continue
            if int(p.get("cap", 0)) <= 0:
                b["voucher"] = 0
            elif int(b.get("voucher", 0)) <= 0:
                p["cap"] = 0
        return act
    except Exception:
        return act


# --------------------------------------------------------------------------
# v11: recycle group-buy authorisation into the other entrances
# --------------------------------------------------------------------------

_decide_v10 = decide


def decide(observation):
    act = _decide_v10(observation)
    try:
        if not isinstance(act, dict) or not act or not isinstance(observation, dict):
            return act
        regs = observation.get("regions") or {}
        for k in REGIONS:
            p = act.get(k)
            reg = regs.get(k) or {}
            if not isinstance(p, dict) or not isinstance(reg, dict):
                continue
            b = p.get("budget")
            if not isinstance(b, dict):
                continue
            if int(p.get("cap", 0)) > 0 or int(b.get("voucher", 0)) <= 0:
                continue
            freed = int(b.get("voucher", 0))
            b["voucher"] = 0
            if freed <= 0:
                continue
            for c in ("crm", "community", "platform"):
                if freed <= 0:
                    break
                room = _headroom(p, reg, c)
                add = min(freed, room)
                if add > 0:
                    b[c] = int(b.get(c, 0) + add)
                    freed -= add
        return act
    except Exception:
        return act
