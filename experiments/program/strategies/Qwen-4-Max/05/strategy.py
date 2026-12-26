"""Nut gift-box shop: adaptive 35-day operating policy.

Core ideas
  * per-SKU log-linear demand models fitted online from daily receipts
    (log effective price, feature slot, promo flag, interest index, rival,
     substitute pressure), weak priors, coefficients clamped to sane ranges
  * two shadow prices: raw kernels (ration season supply across routine SKUs
    and gift assembly) and assembled gift boxes (ration box inventory over the
    remaining gift window).  Prices maximise expected net contribution.
  * surplus raw is disposed of through day-1 contract assignment (late lots
    first, conservative size) and the four wholesale windows, whenever the
    offered net price beats the conservative marginal value of raw.
  * spot auctions for raw / shells / freight when marginal value beats the ask,
    with adaptive mark-ups learned from win/loss receipts.
"""
import math

KEYS = ("snack", "family", "gift")
P0 = {"snack": 2590, "family": 5990, "gift": 10900}
UN = {"snack": 1, "family": 3, "gift": 5}
NF = 7
DISPATCH = 460
EXPRESS_EXTRA = 520
REVERSE = 300
COMM = 0.05
SHELL_BASE = 780
SHELL_ASM = 360
ASSIGN_MODE = 1.0
GRID = [0.45 * (2.60 / 0.45) ** (i / 29.0) for i in range(30)]


def _d(x):
    return x if isinstance(x, dict) else {}


def _i(x, default=0):
    if isinstance(x, bool):
        return int(x)
    if isinstance(x, (int, float)):
        return int(x)
    return default


def _clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def _solve(A, b):
    n = len(b)
    M = [list(A[i]) + [b[i]] for i in range(n)]
    for c in range(n):
        p = c
        for r in range(c + 1, n):
            if abs(M[r][c]) > abs(M[p][c]):
                p = r
        if abs(M[p][c]) < 1e-11:
            M[c][c] += 1e-7
        if p != c:
            M[c], M[p] = M[p], M[c]
        piv = M[c][c]
        for r in range(n):
            if r == c:
                continue
            f = M[r][c] / piv
            if f == 0.0:
                continue
            for j in range(c, n + 1):
                M[r][j] -= f * M[c][j]
    return [M[i][n] / M[i][i] if abs(M[i][i]) > 1e-11 else 0.0 for i in range(n)]


class Ridge(object):
    def __init__(self, prior, lam):
        self.prior = prior
        self.lam = lam
        self.data = []

    def add(self, x, y, day):
        self.data.append((x, y, day))
        if len(self.data) > 60:
            self.data.pop(0)

    def fit(self, cur_day):
        A = [[0.0] * NF for _ in range(NF)]
        b = [0.0] * NF
        for i in range(NF):
            A[i][i] = self.lam[i]
            b[i] = self.lam[i] * self.prior[i]
        for x, y, day in self.data:
            w = 0.99 ** max(0, cur_day - day)
            for i in range(NF):
                xi = x[i]
                b[i] += w * xi * y
                Ai = A[i]
                for j in range(NF):
                    Ai[j] += w * xi * x[j]
        return _solve(A, b)


def feats(k, peff, feat, promo, idx, ro, rd, subst):
    return [1.0,
            math.log(max(1.0, float(peff)) / P0[k]),
            1.0 if feat == k else 0.0,
            1.0 if promo else 0.0,
            math.log(max(5.0, float(idx)) / 100.0),
            (rd / 100.0) if ro == k else 0.0,
            (float(subst) - 80.0) / 100.0]


LIMITS = [(None, None), (-6.0, -1.02), (-0.2, 0.9), (-0.2, 0.9),
          (0.2, 2.2), (-2.5, 0.2), (-1.6, 0.4)]


class Brain(object):
    def __init__(self, obs):
        m = _d(obs.get("market"))
        ri = max(10, _i(m.get("routine_pipeline_index"), 100))
        gi = max(5, _i(m.get("gift_interest_index"), 60))
        base = {"snack": max(15.0, ri * 0.9),
                "family": max(8.0, ri * 0.45),
                "gift": max(6.0, gi * 1.1)}
        self.models = {}
        for k in KEYS:
            prior = [math.log(base[k]), -2.2, 0.28, 0.12, 1.0, -0.6, -0.15]
            lam = [0.25, 0.7, 2.0, 2.5, 2.0, 4.0, 4.0]
            self.models[k] = Ridge(prior, lam)
        self.pending = {}
        self.coef = {}
        self.fboost = {}
        for k in KEYS:
            self.coef[k] = self.models[k].fit(1)
            self.fboost[k] = math.exp(self.coef[k][2])
        self.gross = 0.0
        self.refund = 0.0
        self.bidmult = {"raw": 1.08, "shell": 1.12, "freight": 1.15}
        self.shell_avg = 180.0
        self.plo = {k: 0.45 for k in KEYS}
        self.phi = {k: 1.30 for k in KEYS}
        self.last_day = 0

    def refresh(self, day):
        for k in KEYS:
            c = self.models[k].fit(day)
            for i in range(1, NF):
                lo, hi = LIMITS[i]
                c[i] = _clamp(c[i], lo, hi)
            c[0] = _clamp(c[0], -3.0, 11.0)
            self.coef[k] = c
            self.fboost[k] = math.exp(c[2])

    def q(self, k, peff, feat, promo, idx, ro, rd, subst):
        x = feats(k, peff, feat, promo, idx, ro, rd, subst)
        c = self.coef[k]
        z = c[0] + c[1] * x[1] + c[2] * x[2] + c[3] * x[3] + c[4] * x[4] \
            + c[5] * x[5] + c[6] * x[6]
        if z > 10.0:
            z = 10.0
        if z < -10.0:
            return 0.0
        return max(0.0, math.exp(z) - 0.4)

    def qbase(self, k, peff, promo, idx, ro, rd, subst):
        """demand without the feature slot"""
        x = feats(k, peff, "none", promo, idx, ro, rd, subst)
        c = self.coef[k]
        z = c[0] + c[1] * x[1] + c[3] * x[3] + c[4] * x[4] + c[5] * x[5] + c[6] * x[6]
        if z > 10.0:
            z = 10.0
        if z < -10.0:
            return 0.0
        return max(0.0, math.exp(z) - 0.4)


_B = None


def _rr(br):
    return _clamp((br.refund + 0.05 * 400000.0) / (br.gross + 400000.0), 0.0, 0.35)


def _learn(br, obs):
    rec = _d(obs.get("recent"))
    rday = _i(rec.get("day"), 0)
    fin = _d(rec.get("finance_fen"))
    br.gross += max(0, _i(fin.get("gross_fen"), 0))
    br.refund += max(0, _i(fin.get("refund_fen"), 0))
    auc = _d(rec.get("auction"))
    pend = br.pending.get(rday)
    for res in ("raw", "shell", "freight"):
        a = _d(auc.get(res))
        if not a or not pend:
            continue
        won = _i(a.get("won"), 0)
        taken = _i(a.get("market_taken"), 0)
        req = pend["req"].get(res, 0)
        listed = pend["listed"].get(res, 0)
        if req > 0 and listed > 0:
            if won < req * 0.9 and taken >= listed * 0.97:
                br.bidmult[res] = min(2.2, br.bidmult[res] * 1.12 + 0.01)
            elif taken < listed * 0.8:
                br.bidmult[res] = max(1.01, br.bidmult[res] * 0.93)
    if not pend:
        return
    orders = _d(rec.get("orders"))
    packed = _i(rec.get("packed"), 0)
    raw_avail = max(0, pend["raw"] - 5 * packed)
    used = _i(orders.get("snack"), 0) + 3 * _i(orders.get("family"), 0)
    routine_capped = used >= 0.96 * max(1, raw_avail)
    for k in KEYS:
        o = _i(orders.get(k), 0)
        cap = pend["boxes"] if k == "gift" else raw_avail // UN[k]
        if cap <= 0 or o >= 0.96 * cap:
            continue
        if k != "gift" and routine_capped:
            continue
        x = feats(k, pend["eff"][k], pend["feat"], pend["promo"][k],
                  pend["idx"][k], pend["ro"], pend["rd"], pend["subst"])
        br.models[k].add(x, math.log(o + 0.5), rday)


def _best_price(br, k, ctx, mc, cap, promo):
    """price maximising (p*(1-comm)*(1-r) - fixed - mc) * min(q, cap)"""
    net = (1.0 - COMM) * (1.0 - ctx["r"])
    fixed = DISPATCH + REVERSE * ctx["r"] + mc
    idx = ctx["idx"][k]
    lo_m = ctx.get("plo", {}).get(k, 0.45)
    hi_m = ctx.get("phi", {}).get(k, 2.60)
    bv = -1e18
    bp = P0[k] * min(max(1.0, lo_m), hi_m)
    bq = 0.0
    for mult in GRID:
        if mult < lo_m or mult > hi_m:
            continue
        pe = P0[k] * mult
        q = br.qbase(k, pe, promo, idx, ctx["ro"], ctx["rd"], ctx["subst"])
        sold = q if q < cap else cap
        v = sold * (pe * net - fixed)
        if v > bv:
            bv = v
            bp = pe
            bq = q
    return bp, bq, bv


def _routine(br, ctx, s, caps, promo):
    """choose feature slot + routine prices for a given raw shadow price"""
    base = {}
    for k in ("snack", "family"):
        base[k] = _best_price(br, k, ctx, UN[k] * s, caps[k], promo)
    gmc = ctx["gift_mc"]
    gp, gq, gv = _best_price(br, "gift", ctx, gmc, caps["gift"], promo)
    best = None
    for feat in KEYS:
        tot = 0.0
        eff = {}
        qs = {}
        for k in ("snack", "family"):
            bp, bq, bv = base[k]
            if feat == k:
                net = (1.0 - COMM) * (1.0 - ctx["r"])
                fixed = DISPATCH + REVERSE * ctx["r"] + UN[k] * s
                q = bq * br.fboost[k]
                cap = caps[k]
                sold = q if q < cap else cap
                bv = sold * (bp * net - fixed)
            eff[k] = bp
            qs[k] = bq * (br.fboost[k] if feat == k else 1.0)
            tot += bv
        qg = gq * (br.fboost["gift"] if feat == "gift" else 1.0)
        net = (1.0 - COMM) * (1.0 - ctx["r"])
        soldg = min(qg, caps["gift"])
        tot += soldg * (gp * net - DISPATCH - REVERSE * ctx["r"] - gmc)
        eff["gift"] = gp
        qs["gift"] = qg
        if best is None or tot > best[0]:
            best = (tot, eff, qs, feat)
    return best[1], best[2], best[3]


def _gift_at(br, ctx, mc, promo):
    """optimal gift price / unconstrained daily demand given per-box marginal cost"""
    p, q, _v = _best_price(br, "gift", ctx, mc, 10 ** 9, promo)
    return p, q


def _plan_raw(br, ctx, supply, caps, smin, promo, box_cap, shell_mc):
    """bisect the raw shadow price so routine + gift-production usage fits supply"""
    rd = ctx["routine_days"]
    gd = ctx["gift_days"]
    have = ctx["boxes"]

    def parts(s):
        eff, qs, feat = _routine(br, ctx, s, caps, promo)
        routine = (qs["snack"] + 3.0 * qs["family"]) * rd
        prod = 0.0
        gp, gq = float(P0["gift"]), 0.0
        if gd > 0:
            gp, gq = _gift_at(br, ctx, 5.0 * s + shell_mc, promo)
            want = max(0.0, gq * gd - have)
            prod = min(want, box_cap)
        return routine + 5.0 * prod, routine, prod, gp, gq, eff, qs, feat

    target = supply * 0.97
    p0 = parts(smin)
    if p0[0] <= target:
        return smin, p0
    lo, hi = smin, 12000.0
    for _ in range(17):
        mid = (lo + hi) * 0.5
        if parts(mid)[0] > target:
            lo = mid
        else:
            hi = mid
    s = (lo + hi) * 0.5
    return s, parts(s)


def _box_shadow(br, ctx, box_supply, promo):
    """scarcity rent on finished boxes so sales fit the remaining gift window"""
    gd = ctx["gift_days"]
    if gd <= 0 or box_supply <= 0:
        return 0.0
    target = box_supply * 0.96
    p, q = _gift_at(br, ctx, 0.0, promo)
    if q * gd <= target:
        return 0.0
    lo, hi = 0.0, 16000.0
    for _ in range(17):
        mid = (lo + hi) * 0.5
        p, q = _gift_at(br, ctx, mid, promo)
        if q * gd > target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) * 0.5


def decide(observation):
    global _B
    try:
        return _decide(observation)
    except Exception:
        try:
            day = _i(_d(observation).get("day"), 1)
            out = {"prices_fen": dict(P0), "feature": "snack"}
            if day <= 20:
                out["feature"] = "gift"
                out["box_run"] = 60
            return out
        except Exception:
            return {}


def _decide(observation):
    global _B
    obs = _d(observation)
    day = _i(obs.get("day"), 1)
    if day == 1:
        std = _d(_d(obs.get("market")).get("list_price_fen")).get("standard")
        if isinstance(std, dict):
            for k in KEYS:
                v = _i(std.get(k), 0)
                if 100 < v < 10 ** 7:
                    P0[k] = v
    if _B is None or day == 1 or day <= _B.last_day:
        _B = Brain(obs)
    br = _B
    br.last_day = day
    if day > 1:
        _learn(br, obs)
    br.refresh(day)

    m = _d(obs.get("market"))
    st = _d(obs.get("stock"))
    ct = _d(obs.get("contract"))
    ex = _d(m.get("exchange"))
    cash = max(0, _i(obs.get("cash_fen"), 0))
    raw_now = max(0, _i(st.get("raw_units"), 0))
    boxes = max(0, _i(st.get("gift_boxes"), 0))
    shells = max(0, _i(st.get("shells"), 0))
    asm = max(0, _i(m.get("assembly_capacity"), 0))
    std_days = max(1, _i(m.get("standard_days"), 4))
    holiday = _i(m.get("holiday_delivery_day"), 28)
    cutoff = holiday - std_days
    ri = max(5, _i(m.get("routine_pipeline_index"), 100))
    gi = max(0, _i(m.get("gift_interest_index"), 0))
    gp = max(0, _i(m.get("gift_pipeline_index"), 0))
    ro = m.get("rival_offer") or "none"
    rd = _i(m.get("rival_discount_pct"), 0)
    subst = _i(m.get("substitute_index"), 80)
    recovery = max(0, _i(ct.get("recovery_fen"), 0))
    unit_fen = max(0, _i(ct.get("unit_fen"), 0))
    freight_today = max(0, _i(obs.get("reserved_freight"), 0))

    in_raw = 0
    in_shell = 0
    for v in _d(obs.get("inbound")).values():
        vv = _d(v)
        in_raw += max(0, _i(vv.get("raw"), 0))
        in_shell += max(0, _i(vv.get("shell"), 0))
    rem_units = sum(max(0, _i(v, 0)) for v in _d(ct.get("remaining_deliveries")).values())
    supply = raw_now + in_raw + rem_units
    base_shells = (510 if day < 12 else 0) + (590 if day < 21 else 0)

    gift_days = max(0, min(cutoff, 42) - day + 1)
    if freight_today > 0 and day <= holiday - 1:
        gift_days = max(gift_days, holiday - day)
    routine_days = max(1, 43 - day)
    gift_live = gift_days > 0 and (gi > 0 or boxes > 0)
    promo = day not in (3, 6, 9, 17, 25)
    r = _rr(br)
    gidx = max(1, gi)
    fidx = max(1, int(max(gi, gp) * 0.92))
    ctx = {"day": day, "r": r, "promo": promo, "gift_days": gift_days,
           "routine_days": routine_days, "gift_mc": 0.0, "boxes": float(boxes),
           "idx": {"snack": ri, "family": ri, "gift": gidx},
           "ro": ro, "rd": rd, "subst": subst}
    for k in KEYS:
        seen = [v["eff"][k] / P0[k] for v in br.pending.values() if v["eff"][k] > 0]
        if seen:
            br.phi[k] = _clamp(max(1.30, max(seen) * 1.18), 1.30, 2.40)
            br.plo[k] = _clamp(min(seen) * 0.85, 0.45, 1.00)
    ctx["plo"] = dict(br.plo)
    ctx["phi"] = dict(br.phi)
    ctx_f = dict(ctx)
    ctx_f["idx"] = {"snack": ri, "family": ri, "gift": fidx}

    shell_lot = _d(ex.get("shell"))
    br.shell_avg = 0.7 * br.shell_avg + 0.3 * max(0, _i(shell_lot.get("units"), 0))
    shell_fl = max(0, _i(shell_lot.get("floor_fen"), 0))
    shell_units = max(0, _i(shell_lot.get("units"), 0))
    shell_due = _i(shell_lot.get("due_day"), day + 3)
    shell_mc = float(min(780, (shell_fl or 500) + SHELL_ASM))

    caps = {"snack": max(1, raw_now), "family": max(1, raw_now // 3), "gift": boxes}
    asm_days = max(1, gift_days - 1)
    shell_est = shells + in_shell + base_shells + br.shell_avg * asm_days * 0.7
    box_cap = float(max(0, min(asm * asm_days, supply // 5, shell_est)))
    smin = float(recovery)

    # ---- joint raw / gift-production plan --------------------------------
    s, parts = _plan_raw(br, ctx_f, supply, caps, smin, promo, box_cap, shell_mc)
    _u, routine_use, prod, gp0, gq0, _e0, _q0, _f0 = parts
    prod = max(0.0, min(prod, box_cap))
    box_supply = boxes + prod
    gshadow = _box_shadow(br, ctx_f, box_supply, promo) if gift_live else 0.0
    ctx["gift_mc"] = gshadow

    # conservative marginal value of raw (for disposal decisions)
    _su, parts_u = _plan_raw(br, ctx_f, supply, caps, smin, promo, box_cap, shell_mc)
    use_max = parts_u[1] + 5.0 * parts_u[2]
    mv_raw = max(smin, s)
    surplus = max(0.0, supply - use_max * 1.08)
    surplus_a = max(0.0, supply - use_max * 1.45)

    action = {}
    spend = 0
    reserve = {}
    req = {}
    listed = {}

    # ---- day-1 contract assignment ---------------------------------------
    if day == 1:
        ao = _d(ct.get("assignment_offer"))
        if ao:
            elig = _d(ao.get("eligible_lots"))
            lotcap = _d(ao.get("lot_capacity"))
            capacity = max(0, _i(ao.get("capacity"), 0))
            minbid = max(0, _i(ao.get("min_bid_fen"), 0))
            fixed = max(0, _i(ao.get("fixed_fee_fen"), 0))
            band = _i(ao.get("processor_interest_band"), 0)
            value = unit_fen - recovery
            if (ASSIGN_MODE > 0 and surplus_a > 2500 and value > minbid + 150
                    and capacity > 0):
                big_sur = surplus_a > 9000
                want = int(min(surplus_a * (0.70 if big_sur else 0.55),
                               capacity * (0.85 if big_sur else 0.55)) * ASSIGN_MODE)
                frac = 0.30 + 0.13 * band
                bid = int(max(minbid, min(value - 120,
                                          minbid + frac * max(0, value - minbid))))
                if want > 0 and fixed + capacity * bid <= cash * 0.85:
                    lots = {}
                    left = want
                    early_guard = max(0, raw_now - 6500)
                    for lk in ("1", "8", "15", "22", "29"):
                        if left <= 0:
                            break
                        e = min(max(0, _i(elig.get(lk), 0)),
                                max(0, _i(lotcap.get(lk), capacity)))
                        if lk == "1":
                            e = min(e, early_guard)
                        elif lk in ("22", "29"):
                            e = min(e, max(0, left - 0) // 3)
                        take = min(e, left)
                        if take > 0:
                            lots[lk] = int(take)
                            left -= take
                    if lots:
                        action["assign_lots"] = lots
                        action["assign_bid_fen"] = int(bid)
                        spend += fixed + sum(lots.values()) * bid
                        supply -= sum(lots.values())
                        raw_now = max(0, raw_now - lots.get("1", 0))

    # ---- gift assembly today ---------------------------------------------
    ctx_now = dict(ctx)
    ctx_now["idx"] = dict(ctx["idx"])
    gp_now, gq_now = _gift_at(br, ctx_now, gshadow, promo)
    if gift_live:
        gq_now *= max(1.0, br.fboost["gift"] * 0.85)
    box_run = 0
    if gift_live and asm > 0 and shells > 0 and raw_now > 0:
        near = int(gq_now * min(4, gift_days) * 1.05) - boxes
        total = int(prod)
        keep = max(25, int(parts[1] / max(1, routine_days) * 1.2))
        box_run = int(max(0, min(near, total, asm, shells, (raw_now - keep) // 5)))

    # ---- spot auctions ----------------------------------------------------
    lot = _d(ex.get("raw"))
    fl = max(0, _i(lot.get("floor_fen"), 0))
    lu = max(0, _i(lot.get("units"), 0))
    due = _i(lot.get("due_day"), day + 4)
    bought = 0
    if lu > 0 and fl > 0 and due <= 41 and s > fl * 1.18:
        bid = int(min(fl * br.bidmult["raw"], 0.85 * s))
        s_buy = max(smin, fl * 1.25)
        big = {"snack": 10 ** 9, "family": 10 ** 9, "gift": 10 ** 9}
        _eb, qb, _fb = _routine(br, ctx_f, s_buy, big, promo)
        _pb, gqb = _gift_at(br, ctx_f, 5.0 * s_buy + shell_mc, promo)
        prodb = min(max(0.0, gqb * gift_days - boxes), box_cap)
        need = (qb["snack"] + 3.0 * qb["family"]) * routine_days + 5.0 * prodb - supply
        if bid >= fl and need > 50:
            afford = (cash - spend) // max(1, bid)
            want = int(min(lu, need * 0.85, afford))
            if want > 0:
                reserve["raw"] = {"units": want, "bid_fen": bid}
                req["raw"] = want
                listed["raw"] = lu
                spend += want * bid
                bought = int(want * 0.7)
    if bought:
        s, parts = _plan_raw(br, ctx_f, supply + bought, caps, smin, promo,
                             box_cap, shell_mc)
        prod = max(0.0, min(parts[2], box_cap))
        box_supply = boxes + prod
        gshadow = _box_shadow(br, ctx_f, box_supply, promo) if gift_live else 0.0
        ctx["gift_mc"] = gshadow

    shell_have = shells + in_shell + base_shells + box_run * 0
    shell_need = int(prod + boxes * 0 - shell_have + box_run)
    gift_net = gp0 * (1.0 - COMM) * (1.0 - r) - DISPATCH - REVERSE * r
    if (shell_units > 0 and shell_fl > 0 and shell_need > 10 and shell_due <= cutoff
            and gift_net - SHELL_ASM - 5.0 * s > shell_fl * 1.25):
        cap_val = max(shell_fl, gift_net - SHELL_ASM - 5.0 * s)
        bid = int(min(shell_fl * br.bidmult["shell"], shell_fl + 0.45 * (cap_val - shell_fl)))
        bid = max(shell_fl, bid)
        afford = (cash - spend) // max(1, bid)
        want = int(min(shell_units, shell_need, afford))
        if want > 0:
            reserve["shell"] = {"units": want, "bid_fen": bid}
            req["shell"] = want
            listed["shell"] = shell_units
            spend += want * bid

    lot = _d(ex.get("freight"))
    fl = max(0, _i(lot.get("floor_fen"), 0))
    lu = max(0, _i(lot.get("units"), 0))
    due = _i(lot.get("due_day"), day + 3)
    if (lu > 0 and fl > 0 and cutoff - 1 <= due <= holiday - 1 and day <= holiday - 4
            and box_supply > 0):
        bid = int(min(fl * br.bidmult["freight"], fl + 300))
        bid = max(fl, bid)
        afford = (cash - spend) // max(1, bid)
        want = int(min(lu, max(20.0, gq_now * 2.0), 220, afford))
        if want > 0:
            reserve["freight"] = {"units": want, "bid_fen": bid}
            req["freight"] = want
            listed["freight"] = lu
            spend += want * bid

    # ---- wholesale forwarding --------------------------------------------
    offer = _d(ct.get("offer"))
    if offer:
        ou = max(0, _i(offer.get("units"), 0))
        hf = max(0, _i(offer.get("high_fen"), 0))
        lf = max(0, _i(offer.get("low_fen"), 0))
        best_tier = max(hf, lf)
        s_w = max(smin, float(best_tier))
        ew, qw, _fw = _routine(br, ctx_f, s_w, caps, promo)
        gpw, gqw = _gift_at(br, ctx_f, 5.0 * s_w + shell_mc, promo)
        prodw = min(max(0.0, gqw * gift_days - boxes), box_cap)
        usew = (qw["snack"] + 3.0 * qw["family"]) * routine_days + 5.0 * prodw
        room = int(min(ou, max(0.0, supply - usew * 1.05)))
        if room > 0 and hf > mv_raw + 15:
            action["forward_units"] = room
            action["wholesale_floor_fen"] = int(lf if lf > mv_raw + 15 else hf)
        elif room > 0 and lf > mv_raw + 15:
            action["forward_units"] = room
            action["wholesale_floor_fen"] = int(lf)

    # ---- shelf prices -----------------------------------------------------
    caps2 = {"snack": max(1, raw_now - 5 * box_run),
             "family": max(1, (raw_now - 5 * box_run) // 3),
             "gift": boxes if gift_live else boxes}
    eff, qs, feat = _routine(br, ctx, s, caps2, promo)
    if gift_live:
        eff["gift"] = gp_now
    if day == 1:
        eff["snack"] *= 1.12
        eff["family"] *= 1.12
    explore = {1: ("gift", 1.00), 2: ("snack", 1.22), 3: ("family", 0.80),
               4: ("gift", 1.20), 5: ("snack", 0.80), 6: ("family", 1.22),
               7: ("gift", 0.82), 8: ("snack", 1.10), 9: ("family", 0.90),
               10: ("gift", 1.10), 11: ("snack", 0.92), 12: ("family", 1.10)}
    eff = dict(eff)
    if day in explore:
        k, f = explore[day]
        if k != "gift" or gift_live:
            eff[k] = eff[k] * f
    elif day > 12:
        k = KEYS[day % 3]
        if k != "gift" or gift_live:
            eff[k] = eff[k] * (1.05 if (day // 3) % 2 == 0 else 0.95)

    prices = {}
    promos = {}
    disc = {}
    for k in KEYS:
        pe = _clamp(eff[k], P0[k] * 0.42, P0[k] * (2.2 if k == "gift" else 2.0))
        if k == "gift" and gift_live:
            pe = max(pe, P0[k] * 0.82)
        if k == "gift" and not gift_live:
            if boxes > 0:
                ctx_c = dict(ctx)
                ctx_c["idx"] = dict(ctx["idx"])
                ctx_c["idx"]["gift"] = max(20, gi)
                ctx_c["plo"] = {"gift": 0.45}
                ctx_c["phi"] = {"gift": 0.90}
                pc, _qc, _vc = _best_price(br, "gift", ctx_c, 0.0, boxes, promo)
                pe = _clamp(pc, P0[k] * 0.55, P0[k] * 0.85)
            else:
                pe = P0[k]
        if promo:
            d = 12 if k == feat else 8
            lp = int(math.ceil(pe / (1.0 - d / 100.0)))
            prices[k] = int(_clamp(lp, 1, P0[k] * 6))
            disc[k] = d
            promos[k] = {"discount_pct": d}
        else:
            prices[k] = int(_clamp(round(pe), 1, P0[k] * 6))
            disc[k] = 0
    action["prices_fen"] = prices
    if promos:
        action["promotions"] = promos
    action["feature"] = feat
    if box_run > 0:
        action["box_run"] = int(box_run)
    if (freight_today > 0 and cutoff - 2 <= day <= holiday - 1
            and (boxes > 0 or box_run > 0)):
        action["delivery"] = "express"
    if reserve:
        action["reserve"] = reserve
        order = (["shell", "raw", "freight"] if shell_need > 200
                 else ["raw", "shell", "freight"])
        action["reserve_priority"] = [k for k in order if k in reserve]

    # ---- postseason shelf (days 36-42) ------------------------------------
    if day == 35:
        ctx2 = dict(ctx)
        ctx2["idx"] = dict(ctx["idx"])
        ctx2["day"] = 36
        ctx2["gift_days"] = 0
        ctx2["routine_days"] = 7
        caps3 = {"snack": 10 ** 9, "family": 10 ** 9, "gift": 0}
        left = max(0.0, supply - (qs["snack"] + 3.0 * qs["family"]))
        target = left * 0.95
        lo, hi = smin, 9000.0
        for _ in range(16):
            mid = (lo + hi) * 0.5
            e2, q2, f2 = _routine(br, ctx2, mid, caps3, True)
            if (q2["snack"] + 3.0 * q2["family"]) * 7.0 > target:
                lo = mid
            else:
                hi = mid
        s2 = (lo + hi) * 0.5
        e2, q2, f2 = _routine(br, ctx2, s2, caps3, True)
        pp = {}
        pr = {}
        for k in KEYS:
            if k == "gift":
                pp[k] = int(P0[k] * (0.60 if boxes > 0 else 1.0))
                pr[k] = {"discount_pct": 10}
                continue
            d = 10
            lp = int(math.ceil(e2[k] / (1.0 - d / 100.0)))
            pp[k] = int(_clamp(lp, 1, P0[k] * 6))
            pr[k] = {"discount_pct": d}
        action["postseason"] = {"prices_fen": pp, "promotions": pr}

    br.pending[day] = {
        "eff": {k: float(prices[k] * (100 - disc[k]) // 100) for k in KEYS},
        "feat": feat, "promo": {k: disc[k] > 0 for k in KEYS},
        "idx": dict(ctx["idx"]), "ro": ro, "rd": rd, "subst": subst,
        "raw": raw_now, "boxes": boxes, "req": req, "listed": listed}
    return action
