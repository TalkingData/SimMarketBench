import math

SKUS = ("basic", "travel", "premium")
CHANNELS = ("feed", "intent", "opt_in")
SCENE = {"basic": "care", "travel": "portable", "premium": "ritual"}

PRICE = {"basic": 5900, "travel": 2990, "premium": 9900}
UNIT_COST = {"basic": 2180, "travel": 1190, "premium": 4150}
RETAINED_FEE = {"basic": 295, "travel": 150, "premium": 495}
BASE_PRODUCT_SCORE = {"basic": 1.10, "travel": 0.90, "premium": 1.15}
BASE_CHANNEL_SCORE = {"feed": 1.10, "intent": 1.00, "opt_in": 1.05}


def _i(x, d=0):
    try:
        return int(x)
    except Exception:
        return d


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _round(x, step=1000):
    if step <= 0:
        return int(x)
    return int(round(float(x) / step) * step)


def _ledger_contrib(led):
    if not isinstance(led, dict):
        return 0
    if "contribution_fen" in led:
        return _i(led.get("contribution_fen"))
    return (_i(led.get("gross_fen")) - _i(led.get("refund_fen"))
            - _i(led.get("channel_fee_fen")) - _i(led.get("cost_fen")))


def _collect_metrics(obs):
    """Rebuild cumulative performance from the complete report history."""
    m = {
        "media": 0.0, "service": 0.0, "authorized": 0.0,
        "new_gross": 0.0, "new_orders": 0, "signed": 0,
        "mature_gross": 0.0, "mature_contrib": 0.0, "assoc_new_net": 0.0,
        "sku_spend": {s: 0.0 for s in SKUS},
        "sku_signed": {s: 0 for s in SKUS},
        "sku_mature_gross": {s: 0.0 for s in SKUS},
        "sku_mature_contrib": {s: 0.0 for s in SKUS},
        "channel_spend": {c: 0.0 for c in CHANNELS},
        "channel_imp": {c: 0.0 for c in CHANNELS},
        "channel_engaged": {c: 0.0 for c in CHANNELS},
        "channel_sample": {c: 0.0 for c in CHANNELS},
        "pair_spend": {}, "pair_imp": {}, "pair_engaged": {}, "pair_sample": {},
        "slot_spend": {}, "slot_imp": {}, "slot_engaged": {}, "slot_sample": {},
        "asset_days": {}, "asset_daily": {}, "asset_imp": {}, "asset_spend": {},
        "optin_spend": {s: 0.0 for s in SKUS},
        "optin_contrib": {s: 0.0 for s in SKUS},
        "optin_signed": {s: 0 for s in SKUS},
        "research_count": 0, "promotion_count": 0, "production_count": 0,
        "demand": {}, "competition": {},
        "public_channel_price": {},
    }
    reports = obs.get("reports") or []
    if not isinstance(reports, list):
        reports = []
    catalog = obs.get("catalog") or {}

    for rep in reports:
        if not isinstance(rep, dict):
            continue
        m["media"] += _i(rep.get("media_spend_fen"))
        m["service"] += _i(rep.get("service_fee_fen"))
        m["new_gross"] += _i(rep.get("new_gross_gmv_fen"))
        m["new_orders"] += _i(rep.get("new_orders"))
        m["signed"] += _i(rep.get("signed_orders"))

        act = rep.get("action") or {}
        if isinstance(act, dict):
            camps = act.get("campaigns") or []
            for c in camps:
                if isinstance(c, dict):
                    m["authorized"] += _i(c.get("budget_fen"))
            if act.get("research"):
                m["research_count"] += 1
            prom = act.get("promotion")
            if isinstance(prom, list):
                m["promotion_count"] += len(prom)
            elif isinstance(prom, dict):
                m["promotion_count"] += 1
            ref = act.get("refresh")
            if isinstance(ref, list):
                m["production_count"] += len(ref)
            elif isinstance(ref, dict):
                m["production_count"] += 1

        mm = rep.get("matured")
        if isinstance(mm, dict):
            nc = mm.get("new_customers") or {}
            m["mature_gross"] += _i(nc.get("gross_fen"))
            m["mature_contrib"] += _ledger_contrib(nc)
            m["assoc_new_net"] += _i(mm.get("associated_new_net_gmv_fen"))
            by = mm.get("by_sku") or {}
            for s, obj in by.items():
                if s not in SKUS or not isinstance(obj, dict):
                    continue
                new = obj.get("new") or {}
                m["sku_mature_gross"][s] += _i(new.get("gross_fen"))
                m["sku_mature_contrib"][s] += _ledger_contrib(new)

        amap = {}
        for c in (act.get("campaigns") or []) if isinstance(act, dict) else []:
            if isinstance(c, dict) and c.get("id"):
                amap[c.get("id")] = c

        for d in rep.get("campaign_delivery") or []:
            if not isinstance(d, dict):
                continue
            s = d.get("sku")
            c = d.get("channel")
            pid = d.get("id")
            aid = d.get("asset_id")
            sp = float(_i(d.get("spend_fen")))
            imp = float(_i(d.get("impressions")))
            eng = float(_i(d.get("engaged")))
            smp = float(_i(d.get("engagement_sample")))
            if s in SKUS:
                m["sku_spend"][s] += sp
            if c in CHANNELS:
                m["channel_spend"][c] += sp
                m["channel_imp"][c] += imp
                m["channel_engaged"][c] += eng
                m["channel_sample"][c] += smp
            if s in SKUS and c in CHANNELS:
                key = (s, c)
                m["pair_spend"][key] = m["pair_spend"].get(key, 0.0) + sp
                m["pair_imp"][key] = m["pair_imp"].get(key, 0.0) + imp
                m["pair_engaged"][key] = m["pair_engaged"].get(key, 0.0) + eng
                m["pair_sample"][key] = m["pair_sample"].get(key, 0.0) + smp
            if pid:
                m["slot_spend"][pid] = m["slot_spend"].get(pid, 0.0) + sp
                m["slot_imp"][pid] = m["slot_imp"].get(pid, 0.0) + imp
                m["slot_engaged"][pid] = m["slot_engaged"].get(pid, 0.0) + eng
                m["slot_sample"][pid] = m["slot_sample"].get(pid, 0.0) + smp
            if aid:
                m["asset_imp"][aid] = m["asset_imp"].get(aid, 0.0) + imp
                m["asset_spend"][aid] = m["asset_spend"].get(aid, 0.0) + sp
                if imp > 0:
                    m["asset_days"][aid] = m["asset_days"].get(aid, 0) + 1
                if smp > 0:
                    day = _i(rep.get("day"), 0)
                    ad = m["asset_daily"].setdefault(aid, {})
                    prev = ad.get(day, [0.0, 0.0])
                    prev[0] += eng
                    prev[1] += smp
                    ad[day] = prev

        sb = rep.get("signed_by_sku") or {}
        for s in SKUS:
            m["sku_signed"][s] += _i(sb.get(s))

        pd = rep.get("partner_delivery") or {}
        for s in SKUS:
            obj = pd.get(s)
            if isinstance(obj, dict):
                m["optin_spend"][s] += _i(obj.get("spend_fen"))

        pm = rep.get("partner_matured")
        if isinstance(pm, dict):
            by = pm.get("by_sku") or {}
            for s, obj in by.items():
                if s not in SKUS or not isinstance(obj, dict):
                    continue
                signed = _i(obj.get("signed_orders"))
                kept = _i(obj.get("kept_orders"))
                cat = catalog.get(s) or {}
                price = _i(cat.get("price_fen"), PRICE[s])
                fee = _i(cat.get("retained_fee_fen"), RETAINED_FEE[s])
                cost = _i(cat.get("unit_cost_fen"), UNIT_COST[s])
                m["optin_signed"][s] += signed
                m["optin_contrib"][s] += kept * (price - fee) - signed * cost

        rr = rep.get("research_result")
        if isinstance(rr, dict):
            kind = rr.get("kind")
            measured = _i(rr.get("measured_day"), 0)
            ctx = rr.get("by_context") or {}
            if kind == "demand":
                for scene, val in ctx.items():
                    if not isinstance(val, dict):
                        continue
                    sample = _i(val.get("sample"))
                    today = _i(val.get("shopping_today"))
                    if sample > 0:
                        old = m["demand"].get(scene)
                        if old is None or measured >= old[1]:
                            m["demand"][scene] = (today / float(sample), measured)
            elif kind == "competition":
                for scene, chmap in ctx.items():
                    if not isinstance(chmap, dict):
                        continue
                    for ch, val in chmap.items():
                        if not isinstance(val, dict):
                            continue
                        sample = _i(val.get("sample"))
                        rival = _i(val.get("rival_impressions"))
                        if sample > 0:
                            old = m["competition"].get((scene, ch))
                            if old is None or measured >= old[1]:
                                m["competition"][(scene, ch)] = (rival / float(sample), measured)

        pub = rep.get("public_market")
        if isinstance(pub, dict):
            cp = pub.get("channel_prices_fen") or {}
            for c in CHANNELS:
                smap = cp.get(c)
                if isinstance(smap, dict):
                    vals = [float(_i(v)) for v in smap.values() if _i(v) > 0]
                    if vals:
                        m["public_channel_price"][c] = sum(vals) / len(vals)

    return m


def _derive_signals(obs, m):
    budget = max(0, _i(obs.get("budget_remaining_fen"), 0))
    initial = budget + m["media"] + m["service"]
    if initial <= 0:
        initial = max(budget, 300_000_000)
    spent = m["media"] + m["service"]
    prior_rate = 0.45
    weight = 5_000_000.0
    rate = (m["mature_contrib"] + prior_rate * weight) / (m["mature_gross"] + weight)
    rate = _clamp(rate, 0.15, 0.65)
    if m["mature_gross"] > 0:
        assoc_share = m["assoc_new_net"] / m["mature_gross"]
    else:
        assoc_share = 0.50
    assoc_share = _clamp(assoc_share, 0.15, 1.0)
    est_contrib = m["mature_contrib"] * assoc_share
    est_contrib += max(0.0, m["new_gross"] - m["mature_gross"]) * assoc_share * rate
    profit_ratio = est_contrib / max(spent, 1.0) if m["media"] >= 1_000_000 else 1.0
    delivery_rate = m["media"] / m["authorized"] if m["authorized"] > 0 else 1.0
    new_share = m["new_orders"] / float(max(1, m["signed"]))

    sku_roi = {}
    for s in SKUS:
        spend = m["sku_spend"][s]
        if spend >= 2_000_000 and m["signed"] > 20:
            est_units = m["sku_signed"][s] * new_share
            price = float(PRICE[s])
            ad = _i((obs.get("active_discounts_bps") or {}).get(s), 0)
            price *= 1.0 - _clamp(ad, 0, 10000) / 10000.0
            est_gross = est_units * price
            unmatured = max(0.0, est_gross - m["sku_mature_gross"][s])
            est_sku_contrib = m["sku_mature_contrib"][s] + unmatured * rate
            sku_roi[s] = est_sku_contrib / max(spend, 1.0)
        else:
            sku_roi[s] = None

    optin_spend = sum(m["optin_spend"].values())
    optin_contrib = sum(m["optin_contrib"].values())
    optin_signed = sum(m["optin_signed"].values())
    optin_roi = optin_contrib / max(optin_spend, 1.0) if optin_spend >= 500_000 and optin_signed > 0 else None

    return {
        "budget": budget, "initial": initial, "spent": spent,
        "contrib_rate": rate, "est_contrib": est_contrib,
        "profit_ratio": profit_ratio, "delivery_rate": delivery_rate,
        "new_share": new_share, "sku_roi": sku_roi, "optin_roi": optin_roi,
    }


def _product_scores(obs, m, sig):
    idx = _i(obs.get("category_interest_index"), 100)
    idx_factor = _clamp(0.90 + 0.20 * (idx / 100.0), 0.75, 1.35)
    cc = obs.get("category_cycle")
    if isinstance(cc, dict):
        ci = _i(cc.get("index"), 100)
        idx_factor *= _clamp(0.95 + 0.10 * (ci / 100.0), 0.85, 1.15)
    scores = {}
    for s in SKUS:
        score = BASE_PRODUCT_SCORE[s] * idx_factor
        scene = SCENE[s]
        ra = (obs.get("rival_activity") or {}).get(scene, "active")
        score *= {"quiet": 1.10, "active": 1.0, "heavy": 0.84}.get(ra, 1.0)
        ei = (obs.get("entry_interviews") or {}).get(scene) or {}
        sample = _i(ei.get("sample"))
        if sample > 0:
            short = _i(ei.get("brand_shortlisted")) / float(sample)
            other = _i(ei.get("other_preferred")) / float(sample)
            score *= _clamp(0.90 + 0.30 * short - 0.12 * other, 0.70, 1.30)
        dem = m["demand"].get(scene)
        if dem:
            score *= _clamp(0.85 + 0.80 * dem[0], 0.70, 1.50)
        roi = sig["sku_roi"].get(s)
        if roi is not None:
            score *= _clamp(0.65 + 0.40 * roi, 0.55, 1.60)
        scores[s] = max(0.20, score)
    return scores


def _channel_scores(obs, m, sig):
    raw = {}
    for c in CHANNELS:
        sp = m["channel_spend"][c]
        imp = m["channel_imp"][c]
        smp = m["channel_sample"][c]
        eng = m["channel_engaged"][c]
        if sp >= 500_000 and imp > 0 and smp > 0:
            raw[c] = (eng / smp, sp / imp)
    ers = [v[0] for v in raw.values()]
    cpis = [v[1] for v in raw.values()]
    avg_er = sum(ers) / len(ers) if ers else 0.20
    avg_cpi = sum(cpis) / len(cpis) if cpis else 1.0
    scores = {}
    for c in CHANNELS:
        score = BASE_CHANNEL_SCORE[c]
        if c in raw:
            er, cpi = raw[c]
            factor = (0.75 + 0.25 * _clamp(er / max(avg_er, 1e-9), 0.3, 2.0)
                      + 0.15 * _clamp(avg_cpi / max(cpi, 1e-9), 0.3, 2.0))
            score *= _clamp(factor, 0.60, 1.40)
        else:
            pub = m["public_channel_price"].get(c)
            if pub and avg_cpi > 0:
                score *= _clamp(0.85 + 0.15 * _clamp(avg_cpi / pub, 0.4, 2.0), 0.80, 1.20)
        if c == "opt_in" and sig["optin_roi"] is not None:
            score *= _clamp(0.70 + 0.35 * sig["optin_roi"], 0.50, 1.60)
        scores[c] = max(0.20, score)
    return scores, avg_er, avg_cpi


def _pair_scores(obs, m, sig, pscore, cscore, avg_er, avg_cpi):
    scores = {}
    for s in SKUS:
        for c in CHANNELS:
            score = pscore[s] * cscore[c]
            scene = SCENE[s]
            comp = m["competition"].get((scene, c))
            if comp:
                score *= _clamp(1.0 - 0.45 * comp[0], 0.50, 1.0)
            key = (s, c)
            if m["pair_spend"].get(key, 0) >= 500_000:
                imp = m["pair_imp"].get(key, 0)
                smp = m["pair_sample"].get(key, 0)
                eng = m["pair_engaged"].get(key, 0)
                sp = m["pair_spend"].get(key, 1)
                if imp > 0 and smp > 0:
                    per = eng / smp
                    pcpi = sp / imp
                    factor = (0.85 + 0.15 * _clamp(per / max(avg_er, 1e-9), 0.3, 2.0)
                              + 0.10 * _clamp(avg_cpi / max(pcpi, 1e-9), 0.3, 2.0))
                    score *= _clamp(factor, 0.70, 1.30)
            if c == "opt_in":
                pb = (obs.get("partner_board") or {}).get(s) or {}
                resp = _i(pb.get("respondents"))
                if resp > 0:
                    need = _i(pb.get("need_fit")) / float(resp)
                    consider = _i(pb.get("already_consider_brand")) / float(resp)
                    price = _i(pb.get("contact_price_fen"))
                    score *= _clamp(0.75 + 0.40 * need + 0.15 * (1.0 - consider)
                                    - 0.10 * _clamp(price / 500.0, 0.0, 1.0), 0.55, 1.45)
            scores[(s, c)] = max(0.05, score)
    return scores


def _optin_cap(obs, sku, media_budget):
    pb = (obs.get("partner_board") or {}).get(sku) or {}
    price = _i(pb.get("contact_price_fen"))
    cap = _i(pb.get("capacity_estimate"))
    if price <= 0 or cap <= 0:
        return 0
    return int(min(float(price) * cap, media_budget * 0.25))


def _select_pairs(obs, pair_scores, media_budget):
    total_optin = sum(_optin_cap(obs, s, media_budget) for s in SKUS)
    max_slots = {"feed": 3, "intent": 3, "opt_in": 2}
    if total_optin < 150_000:
        max_slots["opt_in"] = 0
    elif total_optin < 800_000:
        max_slots["opt_in"] = 1
    cands = sorted(pair_scores.items(), key=lambda kv: kv[1], reverse=True)
    selected = []
    ch_count = {c: 0 for c in CHANNELS}
    sku_count = {s: 0 for s in SKUS}
    for (s, c), sc in cands:
        if c == "opt_in" and _optin_cap(obs, s, media_budget) < 50_000:
            continue
        if ch_count[c] >= max_slots[c]:
            continue
        if sku_count[s] >= 3:
            continue
        selected.append((s, c, sc))
        ch_count[c] += 1
        sku_count[s] += 1
        if len(selected) >= 6:
            break
    if len(selected) < 6:
        for (s, c), sc in cands:
            if any(x[0] == s and x[1] == c for x in selected):
                continue
            if c == "opt_in":
                continue
            if ch_count[c] >= 4 or sku_count[s] >= 4:
                continue
            selected.append((s, c, sc))
            ch_count[c] += 1
            sku_count[s] += 1
            if len(selected) >= 6:
                break

    # Ensure the three products are represented every day.
    for missing in SKUS:
        if any(x[0] == missing for x in selected):
            continue
        best = None
        for (ss, cc), sc in cands:
            if ss != missing:
                continue
            if any(x[0] == ss and x[1] == cc for x in selected):
                continue
            if cc == "opt_in" and _optin_cap(obs, ss, media_budget) < 50_000:
                continue
            best = (ss, cc, sc)
            break
        if best is None:
            continue
        drop_idx = None
        for i, (ss, cc, sc) in enumerate(selected):
            if sku_count[ss] <= 1:
                continue
            if best[1] != cc and ch_count[best[1]] >= max_slots[best[1]]:
                continue
            if drop_idx is None or sc < selected[drop_idx][2]:
                drop_idx = i
        if len(selected) >= 6:
            if drop_idx is None:
                continue
            old = selected.pop(drop_idx)
            sku_count[old[0]] -= 1
            ch_count[old[1]] -= 1
        selected.append(best)
        sku_count[missing] += 1
        ch_count[best[1]] += 1

    prev = {}
    reports = obs.get("reports") or []
    if reports:
        last = reports[-1] if isinstance(reports[-1], dict) else {}
        act = last.get("action") or {}
        for c in act.get("campaigns") or []:
            if isinstance(c, dict) and c.get("id"):
                prev[c.get("id")] = c
    for pid, st in (obs.get("plan_status") or {}).items():
        if pid not in prev and isinstance(st, dict):
            prev[pid] = {"id": pid, "sku": st.get("sku"), "channel": st.get("channel"),
                         "asset_id": st.get("asset_id"), "objective": st.get("objective")}

    sel_map = {(s, c): sc for s, c, sc in selected}
    slots = ["p%d" % i for i in range(1, 7)]
    assignments = {}
    used_pairs = set()
    for pid in slots:
        pc = prev.get(pid)
        if not isinstance(pc, dict):
            continue
        key = (pc.get("sku"), pc.get("channel"))
        if key in sel_map and key not in used_pairs:
            assignments[pid] = key
            used_pairs.add(key)
    remaining = [(s, c) for s, c, sc in selected if (s, c) not in used_pairs]
    for pid in slots:
        if pid in assignments:
            continue
        if remaining:
            assignments[pid] = remaining.pop(0)
        elif selected:
            for s, c, sc in selected:
                if (s, c) not in used_pairs:
                    assignments[pid] = (s, c)
                    used_pairs.add((s, c))
                    break
    return assignments


def _asset_for_pair(obs, sku, channel, used, prev_asset):
    cat = obs.get("asset_catalog") or {}
    if prev_asset and prev_asset in cat and cat[prev_asset].get("sku") == sku and prev_asset not in used:
        return prev_asset
    pref = {
        "feed": ("offer", "routine", "proof"),
        "intent": ("proof", "routine", "offer"),
        "opt_in": ("routine", "offer", "proof"),
    }.get(channel, ("offer", "routine", "proof"))
    cands = []
    for aid, a in cat.items():
        if not isinstance(a, dict) or a.get("sku") != sku:
            continue
        score = 0.0
        direction = a.get("direction")
        if direction in pref:
            score += 3.0 - pref.index(direction)
        else:
            score += 0.5
        if a.get("route") in ("edit", "reshoot"):
            score += 2.0
        if aid in used:
            score -= 5.0
        cands.append((score, aid))
    if not cands:
        return None
    cands.sort(reverse=True)
    return cands[0][1]


def _daily_envelope(obs, m, sig):
    rnd = _i(obs.get("round"), 1)
    rounds = _i(obs.get("rounds"), 28)
    left = max(1, rounds - rnd + 1)
    budget = sig["budget"]
    initial = sig["initial"]
    idx = _i(obs.get("category_interest_index"), 100)
    demand_factor = _clamp(0.85 + 0.30 * (idx / 100.0), 0.75, 1.25)
    if rnd <= 3:
        daily = 0.020 * initial * demand_factor
    else:
        pr = sig["profit_ratio"]
        if m["media"] < 1_000_000:
            frac = 0.020
        elif pr >= 1.30:
            frac = 0.050
        elif pr >= 1.15:
            frac = 0.030
        elif pr >= 1.00:
            frac = 0.030
        elif pr >= 0.85:
            frac = 0.020
        elif pr >= 0.70:
            frac = 0.012
        else:
            frac = 0.006
        daily = initial * frac * demand_factor
    daily = min(daily, budget * 0.25)
    daily = min(daily, budget / float(left) * 1.8)
    if budget < 2_000_000:
        daily = budget if sig["profit_ratio"] >= 1.0 else min(budget, 500_000)
    if left >= 3 and budget >= 2_000_000:
        daily = max(daily, min(1_500_000, budget * 0.10))
    if rnd == rounds:
        if sig["profit_ratio"] >= 1.0:
            daily = min(budget, 0.10 * initial)
        else:
            daily = min(budget, 1_000_000)
    return max(0.0, min(float(budget), daily))


def _research_decision(obs, m, sig):
    rnd = _i(obs.get("round"), 1)
    budget = sig["budget"]
    if rnd > 27 or budget < 12_000_000 or m["research_count"] >= 4:
        return None
    if rnd == 1:
        return "demand"
    if rnd == 2:
        return "competition"
    if rnd in (9, 15, 21) and sig["profit_ratio"] >= 0.85:
        return "demand" if m["research_count"] % 2 == 0 else "competition"
    return None


def _fatigue_refresh(obs, m, sig):
    rnd = _i(obs.get("round"), 1)
    budget = sig["budget"]
    if rnd < 8 or rnd > 20 or budget < 20_000_000 or m["production_count"] >= 3:
        return None
    cap = (obs.get("production_capacity") or {}).get("available", 0)
    if _i(cap) < 1:
        return None
    queue = obs.get("production_queue") or []
    if len(queue) >= 2:
        return None
    cat = obs.get("asset_catalog") or {}
    for aid, days in m["asset_daily"].items():
        if aid not in cat or len(days) < 6:
            continue
        ordered = sorted(days.items())
        early = ordered[:max(1, len(ordered) // 2)]
        recent = ordered[-3:]
        def rate(vals):
            e = sum(v[1][0] for v in vals)
            s = sum(v[1][1] for v in vals)
            return e / s if s > 0 else 0.0
        er0 = rate(early)
        er1 = rate(recent)
        if er0 > 0.05 and er1 < 0.72 * er0:
            return [{"base_asset_id": aid, "route": "edit"}]
    return None


def _promotion_decision(obs, m, sig, pscore):
    rnd = _i(obs.get("round"), 1)
    budget = sig["budget"]
    if rnd < 5 or rnd > 20 or budget < 10_000_000 or m["promotion_count"] >= 2:
        return None
    if sig["profit_ratio"] < 1.05:
        return None
    promos = obs.get("promotions") or []
    active = obs.get("active_discounts_bps") or {}
    disc = {"basic": 300, "travel": 300, "premium": 400}
    ranked = sorted(SKUS, key=lambda s: pscore.get(s, 1.0), reverse=True)
    for s in ranked:
        blocked = False
        for p in promos:
            if not isinstance(p, dict) or p.get("sku") != s:
                continue
            f = _i(p.get("from_day"), 0)
            t = _i(p.get("through_day"), 0)
            if not (t < rnd + 1 or f > rnd + 3):
                blocked = True
                break
        if blocked:
            continue
        if _i(active.get(s), 0) > 0:
            continue
        return [{"sku": s, "discount_bps": disc[s]}]
    return None


def _targets(obs, m, sig, assignments, pair_scores):
    rnd = _i(obs.get("round"), 1)
    if rnd <= 3 or m["media"] < 3_000_000:
        return {pid: 0 for pid in assignments}
    base_margin = {"basic": 0.58, "travel": 0.55, "premium": 0.53}
    adj = _clamp(sig["contrib_rate"] / 0.45, 0.80, 1.20)
    base_target = {}
    for s in SKUS:
        mrate = _clamp(base_margin[s] * adj, 0.35, 0.70)
        target = int((10000.0 / mrate) * 1.08)
        base_target[s] = int(_clamp(target, 16000, 26000))
    if sig["delivery_rate"] < 0.35 and sig["profit_ratio"] > 1.0:
        for s in SKUS:
            base_target[s] = int(max(12000, base_target[s] * 0.85))
    elif sig["delivery_rate"] > 0.85 and sig["profit_ratio"] < 0.90:
        for s in SKUS:
            base_target[s] = int(min(30000, base_target[s] * 1.15))
    explore_pid = None
    if assignments:
        explore_pid = min(assignments.keys(), key=lambda pid: pair_scores.get(assignments[pid], 1.0))
    targets = {}
    for pid, (s, c) in assignments.items():
        if pid == explore_pid and (rnd <= 10 or sig["profit_ratio"] < 0.90):
            targets[pid] = 0
        else:
            targets[pid] = base_target[s]
    return targets


def _allocate(obs, assignments, pair_scores, media_budget, targets):
    if not assignments or media_budget <= 0:
        return []
    items = []
    for pid in sorted(assignments.keys()):
        s, c = assignments[pid]
        w = pair_scores.get((s, c), 1.0)
        st = (obs.get("plan_status") or {}).get(pid) or {}
        stage = st.get("learning_stage")
        if stage == "established":
            w *= 1.15
        elif stage == "developing":
            w *= 1.08
        items.append([pid, s, c, w])
    avg_w = sum(x[3] for x in items) / max(1, len(items))
    for x in items:
        x[3] = _clamp(x[3] / max(avg_w, 1e-9), 0.35, 2.0)
    tw = sum(x[3] for x in items) or 1.0
    budgets = [media_budget * x[3] / tw for x in items]

    caps = {}
    for i, (pid, s, c, w) in enumerate(items):
        if c == "opt_in":
            caps[i] = _optin_cap(obs, s, media_budget)
    # Exploration plans get a smaller slice to limit unprofitable spend.
    for i, (pid, s, c, w) in enumerate(items):
        if targets.get(pid) == 0 and _i(obs.get("round"), 1) > 3:
            caps[i] = min(caps.get(i, 10**18), min(1_500_000.0, media_budget * 0.18))
    for _ in range(3):
        excess = 0.0
        for i in list(caps.keys()):
            if budgets[i] > caps[i]:
                excess += budgets[i] - caps[i]
                budgets[i] = caps[i]
        if excess <= 0:
            break
        free = [i for i in range(len(items)) if i not in caps or budgets[i] < caps[i] - 1]
        if not free:
            break
        fw = sum(items[i][3] for i in free) or 1.0
        for i in free:
            budgets[i] += excess * items[i][3] / fw

    out = []
    used_assets = set()
    prev_assets = {}
    reports = obs.get("reports") or []
    if reports:
        last = reports[-1] if isinstance(reports[-1], dict) else {}
        act = last.get("action") or {}
        for c in act.get("campaigns") or []:
            if isinstance(c, dict) and c.get("id"):
                prev_assets[c.get("id")] = c.get("asset_id")
    for pid, st in (obs.get("plan_status") or {}).items():
        if pid not in prev_assets and isinstance(st, dict):
            prev_assets[pid] = st.get("asset_id")

    for i, (pid, s, c, w) in enumerate(items):
        b = _round(budgets[i], 1000)
        if b <= 0:
            continue
        aid = _asset_for_pair(obs, s, c, used_assets, prev_assets.get(pid))
        if not aid:
            continue
        used_assets.add(aid)
        out.append({
            "id": pid, "sku": s, "channel": c, "asset_id": aid,
            "objective": "new_customer", "budget_fen": int(max(0, b)),
            "target_net_roas_bps": int(max(0, targets.get(pid, 0))),
        })
    return out


def decide(obs):
    if not isinstance(obs, dict):
        return {}
    rnd = _i(obs.get("round"), 1)
    rounds = _i(obs.get("rounds"), 28)
    if rnd > rounds:
        return {}
    m = _collect_metrics(obs)
    sig = _derive_signals(obs, m)
    budget = sig["budget"]
    if budget <= 0:
        return {}

    pscore = _product_scores(obs, m, sig)
    cscore, avg_er, avg_cpi = _channel_scores(obs, m, sig)
    pair_scores = _pair_scores(obs, m, sig, pscore, cscore, avg_er, avg_cpi)

    daily = _daily_envelope(obs, m, sig)
    research = _research_decision(obs, m, sig)
    refresh = _fatigue_refresh(obs, m, sig)
    service = 0
    if research:
        service += 360_000
    if refresh:
        service += 980_000
    if service > budget:
        research = None
        refresh = None
        service = 0

    media_budget = max(0.0, min(daily, budget - service))
    assignments = _select_pairs(obs, pair_scores, media_budget)
    targets = _targets(obs, m, sig, assignments, pair_scores)
    campaigns = _allocate(obs, assignments, pair_scores, media_budget, targets)
    promo = _promotion_decision(obs, m, sig, pscore)

    # Final safety: total authorization plus service must fit opening balance.
    total = sum(c["budget_fen"] for c in campaigns) + service
    if total > budget:
        allowed = max(0, budget - service)
        if campaigns:
            ratio = allowed / float(max(1, sum(c["budget_fen"] for c in campaigns)))
            for c in campaigns:
                c["budget_fen"] = _round(c["budget_fen"] * ratio, 1000)
            campaigns = [c for c in campaigns if c["budget_fen"] > 0]
        while campaigns and sum(c["budget_fen"] for c in campaigns) + service > budget:
            campaigns.remove(min(campaigns, key=lambda x: x["budget_fen"]))
        if not campaigns and service > budget:
            research = None
            refresh = None
            service = 0

    action = {}
    if campaigns:
        action["campaigns"] = campaigns
    if promo:
        action["promotion"] = promo
    if refresh:
        action["refresh"] = refresh
    if research:
        action["research"] = research
    return action
