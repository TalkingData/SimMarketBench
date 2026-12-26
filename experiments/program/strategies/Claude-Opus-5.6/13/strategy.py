import math

SOURCES = ('campus', 'office', 'creator')
ROUTES = ('blank', 'course', 'project', 'library', 'draft')
SRC_IDX = {s: i for i, s in enumerate(SOURCES)}

# Natural first-value workspace shares, summed to 1 per source.
ROUTE_PRIOR = {
    'campus':  {'blank': 0.02, 'course': 0.64, 'project': 0.12, 'library': 0.12, 'draft': 0.10},
    'office':  {'blank': 0.02, 'course': 0.06, 'project': 0.64, 'library': 0.20, 'draft': 0.08},
    'creator': {'blank': 0.02, 'course': 0.06, 'project': 0.08, 'library': 0.22, 'draft': 0.62},
}
SEARCH_ROUTES = ('course', 'project', 'library', 'draft')


def _i(x, default=0):
    try:
        if isinstance(x, bool):
            return int(x)
        return int(x)
    except Exception:
        try:
            return int(float(x))
        except Exception:
            return default


def _arr(x, n=3, default=0):
    if not isinstance(x, (list, tuple)):
        return [default] * n
    out = []
    for k in range(n):
        try:
            v = int(x[k])
        except Exception:
            v = default
        out.append(max(v, 0))
    return out


def _clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def _solve(A, b):
    n = len(b)
    M = [list(A[i]) + [b[i]] for i in range(n)]
    for i in range(n):
        piv = i
        best = abs(M[i][i])
        for r in range(i + 1, n):
            v = abs(M[r][i])
            if v > best:
                best = v
                piv = r
        if best < 1e-12:
            continue
        if piv != i:
            M[i], M[piv] = M[piv], M[i]
        d = M[i][i]
        for j in range(i, n + 1):
            M[i][j] /= d
        for r in range(n):
            if r == i:
                continue
            f = M[r][i]
            if abs(f) < 1e-15:
                continue
            for j in range(i, n + 1):
                M[r][j] -= f * M[i][j]
    return [M[i][n] for i in range(n)]


class Strategy:
    def __init__(self):
        self.day = 0
        self.searches_cum = {s: [0.0, 0.0, 0.0, 0.0] for s in SOURCES}
        self.searches_recent = {s: [0.0, 0.0, 0.0, 0.0] for s in SOURCES}
        # One observation is added per cohort per stage only.
        self.route_obs = {
            s: {r: {'regs_sub': 0, 'subs': 0, 'regs_ret': 0, 'retained': 0, 'subs_ret': 0}
                for r in ROUTES} for s in SOURCES
        }
        self.seen = {}          # (day, source) -> stage flags
        self.cohorts = {}       # (day, source) -> latest snapshot
        self.meta = {}          # (day, source) -> registration-time metadata
        self.price_rows = []    # one row per cohort when subscriptions first seen
        self.keep_sum = 0.0
        self.keep_subs = 0
        self.last_price = 99
        self.price_candidates = list(range(49, 200))

    # ------------------------------------------------------------------
    def _rival_active(self, obs, si):
        try:
            if obs.get('rival_offer') != 'trial':
                return 0
            dl = _arr(obs.get('rival_through_day', []))
            rnd = _i(obs.get('round'), 0)
            return 1 if 0 < dl[si] and dl[si] >= rnd else 0
        except Exception:
            return 0

    def _learn_searches(self, obs):
        rec = obs.get('receipt') or {}
        if not isinstance(rec, dict):
            return
        searches = rec.get('searches') or []
        for si, s in enumerate(SOURCES):
            try:
                row = searches[si]
            except Exception:
                continue
            vals = []
            for j in range(4):
                try:
                    vals.append(max(_i(row[j], 0), 0))
                except Exception:
                    vals.append(0)
            for j in range(4):
                self.searches_cum[s][j] += vals[j]
                self.searches_recent[s][j] = 0.55 * self.searches_recent[s][j] + 0.45 * vals[j]

    def _prior_sub_rate(self, s, r):
        mx = max(ROUTE_PRIOR[s].values())
        return 0.03 + 0.10 * (ROUTE_PRIOR[s][r] / max(mx, 1e-9))

    def _keep_est(self):
        # Prior 75% retained; gradually learned from maturation.
        return (self.keep_sum + 30.0 * 0.75) / (self.keep_subs + 30.0)

    def _route_sub_rate(self, s, r):
        o = self.route_obs[s][r]
        prior = self._prior_sub_rate(s, r)
        K = 25.0
        return (o['subs'] + K * prior) / (o['regs_sub'] + K)

    def _route_keep(self, s, r):
        o = self.route_obs[s][r]
        K = 25.0
        return (o['retained'] + K * self._keep_est()) / (o['subs_ret'] + K)

    def _route_profit(self, s, r, price):
        q = _clamp(self._route_sub_rate(s, r), 0.0, 1.0)
        keep = _clamp(self._route_keep(s, r), 0.0, 1.0)
        return q * (0.96 * price * keep - 9.0)

    def _route_quality(self, s, r, price):
        prior_ratio = ROUTE_PRIOR[s][r] / max(max(ROUTE_PRIOR[s].values()), 1e-9)
        o = self.route_obs[s][r]
        if o['regs_sub'] <= 0:
            return _clamp(prior_ratio, 0.0, 1.0)
        keep = self._keep_est()
        ref = max(0.12 * (0.96 * price * keep - 9.0), 1.0)
        pft = self._route_profit(s, r, price)
        q = 0.55 * prior_ratio + 0.45 * _clamp(pft / (1.25 * ref), 0.0, 1.25)
        return _clamp(q, 0.0, 1.25)

    def _learn_receipt(self, obs):
        rec = obs.get('receipt') or {}
        if not isinstance(rec, dict):
            return
        cohorts = rec.get('cohorts') or []
        if not isinstance(cohorts, list):
            return
        for c in cohorts:
            if not isinstance(c, dict):
                continue
            d = _i(c.get('registered_day'), 0)
            s = c.get('source')
            if s not in SOURCES or d <= 0:
                continue
            key = (d, s)
            self.cohorts[key] = c
            flags = self.seen.setdefault(key, {})
            regs = max(_i(c.get('registrations'), 0), 0)
            route = c.get('route')
            if route in ROUTES:
                o = self.route_obs[s][route]
                if not flags.get('save'):
                    flags['save'] = True
                if c.get('reuses') is not None and not flags.get('reuse'):
                    flags['reuse'] = True
                if c.get('subscriptions') is not None and not flags.get('sub'):
                    flags['sub'] = True
                    subs = max(_i(c.get('subscriptions'), 0), 0)
                    o['regs_sub'] += regs
                    o['subs'] += subs
                    price = max(_i(c.get('price_yuan'), 99), 1)
                    m = self.meta.get(key, {})
                    act = _i(m.get('rival_active'), 0)
                    self.price_rows.append({
                        's': SRC_IDX[s], 'p': price, 'rival': act,
                        'regs': regs, 'subs': subs, 'day': d,
                    })
                if c.get('retained') is not None and not flags.get('ret'):
                    flags['ret'] = True
                    ret = max(_i(c.get('retained'), 0), 0)
                    subs = max(_i(c.get('subscriptions'), 0), 0)
                    o['regs_ret'] += regs
                    o['retained'] += ret
                    o['subs_ret'] += subs
                    self.keep_sum += ret
                    self.keep_subs += subs

    # ------------------------------------------------------------------
    def _search_share(self, s):
        prior = ROUTE_PRIOR[s]
        denom = max(1.0 - prior['blank'], 1e-9)
        ps = [prior[r] / denom for r in SEARCH_ROUTES]
        K = 28.0
        cum = self.searches_cum[s]
        rec = self.searches_recent[s]
        sc = sum(cum) + K
        sr = sum(rec) + K
        cum_share = [(cum[j] + K * ps[j]) / sc for j in range(4)]
        rec_share = [(rec[j] + K * ps[j]) / sr for j in range(4)]
        mix = [0.72 * cum_share[j] + 0.28 * rec_share[j] for j in range(4)]
        out = {'blank': 0.0}
        for j, r in enumerate(SEARCH_ROUTES):
            out[r] = mix[j]
        return out

    def _choose_routes(self, obs, price):
        out = []
        for s in SOURCES:
            search = self._search_share(s)
            prior = ROUTE_PRIOR[s]
            best_r = ROUTES[0]
            best_score = -1e9
            for r in ROUTES:
                q = self._route_quality(s, r, price)
                score = 0.48 * search.get(r, 0.0) + 0.32 * prior[r] + 0.20 * q
                if score > best_score:
                    best_score = score
                    best_r = r
            out.append(best_r)
        return out

    # ------------------------------------------------------------------
    def _fit_price_model(self):
        # Features: 3 source intercepts, one shared price slope per 10 yuan,
        # 3 source-specific rival-trial effects.  Ridge toward conservative priors.
        A = [[0.0] * 7 for _ in range(7)]
        b = [0.0] * 7
        for row in self.price_rows:
            regs = row['regs']
            if regs <= 0:
                continue
            x = (row['p'] - 99.0) / 10.0
            feat = [0.0] * 7
            feat[row['s']] = 1.0
            feat[3] = x
            if row['rival']:
                feat[4 + row['s']] = 1.0
            y = row['subs'] / float(regs)
            w = float(max(regs, 1))
            for i in range(7):
                fi = feat[i]
                if fi == 0.0:
                    continue
                for j in range(7):
                    fj = feat[j]
                    if fj != 0.0:
                        A[i][j] += w * fi * fj
                b[i] += w * fi * y
        priors = [0.12, 0.12, 0.12, -0.02, -0.04, -0.04, -0.04]
        lams = [35.0, 35.0, 35.0, 800.0, 60.0, 60.0, 60.0]
        for i in range(7):
            A[i][i] += lams[i]
            b[i] += lams[i] * priors[i]
        return _solve(A, b)

    def _pred_sub(self, params, si, price, active):
        x = (price - 99.0) / 10.0
        val = params[si] + params[3] * x + (params[4 + si] if active else 0.0)
        return _clamp(val, 0.0, 0.95)

    def _price_objective(self, params, price, regs, active):
        keep = self._keep_est()
        total = 0.0
        for si in range(3):
            if regs[si] <= 0:
                continue
            q = self._pred_sub(params, si, price, active[si])
            total += regs[si] * q * (0.96 * price * keep - 9.0)
        return total

    def _choose_price(self, obs, regs, active, params):
        rnd = _i(obs.get('round'), 0)
        # Controlled early experiment: 99 baseline, +10, -10, then baseline.
        if 1 <= rnd <= 8:
            sched = {1: 99, 2: 99, 3: 105, 4: 105, 5: 95, 6: 95, 7: 99, 8: 99}
            return sched[rnd]
        nrows = len(self.price_rows)
        if nrows < 6:
            lo, hi = 95, 109
        elif nrows < 15:
            lo, hi = 85, 119
        else:
            lo, hi = 69, 129
        prev = _clamp(int(self.last_price), lo, hi)
        best_p = prev
        best_obj = self._price_objective(params, prev, regs, active)
        for p in range(lo, hi + 1):
            if p == prev:
                continue
            v = self._price_objective(params, p, regs, active)
            if v > best_obj + 1e-12:
                best_obj = v
                best_p = p
        # Hysteresis: avoid small daily price jitter.
        if best_p != prev:
            base = self._price_objective(params, prev, regs, active)
            if best_obj <= base * 1.005 + 0.02:
                best_p = prev
        return int(_clamp(best_p, lo, hi))

    # ------------------------------------------------------------------
    def _allocate_imports(self, obs, routes, price, active, params):
        regs = _arr(obs.get('registrations', []))
        total_regs = sum(regs)
        slots = max(_i(obs.get('import_slots'), 0), 0)
        cash = max(_i(obs.get('cash_fen'), 0), 0)
        slots = min(slots, total_regs, cash // 160)
        if slots <= 0:
            return [0, 0, 0]
        # Default: contract order campus -> office -> creator.
        default = [0, 0, 0]
        rem = slots
        for i in range(3):
            take = min(regs[i], rem)
            default[i] = take
            rem -= take
        # Once we have subscription evidence, tilt toward higher-value sources.
        if len(self.price_rows) < 6:
            return default
        keep = self._keep_est()
        vals = []
        for i in range(3):
            q = self._pred_sub(params, i, price, active[i])
            vals.append(max(q * (0.96 * price * keep - 9.0), 0.01))
        order = sorted(range(3), key=lambda i: (-vals[i], i))
        # Do not deviate for tiny/noisy differences.
        if max(vals) / max(min(vals), 1e-9) < 1.12:
            return default
        out = [0, 0, 0]
        rem = slots
        for i in order:
            take = min(regs[i], rem)
            out[i] = take
            rem -= take
            if rem <= 0:
                break
        return out

    def _reminders(self, obs, imports):
        rnd = _i(obs.get('round'), 0)
        cash = max(_i(obs.get('cash_fen'), 0), 0)
        spent = 160 * sum(imports)
        opted = _arr(obs.get('opted_in', []))
        out = [0, 0, 0]
        for i, s in enumerate(SOURCES):
            want = opted[i]
            # Cap by the known size of the cohort registered exactly 3 days ago.
            meta = self.meta.get((rnd - 3, s), {})
            if meta:
                want = min(want, _i(meta.get('regs'), want))
            aff = max((cash - spent) // 12, 0)
            want = min(want, aff)
            out[i] = max(int(want), 0)
            spent += 12 * out[i]
        return out

    # ------------------------------------------------------------------
    def decide(self, observation):
        obs = observation if isinstance(observation, dict) else {}
        rnd = _i(obs.get('round'), 1)
        self.day = rnd
        self._learn_searches(obs)
        self._learn_receipt(obs)

        regs = _arr(obs.get('registrations', []))
        active = [self._rival_active(obs, i) for i in range(3)]
        params = self._fit_price_model()

        # First choose a provisional price for route evaluation.
        price = self._choose_price(obs, regs, active, params)
        routes = self._choose_routes(obs, price)
        price = self._choose_price(obs, regs, active, params)
        imports = self._allocate_imports(obs, routes, price, active, params)
        reminders = self._reminders(obs, imports)

        # Defensive cash and cap guard (server also enforces these).
        cash = max(_i(obs.get('cash_fen'), 0), 0)
        regs2 = _arr(obs.get('registrations', []))
        slots = max(_i(obs.get('import_slots'), 0), 0)
        eff = [0, 0, 0]
        rem = min(slots, cash // 160)
        for i in range(3):
            eff[i] = min(max(int(imports[i]), 0), regs2[i], rem)
            rem -= eff[i]
        opted = _arr(obs.get('opted_in', []))
        rems = [0, 0, 0]
        spent = 160 * sum(eff)
        for i in range(3):
            aff = max((cash - spent) // 12, 0)
            rems[i] = min(max(int(reminders[i]), 0), opted[i], aff)
            spent += 12 * rems[i]

        self.last_price = int(max(1, price))
        # Record what each cohort received at registration; needed for demand model.
        for i, s in enumerate(SOURCES):
            self.meta[(rnd, s)] = {
                'regs': regs2[i],
                'route': routes[i],
                'price': self.last_price,
                'imports': eff[i],
                'reminders': rems[i],
                'rival_active': active[i],
            }
        return {
            'routes': [routes[0], routes[1], routes[2]],
            'imports': [int(x) for x in eff],
            'reminders': [int(x) for x in rems],
            'price_yuan': int(self.last_price),
        }


_STRATEGY = Strategy()


def decide(observation):
    return _STRATEGY.decide(observation)
