"""Adaptive merchandising and pricing for an eighteen-round livestream."""

from collections import namedtuple
from math import exp, log, log1p, sqrt


ITEMS = ('tee', 'shirt', 'jacket', 'trousers', 'skirt', 'vest')
ITEM_ID = {name: index for index, name in enumerate(ITEMS)}
LIST_PRICE = (99, 179, 329, 229, 169, 139)
COST = (37, 76, 158, 94, 62, 51)
DEMOS = ('overview', 'fit', 'fabric', 'styling')
DEMO_ID = {name: index for index, name in enumerate(DEMOS)}
SIZE_PRIOR = (.30, .46, .24)
GROUP_PRIOR = (.34, .36, .30)
# Relative affinities for everyday, workwear and outfit enquiries.
AFFINITY = (
    (1.48, .72, .85),
    (.79, 1.48, .90),
    (.72, 1.25, 1.15),
    (.94, 1.38, .87),
    (1.02, .95, 1.28),
    (1.12, .83, 1.29),
)
COMPATIBILITY = {
    (0, 1): .87, (0, 2): 1.06, (0, 3): 1.15, (0, 4): 1.16,
    (0, 5): .98, (1, 2): .88, (1, 3): 1.19, (1, 4): 1.16,
    (1, 5): 1.13, (2, 3): 1.09, (2, 4): 1.04, (2, 5): .70,
    (3, 4): .57, (3, 5): 1.06, (4, 5): 1.11,
}
# Indices in the regularized log-odds model. Features include their prior scales.
LEVEL, BUNDLE, TICKET, SWITCH, REPEAT, NEW_SHARE, PRICE, BUNDLE_PRICE, FOLLOWUP = range(9)
ITEM_EFFECT = 9
DEMO_EFFECT = 15
BUNDLE_DEMO_EFFECT = 19
BASKET_EFFECT = 23
FEATURE_COUNT = BASKET_EFFECT + len(COMPATIBILITY)
BASKET_ID = {pair: BASKET_EFFECT + index for index, pair in enumerate(COMPATIBILITY)}

Offer = namedtuple('Offer', 'primary secondary basket reference cost affinity compatibility')
Sample = namedtuple('Sample', 'features adjustments response variance')
Pending = namedtuple('Pending', 'offer demo features adjustments audience online new caps shares rate fraction')
Candidate = namedtuple('Candidate', 'offer demo price sales contribution retention bonus')


def make_offers():
    offers = []
    for i in range(len(ITEMS)):
        offers.append(Offer(i, -1, (i,), LIST_PRICE[i], COST[i], AFFINITY[i], 1.0))
        for j in range(len(ITEMS)):
            if i == j:
                continue
            basket = tuple(sorted((i, j)))
            affinity = tuple((.65 * a + .35 * b) * w for a, b, w in
                             zip(AFFINITY[i], AFFINITY[j], (.89, .99, 1.29)))
            offers.append(Offer(i, j, basket, LIST_PRICE[i] + LIST_PRICE[j],
                                COST[i] + COST[j], affinity, COMPATIBILITY[basket]))
    return tuple(offers)


OFFERS = make_offers()
OFFERS_BY_ITEMS = {(offer.primary, offer.secondary): offer for offer in OFFERS}
FRACTIONS = (.60, .64, .68, .71, .74, .77, .80, .82, .84, .86, .88, .90,
             .92, .94, .96, .98, 1.00, 1.03, 1.06, 1.09, 1.13, 1.18, 1.24, 1.31, 1.40)
# Each price response is smooth. The threshold curves allow conversion to level
# off at attractive quotes and fall quickly above a market's willingness to pay.
CURVES = (
    ('relative', 4.4, 1.00, 6.0, .19),
    ('relative', 7.6, 1.00, 4.0, .14),
    ('relative', 2.4, 1.08, 4.0, .11),
    ('absolute', 4.8, 1.02, 5.0, .13),
    ('threshold', 17.0, .79, 0.0, .09),
    ('threshold', 16.0, .88, 0.0, .14),
    ('threshold', 13.0, .97, 0.0, .13),
    ('threshold', 12.0, 1.08, 0.0, .07),
)


def clamp(value, low, high):
    return max(low, min(high, value))


def normalize(values):
    total = sum(values)
    return tuple(value / total for value in values)


def sigmoid(value):
    return 1.0 / (1.0 + exp(-clamp(value, -30.0, 23.0)))


def log_odds(rate):
    bounded_rate = clamp(rate, .000001, .97)
    return log(bounded_rate / (1.0 - bounded_rate))


def price_adjustments(offer, fraction, peer_shift):
    paired = offer.secondary >= 0
    relative = fraction - peer_shift
    result = []
    for kind, strength, threshold, upper_slope, _ in CURVES:
        if kind == 'threshold':
            threshold += .012 * paired
            adjustment = (log1p(exp(strength * (.86 - threshold)))
                          - log1p(exp(strength * (relative - threshold))))
        else:
            slope = strength
            if kind == 'absolute':
                slope *= offer.reference / (242.0 if paired else 172.0)
            adjustment = slope * (.86 - relative)
            adjustment -= upper_slope * max(0.0, relative - threshold)
        result.append(adjustment + .45 * (max(0.0, 1.0 - fraction) - .14))
    return tuple(result)


def add_price_features(features, paired, fraction):
    result = dict(features)
    result[PRICE] = 1.75 * (fraction - .86)
    if paired:
        result[BUNDLE_PRICE] = 1.15 * (fraction - .86)
    return result


def order_contribution(price, cost, return_rate):
    return (1.0 - return_rate) * (.97 * price - cost) - 8.0 - 14.0 * return_rate


def estimated_returns(offer, demo, fraction):
    risk = (.257, .282, .295, .344, .307, .268)
    if offer.secondary < 0:
        rate = risk[offer.primary] - (0.0, .063, .035, .020)[demo]
    else:
        rate = .52 * risk[offer.primary] + .48 * risk[offer.secondary] + .132
        rate -= (0.0, .064, .030, .053)[demo]
    rate += .29 * max(0.0, .78 - fraction) + .18 * max(0.0, fraction - .98)
    return clamp(rate, .08, .55)


def dot_features(left, right):
    return sum(value * right.get(index, 0.0) for index, value in left.items())


def forward_solve(lower, values):
    result = []
    for i, row in enumerate(lower):
        result.append((values[i] - sum(a * b for a, b in zip(row[:i], result))) / row[i])
    return result


class DemandModel:
    """Fit shared effects and update weights on candidate price responses."""

    def __init__(self, samples):
        self.samples = samples
        self.lower = []
        self.coefficients = []
        self.weights = tuple(curve[-1] for curve in CURVES)
        if not samples:
            self.coefficients = [(0.0,) * FEATURE_COUNT for _ in CURVES]
            return
        for i, sample in enumerate(samples):
            row = []
            for j in range(i):
                covariance = dot_features(sample.features, samples[j].features)
                row.append((covariance - sum(a * b for a, b in zip(row, self.lower[j])))
                           / self.lower[j][j])
            diagonal = dot_features(sample.features, sample.features) + sample.variance
            row.append(sqrt(max(.0001, diagonal - sum(value * value for value in row))))
            self.lower.append(row)
        weights = []
        count = len(samples)
        for curve_index, curve in enumerate(CURVES):
            residuals = [entry.response - entry.adjustments[curve_index] for entry in samples]
            whitened = forward_solve(self.lower, residuals)
            error = sum(value * value for value in whitened)
            weights.append(log(curve[-1]) - .36 * error)
            dual = [0.0] * count
            for i in range(count - 1, -1, -1):
                adjustment = sum(self.lower[j][i] * dual[j] for j in range(i + 1, count))
                dual[i] = (whitened[i] - adjustment) / self.lower[i][i]
            coefficients = [0.0] * FEATURE_COUNT
            for sample, multiplier in zip(samples, dual):
                for index, value in sample.features.items():
                    coefficients[index] += multiplier * value
            self.coefficients.append(coefficients)
        peak = max(weights)
        posterior = normalize(tuple(exp(weight - peak) for weight in weights))
        # Keep a small probability of a different curve when the audience changes.
        self.weights = tuple(.96 * weight + .04 * curve[-1]
                             for weight, curve in zip(posterior, CURVES))

    def offsets(self, features, prior):
        return tuple(prior + sum(value * coefficients[index] for index, value in features.items())
                     for coefficients in self.coefficients)

    def variance(self, features):
        covariance = [dot_features(features, entry.features) for entry in self.samples]
        projection = forward_solve(self.lower, covariance)
        return max(.006, dot_features(features, features) - sum(x * x for x in projection))

    def price_slopes(self, paired):
        return tuple(1.75 * c[PRICE] + (1.15 * c[BUNDLE_PRICE] if paired else 0.0)
                     for c in self.coefficients)


class MarketState:
    def __init__(self):
        self.samples = []
        self.pending = None
        self.history = []
        self.visitors = []
        self.groups = GROUP_PRIOR
        self.sizes = SIZE_PRIOR
        self.size_sales = SIZE_PRIOR
        self.size_pressure = 0.0
        self.last_round = 0
        self.last_action = None

    def update(self, receipt):
        questions = tuple(receipt.get('questions', (0, 0, 0)))
        size_questions = tuple(receipt.get('size_questions', (0, 0, 0)))
        self.groups = normalize(tuple(15.0 * prior + count for prior, count in
                                      zip(self.groups, questions)))
        self.groups = tuple(.86 * value + .14 * prior for value, prior in
                            zip(self.groups, GROUP_PRIOR))
        self.sizes = normalize(tuple(25.0 * prior + count for prior, count in
                                     zip(self.sizes, size_questions)))
        pressure = clamp(log((sum(size_questions) + 18.0) / (sum(questions) + 18.0)), -.8, 1.0)
        self.size_pressure = .65 * self.size_pressure + .35 * pressure
        previous = self.pending
        if previous is None:
            return
        received = (ITEM_ID.get(receipt.get('item')), ITEM_ID.get(receipt.get('pair'), -1),
                    DEMO_ID.get(receipt.get('demo')))
        sent = (previous.offer.primary, previous.offer.secondary, previous.demo)
        if received != sent:
            return
        sold = tuple(receipt['orders_by_size'])
        orders = receipt['orders']
        stay_rate = clamp(receipt['stayed'] / max(1, previous.online - orders), .02, .92)
        self.history.append((previous.offer, previous.demo, previous.fraction, stay_rate))
        if previous.audience <= 0:
            return
        uncensored = tuple(s for s in range(3) if sold[s] < previous.caps[s])
        share = sum(previous.shares[s] for s in uncensored)
        visible_orders = sum(sold[s] for s in uncensored)
        if len(uncensored) >= 2 and visible_orders >= 8:
            weight = min(.56, visible_orders / (visible_orders + 55.0))
            observed_mass = sum(self.size_sales[s] for s in uncensored)
            self.size_sales = tuple((1.0 - weight) * q + weight * observed_mass * sold[s] / visible_orders
                                    if s in uncensored else q for s, q in enumerate(self.size_sales))
        lower_bound = orders / previous.audience
        for s in range(3):
            if sold[s] > 0 and s not in uncensored:
                bound = (sold[s] - 1.10 * sqrt(sold[s])) / (previous.audience * previous.shares[s])
                lower_bound = max(lower_bound, bound)
        if share >= .18:
            rate = (visible_orders + .45) / (previous.audience * share + .9)
            rate = max(rate, .93 * lower_bound)
            variance = .082 + .84 / (visible_orders + .9) + .18 * (1.0 - share)
        elif lower_bound > 1.06 * previous.rate:
            rate = lower_bound
            variance = .49 + 1.0 / (orders + .8)
        else:
            return
        self.samples.append(Sample(previous.features, previous.adjustments, log_odds(rate), variance))

    def size_mix(self):
        return tuple(.16 * standard + .35 * asking + .49 * buying for standard, asking, buying in
                     zip(SIZE_PRIOR, self.sizes, self.size_sales))

    def offer_features(self, offer, demo, featured, new_share):
        i, j = offer.primary, offer.secondary
        paired = j >= 0
        ticket = log(offer.reference / (245.0 if paired else 179.0))
        recent = 0.0
        same_demo = False
        followup = False
        if self.history:
            last_offer, last_demo, _, _ = self.history[-1]
            same_demo = last_offer.primary == i and last_demo == demo
            followup = last_offer.primary == i and last_demo != demo
            for age, (past, _, _, _) in enumerate(reversed(self.history[-5:])):
                overlap = (1.0 if past.primary == i else .30 if i == past.secondary else 0.0)
                if paired and j in past.basket:
                    overlap += .26
                recent += .58 ** age * overlap
        switching = i != featured
        segment = sum(a * b for a, b in zip(offer.affinity, self.groups))
        features = {
            LEVEL: .74, TICKET: .57 * ticket, SWITCH: .20 * switching,
            REPEAT: .185 * recent, NEW_SHARE: .38 * (new_share - .68),
            FOLLOWUP: .30 * followup,
            ITEM_EFFECT + i: .37 if not paired else .31,
            DEMO_EFFECT + demo: .19,
        }
        if paired:
            features[BUNDLE] = .67
            features[ITEM_EFFECT + j] = .23
            features[BUNDLE_DEMO_EFFECT + demo] = .13
            features[BASKET_ID[offer.basket]] = .29
        prior = -2.12 - .85 * ticket + log(segment) - .065 * switching
        prior += .115 * followup - .082 * recent - .055 * same_demo
        prior += (.025, .010, -.025, .010, .044, .016)[i]
        if paired:
            prior -= .51
            prior += log(offer.compatibility) + (0.0, .111, .084, .235)[demo]
        else:
            prior += (0.0, .146, .109, .092)[demo]
        if demo == 1:
            prior += (.006, .028, .050, .104, .075, .024)[i] + .057 * self.size_pressure
        elif demo == 2:
            prior += (.056, .012, .078, -.020, -.010, .078)[i]
        elif demo == 3 and i in (4, 5):
            prior += .048
        return features, prior

    def stay_rate(self, offer, demo):
        paired = offer.secondary >= 0
        typical = .31
        typical_weight = 3.0
        adjustment = 0.0
        adjustment_weight = 4.0
        for age, (past, past_demo, fraction, rate) in enumerate(reversed(self.history[-8:])):
            weight = .83 ** age
            normalized = rate / ((1 + .044 * (past_demo != 0) + .084 * (past.secondary >= 0 and past_demo == 3))
                                 * exp(-.55 * max(0.0, fraction - .89)))
            typical += weight * normalized
            typical_weight += weight
            if past_demo == demo or past.basket == offer.basket:
                adjustment += weight * normalized
                adjustment_weight += weight
        typical = (typical + .62) / typical_weight
        similar = (adjustment + 4.0 * typical) / adjustment_weight
        repetition = bool(self.history and self.history[-1][0].basket == offer.basket)
        return clamp(similar * (1 + .044 * (demo != 0) + .084 * (paired and demo == 3)
                                - .083 * repetition), .04, .83)


def inventory_prices(viewers, stocks, curves):
    """Duals of a relaxed plan over all remaining audience impressions.

    Each column consumes one block of impressions and d units of each SKU
    in its basket, and earns d * margin. There are just seven constraints.
    The relaxation permits fractional blocks and ignores the order of shows.
    """
    rhs = list(stocks) + [viewers / 100.0]
    inv = [[float(i == j) for j in range(7)] for i in range(7)]
    dual = [0.0] * 7
    for _ in range(55):
        # Price a regular column or a slack. For single items j=6 is a sentinel.
        best = 1.e-6
        entering = None
        for k, value in enumerate(dual):
            if -value > best:
                best = -value
                entering = (k,)
        for i, j, alternatives in curves:
            charge = dual[i] + (dual[j] if j != 6 else 0.0)
            best_total = best + dual[6]
            for d, margin in alternatives:
                reduced = d * (margin - charge)
                if reduced > best_total:
                    best_total = reduced
                    best = reduced - dual[6]
                    entering = (i, j, d)
        if entering is None:
            break
        if len(entering) == 1:
            direction = [row[entering[0]] for row in inv]
        else:
            i, j, d = entering
            if j == 6:
                direction = [row[6] + d * row[i] for row in inv]
            else:
                direction = [row[6] + d * (row[i] + row[j]) for row in inv]
        leave = -1
        limit = float('inf')
        for k, value in enumerate(direction):
            if value > 1.e-8 and rhs[k] / value < limit:
                limit = rhs[k] / value
                leave = k
        if leave < 0:
            break
        pivot = [x / direction[leave] for x in inv[leave]]
        dual = [x + best * p for x, p in zip(dual, pivot)]
        for k, value in enumerate(direction):
            if k != leave:
                rhs[k] = max(0.0, rhs[k] - limit * value)
                inv[k] = [x - value * p for x, p in zip(inv[k], pivot)]
        rhs[leave] = limit
        inv[leave] = pivot
    return tuple(max(0.0, x) for x in dual[:6]), max(0.0, dual[6] / 100.0)


def size_caps(offer, rack):
    first = rack[offer.primary]
    if offer.secondary < 0:
        return first
    return tuple(min(a, b) for a, b in zip(first, rack[offer.secondary]))


def expected_sales(demand, shares, caps, cv):
    # Approximate E[min(demand_s, stock_s)] with a smoothed minimum for
    # each size. Include both sampling noise and demand model uncertainty.
    total = 0.0
    for share, cap in zip(shares, caps):
        if cap:
            mean = demand * share
            width = 1.70 * sqrt(mean * (.85 + cv * cv * mean))
            if abs(cap - mean) >= width or not width:
                total += min(mean, cap)
            else:
                shortfall = (width - abs(cap - mean)) ** 2 / (4.0 * width)
                total += max(0.0, min(mean, cap) - shortfall)
    return total


def future_audience(state, online, new, remaining):
    # Forecast the impression budget, not unique visitors. Use a conservative
    # mixture of current online traffic and the recent flow of newcomers.
    recent = state.visitors[-5:]
    if recent:
        smooth = sum(row[0] for row in recent) / len(recent)
        entrants = (sum(row[1] for row in recent) + new) / (1 + len(recent))
        carry = sum(max(0, row[0] - row[1]) for row in recent) / max(1, sum(row[0] for row in recent))
        steady = entrants / (1.0 - clamp(carry, .12, .65))
        estimate = .48 * online + .25 * smooth + .27 * steady
    else:
        estimate = max(online, new * 1.28)
    multiplier = 1.0 + .023 * (remaining - 10)
    return online + (remaining - 1) * estimate * multiplier


def peer_change(state, peers):
    # Peers do not publish item IDs, so use only modest relative changes.
    recent = state.visitors[-5:]
    if not recent:
        return 0.0
    diffs = []
    for k, price in enumerate(peers):
        old = [row[2][k] for row in recent if row[2][k] > 0]
        if old and price > 0:
            diffs.append(clamp(log(price / (sum(old) / len(old))), -.20, .20))
    return .12 * sum(diffs) / max(1, len(diffs))


Show = namedtuple('Show', 'offer demo features prior offsets uncertainty retention')
Point = namedtuple('Point', 'price fraction rate margin dispersion')


def shows_for_baskets(state, model, rack, featured, new_share, explore):
    # For a given basket, choose which piece to lead with and how to demo it.
    # Their demand curves share the price response; compare at an interior price.
    best = {}
    scores = {}
    for offer in OFFERS:
        if not any(size_caps(offer, rack)):
            continue
        paired = offer.secondary >= 0
        for demo in range(len(DEMOS)):
            features, prior = state.offer_features(offer, demo, featured, new_share)
            offsets = model.offsets(features, prior)
            rate = sum(w * sigmoid(x) for w, x in zip(model.weights, offsets))
            margin = order_contribution(.86 * offer.reference, offer.cost,
                                        estimated_returns(offer, demo, .86))
            retained = state.stay_rate(offer, demo)
            quality = margin * rate * (1.0 + .60 * retained * min(1., explore * 8))
            if explore:
                uncertainty = sqrt(model.variance(features))
                quality *= 1.0 + .46 * explore * uncertainty
            if quality > scores.get(offer.basket, -1.0):
                best[offer.basket] = (offer, demo, features, prior, offsets, retained)
                scores[offer.basket] = quality
    shows = []
    for offer, demo, features, prior, offsets, retained in best.values():
        uncertainty = sqrt(model.variance(features))
        shows.append(Show(offer, demo, features, prior, offsets, uncertainty, retained))
    return shows


def price_points(show, model, shift, upper):
    offer = show.offer
    slopes = model.price_slopes(offer.secondary >= 0)
    points = []
    last_rate = 1.0
    for fraction in FRACTIONS:
        if fraction > upper:
            break
        price = round(offer.reference * fraction)
        fraction = price / offer.reference
        margin = order_contribution(price, offer.cost, estimated_returns(offer, show.demo, fraction))
        if margin < .095 * offer.reference or order_contribution(price, offer.cost, .49) < 0.0:
            continue
        adjustments = price_adjustments(offer, fraction, shift)
        # Aggregate responses across the posterior, with a mild penalty for
        # relying on the most optimistic tail far from previously quoted prices.
        first = second = 0.0
        for weight, offset, slope, change in zip(model.weights, show.offsets, slopes, adjustments):
            value = offset + slope * (fraction - .86) + change
            rate = 1.0 / (1.0 + exp(-value))
            first += weight * rate
            second += weight * rate * rate
        dispersion = min(1.0, sqrt(max(0.0, second - first * first)) / max(.00001, first))
        rate = min(last_rate, first * (1.0 - .16 * dispersion * dispersion))
        last_rate = rate
        points.append(Point(price, fraction, rate, margin, dispersion))
    return points


def choose(state, observation):
    online = observation['online']
    new = observation['new_visitors']
    peers = tuple(observation['peer_prices_yuan'])
    featured = ITEM_ID[observation['featured']]
    rack = tuple(tuple(observation['rack'][name]) for name in ITEMS)
    remaining = observation['rounds'] + 1 - observation['round']
    samples = len(state.samples)
    explore = .34 * min(1.0, (remaining - 1) / 9.0)
    model = DemandModel(state.samples)
    shift = peer_change(state, peers)
    shares = state.size_mix()
    viewers = future_audience(state, online, new, remaining)
    state.visitors.append((online, new, peers))
    state.pending = None
    new_share = min(new / max(1, online), 1.0)
    shows = shows_for_baskets(state, model, rack, featured, new_share, explore)
    if not shows:
        return {'item': ITEMS[featured], 'demo': 'fit'}
    if online <= 0:
        return {'item': ITEMS[max(range(6), key=lambda i: sum(rack[i]))], 'demo': 'fit'}
    upper = 1.09 if samples < 3 else (1.18 if samples < 7 else 1.31)
    curves = []
    alternatives = []
    for show in shows:
        offer = show.offer
        points = price_points(show, model, shift, upper)
        caps = size_caps(offer, rack)
        quantity = sum(caps)
        coverage = sum(min(share, 2.1 * cap / quantity) for share, cap in zip(shares, caps))
        curves.append((offer.primary, offer.secondary if offer.secondary >= 0 else 6,
                       [(point.rate * coverage * 100., point.margin) for point in points]))
        alternatives.append((show, caps, points))
    stocks = [sum(min(q, sum(row) * s * 1.17) for q, s in zip(row, shares)) for row in rack]
    shadows, per_visitor = inventory_prices(viewers, stocks, curves)
    # Avoid assuming that every future segment will be able to realise the
    # LP optimum; the value of conserving stock falls to zero at closing time.
    shadow_scale = min(.84, .28 * (remaining - 1))
    carry_value = per_visitor * (.82 if remaining > 2 else .52 if remaining == 2 else 0.0)
    best_value = -float('inf')
    selected = None
    have_single = any(past.secondary < 0 for past, *_ in state.history)
    have_bundle = any(past.secondary >= 0 for past, *_ in state.history)
    for show, caps, points in alternatives:
        offer = show.offer
        cost_to_go = shadow_scale * sum(shadows[k] for k in offer.basket)
        uncertainty = min(.56, .13 + .48 * show.uncertainty)
        for point in points:
            f = point.fraction
            forecast = point.rate * online
            sales = expected_sales(forecast, shares, caps, uncertainty)
            value = sales * (point.margin - cost_to_go)
            retention = show.retention * exp(-.58 * max(0.0, f - .89))
            value += carry_value * ((online - sales) * retention - online * .31)
            # Seek information on new baskets and price sensitivity while it
            # can still improve later decisions. Reduce bonus for censored sales.
            free = min(1.0, sales / max(.001, forecast))
            bonus = explore * free * (show.uncertainty - .46 + .62 * point.dispersion)
            if state.history and remaining > 10:
                if (offer.secondary < 0 and not have_single) or (offer.secondary >= 0 and not have_bundle):
                    bonus += min(.96, .66 + .10 * samples)
            if samples < 3 and remaining > 6:
                if samples == 0:
                    aim = .86
                elif samples == 1:
                    aim = .81 if state.history[-1][2] >= .83 else .90
                else:
                    aim = .91 if max(entry[2] for entry in state.history) < .89 else .80
                bonus -= min(.26, abs(f - aim) * 1.73) * (1.0 - .18 * samples)
            value += bonus * max(0., sales * (point.margin - cost_to_go))
            if value > best_value:
                best_value = value
                selected = show, point, caps
    if selected is None:
        return {'item': ITEMS[featured], 'demo': 'fit'}
    show, point, caps = selected
    offer = show.offer
    fraction = point.fraction
    features = add_price_features(show.features, offer.secondary >= 0, fraction)
    prior = tuple(show.prior + change for change in price_adjustments(offer, fraction, shift))
    state.pending = Pending(offer, show.demo, features, prior, online, online, new, caps,
                            shares, point.rate, fraction)
    posted = max(offer.reference, point.price)
    return {'item': ITEMS[offer.primary],
            'pair': ITEMS[offer.secondary] if offer.secondary >= 0 else None,
            'demo': DEMOS[show.demo], 'price_yuan': posted, 'coupon_yuan': posted - point.price}


_state = None


def decide(observation):
    """Return the next ten-minute offer. Only the most recent market is kept."""
    global _state
    period = observation['round']
    if _state is None or period == 1 or period < _state.last_round:
        _state = MarketState()
    if period == _state.last_round and _state.last_action is not None:
        return dict(_state.last_action)
    if period > 1:
        if period != _state.last_round + 1:
            _state.pending = None
        _state.update(observation['receipt'])
    result = choose(_state, observation)
    _state.last_action = dict(result)
    _state.last_round = period
    return result
