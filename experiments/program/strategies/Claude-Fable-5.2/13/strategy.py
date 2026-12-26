import math

NAT_ROUTE = ['course', 'project', 'draft']
SOURCE_INDEX = {'campus': 0, 'office': 1, 'creator': 2}
IMPORT_COST = 160
REMINDER_COST = 12
CHANNEL_RATE = 0.96
SERVICE_COST = 900
MAX_OPT_PRICE = 199
DEFAULT_OPTIN = 0.25
BLIND_PRICES = [99, 119, 79, 139, 89, 109, 69, 129, 99, 149, 59, 119]

Q_PRIOR_MEAN = [-1.95, 0.25, 0.10, -1.25, 0.18, 0.05, 0.65, 0.25,
                -0.55, -0.55, -0.55, 0.15, 0.15, 0.15]
Q_PRIOR_VAR = [1.00, 0.49, 0.49, 0.3025, 0.1225, 0.1225, 0.3025, 0.1225,
               0.25, 0.16, 0.16, 0.25, 0.16, 0.16]
H_PRIOR_MEAN = [-2.00, 0.10, 0.10, 0.20, -0.05, 0.0, -0.10, 0.05]
H_PRIOR_VAR = [0.81, 0.25, 0.25, 0.16, 0.09, 0.0625, 0.16, 0.16]

_STATE = None


def _new_state():
    return {
        'opening': {},
        'cohorts': {},
        'q_obs': [],
        'h_obs': [],
        'q_prices': set(),
        'q_done': set(),
        'h_done': set(),
        'rem_done': set(),
        'rem_fracs': [[], [], []],
        'searches': [[0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]],
        'last_round': 0,
        'last_price': 99,
    }


def _reset():
    global _STATE
    _STATE = _new_state()


_reset()


def _idx(name):
    return SOURCE_INDEX.get(name, 0)


def _opt_int(x):
    if x is None:
        return None
    try:
        return int(x)
    except Exception:
        return None


def _arr3(v):
    out = []
    if isinstance(v, (list, tuple)):
        for x in v:
            try:
                out.append(max(0, int(x)))
            except Exception:
                out.append(0)
            if len(out) == 3:
                break
    while len(out) < 3:
        out.append(0)
    return out


def _clamp01(x):
    if x < 0.0:
        return 0.0
    if x > 1.0:
        return 1.0
    return x


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _sigmoid(z):
    if z >= 0.0:
        try:
            return 1.0 / (1.0 + math.exp(-z))
        except OverflowError:
            return 1.0
    try:
        ez = math.exp(z)
        return ez / (1.0 + ez)
    except OverflowError:
        return 0.0


def _dot(x, y):
    s = 0.0
    for a, b in zip(x, y):
        s += a * b
    return s


def _solve_linear(A, b):
    n = len(b)
    M = [list(A[i]) + [b[i]] for i in range(n)]
    for col in range(n):
        piv = col
        best = abs(M[col][col])
        for rr in range(col + 1, n):
            av = abs(M[rr][col])
            if av > best:
                best = av
                piv = rr
        if best < 1e-12:
            raise ValueError('singular')
        if piv != col:
            M[col], M[piv] = M[piv], M[col]
        pv = M[col][col]
        for j in range(col, n + 1):
            M[col][j] /= pv
        for rr in range(n):
            if rr == col:
                continue
            fac = M[rr][col]
            if fac == 0.0:
                continue
            for j in range(col, n + 1):
                M[rr][j] -= fac * M[col][j]
    return [M[i][n] for i in range(n)]


def _fit_logistic(obs, prior_mean, prior_var):
    d = len(prior_mean)
    theta = list(prior_mean)
    max_eff_n = 2500.0
    for _ in range(35):
        grad = [-(theta[j] - prior_mean[j]) / prior_var[j] for j in range(d)]
        H = [[0.0] * d for _ in range(d)]
        for j in range(d):
            H[j][j] = 1.0 / prior_var[j]
        for item in obs:
            x = item[0]
            n = float(item[1])
            y = float(item[2])
            if n <= 0.0:
                continue
            neff = n if n < max_eff_n else max_eff_n
            y_eff = y * neff / n
            z = _dot(x, theta)
            p = _sigmoid(z)
            diff = y_eff - neff * p
            w = neff * p * (1.0 - p)
            for i in range(d):
                xi = x[i]
                if xi == 0.0:
                    continue
                grad[i] += diff * xi
                wxi = w * xi
                for j in range(d):
                    xj = x[j]
                    if xj != 0.0:
                        H[i][j] += wxi * xj
        try:
            delta = _solve_linear(H, grad)
        except ValueError:
            break
        mx = 0.0
        for j in range(d):
            if delta[j] > 2.5:
                delta[j] = 2.5
            elif delta[j] < -2.5:
                delta[j] = -2.5
            theta[j] += delta[j]
            ad = abs(delta[j])
            if ad > mx:
                mx = ad
        if mx < 1e-8:
            break
    return theta

def _trial_flags(day, offer, through):
    active = [0, 0, 0]
    expired = [0, 0, 0]
    thr = _arr3(through)
    for s in range(3):
        th = thr[s]
        if th > 0:
            if day <= th:
                if offer == 'trial':
                    active[s] = 1
            else:
                expired[s] = 1
    return active, expired


def _q_features(src, price, import_frac, reminder_frac, active, expired):
    f = [0.0] * 14
    f[0] = 1.0
    f[1] = 1.0 if src == 1 else 0.0
    f[2] = 1.0 if src == 2 else 0.0
    x = (float(price) - 99.0) / 100.0
    f[3] = x
    f[4] = x if src == 1 else 0.0
    f[5] = x if src == 2 else 0.0
    f[6] = _clamp01(import_frac)
    f[7] = _clamp01(reminder_frac)
    for i in range(3):
        if src == 0 and active[0]:
            f[8] = 1.0
        elif src == 1 and active[1]:
            f[9] = 1.0
        elif src == 2 and active[2]:
            f[10] = 1.0
        if src == 0 and expired[0]:
            f[11] = 1.0
        elif src == 1 and expired[1]:
            f[12] = 1.0
        elif src == 2 and expired[2]:
            f[13] = 1.0
    return f


def _h_features(src, price, import_frac, reminder_frac):
    f = [0.0] * 8
    f[0] = 1.0
    f[1] = 1.0 if src == 1 else 0.0
    f[2] = 1.0 if src == 2 else 0.0
    f[3] = (float(price) - 99.0) / 100.0
    f[4] = _clamp01(import_frac)
    f[5] = _clamp01(reminder_frac)
    f[6] = 1.0 if (price < 99) else 0.0
    f[7] = 1.0 if (price > 99) else 0.0
    return f


def _sanitize_q(t):
    t = list(t)
    t[0] = _clamp(t[0], -6.0, 1.5)
    t[1] = _clamp(t[1], -2.5, 2.5)
    t[2] = _clamp(t[2], -2.5, 2.5)
    for i in (3, 4, 5):
        t[i] = _clamp(t[i], -5.0, -0.08)
    t[6] = _clamp(t[6], -1.0, 2.0)
    t[7] = _clamp(t[7], -1.0, 2.0)
    for i in (8, 9, 10):
        t[i] = _clamp(t[i], -3.5, 1.0)
    for i in (11, 12, 13):
        t[i] = _clamp(t[i], -2.5, 2.0)
    return t


def _sanitize_h(t):
    t = list(t)
    t[0] = _clamp(t[0], -6.0, 1.0)
    t[1] = _clamp(t[1], -2.0, 2.0)
    t[2] = _clamp(t[2], -2.0, 2.0)
    t[3] = _clamp(t[3], -1.5, 3.0)
    t[4] = _clamp(t[4], -2.0, 2.0)
    t[5] = _clamp(t[5], -2.0, 2.0)
    t[6] = _clamp(t[6], -2.0, 2.0)
    t[7] = _clamp(t[7], -2.0, 2.0)
    return t


def _predict_q(theta, src, price, import_frac, reminder_frac, active, expired):
    x = _q_features(src, price, import_frac, reminder_frac, active, expired)
    return _sigmoid(_dot(x, theta))


def _predict_h(theta, src, price, import_frac, reminder_frac):
    x = _h_features(src, price, import_frac, reminder_frac)
    return _sigmoid(_dot(x, theta))


def _expected_reminder_frac():
    vals = []
    for s in range(3):
        use = _STATE['rem_fracs'][s][-10:]
        vals.extend(use)
    if not vals:
        return DEFAULT_OPTIN
    return _clamp01(sum(vals) / float(len(vals)))


def _process_observation(obs):
    r = _opt_int(obs.get('round')) or 1
    offer = obs.get('rival_offer', 'standard')
    through = _arr3(obs.get('rival_through_day', [0, 0, 0]))
    _STATE['opening'][r] = (offer, through)
    receipt = obs.get('receipt') or {}
    if not isinstance(receipt, dict) or not receipt:
        return
    cohorts = receipt.get('cohorts') or []
    if not isinstance(cohorts, list):
        return
    for c in cohorts:
        if not isinstance(c, dict):
            continue
        d = _opt_int(c.get('registered_day'))
        if d is None:
            continue
        src = _idx(c.get('source', ''))
        key = (d, src)
        stored = _STATE['cohorts'].setdefault(key, {})
        for fld in ('registrations', 'route', 'price_yuan', 'imports',
                    'saves', 'reminders', 'reuses', 'subscriptions',
                    'refunds', 'retained', 'payout_fen', 'reminded_reuses'):
            if fld in c:
                stored[fld] = c[fld]
        regs = _opt_int(c.get('registrations'))
        if regs is None:
            regs = _opt_int(stored.get('registrations')) or 0
        if regs <= 0:
            continue
        price = _opt_int(c.get('price_yuan'))
        if price is None:
            price = _opt_int(stored.get('price_yuan')) or 99
        imp = _opt_int(c.get('imports'))
        if imp is None:
            imp = _opt_int(stored.get('imports')) or 0
        rem = _opt_int(c.get('reminders'))
        if rem is None:
            rem = _opt_int(stored.get('reminders'))
        rem_val = rem if rem is not None else 0
        if rem is not None and key not in _STATE['rem_done']:
            _STATE['rem_done'].add(key)
            _STATE['rem_fracs'][src].append(_clamp01(float(rem_val) / float(regs)))
        imp_frac = _clamp01(float(imp) / float(regs))
        rem_frac = _clamp01(float(rem_val) / float(regs))
        subs = _opt_int(c.get('subscriptions'))
        if subs is not None and key not in _STATE['q_done']:
            off_d, thr_d = _STATE['opening'].get(d, ('standard', [0, 0, 0]))
            act, exp = _trial_flags(d, off_d, thr_d)
            x = _q_features(src, price, imp_frac, rem_frac, act, exp)
            _STATE['q_obs'].append((x, float(regs), float(subs)))
            _STATE['q_prices'].add(int(price))
            _STATE['q_done'].add(key)
        ref = _opt_int(c.get('refunds'))
        if ref is not None and subs is not None and subs > 0 and key not in _STATE['h_done']:
            x = _h_features(src, price, imp_frac, rem_frac)
            _STATE['h_obs'].append((x, float(subs), float(ref)))
            _STATE['h_done'].add(key)

def _expected_rem_frac(src):
    vals = _STATE['rem_fracs'][src][-10:]
    if not vals:
        return DEFAULT_OPTIN
    return _clamp01(sum(vals) / float(len(vals)))


def _cohort_value(tq, th, src, price, import_frac, rem_frac, active, expired):
    q = _predict_q(tq, src, price, import_frac, rem_frac, active, expired)
    h = _predict_h(th, src, price, import_frac, rem_frac)
    margin = CHANNEL_RATE * float(price) * 100.0 * (1.0 - h) - SERVICE_COST
    return q * margin - float(import_frac) * IMPORT_COST - float(rem_frac) * REMINDER_COST


def _allocate_imports(tq, th, regs, max_imports, price, active, expired):
    alloc = [0, 0, 0]
    total_regs = regs[0] + regs[1] + regs[2]
    if max_imports <= 0 or total_regs <= 0:
        return alloc
    if max_imports >= total_regs:
        return [int(regs[0]), int(regs[1]), int(regs[2])]
    remf = [_expected_rem_frac(s) for s in range(3)]
    chunk = max(1, max_imports // 60)
    used = 0
    while used < max_imports:
        best_s = -1
        best_gain = 0.0
        best_take = 0
        for s in range(3):
            if alloc[s] >= regs[s]:
                continue
            take = min(chunk, regs[s] - alloc[s], max_imports - used)
            if take <= 0:
                continue
            f1 = float(alloc[s]) / float(regs[s])
            f2 = float(alloc[s] + take) / float(regs[s])
            v1 = _cohort_value(tq, th, s, price, f1, remf[s], active, expired)
            v2 = _cohort_value(tq, th, s, price, f2, remf[s], active, expired)
            gain = (v2 - v1) * float(regs[s]) / float(take)
            if gain > best_gain:
                best_gain = gain
                best_s = s
                best_take = take
        if best_s < 0 or best_gain <= 0.0:
            break
        alloc[best_s] += best_take
        used += best_take
    return alloc


def _evaluate_price(tq, th, regs, max_imports, price, active, expired):
    alloc = _allocate_imports(tq, th, regs, max_imports, price, active, expired)
    total = 0.0
    for s in range(3):
        if regs[s] <= 0:
            continue
        f = float(alloc[s]) / float(regs[s])
        remf = _expected_rem_frac(s)
        v = _cohort_value(tq, th, s, price, f, remf, active, expired)
        total += float(regs[s]) * v
    return total, alloc


def _should_explore(round_no=1):
    if round_no >= 10:
        return False
    if len(_STATE['q_obs']) < 6:
        return True
    if len(_STATE['q_prices']) < 3:
        return True
    return False


def _choose_price_and_imports(round_no, tq, th, regs, max_imports, active, expired):
    if _should_explore(round_no) or (regs[0] + regs[1] + regs[2]) <= 0:
        price = BLIND_PRICES[(round_no - 1) % len(BLIND_PRICES)]
        val, alloc = _evaluate_price(tq, th, regs, max_imports, price, active, expired)
        return int(price), alloc
    best_p = 99
    best_val = -1.0e300
    best_alloc = [0, 0, 0]
    for p in range(1, MAX_OPT_PRICE + 1):
        val, alloc = _evaluate_price(tq, th, regs, max_imports, p, active, expired)
        if val > best_val:
            best_val = val
            best_p = p
            best_alloc = alloc
    return int(best_p), best_alloc


def _fit_models():
    tq = _fit_logistic(_STATE['q_obs'], Q_PRIOR_MEAN, Q_PRIOR_VAR)
    th = _fit_logistic(_STATE['h_obs'], H_PRIOR_MEAN, H_PRIOR_VAR)
    return _sanitize_q(tq), _sanitize_h(th)


def _reminder_requests(opted, cash):
    opted = _arr3(opted)
    rem = [0, 0, 0]
    total = opted[0] + opted[1] + opted[2]
    if total <= 0 or cash < REMINDER_COST:
        return rem
    max_n = int(cash // REMINDER_COST)
    if max_n >= total:
        return [int(opted[0]), int(opted[1]), int(opted[2])]
    for s in range(3):
        if total > 0:
            cnt = (opted[s] * max_n) // total
        else:
            cnt = 0
        if cnt > opted[s]:
            cnt = opted[s]
        rem[s] = int(cnt)
    used = rem[0] + rem[1] + rem[2]
    for s in range(3):
        while used < max_n and rem[s] < opted[s]:
            rem[s] += 1
            used += 1
    return rem

def _cap_nonneg(x, hi=9007199254740991):
    if x is None:
        return 0
    try:
        v = int(x)
    except Exception:
        return 0
    if v < 0:
        return 0
    if v > hi:
        return hi
    return v


def decide(observation):
    global _STATE
    if not isinstance(observation, dict):
        observation = {}
    r = _cap_nonneg(observation.get('round'), 21) or 1
    if r == 1 and _STATE.get('last_round', 0) > 0:
        _reset()
    _process_observation(observation)
    regs = _arr3(observation.get('registrations'))
    opts = _arr3(observation.get('opted_in'))
    slots = _cap_nonneg(observation.get('import_slots'))
    cash = _cap_nonneg(observation.get('cash_fen'))
    offer = observation.get('rival_offer', 'standard')
    through = _arr3(observation.get('rival_through_day', [0, 0, 0]))
    active, expired = _trial_flags(r, offer, through)
    tq, th = _fit_models()
    rem_req = _reminder_requests(opts, cash)
    rem_cost = (rem_req[0] + rem_req[1] + rem_req[2]) * REMINDER_COST
    if rem_cost > cash:
        rem_req = [0, 0, 0]
        rem_cost = 0
    avail = cash - rem_cost
    total_regs = regs[0] + regs[1] + regs[2]
    max_imports = slots
    if total_regs < max_imports:
        max_imports = total_regs
    if avail < IMPORT_COST:
        max_imports = 0
    else:
        by_cash = avail // IMPORT_COST
        if by_cash < max_imports:
            max_imports = by_cash
    price, imports = _choose_price_and_imports(r, tq, th, regs, max_imports, active, expired)
    if price < 1:
        price = 1
    if price > MAX_OPT_PRICE:
        price = MAX_OPT_PRICE
    for i in range(3):
        if imports[i] < 0:
            imports[i] = 0
        if imports[i] > regs[i]:
            imports[i] = regs[i]
    # Final budget guard for the exact submitted vector.
    while sum(imports) * IMPORT_COST + rem_cost > cash:
        j = -1
        for i in range(3):
            if imports[i] > 0:
                j = i
                break
        if j < 0:
            break
        imports[j] -= 1
    action = {
        'routes': list(NAT_ROUTE),
        'imports': [int(imports[0]), int(imports[1]), int(imports[2])],
        'reminders': [int(rem_req[0]), int(rem_req[1]), int(rem_req[2])],
        'price_yuan': int(price),
    }
    _STATE['last_round'] = r
    return action
