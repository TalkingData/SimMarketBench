# Daily acquisition strategy for the wash-care marketing task.
# Standard library only.  The module deliberately performs no file/network I/O.
import math

SKUS = ("basic", "travel", "premium")
CHANNELS = ("feed", "intent", "opt_in")
SCENE = {"basic": "care", "travel": "portable", "premium": "ritual"}
EDIT_FEE = 980000
RESHOOT_FEE = 2880000
RESEARCH_FEE = 360000
MILLION = 1000000.0

def _fresh_state():
    return {
        "obs": {}, "days": {}, "matured": {}, "partner": {}, "research": {},
        "asset_stats": {}, "asset_cache": {}, "slot_cfg": {}, "slot_asset": {},
        "slot_last": {}, "last_budget": {}, "last_round": 0,
    }


_STATE = _fresh_state()


def _i(v, d=0):
    try:
        if isinstance(v, bool):
            return d
        return int(v)
    except Exception:
        return d


def _f(v, d=0.0):
    try:
        if isinstance(v, bool):
            return d
        x = float(v)
        return x if math.isfinite(x) else d
    except Exception:
        return d


def _d(v):
    return v if isinstance(v, dict) else {}


def _l(v):
    return v if isinstance(v, list) else []


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _solve(a, b):
    n = len(b)
    if not n:
        return []
    m = [list(map(float, a[r])) + [float(b[r])] for r in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-12:
            continue
        if p != c:
            m[c], m[p] = m[p], m[c]
        q = m[c][c]
        for j in range(c, n + 1):
            m[c][j] /= q
        for r in range(n):
            if r == c or abs(m[r][c]) < 1e-15:
                continue
            q = m[r][c]
            for j in range(c, n + 1):
                m[r][j] -= q * m[c][j]
    return [m[r][n] if abs(m[r][r]) > 1e-12 else 0.0 for r in range(n)]


def _invert(a):
    n = len(a)
    m = [list(map(float, a[r])) + [1.0 if r == c else 0.0 for c in range(n)]
         for r in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-12:
            return None
        if p != c:
            m[c], m[p] = m[p], m[c]
        q = m[c][c]
        for j in range(c, 2 * n):
            m[c][j] /= q
        for r in range(n):
            if r == c or abs(m[r][c]) < 1e-15:
                continue
            q = m[r][c]
            for j in range(c, 2 * n):
                m[r][j] -= q * m[c][j]
    return [m[r][n:] for r in range(n)]


def _ridge(rows, ys, lam, prior):
    """Return posterior mean and standard errors of a ridge regression."""
    if not rows:
        return list(prior), [1.0] * len(prior), 0
    p = len(rows[0])
    a = [[0.0] * p for _ in range(p)]
    b = [0.0] * p
    for x, y in zip(rows, ys):
        for j in range(p):
            xj = x[j]
            if xj == 0.0:
                continue
            b[j] += xj * y
            for k in range(p):
                a[j][k] += xj * x[k]
    for j in range(p):
        a[j][j] += lam[j]
        b[j] += lam[j] * prior[j]
    beta = _solve(a, b)
    inv = _invert(a)
    if inv is None:
        return beta, [2.0] * p, len(rows)
    sse = 0.0
    for x, y in zip(rows, ys):
        r = y - sum(x[j] * beta[j] for j in range(p))
        sse += r * r
    # Effective degrees of freedom tr(A^-1 X'X).
    dof = 0.0
    for j in range(p):
        for k in range(p):
            # X'X = A - diag(lambda)
            xj = a[j][k] - (lam[j] if j == k else 0.0)
            dof += inv[j][k] * xj
    dof = max(1.0, len(rows) - dof)
    sigma2 = max(1e-5, sse / dof)
    se = [math.sqrt(max(1e-12, sigma2 * inv[j][j])) for j in range(p)]
    return beta, se, len(rows)


def _ingest(obs):
    rnd = _i(obs.get("round"), 0)
    if rnd:
        # Keep only opening market metadata.  Retaining the complete nested
        # observation (including every historical report) needlessly multiplies
        # memory over a 28-day run.
        _STATE["obs"][rnd] = {
            "category_interest_index": _i(obs.get("category_interest_index"), 100),
            "rival_activity": dict(_d(obs.get("rival_activity"))),
        }
    days, matured, partner, research, astats = {}, {}, {}, {}, {}
    for r in _l(obs.get("reports")):
        if not isinstance(r, dict):
            continue
        day = _i(r.get("day"), 0)
        if not day:
            continue
        action = _d(r.get("action"))
        budgets, spend, impressions, deliveries = {}, {}, {}, []
        for c in _l(action.get("campaigns")):
            if isinstance(c, dict):
                key = (str(c.get("sku")), str(c.get("channel")))
                budgets[key] = budgets.get(key, 0) + max(0, _i(c.get("budget_fen")))
        for c in _l(r.get("campaign_delivery")):
            if not isinstance(c, dict):
                continue
            sku, ch, aid = str(c.get("sku")), str(c.get("channel")), str(c.get("asset_id"))
            key = (sku, ch)
            sp = max(0, _i(c.get("spend_fen")))
            im = max(0, _i(c.get("impressions")))
            sample = max(0, _i(c.get("engagement_sample")))
            engaged = max(0, _i(c.get("engaged")))
            spend[key] = spend.get(key, 0) + sp
            impressions[key] = impressions.get(key, 0) + im
            deliveries.append((key, aid, sp, im, sample, engaged))
            z = astats.setdefault(aid, {}).setdefault(ch, [0, 0, 0, 0])
            z[0] += sample
            z[1] += engaged
            z[2] += im
            z[3] += sp
        # Partner rows are normally already present in campaign_delivery.
        for sku, z in _d(r.get("partner_delivery")).items():
            key = (str(sku), "opt_in")
            if key not in spend and isinstance(z, dict):
                spend[key] = max(0, _i(z.get("spend_fen")))
                impressions[key] = max(0, _i(z.get("impressions")))
        pm = _d(r.get("public_market"))
        promo = {str(k): _i(v) for k, v in _d(pm.get("promotion")).items()}
        prices = {str(k): _i(v) for k, v in _d(pm.get("own_prices_fen")).items()}
        opening = _STATE["obs"].get(day, {})
        days[day] = {
            "budgets": budgets, "spend": spend, "impressions": impressions,
            "deliveries": deliveries, "promo": promo, "prices": prices,
            "cat": _i(opening.get("category_interest_index"), 100),
            "rival": _d(opening.get("rival_activity")),
        }
        m = r.get("matured")
        if isinstance(m, dict) and _i(m.get("order_day"), 0):
            matured[_i(m.get("order_day"))] = m
        p = r.get("partner_matured")
        if isinstance(p, dict) and _i(p.get("order_day"), 0):
            partner[_i(p.get("order_day"))] = p
        rr = r.get("research_result")
        if isinstance(rr, dict) and _i(rr.get("measured_day"), 0):
            research[_i(rr.get("measured_day"))] = rr
    _STATE.update(days=days, matured=matured, partner=partner, research=research,
                  asset_stats=astats, asset_cache={})


def _price(obs, sku):
    return _i(_d(_d(obs.get("catalog")).get(sku)).get("price_fen"),
              {"basic": 5900, "travel": 2990, "premium": 9900}.get(sku, 1))


def _cost(obs, sku):
    return _i(_d(_d(obs.get("catalog")).get(sku)).get("unit_cost_fen"),
              {"basic": 2180, "travel": 1190, "premium": 4150}.get(sku, 1))


def _fee(obs, sku):
    return _i(_d(_d(obs.get("catalog")).get(sku)).get("retained_fee_fen"),
              {"basic": 295, "travel": 150, "premium": 495}.get(sku, 1))


def _margin_ratios(obs):
    ratios, refunds = {}, {}
    for sku in SKUS:
        price, cost, fee = float(_price(obs, sku)), float(_cost(obs, sku)), float(_fee(obs, sku))
        prior_refund = 0.10
        prior_ratio = ((1 - prior_refund) * (price - cost - fee) - prior_refund * cost) / ((1 - prior_refund) * price)
        net = 40.0 * price
        contribution = prior_ratio * net
        signed = refunded = 0.0
        for m in _STATE["matured"].values():
            z = _d(_d(_d(m.get("by_sku")).get(sku)).get("new"))
            contribution += _f(z.get("contribution_fen"))
            net += max(0.0, _f(z.get("gross_fen")) - _f(z.get("refund_fen")))
            signed += _i(z.get("signed_orders"))
            refunded += _i(z.get("refund_orders"))
        ratios[sku] = _clamp(contribution / max(1.0, net), 0.15, 0.80)
        refunds[sku] = _clamp((refunded + 2.0) / (signed + 20.0), 0.02, 0.60)
    return ratios, refunds


def _asset_scores(obs):
    """Empirical-Bayes engagement score, inherited by produced versions."""
    stats = _STATE["asset_stats"]
    channel = {c: [0.0, 0.0] for c in CHANNELS}
    total = [0.0, 0.0]
    for st in stats.values():
        for ch, z in st.items():
            if ch in channel:
                channel[ch][0] += z[0]
                channel[ch][1] += z[1]
                total[0] += z[0]
                total[1] += z[1]
    global_rate = (total[1] + 1.0) / (total[0] + 20.0)
    means = {ch: (channel[ch][1] + 20.0 * global_rate) / (channel[ch][0] + 20.0)
             for ch in CHANNELS}
    cache = {}

    def score(aid, depth=0):
        if aid in cache:
            return cache[aid]
        a = _d(_d(obs.get("asset_catalog")).get(aid))
        if not a or depth > 8:
            cache[aid] = (1.0, 0.0)
            return cache[aid]
        prior = 1.0
        parent = a.get("parent_asset_id")
        if parent:
            prior = score(str(parent), depth + 1)[0]
            prior *= 1.10 if str(a.get("route")) == "reshoot" else 1.05
        num, den, n = 30.0 * prior, 30.0, 0.0
        for ch, z in _d(stats.get(aid)).items():
            if ch not in means:
                continue
            sample, engaged = float(z[0]), float(z[1])
            post = (engaged + 20.0 * means[ch]) / (sample + 20.0)
            w = sample + 20.0
            num += w * post / max(means[ch], 1e-9)
            den += w
            n += sample
        ans = (_clamp(num / den, 0.25, 3.0), n)
        cache[aid] = ans
        return ans
    return score


def _assets(obs, sku, score):
    out = []
    discount = _i(_d(obs.get("active_discounts_bps")).get(sku), 0)
    rival = _i(obs.get("rival_price_fen"), 0)
    for aid, a in _d(obs.get("asset_catalog")).items():
        if not isinstance(a, dict) or str(a.get("sku")) != sku:
            continue
        s, n = score(str(aid))
        direction = str(a.get("direction"))
        context = 1.0
        if direction == "offer":
            if discount > 0:
                context += 0.08
            elif sku == "basic" and rival > 0 and _price(obs, sku) <= rival:
                context += 0.04
        out.append({"id": str(aid), "score": s, "rank": s * context, "n": n,
                    "route": str(a.get("route")), "direction": direction,
                    "parent": a.get("parent_asset_id")})
    out.sort(key=lambda z: (-z["rank"], -z["n"], z["id"]))
    return out


def _fit_models(obs, ratios):
    days, matured = _STATE["days"], _STATE["matured"]
    order_days = sorted(d for d in matured if d in days)
    panel = {}
    promo_coef = {s: 0.0 for s in SKUS}
    promo_se = {s: 99.0 for s in SKUS}
    if order_days:
        nd = len(order_days)
        p = 3 + nd + 3 + 27
        rows, ys = [], []
        sums = {s: [0.0, 0] for s in SKUS}
        for od in order_days:
            m = matured[od]
            for sku in SKUS:
                z = _d(_d(_d(m.get("by_sku")).get(sku)).get("new"))
                y = _f(z.get("contribution_fen")) / MILLION
                sums[sku][0] += y
                sums[sku][1] += 1
        prior = [sums[s][0] / max(1, sums[s][1]) for s in SKUS] + [0.0] * (p - 3)
        lam = [0.02] * 3 + [1.5] * nd + [0.5] * 3
        for outcome_sku in SKUS:
            for spend_sku in SKUS:
                for ch in CHANNELS:
                    lam.append(0.35 if outcome_sku == spend_sku else 0.80)
        for di, od in enumerate(order_days):
            info, m = days[od], matured[od]
            for si, sku in enumerate(SKUS):
                z = _d(_d(_d(m.get("by_sku")).get(sku)).get("new"))
                x = [0.0] * p
                x[si] = 1.0
                x[3 + di] = 1.0
                x[3 + nd + si] = _i(info["promo"].get(sku), 0) / 10000.0
                for spend_si, spend_sku in enumerate(SKUS):
                    for ci, ch in enumerate(CHANNELS):
                        j = 6 + nd + si * 9 + spend_si * 3 + ci
                        x[j] = info["spend"].get((spend_sku, ch), 0) / MILLION
                rows.append(x)
                ys.append(_f(z.get("contribution_fen")) / MILLION)
        beta, se, n = _ridge(rows, ys, lam, prior)
        if n >= 9:
            for si, sku in enumerate(SKUS):
                promo_coef[sku] = beta[3 + nd + si]
                promo_se[sku] = se[3 + nd + si]
        # A configuration's incremental contribution is the sum of its effects
        # on all three actual purchase SKUs (including cross-SKU orders).
        for spend_si, spend_sku in enumerate(SKUS):
            for ci, ch in enumerate(CHANNELS):
                js = [6 + nd + outcome_si * 9 + spend_si * 3 + ci
                      for outcome_si in range(3)]
                total = sum(beta[j] for j in js)
                total_se = math.sqrt(sum(se[j] ** 2 for j in js))
                panel[(spend_sku, ch)] = (total, total_se)
        # A stable own-SKU panel is used while the 27 cross-SKU effects are
        # still under-identified.  Blend toward the cross model as matured
        # days accumulate and charge model disagreement to the standard error.
        p_own = 3 + nd + 3 + 9
        prior_own = [sums[s][0] / max(1, sums[s][1]) for s in SKUS] + [0.0] * (p_own - 3)
        lam_own = [0.02] * 3 + [1.5] * nd + [0.5] * 3 + [0.35] * 9
        rows_own, ys_own = [], []
        for di, od in enumerate(order_days):
            info, m = days[od], matured[od]
            for si, sku in enumerate(SKUS):
                z = _d(_d(_d(m.get("by_sku")).get(sku)).get("new"))
                x = [0.0] * p_own
                x[si] = 1.0
                x[3 + di] = 1.0
                x[3 + nd + si] = _i(info["promo"].get(sku), 0) / 10000.0
                for ci, ch in enumerate(CHANNELS):
                    x[6 + nd + si * 3 + ci] = info["spend"].get((sku, ch), 0) / MILLION
                rows_own.append(x)
                ys_own.append(_f(z.get("contribution_fen")) / MILLION)
        beta_own, se_own, n_own = _ridge(rows_own, ys_own, lam_own, prior_own)
        if n_own >= 9:
            own = {}
            for si, sku in enumerate(SKUS):
                for ci, ch in enumerate(CHANNELS):
                    j = 6 + nd + si * 3 + ci
                    own[(sku, ch)] = (beta_own[j], se_own[j])
            w_cross = _clamp((nd - 6) / 8.0, 0.0, 1.0)
            for key in set(panel) | set(own):
                if key in panel and key in own:
                    cm, cs = panel[key]
                    om, os_ = own[key]
                    mean = w_cross * cm + (1.0 - w_cross) * om
                    se_total = math.sqrt((w_cross * cs) ** 2 +
                                         ((1.0 - w_cross) * os_) ** 2 +
                                         w_cross * (1.0 - w_cross) * (cm - om) ** 2)
                    panel[key] = (mean, se_total)
                elif key in own:
                    panel[key] = own[key]
            for si, sku in enumerate(SKUS):
                j = 3 + nd + si
                cm, cs = promo_coef[sku], promo_se[sku]
                om, os_ = beta_own[j], se_own[j]
                promo_coef[sku] = w_cross * cm + (1.0 - w_cross) * om
                promo_se[sku] = math.sqrt((w_cross * cs) ** 2 +
                                          ((1.0 - w_cross) * os_) ** 2 +
                                          w_cross * (1.0 - w_cross) * (cm - om) ** 2)
    assoc = {}
    if len(order_days) >= 5:
        nd = len(order_days)
        p = nd + 9
        rows, ys = [], []
        for di, od in enumerate(order_days):
            info, m = days[od], matured[od]
            x = [0.0] * p
            x[di] = 1.0
            for si, sku in enumerate(SKUS):
                for ci, ch in enumerate(CHANNELS):
                    x[nd + si * 3 + ci] = info["spend"].get((sku, ch), 0) / MILLION
            rows.append(x)
            ys.append(_f(m.get("associated_new_net_gmv_fen")) / MILLION)
        beta, se, n = _ridge(rows, ys, [0.5] * nd + [0.35] * 9, [0.0] * p)
        if n >= 5:
            for si, sku in enumerate(SKUS):
                for ci, ch in enumerate(CHANNELS):
                    j = nd + si * 3 + ci
                    assoc[(sku, ch)] = (beta[j] * ratios[sku], se[j] * ratios[sku])
    # Partner settlement is a direct ledger for opt_in, including natural
    # partner orders.  Fit every actual-purchase SKU with all three partner
    # spend keys, then sum effects because a recommendation can cross-sell.
    partner_model = {}
    partner = _STATE.get("partner", {})
    partner_days = sorted(d for d in partner if d in days)
    if len(partner_days) >= 4:
        nd = len(partner_days)
        effects = {sku: [] for sku in SKUS}
        errors = {sku: [] for sku in SKUS}
        valid = True
        for outcome_sku in SKUS:
            rows, ys = [], []
            for di, od in enumerate(partner_days):
                info = days[od]
                z = _d(_d(_d(partner[od]).get("by_sku")).get(outcome_sku))
                kept = _i(z.get("kept_orders"))
                refund = _i(z.get("refund_orders"))
                price = float(_i(info["prices"].get(outcome_sku), _price(obs, outcome_sku)))
                y = (kept * (price - _cost(obs, outcome_sku) - _fee(obs, outcome_sku))
                     - refund * _cost(obs, outcome_sku)) / MILLION
                x = [0.0] * (1 + nd + 1 + 3)
                x[0] = 1.0
                x[1 + di] = 1.0
                x[1 + nd] = _i(info["promo"].get(outcome_sku), 0) / 10000.0
                for si, spend_sku in enumerate(SKUS):
                    x[2 + nd + si] = info["spend"].get((spend_sku, "opt_in"), 0) / MILLION
                rows.append(x)
                ys.append(y)
            mean_y = sum(ys) / len(ys)
            beta, se, n = _ridge(rows, ys, [0.05] + [1.5] * nd + [1.0, 0.35, 0.35, 0.35],
                                 [mean_y] + [0.0] * (nd + 4))
            if n < 4:
                valid = False
                break
            for si, spend_sku in enumerate(SKUS):
                effects[spend_sku].append(beta[2 + nd + si])
                errors[spend_sku].append(se[2 + nd + si])
        if valid:
            for sku in SKUS:
                partner_model[sku] = (sum(effects[sku]),
                                      math.sqrt(sum(e ** 2 for e in errors[sku])))
        # Stable direct partner model: day effects, discount and only the
        # matching SKU's opt_in spend.  Cross-SKU partner effects take over
        # gradually as the number of settled partner days grows.
        partner_own = {}
        nd_partner = len(partner_days)
        for sku in SKUS:
            rows, ys = [], []
            for di, od in enumerate(partner_days):
                info = days[od]
                z = _d(_d(_d(partner[od]).get("by_sku")).get(sku))
                kept = _i(z.get("kept_orders"))
                refund = _i(z.get("refund_orders"))
                price = float(_i(info["prices"].get(sku), _price(obs, sku)))
                y = (kept * (price - _cost(obs, sku) - _fee(obs, sku))
                     - refund * _cost(obs, sku)) / MILLION
                x = [0.0] * (1 + nd_partner + 1 + 1)
                x[0] = 1.0
                x[1 + di] = 1.0
                x[1 + nd_partner] = _i(info["promo"].get(sku), 0) / 10000.0
                x[2 + nd_partner] = info["spend"].get((sku, "opt_in"), 0) / MILLION
                rows.append(x)
                ys.append(y)
            mean_y = sum(ys) / len(ys)
            beta, se, n = _ridge(rows, ys, [0.05] + [1.5] * nd_partner + [1.0, 0.35],
                                 [mean_y] + [0.0] * (nd_partner + 2))
            if n >= 4:
                partner_own[sku] = (beta[2 + nd_partner], se[2 + nd_partner])
        w_cross = _clamp((nd_partner - 5) / 6.0, 0.0, 1.0)
        for sku in SKUS:
            if sku in partner_model and sku in partner_own:
                cm, cs = partner_model[sku]
                om, os_ = partner_own[sku]
                partner_model[sku] = (
                    w_cross * cm + (1.0 - w_cross) * om,
                    math.sqrt((w_cross * cs) ** 2 +
                              ((1.0 - w_cross) * os_) ** 2 +
                              w_cross * (1.0 - w_cross) * (cm - om) ** 2))
            elif sku in partner_own:
                partner_model[sku] = partner_own[sku]
    evidence, max_spend = {}, {}
    for d, info in days.items():
        for key, sp in info["spend"].items():
            evidence[key] = evidence.get(key, 0.0) + sp / MILLION
            max_spend[key] = max(max_spend.get(key, 0.0), sp)
    return {"panel": panel, "assoc": assoc, "evidence": evidence,
            "max_spend": max_spend, "promo_coef": promo_coef,
            "promo_se": promo_se, "partner_model": partner_model}


def _delivery_ratio(key):
    days = _STATE["days"]
    ds = [d for d in sorted(days) if days[d]["budgets"].get(key, 0) > 0]
    if not ds:
        return None
    ds = ds[-3:]
    b = sum(days[d]["budgets"].get(key, 0) for d in ds)
    s = sum(days[d]["spend"].get(key, 0) for d in ds)
    return _clamp(s / float(b), 0.0, 1.5) if b else None


def _market_multiplier(obs, sku, ch):
    rnd = _i(obs.get("round"), 1)
    index = _f(obs.get("category_interest_index"), 100.0)
    cyc = obs.get("category_cycle")
    if isinstance(cyc, dict) and _i(cyc.get("window_start")) <= rnd <= _i(cyc.get("window_end")):
        index = 0.7 * index + 0.3 * _f(cyc.get("index"), index)
    mult = _clamp(index / 100.0, 0.75, 1.25)
    scene = SCENE[sku]
    ent = _d(_d(obs.get("entry_interviews")).get(scene))
    sample = _i(ent.get("sample"))
    if sample > 0:
        short = _f(ent.get("brand_shortlisted")) / sample
        other = _f(ent.get("other_preferred")) / sample
        mult *= _clamp(1.0 + 0.35 * (short - other), 0.88, 1.12)
    activity = str(_d(obs.get("rival_activity")).get(scene, "quiet"))
    mult *= {"quiet": 1.03, "active": 0.98, "heavy": 0.92}.get(activity, 1.0)
    demand, competition = {}, {}
    for md in sorted(_STATE["research"]):
        r = _STATE["research"][md]
        if str(r.get("kind")) == "demand":
            for sc, z in _d(r.get("by_context")).items():
                if _i(_d(z).get("sample")) > 0:
                    demand[str(sc)] = _f(_d(z).get("shopping_today")) / _i(_d(z).get("sample"))
        elif str(r.get("kind")) == "competition":
            for sc, z in _d(r.get("by_context")).items():
                for c in ("feed", "intent"):
                    q = _d(_d(z).get(c))
                    if _i(q.get("sample")) > 0:
                        competition[(str(sc), c)] = _clamp(_f(q.get("rival_impressions")) / _i(q.get("sample")), 0, 1)
    if demand:
        avg = sum(demand.values()) / len(demand)
        if avg > 0 and scene in demand:
            mult *= _clamp(0.85 + 0.15 * demand[scene] / avg, 0.85, 1.15)
    if (scene, ch) in competition:
        mult *= _clamp(1.08 - 0.30 * competition[(scene, ch)], 0.80, 1.08)
    return _clamp(mult, 0.65, 1.35)


def _partner(obs, sku):
    z = _d(_d(obs.get("partner_board")).get(sku))
    respondents = _i(z.get("respondents"))
    need = _f(z.get("need_fit")) / respondents if respondents else 0.5
    consider = _f(z.get("already_consider_brand")) / respondents if respondents else 0.3
    price = max(0, _i(z.get("contact_price_fen")))
    capacity = max(0, _i(z.get("capacity_estimate")))
    return _clamp(0.60 + need - 0.25 * consider, 0.45, 1.25), int(capacity * price * 1.10)


def _metrics(obs, models, score):
    out = []
    for sku in SKUS:
        assets = _assets(obs, sku, score)
        tested_assets = [a for a in assets if a["n"] > 0]
        best = tested_assets[0]["score"] if tested_assets else 1.0
        for ch in CHANNELS:
            key = (sku, ch)
            ev = models["evidence"].get(key, 0.0)
            estimates = []
            if key in models["panel"]:
                estimates.append(models["panel"][key])
            if key in models["assoc"]:
                estimates.append(models["assoc"][key])
            if ch == "opt_in" and sku in models.get("partner_model", {}):
                estimates.append(models["partner_model"][sku])
            if estimates and ev >= 0.15:
                # Correlated estimates: average them and inflate uncertainty.
                mean = sum(x[0] for x in estimates) / len(estimates)
                inflation = 1.35 if len(estimates) < 3 else 1.60
                se = math.sqrt(sum(x[1] ** 2 for x in estimates)) / len(estimates) * inflation
            else:
                mean, se = 0.35, 0.75
            market = _market_multiplier(obs, sku, ch)
            creative = _clamp(0.88 + 0.12 * best, 0.85, 1.20)
            mean *= market * creative
            se *= max(0.8, market)
            if ch == "opt_in":
                opp, cap = _partner(obs, sku)
                mean *= opp
            else:
                cap = None
            out.append({"sku": sku, "channel": ch, "key": key, "mean": mean,
                        "se": se, "lcb": mean - 1.35 * se, "ucb": mean + 1.35 * se,
                        "evidence": ev, "delivery": _delivery_ratio(key),
                        "max_spend": models["max_spend"].get(key, 0.0),
                        "partner_cap": cap, "assets": assets})
    return out


def _target(obs, m, ratios, refunds, role):
    sku = m["sku"]
    discount = _i(_d(obs.get("active_discounts_bps")).get(sku), 0)
    price = max(1.0, _price(obs, sku) * (1.0 - discount / 10000.0))
    cost, fee, r = float(_cost(obs, sku)), float(_fee(obs, sku)), refunds[sku]
    margin = ((1 - r) * (price - cost - fee) - r * cost) / ((1 - r) * price)
    break_even = 1.0 / _clamp(margin, 0.15, 0.80)
    factor = {"explore": 0.86, "exploit": 1.00, "weak": 1.10}.get(role, 1.0)
    target = 10000.0 * break_even * factor
    dr = m.get("delivery")
    if dr is not None and dr < 0.25:
        target *= 0.88
    if dr is not None and dr > 0.85 and m.get("lcb", 0.0) < 0.8:
        target *= 1.12
    if role == "exploit" and m.get("lcb", 0.0) > 1.6:
        target *= 0.95
    return int(_clamp(target, 13500.0, 30000.0))


FIXED = {
    1: (("basic", "feed"), ("basic", "intent"), ("travel", "feed"), ("travel", "opt_in")),
    2: (("basic", "intent"), ("basic", "opt_in"), ("premium", "feed"), ("premium", "intent")),
    3: (("travel", "feed"), ("travel", "intent"), ("premium", "feed"), ("premium", "opt_in")),
    4: (("basic", "feed"), ("basic", "opt_in"), ("travel", "intent"), ("travel", "opt_in")),
    5: (("basic", "feed"), ("basic", "intent"), ("premium", "intent"), ("premium", "opt_in")),
    6: (("travel", "feed"), ("travel", "opt_in"), ("premium", "feed"), ("premium", "opt_in")),
}


def _campaign(sid, sku, ch, aid, budget, target):
    return {"id": sid, "sku": sku, "channel": ch, "asset_id": aid,
            "objective": "new_customer", "budget_fen": int(max(0, budget)),
            "target_net_roas_bps": int(max(0, target))}


def _choose_test_asset(m):
    # A newly produced version inherits its parent's engagement prior.  Give it
    # one inexpensive test before going back to repeatedly testing old cuts.
    produced = [a for a in m["assets"]
                if a["route"] != "initial" and a["n"] <= 0]
    if produced:
        produced.sort(key=lambda a: (-a["score"], a["id"]))
        return produced[0]["id"]
    initial = [a for a in m["assets"] if a["route"] == "initial"]
    pool = initial or m["assets"]
    if not pool:
        return None
    pool.sort(key=lambda a: (a["n"], a["id"]))
    return pool[0]["id"]


def _assign(items, rnd):
    slots = ["p%d" % i for i in range(1, 7)]
    used, out = set(), []
    wanted = set(i["metric"]["key"] for i in items)
    for item in items:
        key = item["metric"]["key"]
        same = [s for s in slots if s not in used and _STATE["slot_cfg"].get(s) == key]
        if same:
            exact = [s for s in same if _STATE["slot_asset"].get(s) == item["asset"]]
            sid = exact[0] if exact else same[0]
        else:
            free = [s for s in slots if s not in used and _STATE["slot_cfg"].get(s) not in wanted]
            if not free:
                free = [s for s in slots if s not in used]
            if not free:
                break
            sid = min(free, key=lambda s: (_STATE["slot_last"].get(s, 0), s))
        used.add(sid)
        item["sid"] = sid
        out.append(item)
    for item in out:
        sid = item["sid"]
        _STATE["slot_cfg"][sid] = item["metric"]["key"]
        _STATE["slot_asset"][sid] = item["asset"]
        _STATE["slot_last"][sid] = rnd
    return out


def _fixed_campaigns(obs, metrics, ratios, refunds, service_fee):
    rnd = _i(obs.get("round"), 1)
    by_key = {m["key"]: m for m in metrics}
    items = []
    for key in FIXED.get(rnd, ()):
        m = by_key.get(key)
        aid = _choose_test_asset(m) if m else None
        if m and aid:
            items.append({"metric": m, "role": "explore", "asset": aid, "weight": 1.0})
    items = _assign(items, rnd)
    available = max(0, _i(obs.get("budget_remaining_fen")) - service_fee)
    each = 1200000 if rnd <= 3 else 1500000
    each = min(each, available // max(1, len(items)))
    out = []
    for item in items:
        m = item["metric"]
        b = each
        if m["channel"] == "opt_in":
            b = min(b, m["partner_cap"])
        if b < 50000:
            continue
        out.append(_campaign(item["sid"], m["sku"], m["channel"], item["asset"], b,
                             _target(obs, m, ratios, refunds, "explore")))
        _STATE.setdefault("last_budget", {})[m["key"]] = b
    return out


def _adaptive_campaigns(obs, metrics, ratios, refunds, service_fee):
    rnd = _i(obs.get("round"), 7)
    available = max(0, _i(obs.get("budget_remaining_fen")) - service_fee)
    if available < 100000:
        return []
    ranked = sorted(metrics, key=lambda m: (-m["lcb"], -m["mean"], m["key"]))
    positive = [m for m in ranked if m["lcb"] > 1.0 and m["assets"]]
    items = []
    used = set()

    def add(m, role, asset=None, duplicate=False):
        if m is None or not m["assets"] or len(items) >= 6:
            return
        if m["channel"] == "opt_in" and m["partner_cap"] < 50000:
            return
        if not duplicate and m["key"] in used:
            return
        items.append({"metric": m, "role": role,
                      "asset": asset or m["assets"][0]["id"], "duplicate": duplicate})
        used.add(m["key"])

    def tested_asset(m, skip=None):
        tested = [a for a in m["assets"] if a["n"] > 0 and a["id"] != skip]
        if tested:
            return tested[0]["id"]
        # A positive configuration should normally have a tested creative.  If
        # reports omitted engagement samples, fall back conservatively to the
        # first initial cut rather than an untested produced version.
        initial = [a for a in m["assets"]
                   if a["route"] == "initial" and a["id"] != skip]
        if initial:
            return initial[0]["id"]
        return m["assets"][0]["id"] if m["assets"][0]["id"] != skip else None

    primary = {}
    for m in positive[:4]:
        aid = tested_asset(m)
        if aid:
            add(m, "exploit", aid)
            primary[m["key"]] = aid
    reserve = 5 if rnd <= 20 else 6
    for m in positive[:2]:
        if len(items) >= reserve:
            break
        aid = tested_asset(m, primary.get(m["key"]))
        if aid:
            add(m, "exploit", aid, True)
    if positive and len(items) < 6:
        # A produced cut has only an inherited prior until it receives one
        # inexpensive test.  Prefer testing it in an already profitable
        # configuration, without displacing the SKU holdout.
        candidates = positive + [m for m in metrics if m not in positive]
        for m in candidates:
            fresh = [a for a in m["assets"]
                     if a["route"] != "initial" and a["n"] <= 0]
            if fresh and m["channel"] != "opt_in" or fresh and m["partner_cap"] >= 50000:
                add(m, "explore", _choose_test_asset(m), True)
                if any(i["role"] == "explore" for i in items):
                    break
    # Preserve a holdout SKU while exploring.  This keeps the panel design
    # identified and prevents a common day shock from looking like ad lift.
    holdout = SKUS[(rnd - 7) % 3]
    explore_rank = sorted(metrics, key=lambda m: (
        -(m["ucb"] + 0.55 / math.sqrt(m["evidence"] + 0.1)), m["key"]))
    if not positive:
        for sku in SKUS:
            if sku == holdout:
                continue
            z = [m for m in explore_rank if m["sku"] == sku]
            for m in z[:2]:
                add(m, "explore", _choose_test_asset(m))
    else:
        for m in explore_rank:
            if len(items) >= 6:
                break
            if m["sku"] != holdout:
                add(m, "explore", _choose_test_asset(m))
    if not items:
        return []
    # Once every upper bound is clearly poor, stopping is better than paying
    # for more negative experiments.
    best_ucb = max(m["ucb"] for m in metrics)
    if not positive and rnd >= 16 and best_ucb < 0.55:
        return []
    items = _assign(items, rnd)
    status = _d(obs.get("plan_status"))
    for item in items:
        m = item["metric"]
        st = _d(status.get(item["sid"]))
        if (str(st.get("sku")) == m["sku"] and
                str(st.get("channel")) == m["channel"] and
                str(st.get("asset_id")) == item["asset"]):
            item["stage"] = str(st.get("learning_stage"))
        else:
            item["stage"] = ""
        if item["role"] == "exploit":
            item["weight"] = max(0.15, m["lcb"] - 0.75)
            item["weight"] *= {"established": 1.15, "developing": 1.0,
                               "exploring": 0.90}.get(item["stage"], 1.0)
            if item["duplicate"]:
                item["weight"] *= 0.55
        else:
            item["weight"] = 0.06
    days_left = max(1, 29 - rnd)
    pace = available / float(days_left)
    if positive:
        top = positive[0]["lcb"]
        mult = 1.5 if top < 1.3 else 2.4 if top < 2.0 else 3.4
        cap = int(min(available, pace * mult, 36000000))
    else:
        cap = int(min(available, 2400000 if rnd < 12 else 1200000))
    # Exploration has a fixed small authorization; exploit budgets are capped
    # near the experimentally observed range and grow gradually.
    fixed_cost = sum(600000 if i["role"] == "explore" else 0 for i in items)
    if positive:
        fixed_cost = min(fixed_cost, cap // 3)
    remaining_cap = max(0, cap - fixed_cost)
    exploit = [i for i in items if i["role"] == "exploit"]
    total_w = sum(i["weight"] for i in exploit) or 1.0
    out = []
    for item in items:
        m = item["metric"]
        if item["role"] == "explore":
            b = 600000 if positive else min(600000, cap // max(1, len(items)))
            if rnd >= 12 and not positive:
                b = min(b, 400000)
        else:
            tested = max(1500000.0, m["max_spend"])
            previous = _STATE.setdefault("last_budget", {}).get(m["key"], 0)
            growth = max(tested * 2.5, previous * 1.45)
            config_cap = min(20000000 if m["lcb"] > 2.0 else 12000000, max(3000000.0, growth))
            if m["channel"] == "opt_in":
                config_cap = min(config_cap, m["partner_cap"])
            b = min(config_cap, remaining_cap * item["weight"] / total_w)
        if b < 50000:
            continue
        out.append(_campaign(item["sid"], m["sku"], m["channel"], item["asset"], b,
                             _target(obs, m, ratios, refunds, item["role"])))
        _STATE.setdefault("last_budget", {})[m["key"]] = int(b)
    return out


def _research(obs):
    rnd = _i(obs.get("round"), 1)
    if rnd not in (1, 2, 4, 6):
        return None
    if _i(obs.get("budget_remaining_fen")) < 20 * MILLION:
        return None
    return "demand" if rnd in (1, 4) else "competition"


def _production(obs, metrics, score):
    rnd = _i(obs.get("round"), 1)
    cap = _i(_d(obs.get("production_capacity")).get("available"), 0)
    if rnd < 8 or rnd > 20 or cap <= 0 or _i(obs.get("budget_remaining_fen")) < 30 * MILLION:
        return []
    # Production is irreversible spend.  Require both a credible upper bound
    # and a reasonably attractive point estimate; an uncertain, low-mean market
    # should stop rather than buy three edits on noise.
    if max(m["ucb"] for m in metrics) < 1.00:
        return []
    if max(m["mean"] for m in metrics) < 0.80:
        return []
    catalog = _d(obs.get("asset_catalog"))
    queue = _l(obs.get("production_queue"))
    children = set(str(a.get("parent_asset_id")) for a in catalog.values()
                   if isinstance(a, dict) and a.get("parent_asset_id"))
    queued = set(str(j.get("base_asset_id")) for j in queue if isinstance(j, dict))
    edits = sum(1 for a in catalog.values() if isinstance(a, dict) and str(a.get("route")) == "edit")
    edits += sum(1 for j in queue if isinstance(j, dict) and str(j.get("route")) == "edit")
    reshoots = sum(1 for a in catalog.values() if isinstance(a, dict) and str(a.get("route")) == "reshoot")
    reshoots += sum(1 for j in queue if isinstance(j, dict) and str(j.get("route")) == "reshoot")
    candidates = []
    for sku in SKUS:
        for a in _assets(obs, sku, score):
            if a["route"] != "initial" or a["id"] in children or a["id"] in queued or a["n"] < 100:
                continue
            candidates.append((a["score"], a["id"]))
    candidates.sort(key=lambda z: (-z[0], z[1]))
    if not candidates:
        return []
    # One strong reshoot after edits have supplied cheaper evidence.
    if reshoots == 0 and edits >= 3 and rnd >= 12 and cap >= 2 and candidates[0][0] >= 1.12:
        return [{"base_asset_id": candidates[0][1], "route": "reshoot"}]
    if edits >= 3:
        return []
    return [{"base_asset_id": candidates[0][1], "route": "edit"}]


def _promotion(obs, models):
    rnd = _i(obs.get("round"), 1)
    if rnd > 25:
        return []
    choice = {1: "basic", 4: "travel", 7: "premium"}.get(rnd)
    if choice is None and rnd in (14, 18, 22, 25):
        coefs = models.get("promo_coef", {})
        ses = models.get("promo_se", {})
        # Repeat only a SKU whose matured discount effect is significantly
        # positive; a noisy point estimate is not enough to reduce price again.
        choice = max(SKUS, key=lambda s: coefs.get(s, -1.0) - ses.get(s, 99.0))
        if coefs.get(choice, 0.0) - ses.get(choice, 99.0) <= 0.0:
            choice = None
    if choice is None:
        return []
    start, end = rnd + 1, rnd + 3
    for p in _l(obs.get("promotions")):
        if isinstance(p, dict) and str(p.get("sku")) == choice:
            if not (end < _i(p.get("from_day")) or start > _i(p.get("through_day"))):
                return []
    return [{"sku": choice, "discount_bps": 500}]


def _finalize(obs, campaigns, promotions, refresh, research):
    rnd = _i(obs.get("round"), 1)
    budget = max(0, _i(obs.get("budget_remaining_fen")))
    catalog = _d(obs.get("asset_catalog"))
    units = fee = 0
    clean_refresh = []
    for j in _l(refresh):
        if not isinstance(j, dict):
            continue
        base, route = str(j.get("base_asset_id")), str(j.get("route"))
        if base not in catalog or route not in ("edit", "reshoot"):
            continue
        if rnd + (2 if route == "edit" else 4) > 28:
            continue
        need = 1 if route == "edit" else 2
        if units + need > _i(_d(obs.get("production_capacity")).get("available"), 0):
            continue
        units += need
        fee += EDIT_FEE if route == "edit" else RESHOOT_FEE
        clean_refresh.append({"base_asset_id": base, "route": route})
    if research not in ("demand", "competition") or rnd > 27:
        research = None
    if research:
        fee += RESEARCH_FEE
    if fee > budget:
        clean_refresh, research, fee = [], None, 0
    clean_campaigns, seen = [], set()
    for c in _l(campaigns):
        if not isinstance(c, dict):
            continue
        sid, sku, ch, aid = (str(c.get("id")), str(c.get("sku")),
                             str(c.get("channel")), str(c.get("asset_id")))
        if sid not in ("p1", "p2", "p3", "p4", "p5", "p6") or sid in seen:
            continue
        if sku not in SKUS or ch not in CHANNELS or aid not in catalog:
            continue
        if str(_d(catalog.get(aid)).get("sku")) != sku:
            continue
        b = max(0, _i(c.get("budget_fen")))
        if b <= 0:
            continue
        seen.add(sid)
        clean_campaigns.append(_campaign(sid, sku, ch, aid, b,
                                         max(0, _i(c.get("target_net_roas_bps")))))
    # Explicit partner capacity is shared by all plans for the same SKU.
    partner_groups = {}
    for c in clean_campaigns:
        if c["channel"] == "opt_in":
            partner_groups.setdefault(c["sku"], []).append(c)
    for sku, group in partner_groups.items():
        board = _d(_d(obs.get("partner_board")).get(sku))
        cap = int(max(0, _i(board.get("capacity_estimate"))) *
                  max(0, _i(board.get("contact_price_fen"))) * 1.10)
        total = sum(c["budget_fen"] for c in group)
        if total > cap:
            factor = cap / float(total) if total > 0 else 0.0
            for c in group:
                c["budget_fen"] = int(c["budget_fen"] * factor)
    clean_campaigns = [c for c in clean_campaigns if c["budget_fen"] > 0]
    media = sum(c["budget_fen"] for c in clean_campaigns)
    available = budget - fee
    if media > available:
        if available <= 0:
            clean_campaigns = []
        else:
            factor = available / float(media)
            for c in clean_campaigns:
                c["budget_fen"] = int(c["budget_fen"] * factor)
            clean_campaigns = [c for c in clean_campaigns if c["budget_fen"] > 0]
    clean_promos, seen_sku = [], set()
    for p in _l(promotions):
        if not isinstance(p, dict):
            continue
        sku, bps = str(p.get("sku")), _i(p.get("discount_bps"), -1)
        if sku not in SKUS or sku in seen_sku or bps < 0 or bps > 10000 or rnd > 25:
            continue
        start, end = rnd + 1, rnd + 3
        overlap = False
        for q in _l(obs.get("promotions")):
            if isinstance(q, dict) and str(q.get("sku")) == sku:
                if not (end < _i(q.get("from_day")) or start > _i(q.get("through_day"))):
                    overlap = True
                    break
        if overlap:
            continue
        seen_sku.add(sku)
        clean_promos.append({"sku": sku, "discount_bps": bps})
    action = {}
    if clean_campaigns:
        action["campaigns"] = clean_campaigns
    if clean_promos:
        action["promotion"] = clean_promos
    if clean_refresh:
        action["refresh"] = clean_refresh
    if research:
        action["research"] = research
    return action


def _decide(obs):
    if not isinstance(obs, dict):
        return {}
    incoming = _i(obs.get("round"), 0)
    if incoming < _i(_STATE.get("last_round"), 0):
        # A new run in the same process must not inherit slot or model state.
        _STATE.clear()
        _STATE.update(_fresh_state())
    _STATE["last_round"] = incoming
    _ingest(obs)
    rnd = _i(obs.get("round"), 1)
    ratios, refunds = _margin_ratios(obs)
    models = _fit_models(obs, ratios)
    score = _asset_scores(obs)
    metrics = _metrics(obs, models, score)
    refresh = _production(obs, metrics, score)
    research = _research(obs)
    promotions = _promotion(obs, models)
    service_fee = sum(EDIT_FEE if j.get("route") == "edit" else RESHOOT_FEE for j in refresh)
    if research:
        service_fee += RESEARCH_FEE
    if rnd <= 6:
        campaigns = _fixed_campaigns(obs, metrics, ratios, refunds, service_fee)
    else:
        campaigns = _adaptive_campaigns(obs, metrics, ratios, refunds, service_fee)
    return _finalize(obs, campaigns, promotions, refresh, research)


def decide(observation):
    """Return one valid action for the current opening observation."""
    try:
        # An incomplete report is not a usable opening.  The empty action is
        # always valid and is safer than inferring a day or market from zeros.
        if not isinstance(observation, dict) or not observation:
            return {}
        rnd = observation.get("round")
        budget = observation.get("budget_remaining_fen")
        if (isinstance(rnd, bool) or not isinstance(rnd, int) or
                rnd < 1 or rnd > 28):
            return {}
        if (isinstance(budget, bool) or not isinstance(budget, int) or
                budget < 0):
            return {}
        if not isinstance(observation.get("asset_catalog"), dict):
            return {}
        if not isinstance(observation.get("catalog"), dict):
            return {}
        if not isinstance(observation.get("production_capacity"), dict):
            return {}
        if not isinstance(observation.get("promotions"), list):
            return {}
        if not isinstance(observation.get("reports"), list):
            return {}
        return _decide(observation)
    except Exception:
        # Never turn an unexpected report shape into an invalid whole run.
        return {}
