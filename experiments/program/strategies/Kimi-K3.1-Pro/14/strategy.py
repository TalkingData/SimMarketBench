"""Weekly listener recall policy.  Standard library only."""
# Process-local state.  A market starts at round one in a fresh process.
_S = {}


def _gapbin(gap):
    if gap <= 2:
        return 0
    if gap == 3:
        return 1
    if gap <= 5:
        return 2
    if gap <= 8:
        return 3
    return 4


def _variants(k):
    # Ordered from specific to general.  Every level is also a backoff model.
    w, g, m, e, f, r, d, c = k
    return (k, (w, g, m, e, f, r, d), (g, m, e, f, r, d),
            (g, m, e, r), (g, m, r), (g, m), (m,), ())


def _add(d, k, y, q):
    a = d.get(k)
    if a is None:
        d[k] = [1, y, q, y * y]
    else:
        a[0] += 1
        a[1] += y
        a[2] += q
        a[3] += y * y


def _mean(a, default=0.0):
    return a[1] / a[0] if a and a[0] else default


def _estimate(state, cat, key):
    """Shrunk treated-minus-control four week net value and return rates."""
    tr = state['treat'].get(cat, {})
    if not tr:
        tr = state['treat'].get(1, {})
    co = state['control']
    vs = _variants(key)
    tg = tr.get(())
    cg = co.get(())
    if tg and cg and tg[0] >= 8:
        u = _mean(tg) - _mean(cg)
        q1 = tg[2] / tg[0]
    elif cat == 2 and state['treat'].get(1, {}).get(()) and cg:
        # A discount cell with no usable history inherits regular messaging.
        tr = state['treat'][1]
        tg = tr.get(())
        u = _mean(tg) - _mean(cg)
        q1 = tg[2] / tg[0]
    else:
        u = 0.0
        q1 = 0.08
    q0 = cg[2] / cg[0] if cg and cg[0] else 0.02
    # Global estimates are mildly shrunk toward no effect, local estimates
    # toward their parent.  This prevents small high-variance revenue cells
    # from producing extravagant discounts or trials.
    if tg and cg:
        rel = tg[0] / (tg[0] + 80.0)
        u *= rel
    for k in reversed(vs[1:]):
        t = tr.get(k)
        c = co.get(k)
        if not t or not c or t[0] < 4 or c[0] < 4:
            continue
        nt, nc = t[0], c[0]
        diff = _mean(t) - _mean(c)
        rel = (nt / (nt + 45.0)) * min(1.0, nc / 80.0)
        u = rel * diff + (1.0 - rel) * u
        r1 = nt / (nt + 22.0)
        q1 = r1 * (t[2] / nt) + (1.0 - r1) * q1
        r0 = nc / (nc + 100.0)
        q0 = r0 * (c[2] / nc) + (1.0 - r0) * q0
    if u < -15.0:
        u = -15.0
    elif u > 45.0:
        u = 45.0
    return [u, max(0.0, min(0.98, q1)), max(0.0, min(0.9, q0))]


def _online_rate(state, offer, mem, gap, prior, strength=25.0):
    """Observed campaign return rate, beta-shrunk to the historical prior."""
    tab = state['online'].get(offer)
    if not tab:
        return prior
    num = prior * strength
    den = strength
    # Exact member/gap, then member-only.  The weights deliberately favour
    # the exact cell without treating a handful of recipients as certainty.
    for key, wt in (((mem, gap), 1.0), ((mem, -1), 0.35)):
        a = tab.get(key)
        if a:
            num += wt * a[1]
            den += wt * a[0]
    return num / den if den else prior


def _context(obs, work):
    up = 1 if obs.get('updates', [0, 0])[work] else 0
    rv = 1 if obs.get('rival_releases', [0, 0])[work] else 0
    return up + 2 * rv


def _initialise(obs):
    global _S
    state = {
        'treat': {1: {}, 2: {}}, 'control': {}, 'online': {},
        'users': [None] * 10001, 'last_plan': {}, 'discount': 6,
        'cash': {}, 'previous_round': 0, 'global_uplift': 0.0, 'global_n': 0, 'global_qz': 0.0
    }
    hist = obs.get('history', [])
    byid = [None] * 10001
    totals = [None] * 10001
    discounts = []
    for row in hist:
        uid = row[0]
        d = byid[uid]
        if d is None:
            d = byid[uid] = {}
        d[row[1]] = row
        t = totals[uid]
        if t is None:
            t = totals[uid] = [0, 0, 0, 0, 0, []]
        if row[2]:
            t[0] += 1
            if row[1] >= -3:
                t[1] += 1
        if row[3]:
            t[2] += 1
            t[5].append(row[1])
            if not row[5]:
                t[3] += 1
                if row[4] and 0 < row[4] < 29 and row[3] == 2:
                    discounts.append(29 - row[4])
        if row[5]:
            t[4] += 1
    if discounts:
        discounts.sort()
        state['discount'] = max(1, min(16, discounts[len(discounts) // 2]))
    cal = {r[0]: r for r in obs.get('past_calendar', [])}
    # Reconstruct eligibility and membership independently for every person.
    # The first five weeks are warm-up because orders preceding the handover
    # are intentionally not present in the event table.
    for uid in range(1, 10001):
        ev = byid[uid] or {}
        last = -99
        valid = -99
        auth = 1
        listens = 0
        contact_weeks = []
        response_weeks = []
        heard_state = 0
        nets = [0.0] * 16
        samples = []
        for w in range(-15, 1):
            row = ev.get(w)
            msg = row[3] if row else 0
            gap = w - last if last != -99 else 99
            eng = 2 if listens >= 6 else (1 if listens >= 2 else 0)
            mem = 2 if valid >= w else (1 if valid != -99 else 0)
            fat = 0
            for cw in contact_weeks:
                if w - 3 <= cw < w:
                    fat += 1
            fat = min(2, fat)
            cc = cal.get(w)
            if cc and w - 1 in cal:
                work = 0  # replaced below; both work contexts are sampled
            contexts = [0, 0]
            debt = 3
            prevheard = heard_state
            if w - 1 in cal:
                prev = cal[w - 1]
                # Work is patched below; opening debt is represented by the
                # maximum of the two works here and refined in the second pass.
                debt0 = max(0, prev[1] - prevheard)
                debt1 = max(0, prev[2] - prevheard)
                debt = (debt0, debt1)
            if cc and w - 1 in cal:
                prev = cal[w - 1]
                for work in (0, 1):
                    up = int(cc[1 + work] > prev[1 + work])
                    rv = int(bool(cc[3 + work]))
                    contexts[work] = up + 2 * rv
            # The current week's own opt-out takes effect after delivery.
            eligible = (auth or bool(row and row[6])) and gap >= 2
            if len(contact_weeks) >= 2:
                rr = len(response_weeks) / float(len(contact_weeks))
                rb = 3 if rr >= 0.5 else 2
            elif contact_weeks:
                rb = 3 if response_weeks else 1
            else:
                rb = 0
            if eligible and w >= -10:
                # Work is obtained from the opening roster below; until then
                # use the stable ID-independent dual entries at finalisation.
                samples.append([w, _gapbin(gap), mem, eng, fat, rb, debt,
                                contexts[:], msg])
            net = 0.0
            if row:
                if row[2]:
                    net -= 0.45
                if msg:
                    net -= 0.38
                    contact_weeks.append(w)
                    if row[2]:
                        response_weeks.append(w)
                if row[4] and not row[5]:
                    net += 0.96 * row[4]
                if row[4] and not row[5]:
                    valid = w + 3
                if row[2]:
                    last = w
                    listens += 1
                if row[6]:
                    auth = 0
            if row and row[2]:
                heard_state = max(heard_state, row[2])
            nets[w + 15] = net
        # Opening roster supplies each ID's work.
        work = 0
        # roster_map is attached temporarily below after this loop's use.
        samples2 = samples
        for sm in samples2:
            w, g, m, e, f, rb, debt, contexts, msg = sm
            if w > -3:
                sm.append(None)
                continue
            y = sum(nets[w + 15:w + 19])
            # Add both work labels only as a fallback?  Actual work is patched
            # in the second, roster-driven pass below.
            sm.append(y)
        base = totals[uid] or [0, 0, 0, 0, 0, []]
        totals[uid] = [base[0], base[1], base[2], base[3], base[4], base[5], samples, byid[uid]]
    roster = {r[0]: r for r in obs.get('listeners', [])}
    for uid in range(1, 10001):
        t = totals[uid]
        if t is None:
            t = [0, 0, 0, 0, 0, [], [], None]
        work = roster[uid][1] if uid in roster else 0
        for sm in t[6]:
            if sm[-1] is None:
                continue
            w, g, m, e, f, rb, debt, contexts, msg, y = sm
            db = debt[work] if isinstance(debt, tuple) else 3
            db = 0 if db <= 0 else (1 if db == 1 else (2 if db <= 3 else 3))
            key = (work, g, m, e, f, rb, db, contexts[work])
            q = 1 if (byid[uid] and w in byid[uid] and byid[uid][w][2]) else 0
            if msg:
                for vk in _variants(key):
                    _add(state['treat'][2 if msg == 2 else 1], vk, y, q)
            else:
                for vk in _variants(key):
                    _add(state['control'], vk, y, q)
        # total, recent, contacts, orders, refunds, contact weeks, responses
        responses = 0
        for cw in t[5]:
            er = (byid[uid] or {}).get(cw)
            if er and er[2]:
                responses += 1
        state['users'][uid] = [t[0], t[1], t[2], t[3], t[4], t[5][:], responses]
    tg = state['treat'][1].get(())
    td = state['treat'][2].get(())
    cg = state['control'].get(())
    if tg and cg:
        # Treat the handover as the randomised campaign experiment it is.
        # A noisy subgroup must not overrule an overall non-positive effect.
        vals = [tg]
        if td:
            vals.append(td)
        nt = sum(x[0] for x in vals)
        yt = sum(x[1] for x in vals)
        state['global_uplift'] = yt / nt - _mean(cg)
        state['global_n'] = nt
        nc = cg[0]
        vt = max(0.0, sum(x[3] for x in vals) / nt - (yt / nt) ** 2)
        vc = max(0.0, cg[3] / nc - _mean(cg) ** 2)
        state['global_se'] = (vt / nt + vc / nc) ** 0.5
        qt = sum(x[2] for x in vals) / nt
        qc = cg[2] / nc
        qse = (max(0.001, qt * (1 - qt)) / nt + max(0.001, qc * (1 - qc)) / nc) ** 0.5
        state['global_qz'] = (qt - qc) / qse
    _S = state


def _absorb_events(obs):
    """Update engagement and campaign response rates from last week's rows."""
    state = _S
    plan = state.get('last_plan', {})
    # All eligible people, including controls, were retained in last_plan.
    aggregate = {}
    for row in obs.get('events', []):
        uid = row[0]
        u = state['users'][uid]
        if u is None:
            u = state['users'][uid] = [0, 0, 0, 0, 0, []]
        if row[5]:
            u[0] += 1
            u[1] += 1
            if row[1]:
                u[6] += 1
        rec = plan.get(uid)
        if rec:
            offer, mem, gap, sent = rec[:4]
            if offer == 'D' and row[1]:
                offer = 'D' + str(int(row[4]))
            q = 1 if row[5] else 0
            cash = 0.0
            if row[7] and not row[8]:
                cash += 0.96 * row[7]
            if row[5]:
                cash -= 0.45
            if sent:
                cash -= 0.38
                if row[3]:
                    cash -= 1.65
            ca = state['cash'].setdefault(offer, [0, 0.0])
            ca[0] += 1; ca[1] += cash
            a = aggregate.get(offer)
            if a is None:
                a = aggregate[offer] = {}
            for k in ((mem, gap), (mem, -1)):
                z = a.get(k)
                if z is None:
                    a[k] = [1, q]
                else:
                    z[0] += 1
                    z[1] += q
    # Controls and non-returning recipients do not necessarily have an event
    # row? Recipients always do; explicitly account for planned controls.
    event_ids = {r[0] for r in obs.get('events', [])}
    for uid, rec in plan.items():
        if uid in event_ids:
            continue
        offer, mem, gap, sent = rec[:4]
        if offer == 'D' and len(rec) > 4:
            offer = 'D' + str(int(rec[4]))
        ca = state['cash'].setdefault(offer, [0, 0.0])
        ca[0] += 1
        if sent:
            ca[1] -= 0.38
            if offer == 'T':
                ca[1] -= 1.65
        # Non-returning discounted recipients have no event row. Their
        # exact discount is supplied by last_plan below when available.
        a = aggregate.get(offer)
        if a is None:
            a = aggregate[offer] = {}
        for k in ((mem, gap), (mem, -1)):
            z = a.get(k)
            if z is None:
                a[k] = [1, 0]
            else:
                z[0] += 1
    # Each exact discounted arm also contributes to the pooled D estimate.
    pooled = {}
    for offer in list(aggregate):
        if len(offer) > 1 and offer[0] == 'D' and offer[1:].isdigit():
            a = aggregate[offer]
            destp = pooled.setdefault('D', {})
            for k, z in a.items():
                old = destp.get(k)
                if old:
                    old[0] += z[0]; old[1] += z[1]
                else:
                    destp[k] = z[:]
    aggregate.update(pooled)
    for offer, a in aggregate.items():
        dest = state['online'].setdefault(offer, {})
        for k, z in a.items():
            old = dest.get(k)
            if old:
                old[0] += z[0]
                old[1] += z[1]
            else:
                dest[k] = z[:]
            if dest[k][0] > 2500:
                scale = 2500.0 / dest[k][0]
                dest[k][0] = 2500
                dest[k][1] *= scale
    pd_n = 0; pd_cash = 0.0
    for offer, val in list(state.get('cash', {}).items()):
        if len(offer) > 1 and offer[0] == 'D' and offer[1:].isdigit():
            pd_n += val[0]; pd_cash += val[1]
    if pd_n:
        state['cash']['D'] = [pd_n, pd_cash]
    # Fatigue uses actual sends where visible.
    for row in obs.get('events', []):
        if row[1]:
            state['users'][row[0]][5].append(obs['round'] - 1)
            state['users'][row[0]][2] += 1


def decide(observation):
    """Return a valid Action for the opening observation."""
    global _S
    rnd = int(observation.get('round', 1))
    if rnd == 1 or not _S:
        _initialise(observation)
    else:
        _absorb_events(observation)
    state = _S
    listeners = observation.get('listeners', [])
    latest = observation.get('latest', [1, 1])
    groups = {}
    candidates = []
    plan = {}
    if not state.get('global_n', 0) and not state.get('online'):
        state['last_plan'] = {}
        return {'batches': []}
    base_discount = state['discount']
    cash0 = state.get('cash', {}).get('N')
    cash0 = cash0[1] / cash0[0] if cash0 and cash0[0] else 0.0
    global_scale = 1.0
    if rnd == 1 and state.get('global_n', 0) >= 300:
        gu = state.get('global_uplift', 0.0)
        se = max(0.05, state.get('global_se', 1.0))
        # Continuous confidence shrinkage: noisy null experiments produce
        # little sending, while a strong campaign signal remains untouched.
        value_scale = max(0.12, min(1.0, 0.28 + 0.50 * gu / se))
        response_scale = max(0.20, min(1.0, 0.25 + 0.22 * state.get('global_qz', 0.0)))
        global_scale = max(value_scale, response_scale)
    for row in listeners:
        uid, work, last, heard, until, auth, eligible = row
        if not auth or not eligible:
            continue
        gap = rnd - last if last > -90 else 99
        g = _gapbin(gap)
        mem = 2 if until >= rnd else (1 if until != -99 else 0)
        u = state['users'][uid] or [0, 0, 0, 0, 0, [], 0]
        eng = 2 if (u[0] >= 6 or u[1] >= 2) else (1 if (u[0] >= 2 or u[1] >= 1) else 0)
        fat = 0
        for cw in u[5]:
            if rnd - 3 <= cw < rnd:
                fat += 1
        fat = min(2, fat)
        if u[2] >= 2:
            rr = u[6] / float(u[2])
            rb = 3 if rr >= 0.5 else 2
        elif u[2]:
            rb = 3 if u[6] else 1
        else:
            rb = 0
        up_now = 1 if observation.get('updates', [0, 0])[work] else 0
        prior_latest = max(0, latest[work] - up_now)
        db = max(0, prior_latest - heard)
        db = 0 if db == 0 else (1 if db == 1 else (2 if db <= 3 else 3))
        ctx = _context(observation, work)
        key = (work, g, mem, eng, fat, rb, db, ctx)
        reg = _estimate(state, 1, key)
        dis = _estimate(state, 2, key)
        if rnd == 1:
            reg[0] *= global_scale
            dis[0] *= global_scale
        # Campaign data calibrates response without discarding the much larger
        # handover sample.  Controls use offer N.
        q0 = _online_rate(state, 'N', mem, g, reg[2], 45.0)
        qr = _online_rate(state, 'R', mem, g, reg[1], 30.0)
        qd = _online_rate(state, 'D', mem, g, dis[1], 30.0)
        if state['online'].get('R'):
            den = max(0.025, reg[1] - reg[2])
            # Net value per incremental return is learned from the full
            # handover cash flow; the current market supplies its return rate.
            v = max(2.0, min(16.0, (reg[0] + 0.38) / den))
            cr = state.get('cash', {}).get('R')
            if cr and cr[0] >= 20 and cash0 is not None:
                cv = (cr[1] / cr[0] - cash0 + 0.38) / max(0.025, qr - q0)
                cv = max(0.5, min(16.0, cv))
                wt = min(0.30, cr[0] / 12000.0)
                v = (1 - wt) * v + wt * cv
            reg[0] = v * max(0.0, qr - q0) - 0.38
        if state['online'].get('D') or any(str(k).startswith('D') for k in state['online']):
            den = max(0.025, dis[1] - dis[2])
            v = max(1.0, min(16.0, (dis[0] + 0.38) / den))
            cr = state.get('cash', {}).get('D')
            if cr and cr[0] >= 20 and cash0 is not None:
                cv = (cr[1] / cr[0] - cash0 + 0.38) / max(0.025, qd - q0)
                cv = max(0.5, min(16.0, cv))
                wt = min(0.30, cr[0] / 12000.0)
                v = (1 - wt) * v + wt * cv
            dis[0] = v * max(0.0, qd - q0) - 0.38
        best = reg[0]
        offer = 'R'
        trial = False
        discount = 0
        if mem != 2 and dis[0] > best + 0.08:
            best = dis[0]
            offer = 'D'
            discount = base_discount
            # Proven full-price buyers need less inducement than never buyers.
            if u[3] >= 2:
                discount = max(1, discount - 2)
            elif u[3] == 0:
                discount = min(16, discount + 2)
            # Exact arms are learned independently online.  A tiny, stable
            # exploration share estimates adjacent price points; pooled D
            # still supplies the prior so early evidence cannot dominate.
            if rnd <= 4 and ((uid * 53 + rnd * 29) % 1000) < 12:
                step = 2 if ((uid + rnd) & 1) else -2
                discount = max(1, min(16, discount + step))
            exact = state['online'].get('D' + str(int(discount)))
            if exact:
                exq = _online_rate(state, 'D' + str(int(discount)), mem, g, qd, 40.0)
                denx = max(0.025, dis[1] - dis[2])
                vx = max(1.0, min(16.0, (dis[0] + 0.38) / denx))
                exact_value = vx * max(0.0, exq - q0) - 0.38
                # Immediate cash already contains the actual discounted
                # payment, so no additional discount subtraction is needed.
                best = max(0.0, exact_value)
        if mem != 2:
            # A trial makes this week's listening resemble that of an active
            # subscriber.  Infer its post-return value from active contacts,
            # then charge the extra trial fee and use the expired control rate.
            akey = (work, g, 2, eng, fat, rb, db, ctx)
            act = _estimate(state, 1, akey)
            dq = act[1] - act[2]
            if dq > 0.025:
                value = (act[0] + 0.38) / dq
            else:
                value = 7.0
            value = max(5.0, min(18.0, value))
            dq0 = max(0.0, act[1] - act[2])
            # Free listening removes the immediate renewal barrier.  Its
            # response is anchored to the recipient's ordinary contacted
            # response, then moves toward active-member behaviour.
            trial_prior = min(act[1], 0.90 * qr + 0.10 * act[1])
            trial_prior = max(trial_prior, q0 + 0.50 * dq0)
            # The active-member response is an upper bound, not a direct
            # trial forecast: expiry and payment friction both matter.
            qt = _online_rate(state, 'T', mem, g, trial_prior, 22.0)
            trial_value = value * max(0.0, qt - q0) - 0.38 - 1.65
            # A conservative uncertainty margin is applied until this market
            # has supplied direct trial observations.
            if not state['online'].get('T'):
                trial_value -= 0.20
            explore_trial = (not state['online'].get('T') and rnd <= 3
                             and ((uid * 37 + rnd * 101) % 1000) < 5
                             and best < 1.50 and trial_value > -2.50)
            if trial_value > best + 0.12 or explore_trial:
                best = max(0.06, trial_value)
                offer = 'T'
                trial = True
                discount = 0
        plan[uid] = (offer if best > 0.04 else 'N', mem, g, best > 0.04, int(discount))
        threshold = 0.04 + (0.10 if fat >= 2 else 0.0)
        if best <= threshold and plan[uid][3]:
            plan[uid] = ('N', mem, g, False, 0)
        if best > threshold:
            # Release copy announces a genuinely new episode; otherwise use
            # continuation copy.  No fictitious release claims are needed.
            message = 'release' if observation.get('updates', [0, 0])[work] else 'continue'
            candidates.append((best, uid, message, trial, int(discount)))
    # Value ordering is not needed for validity but makes any external size
    # truncation favour valuable recipients.  Normal rosters are far below
    # the 256 KiB action limit.
    candidates.sort(key=lambda x: (-x[0], x[1]))
    for value, uid, message, trial, discount in candidates:
        k = (message, trial, discount)
        groups.setdefault(k, []).append(int(uid))
    batches = []
    for (message, trial, discount), ids in groups.items():
        b = {'ids': ids, 'message': message, 'trial': bool(trial),
             'discount_yuan': int(discount)}
        batches.append(b)
    # Retain controls too, enabling next week's return-rate calibration.
    for row in listeners:
        uid = row[0]
        if uid not in plan and row[5] and row[6]:
            plan[uid] = ('N', 0, 0, False, 0)
    state['last_plan'] = plan
    state['previous_round'] = rnd
    return {'batches': batches}
