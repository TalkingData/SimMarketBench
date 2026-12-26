"""Rolling retail and supply policy for the nut store. No persistent storage.

Prices in the model are in yuan or multiples of regular price; only the
interface and receipt reconciliation use integer fen.
"""
from math import erfc, exp, log, sqrt, floor

SKU = ('snack', 'family', 'gift')
P = (25.90, 59.90, 109.00)
USE = (1, 3, 5)
LOTS = {8: 4800, 15: 5000, 22: 4300, 29: 3300}
SHELL_LOTS = {12: 510, 21: 590}
N = 42


def clip(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def mean(values, fallback=0.):
    return sum(values) / len(values) if values else fallback


def sigmoid(x):
    return 1. / (1. + exp(-clip(x, -40., 40.)))


def expected_sales(need, available, deviation):
    if available <= 0. or need <= 0.:
        return 0.
    if deviation <= 0.:
        return min(need, available)
    z = (need - available) / deviation
    if z <= -6.:
        return need
    if z >= 6.:
        return available
    short = .5 * (need - available) * erfc(-z * .7071067812)
    short += .3989422804 * deviation * exp(-.5*z*z)
    return clip(need-short, 0., min(need,available))


def dollars(d, name, default=0.):
    return d.get(name, 100 * default) * .01


def flow_by_day(src, key=None):
    result = [0] * (N + 8)
    for t, amount in (src or {}).items():
        t = int(t)
        if 0 < t < len(result):
            result[t] += amount if key is None else amount.get(key, 0)
    return result


class Opening:
    def __init__(self, o):
        self.d = o['day']
        self.cash = o['cash_fen']
        self.freight = o.get('reserved_freight', 0)
        self.m = m = o['market']
        self.c = c = o['contract']
        self.xchg = m['exchange']
        self.raw = o['stock']['raw_units']
        self.boxes = o['stock']['gift_boxes']
        self.shell = o['stock']['shells']
        self.cap = m.get('assembly_capacity', 0)
        self.delay = m.get('standard_days', 3)
        self.sub = m.get('substitute_index', 75)
        self.rival = m.get('rival_offer', 'none')
        self.rival_cut = m.get('rival_discount_pct', 0)
        self.cycle = (o.get('category_cycle') or {}).get('index')
        self.unit = dollars(c, 'unit_fen', 14)
        self.rec = dollars(c, 'recovery_fen', 5)
        self.due = flow_by_day(c.get('remaining_deliveries'))
        trade = c.get('last_trade') or {}
        dt = trade.get('delivery_day', 0)
        if dt in LOTS and dt > self.d:
            owned = LOTS[dt] - c.get('assigned_by_lot', {}).get(str(dt), 0)
            self.due[dt] = min(self.due[dt], max(0, owned - trade.get('brand_units', 0)))
        self.spot = flow_by_day(o.get('inbound'), 'raw')
        self.shell_in = flow_by_day(o.get('inbound'), 'shell')
        self.fr_in = flow_by_day(o.get('inbound'), 'freight')
        for t, qty in SHELL_LOTS.items():
            if t > self.d:
                self.shell_in[t] += qty
        self.orders = None
        self.returning = self.packed = 0
        self.paid = [2590, 5990, 10900]
        self.disc = [0, 0, 0]
        self.feature = 0
        self.express = False
        self.censored = [False] * 3
        self.auction = {}
        self.act = {}
        self.returns = None
        self.spot_left = 0

    def log_action(self, a):
        self.act = a
        self.feature = SKU.index(a.get('feature', 'snack'))
        self.express = a.get('delivery') == 'express'
        self.shelf_prices(a)

    def shelf_prices(self, a):
        shelf = a.get('list_prices_fen') or a.get('prices_fen') or {}
        for i, sku in enumerate(SKU):
            if sku in shelf:
                cut = (a.get('promotions') or {}).get(sku, {}).get('discount_pct', 0)
                self.disc[i] = cut
                self.paid[i] = (shelf[sku] * (100 - cut)) // 100

    def receive(self, r, today):
        self.orders = [r.get('orders', {}).get(k, 0) for k in SKU]
        self.packed = r.get('packed', 0)
        self.returning = r.get('returning_orders', 0)
        self.auction = r.get('auction', {})
        if r.get('list_prices_fen') and 'promotions' in r:
            self.shelf_prices(r)
        assigned = 0
        if self.d == 1:
            assigned = today.c.get('assigned_by_lot', {}).get('1', 0)
        left = self.raw - assigned - self.packed * 5 - self.orders[0] - 3 * self.orders[1]
        self.censored = [left < 1, left < 3, self.boxes <= self.orders[2]]
        # Retail uses remaining contract raw first. Do not assume spot can be salvaged.
        today.spot_left = min(today.raw, max(0, min(self.spot_left, left)) + self.spot[today.d])
        if self.xchg.get('raw', {}).get('due_day') == today.d:
            today.spot_left = min(today.raw, today.spot_left + self.auction.get('raw', {}).get('won', 0))

    def settle_returns(self, fin):
        if self.orders is None or 'reverse_fen' not in fin or 'refund_fen' not in fin:
            return
        n = fin['reverse_fen'] // 300
        if n > sum(self.orders) or n < 0:
            return
        # All our offers apply to every buyer. Two constraints often identify
        # the entire three-way integer split of a day's refunds exactly.
        s, f, g = self.paid
        rest = fin['refund_fen'] - n * s
        best = None
        for z in range(max(0, n - self.orders[0] - self.orders[1]), min(n, self.orders[2]) + 1):
            y, rem = divmod(rest - z * (g - s), f - s or 1)
            x = n - z - y
            if rem == 0 and 0 <= x <= self.orders[0] and 0 <= y <= self.orders[1]:
                counts = (x, y, z)
                err = sum(v * v / (q + .5) for v, q in zip(counts, self.orders))
                if best is None or err < best[0]:
                    best = (err, counts)
        if best is not None:
            self.returns = best[1]


class Ledger:
    def __init__(self):
        self.history = []
        self.origin = {}
        self.late = .45

    def observe(self, o):
        ob = Opening(o)
        d = ob.d
        if d == 1:
            self.history = []
            self.origin = ob.m.get('origin_panel') or {}
            panel = ob.m.get('late_panel') or {}
            self.late = (panel.get('tentative_orders', 0) + 2.7) / (panel.get('interviewed', 0) + 6.)
        if self.history and self.history[-1].d == d - 1:
            r = o.get('recent', {})
            self.history[-1].receive(r, ob)
            if len(self.history) >= 7 and self.history[-7].d == d - 7:
                self.history[-7].settle_returns(r.get('finance_fen', {}))
        self.history.append(ob)
        return ob

    def supply_idx(self, t):
        return clip(self.origin.get(str(1 + 7 * min(4, (t - 1) // 7)), 100), 15, 210)

    def refund_rates(self):
        # Rates below are for on-time promises. Deadline risk is modelled separately.
        orders = [160., 130., 95.]
        ret = [6.4, 6.5, 5.7]
        for h in self.history:
            if h.returns is None:
                continue
            for i in range(3):
                if i == 2 and h.d + h.delay >= 28:
                    continue
                w = .977 ** (self.history[-1].d - 7 - h.d)
                orders[i] += w * h.orders[i]
                ret[i] += w * h.returns[i]
        return [clip(r / n, .008, .48) for r, n in zip(ret, orders)]


# Each observation covers several days. Use both panels' actual calendar
# windows; a shrinking window at the gift deadline is not a demand collapse.
class Calendar:
    def __init__(self, ledger):
        hist = ledger.history
        d = hist[-1].d
        self.d = d
        self.r = [0.] * (N + 1)
        self.g = [0.] * (N + 1)
        rw, gw = [], []
        for h in hist:
            m, t = h.m, h.d
            samples = max(50, m.get('household_panel', {}).get('respondents', 1200))
            wt = clip(samples / 1200., .1, 5.)
            if 'routine_pipeline_index' in m:
                rw.append((t + 5.5, 20 * m['routine_pipeline_index'] / 6., wt))
            for key, a, b, scale in [('gift_interest_index', max(1,t-2), min(27,t+3), 1.),
                                      ('gift_pipeline_index', t+3, min(27,t+8), .88)]:
                if a <= b and key in m:
                    days = b - a + 1
                    gw.append(((a + b)*.5, 20 * m[key] / days, wt * scale * days / 6))
        self.rmean = mean([x[1] for x in rw], 850.)
        self.gmean = mean([x[1] for x in gw], 220.)
        # A weak seasonality prior for the as yet unsampled part of the gift wave.
        def shape(t):
            return .47 + .24 * sigmoid((t - 7.) / 1.8) + .98 * exp(-.5*((t-20.)/5.25)**2)
        scales = [(y + 28.) / shape(t) for t, y, wt in gw if t < 26]
        level = clip((sum(scales) + 315. * 3) / (len(scales) + 3), 70., 1000.)
        for t in range(1, N + 1):
            late = sigmoid((t-22.)/2.7) * (ledger.late - .45)
            if rw:
                f = min(rw[-1][0], max(t, rw[0][0]))
                den, num = .65, .65 * self.rmean
                for mid, y, wt in rw:
                    k = exp(-.5 * ((mid-f)/2.15)**2) * sqrt(wt)
                    num += y*k
                    den += k
                decay = exp(-max(0., t - f - 1.)/10.)
                level_r = self.rmean * (1.-decay) + num/den * decay
                self.r[t] = max(20., level_r * (1. + .3*late*(1.-decay)))
            else:
                self.r[t] = 850.
            if t <= 27:
                prior = max(10., level*shape(t) - 28.) * (1. + .4*late)
                den, num = .55, .55 * prior
                for mid, y, wt in gw:
                    k = sqrt(wt) * exp(-.5*((mid-t)/2.)**2)
                    num += y * k
                    den += k
                self.g[t] = max(2., num / den)


def solve_spd(M, y):
    """In-place Cholesky solution, used for the small demand fit."""
    n = len(y)
    for i in range(n):
        row = M[i]
        for j in range(i):
            prev = M[j]
            tmp = row[j]
            for k in range(j):
                tmp -= row[k] * prev[k]
            row[j] = tmp / prev[j]
        row[i] = sqrt(max(.00001, row[i] - sum(x*x for x in row[:i])))
        y[i] = (y[i] - sum(row[k] * y[k] for k in range(i))) / row[i]
    for i in range(n-1, -1, -1):
        y[i] = (y[i] - sum(M[k][i] * y[k] for k in range(i+1, n))) / M[i][i]
    return y


def delivery_mix(day, delay, fast):
    """Order intensity, incremental return probability and express order share."""
    if day > 27:
        return 1., 0., 0.
    def option(slack):
        if slack >= 2:
            return 1., 0.
        elif slack == 1:
            return .985, .026
        elif slack == 0:
            return .88, .128
        elif slack == -1:
            return .28, .44
        return .14, .59
    q, risk = option(28-day-delay)
    q1, r1 = option(27-day)
    p0, p1 = q*(1.-fast), q1*fast
    return p0+p1, (risk*p0+r1*p1)/(p0+p1), p1/(p0+p1)


# Prior mean, market-wide s.d., SKU-specific s.d. of response coefficients.
# The hierarchy permits estimating a useful price response within a few days.
PRIOR = {
    'level': (0., .44, .86),
    'price': (3.38, 1.53, 1.18),
    'curve': (0., 3.4, 2.6),
    'upper': (.09, .97, .84),
    'lower': (.08, .83, .66),
    'badge': (.074, .113, .069),
    'depth': (.045, .167, .081),
    'deep': (-.06, .155, .069),
    'feature': (.239, .108, .115),
    'cross': (.367, .515, .375),
    'cross_cut': (-.027, .046, .041),
    'yesterday': (.0, .25, .25),
    'after_cut': (-.016, .065, .055),
    'saturation': (-.057, .143, .088),
    'competition': (-.113, .099, .062),
    'rival': (-.138, .123, .074),
    'intent': (0., .204, .39),
    'maturity': (.041, .206, .244),
    'cycle': (.0, .128, .079),
    'holiday': (0., .083, .18),
    'later': (.0, .137, .23),
    'newseason': (0., .083, .18),
}
_SHARED = {k: v[1]**2 for k, v in PRIOR.items()}
_BOTH = {k: v[1]**2+v[2]**2 for k, v in PRIOR.items()}


def promo_basis(cut):
    return (float(cut>0), min(1., cut/18.), max(0., (cut-18)/16.))


def cross_weights(i):
    if i == 0:
        return (0., .83, .17)
    if i == 1:
        return (.66, 0., .34)
    return (.23, .77, 0.)


def action_vars(h, i):
    prices = [h.paid[j]/(100*P[j])-1. for j in range(3)]
    x = clip(prices[i], -.55, 1.3)
    badge, depth, deep = promo_basis(h.disc[i])
    w = cross_weights(i)
    return {'price': -x*(1.+.5*x), 'curve': -.5*x*x, 'upper': -max(0., x-.12),
            'lower': max(0., -x-.12), 'badge': badge, 'depth': depth, 'deep': deep,
            'feature': float(h.feature == i),
            'cross': sum(w[j]*clip(prices[j], -.24, .32) for j in range(3)),
            'cross_cut': sum(w[j]*min(1., h.disc[j]/13.) for j in range(3))}


def drift(i, j, dt):
    v = .013 * exp(-dt / 3.8)
    if i == j:
        v += (.084 if i == 2 else .026) * exp(-dt / (3.0 if i == 2 else 5.8))
    elif i < 2 and j < 2:
        v += .009 * exp(-dt / 4.4)
    return v


class Demand:
    def __init__(self, ledger, cal):
        self.ledger, self.cal = ledger, cal
        hist = ledger.history
        self.by_day = {h.d: h for h in hist}
        self.o = hist[-1]
        self.d = self.o.d
        self.normal_sub = mean([h.sub for h in hist], 75.)
        self.avgdelay = mean([h.delay for h in hist[-6:]], 3.)
        cycles = [h.cycle for h in hist if h.cycle is not None]
        self.cycle0 = mean(cycles, 100.)
        self.cycle_scale = max(8., abs(self.cycle0)*.28)
        self.return_rates = ledger.refund_rates()
        self.rows = []
        for h in hist[:-1]:
            if h.orders is None:
                continue
            for i, n in enumerate(h.orders):
                if h.censored[i] and n <= 4:
                    continue
                if i == 2 and h.d >= 28:
                    continue
                base, feats = self.context(h.d, i)
                feats.update(action_vars(h, i))
                if i == 2:
                    fast = self.fast_share(h.d, h.freight) if h.express else 0.
                    base *= delivery_mix(h.d, h.delay, fast)[0]
                prior = log(max(.05, base)) + sum(PRIOR[k][0]*v for k, v in feats.items())
                y = log(n + .48)
                noise = (.021 if i < 2 else .038) + 1./(n + 1.7)
                if i == 2 and h.d + h.delay >= 28:
                    noise += .19 if h.d + h.delay == 28 else .94
                if h.censored[i]:
                    # A stockout gives a lower bound, not an observation at capacity.
                    if y < prior - .36:
                        continue
                    y += .22
                    noise += .23
                self.rows.append((h.d, i, {k:v for k,v in feats.items() if v}, y-prior, noise))
        self.fit()
        self.q0 = [[0., 0., 0.] for _ in range(N+1)]
        self.keep = [[0., 0., 0.] for _ in range(N+1)]
        self.ship = [[4.6, 4.6, 4.6] for _ in range(N+1)]
        self.safe_gifts = [0.] * (N+1)
        self.fast = [0.] * (N+1)
        self.make_forecast()

    def fast_share(self, t, freight):
        return clip(freight / max(34., self.cal.g[t]*.9 + 19.), 0., 1.)

    def context(self, t, i):
        cal, hist = self.cal, self.by_day
        h = hist.get(t)
        fwd = max(0, t - self.d)
        r, g = cal.r[t], cal.g[t]
        if i == 0:
            base = 28. + .168*r + .008*g
            intent = log((r+155.) / (cal.rmean+155.))
        elif i == 1:
            base = 15. + .091*r + .04*g
            intent = log((r+130.) / (cal.rmean+130.))
        else:
            base = 2.7 + .006*r + .29*g
            intent = log((g+31.)/(cal.gmean+31.))
        if h is None:
            sub = self.normal_sub + (self.o.sub - self.normal_sub)*exp(-fwd/2.)
            riv = mean([a.rival_cut/15. if a.rival == SKU[i] else 0. for a in self.ledger.history[-10:]])
            cyc = self.o.cycle
        else:
            sub = h.sub
            riv = h.rival_cut/15. if h.rival == SKU[i] else 0.
            cyc = h.cycle
        cycle = clip((cyc-self.cycle0)/self.cycle_scale, -1.8, 1.8) if cyc is not None else 0.
        yesterday, after_cut = 0., 0.
        if t-1 in hist and t-1 < self.d:
            prev = hist[t-1]
            yesterday = clip(prev.paid[i]/(100*P[i])-1., -.3, .4)
            after_cut = min(1., prev.disc[i]/18.)
        saturation = mean([min(1., hist[j].disc[i]/15.) for j in range(max(1,t-6), min(t,self.d)) if j in hist], .42)
        if fwd > 0:
            after_cut = saturation
        # Slow shifts can be driven by repeat purchases, exhaustion of the
        # audience, or the composition of routine vs holiday shoppers.
        late = sigmoid((t-22.)/2.4)
        base *= exp((.42 if i==2 else .24)*(self.ledger.late-.45)*late)
        return base, {'level': 1., 'competition': (sub-self.normal_sub)/36.,
                      'rival': clip(riv, 0., 2.), 'cycle': cycle * exp(-fwd/5.),
                      'intent': clip(intent, -2., 2.), 'yesterday': yesterday,
                      'after_cut': after_cut, 'saturation': saturation,
                      'maturity': 1.-exp(-max(0,t-5)/12.),
                      'holiday': exp(-.5*((t-21)/4.7)**2), 'later': late,
                      'newseason': float(t >= 28) if i < 2 else 0.}

    def fit(self):
        rows = self.rows
        mat, y = [], []
        for idx, (t,i,fi,res,noise) in enumerate(rows):
            row = []
            for u,j,fj,_,_ in rows[:idx+1]:
                wt = _BOTH if i == j else _SHARED
                value = drift(i, j, t-u)
                for k, x in fi.items():
                    value += wt[k] * x * fj.get(k, 0.)
                row.append(value)
            row[-1] += noise
            mat.append(row)
            y.append(res)
        self.alpha = solve_spd(mat, y)
        self.beta = [{k:v[0] for k,v in PRIOR.items()} for _ in SKU]
        for (_, j, fj, _, _), a in zip(rows, self.alpha):
            for i in range(3):
                wt = _BOTH if i == j else _SHARED
                b = self.beta[i]
                for k, v in fj.items():
                    b[k] += a * wt[k] * v
        self.coeffs = []
        self.feature, self.cross = [], []
        for b in self.beta:
            slope = clip(b['price'], .48, 13.5)
            curvature = clip(slope + b['curve'], -min(slope, 2.), 17.)
            self.coeffs.append((slope, curvature, clip(b['upper'], -.72*slope, 3.),
                                clip(b['lower'], -.54*slope, 2.)))
            self.feature.append(clip(b['feature'], .024, .92))
            self.cross.append(clip(b['cross'], 0., .39*slope))

    def make_forecast(self):
        for t in range(self.d, N+1):
            o, horizon = self.o, t - self.d
            delay = o.delay if horizon == 0 else round(self.avgdelay + .28*sigmoid((t-20)/1.8))
            have = o.freight if horizon == 0 else o.fr_in[t]
            if horizon >= 3 and t in (24,25,26,27) and delay+t >= 28:
                have = max(have, .43*o.xchg.get('freight', {}).get('units', 0))
            self.fast[t] = fast = self.fast_share(t, have)
            promised, late, share = delivery_mix(t, delay, fast)
            for i in range(3):
                base, f = self.context(t, i)
                b = self.beta[i]
                eta = sum(b[k]*v for k, v in f.items())
                eta += sum(a*drift(i,j,t-day) for a,(day,j,_,_,_) in zip(self.alpha, self.rows))
                base *= exp(clip(eta, -5.8, 3.4))
                rate = self.return_rates[i]
                if i == 2:
                    if t >= 28:
                        other = [h.orders[2] for h in self.ledger.history[:-1]
                                 if h.orders is not None and h.d >= 28 and not h.censored[2]]
                        base = (min(5.,base)*1.8 + sum(other))/(1.8+len(other))
                        promised = .57 if not other else .94
                        rate += .16
                    else:
                        self.safe_gifts[t] = base
                        rate += (1.-rate)*late
                        self.ship[t][2] += share * 5.20
                    base *= promised
                self.ship[t][i] += rate*3.
                self.keep[t][i] = .95*(1.-rate)
                self.q0[t][i] = clip(base, .03, 4200.)

    def price_term(self, i, p):
        a, k, u, l = self.coeffs[i]
        x = p-1.
        v = -a*x - .5*k*x*x - u*max(0., x-.12) + l*max(0., -x-.12)
        if x > .24:
            # Shrink extrapolation outside the observed price range.
            v -= .95*(x-.24)**2
        if x < -.13:
            v -= 1.35*(x+.13)**2
        if x < 0:
            return clip(v, -.22*a*x, min(2.45, -1.24*a*x))
        return clip(v, -9., -.45*a*x)

    def uplift(self, i, cut):
        b = self.beta[i]
        u, v, w = promo_basis(cut)
        return clip(b['badge']*u + b['depth']*v + b['deep']*w, -1., 1.25)

    def log_cross(self, i, prices, cuts):
        w = cross_weights(i)
        price = sum(w[j]*clip(prices[j]-1., -.24, .32) for j in range(3))
        promos = sum(w[j]*min(1., cuts[j]/13.) for j in range(3))
        return self.cross[i]*price + clip(self.beta[i]['cross_cut'], -.19, .06)*promos


# The supply planner works on a grid of possible shadow prices of one
# more raw portion. The shelf optimizer operates on a much finer price grid.
STEP = .50
GRID = tuple(j*STEP for j in range(65))
PACK = 7.80


def mixat(curve, x):
    z = clip(x / STEP, 0., len(curve)-1.)
    j = int(z)
    if j+1 >= len(curve):
        return curve[-1]
    return curve[j] + (z-j) * (curve[j+1] - curve[j])


def clearing(curve, extra=0.):
    """Inverse of a decreasing excess-use curve, with linear interpolation."""
    if curve[0] <= extra:
        return 0.
    if curve[-1] > extra:
        return GRID[-1]
    a, b = 0, len(curve)-1
    while b-a > 1:
        j = (a+b)//2
        if curve[j] > extra:
            a = j
        else:
            b = j
    return STEP * (a + (curve[a]-extra) / max(1.e-6, curve[a]-curve[b]))


def net_fen(mult, i):
    return round(100 * P[i] * mult)


def shelf(prices, cuts):
    # Invert the floor-to-fen rule so price experiments measure the intended
    # checkout price, not rounding or a different effective discount.
    out, promo = {}, {}
    for i, sku in enumerate(SKU):
        amount = max(1, net_fen(prices[i], i))
        pct = int(clip(cuts[i], 0, 85))
        out[sku] = (amount * 100 + 99 - pct) // (100-pct)
        if pct:
            promo[sku] = {'discount_pct': pct, 'audience': 'all'}
    result = {'prices_fen': out}
    if promo:
        result['promotions'] = promo
    return result


class Retail:
    def __init__(self, dm):
        self.m, self.o, self.d = dm, dm.o, dm.d
        self.cuts = [self.preferred(i) for i in range(3)]
        self.bonus = self.repeat_value()
        self.confidence = [[], [], []]
        self.grids = [self.price_grid(i) for i in range(3)]
        self.tables = {}
        self.routine, self.gift = {}, {}
        self.packcost = PACK
        self.make_curves()

    def repeat_value(self):
        # Small credit for acquiring a household early. Only count repeats
        # once a cohort has actually had a chance to finish after-sales.
        buyers, repeats = 0, 0
        for h in self.m.ledger.history[:-1]:
            if h.d >= 9 and h.orders is not None:
                buyers += sum(h.orders)
                repeats += h.returning
        share = (repeats + 70.) / (buyers + 620.)
        return clip(.31 + 4.*share, .38, 1.55)

    def preferred(self, i):
        b, m = self.m.beta[i], self.m
        def merit(cut):
            if cut == 0:
                return 0.
            strength = min(1., cut/17.)
            carry = (.50*b['after_cut'] + .38*b['saturation']) if self.d < 34 else .28*b['saturation']
            drag = clip(carry, -.19, .04)*strength
            return m.uplift(i,cut) + drag - .014 - .00085*cut - .00021*max(0.,cut-20.)**2
        choices = [0, 4, 10, 17, 21, 27, 32]
        if b['deep'] > .14 and self.d > 8:
            choices += [39, 46]
        return max(choices, key=merit)

    def price_grid(self, i):
        # A slightly flatter response captures substitution to another of
        # our products. Penalize large untested moves, especially downward
        # moves where the finite pool of visitors limits the volume upside.
        m = self.m
        a = m.coeffs[i][0]
        seen = [h.paid[i]/(P[i]*100) for h in m.ledger.history[:-1]
                if not h.censored[i] and h.orders is not None and h.orders[i] > 4]
        low, high = min(seen+[.95]), max(seen+[1.085])
        correction = clip(m.cross[i] / max(a, 1.), 0., .21)
        if i == 2:
            correction *= .55
        menu = []
        prev = 1.e5
        for k in range(62, 207):
            p = k*.01
            lq = m.price_term(i,p)
            if lq > .73:
                lq = .73 + 1.40 * (1.-exp(- (lq-.73)/1.40))
            # Distance penalties affect the choice of price, not the inferred
            # volume when placing orders for future production.
            risk = 1.2*(p-1.)**2/(1.+.13*len(seen))
            risk += 4.5*max(0.,low-p)**2 + 2.95*max(0.,p-high)**2
            risk += 4.7*max(0.,.82-p)**2 + .70*max(0.,p-1.37)**2
            v = min(prev, exp(lq))
            confidence = exp(-risk)
            self.confidence[i].append(confidence)
            merit = v**(1.-correction) * confidence
            menu.append((p, v, merit))
            prev = v
        return menu

    def credit(self, i, t):
        if t > 32 or i == 2:
            return 0.
        return self.bonus * min(1., (33-t)/14.) * (1. if i == 0 else 1.33)

    def grid_table(self, t, i):
        # Profit maximizer at each raw value, ignoring selling limits. Cache
        # equal dispatch/refund regimes shared by many days in the horizon.
        net = self.m.keep[t][i] * P[i]
        fixed = self.m.ship[t][i] + (self.packcost if i == 2 else 0.)
        fixed -= self.credit(i,t)
        key = (i, round(net,2), round(fixed*2))
        if key not in self.tables:
            menu = [(p, q, w, p*net-fixed) for p,q,w in self.grids[i]]
            vals = []
            use = USE[i]
            for x in GRID:
                cost = x * use
                best = 0.
                take = (1.66, 0., 0.)
                for p, q, w, r in menu:
                    if r <= cost:
                        continue
                    obj = w*(r-cost)
                    if obj > best:
                        best = obj
                        take = p, q, (r-cost)
                vals.append(take)
            self.tables[key] = vals
        return self.tables[key]

    def make_curves(self):
        m, cuts = self.m, self.cuts
        boost = [exp(m.uplift(i,cuts[i])) for i in range(3)]
        cb = [m.log_cross(i, [1.]*3, cuts) for i in range(3)]
        # Precalculate the substitution effects for each pair.
        weights = [[m.cross[i]*u for u in cross_weights(i)] for i in range(3)]
        feat = [exp(v)-1. for v in m.feature]
        for t in range(self.d, N+1):
            before = [m.q0[t][i]*boost[i] for i in range(3)]
            tab = [self.grid_table(t,i) for i in range(3)]
            r, g = [], []
            for j in range(len(GRID)):
                offers = [item[j] for item in tab]
                dp = [clip(p-1., -.24, .32) for p,_,_ in offers]
                q, gain = [], []
                for i, (p, rel, profit) in enumerate(offers):
                    w = weights[i]
                    cross = cb[i] + w[0]*dp[0]+w[1]*dp[1]+w[2]*dp[2]
                    qty = before[i]*rel*exp(cross)
                    if i == 2 and t >= 28:
                        qty = 0.
                    q.append(qty)
                    gain.append((qty * profit * feat[i])**2)
                norm = max(.01, sum(gain))
                mix = [a/norm for a in gain] if t <= 35 else [1.,0.,0.]
                for i in range(3):
                    q[i] *= 1. + feat[i]*mix[i]
                r.append(min(r[-1] if r else 24000., q[0]+3.*q[1]))
                g.append(min(g[-1] if g else 5000., q[2]))
            self.routine[t] = r
            self.gift[t] = g

    def best_price(self, t, i, material, demand=0., available=None, post=False):
        # material includes opportunity costs of all ingredients, per item.
        # For a hard stock limit, the expected overage is approximated by
        # a smoothed positive part, allowing a price rise before a stockout.
        net = self.m.keep[t][i] * P[i]
        fixed = self.m.ship[t][i] + material - self.credit(i,t)
        result, best = 1.72, 0.
        for p,q,quality in self.grids[i]:
            margin = net*p - fixed
            if margin <= 0.:
                continue
            w = quality
            if available is not None and demand > 0. and available > 0.:
                n = q*demand
                unc = .265 if post else (.26 if i==2 else .17)
                sq = (n*unc)**2 + .92*n
                shortage = .5 * (n-available + sqrt((n-available)**2 + .65*sq))
                w *= max(.001, 1.-shortage/max(.001,n))
            score = w*margin
            if score > best:
                best, result = score, p
        return result

    def volumes(self, t, prices, cuts, feature):
        m = self.m
        out = []
        for i,p in enumerate(prices):
            v = self.grids[i][clip(round(p*100)-62, 0, len(self.grids[i])-1)][1]
            boost = m.uplift(i, cuts[i]) + m.log_cross(i,prices,cuts)
            if i == feature:
                boost += m.feature[i]
            out.append(m.q0[t][i] * exp(boost) * v)
        return out


class Supply:
    """Forecast the amount of raw that can be added or removed on each date."""

    def __init__(self, retail, changes=None, cash=None, caution=1., scenario=None):
        self.r, self.o, self.d = retail, retail.o, retail.d
        self.ledger = retail.m.ledger
        o = self.o
        changes = changes or {}
        self.raw = [0.] * (N+1)
        self.shell = [0.] * (N+1)
        self.cap = [0.] * (N+1)
        self.options = [[] for _ in range(N+1)]
        self.wholesale = [[] for _ in range(N+1)]
        self.balance = [[] for _ in range(N+1)]
        self.cash = o.cash if cash is None else cash
        recent = self.ledger.history[-8:]
        avgcap = mean([h.cap for h in recent], o.cap)
        for t in range(self.d, N+1):
            self.raw[t] = (o.raw if t == self.d else o.due[t]+o.spot[t]) + changes.get(t, 0)
            self.shell[t] = o.shell if t == self.d else o.shell_in[t]
            self.cap[t] = o.cap if t == self.d else (.74*avgcap+.26*o.cap)
        self.scale_r, self.scale_g, self.price_shift, self.wh_shift = scenario or (1.,1.,0.,0.)
        self.plan_markets(recent, caution)
        self.build()

    def plan_markets(self, recent, caution):
        d, o = self.d, self.o
        rx = [(h, h.xchg.get('raw') or {}) for h in recent]
        rx = [(h, q) for h, q in rx if q.get('units', 0) > 0]
        idx = self.ledger.supply_idx
        if rx and self.cash > 0:
            # Forecast offer prices and volumes conditional on the origin plan.
            # Treat this capacity as optional and pay a premium for relying on it.
            normcost = mean([dollars(q, 'floor_fen') + .012*(idx(h.d)-100)
                             for h,q in rx], o.unit)
            normqty = mean([q['units'] * 100./max(45.,idx(h.d)) for h,q in rx])
            lead = int(clip(round(mean([q.get('due_day', h.d+4)-h.d for h,q in rx])), 2, 6))
            shellq = o.xchg.get('shell') or {}
            shellcost = dollars(shellq, 'floor_fen')
            for u in range(d+1, 36):
                t = u+lead
                future_idx = idx(u)
                premium = self.price_shift + .71 + .012*max(0., 95.-future_idx) + .25*(1.-caution)
                cost = max(.5, normcost - .012*(future_idx-100.) + premium)
                lots = caution * .48 * normqty * clip(future_idx/100., .30, 1.65)
                if lots > 0 and t <= N:
                    self.options[t].append((cost, lots))
                if u+4 <= 27 and shellcost <= 10.:
                    self.shell[u+3] += .35 * caution * shellq.get('units', 0)
        previous = [h.c['offer'] for h in self.ledger.history[:-1] if h.c.get('offer')]
        high = mean([dollars(q, 'high_fen') for q in previous], .855*o.unit) + self.wh_shift
        low = mean([dollars(q, 'low_fen') for q in previous], .62*o.unit) + self.wh_shift
        for t in LOTS:
            if t-2 <= d or self.raw[t] <= 0:
                continue
            lot = max(0.,self.raw[t]-o.spot[t])
            qhi = min(lot, LOTS[t]*.36, mean([q.get('high_capacity', 0)*.54 for q in previous], 1350.))
            qlo = min(lot-qhi, LOTS[t]*.29, mean([q.get('low_capacity', 0)*.42 for q in previous], 1050.))
            if high > o.rec:
                self.wholesale[t].append((high, qhi))
            if low > o.rec:
                self.wholesale[t].append((low, qlo))

    def build(self):
        d, r, o = self.d, self.r, self.o
        for j, value in enumerate(GRID):
            spots = [0.] * (N+1)
            spot_cost = 0.
            for t in range(d, N+1):
                for price, count in self.options[t]:
                    qty = count*clip((value-price+.23)/1.76, 0., 1.)
                    spots[t] += qty
                    spot_cost += qty*price
            budget_scale = min(1., max(0., self.cash*.00925)/max(1., spot_cost))
            gifts = [0.] * (N+4)
            for t in range(d, 28):
                gifts[t] = r.gift[t][j] * self.scale_g
            carry = 0.
            shell = 0.
            ready = float(o.boxes)
            flows, start = [0.]*(N+1), [0.]*(N+1)
            for t in range(d, N+1):
                start[t] = carry
                new = self.raw[t] + spots[t]*budget_scale
                for price, count in self.wholesale[t]:
                    new -= count*clip((price-value+.15)/1.55, 0., 1.)
                ready = max(0., ready-gifts[t])
                shell += self.shell[t]
                pack = 0.
                if t < 27:
                    target = gifts[t+1] + max(.66*gifts[t+2], gifts[t+2] + gifts[t+3] - 1.42*self.cap[t])
                    pack = min(self.cap[t], shell, max(0., target-ready))
                    ready += pack
                    shell -= pack
                flow = new - r.routine[t][j]*self.scale_r - 5.*pack
                flows[t] = flow
                carry = max(0., carry+flow)
            tail = 0.
            for t in range(N, d-1, -1):
                tail = flows[t] + min(0., tail)
                slack = start[t] + tail
                curve = self.balance[t]
                curve.append(max(curve[-1] if curve else -1.e9, slack))
        self.deficit = [[-v for v in c] for c in self.balance]

    def slack(self, t, price):
        return mixat(self.balance[t], price)

    def value(self, t, removal=0.):
        return max(self.o.rec, clearing(self.deficit[t], -removal))


class TransferValue:
    """Economic cost of giving up stock in the first-day tender.

    At a particular raw price, a reduction can be absorbed until some
    cumulative inventory constraint binds. Integrate the displaced quantity
    over prices to estimate the loss of retail and wholesale contribution.
    """
    def __init__(self, plan, times):
        self.rec = plan.o.rec
        self.slices = []
        for j in range(len(GRID)-1):
            a, b = max(self.rec,GRID[j]), GRID[j+1]
            if a >= b:
                continue
            v = (a+b)*.5
            surplus = tuple(max(0., plan.slack(t,v)) for t in times)
            free = []
            for t in times:
                sales = sum(q*clip((p-v+.15)/1.55,0.,1.) for p,q in plan.wholesale[t])
                free.append(max(0., plan.raw[t]-sales))
            self.slices.append((b-a,surplus,free))

    def loss(self, move):
        a,b,c,d,e = move
        s1, s2, s3, s4 = a+b, a+b+c, a+b+c+d, a+b+c+d+e
        val = self.rec*s4
        for width, spare, free in self.slices:
            f4 = max(0.,e-free[4])
            f3 = f4 + max(0.,d-free[3])
            f2 = f3 + max(0.,c-free[2])
            f1 = f2 + max(0.,b-free[1])
            displaced = max(f1, a-spare[0]+f1, s1-spare[1]+f2, s2-spare[2]+f3,
                            s3-spare[3]+f4, s4-spare[4])
            val += width*displaced
        return val


def assignment(plan):
    o, retail = plan.o, plan.r
    offer = o.c.get('assignment_offer') or {}
    if o.d != 1 or not offer:
        return {}, {}, 0
    times = (1,8,15,22,29)
    room = []
    for t in times:
        k = str(t)
        room.append(max(0,min(offer.get('lot_capacity',{}).get(k,0),
                              offer.get('eligible_lots',{}).get(k,0), int(plan.raw[t]))))
    cap = min(offer.get('capacity',0), sum(room))
    fixed = max(0, offer.get('fixed_fee_fen',0))
    minimum = max(1, offer.get('min_bid_fen',0))
    if cap <= 0 or (o.unit-o.rec-minimum*.01)*cap <= fixed*.01 or fixed >= o.cash:
        return {}, {}, 0
    heat = clip(offer.get('processor_interest_band',1),0,3)
    tight = offer.get('tight_lot_day',0)
    late = clip(plan.ledger.late-.45,-.45,.55)
    supply = mean([plan.ledger.supply_idx(t) for t in times[1:]])
    caution = clip((supply-100.)/110.,-.48,.42)
    # The survey measures intentions, not conversions. Keep a weak-market
    # tail and a strong-market tail, and vary access to replacement raw.
    variants = [(.32,plan)]
    for w,rs,gs,stock,spot_delta,wh_delta in (
            (.14,.48,.48,1.15,-.76,-1.24),(.21,.76,.72,.96,-.25,-.45),
            (.21,1.23,1.28,.76,.54,.48),(.12,1.61,1.65,.49,1.25,1.01)):
        variants.append((w,Supply(retail,cash=round(o.cash*.88),
                                  caution=max(.18,stock+.50*caution),
                                  scenario=(rs*(1.+.25*late),gs*(1.+.18*late),
                                            spot_delta-.59*caution,wh_delta))))
    loss = [(w,TransferValue(p,times)) for w,p in variants]
    # A higher bid wins priority; at lower priority the announced per-lot
    # headroom may still cover some or all of the requested amount.
    other = (.20,.39,.59,.77)[heat]
    pool = min(cap,round(offer['capacity']*(1.-.89*other)))
    fallback = [max(0,round(offer['lot_capacity'].get(str(t),0) *
                     clip(1.-other-(.18 if t==tight else 0.),.07,1.))) for t in times]
    center = .165+.204*heat+.070*minimum*.01
    width = .145+.060*heat+.035*minimum*.01
    bids = {minimum+round(100*center*k) for k in (0.,.47,.80,1.,1.27,1.60,2.,2.52,3.14)}
    bids.add(minimum+1)
    probs = []
    for b in sorted(bids):
        if o.unit - b*.01 <= o.rec:
            continue
        win = .82*sigmoid(((b-minimum)*.01-center)/width)
        win += .18*sigmoid(((b-minimum)*.01-1.88*center)/(1.36*width))
        probs.append((b,win))
    def value(moved):
        return sum(w*f.loss(moved) for w,f in loss)
    # Grow an allocation in chunks. Retain small residual lots for the
    # wholesale option, unless early stock will be more valuable in retail.
    request = [0]*5
    count = 0
    tick = max(128, (cap+38)//39)
    best, selected = 0., None
    for _ in range(48):
        if count >= cap:
            break
        base = value(request)
        candidates = []
        for i in range(5):
            q = min(tick,room[i]-request[i],cap-count)
            if q < 1:
                continue
            moved = request[:]
            moved[i] += q
            loss_full = value(moved)
            partial = max(0,min(q, fallback[i]-request[i]))/q
            premium = .09*(i>0)+.025*i + .10*(times[i]==tight)
            premium += .16*max(0., (moved[i]/max(1.,plan.raw[times[i]])-.55)*3.)
            merit = (loss_full-base)/q+premium-(.16+.10*heat)*partial
            candidates.append((merit,i,q,loss_full))
        if not candidates:
            break
        _,i,q,full = min(candidates)
        request[i] += q
        count += q
        low = [min(x,y) for x,y in zip(request,fallback)]
        if sum(low) > pool:
            scale = pool/sum(low)
            low = [int(x*scale) for x in low]
        nlow = sum(low)
        weak = value(low) if nlow else 0.
        for bid,win in probs:
            if fixed+count*bid > o.cash:
                continue
            saved = o.unit-.01*bid
            # Small safety charge for scarce cash and non-reversible transfers.
            charge = .115 + .25*(fixed+count*bid)/o.cash
            score = win*((saved-charge)*count-full-fixed*.01)
            if nlow:
                score += (1.-win)*((saved-charge)*nlow-weak-fixed*.01)
            if score > best:
                best = score
                selected = (bid,request[:])
    if selected is None:
        return {}, {}, 0
    bid,amounts = selected
    lots = {str(t):q for t,q in zip(times,amounts) if q>0}
    return ({'assign_lots':lots,'assign_bid_fen':bid},
            {int(t):-q for t,q in lots.items()}, fixed+sum(amounts)*bid)


def wholesale(plan):
    o = plan.o
    q = o.c.get('offer') or {}
    if not q or not q.get('units', 0):
        return {}, {}
    t = q.get('delivery_day', 0)
    if t <= o.d or t > N:
        return {}, {}
    tiers = [(q.get('high_fen', 0), q.get('high_capacity', 0)),
             (q.get('low_fen', 0), q.get('low_capacity', 0))]
    b = .36 + .35*max(0., (25-o.d)/23.)
    potential = max(0., plan.r.m.coeffs[0][0]-4.)
    b += min(.98, .16*potential)
    buf = max(25., (42-o.d)*8. - 35.)
    own = q['units']
    trade = o.c.get('last_trade') or {}
    best, result = 0., ({}, {})
    for price, cap in tiers:
        value = price*.01
        if value <= o.rec or cap <= 0:
            continue
        offered = [(i, p, size) for i,(p,size) in enumerate(tiers) if p >= price and size > 0]
        total_cap = min(own, sum(a[2] for a in offered))
        safe = max(0, min(total_cap, floor(plan.slack(t, max(o.rec,value-b))-buf)))
        if safe <= 0:
            continue
        amounts = {safe, min(safe, tiers[0][1])}
        amounts.update(round(safe*f) for f in (.25,.50,.70,.86))
        for qty in amounts:
            if qty <= 0:
                continue
            actual, money = 0., 0.
            for i, p, size in offered:
                est_share = .65 if i == 0 else .72
                if trade:
                    key = 'high' if i == 0 else 'low'
                    competitor = max(0, trade.get('market_'+key, 0)-trade.get('brand_'+key, 0))
                    oldcap = max(1, trade.get(key+'_capacity', 0))
                    est_share = .45*est_share + .55*clip(1.-competitor/oldcap,.18,.98)
                won = min(size*est_share, qty-actual)
                actual += won
                money += won * p*.01
            opportunity = actual*.5*(plan.value(t,.27*actual) + plan.value(t,.76*actual))
            score = money - opportunity - .13*qty
            if score > best:
                best = score
                result = ({'forward_units': qty, 'wholesale_floor_fen': price}, {t: -round(actual)})
    return result


class Fulfillment:
    def __init__(self, plan):
        self.plan, self.r = plan, plan.r
        o = self.o = plan.o
        self.m, self.d = self.r.m, o.d
        self.values = [0.] * (N+1)
        self.gq = [0.] * (N+4)
        self.present = plan.raw[o.d]
        for t in range(o.d, N+1):
            # Buffer against a shortage just before an already scheduled lot.
            x = plan.value(t, min(260., 12.*(N-t)))
            if x <= o.rec+.01 and o.spot_left+sum(o.spot) > 0:
                dead = o.spot_left+sum(o.spot)
                if plan.slack(t,o.rec) < dead:
                    x = clearing(plan.deficit[t])
                    x = max(x, min(o.rec, clearing(plan.deficit[t], -dead)))
            self.values[t] = x
            self.gq[t] = mixat(self.r.gift[t], x)
        self.x = self.values[o.d]
        self.gcost = self.gift_cost()
        self.express = bool(o.freight and o.d <= 27 and o.d+o.delay >= 28 and o.delay > 1)
        if not self.express and o.freight:
            self.m.ship[o.d][2] = max(4.6, self.m.ship[o.d][2] - 5.2*self.m.fast[o.d])

    def gift_cost(self):
        o, d, plan = self.o, self.d, self.plan
        if d > 27:
            return 0.
        # Cumulative feasible completions at each deadline. A shell bought
        # today cannot possibly help before d+4, even at unlimited capacity.
        supply, free = o.boxes, 0.
        cost = self.x * 5 + PACK
        scarcity = self.x
        curve = [0.] * len(GRID)
        for t in range(d, 28):
            curve = [x+y for x,y in zip(curve, self.r.gift[t])]
            if t > d:
                free += plan.shell[t-1]
                run = min(free, plan.cap[t-1])
                free -= run
                supply += run
            if t >= d+4 and o.xchg.get('shell', {}).get('units', 0) > 0:
                supply += min(plan.cap[t-1]*.35, o.xchg['shell']['units']*.48)
            if t > d and supply > 0 and mixat(curve,scarcity) > supply:
                scarcity = max(scarcity, clearing(curve, supply))
        if scarcity > self.x:
            cost = 5*scarcity + PACK
        # A box already in stock may have virtually no opportunity cost if
        # we cannot sell through it by the last safe dispatch day.
        if o.boxes > 0:
            future = sum(self.gq[d:28])
            coverage = o.boxes/max(1., future)
            risk = .91 if d < 19 else (.80 if d < 24 else .68)
            if coverage > risk:
                x = clearing(curve, max(o.boxes, o.boxes/risk*.94))
                reduced = (5*x + PACK)*min(1., max(0., x/3.))
                cost = min(cost, reduced)
            if d >= 23:
                still_useful = sum(self.gq[d+1:28])
                replace = max(.0, still_useful - max(0.,o.boxes-self.gq[d]))
                ratio = clip((replace+.27*still_useful)/max(1.,o.boxes),0.,1.)
                cost *= .14 + .86*ratio
            if d == 27:
                cost = 0.
        return max(0., cost)

    def packing(self, demands):
        o, d, plan = self.o, self.d, self.plan
        if d >= 27 or not o.shell or not o.cap:
            return 0
        remaining = max(0., o.boxes - demands[2])
        lots = sum(self.gq[d+1:28])
        # Work backwards from the next demand peak: inventory today must
        # cover what cannot be packed by the intervening production shifts.
        need, capacity, use = 0., 0., 0.
        for t in range(d+1, 28):
            q = self.gq[t]
            use += q
            uncertainty = .26*use + .85*sqrt(use)
            if t-d >= 5:
                uncertainty *= .52
            need = max(need, use + uncertainty - capacity)
            capacity += .92*plan.cap[t]
        near = sum(self.gq[d+1:d+3]) + .32*self.gq[d+3]
        if d <= 21:
            need = max(need, near, .43*min(1.8*o.cap, lots))
        else:
            need = max(need, .92*near)
        if d < 21:
            fraction = .85
        elif d < 24:
            fraction = .79
        else:
            fraction = .71
            if d == 26:
                fraction = .73 if o.fr_in[27] else .46
        need = min(need, fraction*lots)
        run = round(max(0.,need-remaining))
        # Don't starve the two immediately sellable products. If a new lot
        # is coming tomorrow it may support tomorrow's production, not today's.
        raw_need = demands[0] + 3*demands[1]
        protected = raw_need*1.09
        end = min(27,d+3)
        for t in range(d+1, end+1):
            raw_need += mixat(self.r.routine[t],self.values[t])*.79 - plan.raw[t]
            protected = max(protected, raw_need - sum(plan.cap[u] for u in range(d+1,t))*1.3)
        urgent = max(0., .92*self.gq[d+1]-remaining)
        contingency = min(.16*self.present, 5.*urgent)
        protected = min(protected, self.present-contingency)
        allowed = max(0., self.present-protected)
        return max(0, min(o.cap, o.shell, run, int(allowed//5)))

    def shell_order(self, quote):
        d, o = self.d, self.o
        due = quote['due_day']
        if due >= 27 or not quote['units']:
            return 0,0.,0.
        price = dollars(quote, 'floor_fen')
        future_comp = mean([h.auction.get('shell',{}).get('market_taken',0)/max(1,h.xchg.get('shell',{}).get('units',0))
                            for h in self.m.ledger.history[-5:-1]], .55)
        capacity = quote['units'] * clip(.95-.61*future_comp, .22,.82)
        bought = o.shell
        boxes = o.boxes
        want, urgent, limit = 0., 0., 0.
        after = 0.
        benefit = 0.
        for t in range(d,28):
            adj = max(0., (price-4.2+.38)/5)
            q = mixat(self.r.gift[t], self.values[t]+adj)
            if t <= due:
                boxes = max(0.,boxes-q)
                bought += o.shell_in[t] if t > d else 0.
                if t < due:
                    packed = min(bought, self.plan.cap[t])
                    boxes += packed
                    bought -= packed
                continue
            after += q
            limit += self.plan.cap[t-1]
            if t > due+1:
                bought += o.shell_in[t-1]
            margin = .04*after + .52*sqrt(after)
            if t <= 24:
                margin += .17*min(3., max(1.,t-due))*q
            elif t >= 26:
                margin -= .12*after
            needed = min(limit, after + margin - boxes) - bought
            if t <= due+3:
                urgent = max(urgent, needed)
            want = max(want, needed - max(0., t-due-2)*capacity)
            if q > 0:
                p = self.r.best_price(t,2, 5*self.values[t]+price+3.60)
                profit = p*P[2]*self.m.keep[t][2] - self.m.ship[t][2] - 3.60 - self.values[t]*5.
                benefit = max(benefit, profit)
        qty = min(quote['units'], int(max(0., want, urgent*.76)+.5))
        price_limit = min(13.4, price+.48*max(0.,benefit-price))
        return qty, price_limit, clip(urgent/max(1.,qty),0.,1.)

    def freight_order(self, quote):
        t, o, d = quote['due_day'], self.o, self.d
        if t > 27 or t < 22 or not quote['units']:
            return 0,0.,0.
        delay = max(o.delay-1, round(self.m.avgdelay + .45))
        if t+delay <= 27:
            return 0,0.,0.
        std, risk, _ = delivery_mix(t, delay, 0.)
        fast, risk2, _ = delivery_mix(t, delay, 1.)
        x = self.values[t]
        packed = o.boxes + min(sum(self.plan.shell[d:t]), sum(self.plan.cap[d:t]))
        remain = packed - sum(self.gq[d:t])
        if remain <= 0.:
            return 0,0.,0.
        base = self.m.safe_gifts[t]
        quantity = base*exp(self.m.uplift(2,self.r.cuts[2])+.6*self.m.feature[2])
        if quantity < 3.:
            return 0,0.,0.
        customer_pool = max(30., self.m.cal.g[t]+.018*self.m.cal.r[t], quantity*1.25)
        prob = clip(quantity/customer_pool, .04,.65)
        excess = max(0.,o.boxes-sum(self.gq[d:t+1]))
        material = (5*x+PACK)*clip(1.-excess/max(1.,quantity),0.,1.)
        keep = .95*(1.-self.m.return_rates[2])
        best = self.r.best_price(t,2,material)
        net = P[2]*best*keep
        gain = fast*(net*(1.-risk2)-9.8-material) - std*max(0.,net*(1.-risk)-4.6-material)
        worth = min(10.,prob*max(0.,gain)*.80)
        qty = int(min(quote['units'], customer_pool*.85, remain/prob))
        return qty, worth, (.84 if t+delay >= 29 else .55)


class Auctions:
    def __init__(self, fulfillment):
        self.f = fulfillment
        self.plan = fulfillment.plan
        self.o, self.m, self.d = fulfillment.o, fulfillment.m, fulfillment.d
        self.cash = max(0, self.plan.cash)

    def raw_order(self, quote):
        t = quote['due_day']
        o, plan, d = self.o, self.plan, self.d
        price = dollars(quote, 'floor_fen')
        value = plan.value(t)
        if t > N or value <= price or not quote['units']:
            return 0, 0., 0.
        available = self.cash*.01
        x = max(o.rec, price)
        recent = self.m.ledger.history[-10:]
        values = [dollars(h.xchg.get('raw', {}), 'floor_fen', price) for h in recent]
        typ = mean(values, price)
        change = self.m.ledger.supply_idx(d) - self.m.ledger.supply_idx(min(35,d+6))
        cheap = clip(typ-price + .012*change,-2.,3.)
        skippable = max(0, 34-d)
        reach = min(N, t + (3 if d < 29 else 6))
        # Determine the short-term minimum independently of long-term sales.
        projected = 0.
        for u in range(d, t):
            projected += plan.raw[u] - mixat(plan.r.routine[u], self.f.values[u])
            if u < 27:
                projected -= 5.*self.f.gq[u+1]
        projected = max(0., projected + 5.*max(0.,o.boxes-self.f.gq[d]))
        urgency = 0.
        for u in range(t, reach+1):
            projected += plan.raw[u] - mixat(plan.r.routine[u],self.f.values[u])
            if u < 27:
                projected -= self.f.gq[u+1]*5.
            urgency = max(urgency, -projected)
        rush = clip(urgency/max(1.,quote['units']*1.2),0.,1.)
        # Optional future purchases and direct wholesale sales are already in
        # plan.balance. Do not over-order against a single high-demand day.
        min_extra = .41 + .75*min(1.,skippable/10.) + .35*(d<=6)
        min_extra -= .52*rush + .21*cheap
        if d >= 30:
            min_extra += .66 + .13*(d-30)
        min_extra = max(.27,min_extra)
        if value < x + min_extra:
            return 0,0.,0.
        target = max(0.,-plan.slack(t,x+min_extra))
        unit_limit = max(0., min(quote['units'], available/max(price,.1)))
        speed = clip(.31 + .036*(d-23) + .16*cheap + .40*rush,.19,1.)
        if d >= 33:
            speed = .90
        want = min(unit_limit, target*speed)
        if d <= 2:
            want = min(want, unit_limit*.10 if cheap > 1.2 else 0)
        elif d <= 6:
            want *= .62
        # No salvage for spot purchases. Leave headroom to vary price in the
        # last week when we cannot respond to another daily report.
        if d >= 28:
            routine = sum(mixat(plan.r.routine[u], max(o.rec,x+.45)) for u in range(d,N+1))
            excess = max(0., .88*routine-sum(plan.raw))
            want = min(want, excess)
        if self.cash < 1000000 and d < 23:
            want = min(want, max(0., (self.cash*.01-3200.)/max(.1,price)))
        max_pay = min(plan.value(t,-want*.67)-.34, value-.32)
        return int(max(0.,want)), max_pay, clip(rush + .06*cheap + .05*max(0,d-29),0.,1.)

    def bid(self, key, quote, qty, value, urgency):
        floor_fen = quote['floor_fen']
        ceiling = int(value * 100)
        if qty < 1 or floor_fen > ceiling or ceiling <= 0:
            return None
        taken, missed = 0., 0.
        weight, lost_mark, win_mark = 0., 0., 10000.
        for h in self.m.ledger.history[-11:-1]:
            past = h.xchg.get(key) or {}
            up = h.auction.get(key) or {}
            if not past.get('units') or not up:
                continue
            k = .82**(self.d-h.d-1)
            other = max(0.,up['market_taken'] - up['won'])/past['units']
            taken += k*other
            weight += k
            submitted = h.act.get('reserve', {}).get(key)
            if submitted and submitted['units'] > 0:
                extra = submitted['bid_fen']-past['floor_fen']
                if up['won'] < min(past['units'],submitted['units'])*.96:
                    missed += k
                    lost_mark = max(lost_mark, k*(extra+8))
                elif other > .2:
                    win_mark = min(win_mark, extra+25*(1.-k))
        busy = (taken+.45)/(weight+1.)
        need = min(1.,qty/quote['units'])
        scale = {'raw':.047, 'shell':.094, 'freight':.15}[key]
        bump = {'raw':13.,'shell':9.,'freight':9.}[key]
        step = bump + scale*floor_fen
        factor = clip((busy+need-.81)*1.26,0.,1.)
        if missed > .3:
            factor = max(factor,.72)
        premium = step * (.16 + factor*.84) * (.52+.93*urgency)
        if busy+need < .78 and urgency < .60 and missed < .26:
            premium = 0.
        premium = max(lost_mark, min(premium, max(1.,win_mark*1.09)))
        premium = min(premium, (.28+.43*urgency)*(ceiling-floor_fen))
        price = min(ceiling, max(1, floor_fen + int(premium+.5)))
        if price <= 0 or price < floor_fen:
            return None
        return {'units':int(min(qty,quote['units'])), 'bid_fen':int(price)}

    def decide(self):
        offers = []
        for key, f in [('freight',self.f.freight_order), ('shell',self.f.shell_order), ('raw',self.raw_order)]:
            quote = self.o.xchg.get(key) or {}
            if not quote.get('units') or not (self.d < quote.get('due_day', 0) <= N):
                continue
            qty, limit, urgent = f(quote)
            bid = self.bid(key, quote, qty, limit, urgent)
            if bid:
                priority = limit*100./bid['bid_fen'] + .65*urgent
                offers.append((priority,key,bid))
        left = self.cash
        reserve = {}
        for _, key, item in sorted(offers, reverse=True):
            units = min(left // item['bid_fen'], item['units'])
            if units > 0:
                item['units'] = int(units)
                reserve[key] = item
                left -= units*item['bid_fen']
        return {'reserve': reserve, 'reserve_priority': list(reserve)} if reserve else {}


# Vary net prices and badge assignment independently. We need to identify
# elasticity early, while the raw and finished-gift buffers are still large.
# Each row contains price offsets, discounts, and which item to feature.
TESTS = (
    (( .020, .010, .000), (15,  0, 12), 1),
    (( .143,-.086, .083), ( 0, 14,  0), 0),
    ((-.079, .145, .124), ( 0, 15, 11), 2),
    (( .121, .090,-.096), (16,  0,  0), 1),
    ((-.082,-.070, .040), (15,  0,  0), 0),
    (( .008, .035,-.045), ( 0, 17, 17), 2),
)


class Shelf:
    def __init__(self, fulfillment):
        self.f = fulfillment
        self.r, self.m = fulfillment.r, fulfillment.m
        self.o, self.d = fulfillment.o, fulfillment.d
        self.test = self.d <= len(TESTS)
        self.cost = [self.f.x, 3.*self.f.x, self.f.gcost]
        self.hist = self.m.ledger.history[:-1]
        self.cuts = self.get_cuts()

    def get_cuts(self):
        if self.test:
            return list(TESTS[self.d-1][1])
        out = self.r.cuts[:]
        for i in range(3):
            if i == 2 and not self.o.boxes:
                out[i] = 0
                continue
            if self.d in (7,8,9) and i == (self.d-7):
                if self.m.uplift(i,17) >= -.12:
                    out[i] = 26
                continue
            # Occasionally retest the alternative before the last week. Avoid
            # using a big discount repeatedly if there is weak evidence for it.
            if 9 < self.d <= 31 and (self.d-i*3)%11 == 0:
                if abs(self.m.uplift(i,14)) < .125:
                    out[i] = 0 if out[i] else 11
            if out[i] >= 17 and len(self.hist) >= 3:
                consecutive = min(h.disc[i] for h in self.hist[-3:])
                if consecutive > 0 and self.m.uplift(i,out[i]) < .16:
                    out[i] = 0
        return out

    def limits(self, i, rare):
        if i == 2 and self.d >= 26:
            return .62, 1.52
        low = .84 if self.d <= 6 else .76 if self.d <= 12 else .70
        high = 1.28 if self.d <= 5 else 1.40 if self.d <= 11 else 1.54
        successful = [h.paid[i]/(100*P[i]) for h in self.hist if h.orders is not None and h.orders[i] >= 14]
        if successful:
            high = max(high,max(successful)+.097)
        high = min(1.89, high + (.20 if rare else 0.))
        if self.d >= 21 and i == 2:
            low = .67
        return low, high

    def adjust(self, i, p, rare=False):
        lo, hi = self.limits(i,rare)
        d = self.d
        if self.test and (not rare or i < 2):
            base = clip(p, .85, 1.26)
            # Early experiments are centered near the conventional shelf, not
            # at the extreme of a still highly uncertain fitted demand curve.
            blend = [.22,.33,.46,.55,.70,.77][d-1]
            offset = TESTS[d-1][0][i]
            if self.m.coeffs[i][0] > 5.5:
                offset *= .76
            p = 1. + blend*(base-1.) + offset
        elif d <= 32 and not rare and (i != 2 or d <= 22):
            phase = (d+3*i) % 8
            move = [0., .049, -.034, .0, .0, -.052, .045, .0][phase]
            p += move * min(1., 4.2/self.m.coeffs[i][0]) * (1. if d <= 16 else .67)
        return clip(p,lo,hi)

    def objective(self, prices, cuts, feature, available):
        """Expected contribution at the shelf, including joint stock limits."""
        d, m, r = self.d, self.m, self.r
        demand = r.volumes(d, prices, cuts, feature)
        need = demand[0] + 3.*demand[1]
        routine = expected_sales(need, available, sqrt(demand[0] + 9.*demand[1] + (.15*need)**2))
        fraction = routine/max(.001,need)
        gift = expected_sales(demand[2], self.o.boxes, sqrt(demand[2] + (.24*demand[2])**2))
        sold = (demand[0]*fraction, demand[1]*fraction, gift)
        result = 0.
        for i, p in enumerate(prices):
            margin = m.keep[d][i]*P[i]*p - m.ship[d][i] - self.cost[i] + r.credit(i,d)
            k = clip(round(p*100)-62, 0, len(r.grids[i])-1)
            result += sold[i]*margin*r.confidence[i][k]
        return result

    def optimize(self, initial, cuts, rare, available, features):
        bounds = [self.limits(i,rare[i]) for i in range(3)]
        active = ([0,1] if available else []) + ([2] if self.o.boxes else [])
        best = None
        for feature in features:
            prices = [clip(p,*limit) for p,limit in zip(initial,bounds)]
            score = self.objective(prices,cuts,feature,available)
            for step, radius in ((.03,4),(.01,3)):
                for i in active:
                    center = round(prices[i],2)
                    chosen = prices[i]
                    for j in range(-radius,radius+1):
                        prices[i] = clip(round(center+j*step,2),*bounds[i])
                        objective = self.objective(prices,cuts,feature,available)
                        if objective > score:
                            chosen, score = prices[i], objective
                    prices[i] = chosen
            if best is None or score > best[0]:
                best = score, prices, feature
        return best[1:]

    def today(self):
        o, d, m, r = self.o, self.d, self.m, self.r
        cuts, cost = self.cuts, self.cost
        prices = [r.best_price(d,i,cost[i]) for i in range(3)]
        demand = r.volumes(d,prices,cuts,-1)
        if o.boxes:
            mult = m.q0[d][2]*exp(m.uplift(2,cuts[2])+m.log_cross(2,prices,cuts))
            prices[2] = r.best_price(d,2,cost[2],mult,o.boxes)
        rare = [self.f.present < 1.28*(demand[0]+3*demand[1])]*2 + [o.boxes < demand[2]*1.16]
        prices = [self.adjust(i,p,rare[i]) for i,p in enumerate(prices)]
        if o.boxes <= 0:
            prices[2] = 1.07 if d <= 27 else 1.
            cuts[2] = 0
        demand = r.volumes(d,prices,cuts,-1)
        earn = [m.keep[d][i]*P[i]*prices[i]-m.ship[d][i]-cost[i]+r.credit(i,d) for i in range(3)]
        gain = []
        for i in range(3):
            inc = demand[i]*(exp(m.feature[i])-1.)
            if i == 2:
                inc = min(inc,max(0.,o.boxes - 1.04*demand[i]))
                if d > 27:
                    inc *= .2
            elif self.f.present < demand[0]+3*demand[1]:
                inc *= .23
            gain.append(inc*max(0.,earn[i]))
        feat = max(range(3),key=lambda i:gain[i])
        if self.test:
            testfeat = TESTS[d-1][2]
            if testfeat != 2 or (o.boxes and o.boxes > .8*demand[2]):
                feat = testfeat
        if feat == 2 and o.boxes:
            mult = m.q0[d][2]*exp(m.uplift(2,cuts[2])+m.log_cross(2,prices,cuts)+m.feature[2])
            if demand[2]*exp(m.feature[2]) > .71*o.boxes:
                p2 = r.best_price(d,2,cost[2],mult,o.boxes)
                prices[2] = max(prices[2],clip(p2,*self.limits(2,True)))
        # If the next lot is needed to keep the store open, ration the two
        # products together and allow tomorrow's report to revise the target.
        vol = r.volumes(d,prices,cuts,feat)
        run = self.f.packing(vol)
        available = max(0.,self.f.present-5.*run)
        if available < 1.05*(vol[0]+3.*vol[1]) and available > 0.:
            prices, feat = self.optimize(prices,cuts,[True,True,rare[2]],available,(feat,))
            vol = r.volumes(d,prices,cuts,feat)
        self.vol, self.prices = vol, prices
        action = shelf(prices,cuts)
        action.update(feature=SKU[feat], box_run=run)
        if self.f.express:
            action['delivery'] = 'express'
        return action

    def postseason(self, action):
        o, r, m = self.o, self.r, self.m
        cuts = self.r.cuts[:]
        cuts[2] = 0
        for i in range(2):
            if cuts[i] and m.uplift(i,cuts[i]) < .05:
                cuts[i] = 0
        spot = sum(o.spot)
        bid = action.get('reserve',{}).get('raw')
        if bid:
            spot += bid['units'] * .75
        raw = max(0.,o.raw - self.vol[0]-3*self.vol[1]) + spot
        junk = min(raw, min(o.spot_left, max(0., raw-spot)) + spot)
        q0 = [sum(m.q0[t][i] for t in range(36,N+1)) * exp(m.uplift(i,cuts[i]) + (m.feature[i] if i==0 else 0.)) for i in range(3)]
        val = self.f.plan.value(36)
        start = [r.best_price(36,i,val*USE[i]) for i in range(2)]
        price_g = r.best_price(36,2,0.,q0[2],max(0.,o.boxes-self.vol[2]),True) if o.boxes > self.vol[2] else 1.
        price_g = clip(price_g,.67,1.20)
        options = []
        for i in range(2):
            lo, hi = self.limits(i, val>=17.)
            prices = []
            for p,v,merit in self.r.grids[i]:
                if p < lo or p > hi or round(100*p)%2:
                    continue
                if abs(p-start[i]) > .37 and abs(p-self.prices[i]) > .23:
                    continue
                g = m.keep[36][i]*P[i]*p - m.ship[36][i]
                risk = .50*(p-self.prices[i])**2 + .65*(p-start[i])**2
                risk += .95*max(0.,1.-p-.22)**2
                prices.append((p,v*q0[i],g,exp(-risk)))
            if not prices:
                prices = [(1.,q0[i],.9*P[i]-4.6,1.)]
            options.append(prices)
        best, solution = -1.e20, [self.prices[0], self.prices[1], price_g]
        scenarios = ((.61,.08),(.78,.16),(.90,.18),(1.,.23),(1.13,.17),(1.31,.12),(1.57,.06))
        for ps,qs,rs,e0 in options[0]:
            for pf,qf,rf,e1 in options[1]:
                p = [ps,pf,price_g]
                s = qs*exp(m.log_cross(0,p,cuts))
                f = qf*exp(m.log_cross(1,p,cuts))
                use = s + 3*f
                if use < 1.e-6:
                    continue
                earn = (s*rs*e0+f*rf*e1)/use
                score = 0.
                for mult,wt in scenarios:
                    sold = min(raw,mult*use)
                    score += wt * (sold*earn+max(0.,raw-junk-sold)*o.rec)
                if score > best:
                    best, solution = score, p
        return shelf(solution,cuts)


_book = Ledger()


def policy(observation):
    o = _book.observe(observation)
    dm = Demand(_book, Calendar(_book))
    retail = Retail(dm)
    plan = Supply(retail)
    action, changes, expense = {}, {}, 0
    if o.d == 1:
        action, changes, expense = assignment(plan)
    elif o.c.get('offer') and o.d in (6,13,20,27):
        action, changes = wholesale(plan)
    if changes:
        plan = Supply(retail,changes,o.cash-expense)
    fulfill = Fulfillment(plan)
    shop = Shelf(fulfill)
    action.update(shop.today())
    action.update(Auctions(fulfill).decide())
    if o.d == 35:
        action['postseason'] = shop.postseason(action)
    o.log_action(action)
    return action


def decide(observation):
    """Return the final action for a single opening; no external I/O."""
    try:
        return policy(observation)
    except (KeyError, IndexError, AttributeError, TypeError, ValueError, ArithmeticError):
        # If a report is incomplete, do not risk a speculative trade. The
        # default shelf and omission of new commitments are always permitted.
        return {}
