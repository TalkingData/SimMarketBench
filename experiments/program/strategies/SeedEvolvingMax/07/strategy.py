"""Adaptive creator portfolio policy (standard library only).

The model is deliberately conservative: public creator history gives a prior,
post-level attribution and audience panels update it, and actual shop orders
calibrate the global incremental response.  Bids are bounded by expected
contribution plus a capped exploration allowance.
"""

import math

NATIVE = {
    "tech_lab": "device", "desk_tech": "device",
    "weekday_style": "outfit", "capsule_style": "outfit",
    "city_ride": "ride", "weekend_trip": "packing",
    "rail_trip": "packing", "office_notes": "organize",
}
CREATORS = tuple(NATIVE)
BRIEFS = ("device", "outfit", "ride", "packing", "organize")
FIT = {
    "tech_lab":     {"device":1.00,"organize":.78,"outfit":.55,"packing":.50,"ride":.42},
    "desk_tech":    {"device":1.00,"organize":.82,"outfit":.50,"packing":.55,"ride":.45},
    "weekday_style":{"device":.45,"organize":.72,"outfit":1.00,"packing":.68,"ride":.50},
    "capsule_style":{"device":.42,"organize":.78,"outfit":1.00,"packing":.65,"ride":.48},
    "city_ride":    {"device":.62,"organize":.50,"outfit":.62,"packing":.58,"ride":1.00},
    "weekend_trip": {"device":.45,"organize":.62,"outfit":.78,"packing":1.00,"ride":.55},
    "rail_trip":    {"device":.50,"organize":.68,"outfit":.72,"packing":1.00,"ride":.48},
    "office_notes": {"device":.78,"organize":1.00,"outfit":.72,"packing":.62,"ride":.42},
}
GROUPS = {
    "tech_lab":"digital", "desk_tech":"digital",
    "weekday_style":"style", "capsule_style":"style",
    "city_ride":"ride",
    "weekend_trip":"travel", "rail_trip":"travel",
    "office_notes":"office",
}
# Audience-overlap priors, replaced for a pair once a survey is available.
CLOSE_PAIRS = {
    frozenset(("tech_lab","desk_tech")):.34,
    frozenset(("weekday_style","capsule_style")):.38,
    frozenset(("weekend_trip","rail_trip")):.36,
    frozenset(("tech_lab","office_notes")):.20,
    frozenset(("desk_tech","office_notes")):.22,
    frozenset(("weekday_style","office_notes")):.18,
    frozenset(("capsule_style","office_notes")):.20,
    frozenset(("weekday_style","weekend_trip")):.18,
    frozenset(("capsule_style","weekend_trip")):.16,
    frozenset(("weekday_style","rail_trip")):.15,
    frozenset(("capsule_style","rail_trip")):.15,
    frozenset(("city_ride","weekend_trip")):.14,
}
RESP = (0.0,.22,.18,.15,.12,.10,.08,.06,.05,.04)  # ages 0..9; ages 1..9 sum 1
REPEAT = (1.0,.72,.55,.43,.34,.28,.23)
S = {}


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def i(x, default=0):
    try:
        if x is None:
            return default
        return int(x)
    except (TypeError, ValueError, OverflowError):
        return default


def f(x, default=0.0):
    try:
        if x is None:
            return default
        v = float(x)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError, OverflowError):
        return default


def median(xs):
    a = sorted(x for x in xs if x is not None and math.isfinite(x))
    if not a:
        return None
    n = len(a)
    return a[n//2] if n & 1 else .5*(a[n//2-1]+a[n//2])


def norm_cdf(x):
    return .5*(1.0+math.erf(x/math.sqrt(2.0)))


def new_state(budget):
    return {
        "last_day":0, "budget":float(budget or 420000), "daily":{}, "processed":set(),
        "market":{}, "base_market":None, "baseline":None,
        "posts":{}, "panels":{}, "cs":{}, "pending":{},
        "overlap":{}, "research_keys":set(), "surveys_sent":0, "survey_pair_keys":set(),
        "refund":.17, "presale_refund":.20, "refund_cohorts":set(),
        "global_scale":1.0, "claim_factor":1.0,
        "explore_committed":0.0, "tests_started":0,
        "option_fees":0.0, "presale_guarantees":0.0, "presale_keys":set(),
        "presale_pending":None, "presale_signed_count":0, "presale_orders_total":0,
        "outbids":0, "receipts":0,
    }


def creator_state(c):
    return S["cs"].setdefault(c, {
        "signed":0, "published":0, "views":[], "claims":[],
        "last_status":None, "last_status_day":0, "last_bid":0,
        "outbids":0, "ever_proposed":False, "claim_seen":False,
    })


def market_value(obs, group, b, default=100.0):
    m = obs.get("market") or {}
    return clamp(f((m.get(group) or {}).get(b), default), 20.0, 300.0)


def cycle_factor(obs, day):
    cyc = obs.get("category_cycle")
    if not isinstance(cyc, dict):
        return 1.0
    idx = f(cyc.get("index"), 100.0)
    age = max(0, day-i(cyc.get("window_end"), day))
    rel = clamp(1.0-age/24.0, .25, 1.0)
    return 1.0 + .42*rel*clamp((idx-100.0)/100.0, -.45, .65)


def overall_market(obs):
    shops = [market_value(obs,"shopping_index",b) for b in BRIEFS]
    return clamp((1.0+.0021*(sum(shops)/5.0-100.0))*cycle_factor(obs,i(obs.get("day"),1)), .70, 1.35)


def theme_demand(obs, b):
    shop = market_value(obs,"shopping_index",b)
    scene = market_value(obs,"scene_index",b)
    feed = market_value(obs,"feed_index",b)
    spons = market_value(obs,"sponsored_index",b)
    raw = .50*shop+.24*scene+.18*feed+.08*spons
    ans = 1.0+.0030*(raw-100.0)
    price = f(((obs.get("market") or {}).get("substitute_yuan") or {}).get(b), 0.0)
    if price <= 0:
        pf = 1.08
    else:
        pf = clamp((price/399.0)**.25, .82, 1.20)
    return clamp(ans*pf, .62, 1.48)


def overlap(a,b):
    if a == b:
        return 1.0
    key = tuple(sorted((a,b)))
    if key in S["overlap"]:
        return S["overlap"][key]
    return CLOSE_PAIRS.get(frozenset((a,b)), .065 if GROUPS.get(a) == GROUPS.get(b) else .035)


def add_post(c, day, brief, raw=0.0, demand=1.0, repeat=0, source="receipt"):
    if c not in NATIVE or day <= 0:
        return None
    key = "%s:%d" % (c, day)
    p = S["posts"].get(key)
    if p is None:
        p = {"creator":c,"day":day,"brief":brief if brief in BRIEFS else NATIVE[c],
             "raw":max(0.0,f(raw)),"demand":max(.3,f(demand,1.0)),
             "repeat":max(0,min(6,repeat)), "views":None,"claims":None,
             "panel":None,"source":source}
        S["posts"][key] = p
    else:
        if raw > 0 and p.get("raw",0) <= 0:
            p["raw"] = f(raw)
        if brief in BRIEFS:
            p["brief"] = brief
    return p


def ingest(obs):
    day = i(obs.get("day"),1)
    if S.get("last_day",0) and (day < S["last_day"] or day == 1):
        S.clear()
    if not S:
        S.update(new_state(f(obs.get("remaining_fen"),42000000)/100.0))
    S["last_day"] = day
    S["market"][day] = overall_market(obs)

    rec = obs.get("recent") or {}
    rd = i(rec.get("day"), day-1)
    if 1 <= rd < day and rd not in S["processed"]:
        S["processed"].add(rd)
        row = {"orders":None,"returns":i(rec.get("returns"),0),
               "visits":None,"searches":None,"claims":0,"pubs":0}
        if rec.get("orders") is not None:
            row["orders"] = max(0,i(rec.get("orders"),0))
        if rec.get("visits") is not None:
            row["visits"] = max(0,i(rec.get("visits"),0))
        if rec.get("searches") is not None:
            row["searches"] = max(0,i(rec.get("searches"),0))
        byc = rec.get("by_creator") or {}
        if isinstance(byc, dict):
            for c, rr in byc.items():
                if c not in NATIVE or not isinstance(rr, dict):
                    continue
                n = max(0,i(rr.get("publications"),0))
                views = max(0,i(rr.get("gross_views"),0))
                claims = max(0,i(rr.get("attribution_claims"),0))
                row["pubs"] += n
                row["claims"] += claims
                cs = creator_state(c)
                if claims > 0:
                    active = []
                    weight_sum = 0.0
                    for pp0 in S["posts"].values():
                        if pp0["creator"] == c and 1 <= rd-pp0["day"] <= 9:
                            age = rd-pp0["day"]
                            ww = max(0.0,pp0.get("raw",0))*RESP[age]
                            if ww > 0:
                                active.append((pp0,ww))
                                weight_sum += ww
                    for pp0,ww in active:
                        add_claims = claims*(ww/weight_sum if weight_sum > 0 else 1.0/len(active))
                        pp0["claims_cum"] = pp0.get("claims_cum",0)+add_claims
                if n:
                    cs["published"] += n
                    S["receipts"] += 1
                    # Usually exactly one publication per creator/day.
                    matches = [p for p in S["posts"].values()
                               if p["creator"] == c and p["day"] == rd]
                    if not matches and n:
                        p = add_post(c,rd,NATIVE[c],source="actual")
                        matches = [p]
                    for p in matches:
                        if views:
                            p["views"] = views
                        p["claims"] = claims
                        cs["claim_seen"] = True
                    if views and n:
                        cs["views"].append(views)
                        cs["claims"].append(claims)
        S["daily"][rd] = row

        contracts = rec.get("contracts") or {}
        if isinstance(contracts, dict):
            for c, status in contracts.items():
                if c not in NATIVE:
                    continue
                status = str(status)
                cs = creator_state(c)
                cs["last_status"] = status
                cs["last_status_day"] = rd
                pend = S["pending"].get(c)
                if status in ("signed","renewed"):
                    cs["signed"] += 1
                    if pend:
                        if pend.get("deal") == "option":
                            S["option_fees"] += f(pend.get("fee"))
                        add_post(c, i(pend.get("slot"),rd+3), pend.get("brief"),
                                 raw=f(pend.get("raw")), demand=f(pend.get("demand"),1.0),
                                 repeat=i(pend.get("repeat"),0), source=status)
                        S["pending"].pop(c,None)
                elif status == "presale_signed":
                    pp = S.get("presale_pending")
                    if pp and pp.get("creator") == c:
                        S["presale_guarantees"] += f(pp.get("guarantee"))
                        S["presale_signed_count"] = S.get("presale_signed_count",0)+1
                        S["presale_keys"].add((c,i(pp.get("slot"),0)))
                        S["presale_pending"] = None
                elif status.startswith("presale_"):
                    pp = S.get("presale_pending")
                    if pp and pp.get("creator") == c:
                        S["presale_keys"].add((c,i(pp.get("slot"),0)))
                        S["presale_pending"] = None
                elif pend:
                    if status == "outbid":
                        cs["outbids"] += 1
                        S["outbids"] += 1
                        if cs.get("signed",0) == 0:
                            S["tests_started"] = max(0,S["tests_started"]-1)
                        cs["last_bid"] = max(i(cs.get("last_bid"),0),i(pend.get("bid"),0))
                        S["explore_committed"] = max(0.0,
                            S["explore_committed"]-f(pend.get("subsidy")))
                    elif status in ("unavailable","budget","insufficient_budget_or_bid"):
                        if cs.get("signed",0) == 0:
                            S["tests_started"] = max(0,S["tests_started"]-1)
                        S["explore_committed"] = max(0.0,
                            S["explore_committed"]-f(pend.get("subsidy")))
                        S["pending"].pop(c,None)
                    else:
                        S["pending"].pop(c,None)

    # Locked content from the authoritative ongoing list.
    for item in obs.get("ongoing") or []:
        if not isinstance(item,dict):
            continue
        c = item.get("creator")
        d = i(item.get("day"),0)
        b = item.get("brief")
        if c in NATIVE and d >= day:
            p = add_post(c,d,b,source="ongoing")
            if p and p.get("raw",0) <= 0:
                est = estimate(obs,c,b or p["brief"],d,i(creator_state(c).get("published"),0))
                p["raw"] = est["raw"]
                p["demand"] = est["demand"]

    # Audience panels.
    for pp in obs.get("post_panels") or []:
        if not isinstance(pp,dict):
            continue
        c = pp.get("creator")
        if c not in NATIVE:
            continue
        pd = i(pp.get("post_day"),0)
        b = pp.get("brief") if pp.get("brief") in BRIEFS else NATIVE[c]
        p = add_post(c,pd,b,source="panel")
        if p is not None and not p.get("panel_ingested"):
            gv = max(0,i(pp.get("gross_views"),0))
            if gv > 0:
                card = (obs.get("creators") or {}).get(c) or {}
                expected_views = max(500.0,prior_views_saves(card)[0])
                if p.get("raw",0) > 0:
                    ratio = clamp(gv/expected_views,.25,4.0)
                    p["raw"] *= ratio
                    p["raw_view_updated"] = True
                creator_state(c).setdefault("panel_views",[]).append(gv)
            n = max(0,i(pp.get("surveyed"),0))
            if n:
                p["panel"] = {"n":n,"details":max(0,i(pp.get("opened_details"),0)),
                               "intending":max(0,i(pp.get("intending"),0)),
                               "familiar":max(0,i(pp.get("familiar"),0))}
            p["panel_ingested"] = True

    # Audience-overlap survey.  The survey sample is conditioned on the union,
    # so both_follow/sample is directly the union overlap fraction.
    res = obs.get("research")
    if isinstance(res,dict) and res.get("creators"):
        cs2 = tuple(res.get("creators") or [])
        n = i(res.get("sample"),0)
        if len(cs2) >= 2 and n > 0:
            key = (tuple(cs2),i(res.get("field_day"),0),i(res.get("both_follow"),0))
            if key not in S["research_keys"]:
                S["research_keys"].add(key)
                ov = clamp(i(res.get("both_follow"),0)/float(n),0,1)
                a,b = cs2[0],cs2[1]
                S["overlap"][tuple(sorted((a,b)))] = ov

    pr = obs.get("presale_receipt")
    if isinstance(pr,dict):
        for orow in pr.get("orders") or []:
            if isinstance(orow,dict):
                S["presale_orders_total"] += max(0,i(orow.get("units"),0))
        mat = pr.get("matured")
        if isinstance(mat,dict):
            od = i(mat.get("order_day"),0)
            kept = max(0,i(mat.get("kept"),0))
            refs = max(0,i(mat.get("refunds"),0))
            rk = (od,kept,refs)
            if od and rk not in S["refund_cohorts"] and kept+refs >= 8:
                S["refund_cohorts"].add(rk)
                r = refs/float(kept+refs)
                w = clamp((kept+refs)/160.0,.15,.65)
                S["presale_refund"] = clamp((1-w)*S["presale_refund"]+w*r,.05,.60)

    # Ordinary refund cohorts: returns confirmed yesterday belong to day rd-6.
    if rd >= 7 and rd in S["daily"]:
        od = rd-6
        old = S["daily"].get(od)
        rk = (od,rd)
        if old and old.get("orders") and old["orders"] >= 20 and rk not in S["refund_cohorts"]:
            n = float(old["orders"])
            r = clamp(S["daily"][rd]["returns"]/n,0,.65)
            w = clamp(n/(n+300.0),.05,.50)
            S["refund"] = clamp((1-w)*S["refund"]+w*r,.03,.48)
            S["refund_cohorts"].add(rk)

    # Initial natural baseline from days 1 and 2, before any earliest post can
    # affect store orders (content appears after that day's close).
    vals = [S["daily"][d]["orders"] for d in (1,2,3)
            if d in S["daily"] and S["daily"][d].get("orders") is not None]
    if vals:
        S["baseline"] = median(vals)
        bm = [S["market"].get(d,1.0) for d in (1,2,3)]
        S["base_market"] = sum(bm)/len(bm)
    calibrate(obs)


def natural_orders(d):
    b = S.get("baseline")
    if b is None:
        b = 80.0
    bm = S.get("base_market") or 1.0
    return max(5.0,b*S["market"].get(d,1.0)/bm)


def post_q(d):
    total = 0.0
    for p in S["posts"].values():
        age = d-p["day"]
        if 1 <= age <= 9:
            total += p["raw"]*RESP[age]
    return total


def calibrate(obs):
    # Ridge-regularized one-factor calibration: actual orders = natural +
    # scale * predicted campaign response.  The prior keeps scale near one
    # until enough campaign order-days have accumulated.
    num = den = 0.0
    for d,row in S["daily"].items():
        if d < 3 or row.get("orders") is None:
            continue
        q = post_q(d)
        if q < .5:
            continue
        excess = row["orders"]-natural_orders(d)
        # Limit a single stockout/viral outlier's influence.
        cap = max(250.0,5.0*q)
        excess = clamp(excess,-2.5*natural_orders(d),cap)
        num += q*excess
        den += q*q
    if den > 1:
        k = (num+2600.0)/(den+2600.0)
        S["global_scale"] = clamp(k,.25,4.00)

    claims = pred = 0.0
    k = S["global_scale"]
    for d,row in S["daily"].items():
        q = post_q(d)
        if q > 2 and row.get("claims",0) > 0:
            claims += row["claims"]
            pred += k*q
    if pred > 1:
        S["claim_factor"] = clamp((claims+12.0)/(pred+12.0),.20,4.0)


def prior_views_saves(card):
    views = max(600.0,f(card.get("prior_avg_views"),8000.0))
    saves = clamp(f(card.get("prior_saves_per_1000_views"),8.0),0,30)
    return views,saves


def reach_estimate(c,card):
    prior,_ = prior_views_saves(card)
    vals = creator_state(c).get("views") or []
    if not vals:
        return prior
    ratios = [clamp(v/prior,.20,5.0) for v in vals[-5:] if v > 0]
    if not ratios:
        return prior
    lr = sum(math.log(x) for x in ratios)/len(ratios)
    shrink = clamp(.35+.12*len(ratios),.35,.75)
    return prior*math.exp(shrink*lr)


def base_rate(c,b,card):
    _,saves = prior_views_saves(card)
    native = .72+.135*saves
    return max(.15,native*FIT[c].get(b,.55))


def panel_global():
    num = den = 0.0
    for p in S["posts"].values():
        pan = p.get("panel")
        if not pan or pan.get("n",0) < 15:
            continue
        n = pan["n"]
        score = (pan["details"]+.35*pan["intending"]+.10*pan["familiar"])/n
        num += n*score
        den += n
    return num/den if den > 100 else None


def quality(c,b,card):
    logs_all = []
    logs_brief = []
    pg = panel_global()
    cf = S.get("claim_factor",1.0)
    for p in S["posts"].values():
        if p["creator"] != c:
            continue
        obs_b = p["brief"]
        weight = 0.0
        ratios = []
        views = f(p.get("views"),0)
        claims = p.get("claims_cum")
        latest_age = max(0,S.get("last_day",p["day"])-1-p["day"])
        if views > 500 and claims is not None and latest_age >= 1:
            pred_rate = max(.15,base_rate(c,obs_b,card)*p["demand"]*
                            REPEAT[min(p["repeat"],len(REPEAT)-1)]*cf)
            frac = sum(RESP[1:min(latest_age,9)+1])
            expected_claims = views/1000.0*pred_rate*frac
            r = clamp((claims+2.0)/(expected_claims+4.0),.15,4.0)
            w = (views/(views+14000.0))*(.40+min(1.6,expected_claims/15.0))
            ratios.append((r,w))
            weight += w
        pan = p.get("panel")
        if pan and pg and pan.get("n",0) >= 20:
            n = pan["n"]
            score = (pan["details"]+.35*pan["intending"]+.10*pan["familiar"])/n
            fit = FIT[c].get(obs_b,.55)
            expected = pg*(.72+.28*fit)
            r = clamp(score/max(.005,expected),.15,3.5)
            w = .65*n/(n+85.0)
            ratios.append((r,w))
            weight += w
        if weight > 0:
            # Combine the two measurements of the same post before adding.
            lr = sum(w*math.log(r) for r,w in ratios)/sum(w for r,w in ratios)
            logs_all.append((lr,weight))
            if obs_b == b:
                logs_brief.append((lr,weight))
    if logs_all:
        ga = sum(w*x for x,w in logs_all)/(sum(w for x,w in logs_all)+7.0)
    else:
        ga = 0.0
    if logs_brief:
        lb = sum(w*x for x,w in logs_brief)
        wb = sum(w for x,w in logs_brief)
        val = (lb+2.5*ga)/(wb+2.5)
    else:
        val = ga
    return clamp(math.exp(val),.25,2.8)


def stock_limit(obs,slot,raw):
    if raw <= 0:
        return 0.0
    day = i(obs.get("day"),1)
    stock = max(0,i(obs.get("stock_units"),0))
    arrival = 3000 if day < 22 <= slot else 0
    daily = natural_orders(day)
    lead = max(0,slot-day)
    # Natural sales before launch and during the first response week.
    available = stock+arrival-daily*(lead+7.0)
    # Already locked campaign response before/around this launch also consumes
    # inventory; subtract a conservative fraction of its near-term demand.
    for p in S["posts"].values():
        if p["day"] >= day and p["day"] <= slot+3:
            available -= .45*p.get("raw",0)
    if available <= 0:
        return 0.0
    return min(raw,max(0.0,available))


def saturation(c,slot,extra=None):
    crowd = 0.0
    for p in S["posts"].values():
        if p["creator"] == c:
            continue
        dt = abs(slot-p["day"])
        if dt > 16:
            continue
        decay = math.exp(-dt/9.0)
        crowd += overlap(c,p["creator"])*decay
        if p["brief"] == NATIVE.get(c):
            crowd += .16*decay
    if extra:
        for ec,eb,ed in extra:
            if ec == c:
                continue
            dt = abs(slot-ed)
            decay = math.exp(-min(dt,16)/9.0)
            crowd += overlap(c,ec)*decay
            if eb == NATIVE.get(c):
                crowd += .16*decay
    return 1.0/(1.0+.45*crowd)


def unit_contribution(presale=False,commission=36.0):
    if presale:
        r = S["presale_refund"]
        kept = 399.0-178.0-8.70-24.0-19.95-max(0.0,commission)
        lost = -(178.0+8.70+24.0+9.0)
    else:
        r = S["refund"]
        kept = 399.0-178.0-8.70-19.95
        lost = -(178.0+8.70+9.0)
    return max(5.0,(1-r)*kept+r*lost)


def estimate(obs,c,card,b,slot,repeat_idx=0,presale=False,extra=None):
    views = reach_estimate(c,card)
    q = quality(c,b,card)
    demand = theme_demand(obs,b)
    rep = REPEAT[min(max(0,repeat_idx),len(REPEAT)-1)]
    raw = views/1000.0*base_rate(c,b,card)*q*demand*rep
    if not presale:
        raw = stock_limit(obs,slot,raw)
    sat = saturation(c,slot,extra)
    raw *= sat
    age_max = int(clamp(49-slot,0,9))
    horizon = sum(RESP[1:age_max+1]) if age_max >= 1 else 0.0
    if presale:
        # Five-day purchase window and delayed custom fulfillment.
        horizon *= .70
    scale = S.get("global_scale",1.0)
    orders = raw*horizon*scale
    comm = 36.0
    if presale and isinstance(card.get("presale"),dict):
        comm = f(card["presale"].get("commission_yuan"),36.0)
    unit = unit_contribution(presale,comm)
    return {"raw":raw,"orders":orders,"value":orders*unit,"unit":unit,
            "demand":demand,"quality":q,"views":views,"horizon":horizon}


def choose_brief(obs,c,card,slot,repeat_idx):
    native = NATIVE[c]
    vals = {b:estimate(obs,c,card,b,slot,repeat_idx) for b in BRIEFS}
    best = max(BRIEFS,key=lambda b:vals[b]["value"])
    if repeat_idx == 0:
        if vals[best]["value"] < 1.20*vals[native]["value"]:
            return native,vals[native]
    return best,vals[best]


def budget_yuan(obs):
    return max(0,i(obs.get("remaining_fen"),0)/100.0)


def renewal_candidates(obs):
    day = i(obs.get("day"),1)
    rem = budget_yuan(obs)
    rows = []
    for c in CREATORS:
        card = (obs.get("creators") or {}).get(c)
        if not isinstance(card,dict):
            continue
        opt = card.get("option")
        if not isinstance(opt,dict):
            continue
        op = i(opt.get("open_day"),0)
        exp = i(opt.get("expires"),0)
        if not (op <= day <= exp):
            continue
        # Waiting until expiry yields the most post-level information.
        if day < exp and day < 35:
            continue
        slot = i(opt.get("day"),0)
        strike = max(0,i(opt.get("strike_yuan"),i(card.get("option_strike_yuan"),0)))
        if slot <= day or slot > 42 or strike <= 0:
            continue
        rep = creator_state(c).get("published",0)
        b,est = choose_brief(obs,c,card,slot,rep)
        if est["orders"] < .5 or est["value"] < 1.18*strike:
            continue
        rows.append((est["value"]/strike,c,b,strike,slot,est,"now"))
    rows.sort(reverse=True)
    out = []
    spent = 0.0
    for ratio,c,b,strike,slot,est,_ in rows:
        if spent+strike > rem:
            continue
        out.append({"creator":c,"brief":b,"deal":"renew","bid_yuan":strike})
        S["pending"][c] = {"deal":"renew","bid":strike,"brief":b,"slot":slot,
                            "raw":est["raw"],"demand":est["demand"],"repeat":creator_state(c).get("published",0),
                            "subsidy":0.0,"fee":0}
        spent += strike
    return out,spent


def upcoming_renewal_reserve(obs):
    day = i(obs.get("day"),1)
    total = 0.0
    for c in CREATORS:
        card = (obs.get("creators") or {}).get(c)
        if not isinstance(card,dict):
            continue
        opt = card.get("option")
        if not isinstance(opt,dict):
            continue
        exp = i(opt.get("expires"),0)
        if exp <= day or exp > 35:
            continue
        strike = max(0,i(opt.get("strike_yuan"),0))
        slot = i(opt.get("day"),0)
        if slot <= day or slot > 42:
            continue
        b,est = choose_brief(obs,c,card,slot,creator_state(c).get("published",0))
        if est["value"] >= .75*strike:
            # Full cash reservation near expiry; a smaller probability-weighted
            # reserve while the post panel may still arrive.
            total += strike if exp <= day+2 else 0.0 if exp > day+4 else .50*strike
    return total


def option_value(est2,strike):
    # Black-Scholes-like value of being able to renew after observing the
    # first post.  Sigma reflects remaining creator-quality uncertainty.
    v = max(1.0,est2["value"])
    k = max(1.0,float(strike))
    sigma = .82
    if v <= 0 or k <= 0:
        return 0.0
    d1 = (math.log(v/k)+.5*sigma*sigma)/sigma
    d2 = d1-sigma
    return max(0.0,v*norm_cdf(d1)-k*norm_cdf(d2))


def first_candidates(obs,excluded):
    day = i(obs.get("day"),1)
    out = []
    if 2 <= day <= 6 and S.get("tests_started",0) >= 4:
        return out
    if 5 <= day <= 7 and S.get("tests_started",0) >= 4 and S.get("global_scale",1.0) < .70:
        return out
    asks = []
    for c in CREATORS:
        card = (obs.get("creators") or {}).get(c)
        if isinstance(card,dict) and card.get("slot_day") is not None:
            a = i(card.get("ask_yuan"),0)
            if a > 0:
                asks.append(a)
    outbid_rate = S["outbids"]/max(1,S["receipts"]+S["outbids"])
    for c in CREATORS:
        if c in excluded:
            continue
        card = (obs.get("creators") or {}).get(c)
        if not isinstance(card,dict):
            continue
        old_opt = card.get("option")
        if isinstance(old_opt,dict) and i(old_opt.get("expires"),0) >= day:
            continue
        cs = creator_state(c)
        if cs.get("published",0) >= 5:
            continue
        slot = i(card.get("slot_day"),0)
        if slot <= day or slot > 42:
            continue
        busy = False
        for p in S["posts"].values():
            if p["creator"] == c and p["day"] >= day:
                busy = True
                break
        if busy:
            continue
        ask = max(1,i(card.get("ask_yuan"),0))
        if ask > 420000:
            continue
        rep = cs.get("published",0)
        b,est = choose_brief(obs,c,card,slot,rep)
        first = cs.get("signed",0) == 0
        if first and day >= 5 and S.get("global_scale",1.0) < .55:
            continue
        margin = .70 if first else .88
        cap = est["value"]*margin
        subsidy = 0.0
        if first and day <= 20 and S["tests_started"] < 8:
            remaining_explore = max(0.0,75000.0-S["explore_committed"])
            subsidy = min(max(0.0,ask-cap+1500.0),22000.0,remaining_explore)
        cap += subsidy
        explore_floor = 0.0
        if first and day <= 3:
            explore_floor = min(60000.0,ask*1.08)
            cap = max(cap,explore_floor)
        if cap < ask:
            continue
        escalated = False
        if cs.get("last_status") == "outbid" and cs.get("last_bid",0) >= ask:
            target = cs["last_bid"]*1.10
            escalated = True
        else:
            premium = .025+.045*clamp(outbid_rate,0,1)
            target = ask*(1.0+premium)
        bid = int(math.ceil(target))
        bid = max(ask,bid)
        if escalated and bid > cap:
            continue
        bid = min(bid,int(math.floor(cap)))
        if bid < ask:
            continue
        want_option = False
        fee = max(0,i(card.get("option_fee_yuan"),0))
        strike = max(0,i(card.get("option_strike_yuan"),0))
        oday = i(card.get("option_day"),0)
        if (slot <= 34 and oday > day and oday <= 42 and strike > 0 and fee >= 0 and
                strike <= max(0.0,budget_yuan(obs)-bid-fee) and
                S["option_fees"]+fee <= 45000):
            _,est2 = choose_brief(obs,c,card,oday,max(1,rep+1))
            ov = option_value(est2,strike)
            if fee <= .72*ov:
                want_option = True
        immediate = bid+(fee if want_option else 0)
        score = est["value"]/max(1.0,immediate)
        out.append({"c":c,"card":card,"brief":b,"bid":bid,"ask":ask,
                    "option":want_option,"fee":fee if want_option else 0,
                    "score":score,"est":est,"first":first,"slot":slot,
                    "subsidy":max(0.0,bid-est["value"]),"explore_floor":explore_floor})
    out.sort(key=lambda r:(r["score"],r["est"]["value"]),reverse=True)
    return out


def select_first(obs,candidates,spendable):
    day = i(obs.get("day"),1)
    chosen = []
    costs = 0.0
    extra = []
    new_today = 0
    today_risk = 0.0
    new_groups = set()
    for r in candidates:
        c = r["c"]
        est = r["est"]
        sat = 1.0
        # Greedy portfolio overlap adjustment against earlier choices today.
        if extra:
            crowd = 0.0
            for ec,eb,ed in extra:
                dt = abs(r["slot"]-ed)
                decay = math.exp(-min(dt,16)/9.0)
                crowd += overlap(c,ec)*decay
                if eb == r["brief"]:
                    crowd += .16*decay
            sat = 1.0/(1.0+.45*crowd)
            value = est["value"]*sat
        else:
            value = est["value"]
        bid = r["bid"]
        never = not creator_state(c).get("ever_proposed")
        if r["first"] and never:
            if new_today >= 4:
                continue
            if day <= 7 and GROUPS.get(c) in new_groups:
                continue
        base_cap = value*(.70 if r["first"] else .88)
        cap = base_cap
        risk = 0.0
        if r["first"] and day <= 23 and S["tests_started"]+new_today < 8:
            left = max(0.0,160000.0-S["explore_committed"]-today_risk)
            cap += min(15000.0,left)
        cap = max(cap,r.get("explore_floor",0.0))
        bid = min(bid,int(math.floor(cap)))
        if bid < r["ask"]:
            continue
        risk = max(0.0,bid-base_cap)
        if risk > max(0.0,160000.0-S["explore_committed"]-today_risk)+1e-6:
            continue
        r["bid"] = bid
        r["subsidy"] = risk
        if sat != 1.0:
            est["raw"] *= sat
            est["orders"] *= sat
            est["value"] = value
        cost = bid+r["fee"]
        if costs+cost > spendable:
            continue
        chosen.append(r)
        costs += cost
        today_risk += r.get("subsidy",0.0)
        extra.append((c,r["brief"],r["slot"]))
        if r["first"] and never:
            new_today += 1
            new_groups.add(GROUPS.get(c))
    return chosen,costs


def choose_presale(obs,excluded,spendable):
    day = i(obs.get("day"),1)
    capacity = max(0,i(obs.get("presale_capacity"),0))
    rows = []
    for c in CREATORS:
        if c in excluded:
            continue
        card = (obs.get("creators") or {}).get(c)
        if not isinstance(card,dict) or not isinstance(card.get("presale"),dict):
            continue
        if isinstance(card.get("option"),dict):
            continue
        p = card["presale"]
        slot = i(p.get("day"),0)
        units = max(0,i(p.get("units"),0))
        guarantee = max(0,i(p.get("guarantee_yuan"),0))
        comm = max(0,i(p.get("commission_yuan"),36))
        if slot <= day or slot > 42 or units <= 0 or units > capacity:
            continue
        if (c,slot) in S["presale_keys"]:
            continue
        if S["presale_guarantees"]+guarantee > 120000:
            continue
        if S.get("presale_signed_count",0) >= 2:
            continue
        if S.get("presale_signed_count",0) >= 1 and S.get("presale_orders_total",0) < 20:
            continue
        if any(x["creator"] == c and x["day"] >= day for x in S["posts"].values()):
            continue
        max_need = guarantee+units*comm
        if max_need <= 0 or max_need > spendable:
            continue
        rep = creator_state(c).get("published",0)
        b,est = choose_brief(obs,c,card,slot,rep)
        est = estimate(obs,c,card,b,slot,rep,presale=True)
        orders = min(est["orders"],float(units),float(capacity))
        value = orders*est["unit"]
        lcb_value = .70*value
        if lcb_value < 1.10*guarantee or value-guarantee < 1200:
            continue
        score = (value-guarantee)/max(1.0,max_need)
        rows.append((score,c,b,slot,guarantee,comm,units,max_need,est))
    if not rows:
        return None
    rows.sort(reverse=True)
    score,c,b,slot,g,comm,u,need,est = rows[0]
    return {"action":{"creator":c,"brief":b},"creator":c,"slot":slot,
            "guarantee":g,"max_need":need,"score":score}


def survey_pair(obs,chosen):
    measured = S["survey_pair_keys"]
    candidates = []
    chosen_cs = [r["c"] for r in chosen]
    if len(chosen_cs) >= 2:
        candidates.extend([(chosen_cs[i],chosen_cs[j])
                           for i in range(len(chosen_cs)) for j in range(i+1,len(chosen_cs))])
    # Add likely future users among all creators.
    vals = []
    day = i(obs.get("day"),1)
    for c in CREATORS:
        card = (obs.get("creators") or {}).get(c)
        if not isinstance(card,dict):
            continue
        slot = i(card.get("slot_day"),day+4)
        slot = max(day+1,min(42,slot))
        b,est = choose_brief(obs,c,card,slot,creator_state(c).get("published",0))
        vals.append((est["value"],c))
    vals.sort(reverse=True)
    top = [c for _,c in vals[:6]]
    candidates.extend([(top[i],top[j]) for i in range(len(top)) for j in range(i+1,len(top))])
    best = None
    best_score = -1
    for a,b in candidates:
        if a == b:
            continue
        key = tuple(sorted((a,b)))
        if key in measured:
            continue
        # Prefer pairs involving today's commitments; also favor high-value
        # creators whose overlap could materially change a future portfolio.
        score = 0.0
        if a in chosen_cs:
            score += 2.0
        if b in chosen_cs:
            score += 2.0
        score += overlap(a,b)
        if GROUPS.get(a) == GROUPS.get(b):
            score += .35
        if score > best_score:
            best_score = score
            best = [a,b]
    return best


def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        # Never turn a recoverable modeling issue into an invalid submission.
        try:
            S["last_error"] = repr(exc)
        except Exception:
            pass
        return {}


def _decide(obs):
    if not isinstance(obs,dict) or not obs.get("creators"):
        return {}
    ingest(obs)
    day = i(obs.get("day"),1)
    if day > 35:
        return {}
    rem = budget_yuan(obs)

    renew,renew_cost = renewal_candidates(obs)
    reserve_future = upcoming_renewal_reserve(obs)
    # Do not let a future option reserve consume more than half of free cash.
    reserve_future = min(reserve_future,max(0.0,rem-renew_cost)*.55)
    excluded = {x["creator"] for x in renew}

    can_survey = (not bool(obs.get("research_busy")) and S["surveys_sent"] < 2
                  and rem >= 6000 and (day == 1 or day >= 7))
    survey_cost = 1350.0 if can_survey else 0.0

    presale = choose_presale(obs,excluded,max(0.0,rem-renew_cost-reserve_future-survey_cost))
    presale_need = presale["max_need"] if presale else 0.0
    if presale:
        excluded.add(presale["creator"])

    spent_net = max(0.0,S["budget"]-rem)
    pace_steps = ((1,110000.0),(2,145000.0),(4,190000.0),(7,250000.0),(10,300000.0),(14,350000.0),(21,400000.0),(28,420000.0))
    pace_cap = 420000.0
    for pd,pv in pace_steps:
        if day >= pd:
            pace_cap = pv
    first_pace = max(0.0,pace_cap-spent_net-renew_cost-presale_need-survey_cost)
    spendable = min(max(0.0,rem-renew_cost-reserve_future-presale_need-survey_cost),first_pace)
    candidates = first_candidates(obs,excluded)
    chosen,first_cost = select_first(obs,candidates,spendable)

    survey = None
    if can_survey and (len(chosen)+len(renew) >= 2 or S["receipts"] >= 2):
        survey = survey_pair(obs,chosen)
        if survey is None:
            survey_cost = 0.0

    allowed_new = max(0,8-len(renew))
    if len(chosen) > allowed_new:
        chosen = chosen[:allowed_new]

    # Final exact budget reconciliation.  New first posts are dropped from the
    # bottom of the greedy list if the integer-yuan settlement needs it.
    while chosen and (renew_cost+presale_need+survey_cost+
            sum(r["bid"]+r["fee"] for r in chosen) > rem+1e-6):
        r = chosen.pop()
        S["explore_committed"] = max(0.0,S["explore_committed"]-r.get("subsidy",0))
        first_cost -= r["bid"]+r["fee"]
    if survey and (renew_cost+presale_need+survey_cost+
            sum(r["bid"]+r["fee"] for r in chosen) > rem+1e-6):
        survey = None
        survey_cost = 0.0
    if presale and (renew_cost+presale_need+survey_cost+
            sum(r["bid"]+r["fee"] for r in chosen) > rem+1e-6):
        S["presale_pending"] = None
        presale = None
        presale_need = 0.0

    book = list(renew)
    for r in chosen:
        c = r["c"]
        deal = "option" if r["option"] else "single"
        book.append({"creator":c,"brief":r["brief"],"deal":deal,"bid_yuan":int(r["bid"])})
        cs = creator_state(c)
        if not cs.get("ever_proposed"):
            cs["ever_proposed"] = True
            S["tests_started"] += 1
        S["pending"][c] = {"deal":deal,"bid":r["bid"],"brief":r["brief"],
                            "slot":r["slot"],"raw":r["est"]["raw"],
                            "demand":r["est"]["demand"],"repeat":cs.get("published",0),
                            "subsidy":r.get("subsidy",0),"fee":r["fee"]}
        if r.get("subsidy",0) > 0:
            S["explore_committed"] += r["subsidy"]

    action = {}
    if book:
        action["book"] = book[:8]
    if survey and len(survey) == 2:
        action["survey"] = survey
        S["surveys_sent"] += 1
        S["survey_pair_keys"].add(tuple(sorted(survey)))
    if presale:
        action["presale"] = presale["action"]
        S["presale_pending"] = {"creator":presale["creator"],"slot":presale["slot"],
                                 "guarantee":presale["guarantee"]}
    return action
