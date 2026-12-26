"""Daily trade-in policy. All prices are in yuan; settlement receipts use fen.

Each market owns its own opening and lot history. Internally prices are total
payments in (A, B, C) order; only encode() converts them to the API format.
The policy estimates conversion, yield and turnover from their respective
receipts, then searches price tables and advertising volumes at the current
marginal costs of capital and shared inspection slots.
"""
from math import exp, gcd, log, sqrt


CHANNELS = ('desk1', 'desk2', 'visit1', 'visit2', 'mail1', 'mail2')
REPORTS = ('clear', 'review', 'missing')
INTAKE = (27, 27, 47, 47, 35, 35)
MAX_INTEGER = 9007199254740991
GRADES = range(3)
GROUPS = range(4)
ROWS = range(6)
DECLARED_PRIOR = (
    (.49, .37, .14), (.59, .33, .08), (.43, .38, .19), (.47, .37, .16),
)
TRANSITION_PRIOR = (
    ((.69, .25, .06), (.085, .765, .15), (.035, .145, .82)),
    ((.80, .17, .03), (.14, .79, .07), (.055, .16, .785)),
    ((.54, .32, .14), (.055, .68, .265), (.03, .14, .83)),
    ((.65, .26, .09), (.08, .745, .175), (.035, .15, .815)),
)
DEFECT_PRIOR = (.16, .055, .43, .23)
TAIL_PRIOR = (.13, .065, .24, .16)
GROUP_SHIFT = (0., -.08, -.23, -.17)
ZERO_REACH = (0, 0, 0, 0)


def bound(x, lo, hi):
    return max(lo, min(hi, x))


def sigmoid(x):
    if x < -22:
        return 0.
    if x > 22:
        return 1.
    return 1. / (1. + exp(-x))


def normalized(xs):
    total = sum(xs)
    return tuple(x / total for x in xs)


def encode(prices):
    a, b, c = prices
    return [c, a - c, b - c]


def make_prices(a, b, c, separate=True):
    a, b, c = (int(bound(round(p), 0, MAX_INTEGER)) for p in (a, b, c))
    c = min(a, b, c)
    if separate and a > c and b > c and a != b and gcd(a - c, b - c) > 1:
        if a > b:
            for delta in (1, -1, 2, -2, 3, -3):
                if b < a + delta <= MAX_INTEGER and gcd(a + delta - c, b - c) == 1:
                    a += delta
                    break
        else:
            for delta in (1, -1, 2, -2, 3, -3):
                if a < b + delta <= MAX_INTEGER and gcd(a - c, b + delta - c) == 1:
                    b += delta
                    break
    return (a, b, c)


def grade_counts(n, prices, amount, mix, upper=None):
    # Every possible grade mix has the same total count and total payout.
    if not n:
        return (0, 0, 0), 1.
    caps = upper if upper is not None else (n, n, n)
    a, b, c = prices
    da, db, extra = a - c, b - c, amount - n * c
    if da == db == 0:
        return tuple(n * f for f in mix), 0.
    if da == 0 or db == 0 or da == db:
        if da == db:
            single, left, right, unit = 2, 0, 1, da
            unique, rem = divmod(extra, unit)
            unique = n - unique
        else:
            single, left, right, unit = (0, 1, 2, da) if da else (1, 0, 2, db)
            unique, rem = divmod(extra, unit)
        remaining = n - unique
        low, high = max(0, remaining - caps[right]), min(caps[left], remaining)
        if not rem and 0 <= unique <= caps[single] and low <= high:
            result = [0, 0, 0]
            result[single] = unique
            share = mix[left] / max(.0001, mix[left] + mix[right])
            result[left] = bound(round(remaining * share), low, high)
            result[right] = remaining - result[left]
            return tuple(result), (1. if low == high else .40)
        return tuple(n * f for f in mix), 0.
    common = gcd(da, db)
    if extra >= 0 and not extra % common:
        a_step, b_step = db // common, da // common
        a_start = (extra // common * pow(b_step, -1, a_step)) % a_step
        b_start = (extra - da * a_start) // db
        c_start = n - a_start - b_start
        c_step = b_step - a_step
        lo = max(-(a_start // a_step), -((caps[1] - b_start) // b_step))
        hi = min((caps[0] - a_start) // a_step, b_start // b_step)
        if c_step > 0:
            lo = max(lo, -(c_start // c_step))
            hi = min(hi, (caps[2] - c_start) // c_step)
        elif c_step < 0:
            lo = max(lo, -((caps[2] - c_start) // -c_step))
            hi = min(hi, c_start // -c_step)
        if lo <= hi:
            start = (a_start, b_start, c_start)
            step = (a_step, -b_step, c_step)
            best = sum(step[g] * (n * mix[g] - start[g]) for g in GRADES)
            best /= sum(x * x for x in step)
            best = bound(round(best), lo, hi)
            return tuple(start[g] + best * step[g] for g in GRADES), (1. if lo == hi else .70)
    return tuple(n * f for f in mix), 0.


class Opening:
    def __init__(self, obs):
        self.day = obs['round']
        self.cash = obs['available_yuan']
        self.held = obs['held_fen'] / 100.
        self.receivable = obs['receivable_fen'] / 100.
        self.remitted = obs['remitted_fen'] / 100.
        self.stock = obs['stock']
        self.slots = obs['inspection_slots']
        self.wholesale = tuple(tuple(w) for w in obs['wholesale'])
        self.remit_days = obs['remittance_days']
        self.positions = [obs['channels'][key]['positions'] for key in CHANNELS]
        self.contact_price = [obs['channels'][key]['contact_yuan'] for key in CHANNELS]
        self.peer = [obs['channels'][key]['peer_yuan'] for key in CHANNELS]
        self.reference = []
        self.width = []
        for i in ROWS:
            first, second = self.peer[i]
            w = self.wholesale[i % 2]
            ref = tuple(.64 * max(a, b) + .36 * min(a, b) if max(a, b) else .77 * w[g]
                        for g, (a, b) in enumerate(zip(first, second)))
            self.reference.append(ref)
            self.width.append(tuple(max(27., .054 * ref[g], .34 * abs(first[g] - second[g]),
                                        .028 * w[g]) for g in GRADES))
        panel = obs['receipt'].get('panel')
        self.reach = ([tuple([0] + row[8:11]) for row in panel] if panel else [ZERO_REACH] * 6)
        self.panel = None
        self.plans = None
        self.issued_mix = None

    def relative(self, i, prices):
        return tuple(bound((prices[g] - self.reference[i][g]) / self.width[i][g], -7., 8.)
                     for g in GRADES)


class Lot:
    def __init__(self, opening, row, group, prices):
        self.opening = opening
        self.row = row
        self.group = group
        self.prices = prices
        self.totals = [0] * 13
        self.wholesale_sum = [0.] * 3
        self.inspect_delay = 0
        self.ship_delay = 0
        self.purchase_delay = 0

    def add(self, values, day, wholesale):
        for j, value in enumerate(values):
            self.totals[j] += value
        inspected = sum(values[:3])
        shipped = values[8]
        lag = day - self.opening.day
        self.inspect_delay += inspected * lag
        self.ship_delay += shipped * lag
        self.purchase_delay += values[5] * lag
        if shipped:
            for g in GRADES:
                self.wholesale_sum[g] += shipped * wholesale[g]


def confirm_probability(row, prices, relative, g, h, adjustment=0.):
    if prices[g] == prices[h]:
        return 1.
    if prices[h] > prices[g]:
        return sigmoid(2.65 + .22 * adjustment)
    drop = (prices[g] - prices[h]) / max(55., .23 * prices[g])
    return sigmoid(1.06 + .15 * (row >= 4) + .41 * bound(relative[h], -4., 3.)
                   - .73 * min(3., drop) + adjustment)


def joint_counts(declared, actual, repriced, prices, transition):
    # Infer the declaration to inspection mix from its observed margins.
    matrix = [[declared[g] * transition[g][h] for h in GRADES] for g in GRADES]
    if sum(declared) == 0:
        return matrix
    changed = [(g, h) for g in GRADES for h in GRADES if prices[g] != prices[h]]
    unchanged = [(g, h) for g in GRADES for h in GRADES if prices[g] == prices[h]]
    same = max(0., sum(actual) - repriced)
    for _ in range(5):
        for h in GRADES:
            multiplier = actual[h] / max(1.e-9, sum(matrix[g][h] for g in GRADES))
            for g in GRADES:
                matrix[g][h] *= multiplier
        if changed:
            for cells, target in ((unchanged, same), (changed, repriced)):
                current = sum(matrix[g][h] for g, h in cells)
                multiplier = bound(target / max(1.e-9, current), .16, 5.)
                for g, h in cells:
                    matrix[g][h] *= multiplier
        for g in GRADES:
            multiplier = declared[g] / max(1.e-9, sum(matrix[g]))
            for h in GRADES:
                matrix[g][h] *= multiplier
    return matrix


def exposure_from_positions(got, supply):
    return got / (1. + .28 * got / max(20., supply))


class Market:
    def __init__(self):
        self.days = {}
        self.lots = {}
        self.model = None
        self.last_day = 0
        self.last_action = {}
        self.due = {}

    def read_receipt(self, obs):
        receipt = obs['receipt']
        if not receipt:
            return
        day = receipt['day']
        opening = self.days.get(day)
        if opening is None or opening.panel is not None:
            return
        opening.panel = receipt['panel']
        regular, terminal = 0., 0.
        for i, flow in enumerate(receipt['flow']):
            shipped, gross, tail = flow[8], flow[9], flow[11]
            terminal_gross = gross * .83 * tail / max(1., shipped - .17 * tail)
            regular += gross - terminal_gross
            terminal += terminal_gross
        for due_day, incoming in ((day + opening.remit_days[0], regular), (day + 3, terminal)):
            self.due[due_day] = self.due.get(due_day, 0.) + .985 * incoming
        for values in receipt['lots']:
            booked, row, group = values[:3]
            origin = self.days.get(booked)
            if origin is None or origin.plans is None or not (0 <= row < 6 and 0 <= group < 4):
                continue
            prices = origin.plans[row][2][group]
            if prices is None:
                continue
            key = (booked, row, group)
            if key not in self.lots:
                self.lots[key] = Lot(origin, row, group, prices)
            self.lots[key].add(values[3:], day, opening.wholesale[row % 2])


def initial_action(opening):
    if not opening.cash or not sum(opening.slots):
        return {}, [(0, 0, (None,) * 4, 0)] * 6
    left = min(opening.cash, int(.28 * opening.cash + 1000))
    count = max(1, int((opening.slots[0] + .45 * opening.slots[1] + .15 * opening.slots[2]) / 6))
    action, plans = {}, []
    for i in ROWS:
        w = opening.wholesale[i % 2]
        ref, width = opening.reference[i], opening.width[i]
        prices = make_prices(*(min(.865 * w[g] - INTAKE[i] - 14, ref[g] - .72 * width[g]) for g in GRADES))
        cost = max(prices) + INTAKE[i] + 18
        limit = min(count, left // cost)
        if any(prices) and limit and (i < 4 or sum(opening.slots[1:])):
            action[CHANNELS[i]] = {'direct': encode(prices), 'limit': limit}
            left -= limit * cost
            plans.append((0, 0, (prices, prices, prices, prices), limit))
        else:
            plans.append((0, 0, (None,) * 4, 0))
    return action, plans


# Small regularized regression helpers. A feature's scale is also the prior
# standard deviation of its coefficient. No data is required for a new market.
def solve_system(a, b):
    n = len(a)
    # Eliminate using symmetry. Only the upper triangle is stored and updated.
    for k in range(n):
        row = a[k]
        inv = 1. / max(1.e-8, row[k])
        for j in range(k + 1, n):
            if not row[j]:
                continue
            fac = row[j] * inv
            target = a[j]
            b[j] -= fac * b[k]
            for col in range(j, n):
                target[col] -= fac * row[col]
    for k in reversed(range(n)):
        row = a[k]
        b[k] = (b[k] - sum(row[j] * b[j] for j in range(k + 1, n))) / max(1.e-8, row[k])
    return b


def add_measurement(mat, rhs, indices, weight, target):
    for j, (s, x) in enumerate(indices):
        row = mat[s]
        v = x * weight
        rhs[s] += v * target
        for k in range(j, len(indices)):
            t, y = indices[k]
            row[t] += v * y


def regression(dim, observations):
    mat = [[0.] * dim for _ in range(dim)]
    rhs = [0.] * dim
    for i in range(dim):
        mat[i][i] = 1.
    for x, n, y in observations:
        if n > 0:
            add_measurement(mat, rhs, sorted(x), n, y)
    return solve_system(mat, rhs)


def dot(vec, x):
    return sum(vec[j] * v for j, v in x)


def binomial_fit(dim, samples, limits=None, start=None, iterations=6):
    # Each receipt can be a sum of multiple binomials (unknown allocation of
    # pending appointments to the various quoted prices). Fit their sum.
    if not samples:
        return [0.] * dim
    vec = list(start) if start is not None else [0.] * dim
    for iteration in range(iterations):
        mat = [[0.] * dim for _ in range(dim)]
        rhs = [0.] * dim
        for j in range(dim):
            mat[j][j] = 1.
        for terms, y, weight in samples:
            if not weight:
                continue
            if len(terms) == 1:
                n, base, x = terms[0]
                z = dot(vec, x)
                p = sigmoid(base + z)
                var = n * max(.003, p * (1. - p))
                target = z + bound((min(y, n) - n * p) / max(1.e-8, var), -3.7, 3.7)
                add_measurement(mat, rhs, x, weight * var, target)
            else:
                derivative = {}
                mu, var, linear, total = 0., 0., 0., 0.
                for n, base, x in terms:
                    z = dot(vec, x)
                    p = sigmoid(base + z)
                    v = n * max(.003, p * (1. - p))
                    total += n
                    mu += n * p
                    var += v
                    linear += v * z
                    for j, f in x:
                        derivative[j] = derivative.get(j, 0.) + v * f
                if var < 1.e-7:
                    continue
                target = linear + bound(min(y, total) - mu, -3.7 * var, 3.7 * var)
                add_measurement(mat, rhs, sorted(derivative.items()), weight / var, target)
        new = solve_system(mat, rhs)
        if limits:
            for j, lo, hi in limits:
                new[j] = bound(new[j], lo, hi)
        distance = max(abs(a - b) for a, b in zip(vec, new))
        rate = min(.84, 1.65 / max(distance, .01))
        vec = [a + rate * (b - a) for a, b in zip(vec, new)]
        if distance < .012:
            break
    return vec


class Traffic:
    def __init__(self, market, o):
        self.organic, self.effect = [], []
        self.supply, self.scarcity, self.consent, self.request_cap = [], [], [], []
        self.report_rate = []
        cap = (sum(o.slots) + 1.) / 3.
        pooled_ratio = .91
        pooled_size = 0.
        data = [[] for i in ROWS]
        reach_found = [[0., 0., 0.] for i in ROWS]
        reports = [0.] * 6
        for day, opening in market.days.items():
            if opening.panel is None:
                continue
            weight = .935 ** (o.day - day - 1)
            for i, panel in enumerate(opening.panel):
                got, leads, consent, checked = panel[:4]
                offered = opening.plans[i][0] // max(1, opening.contact_price[i])
                supply = opening.positions[i]
                x = exposure_from_positions(got, supply)
                data[i].append((weight, x, leads, consent, got, supply, offered))
                reports[i] += checked
                for k in GRADES:
                    reach_found[i][k] += panel[8 + k]
        centered = []
        for obs in data:
            size = max(.1, sum(row[0] for row in obs))
            mx = sum(row[0] * row[1] for row in obs) / size
            my = sum(row[0] * row[2] for row in obs) / size
            xx = sum(w * (x - mx) ** 2 for w, x, y, *_ in obs)
            xy = sum(w * (x - mx) * (y - my) for w, x, y, *_ in obs)
            noise = max(7., .11 * my, sqrt(my))
            centered.append((mx, my, xx, xy, noise))
            pooled_size += xx / noise ** 2
        pooled_ratio = bound((.91 * 18 + sum(xy / sd ** 2 for _, _, _, xy, sd in centered))
                             / (18 + pooled_size), .20, 2.)
        for i, obs in enumerate(data):
            mx, my, xx, xy, noise = centered[i]
            effect = bound((pooled_ratio * 38 * noise ** 2 + xy) / (xx + 38 * noise ** 2), .15, 2.)
            organic = max(0., my - mx * effect)
            if not obs:
                organic = max(12., min(.26 * o.positions[i] + .12 * cap, .69 * cap))
            else:
                if mx > 0:
                    effect = min(effect, .98 * my / mx)
                fast = [(w ** 4, max(0., y - x * effect)) for w, x, y, *_ in obs]
                organic = .60 * organic + .4 * sum(w * y for w, y in fast) / sum(w for w, y in fast)
            self.organic.append(organic)
            self.effect.append(effect)
            self.consent.append((26. + sum(w * c for w, x, y, c, *_ in obs)) /
                                (48. + sum(w * y for w, x, y, c, *_ in obs)))
            rates = []
            for k, prior in enumerate((.34, .135, .12)):
                overall = (120 * prior + sum(row[k] for row in reach_found)) / (120 + sum(reports))
                rates.append((80. * overall + reach_found[i][k]) / (80. + reports[i]))
            self.report_rate.append(rates)
            # Estimate how much of the shared pool we will actually get.
            scarcity, size = .82 * .89, .82
            high = []
            normal = []
            for w, _, _, _, got, supply, requested in obs:
                if requested >= 2 and supply > 0:
                    share, purchase = got / supply, requested / supply
                    if purchase > 1.18:
                        high.append((w, share, purchase))
                        continue
                    if got + .5 < requested:
                        estimate = min(4., requested / max(.5, got) - purchase)
                    else:
                        estimate = max(.0, min(.48, .95 - purchase))
                    importance = w * min(1., requested / max(1., .18 * supply))
                    scarcity += importance * estimate
                    size += importance
                    if purchase >= .83:
                        normal.append((w, share))
            scarcity /= size
            reference = (sum(w * x for w, x in normal) + .72 / (1. + scarcity)) / (.72 + sum(w for w, _ in normal))
            request_cap = 1.
            if o.day >= 3 and (normal or high or o.day >= 5):
                request_cap = 2.35
                if high:
                    gains, factor, evidence = 0., 0., 0.
                    for w, share, purchase in high:
                        expected = purchase / (purchase + scarcity)
                        gains += w * (share - reference)
                        factor += w * max(.04, expected - reference)
                        evidence += w
                    response = gains / max(.04, factor)
                    if response <= .24 and evidence > .88:
                        request_cap = 1.
                    elif response > .55:
                        request_cap = 3.8 if evidence <= 2.2 else 5.
                        # Partial pooling of observed dilution at higher volumes.
                        scarcity = (.87 * scarcity + sum(w * min(4., purchase * (1. - share) /
                                    max(share, .03)) for w, share, purchase in high)) / (.87 + evidence)
            self.request_cap.append(request_cap)
            self.scarcity.append(scarcity)
            self.supply.append(o.positions[i] * request_cap / (request_cap + scarcity))

    def paid_reach(self, o, i, n):
        return exposure_from_positions(n, o.positions[i]) * self.effect[i]

    def budget(self, o, i, n):
        if n <= .1:
            return 0
        request = max(n, n * self.scarcity[i] / max(.02, 1. - n / max(1, o.positions[i])))
        return min(round(self.request_cap[i] * o.positions[i]), round(request)) * o.contact_price[i]


class Demand:
    dim = 45
    def __init__(self, market, o, traffic):
        self.samples, self.known = [], [0.] * 6
        self.pivot = []
        for i in ROWS:
            first = next(iter(market.days.values()))
            self.pivot.append([first.reference[i][g] / max(1., first.wholesale[i % 2][g]) for g in GRADES])
        for d, opening in market.days.items():
            if opening.panel is None:
                continue
            for i, panel in enumerate(opening.panel):
                all_apps, accepted = sum(panel[11:15]), panel[11]
                all_apps = max(panel[4], all_apps)
                reach = (max(0, panel[1] - panel[3]),) + opening.reach[i][1:]
                paid = min(1., traffic.paid_reach(opening, i, panel[0]) / max(1, panel[1]))
                quotes = opening.plans[i][2]
                terms, counts, confidence = [], [], 1.
                contacts, inspected = 0, 0
                for k, prices in enumerate(quotes):
                    if prices is None or not reach[k]:
                        continue
                    lot = market.lots.get((d, i, k))
                    if lot:
                        n = sum(lot.totals[:3])
                        mix = opening.issued_mix[i][k]
                        split, acc = grade_counts(n, prices, lot.totals[12], mix)
                        confidence = min(confidence, acc)
                        inspected += n
                    else:
                        split = ZERO_REACH
                    contacts += reach[k]
                    z = opening.relative(i, prices)
                    for g in GRADES:
                        base, x = self.features(opening, i, k, g, z, paid if k == 0 else 0.)
                        terms.append((reach[k] * self.maximum(k, g), base, x))
                        counts.append(split[g])
                if not terms or not contacts:
                    continue
                weight = .952 ** (o.day - d - 1) / (1 + contacts / 530.)
                self.known[i] += weight * contacts
                if accepted > 0 and inspected > 0 and confidence:
                    portion = min(.97, confidence * (min(accepted, inspected) / max(all_apps, 1)) ** .55)
                    if inspected < accepted:
                        portion *= .72
                    for count, term in zip(counts, terms):
                        self.samples.append(([term], count * all_apps / inspected, portion * weight))
                else:
                    portion = 0.
                self.samples.append((terms, all_apps, (1 - portion) * weight))
        limits = [(1, -1.28, 2.75), (2, -.85, 2.85), (3, -1.25, 2.7),
                  (4, -1.3, 2.7), (5, -1.85, 2.2), (6, -2., 1.7), (7, -1.5, 2.4)]
        old = market.model
        self.coef = binomial_fit(self.dim, self.samples, limits, old.demand.coef if old else None,
                                 iterations=4 if old and o.day > 4 else 6)
        self.paid_coef = bound(-.10 + .51 * self.coef[8], -1.65, 1.3)

    @staticmethod
    def maximum(k, g):
        return 1.23 * DECLARED_PRIOR[k][g] + .023

    def features(self, opening, i, k, g, z, paid):
        zg = z[g]
        relmarket = (opening.reference[i][g] - self.pivot[i][g] * opening.wholesale[i % 2][g])
        relmarket = bound(relmarket / opening.width[i][g], -3., 3.)
        base = (-1.43 + GROUP_SHIFT[k] + .71 * zg + .135 * z[2] + .06 * z[0] + .045 * z[1]
                + .18 * relmarket - .10 * paid)
        x = [(0, 1.05), (1, .42 * zg), (2, .195 * z[2]), (3, .12 * z[0]), (4, .11 * z[1]),
             (5, .245 * min(0., zg + .85)), (6, .18 * max(0., zg - .55)),
             (7, .23 * relmarket), (8, .51 * paid), (9 + i, .61), (15 + g, .49),
             (18 + i % 2 * 3 + g, .26), (24 + i, .14 * zg), (30 + g, .13 * zg)]
        if k:
            x += [(32 + k, .62), (36 + (k - 1) * 3 + g, .31)]
        return base, [(j, v) for j, v in x if v]

    def params(self, o, i, k):
        coef = self.coef
        slopes = (.06 + .12 * coef[3], .045 + .11 * coef[4], .135 + .195 * coef[2])
        offset, own, low, high = [], [], [], []
        for g in GRADES:
            base, feat = self.features(o, i, k, g, (0., 0., 0.), 0.)
            offset.append(bound(base + dot(coef, feat), -6.8, 3.8))
            own.append(bound(.71 + .42 * coef[1] + .14 * coef[24 + i] + .13 * coef[30 + g], .17, 2.65))
            low.append(max(.095, own[-1] + .245 * coef[5]))
            high.append(max(.12, own[-1] + .18 * coef[6]))
        return offset, slopes, own, low, high


def log_odds(p):
    p = bound(p, .0001, .9999)
    return log(p / (1. - p))


def forecast_wholesale(market, o):
    history = list(market.days.values())[-10:]
    levels = [[log(max(1, x)) for row in day.wholesale for x in row] for day in history]
    changes = [[b - a for a, b in zip(left, right)] for left, right in zip(levels, levels[1:])]
    power, covariance = .0049, 0.
    for left, right in zip(changes, changes[1:]):
        power += sum(a * a for a in left) / 6
        covariance += sum(a * b for a, b in zip(left, right)) / 6
    momentum = bound(1.35 * covariance / power, -.32, .63)
    weights = [.79 ** (len(levels) - j - 1) for j in range(len(levels))]
    forecasts = []
    for i in ROWS:
        row, delay = [], (1.16 if i >= 4 else 1.)
        for g in GRADES:
            j = i % 2 * 3 + g
            current = levels[-1][j]
            mean = sum(w * v[j] for w, v in zip(weights, levels)) / sum(weights)
            move = (changes[-1][j] if changes else 0.)
            drift = 0.
            if changes:
                drift = sum(bound(v[j], -.048, .048) for v in changes) / (4. + len(changes))
            correction = bound(delay * (.061 * (mean - current) + .98 * drift + momentum * move), -.079, .049)
            row.append(o.wholesale[i % 2][g] * exp(correction))
        forecasts.append(tuple(row))
    return forecasts


def confirm_features(i, k, prices, relative, g, h):
    downward = prices[g] > prices[h]
    drop = min(2.6, abs(prices[g] - prices[h]) / max(55., .23 * prices[g]))
    base = log_odds(confirm_probability(i, prices, relative, g, h))
    x = [(0, .80), (1, .55 * downward), (2, .24 * relative[h] * downward),
         (3, .45 * drop * downward), (4 + i // 2, .42), (7 + i % 2, .30),
         (9 + k, .44), (13 + h, .30)]
    return base, [(j, v) for j, v in x if v]


def sale_event_features(i, k, g, z):
    return [(0, .93), (1 + i // 2, .48), (4 + i % 2, .47), (6 + k, .62),
            (10 + g, .49), (13, .20 * z[g])]


def regular_value_features(i, k, weights, regular, marked):
    return [(0, .074 * regular), (1 + i % 2, .047 * regular),
            (3 + i // 2, .030 * regular), (6 + k, .030 * regular),
            (10, .050 * regular * weights[0]), (11, .050 * regular * weights[1]),
            (12, .050 * regular * weights[2]), (13, -.14 * marked)]


def marked_tail(marked, tail):
    both = marked * tail
    return both + .28 * (min(marked, tail) - both)


class Outcomes:
    def __init__(self, market, o):
        previous = market.model.outcomes if market.model else None
        pool = [[[60. * v for v in row] for row in group] for group in TRANSITION_PRIOR]
        local = [[[[0.] * 3 for g in GRADES] for k in GROUPS] for i in ROWS]
        confirm_samples, defect_samples, tail_samples, value_samples = [], [], [], []
        inspect_sum = [200. * (2.14 if i >= 4 else 1.13) for i in ROWS]
        inspect_count = [200.] * 6
        ship_sum, ship_count = 420. * 1.62, 420.
        self.sample_size = [0.] * 6
        self.shipped = [0.] * 6
        for lot in market.lots.values():
            origin, i, k, prices = lot.opening, lot.row, lot.group, lot.prices
            v = lot.totals
            n, acquired, shipped = sum(v[:3]), v[5], v[8]
            age = o.day - origin.day
            weight = .968 ** max(0, age - 3)
            self.sample_size[i] += weight * n
            if n == 0:
                continue
            inspect_count[i] += weight * n
            inspect_sum[i] += weight * lot.inspect_delay
            declarations, confidence = grade_counts(n, prices, v[12], origin.issued_mix[i][k])
            transition = previous.transition[i][k] if previous else TRANSITION_PRIOR[k]
            matrix = joint_counts(declarations, v[:3], v[3], prices, transition)
            use = weight * (.16 + .84 * confidence)
            for g in GRADES:
                for h in GRADES:
                    contribution = use * matrix[g][h]
                    pool[k][g][h] += contribution
                    local[i][k][g][h] += contribution
            z = origin.relative(i, prices)
            if v[3] and acquired + v[4] == n:
                terms = []
                scale = v[3] / max(1.e-6, sum(matrix[g][h] for g in GRADES for h in GRADES
                                               if prices[g] != prices[h]))
                for g in GRADES:
                    for h in GRADES:
                        if prices[g] != prices[h] and matrix[g][h] >= .001:
                            base, x = confirm_features(i, k, prices, z, g, h)
                            terms.append((matrix[g][h] * scale, base, x))
                if terms:
                    confirm_samples.append((terms, bound(v[3] - v[4], 0, v[3]),
                                            weight * (.48 + .52 * confidence) / (1. + n / 550.)))
            if not shipped or not acquired:
                continue
            self.shipped[i] += weight * shipped
            expected = [0.] * 3
            for g in GRADES:
                for h in GRADES:
                    p = confirm_probability(i, prices, z, g, h) if previous is None else previous.confirm(i, k, prices, z, g, h)
                    expected[h] += matrix[g][h] * p
            distribution = normalized([x + .01 for x in expected])
            if acquired == n:
                actual_purchases, sale_conf = v[:3], 1.
            else:
                actual_purchases, sale_conf = grade_counts(acquired, prices, v[6], distribution, v[:3])
            shares = normalized([x + 1.e-9 for x in actual_purchases])
            actual = [shares[g] * lot.wholesale_sum[g] / shipped for g in GRADES]
            reference = sum(actual)
            if reference <= 0:
                continue
            marked = bound(v[10] / shipped, 0., 1.)
            tail = bound(v[11] / shipped, 0., 1.)
            wt = weight * (.61 + .39 * sale_conf) / (1. + shipped / 450.)
            if acquired + v[4] != n or shipped < acquired:
                wt *= .12 + .48 * (shipped / acquired) ** 3
            defect_terms, tail_terms = [], []
            for g in GRADES:
                x = sale_event_features(i, k, g, z)
                defect_terms.append((shipped * shares[g], self.defect_base(k, g), x))
                tail_terms.append((shipped * shares[g], self.tail_base(k, g), x))
            defect_samples.append((defect_terms, v[10], wt))
            if shipped == acquired and acquired + v[4] == n and age >= 5:
                tail_samples.append((tail_terms, v[11], wt))
                if age >= 6:
                    difference = (lot.ship_delay - lot.purchase_delay) / shipped
                    ship_sum += weight * shipped * bound(difference, 1., 3.)
                    ship_count += weight * shipped
            joint = marked_tail(marked, tail)
            standard = 1. - tail
            regular_marked = marked - joint
            base_ratio = .988 * standard - .175 * regular_marked + .85 * tail - .20 * joint
            feats = regular_value_features(i, k, tuple(x / reference for x in actual), standard, regular_marked)
            value_samples.append((feats, wt * shipped, bound(v[9] / (reference * shipped) - base_ratio, -.38, .32)))
        self.transition = []
        for i in ROWS:
            groups = []
            for k in GROUPS:
                rows = []
                for g in GRADES:
                    prior = normalized(pool[k][g])
                    shrink = 100. if k == 0 else 69.
                    rows.append(normalized([shrink * prior[h] + local[i][k][g][h] for h in GRADES]))
                groups.append(rows)
            self.transition.append(groups)
        self.confirm_coef = binomial_fit(16, confirm_samples,
                                         start=previous.confirm_coef if previous else None, iterations=4)
        self.defect_coef = binomial_fit(14, defect_samples,
                                        start=previous.defect_coef if previous else None, iterations=4)
        self.tail_coef = binomial_fit(14, tail_samples,
                                      start=previous.tail_coef if previous else None, iterations=4)
        self.value_coef = regression(14, value_samples)
        self.inspect = [a / b for a, b in zip(inspect_sum, inspect_count)]
        self.ship = ship_sum / ship_count
        self.wholesale = forecast_wholesale(market, o)
        self.remit = .60 * (sum(o.remit_days) / 3.) + .40 * 2.5
        self.sale_parameters = [[self.parameters(i, k) for k in GROUPS] for i in ROWS]

    @staticmethod
    def defect_base(k, g):
        return log_odds(DEFECT_PRIOR[k]) + (-.29, .02, .37)[g]

    @staticmethod
    def tail_base(k, g):
        return log_odds(TAIL_PRIOR[k]) + (-.18, .0, .30)[g]

    def confirm(self, i, k, prices, z, g, h):
        if prices[g] == prices[h]:
            return 1.
        base, x = confirm_features(i, k, prices, z, g, h)
        return sigmoid(base + dot(self.confirm_coef, x))

    def parameters(self, i, k):
        grade_parameters = []
        for g in GRADES:
            grade_weight = tuple(float(j == g) for j in GRADES)
            x = sale_event_features(i, k, g, (0., 0., 0.))
            defect = self.defect_base(k, g) + dot(self.defect_coef, x)
            tail = self.tail_base(k, g) + dot(self.tail_coef, x)
            clean_value = bound(.988 + dot(self.value_coef, regular_value_features(i, k, grade_weight, 1., 0.)), .54, 1.35)
            discount = bound(.175 + .14 * self.value_coef[13], .025, .62)
            grade_parameters.append((defect, tail, clean_value, discount))
        return grade_parameters

    def realization(self, i, k, z):
        sale = []
        defect_slope = .20 * self.defect_coef[13]
        tail_slope = .20 * self.tail_coef[13]
        for g, (defect, tail, clean_value, discount) in enumerate(self.sale_parameters[i][k]):
            marked = sigmoid(defect + defect_slope * z[g])
            fallback = sigmoid(tail + tail_slope * z[g])
            joint = marked_tail(marked, fallback)
            ratio = (1. - fallback) * clean_value - (marked - joint) * discount + .85 * fallback - .20 * joint
            sale.append(.985 * self.wholesale[i][g] * ratio)
        return tuple(sale)


# Directions for deliberately varying the advertised amounts independently.
# Keeping the same table for a whole cohort lets us track its full economics.
EXPERIMENT = (
    (.18, .33, -.94), (-.26, -.33, 1.07), (-.85, .27, .33),
    (-.12, -.95, -.49), (.49, -.19, .35), (-.83, -.92, .68),
    (.16, .18, .79), (-.57, .43, -.41), (.43, -.73, -.06),
    (-.08, -.04, -1.24), (-1.17, -.66, 1.22), (-.49, -.55, -.38),
)


class Quote:
    __slots__ = ('prices', 'shares', 'rate', 'paid_rate', 'gain', 'freeze', 'capital',
                 'unit', 'cost_rate', 'value', 'safe', 'quality', 'accepted')

    def __init__(self, prices, shares, rate, paid_rate, gain, freeze, capital, safe, accepted):
        self.prices = prices
        self.shares = shares
        self.rate = rate
        self.paid_rate = paid_rate
        self.gain = gain
        self.freeze = freeze
        self.capital = capital
        self.safe = safe
        self.accepted = accepted
        self.unit = freeze
        self.cost_rate = rate * freeze
        self.value = rate * safe
        self.quality = 1.


class TableSearch:
    def __init__(self, model, i, k):
        self.model = model
        self.o, self.i, self.k = model.o, i, k
        self.ref = self.o.reference[i]
        self.width = self.o.width[i]
        self.od = model.outcomes
        self.trans = self.od.transition[i][k]
        self.params = model.demand.params(self.o, i, k)
        self.maximum = tuple(model.demand.maximum(k, g) for g in GRADES)
        self.amount = self.od.realization(i, k, (0., 0., 0.))
        self.paid_effect = model.demand.paid_coef if k == 0 else 0.
        coef = self.od.confirm_coef
        self.down = [1.06 + .15 * (i >= 4) + .80 * coef[0] + .55 * coef[1] + .42 * coef[4 + i // 2]
                     + .30 * coef[7 + i % 2] + .44 * coef[9 + k] + .30 * coef[13 + h] for h in GRADES]
        self.up = [sigmoid(l + 2.65 - 1.06 - .15 * (i >= 4) - .55 * coef[1]) for l in self.down]
        self.drop_coef = bound(-.73 + .45 * coef[3], -2., .05)
        self.pay_coef = bound(.41 + .24 * coef[2], .0, 1.2)
        self.intake = INTAKE[i]
        self.delay = self.od.inspect[i]
        self.tail_days = max(1., self.od.ship + self.od.remit - 1.)
        self.uncertainty = .003 + .020 / sqrt(1. + self.od.shipped[i] / 85. + sum(self.od.shipped) / 420.)
        self.learning = 1. / sqrt(1. + model.demand.known[i] / 200.)
        # Before resale receipts arrive, reserve more margin where the two
        # competitors are close to or above the downstream price.
        relative = sum(self.ref) / max(1., sum(self.od.wholesale[i]))
        initial = bound(.016 + .32 * (relative - .76), .0075, .045)
        self.uncertainty += initial / (1. + self.od.shipped[i] / 50. + sum(self.od.shipped) / 210.)
        self.phase = self.o.day
        self.experiment = None
        self.strength = 0.
        if k == 0:
            d = self.o.day
            self.experiment = EXPERIMENT[(i + (d - 1) * 5) % len(EXPERIMENT)]
            self.strength = (.28, .21, .136, .10, .056, .032, .016, .014)[d - 1] if d <= 8 else .0
            if d > 8 and d <= 19 and (i + d) % 4 == 1:
                self.strength = .023

    def projection(self, prices):
        i, k, intake = self.i, self.k, self.intake
        if max(prices) + intake + 18 > self.o.cash:
            return None
        z = tuple(max(-7., min(8., (prices[g] - self.ref[g]) / self.width[g])) for g in GRADES)
        offset, slopes, own, low, high = self.params
        common = 0.
        for g in GRADES:
            common += max(-.05, slopes[g]) * z[g]
        common = bound(common, -3.3, 3.3)
        apps, paid = [], 0.
        for g in GRADES:
            zg = z[g]
            logit = offset[g] + common + own[g] * zg
            if zg < -.85:
                logit += (low[g] - own[g]) * (zg + .85)
            elif zg > .55:
                logit += (high[g] - own[g]) * (zg - .55)
            p = self.maximum[g] * sigmoid(logit)
            apps.append(max(.000001, p))
            paid += self.maximum[g] * sigmoid(logit + self.paid_effect)
        n = sum(apps)
        shares = (apps[0] / n, apps[1] / n, apps[2] / n)
        sold = self.od.realization(i, k, z)
        freeze = max(prices) + intake + 18
        surplus = tuple(sold[g] - prices[g] - 14 for g in GRADES)
        gain, accepted, bill, extra_days, resale = -intake, 0., intake, 0., 0.
        for g in GRADES:
            for h in GRADES:
                p = self.trans[g][h] * shares[g]
                if prices[g] == prices[h]:
                    final = p
                elif prices[h] > prices[g]:
                    final = self.up[h] * p
                    extra_days += p * max(18, prices[h] + 14)
                else:
                    drop = min(2.65, (prices[g] - prices[h]) / max(55., .23 * prices[g]))
                    final = p * sigmoid(self.down[h] + self.pay_coef * max(-4., min(3., z[h]))
                                        + self.drop_coef * drop)
                    extra_days += p * max(18, prices[h] + 14)
                gain += final * surplus[h] - (p - final) * 18.
                bill += final * (prices[h] + 14) + (p - final) * 18.
                accepted += final
                resale += final * sold[h]
        capital = (freeze * (self.delay + 1.) + bill * self.tail_days + extra_days) / 5.32
        # A price with no recent comparables gets a small uncertainty reserve.
        extreme = max(0., abs(z[0]) - 1.52) ** 2 + max(0., abs(z[1]) - 1.68) ** 2
        extreme += .42 * max(0., abs(z[2]) - 2.08) ** 2
        extreme += .51 * max(0., abs(z[0] - z[1]) - 1.37) ** 2
        extreme += .18 * max(0., abs(z[2] - .5 * (z[0] + z[1])) - 2.2) ** 2
        safety = self.uncertainty * resale + .65 + (.0022 + .008 * self.learning) * resale * min(4., extreme)
        safe = gain - safety
        if safe <= 0.:
            return None
        # Limit the incentive to take a loss on a single inspected grade.
        if min(surplus) < -10:
            safe += min(surplus) * (.24 + .4 * self.learning)
            if safe <= 0.:
                return None
        rate, paid_rate = min(.965, n), min(.965, paid)
        q = Quote(prices, shares, rate, paid_rate, gain, freeze, capital, safe, accepted)
        mix = self.model.cash_mix
        q.unit = mix * freeze + (1. - mix) * capital
        q.cost_rate = rate * q.unit
        if self.strength:
            target = self.experiment
            if self.phase <= 4:
                offset = (.56, .45, .32, .21)[self.phase - 1]
                target = tuple(t - offset * u for t, u in zip(target, (1., .92, .51)))
            distance = (.43 * (z[0] - target[0]) ** 2 + .34 * (z[1] - target[1]) ** 2
                        + .23 * (z[2] - target[2]) ** 2)
            q.quality = exp(-self.strength * min(6., distance))
            q.value = q.safe * rate * q.quality
        return q

    def grid(self, small=False):
        # Try a denser grid in the neighborhood of the competitors, but also
        # consider a strong guarantee and concessions on separate grades.
        if small:
            levels = (-1.27, -.43, .28, 1.13)
            floor = (-1.28, -.25, .74, 2.0)
        elif self.k:
            levels = (-1.76, -.97, -.39, .11, .69, 1.42)
            floor = (-1.83, -.91, -.12, .67, 1.50, 2.6)
        else:
            levels = (-5.45, -4.10, -3.18, -2.38, -1.63, -1.07, -.62, -.23, .13, .50, .93, 1.52, 2.28)
            floor = (-4.62, -3.48, -2.56, -1.73, -1.08, -.59, -.13, .30, .74, 1.22, 1.90, 2.79, 4., 5.22)
        floor_response = self.params[1][2]
        supported_floor = bound((floor_response - .17) / .43, 0., 1.) if not self.k else 0.
        choices = []
        for g in GRADES:
            w = self.width[g]
            ceiling = (1.025 + .205 * supported_floor) if g == 2 else .993
            upper = self.amount[g] * ceiling - (8 if g == 2 else self.intake * .57 + 18)
            lower = max(1., min(.53 * self.ref[g], upper - 4.5 * w))
            possible = [self.ref[g] + z * w for z in (floor if g == 2 else levels)]
            if self.ref[g] - 1.95 * w > upper:
                possible += [upper - w, upper - .37 * w]
            if self.ref[g] + 1.4 * w < upper:
                possible.append(self.ref[g] + (3.08 if g < 2 else 5.25) * w)
            if self.strength >= .1:
                possible.append(self.ref[g] + self.experiment[g] * w)
            choices.append(sorted({max(1, round(bound(p, lower, upper))) for p in possible}))
        out = []
        for a in choices[0]:
            za = (a - self.ref[0]) / self.width[0]
            for b in choices[1]:
                zb = (b - self.ref[1]) / self.width[1]
                if abs(za - zb) > 2.65 and max(za, zb) > -1.4:
                    continue
                for c in choices[2]:
                    if c > min(a, b):
                        continue
                    zc = (c - self.ref[2]) / self.width[2]
                    if zc > 2.35 and za + zb < -3.6 and supported_floor < .15:
                        continue
                    if zc < -3.1 and min(za, zb) > .3:
                        continue
                    prices = make_prices(a, b, c)
                    q = self.projection(prices)
                    if q is not None:
                        out.append(q)
        if not out:
            q = self.projection(make_prices(*(option[0] for option in choices)))
            if q is not None:
                out.append(q)
        return out


class Resources:
    def __init__(self, market, o):
        cash, day = o.cash, o.day
        left = 29 - day
        stock = sum(o.stock[i] * (.385 * o.wholesale[i % 2][0] + .31 * o.wholesale[i % 2][1]
                                  + .14 * o.wholesale[i % 2][2]) for i in ROWS)
        assets = cash + o.held + stock + o.receivable
        nominal = assets / 5.32
        near_due = max(0, market.due.get(day + 1, 0.))
        next_due = max(0, market.due.get(day + 2, 0.))
        daily = nominal * (1.08 if day <= 2 else 1.02)
        if left <= 5:
            daily = max(daily, cash / max(1., min(3.05, left)))
        # Keep a buffer for tomorrow if few earlier purchases have yet shipped.
        one = (cash + near_due + .11 * o.held) * .59 if left >= 2 else cash
        two = (cash + near_due + next_due + .24 * o.held + .27 * stock) * .413 if left >= 3 else cash
        ceiling = min(cash, max(min(cash, .57 * nominal), min(one, two)))
        if left == 1:
            daily, ceiling = cash, cash
        elif left <= 4:
            later = near_due + .13 * o.held
            if left > 2:
                later += next_due + .12 * o.held + .23 * stock
            daily = max(daily, .985 * (cash + later) / min(left, 3.35))
        self.cash_mix = bound(.06 + 1.35 * max(0., 1.64 - cash / max(nominal, 1.)) +
                              max(0., 4 - left) * .32, .06, 1.)
        if left == 1:
            self.cash_mix = 1.
        self.cash_goal = min(ceiling, daily)
        self.cash = cash
        self.assets = assets
        tomorrow, second, third = o.slots
        typical = (third + max(second, .67 * third) + max(tomorrow, .73 * third)) / 2.7
        base = max(.85 * typical + .235 * tomorrow, tomorrow + .12 * second)
        if left <= 4:
            base = max(base, tomorrow + (second + third) / left)
        self.slots = min(sum(o.slots), max(0., base))
        self.mail_slots = second + third
        self.all_slots = sum(o.slots)
        self.left = left


class Allocation:
    def __init__(self, i, direct, reports, expected, organic, promoted, paid_leads, grade_profit, spend, volume):
        self.row = i
        self.direct = direct
        self.reports = reports
        self.organic = organic
        self.expected = expected
        self.promoted = promoted
        self.paid_leads = paid_leads
        self.spend = spend
        self.grade_profit = grade_profit
        self.volume = volume
        self.checked = 0
        self.limit = 0
        self.budget = 0

    def compute(self, promo_cost):
        q = self.direct
        total = self.organic + self.paid_leads
        if total > 0 and q:
            weight = max(0., 1. - self.checked / total)
            applications = (q.rate * self.organic + q.paid_rate * self.paid_leads) * weight
        else:
            applications = 0.
        parts = (applications,) + tuple(self.volume)
        quotes = (q,) + tuple(self.reports)
        self.bookings = sum(parts)
        self.freeze = sum(part * opt.freeze for part, opt in zip(parts, quotes) if opt)
        self.strain = sum(part * opt.unit for part, opt in zip(parts, quotes) if opt)
        self.gain = sum(part * opt.gain for part, opt in zip(parts, quotes) if opt)
        self.spend = self.promoted * promo_cost + self.checked * 9.
        self.profit = self.gain - self.spend


def best_entry(grid, capital_price, slot_price):
    best, score = None, .0
    for q in grid:
        value = (q.safe - slot_price - capital_price * q.unit) * q.rate * q.quality
        if value > score:
            best, score = q, value
    return best, score


class Model:
    def __init__(self, market, o):
        self.o = o
        self.traffic = Traffic(market, o)
        self.demand = Demand(market, o, self.traffic)
        self.outcomes = Outcomes(market, o)
        self.resource = Resources(market, o)
        self.cash_mix = self.resource.cash_mix
        self.direct = []
        self.reports = []
        for i in ROWS:
            if o.cash <= INTAKE[i] + 18 or (i < 4 and not self.resource.all_slots) or (i >= 4 and not self.resource.mail_slots):
                self.direct.append([])
                self.reports.append([[], [], []])
                continue
            self.direct.append(TableSearch(self, i, 0).grid())
            reports = []
            for k in range(1, 4):
                reachable = o.reach[i][k]
                possible = o.day < 28 and self.traffic.consent[i] * self.traffic.organic[i] >= 2.
                if reachable > 0 or possible:
                    small = reachable < 8
                    reports.append(TableSearch(self, i, k).grid(small))
                else:
                    reports.append([])
            self.reports.append(reports)
        self.capital_price, self.slot_price = 0., 0.

    def best_direct(self, i, cap, slot):
        o, t = self.o, self.traffic
        organic = max(.01, t.organic[i])
        supply = o.positions[i]
        cost = o.contact_price[i]
        marginal_cost = cost * (1.105 + .095 / sqrt(1. + o.day / 4.)) * (1. + cap)
        effect = t.effect[i]
        maximum = t.supply[i] if cost and supply else 0.
        saturation = .28 / max(1, supply)
        stop = (1. + saturation * maximum) ** 2
        early_control = (o.day == 1 and i in (1, 2, 4)) or (o.day == 2 and i in (0, 3, 5))
        later_control = 4 < o.day < 17 and (o.day + i * 3) % 13 == 0
        best, best_score = None, 0.
        direct_value, promoted, reach = 0., 0., 0.
        for q in self.direct[i]:
            margin = q.safe - slot - cap * q.unit
            if margin <= 0.:
                continue
            free_value = q.rate * margin
            count, leads, extra = 0., 0., 0.
            if maximum:
                earned = q.paid_rate * effect * margin
                if earned > marginal_cost:
                    ratio = earned / marginal_cost
                    if not early_control or ratio > 2.65:
                        count = maximum if ratio >= stop else (sqrt(ratio) - 1.) / saturation
                        if early_control:
                            count *= .18
                        if o.day == 1:
                            count *= .77
                        if later_control and ratio < 1.7:
                            count *= .28
                        leads = count * effect / (1. + saturation * count)
                        extra = q.paid_rate * leads * margin - count * marginal_cost
            score = (free_value * organic + extra) * q.quality
            if score > best_score:
                best, best_score = q, score
                direct_value = free_value
                promoted, reach = count, leads
        return best, direct_value, promoted, reach

    def allocate(self, cap, slot, include_checks=False):
        o, t = self.o, self.traffic
        decisions = []
        check_choices = []
        for i in ROWS:
            best, profit, promoted, reach = self.best_direct(i, cap, slot)
            reports, values, volume = [], [], []
            for g in GRADES:
                available = o.reach[i][g + 1]
                if available or include_checks:
                    report, value = best_entry(self.reports[i][g], cap, slot)
                else:
                    report, value = None, 0.
                reports.append(report)
                values.append(value)
                volume.append(available * report.rate if report else 0.)
            organic = t.organic[i]
            plan = Allocation(i, best, reports, organic + reach, organic, promoted, reach, values, 0., volume)
            if include_checks and o.day < 28:
                check_value = sum(t.report_rate[i][g] * v for g, v in enumerate(values))
                eligible = min(600., plan.expected * t.consent[i])
                added_value = check_value - profit - 9. * (1. + cap)
                if added_value > 1.2 + .05 * check_value and eligible >= 1:
                    check_choices.append((added_value, i, eligible))
                elif (o.day in (2, 3, 5) and (i, o.day) in ((1, 2), (4, 3), (3, 5)) and
                      added_value >= -18. and check_value >= 4. and eligible >= 6 and self.resource.cash_goal > 80000):
                    check_choices.append((added_value, i, min(85., .63 * eligible)))
            decisions.append(plan)
        checks = 600
        for delta, i, qty in sorted(check_choices, reverse=True):
            decisions[i].checked = min(checks, int(qty + .5))
            checks -= decisions[i].checked
        for i, p in enumerate(decisions):
            p.compute(o.contact_price[i])
        return decisions

    def usage(self, plans):
        goal, s = self.resource.cash_goal, self.resource.slots
        cost = sum(p.strain + p.spend for p in plans)
        frozen = sum(p.freeze + p.spend for p in plans)
        slots = sum(p.bookings for p in plans)
        cash_usage = max(cost / max(1., goal), frozen / max(1., self.o.cash))
        slots_usage = slots / max(1., s)
        return cash_usage, slots_usage

    def solve(self):
        free = self.allocate(0., 0.)
        ur, us = self.usage(free)
        if max(ur, us) <= 1.01:
            return self.allocate(0., 0., True)
        average = sum(p.strain for p in free) / max(1., sum(p.bookings for p in free))
        average = max(100., average)
        mix = 1. if ur >= us else 0.
        best_score, best = float('-inf'), (.0, .0)
        for _ in range(3):
            lo, hi = 0., .45
            for j in range(12):
                price = (lo + hi) * .5
                cap, slot = mix * price, (1. - mix) * average * price
                plans = self.allocate(cap, slot)
                money, seats = self.usage(plans)
                crit = max(money, seats)
                if crit < 1.:
                    hi = price
                else:
                    lo = price
                score = sum(p.profit for p in plans) / max(1., crit)
                score *= 1. - .19 * min(1., abs(1. - crit))
                if score > best_score:
                    best_score, best = score, (cap, slot)
            if money - seats > .025 and mix < 1.:
                mix += .52 * (1. - mix)
            elif seats - money > .025 and mix > .0:
                mix *= .48
            else:
                break
        self.capital_price, self.slot_price = best
        return self.allocate(*best, True)

    def format(self, plans):
        o, t, r = self.o, self.traffic, self.resource
        remaining = int(min(o.cash, .125 * r.assets + .05 * o.cash))
        auth = min(remaining, int(.50 * o.cash))
        if o.cash < 90000:
            # Do not use a small remaining balance for advertising if doing
            # so would leave no authorization for even one appointment.
            singles = [q.freeze for p in plans for q in [p.direct] + p.reports if q]
            if singles:
                auth = min(auth, max(0, o.cash - max(singles)))
            auth = min(auth, o.cash // 14)
        for p in plans:
            p.checked = min(p.checked, auth // 9)
            auth -= 9 * p.checked
        for p in sorted(plans, key=lambda x: x.profit / max(1., x.spend), reverse=True):
            i = p.row
            cost = max(1, o.contact_price[i])
            p.budget = min(t.budget(o, i, p.promoted), auth // cost * cost)
            auth -= p.budget
        cash_usage, slot_usage = self.usage(plans)
        fill = max(.75, cash_usage, slot_usage)
        for i, p in enumerate(plans):
            if p.direct is None and not any(p.volume):
                continue
            expected = p.bookings / max(1., fill)
            uncertainty = (.16 + .22 / sqrt(o.day)) * expected + sqrt(max(1., expected))
            surplus = p.profit / max(1., p.strain)
            if fill <= .90:
                slack = 2.25
            else:
                slack = 1.25 if surplus > self.capital_price + .02 else .86
            max_slots = sum(o.slots) if i < 4 else sum(o.slots[1:])
            limit = int(expected + slack * uncertainty + 1.)
            p.limit = min(limit, max_slots, MAX_INTEGER)
        action, history, issued = {}, [], []
        for i, p in enumerate(plans):
            options = [p.direct] + p.reports
            quotes = tuple(q.prices if q is not None else None for q in options)
            issued.append(tuple(q.shares if q is not None else DECLARED_PRIOR[g]
                                for g, q in enumerate(options)))
            item = {}
            if p.limit:
                if quotes[0]:
                    item['direct'] = encode(quotes[0])
                for k, key in enumerate(REPORTS, 1):
                    if o.reach[i][k] and quotes[k] != quotes[0]:
                        item[key] = encode(quotes[k]) if quotes[k] else None
                item['limit'] = int(p.limit)
            else:
                quotes = (None,) * 4
            if p.budget and p.limit:
                item['budget'] = int(p.budget)
            if p.checked:
                item['checks'] = int(p.checked)
            if item:
                action[CHANNELS[i]] = item
            history.append((item.get('budget', 0), item.get('checks', 0), quotes, p.limit))
        o.plans, o.issued_mix = history, issued
        return action



def valid_action(action, opening):
    """Check the complete authorization, even for unfilled ad positions."""
    total = checks = 0
    for key, item in action.items():
        if key not in CHANNELS:
            return False
        for name, value in item.items():
            if name in ('budget', 'checks', 'limit'):
                if type(value) is not int or not 0 <= value <= MAX_INTEGER:
                    return False
            elif name == 'direct' or name in REPORTS:
                if value is None:
                    continue
                if type(value) is not list or len(value) != 3:
                    return False
                if any(type(x) is not int or x < 0 for x in value):
                    return False
                if value[0] + max(value[1:]) > MAX_INTEGER:
                    return False
            else:
                return False
        checks += item.get('checks', 0)
        total += item.get('budget', 0)
    return total + 9 * checks <= opening.cash and checks <= (600 if opening.day < 28 else 0)


_market = Market()


def decide(observation):
    """Submit one price, advertising and appointment plan per opening."""
    global _market
    day = observation['round']
    if day <= _market.last_day:
        if day == _market.last_day and day != 1:
            return _market.last_action
        _market = Market()
    opening = Opening(observation)
    try:
        _market.read_receipt(observation)
        _market.days[day] = opening
        model = Model(_market, opening)
        plans = model.solve()
        action = model.format(plans)
        if not valid_action(action, opening):
            raise ValueError('authorization or price bounds')
        _market.model = model
    except (ArithmeticError, ValueError, TypeError, LookupError, AttributeError):
        # An unusable model should not prevent existing orders from settling.
        # Fall back to low-volume organic sales without any new ad expenditure.
        _market.days[day] = opening
        _market.model = None
        action, opening.plans = initial_action(opening)
        opening.issued_mix = [DECLARED_PRIOR] * 6
        if not valid_action(action, opening):
            action = {}
            opening.plans = [(0, 0, (None,) * 4, 0)] * 6
    _market.last_day, _market.last_action = day, action
    return action
