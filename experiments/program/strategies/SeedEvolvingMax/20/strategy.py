import math

KEYS = ('desk1', 'desk2', 'visit1', 'visit2', 'mail1', 'mail2')
CHANNEL = (0, 0, 1, 1, 2, 2)
MODEL = (0, 1, 0, 1, 0, 1)
HANDLING = (12, 32, 20)
GROUPS = ('direct', 'clear', 'review', 'missing')


def _num(v, lo=0, hi=9007199254740991):
    if isinstance(v, bool):
        return lo
    try:
        x = int(v)
    except Exception:
        return lo
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _logit(p):
    p = min(0.999, max(0.001, p))
    return math.log(p / (1.0 - p))


def _sigmoid(x):
    if x < -30:
        return 0.0
    if x > 30:
        return 1.0
    return 1.0 / (1.0 + math.exp(-x))


def _row(st, i):
    return st['rows'][i]


def _blank_row():
    return {'days': {}, 'lots': {}, 'promo_spend': 0, 'check_spend': 0}


def _new_state():
    return {'last_receipt': 0, 'rows': [_blank_row() for _ in range(6)],
            'spent': {}, 'round': 0, 'beta': 6.5, 'bias': [0.0] * 6,
            'demand_offers': 0}


STATE = _new_state()


def _ingest(st, obs):
    r = obs.get('receipt') if isinstance(obs, dict) else None
    if not isinstance(r, dict) or not r:
        return
    rd = _num(r.get('day'), 0, 100)
    if rd <= 0 or rd <= st['last_receipt']:
        return
    st['last_receipt'] = rd
    panels = r.get('panel') or []
    for i in range(6):
        p = panels[i] if i < len(panels) and isinstance(panels[i], list) else []
        p = [_num(x) for x in p]
        if len(p) < 15:
            p += [0] * (15 - len(p))
        row = _row(st, i)
        rec = row['days'].setdefault(rd, {})
        rec['panel'] = p
        # New unchecked leads receive the direct table today.  The three
        # report groups were enumerated in yesterday's panel, columns 8-10.
        direct_n = max(0, p[1] - p[3])
        group_n = rec.get('report_leads')
        if not isinstance(group_n, list) or len(group_n) < 3:
            prev2 = row['days'].get(rd - 1, {})
            pp = prev2.get('panel')
            if pp is not None and len(pp) >= 11:
                group_n = [_num(pp[8]), _num(pp[9]), _num(pp[10])]
            else:
                group_n = [0, 0, 0]
        rec['offers'] = [direct_n] + [_num(x) for x in group_n[:3]]
        rec['apps'] = p[4]
        flow = r.get('flow') or []
        if i < len(flow) and isinstance(flow[i], list):
            ff = [_num(x) for x in flow[i][:13]]
            ff += [0] * max(0, 13 - len(ff))
            rec['flow'] = ff
        off = rec['offers']
        lx = rec.get('lx') or {}
        weights = rec.get('weights') or [1.0, 1.0, 1.0]
        numx = 0.0
        denx = 0.0
        for g in range(4):
            n = _num(off[g])
            name = GROUPS[g]
            x = lx.get(name)
            if x is None:
                qtab = (rec.get('quotes') or {}).get(name)
                anchor = (rec.get('peer_max') or [0, 0, 0])
                if isinstance(qtab, list) and len(qtab) == 3 and anchor:
                    totals = [qtab[2], qtab[2] + qtab[1], qtab[2] + qtab[0]]
                    aa = 0.0
                    ww = 0.0
                    for j in range(3):
                        if totals[j] > 0 and _num(anchor[j]) > 0:
                            wt = float(weights[j]) if j < len(weights) else 1.0
                            aa += wt * math.log(totals[j] / float(anchor[j]))
                            ww += wt
                    x = aa / ww if ww > 0 else 0.0
            if x is not None:
                numx += n * float(x)
                denx += n
        if denx > 0:
            rec['response'] = [sum(off), p[4], numx / denx]
        contact_price = _num((rec.get('channel') or {}).get('contact_yuan'), 0)
        if contact_price == 0:
            contact_price = _num(rec.get('contact_yuan'), 0)
        row['promo_spend'] += p[0] * contact_price
        row['check_spend'] += p[3] * 9
    lots = r.get('lots') or []
    for lot in lots:
        if not isinstance(lot, list) or len(lot) < 16:
            continue
        orig = _num(lot[0], 0, 100)
        i = _num(lot[1], 0, 5)
        g = _num(lot[2], 0, 3)
        vals = [_num(x) for x in lot[3:16]]
        row = _row(st, i)
        key = (orig, g)
        old = row['lots'].get(key)
        if old is None:
            row['lots'][key] = vals
        else:
            # A batch can appear in several receipts.  Receipt values are
            # daily occurrences, so add them.
            row['lots'][key] = [a + b for a, b in zip(old, vals)]
    spent = r.get('spent_fen')
    if isinstance(spent, dict):
        st['spent'][rd] = spent


def _recent_panel(row, limit=7):
    out = []
    for d in sorted(row['days'], reverse=True):
        p = row['days'][d].get('panel')
        if p is not None:
            out.append((d, row['days'][d]))
            if len(out) >= limit:
                break
    return list(reversed(out))


def _lot_totals(row, group=None):
    v = [0] * 13
    for (orig, g), vals in row['lots'].items():
        if group is not None and g != group:
            continue
        for j in range(13):
            v[j] += vals[j]
    return v


def _resale_factors(st, obs):
    # acc[model][quote group] = [weighted ratio sum, shipped weight].
    acc = [[[0.0, 0.0] for _ in range(4)] for _ in range(2)]
    for i in range(6):
        m = MODEL[i]
        row = _row(st, i)
        for (orig, g), v in row['lots'].items():
            if g < 0 or g > 3:
                continue
            shipped = v[8]
            gross = v[9]
            n_inspect = v[0] + v[1] + v[2]
            if shipped <= 0 or gross <= 0 or n_inspect <= 0:
                continue
            dayrec = row['days'].get(orig, {})
            w = dayrec.get('wholesale')
            if not w:
                continue
            try:
                avg_w = (v[0] * w[0] + v[1] * w[1] + v[2] * w[2]) / float(n_inspect)
            except Exception:
                continue
            if avg_w <= 0:
                continue
            ratio = gross / float(shipped * avg_w)
            if 0.40 <= ratio <= 1.30:
                wt = float(min(shipped, 100))
                acc[m][g][0] += ratio * wt
                acc[m][g][1] += wt
    base = (0.959, 0.965, 0.925, 0.947)
    out = []
    for m in range(2):
        rowout = []
        for g in range(4):
            prior = base[g]
            total = acc[m][g][1]
            if total > 0:
                raw = acc[m][g][0] / total
                k = total / (total + 18.0)
                val = prior * (1.0 - k) + raw * k
            else:
                val = prior
            rowout.append(min(1.08, max(0.50, val)))
        # Clear should not receive a worse learned factor than an otherwise
        # identical review cohort by an implausibly large margin.
        rowout[1] = max(rowout[1], rowout[2] - 0.01)
        out.append(rowout)
    return out


def _row_economics(row, w, handling):
    v = _lot_totals(row)
    acquired = v[5]
    inspected = v[0] + v[1] + v[2]
    returned = v[4]
    # Mature acquisition/return information.  Add weak prior counts so early
    # noisy cohorts do not produce extreme reserve charges.
    return_rate = (returned + 1.0) / (returned + acquired + 8.0)
    return_cost = return_rate * (handling + 33.0)
    check_cost = 9.0 * 0.45  # only a fraction of leads are checked
    return acquired, inspected, returned, return_cost, check_cost


def _sale_probability(row, group):
    v = _lot_totals(row, group)
    acq = float(v[5])
    ret = float(v[4])
    prior = (0.82, 0.90, 0.70, 0.74)[group if 0 <= group <= 3 else 0]
    q = (acq + 8.0 * prior) / (acq + ret + 8.0)
    return min(0.96, max(0.45, q))


def _grade_weights(row):
    counts = [0.0, 0.0, 0.0]
    for rec in row['days'].values():
        f = rec.get('flow')
        if isinstance(f, list) and len(f) >= 3:
            for g in range(3):
                counts[g] += _num(f[g])
    prior = (7.5, 13.5, 9.0)
    total = sum(counts)
    return [(counts[g] + prior[g]) / (total + 30.0) for g in range(3)]


def _base_rate(i, gi=0):
    r = (0.155, 0.110, 0.088)[CHANNEL[i]]
    if MODEL[i] == 1:
        r *= 0.90
    if gi == 1:
        r += 0.018
    elif gi == 2:
        r *= 0.80
    elif gi == 3:
        r *= 0.93
    return min(0.60, max(0.005, r))


def _refresh_responses(st):
    for i in range(6):
        row = _row(st, i)
        for d, rec in row['days'].items():
            p = rec.get('panel')
            lx = rec.get('lx')
            if not isinstance(p, list) or len(p) < 15 or not isinstance(lx, dict):
                continue
            off = rec.get('offers')
            if not isinstance(off, list) or len(off) < 4:
                continue
            quotes = rec.get('quotes') or {}
            offered = []
            for g in range(4):
                n = max(0, _num(off[g]))
                if quotes.get(GROUPS[g]) is None:
                    n = 0
                offered.append(n)
            total = sum(offered)
            if total <= 0:
                continue
            numx = 0.0
            for g in range(4):
                x = lx.get(GROUPS[g])
                if x is None:
                    x = 0.0
                numx += offered[g] * float(x)
            rec['offers_active'] = offered
            rec['response'] = [total, p[4], numx / total]


def _calibrate_demand(st):
    _refresh_responses(st)
    # Learn one common logit-price slope using within-row centered points.
    # Shrink strongly because daily price variation is deliberately small.
    num = 0.0
    den = 0.0
    for i in range(6):
        pts = []
        for d, rec in _row(st, i)['days'].items():
            resp = rec.get('response')
            if not isinstance(resp, list) or len(resp) < 3:
                continue
            n = _num(resp[0])
            apps = min(n, _num(resp[1]))
            x = float(resp[2])
            if n < 20 or not (-0.40 <= x <= 0.20):
                continue
            y = _logit((apps + 0.5) / (n + 1.0))
            w = min(100.0, float(n)) * max(0.8, min(3.0, 0.15))
            pts.append((d, x, y, w))
        if len(pts) < 3:
            continue
        sw = sum(z[3] for z in pts)
        xb = sum(z[1] * z[3] for z in pts) / sw
        yb = sum(z[2] * z[3] for z in pts) / sw
        for d, x, y, w in pts:
            dx = x - xb
            num += w * dx * (y - yb)
            den += w * dx * dx
    beta0 = float(st.get('beta') or 7.0)
    if den > 0.0001:
        raw = num / den
        beta = (6.5 * 1.5 + num) / (1.5 + den)
        # Limit one-day changes and keep the optimizer in a sane range.
        beta = min(beta0 + 1.5, max(beta0 - 1.5, beta))
        st['beta'] = min(12.0, max(2.5, beta))
    beta = float(st.get('beta') or 7.0)
    bias = st.setdefault('bias', [0.0] * 6)
    for i in range(6):
        sw = 0.0
        sy = 0.0
        for d, rec in _row(st, i)['days'].items():
            resp = rec.get('response')
            if not isinstance(resp, list) or len(resp) < 3:
                continue
            n = _num(resp[0])
            apps = _num(resp[1])
            x = float(resp[2])
            if n < 6 or not (-0.50 <= x <= 0.25):
                continue
            apps = min(n, apps)
            y = _logit((apps + 0.5) / (n + 1.0))
            offered = rec.get('offers_active') or resp[0:1] + [0, 0, 0]
            nn = sum(_num(z) for z in offered)
            if nn > 0 and len(offered) == 4:
                rref = sum(_num(offered[g]) * _base_rate(i, g) for g in range(4)) / float(nn)
            else:
                rref = _base_rate(i, 0)
            l0 = _logit(rref)
            bobs = y - l0 - beta * (x - math.log(0.94))
            w = min(120.0, float(n)) * (0.92 ** max(0, int(st.get('round', d)) - d))
            sw += w
            sy += w * bobs
        # Prior bias is zero and has the weight of 25 offers.
        bias[i] = max(-1.1, min(1.1, sy / (sw + 25.0))) if sw > 0 else 0.0


def _recent_check_cost(row, i):
    fees = 0.0
    insp = 0.0
    days = sorted(row['days'], reverse=True)[:8]
    for d in days:
        rec = row['days'][d]
        p = rec.get('panel')
        if isinstance(p, list) and len(p) >= 4:
            fees += 9.0 * _num(p[3])
        f = rec.get('flow')
        if isinstance(f, list) and len(f) >= 3:
            insp += _num(f[0]) + _num(f[1]) + _num(f[2])
    prior = 9.0 if MODEL[i] == 0 else 13.0
    # Ten inspections of prior evidence prevent early low-volume ratios from
    # causing extreme price changes.
    return min(150.0, (fees + 10.0 * prior) / (insp + 10.0))


def _make_prices(st, obs, i, factor, pressure, cash_tight):
    key = KEYS[i]
    ch = CHANNEL[i]
    m = MODEL[i]
    handling = HANDLING[ch]
    row = _row(st, i)
    rnd = _num(obs.get('round'), 1, 28)
    w0 = obs.get('wholesale') or [[0, 0, 0], [0, 0, 0]]
    try:
        w = [min(2000000, _num(x)) for x in w0[m]]
    except Exception:
        w = [0, 0, 0]
    while len(w) < 3:
        w.append(0)
    channel = (obs.get('channels') or {}).get(key) or {}
    peers = channel.get('peer_yuan') or []
    pmax = [0, 0, 0]
    for g in range(3):
        vals = []
        for peer in peers:
            try:
                vals.append(min(2000000, _num(peer[g])))
            except Exception:
                pass
        if vals:
            pmax[g] = max(vals)
        fallback = (0.82, 0.80, 0.76)[g] * w[g]
        if pmax[g] <= 0:
            pmax[g] = int(round(fallback))
        elif w[g] > 0 and pmax[g] > 1.10 * w[g]:
            pmax[g] = int(round(1.03 * w[g]))
    weights = _grade_weights(row)
    beta = float(st.get('beta') or 7.0)
    bias = float((st.get('bias') or [0.0] * 6)[i])
    check_per_insp = _recent_check_cost(row, i)
    congestion = min(1.0, max(0.0, pressure / 0.12))
    if rnd >= 26:
        congestion *= max(0.0, (28.0 - rnd) / 2.0)
    if cash_tight and rnd < 26:
        congestion = max(congestion, 0.75)

    tables = {}
    lxmeta = {}
    totals_by_group = {}
    gains_by_group = {}
    for gi, gname in enumerate(GROUPS):
        try:
            fac = float(factor[gi])
        except Exception:
            fac = 0.955
        if gname == 'clear':
            risk_mult = 0.60
        elif gname == 'review':
            risk_mult = 1.80
        elif gname == 'missing':
            risk_mult = 1.25
        else:
            risk_mult = 1.0
        fac = min(1.08, max(0.50, fac))
        qprob = _sale_probability(row, gi)
        r0 = _base_rate(i, gi)
        l0 = _logit(r0)
        totals = [0, 0, 0]
        gains = [0.0, 0.0, 0.0]
        for g in range(3):
            wg = w[g]
            anchor = max(1.0, float(pmax[g]))
            risk = wg * (0.004 + 0.002 * g) * risk_mult
            net = max(0.0, wg * fac - risk) * 0.985
            fixed = handling + 15.0 + (1.0 - qprob) * 18.0 + check_per_insp
            # Capacity opportunity cost is expressed per inspected device.
            opp = congestion * (12.0 + 0.010 * wg)
            K = net - 14.0
            p_limit = K - (fixed + opp) / qprob
            if p_limit <= 1.0 or K <= 0:
                totals[g] = 0
                gains[g] = -fixed
                continue
            best = None
            # Explore relative public price ratios.  The economic limit is
            # always enforced and also included as a candidate.
            for k in range(81):
                u = 0.50 + 1.10 * k / 80.0
                p = min(anchor * u, p_limit)
                if p < 1.0:
                    continue
                actual_u = max(0.02, p / anchor)
                logit_r = l0 + bias + beta * (math.log(actual_u) - math.log(0.94))
                r = _sigmoid(logit_r)
                G = qprob * (K - p) - fixed
                excess = G - opp
                if excess <= 0:
                    continue
                # Under tight cash, mildly favor lower ticket prices because
                # more transactions can be funded with the same authorization.
                cash_factor = 1.0 + (0.28 if cash_tight else 0.0) * p / max(500.0, wg)
                obj = r * excess / cash_factor
                # Prefer the economic boundary on exact numerical ties.
                obj += 1e-7 * p
                if best is None or obj > best[0]:
                    best = (obj, p, r, G)
            if best is None:
                p = p_limit
                G = qprob * (K - p) - fixed
            else:
                p, G = best[1], best[3]
            p = min(p, K - (fixed + 0.2) / qprob)
            # Small randomized-looking but deterministic probes identify the
            # common demand slope.  Only direct tables and selected days are
            # used; report-group prices remain stable controls.
            if gname == 'direct' and 3 <= rnd <= 16 and not cash_tight:
                phase = (rnd + 2 * i) % 6
                mult = (0.975, 1.0, 1.025, 0.985, 1.0, 1.015)[phase]
                p = min(p * mult, K - (fixed + 0.2) / qprob)
            totals[g] = int(max(0, math.floor(p + 0.25)))
            gains[g] = qprob * (K - totals[g]) - fixed
        # Preserve A>=B>=C; monotonic reductions only lower purchase cost.
        totals[1] = min(totals[1], totals[0])
        totals[2] = min(totals[2], totals[1])
        for g in range(3):
            wg = w[g]
            risk = wg * (0.004 + 0.002 * g) * risk_mult
            net = max(0.0, wg * fac - risk) * 0.985
            fixed = handling + 15.0 + (1.0 - qprob) * 18.0 + check_per_insp
            gains[g] = qprob * (net - 14.0 - totals[g]) - fixed
        floor = totals[2]
        b_bonus = max(0, totals[1] - floor)
        a_bonus = max(0, totals[0] - floor)
        if totals[0] <= 0 and totals[1] <= 0 and floor <= 0:
            tables[gname] = None
        else:
            tables[gname] = [int(floor), int(a_bonus), int(b_bonus)]
        num = den = 0.0
        for g in range(3):
            if totals[g] > 0 and pmax[g] > 0:
                num += weights[g] * math.log(totals[g] / float(pmax[g]))
                den += weights[g]
        lxmeta[gname] = num / den if den > 0 else 0.0
        totals_by_group[gname] = totals
        gains_by_group[gname] = gains
    q = totals_by_group['direct']
    return tables, w, pmax, q, {'lx': lxmeta, 'weights': weights,
                               'gains': gains_by_group.get('direct'),
                               'check_per_insp': check_per_insp}


def _promo_and_checks(st, obs, i, tables, pressure, pmeta):
    key = KEYS[i]
    row = _row(st, i)
    channel = (obs.get('channels') or {}).get(key) or {}
    price = min(1000000, _num(channel.get('contact_yuan'), 0))
    positions = min(1000000, _num(channel.get('positions'), 0))
    hist = _recent_panel(row, 10)
    n_days = len(hist)
    rnd = _num(obs.get('round'), 1, 28)

    contacts = 0.0
    apps = 0.0
    offers = 0.0
    insp_total = 0.0
    acq_total = 0.0
    accepted = 0
    insp_full = 0
    cash_reject = 0
    for d, rec in hist:
        p = rec['panel']
        contacts += p[1]
        apps += p[4]
        accepted += p[11]
        insp_full += p[13]
        cash_reject += p[14]
        off = rec.get('offers') or [0, 0, 0, 0]
        offers += sum(_num(x) for x in off)
        f = rec.get('flow')
        if isinstance(f, list) and len(f) >= 6:
            insp_total += _num(f[0]) + _num(f[1]) + _num(f[2])
            acq_total += _num(f[5])
    if n_days == 0:
        expected_contacts = 30.0
        app_rate = (0.155, 0.110, 0.088)[CHANNEL[i]] * (0.90 if MODEL[i] else 1.0)
    else:
        expected_contacts = max(4.0, contacts / float(n_days))
        if offers >= 20:
            app_rate = (apps + 8.0 * 0.12) / (offers + 8.0)
        else:
            prior = (0.155, 0.110, 0.088)[CHANNEL[i]] * (0.90 if MODEL[i] else 1.0)
            app_rate = (apps + 30.0 * prior) / (offers + 30.0)
    app_rate = min(0.65, max(0.005, app_rate))
    show_rate = (insp_total + 10.0) / (accepted + 14.0) if accepted > 0 else 0.78
    show_rate = min(1.0, max(0.35, show_rate))
    accept_rate = (accepted + 6.0) / (apps + 10.0) if apps > 0 else 0.82
    accept_rate = min(1.0, max(0.30, accept_rate))

    # Fit contacts = organic intercept + yield * assigned positions.  Ridge
    # regularization stabilizes the estimate with only a few daily points.
    pts = []
    for d, rec in hist:
        p = rec['panel']
        if p[0] >= 0 and p[1] > 0:
            pts.append((float(p[0]), float(p[1]), d))
    y = 2.5
    if len(pts) >= 2:
        sw = 0.0
        sx = sy = sxx = sxy = 0.0
        last = max(z[2] for z in pts)
        for x, yy, d in pts:
            w = 0.85 ** max(0, last - d)
            sw += w
            sx += w * x
            sy += w * yy
            sxx += w * x * x
            sxy += w * x * yy
        if sw > 0:
            xm, ym = sx / sw, sy / sw
            var = max(0.0, sxx - sw * xm * xm)
            cov = sxy - sw * xm * ym
            # Ridge toward the prior when position counts have little
            # variation; otherwise the slope is unidentified.
            est = (cov + 6.0 * 2.5) / (var + 6.0)
            y = 0.55 * y + 0.45 * min(30.0, max(0.10, est))
    elif len(pts) == 1 and pts[0][0] > 0:
        # Without an organic baseline, attribute at most half of contacts to
        # purchased positions for the initial value estimate.
        x, yy, d = pts[0]
        y = min(12.0, max(0.2, 0.5 * yy / x))

    weights = pmeta.get('weights') or [0.25, 0.45, 0.30]
    gains = pmeta.get('gains') or []
    if gains and len(gains) == 3:
        unit_gain = sum(max(0.0, gains[g]) * weights[g] for g in range(3))
    else:
        avg_w = sum((obs.get('wholesale')[MODEL[i]][g] if isinstance(obs.get('wholesale'), list) else 0) * weights[g] for g in range(3))
        unit_gain = max(12.0, 17.0 + 0.012 * avg_w)
    unit_gain = max(5.0, min(500.0, unit_gain))
    value_per_position = y * app_rate * accept_rate * show_rate * unit_gain

    viable = any(t is not None for t in tables.values())
    k = 0
    if sum(_num(x) for x in (obs.get('inspection_slots') or [])) <= 0:
        k = 0
    if viable and price > 0 and positions > 0:
        # Three controlled initial observations: medium, larger, zero.  The
        # zero day identifies organic leads; all probes are small and capped.
        if n_days == 0:
            k = min(positions, 4)
        elif n_days == 1:
            k = min(positions, 10)
        elif n_days == 2:
            k = 0
        else:
            affordable = price <= max(1.0, 0.82 * value_per_position)
            if not affordable and n_days < 8 and rnd % 2 == 0:
                k = min(positions, 2)
            elif affordable:
                k = positions
                if insp_full > 0 or cash_reject > 0:
                    k = min(k, max(0, positions // 6))
                elif pressure > 0.12:
                    k = min(k, max(1, positions // 3))
                if n_days < 6:
                    k = min(k, 20)
                else:
                    k = min(k, 60)
                # Do not purchase far beyond the observed daily lead flow.
                max_by_contacts = max(4, int(expected_contacts / max(0.35, y) * 1.8))
                k = min(k, max_by_contacts)
                # Marginal positions are assumed less productive than the
                # early probes.  Require a stricter threshold for large buys.
                if k > 20 and price > 0.62 * value_per_position:
                    k = min(k, 20)
        cash = _num(obs.get('available_yuan'), 0)
        if cash < 250000:
            k = 0
    budget = int(k * price)

    # Prechecks are most valuable on expensive phones.  Keep enough direct
    # quotations in parallel to retain same-day conversion and comparison.
    if n_days == 0:
        check_req = 28 if MODEL[i] == 0 else 42
    else:
        frac = 0.28 if MODEL[i] == 0 else 0.40
        check_req = int(expected_contacts * frac)
        check_req = max(4, min(170, check_req))
    if not viable or rnd >= 28:
        check_req = 0
    if _num(obs.get('available_yuan'), 0) < 20000:
        check_req = 0
    return budget, check_req, int(expected_contacts), app_rate


def _capacity_limits(obs, raw, available):
    """Return optional row limits, activating only under projected scarcity."""
    slots = [_num(x) for x in (obs.get('inspection_slots') or [0, 0, 0])]
    while len(slots) < 3:
        slots.append(0)
    slot_total = sum(slots)
    demands = [0.0] * 6
    rejects = 0
    for i in range(6):
        hist = _recent_panel(_row(STATE, i), 3)
        attempts = 0
        rej = 0
        days = 0
        for d, rec in hist:
            p = rec['panel']
            attempts += p[11] + p[12] + p[13] + p[14]
            rej += p[13] + p[14]
            days += 1
        rejects += rej
        if days:
            recent = attempts / float(days)
        else:
            recent = 0.0
        r = raw[i]
        forecast = max(2.0, r['expected_contacts'] * r['app_rate'] * 1.25)
        demands[i] = max(forecast, recent * 1.08)
    freezes = []
    scores = []
    for i in range(6):
        r = raw[i]
        q = r.get('q') or [0, 0, 0]
        max_phone = max(q[0] if q else 0, 0)
        freeze = max(100, max_phone + HANDLING[CHANNEL[i]] + 33)
        freezes.append(freeze)
        pm = r.get('pmeta') or {}
        gains = pm.get('gains') or [20.0, 20.0, 20.0]
        weights = pm.get('weights') or [0.25, 0.45, 0.30]
        gain = sum(max(2.0, float(gains[g])) * float(weights[g]) for g in range(3))
        scores.append(max(2.0, gain))
    cash_budget = max(0.0, available * 0.90)
    cash_demand = sum(demands[i] * freezes[i] for i in range(6))
    slot_demand = sum(demands)
    scarce = rejects > 0
    if slot_total > 0 and slot_demand > 0.82 * slot_total:
        scarce = True
    if cash_demand > 0.86 * cash_budget:
        scarce = True
    if not scarce or slot_total <= 0:
        return {}
    # Cash scarcity shifts ranking toward contribution per frozen yuan; slot
    # scarcity alone ranks primarily by expected contribution per inspection.
    cash_short = cash_demand > cash_budget
    rank = sorted(range(6), key=lambda i: scores[i] / (freezes[i] ** (0.65 if cash_short else 0.12)), reverse=True)
    quotas = [None] * 6
    remaining_slots = max(1, int(slot_total * 0.94))
    remaining_cash = cash_budget
    # Preserve a small probe quota in each viable row, then allocate the
    # remainder by rank.  This avoids losing all learning after one bad day.
    for i in rank:
        if raw[i]['tables'].get('direct') is None:
            continue
        mini = min(3, int(demands[i]))
        if mini <= 0:
            continue
        can_cash = int(remaining_cash // freezes[i])
        take = min(mini, remaining_slots, max(0, can_cash))
        if take > 0:
            quotas[i] = take
            remaining_slots -= take
            remaining_cash -= take * freezes[i]
    for i in rank:
        desired = int(math.ceil(demands[i])) + 2
        already = quotas[i] or 0
        if desired <= already:
            quotas[i] = already
            continue
        can_cash = int(remaining_cash // freezes[i])
        add = min(desired - already, remaining_slots, max(0, can_cash))
        if add > 0:
            quotas[i] = already + add
            remaining_slots -= add
            remaining_cash -= add * freezes[i]
        elif quotas[i] is None:
            quotas[i] = 0
    limits = {}
    for i in range(6):
        q = quotas[i]
        if q is None:
            continue
        desired = int(math.ceil(demands[i])) + 2
        # Omitting a nonbinding limit preserves flexibility for transfers.
        if q < desired:
            limits[i] = max(0, min(9007199254740991, q))
    return limits


def decide(observation):
    global STATE
    try:
        obs = observation if isinstance(observation, dict) else {}
        rnd = _num(obs.get('round'), 1, 28)
        if rnd == 1 and STATE.get('round', 0) >= 1:
            STATE = _new_state()
        STATE['round'] = rnd
        _ingest(STATE, obs)

        available = _num(obs.get('available_yuan'), 0)
        slots = [_num(x) for x in (obs.get('inspection_slots') or [0, 0, 0])]
        while len(slots) < 3:
            slots.append(0)
        recent_accept = 0
        recent_capacity_reject = 0
        recent_cash_reject = 0
        recent_total = 0
        for i in range(6):
            hist = _recent_panel(_row(STATE, i), 3)
            for d, rec in hist:
                p = rec['panel']
                recent_accept += p[11]
                recent_capacity_reject += p[13] + p[14]
                recent_cash_reject += p[14]
                recent_total += p[11] + p[12] + p[13] + p[14]
        pressure = recent_capacity_reject / float(max(1, recent_total))
        avg_slot_capacity = sum(slots) / 3.0
        if avg_slot_capacity > 0 and recent_accept > 0:
            # High accepted volume relative to currently open future slots is
            # also an early warning of inspection congestion.
            util = recent_accept / float(max(1.0, avg_slot_capacity * 2.0))
            if util > 1.4:
                pressure = max(pressure, 0.10)
        cash_tight = available < 900000 or recent_cash_reject > 0
        factors = _resale_factors(STATE, obs)
        _calibrate_demand(STATE)

        action = {}
        raw = {}
        for i, key in enumerate(KEYS):
            tables, w, pmax, q, pmeta = _make_prices(STATE, obs, i, factors[MODEL[i]], pressure, cash_tight)
            budget, checks, exp_contacts, app_rate = _promo_and_checks(STATE, obs, i, tables, pressure, pmeta)
            raw[i] = {'budget': budget, 'checks': checks, 'tables': tables,
                      'expected_contacts': exp_contacts, 'app_rate': app_rate}
            rec = _row(STATE, i)['days'].setdefault(rnd, {})
            ch = (obs.get('channels') or {}).get(key) or {}
            rec['channel'] = ch
            rec['wholesale'] = w
            rec['quotes'] = tables
            rec['peer_max'] = pmax
            rec['lx'] = pmeta.get('lx')
            rec['weights'] = pmeta.get('weights')
            rec['planned_budget'] = budget
            rec['planned_checks'] = checks

        limits = _capacity_limits(obs, raw, available)

        # Cap total requested reports at 600.  Row order is the service order,
        # so preserve more volume for rows with stronger recent conversion.
        total_checks = sum(raw[i]['checks'] for i in range(6))
        if total_checks > 600:
            # Simple proportional quotas retain at least a few probes in each
            # row; rounding residues are assigned in fixed service order.
            quotas = [0] * 6
            remaining = 600
            for i in range(6):
                if i == 5:
                    quotas[i] = min(raw[i]['checks'], remaining)
                else:
                    q = int(raw[i]['checks'] * 600 / float(total_checks))
                    q = min(q, raw[i]['checks'], remaining)
                    quotas[i] = q
                    remaining -= q
            # Distribute any rounding residue to later rows.
            left = 600 - sum(quotas)
            for i in range(5, -1, -1):
                add = min(left, max(0, raw[i]['checks'] - quotas[i]))
                quotas[i] += add
                left -= add
                if left <= 0:
                    break
            for i in range(6):
                raw[i]['checks'] = quotas[i]

        # Keep the combined promotion + check authorization within available
        # cash.  Checks are small and protected; promotion is scaled first.
        check_cost = 9 * sum(raw[i]['checks'] for i in range(6))
        if check_cost > available:
            allow = available // 9
            for i in range(6):
                take = min(raw[i]['checks'], allow)
                raw[i]['checks'] = take
                allow -= take
            check_cost = 9 * sum(raw[i]['checks'] for i in range(6))
        promo_total = sum(raw[i]['budget'] for i in range(6))
        promo_room = max(0, available - check_cost)
        if promo_total > promo_room:
            # Preserve the fixed-order probes, then scale the rest.  Exact
            # integer budgets remain valid even if they buy fewer positions.
            if promo_total > 0:
                ratio = promo_room / float(promo_total)
                for i in range(6):
                    raw[i]['budget'] = int(raw[i]['budget'] * ratio)
        # Never let advertising authorization consume the entire cash balance
        # when there are viable acquisition quotes.  Actual unspent budget is
        # released, but this conservative reserve preserves appointment cash.
        if rnd == 1:
            promo_cap = min(promo_room, max(20000, int(available * 0.03)))
        else:
            promo_cap = min(promo_room, max(10000, int(available * 0.06)))
        promo_total = sum(raw[i]['budget'] for i in range(6))
        if promo_total > promo_cap and promo_total > 0:
            ratio = promo_cap / float(promo_total)
            for i in range(6):
                raw[i]['budget'] = int(raw[i]['budget'] * ratio)

        for i, key in enumerate(KEYS):
            item = {}
            b = _num(raw[i]['budget'], 0, 9007199254740991)
            c = _num(raw[i]['checks'], 0)
            if b:
                item['budget'] = b
            if c:
                item['checks'] = c
            if i in limits:
                item['limit'] = limits[i]
            for gname in GROUPS:
                table = raw[i]['tables'][gname]
                item[gname] = table  # explicit null is valid
            action[key] = item
            rec = _row(STATE, i)['days'].get(rnd, {})
            rec['planned_budget'] = b
            rec['planned_checks'] = c
        return action
    except Exception:
        # Last-resort valid action: no spend and no quote.  This should never
        # be needed, but an invalid/missing submission is much worse.
        return {}
