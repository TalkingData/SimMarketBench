"""Daily offer selection for the three-store group-buying campaign."""

from bisect import bisect_right
from itertools import product
from math import exp, log, log1p, sqrt


STORES = ('office', 'mall', 'street')
MEALS = ('lunch', 'dinner', 'party')
CONTENTS = ('menu', 'visit', 'occasion')
LIST_PRICE = (49, 109, 189)
KITCHEN = (21, 48, 88)
TABLE = (1, 2, 4)
GROUPS = tuple(product(range(3), range(3), range(3), (False, True)))
ZERO = (0,) * 6
ORGANIC = ((62, 36, 19), (42, 51, 27), (46, 44, 25))
WEEKEND = ((-0.37, -0.22, -0.11), (0.10, 0.23, 0.26), (0.00, 0.10, 0.14))
CONTENT_FIT = ((0.14, 0.04, -0.09), (0.04, -0.06, 0.14), (-0.05, -0.08, 0.24))
PRICE_MODELS = (
    (3.35, 2.90, 0.95, 0.52),
    (1.80, 1.15, 0.60, 0.24),
    (4.85, 5.70, 1.40, 0.24),
)
MEDIA_MODELS = ((0.54, 395.0, 0.48), (0.31, 650.0, 0.27), (0.71, 240.0, 0.25))
DEMAND_MODELS = tuple(product(PRICE_MODELS, MEDIA_MODELS))


def _clamp(value, low, high):
    return max(low, min(high, value))


def _weekend(day):
    return (day - 1) % 7 >= 5


def _flat(rows):
    return tuple(number for row in rows for number in row)


def _context(obs, market):
    day = obs['round']
    traffic = tuple(log(_clamp(index / 100.0, 0.12, 3.0)) for index in obs['district_index'])
    peers = tuple(
        log(_clamp(LIST_PRICE[m] / price, 0.70, 1.78)) if price and end >= day else None
        for m, (price, end) in enumerate(zip(obs['peer_prices_yuan'], obs['peer_through_day']))
    )
    recent = tuple(market.actions[d][1] for d in range(day - 1, max(0, day - 4), -1)
                   if d in market.actions)
    return day, traffic, peers, recent


def _base(group, ctx):
    s, m, c, net = group
    day, traffic, _, recent = ctx
    weekend = _weekend(day)
    lift = log(ORGANIC[s][m]) + 0.94 * traffic[s] + CONTENT_FIT[m][c]
    lift += WEEKEND[s][m] if weekend else 0.0
    lift += (0.11, 0.135, 0.15)[m] + (0.04 if c == 1 else 0.0) if net else 0.0
    if s == 0 and c == 1:
        lift += 0.055
    features = [
        (('market',), 0.77), (('store', s), 0.33), (('meal', m), 0.37),
        (('store meal', s, m), 0.27), (('content', c), 0.23),
        (('meal content', m, c), 0.16), (('store content', s, c), 0.13),
        (('traffic',), 0.48 * traffic[s]), (('traffic store', s), 0.22 * traffic[s]),
        (('trend',), 0.18 * (day - 1) / 20.0),
    ]
    # A recent post may already have reached much of the same audience.
    for j, penalty, variation in ((0, 0.073, 0.103), (1, 0.037, 0.092), (2, 0.112, 0.15)):
        exposure = sum(weight for prev, weight in zip(recent, (1.0, 0.49, 0.21))
                       if group[j] == prev[j])
        lift -= penalty * exposure
        features.append((('exposure', j), variation * exposure))
    if weekend:
        features.extend(((('weekend',), 0.21), (('weekend store', s), 0.20)))
    if net:
        features.extend(((('network',), 0.30), (('network store', s), 0.16),
                         (('network meal', m), 0.13), (('network content', c), 0.12)))
    return lift, features


def _price_terms(meal, price, ctx):
    relative = log(price / LIST_PRICE[meal])
    above = max(0.0, relative)
    rival = ctx[2][meal]
    gap = _clamp(relative + rival, -0.75, 0.95) if rival is not None else 0.0
    # The offer can lose some visibility when it is dearer than an active peer.
    dearer = (0.5 + 0.5 * _clamp(gap / 0.095, -1.0, 1.0)) if rival is not None else 0.0
    features = [
        (('price',), 1.78 * relative), (('high price',), 2.10 * above),
        (('meal price', meal), 0.83 * relative),
    ]
    if rival is not None:
        features.extend(((('peer pressure',), 0.65 * rival), (('peer gap',), 0.81 * gap),
                         (('peer premium',), 0.27 * dearer)))
    return relative, above, rival, gap, dearer, features


def _price_mean(terms, model):
    relative, above, rival, gap, dearer, _ = terms
    slope, extra, competition, _ = model
    adjustment = -slope * relative - extra * above
    if rival is not None:
        adjustment -= competition * (0.36 * rival + 0.86 * max(0.0, gap) + 0.21 * dearer)
        adjustment += competition * 0.16 * max(0.0, -gap)
    return adjustment


def _media_features(group, media):
    if not media:
        return ()
    s, m, _, _ = group
    spend = log1p(media / 420.0)
    return (
        (('media',), 0.36 * spend), (('early media',), 0.20 * media / (240.0 + media)),
        (('store media', s), 0.083 * spend), (('meal media', m), 0.083 * spend),
    )


def _media_mean(media, model):
    slope, scale, _ = model
    return slope * log1p(media / scale)


def _dot(row, features):
    return sum(row.get(key, 0.0) * value for key, value in features)


def _forward(lower, rhs):
    result = []
    for i, row in enumerate(lower):
        result.append((rhs[i] - sum(a * b for a, b in zip(row, result))) / row[i])
    return result


def _backward(lower, rhs):
    result = [0.0] * len(rhs)
    for i in range(len(rhs) - 1, -1, -1):
        result[i] = (rhs[i] - sum(lower[j][i] * result[j] for j in range(i + 1, len(rhs)))) / lower[i][i]
    return result


class _Demand:
    def __init__(self, reports, day):
        self.rows = []
        lower = self.lower = []
        samples = []
        for ctx, group, price, media, limit, predicted, sold in reports:
            if limit <= 0:
                continue
            noise = 0.235 ** 2 + 1.0 / (sold + 3.0) + (0.011 * (day - ctx[0])) ** 2
            target = log(sold + 0.72)
            if sold >= limit:
                if predicted > 1.32 * sold:
                    continue
                target += 0.16
                noise += 0.33 ** 2
            mean, features = _base(group, ctx)
            price_terms = _price_terms(group[1], price, ctx)
            features.extend(price_terms[-1])
            features.extend(_media_features(group, media))
            similarities = [_dot(row, features) for row in self.rows]
            values = _forward(lower, similarities)
            values.append(sqrt(max(1e-8, noise + sum(v * v for _, v in features) - sum(x * x for x in values))))
            lower.append(values)
            self.rows.append(dict(features))
            samples.append((target - mean, price_terms, media))

        self.coefficients = []
        likelihoods = []
        for price_model, media_model in DEMAND_MODELS:
            residual = [y - _price_mean(price_terms, price_model) - _media_mean(media, media_model)
                        for y, price_terms, media in samples]
            whitened = _forward(lower, residual)
            likelihoods.append(log(price_model[-1] * media_model[-1]) - 0.47 * sum(v * v for v in whitened))
            weights = _backward(lower, whitened)
            coefficients = {}
            for weight, row in zip(weights, self.rows):
                for key, value in row.items():
                    coefficients[key] = coefficients.get(key, 0.0) + weight * value
            self.coefficients.append(coefficients)
        peak = max(likelihoods)
        weights = [exp(value - peak) for value in likelihoods]
        total = sum(weights)
        self.weights = tuple(0.965 * value / total + 0.035 / len(weights) for value in weights)

    def _part(self, features):
        effects = tuple(_dot(row, features) for row in self.coefficients)
        projection = _forward(self.lower, [_dot(row, features) for row in self.rows])
        return effects, projection, sum(value * value for _, value in features)

    def group(self, group, ctx):
        base, features = _base(group, ctx)
        effects, projection, variance = self._part(features)
        return tuple(base + effect for effect in effects), projection, variance

    def price(self, meal, price, ctx):
        terms = _price_terms(meal, price, ctx)
        effects, projection, variance = self._part(terms[-1])
        return tuple(_price_mean(terms, model[0]) + effect for model, effect in zip(DEMAND_MODELS, effects)), projection, variance

    def media(self, group, media):
        effects, projection, variance = self._part(_media_features(group, media))
        return tuple(_media_mean(media, model[1]) + effect for model, effect in zip(DEMAND_MODELS, effects)), projection, variance


class _Market:
    def __init__(self):
        self.day = 0
        self.actions = {}
        self.sales = []
        self.batches = {}
        self.arrivals = {}
        self.service = {}
        self.actual = {}
        self.forecasts = {}
        self.last = None
        self.observation = None

    def read(self, obs):
        day = obs['round']
        yesterday = day - 1
        receipt = obs.get('receipt', {})
        if receipt and day > self.day:
            if yesterday in self.actions:
                self.sales.append((*self.actions[yesterday], receipt['sold']))
            if 'seat_sessions' in receipt and 'walk_in_requests' in receipt:
                self.actual[yesterday] = (_flat(receipt['seat_sessions']), _flat(receipt['walk_in_requests']))
            for batch in receipt.get('batches', ()):
                issued = batch['issue_day']
                old = self.batches.get(issued, {})
                age = yesterday - issued
                if 1 <= age <= 4:
                    preferred = tuple(a - b for a, b in zip(_flat(batch['requested_sessions']),
                                                            _flat(old['requested_sessions']) if old else ZERO))
                    previous = old.get('requests', 0)
                    self.arrivals[issued, age] = (batch['requests'] - previous, preferred)
                if age >= 1:
                    served = tuple(a - b for a, b in zip(batch['by_store'], old.get('by_store', (0, 0, 0))))
                    repeat = batch['repeat_orders'] - old.get('repeat_orders', 0)
                    if sum(served) or repeat:
                        self.service[issued, yesterday] = served, repeat
                self.batches[issued] = batch
        self.forecasts[day] = tuple(_flat(row) for row in obs['seat_forecast'])
        self.day = day

    def sold(self, issued):
        batch = self.batches.get(issued)
        if batch is not None:
            return batch['sold']
        return next((row[-1] for row in reversed(self.sales) if row[0][0] == issued), 0)

    def group(self, issued):
        record = self.actions.get(issued)
        if record is not None:
            return record[1]
        batch = self.batches[issued]
        return (STORES.index(batch['store']), MEALS.index(batch['meal']),
                CONTENTS.index(batch['content']), batch['network'])


# A request can be missed for lack of a table, so model requests rather than
# redemptions. The latter are used to estimate the separate repeat process.
DELAYS = ((0.43, 0.28, 0.18, 0.11), (0.32, 0.30, 0.23, 0.15), (0.24, 0.28, 0.27, 0.21))
RETURNS = (0.07, 0.28, 0.34, 0.31)


def _prior_rates(group, issued):
    s, m, c, net = group
    q = (0.74, 0.70, 0.66)[m] + (0.0, 0.023, 0.007)[c] + 0.052 * net
    weights = []
    for lag, mass in enumerate(DELAYS[m], 1):
        if _weekend(issued + lag):
            mass *= (0.78, 1.19, 1.34)[m]
            mass *= (0.79, 1.08, 1.04)[s]
        weights.append(mass)
    return tuple(q * x / sum(weights) for x in weights)


def _pool_match(g, h):
    s, m, c, n = g
    t, k, b, r = h
    return (0.085 + 0.245 * (m == k) + 0.13 * (s == t) + 0.115 * (n == r)
            + 0.105 * (c == b) + 0.16 * (s == t and m == k) + 0.16 * (g == h))


class _Behavior:
    def __init__(self, market):
        self.history = []
        self.cache = {}
        for issued in sorted(set(market.actions) | set(market.batches)):
            age = market.day - 1 - issued
            sold = market.sold(issued)
            if age < 1 or sold <= 0:
                continue
            g = market.group(issued)
            b = market.batches.get(issued, {})
            req = tuple(market.arrivals.get((issued, k), (0, ZERO))[0] for k in range(1, 5))
            pref = _flat(b['requested_sessions']) if b else ZERO
            repeat_exposures = sum(sum(served) * sum(RETURNS[:market.day - 1 - date])
                                   for (d, date), (served, _) in market.service.items() if d == issued)
            self.history.append((g, sold, age, _prior_rates(g, issued), req, pref,
                                 repeat_exposures, b.get('repeat_orders', 0)))

    def estimates(self, group, issued):
        if (group, issued) in self.cache:
            return self.cache[group, issued]
        s, m, c, net = group
        nominal = _prior_rates(group, issued)
        rate_num = [90.0 * p for p in nominal]
        rate_den = [90.0] * 4
        # Shrink towards an overall delay shape while estimating the eventual
        # request fraction separately. New batches contribute only observed lags.
        q_num = 73.0 * sum(nominal)
        q_den = 73.0
        other_num = 31.0 * 0.29
        other_den = 31.0
        cross_counts = [3.5] * 3
        midday_num = 28.0 * (0.85, 0.29, 0.22)[m]
        midday_den = 28.0
        repeat_num = 52.0 * ((0.25, 0.20, 0.19)[m] + (0.03 if c == 1 else 0.0))
        repeat_den = 52.0
        for g, sold, age, priors, req, pref, eligible, repeat in self.history:
            affinity = _pool_match(group, g)
            weight = affinity ** 2 * min(1.0, 185.0 / sold)
            fraction = sum(priors[:age]) / sum(priors)
            q_num += weight * sum(req)
            q_den += weight * sold * fraction
            for j in range(min(4, age)):
                w = (0.14 + 0.60 * (g[1] == m) + 0.26 * affinity) * min(1.0, 185.0 / sold)
                rate_num[j] += w * req[j] * (nominal[j] / priors[j]) ** 0.68
                rate_den[j] += w * sold
            count = sum(pref)
            if net and g[3] and count:
                w = 0.12 + 0.56 * (g[0] == s) + 0.32 * (g[1] == m)
                other_num += w * (count - sum(pref[2*g[0]:2*g[0]+2]))
                other_den += w * count
                if s == g[0]:
                    for t in range(3):
                        cross_counts[t] += w * sum(pref[2*t:2*t+2])
            if g[1] == m and count:
                w = 0.24 + 0.76 * affinity
                midday_num += w * sum(pref[::2])
                midday_den += w * count
            repeat_num += weight * repeat
            repeat_den += weight * eligible
        cross = _clamp(other_num / other_den, 0.005, 0.94) if net else 0.0
        elsewhere = sum(cross_counts) - cross_counts[s]
        loc = [1.0 - cross if i == s else cross * cross_counts[i] / elsewhere for i in range(3)]
        midday = _clamp(midday_num / midday_den, 0.015, 0.985)
        shares = tuple(p * a for p in loc for a in (midday, 1.0 - midday))
        raw = [a / b for a, b in zip(rate_num, rate_den)]
        prob = _clamp(q_num / q_den, 0.08, 0.97)
        delay = tuple(x * prob / sum(raw) for x in raw)
        repeat = _clamp(repeat_num / repeat_den, 0.01, 1.45)
        result = self.cache[group, issued] = (delay, shares, repeat)
        return result

    def outstanding_load(self, market):
        vouchers = [0.0] * 24
        repeats = [0.0] * 24
        today = market.day
        for issued in range(max(1, today - 7), today):
            sold = market.sold(issued)
            if not sold:
                continue
            group = market.group(issued)
            delay, shares, repeat = self.estimates(group, issued)
            age = today - 1 - issued
            outstanding = max(0, sold - market.batches.get(issued, {}).get('requests', 0))
            adj = outstanding / max(0.02, 1.0 - sum(delay[:age]))
            for lag in range(1, 5):
                when = issued + lag
                if when < today:
                    stores = market.service.get((issued, when), (ZERO, 0))[0][:3]
                else:
                    n = delay[lag-1] * adj
                    if when > today:
                        for j, p in enumerate(shares):
                            vouchers[6 * (when - today - 1) + j] += n * TABLE[group[1]] * p
                    stores = [n * sum(shares[i:i+2]) for i in range(0, 6, 2)]
                for gap, weight in enumerate(RETURNS, 1):
                    k = when + gap - today - 1
                    if not 0 <= k < 4:
                        continue
                    for t, orders in enumerate(stores):
                        n = orders * repeat * weight
                        repeats[k*6+2*t] += 0.78 * n
                        repeats[k*6+2*t+1] += 0.22 * n
        return vouchers, repeats


def _weighted_stats(samples, prior, strength, prior_sd):
    total = strength + sum(w for w, _ in samples)
    center = (strength * prior + sum(w * value for w, value in samples)) / total
    variance = (strength * (prior_sd ** 2 + (prior - center) ** 2)
                + sum(w * (value - center) ** 2 for w, value in samples)) / total
    return center, sqrt(variance)


def _seating(market, behavior):
    day = market.day
    old, returns = behavior.outstanding_load(market)
    forecast = market.forecasts[day]
    result = []
    for quantile, weight in ((-1.10, 0.24), (0.0, 0.52), (1.10, 0.24)):
        periods = []
        for ahead, row in enumerate(forecast, 1):
            target = day + ahead
            sessions = []
            for i, count in enumerate(row):
                observed_walk = []
                observed_error = []
                for date, (seats, walk) in market.actual.items():
                    recency = 0.965 ** (day - 1 - date)
                    match = 1.0 if _weekend(date) == _weekend(target) else 0.41
                    recency *= match * (1.4 if (date - target) % 7 == 0 else 1.0)
                    observed_walk.append((recency, walk[i]))
                    report = market.forecasts.get(date - 1)
                    if report is not None:
                        observed_error.append((recency, seats[i] - report[0][i]))
                typical_walk = min(23.0, 4.0 + 0.42 * count)
                walk, walk_sd = _weighted_stats(observed_walk, typical_walk, 0.9, 3.6 + 0.09 * typical_walk)
                error, error_sd = _weighted_stats(observed_error, 0.0, 2.4, 2.6 + 0.36 * sqrt(count))
                physical = max(0.0, round(count + error + quantile * (error_sd + 0.27 * (ahead - 1))))
                walk = max(0.0, walk - 0.68 * quantile * walk_sd)
                j = (ahead - 1) * 6 + i
                remaining = max(0.0, physical - old[j] * (1.0 - 0.17 * quantile))
                followups = min(remaining, returns[j] * (1.0 - 0.15 * quantile))
                spare = max(0.0, remaining - walk - followups)
                # Later offers compete for some of the seats beyond tomorrow.
                pressure = min(1.0, (old[j] + returns[j] + 8.0) / (physical + 8.0))
                shadow = min(ahead - 1, 21 - day) * (0.73 + 0.95 * pressure)
                sessions.append((remaining, followups, spare, shadow))
            periods.extend(sessions)
        repeat_values = []
        for i in range(0, 6, 2):
            averages = [sum(periods[d * 6 + i + t][k] for d in range(4)) / 4.0
                        for t in range(2) for k in (0, 2)]
            value = 0.0
            for fraction, room, spare in zip((0.78, 0.22), averages[::2], averages[1::2]):
                served = 0.59 + 0.38 * room / (room + 8.0)
                value += fraction * served * (10.0 + 12.0 * spare / (spare + 9.0))
            repeat_values.extend((value, value))
        result.append((weight, periods, repeat_values))
    return result


def _capacity(remaining, table):
    if remaining < table - 0.10:
        return 0.0
    return max(0.0, (remaining - 0.46 * (table - 1)) / table)


class _Fulfillment:
    def __init__(self, group, behavior, seating, day):
        s, meal, _, network = group
        table = TABLE[meal]
        delays, shares, repeat = behavior.estimates(group, day)
        request = tuple(p * a for p in delays for a in shares)
        indexes = tuple(range(24)) if network else tuple(i for i, prob in enumerate(request) if prob > 0)
        scenarios = []
        for weight, periods, repeat_values in seating:
            available = tuple(_capacity(row[0], table) for row in periods)
            scenarios.append((weight, periods, available, tuple(repeat * x for x in repeat_values)))
        maximum = sum(scenarios[-1][2][i] for i in indexes)
        maximum = int(_clamp(maximum / sum(delays) * 1.17 + 22.0, 40, 3500))
        counts = sorted({0, 1, 2, 4, *(round(maximum * (step / 40.0) ** 1.65) for step in range(1, 41))})
        self.counts = counts
        results = [(0.0, 0.0)]
        for count in counts[1:]:
            expected_served = 0.0
            expected_other = 0.0
            mean_requests = count * sum(delays)
            for weight, periods, available, repeat_values in scenarios:
                served = [0.0] * 24
                other = 0.0
                requested = [p * count for p in request]
                for i in indexes:
                    demand = requested[i]
                    room = available[i]
                    # Arrival counts fluctuate even when the average fits.
                    spread = 0.86 * sqrt(demand) if demand > 0.0 else 0.0
                    served[i] = (0.23 * min(room, max(0.0, demand - spread))
                                 + 0.54 * min(room, demand) + 0.23 * min(room, demand + spread))
                    served[i] = min(demand, served[i])
                if network:
                    for d in range(0, 24, 6):
                        for session in (0, 1):
                            a = d + session
                            b = a + 2
                            c = a + 4
                            overflow = sum(max(0.0, requested[i] - available[i]) for i in (a, b, c))
                            free = sum(available[i] - served[i] for i in (a, b, c))
                            if overflow and free:
                                recovered = min(0.37 * overflow, free * 0.83)
                                for i in (a, b, c):
                                    served[i] += recovered * (available[i] - served[i]) / free
                for i in indexes:
                    n = served[i]
                    if n <= 0.0:
                        continue
                    remaining, repeats, spare, shadow = periods[i]
                    used = n * table
                    lost_repeats = min(repeats, max(0.0, used - (remaining - repeats)))
                    displaced = max(0.0, used - lost_repeats - spare)
                    other += n * (repeat_values[i % 6] - 16.0 * ((i % 6) // 2 != s))
                    other -= 12.0 * displaced + 22.0 * lost_repeats + shadow * used
                served_total = sum(served)
                expected_served += weight * served_total
                expected_other += weight * (other - 2.15 * max(0.0, mean_requests - served_total))
            results.append((expected_served, expected_other))
        self.results = results

    def values(self, meal, price):
        margin = 0.96 * price - KITCHEN[meal]
        values = [margin * served + other for served, other in self.results]
        peak = max(range(len(values)), key=values.__getitem__)
        return values, peak


def _prices(meal, obs):
    regular = LIST_PRICE[meal]
    fractions = (0.61, 0.68, 0.74, 0.80, 0.85, 0.89, 0.93, 0.97, 1.0, 1.035,
                 1.075, 1.12, 1.18, 1.25, 1.34, 1.46, 1.60)
    prices = {round(regular * fraction) for fraction in fractions}
    prices = {price for price in prices if 0.96 * price - KITCHEN[meal] > 4.0}
    peer = obs['peer_prices_yuan'][meal]
    if peer and obs['peer_through_day'][meal] >= obs['round']:
        prices.update(price for price in (peer - 1, peer, peer + 1, round(peer * 1.075))
                      if 0.61 * regular <= price <= 1.55 * regular and 0.96 * price > KITCHEN[meal] + 4.0)
    if obs['round'] == 1:
        prices = {v for v in prices if 0.80 * regular <= v <= 0.903 * regular}
    return sorted(prices)


def _media_options(obs):
    cash = obs['cash_fen'] // 100
    day = obs['round']
    cap = min(max(0, cash - 1450), {1: 865, 2: 275, 3: 1530, 4: 1950}.get(day, 4040))
    ladder = (0, 70, 155, 275, 430, 620, 865, 1170, 1530, 1950, 2490, 3190, 4040, 5100)
    return sorted({min(x, cap) for x in ladder})


def _at(counts, values, peak, demand):
    if demand >= counts[peak]:
        return values[peak]
    index = bisect_right(counts, demand) - 1
    portion = (demand - counts[index]) / (counts[index + 1] - counts[index])
    return values[index] + portion * (values[index + 1] - values[index])


def _candidate(model, group_part, price_part, spend_part):
    a, ga, va = group_part
    b, gb, vb = price_part
    c, gc, vc = spend_part
    pred = tuple(x + y + z for x, y, z in zip(a, b, c))
    center = sum(w * x for w, x in zip(model.weights, pred))
    between = sum(w * (x - center) ** 2 for w, x in zip(model.weights, pred))
    variance = max(0.0, va + vb + vc - sum((x + y + z) ** 2 for x, y, z in zip(ga, gb, gc)))
    spread = sqrt(0.17 ** 2 + min(0.81 ** 2, 0.56 * variance + 0.74 * between))
    median = exp(_clamp(center, -5.0, 11.0))
    return median, spread


def _choose(market, obs):
    ctx = _context(obs, market)
    day = ctx[0]
    model = _Demand(market.sales, day)
    behavior = _Behavior(market)
    seating = _seating(market, behavior)
    price_lists = [tuple((price, model.price(meal, price, ctx)) for price in _prices(meal, obs))
                   for meal in range(3)]
    spends = _media_options(obs)
    exploration = max(0.0, (19.0 - day) / 18.0)
    tested = {record[1][1] for record in market.sales}
    tried_content = {record[1][2] for record in market.sales}
    best_score = 0.0
    selected = ((0, 0, 0, False), LIST_PRICE[0], 0, 0, 0.0)
    for group in GROUPS:
        _, meal, _, _ = group
        discovery = exploration * (0.16 * (meal not in tested) + 0.067 * (group[2] not in tried_content))
        group_part = model.group(group, ctx)
        curve = _Fulfillment(group, behavior, seating, day)
        media_parts = [(media, model.media(group, media)) for media in spends]
        for price, price_part in price_lists[meal]:
            values, peak = curve.values(meal, price)
            if values[peak] <= best_score * 0.70:
                continue
            counts = curve.counts
            cap = counts[peak]
            for spend, spend_part in media_parts:
                if values[peak] * 1.35 <= best_score + spend:
                    break
                median, spread = _candidate(model, group_part, price_part, spend_part)
                shift = exp(1.29 * spread)
                lower = _at(counts, values, peak, median / shift)
                mid = _at(counts, values, peak, median)
                higher = _at(counts, values, peak, median * shift)
                value = 0.28 * lower + 0.48 * mid + 0.24 * higher - spend
                value += exploration * 0.098 * max(0.0, higher - lower)
                value += discovery * max(value, 0.0)
                value -= spend * (0.09 + 0.13 * exploration)
                if value > best_score:
                    best_score = value
                    limit = min(cap, max(12, round(median * exp(1.85 * spread) + 7.0)))
                    selected = group, price, spend, limit, median
    return ctx, selected


_market = _Market()


def decide(observation):
    """Return the issue terms for the opening report."""
    global _market
    day = observation['round']
    if day == 1 or day < _market.day:
        _market = _Market()
    if day == _market.day and _market.last is not None:
        return dict(_market.last)
    _market.read(observation)
    ctx, (group, price, spend, limit, median) = _choose(_market, observation)
    _market.actions[day] = (ctx, group, price, spend, limit, median)
    store, meal, content, network = group
    action = dict(store=STORES[store], meal=MEALS[meal], content=CONTENTS[content],
                  price_yuan=price, media_yuan=spend, limit=limit, network=network)
    _market.last = action
    return dict(action)
