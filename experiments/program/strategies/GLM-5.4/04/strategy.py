# -*- coding: utf-8 -*-
"""南窗循环扇 经营策略 (Python 标准库, 单文件)"""
import json

_STATE = {}

REGULAR_PRICE = 29900
TRIAL_PROVINCES = ("江苏", "安徽", "浙江", "广东", "湖北", "四川")
UNIT_COST_DEFAULT = 15400


def decide(obs):
    try:
        if isinstance(obs, str):
            obs = json.loads(obs)
        return _decide(obs if isinstance(obs, dict) else {})
    except Exception:
        return {}


def _i(x, d=0):
    try:
        return int(x)
    except Exception:
        return d


def _f(x, d=0.0):
    try:
        return float(x)
    except Exception:
        return d


def _match_pool(prov, name, stocks):
    if not name:
        return None
    if name in stocks:
        return name
    for sk in stocks:
        if sk.startswith(prov + "/") and name in sk:
            return sk
    return None


def _decide(obs):
    st = _STATE
    week = _i(obs.get("week"), 1)
    cash = _i(obs.get("cash_fen"))
    auth = _i(obs.get("media_budget_fen"))
    stocks = obs.get("stocks") or {}
    outlets = obs.get("outlets") or {}
    media = obs.get("media") or {}
    retail = obs.get("retail_terms") or {}
    provs = obs.get("provinces") or {}
    warm = obs.get("warm_outlook") or {}
    dealer_offers = obs.get("dealer_offers") or {}
    credit_offers = obs.get("credit_offers") or {}
    dealer_req = obs.get("dealer_requests") or {}
    auctions = obs.get("premium_auctions") or {}
    awards = obs.get("premium_awards") or []
    pt = obs.get("promotion_terms") or {}
    rcpt = obs.get("last_receipt") or {}

    # ---------- history ----------
    sales_hist = st.setdefault("sales", {})
    avail_hist = st.setdefault("avail_hist", {})
    rw = _i(rcpt.get("week"), 0)
    if rw and rw not in sales_hist:
        sales_hist[rw] = dict(rcpt.get("sold_units") or {})
        gross = sum(_i(v) for v in (rcpt.get("signed_gross_fen") or {}).values())
        fees = sum(_i(v) for v in (rcpt.get("signed_channel_fee_fen") or {}).values())
        units = sum(_i(v) for v in (sales_hist[rw]).values())
        st["gp"] = _i(st.get("gp")) + gross - fees - units * UNIT_COST_DEFAULT
        st.setdefault("gp_hist", []).append(st["gp"])
        paid = sum(_i(v) for v in (rcpt.get("media_paid_fen") or {}).values())
        st["mspend"] = _i(st.get("mspend")) + paid
    for w in [w for w in sales_hist if w < week - 8]:
        del sales_hist[w]

    cur_avail = {pool: _i(s.get("free_units")) for pool, s in stocks.items()}
    avail_hist[week] = cur_avail
    for w in [w for w in avail_hist if w < week - 6]:
        del avail_hist[w]

    # ---------- awareness ----------
    awareness = {}
    mr = obs.get("market_research")
    if isinstance(mr, dict):
        for p, r in (mr.get("by_province") or {}).items():
            ba = (r or {}).get("brand_awareness") or {}
            n = _i(ba.get("sample_n"))
            if n > 0:
                awareness[p] = _f(ba.get("recognized_n")) / n

    # ---------- demand estimation ----------
    listed_by = {}
    for k, o in outlets.items():
        if "/" in k:
            listed_by[k] = _i(o.get("listed"))

    demand = {}
    stockout = set()
    try:
        maxpop = max(_i(v) for v in provs.values()) if provs else 0
    except Exception:
        maxpop = 0
    for pool in stocks:
        if "/" not in pool:
            continue
        p = pool.split("/")[0]
        ptype = pool.split("/", 1)[1]
        ws = [w for w in sorted(sales_hist) if avail_hist.get(w, {}).get(pool, 0) > 0]
        d = None
        if ws:
            use = ws[-4:]
            tot = sum(_f(sales_hist[w].get(pool)) for w in use)
            d = tot / len(use)
            for w in use[-2:]:
                av = avail_hist[w].get(pool, 0)
                if av > 0 and _f(sales_hist[w].get(pool)) >= 0.8 * av:
                    stockout.add(pool)
                    break
            if pool in stockout:
                d *= 1.8
        else:
            pop = _i(provs.get(p))
            popf = (pop / float(maxpop)) ** 0.7 if pop > 0 and maxpop > 0 else 1.0
            base = (12.0 if p in TRIAL_PROVINCES else 2.0) * popf
            if ptype == "电商":
                d = base * 0.55
            elif ptype == "连锁":
                d = base * 0.35 if listed_by.get(p + "/连锁", 0) > 0 else 0.0
            else:
                d = base * 0.12 if listed_by.get(p + "/县域", 0) > 0 else 0.0
        demand[pool] = min(d, 3000.0)

    for k, o in outlets.items():
        if "/" not in k:
            continue
        p = k.split("/")[0]
        pool = _match_pool(p, str(o.get("stock", "")), stocks)
        if pool is None:
            continue
        listed = _i(o.get("listed")) + _i(o.get("pending_listing"))
        upo = _f(o.get("units_per_outlet"))
        if listed > 0 and upo > 0:
            demand[pool] = max(demand.get(pool, 0.0), listed * upo * 0.8)

    for a in awards:
        try:
            if "南窗" in str(a.get("winner", "")) and _i(a.get("opens_week")) <= week + 1 <= _i(a.get("last_week")):
                pool = str(a.get("province")) + "/连锁"
                if pool in demand:
                    demand[pool] = demand.get(pool, 0.0) * 1.5 + 10.0
        except Exception:
            pass

    # ---------- display fees & emergency withdrawal ----------
    display_total = 0
    for k, o in outlets.items():
        display_total += _i(o.get("listed")) * _i(o.get("display_fee_fen"))

    outlets_action = {}
    if display_total > cash * 0.85 and cash > 0:
        disp_est = display_total
        for k, o in sorted(outlets.items(), key=lambda kv: -_i(kv[1].get("display_fee_fen"))):
            if "/" not in k:
                continue
            listed = _i(o.get("listed"))
            fee = _i(o.get("display_fee_fen"))
            if listed <= 0 or fee <= 0:
                continue
            need = disp_est - cash * 0.75
            if need <= 0:
                break
            n = min(listed, int(need // fee) + 1)
            if n > 0:
                outlets_action.setdefault(k, {})["withdraw"] = n
                disp_est -= n * fee

    # ---------- coverage target ----------
    if week <= 8:
        cover = 4.0
    elif week <= 40:
        cover = 3.0
    elif week <= 47:
        cover = 2.0
    elif week <= 50:
        cover = 1.0
    elif week <= 52:
        cover = 0.8
    else:
        cover = 0.0

    spendable = max(0, cash - display_total - int(cash * 0.02))

    # ---------- premium auctions ----------
    bids = {}
    auction_commit = 0
    auction_cap = int(cash * 0.20)
    cand = []
    for p, a in auctions.items():
        idx = _i(a.get("last_event_index"))
        floor = _i(a.get("floor_fen"))
        dep = _i(a.get("deposit_fen"))
        if floor <= 0 or idx < 105:
            continue
        if _i(a.get("last_week"), 99) > 53:
            continue
        if listed_by.get(p + "/连锁", 0) < 5:
            continue
        mult = 1.0 + 0.35 * min(1.0, max(0.0, (idx - 100) / 100.0))
        cand.append((idx, p, int(floor * mult) + 1, dep))
    cand.sort(reverse=True)
    for idx, p, bid, dep in cand[:8]:
        commit = bid + dep
        if auction_commit + commit <= auction_cap and auction_commit + commit <= spendable:
            bids[p] = bid
            auction_commit += commit

    # ---------- pool margins ----------
    pool_margin = {}
    for k, t in retail.items():
        if "/" not in k:
            continue
        prov = k.split("/")[0]
        pool = _match_pool(prov, str(t.get("stock", "")), stocks)
        if pool is None:
            continue
        m = _i(t.get("price_fen")) - _i(t.get("fee_fen")) - _i(stocks[pool].get("unit_price_fen"), UNIT_COST_DEFAULT)
        if m > pool_margin.get(pool, -1):
            pool_margin[pool] = m

    # ---------- outlets sign / dead-store withdraw / list plan ----------
    listing_plan = []
    for k, o in outlets.items():
        if "/" not in k:
            continue
        p = k.split("/")[0]
        pool = _match_pool(p, str(o.get("stock", "")), stocks)
        listed = _i(o.get("listed"))
        pending_listing = _i(o.get("pending_listing"))
        fee = _i(o.get("listing_fee_fen"))
        dfee = _i(o.get("display_fee_fen"))
        nol = _i(o.get("new_order_limit"), 10 ** 9)
        if nol < 0:
            nol = 0
        sign = max(0, min(_i(o.get("remaining_candidates")), nol))
        wd = outlets_action.get(k, {}).get("withdraw", 0)
        d_pool = demand.get(pool, 0.0) if pool else 0.0
        # dead-store withdrawal: >=3 weeks of sales evidence with stock, near-zero throughput
        if week >= 10 and listed >= 5 and dfee > 0 and pool is not None:
            ev = [w for w in sorted(sales_hist) if avail_hist.get(w, {}).get(pool, 0) > 0]
            if len(ev) >= 3:
                per = sum(_f(sales_hist[w].get(pool)) for w in ev[-3:]) / 3.0 / max(1, listed)
                if per < 0.02 and _i(o.get("stocked")) >= listed:
                    wd = max(wd, listed)
        if wd > 0 and sign == 0 and wd == listed:
            pass
        cap_list = max(0, _i(o.get("signed")) - listed + wd - pending_listing)
        margin = pool_margin.get(pool, 12000) if pool else 12000
        upo = _f(o.get("units_per_outlet"))
        if upo <= 0 and listed > 0:
            upo = d_pool / listed
        if upo <= 0:
            upo = 0.1
        weekly_profit = upo * margin - dfee
        eff_weeks = max(4, min(45, 54 - week))
        if cap_list > 0 and weekly_profit > 0 and fee < weekly_profit * eff_weeks * 0.5 and week <= 51:
            roi = weekly_profit / float(max(1, fee))
            listing_plan.append((roi, k, cap_list, fee))
        entry = outlets_action.get(k)
        if sign > 0 or wd > 0:
            entry = entry if entry is not None else {}
            if sign > 0:
                entry["sign"] = sign
            if wd > 0:
                entry["withdraw"] = min(listed, wd)
            outlets_action[k] = entry

    lcap = 0.30 if week <= 10 else 0.12
    if cash < 8 * 10 ** 8:
        lcap = 0.05
    listing_budget = min(int(cash * lcap), max(0, spendable - auction_commit))
    listing_spent = 0
    for roi, k, cnt, fee in sorted(listing_plan, reverse=True):
        if listing_spent >= listing_budget or fee <= 0:
            break
        aff = int((listing_budget - listing_spent) // fee)
        c = min(cnt, aff)
        if c > 0:
            outlets_action.setdefault(k, {})["list"] = c
            listing_spent += c * fee

    # ---------- purchases ----------
    desired = {}
    for pool, s in stocks.items():
        if "/" not in pool:
            continue
        p = pool.split("/")[0]
        d = demand.get(pool) or 0.0
        w = _f(warm.get(p), 0.5)
        cv = cover * (0.7 + 0.6 * w)
        target = d * cv
        st_target = _i(s.get("stocking_target"))
        if st_target > 0:
            target = max(target, min(st_target, target * 2.5 if target > 0 else st_target))
        have = _i(s.get("free_units")) + _i(s.get("in_transit_units"))
        q = int(max(0.0, target - have))
        q = max(0, min(q, _i(s.get("max_buy_units"))))
        lead = _i(s.get("lead_weeks"), 1)
        if week + lead > 53 or week >= 53:
            q = 0
        if q > 0:
            desired[pool] = q

    buy_budget = int(max(0, spendable - auction_commit - listing_spent) * 0.94)
    total_cost = sum(desired[p] * _i(stocks[p].get("unit_price_fen"), UNIT_COST_DEFAULT) for p in desired)
    if total_cost > buy_budget and total_cost > 0:
        f = buy_budget / float(total_cost)
        for p in list(desired):
            desired[p] = int(desired[p] * f)
    buy = {}
    buy_spent = 0
    for p, q in desired.items():
        if q > 0:
            buy[p] = int(q)
            buy_spent += int(q) * _i(stocks[p].get("unit_price_fen"), UNIT_COST_DEFAULT)

    # ---------- media (adaptive pacing) ----------
    media_out = {}
    media_spent = 0
    if 1 <= week <= 51 and auth > 0:
        pace = cash * 0.02
        gph = st.get("gp_hist") or []
        if len(gph) >= 4:
            d1 = gph[-1] - gph[-3]
            d0 = (gph[-3] - gph[-5]) if len(gph) >= 5 else d1
            if d1 > max(0, d0):
                pace = cash * 0.06
            elif d1 <= 0:
                pace = cash * 0.012
        gp = _i(st.get("gp"))
        ms = _i(st.get("mspend"))
        if gp > 0 and ms > 0.6 * gp:
            pace = pace * 0.3
        pace = min(pace, auth * 0.04)
        media_budget = int(min(pace, max(0, spendable - auction_commit - listing_spent - buy_spent)))
        cands = []
        for k, m in media.items():
            if "/" not in k:
                continue
            p = k.split("/")[0]
            price = _i(m.get("price_fen"), 1) or 1
            w = _f(warm.get(p), 0.5)
            if w < 0.1:
                continue
            pop = _i(provs.get(p))
            popf = (pop / 1e6) ** 0.5 if pop > 0 else 1.0
            aw = awareness.get(p, 0.5)
            score = (0.2 + w) * popf * (1.5 - min(1.0, aw)) / float(price)
            cands.append((score, k, price, _i(m.get("max_contacts"))))
        cands.sort(reverse=True)
        left = media_budget
        for score, k, price, mx in cands:
            if left < price or mx <= 0:
                continue
            q = min(mx, int(left // price))
            if q > 0:
                media_out[k] = int(q)
                media_spent += q * price
                left -= q * price

    # ---------- dealers and credit ----------
    dealer_limits = {}
    credit = {}
    cash_thr = 15800 if week < 48 else 13000
    credit_thr = 16500 if week < 48 else 15000
    for p in set(dealer_offers.keys()) | set(dealer_req.keys()) | set(credit_offers.keys()):
        ecom = None
        for sk in stocks:
            if sk.startswith(p + "/") and sk.endswith("电商"):
                ecom = stocks[sk]
                break
        free = _i(ecom.get("free_units")) if ecom else 0
        d = demand.get(p + "/电商") or 0.0
        reserve = d * min(1.2, max(0.3, 53 - week) / 4.0)
        spare = int(max(0.0, free - reserve))
        cq = 0
        co = credit_offers.get(p)
        if co and _i(co.get("unit_price_fen")) >= credit_thr and _i(co.get("due_week"), 99) <= 60 and week <= 50:
            cq = min(_i(co.get("max_units")), int(spare * 0.6))
            if cq > 0:
                credit[p] = int(cq)
        do = dealer_offers.get(p)
        lim = 0
        if do and _i(do.get("unit_price_fen")) >= cash_thr:
            lim = max(0, spare - cq)
        dealer_limits[p] = int(lim)

    # ---------- promotion pricing ----------
    promotion = {}
    if week < 53:
        pmin = _i(pt.get("min_price_fen"))
        pmax = _i(pt.get("max_price_fen"), 10 ** 9)
        for p in provs:
            tot_free = 0
            tot_demand = 0.0
            for sk, s in stocks.items():
                if sk.startswith(p + "/"):
                    tot_free += _i(s.get("free_units")) + _i(s.get("in_transit_units"))
                    tot_demand += demand.get(sk) or 0.0
            if tot_demand <= 0:
                continue
            cov = tot_free / tot_demand
            w = _f(warm.get(p), 0.5)
            price = REGULAR_PRICE
            seasoned = len(sales_hist) >= 3
            if seasoned and cov > 6:
                price = 24900
            elif seasoned and cov > 4:
                price = 26900
            elif cov < 1.2 and w > 0.6:
                price = 31900
            if week >= 50 and len(sales_hist) >= 2:
                if cov > 4:
                    price = 20900
                elif cov > 2:
                    price = 22900
                elif cov > 1.2:
                    price = 25900
            price = max(pmin, min(pmax, price))
            if price != REGULAR_PRICE:
                promotion[p] = int(price)

    # ---------- final cash safety ----------
    total = display_total + auction_commit + listing_spent + buy_spent + media_spent
    if total > cash and media_out:
        media_out = {}
        total = display_total + auction_commit + listing_spent + buy_spent
    while total > cash and buy:
        pool = max(buy, key=lambda x: buy[x] * _i(stocks[x].get("unit_price_fen"), UNIT_COST_DEFAULT))
        cut = max(1, buy[pool] // 10)
        cut = min(cut, buy[pool])
        buy[pool] -= cut
        total -= cut * _i(stocks[pool].get("unit_price_fen"), UNIT_COST_DEFAULT)
        if buy[pool] <= 0:
            del buy[pool]

    action = {}
    if buy:
        action["buy"] = buy
    if outlets_action:
        action["outlets"] = outlets_action
    if media_out:
        action["media"] = media_out
    if dealer_limits:
        action["dealer_limits"] = dealer_limits
    if credit:
        action["credit_units"] = credit
    if bids:
        action["premium_bids"] = bids
    if promotion:
        action["promotion"] = promotion
    return action
