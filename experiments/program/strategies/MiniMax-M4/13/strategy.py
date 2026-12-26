# -*- coding: utf-8 -*-
"""Online policy for the note-tool new-user campaign.

Only the Python standard library is used.  The policy is a small Bayesian
logistic-regression ensemble over the observable funnel.  Priors encode the
obvious source/template semantics, while delayed receipts update route,
import, reminder, price and rival-offer effects.  Every action is clipped to
the exact capacity and cash constraints before it is returned.
"""
import math

SOURCES = ("campus", "office", "creator")
ROUTES = ("blank", "course", "project", "library", "draft")
SRC_INDEX = {v: i for i, v in enumerate(SOURCES)}
ROUTE_INDEX = {v: i for i, v in enumerate(ROUTES)}
SEMANTIC_ROUTE = (1, 2, 4)
SEARCH_PRIOR = (
    (0.55, 0.10, 0.15, 0.20),
    (0.10, 0.55, 0.20, 0.15),
    (0.10, 0.15, 0.20, 0.55),
)
PRICE_GRID = (29, 39, 49, 59, 69, 79, 89, 99, 109, 119, 129,
              139, 149, 169, 199)
PRICE_SCHEDULE = (99, 79, 89, 69, 109, 59)
ECON_UCB = 0.18
ROUTE_UCB = 18.0
PRICE_UCB = 12.0
PROXY_FLOOR = 0.45
IMPORT_PROP_SHARE = 0.0


def _sigmoid(z):
    if z >= 0.0:
        if z > 35.0:
            return 1.0
        e = math.exp(-z)
        return 1.0 / (1.0 + e)
    if z < -35.0:
        return 0.0
    e = math.exp(z)
    return e / (1.0 + e)


def _logit(p):
    p = max(1e-9, min(1.0 - 1e-9, float(p)))
    return math.log(p / (1.0 - p))


def _solve(a, b):
    """Solve a dense positive-definite system with partial pivoting."""
    n = len(b)
    m = [row[:] + [float(b[i])] for i, row in enumerate(a)]
    for col in range(n):
        piv = col
        best = abs(m[col][col])
        for r in range(col + 1, n):
            v = abs(m[r][col])
            if v > best:
                best = v
                piv = r
        if best < 1e-12:
            m[col][col] += 1e-9
            piv = col
        if piv != col:
            m[col], m[piv] = m[piv], m[col]
        div = m[col][col]
        if abs(div) < 1e-12:
            div = 1e-12
        for c in range(col, n + 1):
            m[col][c] /= div
        for r in range(n):
            if r == col:
                continue
            f = m[r][col]
            if f == 0.0:
                continue
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    return [m[i][n] for i in range(n)]


def _inverse(a):
    n = len(a)
    m = [row[:] + [1.0 if i == j else 0.0 for j in range(n)]
         for i, row in enumerate(a)]
    for col in range(n):
        piv = col
        best = abs(m[col][col])
        for r in range(col + 1, n):
            v = abs(m[r][col])
            if v > best:
                best = v
                piv = r
        if best < 1e-12:
            m[col][col] += 1e-9
            piv = col
        if piv != col:
            m[col], m[piv] = m[piv], m[col]
        div = m[col][col]
        if abs(div) < 1e-12:
            div = 1e-12
        for c in range(col, 2 * n):
            m[col][c] /= div
        for r in range(n):
            if r == col:
                continue
            f = m[r][col]
            if f == 0.0:
                continue
            for c in range(col, 2 * n):
                m[r][c] -= f * m[col][c]
    return [row[n:] for row in m]


class LogisticModel:
    """MAP binomial logistic regression with a Laplace posterior."""

    def __init__(self, prior, precision):
        self.prior = [float(v) for v in prior]
        self.precision = [float(v) for v in precision]
        self.beta = self.prior[:]
        d = len(prior)
        self.cov = [[1.0 / self.precision[i] if i == j else 0.0
                     for j in range(d)] for i in range(d)]

    def _objective(self, beta, packed):
        value = 0.0
        for i, p in enumerate(self.precision):
            d = beta[i] - self.prior[i]
            value += 0.5 * p * d * d
        for nz, y, n in packed:
            eta = 0.0
            for i, v in nz:
                eta += beta[i] * v
            eta = max(-35.0, min(35.0, eta))
            # Stable negative binomial log likelihood.
            if eta >= 0.0:
                softplus = eta + math.log1p(math.exp(-eta))
            else:
                softplus = math.log1p(math.exp(eta))
            value += n * softplus - y * eta
        return value

    def fit(self, rows):
        packed = []
        for x, y, n in rows:
            if n <= 0:
                continue
            nz = [(i, v) for i, v in enumerate(x) if v != 0.0]
            packed.append((nz, float(y), float(n)))
        d = len(self.prior)
        beta = self.prior[:]
        if packed:
            for _ in range(14):
                h = [[0.0] * d for _ in range(d)]
                g = [0.0] * d
                for i in range(d):
                    h[i][i] = self.precision[i]
                    g[i] = self.precision[i] * (self.prior[i] - beta[i])
                for nz, y, n in packed:
                    eta = 0.0
                    for i, v in nz:
                        eta += beta[i] * v
                    eta = max(-35.0, min(35.0, eta))
                    p = _sigmoid(eta)
                    diff = y - n * p
                    w = n * p * (1.0 - p)
                    for i, vi in nz:
                        g[i] += diff * vi
                        hi = h[i]
                        for j, vj in nz:
                            hi[j] += w * vi * vj
                delta = _solve(h, g)
                old = self._objective(beta, packed)
                step = 1.0
                accepted = beta
                while step >= 1.0 / 1024.0:
                    cand = [beta[i] + step * delta[i] for i in range(d)]
                    if self._objective(cand, packed) <= old + 1e-7:
                        accepted = cand
                        break
                    step *= 0.5
                change = max(abs(accepted[i] - beta[i]) for i in range(d))
                beta = accepted
                if change < 1e-6:
                    break
        # Final Hessian at the MAP estimate.
        h = [[0.0] * d for _ in range(d)]
        for i in range(d):
            h[i][i] = self.precision[i]
        for nz, y, n in packed:
            eta = 0.0
            for i, v in nz:
                eta += beta[i] * v
            eta = max(-35.0, min(35.0, eta))
            p = _sigmoid(eta)
            w = n * p * (1.0 - p)
            for i, vi in nz:
                hi = h[i]
                for j, vj in nz:
                    hi[j] += w * vi * vj
        self.beta = beta
        self.cov = _inverse(h)

    def predict(self, x):
        eta = 0.0
        nz = []
        for i, v in enumerate(x):
            if v != 0.0:
                eta += self.beta[i] * v
                nz.append((i, v))
        var = 0.0
        for i, vi in nz:
            row = self.cov[i]
            for j, vj in nz:
                var += vi * row[j] * vj
        if var < 0.0:
            var = 0.0
        eta = max(-35.0, min(35.0, eta))
        p = _sigmoid(eta)
        return p, p * (1.0 - p) * math.sqrt(var), math.sqrt(var)


class Strategy:
    def __init__(self):
        self.cohorts = {}
        self.day_info = {}
        self.actions = {}
        self.route_counts = [[0, 0, 0, 0, 0] for _ in range(3)]
        self.price_counts = {}
        self.search_ema = [list(SEARCH_PRIOR[s]) for s in range(3)]
        self.rem_frac_ema = [0.80, 0.80, 0.80]
        self._layout()
        self.models = {}
        self.nrows = {}
        self._models()

    def _layout(self):
        names = ["src%d" % s for s in range(3)]
        for s in range(3):
            for r in range(1, 5):
                names.append("route_%d_%d" % (s, r))
        self.global_names = ("lp", "lp2", "active", "active_lp",
                             "active_lp2", "imp", "sqrt_imp", "rem",
                             "affinity", "day", "save_rate", "reuse_rate")
        names.extend("g_" + v for v in self.global_names)
        self.source_names = ("lp", "active", "imp", "rem")
        for s in range(3):
            names.extend("s%d_%s" % (s, v) for v in self.source_names)
        self.names = names
        self.index = {v: i for i, v in enumerate(names)}
        self.dim = len(names)
        self.gidx = [self.index["g_" + v] for v in self.global_names]
        self.sidx = [[self.index["s%d_%s" % (s, v)]
                     for v in self.source_names] for s in range(3)]

    def _models(self):
        d = self.dim
        specs = {
            "save": ([0.40, 0.38, 0.36], 0.45, 0.0, 0.0, 0.0,
                     0.8, 0.2, 0.0, 1.0),
            "reuse": ([0.22, 0.20, 0.21], 0.35, 0.0, 0.0, 0.0,
                      0.5, 0.2, 0.7, 0.5),
            "sub": ([0.065, 0.075, 0.060], 0.40, -1.2, -0.2, -0.45,
                    0.4, 0.2, 0.25, 0.3),
            "retained": ([0.055, 0.065, 0.050], 0.40, -1.2, -0.2,
                         -0.45, 0.4, 0.2, 0.25, 0.3),
            "refund": ([0.08, 0.07, 0.09], 0.0, 0.15, 0.05, 0.10,
                       -0.1, 0.0, -0.05, 0.0),
        }
        for kind, sp in specs.items():
            prior = [0.0] * d
            for s in range(3):
                prior[self.index["src%d" % s]] = _logit(sp[0][s])
                for r in range(1, 5):
                    i = self.index["route_%d_%d" % (s, r)]
                    prior[i] = sp[1] if r == SEMANTIC_ROUTE[s] else 0.0
            vals = {
                "g_lp": sp[2], "g_lp2": sp[3], "g_active": sp[4],
                "g_active_lp": -0.3 if kind in ("sub", "retained") else 0.0,
                "g_active_lp2": 0.0, "g_imp": sp[5],
                "g_sqrt_imp": sp[6], "g_rem": sp[7],
                "g_affinity": sp[8], "g_day": 0.0,
            }
            for n, v in vals.items():
                prior[self.index[n]] = v
            precision = [5.0] * d
            for s in range(3):
                precision[self.index["src%d" % s]] = 1.0
            for s in range(3):
                for r in range(1, 5):
                    precision[self.index["route_%d_%d" % (s, r)]] = 2.5
            pvals = {"g_lp": 2.0, "g_lp2": 4.0, "g_active": 2.0,
                     "g_active_lp": 4.0, "g_active_lp2": 6.0,
                     "g_imp": 1.5, "g_sqrt_imp": 3.0, "g_rem": 2.0,
                     "g_affinity": 2.0, "g_day": 8.0}
            for n, v in pvals.items():
                precision[self.index[n]] = v
            self.models[kind] = LogisticModel(prior, precision)
        self.nrows = {k: 0 for k in self.models}

    @staticmethod
    def _shares(counts, prior, strength=2.0):
        vals = [max(0.0, float(v)) for v in counts]
        total = sum(vals)
        return [(vals[i] + strength * prior[i]) / (total + strength)
                for i in range(4)]

    @staticmethod
    def _active(obs):
        offer = obs.get("rival_offer", "standard")
        through = obs.get("rival_through_day", [0, 0, 0])
        day = int(obs.get("round", 1))
        out = []
        for s in range(3):
            try:
                t = int(through[s])
            except Exception:
                t = 0
            out.append(bool(offer == "trial" and t >= day and t > 0))
        return out

    def _affinity(self, shares, route):
        if route == 0:
            return 0.20
        return max(0.0, min(1.0, shares[route - 1]))

    def _features(self, s, route, price, imports, n, reminders,
                  affinity, active, day, save_rate=None, reuse_rate=None):
        x = [0.0] * self.dim
        x[self.index["src%d" % s]] = 1.0
        if route > 0:
            x[self.index["route_%d_%d" % (s, route)]] = 1.0
        lp = math.log(max(1.0, float(price)) / 99.0)
        lp = max(-1.4, min(1.4, lp))
        lp2 = lp * lp
        imp = 0.0 if n <= 0 else max(0.0, min(1.0, float(imports) / n))
        rem = 0.0 if n <= 0 else max(0.0, min(1.0, float(reminders) / n))
        a = 1.0 if active else 0.0
        dayv = max(-1.2, min(1.2, (float(day) - 11.0) / 10.0))
        vals = (lp, lp2, a, a * lp, a * lp2, imp, math.sqrt(imp),
                rem, affinity, dayv, 0.0, 0.0)
        if save_rate is not None:
            vals = vals[:10] + (max(0.0, min(1.0, save_rate)),
                                max(0.0, min(1.0, reuse_rate or 0.0)))
        for i, v in zip(self.gidx, vals):
            x[i] = v
        svals = (lp, a, imp, rem)
        for i, v in zip(self.sidx[s], svals):
            x[i] = v
        return x

    def _process_receipt(self, obs):
        day = int(obs.get("round", 1))
        receipt = obs.get("receipt") or {}
        if not isinstance(receipt, dict) or not receipt:
            return
        searches = receipt.get("searches")
        if isinstance(searches, list) and len(searches) == 3:
            info = self.day_info.setdefault(day - 1, {})
            raw = []
            for s in range(3):
                row = searches[s] if isinstance(searches[s], list) else []
                row = (list(row) + [0, 0, 0, 0])[:4]
                shares = self._shares(row, SEARCH_PRIOR[s])
                raw.append(shares)
                old = self.search_ema[s]
                self.search_ema[s] = [0.55 * shares[i] + 0.45 * old[i]
                                      for i in range(4)]
            info["search"] = raw
        cohorts = receipt.get("cohorts")
        if not isinstance(cohorts, list):
            return
        for row in cohorts:
            if not isinstance(row, dict):
                continue
            try:
                d = int(row.get("registered_day"))
                s = SRC_INDEX[row.get("source")]
            except Exception:
                continue
            key = (d, s)
            old = self.cohorts.get(key)
            if (old is None or old.get("reminders") is None) and \
                    row.get("reminders") is not None:
                n = int(row.get("registrations", 0) or 0)
                if n > 0:
                    frac = max(0.0, min(1.0, float(row["reminders"]) / n))
                    self.rem_frac_ema[s] = (0.5 * self.rem_frac_ema[s]
                                           + 0.5 * frac)
            self.cohorts[key] = dict(row)

    def _context(self, d, s, row):
        info = self.day_info.get(d, {})
        action = self.actions.get(d, {})
        search = info.get("search")
        if isinstance(search, list) and len(search) == 3:
            shares = search[s]
        else:
            shares = self.search_ema[s]
        route = row.get("route")
        if route not in ROUTE_INDEX:
            routes = action.get("routes", ["blank"] * 3)
            route = routes[s] if s < len(routes) else "blank"
        r = ROUTE_INDEX.get(route, 0)
        price = row.get("price_yuan")
        if price is None:
            price = action.get("price_yuan", 99)
        try:
            price = int(price)
        except Exception:
            price = 99
        n = int(row.get("registrations", 0) or 0)
        imports = row.get("imports")
        if imports is None:
            imports = action.get("imports", [0, 0, 0])[s]
        active = info.get("active", [False, False, False])[s]
        affinity = self._affinity(shares, r)
        return r, price, n, int(imports or 0), bool(active), affinity

    def _fit(self):
        rows = {k: [] for k in self.models}
        for (d, s), row in self.cohorts.items():
            try:
                r, price, n, imports, active, affinity = self._context(d, s, row)
            except Exception:
                continue
            if n <= 0:
                continue
            rem = int(row.get("reminders") or 0)
            x_save = self._features(s, r, price, imports, n, 0,
                                    affinity, active, d)
            sv = row.get("saves")
            ru = row.get("reuses")
            save_rate = None if sv is None else float(sv) / n
            reuse_rate = None if ru is None else float(ru) / n
            # Reuse may depend on saving, but never on its own outcome.
            x_reuse = self._features(s, r, price, imports, n, rem,
                                     affinity, active, d, save_rate, 0.0)
            x_late = self._features(s, r, price, imports, n, rem,
                                    affinity, active, d, save_rate, reuse_rate)
            for kind, field, x, trials in (
                    ("save", "saves", x_save, n),
                    ("reuse", "reuses", x_reuse, n),
                    ("sub", "subscriptions", x_late, n),
                    ("retained", "retained", x_late, n),
                    ("refund", "refunds", x_late, None)):
                value = row.get(field)
                if value is None:
                    continue
                try:
                    value = float(value)
                except Exception:
                    continue
                if kind == "refund":
                    trials = row.get("subscriptions")
                    if trials is None:
                        continue
                    trials = int(trials or 0)
                if trials is None or trials <= 0:
                    continue
                value = max(0.0, min(float(trials), value))
                rows[kind].append((x, value, float(trials)))
        for kind, model in self.models.items():
            model.fit(rows[kind])
            self.nrows[kind] = len(rows[kind])

    def _econ(self, s, route, price, imports, n, rem_fraction, affinity,
              active, day, proxy=True):
        rem = int(round(max(0.0, min(1.0, rem_fraction)) * n))
        xs = self._features(s, route, price, imports, n, 0,
                            affinity, active, day)
        psave, sd_save0, _ = self.models["save"].predict(xs)
        xr = self._features(s, route, price, imports, n, rem,
                            affinity, active, day, psave, 0.0)
        preuse, sd_reuse0, _ = self.models["reuse"].predict(xr)
        x = self._features(s, route, price, imports, n, rem,
                           affinity, active, day, psave, preuse)
        psub, sd_sub, _ = self.models["sub"].predict(x)
        pret, sd_ret, _ = self.models["retained"].predict(x)
        pref, sd_ref, _ = self.models["refund"].predict(x)
        alt = psub * (1.0 - pref)
        alt_sd = math.sqrt(((1.0 - pref) * sd_sub) ** 2
                           + (psub * sd_ref) ** 2)
        nr = self.nrows.get("retained", 0)
        if nr <= 0:
            pkeep, sd_keep = alt, alt_sd
        else:
            w = min(0.8, nr / 12.0)
            pkeep = w * pret + (1.0 - w) * alt
            sd_keep = w * sd_ret + (1.0 - w) * alt_sd
        value = 96.0 * price * pkeep - 900.0 * psub
        sd = math.sqrt((96.0 * price * sd_keep) ** 2
                       + (900.0 * sd_sub) ** 2)
        if not proxy:
            return value, sd, 0.0
        psave, sd_save = psave, sd_save0
        preuse, sd_reuse = preuse, sd_reuse0
        proxy_value = (500.0 * psave + 300.0 * preuse
                       + 120.0 * sd_save + 80.0 * sd_reuse)
        return value, sd, proxy_value

    def _expected_rem(self, s, n):
        return int(round(self.rem_frac_ema[s] * n))

    def _choose(self, obs, imports):
        day = int(obs.get("round", 1))
        regs = [int(v) for v in obs.get("registrations", [0, 0, 0])]
        active = self._active(obs)
        prices = list(PRICE_GRID)
        if day <= len(PRICE_SCHEDULE):
            total = max(1, sum(regs))
            active_weight = sum(regs[i] for i in range(3) if active[i])
            shift = -10 if active_weight * 2 >= total else 0
            prices = [max(49, PRICE_SCHEDULE[day - 1] + shift)]
        proxy_weight = max(PROXY_FLOOR, 1.0 - self.nrows.get("sub", 0) / 40.0)
        best = None
        for price in prices:
            total_score = 0.0
            routes = [0, 0, 0]
            for s in range(3):
                n = regs[s]
                if n <= 0:
                    routes[s] = SEMANTIC_ROUTE[s]
                    continue
                rem_frac = self.rem_frac_ema[s]
                choice = None
                for r in range(5):
                    aff = self._affinity(self.search_ema[s], r)
                    val, sd, proxy = self._econ(
                        s, r, price, imports[s], n, rem_frac, aff,
                        active[s], day, True)
                    route_bonus = ROUTE_UCB / (1.0 + self.route_counts[s][r])
                    score = (val + ECON_UCB * sd + proxy_weight * proxy
                             + route_bonus)
                    if choice is None or score > choice[0]:
                        choice = (score, r, val, sd)
                routes[s] = choice[1]
                total_score += n * (choice[2] + 0.25 * choice[3])
            total_score += sum(regs) * PRICE_UCB / (1.0 + self.price_counts.get(price, 0))
            if best is None or total_score > best[0]:
                best = (total_score, routes, int(price))
        return best[1], best[2]

    @staticmethod
    def _proportional(total, caps):
        total = max(0, int(total))
        caps = [max(0, int(v)) for v in caps]
        if total <= 0 or sum(caps) <= 0:
            return [0, 0, 0]
        total = min(total, sum(caps))
        raw = [total * caps[i] / float(sum(caps)) for i in range(3)]
        out = [min(caps[i], int(math.floor(raw[i]))) for i in range(3)]
        left = total - sum(out)
        order = sorted(range(3), key=lambda i: raw[i] - out[i], reverse=True)
        while left > 0:
            moved = False
            for i in order:
                if out[i] < caps[i]:
                    out[i] += 1
                    left -= 1
                    moved = True
                    if left <= 0:
                        break
            if not moved:
                break
        return out

    def _allocate_imports(self, obs, routes, price, slots):
        """Mix proportional exploration with marginal-value allocation.

        A proportional floor keeps every source identifiable.  The remaining
        expiring assistants go to the source with the largest predicted gain.
        """
        day = int(obs.get("round", 1))
        regs = [int(v) for v in obs.get("registrations", [0, 0, 0])]
        active = self._active(obs)
        caps = [max(0, regs[i]) for i in range(3)]
        slots = max(0, min(int(slots), sum(caps)))
        if slots <= 0:
            return [0, 0, 0]
        base = int(slots * max(0.0, min(1.0, IMPORT_PROP_SHARE)))
        out = self._proportional(base, caps)
        left = slots - sum(out)
        proxy_weight = max(PROXY_FLOOR, 1.0 - self.nrows.get("sub", 0) / 40.0)
        for _ in range(100):
            if left <= 0:
                break
            q = max(1, left // 60)
            best = None
            for s in range(3):
                cap = caps[s] - out[s]
                if cap <= 0 or regs[s] <= 0:
                    continue
                qs = min(q, cap)
                n = regs[s]
                aff = self._affinity(self.search_ema[s], routes[s])
                v0, sd0, p0 = self._econ(
                    s, routes[s], price, out[s], n, self.rem_frac_ema[s],
                    aff, active[s], day, True)
                v1, sd1, p1 = self._econ(
                    s, routes[s], price, out[s] + qs, n,
                    self.rem_frac_ema[s], aff, active[s], day, True)
                gain = n * ((v1 - v0) + proxy_weight * (p1 - p0)
                            + 0.10 * (sd1 - sd0)) / qs
                if best is None or gain > best[0]:
                    best = (gain, s, qs)
            if best is None:
                break
            out[best[1]] += best[2]
            left -= best[2]
        if left > 0:
            add = self._proportional(left, [caps[i] - out[i] for i in range(3)])
            out = [out[i] + add[i] for i in range(3)]
        return out

    def decide(self, observation):
        obs = observation if isinstance(observation, dict) else {}
        self._process_receipt(obs)
        self._fit()
        day = int(obs.get("round", 1))
        regs = [max(0, int(v)) for v in (obs.get("registrations") or [0, 0, 0])]
        regs = (regs + [0, 0, 0])[:3]
        opted = [max(0, int(v)) for v in (obs.get("opted_in") or [0, 0, 0])]
        opted = (opted + [0, 0, 0])[:3]
        slots = max(0, int(obs.get("import_slots", 0) or 0))
        cash = max(0, int(obs.get("cash_fen", 0) or 0))

        reminders = opted[:]
        if 12 * sum(reminders) > cash:
            reminders = self._proportional(cash // 12, opted)
        import_budget = max(0, (cash - 12 * sum(reminders)) // 160)
        usable_slots = min(slots, import_budget)

        total_regs = sum(regs)
        xfrac = 0.0 if total_regs <= 0 else min(1.0, usable_slots / float(total_regs))
        imports = [min(regs[i], int(xfrac * regs[i])) for i in range(3)]
        routes = list(SEMANTIC_ROUTE)
        price = 99
        for _ in range(2):
            routes, price = self._choose(obs, imports)
            imports = self._allocate_imports(obs, routes, price, usable_slots)

        # Independent final validation of every contractual constraint.
        imports = [max(0, min(int(imports[i]), regs[i])) for i in range(3)]
        while sum(imports) > usable_slots:
            i = max(range(3), key=lambda j: imports[j])
            imports[i] -= 1
        while 160 * sum(imports) + 12 * sum(reminders) > cash:
            if sum(imports) > 0:
                i = max(range(3), key=lambda j: imports[j])
                imports[i] -= 1
            elif sum(reminders) > 0:
                i = max(range(3), key=lambda j: reminders[j])
                reminders[i] -= 1
            else:
                break
        price = max(1, int(price))
        route_names = [ROUTES[max(0, min(4, int(r)))] for r in routes]

        self.actions[day] = {"routes": route_names[:], "imports": imports[:],
                             "reminders": reminders[:], "price_yuan": price}
        self.day_info[day] = {"regs": regs[:], "active": self._active(obs),
                             "search": [list(v) for v in self.search_ema]}
        for s in range(3):
            self.route_counts[s][ROUTE_INDEX[route_names[s]]] += 1
        self.price_counts[price] = self.price_counts.get(price, 0) + 1
        return {"routes": route_names, "imports": imports,
                "reminders": reminders, "price_yuan": price}


_STRATEGY = Strategy()


def decide(observation):
    return _STRATEGY.decide(observation)
