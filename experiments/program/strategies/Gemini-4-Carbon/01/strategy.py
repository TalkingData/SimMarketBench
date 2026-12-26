import math

SKUS = ("basic", "travel", "premium")
SCENES = ("care", "portable", "ritual")
SKU_TO_SCENE = {"basic": "care", "travel": "portable", "premium": "ritual"}
CHANNELS = ("feed", "intent", "opt_in")
SLOTS = ("p1", "p2", "p3", "p4", "p5", "p6")
DIRECTIONS = ("proof", "routine", "offer")

EDIT_FEE = 980_000
RESHOOT_FEE = 2_880_000
RESEARCH_FEE = 360_000

DEFAULT_REFUND_NEW = {"basic": 0.14, "travel": 0.11, "premium": 0.18}
DEFAULT_SKU_MIX = {"basic": 0.48, "travel": 0.34, "premium": 0.18}

_STATE = {}


def _clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def _eff_price(catalog, sku, disc_bps):
    p0 = catalog[sku]["price_fen"]
    return max(0, p0 - (p0 * disc_bps + 5000) // 10000)


def _unit_contrib(catalog, sku, price_fen, refund_rate):
    return (1.0 - refund_rate) * (price_fen - catalog[sku]["retained_fee_fen"]) - catalog[sku]["unit_cost_fen"]


def _solve_linear(A, b):
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        piv, best = col, abs(M[col][col])
        for r in range(col + 1, n):
            v = abs(M[r][col])
            if v > best:
                best, piv = v, r
        if best < 1e-12:
            return [0.0] * n
        if piv != col:
            M[col], M[piv] = M[piv], M[col]
        pv = M[col][col]
        for j in range(col, n + 1):
            M[col][j] /= pv
        for r in range(n):
            if r != col:
                f = M[r][col]
                if f != 0.0:
                    for j in range(col, n + 1):
                        M[r][j] -= f * M[col][j]
    return [M[i][n] for i in range(n)]


def _ridge_fit(X, y, weights, prior_mean, prior_prec):
    p = len(prior_mean)
    A = [[0.0] * p for _ in range(p)]
    b = [0.0] * p
    for j in range(p):
        A[j][j] = prior_prec[j]
        b[j] = prior_prec[j] * prior_mean[j]
    for row, yi, wi in zip(X, y, weights):
        if wi <= 0.0:
            continue
        wy = wi * yi
        for j in range(p):
            rj = row[j]
            if rj == 0.0:
                continue
            b[j] += wy * rj
            wrj = wi * rj
            for k in range(p):
                if row[k] != 0.0:
                    A[j][k] += wrj * row[k]
    return _solve_linear(A, b)


def _phi_log(x, k):
    return k * math.log1p(x / k) if (x > 0.0 and k > 0.0) else 0.0


def _marginal_log(x, k):
    return 1.0 / (1.0 + max(0.0, x) / k) if k > 0.0 else 0.0


def _reset_if_needed(r):
    if r == 1 or "last_round" not in _STATE or r <= _STATE.get("last_round", 0):
        _STATE.clear()
        _STATE.update({
            "last_round": 0,
            "obs_hist": {},
            "slot_hist": {},
            "creative_tried": {},
            "creative_peak_eng": {},
            "creative_cum_spend": {},
            "dir_probe_done": False,
            "troas_ctrl": {},
            "promo_tested": {},
            "promo_blacklist": set(),
            "promo_proven": set(),
            "net_sales_tested": False,
            "net_sales_test_day": 0,
            "ever_profitable": False,
            "hostile_reprobed": False,
            "last_reprobe_day": 0,
            "reprobe_queue": [],
            "regime_cut_day": 0,
            "crashed_pairs": {},
            "day_preds": {},
            "crash_days": [],
            "partner_init_price": {},
            "max_spend_seen": {},
            "d5_holdout_used": False,
        })
    _STATE["last_round"] = r


def _record_opening(obs):
    r = int(obs["round"])
    raw_idx = float(obs.get("category_interest_index", 100))
    cc = obs.get("category_cycle")
    smooth_idx = raw_idx
    if cc and isinstance(cc, dict) and cc.get("window_end", -1) >= r - 2:
        smooth_idx = 0.70 * raw_idx + 0.30 * float(cc.get("index", raw_idx))
    pb = obs.get("partner_board") or {}
    for s in SKUS:
        if s in pb and s not in _STATE["partner_init_price"]:
            cp0 = int(pb[s].get("contact_price_fen", 0))
            if cp0 > 0:
                _STATE["partner_init_price"][s] = cp0
    _STATE["obs_hist"][r] = {
        "raw_idx": raw_idx,
        "smooth_idx": max(30.0, smooth_idx),
        "rival_price": int(obs.get("rival_price_fen", 5600)),
        "rival_act": dict(obs.get("rival_activity") or {}),
        "active_disc": dict(obs.get("active_discounts_bps") or {}),
        "partner_board": {s: dict(pb[s]) for s in SKUS if s in pb},
    }


def _sanitize_action(action, obs):
    if not isinstance(action, dict):
        return {}
    r, rounds = int(obs["round"]), int(obs["rounds"])
    brem = int(obs["budget_remaining_fen"])
    assets = obs["asset_catalog"]
    avail_cap = int(obs["production_capacity"]["available"])
    existing_promos = obs.get("promotions") or []
    out, used = {}, 0

    res = action.get("research")
    if res in ("demand", "competition") and r <= rounds - 1 and used + RESEARCH_FEE <= brem:
        out["research"] = res
        used += RESEARCH_FEE
    else:
        out["research"] = None

    rlist = []
    ref_raw = action.get("refresh")
    if ref_raw is not None:
        ucap = 0
        for rf in ([ref_raw] if isinstance(ref_raw, dict) else list(ref_raw)):
            if len(rlist) >= 2:
                break
            if not isinstance(rf, dict):
                continue
            bid, rt = rf.get("base_asset_id"), rf.get("route")
            if not isinstance(bid, str) or bid not in assets:
                continue
            if rt == "edit":
                fee, cap, lead = EDIT_FEE, 1, 2
            elif rt == "reshoot":
                fee, cap, lead = RESHOOT_FEE, 2, 4
            else:
                continue
            if r + lead <= rounds and ucap + cap <= avail_cap and used + fee <= brem:
                rlist.append({"base_asset_id": bid, "route": rt})
                ucap += cap
                used += fee
    out["refresh"] = rlist if rlist else None

    plist = []
    promo_raw = action.get("promotion")
    if promo_raw is not None and r <= rounds - 3:
        seen_s, fd, td = set(), r + 1, r + 3
        for p in ([promo_raw] if isinstance(promo_raw, dict) else list(promo_raw)):
            if not isinstance(p, dict):
                continue
            psku, dbps = p.get("sku"), p.get("discount_bps")
            if psku not in SKUS or psku in seen_s or isinstance(dbps, bool) or not isinstance(dbps, int):
                continue
            dbps = max(0, min(10000, dbps))
            if any(ep["sku"] == psku and not (td < ep["from_day"] or fd > ep["through_day"]) for ep in existing_promos):
                continue
            plist.append({"sku": psku, "discount_bps": dbps})
            seen_s.add(psku)
    out["promotion"] = plist if plist else None

    clist, seen_ids, rem_ads = [], set(), max(0, brem - used)
    for c in (action.get("campaigns") or []):
        if len(clist) >= 6 or not isinstance(c, dict):
            break
        cid, sku, ch = c.get("id"), c.get("sku"), c.get("channel")
        aid, obj = c.get("asset_id"), c.get("objective")
        bf, tgt = c.get("budget_fen"), c.get("target_net_roas_bps")
        if cid not in SLOTS or cid in seen_ids or sku not in SKUS or ch not in CHANNELS:
            continue
        if obj not in ("new_customer", "net_sales") or not isinstance(aid, str) or aid not in assets or assets[aid]["sku"] != sku:
            continue
        if isinstance(bf, bool) or not isinstance(bf, (int, float)):
            continue
        bf = min(int(bf), rem_ads)
        if bf <= 0:
            continue
        tgt = 0 if (isinstance(tgt, bool) or not isinstance(tgt, (int, float))) else max(0, int(tgt))
        clist.append({"id": cid, "sku": sku, "channel": ch, "asset_id": aid, "objective": obj, "budget_fen": bf, "target_net_roas_bps": tgt})
        seen_ids.add(cid)
        rem_ads -= bf
    out["campaigns"] = clist
    return out


def _analyze_history(obs):
    r = int(obs["round"])
    catalog = obs["catalog"]
    assets = obs["asset_catalog"]
    reports = obs.get("reports") or []
    by_day = {rep["day"]: rep for rep in reports if isinstance(rep, dict) and "day" in rep}
    matured_by_day, partner_mat_by_day = {}, {}
    for rep in reports:
        mat = rep.get("matured")
        if mat and isinstance(mat, dict) and "order_day" in mat:
            matured_by_day[mat["order_day"]] = mat
        pmat = rep.get("partner_matured")
        if pmat and isinstance(pmat, dict) and "order_day" in pmat:
            partner_mat_by_day[pmat["order_day"]] = pmat

    refund_new = dict(DEFAULT_REFUND_NEW)
    sku_base_ref = dict(DEFAULT_REFUND_NEW)
    day_ref_new = {}
    sku_new_ratio = {s: 0.66 for s in SKUS}
    sku_new_share = dict(DEFAULT_SKU_MIX)
    mat_days = sorted(matured_by_day.keys())
    sku_ref_hist = {s: [] for s in SKUS}
    all_ref_hist = []
    for d in mat_days:
        mat = matured_by_day[d]
        ac = mat.get("all_customers") or {}
        if ac.get("signed_orders", 0) > 0:
            all_ref_hist.append((d, ac["signed_orders"], ac["refund_orders"]))
        bs = mat.get("by_sku") or {}
        disc_d = (by_day[d].get("public_market") or {}).get("promotion") or {} if d in by_day else {}
        day_ref_new[d] = {}
        for s in SKUS:
            if s in bs and "new" in bs[s]:
                ns, nr = bs[s]["new"].get("signed_orders", 0), bs[s]["new"].get("refund_orders", 0)
                es = (bs[s].get("existing") or {}).get("signed_orders", 0)
                sku_ref_hist[s].append((d, ns, nr, es, disc_d.get(s, 0)))
                day_ref_new[d][s] = _clamp((nr + DEFAULT_REFUND_NEW[s] * 18.0) / (ns + 18.0), 0.01, 0.90)
            else:
                day_ref_new[d][s] = DEFAULT_REFUND_NEW[s]
    for s in SKUS:
        hist = [x for x in sku_ref_hist[s] if x[1] > 0]
        if hist:
            num, den = DEFAULT_REFUND_NEW[s] * 40.0, 40.0
            for (d, ns, nr, es, db) in hist:
                w = 0.86 ** max(0, mat_days[-1] - d)
                num += w * nr
                den += w * ns
            r_long = num / den
            rec = hist[-2:]
            ns_rec, nr_rec = sum(x[1] for x in rec), sum(x[2] for x in rec)
            if ns_rec >= 30:
                r_rec = nr_rec / ns_rec
                se = math.sqrt(max(1e-4, r_long * (1.0 - r_long) / ns_rec))
                r_est = (0.90 * r_rec + 0.10 * r_long) if abs(r_rec - r_long) > max(0.05, 2.2 * se) else r_long
            else:
                r_est = r_long
            refund_new[s] = _clamp(r_est, 0.01, 0.90)
            np_h = [x for x in hist if x[4] == 0]
            sku_base_ref[s] = _clamp((sum(x[2] for x in np_h[-4:]) + DEFAULT_REFUND_NEW[s] * 25.0) / (sum(x[1] for x in np_h[-4:]) + 25.0), 0.01, 0.90) if np_h else refund_new[s]
            tn, te = sum(x[1] for x in hist), sum(x[3] for x in hist)
            if tn + te > 0:
                sku_new_ratio[s] = _clamp((tn + 8.0) / (tn + te + 13.0), 0.05, 0.98)
    global_ref_bump = 0.0
    if all_ref_hist:
        base_r = sum(x[2] for x in all_ref_hist) / max(1, sum(x[1] for x in all_ref_hist))
        for rep in reports[-3:]:
            od = rep["day"] - 2
            if od in by_day and od not in matured_by_day:
                so = by_day[od].get("signed_orders", 0)
                ru = (rep.get("after_sales") or {}).get("requested_units", 0)
                if so >= 80:
                    rr = ru / so
                    se = math.sqrt(max(1e-4, base_r * (1.0 - base_r) / so))
                    if rr - base_r > max(0.06, 2.8 * se):
                        global_ref_bump = max(global_ref_bump, min(0.55, rr - base_r))

    sku_zero_orders = None
    if 1 in by_day and by_day[1].get("media_spend_fen", 0) == 0:
        rep1 = by_day[1]
        i1 = max(0.35, _STATE["obs_hist"].get(1, {}).get("smooth_idx", 100.0) / 100.0)
        sku_zero_orders = {s: float((rep1.get("signed_by_sku") or {}).get(s, 0)) / i1 for s in SKUS}
        t1 = sum(sku_zero_orders.values())
        if t1 > 0:
            sku_new_share = {s: sku_zero_orders[s] / t1 for s in SKUS}
    if 1 in matured_by_day and 1 in by_day and by_day[1].get("media_spend_fen", 0) == 0:
        m1 = matured_by_day[1]
        nt = sum((m1.get("by_sku") or {}).get(s, {}).get("new", {}).get("signed_orders", 0) for s in SKUS)
        if nt > 0:
            sku_new_share = {s: (m1.get("by_sku") or {}).get(s, {}).get("new", {}).get("signed_orders", 0) / nt for s in SKUS}

    eng_ev, cum_asset_spend = {}, {}
    cpm_hist = {(ch, sc): [] for ch in ("feed", "intent") for sc in SCENES}
    p_price_hist = {s: [] for s in SKUS}
    p_need_hist = {s: [] for s in SKUS}
    daily_data = {}
    under_deliv_nc = {(s, c): [] for s in SKUS for c in ("feed", "intent")}
    for rep in reports:
        d = rep["day"]
        pm = rep.get("public_market") or {}
        disc = dict(pm.get("promotion") or {})
        own_p = pm.get("own_prices_fen") or {s: _eff_price(catalog, s, disc.get(s, 0)) for s in SKUS}
        ch_p = pm.get("channel_prices_fen") or {}
        for ch in ("feed", "intent"):
            if ch in ch_p:
                for sc in SCENES:
                    if ch_p[ch].get(sc, 0) > 0:
                        cpm_hist[(ch, sc)].append((d, float(ch_p[ch][sc])))
        oh = _STATE["obs_hist"].get(d, {})
        pb_d = oh.get("partner_board") or {}
        for s in SKUS:
            if s in pb_d and pb_d[s].get("contact_price_fen", 0) > 0:
                p_price_hist[s].append((d, float(pb_d[s]["contact_price_fen"])))
                p_need_hist[s].append((d, pb_d[s].get("need_fit", 100) / max(1, pb_d[s].get("respondents", 200))))
        act_by_slot = {c["id"]: c for c in ((rep.get("action") or {}).get("campaigns") or [])}
        deliv_by_slot = {cd["id"]: cd for cd in (rep.get("campaign_delivery") or [])}
        slot_deliv = []
        for sid, acfg in act_by_slot.items():
            cd = deliv_by_slot.get(sid, {})
            aid, sku, ch = acfg["asset_id"], acfg["sku"], acfg["channel"]
            obj, bud, tgt = acfg["objective"], int(acfg["budget_fen"]), int(acfg["target_net_roas_bps"])
            sp, imp = int(cd.get("spend_fen", 0)), int(cd.get("impressions", 0))
            es, eg = int(cd.get("engagement_sample", 0)), int(cd.get("engaged", 0))
            cum_asset_spend[aid] = cum_asset_spend.get(aid, 0) + sp
            if es > 0:
                eng_ev.setdefault(aid, []).append((d, es, eg, disc.get(sku, 0), sp))
            slot_deliv.append({"id": sid, "sku": sku, "channel": ch, "asset_id": aid, "objective": obj, "budget": bud, "target_roas": tgt, "spend": sp, "imp": imp, "es": es, "eg": eg})
            if ch in ("feed", "intent") and bud >= 250_000 and obj == "new_customer" and tgt <= 14000:
                under_deliv_nc[(sku, ch)].append(sp / max(1, bud))
        idx_f = max(0.35, oh.get("smooth_idx", 100.0) / 100.0)
        sbs = rep.get("signed_by_sku") or {}
        new_ord, new_gmv = float(rep.get("new_orders", 0)), float(rep.get("new_gross_gmv_fen", 0))
        if d in matured_by_day:
            mat = matured_by_day[d]
            y_tot = float(mat["new_customers"]["contribution_fen"])
            y_sku = {s: float(mat["by_sku"][s]["new"]["contribution_fen"]) for s in SKUS}
            n_sku_new = {s: float(mat["by_sku"][s]["new"]["signed_orders"]) for s in SKUS}
            r_eff_d = day_ref_new[d]
            is_matured = True
        else:
            raw_n = {s: max(0.0, float(sbs.get(s, 0))) * sku_new_ratio[s] for s in SKUS}
            tot_raw = sum(raw_n.values())
            if tot_raw > 0 and new_ord > 0:
                n_sku_new = {s: raw_n[s] * (new_ord / tot_raw) for s in SKUS}
                pred_gmv = sum(n_sku_new[s] * own_p[s] for s in SKUS)
                if pred_gmv > 0 and new_gmv > 0:
                    rp = new_gmv / pred_gmv
                    if rp > 1.03:
                        sh = min(0.35, (rp - 1.0) * 1.4)
                        n_sku_new["premium"] *= (1.0 + sh)
                        n_sku_new["travel"] *= max(0.25, 1.0 - sh)
                    elif rp < 0.97:
                        sh = min(0.35, (1.0 - rp) * 1.4)
                        n_sku_new["travel"] *= (1.0 + sh)
                        n_sku_new["premium"] *= max(0.25, 1.0 - sh)
                    ren = new_ord / max(1e-6, sum(n_sku_new.values()))
                    for s in SKUS:
                        n_sku_new[s] *= ren
            else:
                n_sku_new = {s: new_ord * sku_new_share[s] for s in SKUS}
            r_eff_d = {s: min(0.92, refund_new[s] + (global_ref_bump if d >= r - 3 else 0.0)) for s in SKUS}
            y_sku = {s: n_sku_new[s] * _unit_contrib(catalog, s, own_p[s], r_eff_d[s]) for s in SKUS}
            y_tot = sum(y_sku.values())
            is_matured = False
        spend_by_sc = {(s, c): 0.0 for s in SKUS for c in CHANNELS}
        spend_by_sco = {(s, c, o): 0.0 for s in SKUS for c in CHANNELS for o in ("new_customer", "net_sales")}
        sku_asset_spend = {s: {} for s in SKUS}
        for sd in slot_deliv:
            if sd["spend"] > 0:
                sc_k = (sd["sku"], sd["channel"])
                spend_by_sc[sc_k] += sd["spend"]
                spend_by_sco[(sd["sku"], sd["channel"], sd["objective"])] += sd["spend"]
                sku_asset_spend[sd["sku"]][sd["asset_id"]] = sku_asset_spend[sd["sku"]].get(sd["asset_id"], 0.0) + sd["spend"]
        for sc_k, tot_sp in spend_by_sc.items():
            if tot_sp > _STATE["max_spend_seen"].get(sc_k, 0.0):
                _STATE["max_spend_seen"][sc_k] = tot_sp
        daily_data[d] = {
            "day": d, "idx_f": idx_f, "disc": disc, "own_p": own_p, "r_eff": r_eff_d,
            "rival_p": oh.get("rival_price", 5600), "rival_act": oh.get("rival_act") or {},
            "sbs": {s: float(sbs.get(s, 0)) for s in SKUS}, "new_ord": new_ord,
            "y_tot": y_tot, "y_sku": y_sku, "n_sku_new": n_sku_new, "is_matured": is_matured,
            "media_spend": float(rep.get("media_spend_fen", 0)),
            "spend_by_sc": spend_by_sc, "spend_by_sco": spend_by_sco,
            "sku_asset_spend": sku_asset_spend, "slot_deliv": slot_deliv,
            "partner_board": pb_d, "ch_p": ch_p,
        }
    _STATE["creative_cum_spend"] = cum_asset_spend

    ref_cpm = {k: (sorted(v for _, v in h[:5])[len(h[:5]) // 2] if h else 1.0) for k, h in cpm_hist.items()}
    ref_partner_p, ref_partner_nf = {}, {}
    obs_pb = obs.get("partner_board") or {}
    for s in SKUS:
        hp = p_price_hist[s]
        fp = float((obs_pb.get(s) or {}).get("contact_price_fen", 1))
        ref_partner_p[s] = max(1.0, sorted(v for _, v in hp[:4])[len(hp[:4]) // 2] if hp else fp)
        hn = p_need_hist[s]
        ref_partner_nf[s] = (sum(v for _, v in hn[:4]) / len(hn[:4])) if hn else 0.65

    asset_eng_rate, asset_fatigue = {}, {}
    for aid, evs in eng_ev.items():
        nd = [(d, es, eg) for (d, es, eg, db, sp) in evs if db == 0 and sp > 0]
        ul = nd if nd else [(d, es, eg) for (d, es, eg, db, sp) in evs if sp > 0]
        if not ul:
            continue
        e_s, e_g = sum(x[1] for x in ul[:2]), sum(x[2] for x in ul[:2])
        l_s, l_g = sum(x[1] for x in ul[-2:]), sum(x[2] for x in ul[-2:])
        early_r = (e_g + 2.5) / (e_s + 20.0)
        late_r = (l_g + 2.5) / (l_s + 20.0)
        asset_eng_rate[aid] = (sum(x[2] for x in ul) + 2.5) / (sum(x[1] for x in ul) + 20.0)
        peak = max(_STATE["creative_peak_eng"].get(aid, 0.0), early_r)
        _STATE["creative_peak_eng"][aid] = peak
        asset_fatigue[aid] = _clamp(late_r / peak, 0.20, 1.05) if (l_s >= 120 and peak > 0.04) else 1.0
    sku_base_eng = {s: (sum(asset_eng_rate[a] for a in asset_eng_rate if a in assets and assets[a]["sku"] == s) / max(1, sum(1 for a in asset_eng_rate if a in assets and assets[a]["sku"] == s))) or 0.12 for s in SKUS}
    asset_conv_prior = {}
    for aid, am in assets.items():
        rel = asset_eng_rate[aid] / max(0.04, sku_base_eng[am["sku"]]) if aid in asset_eng_rate else 1.0
        q0 = _clamp(0.94 + 0.06 * rel, 0.94, 1.06)
        if am["route"] == "reshoot":
            q0 *= 1.18
        elif am["route"] == "edit":
            q0 *= 1.07
        asset_conv_prior[aid] = q0

    sorted_days = sorted(daily_data.keys())
    zero_days = [d for d in sorted_days if daily_data[d]["media_spend"] == 0 and sum(daily_data[d]["disc"].values()) == 0]
    d1_d5_agree = True
    d5_has_excess = False
    d4_had_feed = (4 in daily_data and sum(daily_data[4]["spend_by_sc"][(s, "feed")] for s in SKUS) > 200_000)
    if 1 in daily_data and 5 in daily_data and daily_data[5]["media_spend"] == 0:
        e1 = daily_data[1]["y_tot"] / max(0.35, daily_data[1]["idx_f"])
        e5 = daily_data[5]["y_tot"] / max(0.35, daily_data[5]["idx_f"])
        if e1 > 0 and e5 > 1.12 * e1:
            d5_has_excess = True
            d1_d5_agree = False
        elif e1 > 0 and e5 < 0.86 * e1:
            d1_d5_agree = False
    # Exclude Day 5 from organic baseline if Day 4 had feed spend & Day 5 spiked (prevents carryover poisoning!)
    clean_zero_days = [d for d in zero_days if not (d == 5 and d5_has_excess and d4_had_feed)]
    if not clean_zero_days:
        clean_zero_days = zero_days
    org_ord_base = {s: 0.0 for s in SKUS}
    if clean_zero_days:
        for s in SKUS:
            org_ord_base[s] = sum(daily_data[d]["n_sku_new"][s] / daily_data[d]["idx_f"] for d in clean_zero_days) / len(clean_zero_days)
    elif sorted_days:
        dm = min(daily_data.values(), key=lambda x: x["media_spend"])
        for s in SKUS:
            org_ord_base[s] = dm["n_sku_new"][s] / dm["idx_f"]

    org_contrib_day = sum(max(0.0, org_ord_base[s] * _unit_contrib(catalog, s, catalog[s]["price_fen"], sku_base_ref[s])) for s in SKUS)
    scale_anchor = max(600_000.0, org_contrib_day)
    k_prior = {}
    for s in SKUS:
        k_prior[(s, "feed")] = max(1_400_000.0, scale_anchor * 2.1)
        k_prior[(s, "intent")] = max(850_000.0, scale_anchor * 1.0)
        k_prior[(s, "opt_in")] = max(1_200_000.0, scale_anchor * 1.9)

    partner_roi_cap = {s: 99.0 for s in SKUS}
    zero_p_days = [d for d in partner_mat_by_day if d in daily_data and sum(daily_data[d]["spend_by_sc"][(s, "opt_in")] for s in SKUS) == 0]
    if zero_p_days:
        pm_bk = {s: sum((partner_mat_by_day[d].get("by_sku") or {}).get(s, {}).get("kept_orders", 0) / daily_data[d]["idx_f"] for d in zero_p_days) / len(zero_p_days) for s in SKUS}
        for s in SKUS:
            spd = [d for d in partner_mat_by_day if d in daily_data and daily_data[d]["spend_by_sc"][(s, "opt_in")] >= 200_000]
            if spd:
                t_sp = sum(daily_data[d]["spend_by_sc"][(s, "opt_in")] for d in spd)
                lift_k = sum(max(0.0, (partner_mat_by_day[d].get("by_sku") or {}).get(s, {}).get("kept_orders", 0) - pm_bk[s] * daily_data[d]["idx_f"] + 2.0 * math.sqrt(max(4.0, pm_bk[s] * daily_data[d]["idx_f"] + (partner_mat_by_day[d].get("by_sku") or {}).get(s, {}).get("kept_orders", 0)))) for d in spd)
                m_kept = catalog[s]["price_fen"] - catalog[s]["retained_fee_fen"] - catalog[s]["unit_cost_fen"] / max(0.2, 1.0 - refund_new[s])
                partner_roi_cap[s] = max(0.1, (lift_k * max(100.0, m_kept)) / max(1.0, t_sp))

    cut_day = _STATE.get("regime_cut_day", 0)
    regime_alert = False
    shock_brake = set()
    if sorted_days:
        d_last = sorted_days[-1]
        dd_l = daily_data[d_last]
        ns_day_chk = _STATE.get("net_sales_test_day", 0)
        if d_last in _STATE["day_preds"] and d_last >= 8 and d_last != ns_day_chk and sum(dd_l["disc"].values()) == 0:
            p_org, p_inc, p_sd = _STATE["day_preds"][d_last]
            err_l = dd_l["y_tot"] - (p_org + p_inc)
            if p_inc >= 1_200_000 and dd_l["media_spend"] >= 1_200_000:
                if err_l < -max(0.38 * p_inc, 1.75 * p_sd):
                    if d_last not in _STATE["crash_days"]:
                        _STATE["crash_days"].append(d_last)
                    if err_l < -0.45 * p_inc:
                        for p_k, sp_v in dd_l["spend_by_sc"].items():
                            if sp_v >= 0.25 * dd_l["media_spend"]:
                                shock_brake.add(p_k)
                                _STATE["crashed_pairs"][p_k] = d_last
                recent_crashes = [cd for cd in _STATE["crash_days"] if cd >= d_last - 2]
                if len(recent_crashes) >= 2:
                    regime_alert = True
                    first_c = recent_crashes[0]
                    if cut_day < first_c:
                        cut_day = first_c
                        _STATE["regime_cut_day"] = cut_day
                        _STATE["reprobe_queue"] = ["opt_in", "feed", "intent"]
                        _STATE["crash_days"].clear()

    pairs = [(s, c) for s in SKUS for c in CHANNELS]
    pair_idx = {p: i for i, p in enumerate(pairs)}
    latest_day = max(sorted_days) if sorted_days else 0
    asset_conv = dict(asset_conv_prior)

    def _day_mult(dd, sku, ch):
        sc = SKU_TO_SCENE[sku]
        if ch == "opt_in":
            pb = dd["partner_board"].get(sku)
            if pb and pb.get("contact_price_fen", 0) > 0:
                nf = pb.get("need_fit", 100) / max(1, pb.get("respondents", 200))
                cp_m = _clamp(ref_partner_p[sku] / pb["contact_price_fen"], 0.15, 3.2) * _clamp(nf / max(0.15, ref_partner_nf[sku]), 0.25, 1.45)
            else:
                cp_m = 1.0
        else:
            cp = (dd["ch_p"].get(ch) or {}).get(sc, 0)
            cp_m = _clamp((ref_cpm[(ch, sc)] / cp) ** 0.55, 0.45, 1.8) if (cp > 0 and ref_cpm[(ch, sc)] > 0) else 1.0
        ra = dd["rival_act"].get(sc, "quiet")
        ra_m = 0.80 if ra == "heavy" else (0.92 if ra == "active" else 1.0)
        m0 = _unit_contrib(catalog, sku, catalog[sku]["price_fen"], DEFAULT_REFUND_NEW[sku])
        mt = _unit_contrib(catalog, sku, dd["own_p"][sku], dd["r_eff"][sku])
        m_mult = _clamp(mt / max(200.0, m0), -0.4, 1.6)
        cn, cd = 0.0, 0.0
        for sd in dd["slot_deliv"]:
            if sd["sku"] == sku and sd["channel"] == ch and sd["spend"] > 0:
                a = sd["asset_id"]
                cn += sd["spend"] * asset_conv.get(a, 1.0) * asset_fatigue.get(a, 1.0)
                cd += sd["spend"]
        c_m = (cn / cd) if cd > 0 else 1.0
        return cp_m * ra_m * m_mult * (dd["idx_f"] ** 0.28) * c_m

    def _build_phi(k_mult, gamma):
        raw = {}
        for d in sorted_days:
            dd = daily_data[d]
            raw[d] = {(s, c): (_phi_log(dd["spend_by_sc"][(s, c)], k_prior[(s, c)] * k_mult * dd["idx_f"]) * _day_mult(dd, s, c) if dd["spend_by_sc"][(s, c)] > 0 else 0.0) for (s, c) in pairs}
        if gamma <= 0.0:
            return raw
        out = {}
        for d in sorted_days:
            out[d] = {}
            for (s, c) in pairs:
                g = gamma if c == "feed" else (0.30 * gamma if c == "opt_in" else 0.0)
                if g <= 0.0:
                    out[d][(s, c)] = raw[d][(s, c)]
                else:
                    out[d][(s, c)] = (1.0 - g) * raw[d][(s, c)] + 0.70 * g * raw.get(d - 1, {}).get((s, c), 0.0) + 0.30 * g * raw.get(d - 2, {}).get((s, c), 0.0)
        return out

    def _exp_org_tot(dd):
        return sum(org_ord_base[s] * dd["idx_f"] * _unit_contrib(catalog, s, dd["own_p"][s], dd["r_eff"][s]) for s in SKUS)

    iso_roi = {p: [] for p in pairs}
    if cut_day == 0 and (d1_d5_agree or (d5_has_excess and d4_had_feed)):
        for d in sorted_days:
            if d > 4:
                continue
            dd = daily_data[d]
            if dd["media_spend"] <= 0 or sum(dd["disc"].values()) > 0:
                continue
            chs = {c for (s, c), sp in dd["spend_by_sc"].items() if sp > 0}
            if len(chs) == 1:
                ch = next(iter(chs))
                exc_tot = dd["y_tot"] - _exp_org_tot(dd)
                rw = {}
                for s in SKUS:
                    sp = dd["spend_by_sc"][(s, ch)]
                    if sp <= 0:
                        rw[s] = 0.0
                    else:
                        bs = (sku_zero_orders[s] if sku_zero_orders else org_ord_base[s] / max(0.1, sku_new_ratio[s])) * dd["idx_f"]
                        ms = max(100.0, _unit_contrib(catalog, s, dd["own_p"][s], dd["r_eff"][s]))
                        rw[s] = max(0.0, dd["sbs"][s] - bs) * ms
                trw = sum(rw.values())
                tsp = sum(dd["spend_by_sc"][(s, ch)] for s in SKUS)
                for s in SKUS:
                    sp = dd["spend_by_sc"][(s, ch)]
                    if sp > 0:
                        exc_s = exc_tot * ((0.78 * rw[s] / trw + 0.22 * sp / max(1.0, tsp)) if trw > 0 else sp / max(1.0, tsp))
                        eff = _phi_log(sp, k_prior[(s, ch)] * dd["idx_f"]) * _day_mult(dd, s, ch)
                        if eff > 10_000:
                            iso_roi[(s, ch)].append(_clamp(exc_s / eff, -0.4, 5.5))

    max_rel_spend = max((daily_data[d]["spend_by_sc"][p] / max(1.0, k_prior[p] * daily_data[d]["idx_f"]) for d in sorted_days for p in pairs), default=0.0)
    ns_day = _STATE.get("net_sales_test_day", 0)

    def _fit_joint(k_mult, gamma, recency_decay=0.86, use_iso=True):
        phi_s = _build_phi(k_mult, gamma)
        use_drift = len(sorted_days) >= 9
        n_p = len(pairs) + (2 if use_drift else 1)
        pm, pp = [], []
        for p in pairs:
            if use_iso and iso_roi[p] and gamma == 0.0 and cut_day == 0:
                avg_i = sum(iso_roi[p]) / len(iso_roi[p])
                pm.append(_clamp(0.85 * avg_i + 0.15 * 0.85, 0.0, 4.5))
                pp.append(0.24)
            else:
                pm.append(0.85)
                pp.append(0.18 if cut_day > 0 else 0.35)
        pm.append(0.0)
        pp.append(3.0 if (not d1_d5_agree and gamma == 0.0) else (14.0 if len(sorted_days) >= 5 else 30.0))
        if use_drift:
            pm.append(0.0)
            pp.append(32.0)
        scale = max(1e5, scale_anchor)
        mid_d = 0.5 * (sorted_days[0] + latest_day) if sorted_days else 1.0
        X, y, ws, days_used = [], [], [], []
        for d in sorted_days:
            dd = daily_data[d]
            if sum(dd["disc"].values()) > 0 and not dd["is_matured"]:
                continue
            if d == ns_day and ns_day > 0:
                continue
            exp_o = _exp_org_tot(dd)
            row = [phi_s[d][p] / scale for p in pairs]
            row.append(exp_o / scale)
            if use_drift:
                row.append((exp_o / scale) * ((d - mid_d) / 10.0))
            age = max(0, latest_day - d)
            w = (recency_decay ** age) * (1.0 if dd["is_matured"] else 0.78)
            if cut_day > 0 and d < cut_day:
                w *= 0.02
            if d == 1 and not d1_d5_agree and not (d5_has_excess and d4_had_feed):
                w *= 0.10
            if sum(dd["disc"].values()) > 0:
                w *= 0.25
            X.append(row)
            y.append((dd["y_tot"] - exp_o) / scale)
            ws.append(w)
            days_used.append(d)
        if not X:
            return pm[:len(pairs)], 0.0, 0.0, 0.0, []
        sol = _ridge_fit(X, y, ws, pm, pp)
        th = [_clamp(v, -0.3, 5.0) for v in sol[:len(pairs)]]
        b0 = _clamp(sol[len(pairs)], -0.45, 0.55)
        bd = _clamp(sol[len(pairs) + 1] / 10.0, -0.035, 0.035) if use_drift else 0.0
        resids, sse, wsum = [], 0.0, 0.0
        for row, yi, wi, d in zip(X, y, ws, days_used):
            err = yi - sum(row[j] * sol[j] for j in range(n_p))
            resids.append((d, err * scale, daily_data[d]["media_spend"]))
            sse += wi * err * err
            wsum += wi
        g_pen = (1.08 if (d5_has_excess and d4_had_feed) else 1.32) if gamma > 0 else 1.0
        pen = (1.0 + 0.14 * (math.log(k_mult) ** 2)) * g_pen
        return th, b0, bd, (sse / max(1e-6, wsum)) * pen, resids

    km_grid = (0.45, 0.85, 1.0, 1.8, 3.5) if max_rel_spend >= 0.65 else (0.85, 1.0, 1.8, 3.5)
    gm_grid = (0.0, 0.42) if (len(sorted_days) >= 5 and (d5_has_excess or not d1_d5_agree or len(sorted_days) >= 8)) else (0.0,)
    best_km, best_gamma, best_loss = 1.0, 0.0, 1e30
    best_th, best_b0, best_bd, best_resids = [0.85] * len(pairs), 0.0, 0.0, []
    if len(sorted_days) >= 5:
        for km in km_grid:
            for gm in gm_grid:
                th, b0, bd, loss, resids = _fit_joint(km, gm, use_iso=(cut_day == 0 and gm == 0.0 and len(sorted_days) <= 7 and d1_d5_agree))
                if loss < best_loss:
                    best_loss, best_km, best_gamma = loss, km, gm
                    best_th, best_b0, best_bd, best_resids = th, b0, bd, resids
    else:
        best_th, best_b0, best_bd, best_loss, best_resids = _fit_joint(1.0, 0.0, use_iso=(cut_day == 0 and d1_d5_agree))

    mid_d = 0.5 * (sorted_days[0] + latest_day) if sorted_days else 1.0
    phi_b = _build_phi(best_km, best_gamma)
    a_num = {a: asset_conv_prior[a] * 2.0 for a in assets}
    a_den = {a: 2.0 for a in assets}
    d_num = {s: {dn: 2.2 for dn in DIRECTIONS} for s in SKUS}
    d_den = {s: {dn: 2.2 for dn in DIRECTIONS} for s in SKUS}
    for d in sorted_days:
        dd = daily_data[d]
        if sum(dd["disc"].values()) > 0 or (cut_day > 0 and d < cut_day):
            continue
        org_m = max(0.35, 1.0 + best_b0 + best_bd * (d - mid_d))
        for s in SKUS:
            tsp = sum(dd["spend_by_sc"][(s, c)] for c in CHANNELS)
            if tsp < 250_000:
                continue
            exp_so = org_ord_base[s] * org_m * dd["idx_f"] * _unit_contrib(catalog, s, dd["own_p"][s], dd["r_eff"][s])
            pred_i = sum(phi_b[d][(s, c)] * max(0.18, best_th[pair_idx[(s, c)]]) for c in CHANNELS)
            if pred_i < 150_000:
                continue
            rat = _clamp((dd["y_sku"][s] - exp_so) / pred_i, 0.22, 2.30)
            wd = 1.25 if dd["is_matured"] else 0.78
            for a, asp in dd["sku_asset_spend"][s].items():
                sh = asp / tsp
                if sh >= 0.30 and a in assets:
                    iq = _clamp(asset_conv[a] * rat, 0.28, 2.15)
                    wt = wd * (sh ** 1.25) * min(2.0, tsp / 1_500_000.0)
                    a_num[a] += wt * iq
                    a_den[a] += wt
                    dn = assets[a]["direction"]
                    if dn in d_num[s]:
                        d_num[s][dn] += 0.65 * wt * iq
                        d_den[s][dn] += 0.65 * wt
    dir_conv = {s: {dn: d_num[s][dn] / d_den[s][dn] for dn in DIRECTIONS} for s in SKUS}
    for a, am in assets.items():
        s, dn = am["sku"], am["direction"]
        if a_den[a] > 2.05:
            asset_conv[a] = _clamp(0.75 * (a_num[a] / a_den[a]) + 0.25 * dir_conv[s].get(dn, 1.0), 0.32, 2.05)
        else:
            rb = 1.18 if am["route"] == "reshoot" else (1.07 if am["route"] == "edit" else 1.0)
            asset_conv[a] = _clamp(0.50 * asset_conv_prior[a] + 0.50 * dir_conv[s].get(dn, 1.0) * rb, 0.35, 2.05)

    best_th, best_b0, best_bd, _, best_resids = _fit_joint(best_km, best_gamma, recency_decay=(0.55 if regime_alert else 0.86), use_iso=(cut_day == 0 and best_gamma == 0.0 and len(sorted_days) <= 7 and d1_d5_agree))

    mat_np = [d for d in sorted_days if daily_data[d]["is_matured"] and sum(daily_data[d]["disc"].values()) == 0 and (cut_day == 0 or d >= cut_day)]
    sku_mat_roi = {}
    if len(mat_np) >= 3:
        phi_m = _build_phi(best_km, best_gamma)
        scale = max(1e5, scale_anchor)
        for s in SKUS:
            Xs, ys, ws = [], [], []
            for d in mat_np:
                dd = daily_data[d]
                org_m = max(0.35, 1.0 + best_b0 + best_bd * (d - mid_d))
                exp_s = org_ord_base[s] * org_m * dd["idx_f"] * _unit_contrib(catalog, s, dd["own_p"][s], dd["r_eff"][s])
                ys.append((dd["y_sku"][s] - exp_s) / scale)
                Xs.append([phi_m[d][(s, c)] / scale for c in CHANNELS])
                ws.append(0.84 ** max(0, latest_day - d))
            th_s = _ridge_fit(Xs, ys, ws, [best_th[pair_idx[(s, c)]] for c in CHANNELS], [0.28, 0.28, 0.28])
            for ci, c in enumerate(CHANNELS):
                sku_mat_roi[(s, c)] = _clamp(th_s[ci], -0.3, 5.0)

    roi_hat = {}
    for p in pairs:
        rs = best_th[pair_idx[p]]
        if p in sku_mat_roi:
            rm = sku_mat_roi[p]
            roi_hat[p] = (0.72 * rs + 0.28 * rm) if (rs > rm + 0.35) else (0.48 * rs + 0.52 * rm)
        else:
            roi_hat[p] = rs
        if p[1] == "opt_in":
            roi_hat[p] = min(roi_hat[p], partner_roi_cap[p[0]])
    for pk, cd in list(_STATE["crashed_pairs"].items()):
        if r - cd <= 4 and pk in roi_hat:
            roi_hat[pk] = min(roi_hat[pk], 0.65)
    if any(v > 1.15 for v in roi_hat.values()):
        _STATE["ever_profitable"] = True

    net_sales_mult = {p: 0.0 for p in pairs}
    if ns_day > 0 and ns_day in daily_data:
        dd_ns = daily_data[ns_day]
        org_m = max(0.35, 1.0 + best_b0 + best_bd * (ns_day - mid_d))
        exp_o = _exp_org_tot(dd_ns) * org_m
        tot_ns_sp = sum(dd_ns["spend_by_sco"][(s, "feed", "net_sales")] for s in SKUS)
        if tot_ns_sp > 200_000:
            raw_ns_roi = (dd_ns["y_tot"] - exp_o) / tot_ns_sp
            nc_feed_roi = sum(max(0.1, roi_hat[(s, "feed")]) for s in SKUS) / 3.0
            if raw_ns_roi > 1.08 and raw_ns_roi > nc_feed_roi * 1.12:
                for s in SKUS:
                    net_sales_mult[(s, "feed")] = _clamp(raw_ns_roi / max(0.35, roi_hat[(s, "feed")]), 1.08, 3.0)
                    net_sales_mult[(s, "intent")] = _clamp(raw_ns_roi / max(0.35, roi_hat[(s, "intent")]), 1.05, 2.5) * 0.85

    promo_eval = {}
    for s in SKUS:
        p_days = [d for d in sorted_days if daily_data[d]["disc"].get(s, 0) > 0 and daily_data[d]["is_matured"]]
        if p_days:
            p_days.sort()
            latest_p = p_days[-3:]
            np_days = [d for d in sorted_days if daily_data[d]["disc"].get(s, 0) == 0 and daily_data[d]["is_matured"]]
            np_days.sort(key=lambda d: abs(d - latest_p[0]))
            ref_days = np_days[:4]
            m0 = _unit_contrib(catalog, s, catalog[s]["price_fen"], sku_base_ref[s])
            el_list, rb_list, net_gain_list = [], [], []
            for d in latest_p:
                dd = daily_data[d]
                db = dd["disc"][s] / 10000.0
                mat_s = matured_by_day[d]["by_sku"][s]["new"]
                act_o = float(mat_s["signed_orders"])
                act_r = mat_s["refund_orders"] / max(1, mat_s["signed_orders"])
                rb_list.append(act_r - sku_base_ref[s])
                if ref_days:
                    avg_ref_org = sum(max(0.0, matured_by_day[rd]["by_sku"][s]["new"]["signed_orders"] - sum(phi_b[rd][(s, c)] * max(0.0, roi_hat[(s, c)]) for c in CHANNELS) / max(100.0, m0)) / daily_data[rd]["idx_f"] for rd in ref_days) / len(ref_days)
                else:
                    avg_ref_org = org_ord_base[s]
                ad_o_d = sum(phi_b[d][(s, c)] * max(0.0, roi_hat[(s, c)]) for c in CHANNELS) / max(100.0, m0)
                base_o = max(1.0, avg_ref_org * dd["idx_f"] + ad_o_d)
                m1 = _unit_contrib(catalog, s, dd["own_p"][s], act_r)
                net_gain_list.append(act_o * m1 - base_o * m0)
                if db >= 0.04:
                    el_list.append((act_o / base_o - 1.0) / db)
            store_deltas = []
            for d in latest_p:
                dd = daily_data[d]
                org_m = max(0.35, 1.0 + best_b0 + best_bd * (d - mid_d))
                exp_np_o = sum(org_ord_base[x] * org_m * dd["idx_f"] * _unit_contrib(catalog, x, catalog[x]["price_fen"], sku_base_ref[x]) for x in SKUS)
                exp_ad = sum(phi_b[d][p] * max(0.0, roi_hat[p]) for p in pairs)
                store_deltas.append(dd["y_tot"] - (exp_np_o + exp_ad))
            promo_eval[s] = {
                "elast": _clamp(sum(el_list) / len(el_list) if el_list else 0.0, -1.0, 8.0),
                "avg_ref_bump": sum(rb_list) / len(rb_list),
                "avg_sku_delta": sum(net_gain_list) / len(net_gain_list),
                "avg_store_delta": sum(store_deltas) / len(store_deltas),
                "last_dbps": daily_data[latest_p[-1]]["disc"][s],
            }

    if sorted_days:
        dy = sorted_days[-1]
        ddy = daily_data[dy]
        res_ok = True
        if best_resids and best_resids[-1][0] == dy and ddy["media_spend"] > 1_000_000:
            res_ok = best_resids[-1][1] > -0.18 * ddy["media_spend"]
        for sd in ddy["slot_deliv"]:
            ch = sd["channel"]
            if ch not in ("feed", "intent") or sd["budget"] < 300_000:
                continue
            key = (sd["sku"], ch)
            ctrl = _STATE["troas_ctrl"].setdefault(key, {"cur": 14000, "ceil": 26000, "last_up": 0})
            fill = sd["spend"] / max(1, sd["budget"])
            tgt = sd["target_roas"]
            prev_max = _STATE["max_spend_seen"].get(key, 0.0)
            likely_supply_cap = (fill >= 0.72 and sd["spend"] >= 0.96 * prev_max and sd["budget"] > 1.25 * max(1.0, prev_max) and sd["spend"] >= 3_500_000)
            if fill < 0.86 and tgt > 0 and not likely_supply_cap:
                ctrl["ceil"] = max(0, tgt - 1500)
                ctrl["cur"] = max(0, min(ctrl["ceil"], tgt - 4500))
            elif fill >= 0.94 and res_ok and tgt < ctrl["ceil"] and dy >= 5:
                ctrl["cur"] = min(ctrl["ceil"], tgt + 4000)
                ctrl["last_up"] = dy

    max_proven_spend = {p: 0.0 for p in pairs}
    last_active_day = {p: 0 for p in pairs}
    last_marginal_bad = set()
    for d in sorted_days:
        if cut_day > 0 and d < cut_day:
            continue
        dd = daily_data[d]
        for p in pairs:
            sp = dd["spend_by_sc"][p]
            if sp > 100_000:
                last_active_day[p] = d
                if p not in shock_brake and sp > max_proven_spend[p]:
                    max_proven_spend[p] = sp
    if len(mat_np) >= 4:
        for p in pairs:
            pts = []
            for d in mat_np:
                dd = daily_data[d]
                sp = dd["spend_by_sc"][p]
                if sp > 150_000:
                    org_m = max(0.35, 1.0 + best_b0 + best_bd * (d - mid_d))
                    exp_s = org_ord_base[p[0]] * org_m * dd["idx_f"] * _unit_contrib(catalog, p[0], dd["own_p"][p[0]], dd["r_eff"][p[0]])
                    pts.append((sp, dd["y_sku"][p[0]] - exp_s))
            if len(pts) >= 2:
                pts.sort()
                if pts[-1][0] > pts[0][0] * 1.45 and (pts[-1][1] - pts[0][1]) / max(1.0, pts[-1][0] - pts[0][0]) < 0.65:
                    last_marginal_bad.add(p)

    resid_sd = math.sqrt(max((0.12 * scale_anchor) ** 2, sum(x[1] * x[1] for x in best_resids) / max(1, len(best_resids)))) if best_resids else 0.15 * scale_anchor
    return {
        "daily_data": daily_data, "refund_new": refund_new, "sku_base_ref": sku_base_ref,
        "global_ref_bump": global_ref_bump, "org_ord_base": org_ord_base, "org_contrib_day": org_contrib_day,
        "scale_anchor": scale_anchor, "sku_zero_orders": sku_zero_orders,
        "ref_cpm": ref_cpm, "ref_partner_p": ref_partner_p, "ref_partner_nf": ref_partner_nf,
        "asset_fatigue": asset_fatigue, "asset_conv": asset_conv, "dir_conv": dir_conv,
        "roi_hat": roi_hat, "k_est": {p: k_prior[p] * best_km for p in pairs},
        "best_gamma": best_gamma, "best_b0": best_b0, "best_bd": best_bd, "mid_d": mid_d,
        "max_proven_spend": max_proven_spend, "last_active_day": last_active_day,
        "last_marginal_bad": last_marginal_bad, "shock_brake": shock_brake,
        "regime_alert": regime_alert, "promo_eval": promo_eval, "under_deliv_nc": under_deliv_nc,
        "net_sales_mult": net_sales_mult, "resid_sd": resid_sd,
    }


def _probe_budgets(info, obs):
    brem = int(obs["budget_remaining_fen"])
    catalog = obs["catalog"]
    s0 = info["sku_zero_orders"]
    if s0 and sum(s0.values()) > 0:
        tot_c = sum(s0[s] * _unit_contrib(catalog, s, catalog[s]["price_fen"], DEFAULT_REFUND_NEW[s]) for s in SKUS)
        day_tot = 2_400_000 if tot_c < 1_800_000 else (3_400_000 if tot_c < 10_000_000 else (4_800_000 if tot_c < 25_000_000 else 6_600_000))
    else:
        day_tot = 3_000_000
    day_tot = min(day_tot, brem // 16)
    tot_s = sum(s0.values()) if s0 else 0.0
    raw_w = {s: (_clamp(math.sqrt((s0[s] / tot_s) / 0.33), 0.72, 1.32) if tot_s > 0 else 1.0) for s in SKUS}
    ws = sum(raw_w.values())
    return {s: max(250_000, int(day_tot * (raw_w[s] / ws))) for s in SKUS}


def _pick_best_asset(sku, obs, info, prefer_offer=False):
    assets = obs["asset_catalog"]
    cands = [a for a, am in assets.items() if am["sku"] == sku]
    if not cands:
        return None
    tried = _STATE["creative_tried"].setdefault(sku, set())
    cum_s = _STATE["creative_cum_spend"]
    aconv, afat = info["asset_conv"], info["asset_fatigue"]
    disc_bps = (obs.get("active_discounts_bps") or {}).get(sku, 0)
    fresh = [a for a in cands if assets[a]["route"] in ("edit", "reshoot") and a not in tried]
    if fresh:
        fresh.sort(key=lambda a: (0 if assets[a]["route"] == "reshoot" else 1, -assets[a].get("available_day", 0)))
        return fresh[0]
    best_a, best_sc = cands[0], -1e9
    for a in cands:
        am = assets[a]
        soft_f = 0.78 + 0.22 * math.exp(-cum_s.get(a, 0) / 38_000_000.0)
        off_b = (1.0 + 0.22 * (disc_bps / 1000.0)) if (prefer_offer and am["direction"] == "offer" and disc_bps > 0) else 1.0
        sc = aconv.get(a, 1.0) * min(1.0, afat.get(a, 1.0)) * soft_f * off_b
        if sc > best_sc:
            best_sc, best_a = sc, a
    return best_a


def _decide_refresh(obs, info, alloc_by_sku):
    r, rounds = int(obs["round"]), int(obs["rounds"])
    avail_cap = int(obs["production_capacity"]["available"])
    brem = int(obs["budget_remaining_fen"])
    days_left = rounds - r + 1
    if avail_cap <= 0 or r + 2 > rounds or days_left < 6 or brem < 15_000_000:
        return None
    assets = obs["asset_catalog"]
    cum_s = _STATE["creative_cum_spend"]
    afat, aconv = info["asset_fatigue"], info["asset_conv"]
    in_flight = {assets[j["base_asset_id"]]["sku"] for j in (obs.get("production_queue") or []) if j.get("base_asset_id") in assets}
    ranked = []
    for s in SKUS:
        if s in in_flight or alloc_by_sku.get(s, 0) <= 0:
            continue
        rem_sp = alloc_by_sku[s] * max(1, days_left - 2)
        if rem_sp < 25_000_000:
            continue
        sa = [a for a, am in assets.items() if am["sku"] == s]
        if not sa:
            continue
        base_a = max(sa, key=lambda a: (aconv.get(a, 1.0), 1 if assets[a]["route"] == "reshoot" else 0))
        cur_a = _pick_best_asset(s, obs, info)
        if cur_a is None:
            continue
        cur_fat = afat.get(cur_a, 1.0)
        cur_sp = cum_s.get(cur_a, 0)
        best_dir = assets[base_a]["direction"]
        fresh_sib = any(assets[a]["direction"] == best_dir and cum_s.get(a, 0) < 3_500_000 and aconv.get(a, 1.0) >= 0.90 * aconv.get(base_a, 1.0) for a in sa)
        if (not fresh_sib and cur_fat < 0.85) or (cur_fat < 0.90 and cur_sp > 28_000_000):
            ranked.append((rem_sp * (1.12 - min(1.0, cur_fat)), base_a, rem_sp, cur_fat))
    if not ranked:
        return None
    ranked.sort(reverse=True)
    jobs = []
    for _, base_a, rem_sp, cur_fat in ranked:
        if avail_cap >= 2 and r + 4 <= rounds and days_left >= 9 and rem_sp >= 52_000_000 and cur_fat < 0.82 and brem >= 30_000_000:
            jobs.append({"base_asset_id": base_a, "route": "reshoot"})
            avail_cap -= 2
            brem -= RESHOOT_FEE
            break
        elif avail_cap >= 1 and r + 2 <= rounds and rem_sp >= 25_000_000 and brem >= 15_000_000:
            jobs.append({"base_asset_id": base_a, "route": "edit"})
            avail_cap -= 1
            brem -= EDIT_FEE
            if avail_cap <= 0 or len(jobs) >= 2:
                break
    return jobs if jobs else None


def _decide_promotion(obs, info):
    r, rounds = int(obs["round"]), int(obs["rounds"])
    if r < 6 or r > rounds - 3:
        return None
    existing_promos = obs.get("promotions") or []
    fd, td = r + 1, r + 3
    _free = lambda s: not any(ep["sku"] == s and not (td < ep["from_day"] or fd > ep["through_day"]) for ep in existing_promos)
    catalog = obs["catalog"]
    rival_p = int(obs.get("rival_price_fen", 5600))
    peval = info["promo_eval"]
    plist = []
    for s in SKUS:
        if not _free(s) or s in _STATE["promo_blacklist"]:
            continue
        tested = _STATE["promo_tested"].get(s, [])
        if s in peval:
            pe = peval[s]
            r0 = info["sku_base_ref"][s]
            p0 = catalog[s]["price_fen"]
            m0 = _unit_contrib(catalog, s, p0, r0)
            dm_dd = (1.0 - r0) * p0
            db_test = pe["last_dbps"] / 10000.0
            m1 = _unit_contrib(catalog, s, _eff_price(catalog, s, pe["last_dbps"]), r0 + max(0.0, pe["avg_ref_bump"]))
            if m0 <= 0 or m1 <= 0 or db_test <= 0.01:
                _STATE["promo_blacklist"].add(s)
                continue
            e_be = (m0 / m1 - 1.0) / db_test
            if pe["elast"] >= e_be + 0.45 and pe["avg_ref_bump"] < 0.06 and pe["avg_sku_delta"] > 0 and pe["avg_store_delta"] > -0.02 * info["scale_anchor"]:
                _STATE["promo_proven"].add(s)
                d_opt = (pe["elast"] * m0 - dm_dd) / max(1.0, 2.0 * pe["elast"] * dm_dd)
                new_bps = int(_clamp(round(d_opt * 10000 / 100) * 100, 600, 1800))
                if pe["elast"] >= 4.0:
                    new_bps = max(new_bps, min(2000, pe["last_dbps"] + 300))
                plist.append({"sku": s, "discount_bps": new_bps})
                _STATE["promo_tested"].setdefault(s, []).append((fd, td, new_bps))
            else:
                _STATE["promo_blacklist"].add(s)
        else:
            if tested:
                continue
            if s == "basic" and rival_p < catalog["basic"]["price_fen"] * 0.85 and r <= 20:
                plist.append({"sku": s, "discount_bps": 1000})
                _STATE["promo_tested"].setdefault(s, []).append((fd, td, 1000))
            elif _STATE["promo_proven"] and r <= 20 and len(peval) >= 1 and any(v["elast"] >= 3.2 and v["avg_sku_delta"] > 0.03 * info["scale_anchor"] for v in peval.values()):
                plist.append({"sku": s, "discount_bps": 800})
                _STATE["promo_tested"].setdefault(s, []).append((fd, td, 800))
            elif not any(_STATE["promo_tested"].get(x) for x in SKUS) and r in (7, 8) and s == "travel" and info["org_contrib_day"] < 300_000_000:
                plist.append({"sku": s, "discount_bps": 600})
                _STATE["promo_tested"].setdefault(s, []).append((fd, td, 600))
    return plist if plist else None


def _expected_marginal_roi(sku, ch, obj, x_fen, obs, info, asset_id):
    if asset_id is None or asset_id not in obs["asset_catalog"]:
        return 0.0
    catalog = obs["catalog"]
    r, rounds = int(obs["round"]), int(obs["rounds"])
    idx_f = max(0.35, _STATE["obs_hist"][r]["smooth_idx"] / 100.0)
    k_val = info["k_est"][(sku, ch)] * idx_f
    base_r = info["roi_hat"][(sku, ch)]
    if obj == "net_sales":
        base_r *= info["net_sales_mult"].get((sku, ch), 0.0)
    sc = SKU_TO_SCENE[sku]
    if ch == "opt_in":
        pb = (obs.get("partner_board") or {}).get(sku, {})
        cp = pb.get("contact_price_fen", 0)
        if cp <= 0 or pb.get("capacity_estimate", 0) <= 0:
            return 0.0
        nf = pb.get("need_fit", 100) / max(1, pb.get("respondents", 200))
        cp_mult = _clamp(info["ref_partner_p"][sku] / cp, 0.15, 3.2) * _clamp(nf / max(0.15, info["ref_partner_nf"][sku]), 0.25, 1.45)
    else:
        ch_p = float(((obs["reports"][-1].get("public_market") or {}).get("channel_prices_fen") or {}).get(ch, {}).get(sc, 0)) if obs.get("reports") else 0.0
        cp_mult = _clamp((info["ref_cpm"][(ch, sc)] / ch_p) ** 0.55, 0.45, 1.8) if (ch_p > 0 and info["ref_cpm"][(ch, sc)] > 0) else 1.0
    ra = (obs.get("rival_activity") or {}).get(sc, "quiet")
    ra_m = 0.80 if ra == "heavy" else (0.92 if ra == "active" else 1.0)
    disc_bps = (obs.get("active_discounts_bps") or {}).get(sku, 0)
    eff_p = _eff_price(catalog, sku, disc_bps)
    rs = min(0.92, info["refund_new"][sku] + info["global_ref_bump"])
    m0 = _unit_contrib(catalog, sku, catalog[sku]["price_fen"], DEFAULT_REFUND_NEW[sku])
    mt = _unit_contrib(catalog, sku, eff_p, rs)
    if mt <= 0:
        return -1.0
    m_mult = _clamp(mt / max(200.0, m0), 0.0, 1.6)
    p_lift = _clamp(1.0 + max(0.0, info["promo_eval"].get(sku, {}).get("elast", 1.2)) * (disc_bps / 10000.0), 1.0, 2.5) if disc_bps > 0 else 1.0
    gm = info["best_gamma"] if ch == "feed" else (0.30 * info["best_gamma"] if ch == "opt_in" else 0.0)
    rem_d = rounds - r
    hor_f = (1.0 - gm) if rem_d == 0 else ((1.0 - 0.30 * gm) if rem_d == 1 else 1.0)
    soft_f = 0.78 + 0.22 * math.exp(-_STATE["creative_cum_spend"].get(asset_id, 0) / 38_000_000.0)
    c_fac = _clamp(info["asset_conv"].get(asset_id, 1.0) * min(1.0, info["asset_fatigue"].get(asset_id, 1.0)) * soft_f, 0.35, 2.05)
    if obs["asset_catalog"][asset_id]["direction"] == "offer" and disc_bps > 0:
        c_fac *= 1.0 + 0.22 * (disc_bps / 1000.0)
    return base_r * cp_mult * ra_m * m_mult * p_lift * hor_f * (idx_f ** 0.28) * _marginal_log(x_fen, k_val) * c_fac


def _kkt_allocate(obs, info, candidates, max_sp, brem_for_ads):
    if not candidates or brem_for_ads <= 0:
        return {}, 0
    r, rounds = int(obs["round"]), int(obs["rounds"])
    days_left = max(1, rounds - r + 1)
    idx_f = max(0.4, _STATE["obs_hist"][r]["smooth_idx"] / 100.0)

    def _solve_lam(lam):
        alloc, tot = {}, 0
        for (sku, ch, obj, aid) in candidates:
            cap = int(max_sp[(sku, ch, obj)])
            if cap <= 0 or _expected_marginal_roi(sku, ch, obj, 0.0, obs, info, aid) < lam:
                continue
            if _expected_marginal_roi(sku, ch, obj, float(cap), obs, info, aid) >= lam:
                x = cap
            else:
                lo, hi = 0.0, float(cap)
                for _ in range(22):
                    mid = 0.5 * (lo + hi)
                    if _expected_marginal_roi(sku, ch, obj, mid, obs, info, aid) >= lam:
                        lo = mid
                    else:
                        hi = mid
                x = int(lo)
            if x >= 180_000:
                alloc[(sku, ch, obj)] = x
                tot += x
        return alloc, tot

    _, unc = _solve_lam(1.03)
    hurdle = 1.03 if (unc * days_left < 0.80 * brem_for_ads) else (1.08 if info["regime_alert"] else 1.06)
    day_target = brem_for_ads if days_left <= 3 else min(brem_for_ads, max(brem_for_ads // days_left, int(brem_for_ads * min(1.0, (1.20 * (idx_f ** 0.85)) / days_left))))
    alloc, tot = _solve_lam(hurdle)
    if tot <= day_target:
        return alloc, day_target
    lo, hi = hurdle, 10.0
    for _ in range(24):
        mid = 0.5 * (lo + hi)
        if _solve_lam(mid)[1] > day_target:
            lo = mid
        else:
            hi = mid
    return _solve_lam(hi)[0], day_target


def _assign_slots(items, obs):
    prev = obs.get("plan_status") or {}
    assigned, used, unmatched = {}, set(), []
    for it in items:
        key = (it["sku"], it["channel"], it["objective"])
        ms = next((sid for sid in SLOTS if sid not in used and ((prev.get(sid) and (prev[sid]["sku"], prev[sid]["channel"], prev[sid]["objective"]) == key) or _STATE["slot_hist"].get(sid) == key)), None)
        if ms is not None:
            assigned[ms] = it
            used.add(ms)
        else:
            unmatched.append(it)
    _cost = lambda sid: 0 if sid not in prev else (1 if prev[sid].get("learning_stage") == "exploring" else (2 if prev[sid].get("learning_stage") == "developing" else 3))
    for it, sid in zip(unmatched, sorted([s for s in SLOTS if s not in used], key=_cost)):
        assigned[sid] = it
    out = []
    for sid in SLOTS:
        if sid in assigned:
            it = dict(assigned[sid])
            it["id"] = sid
            _STATE["slot_hist"][sid] = (it["sku"], it["channel"], it["objective"])
            _STATE["creative_tried"].setdefault(it["sku"], set()).add(it["asset_id"])
            out.append(it)
    return out


def _select_troas(sku, ch):
    if ch == "opt_in":
        return 0
    ctrl = _STATE["troas_ctrl"].get((sku, ch))
    return ctrl["cur"] if ctrl else 14000


def _build_channel_probe(ch, pb_map, obs, scale=1.0, use_pair_assets=None):
    assets, pboard, cat = obs["asset_catalog"], obs.get("partner_board") or {}, obs["catalog"]
    camps = []
    for s in SKUS:
        bud = int(pb_map[s] * scale)
        if ch == "opt_in":
            pb = pboard.get(s, {})
            cp, ce = pb.get("contact_price_fen", 0), pb.get("capacity_estimate", 0)
            if cp <= 0 or ce <= 0 or cp > cat[s]["price_fen"] * 0.14:
                continue
            bud = min(bud, cp * ce)
        if bud < 160_000:
            continue
        if use_pair_assets:
            half = bud // 2
            added_pair = False
            for suffix in use_pair_assets:
                aid = f"{s}-{suffix}"
                if aid in assets and half >= 80_000:
                    camps.append({"sku": s, "channel": ch, "asset_id": aid, "objective": "new_customer", "budget_fen": half, "target_net_roas_bps": _select_troas(s, ch)})
                    added_pair = True
            if not added_pair:
                aid = next((a for a, am in assets.items() if am["sku"] == s), None)
                if aid is not None:
                    camps.append({"sku": s, "channel": ch, "asset_id": aid, "objective": "new_customer", "budget_fen": bud, "target_net_roas_bps": _select_troas(s, ch)})
        else:
            aid = f"{s}-proof-a" if f"{s}-proof-a" in assets else next((a for a, am in assets.items() if am["sku"] == s), None)
            if aid is not None:
                camps.append({"sku": s, "channel": ch, "asset_id": aid, "objective": "new_customer", "budget_fen": bud, "target_net_roas_bps": _select_troas(s, ch)})
    return camps[:6]


def _store_day_prediction(obs, info, campaigns):
    r = int(obs["round"])
    catalog = obs["catalog"]
    idx_f = max(0.35, _STATE["obs_hist"][r]["smooth_idx"] / 100.0)
    org_m = max(0.35, 1.0 + info["best_b0"] + info["best_bd"] * (r - info["mid_d"]))
    pred_org = sum(info["org_ord_base"][s] * org_m * idx_f * _unit_contrib(catalog, s, _eff_price(catalog, s, (obs.get("active_discounts_bps") or {}).get(s, 0)), info["refund_new"][s]) for s in SKUS)
    pred_inc = 0.0
    by_sc = {}
    for c in campaigns:
        by_sc.setdefault((c["sku"], c["channel"]), []).append(c)
    for (s, ch), cl in by_sc.items():
        tot_x = sum(c["budget_fen"] for c in cl)
        if tot_x <= 0:
            continue
        k_val = info["k_est"][(s, ch)] * idx_f
        avg_mr = (_phi_log(tot_x, k_val) / tot_x) * _expected_marginal_roi(s, ch, cl[0]["objective"], 0.0, obs, info, cl[0]["asset_id"])
        pred_inc += max(0.0, tot_x * avg_mr)
    _STATE["day_preds"][r] = (pred_org, pred_inc, info["resid_sd"])


def decide(observation):
    try:
        r, rounds = int(observation["round"]), int(observation["rounds"])
        _reset_if_needed(r)
        _record_opening(observation)
        brem = int(observation["budget_remaining_fen"])
        if brem <= 0:
            return _sanitize_action({}, observation)

        ei = observation.get("entry_interviews") or {}
        need_d1_res = (r == 1 and sum((ei.get(sc) or {}).get("sample", 0) for sc in SCENES) == 0)
        research = "demand" if (need_d1_res and brem >= RESEARCH_FEE * 4) else None
        brem_for_ads = max(0, brem - (RESEARCH_FEE if research else 0))
        if r == 1:
            return _sanitize_action({"campaigns": [], "research": research}, observation)

        info = _analyze_history(observation)
        pb_map = _probe_budgets(info, observation)

        if r == 2:
            return _sanitize_action({"campaigns": _assign_slots(_build_channel_probe("intent", pb_map, observation, 1.0, ("proof-a", "routine-a")), observation)}, observation)
        if r == 3:
            return _sanitize_action({"campaigns": _assign_slots(_build_channel_probe("opt_in", pb_map, observation, 1.0, ("routine-b", "offer-a")), observation)}, observation)
        if r == 4:
            d2, d3 = info["daily_data"].get(2), info["daily_data"].get(3)
            sc4 = 1.0
            if d2 and d3:
                e2 = d2["y_tot"] - info["org_contrib_day"] * d2["idx_f"]
                e3 = d3["y_tot"] - info["org_contrib_day"] * d3["idx_f"]
                if e2 < 0 and e3 < 0:
                    sc4 = 0.45
            return _sanitize_action({"campaigns": _assign_slots(_build_channel_probe("feed", pb_map, observation, sc4, ("proof-b", "offer-b")), observation)}, observation)
        if r == 5 and info["org_contrib_day"] >= 1_000_000 and not _STATE["d5_holdout_used"]:
            _STATE["d5_holdout_used"] = True
            return _sanitize_action({}, observation)

        if _STATE["reprobe_queue"] and r <= rounds - 3:
            rch = _STATE["reprobe_queue"].pop(0)
            camps = _build_channel_probe(rch, pb_map, observation, 0.72)
            if camps:
                assigned = _assign_slots(camps, observation)
                _store_day_prediction(observation, info, assigned)
                return _sanitize_action({"campaigns": assigned}, observation)

        if not _STATE["net_sales_tested"] and r in (6, 7) and r <= rounds - 6:
            max_r = max(info["roi_hat"].values()) if info["roi_hat"] else 0.0
            chron_under = any(len(fs) >= 1 and (sum(fs) / len(fs)) < 0.55 for fs in info["under_deliv_nc"].values())
            if chron_under or (0.45 <= max_r <= 1.25):
                _STATE["net_sales_tested"] = True
                _STATE["net_sales_test_day"] = r
                camps = []
                for s in SKUS:
                    aid = _pick_best_asset(s, observation, info)
                    if aid is not None:
                        camps.append({"sku": s, "channel": "feed", "asset_id": aid, "objective": "net_sales", "budget_fen": int(pb_map[s] * 0.85), "target_net_roas_bps": 10000})
                return _sanitize_action({"campaigns": _assign_slots(camps, observation)}, observation)

        pboard = observation.get("partner_board") or {}
        partner_improved = any(
            s in pboard and s in _STATE["partner_init_price"] and 0 < pboard[s].get("contact_price_fen", 0) <= 0.72 * _STATE["partner_init_price"][s]
            for s in SKUS
        )
        if not _STATE["ever_profitable"] and not _STATE["hostile_reprobed"] and r <= rounds - 4 and (partner_improved or r == 11):
            _STATE["hostile_reprobed"] = True
            _STATE["reprobe_queue"] = ["opt_in"]
            return _sanitize_action({"campaigns": _assign_slots(_build_channel_probe("feed", pb_map, observation, 0.70), observation)}, observation)

        promotion = _decide_promotion(observation, info)
        active_disc = observation.get("active_discounts_bps") or {}
        candidates, max_sp = [], {}
        for s in SKUS:
            aid = _pick_best_asset(s, observation, info, prefer_offer=(active_disc.get(s, 0) > 0))
            if aid is None:
                continue
            for ch in CHANNELS:
                if ch == "opt_in":
                    pb = pboard.get(s, {})
                    cp, ce = pb.get("contact_price_fen", 0), pb.get("capacity_estimate", 0)
                    if cp <= 0 or ce <= 0:
                        continue
                    hard_cap = cp * ce
                else:
                    hard_cap = brem_for_ads
                obj = "net_sales" if info["net_sales_mult"].get((s, ch), 0.0) > 1.0 else "new_customer"
                mr0 = _expected_marginal_roi(s, ch, obj, 0.0, observation, info, aid)
                proven = info["max_proven_spend"].get((s, ch), 0.0)
                if (s, ch) in info["shock_brake"] or (r - _STATE["crashed_pairs"].get((s, ch), -99) <= 2):
                    tr_cap = max(pb_map[s] * 0.35, proven * 0.25)
                elif proven <= 0:
                    tr_cap = pb_map[s] * 1.5
                elif (s, ch) in info["last_marginal_bad"]:
                    tr_cap = max(pb_map[s] * 0.85, proven * 0.75)
                else:
                    ramp = 3.0 if mr0 > 1.55 else (2.2 if mr0 > 1.25 else 1.35)
                    tr_cap = max(pb_map[s] * 1.8, proven * ramp)
                max_sp[(s, ch, obj)] = int(min(hard_cap, tr_cap, brem_for_ads))
                candidates.append((s, ch, obj, aid))

        alloc, day_target = _kkt_allocate(observation, info, candidates, max_sp, brem_for_ads)
        tot_alloc = sum(alloc.values())
        selected, alloc_by_sku = [], {s: 0 for s in SKUS}
        amap = {(s, c, o): a for (s, c, o, a) in candidates}
        for (s, ch, obj), bud in sorted(alloc.items(), key=lambda kv: -kv[1])[:6]:
            selected.append({"sku": s, "channel": ch, "asset_id": amap[(s, ch, obj)], "objective": obj, "budget_fen": int(bud), "target_net_roas_bps": _select_troas(s, ch)})
            alloc_by_sku[s] += int(bud)

        if 6 <= r <= 9 and selected and len(selected) < 6:
            top = selected[0]
            ts = top["sku"]
            tried = _STATE["creative_tried"].get(ts, set())
            untried_d = [d for d in ("proof", "offer", "routine") if not any(observation["asset_catalog"][a]["direction"] == d for a in tried if a in observation["asset_catalog"])]
            if untried_d and top["budget_fen"] >= 1_200_000:
                ca = next((a for a, am in observation["asset_catalog"].items() if am["sku"] == ts and am["direction"] == untried_d[0]), None)
                if ca:
                    sb = min(900_000, top["budget_fen"] // 3)
                    top["budget_fen"] -= sb
                    selected.append({"sku": ts, "channel": top["channel"], "asset_id": ca, "objective": top["objective"], "budget_fen": int(sb), "target_net_roas_bps": top["target_net_roas_bps"]})
        elif 6 <= r <= 9 and not selected and not _STATE["dir_probe_done"] and (max(info["roi_hat"].values()) if info["roi_hat"] else 0.0) >= 0.45:
            _STATE["dir_probe_done"] = True
            selected = _build_channel_probe("feed", pb_map, observation, 0.72)

        if 6 - len(selected) >= 2 and tot_alloc < 0.30 * day_target and brem_for_ads >= 80_000_000 and 12 <= r <= rounds - 4 and _STATE["ever_profitable"] and r - _STATE["last_reprobe_day"] >= 6:
            _STATE["last_reprobe_day"] = r
            active_sc = {(it["sku"], it["channel"]) for it in selected}
            stale = [(s, c) for s in SKUS for c in ("feed", "opt_in") if (s, c) not in active_sc and r - info["last_active_day"].get((s, c), 0) >= 5]
            for ds, dc in stale[:2]:
                db = int(pb_map[ds] * 0.60)
                if dc == "opt_in":
                    pb = pboard.get(ds, {})
                    if pb.get("contact_price_fen", 10**9) > observation["catalog"][ds]["price_fen"] * 0.14 or pb.get("contact_price_fen", 0) <= 0:
                        continue
                    db = min(db, pb.get("contact_price_fen", 0) * pb.get("capacity_estimate", 0))
                if db >= 200_000 and tot_alloc + db <= brem_for_ads:
                    daid = _pick_best_asset(ds, observation, info)
                    if daid is not None:
                        selected.append({"sku": ds, "channel": dc, "asset_id": daid, "objective": "new_customer", "budget_fen": db, "target_net_roas_bps": _select_troas(ds, dc)})
                        tot_alloc += db

        refresh = _decide_refresh(observation, info, alloc_by_sku)
        ref_cost = sum(EDIT_FEE if rf["route"] == "edit" else RESHOOT_FEE for rf in (refresh or []))
        rem_ads = max(0, brem_for_ads - ref_cost)
        tot_sel = sum(it["budget_fen"] for it in selected)
        if tot_sel > rem_ads and tot_sel > 0:
            sc = rem_ads / tot_sel
            for it in selected:
                it["budget_fen"] = int(it["budget_fen"] * sc)

        assigned = _assign_slots(selected, observation)
        _store_day_prediction(observation, info, assigned)
        return _sanitize_action({"campaigns": assigned, "promotion": promotion, "refresh": refresh, "research": research}, observation)
    except Exception:
        return {}
