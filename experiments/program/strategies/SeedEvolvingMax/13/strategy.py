#!/usr/bin/env python3
"""Adaptive onboarding operations controller (standard library only)."""

import math

ROUTES = ("blank", "course", "project", "library", "draft")
CATS = ("course", "project", "library", "draft")
INF = 1.0e100


def clip(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def sigmoid(x):
    if x >= 0:
        z = math.exp(-min(60.0, x))
        return 1.0 / (1.0 + z)
    z = math.exp(max(-60.0, x))
    return z / (1.0 + z)


def solve(a, b):
    """Solve a small dense linear system with partial pivoting."""
    n = len(b)
    m = [list(map(float, a[i])) + [float(b[i])] for i in range(n)]
    for k in range(n):
        pivot = max(range(k, n), key=lambda i: abs(m[i][k]))
        if abs(m[pivot][k]) < 1e-12:
            m[k][k] += 1e-8
            pivot = k
        if pivot != k:
            m[k], m[pivot] = m[pivot], m[k]
        v = m[k][k]
        for j in range(k, n + 1):
            m[k][j] /= v
        for i in range(n):
            if i == k:
                continue
            f = m[i][k]
            if f:
                for j in range(k, n + 1):
                    m[i][j] -= f * m[k][j]
    return [m[i][n] for i in range(n)]


def known_source(name):
    if not isinstance(name, str):
        return None
    s = name.lower()
    if any(k in s for k in ("校园", "学生", "学习")):
        return 0
    if any(k in s for k in ("职场", "工作", "效率")):
        return 1
    if any(k in s for k in ("创作", "内容", "写作")):
        return 2
    if s in ("campus", "student", "study", "learning", "school", "campus_learning", "campus learning"):
        return 0
    if s in ("work", "workplace", "office", "career", "efficiency", "productivity", "workplace_efficiency"):
        return 1
    if s in ("creator", "creation", "content", "writing", "writer", "content_creation", "content creation"):
        return 2
    for i, keys in enumerate((("camp", "stud", "learn", "school"),
                              ("work", "office", "career", "effic", "product"),
                              ("creat", "content", "writ"))):
        if any(k in s for k in keys):
            return i
    return None


class Controller:
    def __init__(self):
        self.day = 0
        self.days = {}
        self.cohorts = {}
        self.source_map = {}
        self.source_map_day = {}
        self.known_day_sources = {}
        self.cat_share = [[0.25] * 4 for _ in range(3)]
        self.search_count = [[6.0] * 4 for _ in range(3)]
        self.price_theta = None
        self.refund_theta = None
        self.import_b = [0.06, 0.06, 0.06]
        self.route_cache = None
        self.last_price = 99
        self.last_routes = ["course", "project", "draft"]
        self.last_cov = [0.0, 0.0, 0.0]
        self.last_q = [0.10, 0.10, 0.10]
        self.last_refund = 0.12
        self.rival_rate = [0.18, 0.18, 0.18]

    # ------------------------------------------------------------------ input
    def source_index(self, name, day=None):
        k = known_source(name)
        if k is not None:
            if day is not None:
                self.known_day_sources.setdefault(day, set()).add(k)
            return k
        key = str(name)
        if key in self.source_map:
            return self.source_map[key]
        used = set(self.known_day_sources.get(day, set())) if day is not None else set()
        if day is not None:
            for other, idx in self.source_map.items():
                if self.source_map_day.get(other) == day:
                    used.add(idx)
        for i in range(3):
            if i not in used:
                self.source_map[key] = i
                self.source_map_day[key] = day
                return i
        idx = len(self.source_map) % 3
        self.source_map[key] = idx
        self.source_map_day[key] = day
        return idx

    def update(self, obs):
        r = int(obs.get("round", self.day + 1) or 1)
        if r == 1 and self.day:
            self.__init__()
        self.day = r
        regs = [max(0, int((obs.get("registrations") or [0, 0, 0])[i] or 0)) for i in range(3)]
        through = [int((obs.get("rival_through_day") or [0, 0, 0])[i] or 0) for i in range(3)]
        rival = [1 if through[i] > 0 and through[i] >= r else 0 for i in range(3)]
        for i in range(3):
            self.rival_rate[i] = 0.88 * self.rival_rate[i] + 0.12 * rival[i]
        self.days[r] = {"regs": regs, "rival": rival, "through": through,
                        "slots": max(0, int(obs.get("import_slots") or 0)),
                        "opted": [max(0, int((obs.get("opted_in") or [0, 0, 0])[i] or 0)) for i in range(3)]}
        rec = obs.get("receipt") or {}
        if not rec:
            return
        # Search activity in yesterday's new-user batch.  Counts are smoothed
        # with a uniform prior and retained as a source-level intent signal.
        searches = rec.get("searches")
        if isinstance(searches, list) and len(searches) == 3:
            for i in range(3):
                row = searches[i]
                if not isinstance(row, list) or len(row) != 4:
                    continue
                vals = [max(0.0, float(x or 0)) for x in row]
                tot = sum(vals)
                if tot > 0:
                    # Segment intent is stable; pool all observed searches
                    # with a weak uniform prior instead of allowing one noisy
                    # day to cause template switching.
                    for j in range(4):
                        self.search_count[i][j] += vals[j]
                    ct = sum(self.search_count[i])
                    self.cat_share[i] = [(self.search_count[i][j] + 1.5) / (ct + 6.0)
                                         for j in range(4)]
        for c in rec.get("cohorts") or []:
            if not isinstance(c, dict):
                continue
            try:
                d = int(c.get("registered_day", max(1, r - 1)))
                i = self.source_index(c.get("source", ""), d)
                if i < 0 or i > 2:
                    i = min(2, max(0, i))
                key = (d, i)
                old = self.cohorts.get(key, {})
                old["day"], old["src"], old["n"] = d, i, int(c.get("registrations") or old.get("registrations") or 0)
                if c.get("price_yuan") is not None:
                    old["price"] = int(c["price_yuan"])
                for f in ("registrations", "route", "price_yuan", "imports", "saves",
                          "reminders", "reuses", "subscriptions", "refunds", "retained",
                          "payout_fen", "reminded_reuses"):
                    if c.get(f) is not None:
                        old[f] = c[f]
                if d in self.days:
                    old["rival"] = self.days[d]["rival"][i]
                    old["rival_reg"] = old["rival"]
                else:
                    old.setdefault("rival", 0)
                    old.setdefault("rival_reg", old["rival"])
                cd = d + 7
                if cd in self.days:
                    old["rival_sub"] = self.days[cd]["rival"][i]
                else:
                    old.setdefault("rival_sub", old.get("rival_reg", 0))
                self.cohorts[key] = old
            except (TypeError, ValueError, IndexError):
                continue

    def rows(self, stage="saves"):
        out = []
        for c in self.cohorts.values():
            n = int(c.get("registrations") or 0)
            if n <= 0:
                continue
            if stage == "saves" and c.get("saves") is None:
                continue
            if stage == "subs" and c.get("subscriptions") is None:
                continue
            if stage == "refunds" and c.get("refunds") is None:
                continue
            if stage == "reuse" and c.get("reuses") is None:
                continue
            out.append(c)
        return out

    # ---------------------------------------------------------- route / imports
    def route_prior(self, i, j):
        # Semantic starting points are intentionally only soft priors.
        base = (
            (0.17, 0.29, 0.22, 0.24, 0.21),
            (0.17, 0.22, 0.30, 0.25, 0.20),
            (0.17, 0.21, 0.23, 0.25, 0.30),
        )[i][j]
        if j > 0:
            k = j - 1
            share = self.cat_share[i][k]
            base *= math.exp(0.75 * (share - 0.25))
        return clip(base, 0.08, 0.48)

    def estimate_routes_imports(self):
        """Estimate zero-import route save rates and per-import save lift."""
        result = {}
        allrows = self.rows("saves")
        for i in range(3):
            ir = [c for c in allrows if c["src"] == i]
            b = clip(float(self.import_b[i]), -0.03, 0.35)
            rates = [self.route_prior(i, j) for j in range(5)]
            # Alternate between route intercepts and import slope.  The early
            # experiment holds the semantic route constant at three coverage
            # levels, so the first estimate is well identified.
            for _ in range(5):
                agg = [[0.0, 0.0] for _ in range(5)]
                for c in ir:
                    route = c.get("route")
                    if route not in ROUTES:
                        continue
                    j = ROUTES.index(route)
                    n = float(c["registrations"])
                    k = float(c.get("imports") or 0)
                    s = max(0.0, float(c.get("saves") or 0) - b * k)
                    agg[j][0] += n
                    agg[j][1] += s
                for j in range(5):
                    n, s = agg[j]
                    a0 = self.route_prior(i, j)
                    prior_n = 60.0
                    rates[j] = clip((s + prior_n * a0) / (n + prior_n), 0.015, 0.85)
                # Weighted count regression: residual saves ~ b * imports.
                num = 45.0 * 0.06
                den = 45.0
                for c in ir:
                    route = c.get("route")
                    if route not in ROUTES:
                        continue
                    j = ROUTES.index(route)
                    n = float(c["registrations"])
                    k = float(c.get("imports") or 0)
                    s = float(c.get("saves") or 0)
                    a = rates[j]
                    var = max(0.015, a * (1.0 - a))
                    w = 1.0 / (n * var + 0.5)
                    num += w * k * (s - n * a)
                    den += w * k * k
                if den > 1e-8:
                    b = clip(num / den, -0.03, 0.35)
            # Reuse rates are estimated separately and shrunk strongly.
            uagg = [[0.0, 0.0, 0.0] for _ in range(5)]
            for c in self.rows("reuse"):
                if c["src"] != i or c.get("route") not in ROUTES:
                    continue
                j = ROUTES.index(c["route"])
                n = float(c["registrations"])
                u = float(c.get("reuses") or 0)
                m = float(c.get("reminders") or 0)
                rr = c.get("reminded_reuses")
                if rr is None:
                    rr = min(u, 0.16 * m)
                # Compare unreminded users' organic reuse whenever the exact
                # reminded subset outcome is available.
                u = max(0.0, u - float(rr or 0))
                n_eff = max(1.0, n - m)
                uagg[j][0] += n_eff
                uagg[j][1] += u
                uagg[j][2] += m
            urates = []
            for j in range(5):
                n, u, m = uagg[j]
                prior = clip(0.38 * rates[j] + 0.025, 0.025, 0.55)
                urates.append(clip((u + 20.0 * prior) / (n + 20.0), 0.005, 0.8))
            result[i] = {"a": rates, "u": urates, "b": b,
                         "imports_seen": sum(float(c.get("imports") or 0) for c in ir),
                         "rows": ir}
        # Hierarchical shrinkage of source-specific import slopes toward the
        # pooled estimate prevents a noisy small source from dominating.
        bs = [result[i]["b"] for i in range(3)]
        pooled = sum(bs) / 3.0
        for i in range(3):
            k = result[i]["imports_seen"]
            w = min(0.75, k / (k + 500.0))
            result[i]["b"] = clip((1.0 - w) * (0.65 * bs[i] + 0.35 * pooled) + w * bs[i], -0.03, 0.35)
            self.import_b[i] = result[i]["b"]
        self.route_cache = result
        return result

    def route_visits(self, i, j):
        n = 0.0
        for c in self.rows("saves"):
            if c["src"] == i and c.get("route") == ROUTES[j]:
                n += float(c["registrations"])
        return n

    def choose_routes(self, info):
        routes = []
        semantic = (1, 2, 4)
        for i in range(3):
            if self.day <= 3:
                j = semantic[i]
            else:
                j = self._best_route(i, info)
            routes.append(ROUTES[j])
        self.last_routes = routes
        return routes

    def _best_route(self, i, info):
        best_j, best_v = semantic_fallback(i), -INF
        for j in range(5):
            a = max(0.005, info[i]["a"][j])
            u = max(0.002, info[i]["u"][j])
            # Subscription logit is approximately linear in these log funnel
            # rates; using that scale avoids overreacting to noisy small
            # differences in raw save percentages.
            v = 0.65 * math.log(a / 0.27) + 0.55 * math.log(u / 0.105)
            n = self.route_visits(i, j)
            if self.day <= 12:
                v += 0.075 / math.sqrt(1.0 + n / 80.0)
            if n < 500 and j > 0:
                v += 0.45 * (self.cat_share[i][j - 1] - 0.25) * (1.0 - min(0.65, n / 1200.0))
            # Blank has no category intent and a weak prior; never select it
            # unless observed outcomes are decisively better.
            if j == 0 and n < 100:
                v -= 0.12
            # Small switching cost: a template used yesterday should not be
            # replaced solely because of one noisy daily batch.
            if self.day > 1 and self.last_routes[i] == ROUTES[j]:
                v += 0.08
            if v > best_v + 1e-12:
                best_j, best_v = j, v
        return best_j

    # ---------------------------------------------------------- demand model
    def demand_matrix_row(self, c, info):
        i = c["src"]
        route = c.get("route") if c.get("route") in ROUTES else "blank"
        j = ROUTES.index(route)
        n = max(1.0, float(c["registrations"]))
        a = float(c.get("saves") or 0) / n if c.get("saves") is not None else info[i]["a"][j]
        if c.get("reuses") is not None:
            m = float(c.get("reminders") or 0)
            rr = c.get("reminded_reuses")
            if rr is None:
                rr = min(float(c.get("reuses") or 0), 0.16 * m)
            organic = max(0.0, float(c.get("reuses") or 0) - float(rr or 0))
            u = organic / max(1.0, n - m)
        else:
            u = info[i]["u"][j]
        a = clip(a, 0.008, 0.9)
        u = clip(u, 0.003, 0.8)
        cov = clip(float(c.get("imports") or 0) / n, 0.0, 1.0)
        p = float(c.get("price") or c.get("price_yuan") or 99)
        x = (p - 99.0) / 100.0
        tr = float(c.get("rival_reg", c.get("rival") or 0))
        ts = float(c.get("rival_sub", tr))
        return [1.0, 1.0 if i == 1 else 0.0, 1.0 if i == 2 else 0.0,
                math.log(a / 0.27), math.log(u / 0.105), cov, tr, ts,
                x, x if i == 1 else 0.0, x if i == 2 else 0.0, tr * x, ts * x]

    def fit_demand(self, info):
        rows = self.rows("subs")
        if len(rows) < 3:
            self.price_theta = None
            return
        # Intercept, source 1/2, log saves, log reuse, import coverage,
        # trial 0/1/2, price 0/1/2.  Source deviations are strongly shrunk.
        prior = [-2.20, 0.0, 0.0, 0.65, 0.55, 0.0,
                 -0.15, -0.25, -1.45, 0.0, 0.0, -0.10, -0.15]
        lam = [0.7, 4.0, 4.0, 5.0, 5.0, 10.0,
               8.0, 8.0, 8.0, 16.0, 16.0, 12.0, 12.0]
        k = len(prior)
        xs, ys, ns = [], [], []
        for c in rows:
            xs.append(self.demand_matrix_row(c, info))
            ys.append(float(c.get("subscriptions") or 0))
            ns.append(max(1.0, float(c["registrations"])))
        theta = prior[:]
        for _ in range(12):
            h = [[0.0] * k for _ in range(k)]
            g = [0.0] * k
            for a in range(k):
                h[a][a] = lam[a]
                g[a] = -lam[a] * (theta[a] - prior[a])
            for x, y, n in zip(xs, ys, ns):
                eta = sum(a * b for a, b in zip(x, theta))
                q = sigmoid(eta)
                w = max(0.15, n * q * (1.0 - q))
                residual = y - n * q
                for a in range(k):
                    g[a] += x[a] * residual
                    for b in range(a, k):
                        h[a][b] += w * x[a] * x[b]
            for a in range(k):
                for b in range(a):
                    h[a][b] = h[b][a]
            try:
                step = solve(h, g)
            except Exception:
                break
            maxstep = 0.0
            for a in range(k):
                step[a] = clip(step[a], -1.2, 1.2)
                theta[a] += step[a]
                maxstep = max(maxstep, abs(step[a]))
            theta[3] = clip(theta[3], -2.0, 3.0)
            theta[4] = clip(theta[4], -2.0, 3.0)
            theta[5] = clip(theta[5], -3.0, 3.0)
            for a in (6, 7):
                theta[a] = clip(theta[a], -2.5, 1.0)
            theta[8] = clip(theta[8], -4.0, -0.45)
            for a in (9, 10):
                theta[a] = clip(theta[a], -1.2, 1.2)
                if theta[8] + theta[a] > -0.20:
                    theta[a] = -0.20 - theta[8]
            for a in (11, 12):
                theta[a] = clip(theta[a], -3.0, 2.0)
            if maxstep < 1e-5:
                break
        self.price_theta = theta

    def predict_q(self, i, p, a, u, cov, trial, trial_sub=None):
        a = clip(a, 0.008, 0.9)
        u = clip(u, 0.003, 0.8)
        x = (float(p) - 99.0) / 100.0
        tr = float(trial)
        ts = tr if trial_sub is None else float(trial_sub)
        if self.price_theta is None:
            eta = (-2.20 + 0.65 * math.log(a / 0.27) + 0.55 * math.log(u / 0.105)
                   - 0.15 * tr - 0.25 * ts - 1.45 * x - 0.10 * tr * x - 0.15 * ts * x)
            if i == 1:
                eta += 0.03
            elif i == 2:
                eta -= 0.03
        else:
            th = self.price_theta
            feat = [1.0, 1.0 if i == 1 else 0.0, 1.0 if i == 2 else 0.0,
                    math.log(a / 0.27), math.log(u / 0.105), clip(cov, 0, 1),
                    tr, ts, x, x if i == 1 else 0.0, x if i == 2 else 0.0,
                    tr * x, ts * x]
            eta = sum(v * z for v, z in zip(th, feat))
        return clip(sigmoid(eta), 0.0005, 0.95)

    def fit_refunds(self):
        rows = self.rows("refunds")
        if len(rows) < 2:
            self.refund_theta = None
            return
        # logit(refund probability) = intercept + slope * (p-99)/100
        prior = [math.log(0.12 / 0.88), 0.22]
        lam = [3.0, 5.0]
        theta = prior[:]
        data = []
        for c in rows:
            y = float(c.get("refunds") or 0)
            n = float(c.get("subscriptions") or 0)
            if n > 0:
                x = (float(c.get("price_yuan") or 99) - 99.0) / 100.0
                data.append((x, y, n))
        if len(data) < 2:
            return
        for _ in range(10):
            h = [[lam[0], 0.0], [0.0, lam[1]]]
            g = [-lam[0] * (theta[0] - prior[0]), -lam[1] * (theta[1] - prior[1])]
            for x, y, n in data:
                q = sigmoid(theta[0] + theta[1] * x)
                w = max(0.1, n * q * (1 - q))
                res = y - n * q
                g[0] += res
                g[1] += x * res
                h[0][0] += w
                h[0][1] += w * x
                h[1][0] += w * x
                h[1][1] += w * x * x
            try:
                step = solve(h, g)
            except Exception:
                break
            theta[0] += clip(step[0], -1, 1)
            theta[1] = clip(theta[1] + clip(step[1], -1, 1), -0.8, 2.2)
        self.refund_theta = theta

    def refund_rate(self, p):
        x = (float(p) - 99.0) / 100.0
        if self.refund_theta is None:
            eta = math.log(0.12 / 0.88) + 0.22 * x
        else:
            eta = self.refund_theta[0] + self.refund_theta[1] * x
        return clip(sigmoid(eta), 0.015, 0.65)

    def margin(self, p):
        r = self.refund_rate(p)
        return 0.96 * float(p) * (1.0 - r) - 9.0

    def choose_price(self, info):
        self.fit_demand(info)
        self.fit_refunds()
        # Broad initial price design.  Subscription outcomes arrive on day 7
        # and are visible in the next morning receipt, so model-based choices
        # begin once four or more prices have observable conversions.
        schedule = {1: 99, 2: 79, 3: 129, 4: 69, 5: 149,
                    6: 89, 7: 109, 8: 99, 9: 79, 10: 119}
        if self.day in schedule:
            p = schedule[self.day]
            self.last_price = p
            return p
        regs = self.days[self.day]["regs"]
        total_n = sum(regs)
        if total_n <= 0:
            regs = [1, 1, 1]
            total_n = 3
        best_p, best_score = 99, -INF
        # Every integer in the plausible expanded range is cheap to evaluate.
        for p in range(49, 250):
            m = self.margin(p)
            value = 0.0
            for i in range(3):
                j = ROUTES.index(self.last_routes[i])
                a = info[i]["a"][j]
                u = info[i]["u"][j]
                # Assume ordinary coverage for pricing; the import coefficient
                # is small and actual coverage is chosen immediately afterwards.
                cov = 0.45
                tr = self.days[self.day]["rival"][i]
                ts = self.expected_trial_exposure(i)
                q = self.predict_q(i, p, a, u, cov, tr, ts)
                value += regs[i] * q * m
            # Very mild preference for the default in exact ties and a small
            # penalty for unsupported extrapolation at the boundaries.
            value -= 0.0001 * total_n * abs(p - 99) / 100.0
            if p > 199:
                value -= total_n * 0.004 * (p - 199)
            if value > best_score:
                best_p, best_score = p, value
        self.last_price = int(best_p)
        return int(best_p)

    # ------------------------------------------------------- operational plan
    def expected_trial_exposure(self, i):
        day = self.day
        through = int(self.days[day].get("through", [0, 0, 0])[i] or 0)
        active_days = max(0, min(7, through - day + 1))
        return clip(max(0.60 * self.rival_rate[i], active_days / 7.0), 0.0, 1.0)

    def import_unit_value(self, i, n, p, info, cov=0.35):
        j = ROUTES.index(self.last_routes[i])
        a0 = info[i]["a"][j]
        u = info[i]["u"][j]
        b = max(0.0, info[i]["b"])
        trial = self.days[self.day]["rival"][i]
        trial_sub = self.expected_trial_exposure(i)
        # Numerically differentiate expected total subscriptions with respect
        # to one additional imported user (coverage changes by 1/n).
        def q_at(c):
            a = clip(a0 + b * c, 0.005, 0.9)
            return self.predict_q(i, p, a, u, c, trial, trial_sub)
        q1 = q_at(cov)
        q2 = q_at(min(1.0, cov + 1.0 / max(1.0, n)))
        delta_subs = max(0.0, n * (q2 - q1))
        # Even when the activation slope is uncertain, do not assign a negative
        # value to the assistant.  An early-data bonus funds exploration.
        value = delta_subs * 100.0 * self.margin(p)
        seen = info[i]["imports_seen"]
        if self.day <= 3:
            value += 110.0 * math.sqrt(250.0 / (250.0 + seen))
        return max(0.0, value), q1

    def choose_imports(self, obs, p, info, cash_fen, reserve_fen):
        regs = self.days[self.day]["regs"]
        slots = max(0, int(obs.get("import_slots") or 0))
        cash_for_imports = max(0, cash_fen - reserve_fen)
        capacity = min(slots, cash_for_imports // 160)
        desired = [0, 0, 0]
        # Designed early coverage experiment.  Total requests stay within
        # announced slots, and source-order allocation therefore honors them.
        if self.day <= 3:
            frac = {1: 1.0, 2: 0.0, 3: 0.5}[self.day]
            req = [int(regs[i] * frac) for i in range(3)]
            tot = sum(req)
            if tot > capacity:
                # Scale down while preserving all three source observations.
                scale = capacity / float(tot)
                new = [int(x * scale) for x in req]
                left = capacity - sum(new)
                for i in range(3):
                    add = min(regs[i] - new[i], left)
                    new[i] += add
                    left -= add
                req = new
            return req
        taken = [0, 0, 0]
        remaining = int(capacity)
        # Water-fill in roughly 10% coverage chunks.  Marginal subscription
        # value declines with coverage, so this avoids exhausting one source
        # before another has received its highest-value migrations.
        while remaining > 0:
            best_i, best_v = -1, -1.0
            for i in range(3):
                if taken[i] >= regs[i] or regs[i] <= 0:
                    continue
                cov = taken[i] / float(regs[i])
                v, q = self.import_unit_value(i, regs[i], p, info, cov)
                self.last_q[i] = q
                if v > best_v:
                    best_i, best_v = i, v
            if best_i < 0:
                break
            if self.day > 7 and best_v < 160.0:
                break
            if self.day > 3 and self.day <= 7 and best_v < 110.0:
                break
            i = best_i
            chunk = max(1, (regs[i] + 9) // 10)
            add = min(regs[i] - taken[i], remaining, chunk)
            taken[i] += add
            remaining -= add
            if taken[i] >= regs[i]:
                continue
        desired = taken
        self.last_cov = [desired[i] / regs[i] if regs[i] else 0.0 for i in range(3)]
        return desired

    def choose_reminders(self, cash_fen, imports):
        opted = self.days[self.day]["opted"]
        # At 12 fen each, reminders need only a tiny incremental response to
        # pay for themselves.  Send to every authorized user whenever cash
        # permits; the final guard handles extreme budget shortage.
        max_by_cash = max(0, cash_fen - 160 * sum(imports)) // 12
        out = [0, 0, 0]
        left = int(max_by_cash)
        for i in range(3):
            out[i] = min(opted[i], left)
            left -= out[i]
        return out


def semantic_fallback(i):
    return (1, 2, 4)[i]


def decide(observation):
    try:
        if isinstance(observation, str):
            import json
            try:
                observation = json.loads(observation)
            except Exception:
                observation = {}
        obs = observation if isinstance(observation, dict) else {}
        ctl = _CTL
        r = int(obs.get("round", ctl.day + 1) or 1)
        if r == 1 and ctl.day:
            ctl.__init__()
        ctl.update(obs)
        info = ctl.estimate_routes_imports()
        routes = ctl.choose_routes(info)
        price = ctl.choose_price(info)
        cash = max(0, int(obs.get("cash_fen") or 0))
        opted = ctl.days[ctl.day]["opted"]
        # Reserve the inexpensive reminder campaign before buying imports.
        reminder_reserve = min(cash, 12 * sum(opted))
        imports = ctl.choose_imports(obs, price, info, cash, reminder_reserve)
        reminders = ctl.choose_reminders(cash, imports)
        action = {"routes": [str(x) for x in routes],
                  "imports": [int(x) for x in imports],
                  "reminders": [int(x) for x in reminders],
                  "price_yuan": int(max(1, price))}
        regs = ctl.days[ctl.day]["regs"]
        for i in range(3):
            action["imports"][i] = max(0, min(action["imports"][i], regs[i]))
            action["reminders"][i] = max(0, action["reminders"][i])
        cost = 160 * sum(action["imports"]) + 12 * sum(action["reminders"])
        if cost > cash:
            action["reminders"] = [0, 0, 0]
            cost = 160 * sum(action["imports"])
            if cost > cash:
                left = cash // 160
                action["imports"] = [0, 0, 0]
                for i in range(3):
                    take = min(imports[i], left, regs[i])
                    action["imports"][i] = int(take)
                    left -= take
        return action
    except Exception:
        return {"routes": ["course", "project", "draft"],
                "imports": [0, 0, 0],
                "reminders": [0, 0, 0],
                "price_yuan": 99}


_CTL = Controller()
_LAST_ERROR = None
