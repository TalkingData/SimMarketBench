import math

# Three stores: office, mall, street; three meals: lunch, dinner (double), party.
STORES = ("office", "mall", "street")
MEALS = ("lunch", "dinner", "party")
CONTENTS = ("menu", "visit", "occasion")
REGULAR = (49, 109, 189)
FOOD = (21, 48, 88)
SEATS = (1, 2, 4)
PRIOR_REPEAT = (0.30, 0.20, 0.12)
FIT = (
    (0.35, -0.05, -0.25),
    (-0.10, 0.35, 0.10),
    (0.05, 0.15, 0.35),
)
# Prior first-choice session distributions, rows stores and columns lunch/dinner.
PREF_PRIOR = (
    ((0.70, 0.025), (0.10, 0.025), (0.12, 0.030)),
    ((0.08, 0.20), (0.10, 0.30), (0.07, 0.25)),
    ((0.04, 0.16), (0.06, 0.30), (0.06, 0.38)),
)
AGE_PRIOR = (0.34, 0.28, 0.23, 0.15)


def _list(x):
    return x if isinstance(x, list) else []


def _int(x, default=0):
    try:
        if isinstance(x, bool):
            return int(x)
        return int(x)
    except Exception:
        return default


def _matrix(x, default=0):
    out = []
    xx = _list(x)
    for s in range(3):
        row = _list(xx[s]) if s < len(xx) else []
        rr = []
        for t in range(2):
            rr.append(max(0, _int(row[t] if t < len(row) else default)))
        out.append(rr)
    return out


def _zeros32():
    return [[0.0, 0.0] for _ in range(3)]


STATE = {}


def _new_state():
    return {
        "actions": {},          # issue day -> action and observed sales
        "batches": {},          # issue day -> latest cumulative batch report
        "samples": [],          # demand regression observations
        "forecasts": {},        # target day -> latest 3x3x2 forecast
        "cap_ratios": [[[] for _ in range(2)] for _ in range(3)],
        "age_counts": [0.0, 0.0, 0.0, 0.0],
        "req_global": [[_zeros32() for _ in range(3)]][0],
        # req_global[meal][store][session]
        "req_main": {},
        "disp_num": [_zeros32() for _ in range(2)],
        # disp_num[weekend 0/1][store][session]; denominator likewise
        "disp_den": [_zeros32() for _ in range(2)],
        "walk": [_zeros32() for _ in range(2)],
        "econ": [],
        "last_round": 0,
        "history": [],
    }


def _norm_matrix(m, prior=None, pseudo=0.0):
    z = _zeros32()
    total = 0.0
    for s in range(3):
        for t in range(2):
            v = max(0.0, float(m[s][t]))
            if prior is not None:
                v += pseudo * max(0.0001, float(prior[s][t]))
            z[s][t] = v
            total += v
    if total <= 0:
        return [[1.0 / 6.0, 1.0 / 6.0] for _ in range(3)]
    for s in range(3):
        for t in range(2):
            z[s][t] /= total
    return z


def _row_matrix(m, store):
    z = _zeros32()
    total = 0.0
    for t in range(2):
        z[store][t] = max(0.0, m[store][t])
        total += z[store][t]
    if total <= 0:
        # Fall back to the global row, then to that store's main session.
        for t in range(2):
            z[store][t] = max(0.0, m[store][t])
            total += z[store][t]
    if total <= 0:
        z[store][0 if store == 0 else 1] = 1.0
        total = 1.0
    for t in range(2):
        z[store][t] /= total
    return z


def _session_pref(st, meal, main, network, batch=None):
    """Probability distribution of actual/expected orders over store/session."""
    if batch is not None:
        req = _matrix(batch.get("requested_sessions"))
        served = _matrix(batch.get("served_sessions"))
        req_sum = sum(sum(r) for r in req)
        served_sum = sum(sum(r) for r in served)
        if not network:
            if served_sum > 0:
                return _norm_matrix(served)
            if req_sum > 0:
                return _norm_matrix(req)
        elif served_sum > 0 or req_sum > 0:
            a = _norm_matrix(served if served_sum > 0 else req)
            b = _norm_matrix(req if req_sum > 0 else served)
            w = 0.70 if served_sum > 0 else 0.0
            z = _zeros32()
            for s in range(3):
                for t in range(2):
                    z[s][t] = w * a[s][t] + (1.0 - w) * b[s][t]
            return _norm_matrix(z)

    prior = PREF_PRIOR[meal]
    g = st["req_global"][meal]
    gp = _norm_matrix(g, prior, 12.0)
    key = (meal, main)
    lm = st["req_main"].get(key)
    if lm is not None:
        local = _norm_matrix(lm, prior, 8.0)
    else:
        local = _row_matrix(prior, main)
    if lm is not None and sum(sum(r) for r in lm) >= 8:
        if not network:
            return _row_matrix(local, main)
        return local
    if not network:
        return _row_matrix(gp, main)
    # Video demand remains concentrated at the featured store even when
    # vouchers are accepted network-wide.
    main_only = _row_matrix(gp, main)
    z = _zeros32()
    for s in range(3):
        for t in range(2):
            main_mass = main_only[s][t] if s == main else 0.0
            z[s][t] = 0.28 * gp[s][t] + 0.72 * main_mass
    return _norm_matrix(z)


def _update_capacity_calibration(st, r, rec):
    yday = r - 1
    ss = rec.get("seat_sessions")
    if not isinstance(ss, list) or len(ss) < 3:
        return
    old_f = st["forecasts"].get(str(yday))
    for s in range(3):
        row = _list(ss[s]) if s < len(ss) else []
        for t in range(2):
            actual = max(0, _int(row[t] if t < len(row) else 0))
            if old_f is not None:
                try:
                    pred = max(0, _int(old_f[s][t]))
                except Exception:
                    pred = 0
                if pred >= 5 and actual >= 0:
                    ratio = min(1.30, max(0.45, actual / float(pred)))
                    arr = st["cap_ratios"][s][t]
                    arr.append(ratio)
                    if len(arr) > 12:
                        del arr[0]


def _capacity(st, day, s, t):
    f = st["forecasts"].get(str(day))
    if f is None:
        return None
    try:
        pred = max(0.0, float(f[s][t]))
    except Exception:
        return None
    ratios = st["cap_ratios"][s][t]
    if ratios:
        m = sum(ratios) / len(ratios)
        # Retain a small buffer for day-to-day forecast error.
        factor = min(1.00, max(0.70, m - 0.025))
    else:
        factor = 0.96
    return max(0.0, pred * factor)


def _process_receipt(st, obs):
    r = _int(obs.get("round"), 1)
    rec = obs.get("receipt")
    if not isinstance(rec, dict) or not rec:
        return
    _update_capacity_calibration(st, r, rec)
    yday = r - 1
    weekend = 1 if ((yday - 1) % 7) >= 5 else 0

    # Record yesterday's sales for the preceding action. There is exactly one
    # new issue batch per day, so receipt.sold is that batch's launch-day sales.
    prev = st["actions"].get(str(r - 1))
    yesterday_batches = _list(rec.get("batches"))
    if prev is not None and not prev.get("sale_recorded"):
        sold = None
        for b in yesterday_batches:
            if _int(b.get("issue_day"), -1) == r - 1:
                sold = max(0, _int(b.get("sold"), 0))
                break
        if sold is None:
            sold = max(0, _int(rec.get("sold"), 0))
        prev["sold"] = sold
        prev["sale_recorded"] = True
        lim = _int(prev.get("action", {}).get("limit"), 0)
        if lim > 0 and sold >= 0.94 * lim:
            # Censored demand observation: actual willingness was above cap.
            yy = math.log(max(0.5, sold * 1.22 + 2.0))
            wt = 0.42
        else:
            yy = math.log(sold + 0.5)
            wt = 1.0
        if prev.get("x") is not None:
            st["samples"].append({"x": prev["x"], "y": yy, "w": wt})
            if len(st["samples"]) > 25:
                st["samples"].pop(0)

    served_delta = _zeros32()
    coupon_seats = _zeros32()
    for bb in yesterday_batches:
        b = _int(bb.get("issue_day"), 0)
        if b <= 0 or b >= r:
            continue
        new = dict(bb)
        old = st["batches"].get(str(b))
        if old is not None and old.get("econ_counted"):
            new["econ_counted"] = True
        first = old is None
        old_req = _matrix(old.get("requested_sessions")) if old else _zeros32()
        old_served = _matrix(old.get("served_sessions")) if old else _zeros32()
        old_requests = max(0, _int(old.get("requests"), 0)) if old else 0
        new_req = _matrix(new.get("requested_sessions"))
        new_served = _matrix(new.get("served_sessions"))

        # Incremental request timing by redemption age. For a newly observed
        # batch, only age one can be attributed safely.
        dreq_total = max(0, _int(new.get("requests"), 0) - old_requests)
        age = yday - b
        if 1 <= age <= 4 and (old is not None or age == 1):
            if dreq_total > 0:
                st["age_counts"][age - 1] += float(dreq_total)

        meal_name = new.get("meal")
        m = MEALS.index(meal_name) if meal_name in MEALS else 0
        network = bool(new.get("network", False))
        main_name = new.get("store")
        main = STORES.index(main_name) if main_name in STORES else 0
        for s in range(3):
            for t in range(2):
                dr = max(0, new_req[s][t] - old_req[s][t])
                if dr:
                    st["req_main"].setdefault((m, main), _zeros32())
                    st["req_main"][(m, main)][s][t] += dr
                    if network:
                        st["req_global"][m][s][t] += dr
                ds = max(0, new_served[s][t] - old_served[s][t])
                if ds:
                    served_delta[s][t] += ds
                    coupon_seats[s][t] += ds * SEATS[m]
        st["batches"][str(b)] = new

        # Count each mature cohort once for repeat/expiry economics.
        if r >= b + 6 and not new.get("econ_counted"):
            sold = max(0, _int(new.get("sold"), 0))
            redeemed = max(0, _int(new.get("redeemed"), 0))
            expired = max(0, _int(new.get("expired_refunds"), 0))
            repeats = max(0, _int(new.get("repeat_orders"), 0))
            cross_fen = max(0, _int(new.get("cross_store_fen"), 0))
            st["econ"].append({
                "meal": m, "sold": sold, "redeemed": redeemed,
                "expired": expired, "repeats": repeats,
                "cross": cross_fen / 1600.0 if network else 0.0,
            })
            new["econ_counted"] = True
            st["batches"][str(b)] = new

    # A mature batch may have no changes on its final report day. Finalize
    # economics from the stored cumulative record even if it is absent there.
    for bkey, new in list(st["batches"].items()):
        try:
            b = int(bkey)
        except Exception:
            continue
        if r < b + 7 or new.get("econ_counted"):
            continue
        sold = max(0, _int(new.get("sold"), 0))
        redeemed = max(0, _int(new.get("redeemed"), 0))
        expired = max(0, _int(new.get("expired_refunds"), 0))
        repeats = max(0, _int(new.get("repeat_orders"), 0))
        cross_fen = max(0, _int(new.get("cross_store_fen"), 0))
        meal_name = new.get("meal")
        m = MEALS.index(meal_name) if meal_name in MEALS else 0
        st["econ"].append({
            "meal": m, "sold": sold, "redeemed": redeemed,
            "expired": expired, "repeats": repeats,
            "cross": cross_fen / 1600.0 if new.get("network") else 0.0,
        })
        new["econ_counted"] = True
        st["batches"][bkey] = new

    # Displacement is recorded by store and lunch/dinner session. Compare it
    # with coupon seats in the same cells; this is a conservative estimate of
    # the chance that a marginal project seat displaces a walk-in.
    disp = _matrix(rec.get("displaced"))
    for s in range(3):
        for t in range(2):
            seats = coupon_seats[s][t]
            if seats > 0:
                st["disp_num"][weekend][s][t] += min(float(disp[s][t]), 2.0 * seats)
                st["disp_den"][weekend][s][t] += seats

    st["history"].append({
        "day": yday,
        "sold": _int(rec.get("sold"), 0),
        "visits": _int(rec.get("visits"), 0),
        "refunds": _int(rec.get("refunds"), 0),
        "repeats": _int(rec.get("repeat_orders"), 0),
        "displacement_fen": _int(rec.get("displacement_fen"), 0),
    })


def _save_forecasts(st, obs, r):
    fc = _list(obs.get("seat_forecast"))
    for i in range(4):
        if i >= len(fc):
            break
        day = r + i + 1
        mat = []
        for s in range(3):
            row = _list(fc[i][s]) if s < len(_list(fc[i])) else []
            mat.append([max(0, _int(row[t] if t < len(row) else 0)) for t in range(2)])
        st["forecasts"][str(day)] = mat


def _timing(st):
    counts = [AGE_PRIOR[i] * 12.0 + st["age_counts"][i] for i in range(4)]
    total = sum(counts)
    return [x / total for x in counts]


def _econ_for_meal(st, m, r):
    sold = redeemed = expired = repeats = 0.0
    for bb in st["batches"].values():
        meal_name = bb.get("meal")
        bm = MEALS.index(meal_name) if meal_name in MEALS else 0
        if bm != m:
            continue
        try:
            b = int(bb.get("issue_day", 0))
        except Exception:
            continue
        age = r - b
        if age < 6:
            continue
        sold += max(0, _int(bb.get("sold"), 0))
        redeemed += max(0, _int(bb.get("redeemed"), 0))
        expired += max(0, _int(bb.get("expired_refunds"), 0))
        # Follow-up consumption needs a little more time to mature.
        if age >= 8:
            repeats += max(0, _int(bb.get("repeat_orders"), 0))
        else:
            repeats += max(0, _int(bb.get("repeat_orders"), 0)) * 0.5
    expiry_rate = (expired + 30.0 * 0.16) / (sold + 30.0)
    request_rate = min(0.97, max(0.55, 1.0 - expiry_rate))
    rp = PRIOR_REPEAT[m]
    repeat_rate = (repeats + 50.0 * rp) / (redeemed + 50.0)
    return request_rate, repeat_rate


def _learn_walkin(st, rec, yday):
    wreq = _matrix(rec.get("walk_in_requests"))
    seats = _matrix(rec.get("seat_sessions"))
    weekend = 1 if ((yday - 1) % 7) >= 5 else 0
    for s in range(3):
        for t in range(2):
            c = seats[s][t]
            w = wreq[s][t]
            if c > 0:
                ratio = float(w) / c
                arr = st["walk"][weekend][s][t]
                # Exponential moving average of demand/capacity ratio.
                st["walk"][weekend][s][t] = 0.65 * arr + 0.35 * ratio if arr > 0 else ratio


def _walk_ratio(st, day, s, t):
    weekend = 1 if ((day - 1) % 7) >= 5 else 0
    v = st["walk"][weekend][s][t]
    if v <= 0:
        # Conservative prior: busy lunch at office and busy dinner elsewhere.
        prior = ((0.95, 0.55), (0.70, 0.95), (0.65, 1.00))
        return prior[s][t]
    return max(0.05, min(1.80, v))


# Feature layout: global, meal, store, nine pair deviations, content,
# price, peer price, media, network, district, weekend, trend.
NF = 32


def _content_fit(store, meal, content):
    score = 0.0
    if content == "menu":
        score += 0.65 if meal == 0 else 0.25
        score += 0.25 if store == 0 else 0.0
    elif content == "visit":
        score += 0.65 if meal == 1 else 0.25
        score += 0.25 if store == 1 else 0.0
    else:
        score += 0.65 if meal == 2 else 0.25
        score += 0.25 if store == 2 else 0.0
    return min(1.0, score)


def _xvec(obs, store, meal, content, price, media, network):
    r = _int(obs.get("round"), 1)
    district = _list(obs.get("district_index"))
    di = max(20, _int(district[store] if store < len(district) else 100, 100))
    peers = _list(obs.get("peer_prices_yuan"))
    through = _list(obs.get("peer_through_day"))
    peer = _int(peers[meal] if meal < len(peers) else 0, 0)
    active = meal < len(through) and _int(through[meal], 0) >= r and peer > 0
    x = [0.0] * NF
    x[0] = 1.0
    if meal == 1:
        x[1] = 1.0
    elif meal == 2:
        x[2] = 1.0
    if store == 1:
        x[3] = 1.0
    elif store == 2:
        x[4] = 1.0
    x[5 + meal * 3 + store] = 1.0
    if content == "visit":
        x[14] = 1.0
    elif content == "occasion":
        x[15] = 1.0
    x[16] = _content_fit(store, meal, content)
    x[17] = math.log(max(1, price) / float(REGULAR[meal]))
    x[18] = math.log(max(1, price) / float(peer)) if active else 0.0
    x[19] = math.log1p(max(0, media) / 500.0)
    x[20] = 1.0 if network else 0.0
    x[21] = math.log(di / 100.0)
    weekend = 1 if ((r - 1) % 7) >= 5 else 0
    if weekend:
        x[22 + store] = 1.0
        if meal == 0:
            x[26] = 1.0
        elif meal == 2:
            x[29] = 1.0
    x[25] = (r - 11.0) / 10.0
    x[27] = x[17] if meal == 1 else 0.0
    x[28] = x[17] if meal == 2 else 0.0
    x[30] = x[19] if meal == 1 else 0.0
    x[31] = x[19] if meal == 2 else 0.0
    return x


def _prior():
    mu = [0.0] * NF
    prec = [8.0] * NF
    mu[0] = math.log(32.0)
    prec[0] = 0.65
    mu[1] = math.log(22.0 / 32.0)
    mu[2] = math.log(10.0 / 32.0)
    prec[1] = prec[2] = 3.0
    prec[3] = prec[4] = 4.0
    for m in range(3):
        for sti in range(3):
            i = 5 + m * 3 + sti
            mu[i] = 0.65 * FIT[sti][m]
            prec[i] = 6.0
    mu[14] = mu[15] = 0.0
    prec[14] = prec[15] = 8.0
    mu[16] = 0.32
    prec[16] = 7.0
    mu[17] = -1.65
    prec[17] = 3.0
    mu[18] = -0.55
    prec[18] = 7.0
    mu[19] = 0.55
    prec[19] = 1.6
    mu[20] = 0.08
    prec[20] = 10.0
    mu[21] = 1.0
    prec[21] = 4.0
    mu[22] = -0.32
    mu[23] = 0.10
    mu[24] = 0.14
    prec[22] = prec[23] = prec[24] = 6.0
    mu[26] = -0.25
    mu[29] = 0.12
    prec[26] = prec[29] = 6.0
    mu[25] = 0.0
    prec[25] = 3.0
    # Hierarchical deviations: lunch is the reference, other meals shrink to it.
    for i in (27, 28):
        mu[i] = 0.0
        prec[i] = 5.0
    for i in (29,):
        mu[i] = 0.0
        prec[i] = 8.0
    for i in (30, 31):
        mu[i] = 0.0
        prec[i] = 5.0
    return mu, prec


def _solve(a, b):
    n = len(b)
    for i in range(n):
        pivot = i
        best = abs(a[i][i])
        for k in range(i + 1, n):
            if abs(a[k][i]) > best:
                best = abs(a[k][i])
                pivot = k
        if best < 1e-12:
            continue
        if pivot != i:
            a[i], a[pivot] = a[pivot], a[i]
            b[i], b[pivot] = b[pivot], b[i]
        piv = a[i][i]
        for k in range(i + 1, n):
            f = a[k][i] / piv
            if f == 0.0:
                continue
            a[k][i] = 0.0
            for j in range(i + 1, n):
                a[k][j] -= f * a[i][j]
            b[k] -= f * b[i]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        v = b[i]
        for j in range(i + 1, n):
            v -= a[i][j] * x[j]
        if abs(a[i][i]) > 1e-12:
            x[i] = v / a[i][i]
    return x


def _coefficients(st):
    mu, prec = _prior()
    a = [[0.0] * NF for _ in range(NF)]
    b = mu[:]
    for i in range(NF):
        a[i][i] = prec[i]
        b[i] *= prec[i]
    for sample in st["samples"]:
        x = sample["x"]
        y = sample["y"]
        w = 2.2 * sample.get("w", 1.0)
        for i in range(NF):
            xi = x[i]
            if xi == 0.0:
                continue
            b[i] += w * xi * y
            for j in range(i, NF):
                v = w * xi * x[j]
                if v:
                    a[i][j] += v
                    if i != j:
                        a[j][i] += v
    for i in range(NF):
        a[i][i] += 1e-7
    try:
        return _solve(a, b)
    except Exception:
        return mu


def _predict_log(coef, x):
    v = 0.0
    for a, b in zip(coef, x):
        v += a * b
    return max(-2.5, min(8.5, v))


def _pending_old(st, obs, r):
    """Expected old request orders and seats on days r+1..r+4."""
    req = [[_zeros32() for _ in range(4)]][0]
    seat_req = [[_zeros32() for _ in range(4)]][0]
    timing = _timing(st)
    outstanding = _list(obs.get("outstanding"))
    by_main_pending = [0.0, 0.0, 0.0]
    known_all_pending = [0.0, 0.0, 0.0]
    cohorts = []
    for key, bb in st["batches"].items():
        try:
            b = int(key)
        except Exception:
            continue
        if b >= r:
            continue
        sold = max(0, _int(bb.get("sold"), 0))
        requests = max(0, _int(bb.get("requests"), 0))
        expired = max(0, _int(bb.get("expired_refunds"), 0))
        pending = max(0.0, float(sold - requests - expired))
        if pending <= 0.01:
            continue
        main_name = bb.get("store")
        main = STORES.index(main_name) if main_name in STORES else 0
        meal_name = bb.get("meal")
        m = MEALS.index(meal_name) if meal_name in MEALS else 0
        network = bool(bb.get("network", False))
        known_all_pending[main] += pending
        age0 = max(1, r - b)
        remaining = [a for a in range(max(age0 + 1, 1), 5) if 1 <= a <= 4]
        if not remaining:
            continue
        # pending includes today's not-yet-requested vouchers, but the
        # forecast starts tomorrow. Use today+future as the normalization
        # denominator so today's share is not shifted onto later days.
        tw = sum(timing[a - 1] for a in range(age0, 5))
        if tw <= 0:
            continue
        pref = _session_pref(st, m, main, network, bb)
        cohorts.append((b, pending, remaining, tw, timing, pref, main, m))
        by_main_pending[main] += pending

    # If known pending exceeds the opening outstanding total, scale it down.
    # If it is below outstanding, leave known cohorts unchanged and add a
    # residual below; scaling up *and* adding residual would double count.
    factors = [1.0, 1.0, 1.0]
    for sti in range(3):
        target = max(0, _int(outstanding[sti] if sti < len(outstanding) else 0, 0))
        if by_main_pending[sti] > target:
            factors[sti] = max(0.0, target / by_main_pending[sti])

    for b, pending, remaining, tw, timing, pref, main, m in cohorts:
        pending *= factors[main]
        qold = SEATS[m]
        rr_old = PRIOR_REPEAT[m]
        for a in remaining:
            if a == age0:
                # Today's requests are not part of the four-day forecast.
                continue
            # Age a occurs on absolute issue day b+a. Forecast index zero
            # is tomorrow (absolute day r+1).
            idx = b + a - r - 1
            if idx < 0 or idx >= 4:
                continue
            frac = timing[a - 1] / tw
            n = pending * frac
            for s in range(3):
                for t in range(2):
                    req[idx][s][t] += n * pref[s][t]
                    seat_req[idx][s][t] += n * qold * (1.0 + 0.20 * rr_old) / 1.20

    # If outstanding includes cohorts absent from changed-batch reports, add a
    # modest generic residual rather than assuming the restaurants are empty.
    for main in range(3):
        target = max(0, _int(outstanding[main] if main < len(outstanding) else 0, 0))
        if target > known_all_pending[main] * 1.25 + 2:
            extra = target - known_all_pending[main]
            m = 0
            for b, bb in st["batches"].items():
                if bb.get("store") == STORES[main]:
                    mm = bb.get("meal")
                    if mm in MEALS:
                        m = MEALS.index(mm)
            pref = _session_pref(st, m, main, False)
            # Unknown older batches have less than four usable days left;
            # some residual likely expires or requests today.
            residual_weights = (0.28, 0.22, 0.16, 0.10)
            for a in range(4):
                n = extra * residual_weights[a]
                for s in range(3):
                    for t in range(2):
                        req[a][s][t] += n * pref[s][t]
                        seat_req[a][s][t] += n * 1.85 * pref[s][t]
    return req, seat_req


def _forecast_seats(st, r, idx, s, t):
    day = r + idx + 1
    c = _capacity(st, day, s, t)
    if c is not None:
        return c
    # Fallback to latest observed initial capacity.
    if st["history"]:
        return 40.0
    return 40.0


def _schedule_base(st, obs, r):
    old, old_seats = _pending_old(st, obs, r)
    capacities = [[_zeros32() for _ in range(4)]][0]
    for i in range(4):
        for s in range(3):
            for t in range(2):
                capacities[i][s][t] = _forecast_seats(st, r, i, s, t)
                old_seats[i][s][t] *= 0.92
    return old, capacities, old_seats


def _displacement_cost(st, day, s, t, capacity, old_project, new_project):
    w = capacity * _walk_ratio(st, day, s, t)
    c = max(0.0, capacity)
    p0 = max(0.0, old_project)
    p1 = p0 + max(0.0, new_project)
    walk0 = min(w, max(0.0, c - p0))
    walk1 = min(w, max(0.0, c - p1))
    return 12.0 * max(0.0, walk0 - walk1)


def _price_grid(meal, peer, r):
    reg = REGULAR[meal]
    if meal == 0:
        vals = [32, 34, 37, 40, 43, 46, 49, 52]
    elif meal == 1:
        vals = [79, 85, 91, 97, 103, 109, 115]
    else:
        vals = [139, 149, 159, 169, 179, 189, 199]
    if peer > 0:
        cap = int(round(REGULAR[meal] * 1.06))
        vals += [min(cap, max(1, peer - 8)), min(cap, max(1, peer - 3)),
                 min(cap, peer), min(cap, peer + 5),
                 min(cap, max(1, int(round(peer * 0.88)))),
                 min(cap, max(1, int(round(peer * 0.94))))]
    vals += [max(1, int(round(reg * 0.82))), max(1, int(round(reg * 0.91)))]
    out = []
    for p in vals:
        p = int(p)
        if p > 0 and p not in out:
            out.append(p)
    return out


def _media_grid(cash_yuan, r):
    vals = [0, 100, 250, 450, 700, 1000, 1400, 2000, 2800, 3800,
            5200, 7000, 9500, 13000, 18000, 25000]
    if cash_yuan > 0:
        vals += [cash_yuan, int(cash_yuan * 0.65), int(cash_yuan * 0.35)]
    out = []
    for v in vals:
        v = max(0, int(v))
        if v <= cash_yuan and v not in out:
            out.append(v)
    return out


def _score_volume(st, obs, r, m, main, network, price, media, n,
                  timing, request_rate, repeat_rate, pref,
                  capacities, old_seats):
    q = SEATS[m]
    total_accepted = 0.0
    total_cross = 0.0
    total_disp = 0.0
    alive = max(0.0, n * request_rate)
    # Each future day corresponds to redemption age i+1. Requests made and
    # refunded today leave the cohort and cannot reappear on a later day.
    for i in range(4):
        remaining_timing = sum(timing[i:])
        if alive <= 1e-9 or remaining_timing <= 1e-9:
            break
        day_n = alive * timing[i] / remaining_timing
        day_requests = day_n
        if not network:
            for s in range(3):
                for t in range(2):
                    req = day_n * pref[s][t]
                    if req <= 1e-9:
                        continue
                    c = capacities[i][s][t]
                    oldp = old_seats[i][s][t]
                    avail = max(0.0, c - oldp)
                    acc = min(req, avail / float(q))
                    if acc <= 0:
                        continue
                    rep = acc * repeat_rate
                    disp = _displacement_cost(st, r + i + 1, s, t, c, oldp,
                                              acc * q + rep)
                    total_accepted += acc
                    total_disp += disp
        else:
            for t in range(2):
                req = [day_n * pref[s][t] for s in range(3)]
                acc = [0.0, 0.0, 0.0]
                avail = [max(0.0, capacities[i][s][t] - old_seats[i][s][t])
                         for s in range(3)]
                for s in range(3):
                    a = min(req[s], avail[s] / float(q))
                    acc[s] += a
                    avail[s] -= a * q
                    req[s] -= a
                for origin in range(3):
                    if req[origin] <= 1e-9:
                        continue
                    order = sorted(range(3), key=lambda z: (z == origin, z == main, z))
                    for dest in order:
                        if req[origin] <= 1e-9:
                            break
                        if avail[dest] <= 1e-6:
                            continue
                        a = min(req[origin], avail[dest] / float(q))
                        acc[dest] += a
                        avail[dest] -= a * q
                        req[origin] -= a
                for s in range(3):
                    a = acc[s]
                    if a <= 1e-9:
                        continue
                    rep = a * repeat_rate
                    c = capacities[i][s][t]
                    oldp = old_seats[i][s][t]
                    total_disp += _displacement_cost(st, r + i + 1, s, t, c, oldp,
                                                    a * q + rep)
                    if s != main:
                        total_cross += a * 16.0
                total_accepted += sum(acc)
        alive = max(0.0, alive - day_requests)

    repeat_margin = total_accepted * repeat_rate * 22.0
    ticket_margin = total_accepted * (0.96 * price - FOOD[m])
    return ticket_margin + repeat_margin - total_cross - total_disp - float(media)


def _novelty_bonus(st, r, main, m, content, price, media, network):
    if r > 10:
        return 0.0
    seen_meals = set()
    seen_pairs = set()
    seen_mc = set()
    seen_content = set()
    media_values = []
    prices_by_meal = [[], [], []]
    counts = [0, 0, 0]
    for a in st["actions"].values():
        act = a.get("action", {})
        if "meal" not in act:
            continue
        mm = MEALS.index(act["meal"]) if act["meal"] in MEALS else 0
        sm = STORES.index(act.get("store", "office")) if act.get("store") in STORES else 0
        cc = act.get("content", "menu")
        ci = CONTENTS.index(cc) if cc in CONTENTS else 0
        seen_meals.add(mm)
        seen_pairs.add((mm, sm))
        seen_mc.add((mm, ci))
        seen_content.add(ci)
        media_values.append(_int(act.get("media_yuan"), 0))
        p = _int(act.get("price_yuan"), REGULAR[mm])
        prices_by_meal[mm].append(p)
        if a.get("sold") is not None:
            counts[mm] += 1
    ci = CONTENTS.index(content) if content in CONTENTS else 0
    bonus = 0.0
    if r <= 4 and m not in seen_meals:
        bonus += 850.0
    elif r <= 8 and counts[m] < 2:
        bonus += 260.0
    if r <= 7 and (m, main) not in seen_pairs:
        bonus += 80.0
    if r <= 8 and (m, ci) not in seen_mc:
        bonus += 150.0
    if r <= 6 and ci not in seen_content:
        bonus += 70.0
    if r <= 8:
        pp = prices_by_meal[m]
        if len(pp) < 2 or all(abs(math.log(max(1, price) / max(1, p))) > 0.075 for p in pp):
            bonus += 95.0
        if media > 0 and all(abs(math.log1p(media / 500.0) - math.log1p(max(0, v) / 500.0)) > 0.28 for v in media_values):
            bonus += 45.0
    if r <= 6 and network and not any(a.get("action", {}).get("network") for a in st["actions"].values()):
        bonus += 35.0
    return bonus

def _choose(st, obs):
    r = max(1, min(21, _int(obs.get("round"), 1)))
    cash_fen = max(0, _int(obs.get("cash_fen"), 0))
    cash_yuan = cash_fen // 100
    coef = _coefficients(st)
    old, capacities, old_seats = _schedule_base(st, obs, r)
    timing = _timing(st)
    peers = _list(obs.get("peer_prices_yuan"))

    best = None
    best_score = -1e100
    candidates = []
    # On the opening day, use all three meal priors; later the learned global
    # meal effects quickly concentrate search on profitable categories.
    forced_meal = {1: 0, 2: 1, 3: 2, 4: 0, 5: 1, 6: 2}.get(r)
    forced_main = {1: 0, 2: 1, 3: 2, 4: 0, 5: 1, 6: 2}.get(r)
    forced_content = {1: 0, 2: 1, 3: 2, 4: 0, 5: 1, 6: 2}.get(r)
    forced_price = {1: 40, 2: 97, 3: 169, 4: 49, 5: 109, 6: 189}.get(r)
    forced_media = {1: 0, 2: 700, 3: 300, 4: 0, 5: 700, 6: 300}.get(r)
    forced_network = {1: False, 2: True, 3: False, 4: False, 5: True, 6: False}.get(r)
    if forced_media is not None and forced_media > cash_yuan:
        forced_media = 0
    if forced_price is not None:
        prices_override = forced_price
    for m in range(3):
        if forced_meal is not None and m != forced_meal:
            continue
        request_rate, repeat_rate = _econ_for_meal(st, m, r)
        peer = _int(peers[m] if m < len(peers) else 0, 0)
        through = _list(obs.get("peer_through_day"))
        if m >= len(through) or _int(through[m], 0) < r:
            peer = 0
        prices = _price_grid(m, peer, r)
        medias = _media_grid(cash_yuan, r)
        if r == 3 and m == 2 and 169 not in prices:
            prices.append(169)
        if forced_media is not None and forced_media <= cash_yuan and forced_media not in medias:
            medias.append(forced_media)
        for main in range(3):
            if forced_main is not None and main != forced_main:
                continue
            for content in range(3):
                if forced_content is not None and content != forced_content:
                    continue
                for network in (False, True):
                    pref = _session_pref(st, m, main, network)
                    for price in prices:
                        if forced_price is not None and price != forced_price:
                            continue
                        for media in medias:
                            if forced_media is not None and media != forced_media:
                                continue
                            if forced_network is not None and network != forced_network:
                                continue
                            x = _xvec(obs, main, m, CONTENTS[content], price,
                                      media, network)
                            logn = _predict_log(coef, x)
                            n = math.exp(logn)
                            # Uncertainty shrinkage: do not trust extreme media
                            # or price extrapolation from a handful of samples.
                            if r <= 4:
                                n = min(n, {0: 150.0, 1: 105.0, 2: 60.0}[m])
                            score = _score_volume(
                                st, obs, r, m, main, network, price, media, n,
                                timing, request_rate, repeat_rate, pref,
                                capacities, old_seats)
                            score += _novelty_bonus(st, r, main, m, CONTENTS[content],
                                                    price, media, network)
                            # Mild complexity penalty for network cross fees is
                            # already explicit; prefer simpler tie-breaking.
                            tie = (0.0001 * price + 0.00001 * media +
                                   (0.01 if network else 0.0) + 0.001 * content)
                            score -= tie
                            if score > best_score:
                                best_score = score
                                best = (main, m, content, price, media, network, x, n,
                                        score - _novelty_bonus(
                                            st, r, main, m, CONTENTS[content],
                                            price, media, network))
                            if r <= 3 and len(candidates) < 20000:
                                candidates.append((score, main, m, content, price,
                                                   media, network, x, n))
    if best is None:
        raise ValueError("no candidate")
    main, m, content, price, media, network, x, n, exploit = best

    # Guard against spending on a campaign whose expected contribution is
    # materially negative. Zero media remains an option, so this mainly avoids
    # pathological extrapolation or nearly useless deep discounts.
    if exploit < -150.0 and r > 2:
        # Re-run a restricted, safe regular-price/no-media comparison.
        safe_best = None
        safe_score = -1e100
        for sm in range(3):
            rr, rp = _econ_for_meal(st, sm, r)
            for s in range(3):
                for c in range(3):
                    for net in (False, True):
                        pref = _session_pref(st, sm, s, net)
                        p = REGULAR[sm]
                        xx = _xvec(obs, s, sm, CONTENTS[c], p, 0, net)
                        nn = math.exp(_predict_log(coef, xx))
                        sc = _score_volume(st, obs, r, sm, s, net, p, 0, nn,
                                           timing, rr, rp, pref,
                                           capacities, old_seats)
                        if sc > safe_score:
                            safe_score = sc
                            safe_best = (s, sm, c, p, 0, net, xx, nn)
        if safe_best is not None and safe_score > exploit:
            main, m, content, price, media, network, x, n = safe_best

    action = {
        "store": STORES[main],
        "meal": MEALS[m],
        "content": CONTENTS[content],
        "price_yuan": int(price),
        "media_yuan": int(min(media, cash_yuan)),
        "network": bool(network),
    }
    return action, x, n, best_score


def decide(observation):
    global STATE
    try:
        if not isinstance(STATE, dict) or "actions" not in STATE:
            STATE = _new_state()
        obs = observation if isinstance(observation, dict) else {}
        r = max(1, min(21, _int(obs.get("round"), 1)))
        if r == 1 and STATE.get("last_round", 0) not in (0, 1):
            STATE = _new_state()
        if r == 1 and STATE.get("last_round", 0) == 1 and "1" in STATE["actions"]:
            STATE = _new_state()
        try:
            _process_receipt(STATE, obs)
        except Exception as exc:
            STATE["receipt_error"] = repr(exc)
        rec = obs.get("receipt")
        if isinstance(rec, dict) and rec and r > 1:
            try:
                _learn_walkin(STATE, rec, r - 1)
            except Exception as exc:
                STATE["walk_error"] = repr(exc)
        try:
            _save_forecasts(STATE, obs, r)
        except Exception as exc:
            STATE["forecast_error"] = repr(exc)
        action, x, n, score = _choose(STATE, obs)
        # Final schema/cash sanitization.
        action["store"] = action["store"] if action["store"] in STORES else "office"
        action["meal"] = action["meal"] if action["meal"] in MEALS else "lunch"
        action["content"] = action["content"] if action["content"] in CONTENTS else "menu"
        action["price_yuan"] = max(1, min(9007199254740991, _int(action.get("price_yuan"), 49)))
        cash_yuan = max(0, _int(obs.get("cash_fen"), 0)) // 100
        action["media_yuan"] = max(0, min(cash_yuan, _int(action.get("media_yuan"), 0)))
        action["network"] = bool(action.get("network", False))
        STATE["actions"][str(r)] = {
            "action": dict(action), "x": x, "pred": n,
            "score": score, "sale_recorded": False,
        }
        STATE["last_round"] = r
        return action
    except Exception as exc:
        try:
            STATE["last_error"] = repr(exc)
        except Exception:
            pass
        # A valid low-risk action is vastly better than an invalid/missing one.
        try:
            cash_yuan = max(0, _int(observation.get("cash_fen"), 0)) // 100
        except Exception:
            cash_yuan = 0
        return {
            "store": "office", "meal": "lunch", "content": "menu",
            "price_yuan": 49, "media_yuan": 0,
            "network": False,
        }
