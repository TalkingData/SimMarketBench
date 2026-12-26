# -*- coding: utf-8 -*-
"""家电清洗业务调度策略程序。

decide(observation) -> action dict
仅使用 Python 标准库；不访问文件/网络/子进程；不向标准输出打印。
"""

REGIONS = ("north", "east", "south", "west")
CHANNELS = ("platform", "voucher", "community", "crm")
SERVICES = ("ac", "hood", "home")
PRODUCTS = {"platform": "ac", "voucher": "home", "community": "hood", "crm": "home"}
RESERVE_FEN = 1500000
MEDIA_FULL = 48000000


def _new_state():
    return {
        "budget": {r: {"platform": 10000, "voucher": 7000, "community": 4000, "crm": 4000}
                   for r in REGIONS},
        "bid": {r: 15000 for r in REGIONS},
        "bid_round": {r: -99 for r in REGIONS},
        "tier": {r: 0 for r in REGIONS},
        "req": {r: [1, 1] for r in REGIONS},
        "cap": {r: 3 for r in REGIONS},
        "qdelta": {r: 0 for r in REGIONS},
        "cpm": {r: {"platform": 1.5, "voucher": 1.5} for r in REGIONS},
        "cpm_used": {r: {"platform": 0, "voucher": 0} for r in REGIONS},
        "pay": {r: 0 for r in REGIONS},
        "audit_disc": {r: 0 for r in REGIONS},
    }


STATE = _new_state()


def _clamp(v, lo, hi):
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def _as_int(v, dv=0):
    try:
        return int(v)
    except Exception:
        return dv


def _get(d, k, dv=0):
    if not isinstance(d, dict):
        return dv
    v = d.get(k, dv)
    if v is None:
        return dv
    return v


def _recent(rg):
    rc = rg.get("recent") if isinstance(rg, dict) else None
    return rc if isinstance(rc, dict) else {}


def _rc_sum(rc, prefix):
    return sum(_as_int(_get(rc, prefix + ch)) for ch in CHANNELS)


def _update_budget(r, rc, day, media, round_no):
    b = STATE["budget"][r]
    for ch in CHANNELS:
        spend = _as_int(_get(rc, "spend_fen_" + ch))
        if spend > 0:
            receipts = _as_int(_get(rc, "receipts_fen_" + ch))
            cost = _as_int(_get(rc, "cost_fen_" + ch))
            roi = (receipts - cost - spend) / float(spend)
            cur = b[ch]
            if roi >= 0.6:
                cur = int(cur * 1.8) + 300
            elif roi >= 0.25:
                cur = int(cur * 1.35) + 150
            elif roi >= 0.0:
                cur = int(cur * 1.05)
            elif roi >= -0.25:
                cur = int(cur * 0.7)
            else:
                # 收入确认滞后(完工后第3天)或早期轮次: 温和收缩, 避免误杀
                completed = _as_int(_get(rc, "completed_" + ch))
                booked = _as_int(_get(rc, "booked_" + ch))
                pending = booked > completed or (completed > 0 and receipts == 0)
                if round_no <= 3 or pending:
                    cur = int(cur * 0.85)
                else:
                    cur = int(cur * 0.4)
            b[ch] = int(_clamp(cur, 0, 80000))
    # 死渠道探测复兴 (中期以前)
    if day < 168:
        for ch in ("platform", "voucher"):
            if b[ch] < 1000:
                b[ch] = 1500
    # 末期收缩: 新增订单须能在 182 天前完成
    if day >= 180:
        f = 0.15
    elif day >= 176:
        f = 0.45
    elif day >= 170:
        f = 0.7
    else:
        f = 1.0
    if f < 1.0:
        for ch in CHANNELS:
            b[ch] = int(b[ch] * f)
    if day >= 176:
        b["voucher"] = 0
    if media is not None and media < 6000000:
        s = _clamp(media / 6000000.0, 0.0, 1.0)
        b["platform"] = int(b["platform"] * s)
        b["voucher"] = int(b["voucher"] * s)


def _update_cpm(r, rc):
    for ch in ("platform", "voucher"):
        used = STATE["cpm_used"][r][ch]
        imp = _as_int(_get(rc, "impressions_" + ch))
        spend = _as_int(_get(rc, "spend_fen_" + ch))
        m = STATE["cpm"][r][ch]
        if used > 0 and STATE["budget"][r].get(ch, 0) > 0:
            if imp <= 0 and spend <= 0:
                m += 0.5
            elif imp > 0 and spend > 0:
                eff = spend * 1000.0 / imp
                if eff >= used * 0.9:
                    m -= 0.15
        STATE["cpm"][r][ch] = _clamp(m, 1.1, 4.0)


def _maybe_update_bid(r, rc, round_no):
    last = STATE["bid_round"][r]
    if last < 0 or round_no - last != 1:
        return
    bid = STATE["bid"][r]
    won = _as_int(_get(rc, "property_won"))
    if won <= 0:
        bid = min(60000, int(bid * 1.6) + 500)
    else:
        rec = _as_int(_get(rc, "receipts_fen_community"))
        cost = _as_int(_get(rc, "cost_fen_community"))
        entry = _as_int(_get(rc, "property_entry_fen"))
        fee = _as_int(_get(rc, "property_recruiting_fee_fen"))
        if rec * 2 < cost + entry + fee:
            bid = max(1000, int(bid * 0.7))
    STATE["bid"][r] = int(bid)


def _update_cap(r, rg, rc):
    cap = STATE["cap"][r]
    outstanding = _as_int(_get(rg, "vouchers"))
    expired = _as_int(_get(rc, "expired_voucher"))
    if expired > 0 or outstanding > 12:
        cap = max(0, cap - 2)
    elif expired == 0 and outstanding <= 4:
        cap = min(8, cap + 1)
    STATE["cap"][r] = cap
    return cap


def _staff_plan(r, rg, rc, day, fwu, round_no):
    vouchers = _as_int(_get(rg, "vouchers"))
    if day >= 169:
        # 末期签约: 仅在还有较多待兑券时保留 1 名固定技师
        if vouchers >= 4:
            STATE["req"][r] = [1, 0]
            return [1, 0, 0]
        STATE["req"][r] = [0, 0]
        return [0, 0, 0]
    signed = rg.get("staff") if isinstance(rg, dict) else None
    if not isinstance(signed, list) or len(signed) < 2:
        signed = [0, 0]
    s_core = _as_int(signed[0])
    s_partner = _as_int(signed[1])
    prev = STATE["req"][r]
    tier = STATE["tier"][r]
    # 首个签约轮无历史可比, 不升级
    if round_no > 1 and (s_core < prev[0] or s_partner < prev[1]):
        tier = min(2, tier + 1)
    ns = _rc_sum(rc, "no_slot_")
    jc = _as_int(_get(rc, "jobs_core"))
    jp = _as_int(_get(rc, "jobs_partner"))
    core = max(1, s_core)
    if ns >= 4 or jc >= 8 * max(1, s_core):
        core = min(3, core + 1)
    elif s_core >= 1 and jc <= s_core and ns == 0:
        core = s_core - 1
    partner = 1
    if s_partner >= 1 and jp <= 0 and ns == 0:
        partner = 0
    if fwu < 24 and ns >= 2:
        partner = min(2, max(partner, 1) + 1)
    STATE["tier"][r] = tier
    STATE["req"][r] = [core, partner]
    return [int(core), int(partner), int(tier)]


def _apply_audits(obs):
    audits = obs.get("audits")
    if not isinstance(audits, list):
        return
    for a in audits:
        if not isinstance(a, dict):
            continue
        r = a.get("region")
        if r not in REGIONS:
            continue
        reasons = a.get("reasons")
        if not isinstance(reasons, dict) or not reasons:
            continue
        top_key, top_val = None, -1
        for k, v in reasons.items():
            iv = _as_int(v, -1)
            if iv > top_val:
                top_key, top_val = k, iv
        if top_key is None:
            continue
        kl = str(top_key).lower()
        if any(t in kl for t in ("price", "cost", "expensive", "\u4ef7", "\u8d35", "\u94b1")):
            STATE["audit_disc"][r] = 400
        elif any(t in kl for t in ("trust", "reputation", "\u53e3\u7891", "\u4fe1")):
            STATE["audit_disc"][r] = 200


def _cycle_mult(obs):
    cc = obs.get("category_cycle")
    if not isinstance(cc, dict):
        return 1.0
    idx = _as_int(_get(cc, "index", 100), 100)
    if idx >= 110:
        return 1.15
    if idx <= 90:
        return 0.85
    return 1.0


def _plan_region(r, rg, obs, round_no, day, monthly, avail, media):
    rc = _recent(rg)
    _update_budget(r, rc, day, media, round_no)
    _update_cpm(r, rc)
    _maybe_update_bid(r, rc, round_no)
    cap = _update_cap(r, rg, rc)
    fwu = _as_int(_get(rg, "free_weekend_units", 99), 99)
    staff = _staff_plan(r, rg, rc, day, fwu, round_no) if monthly else None

    ns = _rc_sum(rc, "no_slot_")
    pay = STATE["pay"][r]
    if ns >= 5:
        pay = min(2, pay + 1)
    elif ns == 0:
        pay = max(0, pay - 1)
    sig = _as_int(_get(rc, "rival_pay_signal"), 0)
    if sig > pay:
        pay = min(2, sig)
    STATE["pay"][r] = pay

    rival = _as_int(_get(rg, "rival_quote", 10000), 10000)
    if rival <= 0:
        rival = 10000
    qd = STATE["qdelta"][r]
    booked = _rc_sum(rc, "booked_")
    imp = _as_int(_get(rc, "impressions_platform")) + _as_int(_get(rc, "impressions_voucher"))
    if ns >= 3:
        qd += 100
    elif booked == 0 and imp > 0:
        qd -= 100
    qd = int(_clamp(qd, -600, 600))
    STATE["qdelta"][r] = qd
    disc = STATE["audit_disc"][r]
    quote = int(_clamp(rival - 200 + qd - disc, 8800, 11500))
    vq = int(_clamp(quote - 300, 8500, 11500))

    ad = rg.get("ad_offers") if isinstance(rg, dict) else None
    ad = ad if isinstance(ad, dict) else {}
    cm = _cycle_mult(obs)
    budget = {}
    for ch in CHANNELS:
        v = int(STATE["budget"][r][ch])
        if ch in ("platform", "voucher"):
            v = int(v * cm)
        if ch in ("community", "crm"):
            q = _as_int(_get(ad.get(ch) or {}, "daily_max_fen"))
            if q <= 0:
                v = 0
            else:
                v = min(v, q)
        budget[ch] = int(max(0, v))
    if day >= 179:
        budget["voucher"] = 0
        budget["community"] = 0

    floor_pl = _as_int(_get(ad.get("platform") or {}, "floor_cpm_fen", 6000), 6000)
    floor_vc = _as_int(_get(ad.get("voucher") or {}, "floor_cpm_fen", 6000), 6000)
    mcpm = {
        "platform": int(max(12000, floor_pl * STATE["cpm"][r]["platform"])),
        "voucher": int(max(12000, floor_vc * STATE["cpm"][r]["voucher"])),
    }
    STATE["cpm_used"][r]["platform"] = mcpm["platform"]
    STATE["cpm_used"][r]["voucher"] = mcpm["voucher"]

    site = _as_int(_get(rg, "tender_site", 0), 0)
    own_site = -1
    rival_site = -1
    contract = rg.get("property_contract") if isinstance(rg, dict) else None
    if isinstance(contract, dict) and contract:
        owner = _as_int(_get(contract, "owner"))
        csite = _as_int(_get(contract, "site"), 0)
        if owner == 0:
            own_site = csite
        else:
            rival_site = csite
    if own_site >= 0:
        site = own_site
    elif site == rival_site:
        site = (site + 37) % 75
    site = int(_clamp(site, 0, 74))
    if (day - 1) % 7 == 0:
        lead = 5
    elif (day - 1) % 7 == 3:
        lead = 2
    else:
        lead = 3
    if day >= 179:
        slots = 0
        lead = 1
    else:
        slots = 12

    plan = {
        "budget": budget,
        "service": "ac",
        "quote": quote,
        "voucher_quote": vq,
        "valid_days": 7 if day >= 160 else 14,
        "cap": int(cap),
        "early": 80,
        "pay": int(pay),
        "staff": staff,
        "products": dict(PRODUCTS),
        "voucher_days": "any",
        "max_cpm_fen": mcpm,
        "community_event": {"site": site, "lead_days": lead, "minimum": 0, "slots": slots},
    }

    if round_no == 2 and avail >= 300000:
        plan["audit"] = True

    if day % 14 == 1 and day <= 169:
        usable = max(0, avail - RESERVE_FEN)
        bid = int(min(STATE["bid"][r], usable // 8))
        if day >= 155:
            bid = bid // 2
        if bid > 0:
            plan["property_bid_fen"] = bid
            plan["property_recruitment"] = True
            STATE["bid_round"][r] = round_no
    return plan


def _sanitize(p, monthly, day):
    try:
        b = p.get("budget")
        if not isinstance(b, dict):
            return None
        nb = {}
        for ch in CHANNELS:
            nb[ch] = int(max(0, _as_int(b.get(ch))))
        p["budget"] = nb
        if p.get("service") not in SERVICES:
            p["service"] = "ac"
        p["quote"] = int(max(0, _as_int(p.get("quote"))))
        p["voucher_quote"] = int(max(0, _as_int(p.get("voucher_quote"))))
        vd = _as_int(p.get("valid_days"))
        if vd not in (7, 14, 21):
            vd = 14
        p["valid_days"] = vd
        p["cap"] = int(max(0, _as_int(p.get("cap"))))
        p["early"] = int(_clamp(_as_int(p.get("early")), 0, 100))
        p["pay"] = int(_clamp(_as_int(p.get("pay")), 0, 2))
        st = p.get("staff")
        if monthly:
            if not isinstance(st, list) or len(st) != 3:
                st = [0, 0, 0]
            p["staff"] = [int(max(0, _as_int(st[0]))), int(max(0, _as_int(st[1]))),
                          int(_clamp(_as_int(st[2]), 0, 2))]
        else:
            p["staff"] = None
        if "products" in p:
            pr = p["products"]
            npd = {}
            if isinstance(pr, dict):
                for ch in CHANNELS:
                    if ch in pr and pr[ch] in SERVICES:
                        npd[ch] = pr[ch]
            p["products"] = npd
        if "max_cpm_fen" in p:
            mc = p["max_cpm_fen"]
            nm = {}
            if isinstance(mc, dict):
                for ch in ("platform", "voucher"):
                    if ch in mc:
                        nm[ch] = int(max(0, _as_int(mc[ch])))
            p["max_cpm_fen"] = nm
        if "community_event" in p:
            ce = p["community_event"]
            if isinstance(ce, dict):
                p["community_event"] = {
                    "site": int(_clamp(_as_int(ce.get("site")), 0, 74)),
                    "lead_days": int(_clamp(_as_int(ce.get("lead_days")), 1, 7)),
                    "minimum": int(max(0, _as_int(ce.get("minimum")))),
                    "slots": int(max(0, _as_int(ce.get("slots")))),
                }
            else:
                del p["community_event"]
        if "voucher_days" in p and p["voucher_days"] not in ("weekday", "weekend", "any"):
            p["voucher_days"] = "any"
        if p.get("audit") is True:
            p["audit"] = True
        else:
            p.pop("audit", None)
        if "audience" in p and p["audience"] not in ("broad", "intent"):
            p.pop("audience", None)
        if "property_bid_fen" in p:
            if day % 14 != 1 or _as_int(p["property_bid_fen"]) < 0:
                del p["property_bid_fen"]
            else:
                p["property_bid_fen"] = int(_as_int(p["property_bid_fen"]))
        if "property_recruitment" in p and not isinstance(p["property_recruitment"], bool):
            del p["property_recruitment"]
        allowed = {"budget", "service", "quote", "voucher_quote", "valid_days", "cap",
                   "early", "pay", "staff", "audit", "products", "voucher_days",
                   "community_event", "max_cpm_fen", "audience", "property_bid_fen",
                   "property_recruitment"}
        for k in list(p.keys()):
            if k not in allowed:
                del p[k]
        return p
    except Exception:
        return None


def _minimal_plan(monthly):
    return {
        "budget": {"platform": 0, "voucher": 0, "community": 0, "crm": 0},
        "service": "ac",
        "quote": 10000,
        "voucher_quote": 10000,
        "valid_days": 14,
        "cap": 0,
        "early": 80,
        "pay": 0,
        "staff": [0, 0, 0] if monthly else None,
    }


def _decide(obs):
    if not isinstance(obs, dict):
        return {}
    round_no = _as_int(_get(obs, "round", 1), 1)
    day = _as_int(_get(obs, "day", 1), 1)
    monthly = bool(obs.get("monthly", False))
    fin = obs.get("finance") if isinstance(obs.get("finance"), dict) else {}
    avail = _as_int(_get(fin, "available_fen", 10000000), 10000000)
    media = _as_int(_get(obs, "media_remaining_fen", MEDIA_FULL), MEDIA_FULL)
    regions = obs.get("regions") if isinstance(obs.get("regions"), dict) else {}

    _apply_audits(obs)

    action = {}
    for r in REGIONS:
        rg = regions.get(r) if isinstance(regions.get(r), dict) else {}
        try:
            plan = _plan_region(r, rg, obs, round_no, day, monthly, avail, media)
        except Exception:
            plan = _minimal_plan(monthly)
        sp = _sanitize(plan, monthly, day)
        if sp is None:
            sp = _minimal_plan(monthly)
        action[r] = sp

    # 全局节流: 周一覆盖3天, 周四覆盖4天; 授权总额受限
    total = 0
    for p in action.values():
        total += sum(p["budget"].values())
    if total > 0:
        days = 3 if (day - 1) % 7 == 0 else 4
        usable = max(0.0, float(avail - RESERVE_FEN))
        remain = max(1, 183 - day)
        daily_cap = min(usable * 0.10, media * 0.9 / remain)
        cap_total = max(daily_cap, 12000.0)
        if total > cap_total:
            scale = cap_total / total
            for p in action.values():
                for ch in p["budget"]:
                    p["budget"][ch] = int(p["budget"][ch] * scale)
    return action


def decide(observation):
    try:
        act = _decide(observation)
        if isinstance(act, dict):
            return act
        return {}
    except Exception:
        return {}
