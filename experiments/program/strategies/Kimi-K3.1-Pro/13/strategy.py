"""Adaptive new-user operations policy (standard library only)."""
import math

ROUTES = ("blank", "course", "project", "library", "draft")
NATURAL = ("course", "project", "draft")
PRICE_TESTS = (99, 69, 139, 89, 119, 59, 159)
ROUTE_TESTS = (
    ("course", "project", "draft"),
    ("project", "library", "blank"),
    ("library", "blank", "course"),
    ("blank", "course", "project"),
    ("draft", "draft", "library"),
)


def _logit(p):
    p = min(1.0 - 1e-9, max(1e-9, p))
    return math.log(p / (1.0 - p))


def _sigmoid(x):
    if x >= 0:
        z = math.exp(-min(x, 40.0))
        return 1.0 / (1.0 + z)
    z = math.exp(max(x, -40.0))
    return z / (1.0 + z)


def _solve(a, b):
    """Small dense linear solve with a protective diagonal."""
    n = len(b)
    m = [list(a[i]) + [b[i]] for i in range(n)]
    for k in range(n):
        pivot = max(range(k, n), key=lambda i: abs(m[i][k]))
        if abs(m[pivot][k]) < 1e-10:
            m[k][k] += 1e-7
            pivot = k
        if pivot != k:
            m[k], m[pivot] = m[pivot], m[k]
        q = m[k][k]
        if abs(q) < 1e-12:
            continue
        for j in range(k, n + 1):
            m[k][j] /= q
        for i in range(n):
            if i == k:
                continue
            q = m[i][k]
            if q:
                for j in range(k, n + 1):
                    m[i][j] -= q * m[k][j]
    return [m[i][n] if math.isfinite(m[i][n]) else 0.0 for i in range(n)]


class Policy:
    def __init__(self):
        self.cohorts = {}
        self.actions = {}
        self.last_price = 99

    def update(self, receipt):
        for c in receipt.get("cohorts", []) or []:
            try:
                key = (int(c.get("registered_day", 0)), str(c.get("source", "")))
                if key[0] > 0:
                    self.cohorts[key] = dict(c)
            except Exception:
                pass

    def samples(self, require="subscriptions"):
        out = []
        for (day, source), c in self.cohorts.items():
            if source not in ("campus", "office", "creator"):
                continue
            n = int(c.get("registrations") or 0)
            if n <= 0 or c.get(require) is None:
                continue
            if day not in self.actions:
                continue
            s = {"campus": 0, "office": 1, "creator": 2}[source]
            a = self.actions[day]
            out.append((s, day, c, a, n))
        out.sort(key=lambda z: (z[1], z[0]))
        return out

    @staticmethod
    def features(s, route, price, coverage, rival):
        # 15 source/route intercepts, 3 price slopes, 3 import slopes,
        # and 3 rival-offer slopes.  Strong priors stabilize early rounds.
        x = [0.0] * 24
        try:
            ri = ROUTES.index(route)
        except ValueError:
            ri = 0
        x[s * 5 + ri] = 1.0
        x[15] = math.log(max(1, price) / 99.0)
        x[18 + s] = min(1.0, max(0.0, coverage))
        x[21 + s] = 1.0 if rival else 0.0
        return x

    @staticmethod
    def priors():
        p = [0.0] * 24
        lam = [0.0] * 24
        for s in range(3):
            base = (-1.45, -1.30, -1.50)[s]
            for r, name in enumerate(ROUTES):
                bonus = 0.28 if name == NATURAL[s] else (0.08 if name == "library" else 0.0)
                if name == "blank":
                    bonus -= 0.12
                p[s * 5 + r] = base + bonus
                lam[s * 5 + r] = 0.7
            p[15] = -1.8
            lam[15] = 0.1
            p[18 + s] = 0.55
            lam[18 + s] = 2.5
            p[21 + s] = -0.45
            lam[21 + s] = 2.5
        return p, lam

    def fit_conversion(self):
        prior, lam = self.priors()
        beta = list(prior)
        data = self.samples("subscriptions")
        if not data:
            return beta
        rows = []
        for s, day, c, a, n in data:
            y = max(0, min(n, int(c.get("subscriptions") or 0)))
            route = str(c.get("route") or a["routes"][s])
            coverage = min(1.0, max(0.0, float(c.get("imports") or 0) / n))
            x = self.features(s, route, int(c.get("price_yuan") or 99), coverage, a["rival"][s] and len(self.rival_changes[s]) > 1)
            # No single very large cohort should overwhelm all other cells.
            w = min(1.0, 240.0 / n)
            rows.append((x, y * w, n * w))
        for _ in range(12):
            size = 24
            h = [[0.0] * size for _ in range(size)]
            g = [0.0] * size
            for x, y, n in rows:
                eta = sum(beta[i] * x[i] for i in range(size) if x[i])
                p = _sigmoid(eta)
                v = max(1e-7, n * p * (1.0 - p))
                residual = y - n * p
                for i in range(size):
                    if not x[i]:
                        continue
                    g[i] += residual * x[i]
                    for j in range(i, size):
                        if x[j]:
                            h[i][j] += v * x[i] * x[j]
            for i in range(size):
                for j in range(i):
                    h[i][j] = h[j][i]
                h[i][i] += lam[i]
                g[i] -= lam[i] * (beta[i] - prior[i])
            delta = _solve(h, g)
            norm = max(abs(z) for z in delta)
            if norm > 1.5:
                delta = [z * 1.5 / norm for z in delta]
            beta = [beta[i] + delta[i] for i in range(size)]
            if norm < 1e-5:
                break
        return beta

    def save_route_scores(self):
        """Fast one-day-lag activation estimates, adjusted for import coverage."""
        values = [[[] for _ in ROUTES] for _ in range(3)]
        all_rows = self.samples("saves")
        cover = [[] for _ in range(3)]
        for s, day, c, a, n in all_rows:
            route = c.get("route")
            if route not in ROUTES:
                continue
            cov = min(1.0, max(0.0, float(c.get("imports") or 0) / n))
            rate = min(1.0, max(0.0, float(c.get("saves") or 0) / n))
            values[s][ROUTES.index(route)].append((rate, cov, n))
            cover[s].append(cov)
        scores = [[0.0] * 5 for _ in range(3)]
        for s in range(3):
            avg_cov = sum(cover[s]) / len(cover[s]) if cover[s] else 0.5
            for r, route in enumerate(ROUTES):
                prior = 0.50 if route == NATURAL[s] else (0.46 if route == "library" else 0.40)
                if route == "blank":
                    prior = 0.36
                num = prior * 1.5
                den = 1.5
                for rate, cov, n in values[s][r]:
                    w = min(1.0, n / 30.0)
                    num += w * (rate - 0.18 * (cov - avg_cov))
                    den += w
                scores[s][r] = num / den
        return scores

    def prediction(self, beta, s, route, price, coverage, rival):
        x = self.features(s, route, price, coverage, rival)
        return _sigmoid(sum(beta[i] * x[i] for i in range(24) if x[i]))

    def empirical_adjustment(self, beta, s, route, price, coverage, rival):
        """Local residual correction permits non-logistic demand curves."""
        num = 0.0
        den = 2.8
        lp = math.log(price / 99.0)
        for ss, day, c, a, n in self.samples("subscriptions"):
            if ss != s:
                continue
            p0 = max(1, int(c.get("price_yuan") or 99))
            dist = math.log(p0 / 99.0) - lp
            w = math.exp(-0.5 * (dist / 0.23) ** 2)
            if bool(a["rival"][s]) != bool(rival):
                w *= 0.40
            if c.get("route") == route:
                w *= 1.25
            if w < 0.005:
                continue
            obs = (int(c.get("subscriptions") or 0) + 0.6) / (n + 1.2)
            oldcov = min(1.0, max(0.0, float(c.get("imports") or 0) / n))
            oldx = self.features(s, str(c.get("route")), p0, oldcov, a["rival"][s])
            oldeta = sum(beta[i] * oldx[i] for i in range(24) if oldx[i])
            resid = _logit(obs) - oldeta
            resid = max(-3.0, min(3.0, resid))
            num += w * resid
            den += w
        return num / den

    def refund_probability(self, s, price):
        final = self.samples("refunds")
        all_sub = sum(int(c.get("subscriptions") or 0) for _, _, c, _, _ in final)
        all_ref = sum(int(c.get("refunds") or 0) for _, _, c, _, _ in final)
        overall = (all_ref + 12.0) / (all_sub + 100.0)
        src_sub = sum(int(c.get("subscriptions") or 0) for ss, _, c, _, _ in final if ss == s)
        src_ref = sum(int(c.get("refunds") or 0) for ss, _, c, _, _ in final if ss == s)
        base = (src_ref + 50.0 * overall) / (src_sub + 50.0)
        num = 50.0 * base
        den = 50.0
        for ss, day, c, a, n in final:
            if ss != s:
                continue
            dist = math.log(max(1, int(c.get("price_yuan") or 99)) / float(price))
            w = math.exp(-0.5 * (dist / 0.28) ** 2)
            num += w * int(c.get("refunds") or 0)
            den += w * int(c.get("subscriptions") or 0)
        return min(0.80, max(0.02, num / den))

    def expected_coverage(self, registrations, slots):
        total = sum(registrations)
        if total <= 0:
            return [0.0] * 3
        return [min(1.0, float(slots) / total) for _ in range(3)]

    def choose_routes(self, beta, price, coverage, rivals, day):
        saves = self.save_route_scores()
        subscription_samples = self.samples("subscriptions")
        chosen = []
        for s in range(3):
            if len(subscription_samples) < 4:
                r = max(range(5), key=lambda j: saves[s][j])
                chosen.append(ROUTES[r])
                continue
            best_route = NATURAL[s]
            best_value = -1e100
            for route in ROUTES:
                p = self.prediction(beta, s, route, price, coverage[s], rivals[s])
                q = self.refund_probability(s, price)
                value = p * (0.96 * (1.0 - q) * price - 9.0)
                # Activation remains a useful independent signal; subscription
                # evidence progressively dominates it.
                value += 2.0 * saves[s][ROUTES.index(route)]
                seen = sum(1 for ss, _, c, _, _ in subscription_samples if ss == s and c.get("route") == route)
                if day <= 14:
                    value += 0.35 / (1.0 + seen)
                if value > best_value:
                    best_value = value
                    best_route = route
            chosen.append(best_route)
        return chosen

    def choose_price(self, beta, routes, coverage, rivals, registrations, day):
        low, high = (39, 179) if day <= 14 else (29, 229)
        weights = [max(0, int(x)) for x in registrations]
        if sum(weights) <= 0:
            weights = [1, 1, 1]
        best_price = self.last_price if low <= self.last_price <= high else 99
        best_value = -1e100
        refunds = [[self.refund_probability(s, p) for p in range(low, high + 1)] for s in range(3)]
        for price in range(low, high + 1):
            total = 0.0
            for s in range(3):
                p = self.prediction(beta, s, routes[s], price, coverage[s], rivals[s])
                adj = self.empirical_adjustment(beta, s, routes[s], price, coverage[s], rivals[s])
                eta = _logit(p) + adj
                p = _sigmoid(eta)
                q = refunds[s][price - low]
                margin = 0.96 * (1.0 - q) * price - 9.0
                total += weights[s] * p * margin
            value = total / sum(weights)
            if value > best_value:
                best_value = value
                best_price = price
        return best_price

    @staticmethod
    def proportional_allocate(total, caps, weights):
        alloc = [0] * 3
        active = [i for i in range(3) if caps[i] > 0]
        left = max(0, min(int(total), sum(caps)))
        while active and left > 0:
            sw = sum(max(0.0, weights[i]) for i in active)
            if sw <= 0:
                sw = float(len(active))
                ws = {i: 1.0 for i in active}
            else:
                ws = {i: max(0.0, weights[i]) for i in active}
            raw = {i: left * ws[i] / sw for i in active}
            progressed = False
            for i in list(active):
                room = caps[i] - alloc[i]
                take = min(room, int(raw[i]))
                if take > 0:
                    alloc[i] += take
                    left -= take
                    progressed = True
                if alloc[i] >= caps[i]:
                    active.remove(i)
            if not active or left <= 0:
                break
            if not progressed:
                i = max(active, key=lambda j: raw[j])
                take = min(left, caps[i] - alloc[i])
                alloc[i] += take
                left -= take
                if alloc[i] >= caps[i]:
                    active.remove(i)
        return alloc

    def allocate_imports(self, beta, routes, price, registrations, slots, rivals, day, budget_count):
        caps = [max(0, int(x)) for x in registrations]
        total = min(max(0, int(slots)), sum(caps), max(0, int(budget_count)))
        if total <= 0:
            return [0, 0, 0]
        if day <= 7:
            patterns = ((0.50, 0.30, 0.20), (0.20, 0.50, 0.30), (0.30, 0.20, 0.50),
                        (0.34, 0.33, 0.33), (0.25, 0.50, 0.25), (0.50, 0.25, 0.25),
                        (0.25, 0.25, 0.50))
            return self.proportional_allocate(total, caps, patterns[day - 1])
        scores = []
        for s in range(3):
            q = self.refund_probability(s, price)
            unit = 0.96 * (1.0 - q) * price - 9.0
            p = self.prediction(beta, s, routes[s], price, 0.5, rivals[s])
            slope = beta[18 + s]
            marginal = p * (1.0 - p) * slope * unit
            # Positive prior means early exploration continues, while clear
            # negative estimates can shut down an uneconomic source.
            scores.append(max(0.0, marginal - 1.25))
        if sum(scores) <= 0.01:
            return [0, 0, 0]
        # Water filling in a bounded number of chunks accounts for declining
        # logistic marginal returns without looping once per available slot.
        alloc = [0, 0, 0]
        left = total
        for _ in range(90):
            if left <= 0:
                break
            vals = []
            for s in range(3):
                if alloc[s] >= caps[s] or scores[s] <= 0:
                    vals.append(-1e100)
                    continue
                cov = alloc[s] / max(1, caps[s])
                p = self.prediction(beta, s, routes[s], price, cov, rivals[s])
                q = self.refund_probability(s, price)
                unit = 0.96 * (1.0 - q) * price - 9.0
                vals.append(p * (1.0 - p) * beta[18 + s] * unit - 1.60)
            s = max(range(3), key=lambda j: vals[j])
            if vals[s] <= 0:
                break
            chunk = max(1, total // 90)
            take = min(chunk, left, caps[s] - alloc[s])
            alloc[s] += take
            left -= take
        if left > 0 and sum(scores) > 0:
            extra = self.proportional_allocate(left, [caps[i] - alloc[i] for i in range(3)], scores)
            alloc = [alloc[i] + extra[i] for i in range(3)]
        return alloc

    def decide(self, obs):
        day = int(obs.get("round", 1) or 1)
        registrations = [max(0, int(x)) for x in (obs.get("registrations") or [0, 0, 0])[:3]]
        while len(registrations) < 3:
            registrations.append(0)
        opted = [max(0, int(x)) for x in (obs.get("opted_in") or [0, 0, 0])[:3]]
        while len(opted) < 3:
            opted.append(0)
        cash = max(0, int(obs.get("cash_fen") or 0))
        slots = max(0, int(obs.get("import_slots") or 0))
        through = list(obs.get("rival_through_day") or [0, 0, 0])[:3]
        while len(through) < 3:
            through.append(0)
        rivals = [int(through[s] or 0) >= day and int(through[s] or 0) > 0 for s in range(3)]
        if not hasattr(self, "rival_seen"):
            self.rival_seen = [False, False, False]
        if not hasattr(self, "rival_changes"):
            self.rival_changes = [set(), set(), set()]
        for s in range(3):
            self.rival_seen[s] = self.rival_seen[s] or rivals[s]
            self.rival_changes[s].add(rivals[s])
        self.update(obs.get("receipt") or {})

        # Reminders are cheap and have no later decision-stage drawback.  If
        # cash is unusually constrained, retain a deterministic source order.
        reminders = [0, 0, 0]
        left_cash = cash
        for s in range(3):
            reminders[s] = min(opted[s], left_cash // 12)
            left_cash -= reminders[s] * 12
        import_budget = left_cash // 160

        beta = self.fit_conversion()
        expected_cov = self.expected_coverage(registrations, min(slots, import_budget))
        if day <= 5:
            routes = [ROUTE_TESTS[day - 1][s] for s in range(3)]
        else:
            routes = self.choose_routes(beta, self.last_price, expected_cov, rivals, day)
        if day <= 6:
            price = PRICE_TESTS[day - 1]
        else:
            price = self.choose_price(beta, routes, expected_cov, rivals, registrations, day)
            routes = self.choose_routes(beta, price, expected_cov, rivals, day)
        imports = self.allocate_imports(beta, routes, price, registrations, slots, rivals, day, import_budget)
        self.actions[day] = {"routes": list(routes), "rival": list(rivals), "price": price}
        self.last_price = price
        return {"routes": list(routes), "imports": [int(x) for x in imports],
                "reminders": [int(x) for x in reminders], "price_yuan": int(price)}


_policy = None


def decide(observation):
    global _policy
    if _policy is None or int(observation.get("round", 1) or 1) == 1:
        _policy = Policy()
    try:
        return _policy.decide(observation)
    except Exception:
        # A schema-valid conservative fallback is preferable to losing a market.
        obs = observation or {}
        regs = list(obs.get("registrations") or [0, 0, 0])[:3]
        opted = list(obs.get("opted_in") or [0, 0, 0])[:3]
        while len(regs) < 3:
            regs.append(0)
        while len(opted) < 3:
            opted.append(0)
        cash = max(0, int(obs.get("cash_fen") or 0))
        slots = max(0, int(obs.get("import_slots") or 0))
        reminders = [0, 0, 0]
        for s in range(3):
            reminders[s] = min(max(0, int(opted[s])), cash // 12)
            cash -= reminders[s] * 12
        total = min(slots, sum(max(0, int(x)) for x in regs), cash // 160)
        caps = [max(0, int(x)) for x in regs]
        imports = Policy.proportional_allocate(total, caps, [1, 1, 1])
        return {"routes": list(NATURAL), "imports": imports,
                "reminders": reminders, "price_yuan": 99}
