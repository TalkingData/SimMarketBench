"""Rolling revenue management for a ten-night convention hotel.

All learning is local to one set of 24 openings.  Prices and bid values
are in yuan, with channel and variable costs deducted in bid values.
"""
from bisect import bisect_right
from math import exp, log, sqrt, ceil

NIGHTS = range(15, 25)
PEAK = (17, 18, 22, 23)
SHOULDER = (16, 21)
KINDS = ('organizer', 'exhibitor', 'training')
CAP = 500
REF = (600, 665, 738, 720, 618, 592, 658, 735, 713, 604)
PACE = (9, 12, 17, 16, 10, 8, 12, 16, 15, 9)


def clip(x, lo, hi):
    return max(lo, min(hi, x))


def logistic(x):
    return 1 / (1 + exp(clip(-x, -45, 45)))


def mean(seq):
    return sum(seq) / max(1, len(seq))


def nights(q):
    return range(q['first'], q['first'] + len(q['rooms']))


def peer_price(pair):
    a, b = sorted(clip(p, 200, 2500) for p in pair)
    return a + min(47, (b - a) * .415)


def bulletin(obs):
    return clip(obs['bulletin']['index'] / 100, .48, 1.75)


def pickup_shape(d):
    # Prior on booking lead; learned corrections below.
    return (1.70, 1.75, 1.61, 1.47, 1.36, 1.27, 1.19, 1.12,
            1.05, .99, .935, .88, .83, .785, .745, .71, .68,
            .655, .63, .61, .59, .57, .55, .535)[clip(d, 0, 23)]


class History:
    def __init__(self):
        self.day = 0
        self.initial = {}
        self.peers = {n: [] for n in NIGHTS}
        self.indices = {}
        self.previous = {}
        self.last_rates = {}
        self.last_offers = {}
        self.last_held = {}
        self.samples = []
        self.by_night = {n: [] for n in NIGHTS}
        self.requests = {}
        self.bids = {}
        self.events = {}
        self.counters = {}
        self.reviewed = {}
        self.signed = {}
        self.confirmed = {}
        self.closed = {}
        self.outcomes = []
        self.failures = {}

    def read(self, obs):
        t = obs['round']
        rows = {b['night']: b for b in obs['board']}
        self.indices[t] = bulletin(obs)
        for n, b in rows.items():
            a = peer_price(b['peers'])
            self.initial.setdefault(n, a)
            self.peers[n].append(a)
        for q in obs['inquiries']:
            k = q['id']
            self.requests[k] = q
            self.bids.setdefault(k, [])
            r = q.get('reply') or {}
            if r.get('status') == 'counter':
                self.counters[k] = r
        receipt = obs.get('receipt') or {}
        if receipt and self.day == t - 1:
            events = receipt.get('actions', [])
            self.read_events(events, t - 1)
            self.read_pickup(rows, receipt.get('pickup', []), t - 1, events)
        self.day = t
        self.previous = rows
        self.last_held = {q['id']: q['held'] for q in obs['inquiries'] if q.get('held')}
        return rows

    def read_events(self, events, d):
        finished = {}
        for e in events:
            k, s = e['id'], e['status']
            self.events.setdefault(k, []).append((d, e))
            if s == 'reviewed':
                self.reviewed[k] = d
            elif s in ('revise', 'reply'):
                r = e['reply']
                if r['status'] == 'counter':
                    self.counters[k] = r
                if s == 'revise':
                    self.failures[k] = self.failures.get(k, 0) + 1
                    finished[k] = s
            elif s == 'signed':
                self.signed[k] = e['offer']
                finished[k] = s
                self.closed[k] = s
            elif s in ('expired', 'elsewhere'):
                self.closed[k] = s
                if k not in finished:
                    finished[k] = s
            elif s == 'confirmed':
                self.confirmed[k] = e['rooms']
        for k, s in finished.items():
            q = self.requests.get(k)
            history = self.bids.get(k)
            if not q or not history:
                continue
            start, offer = history[-1]
            if s == 'signed':
                offer = self.signed[k]
            if not offer['firm'] or offer['until'] < d:
                continue
            self.outcomes.append((k, offer, s, d, start))

    def read_pickup(self, rows, counts, day, events):
        # A revised/withdrawn offer may be freed before pickup.  A list
        # confirmation or end-of-day expiry cannot supply rooms until tomorrow.
        freed = {e['id'] for e in events if e['status'] in
                 ('elsewhere', 'revise', 'unavailable', 'closed')}
        limits = {n: b['free'] for n, b in self.previous.items()}
        for k, o in self.last_offers.items():
            if o['firm'] and k not in freed:
                for n, v in zip(nights(self.requests[k]), o['rooms']):
                    limits[n] = limits.get(n, 0) - v
        for k in freed:
            q = self.requests.get(k)
            if q and k in self.last_held:
                for n, v in zip(nights(q), self.last_held[k]['rooms']):
                    limits[n] = limits.get(n, 0) + v
        for n, b in self.previous.items():
            if n-15 >= len(counts):
                continue
            num = counts[n-15]
            if limits[n] <= 0 and num == 0:
                continue
            censored = num >= limits[n]
            if n in rows and rows[n]['free'] > 0 and num < limits[n]:
                censored = False
            p = self.last_rates.get(str(n), b['rate'])
            old = peer_price(b['peers'])
            new = peer_price(rows[n]['peers']) if n in rows else old
            other = old + .62 * clip(new - old, -135, 135)
            record = (day, n, num, p, other, self.indices[day], censored)
            self.samples.append(record)
            self.by_night[n].append(record)

    def save(self, action):
        self.last_offers = {o['id']: o for o in action.get('offers', [])}
        for k, offer in self.last_offers.items():
            self.bids[k].append((self.day, offer))
        self.last_rates = action.get('rates', {})


# A relative price model, a willingness-to-pay model and mixtures of the
# two. The ensemble spans smooth logit choice, steeper cutoffs, and weak
# price response.  Elasticities are fitted from the hotel's own sales.
# (log slope / 100 yuan, sales / saturation at parity, peer weight, prior)
MODELS = (
    (.19, .29, .78, .7), (.31, .33, .78, 1.1), (.44, .32, .78, 1.35),
    (.62, .34, .82, 1.25), (.85, .37, .85, .9), (1.16, .4, .88, .55),
    (1.65, .40, .93, .32), (2.45, .42, .98, .17),
    (.28, .22, .18, .36), (.46, .29, .26, .63), (.70, .36, .34, .53),
    (1.04, .4, .37, .30), (.22, .57, .65, .33), (.41, .58, .65, .47),
    (.77, .57, .72, .45), (1.34, .57, .78, .24),
    (.25, .08, .55, .33), (.40, .10, .68, .46), (.6, .13, .77, .44),
    (.9, .18, .83, .28), (.115, .25, .53, .23),
)


# Some markets have a broad willingness-to-pay plateau, while others
# respond continuously to discounts or lose traffic around a sharp cutoff.
MODELS += (
    (.22, .87, .24, .34), (.10, .947, .24, .36),
    (.052, .980, .22, .34), (.086, .971, .59, .27),
    (.20, .89, .80, .38), (.17, .94, .77, .27),
    (.48, .84, .64, .26), (.070, .89, .30, .20),
    (1.66, .63, .92, .28), (2.6, .58, .89, .23),
    (.30, 0., .50, .34, 'linear'), (.43, 0., .77, .30, 'linear'),
    (.21, 0., .22, .28, 'linear'),
    (1.14, 119., .37, .29, 'power'),
    (1.67, 91., .25, .39, 'power'),
    (2.19, 87., .67, .26, 'power'),
    (.91, 69., .76, .30, 'mixed'),
    (1.87, 52., .94, .22, 'mixed'),
)


def relative_pickup(model, price, center):
    slope, sat = model[:2]
    delta = price - center
    if len(model) == 4:
        return 1 / (sat + (1 - sat)*exp(clip(slope*delta/(100*(1-sat)), -32, 45)))
    shape = model[4]
    if shape == 'linear':
        a = 1 - slope*delta/100
        return min(3.0, .497525*(a+sqrt(a*a+.02)))
    if shape == 'power':
        tap = (258-delta)/sat
        ratio = max(95, center-60)/max(95, price-60)
        return min(3.35, ratio**slope)*logistic(tap)/logistic(258/sat)
    first = 1 / (.36 + .64*exp(clip(slope*delta/64, -32, 45)))
    second = logistic((144-delta)/sat) / logistic(144/sat)
    return .75*first + .25*second


def fit_model(model, data, today):
    # Negative-binomial working likelihood with an extra penalty on
    # divergence from the initial market and night-level forecasts.
    peer_weight = model[2]
    rows = []
    for j, y, x, w, price, peer, censored, age, base, offset in data:
        center = base + peer_weight*(peer-base)
        offset += log(relative_pickup(model, price, center))
        rows.append((j, y, x, w, censored, age, offset))
    level, lead = 0., 0.
    offsets = [0.]*10
    reg = 8.5
    for _ in range(6):
        sw, sx, sy = [0.]*10, [0.]*10, [0.]*10
        x2, xy = 0., 0.
        for j, y, x, w, censored, _, offset in rows:
            est = level + lead*x + offsets[j]
            mu = exp(clip(est + offset, -12, 7.3))
            if censored:
                if y <= mu:
                    continue
                w *= .57
            w *= mu / (1+.075*mu)
            z = est + clip(y/mu-1, -1., 5.)
            sw[j] += w
            sx[j] += w*x
            sy[j] += w*z
            x2 += w*x*x
            xy += w*x*z
        aa, ab, ay, bb, by = 2.6, 0., 0., 6.5 + x2, xy
        for j in range(10):
            k = 1 / (reg+sw[j])
            aa += sw[j]*reg*k
            ab += sx[j]*reg*k
            ay += sy[j]*reg*k
            bb -= sx[j]*sx[j]*k
            by -= sx[j]*sy[j]*k
        lead = clip((aa*by-ab*ay)/(aa*bb-ab*ab), -1.55, 1.8)
        level = clip((ay-ab*lead)/aa, -3.3, 2.8)
        offsets = [clip((sy[j]-level*sw[j]-lead*sx[j])/(reg+sw[j]), -1.45, 1.45)
                   for j in range(10)]
    loss = 2.6*level*level + 6.5*lead*lead + reg*sum(v*v for v in offsets)
    rw, res = [0.]*10, [0.]*10
    dispersion = 1/.075
    for j, y, x, w, censored, age, offset in rows:
        mu = exp(clip(level + lead*x + offsets[j] + offset, -12, 7.3))
        if censored:
            if y <= mu:
                continue
            w *= .57
        gain = y*log(y/mu) if y else 0.
        deviance = 2*(gain-(y+dispersion)*log((y+dispersion)/(mu+dispersion)))
        loss += w * (deviance if deviance <= 5 else 2*sqrt(5*deviance)-5)
        if age <= 7:
            ww = w * .70**(age-1) * mu/(1+.075*mu)
            rw[j] += ww
            res[j] += ww*clip(log((y+1)/(mu+1)), -.82, .82)
    recent = sum(res)/(sum(rw)+15)
    devs = [(res[j]-rw[j]*recent)/(rw[j]+12) for j in range(10)]
    return (loss, model, level, lead, offsets, recent, devs)


class Demand:
    def __init__(self, hist):
        self.hist = hist
        self.t = t = hist.day
        self.idx = hist.indices[t]
        self.avg_idx = mean(list(hist.indices.values()))
        self.base = []
        self.scale = []
        for n in NIGHTS:
            other = hist.initial.get(n, REF[n-15])
            # Part of cross-night and cross-market price variation is also
            # informative about the customers' own reservation prices.
            self.base.append(.50*REF[n-15]+.50*clip(other, 410, 1150))
            self.scale.append(PACE[n-15]*clip((other/REF[n-15])**.86,.74,1.43))
        data = []
        for d,n,y,p,peer,idx,censored in hist.samples:
            j = n-15
            lead = n-d
            x = log(pickup_shape(lead))
            mu = self.scale[j]*exp(x)*idx**.78
            weight = .64+.36*.94**(t-d-1)
            base = self.base[j] + 48*(idx-1)
            data.append((j,y,x,weight,p,peer,censored,t-d,base,log(mu)))
        fits = [fit_model(m, data, t) for m in MODELS]
        minloss = min(f[0] for f in fits)
        # Don't extrapolate with excessive confidence from one noisy day.
        temp = max(1.48, minloss/(max(8,len(data)-9)) * 1.45)
        weights = [f[1][3] * exp(max(-32, (minloss-f[0]) / (2*temp))) for f in fits]
        self.fits = [(w/sum(weights),f) for w,f in zip(weights,fits) if w > .001*max(weights)]
        self.slope = sum(w*f[1][0] for w,f in self.fits)
        self.peer_factor = sum(w*f[1][2] for w,f in self.fits)
        self.slope_sd = sqrt(sum(w*(f[1][0]-self.slope)**2 for w,f in self.fits))
        self.global_level = sum(w*f[2] for w,f in self.fits)
        self.cache = {}

    def peer_forecast(self, n, ahead):
        seq = self.hist.peers[n]
        now = seq[-1]
        # Blend individual trend and common trend; do not extrapolate
        # short-run peer reactions for the whole sales horizon.
        early = seq[max(0,len(seq)-5)]
        trend = (now-early) / max(1,min(4,len(seq)-1))
        horizon = min(ahead + .48, 4.0)
        return now + horizon*clip(trend*.51, -10, 14) + min(ahead,10)*1.45

    def curve(self, n, ahead=0):
        key = (n, ahead)
        if key in self.cache:
            return self.cache[key]
        j = n-15
        x = log(pickup_shape(n-self.t-ahead))
        idx = self.avg_idx+(self.idx-self.avg_idx)*.84**ahead
        peer = self.peer_forecast(n,ahead)
        base = self.base[j] + 48*(idx-1)
        parts = []
        for w, (_,m,a,b,offsets,rec,devs) in self.fits:
            center = base + m[2]*(peer-base)
            z = a + offsets[j] + x*(1+b) + (rec+devs[j])*.77**ahead
            level = self.scale[j] * idx**.78 * exp(clip(z,-3.5,2.7))
            parts.append((m,center,w*level))
        def predict(price):
            total = 0.
            for m,center,coef in parts:
                total += coef * relative_pickup(m, price, center)
            return max(.001, min(480., total))
        self.cache[key] = (peer,predict)
        return self.cache[key]


def guest_net(price):
    return .89 * price - 95


def team_net(price):
    return .98 * price - 95


def price_grid(peer):
    low = round(clip(.43 * peer, 230, 930))
    high = round(clip(1.95 * peer + 290, 1090, 4750))
    step = max(24, (high - low) // 43)
    return list(range(low, high, step)) + [high]


def sales_segments(grid, predict):
    # The upper concave envelope gives the successive values of capacity
    # for one selling day. A price dominated in both rooms and contribution
    # has no role in the allocation.
    hull = [(0., 0.)]
    for p in reversed(grid):
        q = predict(p)
        v = q * guest_net(p)
        if q <= hull[-1][0] + .003 or v <= hull[-1][1]:
            continue
        while len(hull) >= 2:
            x, y = hull[-1]
            a, b = hull[-2]
            if (v - y) * (x - a) <= (y - b) * (q - x):
                break
            hull.pop()
        hull.append((q, v))
    return [((b - a) / (y - x), y - x)
            for (x, a), (y, b) in zip(hull, hull[1:])]


class InventoryValue:
    def __init__(self, segments, scales):
        self.scales = scales
        self.rooms = [0.]
        self.revenue = [0.]
        self.margins = []
        for margin, rooms in sorted(segments, reverse=True):
            if rooms > .003 and margin > 0:
                self.rooms.append(self.rooms[-1] + rooms)
                self.revenue.append(self.revenue[-1] + margin * rooms)
                self.margins.append(margin)
        self.total = self.rooms[-1]

    def value_at(self, capacity):
        if capacity <= 0:
            return 0.
        if capacity >= self.total:
            return self.revenue[-1]
        i = bisect_right(self.rooms, capacity) - 1
        return self.revenue[i] + (capacity - self.rooms[i]) * self.margins[i]

    def value(self, capacity):
        return sum(weight * scale * self.value_at(capacity / scale)
                   for scale, weight in self.scales)

    def displacement(self, capacity, rooms):
        if rooms <= 0:
            return 0.
        return self.value(capacity) - self.value(capacity - rooms)


def show_rates(hist):
    priors = {'organizer': .89, 'exhibitor': .86, 'training': .9}
    masses = {k: 190. for k in KINDS}
    used = {k: p * masses[k] for k, p in priors.items()}
    for key, actual in hist.confirmed.items():
        q = hist.requests.get(key)
        offer = hist.signed.get(key)
        if q and offer and sum(offer['rooms']) > 0:
            kind = q['kind']
            asked = sum(offer['rooms'])
            mass = min(115., asked)
            masses[kind] += mass
            used[kind] += mass * clip(sum(actual) / asked, 0., 1.)
    return {k: clip(used[k] / masses[k], .5, .99) for k in KINDS}


def release_value(day, night, release):
    # The nearer the release to arrival, the smaller the amount that can
    # safely be treated as available in the advance-sales forecast.
    return clip((max(0, night - release) / max(1, night - day + 1))**.48, 0., 1.)


def recoveries(hist, rows, used):
    recovery = {n: 0. for n in rows}
    same_day = {n: 0. for n in rows}
    day = hist.day
    for k, q in hist.requests.items():
        hold = hist.last_held.get(k)
        signed = hist.signed.get(k)
        if k in hist.confirmed or k in hist.closed and not signed:
            continue
        offer = signed or hold
        if not offer:
            continue
        signing = 1. if signed else (.72 if k in hist.reviewed else .58)
        if hold and not signed and day >= hold['until']:
            signing *= .85
        for n, rooms in zip(nights(q), offer['rooms']):
            if n not in rows or not rooms:
                continue
            recovery[n] += rooms * (1 - signing) * release_value(day, n, offer['until'])
            recovery[n] += rooms * signing * (1 - used[q['kind']]) * release_value(day, n, offer['release'])
            if hold and not signed:
                same_day[n] += rooms * (1 - signing) * .24
    return recovery, same_day


class NightPlan:
    def __init__(self, demand, row, recovery, same_day):
        self.day = demand.t
        self.night = n = row['night']
        self.row = row
        self.recovery = recovery
        self.same_day = same_day
        self.slope_sd = demand.slope_sd
        self.peer, self.predict = demand.curve(n)
        self.grid = price_grid(self.peer)
        self.today = sales_segments(self.grid, self.predict)
        self.later = []
        for ahead in range(1, n - self.day + 1):
            peer, predict = demand.curve(n, ahead)
            self.later.extend(sales_segments(price_grid(peer), predict))
        remaining = n - self.day + 1
        exposure = min(1., (remaining - 1) / 8)
        learned = min(1., len(demand.hist.by_night[n]) / 14)
        spread = .16 + .26 * exposure * (1 - .46 * learned)
        self.scales = ((1 - spread, .24), (1., .50), (1 + spread, .26))
        self.all_sales = InventoryValue(self.today + self.later, self.scales)
        self.with_teams = self.all_sales

    def protect(self, groups):
        if groups:
            self.with_teams = InventoryValue(self.today + self.later + groups, self.scales)

    def team_cost(self, free, rooms, retained, release):
        usable_release = release_value(self.day, self.night, release)
        taken = rooms * (1 - (1 - retained) * usable_release)
        return self.with_teams.displacement(free + self.recovery, taken)

    def price(self, free, promised_recovery, future_teams):
        # Only currently free rooms can be sold today. Expected release of
        # old or newly promised rooms increases the capacity for later days.
        if free <= 0 and self.same_day < .3:
            return self.row['rate']
        on_sale = max(free, 0.) + min(12., self.same_day * .56)
        limits = self.scales if self.night > self.day else ((1., 1.),)
        future = InventoryValue(self.later + future_teams, limits)
        capacity = max(0., free) + self.recovery + promised_recovery
        baseline = future.value(capacity)

        def score(price):
            m = self.predict(price)
            spread = sqrt(m + .065 * m * m)
            gain = guest_net(price)
            value = 0.
            for change, w in ((-1.18, .28), (0., .44), (1.18, .28)):
                q = clip(m + change * spread, 0., on_sale)
                # Preserve the nonnegative mean for very sparse pickups.
                if m < 1.2 and change:
                    q = min(on_sale, m * (1.82 if change > 0 else .18))
                value += w * (q * gain + future.value(capacity - q) - baseline)
            return value

        best = max(self.grid, key=score)
        step = self.grid[1] - self.grid[0]
        lo = max(self.grid[0], best - step)
        hi = min(self.grid[-1], best + step)
        best = max([best] + list(range(lo, hi + 1, max(2, step // 6))), key=score)
        lead = self.night - self.day
        if lead >= 4 and free >= 42 and self.day <= 5:
            offsets = (-105, -36, 57, 153, 218, -61, 96)
            phase = (3 * self.night + 2 * self.day) % len(offsets)
            anchored = .38 * best + .62 * (self.peer + offsets[phase])
            trial = round(clip(anchored, best - 53, best + 168))
            if score(trial) >= .53 * score(best):
                best = trial
        elif lead >= 5 and free >= 58 and self.slope_sd > .10 and self.day <= 14:
            trial = best + (-31, 0, 39, 68, 0)[(self.night + 2 * self.day) % 5]
            if score(trial) >= .91 * score(best):
                best = trial
        return int(clip(best, self.grid[0], self.grid[-1]))


# Group sales. Work in fractions of each inquiry's stated target, so that
# feedback on large and small projects can be pooled despite seasonality.
def coverage(q, rooms):
    return sum(rooms) / sum(q['rooms'])


def coverage_penalty(q, rooms):
    frac = coverage(q, rooms)
    low = min(r/v for r, v in zip(rooms, q['rooms']))
    return .26*(1-frac) + .055*(1-low)


class GroupMarket:
    def __init__(self, hist, demand, rows):
        self.h = hist
        self.t = hist.day
        self.demand = demand
        self.rows = rows
        self.used = show_rates(hist)
        self.med = {kind: self.fit(kind) for kind in KINDS}
        self.bookings = self.future_inquiries()

    def fit(self, kind):
        # Regularised logistic fit of the effective threshold for winning
        # a full-coverage, flexible offer. Late losses are weaker signals.
        data = []
        for k, offer, outcome, d, start in self.h.outcomes:
            q = self.h.requests[k]
            cov = coverage(q, offer['rooms'])
            if cov < .57 and outcome != 'signed':
                continue
            weight = 1. if q['kind'] == kind else .48
            if start >= q['close'] and outcome != 'signed':
                weight *= .5
            if outcome == 'revise':
                weight *= .75
            if outcome == 'expired':
                weight *= .40
            if outcome != 'signed':
                weight *= cov**1.6
            ratio = (offer['rate']+.09*offer['fee']+.018*offer['deposit'])/q['target']
            ratio += coverage_penalty(q, offer['rooms'])
            data.append((ratio, float(outcome == 'signed'), weight))
        prior = {'organizer':1.034, 'exhibitor':1.046, 'training':1.025}[kind]
        x = prior
        for _ in range(5):
            g, h = (prior-x)*1.35, 1.35
            for r, y, w in data:
                p = logistic((x-r)/.057)
                g += .057*w*(y-p)
                h += w*p*(1-p)
            x = clip(x + g/h, .865, 1.18)
        return x

    def future_inquiries(self):
        # Unknown projects are only an option, not booked demand. Forecast
        # size using observed inquiries and attenuate for arrival, competition,
        # incompatible spans and the chance that the project is not suitable.
        h, t, rows = self.h, self.t, self.rows
        result = {n: [] for n in rows}
        seen = len(h.requests)
        if seen >= 42 or t >= 21:
            return result
        total = 6*174
        eq = 5*.84
        sumw = 5.
        for q in h.requests.values():
            total += clip(sum(q['rooms']), 20, 480)
            avg = mean([self.demand.base[n-15] for n in nights(q) if n in NIGHTS])
            w = .89**max(0,t-q['opened']-3)
            if avg > 0:
                eq += w*clip(q['target']/avg,.48,1.42)
                sumw += w
        # Later projects usually have shorter booking windows.
        typical = total / (6+seen)
        remaining = (42-seen) * min(1., (22-t)/9)
        # Infer the size of the remaining pipeline from bookings already
        # solicited, keeping a weak prior for markets with later inquiries.
        expected_seen = (0, .04, .066, .103, .151, .209, .273, .337,
                         .405, .473, .540, .604, .665, .722, .775, .821,
                         .863, .899, .931, .955, .976, .990)[t]
        activity = clip((seen / 42 + .083) / (expected_seen + .083), .07, 1.14)
        raw = remaining * typical * 1.39 * activity
        weights = {}
        for n in rows:
            lead = n-t
            event = 1.44 if n in PEAK else (1.06 if n in SHOULDER else .88)
            edge = .64 if n in (15,24) else 1.
            weights[n] = event * edge * (max(.0,lead-2.6) / 12)**1.27
        mass = max(2.,sum(weights.values()))
        wins = sum(1 for k in h.closed if k in h.signed)
        try_count = sum(1 for k in h.closed if any(o['firm'] for _,o in h.bids.get(k,())))
        win_rate = clip((wins+5.2)/(try_count+10), .27, .76)
        for n in rows:
            qty = min(345., raw * weights[n]/mass * win_rate * .87 * .68)
            if qty < 1:
                continue
            local = .62*self.demand.base[n-15]+.38*mean(self.demand.base)
            level = eq/sumw * local * mean(list(self.med.values()))
            for fraction, price in ((.21, 1.015), (.42,.913), (.37,.79)):
                result[n].append((.99*team_net(level*price),qty*fraction))
        return result

    def terms(self, q):
        # With no interest on cash and no post-list cancellations, a low
        # deposit costs us little and makes our proposal less restrictive.
        k = q['id']
        last = (q.get('reply') or {}).get('status')
        counter = self.h.counters.get(k)
        release = q['first']-1
        if counter:
            release = clip(counter['list_day'],q['close'],q['first']-1)
            if last == 'terms' or self.h.failures.get(k,0) >= 2:
                release = q['first']-1
        elif q['first']-q['close'] >= 4 and last not in ('terms','firm'):
            release = q['first']-2
        if self.h.failures.get(k) or last == 'terms':
            return release, 0, 0
        if counter:
            dep = min(round(q['target']*.045), counter['deposit'])
            return release, dep, min(round(q['target']*.018), dep)
        dep = round(q['target'] * (.052 if q['kind'] != 'training' else .036))
        return release, dep, round(.74*dep)

    def quote_price(self, q, rooms, equiv):
        # equiv: gross group price that would exactly cover displacement.
        k, target = q['id'], q['target']
        left = q['close'] - self.t
        bids = self.h.bids.get(k, [])
        status = (q.get('reply') or {}).get('status')
        counter = self.h.counters.get(k)
        failed = self.h.failures.get(k, 0)
        center = self.med[q['kind']] - coverage_penalty(q, rooms)
        last = bids[-1][1] if bids else None
        room_signal = coverage(q, rooms)
        scale = .057
        if counter:
            cap = counter['rate']/target
            center = clip(.4*center+.6*(cap+.03), cap-.042, cap+.049)
            scale = .043
        if status == 'firm' and last:
            center = max(center, last['rate']/target+.032)
        if status == 'terms':
            center -= .038
        center -= min(failed,2)*.022
        cost = equiv/target
        # Optimal price for logistic acceptance solves p-c = s/(1-Pr).
        # A chance to rebid increases the continuation value of a loss.
        continue_bonus = .022 if left >= 3 and not last else (.008 if left >= 1 else -.012)
        low = max(.73, cost)
        high = max(low,center+.32)
        for _ in range(12):
            z = (low+high)*.5
            if (z-cost) * logistic((z-center)/scale) < scale:
                low = z
            else:
                high = z
        ask = (low+high)*.5 + continue_bonus
        floor = clip(self.med[q['kind']]-.104, .82, 1.03)
        if room_signal < .90:
            floor -= .04
        if left <= 1:
            floor -= .018
        ask = max(floor,ask)
        if not last and not counter and left >= 2:
            ask = max(ask, self.med[q['kind']]-.067)
        if status == 'firm' and last:
            ask = last['rate']/target
        if status == 'terms':
            ask = min(ask, self.med[q['kind']]-.093)
        if counter:
            cap = counter['rate']/target
            ask = min(cap, max(ask, cap-(.024 if left <= 1 else .011)))
        if last and status != 'firm':
            old = last['rate']/target
            if failed or status == 'terms':
                ask = min(ask, old-(.048 if failed <= 1 else .065))
            elif status == 'counter':
                ask = min(ask, old-.012)
            elif last['firm']:
                ask = min(ask, old-.023)
        ask = max(cost+.015, ask, .67)
        price = max(1, round(target*ask))
        if counter and .98*counter['rate']-95 >= .98*equiv-95:
            price = min(price,counter['rate'])
        p = logistic((center-price/target)/scale)
        if counter and price > counter['rate']:
            p *= .34
        if room_signal < .96:
            p *= clip((room_signal-.38)/.58, .035,1.)**.9
        return price, p

    def choices(self, q, free, plans):
        k = q['id']
        target = q['target']
        ns = list(nights(q))
        maximum = [min(v,free[n]) for n,v in zip(ns,q['rooms'])]
        if not sum(maximum):
            return None
        release, deposit, fee = self.terms(q)
        used = self.used[q['kind']]
        quotes = [maximum]
        # Progressively remove rooms with the largest displacement. A full
        # bid is usually the most attractive to the buyer, but mixed spans
        # can justify offering less than requested on a sell-out night.
        rooms = maximum[:]
        wanted = sum(q['rooms'])
        base_cost = {}
        def cost(i, vol):
            key = (i,vol)
            if key not in base_cost:
                n = ns[i]
                base_cost[key] = plans[n].team_cost(free[n],vol,used,release)
            return base_cost[key]
        for frac in (.94,.86,.76,.64):
            extra = sum(rooms) - ceil(wanted*frac)
            if extra <= 0:
                continue
            first = True
            for _ in ns:
                if extra <= 0:
                    break
                alts = []
                for i,r in enumerate(rooms):
                    take = min(extra,r)
                    if take:
                        v = (cost(i,r)-cost(i,r-take))/take
                        alts.append((v,i,take))
                if not alts:
                    break
                val,i,take = max(alts)
                if first and val < used*team_net(target)*.88:
                    break
                first = False
                rooms[i] -= take
                extra -= take
            if rooms != quotes[-1]:
                quotes.append(rooms[:])
        best = None
        left = q['close']-self.t
        for rooms in quotes:
            total = sum(rooms)
            displacement = sum(cost(i,r) for i,r in enumerate(rooms))
            equiv = (95+(displacement/total-(1-used)*fee)/used)/.98
            price, prob = self.quote_price(q,rooms,equiv)
            increment = (team_net(price)*used+(1-used)*fee)*total - displacement
            # Option cost while a bid is being considered, even if it loses.
            penalty = (1-prob) * displacement * min(.051, .019+.008*left)
            utility = increment*prob - penalty
            if best is None or utility > best[0]:
                offer = dict(id=k,firm=True,rooms=rooms,rate=price,until=q['close'],
                             release=release,deposit=min(deposit,price),fee=min(fee,deposit,price))
                best = (utility,offer,prob,increment/total,equiv)
        return best

    def intention(self, q):
        k = q['id']
        release, dep, fee = self.terms(q)
        med = self.med[q['kind']]
        price = round(q['target']*clip(med-.039,.91,1.07))
        r = self.h.counters.get(k)
        if r:
            price = min(price,r['rate'])
        price = max(1,price)
        return dict(id=k,firm=False,rooms=list(q['rooms']),rate=price,
                    until=q['close'],release=release,deposit=min(price,dep),fee=min(price,dep,fee))

    def priority(self, q, choice):
        if not choice:
            return -1
        utility, offer, prob, margin, equiv = choice
        if utility <= 0:
            return -1
        urgency = 1 + .31/(1+q['close']-self.t)
        if q.get('reply'):
            urgency *= 1.16
        return utility / sum(offer['rooms'])**.52 * urgency

    def allocate(self, inquiries, plans):
        h, t = self.h, self.t
        free = {n: b['free'] for n,b in self.rows.items()}
        offered = []
        returning = {n: 0. for n in free}
        future = {n: self.bookings[n][:] for n in free}
        for n in free:
            plans[n].protect(self.bookings[n])
        queue = []
        for q in inquiries:
            k = q['id']
            if q.get('held') or k in h.closed or not q['opened'] <= t <= q['close'] < q['first']:
                continue
            if any(n not in free for n in nights(q)):
                continue
            pick = self.choices(q,free,plans)
            queue.append((self.priority(q,pick),k,q))
        for _,k,q in sorted(queue,reverse=True):
            pick = self.choices(q,free,plans)
            left = q['close']-t
            first_contact = not h.bids[k]
            firm = False
            if pick:
                utility, offer, prob, margin, equiv = pick
                frac = coverage(q,offer['rooms'])
                min_cov = .46 if left <= 1 else .63
                worthwhile = utility > 0 and prob >= (.058 if left <= 1 else .115)
                firm = worthwhile and frac >= min_cov
                if first_contact and left >= 3 and (prob < .44 or margin < .10*q['target'] or frac < .84):
                    firm = False
                if firm:
                    offered.append(offer)
                    # Some bids fail and some signed blocks shrink. Future
                    # booking opportunities depend on both types of return.
                    chance = clip(.13 + prob*.76, .18, .86)
                    hold_days = min(2,left)
                    for n,r in zip(nights(q),offer['rooms']):
                        free[n] -= r
                        returning[n] += r*(1-chance)*release_value(t,n,t+hold_days)
                        returning[n] += r*chance*(1-self.used[q['kind']])*release_value(t,n,offer['release'])
            if not firm and left > 0:
                if first_contact:
                    offered.append(self.intention(q))
                if pick and pick[0] > 0:
                    _,o,prob,_,_ = pick
                    for n,r in zip(nights(q),o['rooms']):
                        future[n].append((.91*team_net(o['rate']), r*.64*prob))
        return offered,free,returning,future


def strategy(hist, observation):
    rows = hist.read(observation)
    demand = Demand(hist)
    market = GroupMarket(hist,demand,rows)
    returns, same = recoveries(hist,rows,market.used)
    plans = {n:NightPlan(demand,b,returns[n],same[n]) for n,b in rows.items()}
    offers,free,coming,prospects = market.allocate(observation['inquiries'],plans)
    prices = {str(n):p.price(free[n],coming[n],prospects[n]) for n,p in plans.items()}
    return {'rates':prices,'offers':offers}


def checked(action, obs):
    today = obs['round']
    board = {b['night']: b['free'] for b in obs['board'] if b['night'] >= today}
    rates = {str(n): int(clip(action['rates'][str(n)],1,9007199254740991))
             for n in board if n in NIGHTS and str(n) in action['rates']}
    available = {q['id']:q for q in obs['inquiries'] if not q.get('held')}
    sent = []
    for o in action['offers'][:42]:
        q = available.pop(o['id'],None)
        if not q or len(o['rooms']) != len(q['rooms']):
            continue
        if not q['opened'] <= today <= o['until'] <= q['close']:
            continue
        if not o['until'] <= o['release'] < q['first']:
            continue
        if not 0 <= o['fee'] <= o['deposit'] <= o['rate'] <= 9007199254740991 or o['rate'] < 1:
            continue
        if not sum(o['rooms']) or any(not 0 <= x <= v for x,v in zip(o['rooms'],q['rooms'])):
            continue
        if o['firm']:
            if any(x > board.get(n,0) for n,x in zip(nights(q),o['rooms'])):
                continue
            for n,x in zip(nights(q),o['rooms']):
                board[n] -= x
        sent.append(o)
    return {'rates':rates,'offers':sent}


_state = None


def decide(observation):
    """Entry point. Only remember the observations for this market."""
    global _state
    day = observation['round']
    if _state is None or day == 1 or day != _state.day+1:
        _state = History()
    try:
        action = checked(strategy(_state,observation),observation)
        _state.save(action)
        return action
    except (KeyError, IndexError, ValueError, TypeError, ArithmeticError):
        # The empty action is legal even on the last night.
        _state = None
        return {}
