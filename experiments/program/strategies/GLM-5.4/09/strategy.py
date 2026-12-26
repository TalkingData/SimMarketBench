# -*- coding: utf-8 -*-
"""He Xu regional chain-restaurant marketing strategy (stdlib only)."""

BASE = {"fast": 22000, "dining": 34000, "franchise": 48500}
DELIV = {"fast": 8500, "dining": 12800, "franchise": 17300}
CH_BASE = {"trade": 7800, "clinic": 11500, "partner": 9800}
EVID = {"store": "demo", "hq": "case", "finance": "worksheet"}
ROLES = ("finance", "hq", "store")
SEGS = ("franchise", "dining", "fast")
SEG_BIAS = {"franchise": 8.0, "dining": 4.0, "fast": 0.0}
LATEST_SEL = 22
SPEND_SOFT = 175000
SPEND_HARD = 220000

_mem = {"week": 0, "terminal": set(), "done": set(), "yield": {}, "crn": [],
        "diagw": {}, "ncamp": 0, "spent": 0, "nbrief": 0, "npilot": 0}


def _reset():
    _mem["week"] = 0
    _mem["terminal"] = set()
    _mem["done"] = set()
    _mem["yield"] = {}
    _mem["crn"] = []
    _mem["diagw"] = {}
    _mem["ncamp"] = 0
    _mem["spent"] = 0
    _mem["nbrief"] = 0
    _mem["npilot"] = 0
    _mem["cweek"] = 0


def _val(seg, stores):
    try:
        st = int(stores or 0)
    except Exception:
        st = 0
    return BASE.get(seg, 22000) + 900 * st - DELIV.get(seg, 8500) - 5300


def decide(observation):
    try:
        return _decide(observation or {})
    except Exception:
        return {}


def _decide(obs):
    week = int(obs.get("week") or 1)
    if week < _mem["week"] or (week == 1 and _mem["week"] != 1):
        _reset()
    _mem["week"] = week
    for r in obs.get("reports") or []:
        try:
            key = (str(r.get("segment")), str(r.get("role")))
            n = int(r.get("new_crm_accounts") or 0)
            _mem["yield"][key] = _mem["yield"].get(key, 0) + n
            _mem["crn"].append(n)
        except Exception:
            pass
    for d in obs.get("deliveries") or []:
        try:
            if d.get("status") in ("signed", "accepted", "terminated", "lost"):
                _mem["terminal"].add(str(d.get("id")))
        except Exception:
            pass
    if week > 18:
        return {}

    leads = {}
    for k, v in (obs.get("leads") or {}).items():
        if isinstance(v, dict):
            leads[str(k)] = v
    remaining = int(obs.get("remaining_yuan") or 0)
    hours = int(obs.get("available_sales_hours") or 0)
    next_hours = int(obs.get("next_week_sales_hours") or 0)
    impl = {}
    for k, v in (obs.get("implementation_open") or {}).items():
        try:
            impl[int(k)] = int(v)
        except Exception:
            pass

    for lid, l in leads.items():
        if l.get("diagnostic") is not None and lid not in _mem["diagw"]:
            _mem["diagw"][lid] = week

    def est_sel_of(lid, lead):
        sel = lead.get("selection_week")
        if sel is not None:
            try:
                return int(sel)
            except Exception:
                return None
        diag = lead.get("diagnostic")
        if isinstance(diag, dict):
            diw = diag.get("decision_in_weeks")
            if diw is not None:
                try:
                    return int(_mem["diagw"].get(lid, week)) + int(diw)
                except Exception:
                    return None
        return None

    def did(lid, action, role=None):
        return (lid, action, role) in _mem["done"]

    # ---------- campaign (only when the workable pool runs thin) ----------
    untouched = 0
    pot = 0
    for lid, l in leads.items():
        if lid in _mem["terminal"]:
            continue
        t = l.get("touches") or {}
        seg = str(l.get("segment") or "fast")
        val = _val(seg, l.get("stores"))
        if not t and l.get("diagnostic") is None:
            untouched += 1
            if val >= 10000:
                pot += 1
                continue
        diag = l.get("diagnostic")
        if diag is not None and not l.get("workshop_verified") and val >= 10000:
            es = est_sel_of(lid, l)
            if es is None or es <= 26:
                pot += 1
                continue
        if l.get("workshop_verified") and l.get("pilot_result") != "blocked" and l.get("reserved_start_week") is None:
            es = est_sel_of(lid, l)
            if es is None or es <= LATEST_SEL + 2:
                pot += 1
    campaign = None
    campaign_commit = 0
    want = False
    if _mem["ncamp"] < 5 and week <= 12 and remaining >= 140000 and _mem["spent"] < 130000:
        if pot < 16 or untouched < 10:
            want = True
    if want:
        market = obs.get("market") or {}
        pulse = obs.get("pipeline_pulse") or {}
        comp = obs.get("competitor") or {}
        best = None
        for seg in SEGS:
            m = market.get(seg) or {}
            p = pulse.get(seg)
            c = comp.get(seg) or {}
            for role in ROLES:
                try:
                    heat = float(m.get(role, 100) or 100)
                except Exception:
                    heat = 100.0
                if p is not None:
                    try:
                        heat += 0.3 * (float(p) - 100.0)
                    except Exception:
                        pass
                try:
                    heat -= 0.2 * (float(c.get("copy_index", 100) or 100) - 100.0)
                except Exception:
                    pass
                heat += SEG_BIAS.get(seg, 0.0)
                heat += 40.0 * _mem["yield"].get((seg, role), 0)
                if best is None or heat > best[0]:
                    best = (heat, seg, role)
        media = obs.get("media") or {}
        bch = None
        for ch in ("trade", "partner", "clinic"):
            info = media.get(ch) or {}
            try:
                att = float(info.get("attention_index", 100) or 100)
            except Exception:
                att = 100.0
            score = att / float(CH_BASE[ch])
            if bch is None or score > bch[0]:
                bch = (score, ch, info)
        ch = bch[1]
        try:
            ref = int((bch[2] or {}).get("reference_yuan") or 0)
        except Exception:
            ref = 0
        bid = max(0, min(2000, ref)) if untouched < 15 else 0
        commit = CH_BASE[ch] + bid
        if commit <= remaining:
            campaign = {"segment": best[1], "role": best[2], "evidence": EVID[best[2]], "channel": ch, "bid_yuan": int(bid)}
            campaign_commit = commit

    # ---------- follow-up candidates ----------
    cands = []
    for lid, l in leads.items():
        if lid in _mem["terminal"]:
            continue
        t = l.get("touches") or {}
        seg = str(l.get("segment") or "fast")
        val = _val(seg, l.get("stores"))
        if l.get("renewal_signal") == "reported_offer":
            val -= 3000
        diag = l.get("diagnostic")
        pres0 = l.get("pilot_result")
        ws = bool(l.get("workshop_verified"))
        try:
            pend = int(l.get("pilot_pending_until") or 0) >= week and pres0 is None
        except Exception:
            pend = False
        pres = l.get("pilot_result")
        rsv = l.get("reserved_start_week")
        est_sel = est_sel_of(lid, l)
        comm = l.get("committee") or {}
        mr = l.get("migration_request")
        try:
            eng = float(l.get("engagement") or 0)
        except Exception:
            eng = 0.0
        nh = len(l.get("internal_handoffs") or [])
        if pres == "blocked":
            continue
        if est_sel is not None and est_sel < week - 1:
            continue
        late = est_sel is not None and est_sel > LATEST_SEL

        def add(pri, units, cost, act):
            cands.append([pri, units, cost, act, lid, int(act.get("start_week") or 0) if act["action"] == "reserve" else 0])

        # reserve aligned with expected selection week (top priority: enables signing)
        if ws and rsv is None and not did(lid, "reserve") and not late and est_sel is not None:
            lo = max(week + 1, est_sel)
            hi = min(week + 4, est_sel + 2)
            try:
                need = int(l.get("implementation_units") or 2)
            except Exception:
                need = 2
            bw = None
            for w in range(lo, hi + 1):
                if impl.get(w, 0) >= need:
                    bw = w
                    break
            if bw is not None:
                pri = 100000.0 + val - (0.0 if pres == "passed" else 2000.0)
                add(pri, 1, 3800, {"id": lid, "action": "reserve", "start_week": int(bw)})

        # speculative late reserve for high-value workshop-done accounts, unknown selection week
        if ws and rsv is None and not did(lid, "reserve") and est_sel is None and week >= 15 and val >= 30000:
            lp = str(l.get("launch_preference"))
            if lp == "tight" or week >= 16:
                bw = week + 2
                if impl.get(bw, 0) >= 2:
                    add(90000.0 + val, 1, 3800, {"id": lid, "action": "reserve", "start_week": int(bw)})

        # pilot only when customer asked for a store trial (or very high value + hard integration)
        if ws and not pend and pres is None and not did(lid, "pilot") and int(t.get("pilot", 0) or 0) == 0 and not late and week <= 14 and seg != "fast" and _mem["npilot"] < 3:
            integ = ""
            if isinstance(diag, dict):
                integ = str(diag.get("integration") or "").lower()
            hard = any(x in integ for x in ("high", "complex", "\u96be", "\u590d\u6742"))
            if (mr == "store_trial" or (hard and val >= 40000)) and val >= 25000 and (est_sel is None or est_sel >= week + 2):
                add(60000.0 + val, 3, 13500, {"id": lid, "action": "pilot"})

        # workshop: urgent boost when selection week is close
        if diag is not None and not ws and not pend and not did(lid, "workshop") and int(t.get("workshop", 0) or 0) == 0 and week <= 16:
            if val >= 12000 and (seg != "fast" or val >= 15000) and (est_sel is None or est_sel >= week + 1):
                pri = 40000.0 + val + eng * 10.0 + 300.0 * nh
                if est_sel is not None and est_sel <= week + 4:
                    pri += 30000.0
                add(pri, 2, 5200, {"id": lid, "action": "workshop"})

        # triage: cheap diagnosis for promising accounts
        if diag is None and not pend and not did(lid, "triage") and int(t.get("triage", 0) or 0) == 0 and week <= 15:
            if val >= 8000 and (est_sel is None or est_sel >= week):
                pri = val * 0.5 + eng * 15.0 + 1000.0 * nh
                add(pri, 1, 1100, {"id": lid, "action": "triage"})

        # briefs: only for accounts in the funnel with real committee gaps
        if not pend and week <= 16 and (est_sel is None or est_sel >= week) and _mem["nbrief"] < 12:
            bb = None
            for role in ROLES:
                if int(t.get("brief_" + role, 0) or 0) != 0 or did(lid, "brief", role):
                    continue
                st = comm.get(role)
                pri = None
                if diag is not None and mr == "documents" and role == "finance" and st != "support":
                    pri = 55000.0 + val
                elif diag is not None and ws and st == "concern" and val >= 18000 and est_sel is not None and est_sel <= week + 5:
                    pri = 25000.0 + val * 0.4
                elif diag is not None and ws and st == "unconfirmed" and val >= 25000 and est_sel is not None and est_sel <= week + 5:
                    pri = 18000.0 + val * 0.4
                if pri is not None and (bb is None or pri > bb[0]):
                    bb = (pri, role)
            if bb is not None:
                add(bb[0], 1, 2800, {"id": lid, "action": "brief", "role": bb[1], "evidence": EVID[bb[1]]})

    # ---------- guard budget for expected future commitments ----------
    future_rsv = 0
    for lid, l in leads.items():
        if lid in _mem["terminal"]:
            continue
        if l.get("pilot_result") == "blocked" or l.get("reserved_start_week") is not None:
            continue
        if l.get("workshop_verified"):
            es = est_sel_of(lid, l)
            if es is None or es <= LATEST_SEL + 2:
                future_rsv += 1
        elif l.get("diagnostic") is not None:
            es = est_sel_of(lid, l)
            if es is None or (week - 1 <= es <= LATEST_SEL + 2):
                future_rsv += 1
    guard = min(60000, 3800 * future_rsv)

    # ---------- greedy selection under hours / budget / capacity / spend caps ----------
    cands.sort(key=lambda c: -c[0])
    impl_left = dict(impl)
    used = set()
    hours_left = hours
    pilot_next = 0
    budget_left = remaining - campaign_commit
    nurture = []
    for item in cands:
        pri, units, cost, act, lid, rw = item
        if lid in used:
            continue
        if act["action"] == "pilot" and pilot_next + 2 > next_hours:
            continue
        if units > hours_left:
            continue
        if act["action"] == "reserve":
            cap = SPEND_HARD
        else:
            cap = SPEND_SOFT
        if _mem["spent"] + campaign_commit + cost > cap and act["action"] != "reserve":
            continue
        if _mem["spent"] + campaign_commit + cost > SPEND_HARD:
            continue
        limit = budget_left if act["action"] == "reserve" else budget_left - guard
        if cost > limit:
            continue
        if act["action"] == "reserve":
            try:
                need = int(leads[lid].get("implementation_units") or 2)
            except Exception:
                need = 2
            if impl_left.get(rw, 0) < need:
                continue
            impl_left[rw] = impl_left.get(rw, 0) - need
        nurture.append(act)
        used.add(lid)
        _mem["done"].add((lid, act["action"], act.get("role")))
        _mem["spent"] += cost
        if act["action"] == "brief":
            _mem["nbrief"] += 1
        if act["action"] == "pilot":
            _mem["npilot"] += 1
        hours_left -= units
        budget_left -= cost
        if act["action"] == "pilot":
            pilot_next += 2

    out = {}
    if campaign is not None:
        out["campaign"] = campaign
        if _mem.get("cweek") != week:
            _mem["spent"] += campaign_commit
            _mem["ncamp"] += 1
            _mem["cweek"] = week
    if nurture:
        out["nurture"] = nurture
    return out
