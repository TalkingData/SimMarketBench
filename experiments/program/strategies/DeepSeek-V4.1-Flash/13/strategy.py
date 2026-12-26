import math

SOURCES = ('campus', 'office', 'creator')
ROUTES = ('blank', 'course', 'project', 'library', 'draft')
SRC_IDX = {'campus': 0, 'office': 1, 'creator': 2}
ROUTE_IDX = {'blank': 0, 'course': 1, 'project': 2, 'library': 3, 'draft': 4}

IMPORT_COST = 160
REMINDER_COST = 12
SERVICE_COST = 900
CHANNEL_RATE = 0.04
DEFAULT_PRICE = 99

A0 = -1.9924301646902063
SA = 1.5
B0 = -0.012
SB = 0.02
C0 = -0.8
SC = 0.7

MATCH = (
    (0.32, 0.50, 0.30, 0.42, 0.28),
    (0.32, 0.28, 0.50, 0.42, 0.30),
    (0.32, 0.26, 0.30, 0.42, 0.50),
)

EARLY_PRICES = (99, 79, 119, 59, 139, 49, 159, 39, 179, 199)
FALLBACK_PRICES = (89, 109, 129, 149, 69, 169, 99, 119, 79, 139)
PRICE_GRID = (19, 29, 39, 49, 59, 69, 79, 89, 99, 109, 119,
              129, 139, 149, 159, 179, 199, 219, 249, 299, 349, 399)

_ST = {
    'cohorts': {},
    'route_stats': {},
    'import_obs': [],
    'search_ewma': [[0.0, 0.0, 0.0, 0.0] for _ in range(3)],
    'rival_history': {},
    'last_day': 0,
}


def _int(x, default=0):
    try:
        v = int(x)
        return v if v >= 0 else default
    except Exception:
        return default


def _sig(z):
    if z >= 0.0:
        if z > 60.0:
            return 1.0
        e = math.exp(-z)
        return 1.0 / (1.0 + e)
    if z < -60.0:
        return 0.0
    e = math.exp(z)
    return e / (1.0 + e)


def _binom_ll(k, n, z):
    # log likelihood for k successes out of n with logit z
    if z > 50.0:
        return k * z - n * z
    if z < -50.0:
        return k * z
    q = _sig(z)
    if q < 1e-12:
        q = 1e-12
    if q > 1.0 - 1e-12:
        q = 1.0 - 1e-12
    return k * math.log(q) + (n - k) * math.log(1.0 - q)


def _action(routes, imports, reminders, price):
    out_routes = []
    for r in routes:
        if r not in ROUTE_IDX:
            r = 'blank'
        out_routes.append(r)
    while len(out_routes) < 3:
        out_routes.append('blank')
    out_imports = []
    out_reminders = []
    for i in range(3):
        imp = _int(imports[i]) if i < len(imports) else 0
        rem = _int(reminders[i]) if i < len(reminders) else 0
        out_imports.append(min(9007199254740991, imp))
        out_reminders.append(min(9007199254740991, rem))
    p = max(1, min(9007199254740991, _int(price, DEFAULT_PRICE)))
    return {
        'routes': out_routes[:3],
        'imports': out_imports,
        'reminders': out_reminders,
        'price_yuan': p,
    }


def _pressure_for_cohort(reg_day, si):
    pressure = 0.0
    for d in range(reg_day, reg_day + 8):
        snap = _ST['rival_history'].get(d)
        if snap is None:
            continue
        offer, cuts = snap
        if offer != 'trial':
            continue
        c = cuts[si] if si < len(cuts) else 0
        if c >= reg_day + 6:
            return 1.0
        if c >= reg_day + 3 and pressure < 0.5:
            pressure = 0.5
    return pressure


def _future_pressure(si, day):
    snap = _ST['rival_history'].get(day)
    if snap is None:
        return 0.0
    offer, cuts = snap
    if offer != 'trial':
        return 0.0
    c = cuts[si] if si < len(cuts) else 0
    if c >= day + 6:
        return 1.0
    if c >= day + 3:
        return 0.5
    return 0.0


def _absorb(obs):
    receipt = obs.get('receipt')
    if not isinstance(receipt, dict) or not receipt:
        return
    searches = receipt.get('searches')
    if isinstance(searches, list) and len(searches) >= 3:
        for s in range(3):
            row = searches[s]
            if not isinstance(row, list):
                continue
            for j in range(min(4, len(row))):
                _ST['search_ewma'][s][j] = _ST['search_ewma'][s][j] * 0.9 + _int(row[j])
    for c in receipt.get('cohorts') or []:
        try:
            day = _int(c.get('registered_day'))
            si = SRC_IDX.get(str(c.get('source')))
            if si is None or day <= 0:
                continue
            route = str(c.get('route', 'blank'))
            ri = ROUTE_IDX.get(route, 0)
            regs = _int(c.get('registrations'))
            saves = _int(c.get('saves'))
            imp = _int(c.get('imports'))
            price = max(1, _int(c.get('price_yuan'), DEFAULT_PRICE))
            key = (day, si)
            old = _ST['cohorts'].get(key)
            if old is None:
                rkey = (si, ri)
                row = _ST['route_stats'].setdefault(rkey, [0, 0, 0])
                row[0] += regs
                row[1] += saves
                row[2] += imp
                _ST['import_obs'].append([si, ri, regs, imp, saves])
            pressure = old.get('trial_pressure') if old is not None else None
            if pressure is None and c.get('subscriptions') is not None:
                pressure = _pressure_for_cohort(day, si)
            subs = c.get('subscriptions')
            if subs is None and old is not None:
                subs = old.get('subs')
            refunds = c.get('refunds')
            if refunds is None and old is not None:
                refunds = old.get('refunds')
            retained = c.get('retained')
            if retained is None and old is not None:
                retained = old.get('retained')
            payout = c.get('payout_fen')
            if payout is None and old is not None:
                payout = old.get('payout_fen')
            reminded_reuses = c.get('reminded_reuses')
            if reminded_reuses is None and old is not None:
                reminded_reuses = old.get('reminded_reuses')
            _ST['cohorts'][key] = {
                'registered_day': day,
                'source': si,
                'route': ri,
                'regs': regs,
                'saves': saves,
                'imports': imp,
                'price': price,
                'subs': subs,
                'refunds': refunds,
                'retained': retained,
                'payout_fen': payout,
                'reminded_reuses': reminded_reuses,
                'trial_pressure': pressure,
            }
        except Exception:
            continue


def _collect_price_obs():
    out = []
    for (day, si), rec in _ST['cohorts'].items():
        subs = rec.get('subs')
        if subs is None:
            continue
        saves = rec.get('saves', 0)
        if saves > 0:
            n = saves
            k = min(subs, n)
        elif subs > 0:
            n = subs
            k = subs
        else:
            continue
        out.append((day, si, rec.get('price', DEFAULT_PRICE), n, k,
                    rec.get('trial_pressure') or 0.0))
    return out


def _opt_intercept(data, b, c):
    a = A0
    for _ in range(8):
        g = -(a - A0) / (SA * SA)
        h = -1.0 / (SA * SA)
        for x, t, n, k in data:
            z = a + b * x + c * t
            q = _sig(z)
            g += k - n * q
            h -= n * q * (1.0 - q)
        if h > -1e-9:
            break
        a -= g / h
        if a < -12.0:
            a = -12.0
        elif a > 6.0:
            a = 6.0
    return a


def _fit_price_model(obs):
    by = [[], [], []]
    for day, si, price, n, k, pressure in obs:
        by[si].append((price - 99.0, pressure, float(n), float(k)))
    if not any(by):
        return {'a': [A0, A0, A0], 'b': B0, 'c': C0, 'fitted': False}

    def evaluate(b, c):
        ll = -0.5 * ((b - B0) / SB) ** 2 - 0.5 * ((c - C0) / SC) ** 2
        aa = [A0, A0, A0]
        for s in range(3):
            data = by[s]
            if not data:
                continue
            a = _opt_intercept(data, b, c)
            aa[s] = a
            ll -= 0.5 * ((a - A0) / SA) ** 2
            for x, t, n, k in data:
                ll += _binom_ll(k, n, a + b * x + c * t)
        return ll, aa

    best_ll = -1e100
    best_b = B0
    best_c = C0
    best_a = [A0, A0, A0]
    for i in range(17):
        b = -0.08 + i * 0.005
        for j in range(9):
            c = -1.6 + j * 0.2
            ll, aa = evaluate(b, c)
            if ll > best_ll:
                best_ll = ll
                best_b = b
                best_c = c
                best_a = aa
    for i in range(-4, 5):
        b = best_b + i * 0.001
        if b > 0.0:
            b = 0.0
        for j in range(-3, 4):
            c = best_c + j * 0.05
            if c > 0.0:
                c = 0.0
            if c < -2.5:
                c = -2.5
            ll, aa = evaluate(b, c)
            if ll > best_ll:
                best_ll = ll
                best_b = b
                best_c = c
                best_a = aa
    return {'a': best_a, 'b': best_b, 'c': best_c, 'fitted': True}


def _refund_rate(si):
    subs = refs = 0
    for (d, s), rec in _ST['cohorts'].items():
        if s != si:
            continue
        su = rec.get('subs')
        rf = rec.get('refunds')
        if su is not None:
            subs += max(0, su)
        if rf is not None:
            refs += max(0, rf)
    # Beta prior: ~12% refunds, two pseudo-subscriptions at 12.5%.
    return (refs + 0.25) / (subs + 2.0)


def _route_prior(si, ri):
    main = (1, 2, 4)[si]
    if ri == main:
        return 0.080
    # Library is a reasonable cross-source second choice for office/creator.
    if ri == 3 and si in (1, 2):
        return 0.070
    if ri == 1 and si == 0:
        return 0.080
    return 0.045


def _route_value(si, ri):
    """Smoothed retained-equivalent quality for one source/route pair."""
    prior = _route_prior(si, ri)
    n = 0.0
    quality = 0.0
    for (d, s), rec in _ST['cohorts'].items():
        if s != si or rec.get('route') != ri:
            continue
        regs = max(0, rec.get('regs', 0))
        if regs <= 0:
            continue
        n += regs
        subs = rec.get('subs')
        retained = rec.get('retained')
        price = max(1, rec.get('price', DEFAULT_PRICE))
        if subs is not None:
            if retained is not None:
                # Retained revenue minus service cost, as equivalent fraction of quote.
                q = (retained * price * (1.0 - CHANNEL_RATE) - subs * 9.0) / (regs * price)
            else:
                q = subs * (1.0 - _refund_rate(si)) / regs
            quality += regs * max(-0.5, min(1.0, q))
        else:
            # Early proxy: saves times a conservative conditional subscription rate.
            saves = rec.get('saves', 0)
            quality += saves * 0.22
    # Strong prior until a route has meaningful exposure.
    return (quality + 18.0 * prior) / (n + 18.0)


def _choose_route(si, day):
    best_ri = (1, 2, 4)[si]
    best = -1e9
    # A small deterministic exploration schedule prevents permanent lock-in.
    keep_prior = day <= 2 or (day % 5 == 1 and day <= 11)
    for ri in range(5):
        v = _route_value(si, ri)
        if not keep_prior:
            n = 0
            for (d, s), rec in _ST['cohorts'].items():
                if s == si and rec.get('route') == ri:
                    n += max(0, rec.get('regs', 0))
            # Mild optimism for under-sampled alternatives, but not enough to
            # abandon a clearly superior matched route.
            v += 0.025 * math.sqrt(math.log(max(2, n + 2)) / max(1, n + 1))
        if v > best:
            best = v
            best_ri = ri
    # Deliberate one-day probes of the second-best prior for each source.
    if day in (5, 10):
        probe = ((1, 2, 3), (2, 3, 1), (4, 3, 1))[si][(day // 5 - 1) % 2]
        # Only probe if the matched route has not shown a clear advantage yet.
        if _route_value(si, probe) + 0.03 >= _route_value(si, best_ri):
            return probe
    return best_ri


def _price_candidates():
    cand = list(range(9, 301))
    return cand


def _expected_pressure(si, day):
    snap = _ST['rival_history'].get(day)
    if snap is None:
        return 0.0
    offer, through = snap
    if offer != 'trial':
        return 0.0
    end = through[si] if si < len(through) else 0
    # Subscription decisions for this registration are summarized ~6 days later.
    if end >= day + 6:
        return 1.0
    if end >= day + 3:
        return 0.35
    if end >= day:
        return 0.15
    return 0.0


def _price_ready():
    obs = _collect_price_obs()
    distinct = set(rec[2] for rec in obs)
    total_n = sum(rec[3] for rec in obs)
    return len(distinct) >= 2 and total_n >= 12 and len(obs) >= 3


def _choose_price(day, regs, route_idx):
    obs = _collect_price_obs()
    distinct = set(o[2] for o in obs)
    total_n = sum(o[3] for o in obs)
    ready = _price_ready()

    # Before there is enough observed subscription response, use a narrow,
    # deliberately varied experiment.  The first two probes are moderate to
    # limit downside if demand is inelastic.
    if not ready:
        early = (99, 89, 109, 79, 119, 99, 129, 69, 139)
        if day <= len(early):
            return early[day - 1]
        # If a price has no variation, force a new point.
        if len(distinct) < 2:
            return 119 if 99 in distinct else 99
        # Continue coarse exploration but stay in a monetarily sensible band.
        probe = (109, 89, 129, 79, 149, 69, 159, 59, 179, 49, 199)
        for p in probe:
            if p not in distinct:
                return p
        return 99

    model = _fit_price_model(obs)
    # Guard against a flat estimated slope causing an absurdly high quote.
    b = min(-0.001, model['b'])
    c = model['c']
    weights = []
    for si in range(3):
        # Expected saves for today's source batch.
        rv = _route_value(si, route_idx[si])
        # Approximate save rate from route quality/subsidy; route_value is in
        # retained-equivalent units, but relative weighting is what matters.
        save_est = max(1.0, regs[si] * 0.33)
        weights.append(save_est)

    best_p = DEFAULT_PRICE
    best_val = -1e100
    for p in _price_candidates():
        val = 0.0
        for si in range(3):
            if regs[si] <= 0:
                continue
            pressure = _expected_pressure(si, day)
            z = model['a'][si] + b * (p - 99.0) + c * pressure
            q = _sig(z)
            r = min(0.6, max(0.01, _refund_rate(si)))
            net_sub = p * 100.0 * (1.0 - CHANNEL_RATE) * (1.0 - r) - SERVICE_COST
            # Expected contribution before subtract fixed costs; no per-user
            # acquisition cost.  Weight each source by its expected safe saves.
            val += weights[si] * q * net_sub
        if val > best_val:
            best_val = val
            best_p = p
    # A small periodic exploration protects against an early noisy fit.
    if day <= 16 and day % 7 == 0:
        alt = 109 if best_p < 104 else 89
        if alt != best_p:
            return alt
    return best_p


def _import_quality(si, route_idx):
    """Expected net contribution per registration, used to rank imports."""
    # Route quality is a retained-equivalent fraction.  Convert with the
    # current source's average realized contribution where possible.
    samples = []
    for (d, s), rec in _ST['cohorts'].items():
        if s != si:
            continue
        regs = max(1, rec.get('regs', 1))
        subs = rec.get('subs')
        retained = rec.get('retained')
        price = max(1, rec.get('price', DEFAULT_PRICE))
        if subs is not None and retained is not None:
            net = retained * price * (1.0 - CHANNEL_RATE) - subs * 9.0
            samples.append(net / regs)
        elif subs is not None:
            net = subs * price * (1.0 - _refund_rate(si)) * (1.0 - CHANNEL_RATE) - subs * 9.0
            samples.append(net / regs)
    if samples:
        return max(0.0, sum(samples) / len(samples))
    # Early prior: high-willingness sources first; all values are in yuan.
    q = _route_value(si, route_idx)
    net_price = 99.0 * (1.0 - _refund_rate(si)) * (1.0 - CHANNEL_RATE) - 9.0
    return max(0.0, q * net_price * 7.0)


def _allocate_imports(regs, slots, cash, route_idx):
    caps = [max(0, regs[i]) for i in range(3)]
    total_cap = sum(caps)
    max_slots = min(max(0, slots), total_cap, max(0, cash // IMPORT_COST))
    if max_slots <= 0:
        return [0, 0, 0]
    weights = []
    for i in range(3):
        # Multiplication by an estimated dollar value gives priority to high
        # contribution sources while retaining proportional coverage.
        v = _import_quality(i, route_idx[i])
        weights.append(max(0.05, caps[i] * (v + 12.0)))
    raw = [max_slots * w / sum(weights) for w in weights]
    alloc = [min(caps[i], int(raw[i])) for i in range(3)]
    used = sum(alloc)
    rem = max_slots - used
    # Largest-remainder allocation, respecting source registration caps.
    while rem > 0:
        best_i = -1
        best_score = -1e100
        for i in range(3):
            if alloc[i] >= caps[i]:
                continue
            frac = raw[i] - int(raw[i])
            score = frac + 0.001 * weights[i] / max(1.0, max(weights))
            if score > best_score:
                best_score = score
                best_i = i
        if best_i < 0:
            break
        alloc[best_i] += 1
        rem -= 1
    return alloc


def decide(observation):
    """Public entry point: return today's Action object."""
    try:
        day = max(1, _int(observation.get('round'), 1))
        if day > _ST['last_day']:
            # Record rival trial availability before evaluating this batch.
            offer = observation.get('rival_offer', 'standard')
            if offer not in ('trial', 'standard'):
                offer = 'standard'
            through = observation.get('rival_through_day') or [0, 0, 0]
            through = [_int(x) for x in (list(through) + [0, 0, 0])[:3]]
            _ST['rival_history'][day] = (offer, through)
        _absorb(observation)
        _ST['last_day'] = max(_ST['last_day'], day)

        regs = [_int(x) for x in (list(observation.get('registrations') or []) + [0, 0, 0])[:3]]
        opted = [_int(x) for x in (list(observation.get('opted_in') or []) + [0, 0, 0])[:3]]
        cash = _int(observation.get('cash_fen'))
        slots = _int(observation.get('import_slots'))

        route_idx = [_choose_route(s, day) for s in range(3)]
        routes = [ROUTES[r] for r in route_idx]
        price = _choose_price(day, regs, route_idx)

        imports = _allocate_imports(regs, slots, cash, route_idx)
        spent_imports = sum(imports) * IMPORT_COST
        cash_left = max(0, cash - spent_imports)

        # Reminders are very cheap relative to expected retained value.  Send to
        # every currently eligible source while respecting the cash constraint.
        reminders = [0, 0, 0]
        for s in range(3):
            if cash_left < REMINDER_COST:
                break
            take = min(opted[s], cash_left // REMINDER_COST)
            reminders[s] = take
            cash_left -= take * REMINDER_COST

        return _action(routes, imports, reminders, price)
    except Exception:
        return _action(['blank', 'blank', 'blank'], [0, 0, 0], [0, 0, 0], DEFAULT_PRICE)


# --- Final policy refinements: later definitions override earlier ones ---

def _route_prior(si, ri):
    """Prior save probability, blending source fit with observed feature demand."""
    base = (
        (0.20, 0.42, 0.27, 0.28, 0.27),
        (0.20, 0.28, 0.42, 0.32, 0.28),
        (0.20, 0.28, 0.28, 0.32, 0.42),
    )[si][ri]
    if 1 <= ri <= 4:
        ew = _ST.get('search_ewma') or [[0.0, 0.0, 0.0, 0.0] for _ in range(3)]
        total = sum(ew[si])
        if total > 1e-9:
            share = ew[si][ri - 1] / total
            base += max(-0.05, min(0.07, 0.25 * (share - 0.25)))
    return base


def _route_value(si, ri):
    """Posterior first-save rate for a source/route pair (empirical Bayes)."""
    prior = _route_prior(si, ri)
    n = 0.0
    saved = 0.0
    for (d, s), rec in _ST.get('cohorts', {}).items():
        if s != si or rec.get('route') != ri:
            continue
        regs = max(0, _int(rec.get('regs')))
        n += regs
        saved += min(regs, max(0, _int(rec.get('saves'))))
    return (saved + 15.0 * prior) / (n + 15.0)


def _choose_route(si, day):
    """Choose route with empirical-Bayes save rate and mild UCB exploration."""
    best_ri = (1, 2, 4)[si]
    best_score = -1e18
    total_n = 0.0
    route_n = {}
    for (d, s), rec in _ST.get('cohorts', {}).items():
        if s != si:
            continue
        r = rec.get('route')
        regs = max(0, _int(rec.get('regs')))
        total_n += regs
        if r is not None:
            route_n[r] = route_n.get(r, 0) + regs
    for ri in range(5):
        v = _route_value(si, ri)
        n = route_n.get(ri, 0)
        if n <= 0:
            bonus = 0.025
        else:
            bonus = 0.045 * math.sqrt(math.log(max(2.0, total_n + 2.0)) / max(1.0, n))
        score = v + bonus
        if score > best_score:
            best_score = score
            best_ri = ri
    return best_ri


def _price_candidates():
    return list(range(9, 200))


def _price_ready():
    obs = _collect_price_obs()
    distinct = set(rec[2] for rec in obs)
    total_n = sum(rec[3] for rec in obs)
    return len(distinct) >= 3 and total_n >= 20 and len(obs) >= 5


def _choose_price(day, regs, route_idx):
    obs = _collect_price_obs()
    distinct = set(o[2] for o in obs)
    ready = _price_ready()
    if not ready:
        early = (99, 89, 109, 79, 119, 99, 129, 69, 139)
        if day <= len(early):
            return early[day - 1]
        if len(distinct) < 3:
            for p in (109, 89, 129, 79, 149):
                if p not in distinct:
                    return p
        probe = (109, 89, 129, 79, 149, 69, 159, 59, 179, 49, 199)
        for p in probe:
            if p not in distinct:
                return p
        return 99

    model = _fit_price_model(obs)
    b = min(-0.001, model['b'])
    c = model['c']
    weights = []
    for si in range(3):
        save_rate = max(0.05, min(0.85, _route_value(si, route_idx[si])))
        weights.append(max(0.01, regs[si] * save_rate))

    best_p = DEFAULT_PRICE
    best_val = -1e100
    for p in _price_candidates():
        val = 0.0
        for si in range(3):
            if regs[si] <= 0:
                continue
            pressure = _expected_pressure(si, day)
            z = model['a'][si] + b * (p - 99.0) + c * pressure
            q = _sig(z)
            r = min(0.6, max(0.01, _refund_rate(si)))
            net_sub = p * 100.0 * (1.0 - CHANNEL_RATE) * (1.0 - r) - SERVICE_COST
            val += weights[si] * q * net_sub
        if val > best_val:
            best_val = val
            best_p = p
    if day <= 16 and day % 7 == 0:
        alt = 109 if best_p < 104 else 89
        if alt != best_p:
            return alt
    return best_p


def decide(observation):
    """Final public entry point: build a cash-safe, schema-valid Action."""
    try:
        day = max(1, _int(observation.get('round'), 1))
        if day > _ST['last_day']:
            offer = observation.get('rival_offer', 'standard')
            if offer not in ('trial', 'standard'):
                offer = 'standard'
            through = observation.get('rival_through_day') or [0, 0, 0]
            through = [_int(x) for x in (list(through) + [0, 0, 0])[:3]]
            _ST['rival_history'][day] = (offer, through)
        _absorb(observation)
        _ST['last_day'] = max(_ST['last_day'], day)

        regs = [_int(x) for x in (list(observation.get('registrations') or []) + [0, 0, 0])[:3]]
        opted = [_int(x) for x in (list(observation.get('opted_in') or []) + [0, 0, 0])[:3]]
        cash = _int(observation.get('cash_fen'))
        slots = _int(observation.get('import_slots'))

        route_idx = [_choose_route(s, day) for s in range(3)]
        routes = [ROUTES[r] for r in route_idx]
        price = _choose_price(day, regs, route_idx)

        reminders = [0, 0, 0]
        cash_left = cash
        for s in range(3):
            if cash_left < REMINDER_COST:
                break
            take = min(opted[s], cash_left // REMINDER_COST)
            reminders[s] = take
            cash_left -= take * REMINDER_COST

        imports = _allocate_imports(regs, slots, cash_left, route_idx)
        spent = sum(imports) * IMPORT_COST + sum(reminders) * REMINDER_COST
        if spent > cash:
            imports = [0, 0, 0]
        return _action(routes, imports, reminders, price)
    except Exception:
        return _action(['blank', 'blank', 'blank'], [0, 0, 0], [0, 0, 0], DEFAULT_PRICE)


def _price_candidates():
    return list(range(9, 250))


def _choose_price(day, regs, route_idx):
    obs = _collect_price_obs()
    distinct = set(o[2] for o in obs)
    ready = _price_ready()
    if not ready:
        early = (99, 89, 109, 79, 119, 99, 129, 69, 139)
        if day <= len(early):
            return early[day - 1]
        for p in (109, 89, 129, 79, 149, 69, 159, 59, 179, 49):
            if p not in distinct:
                return p
        return 99

    model = _fit_price_model(obs)
    b = min(-0.001, model['b'])
    c = model['c']
    weights = []
    for si in range(3):
        save_rate = max(0.05, min(0.85, _route_value(si, route_idx[si])))
        weights.append(max(0.01, regs[si] * save_rate))

    best_p = DEFAULT_PRICE
    best_val = -1e100
    for p in _price_candidates():
        val = 0.0
        for si in range(3):
            if regs[si] <= 0:
                continue
            pressure = _expected_pressure(si, day)
            z = model['a'][si] + b * (p - 99.0) + c * pressure
            q = _sig(z)
            r = min(0.6, max(0.01, _refund_rate(si)))
            net_sub = p * 100.0 * (1.0 - CHANNEL_RATE) * (1.0 - r) - SERVICE_COST
            val += weights[si] * q * net_sub
        if val > best_val:
            best_val = val
            best_p = p

    # Keep the quote in a commercially plausible band; avoid over-fitting a
    # noisy slope into a very high price.
    best_p = max(29, min(199, best_p))
    if day <= 16 and day % 7 == 0:
        alt = 109 if best_p < 104 else 89
        if alt != best_p:
            return alt
    return best_p
