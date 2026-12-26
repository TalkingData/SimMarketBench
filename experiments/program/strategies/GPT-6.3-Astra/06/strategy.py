from math import ceil, exp, floor, log, sqrt

AUDIENCES = ('stand', 'walk', 'office')
SHOES = ('flex', 'support')
PAGES = ('look', 'fit', 'test')
SIZES = tuple(range(36, 44))
PRICE = (299, 369)
BATCHES = (8, 15, 22, 29, 36)
QUESTIONS = ('style_questions', 'fit_questions', 'wear_questions')
QUESTION_PRIORS = ((.12, .38, .50), (.14, .37, .49), (.50, .31, .19))
AUDIENCE_PRIOR = (.34, .37, .29)
WIDTH_RISK = ((.105, .040), (.075, .042), (.056, .045))
USE_RISK = ((.112, .050), (.060, .071), (.046, .066))
SIZE_PRIOR = (
    (.045, .083, .149, .192, .199, .160, .119, .053),
    (.043, .080, .143, .192, .196, .170, .119, .057),
    (.073, .120, .177, .196, .178, .134, .086, .036),
)
SUPPORT_PRIOR = ((.30, .82), (.19, .73), (.15, .68))


def clamp(x, low, high):
    return min(high, max(low, x))


def normalized(values):
    total = sum(values)
    if total > 0:
        return tuple(value / total for value in values)
    return (1.0 / len(values),) * len(values)


def groups(mapping, default=0):
    mapping = mapping or {}
    return tuple(mapping.get(group, default) for group in AUDIENCES)


def sku_values(mapping, default=0):
    mapping = mapping or {}
    return tuple(mapping.get(shoe, {}).get(str(size), default)
                 for shoe in SHOES for size in SIZES)


class Opening:
    def __init__(self, obs):
        channel = obs.get('channel') or {}
        market = obs.get('market') or {}
        discovery = obs.get('discovery') or {}
        season = obs.get('season') or {}
        bulletin = obs.get('category_cycle') or {}
        self.day = obs.get('day', obs.get('round', 1))
        self.stock = sku_values(obs.get('stock'))
        self.supply = sku_values(obs.get('supply'))
        self.regular = sku_values(season.get('committed_regular'))
        costs = season.get('standard_cost_fen') or {}
        self.cost = (costs.get('flex', 12600) / 100, costs.get('support', 16800) / 100)
        self.trade = tuple(x / 100 for x in sku_values(season.get('tradein_fen'), 7200))
        self.excess = tuple(x / 100 for x in sku_values(season.get('excess_tradein_fen'), 3500))
        self.trade_cap = sku_values(season.get('tradein_capacity'), 10)
        self.heat = groups(market.get('segment_heat'), 100)
        self.intent = groups(discovery.get('intent_index'), 100)
        self.enquiries = groups(channel.get('enquiries'))
        self.index = clamp(bulletin.get('index', 100) / 100, .68, 1.38)
        self.rating = market.get('store_rating_x100', 440)
        self.rival_focus = market.get('rival_focus', '')
        self.rival_offer = market.get('rival_offer_yuan', 0)
        floors = discovery.get('floor_yuan') or {}
        self.floor = groups(floors, 0)
        self.quoted = tuple(group in floors for group in AUDIENCES)
        self.wallet = max(0, discovery.get('wallet_fen', 28_000_000) // 100)
        self.permanent = channel.get('permanent_slots', 0)
        self.slots = self.permanent + channel.get('temp_slots', 0)
        self.due = channel.get('aftercare_due', 0)
        self.late = channel.get('late_handover', False)
        agency = channel.get('tomorrow_agency') or {}
        self.agency_pool = agency.get('pool_slots', 0)
        self.agency_floor = agency.get('min_yuan_per_slot', 0)
        purpose = channel.get('inquiry_purpose') or {}
        self.purpose = []
        for group, prior in zip(AUDIENCES, QUESTION_PRIORS):
            observed = purpose.get(group) or {}
            self.purpose.append(normalized(tuple(observed.get(key, 0) + 36 * p
                                                 for key, p in zip(QUESTIONS, prior))))

    def shares(self):
        market_share = normalized(tuple(p * (max(25, h) / 100) ** .65
                                        for p, h in zip(AUDIENCE_PRIOR, self.heat)))
        total = sum(self.enquiries)
        return tuple((n + 125 * p) / (total + 125)
                     for n, p in zip(self.enquiries, market_share))


# Log conversion coefficients. Paid traffic has a separate level per audience.
DEMAND_PRIOR = (-1.42, .01, .02, -.02, .14, .09, .015, -.085,
                .045, .020, .50, .135, .43, -.13, -.13, .0, .0, .0, .0, .04, .0, .04, .01, -.04, -.42)
DEMAND_PRECISION = (13, 25, 25, 25, 58, 33, 33, 33, 39, 39, 22, 36, 11, 43,
                    6.0, 14, 14, 14, 52, 52, 52, 52, 52, 52, 22)
DEMAND_LIMITS = ((-3.55, -.22), (-.70, .70), (-.70, .70), (-.70, .70), (-.55, .75),
                 (-.68, .68), (-.68, .68), (-.68, .68), (-.46, .53), (-.46, .53),
                 (-.45, 1.48), (-.36, .64), (-.17, 1.44), (-.75, .23),
                 (-2.16, 1.16), (-.98, .70), (-.98, .70), (-.98, .70)) + ((-.65, .65),) * 6 + ((-1.8, .02),)


def intent_factors(opening, reference, group):
    value = max(1, opening.intent[group])
    base = max(1, reference[group])
    ratio = clamp(value / base, .52, 1.75)
    return ratio ** .28, ratio ** .78


def features(opening, focus, shoe, page, consult, coupon, group, unserved=0):
    rival_weight = .92 if opening.rival_focus == SHOES[shoe] else .38
    return ((0, 1.0), (1 + group, 1.0), (4, float(focus == group)),
            (5 + group, float(shoe)), (8, float(page == 1)), (9, float(page == 2)),
            (10, opening.purpose[group][page] - 1 / 3),
            (11, consult * (1.0 if group == focus else .16)),
            (12, coupon / (coupon + 55)),
            (13, rival_weight * opening.rival_offer / (opening.rival_offer + 43)),
            (18 + 2 * group, float(page == 1)), (19 + 2 * group, float(page == 2)),
            (24, unserved))


def solve_positive(matrix, vector):
    n = len(vector)
    lower = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            value = matrix[i][j] - sum(lower[i][k] * lower[j][k] for k in range(j))
            if i == j:
                lower[i][i] = sqrt(max(1e-9, value))
            else:
                lower[i][j] = value / lower[j][j]
    forward = [0.0] * n
    answer = [0.0] * n
    for i in range(n):
        forward[i] = (vector[i] - sum(lower[i][j] * forward[j] for j in range(i))) / lower[i][i]
    for i in range(n - 1, -1, -1):
        answer[i] = (forward[i] - sum(lower[j][i] * answer[j] for j in range(i + 1, n))) / lower[i][i]
    return answer


def fit_demand(parameters, rows):
    if not rows:
        return parameters
    n = len(parameters)
    parameters = list(parameters)
    for _ in range(3):
        gradient = [p * (mean - value) for p, mean, value in
                    zip(DEMAND_PRECISION, DEMAND_PRIOR, parameters)]
        information = [[0.0] * n for _ in range(n)]
        for i, precision in enumerate(DEMAND_PRECISION):
            information[i][i] = precision
        for x, group, organic, paid, orders, weight in rows:
            rate = exp(clamp(sum(parameters[i] * v for i, v in x), -4.6, -.02))
            paid = paid * exp(parameters[14] + parameters[15 + group])
            exposure = max(.1, organic + paid)
            prediction = exposure * rate
            paid_fraction = paid / exposure
            active = tuple((i, v) for i, v in x if v) + ((14, paid_fraction), (15 + group, paid_fraction))
            error = clamp(orders - prediction, -3 * sqrt(prediction + 4), 4 * sqrt(prediction + 4))
            residual = weight * error
            curvature = weight * prediction
            for i, v in active:
                gradient[i] += residual * v
                for j, u in active:
                    if j <= i:
                        information[i][j] += curvature * v * u
        step = solve_positive(information, gradient)
        parameters = [clamp(value + .85 * clamp(delta, -.65, .65), low, high)
                      for value, delta, (low, high) in zip(parameters, step, DEMAND_LIMITS)]
        if max(abs(x) for x in step) < .012:
            break
    return parameters


class Record:
    def __init__(self, op, action):
        self.op = op
        self.action = action
        self.day = op.day
        self.focus = AUDIENCES.index(action['audience'])
        self.shoe = SHOES.index(action['shoe'])
        self.page = PAGES.index(action['page'])
        self.consult = action['guide'] == 'consult'
        self.coupon = action['coupon_yuan']
        self.stockout = [int(x <= 0) for x in op.stock]
        self.request = [0] * 16
        if 'restock' in action:
            req = action['restock']
            self.request[8 * SHOES.index(req['shoe']) + req['size'] - 36] = req['pairs']
        self.sent = [0] * 16
        self.returned = [0] * 16
        self.shipped = [0] * 16
        self.gross = 0
        self.completed = False

    def close(self, recent, market, today):
        self.completed = True
        finance = recent.get('finance_fen', {})
        self.gross = recent.get('gross_orders', 0)
        self.referrals = recent.get('referred_orders', 0)
        self.entries = recent.get('store_entries', 0)
        self.has_entries = 'store_entries' in recent
        self.has_service = 'checkout_slots' in (recent.get('service_slots') or {})
        self.orders = groups(market.get('store_orders'))
        self.pool = groups(market.get('pool'))
        self.other = groups(market.get('other'))
        self.paid = groups(market.get('brand'))
        self.organic = max(0, self.entries - sum(self.paid))
        support = (finance.get('gross_fen', 0) / 100 - (299 - self.coupon) * self.gross) / 70
        if 'gross_fen' not in finance:
            support = self.gross * SUPPORT_PRIOR[self.focus][self.shoe]
        support = clamp(round(support), 0, self.gross)
        self.style_count = (self.gross - support, support)
        slot = recent.get('service_slots') or {}
        self.exchanges = recent.get('exchanges', 0)
        self.guided = recent.get('consultations', slot.get('consult_slots', 0))
        self.checkout = slot.get('checkout_slots', 0)
        self.reserved = self.op.slots * self.action['exchange_reserve_pct'] // 100
        self.exchange_load = self.reserved if self.op.late else self.exchanges
        self.presale = max(0, self.op.slots - self.exchange_load)
        self.saturated = self.guided + self.checkout >= self.presale
        self.award = recent.get('agency_award') or {}
        self.damaged = recent.get('damaged', 0)
        self.restocked = recent.get('return_restock', 0)
        if 'expedite_fen' in finance and sum(self.request):
            at = self.request.index(max(self.request))
            self.request[at] = min(self.request[at], round(finance['expedite_fen'] / 650))
        self.fittings = []
        self.moves = []
        for row in recent.get('fittings') or ():
            s = SHOES.index(row['shoe'])
            i = s * 8 + row['size'] - 36
            qty = row['pairs']
            if row['outcome'] != 'kept':
                self.returned[i] += qty
            if row.get('sent_size') is not None:
                target = s * 8 + row['sent_size'] - 36
                self.sent[target] += qty
                self.moves.append((i, target, qty))
            self.fittings.append((row['order_day'], AUDIENCES.index(row['segment']), s, i,
                                  row['attempt'], row['outcome'], row['reason'], qty))
        for i in range(16):
            if today.stock[i] == 0 and not self.stockout[i] and today.day not in BATCHES:
                self.stockout[i] = .44


class Returns:
    def __init__(self, history, book):
        # Competing first-try outcomes. Pool sparse page and guide effects
        # over customers with similar fitting risks, not over settlement dates.
        self.first = [[[0] * 5 for s in SHOES] for g in AUDIENCES]
        self.size_effect = {}
        self.use_effect = {}
        self.change_effect = {}
        self.exchanged = self.eligible = 0
        self.second = self.second_kept = 0
        self.sizes = [[[0] * 8 for _ in SHOES] for _ in AUDIENCES]
        self.shoe_mix = [[[0, 0] for _ in SHOES] for _ in AUDIENCES]
        self.damage = (5 + sum(r.damaged for r in history)) / (66 + sum(r.damaged + r.restocked for r in history))
        for receipt in history:
            at_capacity = receipt.exchanges >= receipt.reserved
            for day, g, s, i, attempt, result, reason, qty in receipt.fittings:
                if attempt:
                    self.second += qty
                    if result == 'kept':
                        self.second_kept += qty
                    continue
                original = book.get(day)
                if not original or not original.completed:
                    continue
                if reason == 'size' and not at_capacity:
                    self.eligible += qty
                    if result == 'exchanged':
                        self.exchanged += qty
                self.sizes[g][s][i % 8] += qty
                self.shoe_mix[g][original.shoe][s] += qty
                counts = self.first[g][s]
                counts[0] += qty
                if reason in ('size', 'width', 'use', 'change'):
                    counts[('size', 'width', 'use', 'change').index(reason) + 1] += qty
                guided = original.consult and g == original.focus and original.guided > 0
                for table, key, label in ((self.size_effect, (original.page == 1, guided), 'size'),
                                          (self.use_effect, original.page, 'use'),
                                          (self.change_effect, original.coupon > 0, 'change')):
                    row = table.setdefault(key, [0, 0])
                    row[0] += qty
                    if reason == label:
                        row[1] += qty
        self.keep_after = (26 + self.second_kept) / (34 + self.second)
        self.accept = (16 + self.exchanged) / (23 + self.eligible)
        total = [sum(self.first[g][s][k] for g in range(3) for s in range(2)) for k in range(5)]
        self.overall = [(total[k] + 90 * p) / (total[0] + 90)
                        for k, p in enumerate((1, .125, .061, .062, .045))]
        self.history_size = total[0]
        self.cache = {}

    @staticmethod
    def adjust(effects, key, prior, base, strength):
        count, n = effects.get(key, (0, 0))
        return ((n + strength * prior) / (count + strength)) / max(.005, base)

    def risks(self, g, s, page, guided, coupon):
        key = (g, s, page, bool(guided), coupon > 0)
        if key in self.cache:
            return self.cache[key]
        n, size, width, use, change = self.first[g][s]
        overall = self.overall
        p_size = (size + 85 * overall[1]) / (n + 85)
        p_width = (width + 34 * WIDTH_RISK[g][s] + 14 * overall[2]) / (n + 48)
        p_use = (use + 36 * USE_RISK[g][s] + 18 * overall[3]) / (n + 54)
        p_change = (change + 110 * overall[4]) / (n + 110)
        guided_prior = .69 if guided else 1.07
        page_prior = .85 if page == 1 else 1.09
        size_mult = self.adjust(self.size_effect, (page == 1, bool(guided)),
                                overall[1] * guided_prior * page_prior, overall[1], 120)
        use_mult = self.adjust(self.use_effect, page, overall[3] * (1.18, .99, .86)[page], overall[3], 135)
        change_mult = self.adjust(self.change_effect, coupon > 0, overall[4] * (1.06 if coupon else 1), overall[4], 180)
        p_size *= clamp(size_mult, .42, 1.65)
        other = p_width + p_use * clamp(use_mult, .55, 1.65) + p_change * clamp(change_mult, .60, 1.50)
        value = (clamp(p_size, .015, .42), clamp(other, .025, .54))
        self.cache[key] = value
        return value


def allocate_shipments(rec, book, today):
    # Inventory bridge: the arrivals seen this morning include quality checks
    # on returns from two days ago and rush orders from three days ago.
    returns = book.get(today.day - 2)
    rush = book.get(today.day - 3)
    for s in range(2):
        span = range(8 * s, 8 * s + 8)
        prior = normalized([today.regular[i] + rec.op.stock[i] * .16 + 1 for i in span])
        for i in span:
            delivery = today.regular[i] / 5 if today.day in BATCHES else 0
            if returns:
                delivery += .92 * returns.returned[i]
            if rush:
                delivery += rush.request[i]
            shipped = rec.op.stock[i] + delivery - today.stock[i] - rec.sent[i]
            rec.shipped[i] = clamp(shipped, 0, max(0, rec.op.stock[i] - rec.sent[i]))
        est = sum(rec.shipped[i] for i in span)
        if est > 0:
            for i in span:
                rec.shipped[i] *= rec.style_count[s] / est
        else:
            for i, p in zip(span, prior):
                rec.shipped[i] = rec.style_count[s] * p


class Assortment:
    def __init__(self, op, history, ret):
        start = history[0].op if history else op
        self.sizes = [[None, None] for _ in range(3)]
        self.profile = []
        for s in range(2):
            span = range(8 * s, 8 * s + 8)
            plan = normalized([start.regular[i] + start.stock[i] for i in span])
            size_avg = [sum(v[j] * w for v, w in zip(SIZE_PRIOR, AUDIENCE_PRIOR)) for j in range(8)]
            prior = normalized([.53 * p + .47 * q for p, q in zip(plan, size_avg)])
            # Adjust the denominators for occasions without stock.
            realized = [0.0] * 8
            exposures = [0.0] * 8
            for r in history:
                live = sum(prior[j] * (1 - r.stockout[i]) for j, i in enumerate(span))
                if live < .27:
                    continue
                weight = .55 if r.day + 1 in BATCHES else 1
                gross = weight * r.style_count[s] / live
                for j, i in enumerate(span):
                    realized[j] += weight * r.shipped[i]
                    exposures[j] += gross * (1 - r.stockout[i])
            prof = normalized([(62 * p + n) / (62 + z) for p, n, z in zip(prior, realized, exposures)])
            self.profile.append(prof)
            for g in range(3):
                counts = ret.sizes[g][s]
                adjusted = [max(.45, (z + 150) / (max(exposures) + 150)) for z in exposures]
                self.sizes[g][s] = normalized([p * 85 * (.57 + .43 * SIZE_PRIOR[g][j] / size_avg[j])
                                                + counts[j] / adjusted[j] for j, p in enumerate(prof)])
        self.mix = [[None, None] for _ in range(3)]
        for chosen in range(2):
            total, sup, by_group = 0, 0, [0, 0, 0]
            for r in history:
                if r.shoe != chosen:
                    continue
                coverage = self.coverage(r)
                if min(coverage) < .42:
                    continue
                weight = min(coverage) ** 2
                ns = r.style_count[1] / coverage[1]
                n = ns + r.style_count[0] / coverage[0]
                sup += weight * ns
                total += weight * n
                for g, num in enumerate(r.orders):
                    by_group[g] += weight * num
            center = sum((n + 3) * pair[chosen] for n, pair in zip(by_group, SUPPORT_PRIOR)) / (sum(by_group) + 9)
            actual = (sup + 20 * center) / (total + 20)
            for g in range(3):
                prior = SUPPORT_PRIOR[g][chosen]
                adj = actual + (prior - center) * actual * (1 - actual) / max(.08, center * (1 - center))
                nf, ns = ret.shoe_mix[g][chosen]
                self.mix[g][chosen] = clamp((ns + 70 * clamp(adj, 0, 1)) / (ns + nf + 70), .003, .997)

    def coverage(self, r):
        return tuple(sum(p * (1 - r.stockout[s * 8 + j]) for j, p in enumerate(prof))
                     for s, prof in enumerate(self.profile))

    def availability(self, r, g):
        f, s = self.coverage(r)
        mix = self.mix[g][r.shoe]
        return (1 - mix) * (f + .24 * (1 - f) * s) + mix * (s + .24 * (1 - s) * f)


def fulfillment(stock, mean):
    # Expected fraction served in a day with uncertain unit demand.
    if stock <= 0:
        return 0.0
    if mean <= .001:
        return 1.0
    if stock == 1:
        return (1 - exp(-mean)) / mean
    if stock == 2:
        return (2 - (2 + mean) * exp(-mean)) / mean
    dev = sqrt(mean + .045 * mean * mean)
    z = abs(stock - mean) / dev
    if z > 3.8:
        return min(1.0, stock / mean)
    return clamp((min(stock, mean) - .397 * dev * exp(-1.31 * z - .28 * z * z)) / mean, 0, 1)


ENTRY_LAGS = (.78, .105, .058, .032, .018, .011, .006, .004)


def organic_scale(op):
    heat = sum(h * w for h, w in zip(op.heat, AUDIENCE_PRIOR)) / 100
    return clamp(heat, .55, 1.65) ** .45 * op.index ** .42 * exp(clamp((op.rating - 440) / 220, -.26, .26))


class Traffic:
    def __init__(self, opening, history, book):
        self.book = book
        prior = [77, *(80 * a for a in ENTRY_LAGS)]
        penalty = (1.1, 2.4, 3.2, 4, 6, 8, 9, 9, 10)
        n = len(prior)
        info = [[0.0] * n for _ in prior]
        vector = [a * p for a, p in zip(prior, penalty)]
        for i, p in enumerate(penalty):
            info[i][i] = p
        for r in history:
            if not r.has_entries:
                continue
            x = [organic_scale(r.op)]
            for lag in range(n - 1):
                origin = book.get(r.day - lag)
                x.append(sum(origin.paid) / 80 if origin and origin.completed else 0)
            w = .966 ** (opening.day - r.day - 1)
            for i, a in enumerate(x):
                vector[i] += w * a * r.entries
                for j, b in enumerate(x):
                    info[i][j] += w * a * b
        bounds = [(2, 550), (0, 100)] + [(0, 61)] * (n - 2)
        for _ in range(30):
            for i, (lower, upper) in enumerate(bounds):
                prior[i] = clamp((vector[i] - sum(info[i][j] * prior[j] for j in range(n) if j != i))
                                 / info[i][i], lower, upper)
        self.base = prior[0]
        self.lag = tuple(x / 80 for x in prior[1:])
        self.sales_lag = self.lag
        self.direct_rate = None
        self.reference = []
        common = sorted(v for r in history[-14:] for v in r.op.intent if v > 0) or sorted(opening.intent)
        center = max(1, common[len(common) // 2])
        for g in range(3):
            history_intent = sorted(r.op.intent[g] for r in history[-21:])
            group_level = history_intent[len(history_intent) // 2] if history_intent else center
            w = .65 * len(history_intent) / (len(history_intent) + 5)
            self.reference.append(max(1, center * (1 - w) + group_level * w))
        self.organic = self.natural(opening)
        self.past_entries, self.past_effective = self.cohorts(opening)
        self.today_intent = tuple(intent_factors(opening, self.reference, g)[1] for g in range(3))

    def calibrate(self, op, history, assortment):
        # The arrival lag of orders can differ from the lag measured in
        # storefront entries. Compare orders in a segment with variations in
        # the number of first visits awarded to that segment in the last week.
        if not history:
            return
        paid_samples = sum(sum(r.paid) for r in history)
        if paid_samples < 35:
            return
        lags = len(self.lag)
        n = lags + 4
        # Coefficients are conversions per visitor, baseline varies by group.
        initial = [.265, .27, .25, .035] + [.24 * a for a in self.lag]
        strength = [120.0] * 3 + [380.0] + [115, 110, 125, 150, 185, 200, 210, 220][:lags]
        mat = [[0.0] * n for _ in range(n)]
        vector = [a * b for a, b in zip(initial, strength)]
        for i in range(n):
            mat[i][i] = strength[i]
        exposure = [0.0] * lags
        for r in history:
            organic = self.natural(r.op, r)
            if not sum(r.orders) and r.gross:
                continue
            for g in range(3):
                availability = assortment.availability(r, g)
                if availability < .21:
                    continue
                x = [0.0] * n
                x[g] = organic[g] * intent_factors(r.op, self.reference, g)[0]
                x[3] = x[g] if g == r.focus else 0.0
                for lag in range(lags):
                    origin = self.book.get(r.day - lag)
                    if origin is not None and origin.completed and origin.paid[g]:
                        x[4 + lag] = origin.paid[g] * intent_factors(origin.op, self.reference, g)[1]
                        exposure[lag] += origin.paid[g] * availability
                # Remove the most predictable design effects before learning
                # the shape. Leave segment-specific levels to the main model.
                adj = availability * exp(.40 * (r.op.purpose[g][r.page] - 1 / 3)
                    + .10 * (r.consult and r.focus == g and r.guided > 0)
                    + (.065, .015, -.065)[g] * r.shoe + .0037 * min(70, r.coupon))
                mu = max(3, sum(a * b for a, b in zip(x, initial)) * adj)
                weight = .963 ** (op.day - r.day - 1) * adj / (mu * .75 + 2)
                for i, v in enumerate(x):
                    if not v:
                        continue
                    vector[i] += weight * v * r.orders[g]
                    for j, u in enumerate(x):
                        mat[i][j] += weight * adj * v * u
        coeff = list(initial)
        for _ in range(32):
            for i in range(n):
                coeff[i] = clamp((vector[i] - sum(mat[i][j] * coeff[j] for j in range(n) if j != i)) / mat[i][i],
                                 -.11 if i == 3 else 0, .21 if i == 3 else .93)
        # Correlated lags can give a small spurious positive tail. Shrink
        # distant cohorts toward their observed fraction of store entrants.
        order_shape = [coeff[4]]
        for j in range(1, lags):
            observed = coeff[4+j]
            if self.lag[j] < .045 and observed < .015:
                observed *= .47
            order_shape.append(observed)
        level = sum(order_shape)
        if level <= .005:
            return
        base = clamp(sum(self.lag), .70, 1.15)
        lag_mix = min(.84, .95 * exposure[0] / (exposure[0] + 235))
        lag_mix *= clamp((op.day - 1) / 5, .12, 1.0)
        if exposure[1] < 12:
            lag_mix = 0.0
        self.sales_lag = tuple(base * ((1 - lag_mix) * a + lag_mix * b)
                               for a, b in zip(normalized(self.lag), normalized(order_shape)))
        self.direct_rate = clamp(level, .02, .93)
        self.past_entries, self.past_effective = self.cohorts(op)

    def natural(self, op, record=None):
        mean = self.base * organic_scale(op)
        if record and record.has_entries:
            paid, _ = self.cohorts(op, include_today=True)
            residual = clamp(record.entries - sum(paid), .20 * mean, 3 * mean + 10)
            mean = .40 * mean + .60 * residual
        return tuple(mean * share for share in op.shares())

    def cohorts(self, op, include_today=False):
        entries = [0.0] * 3
        effective = [0.0] * 3
        for lag in range(0 if include_today else 1, len(self.lag)):
            r = self.book.get(op.day - lag)
            if not r or not r.completed or not sum(r.paid):
                continue
            for g, bought in enumerate(r.paid):
                count = bought * self.lag[lag]
                entries[g] += count
                effective[g] += bought * self.sales_lag[lag] * intent_factors(r.op, self.reference, g)[1]
        return tuple(entries), tuple(effective)

    def historical(self, r):
        organic = self.natural(r.op, r)
        paid, effective = self.cohorts(r.op, include_today=True)
        return organic, paid, effective


class Labor:
    def __init__(self, history, traffic):
        self.guides = [[15.4, 70.0] for _ in AUDIENCES]
        self.checkouts = [22.4, 160.0]
        self.checkout_by_page = [[11.2, 80.0] for _ in PAGES]
        self.permanent = history[-1].op.permanent if history else 0
        for r in history:
            if not r.has_service:
                continue
            organic, paid, _ = traffic.historical(r)
            weight = .94 ** (history[-1].day - r.day)
            focus_traffic = max(1, organic[r.focus] + paid[r.focus])
            entries = max(1, sum(organic) + sum(paid))
            if r.has_entries:
                entries = max(entries * .35, r.entries * .75 + entries * .25, 1)
                focus_traffic *= entries / max(1, sum(organic) + sum(paid))
            if r.consult:
                self.add(self.guides[r.focus], r.guided, focus_traffic,
                         r.guided >= r.presale, weight)
            self.add(self.checkouts, r.checkout, entries, r.saturated, weight)
            self.add(self.checkout_by_page[r.page], r.checkout, entries, r.saturated, weight)

    @staticmethod
    def add(total, used, entries, censored, weight):
        if censored:
            if used <= entries * (total[0] / total[1]):
                return
            weight *= .5
        total[0] += used * weight
        total[1] += entries * weight

    def work(self, op, entrants, focus, page, consult, slots):
        g, n = self.guides[focus]
        fit = op.purpose[focus][1] - QUESTION_PRIORS[focus][1]
        wanted_guide = entrants[focus] * clamp(g / n + .23 * fit, .025, .66) if consult else 0
        guide = wanted_guide * fulfillment(slots, wanted_guide)
        consult_cover = guide / max(.01, wanted_guide)
        c, d = self.checkouts
        a, b = self.checkout_by_page[page]
        checkout_rate = clamp(.71 * (c / d) + .29 * (a / b), .012, .53)
        wanted_checkout = max(0, sum(entrants) * checkout_rate - .13 * guide)
        checkout = wanted_checkout * fulfillment(max(0, slots - guide), wanted_checkout)
        unserved = max(0, 1 - checkout / max(.01, wanted_checkout)) if wanted_checkout > .01 else 0
        return guide, consult_cover, checkout, unserved, wanted_guide, wanted_checkout


def training_rows(op, history, traffic, assortment, labor):
    rows = []
    for r in history:
        organic, entered, paid = traffic.historical(r)
        entrants = tuple(a + b for a, b in zip(organic, entered))
        _, guide, _, unmet, guide_wanted, checkout_wanted = labor.work(
            r.op, entrants, r.focus, r.page, r.consult, r.presale)
        if r.has_service:
            if r.consult:
                guide = clamp(r.guided / max(1, guide_wanted), 0, 1)
            if not r.saturated:
                unmet = 0
            else:
                unmet = clamp(1 - r.checkout / max(1, checkout_wanted), 0, 1)
        total = sum(r.orders)
        if not total and r.gross:
            orders = tuple(r.gross * s for s in normalized(entrants))
        else:
            orders = tuple(y * (r.gross / total) for y in r.orders) if total else r.orders
        weight = .956 ** (op.day - r.day - 1)
        for g, y in enumerate(orders):
            availability = assortment.availability(r, g)
            if availability < .16:
                continue
            o = organic[g] * intent_factors(r.op, traffic.reference, g)[0]
            x = features(r.op, r.focus, r.shoe, r.page, guide, r.coupon, g, unmet)
            rows.append((x, g, o * availability, paid[g] * availability,
                         y, weight * min(1.0, .3 + availability)))
    return rows


class Auction:
    def __init__(self, pool, floor, rival_prob, rival_share, evidence):
        self.pool = max(0.0, pool)
        self.floor = max(1, floor)
        self.rival_prob = clamp(rival_prob, .01, .99)
        self.rival_share = clamp(rival_share, .03, 1)
        self.evidence = evidence

    def win_chance(self, bid):
        premium = bid - self.floor
        chance = clamp(.13 + .81 * (1 - exp(-max(0, premium) / (3.9 + .20 * self.floor))), .04, .94)
        success, total = 2.1 * chance, 2.1
        for old_premium, weight, won in self.evidence:
            d = premium - old_premium
            strength = weight * exp(-abs(d) / (4 + .17 * self.floor))
            if (won and d >= 0) or (not won and d <= 0):
                strength = weight * .83
            success += strength * won
            total += strength
        return success / total

    def yield_rate(self, bid, requested):
        if requested <= 0 or bid < self.floor:
            return 0.0
        full = min(requested, self.pool)
        win = self.win_chance(bid)
        residual = min(requested, self.pool * (1 - self.rival_share))
        return full - self.rival_prob * (1 - win) * (full - residual)

    def bids(self, ceiling):
        return tuple(bid for step in (0, 1, 2, 4, 7, 11, 17, 25, 37)
                     if (bid := self.floor + step) <= ceiling)


def visit_markets(op, history):
    result = []
    scale = organic_scale(op)
    for g in range(3):
        pool = 137 * op.shares()[g] * 3 * clamp(scale, .6, 1.45)
        pools, pool_w = 1.8 * pool, 1.8
        auction_w, rivals = 2.8, 1.04
        share, share_w = 1.43, 2.2
        evidence = []
        for r in history:
            total = r.pool[g]
            if total <= 0:
                continue
            age = op.day - r.day - 1
            w = .91 ** age
            if r.day % 7 == op.day % 7:
                w *= 1.6
            old_scale = organic_scale(r.op)
            heat_ratio = clamp(max(1, op.heat[g]) / max(1, r.op.heat[g]), .48, 1.9)
            pools += w * total * clamp(scale / old_scale, .62, 1.50) ** .55 * heat_ratio ** .48
            pool_w += w
            competitive = w * (1.36 if op.rival_focus and r.op.rival_focus == op.rival_focus else .76)
            own = r.paid[g]
            other = r.other[g]
            auction_w += competitive * (.45 if own >= .85 * total and not other else 1)
            if other:
                rivals += competitive
                if not own or own + other < total:
                    share += competitive * other / total
                    share_w += competitive
                elif other >= total * .48:
                    share += .50 * competitive * min(1, other / total + .10)
                    share_w += .50 * competitive
            if r.focus == g and r.action.get('visit_bid_yuan', 0) and other:
                bid = r.action['visit_bid_yuan']
                requested = min(total, r.action['visit_cap_yuan'] // bid)
                if own < requested:
                    evidence.append((bid - max(1, r.op.floor[g]), competitive, False))
                elif own > total * .38 and own + other >= total * .91:
                    evidence.append((bid - max(1, r.op.floor[g]), .63 * competitive, True))
        if op.rival_focus == AUDIENCES[g]:
            auction_w += 1.6
            rivals += 1.3
        result.append(Auction(pools / pool_w, op.floor[g], rivals / auction_w, share / share_w, evidence))
    return result


def agency_market(op, history):
    total, rivals = 2.6, 1.7
    share, share_w = 1.23, 2.3
    evidence = []
    for r in history:
        cap = r.award.get('capacity', 0)
        if not cap:
            continue
        own = r.award.get('own', 0)
        other = r.award.get('rival', 0)
        request = min(cap, r.award.get('requested', 0))
        w = .90 ** (op.day - r.day - 1)
        total += w * (.38 if own >= cap and not other else 1)
        if other:
            rivals += w
            if not own or own + other < cap:
                share += w * other / cap
                share_w += w
            if own < request:
                evidence.append((r.action['agency_bid_yuan'] - r.op.agency_floor, w, False))
            elif request and own + other >= cap:
                evidence.append((r.action['agency_bid_yuan'] - r.op.agency_floor, .66 * w, True))
    return Auction(op.agency_pool, op.agency_floor, rivals / total, share / share_w, evidence)


def sigmoid(value):
    return 1.0 / (1.0 + exp(-clamp(value, -30, 30)))


class Forecast:
    def __init__(self, op, history, book, ret, assortment, traffic):
        self.op = op
        self.ret = ret
        self.assortment = assortment
        self.inbound = [[0.0] * 16 for _ in range(51)]
        self.pending = [0.0] * 16
        self.exchange_targets = [0.0] * 16
        self.moves = [[0.0] * 16 for _ in range(16)]
        for i in range(16):
            for j in (i - 1, i + 1):
                if i // 8 == j // 8:
                    self.moves[i][j] = 5.0
        for r in history:
            for i, j, n in r.moves:
                self.moves[i][j] += n
        self.moves = [tuple((j, f) for j, f in enumerate(normalized(row)) if f > 0)
                      for row in self.moves]
        for day in BATCHES:
            if day > op.day:
                self.inbound[day] = [n / 5 for n in op.regular]
        for r in history:
            self.add_previous(r)
        self.exchange_total = sum(self.exchange_targets)
        # Predict normal volume from available assortment and recent realized orders.
        orders, weights, support = 41.0 * 1.9, 1.9, 21.0 * 1.9
        for r in history:
            coverage = assortment.coverage(r)
            weight = .885 ** (op.day - r.day - 1)
            mix = sum(p[r.shoe] * w for p, w in zip(assortment.mix, r.op.shares()))
            live = (1 - mix) * coverage[0] + mix * coverage[1]
            weight *= .3 + .7 * live
            orders += weight * r.gross / max(.50, live ** .82)
            support += weight * r.style_count[1] / max(.50, coverage[1] ** .82)
            weights += weight
        self.volume = max(1, orders / weights)
        self.support = clamp(support / orders, .04, .96)
        self.tail = clamp((traffic.base + .5 * sum(traffic.past_entries)) * .21,
                          .16 * self.volume, .87 * self.volume)
        self.available = [op.stock[i] + sum(arrivals[i] for arrivals in self.inbound) for i in range(16)]
        flex = sum(self.available[:8])
        support = sum(self.available[8:])
        pool_share = support / max(1, flex + support)
        self.support = clamp(.58 * self.support + .28 * pool_share + .14 * .51, .12, .93)
        self.shadow = [0.0] * 16
        self.scarcity = [0.0] * 16
        self.make_plan(self.volume, self.support, self.tail, False)

    def failure(self, r):
        weights = normalized(r.orders) if sum(r.orders) else r.op.shares()
        size = other = 0.0
        for g, w in enumerate(weights):
            guided = g == r.focus and r.consult and r.guided > 0
            for s, count in enumerate(r.style_count):
                a, b = self.ret.risks(g, s, r.page, guided, r.coupon)
                size += a * w * count / max(1, r.gross)
                other += b * w * count / max(1, r.gross)
        return size, other

    def add_previous(self, r):
        today = self.op.day
        qc = 1 - self.ret.damage
        if r.day + 3 > today:
            row = self.inbound[r.day + 3]
            for i, n in enumerate(r.request):
                row[i] += n
        if r.day + 2 > today:
            row = self.inbound[r.day + 2]
            for i, n in enumerate(r.returned):
                row[i] += qc * n
        if r.day + 8 > today:
            for i, count in enumerate(r.sent):
                reverse = count * (1 - self.ret.keep_after) * qc
                if r.day + 8 <= 49:
                    self.inbound[r.day + 8][i] += reverse
                else:
                    self.pending[i] += reverse
        if r.day + 6 < today:
            return
        size, other = self.failure(r)
        acceptance = self.ret.accept * (1.0 if r.day + 6 <= 42 else .49)
        for i, n in enumerate(r.shipped):
            reverse = n * min(.95, size + other)
            if r.day + 8 <= 49:
                self.inbound[r.day + 8][i] += reverse * qc
            else:
                self.pending[i] += reverse * qc
            for dest, freq in self.moves[i]:
                count = n * size * acceptance * freq
                if r.day + 6 == today:
                    self.exchange_targets[dest] += count
                if r.day + 6 <= 49:
                    self.inbound[r.day + 6][dest] -= count
                else:
                    self.pending[dest] -= count
                if r.day + 14 <= 49:
                    self.inbound[r.day + 14][dest] += count * (1 - self.ret.keep_after) * qc
                else:
                    self.pending[dest] += count * (1 - self.ret.keep_after) * qc

    def make_plan(self, volume, support, tail, reorder):
        op = self.op
        ret = self.ret
        target = None
        best_gain = 0
        first_return = clamp(sum(ret.overall[1:]), .09, .65)
        exchange = ret.overall[1] * ret.accept
        qc = 1 - ret.damage
        mix_tail = sum(m[0] * w for m, w in zip(self.assortment.mix, op.shares()))
        mix_tail = .18 * support + .82 * mix_tail
        remaining = 50 - op.day
        for i in range(16):
            s, z = divmod(i, 8)
            if reorder and not op.supply[i]:
                continue
            share = support if s else 1 - support
            later = mix_tail if s else 1 - mix_tail
            sales = self.assortment.profile[s][z] * volume * share
            tail_sales = self.assortment.profile[s][z] * tail * later
            stock = op.stock[i]
            projected = [0.0] * (remaining + 16)
            gross = total_gross = 0
            worst_gap = -1e6
            near_gap = -1e6
            near_traffic = 0
            for k in range(remaining):
                day = op.day + k
                new = sales if day <= 42 else tail_sales
                if day == 43:
                    new = .70 * new + .30 * sales
                total_gross += new
                gross += new
                swap = exchange * new * (1 if day + 6 <= 42 else .49)
                projected[k + 6] -= swap
                projected[k + 8] += new * first_return * qc
                projected[k + 14] += swap * (1 - ret.keep_after) * qc
                stock += self.inbound[day][i] + projected[k] - new
                if k < 7:
                    near_gap = max(near_gap, -stock)
                    near_traffic = gross
                if reorder and k < 3:
                    stock = max(0, stock)
                    continue
                worst_gap = max(worst_gap, -stock)
            closing = stock + sum(projected[remaining:]) + self.pending[i]
            cost = op.cost[s]
            trade = op.trade[i]
            excess = op.excess[i]
            uncertainty = sqrt(.92 * total_gross + (.19 * total_gross) ** 2 + 1.6)
            over_cap = sigmoid(1.62 * (closing - op.trade_cap[i]) / uncertainty)
            salvage = trade - (trade - excess) * over_cap
            if not reorder:
                long_risk = sigmoid(1.65 * (worst_gap + .30) / uncertainty)
                near_risk = sigmoid(1.65 * (near_gap + .20) / sqrt(near_traffic * 1.15 + .7))
                # If a size will run short, an extra sale may displace a later
                # customer. Otherwise its cost is the forgone buy-back price.
                urgency = near_risk * min(1, remaining / 4) * min(1, near_traffic / 2.5)
                short = max(long_risk, .80 * urgency)
                limits = .38 + .62 * (op.supply[i] < sales * 2.5)
                tight = min(1, max(0, worst_gap) / (1 + .52 * total_gross))
                marginal = cost + 6.5 + 36 * limits * tight + 22 * urgency
                self.shadow[i] = salvage + (marginal - salvage) * short
                self.scarcity[i] = short
                continue
            if remaining <= 3:
                continue
            kept = 1 - first_return + exchange * ret.keep_after * (.78 if op.day < 36 else .43)
            final_value = (PRICE[s] - 13) * .95 * kept - 8.5 - 11 * first_return - exchange * 10
            # A lost sale can occasionally switch to the other model. Do not
            # pay for a new pair just to resolve a transient pre-delivery gap.
            marginal_sale = (final_value - salvage * (kept + first_return * ret.damage)) * .88
            lead_horizon = max(0, min(9, remaining) - 3)
            near_need = max(0, min(near_gap, sales * 4))
            dispersion = max(.85, uncertainty * .85)
            max_lot = min(op.supply[i], ceil(1.6 * max(sales, tail_sales) * lead_horizon + 3),
                          ceil(max(0, worst_gap) + 1.6 * dispersion))
            gain = 0.0
            for qty in range(1, max_lot + 1):
                deficit = worst_gap - qty + .50
                probability = sigmoid(1.65 * deficit / dispersion)
                future_salvage = trade - (trade - excess) * sigmoid(1.65 * (closing + qty - op.trade_cap[i]) / uncertainty)
                contribution = probability * marginal_sale - (cost + 6.50 - future_salvage)
                if contribution < 3:
                    break
                gain += contribution
                urgency = 1 + .58 * min(1, near_need / max(1, qty))
                if gain * urgency > best_gain:
                    best_gain = gain * urgency
                    target = {'size': z + 36, 'shoe': SHOES[s], 'pairs': qty}
        return target if best_gain > 13 else None

    def restock(self, expected, support_fraction, history):
        if self.op.day < 3 or not history:
            return None
        volume = .72 * self.volume + .28 * clamp(expected, .48 * self.volume, 1.78 * self.volume)
        support = clamp(.75 * self.support + .25 * support_fraction, .06, .96)
        tail = min(self.tail, .90 * volume)
        return self.make_plan(volume, support, tail, True)

    def aftercare(self):
        op = self.op
        demand = self.exchange_total
        if op.due == 0:
            demand = 0
        elif not demand:
            demand = op.due * self.ret.overall[1] * self.ret.accept * .83
        area = []
        for i, n in enumerate(self.exchange_targets):
            area.append(n * fulfillment(op.stock[i], n))
        if self.exchange_total:
            demand = min(demand, sum(area))
        return min(demand, op.due), area


COUPONS = (0, 12, 25, 43, 66)


class Offer:
    def __init__(self, planner, focus, shoe, page, consult, coupon):
        self.focus = focus
        self.shoe = shoe
        self.page = page
        self.consult = consult
        self.coupon = coupon
        self.rates = []
        for g in range(3):
            x = features(planner.op, focus, shoe, page, 0, coupon, g)
            self.rates.append(sum(planner.parameters[i] * v for i, v in x))
        self.mix = [row[shoe] for row in planner.assortment.mix]
        self.plain = planner.margins(page, coupon, False)
        self.guided = planner.margins(page, coupon, True)[focus] if consult else None

    def action(self):
        return {'audience': AUDIENCES[self.focus], 'shoe': SHOES[self.shoe],
                'page': PAGES[self.page], 'guide': 'consult' if self.consult else 'chart',
                'coupon_yuan': self.coupon, 'service': 'exchange', 'exchange_reserve_pct': 0,
                'visit_bid_yuan': 0, 'visit_cap_yuan': 0, 'agency_bid_yuan': 0, 'agency_slots': 0}


class Planner:
    def __init__(self, op, history, book, parameters, traffic, labor, ret, assortment, forecast):
        self.op = op
        self.history = history
        self.book = book
        self.parameters = parameters
        self.traffic = traffic
        self.labor = labor
        self.ret = ret
        self.assortment = assortment
        self.forecast = forecast
        self.markets = visit_markets(op, history)
        self.cache = {}
        self.natural_orders = [n * intent_factors(op, traffic.reference, g)[0]
                               for g, n in enumerate(traffic.organic)]
        self.entrants = [a + b for a, b in zip(traffic.organic, traffic.past_entries)]
        self.paid_multiplier = [exp(parameters[14] + parameters[15 + g]) for g in range(3)]
        self.base_exposure = [a + b * z for a, b, z in zip(self.natural_orders,
                              traffic.past_effective, self.paid_multiplier)]
        self.paid_samples = [sum(r.paid[g] for r in history) for g in range(3)]
        self.paid_quality = [.97 + .03 * n / (n + 100) for n in self.paid_samples]
        if traffic.direct_rate is not None:
            combined = sum(self.paid_samples)
            credibility = clamp((combined - 90) / (combined + 280), 0, .66)
            predicted = sum(exp(sum(parameters[j] * x for j, x in features(op, g, 1, 2, 0, 10, g)))
                            * self.paid_multiplier[g] * (n + 30) for g, n in enumerate(self.paid_samples))
            predicted *= sum(traffic.sales_lag) / max(1, combined + 90)
            factor = clamp(traffic.direct_rate / max(.02, predicted), .44, 1.52)
            self.paid_quality = [v * (1 + credibility * (factor - 1)) for v in self.paid_quality]
        self.future_sold = 0.0
        for lag, weight in enumerate(traffic.sales_lag[1:], 1):
            if op.day + lag <= 49:
                self.future_sold += weight * (.86 if op.day + lag <= 42 else .68)
        count = sum(r.gross for r in history)
        referral_share = (8 + sum(r.referrals for r in history)) / (160 + count)
        self.goodwill = clamp(3.0 + 73 * referral_share, 3, 26) * min(1, (49 - op.day) / 29)
        demand, targets = forecast.aftercare()
        if sum(op.stock) == 0:
            demand = 0
        self.care = demand
        if sum(targets) > 0:
            self.targets = normalized(targets)
        else:
            self.targets = normalized([min(3, n) for n in op.stock])
        original = book.get(op.day - 6)
        original_coupon = original.coupon if original else 0
        self.care_value = sum(w * self.exchange_value(i, original_coupon) for i, w in enumerate(self.targets))
        self.aftercare_state = {}
        past_spend = 0.0
        if history:
            past_spend = sum(sum(r.paid) * r.action['visit_bid_yuan'] for r in history[-10:]) / min(10, len(history))
        normal_spend = max(1400.0, 1.08 * past_spend)
        self.wallet_premium = clamp((normal_spend / max(1.0, op.wallet / (43 - op.day)) - 1) * .28, 0, .95)
        self.trials = [[[0 for p in PAGES] for s in SHOES] for g in AUDIENCES]
        self.page_trials = [0, 0, 0]
        self.guide_trials = [0, 0]
        self.coupon_trials = [0] * len(COUPONS)
        for r in history:
            self.trials[r.focus][r.shoe][r.page] += 1
            self.page_trials[r.page] += 1
            self.guide_trials[r.consult] += 1
            if r.coupon in COUPONS:
                self.coupon_trials[COUPONS.index(r.coupon)] += 1

    def exchange_value(self, at, coupon):
        keep = self.ret.keep_after
        inventory = self.forecast.shadow[at]
        revenue = (PRICE[at // 8] - coupon) * .95 + self.goodwill
        return (keep * revenue - (keep + (1 - keep) * self.ret.damage) * inventory
                - 8.50 - (1 - keep) * (11 + 8 * self.forecast.scarcity[at]))

    def margins(self, page, coupon, guided):
        key = page, coupon, guided
        if key in self.cache:
            return self.cache[key]
        forecast = self.forecast
        op = self.op
        swapped = []
        for i, destinations in enumerate(forecast.moves):
            size_share = self.assortment.profile[i // 8][i % 8]
            swap_at = min(49, op.day + 6)
            chance = self.ret.accept * (.88 if op.day + 6 <= 42 else .51)
            gain = 0.0
            for dest, w in destinations:
                arriving = sum(forecast.inbound[day][dest] for day in range(op.day + 1, swap_at + 1))
                stock = max(0, op.stock[dest] + arriving)
                cover = clamp((stock + .6) / (2 + size_share * forecast.volume * 1.65), .18, 1)
                gain += w * cover * self.exchange_value(dest, coupon)
            swapped.append(chance * gain)
        margin = []
        for g in range(3):
            row = []
            for s in range(2):
                size, other = self.ret.risks(g, s, page, guided, coupon)
                failure = min(.95, size + other)
                kept = 1 - failure
                revenue = (PRICE[s] - coupon) * .95 + self.goodwill
                for i in range(8 * s, 8 * s + 8):
                    value = (kept * revenue - (kept + failure * self.ret.damage) * forecast.shadow[i]
                             - 8.50 - failure * (11 + 8 * forecast.scarcity[i]) + size * swapped[i])
                    row.append(value)
            margin.append(tuple(row))
        self.cache[key] = margin
        return margin

    def reserves(self, slots=None, care=None):
        slots = self.op.slots if slots is None else slots
        care = self.care if care is None else care
        if slots <= 0 or care <= .05:
            return (0,)
        targets = (0, ceil(care * .50), round(care), ceil(care * 1.15 + .5),
                   ceil(care + 1.5 * sqrt(care + .25)))
        return tuple(sorted({min(100, ceil(q * 100 / slots)) for q in targets}))

    def capacity(self, reserve, slots, late, care):
        key = reserve, slots, late, care
        if key not in self.aftercare_state:
            quota = slots * reserve // 100
            swaps = care * fulfillment(quota, care)
            load = quota if late else swaps
            stock = [max(0, x - w * swaps) for x, w in zip(self.op.stock, self.targets)]
            self.aftercare_state[key] = (max(0, slots - load), swaps, stock)
        return self.aftercare_state[key]

    def evaluate(self, offer, bought, bid, reserve, slots=None, late=None, care=None, borrowed_day=False):
        op = self.op
        focus = offer.focus
        slots = op.slots if slots is None else slots
        late = op.late if late is None else late
        care = self.care if care is None else care
        presale, swaps, stock = self.capacity(reserve, slots, late, care)
        entries = self.entrants.copy()
        entries[focus] += bought * self.traffic.lag[0]
        guide, cover, checkout, unmet, want_guide, want_checkout = self.labor.work(
            op, entries, focus, offer.page, offer.consult, presale)
        coeff_guide = self.parameters[11] * cover if offer.consult else 0.0
        coeff_labor = self.parameters[24] * unmet
        paid_intent = self.paid_multiplier[focus] * self.traffic.today_intent[focus] * self.paid_quality[focus]
        desires = []
        rates = []
        for g in range(3):
            rate = exp(clamp(offer.rates[g] + coeff_labor + coeff_guide * (1 if g == focus else .16), -4.6, -.03))
            demand = rate * self.base_exposure[g]
            if g == focus:
                paid_rate = min(.94, rate * paid_intent)
                demand += bought * self.traffic.sales_lag[0] * paid_rate
            desires.append(demand)
            rates.append(rate)
        total_value = swaps * self.care_value - 7 * guide
        quantities = [0.0, 0.0]
        sold = [[0.0, 0.0] for _ in range(3)]
        wanted = [[0.0, 0.0] for _ in range(3)]
        spare = [0.0] * 16
        for s in range(2):
            p0, p1, p2 = (self.assortment.sizes[g][s] for g in range(3))
            for g in range(3):
                wanted[g][s] = desires[g] * (offer.mix[g] if s else 1 - offer.mix[g])
            w0, w1, w2 = (wanted[g][s] for g in range(3))
            offset = 8 * s
            for j in range(8):
                i = offset + j
                if stock[i] <= 0:
                    continue
                a, b, c = w0 * p0[j], w1 * p1[j], w2 * p2[j]
                load = a + b + c
                served = fulfillment(stock[i], load)
                n0, n1, n2 = served * a, served * b, served * c
                count = n0 + n1 + n2
                sold[0][s] += n0
                sold[1][s] += n1
                sold[2][s] += n2
                quantities[s] += count
                spare[i] = max(0, stock[i] - count)
                total_value += n0 * offer.plain[0][i] + n1 * offer.plain[1][i] + n2 * offer.plain[2][i]
                if offer.guided and cover > 0:
                    total_value += (n0, n1, n2)[focus] * cover * (offer.guided[i] - offer.plain[focus][i])
        for s in range(2):
            missing = [max(0, w[1 - s] - n[1 - s]) * .23 for w, n in zip(wanted, sold)]
            if sum(missing) < .08:
                continue
            p0, p1, p2 = (self.assortment.sizes[g][s] for g in range(3))
            for j in range(8):
                i = 8 * s + j
                room = spare[i]
                if room <= .05:
                    continue
                a, b, c = missing[0] * p0[j], missing[1] * p1[j], missing[2] * p2[j]
                extra = a + b + c
                cover_extra = min(1.0, room / max(1e-6, extra))
                quantities[s] += extra * cover_extra
                total_value += cover_extra * (a * (offer.plain[0][i] - 8) + b * (offer.plain[1][i] - 8)
                                              + c * (offer.plain[2][i] - 8))
        if bought > 0 and not borrowed_day:
            delayed_unit = 0.0
            for s in range(2):
                p = offer.mix[focus] if s else 1 - offer.mix[focus]
                for j, share in enumerate(self.assortment.sizes[focus][s]):
                    i = 8 * s + j
                    next_stock = spare[i] + sum(max(0, self.forecast.inbound[day][i])
                                                for day in range(op.day + 1, min(50, op.day + 4)))
                    future_cover = clamp((next_stock + .35) / (1 + share * self.forecast.volume * p), .06, 1)
                    delayed_unit += p * share * (offer.plain[focus][i] - .30 * offer.coupon) * future_cover
            delayed_rate = exp(clamp(offer.rates[focus] - .07 + coeff_labor * .52, -4.6, -.08))
            total_value += bought * self.future_sold * min(.94, paid_intent * delayed_rate) * delayed_unit
            total_value -= bought * bid * (1 + self.wallet_premium)
        return total_value, sum(quantities), quantities[1], guide, checkout

    def explore(self, offer, bought, sold, guide):
        horizon = clamp((29 - self.op.day) / 24, 0, 1)
        if not horizon:
            return 0
        g = offer.focus
        counts = self.trials[g][offer.shoe][offer.page]
        coupon_count = self.coupon_trials[COUPONS.index(offer.coupon)]
        guide_bonus = 26.0 / (1 + self.guide_trials[True]) if offer.consult and guide >= 3 else 0
        media_bonus = 42.0 * min(1, bought / 35, sold / 18) / (1 + self.paid_samples[g] / 68)
        # Limited first-visit tests. Stop paying an exploration premium as
        # soon as there are enough awards for an estimate.
        total = sum(self.paid_samples)
        initial = max(0, 1 - total / 150) * min(1, sum(self.op.stock) / 130)
        media_bonus += min(36, bought) * (19 * initial + 3.5 / (1 + self.paid_samples[g] / 50))
        return horizon * (min(1, sold / 20) * (30.0 / (1 + counts) + 32.0 / (1 + self.page_trials[offer.page])
                                               + 18.0 / (1 + coupon_count) + guide_bonus) + media_bonus)

    def visit_outcomes(self, group, bid, requested):
        if not requested:
            return ((0.0, 1.0),)
        market = self.markets[group]
        loss = market.rival_prob * (1 - market.win_chance(bid))
        maximum = min(requested, market.pool)
        residual = min(requested, market.pool * (1 - market.rival_share))
        if maximum - residual < 2.0:
            return ((market.yield_rate(bid, requested), 1.0),)
        return ((residual, loss), (maximum, 1 - loss))

    def expected_offer(self, offer, bid, req, reserve, explore=True):
        metrics = [0.0] * 5
        learning_value = 0.0
        won = 0.0
        for count, probability in self.visit_outcomes(offer.focus, bid, req):
            result = self.evaluate(offer, count, bid, reserve)
            for i, value in enumerate(result):
                metrics[i] += probability * value
            won += probability * count
            if explore:
                learning_value += probability * self.explore(offer, count, result[1], result[3])
        return metrics[0] + learning_value, won, metrics

    def visit_options(self, group, detailed=False):
        market = self.markets[group]
        if not self.op.quoted[group] or self.op.wallet < market.floor:
            return ((0, 0, 0.0),)
        if not any(self.op.stock) and not any(sum(row) > 0 for row in
                                               self.forecast.inbound[self.op.day + 1:self.op.day + 6]):
            return ((0, 0, 0.0),)
        cash = self.op.wallet
        options = [(0, 0, 0.0)]
        tested = self.paid_samples[group]
        ceiling = min(cash, 210)
        bids = market.bids(ceiling) if detailed else tuple(b for b in (market.floor, market.floor + 4) if b <= ceiling)
        for bid in bids:
            maximum = min(cash // bid, ceil(market.pool * 1.13))
            if tested < 60 and self.op.day < 7:
                maximum = min(maximum, ceil(52 + .38 * tested + .21 * market.pool))
            if maximum <= 0:
                continue
            sizes = {maximum}
            if detailed:
                sizes.update((round(maximum * .33), round(maximum * .59), round(maximum * .82), round(market.pool * (1 - market.rival_share))))
            for requested in sorted(sizes):
                if 0 < requested <= maximum:
                    won = market.yield_rate(bid, requested)
                    if won > .2:
                        options.append((bid, requested, won))
        return options

    def select(self):
        op = self.op
        reserves = self.reserves()
        reserve = reserves[-1] if not op.late else min(reserves, key=lambda r: abs(r * op.slots / 100 - self.care))
        alternatives = []
        coarse_options = [self.visit_options(g) for g in range(3)]
        for g in range(3):
            for s in range(2):
                for p in range(3):
                    for consult in (False, True) if op.slots >= 3 else (False,):
                        for coupon in COUPONS:
                            offer = Offer(self, g, s, p, consult, coupon)
                            best = -float('inf')
                            for bid, req, won in coarse_options[g]:
                                value, sold, _, guide, _ = self.evaluate(offer, won, bid, reserve)
                                value += self.explore(offer, won, sold, guide)
                                best = max(best, value)
                            alternatives.append((best, offer))
        alternatives.sort(key=lambda item: item[0], reverse=True)
        finalists = [offer for _, offer in alternatives[:15]]
        for g in range(3):
            for s in range(2):
                candidate = next(offer for _, offer in alternatives if offer.focus == g and offer.shoe == s)
                if candidate not in finalists:
                    finalists.append(candidate)
        options = [self.visit_options(g, True) for g in range(3)]
        best = None
        for offer in finalists:
            for bid, req, _ in options[offer.focus]:
                value, won, result = self.expected_offer(offer, bid, req, reserve)
                if best is None or value > best[0]:
                    best = value, offer, bid, req, won, result
        _, offer, bid, req, won, result = best
        for candidate in reserves:
            if candidate == reserve:
                continue
            _, _, alternative = self.expected_offer(offer, bid, req, candidate, explore=False)
            if alternative[0] > result[0] + .01:
                reserve, result = candidate, alternative
        action = offer.action()
        action['exchange_reserve_pct'] = reserve
        action['visit_bid_yuan'] = bid
        action['visit_cap_yuan'] = bid * req
        support = result[2] / result[1] if result[1] > 0 else self.forecast.support
        restock = self.forecast.restock(result[1], support, self.history)
        if restock:
            action['restock'] = restock
        return action, offer, won

    def plan_agency(self, offer, won):
        op = self.op
        if op.agency_pool <= 0 or not any(op.stock) and not any(self.forecast.inbound[op.day + 1]):
            return 0, 0
        market = agency_market(op, self.history)
        permanent, weight = float(op.permanent), 1.0
        late, late_weight = .9, 2.0
        for record in self.history:
            w = .91 ** (op.day - record.day - 1)
            if record.day % 7 == (op.day + 1) % 7:
                w *= 3.2
            permanent += w * record.op.permanent
            weight += w
            late += w * record.op.late
            late_weight += w
        permanent = round(permanent / weight)
        late /= late_weight
        care = care_value = 0.0
        tomorrow = self.book.get(op.day - 5)
        if tomorrow and tomorrow.completed:
            reasons, _ = self.forecast.failure(tomorrow)
            for i, count in enumerate(tomorrow.shipped):
                for target, share in self.forecast.moves[i]:
                    new_stock = max(0, op.stock[target] + self.forecast.inbound[op.day + 1][target])
                    eligible = count * reasons * self.ret.accept * share
                    eligible *= fulfillment(new_stock, eligible)
                    care += eligible
                    care_value += eligible * self.exchange_value(target, tomorrow.coupon)
            if care > 0:
                care_value /= care
        if op.day == 42:
            care *= .55
            offers = [Offer(self, 2, 0, 0, False, 0)]
            traffic = ((0.0, 1.0),)
        else:
            offers = [offer, Offer(self, offer.focus, offer.shoe, offer.page, not offer.consult, offer.coupon)]
            traffic = ((.56 * won, .42), (1.03 * won, .58)) if won >= 8 else ((won, 1.0),)
        load = 0.0
        for option in offers:
            entries = self.entrants.copy()
            entries[option.focus] += traffic[-1][0] * self.traffic.lag[0]
            _, _, _, _, guide, checkout = self.labor.work(op, entries, option.focus, option.page, option.consult, 0)
            load = max(load, guide + checkout)
        needed = load + care + 1.25 * sqrt(load + care + 1) - permanent
        limit = min(int(op.agency_pool), max(0, ceil(needed)))
        if not limit:
            return 0, 0
        memo = {}
        service_memo = {}

        def benefit(extra):
            if extra in memo:
                return memo[extra]
            slots = permanent + extra
            total = 0.0
            reserves = self.reserves(slots, care)
            for bought, traffic_weight in traffic:
                for handover, probability in ((False, 1 - late), (True, late)):
                    best = -float('inf')
                    for reserve in reserves:
                        quota = slots * reserve // 100
                        exchange = care * fulfillment(quota, care)
                        available = slots - (quota if handover else exchange)
                        for option in offers:
                            key = (option, bought, available)
                            if key not in service_memo:
                                service_memo[key] = self.evaluate(option, bought, 0, 0, slots=available,
                                                                  late=False, care=0.0, borrowed_day=True)[0]
                            best = max(best, service_memo[key] + exchange * care_value)
                    total += probability * traffic_weight * best
            memo[extra] = total
            return total

        no_purchase = benefit(0)
        residual = floor(market.pool * (1 - market.rival_share))
        requests = set(range(1, min(9, limit) + 1))
        requests.update(max(1, round(limit * f)) for f in (.35, .50, .67, .82, 1.0))
        if 0 < residual <= limit:
            requests.add(residual)
        best_gain = 4.0
        decision = 0, 0
        for bid in market.bids(105):
            priority = 1 - market.rival_prob * (1 - market.win_chance(bid))
            for requested in sorted(requests):
                fewer = min(requested, residual)
                improvement = priority * benefit(requested) + (1 - priority) * benefit(fewer) - no_purchase
                paid = bid * (priority * requested + (1 - priority) * fewer)
                gain = .83 * improvement - paid
                if gain > best_gain:
                    best_gain = gain
                    decision = bid, requested
        return decision


class Strategy:
    def __init__(self):
        self.book = {}
        self.parameters = DEMAND_PRIOR

    def decide(self, observation):
        op = Opening(observation)
        previous = self.book.get(op.day - 1)
        if previous and not previous.completed:
            recent = observation.get('recent') or {}
            market = (observation.get('discovery') or {}).get('last_market') or {}
            previous.close(recent, market, op)
            allocate_shipments(previous, self.book, op)
        history = [r for r in self.book.values() if r.completed and r.day < op.day]
        returns = Returns(history, self.book)
        assortment = Assortment(op, history, returns)
        traffic = Traffic(op, history, self.book)
        traffic.calibrate(op, history, assortment)
        labor = Labor(history, traffic)
        self.parameters = fit_demand(self.parameters, training_rows(op, history, traffic, assortment, labor))
        forecast = Forecast(op, history, self.book, returns, assortment, traffic)
        planner = Planner(op, history, self.book, self.parameters, traffic, labor, returns, assortment, forecast)
        action, offer, won = planner.select()
        action['agency_bid_yuan'], action['agency_slots'] = planner.plan_agency(offer, won)
        self.book[op.day] = Record(op, action.copy())
        return action


_strategy = Strategy()


def decide(observation):
    global _strategy
    day = observation.get('day', observation.get('round', 1))
    last = max(_strategy.book, default=0)
    if day < last:
        _strategy = Strategy()
    elif day and day == last:
        return _strategy.book[day].action.copy()
    return _strategy.decide(observation)
