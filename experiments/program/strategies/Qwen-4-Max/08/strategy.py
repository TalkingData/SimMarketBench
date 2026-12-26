"""Adaptive content-operations policy for the L1 launch workbench.

Only the Python standard library is used.  All state lives in process memory
and is rebuilt whenever a fresh business record (day 1) arrives.
"""

import math
from collections import defaultdict

SCENES = ("storage", "quiet", "pet", "upkeep")
CHANNELS = ("notes", "video", "search")
BASE_FEE = {"notes": 4100, "video": 5200, "search": 1600}
PROD_COST = {"demo": 4200, "bench": 7900, "diary": 7500}
PROD_SHIFT = {"demo": 1, "bench": 2, "diary": 2}
PROD_LEAD = {"demo": 2, "bench": 4, "diary": 5}
RESEARCH_FEE = 2200
LAST_DAY = 28
TAIL = {"notes": 1.10, "video": 1.0, "search": 1.0}
DEF_REF = {"notes": 1200.0, "video": 1500.0, "search": 1000.0}
IDCHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")

_AFF_RAW = {
    "storage": {"demo": 1.25, "bench": 0.85, "diary": 0.90},
    "quiet": {"demo": 0.80, "bench": 1.35, "diary": 1.05},
    "pet": {"demo": 1.00, "bench": 1.10, "diary": 1.10},
    "upkeep": {"demo": 0.90, "bench": 0.95, "diary": 1.25},
}
AFF = {}
for _s, _d in _AFF_RAW.items():
    _m = sum(_d.values()) / 3.0
    AFF[_s] = dict((_k, _v / _m) for _k, _v in _d.items())


def _clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def _phi(z):
    return math.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)


def _Phi(z):
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _mean(xs):
    return sum(xs) / float(len(xs)) if xs else 0.0


def _new_state():
    return {
        "day": 0, "balance": 0, "stock": 0, "load": 0,
        "assets": {}, "market": {}, "media": {}, "comp": {}, "cat": {},
        "retail": {}, "maturity": {},
        "receipts": [], "seen": set(),
        "pubs": [], "nv_days": defaultdict(list), "bid_log": {},
        "produced": [], "produced_ids": set(), "produced_evs": set(),
        "research_reports": [], "research_seen": set(),
        "research_pending": False, "pending_scene": None, "n_research": 0,
        "chan_base": {"notes": 32.0, "video": 42.0, "search": 22.0},
        "chan_prior": {"notes": 32.0, "video": 42.0, "search": 22.0},
        "ev_mult": {"demo": 1.0, "bench": 1.15, "diary": 1.10},
        "scene_mult": dict((s, 1.0) for s in SCENES),
        "intent_mult": dict((s, 1.0) for s in SCENES),
        "proof": {},
        "lost_frac": {"notes": 0.5, "video": 0.5, "search": 0.0},
        "fatigue": 0.06, "kappa": 0.55, "refund_rate": 0.18,
        "mu": 1.0, "sigma": 0.28, "first_price": False,
        "spend": 0.0, "fixed": 0.0, "lift": 0.0, "roi": 1.0, "cal_days": 0,
        "combo_n": defaultdict(int), "last_ref": {},
    }


_S = None


def _ref(c, day):
    st = _S
    m = st["media"].get(day, {}).get(c, {})
    v = m.get("reference_yuan")
    if isinstance(v, (int, float)) and v > 0:
        st["last_ref"][c] = float(v)
        return float(v)
    return float(st["last_ref"].get(c, DEF_REF[c]))


def _cat(day):
    st = _S
    best = 100.0
    bd = -1
    for d, v in st["cat"].items():
        if d <= day and d > bd:
            bd = d
            best = float(v)
    return best


def _demand_norm(s, day):
    st = _S
    m = st["market"].get(day, {}).get(s, {})
    ssi = float(m.get("shopping_search_index", 100) or 100)
    conv = float(m.get("conversation_index", 100) or 100)
    idx = 0.6 * ssi + 0.4 * conv
    return (0.45 + 0.55 * idx / 100.0) * (0.6 + 0.4 * _cat(day) / 100.0)


def _scene_demand(s, day):
    st = _S
    comp = st["comp"].get(day, {}).get(s, {})
    sp = float(comp.get("substitute_price_yuan", 699) or 699)
    rc = float(comp.get("repeated_claims", 100) or 100)
    price = _clamp((max(200.0, sp) / 699.0) ** 0.6, 0.55, 1.6)
    sat = (100.0 / max(40.0, rc)) ** 0.35
    m = st["market"].get(day, {}).get(s, {})
    ssi = float(m.get("shopping_search_index", 100) or 100)
    conv = float(m.get("conversation_index", 100) or 100)
    return (0.6 * ssi + 0.4 * conv) * price * sat * st["intent_mult"].get(s, 1.0)


def _aff(s, ev):
    st = _S
    base = AFF[s][ev]
    p = st["proof"].get(s, 0.5)
    if ev == "demo":
        return base * (1.25 - 0.5 * p)
    return base * (0.75 + 0.5 * p)


def _norm(scene, c, day, uses, with_fat=True):
    st = _S
    med = st["media"].get(day, {}).get(c, {})
    di = float(med.get("delivery_index", 100) or 100) / 100.0
    di = _clamp(di, 0.4, 2.2)
    comp = st["comp"].get(day, {}).get(scene, {})
    sp = float(comp.get("substitute_price_yuan", 699) or 699)
    rc = float(comp.get("repeated_claims", 100) or 100)
    price = _clamp((max(200.0, sp) / 699.0) ** 0.6, 0.55, 1.6)
    sat = (100.0 / max(40.0, rc)) ** 0.35
    v = _demand_norm(scene, day) * di * price * sat
    if with_fat:
        v *= 1.0 / (1.0 + st["fatigue"] * max(0, uses))
    return max(0.05, v)


def _uses_at(aid, day):
    st = _S
    n = 0
    for (d, i, c, b) in st["pubs"]:
        if i == aid and d < day:
            n += 1
    return n


def _pred_attr(scene, ev, c, uses, day):
    st = _S
    return (st["chan_base"][c] * st["ev_mult"][ev] * _aff(scene, ev)
            * st["scene_mult"][scene] * st["intent_mult"].get(scene, 1.0)
            * _norm(scene, c, day, uses))


def _V():
    r = _S["refund_rate"]
    return 313.0 * (1.0 - r) - 65.0 * r


def _valid_id(a):
    if not isinstance(a, str) or not (1 <= len(a) <= 24):
        return False
    if any(ch not in IDCHARS for ch in a):
        return False
    return any(ch.isalnum() for ch in a)


def _search_ok(aid, day, a):
    st = _S
    days = st["nv_days"].get(aid, [])
    win = any(day - 10 <= d <= day - 1 for d in days)
    return bool(win and a.get("search_ready", False))


def _ingest(obs):
    st = _S
    day = int(obs.get("day") or obs.get("round") or 1)
    st["day"] = day
    st["balance"] = int(obs.get("remaining_yuan", 0) or 0)
    st["stock"] = int(obs.get("stock_units", 0) or 0)
    st["load"] = int(obs.get("production_load", 0) or 0)
    st["assets"] = obs.get("assets") or {}
    st["market"][day] = obs.get("market") or {}
    st["media"][day] = obs.get("media") or {}
    st["comp"][day] = obs.get("competitor") or {}
    cc = obs.get("category_cycle")
    if isinstance(cc, dict) and cc.get("index") is not None:
        st["cat"][day] = cc.get("index")
    for r in obs.get("post_reports") or []:
        key = (r.get("id"), r.get("channel"), r.get("post_day"))
        if key in st["seen"]:
            continue
        st["seen"].add(key)
        st["receipts"].append(dict(r))
        if r.get("channel") in ("notes", "video"):
            pd0 = int(r.get("post_day", 0) or 0)
            if pd0 and pd0 not in st["nv_days"][r.get("id")]:
                st["nv_days"][r.get("id")].append(pd0)
        st["spend"] += float(r.get("paid_yuan", 0) or 0)
        st["combo_n"][(r.get("channel"), r.get("scene"))] += 1
    for row in obs.get("retail") or []:
        d = row.get("day")
        if d is not None:
            st["retail"][int(d)] = row
    rm = obs.get("retail_maturity")
    if isinstance(rm, dict) and rm.get("order_day") is not None:
        st["maturity"][int(rm["order_day"])] = rm
    rs = obs.get("research")
    if isinstance(rs, dict) and rs.get("field_day") not in st["research_seen"]:
        st["research_seen"].add(rs.get("field_day"))
        st["research_reports"].append(rs)
    st["research_pending"] = bool(obs.get("research_pending"))
    if not st["research_pending"]:
        st["pending_scene"] = None

EV_PRIOR = {"demo": 1.0, "bench": 1.15, "diary": 1.10}


def _attr_map(offset):
    st = _S
    A = defaultdict(float)
    for r in st["receipts"]:
        a = r.get("attributed_orders", 0) or 0
        if a <= 0:
            continue
        p = int(r.get("post_day", 0) or 0)
        s = r.get("scene")
        if s not in SCENES:
            continue
        A[(s, p + offset)] += 0.5 * a
        A[(s, p + offset + 1)] += 0.5 * a
    return A


def _scene_y(d, s):
    row = _S["retail"].get(d, {})
    so = row.get("scene_orders") or {}
    return float(so.get(s, 0) or 0)


def _fit_kappa():
    st = _S
    days = sorted(d for d in st["retail"] if d < st["day"])
    if len(days) < 4:
        return
    bprior = {}
    for s in SCENES:
        num = den = 0.0
        for d in days[:3]:
            x = _demand_norm(s, d)
            num += _scene_y(d, s) * x
            den += x * x
        bprior[s] = max(0.5, num / den) if den > 1e-6 else 8.0
    best = None
    for offset in (0, 1):
        A = _attr_map(offset)
        b = dict(bprior)
        kappa = st["kappa"]
        for _ in range(22):
            num = den = 0.0
            for d in days:
                for s in SCENES:
                    a = A.get((s, d), 0.0)
                    if a <= 0:
                        continue
                    x = _demand_norm(s, d)
                    num += a * (_scene_y(d, s) - b[s] * x)
                    den += a * a
            kappa = _clamp((num + 0.55 * 40.0) / (den + 40.0), 0.03, 2.5)
            for s in SCENES:
                num = den = 0.0
                for d in days:
                    x = _demand_norm(s, d)
                    a = A.get((s, d), 0.0)
                    num += x * (_scene_y(d, s) - kappa * a)
                    den += x * x
                b[s] = max(0.3, (num + bprior[s] * 3.0) / (den + 3.0))
        sse = 0.0
        for d in days:
            for s in SCENES:
                x = _demand_norm(s, d)
                a = A.get((s, d), 0.0)
                e = _scene_y(d, s) - b[s] * x - kappa * a
                sse += e * e
        if best is None or sse < best[0]:
            best = (sse, kappa, offset, b)
    if best:
        st["kappa"] = 0.5 * st["kappa"] + 0.5 * best[1]
        st["kappa"] = _clamp(st["kappa"], 0.03, 2.5)
        st["win_off"] = best[2]
        st["base_s"] = best[3]
        st["cal_days"] = len(days)


def _fit_response():
    st = _S
    rows = []
    for r in st["receipts"]:
        c = r.get("channel")
        s = r.get("scene")
        if c not in CHANNELS or s not in SCENES:
            continue
        aid = r.get("id")
        a = st["assets"].get(aid, {})
        ev = a.get("evidence", "demo")
        if ev not in PROD_COST:
            ev = "demo"
        pd = int(r.get("post_day", 0) or 0)
        uses = _uses_at(aid, pd)
        nm = _norm(s, c, pd, uses)
        rows.append((r, c, s, ev, nm, uses))
    pw = 8.0
    for _ in range(4):
        for c in CHANNELS:
            num = pw * st["chan_prior"][c]
            den = pw
            for (r, cc, s, ev, nm, u) in rows:
                if cc != c or not r.get("won"):
                    continue
                a = float(r.get("attributed_orders", 0) or 0)
                if a <= 0 or nm <= 0:
                    continue
                denom = st["ev_mult"][ev] * _aff(s, ev) * st["scene_mult"][s] * nm
                if denom > 1e-6:
                    num += a / denom
                    den += 1.0
            st["chan_base"][c] = _clamp(num / den, 2.0, 400.0)
        for ev in PROD_COST:
            num = pw * EV_PRIOR[ev]
            den = pw
            for (r, c, s, e, nm, u) in rows:
                if e != ev or not r.get("won"):
                    continue
                a = float(r.get("attributed_orders", 0) or 0)
                if a <= 0 or nm <= 0:
                    continue
                denom = st["chan_base"][c] * _aff(s, e) * st["scene_mult"][s] * nm
                if denom > 1e-6:
                    num += a / denom
                    den += 1.0
            st["ev_mult"][ev] = _clamp(num / den, 0.3, 3.0)
        for s in SCENES:
            num = pw * 1.0
            den = pw
            for (r, c, ss, ev, nm, u) in rows:
                if ss != s or not r.get("won"):
                    continue
                a = float(r.get("attributed_orders", 0) or 0)
                if a <= 0 or nm <= 0:
                    continue
                denom = st["chan_base"][c] * st["ev_mult"][ev] * _aff(s, ev) * nm
                if denom > 1e-6:
                    num += a / denom
                    den += 1.0
            st["scene_mult"][s] = _clamp(num / den, 0.3, 3.0)
    for c in ("notes", "video"):
        num = 4.0 * 0.5
        den = 4.0
        for (r, cc, s, ev, nm, u) in rows:
            if cc != c or r.get("won"):
                continue
            pred = _pred_attr(s, ev, c, u, int(r.get("post_day", 0) or 0))
            if pred > 1e-6:
                num += float(r.get("attributed_orders", 0) or 0) / pred
                den += 1.0
        st["lost_frac"][c] = _clamp(num / den, 0.1, 0.9)


def _fit_auction():
    st = _S
    if "auct" not in st:
        st["auct"] = dict((c, {"m": 0.0, "s": 0.3, "fp": False}) for c in CHANNELS)
    data = dict((c, {"win": [], "lose": []}) for c in CHANNELS)
    for r in st["receipts"]:
        c = r.get("channel")
        if c not in CHANNELS:
            continue
        key = (r.get("id"), c, r.get("post_day"))
        bl = st["bid_log"].get(key)
        if not bl:
            continue
        bid, ref = bl
        if bid <= 0 or ref <= 0:
            continue
        base = BASE_FEE[c]
        paid = float(r.get("paid_yuan", 0) or 0)
        clear = max(0.0, paid - base)
        if r.get("won"):
            data[c]["win"].append((bid, ref, clear))
        else:
            data[c]["lose"].append((bid, ref))
    for c in CHANNELS:
        wins = data[c]["win"]
        loses = data[c]["lose"]
        if len(wins) + len(loses) < 3:
            continue
        fp_frac = 0.0
        if wins:
            fp_frac = sum(1 for (b, rf, cl) in wins if cl >= 0.97 * b) / float(len(wins))
        fp = fp_frac > 0.7 and len(wins) >= 4
        best = None
        for m in (-0.4, -0.2, 0.0, 0.2):
            for s in (0.15, 0.25, 0.35, 0.5):
                ll = 2.0 * math.exp(-((m / 0.3) ** 2 + ((s - 0.3) / 0.2) ** 2))
                for (b, rf, cl) in wins:
                    z = (math.log(max(1.0, b) / rf) - m) / s
                    if fp:
                        ll += math.log(max(1e-9, _Phi(z)))
                    else:
                        if cl <= 0 or cl > b * 1.02:
                            ll -= 2.0
                            continue
                        lc = math.log(cl / rf)
                        pdf = _phi((lc - m) / s) / (s * cl / rf)
                        ll += math.log(max(1e-12, pdf / rf))
                for (b, rf) in loses:
                    z = (math.log(max(1.0, b) / rf) - m) / s
                    ll += math.log(max(1e-9, 1.0 - _Phi(z)))
                if best is None or ll > best[0]:
                    best = (ll, m, s)
        if best:
            st["auct"][c] = {"m": best[1], "s": best[2], "fp": fp}


def _learn():
    st = _S
    to = tr = 0
    for m in st["maturity"].values():
        to += int(m.get("orders", 0) or 0)
        tr += int(m.get("refunds", 0) or 0)
    if to > 0:
        st["refund_rate"] = _clamp((tr + 0.18 * 150.0) / (to + 150.0), 0.02, 0.6)
    intents = {}
    for rep in st["research_reports"]:
        s = rep.get("scene")
        if s not in SCENES:
            continue
        n = float(rep.get("sample", 120) or 120)
        it = float(rep.get("near_term_intent", 0) or 0)
        pv = float(rep.get("wants_verifiable_proof", 0) or 0)
        intents[s] = it / max(1.0, n)
        pr = pv / max(1.0, it)
        if pr > 1.0:
            pr = pv / max(1.0, n)
        st["proof"][s] = _clamp(pr, 0.05, 0.95)
    if intents:
        avg = _mean(list(intents.values())) or 0.25
        for s, v in intents.items():
            st["intent_mult"][s] = _clamp(v / max(0.05, avg), 0.6, 1.6)
    try:
        _fit_response()
    except Exception:
        pass
    try:
        _fit_auction()
    except Exception:
        pass
    try:
        _fit_kappa()
    except Exception:
        pass


def _stock_factor():
    st = _S
    day = st["day"]
    stock = st["stock"] + (1350 if day < 15 else 0)
    base = st.get("base_s")
    if base:
        rate = sum(base.get(s, 8.0) for s in SCENES)
    else:
        rate = 50.0
    rate = _clamp(rate, 10.0, 200.0)
    baseline_left = rate * max(0, 36 - day)
    headroom = stock - baseline_left
    if headroom <= 60:
        return 0.05
    if headroom >= 500:
        return 1.0
    return 0.05 + 0.95 * (headroom - 60) / 440.0


def _auction(c):
    a = _S.get("auct", {}).get(c)
    return a if a else {"m": 0.0, "s": 0.3, "fp": False}


def _win_prob(c, bid, ref):
    if bid <= 0:
        return 0.0
    a = _auction(c)
    z = (math.log(max(1.0, bid) / max(1.0, ref)) - a["m"]) / a["s"]
    return _clamp(_Phi(z), 0.0, 1.0)


def _clear_exp(c, bid, ref):
    if bid <= 0:
        return 0.0
    a = _auction(c)
    if a["fp"]:
        return bid * _win_prob(c, bid, ref)
    m, s = a["m"], a["s"]
    lb = math.log(max(1.0, bid) / max(1.0, ref))
    mean = ref * math.exp(m + 0.5 * s * s)
    return mean * _Phi((lb - m - s * s) / s)


def _boost(c, bid, ref):
    if bid <= 0:
        return 1.0
    a = _auction(c)
    x = math.log(max(1.0, bid) / max(1.0, ref)) - a["m"]
    return 1.0 + _clamp(0.08 * max(0.0, x), 0.0, 0.2)


def _ev_at(scene, ev, c, uses, day, sat, bid, hair=1.0):
    st = _S
    ref = _ref(c, day)
    pred = _pred_attr(scene, ev, c, uses, day) * sat * hair
    V = _V() * st.get("stock_factor", 1.0) * TAIL[c]
    pw = _win_prob(c, bid, ref)
    ec = _clear_exp(c, bid, ref)
    boost = _boost(c, bid, ref)
    lf = st["lost_frac"].get(c, 0.0)
    net = (pw * boost + (1.0 - pw) * lf) * pred * st["kappa"] * V - BASE_FEE[c] - ec
    return {"bid": bid, "net": net, "pw": pw, "ec": ec, "pred": pred,
            "reserve": BASE_FEE[c] + bid, "expc": BASE_FEE[c] + ec}


def _ev_bid(scene, ev, c, uses, day, sat, hair=1.0):
    ref = _ref(c, day)
    best = None
    cand = [0]
    for mult in (0.55, 0.75, 0.95, 1.15, 1.4, 1.7, 2.1, 2.6):
        cand.append(max(1, int(round(ref * mult))))
    for b in sorted(set(cand)):
        if c == "search" and b <= 0:
            continue
        r = _ev_at(scene, ev, c, uses, day, sat, b, hair)
        if best is None or r["net"] > best["net"]:
            best = r
    if best is None:
        best = _ev_at(scene, ev, c, uses, day, sat, 1 if c == "search" else 0, hair)
    return best


def _scene_demand(s, day):
    st = _S
    comp = st["comp"].get(day, {}).get(s, {})
    sp = float(comp.get("substitute_price_yuan", 699) or 699)
    rc = float(comp.get("repeated_claims", 100) or 100)
    price = _clamp((max(200.0, sp) / 699.0) ** 0.6, 0.55, 1.6)
    sat = (100.0 / max(40.0, rc)) ** 0.35
    m = st["market"].get(day, {}).get(s, {})
    ssi = float(m.get("shopping_search_index", 100) or 100)
    conv = float(m.get("conversation_index", 100) or 100)
    return (0.6 * ssi + 0.4 * conv) * price * sat * st["intent_mult"].get(s, 1.0)


def _plan_research(balance, mode):
    st = _S
    day = st["day"]
    if st["research_pending"] or day > 22 or st["n_research"] >= 2:
        return None
    if mode != "good":
        return None
    n_info = sum(1 for r in st["receipts"]
                 if not (r.get("channel") == "search" and not r.get("won")))
    if n_info < 4:
        return None
    if balance < RESEARCH_FEE + 8000:
        return None
    done = set(r.get("scene") for r in st["research_reports"])
    if st["pending_scene"]:
        done.add(st["pending_scene"])
    cand = [s for s in SCENES if s not in done]
    if not cand:
        return None
    cand.sort(key=lambda s: -_scene_demand(s, day))
    return cand[0]


def _prod_value(scene, ev, day):
    lead = PROD_LEAD[ev]
    ready = day + lead
    if ready > 26:
        return -1e9
    n_uses = _clamp((27 - ready) * 0.45, 1.0, 6.0)
    total = 0.0
    for k in range(int(math.ceil(n_uses))):
        best = -1e9
        for c in CHANNELS:
            if c == "search" and k == 0:
                continue
            r = _ev_bid(scene, ev, c, k, min(ready + k, 28), 1.0)
            if r["net"] > best:
                best = r["net"]
        total += max(0.0, best) * 0.8
    return total - PROD_COST[ev]


def _plan_production(balance, mode):
    st = _S
    day = st["day"]
    if day > 24 or mode == "bad":
        return None
    cap = 2 - st["load"]
    if cap <= 0:
        return None
    assets = st["assets"]
    n_rec = len(st["receipts"])
    if mode == "explore":
        if len(assets) >= 1 or day > 3:
            return None
    else:
        if len(assets) >= 8:
            return None
        if mode == "neutral" and day > 14:
            return None
    if balance < 20000:
        return None
    scene_cnt = dict((s, 0) for s in SCENES)
    ev_cnt = dict((e, 0) for e in PROD_COST)
    for a in assets.values():
        if a.get("scene") in scene_cnt:
            scene_cnt[a["scene"]] += 1
        if a.get("evidence") in ev_cnt:
            ev_cnt[a["evidence"]] += 1
    best = None
    for s in SCENES:
        if scene_cnt[s] >= 3:
            continue
        for ev in ("demo", "bench", "diary"):
            if PROD_SHIFT[ev] > cap or day + PROD_LEAD[ev] > 26:
                continue
            if mode == "explore" and ev != "demo":
                continue
            if PROD_COST[ev] + 6000 > balance:
                continue
            v = _prod_value(s, ev, day)
            if scene_cnt[s] == 0:
                v += 2000.0 if mode == "explore" else 1200.0
            if ev_cnt[ev] == 0 and mode != "explore":
                v += 800.0
            if best is None or v > best[0]:
                best = (v, s, ev)
    if best is None:
        return None
    v, s, ev = best
    if mode == "explore":
        need = -2500.0 if scene_cnt[s] == 0 else 1500.0
    elif mode == "neutral":
        need = 4000.0
    else:
        need = 1200.0
    if v < need:
        return None
    aid = "m%02d_%s_%s" % (day, s[:2], ev[:2])
    aid = aid[:24]
    while aid in assets or aid in st["produced_ids"]:
        aid += "x"
    return {"id": aid, "scene": s, "evidence": ev}


def _sat_factor(c, scene):
    n = _S["combo_n"].get((c, scene), 0)
    return 1.0 / (1.0 + 0.02 * n)


def _plan_publish(balance, budget, mode):
    st = _S
    day = st["day"]
    n_info0 = sum(1 for r in st["receipts"]
                  if not (r.get("channel") == "search" and not r.get("won")))
    hair = 0.6 + 0.4 * min(1.0, n_info0 / 8.0)
    if mode == "explore":
        if len(st["pubs"]) >= 4:
            return []
        max_items, thr = 1, -2600.0
    elif mode == "good":
        max_items, thr = 4, 0.0
    elif mode == "neutral":
        max_items, thr = 2, 500.0
    elif mode == "probe":
        max_items, thr = 1, -1000.0
    else:
        return []
    cands = []
    n_rec_c = dict((c, 0) for c in CHANNELS)
    for r in st["receipts"]:
        if r.get("channel") in n_rec_c:
            n_rec_c[r["channel"]] += 1
    for aid, a in st["assets"].items():
        if not _valid_id(aid):
            continue
        if int(a.get("ready_day", 99) or 99) > day:
            continue
        s = a.get("scene")
        ev = a.get("evidence")
        if s not in SCENES or ev not in PROD_COST:
            continue
        uses = max(int(a.get("uses", 0) or 0), _uses_at(aid, day))
        for c in CHANNELS:
            if c == "search" and not _search_ok(aid, day, a):
                continue
            sat = _sat_factor(c, s)
            r = _ev_bid(s, ev, c, uses, day, sat, hair)
            bid, net = r["bid"], r["net"]
            if mode == "explore":
                order = ("notes", "search", "video", "notes")
                want = order[min(len(st["pubs"]), 3)]
                if c != want:
                    continue
                ref = _ref(c, day)
                jb = max(1, int(round(ref * (1.5 if c == "search" else 1.3))))
                rj = _ev_at(s, ev, c, uses, day, sat, jb, hair)
                if rj["net"] > -2600.0:
                    bid, net, r = jb, rj["net"], rj
            bonus = 0.0
            if mode == "explore":
                bonus = 1200.0 / (1.0 + n_rec_c[c]) + 700.0 / (1.0 + st["combo_n"].get((c, s), 0))
            score = net + bonus
            if score <= thr:
                continue
            if r["reserve"] > balance:
                continue
            cands.append({"score": score, "id": aid, "channel": c, "bid": bid,
                          "reserve": r["reserve"], "expc": r["expc"]})
    if mode == "good":
        for cd in cands:
            cd["score"] = cd["score"] / max(800.0, cd["expc"]) * 1000.0
    cands.sort(key=lambda x: -x["score"])
    out = []
    used = set()
    res_cum = 0
    exp_cum = 0.0
    for cd in cands:
        if len(out) >= max_items:
            break
        if cd["id"] in used:
            continue
        if res_cum + cd["reserve"] > balance:
            continue
        if out and exp_cum + cd["expc"] > budget:
            continue
        used.add(cd["id"])
        res_cum += cd["reserve"]
        exp_cum += cd["expc"]
        out.append({"id": cd["id"], "channel": cd["channel"], "bid_yuan": int(cd["bid"])})
    return out


def _sanitize(action, obs):
    st = _S
    day = st["day"]
    bal = st["balance"]
    out = {}
    total = 0
    prod = action.get("produce")
    if isinstance(prod, dict):
        pid = prod.get("id")
        sc = prod.get("scene")
        ev = prod.get("evidence")
        ok = (_valid_id(pid) and sc in SCENES and ev in PROD_COST
              and pid not in st["assets"] and pid not in st["produced_ids"]
              and day + PROD_LEAD[ev] <= LAST_DAY
              and st["load"] + PROD_SHIFT[ev] <= 2
              and day <= LAST_DAY)
        if ok and total + PROD_COST[ev] <= bal:
            out["produce"] = {"id": pid, "scene": sc, "evidence": ev}
            total += PROD_COST[ev]
    rs = action.get("research")
    if isinstance(rs, str) and rs in SCENES:
        if (not st["research_pending"] and day <= 25
                and total + RESEARCH_FEE <= bal):
            out["research"] = rs
            total += RESEARCH_FEE
    pubs = action.get("publish")
    if isinstance(pubs, list):
        seen = set()
        clean = []
        for p in pubs:
            if not isinstance(p, dict):
                continue
            aid = p.get("id")
            c = p.get("channel")
            b = p.get("bid_yuan")
            if not _valid_id(aid) or aid in seen or c not in CHANNELS:
                continue
            if not isinstance(b, int) or isinstance(b, bool) or b < 0:
                continue
            a = st["assets"].get(aid)
            if not isinstance(a, dict):
                continue
            if int(a.get("ready_day", 99) or 99) > day:
                continue
            if c == "search":
                if b < 1 or not _search_ok(aid, day, a):
                    continue
            reserve = BASE_FEE[c] + b
            if total + reserve > bal:
                continue
            seen.add(aid)
            clean.append({"id": aid, "channel": c, "bid_yuan": int(b)})
            total += reserve
        if clean:
            out["publish"] = clean
    return out


def _log_action(action):
    st = _S
    day = st["day"]
    prod = action.get("produce")
    if prod:
        st["produced"].append(dict(prod))
        st["produced_ids"].add(prod["id"])
        st["produced_evs"].add(prod["evidence"])
        st["fixed"] += PROD_COST[prod["evidence"]]
    if action.get("research"):
        st["pending_scene"] = action["research"]
        st["n_research"] += 1
        st["fixed"] += RESEARCH_FEE
    for p in action.get("publish", []):
        aid, c, b = p["id"], p["channel"], p["bid_yuan"]
        st["pubs"].append((day, aid, c, b))
        st["bid_log"][(aid, c, day)] = (b, _ref(c, day))
        if c in ("notes", "video"):
            st["nv_days"][aid].append(day)


def _recent_roi():
    st = _S
    day = st["day"]
    num = den = 0.0
    n = 0
    for r in st["receipts"]:
        pd = int(r.get("post_day", 0) or 0)
        if pd < day - 11 or pd > day - 3:
            continue
        if r.get("channel") == "search" and not r.get("won"):
            continue
        a = float(r.get("attributed_orders", 0) or 0)
        paid = float(r.get("paid_yuan", 0) or 0)
        num += a * st["kappa"] * _V()
        den += paid
        n += 1
    if den < 4000 or n < 2:
        return None
    return num / den


def decide(observation):
    global _S
    try:
        obs = observation if isinstance(observation, dict) else {}
        day = int(obs.get("day") or obs.get("round") or 1)
        if _S is None or day == 1 or day <= _S["day"]:
            _S = _new_state()
        _ingest(obs)
        st = _S
        if day > LAST_DAY:
            return {}
        try:
            _learn()
        except Exception:
            pass
        st["stock_factor"] = _stock_factor()
        roi_r = _recent_roi()
        tot_attr = sum(float(r.get("attributed_orders", 0) or 0) for r in st["receipts"])
        if st["spend"] > 500:
            st["roi"] = (st["kappa"] * tot_attr * _V()) / st["spend"]
        n_rec = len(st["receipts"])
        n_info = sum(1 for r in st["receipts"]
                     if not (r.get("channel") == "search" and not r.get("won")))
        committed = st["spend"] + st["fixed"]
        roi_all = st["roi"] if st["spend"] > 500 else None
        stop_thr = 0.8 if n_info >= 4 else 0.5
        good_thr = 1.15 if n_info >= 4 else 1.35
        if n_info >= 2 or committed > 20000 or len(st["pubs"]) >= 4:
            if roi_r is not None and roi_r < stop_thr:
                mode = "bad"
            elif roi_all is not None and roi_all < 0.65 and n_rec >= 10:
                mode = "bad"
            elif roi_r is not None and roi_r > good_thr:
                mode = "good"
            elif roi_r is not None:
                mode = "neutral"
            elif roi_all is not None:
                mode = "good" if roi_all > 1.2 else ("bad" if roi_all < 0.7 else "neutral")
            else:
                mode = "neutral"
        else:
            mode = "explore"
        plan_mode = mode
        if mode == "bad":
            dm = _mean([_demand_norm(x, day) for x in SCENES])
            if "stop_demand" not in st:
                st["stop_demand"] = max(0.2, dm)
            if (day - st.get("last_probe", -9) >= 8
                    and st.get("n_probe", 0) < 2
                    and dm >= 1.25 * st["stop_demand"] and day <= 26):
                plan_mode = "probe"
                st["last_probe"] = day
                st["n_probe"] = st.get("n_probe", 0) + 1
        remaining = float(st["balance"])
        days_left = max(1, LAST_DAY + 1 - day)
        if mode == "good":
            pace = 2.6
        elif mode == "neutral":
            pace = 1.3
        elif mode == "bad":
            pace = 0.5
        else:
            pace = 1.5
        daily = remaining * (pace / days_left)
        if mode == "explore":
            daily = _clamp(daily, 9000.0, 16000.0)
        elif mode == "bad":
            daily = _clamp(daily, 0.0, 6000.0)
        else:
            daily = _clamp(daily, 4000.0, 42000.0)
        daily = min(daily, remaining)
        budget = daily
        action = {}
        rs = _plan_research(remaining, mode)
        if rs:
            action["research"] = rs
            budget -= RESEARCH_FEE
        prod = _plan_production(remaining, mode)
        if prod:
            action["produce"] = prod
            budget -= PROD_COST[prod["evidence"]]
        pubs = _plan_publish(remaining, budget, plan_mode)
        if pubs:
            action["publish"] = pubs
        action = _sanitize(action, obs)
        _log_action(action)
        return action
    except Exception:
        return {}
