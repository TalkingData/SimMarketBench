#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""二手手机回收商 28 天经营策略（仅标准库）。

核心思路：
- 每行按档位定价：出价 = min(盈利上限, 同行最高价+1)。
  盲利上限 = 批发参考价 × 预期变现系数 × 0.985(服务费) - 交接费 - 29(实检15+成交后14) - 退回风险 - 安全垫。
  安全垫随天数收窄（数据充分后让利换量），出价始终不超过硬底价（零利润价）。
- 预核验按组报价：未见异常(clear)高价、需复核(review)/资料不足(missing)按额外折价风险打折，折价率由回单自适应。
- 预核验申请从宽（未用名额可滚存，只有出报告才计费）。
- 推广预算按测得的单线索价值决定；未测得利润的渠道保留小规模试探以持续获取数据。
- 严格保证授权校验：sum(budget)+9*sum(checks) <= available_yuan - 10。
"""

import json

KEYS = ["desk1", "desk2", "visit1", "visit2", "mail1", "mail2"]
HANDOVER = [12, 12, 32, 32, 20, 20]
GROUPS = ["direct", "clear", "review", "missing"]
GROUP_DEFAULT_F = [0.15, 0.04, 0.45, 0.15]
INIT_CASH = 5740000

S = {}


def _init():
    S.clear()
    S.update({
        "day": 0,
        "wholesale": [],
        "contacts_ema": [30.0] * 6,
        "agree_ema": [20.0] * 6,
        "app_ema": [0.30] * 6,
        "acc_ema": [0.70] * 6,
        "margin": [None] * 6,
        "zero_app_streak": [0] * 6,
        "l_purch": [0.0] * 24, "l_pcost": [0.0] * 24, "l_intake": [0.0] * 24,
        "l_rej": [0.0] * 24, "l_gross": [0.0] * 24, "l_ship": [0.0] * 24,
        "l_extra": [0.0] * 24, "l_mA": [0.0] * 24, "l_mB": [0.0] * 24,
        "l_mC": [0.0] * 24,
        "f_extra": list(GROUP_DEFAULT_F),
        "resale_ratio": 0.92,
        "rej_ema": 0.15,
        "slot_rej": 0.0,
        "cash_rej": 0.0,
        "contactable_ema": 0.75,
    })


def _g(d, k, dv):
    try:
        v = d.get(k, dv)
    except Exception:
        v = dv
    return dv if v is None else v


def decide(obs):
    global S
    try:
        if not S:
            _init()
    except Exception:
        try:
            S = {}
            _init()
        except Exception:
            return {}
    try:
        if isinstance(obs, (str, bytes)):
            obs = json.loads(obs)
        return _decide(obs or {})
    except Exception:
        return {}


def _update_receipt(rec):
    if not rec:
        return
    panel = _g(rec, "panel", []) or []
    flow = _g(rec, "flow", []) or []
    lots = _g(rec, "lots", []) or []

    tot_slot = tot_cash = 0
    rep = contact_sum = 0
    for i in range(min(6, len(panel))):
        p = panel[i]
        try:
            contacts = int(p[1] or 0)
            agreed = int(p[2] or 0)
            apps = int(p[4] or 0)
            accepted = int(p[11] or 0)
            tot_slot += int(p[13] or 0)
            tot_cash += int(p[14] or 0)
            rep += int(p[5] or 0) + int(p[6] or 0) + int(p[7] or 0)
            contact_sum += int(p[8] or 0) + int(p[9] or 0) + int(p[10] or 0)
        except Exception:
            continue
        if contacts > 0:
            S["contacts_ema"][i] = 0.7 * S["contacts_ema"][i] + 0.3 * contacts
            rate = min(1.0, apps / float(contacts))
            S["app_ema"][i] = 0.75 * S["app_ema"][i] + 0.25 * rate
        if apps == 0:
            S["zero_app_streak"][i] += 1
        else:
            S["zero_app_streak"][i] = 0
        if agreed > 0:
            S["agree_ema"][i] = 0.7 * S["agree_ema"][i] + 0.3 * agreed
        if apps > 0:
            S["acc_ema"][i] = 0.75 * S["acc_ema"][i] + 0.25 * min(1.0, accepted / float(apps))
    if rep > 0:
        S["contactable_ema"] = 0.7 * S["contactable_ema"] + 0.3 * min(1.0, contact_sum / float(rep))
    S["slot_rej"] = 0.6 * S["slot_rej"] + 0.4 * tot_slot
    S["cash_rej"] = 0.6 * S["cash_rej"] + 0.4 * tot_cash

    for lot in lots:
        try:
            ch = int(lot[1])
            grp = int(lot[2])
            iA = int(lot[3]); iB = int(lot[4]); iC = int(lot[5])
            rejn = int(lot[7]); purch = int(lot[8]); pcost = int(lot[9])
            intake = int(lot[10]); shipped = int(lot[11]); gross = int(lot[12])
            extra = int(lot[13])
        except Exception:
            continue
        if not (0 <= ch < 6 and 0 <= grp < 4):
            continue
        j = ch * 4 + grp
        S["l_purch"][j] += purch
        S["l_pcost"][j] += pcost
        S["l_intake"][j] += intake
        S["l_rej"][j] += rejn
        S["l_gross"][j] += gross
        S["l_ship"][j] += shipped
        S["l_extra"][j] += extra
        S["l_mA"][j] += iA
        S["l_mB"][j] += iB
        S["l_mC"][j] += iC

    for ch in range(6):
        purch = sum(S["l_purch"][ch * 4 + g] for g in range(4))
        ship = sum(S["l_ship"][ch * 4 + g] for g in range(4))
        if purch > 0 and ship >= 0.9 * purch:
            gross = sum(S["l_gross"][ch * 4 + g] for g in range(4))
            pcost = sum(S["l_pcost"][ch * 4 + g] for g in range(4))
            intake = sum(S["l_intake"][ch * 4 + g] for g in range(4))
            rejn = sum(S["l_rej"][ch * 4 + g] for g in range(4))
            m = (gross * 0.985 - pcost - intake - rejn * 18.0) / purch
            S["margin"][ch] = m

    for g in range(4):
        ship = sum(S["l_ship"][ch * 4 + g] for ch in range(6))
        extra = sum(S["l_extra"][ch * 4 + g] for ch in range(6))
        if ship >= 5:
            S["f_extra"][g] = 0.7 * S["f_extra"][g] + 0.3 * (extra / float(ship))

    num = 0.0
    den = 0.0
    W = S["wholesale"][-1] if S["wholesale"] else [[0, 0, 0], [0, 0, 0]]
    for ch in range(6):
        for g in range(4):
            j = ch * 4 + g
            mix = S["l_mA"][j] + S["l_mB"][j] + S["l_mC"][j]
            ship = S["l_ship"][j]
            if ship > 0 and mix > 0:
                w = W[ch % 2]
                avgw = (S["l_mA"][j] * w[0] + S["l_mB"][j] * w[1] + S["l_mC"][j] * w[2]) / mix
                if avgw > 0:
                    num += S["l_gross"][j]
                    den += ship * avgw
    if den > 0:
        ratio = max(0.3, min(1.15, num / den))
        S["resale_ratio"] = 0.7 * S["resale_ratio"] + 0.3 * ratio

    try:
        insp = 0
        rejs = 0
        for i in range(min(6, len(flow))):
            insp += int(flow[i][0] or 0) + int(flow[i][1] or 0) + int(flow[i][2] or 0)
            rejs += int(flow[i][4] or 0)
        if insp > 0:
            S["rej_ema"] = 0.7 * S["rej_ema"] + 0.3 * min(0.9, rejs / float(insp))
    except Exception:
        pass


def _decide(obs):
    day = int(_g(obs, "round", 1) or 1)
    avail = int(_g(obs, "available_yuan", 0) or 0)
    channels = _g(obs, "channels", {}) or {}
    wholesale = _g(obs, "wholesale", None) or [[0, 0, 0], [0, 0, 0]]
    W = []
    for m in range(2):
        try:
            row = [int(x) for x in wholesale[m]]
        except Exception:
            row = [0, 0, 0]
        while len(row) < 3:
            row.append(0)
        W.append(row[:3])
    S["wholesale"].append(W)
    S["day"] = day

    _update_receipt(_g(obs, "receipt", {}) or {})

    r = max(0.5, min(1.10, S["resale_ratio"]))
    rej = max(0.0, min(0.8, S["rej_ema"]))
    contactable = max(0.3, min(1.0, S["contactable_ema"]))
    if day <= 3:
        safety_scale = 1.5
    elif day <= 9:
        safety_scale = 1.0
    else:
        safety_scale = 0.5
    probe_boost = 1.06 if day <= 3 else 1.0

    factors = []
    for gi in range(4):
        f = S["f_extra"][gi]
        ship = sum(S["l_ship"][ch * 4 + gi] for ch in range(6))
        if ship < 5:
            f = GROUP_DEFAULT_F[gi]
        factors.append(r * (1.0 - 0.35 * max(0.0, min(1.0, f))))

    action = {}
    check_share = 1.15 if contactable >= 0.5 else 0.7
    if day >= 28:
        check_share = 0.0

    for i in range(6):
        key = KEYS[i]
        ch = channels.get(key) or {}
        h = HANDOVER[i]
        w = W[i % 2]
        try:
            peers = ch.get("peer_yuan") or [[0, 0, 0], [0, 0, 0]]
            pmax = [max(int(peers[0][g]), int(peers[1][g])) for g in range(3)]
        except Exception:
            pmax = [0, 0, 0]

        rej_cost = (rej / max(0.05, 1.0 - rej)) * (h + 33)
        mg = S["margin"][i]
        extra_safety = 0.0
        if mg is not None and mg < 0:
            extra_safety = 0.05

        # zero-application boost: priced too low relative to peers, move up toward hard floor
        zboost = 1.0
        if S["zero_app_streak"][i] >= 2 and pmax[0] > 0:
            zboost = 1.05

        lists = {}
        for gi, gname in enumerate(GROUPS):
            factor = factors[gi]
            prices = []
            for g in range(3):
                wg = w[g]
                if wg <= 0:
                    prices.append(1.0)
                    continue
                safety = (max(12.0, 0.025 * wg) + rej_cost + extra_safety * wg) * safety_scale
                hard = wg * factor * 0.985 - h - 29 - 5.0
                ceiling = (wg * factor * 0.985 - h - 29 - safety) * probe_boost * zboost
                ceiling = min(ceiling, hard)
                bid = (pmax[g] + 1) if pmax[g] > 0 else 1e12
                prices.append(min(ceiling, bid))
            pc = max(1.0, prices[2])
            pb = max(pc, prices[1])
            pa = max(pb, prices[0])
            pa, pb, pc = int(round(pa)), int(round(pb)), int(round(pc))
            pa = max(pa, 1); pb = max(pb, 1); pc = max(pc, 1)
            if pb > pa:
                pb = pa
            if pc > pb:
                pc = pb
            lists[gname] = [pc, pa - pc, pb - pc]

        pool = max(0.0, S["agree_ema"][i])
        req = int(pool * check_share + 0.5) if check_share > 0 else 0
        if day <= 2 and req < 10 and check_share > 0:
            req = 10
        if req > 200:
            req = 200

        cpi = int(_g(ch, "contact_yuan", 0) or 0)
        pos = int(_g(ch, "positions", 0) or 0)
        wavg = (w[0] + w[1] + w[2]) / 3.0 if sum(w) > 0 else 800.0
        mgi = S["margin"][i]
        if mgi is None:
            mgi = 0.08 * wavg - 40.0
        mgi_pos = max(10.0, mgi)
        vpc = S["app_ema"][i] * S["acc_ema"][i] * (1.0 - rej) * mgi_pos * 0.9
        max_cpc = 0.8 * vpc
        budget = 0
        if cpi > 0 and pos > 0:
            if day <= 2:
                if cpi <= max(80.0, max_cpc):
                    budget = min(cpi * min(pos, 20), 2000)
            elif S["margin"][i] is None and day <= 12:
                # keep a small probe to keep learning
                if cpi <= 120.0:
                    budget = max(budget, min(cpi * min(pos, 8), 960))
            if cpi <= max_cpc:
                cap = 8000.0
                if S["margin"][i] is not None and S["margin"][i] > 60:
                    cap = 40000.0
                budget = max(budget, min(cpi * pos, cap))
            budget = int(budget // cpi * cpi)
        if S["slot_rej"] > 2:
            budget = int(budget * 0.5)
        if S["cash_rej"] > 2:
            budget = int(budget * 0.5)
        if avail < 0.3 * INIT_CASH:
            budget = int(budget * max(0.0, min(1.0, avail / (0.6 * INIT_CASH))))
        budget = max(0, budget)

        ins = {}
        for gname in GROUPS:
            base, aplus, bplus = lists[gname]
            ins[gname] = [int(base), int(aplus), int(bplus)]
        if budget > 0:
            ins["budget"] = int(budget)
        if req > 0:
            ins["checks"] = int(req)
        action[key] = ins

    tot_c = sum(a.get("checks", 0) for a in action.values())
    if tot_c > 900:
        for k in action:
            c = action[k].get("checks", 0)
            if c:
                nc = int(c * 900.0 / tot_c)
                if nc > 0:
                    action[k]["checks"] = nc
                else:
                    action[k].pop("checks", None)

    _clamp_auth(action, avail)
    return action


def _clamp_auth(action, avail):
    room = max(0, int(avail) - 10)
    tot = sum(a.get("checks", 0) for a in action.values())
    if 9 * tot > room:
        allowed = room // 9
        if tot > 0:
            for k in list(action.keys()):
                c = action[k].get("checks", 0)
                if c:
                    nc = int(c * allowed / tot)
                    if nc > 0:
                        action[k]["checks"] = nc
                    else:
                        action[k].pop("checks", None)
    tc = 9 * sum(a.get("checks", 0) for a in action.values())
    tb = sum(a.get("budget", 0) for a in action.values())
    allowed_b = max(0, room - tc)
    if tb > allowed_b and tb > 0:
        for k in list(action.keys()):
            b = action[k].get("budget", 0)
            if b:
                nb = int(b * allowed_b / tb)
                if nb > 0:
                    action[k]["budget"] = nb
                else:
                    action[k].pop("budget", None)
    for k in list(action.keys()):
        if not action[k]:
            del action[k]


if __name__ == "__main__":
    def mkobs(day, receipt=None, avail=5740000):
        chans = {}
        for k in KEYS:
            chans[k] = {"contact_yuan": 30, "positions": 80,
                        "peer_yuan": [[1600, 1250, 850], [1550, 1200, 820]]}
        return {"round": day, "rounds": 28, "available_yuan": avail,
                "held_fen": 0, "receivable_fen": 0, "remitted_fen": 0,
                "stock": [0] * 6, "inspection_slots": [50, 50, 50],
                "wholesale": [[1500, 1200, 800], [3200, 2600, 1800]],
                "remittance_days": [2, 3, 2], "channels": chans,
                "receipt": receipt or {}}

    a1 = decide(mkobs(1))
    s = json.dumps(a1)
    assert len(s) < 256 * 1024
    tot = sum(v.get("budget", 0) for v in a1.values()) + 9 * sum(v.get("checks", 0) for v in a1.values())
    assert tot <= 5740000, tot
    for k, v in a1.items():
        assert set(v.keys()) <= {"budget", "checks", "limit", "direct", "clear", "review", "missing"}
        for ln in ("direct", "clear", "review", "missing"):
            if ln in v:
                b, ap, bp = v[ln]
                assert b >= 1 and ap >= 0 and bp >= 0
                assert ap >= bp
    rec = {"day": 1,
           "panel": [[10, 120, 80, 60, 30, 20, 15, 10, 18, 12, 8, 22, 0, 0, 0]] * 6,
           "flow": [[15, 10, 5, 2, 1, 28, 40000, 900, 20, 36000, 3, 0, 41000]] * 6,
           "lots": [[1, 0, 0, 15, 10, 5, 2, 1, 28, 40000, 900, 20, 36000, 3, 0, 41000]],
           "spent_fen": {"fixed": 46000000, "promotion": 120000}}
    a2 = decide(mkobs(2, receipt=rec))
    assert isinstance(a2, dict)
    a28 = decide(mkobs(28))
    assert all("checks" not in v or v["checks"] == 0 for v in a28.values())
    a3 = decide(mkobs(5, avail=15))
    t3 = sum(v.get("budget", 0) for v in a3.values()) + 9 * sum(v.get("checks", 0) for v in a3.values())
    assert t3 <= 15, t3
    a4 = decide({})
    assert isinstance(a4, dict)
    print("SELFTEST OK")
    print(json.dumps(a1)[:300])
