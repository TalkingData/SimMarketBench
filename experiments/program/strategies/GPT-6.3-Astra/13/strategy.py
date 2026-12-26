"""Cohort-based onboarding policy.  Only opening reports are used as input."""
from math import exp, log, log1p, sqrt, tanh

SOURCES = ('campus', 'office', 'creator')
ROUTES = ('blank', 'course', 'project', 'library', 'draft')
NATURAL = (1, 2, 4)
LIMIT = 9007199254740991


def clip(a, lo, hi):
    return max(lo, min(hi, a))


def sigmoid(x):
    return 1.0 / (1.0 + exp(-clip(x, -35., 35.)))


def dot(a, b):
    return sum(x*y for x, y in zip(a, b))


class Ledger:
    """Keep one cumulative row per source and registration day."""
    def __init__(self):
        self.cohort = {}
        self.through = {}
        self.consent = {}
        self.searches = {}

    def update(self, ob):
        d = self.d = ob['round']
        self.ob = ob
        self.through[d] = tuple(ob['rival_through_day'])
        self.consent[d-3] = tuple(ob['opted_in'])
        receipt = ob['receipt']
        for c in receipt.get('cohorts', ()):
            t, s = c['registered_day'], SOURCES.index(c['source'])
            self.cohort[t, s] = dict(c)
        if receipt:
            self.searches[d-1] = tuple(tuple(a) for a in receipt['searches'])
        self.rows = []
        for (t, s), c in sorted(self.cohort.items()):
            n = c['registrations']
            if n:
                self.rows.append((t, s, ROUTES.index(c['route']), c['imports']/n,
                                  c['price_yuan'], c))
        self._signals()

    def rival(self, t, s):
        # Test the actual status on each past business day, not the most
        # recent end date applied retroactively to the entire history.
        if t <= self.d:
            return float(self.through.get(t, (0, 0, 0))[s] >= t)
        if self.through[self.d][s] >= t:
            return 1.0
        return min(.15, .019*(t-self.d))

    def _signals(self):
        # In some markets the current route can itself affect what people
        # look for. Estimate a pooled display effect on log search ratios
        # from nearby days with different routes in the same source.
        raw = [{} for _ in SOURCES]
        top, den = 0., 2.2
        for t, s, k, x, p, c in self.rows:
            if t not in self.searches:
                continue
            a = self.searches[t][s]
            if not sum(a):
                continue
            count = sum(a)
            b = tuple(log(i + .7 + .009*count) for i in a)
            wt = count/(count+45)
            if k:
                for j in range(max(1, t-4), t):
                    if j not in raw[s]:
                        continue
                    l, u, h = raw[s][j]
                    if l and k != l:
                        v = .5*((b[k-1]-b[l-1])-(u[k-1]-u[l-1]))
                        w = wt*h/(t-j)**1.4
                        top += w*clip(v, -1.4, 1.4)
                        den += w
            raw[s][t] = k, b, wt
        bias = clip(top/den, -1.1, 1.1)
        self.mix = {}
        for s, data in enumerate(raw):
            prior = [.115]*4
            prior[NATURAL[s]-1] = .50
            prior[2] = .27
            signals = []
            for j, (k, b, w) in data.items():
                q = [exp(v - (bias if i+1 == k else 0.)) for i, v in enumerate(b)]
                total = sum(q)
                signals.append((j, [v/total for v in q], w))
            for t in range(1, self.d+1):
                # Smooth the row local to the cohort. Today's prediction
                # emphasizes the last couple of reports, not an all-time sum.
                a = [.39*x for x in prior]
                for j, q, w in signals:
                    delta = abs(j-min(self.d-1, t))
                    z = w*(.56**delta + .07*.87**delta)
                    for i in range(4):
                        a[i] += z*q[i]
                total = sum(a)
                self.mix[t, s] = (0.,) + tuple(x/total for x in a)


# A feature vector consists of a prior mean and a sparse map of loadings on
# independent N(0,1) coefficients. Same keys on different rows share effects.
def _prod(a, b):
    if len(a) > len(b):
        a, b = b, a
    return sum(v*b.get(k, 0.) for k, v in a.items())


def _forward(L, b):
    ret = []
    for i, row in enumerate(L):
        ret.append((b[i]-dot(row, ret))/row[i])
    return ret


class Fit:
    """Regularized log-rate model, solved in observation space."""
    def __init__(self, samples):
        # Cholesky of the marginal covariance. The noise term includes
        # both count noise and residual variation across cohorts.
        self.L = []
        self.X = []
        self.y = []
        for (mean, x), y, variance in samples:
            row = _forward(self.L, [_prod(x, r) for r in self.X])
            row.append(sqrt(max(1.e-10, _prod(x, x)+variance-dot(row, row))))
            self.L.append(row)
            self.X.append(x)
            self.y.append(y-mean)
        self.adjust()

    def adjust(self, offset=()):
        y = self.y
        if offset:
            y = [v-w for v, w in zip(y, offset)]
        self.innov = u = _forward(self.L, y)
        weights = u[:]
        self.coef = b = {}
        for i in range(len(u)-1, -1, -1):
            h = weights[i]/self.L[i][i]
            for j in range(i):
                weights[j] -= self.L[i][j]*h
            for k, v in self.X[i].items():
                b[k] = b.get(k, 0.) + v*h

    def predict(self, f):
        mu, x = f
        return mu + _prod(x, self.coef)

    def uncertainty(self, f1, f2):
        delta = dict(f1[1])
        for k, v in f2[1].items():
            delta[k] = delta.get(k, 0.)-v
        row = _forward(self.L, [_prod(delta, v) for v in self.X])
        return sqrt(max(0., _prod(delta, delta)-dot(row, row)))


# Features for four stages, on log rate scales. The reuse and purchase
# regressions have offsets based on observed upstream results. Use partial
# rather than full offsets: not every new save/reuse is a qualified lead.
SAVE, REUSE, BUY, KEEP = range(4)
SAVE_TO_REUSE = .54
REUSE_TO_BUY = .83
SAVE_TO_BUY = .045
BASE = (
    (.43, .46, .46),
    (.15, .17, .17),
    (.020, .035, .032),
    (.87, .91, .89),
)


def rate(y, n):
    return (y+.5)/(n+1.)


def features(book, stage, t, s, k, x, z, p):
    q = (p-99.)/30.
    # Search shares are a clue to task mix, not a label of the best route.
    share = book.mix[t, s][k]
    match = .32*tanh((share-.25)/.32) if k else -.21
    natural = float(k == NATURAL[s])
    r0 = book.rival(t, s)
    r3 = book.rival(t+3, s) if stage >= REUSE else 0.
    r7 = book.rival(t+7, s) if stage >= BUY else 0.
    when = .38*r0 + .16*r3 + .46*r7
    a = stage
    mu = log(BASE[a][s])
    mu += (.37, .72, .36, .06)[a]*match
    mu += (.016, .035, .024, .002)[a]*natural
    if not k:
        mu -= (.055, .025, .02, .005)[a]
    # Full assignment versus no assignment. Most uncertainty is in how
    # much of the extra early engagement actually survives each stage.
    # Mixture in rate space: attenuate extrapolation when all the
    # observed import fractions are small.
    x = log1p(.53*x)/log1p(.53)
    mu += (.21, .247, .127, .009)[a]*x
    mu += (.0, .116, -.023, -.009)[a]*z
    mu += (.0, .06, .014, .008)[a]*min(z, 1.-z)
    mu += (.0, -.008, (-.083, .055, .019)[s], -.031)[a]*q
    mu -= (.016, .047, .207, .024)[a]*when
    if a == BUY:
        mu -= .065*when*q
    elif a == KEEP:
        mu -= .018*max(0., q)

    route_sd = (.108, .19, .159, .046)[a]
    f = {
        'all': (.31, .41, .56, .075)[a],
        ('source', s): (.236, .32, .412, .064)[a],
        ('route', k): .68*route_sd,
        ('match', s, k): route_sd,
        'search': (.36, .53, .44, .091)[a]*match,
        ('search', s): (.24, .35, .28, .072)[a]*match,
        'trend': (.057, .084, .13, .038)[a]*(t-7.)/10.,
        ('trend', s): (.052, .077, .11, .03)[a]*(t-7.)/10.,
        ('day', t): (.026, .038, .072, .019)[a],
        ('week', t%7): (.02, .034, .044, .01)[a],
    }
    if x:
        f['imports'] = (.133, .191, .15, .035)[a]*x
        f['imports', s] = (.16, .221, .175, .04)[a]*x
        f['imports', s, k] = (.053, .085, .082, .029)[a]*x
    if z and a >= REUSE:
        f['message'] = (.0, .119, .101, .031)[a]*z
        f['message', s] = (.0, .102, .083, .03)[a]*z
        f['partial'] = (.0, .152, .128, .033)[a]*min(z, 1.-z)
    if q:
        f['price'] = (.038, .055, .101, .041)[a]*q
        f['price', s] = (.016, .024, .119, .025)[a]*q
        if a == KEEP:
            f['premium'] = .043*max(0., q)
    if r0 or r3 or r7:
        f['rival0'] = (.067, .096, .149, .026)[a]*r0
        f['rival3'] = (.0, .108, .085, .014)[a]*r3
        f['rival7'] = (.0, .0, .187, .036)[a]*r7
        f['rival', s] = (.047, .083, .155, .034)[a]*when
        if a == BUY:
            f['comp_price'] = .115*when*q
    return mu, f


def make_fits(book):
    samples = [[], [], [], []]
    prices = []
    for t, s, k, x, p, c in book.rows:
        n = c['registrations']
        sv, ru, sub, ret = (c[h] for h in ('saves', 'reuses', 'subscriptions', 'retained'))
        m = book.consent.get(t, (0, 0, 0))[s]
        z = (c['reminders'] or 0)/max(m, 1)
        ls = log(rate(sv, n))
        samples[SAVE].append((features(book, SAVE, t, s, k, x, 0, p), ls,
                              .032**2 + (1-rate(sv, n))/(sv+.5)))
        if ru is None:
            continue
        lr = log(rate(ru, n))
        y = lr - SAVE_TO_REUSE*(ls-log(.45))
        # Whole-cohort contrast, including non-recipients. The subset
        # reusing after a reminder includes organic visits as well.
        samples[REUSE].append((features(book, REUSE, t, s, k, x, z, p), y,
                               .057**2 + max(.23, 1.-rate(ru, n))/(ru+.5)))
        if sub is None:
            continue
        y = log(rate(sub, n))-REUSE_TO_BUY*(lr-log(.16))-SAVE_TO_BUY*(ls-log(.45))
        samples[BUY].append((features(book, BUY, t, s, k, x, z, p), y,
                             .085**2 + max(.6, 1.-rate(sub, max(ru, sub)))/(sub+.48)))
        prices.append(p)
        if ret is not None and sub:
            r = (ret+1.6)/(sub+1.8)
            samples[KEEP].append((features(book, KEEP, t, s, k, x, z, p), log(r),
                                  .019**2 + max(.043, 1.-r)/(ret+1.4)))
    return [Fit(rows) for rows in samples], prices


# Demand curves are in log ratios to 99. Marginalize the nuisance
# coefficients (source, early funnel, acquisition mix, etc.) when comparing
# these curves. The data here are the subscription cohorts only.
def _curves():
    for width, a in ((10., .091), (17., .16), (28., .157), (43., .082)):
        for mid, b in zip((73., 89., 104., 119., 134., 149., 169.),
                          (.055, .105, .18, .25, .218, .135, .057)):
            yield a*b, (0, mid, width)
    for slope, weight in zip((.004, .007, .010, .013, .016, .021, .029, .041),
                             (.05, .115, .195, .226, .17, .126, .084, .034)):
        yield .18*weight, (1, slope, .0)
    for kink, a in zip((69, 79, 89, 99, 109, 119, 129, 149),
                       (.03, .1, .16, .27, .14, .16, .09, .05)):
        for slope in (.012, .025, .05):
            yield .22*a/3, (2, kink, slope)
        for step in (.43, 1.18):
            yield .11*a/2, (3, kink, step)


def _demand(c, p):
    kind, a, b = c
    if kind == 0:
        return log1p(exp((99-a)/b))-log1p(exp((p-a)/b))
    if kind == 1:
        # Finite pool of potential customers at low prices.
        return min(.77, a*(99-p))
    if kind == 2:
        return .0047*(99-p)+min(1.5, b*(max(0, 99-a)-max(0, p-a)))
    return .0056*(99-p)+b*(int(99>a)-int(p>a))


PRICE_GRID = tuple(range(49, 155, 5)) + (159,)
CURVES = tuple(_curves())
TABLE = {p: tuple(_demand(c, p) for _, c in CURVES) for p in PRICE_GRID}


class Demand:
    def __init__(self, fit, prices):
        # Whiten once per distinct price rather than once per curve.
        xs = sorted(set(prices))
        for p in xs:
            if p not in TABLE:
                TABLE[p] = tuple(_demand(c, min(399, p)) for _, c in CURVES)
        rows = [_forward(fit.L, [float(x == p) for x in prices]) for p in xs]
        h = [dot(row, fit.innov) for row in rows]
        G = [[dot(a, b) for b in rows] for a in rows]
        lw = []
        for i, (mass, c) in enumerate(CURVES):
            z = [TABLE[p][i] for p in xs]
            ll = dot(z, h)-.5*dot(z, [dot(w, z) for w in G])
            lw.append(log(mass)+.89*ll)
        peak = max(lw)
        ws = [exp(y-peak) for y in lw]
        normalizer = sum(ws)
        self.prob = [w/normalizer for w in ws]
        self.mean = {p: dot(u, self.prob) for p, u in TABLE.items()}
        fit.adjust([self.mean[p] for p in prices])
        self.log_ratio = {}
        for p in PRICE_GRID:
            mu = self.mean[p]
            # Blend geometric and arithmetic posterior predictions. Avoid
            # betting on very high prices supported by only a small tail.
            um = log(sum(w*exp(x) for w, x in zip(self.prob, TABLE[p])))
            self.log_ratio[p] = .61*mu + .39*um


class Forecast:
    """Predict rates per registrant, and value before discretionary costs."""
    def __init__(self, book):
        self.b = book
        mature = [c for *_, c in book.rows if c['subscriptions'] is not None]
        self.bought = sum(c['subscriptions'] for c in mature)
        self.opportunities = sum(c['reuses'] for c in mature)
        self.leads = sum(c['registrations'] for c in mature)
        self.empty = self.bought == 0 and self.leads >= 450 and len(mature) >= 3
        settled = [c for c in mature if c['retained'] is not None]
        self.returned = sum(c['refunds'] for c in settled)
        self.kept = sum(c['retained'] for c in settled)
        self.fits, prices = make_fits(book)
        self.dem = Demand(self.fits[BUY], prices)
        self.d = book.d

    def predict(self, s, k, x, z, p=99, t=None, actual=None):
        if t is None:
            t = self.d
        def val(stage):
            f = features(self.b, stage, t, s, k, x, z, p)
            return self.fits[stage].predict(f)
        ls = val(SAVE) if actual is None else log(actual)
        ls = min(-.005, ls)
        lr = min(val(REUSE)+SAVE_TO_REUSE*(ls-log(.45)), ls+.01)
        lb = val(BUY)+REUSE_TO_BUY*(lr-log(.16))+SAVE_TO_BUY*(ls-log(.45))
        if p != 99:
            lb += self.dem.log_ratio.get(p, self.dem.mean.get(p, 0.))
        lk = clip(val(KEEP), -1.4, -.004)
        return ls, lr, min(lb, lr-.04), lk

    def value(self, s, k, x, z, p=99, t=None, actual=None):
        ls, lr, lb, lk = self.predict(s, k, x, z, p, t, actual)
        return exp(lb)*(.96*p*exp(lk)-9.)

    def price(self, routes, imports, z):
        # Space early high/low tests across different acquisition days.
        # In particular, don't wait until the first refund to test price.
        trial_prices = (79, 109, 99, 119, 89, 89, 69, 99)
        if self.d <= len(trial_prices):
            return trial_prices[self.d-1]
        n = self.b.ob['registrations']
        if not sum(n):
            return 99
        if self.empty and self.opportunities >= 45:
            # All quotations seen so far may exceed willingness to pay.
            if self.d <= 10:
                return 59
            return 49 if self.d % 2 else 69
        outcomes = [0.]*len(PRICE_GRID)
        for s in range(3):
            k = routes[s]
            for x, cnt in ((0, n[s]-imports[s]), (1, imports[s])):
                if cnt <= 0:
                    continue
                # The non-demand part is piecewise linear in price on
                # the latent log scale. Bound extrapolated elasticities.
                v = self.predict(s, k, x, z, 99)
                hi = self.predict(s, k, x, z, 129)
                lo = self.predict(s, k, x, z, 69)
                slope = .5*(hi[2]-lo[2]-self.dem.log_ratio[129]+self.dem.log_ratio[69])
                slope = clip(slope, -.38, .149)
                for i, p in enumerate(PRICE_GRID):
                    q = (p-99)/30.
                    b = min(v[1]-.04, v[2]+self.dem.log_ratio[p]+slope*q)
                    h = hi[3]-v[3] if p>99 else v[3]-lo[3]
                    keep = exp(clip(v[3]+clip(h, -.26, .015)*q, -1.4, -.004))
                    outcomes[i] += cnt*exp(b)*(p*.96*keep-9.)
        # Modest safeguard outside tested prices; tie-break at natural
        # price points, near the usual quote when the curve is flat.
        def merit(i):
            p = PRICE_GRID[i]
            edge = max(69-p, p-119, 0)/30.
            prior = -.021*edge**2 - .006*((p-94)/30.)**2
            if p%10==9:
                prior += .006
            if p == 99:
                prior += .003
            return outcomes[i]*exp(prior)
        return PRICE_GRID[max(range(len(PRICE_GRID)), key=merit)]


# In the opening test block, alternate high and low exposure *within* a
# source. Vary message coverage independently of the migration assignment.
REMINDER_TESTS = ((0., .5, .5), (1., 0., 1.), (.5, 1., 0.),
                  (0., .5, .5), (1., 1., 0.), (.5, 0., 1.))


def messages(model):
    b = model.b
    t = b.d-3
    out = [0]*3
    if t < 1 or model.empty:
        return out
    for s, m in enumerate(b.ob['opted_in']):
        if m == 0:
            continue
        c = b.cohort.get((t, s))
        if t <= len(REMINDER_TESTS):
            out[s] = round(m*REMINDER_TESTS[t-1][s])
            continue
        if not c or not c['registrations']:
            out[s] = m//2
            continue
        n = c['registrations']
        p, k, x = c['price_yuan'], ROUTES.index(c['route']), c['imports']/n
        sv = rate(c['saves'], n)
        def reward(count):
            z = count/m
            v = model.value(s, k, x, z, p, t, sv)
            return v-.12*count/n
        choices = [0, round(m*.5), m]
        out[s] = max(choices, key=reward)
    return out


def select_routes(model, z):
    b, d = model.b, model.d
    if d == 1:
        return list(NATURAL)
    routes = []
    for s in range(3):
        counts = [0]*5
        for t, j, k, x, p, c in b.rows:
            if s == j:
                counts[k] += 1
        q = b.mix[d, s]
        vals = [log(max(.001, model.value(s, k, .2, z))) for k in range(5)]
        # Prefer plausible alternatives for early tests. Rotate their dates
        # by source, so as not to alias a route change with a price change.
        for k in range(5):
            if not counts[k] and d <= 11:
                vals[k] += .041*(12-d)/10
        natural = NATURAL[s]
        if d == (2, 5, 3)[s] and counts[natural] == d-1:
            others = [k for k in range(1, 5) if k != natural]
            a = max(others, key=lambda j: q[j]+.047*(j == 3))
            if (q[a] >= .225 or q[natural] <= .418 or
                    (a == 3 and q[a] >= .128 and q[natural] < .53)):
                vals[a] = max(vals[a], vals[natural]+.02)
        chosen = max(range(5), key=vals.__getitem__)
        if not counts[3] and d == (6, 7, 5)[s] and q[3] >= .104:
            if vals[3] > vals[chosen]-.22:
                chosen = 3
        routes.append(chosen)
    return routes


def allocate(model, routes, z, p):
    b = model.b
    d, regs = b.d, b.ob['registrations']
    slots = b.ob['import_slots']
    imp = [0]*3
    if not slots or model.empty:
        return imp
    # Estimate incremental value per migration. For partial coverage use
    # the mixture of assisted and unassisted cases, not their total value.
    gain = []
    for s, k in enumerate(routes):
        v0 = model.value(s, k, 0., z, p)
        v1 = model.value(s, k, 1., z, p)
        gain.append(v1-v0-1.60)
    # If supply is abundant, still leave control cohorts so that a
    # mere correlation between volume and sales cannot justify spend.
    if d <= 5:
        target = (1, 2, 0, 1, 2)[d-1]
        if d >= 4 and gain[target] < -.60:
            target = max(range(3), key=gain.__getitem__)
        if d <= 3 or gain[target] > -.65:
            gain[target] = max(1., max(gain)+1.)
            if d <= 3 or slots >= .55*sum(regs):
                imp[target] = min(slots, regs[target])
                return imp
    for s in sorted(range(3), key=gain.__getitem__, reverse=True):
        if gain[s] <= 0.:
            break
        imp[s] = min(slots, regs[s])
        slots -= imp[s]
    return imp


def _plan(b):
    model = Forecast(b)
    # If even the cheapest early test has produced only refunds, do
    # not pay to acquire further negative-margin orders.
    if model.kept == 0 and model.returned >= 45:
        return [ROUTES[k] for k in NATURAL], [0]*3, [0]*3, (69 if b.d <= 13 else 149)
    z = .60 if b.d <= 18 else 0.
    rem = messages(model)
    routes = select_routes(model, z)
    imp = allocate(model, routes, z, 99)
    p = model.price(routes, imp, z)
    if p != 99 and b.d > 5:
        imp = allocate(model, routes, z, p)
    return [ROUTES[k] for k in routes], imp, rem, p


_ledger = None


def decide(observation):
    """One call per opening. No IO, external files or random state."""
    global _ledger
    ob = observation
    if _ledger is None or ob['round'] == 1:
        _ledger = Ledger()
    try:
        _ledger.update(ob)
        routes, imp, rem, p = _plan(_ledger)
    except (ArithmeticError, ValueError, LookupError, TypeError):
        # A missing lagged row must not cause a missed action.
        routes = [ROUTES[k] for k in NATURAL]
        imp, rem, p = [0]*3, [m//2 for m in ob['opted_in']], 99
    # Contract guard in integer fen, after all statistical decisions.
    cash = int(ob['cash_fen'])
    slots = int(ob['import_slots'])
    for s in range(3):
        rem[s] = max(0, min(LIMIT, int(rem[s]), ob['opted_in'][s], cash//12))
        cash -= 12*rem[s]
    for s in range(3):
        imp[s] = max(0, min(LIMIT, int(imp[s]), slots, ob['registrations'][s], cash//160))
        cash -= 160*imp[s]
        slots -= imp[s]
    return {'routes': routes, 'imports': imp, 'reminders': rem,
            'price_yuan': max(1, min(LIMIT, int(p)))}
