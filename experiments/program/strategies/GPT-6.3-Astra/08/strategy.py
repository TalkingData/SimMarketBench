"""L1 launch.  All monetary amounts here are yuan; the prediction unit is a shipped order."""
from math import erf, exp, log, sqrt
from collections import defaultdict
from copy import deepcopy

SCENES = ('storage', 'quiet', 'pet', 'upkeep')
FEES = {'notes': 4100, 'video': 5200, 'search': 1600}
MAKE = {'demo': (4200, 1, 2), 'bench': (7900, 2, 4), 'diary': (7500, 2, 5)}
FIT = {  # broad priors, in the order of the four objections above
    'demo': (1.04, .74, .89, .78),
    'bench': (.99, 1.19, 1.15, 1.02),
    'diary': (1.07, .98, 1.09, 1.20),
}


def clip(x, lo, hi):
    return max(lo, min(x, hi))


def avg(v, alt=0.):
    return sum(v) / len(v) if v else alt


def idx(x):
    return log(clip(x/100., .3, 2.8))


def dot(x, y):
    return sum(a*b for a, b in zip(x, y))


def factor(A):
    """Cholesky; A contains the lower triangle of an SPD matrix."""
    L = []
    for i, row in enumerate(A):
        v = []
        for j, w in enumerate(L):
            v.append((row[j] - dot(v, w)) / w[j])
        v.append(sqrt(max(1.e-7, row[i] - dot(v, v))))
        L.append(v)
    return L


def forward(L, b):
    y = []
    for i, row in enumerate(L):
        y.append((b[i] - dot(row, y)) / row[i])
    return y


def back(L, z):
    x = list(z)
    for i in range(len(x)-1, -1, -1):
        row = L[i]
        v = x[i] / row[i]
        x[i] = v
        for j in range(i):
            x[j] -= row[j] * v
    return x


def reg(rows, posterior=False):
    # Small ridge fits in feature space. Each column already includes its prior scale.
    names = {}
    for w, y, x in rows:
        for key in x:
            names.setdefault(key, len(names))
    n = len(names)
    A = [[0.] * i + [1.] for i in range(n)]
    b = [0.] * n
    for w, y, x in rows:
        items = [(names[k], v) for k, v in x.items()]
        for i, u in items:
            b[i] += w * u * y
            for j, v in items:
                if j <= i:
                    A[i][j] += w * u * v
    L = factor(A)
    v = back(L, forward(L, b))
    coef = {k: v[i] for k, i in names.items()}
    if posterior:
        loss = sum(w * (y - inner(x, coef))**2 for w, y, x in rows)
        loss += dot(v, v) + 2 * sum(log(row[i]) for i, row in enumerate(L))
        return coef, names, L, loss
    return coef


def inner(x, coef):
    return sum(v * coef.get(k, 0.) for k, v in x.items())


class Record:
    """One observation per date, not one per appearance in a rolling report."""
    def __init__(self):
        self.open = {}
        self.sales = {}
        self.settled = {}
        self.surveys = {}
        self.cycle = {}
        self.plan = {}
        self.sent = []
        self.receipts = {}
        self.last_feed = {}
        self.made = {}

    def update(self, o):
        self.d = d = o['day']
        self.o = o
        self.open[d] = o
        self.cash = o['remaining_yuan']
        self.stock = o['stock_units']
        self.assets = o['assets']
        for r in o['retail']:
            if r['day'] < d:
                self.sales[r['day']] = r
        mat = o.get('retail_maturity')
        if mat:
            self.settled[mat['order_day']] = mat
        c = o.get('category_cycle')
        if c:
            for j in range(max(1, c['window_start']), min(d, c['window_end']+1)):
                self.cycle[j] = clip(idx(c['index']), -.55, .55)
        survey = o.get('research')
        if survey:
            self.surveys[survey['scene']] = survey
        for r in o['post_reports']:
            self.receipts[r['post_day'], r['id']] = r
        # The asset use counter is available one day before the platform report.
        self.posts = []
        for p in self.sent:
            k, t = p['id'], p['t']
            r = self.receipts.get((t, k))
            p['r'] = r
            if r is not None:
                p['won'] = r['won']
            elif p['c'] == 'search' and t == d - 1:
                p['won'] = self.assets.get(k, {}).get('uses', 0) > p['u']
            if p['c'] != 'search' or p['won']:
                self.posts.append(p)
        self.last = {s: -50 for s in SCENES}
        self.last_use = {}
        for p in self.posts:
            self.last[p['s']] = p['t']
            self.last_use[p['id']] = p['t']
        self.pool = {k: dict(a) for k, a in self.made.items()}
        self.pool.update(self.assets)

    def save(self, action):
        d = self.d
        self.plan[d] = action
        if 'produce' in action:
            a = action['produce']
            self.made[a['id']] = dict(scene=a['scene'], evidence=a['evidence'],
                    uses=0, ready_day=d+MAKE[a['evidence']][2], search_ready=False)
        for q in action.get('publish', ()):
            k, c, b = q['id'], q['channel'], q['bid_yuan']
            a = self.assets[k]
            media = self.o['media'][c]
            self.sent.append(dict(t=d, id=k, c=c, s=a['scene'], e=a['evidence'], u=a['uses'],
                gap=d-self.last[a['scene']], age=d-self.last_use.get(k, -50),
                quote=media['reference_yuan'], bid=b, won=b>0 and b>=media['reference_yuan'], r=None))
            if c != 'search':
                self.last_feed[k] = d
        return action

    def can_search(self, k):
        return (self.assets[k].get('search_ready', False)
                and 1 <= self.d-self.last_feed.get(k, -50) <= 10)

    def finalize(self, request):
        # Separate the business decision from the hard reservation rules.
        d, rem = self.d, self.cash
        act = {}
        a = request.get('produce')
        if a and a.get('scene') in SCENES and a.get('evidence') in MAKE:
            cost, shifts, lead = MAKE[a['evidence']]
            k = 'L'+str(d)
            if (k not in self.pool and d+lead <= 28 and shifts+self.o['production_load'] <= 2
                    and cost <= rem):
                act['produce'] = dict(id=k, scene=a['scene'], evidence=a['evidence'])
                rem -= cost
        taken = set()
        for q in request.get('publish', ()):
            k, c = q['id'], q['channel']
            if k in taken or k not in self.assets or self.assets[k]['ready_day'] > d or c not in FEES:
                continue
            b = max(0, int(q['bid_yuan']))
            if c == 'search' and (not b or not self.can_search(k)):
                continue
            cost = FEES[c] + b
            if cost <= rem:
                taken.add(k)
                act.setdefault('publish', []).append(dict(id=k, channel=c, bid_yuan=b))
                rem -= cost
        s = request.get('research')
        if s in SCENES and d <= 25 and rem >= 2200 and not self.o['research_pending']:
            act['research'] = s
        return self.save(act)


def features(o, s):
    m, c = o['market'][s], o['competitor'][s]
    return (clip(idx(m['shopping_search_index']), -.91, .84),
            clip(idx(m['conversation_index']), -.87, .84),
            clip((c['substitute_price_yuan']-699)/100., -1.45, 1.3),
            clip((c['repeated_claims']-100)/100., -.98, 1.5))


CHANNELS = ('notes', 'video', 'search')
HEATED_ORDERS = {'notes': 39., 'video': 46., 'search': 29.}
BASE_FRACTION = {'notes': .56, 'video': .50, 'search': 0.}
# Response profiles, in channel order. Their sums describe the lifetime effect.
PROFILES = (
    (.19, ((.68, .23, .09), (.79, .16, .05), (1.,))),
    (.38, ((.19, .26, .18, .14, .10, .07, .04, .02),
           (.35, .29, .18, .10, .05, .03), (.76, .17, .05, .02))),
    (.18, ((.035, .055, .065, .075, .085, .085, .08, .075, .07, .065,
            .06, .055, .05, .045, .04, .035, .025),
           (.04, .10, .13, .13, .12, .10, .09, .08, .07, .05, .04, .03, .02),
           (.25, .25, .17, .12, .08, .06, .04, .03))),
    (.15, ((0., .02, .08, .18, .25, .20, .13, .08, .04, .02),
           (0., .06, .12, .19, .24, .20, .13, .06),
           (.05, .20, .28, .25, .14, .08))),
    (.10, ((.19, .26, .18, .14, .10, .07, .04, .02),
           (.35, .29, .18, .10, .05, .03), (1.50, .03, -.17, -.14, -.11, -.07, -.04))),
)


def response_profiles(posts):
    # A common timing prior pools the first few experiments. Add mixed patterns
    # once both kinds of feed have been used, so each can have its own tail.
    feed_channels = {p['c'] for p, _, _ in posts if p['c'] != 'search'}
    if len(feed_channels) < 2:
        return PROFILES
    fast, medium, long, delayed, _ = (profiles for _, profiles in PROFILES)
    return (
        *((.72 * prior, profiles) for prior, profiles in PROFILES),
        (.10, (long[0], medium[1], medium[2])),
        (.07, (long[0], fast[1], medium[2])),
        (.07, (medium[0], fast[1], medium[2])),
        (.04, (delayed[0], medium[1], fast[2])),
    )


def cdf(x):
    return .5 * (1. + erf(x / sqrt(2.)))


class Auction:
    def __init__(self, book, channel):
        self.quote = max(1, book.o['media'][channel]['reference_yuan'])
        self.width = .18 if channel == 'search' else .17
        data = []
        for post in book.sent:
            r = post['r']
            if not r or not post['bid']:
                continue
            c = post['c']
            end = max(1, r['paid_yuan'] - FEES[c]) if r['won'] else post['bid']
            ratio = clip(log(end / max(1, post['quote'])), -.95, .95)
            weight = .965 ** (book.d - post['t']) * (1. if c == channel else .14)
            data.append((ratio, r['won'], weight))
        likelihoods = []
        for i in range(-12, 13):
            m = .045 * i
            likelihood = -.5 * (m / .17)**2
            for observed, won, weight in data:
                z = (observed - m) / self.width
                likelihood += weight * (-.5*z*z if won else log(max(1.e-8, cdf(-z))))
            likelihoods.append((likelihood, m))
        peak = max(v for v, m in likelihoods)
        weights = [(exp(v-peak), m) for v, m in likelihoods]
        total = sum(w for w, m in weights)
        self.centers = [(w/total, m) for w, m in weights]
        self.mean = sum(w*m for w, m in self.centers)
        self.spread = sqrt(self.width**2 + sum(w*(m-self.mean)**2 for w, m in self.centers))

    def outcomes(self, max_bid):
        if max_bid < 1:
            return ()
        levels = (-1.35, -.85, -.45, .0, .4, .8, 1.2, 1.65, 2.05)
        bids = {min(max_bid, max(1, round(self.quote * exp(self.mean+z*self.spread)))) for z in levels}
        outcomes = []
        for b in sorted(bids):
            cap = log(b/self.quote)
            win = sum(w*cdf((cap-m)/self.width) for w, m in self.centers)
            pay = self.quote*sum(w*exp(m+self.width**2/2)*cdf((cap-m)/self.width-self.width)
                                 for w, m in self.centers)
            outcomes.append((b, win, min(pay, b*win)))
        return outcomes


def delivery(o, c):
    return exp(.78 * idx(o['media'][c]['delivery_index']))


def raw_reach(o, c, u, won):
    age = .224 * min(u, 7) + .15 * max(0, u-7)
    return delivery(o, c)*exp(-age)*(1. if won else BASE_FRACTION[c])


class Reach:
    def __init__(self, book):
        self.targets = {}
        rows = []
        for p in book.posts:
            r = p['r']
            if not r:
                continue
            c, n = p['c'], r['views']
            if c == 'search' or not n:
                mode = c + '_visits'
                n = r['search_visits']
                scale = 650 if c == 'search' else 350
            else:
                mode = c
                scale = 26000 if c == 'notes' else 70000
            if n <= 0:
                continue
            reach = raw_reach(book.open[p['t']], c, p['u'], p['won'])
            y = clip(log(n/(scale*max(.001, reach))), -3.3, 3.3)
            x = self.columns(p['id'], p['s'], c, p['u'], p['won'], mode)
            self.targets[p['t'], p['id']] = (y, mode)
            rows.append((7.5 * .982**(book.d-p['t']), y, x))
        self.coef = reg(rows)

    @staticmethod
    def columns(k, s, c, u, won, mode):
        reuse = min(u, 7) / 3.
        return {('metric', mode): 1.3, ('asset', k): .25, ('scene', s): .12,
                ('reuse',): .34*reuse, ('reuse', c): .21*reuse,
                ('base', c): .32*float(not won)}

    def ratio(self, k, s, c, u, won, t=0):
        seen = self.targets.get((t, k))
        mode = seen[1] if seen else c
        x = self.columns(k, s, c, u, won, mode)
        expected = inner(x, self.coef) - 1.3*self.coef.get(('metric', mode), 0.)
        if seen:
            residual = seen[0] - inner(x, self.coef)
            expected += .42 * clip(residual, -.92, .92)
        return exp(clip(.83*expected, -1.05, .70))


def market_cycle(book, t):
    if t in book.cycle:
        return book.cycle[t]
    o = book.open.get(t, book.o)
    c = o.get('category_cycle')
    return 0. if not c else clip(idx(c['index']), -.55, .55)*exp(-.13*max(0, t-c['window_end']))


def market_scale(book, t, s):
    interest, _, price, _ = features(book.open.get(t, book.o), s)
    return exp(.30*interest + .22*price + .69*market_cycle(book, t))


def delivered_sales(book):
    rows = {}
    for t, report in book.sales.items():
        if t not in book.open:
            continue
        stock = book.open[t]['stock_units']
        if stock <= report['orders'] and not (t == 15 and stock < 1350):
            continue
        scenes = report['scene_orders']
        summed = sum(scenes.get(s, 0) for s in SCENES)
        scale = clip(report['orders'] / max(1, summed), .45, 2.0)
        rows[t] = {s: scale * scenes.get(s, 0) for s in SCENES}
    return rows


def anchors(book, observed):
    first = {s: 40 for s in SCENES}
    for p in book.posts:
        first[p['s']] = min(first[p['s']], p['t'])
    clean = {s: [observed[t][s]/market_scale(book, t, s) for t in observed if t < first[s]]
             for s in SCENES}
    typical = clip(avg([n for ns in clean.values() for n in ns], 17.), 1., 170.)
    return {s: clip((sum(v) + 1.6*typical)/(len(v)+1.6), .6, 225.) for s, v in clean.items()}


def lift_columns(k, s, e, c, won, own=1.):
    if own != 1.:
        return {('spill',): .14 / 3.}
    return {('all_lift',): .40, ('channel_lift', c): .43, ('scene_lift', s): .30,
            ('scene_channel', s, c): .30, ('evidence_lift', e): .20,
            ('asset_lift', k): .29, ('boost_lift', c): .20*float(won and c != 'search')}


class Demand:
    def __init__(self, book):
        self.b = book
        self.observed = delivered_sales(book)
        self.anchor = anchors(book, self.observed)
        self.typical = avg(list(self.anchor.values()), 17.)
        self.reach = Reach(book)
        self.predictions = {}
        posts = []
        for p in book.posts:
            amount = self.amount(p['id'], p['s'], p['e'], p['c'], p['u'], p['won'], p['gap'], p['t'])
            posts.append((p, amount, CHANNELS.index(p['c'])))
        self.exposures = posts
        fitted = []
        for prior, kernels in response_profiles(posts):
            rows = self.training_rows(posts, kernels)
            coef, names, L, loss = reg(rows, posterior=True)
            fitted.append((log(prior)-.31*loss, kernels, coef, names, L))
        peak = max(m[0] for m in fitted)
        total = sum(exp(m[0]-peak) for m in fitted)
        self.models = [(exp(value-peak)/total, kernels, coef, names, L)
                       for value, kernels, coef, names, L in fitted]
        self.pending = 0.
        for p, amount, ci in posts:
            context = lift_columns(p['id'], p['s'], p['e'], p['c'], p['won'])
            context[('spill',)] = .14
            start = book.d-p['t']
            pending_units = sum(w * (1. + inner(context, co)) * sum(ks[ci][start:36-p['t']])
                                for w, ks, co, _, _ in self.models)
            self.pending += amount * pending_units
        self.pending = max(0., self.pending)

    def trend(self, s, t, shopping):
        # Use mostly the current opening for search and a short average for feed posts.
        now = features(self.b.open.get(t, self.b.o), s)
        previous = [features(self.b.open[j], s) for j in range(t-4, t) if j in self.b.open]
        w_now = .77 if shopping else .57
        xs, conv, price, claims = (w_now*x + (1.-w_now)*avg([p[i] for p in previous], x)
                                  for i, x in enumerate(now))
        return exp((.58 if shopping else .29)*xs + (.035 if shopping else .12)*conv
                   + .23*price - .12*claims + .35*market_cycle(self.b, t))

    def evidence_scale(self, s, e, t):
        prior = FIT[e][SCENES.index(s)]
        survey = self.b.surveys.get(s)
        if not survey or not survey['sample'] or survey['field_day'] + 3 > t:
            return prior
        w = exp(-.055*max(0, t-survey['field_day']-3))
        n = survey['sample']+25.
        intent = (survey['near_term_intent']+8.5)/n
        proof = (survey['wants_verifiable_proof']+13.)/n
        adjustment = .43*log(clip(intent/.34, .4, 2.0))
        adjustment += (proof-.52)*(-.68 if e == 'demo' else .35)
        return prior*exp(w*adjustment)

    def amount(self, k, s, e, c, u, won, gap, t):
        o = self.b.open.get(t, self.b.o)
        overlap = 1. - (.065 if c == 'search' else .14)*exp(-.34*max(0, gap-1))
        size = clip(self.anchor[s]/max(1., self.typical), .35, 2.6)**.23
        return (HEATED_ORDERS[c] * raw_reach(o, c, u, won) * self.reach.ratio(k, s, c, u, won, t)
                * self.evidence_scale(s, e, t) * self.trend(s, t, c == 'search') * overlap * size)

    def baseline(self, t, s):
        o = self.b.open.get(t, self.b.o)
        search, conv, price, _ = features(o, s)
        cycle = market_cycle(self.b, t)
        y0 = self.anchor[s]*market_scale(self.b, t, s)
        y = max(3., y0)
        x = {('natural', s): max(3., .46*y), ('daily', t): .16*y,
             ('weekday', t % 7): .11*y, ('natural_search',): .21*y*search,
             ('natural_conversation',): .13*y*conv, ('natural_price',): .15*y*price,
             ('natural_cycle',): .44*y*cycle,
             ('natural_trend',): .15*y*(t-8)/15., ('scene_trend', s): .10*y*(t-8)/15.}
        return y0, x

    def training_rows(self, posts, kernels):
        rows = []
        for t, obs in self.observed.items():
            active = [(p, amount*kernels[i][t-p['t']]) for p, amount, i in posts
                      if 0 <= t-p['t'] < len(kernels[i])]
            for s in SCENES:
                y, x = self.baseline(t, s)
                weight = .979 ** (self.b.d-t) / (7.0 + 1.13*y + (.105*y)**2)
                for p, value in active:
                    own = s == p['s']
                    if own:
                        y += .97*value
                    else:
                        y += .01*value
                    for k, v in lift_columns(p['id'], p['s'], p['e'], p['c'], p['won'], float(own)).items():
                        x[k] = x.get(k, 0.) + v*value
                rows.append((weight, obs[s]-y, x))
        return rows

    def organic(self, t, s):
        y, x = self.baseline(t, s)
        return max(.4, y + sum(w*inner(x, co) for w, _, co, _, _ in self.models))

    def forecast(self, k, s, e, c, u, won, t, gap, uncertainty):
        j = CHANNELS.index(c)
        key = (k, s, e, c, won, t, uncertainty)
        cached = self.predictions.get(key)
        if cached is None:
            x = lift_columns(k, s, e, c, won)
            x[('spill',)] = .14
            center = spread = 0.
            for w, ks, co, names, L in self.models:
                horizon = sum(ks[j][:max(0, 36-t)])
                unit = horizon * clip(1. + inner(x, co), -.4, 3.8)
                center += w*unit
                if uncertainty:
                    b = [0.]*len(names)
                    variance = 0.
                    for col, v in x.items():
                        ix = names.get(col)
                        if ix is None:
                            variance += v*v
                        else:
                            b[ix] = v
                    z = forward(L, b)
                    spread += w*(unit*unit + horizon*horizon*(variance + dot(z, z)))
            cached = self.predictions[key] = center, sqrt(max(0., spread-center*center))
        amount = self.amount(k, s, e, c, u, won, gap, t)
        return cached[0]*amount, cached[1]*amount


class Economics:
    def __init__(self, b, demand):
        self.demand = demand
        self.b = b
        d = b.d
        # Today's inventory plus the day 15 receipt, not the value of unsold stock.
        supply = b.stock + (1350 if d < 15 else 0)
        if d == 15 and len(b.sales) == 14:
            supply = max(supply, 4150 - sum(r['orders'] for r in b.sales.values()))
        n = 36-d
        normal = 0.
        for s in SCENES:
            recent = [demand.organic(t, s)/market_scale(b, t, s)
                      for t in range(max(1, d-8), d) if t in b.open]
            level = .62 * avg(recent, demand.anchor[s]) + .38 * demand.anchor[s]
            typical = avg([market_scale(b, t, s) for t in b.open], 1.)
            normal += (.7+.3*typical)*level*n + min(3., n*.28)*(demand.organic(d, s)-level)
        remaining_effect = demand.pending
        self.capacity = supply - normal - remaining_effect
        noise = sqrt((normal*(.104 + .235/sqrt(d)))**2 + 3*max(1., normal) + (.35*remaining_effect)**2 + 100)
        self.noise = noise
        self.before_delivery = 1.
        if d < 15:
            need_before_delivery = (15-d)*(normal/n+15)
            self.before_delivery = clip(.2 + .8*b.stock/max(1., need_before_delivery), .2, 1.)
        self.fill = self.fill_probability(36.)
        self.returns = reg(self.return_rows())

    def fill_probability(self, orders, booked=0.):
        midpoint = booked + max(0., orders) / 2.
        return self.before_delivery * cdf((self.capacity-midpoint)/self.noise)

    @staticmethod
    def mix(e, c):
        return {('store',): .037, ('increment',): .060, ('ev',e): .040, ('format',c): .036}

    @staticmethod
    def refund_prior(e, c):
        return .10 + .046*(e == 'demo') + .022*(c == 'video') - .008*(e == 'bench')

    def return_rows(self):
        rows = []
        for t, batch in self.b.settled.items():
            n = batch['orders']
            if n < 1 or t not in self.b.open:
                continue
            organic = min(n, sum(self.demand.organic(t, s) for s in SCENES))
            x = defaultdict(float)
            x[('store',)] = .037*organic
            baseline = .085*organic
            shares = []
            for p, amount, i in self.demand.exposures:
                lag = t-p['t']
                if lag < 0:
                    continue
                mass = sum(w*max(0., ks[i][lag]) for w, ks, *_ in self.demand.models if lag < len(ks[i]))
                if mass > 0:
                    shares.append((p, mass*max(1., amount)))
            if shares:
                total = sum(v for p, v in shares)
                for p, mass in shares:
                    e, c = p['e'], p['c']
                    size = (n-organic)*mass/total
                    baseline += size*self.refund_prior(e, c)
                    for k, z in self.mix(e, c).items():
                        x[k] += size*z
            else:
                x[('store',)] = .037*n
                baseline = .085*n
            rows.append((1./(1.7+.14*n), batch['refunds']-baseline, x))
        return rows

    def margin(self, e, c, orders=36., booked=0.):
        r = clip(self.refund_prior(e, c)+inner(self.mix(e, c), self.returns), .018, .60)
        # A kept order nets 313, a returned one loses 65. If out of stock,
        # displacing an organic order can still increase the number of returns.
        fill = self.fill_probability(orders, booked)
        organic_refunds = clip(.085 + .037*self.returns.get(('store',), 0.), .02, .45)
        return (313.-378.*r)*fill - (1-fill)*max(0., r-organic_refunds)*378.


class Planner:
    def __init__(self, b):
        self.b = b
        self.m = Demand(b)
        self.v = Economics(b, self.m)
        self.now = b.d
        self.left = b.cash
        self.stats = defaultdict(int)
        for p in b.posts:
            self.stats[p['s']] += 1
            self.stats[p['c']] += 1
            self.stats[p['s'], p['c']] += 1
            self.stats[p['e']] += 1
        self.n = len(b.posts)
        self.auction = {c: Auction(b, c) for c in CHANNELS}
        self.price = {c: avg([max(1, op['media'][c]['reference_yuan']) for op in b.open.values()])
                       *exp(self.auction[c].mean) for c in CHANNELS}
        self.time = 29-b.d
        self.today = []
        self.booked = 0.
        self.daily = b.cash/self.time
        self.shadow = clip(.11 + (8000-self.daily)/11000, .0, .72)*min(1.,(self.time-1)/5.)
        self.explore = (.045 + .19/(1.+self.n/4.))*clip((self.time-1)/9., 0., 1.)

    def normal_price(self, c, heated):
        return FEES[c] + (.93*self.price[c] if heated else 0.)

    def new_asset(self, s, e):
        d, m, b = self.now, self.m, self.b
        t = d+MAKE[e][2]
        # Compare the production charge to a short series of placements.
        cash = self.left - MAKE[e][0]
        value = -MAKE[e][0]*(1.+self.shadow)
        first = 0.
        raw = 0.
        nb = min(4, 1+(28-t)//2)
        for u in range(nb):
            best = (-1.e9, 0., 0.)
            for c in CHANNELS:
                if not u and c == 'search':
                    continue
                for heated in ((True,) if c == 'search' else (True, False)):
                    cost = self.normal_price(c, heated)
                    if cost > cash:
                        continue
                    amount, _ = m.forecast('_', s, e, c, u, heated, t+u*2, 4 if u else 9, False)
                    # Revert today's traffic and price signals towards normal by delivery day.
                    amount /= delivery(b.o, c)*m.trend(s, t+u*2, c=='search')**.53
                    amount *= 1.13 if nb-u >= 2 else 1.05
                    before_fee = amount * self.v.margin(e, c, amount, self.booked + raw/265.)
                    best = max(best, (before_fee-cost*(1.+self.shadow), before_fee, cost))
            profit, gross, cost = best
            if u == 0:
                first = gross
            if profit < 0 and u > 0:
                break
            if cost <= 0:
                break
            cash -= cost
            value += profit * .90**u
            raw += gross * .90**u
        return value, first, raw

    def produce(self):
        b, d = self.b, self.now
        made = len(b.pool)
        free = 2-int(b.o['production_load'])
        if free <= 0 or self.left < 8300 or d > 26 or self.v.fill < .47:
            return None
        last_prod = max((t for t, a in b.plan.items() if 'produce' in a), default=-20)
        if made and d-last_prod < 2:
            return None
        early_second = (made == 1 and 3 <= d <= 6 and self.v.fill >= .77
                        and (self.today or self.n > 0))
        today_ids = {p['id'] for p in self.today}
        unused_now = [a for k, a in b.pool.items() if not a['uses'] and k not in today_ids
                      and a['ready_day'] >= d-3]
        enough_demand = self.n >= 5 and self.v.fill >= .84 and self.daily >= 5600
        if unused_now and (len(unused_now) >= 2 or not enough_demand
                           or any(a['ready_day'] <= d for a in unused_now)):
            return None
        if made == 1 and unused_now and not early_second and not any(p['r'] for p in b.posts):
            return None
        if made >= 2 and not enough_demand and self.n < 3:
            return None
        if made >= 3 and (d < 9 or self.left < 15500 or len(unused_now)*12000+15500 > self.left):
            return None
        options = []
        for s in SCENES:
            same = [a for a in b.pool.values() if a['scene']==s]
            if any(not a['uses'] for a in same) or (made < 3 and same):
                continue
            if same and min(a['uses'] for a in same)<2:
                continue
            for e, (cost, shifts, lead) in MAKE.items():
                if made == 0 and d <= 4 and e != 'demo':
                    continue
                if shifts > free or d+lead > 28 or self.left < cost+FEES['notes']:
                    continue
                value, first, gross = self.new_asset(s, e)
                if first <= 0 and value <= 0:
                    continue
                similar = sum(a['evidence']==e for a in same)
                penalty = gross*(.105*min(2, similar)+.04*len(same))
                if same:
                    n = min(a['uses'] for a in same)
                    penalty += .19*gross*exp(-.45*(n-2))
                bonus = 0.
                if made < 3:
                    bonus = 1000.*(not any(a['evidence']==e for a in b.pool.values()))
                if early_second:
                    bonus += 600.*(FIT[e][SCENES.index(s)] >= 1.14) - 250.*(lead-2)
                rank = value - penalty + bonus
                options.append((rank, value-penalty, first, s, e))
        if not options:
            return None
        rank, val, first, s, e = max(options)
        limit = 1250. + 1700.*len(unused_now)
        if made == 0 and d <= 5:
            limit = -1.e5
        elif early_second:
            limit = -1100.
        elif made == 1 and self.v.fill >= .70 and d <= 14:
            limit = -2450.
        elif made == 2 and not unused_now and self.n >= 3 and self.v.fill >= .75 and d <= 16:
            limit = -700.
        if made == 1 and self.n == 0 and not early_second:
            limit = max(0., limit)
        if val < limit:
            return None
        return dict(scene=s, evidence=e)

    def sale(self, k, asset, c, outcomes):
        s, e, u = asset['scene'], asset['evidence'], asset['uses']
        d, b = self.now, self.b
        gap = d-b.last[s]
        search = c == 'search'
        if (search and not b.can_search(k)) or FEES[c] > self.left:
            return None
        # Evaluate the two possible auction results separately. A search loss is
        # an expense with no delivery, not a cheap way of reaching the audience.
        def worth(heated):
            if not heated and search:
                return 0., 0., 0.
            count, std = self.m.forecast(k, s, e, c, u, heated, d, gap, True)
            info = self.explore * (1. if self.stats[s,c] == 0 else .54)
            margin = self.v.margin(e, c, count, self.booked)
            return (count+info*std)*margin, count*margin, count
        base, base_true, base_units = worth(False)
        full, full_true, full_units = worth(True)
        extra = full - base
        # Opportunity cost of using a fresh asset on a weak day.
        delivery_delta = log(delivery(b.o, c))
        quote_delta = log(max(1, self.auction[c].quote)/max(1., self.price[c]))
        waiting = clip((self.time-1)/4., 0., 1.)
        wait = max(0., -.60*delivery_delta+.28*quote_delta-.04) * max(full, 0.) * waiting
        exp_bonus = 0.
        if self.stats[c] == 0:
            exp_bonus += 1450.
        elif self.stats[c] == 1:
            exp_bonus += 420.
        if u == 0:
            exp_bonus += 950. + (700. if not self.stats[s] else 0.)
        if self.n == 0:
            exp_bonus += 1100.
        exp_bonus *= clip(1.45 - .09*self.n, .12, 1.) * waiting * self.v.fill
        if u and d-b.last_use.get(k, -50) == 1 and self.n <= 5:
            # The first releases carry more information when separated in time.
            wait += (2150. if self.n <= 2 else 1150.)*waiting
            if search and self.stats[s, c] == 1:
                wait += 1000.*waiting
        if gap < 2 and not search:
            wait += waiting*max(full, 0.)*.14
        elif gap < 3 and not search:
            wait += .053*waiting*max(full, 0.)
        best = None
        for bid, win, pay in outcomes:
            if search and (bid <= 0 or win < .36):
                continue
            if win and extra + .4*exp_bonus < .74*bid:
                continue
            cost = FEES[c] + pay
            net = base + win*extra - (1.+self.shadow)*cost
            pure = base_true + win*(full_true-base_true)-cost
            rank = net + exp_bonus*(win if search else 1.) - wait
            if rank <= 0.:
                continue
            if best is None or rank > best[0]:
                units = base_units + win*(full_units-base_units)
                best = (rank, pure, k, c, bid, s, max(0., units))
        return best

    def publish(self):
        d, b = self.now, self.b
        if not b.assets or self.left < 1601 or self.v.fill < .26:
            return []
        ready = [(k, a) for k, a in b.assets.items() if a['ready_day'] <= d]
        done = set()
        result = []
        slots = 1 if self.n < 3 else (2 if self.time > 3 else 4)
        second_floor = 1000. + 2300.*max(0., 1.-(self.daily-6000)/5000.)
        for _ in range(slots):
            outcomes = {c: [(0, 0., 0.), *self.auction[c].outcomes(self.left-FEES[c])]
                        for c in CHANNELS if self.left >= FEES[c]}
            choices = [option for k, a in ready if a['scene'] not in done
                       for c, candidates in outcomes.items()
                       if (option := self.sale(k, a, c, candidates)) is not None]
            if not choices:
                break
            rank, _, k, c, bid, s, units = max(choices)
            if result and self.time > 2 and rank < second_floor:
                break
            result.append(dict(id=k, channel=c, bid_yuan=bid))
            self.left -= FEES[c]+bid
            self.booked += units
            done.add(s)
        return result

    def action(self):
        req = {}
        if self.b.d == 1:
            p = self.produce()
            if p:
                req['produce'] = p
            return req
        self.today = self.publish()
        if self.today:
            req['publish'] = self.today
        p = self.produce()
        if p:
            req['produce'] = p
        return req


_BOOK = None


def decide(observation):
    """Return only validated reservations. A new launch always starts on day one."""
    global _BOOK
    day = observation['day']
    if _BOOK is None or day == 1 or day < _BOOK.d:
        _BOOK = Record()
    elif day in _BOOK.plan:
        return _BOOK.plan[day]
    b = _BOOK
    b.update(deepcopy(observation))
    if not 1 <= day <= 28 or b.cash < 1601 or (day > 15 and b.stock <= 0):
        return b.finalize({})
    return b.finalize(Planner(b).action())
