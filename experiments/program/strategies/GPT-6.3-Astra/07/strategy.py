from math import exp, log, sqrt
from statistics import median


CREATORS = ('tech_lab', 'desk_tech', 'weekday_style', 'capsule_style',
            'city_ride', 'weekend_trip', 'rail_trip', 'office_notes')
BRIEFS = ('device', 'outfit', 'ride', 'packing', 'organize')
FIT = dict(zip(CREATORS, (
    (1.00, .56, .66, .76, .87),
    (1.00, .61, .60, .73, .91),
    (.58, 1.00, .68, .73, .85),
    (.59, 1.00, .60, .81, .86),
    (.71, .67, 1.00, .82, .76),
    (.69, .75, .70, 1.00, .83),
    (.78, .68, .66, 1.00, .88),
    (.88, .85, .61, .76, 1.00),
)))
NATIVE = {creator: BRIEFS[row.index(1.0)] for creator, row in FIT.items()}
BUDGET = 420000
AUDIENCE = 32000
LAST_DECISION = 35
LAST_POST = 42
LAST_ORDER = 49
RESTOCK_DAY = 22
RESTOCK = 3000
REACH_FATIGUE = tuple(exp(-age / 6.5) for age in range(LAST_POST + 1))
OWN_OVERLAP = tuple(.69 * exp(-age / 10) + .31 * exp(-age / 29)
                    for age in range(LAST_POST + 1))
BRIEF_OVERLAP = tuple(exp(-age / 13) for age in range(LAST_POST + 1))
OTHER_OVERLAP = tuple(.75 * exp(-age / 8) + .25 * exp(-age / 25)
                      for age in range(LAST_POST + 1))
# The first response is the day after publication.
LAG = (.225, .186, .147, .111, .084, .066, .050, .038, .028,
       .020, .014, .010, .007, .005, .005, .004)
DIRECT_LAG = (.34, .25, .18, .13, .10)


def clamp(value, lower, upper):
    return max(lower, min(upper, value))


def fit_for(creator, brief):
    return FIT[creator][BRIEFS.index(brief)]


def competitor_strength(price):
    if price is None:
        return 1.23
    return clamp(1 + (price - 399) / 310, .61, 1.24)


def money_per_order(refund_rate, presale=False):
    if presale:
        return 132.35 - 352.05 * refund_rate
    return 192.35 - 388.05 * refund_rate


class Post:
    __slots__ = ('creator', 'day', 'brief', 'presale', 'units', 'views',
                 'panel', 'direct_sales')

    def __init__(self, creator, day, brief, presale=False, units=0):
        self.creator = creator
        self.day = day
        self.brief = brief
        self.presale = presale
        self.units = units
        self.views = None
        self.panel = None
        self.direct_sales = {}


class Offer:
    __slots__ = ('creator', 'day', 'brief', 'deal', 'ask', 'bid', 'fixed',
                 'units', 'commission', 'probability')

    def __init__(self, creator, day, brief, deal, ask=0, bid=0, fixed=0,
                 units=0, commission=0, probability=1):
        self.creator = creator
        self.day = day
        self.brief = brief
        self.deal = deal
        self.ask = ask
        self.bid = bid
        self.fixed = fixed
        self.units = units
        self.commission = commission
        self.probability = probability

    def reservation(self):
        return self.bid + self.fixed + self.units * self.commission

    def proposal(self):
        return {'creator': self.creator, 'brief': self.brief,
                'deal': self.deal, 'bid_yuan': self.bid}


class Opening:
    def __init__(self, observation):
        self.day = observation['day']
        market = observation.get('market') or {}
        self.indices = {}
        for field in ('feed_index', 'sponsored_index', 'scene_index', 'shopping_index'):
            values = market.get(field) or {}
            self.indices[field] = {b: clamp((values.get(b) or 100) / 100, .40, 2.15)
                                   for b in BRIEFS}
        prices = market.get('substitute_yuan') or {}
        self.competition = {b: competitor_strength(prices.get(b, 399)) for b in BRIEFS}
        self.stock = observation.get('stock_units', 0)


class Receipt:
    def __init__(self, recent, regular, direct, stockout, direct_matured, includes_presale):
        self.regular = regular
        self.direct = direct
        self.stockout = stockout
        self.visits = recent.get('visits', 0)
        self.searches = recent.get('searches', 0)
        self.claims = {c: row.get('attribution_claims', 0)
                       for c, row in (recent.get('by_creator') or {}).items() if c in FIT}
        self.direct_refunds = direct_matured.get('refunds', 0)
        self.direct_kept = direct_matured.get('kept', 0)
        self.returns = recent.get('returns', 0)
        if includes_presale and self.returns >= self.direct_refunds:
            self.returns -= self.direct_refunds


class Strategy:
    def __init__(self):
        self.day = 0
        self.cards = {}
        self.openings = {}
        self.history = {}
        self.posts = {}
        self.pending = []
        self.bid_history = []
        self.card_history = {creator: [] for creator in CREATORS}
        self.industry = {}
        self.reports = []
        self.includes_presale = True
        self.action = {}

    def _register_post(self, creator, day, brief, presale=False, units=0):
        key = (creator, day)
        post = self.posts.get(key)
        if post is None:
            post = self.posts[key] = Post(creator, day, brief, presale, units)
        if presale:
            post.presale = True
            post.units = units or post.units
        return post

    def observe(self, observation):
        day = observation['day']
        opening = Opening(observation)
        self.openings[day] = opening
        self.day = day
        self.cards = {c: observation['creators'][c] for c in CREATORS
                      if c in observation['creators']}
        for creator, card in self.cards.items():
            self.card_history[creator].append((day, card.get('slot_day'), card.get('ask_yuan')))
        report = observation.get('category_cycle')
        if report and report.get('index') is not None:
            key = report['published_period']
            if not self.reports or self.reports[-1][0] != key:
                level = clamp(report['index'] / 100, .55, 1.65)
                self.reports.append((key, report['window_end'], level))
                for date in range(report['window_start'], report['window_end'] + 1):
                    self.industry[date] = level

        recent = observation.get('recent') or {}
        result = recent.get('contracts') or {}
        presale_receipt = observation.get('presale_receipt') or {}
        signed_presale = {(r['creator'], r['slot_day']): r['units']
                          for r in presale_receipt.get('signed', ())}
        ongoing = {(r['creator'], r['day']): r['brief']
                   for r in observation.get('ongoing', ()) if r['creator'] in FIT}
        publications = recent.get('by_creator') or {}
        previous_day = recent.get('day', day - 1)
        for offer in self.pending:
            status = result.get(offer.creator)
            if isinstance(status, dict):
                status = status.get('status') or status.get('result')
            date_key = (offer.creator, offer.day)
            if offer.deal in ('single', 'option') and status in ('signed', 'outbid'):
                markup = (offer.bid - offer.ask) / max(offer.ask, 1)
                self.bid_history.append((day - 1, offer.creator, offer.day,
                                         offer.bid, markup, status == 'signed'))
            reported = (date_key in ongoing or date_key in signed_presale or
                        (offer.day == previous_day and
                         publications.get(offer.creator, {}).get('publications', 0)))
            if reported or status in ('signed', 'renewed', 'presale_signed'):
                units = signed_presale.get(date_key, offer.units)
                self._register_post(offer.creator, offer.day, offer.brief,
                                    offer.deal == 'presale', units)

        for (creator, date), brief in ongoing.items():
            self._register_post(creator, date, brief)
        for creator, row in publications.items():
            post = self.posts.get((creator, previous_day))
            if post is not None and row.get('publications', 0):
                post.views = row.get('gross_views', post.views)
        for panel in observation.get('post_panels', ()):
            creator = panel['creator']
            if creator in FIT:
                post = self._register_post(creator, panel['post_day'], panel['brief'])
                post.panel = panel
                post.views = panel.get('gross_views', post.views)

        direct = 0
        for row in presale_receipt.get('orders', ()):
            post = self.posts.get((row['creator'], row['slot_day']))
            if post is not None:
                post.direct_sales[previous_day] = row['units']
            direct += row['units']
        for row in presale_receipt.get('released', ()):
            post = self.posts.get((row['creator'], row['slot_day']))
            if post is not None and not post.units:
                post.units = row['units'] + sum(post.direct_sales.values())
        if previous_day >= 1 and recent:
            orders = recent.get('orders', 0)
            previous_opening = self.openings.get(previous_day)
            end_stock = opening.stock - (RESTOCK if day == RESTOCK_DAY else 0)
            if direct and previous_opening is not None:
                stock_sales = previous_opening.stock - end_stock
                if stock_sales == orders - direct:
                    self.includes_presale = True
                elif stock_sales == orders:
                    self.includes_presale = False
            regular = max(0, orders - direct) if self.includes_presale else orders
            self.history[previous_day] = Receipt(
                recent, regular, direct, end_stock <= 0,
                presale_receipt.get('matured') or {}, self.includes_presale)
        self.pending = []


BASE_RATE = .016
SCENE_WEIGHT = dict(zip(BRIEFS, (1.04, .98, .93, .98, 1.06)))
BUY_WEIGHTS = dict(zip(BRIEFS, (.24, .21, .12, .18, .25)))


class Context:
    __slots__ = ('reach', 'purchase', 'shopping', 'organic')

    def __init__(self, values, prices, industry):
        self.reach = {}
        self.purchase = {}
        self.shopping = values['shopping_index']
        organic = 0
        for brief in BRIEFS:
            scene = values['scene_index'][brief]
            feed = values['feed_index'][brief]
            sponsored = values['sponsored_index'][brief]
            shopping = self.shopping[brief]
            competition = prices[brief]
            self.reach[brief] = feed ** .22 * sponsored ** .84 * scene ** .12
            self.purchase[brief] = (shopping ** .94 * competition ** .93 *
                                    industry ** .26 * scene ** .12)
            organic += BUY_WEIGHTS[brief] * (shopping ** .71 *
                                             competition ** .70 * scene ** .11)
        self.organic = organic * industry ** .51


def market_contexts(strategy):
    openings = strategy.openings
    today = strategy.day
    dates = sorted(openings)
    weeks = {}
    for day in dates:
        weeks.setdefault((day - 1) // 7, []).append(day)
    current_week = (today - 1) // 7
    current_dates = weeks[current_week]
    current = openings[today]
    current_indices = {}
    usual_indices = {}
    for field in current.indices:
        current_indices[field] = {}
        usual_indices[field] = {}
        for brief in BRIEFS:
            fresh = median(openings[d].indices[field][brief] for d in current_dates)
            current_indices[field][brief] = .72 * fresh + .28 * current.indices[field][brief]
            if field == 'shopping_index':
                prior = 2.5
            else:
                prior = 4.0
            sample = dates[-21:]
            usual_indices[field][brief] = (
                prior + sum(openings[d].indices[field][brief] for d in sample)
            ) / (prior + len(sample))
    latest_prices = {}
    usual_prices = {}
    for brief in BRIEFS:
        latest_prices[brief] = sum(openings[d].competition[brief] for d in dates[-3:]) / min(3, len(dates))
        recent = dates[-14:]
        usual_prices[brief] = (2.5 + sum(openings[d].competition[brief] for d in recent)) / (2.5 + len(recent))

    contexts = {}
    for day in range(1, LAST_ORDER + 1):
        if day in openings:
            opening = openings[day]
            week_dates = weeks[(day - 1) // 7]
            indices = {
                field: {b: .53 * opening.indices[field][b] + .47 * median(
                    openings[d].indices[field][b] for d in week_dates) for b in BRIEFS}
                for field in opening.indices
            }
            prices = opening.competition
        else:
            weeks_ahead = max(0, (day - 1) // 7 - current_week)
            weight = .69 ** weeks_ahead * exp(-max(0, day - today - 2) / 28)
            indices = {
                field: {b: usual_indices[field][b] * (1 - weight) +
                        current_indices[field][b] * weight for b in BRIEFS}
                for field in current_indices
            }
            weight = .78 * exp(-max(0, day - today - 1) / 5.5)
            prices = {b: usual_prices[b] * (1 - weight) + latest_prices[b] * weight
                      for b in BRIEFS}
        industry = strategy.industry.get(day)
        if industry is None:
            industry = 1.0
            if strategy.reports:
                nearest = min(strategy.reports, key=lambda row: abs(day - row[1]))
                _, end, level = nearest
                industry += (level - 1) * exp(-abs(day - end) / 13)
        contexts[day] = Context(indices, prices, industry)
    return contexts


class Impact:
    __slots__ = ('post', 'views', 'regular', 'direct', 'reach_base',
                 'reach_scale', 'fatigue', 'overlap')

    def __init__(self, post, views, regular, direct, reach_base, reach_scale, fatigue, overlap):
        self.post = post
        self.views = views
        self.regular = regular
        self.direct = direct
        self.reach_base = reach_base
        self.reach_scale = reach_scale
        self.fatigue = fatigue
        self.overlap = overlap


class Forecast:
    def __init__(self, strategy):
        self.strategy = strategy
        self.today = strategy.day
        self.context = market_contexts(strategy)
        self.posts = tuple(sorted(strategy.posts.values(), key=lambda p: (p.day, p.creator)))
        self.prior_views = {}
        for creator in CREATORS:
            card = strategy.cards.get(creator, {})
            self.prior_views[creator] = (card.get('prior_avg_views') or
                                         .62 * (card.get('audience_estimate') or 7600))
        self.reach_samples = []
        self.panel_samples = []
        self.regular_margin, self.presale_margin = self._margins()
        for post in self.posts:
            age = self.today - post.day
            if post.views is not None and age > 0:
                expected = self._raw_reach(post, self.posts)
                self.reach_samples.append((post, exp(-age / 38),
                                           log(clamp((post.views + 100) / (expected + 100), .17, 3.4))))
            if post.panel and post.panel.get('surveyed', 0):
                weight = min(1, post.panel['surveyed'] / 110) * exp(-age / 42)
                self.panel_samples.append((post, weight, self._panel_signal(post)))
        self.impacts = tuple(self.impact(post, self.posts) for post in self.posts)
        self.direct_by_post = {}
        self.direct_by_creator = {}
        self.direct_scale = self._direct_scale()

    def _margins(self):
        history = self.strategy.history
        regular_n, regular_returns = 95.0, 95 * .145
        special_n, special_returns = 75.0, 75 * .20
        for date, receipt in history.items():
            weight = exp(-(self.today - date) / 27)
            if date - 6 in history:
                orders = history[date - 6].regular
                regular_n += weight * orders
                regular_returns += weight * min(orders, receipt.returns)
            special_n += weight * (receipt.direct_kept + receipt.direct_refunds)
            special_returns += weight * receipt.direct_refunds
        return (money_per_order(clamp(regular_returns / regular_n + .006, 0, .90)),
                money_per_order(clamp(special_returns / special_n + .008, 0, .90), True))

    @staticmethod
    def _fatigue(post, posts):
        return sum(REACH_FATIGUE[post.day - other.day] for other in posts
                   if other.creator == post.creator and other.day < post.day)

    def _reach_base(self, post):
        fit = fit_for(post.creator, post.brief)
        reach = self.prior_views[post.creator] * .90 * self.context[post.day].reach[post.brief]
        return reach * fit ** .53 * (.94 if post.presale else 1)

    @staticmethod
    def _reach_after_fatigue(base, fatigue):
        return clamp(base * exp(-.16 * fatigue), 100, AUDIENCE * 1.15)

    def _raw_reach(self, post, posts):
        return self._reach_after_fatigue(self._reach_base(post), self._fatigue(post, posts))

    def _overlap(self, post, other):
        age = post.day - other.day
        if other is post or age < 0:
            return 0.0
        typical = self.prior_views[other.creator]
        reach = typical if other.views is None else other.views
        if other.creator == post.creator:
            weight = .37 * OWN_OVERLAP[age]
            if other.brief == post.brief:
                weight += .12 * BRIEF_OVERLAP[age]
            return clamp(reach / max(typical, 100), 0, 1.5) ** .66 * weight
        affinity = .15 if NATIVE[other.creator] == NATIVE[post.creator] else .075
        if other.brief == post.brief:
            affinity += .065
        return .67 * clamp(reach / 6900, 0, 1.6) ** .70 * affinity * OTHER_OVERLAP[age]

    def add_overlap(self, impact, other):
        post = impact.post
        if other.day > post.day:
            return impact
        overlap = impact.overlap + self._overlap(post, other)
        novelty = max(.11, exp(-overlap)) / max(.11, exp(-impact.overlap))
        fatigue = impact.fatigue
        views = impact.views
        if other.creator == post.creator and other.day < post.day:
            fatigue += REACH_FATIGUE[post.day - other.day]
            if post.views is None:
                views = self._reach_after_fatigue(impact.reach_base, fatigue) * impact.reach_scale
                novelty *= views / impact.views
        return Impact(post, views, tuple(orders * novelty for orders in impact.regular),
                      tuple(orders * novelty for orders in impact.direct), impact.reach_base,
                      impact.reach_scale, fatigue, overlap)

    def _panel_signal(self, post):
        panel = post.panel
        n = panel.get('surveyed', 0)
        fit = fit_for(post.creator, post.brief)
        expect_intent = .25 * self.context[post.day].shopping[post.brief] ** .37 * fit ** .20
        expect_details = .17 * fit ** .35
        intent = (panel.get('intending', 0) + 40 * expect_intent) / (n + 40)
        details = (panel.get('opened_details', 0) + 45 * expect_details) / (n + 45)
        familiar = (panel.get('familiar', 0) + 16) / (n + 40)
        return clamp(.59 * log(intent / expect_intent) + .46 * log(details / expect_details) +
                     .12 * (.40 - familiar), -.68, .60)

    @staticmethod
    def _sample_adjustment(samples, post, prior, local_prior):
        total, count = 0.0, prior
        own_total, own_count = 0.0, 0.0
        for other, weight, value in samples:
            if other is post:
                continue
            total += weight * value
            count += weight
            if other.creator == post.creator:
                weight *= 1.0 if other.brief == post.brief else .66
                if other.presale != post.presale:
                    weight *= .76
                own_total += weight * value
                own_count += weight
        return (own_total + local_prior * total / count) / (own_count + local_prior)

    def impact(self, post, posts):
        views = post.views
        fatigue = self._fatigue(post, posts)
        overlap = sum(self._overlap(post, other) for other in posts)
        reach_base = self._reach_base(post)
        reach_scale = 1.0
        if views is None:
            reach_scale = exp(self._sample_adjustment(self.reach_samples, post, 2.1, 1.45))
            views = self._reach_after_fatigue(reach_base, fatigue) * reach_scale
        quality = self._panel_signal(post) if post.panel else self._sample_adjustment(
            self.panel_samples, post, 2.7, 2.1)
        saves = self.strategy.cards.get(post.creator, {}).get('prior_saves_per_1000_views') or 35
        appeal = clamp((saves / 35) ** .38, .58, 1.57)
        base = (views * BASE_RATE * fit_for(post.creator, post.brief) ** 1.20 * appeal *
                SCENE_WEIGHT[post.brief] * exp(quality) * max(.11, exp(-overlap)))
        direct = ()
        regular = tuple(base * share * self.context[date].purchase[post.brief] *
                        (.78 if post.presale else 1) for date, share in enumerate(LAG, post.day + 1)
                        if date <= LAST_ORDER)
        if post.presale:
            direct = tuple(base * 1.04 * share * self.context[date].purchase[post.brief]
                           for date, share in enumerate(DIRECT_LAG, post.day + 1) if date <= LAST_ORDER)
        return Impact(post, views, regular, direct, reach_base, reach_scale, fatigue, overlap)

    def _direct_scale(self):
        predicted = 0.0
        actual = 0.0
        for impact in self.impacts:
            if not impact.direct:
                continue
            post = impact.post
            sold = 0
            post_actual = 0.0
            post_predicted = 0.0
            for lag, estimate in enumerate(impact.direct, 1):
                date = post.day + lag
                if date >= self.today or (post.units and sold >= post.units):
                    break
                orders = post.direct_sales.get(date, 0)
                available = post.units - sold if post.units else float('inf')
                sold += orders
                weight = exp(-(self.today - date) / 24)
                if orders >= available:
                    estimate = min(orders, estimate)
                post_predicted += weight * estimate
                post_actual += weight * orders
            actual += post_actual
            predicted += post_predicted
            if post_predicted or post_actual:
                self.direct_by_post[post] = (post_actual, post_predicted)
                local_actual, local_predicted = self.direct_by_creator.get(post.creator, (0.0, 0.0))
                self.direct_by_creator[post.creator] = (local_actual + post_actual,
                                                         local_predicted + post_predicted)
        return clamp((52 + actual) / (52 + predicted), .10, 4.0)


DIRECT_SUBSTITUTION = .46


def cholesky_solve(matrix, target):
    size = len(target)
    for i in range(size):
        for j in range(i + 1):
            value = matrix[i][j] - sum(matrix[i][k] * matrix[j][k] for k in range(j))
            matrix[i][j] = sqrt(max(value, 1e-12)) if i == j else value / matrix[j][j]
    forward = []
    for i in range(size):
        forward.append((target[i] - sum(matrix[i][j] * forward[j] for j in range(i))) / matrix[i][i])
    answer = [0.0] * size
    for i in range(size - 1, -1, -1):
        answer[i] = (forward[i] - sum(matrix[j][i] * answer[j] for j in range(i + 1, size))) / matrix[i][i]
    return answer


def fit_orders(rows, priors):
    coefficients = [center for center, _ in priors]
    size = len(priors)
    for step in range(3):
        matrix = [[0.0] * size for _ in priors]
        target = [0.0] * size
        for i, (center, deviation) in enumerate(priors):
            matrix[i][i] = 1 / deviation ** 2
            target[i] = center * matrix[i][i]
        for features, orders, age in rows:
            active = [(i, value) for i, value in enumerate(features) if value]
            fitted = sum(coefficients[i] * value for i, value in active)
            organic = max(1, features[0] * coefficients[0])
            variance = max(8, fitted) + (4 + .11 * organic) ** 2 + (.10 * features[2]) ** 2
            weight = (.76 + .24 * exp(-age / 25)) / variance
            if step:
                weight *= min(1, 2.7 * sqrt(variance) / max(1, abs(orders - fitted)))
            for pos, (i, value) in enumerate(active):
                partial = weight * value
                target[i] += partial * orders
                for j, other in active[:pos + 1]:
                    matrix[i][j] += partial * other
        coefficients = cholesky_solve(matrix, target)
    return coefficients, matrix


def coefficient_error(factor, columns):
    whitened = []
    for i, row in enumerate(factor):
        value = float(i in columns) - sum(row[j] * whitened[j] for j in range(i))
        whitened.append(value / row[i])
    return sqrt(sum(value * value for value in whitened))


class Demand:
    def __init__(self, forecast):
        self.forecast = forecast
        self.today = forecast.today
        self.index = {creator: i for i, creator in enumerate(CREATORS)}
        impacts = forecast.impacts
        history = forecast.strategy.history
        self.shape = {date: context.organic * exp(-(date - 1) / 112)
                      for date, context in forecast.context.items()}
        signal = [[0.0] * len(CREATORS) for _ in range(self.today)]
        attribution = [[0.0] * len(CREATORS) for _ in signal]
        self.evidence = dict.fromkeys(CREATORS, 0.0)
        for impact in impacts:
            post = impact.post
            idx = self.index[post.creator]
            evidence = 0.0
            for lag, orders in enumerate(impact.regular, 1):
                date = post.day + lag
                if date >= self.today:
                    break
                signal[date][idx] += orders
                if lag <= 9:
                    attribution[date][idx] += orders
                if date in history and not history[date].stockout:
                    evidence += LAG[lag - 1]
            self.evidence[post.creator] += evidence * min(1.25, impact.views / 3600)
        self.measured = sum(self.evidence.values())

        quiet = [row.regular / self.shape[date] for date, row in history.items()
                 if not row.stockout and not row.direct and sum(signal[date]) < 1.5]
        if quiet:
            typical = (55 + 2 * sum(quiet)) / (1 + 2 * len(quiet))
        else:
            active = [(row.regular - sum(signal[date])) / self.shape[date]
                      for date, row in history.items() if not row.stockout]
            typical = max(12, median(active)) if active else 55
        typical = clamp(typical, 3, 1100)
        priors = [(typical, max(32, typical * .62)), (0, max(10, typical * .47)), (1, .91)]
        priors += [(0, .60)] * len(CREATORS)
        priors += [(0, max(6, typical * .135))] * 5
        priors.append((DIRECT_SUBSTITUTION, .22))
        observations = []
        for date, row in history.items():
            if row.stockout:
                continue
            feature = self.shape[date]
            media = signal[date]
            week_features = [feature if i == (date - 1) // 7 else 0 for i in range(5)]
            features = [feature, feature * (date - 1) / 35, sum(media),
                        *media, *week_features, -row.direct]
            observations.append((features, row.regular, self.today - date))
        coefficients, factor = fit_orders(observations, priors)
        self.coefficients = coefficients
        self.global_scale = clamp(coefficients[2], .04, 7.0)
        self.mean_scale = {}
        self.error = {}
        actual = [0.0] * len(CREATORS)
        expected = [0.0] * len(CREATORS)
        for date, row in history.items():
            weights = attribution[date]
            total_weight = sum(weights)
            total_claims = sum(row.claims.get(c, 0) for c in CREATORS if weights[self.index[c]] > 1)
            if row.stockout or total_claims < 8 or sum(value > 2 for value in weights) < 2:
                continue
            for creator, idx in self.index.items():
                if weights[idx] > 1:
                    actual[idx] += row.claims.get(creator, 0)
                    expected[idx] += total_claims * weights[idx] / total_weight
        for creator, idx in self.index.items():
            claim_ratio = clamp((45 + actual[idx]) / (45 + expected[idx]), .53, 1.85)
            self.mean_scale[creator] = clamp((coefficients[2] + coefficients[3 + idx]) *
                                             claim_ratio ** .22, .025, 8.0)
            self.error[creator] = coefficient_error(factor, (2, 3 + idx))
        self.organic = [0.0] * (LAST_ORDER + 1)
        this_week = (self.today - 1) // 7
        weekly = coefficients[3 + len(CREATORS):-1]
        for date in range(self.today, LAST_ORDER + 1):
            week = (date - 1) // 7
            offset = weekly[min(week, this_week)] * .43 ** max(0, week - this_week)
            trend_date = min(date, max(24, self.today + 12))
            natural = coefficients[0] + coefficients[1] * (trend_date - 1) / 35 + offset
            self.organic[date] = clamp(natural, max(1, typical * .19), typical * 3 + 80) * self.shape[date]

        self.organic_margin, self.paid_margin = self._regular_margins(signal)

        direct_history = sum(row.direct for row in history.values())
        direct_mix = 52 / (52 + direct_history)
        self.direct_scale = forecast.direct_scale * clamp(self.global_scale, .38, 3.8) ** (.43 * direct_mix)
        self.direct_error = max(.14, .63 * direct_mix ** .50) * self.direct_scale
        self.direct_substitution = clamp(coefficients[-1], 0, .92)
        self.substitution_error = coefficient_error(factor, (len(priors) - 1,))

    def special_scale(self, post, uncertainty):
        actual, expected = self.forecast.direct_by_creator.get(post.creator, (0.0, 0.0))
        own_actual, own_expected = self.forecast.direct_by_post.get(post, (0.0, 0.0))
        local_expected = max(0, expected - own_expected)
        local_actual = max(0, actual - own_actual)
        mean = (68 * self.direct_scale + local_actual) / (68 + local_expected)
        if own_expected:
            mean = (38 * mean + own_actual) / (38 + own_expected)
        error = self.direct_error * (95 / (95 + expected)) ** .32
        return clamp(mean + uncertainty * error, .02, 5.0)

    def _regular_margins(self, signal):
        pooled = self.forecast.regular_margin
        rate = clamp((192.35 - pooled) / 388.05, .007, .90)
        history = self.forecast.strategy.history
        cohorts = []
        for day, sold in history.items():
            settled = history.get(day + 6)
            if settled is None or sold.regular < 5:
                continue
            background = self.shape[day] * max(1, self.coefficients[0] +
                self.coefficients[1] * (day - 1) / 35 +
                self.coefficients[3 + len(CREATORS) + (day - 1) // 7])
            lift = sum(signal[day][idx] * self.mean_scale[creator]
                       for creator, idx in self.index.items())
            lift /= 1 + lift / (650 + 2.7 * background)
            media_share = lift / (background + lift)
            fraction = min(sold.regular, settled.returns) / sold.regular
            variance = max(.045, rate * (1 - rate)) / sold.regular + .030 ** 2
            weight = exp(-(self.today - day - 6) / 31) / variance
            cohorts.append((media_share, fraction, weight))
        if not cohorts:
            return pooled, pooled
        total_weight = sum(w for _, _, w in cohorts)
        exposure = sum(x * w for x, _, w in cohorts) / total_weight
        separation = sum(w * (x - exposure) ** 2 for x, _, w in cohorts)
        association = sum(w * (x - exposure) * (y - rate) for x, y, w in cohorts)
        difference = clamp(association / (separation + 1 / .105 ** 2), -.24, .28)
        organic = clamp(rate - exposure * difference, .007, .90)
        paid = clamp(rate + (1 - exposure) * difference, .007, .90)
        return money_per_order(organic), money_per_order(paid)

    def scale(self, creator, uncertainty):
        mean = self.mean_scale[creator]
        return clamp(mean + uncertainty * self.error[creator], .015, 9)


class Portfolio:
    def __init__(self, demand, impacts=None):
        self.demand = demand
        self.forecast = demand.forecast
        self.today = self.forecast.today
        self.impacts = self.forecast.impacts if impacts is None else impacts
        self.posts = tuple(impact.post for impact in self.impacts)
        self.values = {}

    def with_post(self, post, impact=None):
        posts = self.posts + (post,)
        next_impacts = tuple(self.forecast.add_overlap(old, post) for old in self.impacts)
        if impact is None:
            impact = self.forecast.impact(post, posts)
        return Portfolio(self.demand, next_impacts + (impact,))

    def value(self, uncertainty, organic_shift=0):
        scenario = (uncertainty, organic_shift)
        if scenario in self.values:
            return self.values[scenario]
        demand = self.demand
        regular = [0.0] * (LAST_ORDER + 1)
        direct = [0.0] * (LAST_ORDER + 1)
        substitution = clamp(demand.direct_substitution - .46 * uncertainty *
                             demand.substitution_error, 0, .99)
        for impact in self.impacts:
            post = impact.post
            age = max(0, self.today - post.day - 1)
            if age < len(impact.regular):
                scale = demand.scale(post.creator, uncertainty)
                for i in range(age, len(impact.regular)):
                    regular[post.day + 1 + i] += impact.regular[i] * scale
            if impact.direct and age < len(impact.direct):
                special_scale = demand.special_scale(post, uncertainty)
                capacity = max(0, post.units - sum(post.direct_sales.values()))
                for i in range(age, len(impact.direct)):
                    sold = min(capacity, impact.direct[i] * special_scale)
                    direct[post.day + 1 + i] += sold
                    capacity -= sold
                    if capacity <= 0:
                        break

        inventory = self.forecast.strategy.openings[self.today].stock
        ordinary_value = 0.0
        direct_orders = 0.0
        cumulative_extra = 0.0
        for date in range(self.today, LAST_ORDER + 1):
            if date == RESTOCK_DAY and date > self.today:
                inventory += RESTOCK
            normal = demand.organic[date] * (1 + organic_shift)
            natural = normal * max(.80, 1 - max(0, cumulative_extra) / 14500)
            lift = regular[date] / (1 + regular[date] / (650 + 2.7 * normal))
            ordinary = min(inventory, max(0, natural + lift - substitution * direct[date]))
            inventory -= ordinary
            paid_orders = ordinary * lift / max(1e-6, natural + lift)
            ordinary_value += ordinary * demand.organic_margin + paid_orders * (
                demand.paid_margin - demand.organic_margin)
            direct_orders += direct[date]
            cumulative_extra += ordinary + direct[date] - normal
        value = ordinary_value + direct_orders * self.forecast.presale_margin
        self.values[scenario] = value
        return value

    def uplift(self, other, uncertainty, organic_shift=0):
        return other.value(uncertainty, organic_shift) - self.value(uncertainty, organic_shift)


MARKUPS = (0., .028, .058, .092, .135, .190, .265, .365)
WIN_PRIOR = (.57, .66, .75, .83, .90, .95, .978, .994)


def prior_win_probability(markup):
    for i in range(1, len(MARKUPS)):
        if markup <= MARKUPS[i]:
            fraction = (markup - MARKUPS[i - 1]) / (MARKUPS[i] - MARKUPS[i - 1])
            return WIN_PRIOR[i - 1] + fraction * (WIN_PRIOR[i] - WIN_PRIOR[i - 1])
    return WIN_PRIOR[-1]


class Auction:
    def __init__(self, strategy, creator, slot):
        self.records = []
        self.same_slot = []
        for date, previous, target, bid, markup, won in strategy.bid_history:
            age = strategy.day - date
            if age > 28:
                continue
            weight = exp(-age / 15) * (1.12 if previous == creator else .46)
            self.records.append((markup, won - prior_win_probability(markup), weight))
            if previous == creator and target == slot and age <= 4 and not won:
                self.same_slot.append((bid, age))

    def probability(self, bid, ask):
        cutoff = (bid - ask) / max(1, ask)
        residual, total = 0.0, 2.0
        for markup, surprise, weight in self.records:
            weight *= exp(-abs(markup - cutoff) / .078)
            residual += surprise * weight
            total += weight
        probability = prior_win_probability(cutoff) + 1.05 * residual / total
        for rejected, age in self.same_slot:
            if bid <= rejected:
                probability = min(probability, .27 + .09 * age)
        return clamp(probability, .06, .995)

    def prices(self, ask, ceiling):
        bids = {ask + int(ask * percentage + .5) for percentage in MARKUPS}
        if ceiling > ask:
            bids.add(ceiling)
        for rejected, _ in self.same_slot:
            bids.add(max(ask, rejected + max(1, int(.018 * ask))))
        return sorted(bid for bid in bids if ask <= bid <= ceiling)


class Choice:
    __slots__ = ('score', 'offer', 'portfolio')

    def __init__(self, score, offer, portfolio):
        self.score = score
        self.offer = offer
        self.portfolio = portfolio


class Planner:
    def __init__(self, strategy, observation):
        self.strategy = strategy
        self.today = strategy.day
        self.forecast = Forecast(strategy)
        self.demand = Demand(self.forecast)
        self.portfolio = Portfolio(self.demand)
        self.available = min(BUDGET, max(0, observation['remaining_fen'] // 100))
        self.capacity = max(0, observation.get('presale_capacity', 0))
        on_hand = strategy.openings[self.today].stock
        supply = on_hand + (RESTOCK if self.today < RESTOCK_DAY else 0)
        self.stock_pressure = sum(self.demand.organic) / max(1, supply)
        self.organic_error = .12 + .14 * exp(-len(strategy.history) / 9)
        self.contracted = set(strategy.posts)
        self.auctions = {}
        self.selected = []
        self.special = None
        self.unobserved = {c: 0.0 for c in CREATORS}
        for impact in self.forecast.impacts:
            elapsed = max(0, self.today - impact.post.day - 1)
            left = max(0, 1 - elapsed / 6)
            self.unobserved[impact.post.creator] += left * min(1.25, impact.views / 6200)

    def _cash_hurdle(self):
        time_left = (LAST_DECISION - self.today) / (LAST_DECISION - 1)
        ahead_of_pace = max(0, time_left - self.available / BUDGET)
        return .035 + .025 * time_left + .42 * ahead_of_pace

    def _learning_value(self, quote, post, mean, optimistic):
        if quote <= 0 or mean < .46 * quote or self.today > 26:
            return 0.0
        near = max(0, 1 - max(0, post.day - 11) / 25)
        urgency = exp(-max(0, post.day - self.today - 2) / 7)
        pending = sum(self.unobserved.values()) + .85 * len(self.selected)
        market_need = 1 / (1 + .68 * self.demand.measured + .63 * pending)
        own_need = 1 / (1 + 1.30 * self.demand.evidence[post.creator] +
                         1.4 * self.unobserved[post.creator])
        if post.presale:
            own_need *= .60
        spread = max(0, optimistic - mean)
        value = ((.38 * market_need + .14 * own_need) * spread + 2000 * market_need)
        return min(.46 * quote, near * urgency * value)

    def _can_spend(self, cost, mean, downside):
        evidence = self.demand.measured
        if evidence >= 4.3 or (evidence >= 1.05 and downside >= cost):
            return True
        spent = BUDGET - self.available
        cap = 13300 + 20000 * evidence + 12500 * max(0, evidence - 1.05)
        cap += 750 * min(self.today - 1, 13)
        if not self.strategy.posts and not self.selected and self.special is None:
            cap = max(cap, min(19000, 9400 + .4 * max(0, downside - cost)))
        cap += min(4800, .15 * max(0, mean - 1.6 * cost))
        return spent + cost <= cap

    def _priority(self, choice):
        early = clamp(1 - self.demand.measured / 3.2, 0, 1)
        offer = choice.offer
        cost = max(3400, offer.bid + offer.fixed)
        delay = max(0, offer.day - self.today - 2)
        return choice.score * (6600 / cost) ** (.46 * early) * exp(-.12 * early * delay)

    def _increment(self, before, after):
        mean = before.uplift(after, 0.0)
        downside = before.uplift(after, -.65)
        if self.stock_pressure >= .62:
            over = before.uplift(after, 0.0, self.organic_error)
            under = before.uplift(after, 0.0, -self.organic_error)
            mean = .66 * mean + .17 * (over + under)
            downside = min(downside, .72 * over + .28 * mean)
        return mean, downside

    def _terms(self):
        chosen = {offer.creator for offer in self.selected}
        if self.special is not None:
            chosen.add(self.special.creator)
        for creator, card in self.strategy.cards.items():
            if creator in chosen:
                continue
            slot = card.get('slot_day')
            ask = card.get('ask_yuan', BUDGET + 1)
            if self._open_slot(creator, slot) and 0 <= ask <= self.available:
                yield Offer(creator, slot, '', 'single', ask=ask)
            option = card.get('option')
            if option and option['open_day'] <= self.today <= min(option['expires'], LAST_DECISION):
                slot = option['day']
                strike = option['strike_yuan']
                if self._open_slot(creator, slot) and 0 <= strike <= self.available:
                    yield Offer(creator, slot, '', 'renew', ask=strike, bid=strike)
            card_special = card.get('presale')
            if self.special is None and self.capacity and card_special:
                slot = card_special['day']
                units = min(self.capacity, card_special['units'])
                fixed = card_special['guarantee_yuan']
                commission = card_special['commission_yuan']
                if (self._open_slot(creator, slot) and units > 0 and fixed >= 0 and commission >= 0
                        and fixed + units * commission <= self.available):
                    yield Offer(creator, slot, '', 'presale', fixed=fixed,
                                units=units, commission=commission)

    def _open_slot(self, creator, slot):
        return (slot is not None and self.today < slot <= LAST_POST and
                (creator, slot) not in self.contracted)

    def _briefs(self, term):
        ranked = []
        special = term.deal == 'presale'
        ordinary_unit = self.demand.paid_margin * self.demand.mean_scale[term.creator]
        direct_unit = max(0, self.forecast.presale_margin -
                          .65 * self.demand.direct_substitution * self.forecast.regular_margin)
        posts = self.portfolio.posts
        for brief in BRIEFS:
            post = Post(term.creator, term.day, brief, special, term.units)
            impact = self.forecast.impact(post, posts + (post,))
            rough = (ordinary_unit * sum(impact.regular) +
                     direct_unit * min(post.units, self.demand.special_scale(post, 0) * sum(impact.direct)))
            ranked.append((rough, post, impact))
        ranked.sort(key=lambda item: item[0], reverse=True)
        return ranked[:2]

    def _auction(self, term):
        key = (term.creator, term.day)
        if key not in self.auctions:
            self.auctions[key] = Auction(self.strategy, *key)
        return self.auctions[key]

    def _option_value(self, term, after, first_mean):
        card = self.strategy.cards[term.creator]
        slot = card.get('option_day')
        fee = card.get('option_fee_yuan', 0)
        strike = card.get('option_strike_yuan', 0)
        if (card.get('option') or not self._open_slot(term.creator, slot) or
                slot < term.day + 4 or term.day + 2 > LAST_DECISION or fee <= 0 or
                strike < 0 or first_mean < 1.04 * term.ask or fee + term.ask > self.available):
            return 0.0, 0
        future = []
        for brief in (NATIVE[term.creator], 'organize' if NATIVE[term.creator] != 'organize' else 'device'):
            next_post = Post(term.creator, slot, brief)
            both = after.with_post(next_post)
            future.append((after.uplift(both, 0.0), after.uplift(both, -.65), after.uplift(both, .80)))
        mean, low, high = max(future, key=lambda values: values[0])
        if mean < .94 * strike:
            return 0.0, 0
        recent = [row for row in self.strategy.card_history[term.creator]
                  if self.today - row[0] < 16]
        prices = sorted(price for _, date, price in recent if date is not None and price is not None)
        normal_price = 1.10 * (prices[(len(prices) - 1) // 3] if prices else term.ask)
        availability = (2.5 + len(prices)) / (4 + len(recent))
        chances = max(2, min(5, slot - term.day - 2))
        replace_probability = min(.91, 1 - (1 - .63 * availability) ** chances)
        reserve = 0.0
        for chance, revenue in zip((.22, .56, .22), (low, mean, high)):
            true_strike = strike * (1 + self._cash_hurdle())
            renewal = max(0, revenue - true_strike)
            replacement = replace_probability * max(0, revenue - normal_price)
            reserve += chance * max(0, renewal - replacement)
        return .72 * reserve, fee

    def _score(self, term, post, impact):
        portfolio = self.portfolio
        after = portfolio.with_post(post, impact)
        mean, downside = self._increment(portfolio, after)
        special = term.deal == 'presale'
        quote = term.fixed if special else term.ask
        weighted = mean - (.25 if special else .19) * max(0, mean - downside)
        if quote and weighted < 1.19 * quote and self.today <= 26:
            optimistic = portfolio.uplift(after, .80)
            weighted += self._learning_value(quote, post, mean, optimistic)
        cash = 1 + self._cash_hurdle()
        if special:
            if not self._can_spend(term.fixed, mean, downside):
                return None
            score = weighted - cash * term.fixed - .014 * term.units * term.commission
            offer = Offer(term.creator, term.day, post.brief, term.deal, fixed=term.fixed,
                          units=term.units, commission=term.commission)
            return Choice(score, offer, after)
        if term.deal == 'renew':
            expiry = min(self.strategy.cards[term.creator]['option']['expires'], LAST_DECISION)
            if self.today < expiry and (downside < 1.27 * quote or self.today + 2 < expiry):
                return None
            if not self._can_spend(term.bid, mean, downside):
                return None
            offer = Offer(term.creator, term.day, post.brief, 'renew', ask=term.ask, bid=term.bid)
            return Choice(weighted - cash * term.bid, offer, after)

        auction = self._auction(term)
        best = None
        option_value, option_fee = self._option_value(term, after, mean)
        choices = [('single', 0.0, 0)]
        if option_fee and option_value > cash * option_fee + 250:
            choices.append(('option', option_value, option_fee))
        for deal, option_bonus, fee in choices:
            ceiling = min(self.available - fee, int((weighted + option_bonus) / cash) - fee,
                          term.ask + max(150, int(term.ask * .39)))
            for bid in auction.prices(term.ask, ceiling):
                if not self._can_spend(bid + fee, mean, downside):
                    continue
                probability = auction.probability(bid, term.ask)
                score = probability * (weighted + option_bonus - cash * (bid + fee))
                if best is None or score > best.score:
                    offer = Offer(term.creator, term.day, post.brief, deal, ask=term.ask,
                                  bid=bid, fixed=fee, probability=probability)
                    best = Choice(score, offer, after)
        return best

    def action(self):
        while len(self.selected) + int(self.special is not None) < len(self.strategy.cards):
            best = None
            priority = 0.0
            for term in self._terms():
                for _, post, impact in self._briefs(term):
                    choice = self._score(term, post, impact)
                    if choice is None:
                        continue
                    rank = self._priority(choice)
                    if rank > priority:
                        best = choice
                        priority = rank
            if best is None:
                break
            offer = best.offer
            self.available -= offer.reservation()
            self.portfolio = best.portfolio
            if offer.deal == 'presale':
                self.special = offer
            else:
                self.selected.append(offer)
        action = {}
        self.strategy.pending = self.selected[:]
        if self.selected:
            action['book'] = [offer.proposal() for offer in self.selected]
        if self.special is not None:
            action['presale'] = {'creator': self.special.creator, 'brief': self.special.brief}
            self.strategy.pending.append(self.special)
        return action


_STATE = None


def decide(observation):
    global _STATE
    day = observation['day']
    if not 1 <= day <= LAST_DECISION:
        return {}
    if _STATE is None or day == 1 or day < _STATE.day:
        _STATE = Strategy()
    if day == _STATE.day:
        return _STATE.action
    _STATE.observe(observation)
    _STATE.action = Planner(_STATE, observation).action()
    return _STATE.action
