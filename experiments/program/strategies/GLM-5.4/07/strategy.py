"""Adaptive creator-collaboration strategy for the commuter-backpack brand.

Economics (yuan): kept order contributes 399-178-8.70-19.95 = 192.35;
refunded order loses 178+8.70+9 = 195.70; presale kept order contributes
399-178-24-8.70-19.95-36 = 132.35 (guarantee is sunk per session).
"""
import json

CREATORS = ["tech_lab", "desk_tech", "weekday_style", "capsule_style",
            "city_ride", "weekend_trip", "rail_trip", "office_notes"]
BRIEFS = ["device", "outfit", "ride", "packing", "organize"]
CAT_BRIEF = {"tech_lab": "device", "desk_tech": "device",
             "weekday_style": "outfit", "capsule_style": "outfit",
             "city_ride": "ride", "weekend_trip": "packing",
             "rail_trip": "packing", "office_notes": "organize"}

NET_KEPT = 192.35
REFUND_LOSS = 195.70
PRESALE_NET = 132.35
SURVEY_COST = 1350.0

S = {"day": 0, "orders": {}, "returns": {}, "claims": {}, "views": {},
     "pubs": {}, "panels": {}, "outbid": {}, "signed": {}, "sched_days": set(),
     "seen": set(), "first_post": {}, "sign_log": [], "pending": {},
     "surveys": 0, "presales": 0, "conv": 0.011, "explore_spend": 0.0,
     "cool": {}}


def _clamp(x, a, b):
    return a if x < a else (b if x > b else x)


def _ret_rate():
    o = sum(S["orders"].values())
    r = sum(S["returns"].values())
    if o >= 30:
        return _clamp(r / max(1, o), 0.02, 0.40)
    return 0.10


def _net_order():
    r = _ret_rate()
    return NET_KEPT - r * (NET_KEPT + REFUND_LOSS)


def _nat():
    vals = []
    for d in sorted(S["orders"]):
        if not any(dd in S["sched_days"] for dd in range(d - 8, d + 1)):
            vals.append(S["orders"][d])
    if vals:
        a = sum(vals) / len(vals)
        return min(a, max(2.0, min(vals) * 1.5))
    vals = list(S["orders"].values())
    if vals:
        return max(2.0, min(vals))
    return 5.0


def _excess():
    nat = _nat()
    return sum(max(0, o - nat) for o in S["orders"].values())


def _dedup():
    cl = sum(S["claims"].values())
    if cl < 8:
        return 0.70
    return _clamp(_excess() / cl, 0.25, 1.0)


def _brief_mult(brief, obs, c):
    m = obs.get("market") or {}
    fi = (m.get("feed_index") or {}).get(brief) or 100
    si = (m.get("shopping_index") or {}).get(brief) or 100
    mult = _clamp((fi / 100.0) ** 0.5 * (0.6 + 0.4 * si / 100.0), 0.7, 1.35)
    if CAT_BRIEF.get(c) != brief:
        mult *= 0.85
    return mult


def _pick_brief(c, obs):
    best, bm = CAT_BRIEF.get(c, "device"), -1.0
    for b in BRIEFS:
        mm = _brief_mult(b, obs, c)
        if mm > bm:
            bm, best = mm, b
    return best


def _opp(c, obs):
    day = S["day"]
    pb = S["pubs"].get(c, 0)
    cl = S["claims"].get(c, 0)
    est_c = None
    if pb > 0:
        fp = S["first_post"].get(c, day)
        age = _clamp((day - fp + 1) / 9.0, 0.35, 1.0)
        est_c = (cl / pb) / age
    panels = S["panels"].get(c) or []
    est_p = None
    if panels:
        tv = sum(int(q.get("gross_views") or 0) for q in panels)
        td = sum(int(q.get("opened_details") or 0) for q in panels)
        ti = sum(int(q.get("intending") or 0) for q in panels)
        ts = sum(int(q.get("surveyed") or 0) for q in panels)
        if ts > 0 and tv > 0:
            n = len(panels)
            quality = (td / ts) ** 0.75 * (0.7 + 0.6 * ti / ts)
            est_p = (tv / n) * quality * S["conv"]
    if est_c is not None and est_p is not None:
        return 0.55 * est_c + 0.45 * est_p
    if est_c is not None:
        return est_c
    if est_p is not None:
        return est_p
    card = (obs.get("creators") or {}).get(c) or {}
    pv = int(card.get("prior_avg_views") or 0)
    sv = int(card.get("prior_saves_per_1000_views") or 0)
    return pv * 0.0011 * (0.8 + 0.2 * min(2.0, sv / 20.0))


def _value(c, obs, brief=None):
    if brief is None:
        brief = _pick_brief(c, obs)
    v = _opp(c, obs) * _dedup() * _net_order() * _brief_mult(brief, obs, c)
    return max(0.0, v)


def _eff():
    day = S["day"]
    ms = 0.0
    for (c, sd, cost) in S["sign_log"]:
        if sd <= day - 2:
            ms += cost
    if ms < 12000:
        return 1.0
    return _clamp(_excess() * _net_order() / ms, 0.25, 1.1)


def _update(obs):
    day = int(obs.get("day") or (S["day"] + 1))
    S["day"] = day
    rec = obs.get("recent") or {}
    rd = rec.get("day")
    if rd is not None and rd not in S["seen"]:
        S["seen"].add(rd)
        S["orders"][rd] = int(rec.get("orders") or 0)
        S["returns"][rd] = int(rec.get("returns") or 0)
        for c, v in (rec.get("by_creator") or {}).items():
            v = v or {}
            S["claims"][c] = S["claims"].get(c, 0) + int(v.get("attribution_claims") or 0)
            S["views"][c] = S["views"].get(c, 0) + int(v.get("gross_views") or 0)
            pb = int(v.get("publications") or 0)
            if pb:
                S["pubs"][c] = S["pubs"].get(c, 0) + pb
                S["sched_days"].add(rd)
                if c not in S["first_post"] or S["first_post"][c] > rd:
                    S["first_post"][c] = rd
        for c, r in (rec.get("contracts") or {}).items():
            pend = S["pending"].pop((rd, c), None)
            if r == "outbid":
                S["outbid"][c] = min(6, S["outbid"].get(c, 0) + 1)
            elif r in ("signed", "renewed"):
                S["outbid"][c] = 0
                S["signed"][c] = S["signed"].get(c, 0) + 1
                if pend:
                    S["sign_log"].append((c, pend[1], pend[0]))
                    if len(pend) > 2 and pend[2]:
                        S["explore_spend"] += pend[0]
            elif r == "presale_signed" and pend:
                S["sign_log"].append((c, pend[1], pend[0]))
            elif r == "unavailable":
                S["cool"][c] = day + 2
    for p in obs.get("post_panels") or []:
        c = p.get("creator")
        pdy = p.get("post_day")
        if c is None or pdy is None:
            continue
        lst = S["panels"].setdefault(c, [])
        if not any(q.get("post_day") == pdy for q in lst):
            lst.append(dict(p))
        S["sched_days"].add(int(pdy))
        if c not in S["first_post"] or S["first_post"][c] > pdy:
            S["first_post"][c] = pdy
    for p in obs.get("ongoing") or []:
        d = p.get("day")
        if d:
            S["sched_days"].add(int(d))
    num = den = 0.0
    for c, ps in S["panels"].items():
        pb = S["pubs"].get(c, 0)
        cl = S["claims"].get(c, 0)
        if pb > 0 and cl > 0 and ps:
            tv = sum(int(q.get("gross_views") or 0) for q in ps)
            td = sum(int(q.get("opened_details") or 0) for q in ps)
            ti = sum(int(q.get("intending") or 0) for q in ps)
            ts = sum(int(q.get("surveyed") or 0) for q in ps)
            if ts > 0 and tv > 0:
                quality = (td / ts) ** 0.75 * (0.7 + 0.6 * ti / ts)
                num += cl / pb
                den += (tv / len(ps)) * quality
    if den > 0 and num > 0:
        S["conv"] = _clamp(0.5 * S["conv"] + 0.5 * (num / den), 0.0015, 0.06)


def _decide(obs):
    _update(obs)
    day = S["day"]
    creators = obs.get("creators") or {}
    if not creators:
        return {}
    rem = int(obs.get("remaining_fen") or 0) / 100.0
    action = {}
    spent = 0.0
    eff = _eff()

    if (day <= 4 and S["surveys"] < 2 and not obs.get("research_busy")
            and rem > 60000 and day >= 2):
        aud = sorted(creators.items(),
                     key=lambda kv: -int((kv[1] or {}).get("audience_estimate") or 0))
        picks = [k for k, _ in aud[:2]]
        if len(picks) == 2 and picks[0] != picks[1]:
            action["survey"] = picks
            spent += SURVEY_COST
            S["surveys"] += 1

    book = []
    used = set()

    for c, card in creators.items():
        card = card or {}
        opt = card.get("option")
        if not opt:
            continue
        od = int(opt.get("open_day") or 0)
        ex = int(opt.get("expires") or 0)
        sl = int(opt.get("day") or 0)
        if not (od <= day <= ex) or sl > 42 or sl <= day:
            continue
        strike = int(opt.get("strike_yuan") or 0)
        v = _value(c, obs) * eff
        ok = strike <= 0.70 * v or (ex == day and strike <= 0.85 * v)
        if ok and strike <= rem - spent - 100:
            book.append({"creator": c, "brief": _pick_brief(c, obs),
                         "deal": "renew", "bid_yuan": int(strike)})
            S["pending"][(day, c)] = (float(strike), sl, False)
            spent += strike
            used.add(c)

    presale = None
    presale_cost = 0.0
    if S["presales"] < 2 and day <= 33:
        for c, card in creators.items():
            if c in used:
                continue
            pr = (card or {}).get("presale")
            if not pr:
                continue
            sl = int(pr.get("day") or 0)
            if sl > 42 or sl <= day:
                continue
            if S["pubs"].get(c, 0) < 1 and not S["panels"].get(c):
                continue
            units = int(pr.get("units") or 0)
            g = int(pr.get("guarantee_yuan") or 0)
            comm = int(pr.get("commission_yuan") or 36)
            if units <= 0 or g <= 0:
                continue
            opp = _opp(c, obs) * _dedup() * eff
            demand = opp * 1.6
            kept = min(units, demand * (1.0 - _ret_rate()))
            ev = kept * PRESALE_NET - g
            if (ev >= max(1500.0, 0.30 * g) and demand >= 0.45 * units
                    and g + units * comm <= 0.40 * rem):
                presale = {"creator": c, "brief": _pick_brief(c, obs)}
                presale_cost = float(g + units * comm)
                break

    cands = []
    for c, card in creators.items():
        card = card or {}
        if c in used or (presale and c == presale["creator"]):
            continue
        if S["cool"].get(c, 0) > day:
            continue
        if S["signed"].get(c, 0) >= 5:
            continue
        slot = card.get("slot_day")
        if slot is None:
            continue
        slot = int(slot)
        if slot > 42:
            continue
        ask = int(card.get("ask_yuan") or 0)
        if ask <= 0:
            continue
        pb = S["pubs"].get(c, 0)
        proven = pb > 0 or bool(S["panels"].get(c))
        v = _value(c, obs) * eff
        if slot > 41:
            v *= min(1.0, max(0.3, (50.0 - slot) / 9.0))
        streak = S["outbid"].get(c, 0)
        if not proven:
            if day >= 22 or eff < 0.5:
                continue
            if S["explore_spend"] > 90000 or ask > 25000:
                continue
            bid = int(ask * (1.05 + 0.12 * streak)) + 5
        else:
            if v < 1.05 * ask:
                continue
            bid = int(min(round(ask * (1.06 + 0.15 * streak)) + 2,
                          max(ask, int(0.85 * v))))
            if bid < ask:
                continue
        cands.append((v - ask, c, card, ask, bid, proven, slot))
    cands.sort(key=lambda x: -x[0])

    daily_cap = rem * (0.35 + 0.02 * day)
    explores_today = 0
    for margin, c, card, ask, bid, proven, slot in cands:
        cost = float(bid)
        deal = "single"
        if proven:
            od = card.get("option_day")
            fee = int(card.get("option_fee_yuan") or 0)
            stk = int(card.get("option_strike_yuan") or 0)
            v1 = _value(c, obs) * eff
            if (od is not None and int(od) <= 42 and fee > 0
                    and ask + fee <= 0.85 * v1 and stk <= 0.70 * v1):
                deal = "option"
                cost = float(bid + fee)
        if not proven:
            if explores_today >= 2:
                continue
            if S["explore_spend"] + ask > 90000:
                continue
        if spent + cost > min(rem - 100, daily_cap):
            continue
        book.append({"creator": c, "brief": _pick_brief(c, obs),
                     "deal": deal, "bid_yuan": int(bid)})
        S["pending"][(day, c)] = (cost, slot, not proven)
        spent += cost
        used.add(c)
        if not proven:
            explores_today += 1

    if book:
        action["book"] = book
    if presale is not None and spent + presale_cost <= rem - 100:
        action["presale"] = presale
        S["presales"] += 1
        S["pending"][(day, presale["creator"])] = (presale_cost, 42, False)
    return action


def decide(observation):
    try:
        if isinstance(observation, str):
            observation = json.loads(observation)
        act = _decide(observation or {})
        json.dumps(act)
        return act
    except Exception:
        return {}
