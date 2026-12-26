import math

_MEM = {
    "offers": {},    # mid -> bucket key for join-rate stats
    "stats": {},     # bucket -> [offered, joined]
    "attempts": {},  # mid -> number of offers made
}


def _safe_int(v, dflt=0):
    try:
        return int(v)
    except Exception:
        return dflt


def _zone(d):
    try:
        return max(0, min(2, (int(str(d)[1:]) - 1) // 6))
    except Exception:
        return 0


def decide(obs):
    try:
        return _decide(obs or {})
    except Exception:
        return {}


def _decide(obs):
    round_no = _safe_int(obs.get("round"), 1)
    rounds_no = _safe_int(obs.get("rounds"), 12)
    last = rounds_no
    cash = _safe_int(obs.get("available_cash_fen"), 0)
    field_hours = _safe_int(obs.get("field_hours"), 0)
    shifts_avail = _safe_int(obs.get("dispatch_shifts"), 0)
    staffing = list(obs.get("staffing") or [])
    if len(staffing) != 3:
        staffing = [320, 320, 320]
    staffing = [_safe_int(x) for x in staffing]
    merchants = obs.get("merchants") or []
    cells = obs.get("cells") or []

    by_id = {}
    for m in merchants:
        by_id[_safe_int(m.get("id"))] = m

    # ---- update join stats from last week's offers ----
    for mid, bk in list(_MEM["offers"].items()):
        m = by_id.get(mid)
        if m is None:
            continue
        joined_now = bool(m.get("joined")) or m.get("status") in ("onboarding", "active", "dormant")
        stt = _MEM["stats"].setdefault(bk, [0, 0])
        stt[0] += 1
        if joined_now:
            stt[1] += 1
    _MEM["offers"] = {}

    # ---- cell / category aggregates ----
    cellagg = {}
    catagg = {}
    for c in cells:
        d = c.get("district")
        s = c.get("slot")
        a = cellagg.setdefault((d, s), {"requests": 0, "stockouts": 0, "misses": 0,
                                        "delivered": 0, "stock": 0,
                                        "riders": _safe_int(c.get("scheduled_riders"))})
        for cat in c.get("categories") or []:
            name = cat.get("category")
            r = _safe_int(cat.get("requests"))
            dv = _safe_int(cat.get("delivered"))
            so = _safe_int(cat.get("stockouts"))
            st = _safe_int(cat.get("scheduled_stock"))
            rm = _safe_int(cat.get("rider_misses"))
            a["requests"] += r
            a["delivered"] += dv
            a["stockouts"] += so
            a["stock"] += st
            a["misses"] += rm
            catagg[(d, s, name)] = {"requests": r, "delivered": dv,
                                    "headroom": max(0, r - dv)}

    # estimate stock listed by already-recruited merchants (not in scheduled_stock)
    recruit_stock = {}
    for m in merchants:
        if not m.get("joined"):
            continue
        if m.get("status") in ("active", "onboarding") and _safe_int(m.get("activation_week")) <= round_no:
            k = (m.get("district"), m.get("slot"))
            lu = _safe_int(m.get("last_listed_units"))
            cap = _safe_int(m.get("weekly_capacity"))
            est = lu if lu > 0 else int(0.5 * cap)
            recruit_stock[k] = recruit_stock.get(k, 0) + est

    # ---- dispatch shifts ----
    dispatch = []
    used_shifts = 0
    cand = []
    for (d, s), a in cellagg.items():
        stock_est = a["stock"] + recruit_stock.get((d, s), 0)
        deliverable = min(a["requests"], stock_est)
        need = deliverable - a["riders"]
        if need <= 0:
            continue
        n = need // 20
        if need - n * 20 >= 12:
            n += 1
        if n > 0:
            cand.append((min(need, n * 20), d, s, n))
    cand.sort(key=lambda x: -x[0])
    for _, d, s, n in cand:
        take = min(n, shifts_avail - used_shifts)
        if take <= 0:
            break
        dispatch.append({"district": str(d), "slot": str(s), "shifts": int(take)})
        used_shifts += int(take)

    # ---- recruitment ----
    reserve_weeks = 2 if round_no <= 10 else (1 if round_no == 11 else 0)
    active_weeks = max(0.0, (last - round_no - 1) + 0.5)

    free_stats = _MEM["stats"].get(("free", 1, 0))
    free_bonus = 0
    if free_stats and free_stats[0] >= 8 and free_stats[1] * 5 < free_stats[0] * 2:
        free_bonus = 30

    headroom_left = dict((k, v["headroom"]) for k, v in catagg.items())

    cands = []
    for m in merchants:
        mid = _safe_int(m.get("id"))
        if mid <= 0 or m.get("joined"):
            continue
        if m.get("status") not in ("prospect", "expired"):
            continue
        att = _MEM["attempts"].get(mid, 0)
        if att >= 3:
            continue
        cap = _safe_int(m.get("weekly_capacity"))
        if cap <= 0 or reserve_weeks == 0 or active_weeks <= 0:
            continue
        rb = m.get("requested_bonus_yuan")
        if rb is not None:
            bonus = _safe_int(rb) + 30 * max(0, att - 1)
            per = 1
            bucket = ("req", 0, 0)
        else:
            bonus = free_bonus + 30 * att
            per = 1
            bucket = ("free", per, bonus)
        um = _safe_int(m.get("unit_margin_fen"))
        weeks = active_weeks
        if um < 55:
            weeks = min(weeks, 2.5)
        key = (m.get("district"), m.get("slot"), m.get("category"))
        hr = headroom_left.get(key, 0)
        cap_used = min(cap, hr)
        eff = cap_used * 0.7
        if eff < 1:
            continue
        vh = _safe_int(m.get("visit_hours"))
        if vh <= 0:
            vh = 1
        value = eff * weeks * (5 - per) - (80 + 200 + bonus)
        if value <= 0:
            continue
        cands.append((value / vh, value, mid, m, bonus, per, vh, key, cap_used, bucket))

    cands.sort(key=lambda x: -x[0])

    recruit = []
    recruit_ids = set()
    zone_used = [0, 0, 0]
    total_hours = 0
    cost_fen = 6000 * used_shifts
    buffer_fen = 5000000

    for _, value, mid, m, bonus, per, vh, key, cap_used, bucket in cands:
        if total_hours + vh > field_hours:
            continue
        z = _zone(m.get("district"))
        prev_over = max(0, zone_used[z] - staffing[z])
        new_over = max(0, zone_used[z] + vh - staffing[z])
        over_fen = (new_over - prev_over) * 2000
        wc = 8000 + 20000 + bonus * 100 + per * 100 * _safe_int(m.get("weekly_capacity")) * reserve_weeks
        if cost_fen + wc + over_fen + buffer_fen > cash:
            continue
        if value * 100 <= over_fen:
            continue
        recruit.append({"merchant": int(mid), "bonus_yuan": int(bonus), "per_order_yuan": int(per)})
        _MEM["offers"][mid] = bucket
        _MEM["attempts"][mid] = _MEM["attempts"].get(mid, 0) + 1
        recruit_ids.add(mid)
        zone_used[z] += vh
        total_hours += vh
        cost_fen += wc + over_fen
        headroom_left[key] = max(0, headroom_left.get(key, 0) - cap_used)

    # ---- support / service ----
    support = []
    service = []
    sup_cands = []
    for m in merchants:
        mid = _safe_int(m.get("id"))
        if mid in recruit_ids or not m.get("joined"):
            continue
        st = m.get("status")
        cap = _safe_int(m.get("weekly_capacity"))
        um = _safe_int(m.get("unit_margin_fen"))
        key = (m.get("district"), m.get("slot"), m.get("category"))
        hr = headroom_left.get(key, 0)
        sh = _safe_int(m.get("support_hours"))
        if sh <= 0:
            sh = 1
        sreq = m.get("service_request") or "none"
        if st == "dormant":
            if um < 80 or cap < 15:
                continue
            eff = min(cap, hr) * 0.6
            weeks = max(0.0, (last - round_no) + 0.5)
            val = eff * weeks * 5 - 100
            if val > 0:
                sup_cands.append((val / sh, val, mid, m, sreq, sh))
        elif st == "active":
            if sreq != "none" and um >= 60 and cap >= 10 and hr >= 10:
                eff = min(cap, hr) * 0.5
                val = eff * min(2.0, (last - round_no) + 0.5) * 5 * 0.5 - 100
                if val > 0:
                    sup_cands.append((val / sh, val, mid, m, sreq, sh))
    sup_cands.sort(key=lambda x: -x[0])
    for _, val, mid, m, sreq, sh in sup_cands:
        if total_hours + sh > field_hours:
            break
        z = _zone(m.get("district"))
        prev_over = max(0, zone_used[z] - staffing[z])
        new_over = max(0, zone_used[z] + sh - staffing[z])
        over_fen = (new_over - prev_over) * 2000
        wc = 10000 + over_fen
        if cost_fen + wc + buffer_fen > cash:
            break
        if val * 100 <= over_fen:
            continue
        if sreq != "none":
            service.append({"merchant": int(mid), "kind": str(sreq)})
        else:
            support.append(int(mid))
        zone_used[z] += sh
        total_hours += sh
        cost_fen += wc

    # ---- next week staffing ----
    staffing_next = None
    if round_no < last:
        plan = [0, 0, 0]
        if round_no + 1 < last:
            for m in merchants:
                mid = _safe_int(m.get("id"))
                if m.get("joined"):
                    continue
                if m.get("status") not in ("prospect", "expired"):
                    continue
                if _MEM["attempts"].get(mid, 0) >= 3:
                    continue
                if _safe_int(m.get("weekly_capacity")) <= 0:
                    continue
                plan[_zone(m.get("district"))] += max(1, _safe_int(m.get("visit_hours")))
        tp = sum(plan)
        if tp > 780:
            f = 780.0 / tp
            plan = [int(x * f) for x in plan]
        plan = [plan[z] + 60 for z in range(3)]
        total_plan = sum(plan)
        target = 960
        if total_plan <= 0:
            staffing_next = [320, 320, 320]
        else:
            scale = min(1.0, target / float(total_plan))
            base = [int(plan[z] * scale) for z in range(3)]
            rem = target - sum(base)
            order = sorted(range(3), key=lambda z: -(plan[z] * scale - base[z]))
            i = 0
            while rem > 0:
                base[order[i % 3]] += 1
                rem -= 1
                i += 1
            staffing_next = base
        moved = sum(max(0, staffing_next[z] - staffing[z]) for z in range(3))
        if cost_fen + moved * 300 + buffer_fen > cash:
            staffing_next = None

    action = {}
    if recruit:
        action["recruit"] = recruit
    if support:
        action["support"] = support
    if service:
        action["service"] = service
    if dispatch:
        action["dispatch"] = dispatch
    if staffing_next is not None:
        action["staffing"] = [int(x) for x in staffing_next]
    return action
