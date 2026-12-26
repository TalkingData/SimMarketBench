"""Adaptive new-customer acquisition strategy (28-day personal-care campaign).

Maximize incremental NEW-customer product contribution minus marketing spend.
Cheap probes on six stable (sku, channel) arms -> measure ad-attributed new
contribution per fen from matured ledgers -> scale winners, pause losers.
Only campaigns are used (no promotions/production/research) so the whole
budget goes to measurable delivery and action validation stays simple.
"""

from collections import defaultdict

_SKUS = ("basic", "travel", "premium")
_PRICE = {"basic": 5900, "travel": 2990, "premium": 9900}
_COST = {"basic": 2180, "travel": 1190, "premium": 4150}
_FEE = {"basic": 295, "travel": 150, "premium": 495}
_MARGIN = {s: _PRICE[s] - _FEE[s] - _COST[s] for s in _SKUS}

_BASE_SLOTS = (
    ("p1", "basic", "feed", "basic-proof-a"),
    ("p2", "basic", "intent", "basic-offer-a"),
    ("p3", "premium", "feed", "premium-proof-a"),
    ("p4", "premium", "intent", "premium-offer-a"),
    ("p5", "basic", "opt_in", "basic-offer-a"),
    ("p6", "premium", "opt_in", "premium-offer-a"),
)
_TRAVEL_ASSET = {"feed": "travel-proof-a", "intent": "travel-offer-a",
                 "opt_in": "travel-offer-a"}

_PROBE_FEN = 250000         # feed/intent probe per arm per day (4k yuan)
_OPTIN_PROBE_FEN = 400000   # opt_in probe per arm per day (6k yuan)
_BASE_UNIT_FEN = 1500000    # scaling unit for proven arms
_ARM_CAP_FEN = 12000000     # per feed/intent arm daily cap
_OPTIN_CAP_FEN = 12000000   # per opt_in arm daily cap
_HAIRCUT = 0.85             # feed/intent attribution safety
_PARTNER_HAIRCUT = 0.90     # partner safety when baseline known


def _i(x, d=0):
    try:
        return d if x is None else int(x)
    except Exception:
        return d


def _theo_ratio(sku, rr=0.10):
    p, c, f = _PRICE[sku], _COST[sku], _FEE[sku]
    net = (1.0 - rr) * p
    contrib = (1.0 - rr) * (p - f) - c
    return contrib / net if net > 0 else 0.4


def _aggregate(reports):
    spend_day = defaultdict(int)
    attempts = defaultdict(int)
    active = defaultdict(int)
    engage = defaultdict(lambda: [0, 0])
    zero = defaultdict(int)
    day_new = {}
    attr = {}
    partner_day = {}
    ratio_num = defaultdict(float)
    ratio_den = defaultdict(float)
    new_signed = defaultdict(int)
    all_signed = defaultdict(int)
    matured_days = set()
    for r in reports:
        d = _i(r.get("day"))
        act = r.get("action") or {}
        submitted = set()
        for c in act.get("campaigns") or []:
            k = (c.get("sku"), c.get("channel"))
            attempts[k] += 1
            submitted.add(k)
        delivered = set()
        for c in r.get("campaign_delivery") or []:
            k = (c.get("sku"), c.get("channel"))
            s = _i(c.get("spend_fen"))
            spend_day[(d, k[0], k[1])] += s
            if s > 0:
                active[k] += 1
                delivered.add(k)
            engage[k][0] += _i(c.get("engagement_sample"))
            engage[k][1] += _i(c.get("engaged"))
        for k in submitted - delivered:
            zero[k] += 1
        m = r.get("matured")
        if m:
            od = _i(m.get("order_day"), d)
            matured_days.add(od)
            attr[od] = _i(m.get("associated_new_net_gmv_fen"))
            per = {}
            for sku, led in (m.get("by_sku") or {}).items():
                nl = (led or {}).get("new") or {}
                el = (led or {}).get("existing") or {}
                net = _i(nl.get("gross_fen")) - _i(nl.get("refund_fen"))
                con = _i(nl.get("contribution_fen"))
                sg = _i(nl.get("signed_orders"))
                per[sku] = {"net": net, "contrib": con, "signed": sg}
                ratio_num[sku] += con
                ratio_den[sku] += net
                new_signed[sku] += sg
                all_signed[sku] += sg + _i(el.get("signed_orders"))
            day_new[od] = per
        pm = r.get("partner_matured")
        if pm:
            od = _i(pm.get("order_day"), d)
            per = {}
            for sku, cnt in (pm.get("by_sku") or {}).items():
                per[sku] = {"signed": _i(cnt.get("signed_orders")),
                            "kept": _i(cnt.get("kept_orders")),
                            "refund": _i(cnt.get("refund_orders"))}
            partner_day[od] = per
    return dict(spend_day=spend_day, attempts=attempts, active=active,
                engage=engage, zero=zero, day_new=day_new, attr=attr,
                partner_day=partner_day, ratio_num=ratio_num,
                ratio_den=ratio_den, new_signed=new_signed,
                all_signed=all_signed, matured_days=matured_days)


def _ratios(agg):
    out = {}
    for s in _SKUS:
        den = agg["ratio_den"][s]
        if den > 0 and agg["new_signed"][s] >= 5:
            out[s] = max(0.05, min(0.9, agg["ratio_num"][s] / den))
        else:
            out[s] = _theo_ratio(s)
    return out


def _new_share(agg, sku):
    a = agg["all_signed"][sku]
    if a >= 8:
        return max(0.1, min(1.0, agg["new_signed"][sku] / a))
    return 0.6


def _natural_baseline(agg):
    """Per-sku natural new net GMV: prefer days with zero feed/intent spend."""
    base = {}
    days = sorted(agg["day_new"].keys())
    for s in _SKUS:
        quiet = []
        allv = []
        for od in days:
            v = agg["day_new"][od].get(s, {}).get("net", 0)
            allv.append(v)
            sp = sum(agg["spend_day"].get((od, s, ch), 0) for ch in ("feed", "intent"))
            if sp == 0:
                quiet.append(v)
        if len(quiet) >= 2:
            quiet.sort()
            base[s] = quiet[len(quiet) // 2]
        elif allv:
            allv.sort()
            base[s] = allv[max(0, len(allv) // 4)]
        else:
            base[s] = 0
    return base


def _partner_baseline(agg):
    """Natural kept/refund per day for partner channel, from zero-spend days."""
    out = {}
    for s in _SKUS:
        zk, zr = [], []
        for od, per in agg["partner_day"].items():
            if s not in per:
                continue
            if agg["spend_day"].get((od, s, "opt_in"), 0) == 0:
                zk.append(per[s]["kept"])
                zr.append(per[s]["refund"])
        if zk:
            out[s] = (sum(zk) / len(zk), sum(zr) / len(zr))
        else:
            out[s] = (0.0, 0.0)
    return out


def _feed_intent_eff(agg, ratios):
    attr_con = defaultdict(float)
    w_spend = defaultdict(float)
    matched = set()
    total_assoc = 0
    recent_assoc = 0
    base = _natural_baseline(agg)
    pbase = _partner_baseline(agg)
    max_od = max(agg["attr"].keys()) if agg["attr"] else 0
    for od, assoc in agg["attr"].items():
        per = agg["day_new"].get(od)
        if not per:
            continue
        matched.add(od)
        w = 0.85 ** max(0, max_od - od)   # recency weight, half-life ~4 days
        total_assoc += max(0, assoc)
        if od >= max_od - 5:
            recent_assoc += max(0, assoc)
        for s in _SKUS:
            for ch in ("feed", "intent"):
                w_spend[s] += w * agg["spend_day"].get((od, s, ch), 0)
        if assoc <= 0:
            continue
        # remove partner-driven net GMV from the attributed pool
        p_lift_net = {}
        ppool = agg["partner_day"].get(od, {})
        for s in _SKUS:
            nk = pbase.get(s, (0.0, 0.0))[0]
            kept = ppool.get(s, {}).get("kept", 0)
            p_lift_net[s] = max(0.0, kept - nk) * _PRICE[s]
        assoc_fi = max(0, assoc - sum(p_lift_net.values()))
        if assoc_fi <= 0:
            continue
        lift = {s: max(0, v["net"] - base.get(s, 0) - p_lift_net.get(s, 0))
                for s, v in per.items()}
        tot = sum(lift.values())
        if tot <= 0:
            lift = {s: max(0, v["net"]) for s, v in per.items()}
            tot = sum(lift.values())
        if tot <= 0:
            continue
        for s in per:
            if lift.get(s, 0) > 0:
                attr_con[s] += w * assoc_fi * (lift[s] / tot) * ratios.get(s, _theo_ratio(s))
    eff = {}
    for s in _SKUS:
        sp = w_spend.get(s, 0.0)
        if sp <= 0:
            continue
        if attr_con.get(s, 0.0) > 0:
            eff[s] = attr_con[s] / sp * _HAIRCUT
        elif len(matched) >= 3 and (recent_assoc == 0 or attr_con.get(s, 0.0) == 0.0):
            eff[s] = 0.0
    return eff, matched


def _channel_factor(agg, sku, channel):
    rates = {}
    for ch in ("feed", "intent"):
        smp, eng = agg["engage"].get((sku, ch), [0, 0])
        if smp >= 30:
            rates[ch] = eng / smp
    if channel in rates and len(rates) == 2:
        avg = (rates["feed"] + rates["intent"]) / 2.0
        if avg > 0:
            return max(0.6, min(1.5, rates[channel] / avg))
    return 1.0


def _optin_eff(agg, sku):
    spend_days, zero_days = [], []
    for od, per in agg["partner_day"].items():
        if sku not in per:
            continue
        sp = agg["spend_day"].get((od, sku, "opt_in"), 0)
        if sp > 0:
            spend_days.append((od, sp, per[sku]))
        else:
            zero_days.append(per[sku])
    if len(spend_days) < 2:
        return None
    tot_signed = sum(x[2]["signed"] for x in spend_days)
    if tot_signed < 8:
        return None
    if zero_days:
        nk = sum(z["kept"] for z in zero_days) / len(zero_days)
        nr = sum(z["refund"] for z in zero_days) / len(zero_days)
        hair = _PARTNER_HAIRCUT
    else:
        nk = nr = 0.0
        hair = 0.70
    max_od = max(x[0] for x in spend_days)
    sp = kept = refund = 0.0
    for od, s, cnt in spend_days:
        w = 0.85 ** max(0, max_od - od)
        sp += w * s
        kept += w * max(0.0, cnt["kept"] - nk)
        refund += w * max(0.0, cnt["refund"] - nr)
    contrib = kept * _MARGIN[sku] - refund * _COST[sku]
    if sp <= 0:
        return None
    return contrib * _new_share(agg, sku) / sp * hair


def _arm_score(agg, eff_sku, sku, channel):
    if channel == "opt_in":
        return _optin_eff(agg, sku)
    base = eff_sku.get(sku)
    if base is None:
        return None
    return base * _channel_factor(agg, sku, channel)


def _target_bps(ratio, score, channel, attempts=0, active=0, zero=0):
    if channel == "opt_in" or score is None:
        return 0  # probe: guarantee delivery to obtain measurement
    if attempts >= 2 and (active == 0 or zero >= 3):
        return 0  # repeated zero delivery: drop floor to try to get delivery
    breakeven = 10000.0 / max(ratio, 0.05)
    if score >= 1.4:
        t = breakeven * 0.90
    elif score >= 1.15:
        t = breakeven * 0.95
    elif score >= 0.95:
        t = breakeven * 1.10
    else:
        t = breakeven * 1.25
    return int(max(0, min(40000, round(t))))


def _one(a, b, ratios):
    return {"id": a["pid"], "sku": a["sku"], "channel": a["channel"],
            "asset_id": a["asset"], "objective": "new_customer",
            "budget_fen": int(b),
            "target_net_roas_bps": _target_bps(ratios[a["sku"]], a["score"],
                                               a["channel"], a.get("attempts", 0),
                                               a.get("active", 0), a.get("zero", 0))}


def _decide(obs):
    day = _i(obs.get("round"), 1)
    if day > 28:
        return {}  # settlement days: no new operations
    remaining = _i(obs.get("budget_remaining_fen"), 0)
    if remaining < 100000:
        return {}
    reports = obs.get("reports") or []
    assets = obs.get("asset_catalog") or {}
    board = obs.get("partner_board") or {}
    agg = _aggregate(reports)
    ratios = _ratios(agg)
    eff_sku, matched = _feed_intent_eff(agg, ratios)
    n_mat = len(agg["matured_days"])

    arms = []
    for pid, sku, channel, asset in _BASE_SLOTS:
        cand_sku, cand_asset = sku, asset
        if sku == "premium":
            sc = _arm_score(agg, eff_sku, "premium", channel)
            prem_att = agg["attempts"].get(("premium", channel), 0)
            tr_att = agg["attempts"].get(("travel", channel), 0)
            tr_sc = _arm_score(agg, eff_sku, "travel", channel)
            bad = (sc is not None and sc < 0.80) or (sc is None and prem_att >= 5)
            if bad and (tr_att == 0 or (tr_sc is not None and sc is not None and tr_sc > sc)):
                ta = _TRAVEL_ASSET[channel]
                if ta in assets:
                    cand_sku, cand_asset = "travel", ta
        if cand_asset not in assets:
            continue
        if (assets.get(cand_asset) or {}).get("sku", cand_sku) != cand_sku:
            continue
        # pause opt_in on day 3 to observe a natural-order baseline
        if channel == "opt_in" and day == 3:
            continue
        score = _arm_score(agg, eff_sku, cand_sku, channel)
        arms.append(dict(pid=pid, sku=cand_sku, channel=channel,
                         asset=cand_asset, score=score,
                         attempts=agg["attempts"].get((cand_sku, channel), 0),
                         active=agg["active"].get((cand_sku, channel), 0),
                         zero=agg["zero"].get((cand_sku, channel), 0)))

    scored = [a for a in arms if a["score"] is not None]
    best = max((a["score"] for a in scored), default=None)
    if n_mat >= 6 and day >= 10 and (best is None or best < 0.90):
        if day % 4 != 0 or not scored:
            return {}
        a = max(scored, key=lambda x: x["score"])
        b = min(_PROBE_FEN // 2, remaining)
        if a["channel"] == "opt_in":
            pb = board.get(a["sku"]) or {}
            cap = _i(pb.get("capacity_estimate")) * _i(pb.get("contact_price_fen"))
            b = min(b, cap) if cap > 0 else 0
        if b <= 0:
            return {}
        return {"campaigns": [_one(a, b, ratios)]}

    raw = []
    for a in arms:
        sku, channel, score = a["sku"], a["channel"], a["score"]
        if score is None and a["attempts"] >= 8:
            continue  # hopeless arm: stop probing
        if channel == "opt_in":
            pb = board.get(sku) or {}
            cap = _i(pb.get("capacity_estimate")) * _i(pb.get("contact_price_fen"))
            if cap <= 0:
                continue
            resp = _i(pb.get("respondents"))
            fit = (_i(pb.get("need_fit")) / resp) if resp > 0 else 0.5
            if score is None or a["attempts"] < 2:
                b = min(cap, _OPTIN_PROBE_FEN)
                if fit < 0.30:
                    b //= 2
            elif score < 0.90:
                continue
            elif score < 1.0:
                b = int(min(cap, _OPTIN_PROBE_FEN) * 1.5)
            else:
                b = min(cap, _OPTIN_CAP_FEN)
                if fit < 0.30:
                    b = int(b * 0.6)
        else:
            if score is None or a["attempts"] < 3:
                b = _PROBE_FEN
            elif score < 0.90:
                continue
            elif score < 1.0:
                if a["attempts"] >= 8:
                    continue
                b = int(_PROBE_FEN * 1.5)
            else:
                mult = max(0.5, min(8.0, (score - 0.85) * 5.0))
                if n_mat < 2:
                    mult = min(mult, 2.0)
                b = int(min(_ARM_CAP_FEN, _BASE_UNIT_FEN * mult))
        if b > 0:
            raw.append((a, b))

    days_left = max(1, 29 - day)
    pace = remaining / days_left
    conf = min(1.8, 0.5 + 0.18 * n_mat)
    envelope = min(remaining, max(2500000, pace * conf), 30000000)
    if day <= 5:
        envelope = min(envelope, 6000000)
    total = sum(b for _, b in raw)
    if total > envelope and total > 0:
        k = envelope / total
        raw = [(a, max(1, int(b * k))) for a, b in raw]

    campaigns = []
    for a, b in raw:
        b = int(min(b, remaining))
        if b <= 0:
            continue
        remaining -= b
        campaigns.append(_one(a, b, ratios))
    if not campaigns:
        return {}
    return {"campaigns": campaigns}


def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        return {}
