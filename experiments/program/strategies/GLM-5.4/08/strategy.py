# -*- coding: utf-8 -*-
"""Adaptive marketing controller for the L1 launch task (stdlib only)."""
import re

SCENES = ("storage", "quiet", "pet", "upkeep")
CHANNELS = ("notes", "video", "search")
PROD_COST = {"demo": 4200, "bench": 7900, "diary": 7500}
PROD_SHIFT = {"demo": 1, "bench": 2, "diary": 2}
BASE_FEE = {"notes": 4100, "video": 5200, "search": 1600}
RESEARCH_FEE = 2200
PRICE = 699
LAST_PRODUCE_DAY = {"demo": 26, "bench": 24, "diary": 23}
DEFAULT_EVIDENCE = {"storage": "demo", "quiet": "bench", "pet": "diary", "upkeep": "diary"}
DEDUP_VALUE = 200.0
DRIP_CAP = 9000

_ID_OK = re.compile(r"^[A-Za-z0-9_]{1,24}$")
_MEM = {}


def _g(obj, *keys, **kw):
    default = kw.get("default", None)
    cur = obj
    for k in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k, default)
        if cur is None:
            return default
    return cur


def _new_mem():
    return {
        "day_seen": 0, "used_ids": set(), "retail": {}, "reports": {},
        "attr": 0, "attr_scene": {s: 0 for s in SCENES},
        "attr_chan": {c: 0 for c in CHANNELS},
        "paid_chan": {c: 0 for c in CHANNELS},
        "cnt_chan": {c: 0 for c in CHANNELS},
        "paid_won_chan": {c: 0 for c in CHANNELS},
        "cnt_won_chan": {c: 0 for c in CHANNELS},
        "attr_won_chan": {c: 0 for c in CHANNELS},
        "prod_spend": 0, "research_spend": 0, "research_count": 0,
        "pending_posts": [], "post_days": {}, "search_hist": {},
        "research_by_scene": {}, "stopped": False,
        "produced": {}, "drip_spend": 0, "inflight": [],
    }


def _update_history(obs, mem):
    for r in obs.get("retail") or []:
        if isinstance(r, dict) and isinstance(r.get("day"), int) and r["day"] not in mem["retail"]:
            mem["retail"][r["day"]] = r
    for rep in obs.get("post_reports") or []:
        if not isinstance(rep, dict):
            continue
        key = (rep.get("id"), rep.get("channel"), rep.get("post_day"))
        if key in mem["reports"]:
            continue
        mem["reports"][key] = rep
        a = int(rep.get("attributed_orders") or 0)
        ch, sc = rep.get("channel"), rep.get("scene")
        mem["attr"] += a
        if sc in mem["attr_scene"]:
            mem["attr_scene"][sc] += a
        if ch in mem["attr_chan"]:
            mem["attr_chan"][ch] += a
            mem["paid_chan"][ch] += int(rep.get("paid_yuan") or 0)
            mem["cnt_chan"][ch] += 1
            if rep.get("won"):
                mem["cnt_won_chan"][ch] += 1
                mem["paid_won_chan"][ch] += int(rep.get("paid_yuan") or 0)
                mem["attr_won_chan"][ch] += a
        mem["pending_posts"] = [p for p in mem["pending_posts"]
                                if (p["id"], p["channel"], p["day"]) != key]
        if ch == "search":
            h = mem["search_hist"].setdefault(rep.get("id"), {})
            if rep.get("won"):
                h["wins"] = h.get("wins", 0) + 1
                h["last_won"] = True
                if a == 0:
                    h["dead"] = True
            else:
                h["losses"] = h.get("losses", 0) + 1
                h["last_won"] = False
    r = obs.get("research")
    if isinstance(r, dict) and r.get("scene") in SCENES:
        prev = mem["research_by_scene"].get(r["scene"])
        if prev is None or int(r.get("field_day") or 0) >= int(prev.get("field_day") or 0):
            mem["research_by_scene"][r["scene"]] = r


def _lift(mem):
    days = sorted(mem["retail"])
    if len(days) < 3:
        return None
    base_days = days[:2]
    rest = [d for d in days if d > base_days[-1]]
    if not rest:
        return None
    base = {}
    for s in SCENES:
        base[s] = sum(float(_g(mem["retail"][d], "scene_orders", s, default=0) or 0)
                      for d in base_days) / len(base_days)
    tot = 0.0
    for d in rest:
        for s in SCENES:
            tot += max(0.0, float(_g(mem["retail"][d], "scene_orders", s, default=0) or 0) - base[s])
    return tot / len(rest)


def _spent(mem):
    pend = sum(p["base"] + p["cap"] for p in mem["pending_posts"])
    return (mem["prod_spend"] + mem["research_spend"] + pend
            + sum(mem["paid_chan"].values()))


def _scene_scores(obs, mem):
    scores = {}
    for s in SCENES:
        m = _g(obs, "market", s, default={}) or {}
        c = _g(obs, "competitor", s, default={}) or {}
        si = float(m.get("shopping_search_index", 100) or 100)
        ci = float(m.get("conversation_index", 100) or 100)
        rc = float(c.get("repeated_claims", 100) or 100)
        sub = float(c.get("substitute_price_yuan", PRICE) or PRICE)
        sc = si + 0.5 * ci - 0.8 * max(0.0, rc - 100.0)
        if sub < PRICE:
            sc -= (PRICE - sub) * 0.15
        else:
            sc += min(25.0, (sub - PRICE) * 0.05)
        r = mem["research_by_scene"].get(s)
        if r:
            ni = float(r.get("near_term_intent", 60) or 60)
            sc *= 0.7 + min(60.0, ni) / 200.0
        sc *= 1.0 + 0.03 * min(30, mem["attr_scene"].get(s, 0))
        scores[s] = sc
    return scores


def _validate(action, obs, mem):
    day = int(_g(obs, "day", default=0) or 0)
    remaining = int(_g(obs, "remaining_yuan", default=0) or 0)
    load = int(_g(obs, "production_load", default=0) or 0)
    assets = obs.get("assets") or {}
    if set(action.keys()) - {"produce", "publish", "research"}:
        return False
    total = 0
    p = action.get("produce")
    if p is not None:
        if not isinstance(p, dict) or set(p.keys()) != {"id", "scene", "evidence"}:
            return False
        pid, sc, ev = p["id"], p["scene"], p["evidence"]
        if not isinstance(pid, str) or not _ID_OK.match(pid):
            return False
        if not any(ch.isalnum() for ch in pid):
            return False
        if pid in mem["used_ids"] or sc not in SCENES or ev not in PROD_COST:
            return False
        if load + PROD_SHIFT[ev] > 2 or day > LAST_PRODUCE_DAY[ev] or day < 1 or day > 28:
            return False
        total += PROD_COST[ev]
    pub = action.get("publish")
    if pub is not None:
        if not isinstance(pub, list):
            return False
        seen = set()
        for it in pub:
            if not isinstance(it, dict) or set(it.keys()) != {"id", "channel", "bid_yuan"}:
                return False
            aid, ch, b = it["id"], it["channel"], it["bid_yuan"]
            if ch not in BASE_FEE or not isinstance(b, int) or isinstance(b, bool) or b < 0:
                return False
            if ch == "search" and b < 1:
                return False
            if aid in seen:
                return False
            seen.add(aid)
            a = assets.get(aid)
            if not isinstance(a, dict):
                return False
            rd = a.get("ready_day")
            if rd is None or int(rd) > day:
                return False
            if ch == "search" and not a.get("search_ready"):
                return False
            total += BASE_FEE[ch] + b
    r = action.get("research")
    if r is not None:
        if r not in SCENES or obs.get("research_pending") or day > 25:
            return False
        total += RESEARCH_FEE
    return total <= remaining


def _commit(action, mem, day, drip):
    p = action.get("produce")
    if p:
        mem["used_ids"].add(p["id"])
        mem["prod_spend"] += PROD_COST[p["evidence"]]
        if drip:
            mem["drip_spend"] += PROD_COST[p["evidence"]]
        mem["produced"][p["scene"]] = mem["produced"].get(p["scene"], 0) + 1
        mem["inflight"].append(day + {"demo": 2, "bench": 4, "diary": 5}[p["evidence"]])
    for it in action.get("publish") or []:
        ch, b = it["channel"], int(it["bid_yuan"])
        mem["post_days"].setdefault(it["id"], {}).setdefault(ch, []).append(day)
        mem["pending_posts"].append({"id": it["id"], "channel": ch, "day": day,
                                     "base": BASE_FEE[ch], "cap": b})
        if ch == "search":
            mem["search_hist"].setdefault(it["id"], {})["last_day"] = day
        if drip:
            mem["drip_spend"] += BASE_FEE[ch] + b
    if action.get("research"):
        mem["research_spend"] += RESEARCH_FEE
        mem["research_count"] += 1


def _decide(obs):
    day = _g(obs, "day", default=1)
    try:
        day = int(day)
    except Exception:
        return {}
    prev = _MEM.get("day_seen", 0) if _MEM else 0
    if not _MEM or day == 1 or day < prev:
        _MEM.clear()
        _MEM.update(_new_mem())
    mem = _MEM
    if mem.get("last_action_day") == day:
        return mem.get("last_action", {})
    mem["day_seen"] = day
    if day > 28 or day < 1:
        return {}
    _update_history(obs, mem)
    mem["inflight"] = [d for d in mem.get("inflight", []) if d > day]
    if mem["stopped"]:
        return {}
    remaining = int(_g(obs, "remaining_yuan", default=0) or 0)
    load = int(_g(obs, "production_load", default=0) or 0)
    stock = int(_g(obs, "stock_units", default=0) or 0)
    if remaining < 3000 or stock <= 100:
        return {}
    if _spent(mem) >= 205000:
        mem["stopped"] = True
        return {}

    def rchan(ch):
        if mem["cnt_won_chan"][ch] > 0:
            paid = max(1.0, float(mem["paid_won_chan"][ch]))
            return mem["attr_won_chan"][ch] * DEDUP_VALUE / paid
        if mem["cnt_chan"][ch] == 0:
            return None
        paid = max(1.0, float(mem["paid_chan"][ch]))
        return mem["attr_chan"][ch] * DEDUP_VALUE / paid

    rs = {ch: rchan(ch) for ch in CHANNELS}
    rated = [v for v in rs.values() if v is not None]
    best_r = max(rated) if rated else 0.0
    L = _lift(mem)

    if day >= 10 and mem["attr"] == 0 and (L is None or L < 0.5):
        mem["stopped"] = True
        return {}
    if day >= 14 and best_r < 0.35 and (L is None or L < 0.8):
        mem["stopped"] = True
        return {}
    if day >= 18 and best_r < 0.45 and (L is None or L < 1.2):
        mem["stopped"] = True
        return {}

    if day <= 4:
        mode = "test"
    elif best_r >= 0.95 or (L is not None and L >= 2.5):
        mode = "full"
    elif best_r >= 0.45 or (L is not None and L >= 1.0):
        mode = "ok"
    else:
        mode = "drip"

    scores = _scene_scores(obs, mem)
    budget = remaining - 1500
    action = {}

    media = obs.get("media") or {}
    nref = float(_g(media, "notes", "reference_yuan", default=1200) or 1200)
    vref = float(_g(media, "video", "reference_yuan", default=1500) or 1500)
    sref = float(_g(media, "search", "reference_yuan", default=1800) or 1800)

    ready = []
    for aid, info in (obs.get("assets") or {}).items():
        if isinstance(info, dict) and info.get("ready_day") is not None \
                and int(info["ready_day"]) <= day:
            ready.append((aid, info))
    ready.sort(key=lambda t: (int(t[1].get("uses", 0) or 0),
                              -mem["attr_scene"].get(t[1].get("scene"), 0), t[0]))

    posts = []
    used_today = set()

    def add(aid, ch, bid):
        nonlocal budget
        if aid in used_today:
            return False
        cost = BASE_FEE[ch] + bid
        if cost > budget:
            return False
        used_today.add(aid)
        posts.append({"id": aid, "channel": ch, "bid_yuan": int(bid)})
        budget -= cost
        return True

    if mode == "drip":
        signal = mem["attr"] > 0 or (L is not None and L >= 0.8)
        room = DRIP_CAP - mem["drip_spend"]
        if not signal or room < 8300 or day > 20:
            return {}
        for aid, info in ready:
            pd = mem["post_days"].get(aid, {})
            if pd.get("notes") and int(info.get("uses", 0) or 0) >= 4:
                continue
            if add(aid, "notes", 0):
                break
        free = 2 - load
        if free >= 1 and budget >= PROD_COST["demo"] and day <= LAST_PRODUCE_DAY["demo"]:
            cand = sorted(SCENES, key=lambda s: -(scores.get(s, 0) / (1.0 + mem["produced"].get(s, 0))))
            s = cand[0]
            pid = "d%02d%s" % (day, s[:2])
            k = 2
            while pid in mem["used_ids"]:
                pid = "d%02d%s_%d" % (day, s[:2], k)
                k += 1
            action["produce"] = {"id": pid, "scene": s, "evidence": "demo"}
            budget -= PROD_COST["demo"]
        if posts:
            action["publish"] = posts
        if not action:
            return {}
        if not _validate(action, obs, mem):
            return {}
        _commit(action, mem, day, True)
        mem["last_action_day"] = day
        mem["last_action"] = action
        return action

    if (4 <= day <= 20 and not obs.get("research_pending")
            and mem["research_count"] < 2 and mode in ("full", "ok")
            and budget >= RESEARCH_FEE + 8000):
        cand = [s for s in SCENES if s not in mem["research_by_scene"]]
        if cand:
            action["research"] = max(cand, key=lambda s: scores.get(s, 0))
            budget -= RESEARCH_FEE

    def chan_bid(ch, ref):
        r = rs[ch]
        if r is None:
            return 0 if ch == "notes" else int(0.9 * min(ref, 4000))
        if r >= 1.5:
            return int(min(ref * 1.0, 3500))
        if r >= 1.0:
            return int(min(ref * 0.8, 3000))
        if r >= 0.7:
            b = int(min(ref * 0.5, 2000))
        else:
            b = 0
        if mode == "full":
            b = max(b, int(0.85 * ref))
        return b

    def search_bid(aid):
        h = mem["search_hist"].get(aid)
        mult = 1.05
        if h and h.get("last_won") is False:
            mult = 1.3 ** min(2, int(h.get("losses", 1)))
        return max(1, int(min(sref * mult, 6000)))

    any_video = any("video" in v for v in mem["post_days"].values())
    max_primary = {"test": 2, "full": 3, "ok": 2}.get(mode, 0)
    max_search = {"test": 1, "full": 2, "ok": 1}.get(mode, 0)
    n_prim = n_search = 0

    for aid, info in ready:
        if aid in used_today:
            continue
        scene = info.get("scene")
        pd = mem["post_days"].get(aid, {})
        ndays, vdays = pd.get("notes", []), pd.get("video", [])
        sdays = pd.get("search", [])
        uses = int(info.get("uses", 0) or 0)
        sattr = mem["attr_scene"].get(scene, 0)
        h = mem["search_hist"].get(aid, {})
        nv_ok = bool(ndays or vdays) and (day - 10) <= max(ndays + vdays) <= (day - 1)
        if (info.get("search_ready") and nv_ok and n_search < max_search and day not in sdays
                and not h.get("dead") and day - int(h.get("last_day", -9)) >= 2
                and (rs["search"] is None or rs["search"] >= 0.5)
                and (sattr >= 2 or uses <= 3)):
            if add(aid, "search", search_bid(aid)):
                n_search += 1
                continue
        if not ndays and not vdays and n_prim < max_primary:
            ch0 = "notes"
            if mode == "test" and day >= 4 and not any_video:
                ch0 = "video"
            ok_ch = True
            if ok_ch and add(aid, ch0, chan_bid(ch0, nref if ch0 == "notes" else vref)):
                n_prim += 1
                if ch0 == "video":
                    any_video = True
                continue
        if (ndays and not vdays and day - ndays[0] >= 1 and n_prim < max_primary
                and (rs["video"] is None or rs["video"] >= 0.45)):
            if add(aid, "video", chan_bid("video", vref)):
                n_prim += 1
                continue
        if (ndays and vdays and 2 <= uses <= 5 and sattr >= 5 and mode in ("full", "ok")
                and n_prim < max_primary + 1
                and day - max(ndays + vdays) >= 2):
            ch = "notes" if len(vdays) >= len(ndays) else "video"
            ref = nref if ch == "notes" else vref
            if rs[ch] is not None and rs[ch] >= 1.1 and add(aid, ch, chan_bid(ch, ref)):
                n_prim += 1
                continue

    prod = None
    unposted = sum(1 for aid, info in ready if not mem["post_days"].get(aid))
    cap_extra = 30000 if (mode == "ok" and best_r < 0.45) else 999999
    if day <= 25:
        free = 2 - load
        cap = min({"test": 12000, "ok": 60000, "full": 90000}.get(mode, 0), cap_extra)
        if free > 0 and cap > 0 and (day <= 4 or unposted + len(mem["inflight"]) < 2):
            cand = sorted(SCENES, key=lambda s: -(scores.get(s, 0) / (1.0 + mem["produced"].get(s, 0))))
            for s in cand:
                ev = DEFAULT_EVIDENCE[s]
                r = mem["research_by_scene"].get(s)
                if r:
                    wp = int(r.get("wants_verifiable_proof") or 0)
                    if wp >= 60:
                        ev = "bench"
                    elif wp <= 30 and ev == "bench":
                        ev = "demo"
                if day <= 2:
                    ev = "demo"
                if PROD_SHIFT[ev] > free or day > LAST_PRODUCE_DAY[ev]:
                    continue
                cost = PROD_COST[ev]
                reserve = 6000 if day <= 20 else 0
                if cost > budget - reserve or mem["prod_spend"] + cost > cap:
                    continue
                pid = "a%02d%s%s" % (day, ev, s[:2])
                k = 2
                while pid in mem["used_ids"]:
                    pid = "a%02d%s%s_%d" % (day, ev, s[:2], k)
                    k += 1
                prod = {"id": pid, "scene": s, "evidence": ev}
                budget -= cost
                break
    if prod:
        action["produce"] = prod
    if posts:
        action["publish"] = posts
    if not action:
        return {}
    if not _validate(action, obs, mem):
        candidates = []
        if "produce" in action:
            candidates.append({k: v for k, v in action.items() if k != "produce"})
        if "publish" in action:
            noprobe = [p for p in action["publish"] if p["channel"] != "search"]
            a2 = dict(action)
            a2["publish"] = noprobe
            candidates.append(a2)
            candidates.append({k: v for k, v in action.items() if k != "publish"})
        if "research" in action:
            candidates.append({"research": action["research"]})
        chosen = None
        for cand in candidates:
            if cand and _validate(cand, obs, mem):
                chosen = cand
                break
        if chosen is None:
            return {}
        action = chosen
        if not action:
            return {}
    _commit(action, mem, day, False)
    mem["last_action_day"] = day
    mem["last_action"] = action
    return action


def decide(observation):
    try:
        return _decide(observation if isinstance(observation, dict) else {})
    except Exception:
        return {}
