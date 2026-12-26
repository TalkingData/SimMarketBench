# -*- coding: utf-8 -*-
"""Adaptive voucher strategy for the three-store campaign.

The program is deliberately self contained (standard library only).  It uses
an online Bayesian linear model for log demand and a small deterministic
capacity allocator for the four-day redemption window.
"""
import math

STORES = ("office", "mall", "street")
MEALS = ("lunch", "dinner", "party")
CONTENTS = ("menu", "visit", "occasion")
REGULAR = (49, 109, 189)
KITCHEN = (21, 48, 88)
SEATS = (1, 2, 4)
CHANNEL_FEE = 0.04
CROSS_FEE = 16.0
DISPLACE_FEE = 12.0
REPEAT_NET = 39.0
REPEAT_COST = 17.0
REPEAT_MARGIN = REPEAT_NET - REPEAT_COST
NOISE = 0.30
# Tunables kept explicit so the policy remains easy to audit and calibrate.
MEDIA_CAP = 3000
MEDIA_RESERVE = 1500
MEDIA_COST_MULT = 1.0
LIMIT_BUFFER = 1.15
NETWORK_COST_MULT = 1.0
UCB_EARLY = 0.10
UCB_LATE = -0.04

# A short, profitable exploration schedule.  It samples all three stores,
# all three meal types and all three content styles while keeping spend low.
EXPLORE = {
    1: ("office", "lunch", "menu", False, 300),
    2: ("mall", "dinner", "visit", True, 300),
    3: ("street", "party", "occasion", False, 300),
    4: ("office", "dinner", "occasion", False, 200),
    5: ("mall", "party", "menu", True, 200),
}


def _zeros():
    return [[0.0, 0.0] for _ in range(3)]


def _copy_caps(caps):
    out = []
    for day in caps:
        copied = []
        for s in range(3):
            copied.append([float(day[s][0]), float(day[s][1])])
        out.append(copied)
    return out


def _num(x, default=0.0):
    try:
        value = float(x)
        # Keep all downstream arithmetic finite and comfortably inside the
        # JSON/OpenAPI integer range, even for adversarial observations.
        if not math.isfinite(value):
            return float(default)
        return max(-9.0e15, min(9.0e15, value))
    except Exception:
        return float(default)


def _int(x, default=0):
    try:
        value = int(x)
        if not math.isfinite(float(value)):
            return int(default)
        return max(-9007199254740991, min(9007199254740991, value))
    except Exception:
        return int(default)


def _matrix32(x):
    """Normalize a 3x2 array, returning zeros for malformed input."""
    out = _zeros()
    try:
        for s in range(3):
            for t in range(2):
                out[s][t] = max(0.0, _num(x[s][t]))
    except Exception:
        pass
    return out


def _forecast(x):
    out = []
    try:
        for d in range(4):
            out.append(_matrix32(x[d]))
    except Exception:
        out = [_zeros() for _ in range(4)]
    while len(out) < 4:
        out.append(_zeros())
    return out[:4]


class DemandModel:
    """Bayesian ridge regression on log(1 + sold), with informative priors."""

    def __init__(self):
        self.n = 42
        self.mu = [0.0] * self.n
        self.sd = [0.3] * self.n
        self.mu[0] = 3.55
        self.sd[0] = 0.90
        # Main effects.
        self.mu[1], self.mu[2] = 0.05, -0.05
        self.mu[3], self.mu[4] = -0.15, -0.45
        self.mu[5], self.mu[6] = -0.05, -0.05
        self.mu[7] = 0.18
        self.mu[8] = -1.60
        self.mu[9] = 0.70
        self.mu[10] = 0.90
        self.mu[11] = 0.45
        self.mu[12] = 0.05
        for i in (1, 2, 3, 4, 5, 6):
            self.sd[i] = 0.45
        self.sd[7] = 0.35
        self.sd[8] = 0.70
        self.sd[9] = 0.50
        self.sd[10] = 0.40
        self.sd[11] = 0.40
        self.sd[12] = 0.30
        # Compatibility priors: office/lunch, mall/dinner and street/party
        # are plausible starting points, but are deliberately weak.
        compat = {
            (0, 0): 0.25, (0, 1): -0.15, (0, 2): -0.30,
            (1, 0): 0.00, (1, 1): 0.25, (1, 2): 0.20,
            (2, 0): -0.10, (2, 1): 0.15, (2, 2): 0.20,
        }
        for si in range(3):
            for mi in range(3):
                self.mu[13 + si * 3 + mi] = compat[(si, mi)]
                self.sd[13 + si * 3 + mi] = 0.30
        content_store = {
            (0, 0): 0.15, (0, 1): 0.00, (0, 2): -0.05,
            (1, 0): -0.05, (1, 1): 0.05, (1, 2): 0.15,
            (2, 0): -0.05, (2, 1): 0.10, (2, 2): 0.10,
        }
        for si in range(3):
            for ci in range(3):
                self.mu[22 + si * 3 + ci] = content_store[(si, ci)]
                self.sd[22 + si * 3 + ci] = 0.30
        content_meal = {
            (0, 0): 0.15, (0, 1): 0.00, (0, 2): -0.10,
            (1, 0): -0.05, (1, 1): 0.05, (1, 2): 0.20,
            (2, 0): -0.10, (2, 1): 0.00, (2, 2): 0.30,
        }
        for mi in range(3):
            for ci in range(3):
                self.mu[31 + mi * 3 + ci] = content_meal[(mi, ci)]
                self.sd[31 + mi * 3 + ci] = 0.30
        self.sd[40] = 0.30
        self.sd[41] = 0.30
        self.coef = list(self.mu)
        self.cov = [[0.0] * self.n for _ in range(self.n)]
        for i in range(self.n):
            self.cov[i][i] = self.sd[i] ** 2
        self.records = []

    @staticmethod
    def features(store, meal, content, price, media, network, ctx, rnd):
        x = [0.0] * 42
        si = STORES.index(store) if store in STORES else 0
        mi = MEALS.index(meal) if meal in MEALS else 0
        ci = CONTENTS.index(content) if content in CONTENTS else 0
        x[0] = 1.0
        if si == 1:
            x[1] = 1.0
        elif si == 2:
            x[2] = 1.0
        if mi == 1:
            x[3] = 1.0
        elif mi == 2:
            x[4] = 1.0
        if ci == 1:
            x[5] = 1.0
        elif ci == 2:
            x[6] = 1.0
        x[7] = 1.0 if network else 0.0
        regular = float(REGULAR[mi])
        x[8] = math.log(max(1.0, float(price)) / regular)
        peer = _int(ctx.get("peer", [0, 0, 0])[mi])
        through = _int(ctx.get("through", [0, 0, 0])[mi])
        if peer > 0 and through >= int(rnd):
            x[9] = math.log((peer + 1.0) / (float(price) + 1.0))
        idx = _num(ctx.get("index", [100, 100, 100])[si], 100.0)
        x[10] = math.log(max(1.0, idx) / 100.0)
        x[11] = math.log1p(max(0.0, float(media)) / 100.0)
        x[12] = 1.0 if (int(rnd) - 1) % 7 >= 5 else 0.0
        x[13 + si * 3 + mi] = 1.0
        x[22 + si * 3 + ci] = 1.0
        x[31 + mi * 3 + ci] = 1.0
        # Meal-specific price elasticity terms.
        if mi == 1:
            x[40] = x[8]
        elif mi == 2:
            x[41] = x[8]
        return x

    @staticmethod
    def _invert(a):
        n = len(a)
        aug = [list(a[i]) + [1.0 if i == j else 0.0 for j in range(n)]
               for i in range(n)]
        for col in range(n):
            pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
            if abs(aug[pivot][col]) < 1e-12:
                aug[pivot][col] = 1e-12
            if pivot != col:
                aug[col], aug[pivot] = aug[pivot], aug[col]
            div = aug[col][col]
            for j in range(2 * n):
                aug[col][j] /= div
            for r in range(n):
                if r == col:
                    continue
                f = aug[r][col]
                if f == 0.0:
                    continue
                for j in range(2 * n):
                    aug[r][j] -= f * aug[col][j]
        return [row[n:] for row in aug]

    def set_records(self, records):
        self.records = list(records)
        n = self.n
        a = [[0.0] * n for _ in range(n)]
        b = [0.0] * n
        for i in range(n):
            a[i][i] = 1.0 / (self.sd[i] ** 2)
            b[i] = self.mu[i] / (self.sd[i] ** 2)
        for rec in self.records:
            x = rec["x"]
            w = rec.get("weight", 1.0) / (NOISE ** 2)
            y = rec["y"]
            for i in range(n):
                xi = x[i]
                if xi == 0.0:
                    continue
                b[i] += w * xi * y
                for j in range(n):
                    a[i][j] += w * xi * x[j]
        self.cov = self._invert(a)
        self.coef = [sum(self.cov[i][j] * b[j] for j in range(n))
                     for i in range(n)]

    def predict(self, store, meal, content, price, media, network, ctx, rnd,
                explore=0.0):
        x = self.features(store, meal, content, price, media, network, ctx, rnd)
        mean = sum(self.coef[i] * x[i] for i in range(self.n))
        var = sum((x[i] ** 2) * self.cov[i][i] for i in range(self.n))
        sd = math.sqrt(max(0.0, var))
        logd = mean + explore * sd
        logd = max(-4.0, min(8.5, logd))
        demand = max(0.0, math.expm1(logd))
        return demand, mean, sd


class State:
    def __init__(self):
        self.model = DemandModel()
        self.actions = {}
        self.contexts = {}
        self.batches = {}
        self.forecasts = {}
        self.seat_ratios = {}
        self.walk_ratios = {}
        self.last_round = 0
        for s in range(3):
            for t in range(2):
                self.seat_ratios[(s, t)] = [0.90, 1.00, 1.10]
                self.walk_ratios[(s, t)] = [0.20, 0.50, 0.80, 1.10]


STATE = State()


def _context(obs, rnd):
    peer = obs.get("peer_prices_yuan", [0, 0, 0])
    through = obs.get("peer_through_day", [0, 0, 0])
    index = obs.get("district_index", [100, 100, 100])
    try:
        peer = [max(0, _int(v)) for v in list(peer)[:3]]
    except Exception:
        peer = [0, 0, 0]
    try:
        through = [max(0, _int(v)) for v in list(through)[:3]]
    except Exception:
        through = [0, 0, 0]
    try:
        index = [max(0.0, _num(v, 100.0)) for v in list(index)[:3]]
    except Exception:
        index = [100.0, 100.0, 100.0]
    while len(peer) < 3:
        peer.append(0)
    while len(through) < 3:
        through.append(0)
    while len(index) < 3:
        index.append(100.0)
    return {"peer": peer[:3], "through": through[:3],
            "index": index[:3], "round": int(rnd)}


def _batch_key(b):
    return _int(b.get("issue_day"), 0)


def _prior_shares(primary, meal, network):
    si = STORES.index(primary) if primary in STORES else 0
    mi = MEALS.index(meal) if meal in MEALS else 0
    if mi == 0:
        sess = (0.72, 0.28)
    elif mi == 1:
        sess = (0.34, 0.66)
    else:
        sess = (0.18, 0.82)
    out = _zeros()
    for s in range(3):
        if network:
            p = 0.72 if s == si else 0.14
        else:
            p = 1.0 if s == si else 0.0
        out[s][0] = p * sess[0]
        out[s][1] = p * sess[1]
    return out


def _normalise_shares(mat, primary, meal, network):
    base = _prior_shares(primary, meal, network)
    out = _zeros()
    total = 0.0
    for s in range(3):
        for t in range(2):
            if (not network) and s != (STORES.index(primary) if primary in STORES else 0):
                continue
            v = max(0.0, mat[s][t])
            out[s][t] = v
            total += v
    if total <= 1e-9:
        return base
    for s in range(3):
        for t in range(2):
            out[s][t] /= total
    return out


def _candidate_shares(primary, meal, network):
    prior = _prior_shares(primary, meal, network)
    counts = _zeros()
    for s in range(3):
        for t in range(2):
            counts[s][t] = 20.0 * prior[s][t]
    for b in STATE.batches.values():
        if b.get("store") != primary or b.get("meal") != meal:
            continue
        if bool(b.get("network")) != bool(network):
            continue
        req = _matrix32(b.get("requested_sessions", []))
        for s in range(3):
            for t in range(2):
                counts[s][t] += req[s][t]
    return _normalise_shares(counts, primary, meal, network)


def _batch_shares(b):
    primary = b.get("store", "office")
    meal = b.get("meal", "lunch")
    network = bool(b.get("network"))
    prior = _prior_shares(primary, meal, network)
    req = _matrix32(b.get("requested_sessions", []))
    counts = _zeros()
    for s in range(3):
        for t in range(2):
            counts[s][t] = 8.0 * prior[s][t] + req[s][t]
    return _normalise_shares(counts, primary, meal, network)


def _arrival_weights(issue_day, future_days):
    base = (0.32, 0.28, 0.22, 0.18)
    vals = []
    for d in future_days:
        k = d - issue_day - 1
        vals.append(base[k] if 0 <= k < 4 else 0.0)
    total = sum(vals)
    if total <= 1e-12:
        return [1.0 / len(future_days)] * len(future_days)
    return [v / total for v in vals]


def _effective_redemption(base_rate, price, meal):
    regular = float(REGULAR[MEALS.index(meal)])
    adj = 0.12 * math.log(regular / max(1.0, float(price)))
    return max(0.50, min(0.96, base_rate + adj))


def _stats(rnd):
    red_num, red_den = 14.0, 6.0
    rep_num, rep_den = 2.5, 10.0
    cross_num, cross_den = 3.0, 10.0
    for b in STATE.batches.values():
        sold = max(0, _int(b.get("sold")))
        redeemed = max(0, _int(b.get("redeemed")))
        full = max(0, _int(b.get("full_refunds")))
        repeat = max(0, _int(b.get("repeat_orders")))
        if sold > 0 and _int(b.get("issue_day")) + 4 <= rnd - 1:
            potential = max(0, sold - full)
            red_num += redeemed
            red_den += max(0, potential - redeemed)
        if redeemed > 0:
            rep_num += repeat
            rep_den += max(0, redeemed - repeat)
            if bool(b.get("network")):
                by = b.get("by_store", [0, 0, 0])
                try:
                    vals = [max(0, _int(v)) for v in by[:3]]
                except Exception:
                    vals = [0, 0, 0]
                while len(vals) < 3:
                    vals.append(0)
                primary = STORES.index(b.get("store", "office")) if b.get("store") in STORES else 0
                other = sum(vals) - vals[primary]
                cross_num += max(0, other)
                cross_den += max(0, sum(vals) - max(0, other))
    red = red_num / max(1e-9, red_num + red_den)
    rep = rep_num / max(1e-9, rep_num + rep_den)
    cross = cross_num / max(1e-9, cross_num + cross_den)
    return max(0.45, min(0.97, red)), max(0.02, min(0.80, rep)), max(0.02, min(0.90, cross))


def _seat_capacity(forecast):
    caps = []
    for d in range(4):
        day = []
        for s in range(3):
            row = []
            for t in range(2):
                ratios = STATE.seat_ratios[(s, t)]
                ratio = sum(ratios) / len(ratios)
                row.append(max(0.0, forecast[d][s][t] * ratio))
            day.append(row)
        caps.append(day)
    return caps


def _prepare_walk_scenarios():
    """Keep three representative walk-in demand scenarios per session."""
    scenarios = []
    for s in range(3):
        row = []
        for t in range(2):
            vals = sorted(max(0.0, _num(v)) for v in STATE.walk_ratios[(s, t)])
            if not vals:
                vals = [0.5]
            n = len(vals)
            row.append([vals[min(n - 1, int(n * q))]
                        for q in (0.20, 0.50, 0.80)])
        scenarios.append(row)
    STATE.walk_scenarios = scenarios


def _displacement_cost(usage, caps):
    """Expected compensation using cached walk-in demand scenarios."""
    total = 0.0
    scenarios = getattr(STATE, "walk_scenarios", None)
    for d in range(4):
        for s in range(3):
            for t in range(2):
                c = caps[d][s][t]
                if c <= 1e-9:
                    continue
                u = min(c, max(0.0, usage[d][s][t]))
                if u <= 1e-9:
                    continue
                if scenarios is None:
                    qs = (0.2, 0.5, 0.8)
                else:
                    qs = scenarios[s][t]
                sub = 0.0
                for q in qs:
                    w = max(0.0, q) * c
                    before = min(c, w)
                    after = min(max(0.0, c - u), w)
                    sub += max(0.0, before - after)
                total += sub / float(len(qs))
    return total * DISPLACE_FEE


def _marginal_displacement(base_usage, caps):
    """Local expected compensation slope, used only for candidate ranking."""
    slopes = [[[0.0, 0.0] for _ in range(3)] for _ in range(4)]
    scenarios = getattr(STATE, "walk_scenarios", None)
    for d in range(4):
        for s in range(3):
            for t in range(2):
                c = caps[d][s][t]
                if c <= 1e-9:
                    continue
                u = min(c, max(0.0, base_usage[d][s][t]))
                qs = scenarios[s][t] if scenarios is not None else (0.2, 0.5, 0.8)
                remaining = max(0.0, c - u)
                hit = 0.0
                for q in qs:
                    if max(0.0, q) * c > remaining - 0.5:
                        hit += 1.0
                slopes[d][s][t] = hit / float(len(qs))
    return slopes


def _existing_items(rnd, forecast, red_rate, rep_rate):
    items = []
    known_remaining = [0.0, 0.0, 0.0]
    for b in STATE.batches.values():
        issue = _int(b.get("issue_day"))
        if issue <= 0:
            continue
        if issue + 4 < rnd + 1:
            continue
        sold = max(0, _int(b.get("sold")))
        remaining = sold - max(0, _int(b.get("redeemed"))) \
            - max(0, _int(b.get("full_refunds"))) \
            - max(0, _int(b.get("expired_refunds")))
        remaining = max(0.0, float(remaining))
        if remaining <= 0.0:
            continue
        store = b.get("store", "office")
        si = STORES.index(store) if store in STORES else 0
        known_remaining[si] += remaining
        meal = b.get("meal", "lunch")
        mi = MEALS.index(meal) if meal in MEALS else 0
        future = [d for d in range(rnd + 1, min(issue + 4, rnd + 4) + 1)]
        if not future:
            continue
        p = _effective_redemption(red_rate, _int(b.get("price_yuan"), REGULAR[mi]), meal)
        orders = remaining * p
        weights = _arrival_weights(issue, future)
        shares = _batch_shares(b)
        for d, w in zip(future, weights):
            v = _zeros()
            for s in range(3):
                for t in range(2):
                    v[s][t] = orders * w * shares[s][t]
            items.append({"day": d - rnd - 1, "primary": si,
                          "seats": SEATS[mi], "network": bool(b.get("network")),
                          "v": v, "repeat_rate": rep_rate, "existing": True})
    # If the workbench has outstanding vouchers for which no batch detail has
    # arrived yet, reserve a conservative generic amount of capacity.
    try:
        outstanding = [max(0.0, _num(v)) for v in STATE.current_outstanding[:3]]
    except Exception:
        outstanding = [0.0, 0.0, 0.0]
    for s in range(3):
        residual = max(0.0, outstanding[s] - known_remaining[s])
        if residual <= 0.0:
            continue
        future = [rnd + 1, rnd + 2, rnd + 3, rnd + 4]
        weights = _arrival_weights(rnd, future)
        shares = _prior_shares(STORES[s], "dinner", True)
        for d, w in zip(future, weights):
            v = _zeros()
            for ss in range(3):
                for t in range(2):
                    v[ss][t] = residual * red_rate * w * shares[ss][t]
            items.append({"day": d - rnd - 1, "primary": s,
                          "seats": 1.5, "network": True, "v": v,
                          "repeat_rate": rep_rate, "existing": True})
    items.sort(key=lambda z: (z["day"], z["existing"]))
    return items


def _allocate(items, initial_caps):
    """Allocate each day in service order: vouchers, then repeat visits."""
    caps = _copy_caps(initial_caps)
    accepted = [None] * len(items)
    repeats = [None] * len(items)
    cross = [0.0] * len(items)
    groups = {0: [], 1: [], 2: [], 3: []}
    for idx, item in enumerate(items):
        groups[int(item["day"])].append(idx)
    for day in range(4):
        # First serve every voucher request due on this day.
        for idx in groups[day]:
            item = items[idx]
            seats = float(item["seats"])
            primary = item["primary"]
            network = item["network"]
            v = item["v"]
            acc = _zeros()
            c = 0.0
            for t in range(2):
                prefs = [primary] + [s for s in range(3) if s != primary]
                for s in prefs:
                    want = max(0.0, v[s][t])
                    if want <= 1e-12:
                        continue
                    a = min(want, caps[day][s][t] / seats)
                    if a > 0.0:
                        acc[s][t] += a
                        caps[day][s][t] -= a * seats
                        if network and s != primary:
                            c += a
                        want -= a
                    if network and want > 1e-12:
                        others = [o for o in range(3) if o != s]
                        others.sort(key=lambda o: -caps[day][o][t])
                        for o in others:
                            if want <= 1e-12:
                                break
                            a = min(want, caps[day][o][t] / seats)
                            if a <= 0.0:
                                continue
                            acc[o][t] += a
                            caps[day][o][t] -= a * seats
                            c += a
                            want -= a
            accepted[idx] = acc
            cross[idx] = c
        # Only after that day's vouchers serve repeat visits caused by them.
        for idx in groups[day]:
            item = items[idx]
            acc = accepted[idx]
            rr = max(0.0, item.get("repeat_rate", 0.0))
            ra = _zeros()
            for s in range(3):
                for t in range(2):
                    want = acc[s][t] * rr
                    if want <= 1e-12:
                        continue
                    a = min(want, caps[day][s][t])
                    if a > 0.0:
                        ra[s][t] += a
                        caps[day][s][t] -= a
            repeats[idx] = ra
    usage = [[[0.0, 0.0] for _ in range(3)] for _ in range(4)]
    for item, acc, ra in zip(items, accepted, repeats):
        d = int(item["day"])
        for s in range(3):
            for t in range(2):
                usage[d][s][t] += (acc[s][t] * float(item["seats"])
                                   + ra[s][t])
    return caps, accepted, repeats, cross, usage




def _candidate_limit(store, meal, network, p_eff, rep_rate, base_caps):
    mi = MEALS.index(meal)
    si = STORES.index(store)
    seats = float(SEATS[mi]) + max(0.0, rep_rate)
    cap_orders = 0.0
    for d in range(4):
        for s in range(3):
            if (not network) and s != si:
                continue
            for t in range(2):
                cap_orders += max(0.0, base_caps[d][s][t]) / seats
    if cap_orders <= 1e-9:
        return 0
    return max(1, int(math.ceil(LIMIT_BUFFER * cap_orders / max(0.05, p_eff))))


def _candidate_item(store, meal, network, sold, p_eff, rep_rate, rnd):
    mi = MEALS.index(meal)
    si = STORES.index(store)
    shares = _candidate_shares(store, meal, network)
    orders = max(0.0, sold) * p_eff
    weights = _arrival_weights(rnd, [rnd + 1, rnd + 2, rnd + 3, rnd + 4])
    items = []
    for d, w in enumerate(weights):
        v = _zeros()
        for s in range(3):
            for t in range(2):
                v[s][t] = orders * w * shares[s][t]
        items.append({"day": d, "primary": si, "seats": SEATS[mi],
                      "network": bool(network), "v": v,
                      "repeat_rate": rep_rate, "existing": False})
    return items


def _prices(meal, ctx, rnd):
    mi = MEALS.index(meal)
    regular = REGULAR[mi]
    floor = int(math.ceil(KITCHEN[mi] / (1.0 - CHANNEL_FEE))) + 2
    vals = {regular, floor}
    for f in (0.70, 0.80, 0.90, 1.00, 1.10):
        vals.add(max(floor, int(round(regular * f))))
    peer = _int(ctx.get("peer", [0, 0, 0])[mi])
    through = _int(ctx.get("through", [0, 0, 0])[mi])
    if peer > 0 and through >= rnd:
        for f in (0.85, 0.95, 1.00, 1.05, 1.15):
            vals.add(max(floor, int(round(peer * f))))
        vals.add(max(floor, peer - 1))
        vals.add(max(floor, peer + 1))
    vals = sorted(v for v in vals if v >= 1)
    # Keep the search compact when a peer price creates many nearby values.
    if len(vals) > 16:
        vals = vals[:16]
    return vals


def _media_grid(max_media, forced=None):
    if forced is not None:
        return [max(0, min(int(forced), int(max_media)))]
    grid = [0, 50, 100, 200, 400, 700, 1000, 1500, 2200, 3000]
    return [m for m in grid if m <= max_media]


def _valid_action(a, cash_fen):
    max_int = 9007199254740991
    out = {
        "store": a["store"], "meal": a["meal"], "content": a["content"],
        "price_yuan": min(max_int, max(1, int(a["price_yuan"]))),
        "media_yuan": min(max_int, max(0, int(a["media_yuan"]))),
        "limit": min(max_int, max(0, int(a["limit"]))),
        "network": bool(a["network"]),
    }
    out["media_yuan"] = min(out["media_yuan"], max(0, int(cash_fen) // 100))
    return out


def _choose(obs, rnd):
    ctx = _context(obs, rnd)
    forecast = _forecast(obs.get("seat_forecast", []))
    caps = _seat_capacity(forecast)
    _prepare_walk_scenarios()
    red_rate, rep_rate, cross_rate = _stats(rnd)
    existing = _existing_items(rnd, forecast, red_rate, rep_rate)
    base_caps, _ba, _br, _bc, base_usage = _allocate(existing, caps)
    base_disp = _displacement_cost(base_usage, caps)
    slopes = _marginal_displacement(base_usage, caps)
    cash_fen = max(0, _int(obs.get("cash_fen"), 0))
    cash_yuan = cash_fen // 100
    max_media = max(0, min(MEDIA_CAP, cash_yuan - MEDIA_RESERVE))
    if rnd in EXPLORE:
        es, em, ec, en, forced_media = EXPLORE[rnd]
        configs = [(es, em, ec, en)]
        media_grid = _media_grid(max_media, forced_media)
    else:
        configs = [(s, m, c, n) for s in STORES for m in MEALS
                   for c in CONTENTS for n in (False, True)]
        media_grid = _media_grid(max_media)
    if not media_grid:
        media_grid = [0]
    explore = UCB_EARLY if rnd <= 8 else UCB_LATE
    weights = _arrival_weights(rnd, [rnd + 1, rnd + 2, rnd + 3, rnd + 4])

    # Stage one: evaluate every action with a cheap capacity approximation.
    share_cache = {}
    limit_cache = {}
    screened = []
    for store, meal, content, network in configs:
        mi = MEALS.index(meal)
        si = STORES.index(store)
        skey = (store, meal, bool(network))
        if skey not in share_cache:
            share_cache[skey] = _candidate_shares(store, meal, network)
        shares = share_cache[skey]
        available = 0.0
        for d in range(4):
            for s in range(3):
                if (not network) and s != si:
                    continue
                for t in range(2):
                    available += max(0.0, base_caps[d][s][t])
        other_share = sum(shares[s][0] + shares[s][1]
                          for s in range(3) if s != si)
        for price in _prices(meal, ctx, rnd):
            p_eff = _effective_redemption(red_rate, price, meal)
            lkey = (store, meal, bool(network), price)
            if lkey not in limit_cache:
                limit_cache[lkey] = _candidate_limit(
                    store, meal, network, p_eff, rep_rate, base_caps)
            limit = limit_cache[lkey]
            if limit <= 0:
                continue
            voucher_margin = (1.0 - CHANNEL_FEE) * price - KITCHEN[mi]
            for media in media_grid:
                if media > max_media:
                    continue
                demand, _mean, _sd = STATE.model.predict(
                    store, meal, content, price, media, network, ctx, rnd,
                    explore)
                sold = min(demand, float(limit))
                orders = sold * p_eff
                if orders <= 1e-9:
                    continue
                per_order_seats = float(SEATS[mi]) + max(0.0, rep_rate)
                needed = orders * per_order_seats
                fill = min(1.0, available / needed) if needed > 1e-9 else 1.0
                accepted = orders * fill
                cross_fraction = 0.0
                if network:
                    cross_fraction = max(0.0, min(0.95,
                                                  max(cross_rate, other_share)))
                displacement = 0.0
                for d in range(4):
                    for s in range(3):
                        if (not network) and s != si:
                            continue
                        for t in range(2):
                            use = (accepted * weights[d] * shares[s][t]
                                   * per_order_seats)
                            displacement += use * slopes[d][s][t]
                quick = (accepted * (voucher_margin
                                      + rep_rate * REPEAT_MARGIN
                                      - cross_fraction * CROSS_FEE * NETWORK_COST_MULT)
                         - displacement * DISPLACE_FEE - float(media) * MEDIA_COST_MULT)
                screened.append((quick, store, meal, content, bool(network),
                                 price, media, limit, sold, p_eff))

    # Keep a few actions from every store/meal/network cell, plus the best
    # overall actions.  This preserves diversity while bounding exact work.
    screened.sort(key=lambda z: z[0], reverse=True)
    selected = []
    selected_keys = set()
    cell_counts = {}
    per_cell = 4 if rnd > 4 else 100000
    for row in screened:
        cell = (row[1], row[2], row[4])
        if cell_counts.get(cell, 0) >= per_cell:
            continue
        key = (row[1], row[2], row[3], row[4], row[5], row[6])
        selected.append(row)
        selected_keys.add(key)
        cell_counts[cell] = cell_counts.get(cell, 0) + 1
    extra = 0
    for row in screened:
        key = (row[1], row[2], row[3], row[4], row[5], row[6])
        if key in selected_keys:
            continue
        selected.append(row)
        selected_keys.add(key)
        extra += 1
        if extra >= 50:
            break

    # Stage two: exact four-day allocation for the screened actions.
    best = None
    best_score = -1e100
    for (_quick, store, meal, content, network, price, media, limit,
         sold, p_eff) in selected:
        mi = MEALS.index(meal)
        new_items = _candidate_item(store, meal, network, sold, p_eff,
                                    rep_rate, rnd)
        _c, acc, rep, cross, new_usage = _allocate(new_items, base_caps)
        voucher_orders = 0.0
        repeat_orders = 0.0
        for s in range(3):
            for t in range(2):
                voucher_orders += (acc[0][s][t] + acc[1][s][t]
                                   + acc[2][s][t] + acc[3][s][t])
                repeat_orders += (rep[0][s][t] + rep[1][s][t]
                                   + rep[2][s][t] + rep[3][s][t])
        cross_cost = sum(cross[:4]) * CROSS_FEE
        usage = [[[base_usage[d][s][t] + new_usage[d][s][t]
                   for t in range(2)] for s in range(3)]
                 for d in range(4)]
        disp_cost = _displacement_cost(usage, caps) - base_disp
        voucher_margin = (1.0 - CHANNEL_FEE) * price - KITCHEN[mi]
        profit = (voucher_orders * voucher_margin
                  + repeat_orders * REPEAT_MARGIN
                  - cross_cost * NETWORK_COST_MULT - disp_cost - float(media) * MEDIA_COST_MULT)
        if profit > best_score:
            best_score = profit
            best = {"store": store, "meal": meal, "content": content,
                    "price_yuan": price, "media_yuan": media,
                    "limit": limit, "network": network}
    if best is None:
        best = {"store": "office", "meal": "lunch", "content": "menu",
                "price_yuan": 49, "media_yuan": 0, "limit": 0,
                "network": False}
    # A zero-sale action avoids knowingly losing money and is always valid.
    if best_score < 0.0:
        best = {"store": best["store"], "meal": best["meal"],
                "content": best["content"], "price_yuan": best["price_yuan"],
                "media_yuan": 0, "limit": 0, "network": best["network"]}
    return _valid_action(best, cash_fen), ctx


def _ingest(obs, rnd):
    raw_outstanding = obs.get("outstanding", [0, 0, 0])
    outstanding = [0.0, 0.0, 0.0]
    try:
        for i, value in enumerate(list(raw_outstanding)[:3]):
            outstanding[i] = max(0.0, _num(value))
    except Exception:
        outstanding = [0.0, 0.0, 0.0]
    STATE.current_outstanding = outstanding
    receipt = obs.get("receipt", {})
    if not isinstance(receipt, dict):
        receipt = {}
    # Forecasts become available for tomorrow through four days ahead.
    fc = _forecast(obs.get("seat_forecast", []))
    for i in range(4):
        STATE.forecasts[rnd + 1 + i] = fc[i]
    # Actual yesterday seats and walk-in pressure calibrate the forecasts.
    seats = receipt.get("seat_sessions")
    walks = receipt.get("walk_in_requests")
    if isinstance(seats, list):
        actual = _matrix32(seats)
        old = STATE.forecasts.get(rnd - 1)
        for s in range(3):
            for t in range(2):
                if old is not None and old[s][t] > 0.0:
                    q = actual[s][t] / old[s][t]
                    q = max(0.2, min(2.5, q))
                    STATE.seat_ratios[(s, t)].append(q)
                    STATE.seat_ratios[(s, t)] = STATE.seat_ratios[(s, t)][-12:]
                if actual[s][t] > 0.0 and isinstance(walks, list):
                    wm = _matrix32(walks)
                    q = max(0.0, min(3.0, wm[s][t] / actual[s][t]))
                    STATE.walk_ratios[(s, t)].append(q)
                    STATE.walk_ratios[(s, t)] = STATE.walk_ratios[(s, t)][-20:]
    raw_batches = receipt.get("batches", [])
    batch_items = raw_batches if isinstance(raw_batches, (list, tuple)) else []
    for b in batch_items:
        if not isinstance(b, dict):
            continue
        key = _batch_key(b)
        if key > 0:
            # Receipts normally satisfy the schema.  Normalizing here keeps a
            # malformed optional detail from invalidating the whole market.
            clean = dict(b)
            key = min(21, key)
            clean["issue_day"] = key
            clean["store"] = (b.get("store") if b.get("store") in STORES
                              else "office")
            clean["meal"] = (b.get("meal") if b.get("meal") in MEALS
                             else "lunch")
            clean["content"] = (b.get("content")
                                if b.get("content") in CONTENTS else "menu")
            clean["network"] = bool(b.get("network"))
            clean["price_yuan"] = max(1, _int(b.get("price_yuan"), 49))
            STATE.batches[key] = clean
    # Rebuild demand records from cumulative batch data.  This also handles a
    # batch whose sold count is corrected in a later receipt.
    records = []
    for issue, b in sorted(STATE.batches.items()):
        action = STATE.actions.get(issue)
        ctx = STATE.contexts.get(issue)
        if action is None or ctx is None:
            continue
        sold = max(0, _int(b.get("sold")))
        limit = max(0, _int(action.get("limit")))
        if limit <= 0 and sold <= 0:
            continue
        x = DemandModel.features(action["store"], action["meal"], action["content"],
                                 action["price_yuan"], action["media_yuan"],
                                 action["network"], ctx, issue)
        censored = limit > 0 and sold >= limit
        y = math.log(sold + 1.0)
        weight = 1.0
        if censored:
            y += 0.20
            weight = 0.25
        records.append({"x": x, "y": y, "weight": weight})
    STATE.model.set_records(records)


def decide(observation):
    """Return one valid JSON action for the current opening observation."""
    if not isinstance(observation, dict):
        observation = {}
    rnd = _int(observation.get("round"), 1)
    if rnd < 1:
        rnd = 1
    if rnd > 21:
        rnd = 21
    # A fresh process normally starts at round one.  If a caller reuses the
    # module for a new market, reset all memory when the round goes backwards.
    if rnd < STATE.last_round:
        fresh = State()
        STATE.__dict__.clear()
        STATE.__dict__.update(fresh.__dict__)
    _ingest(observation, rnd)
    action, ctx = _choose(observation, rnd)
    STATE.actions[rnd] = dict(action)
    STATE.contexts[rnd] = ctx
    STATE.last_round = rnd
    return action


if __name__ == "__main__":
    # Tiny smoke test; the real harness imports decide().
    demo = {
        "round": 1, "rounds": 21, "cash_fen": 5900000,
        "outstanding": [0, 0, 0], "peer_prices_yuan": [45, 99, 169],
        "receipt": {}, "peer_through_day": [7, 7, 7],
        "district_index": [100, 100, 100],
        "seat_forecast": [[[30, 30], [30, 30], [30, 30]] for _ in range(4)],
    }
    print(decide(demo))
