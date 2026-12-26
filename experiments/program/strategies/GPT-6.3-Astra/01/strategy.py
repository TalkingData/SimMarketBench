"""Daily decisions based on opening observations and settled orders.

The first four days vary the channels across products. Later decisions
allocate funds by estimated incremental new-customer contribution after
refunds, fulfillment costs, and media charges.
"""

from itertools import combinations
from math import exp, gcd, log, log1p, sqrt
from statistics import median


SKUS = ('basic', 'travel', 'premium')
CHANNELS = ('feed', 'intent', 'opt_in')
ARMS = tuple((sku, channel) for sku in SKUS for channel in CHANNELS)
SCENE = dict(zip(SKUS, ('care', 'portable', 'ritual')))
PRICE = dict(zip(SKUS, (5900, 2990, 9900)))
COST = dict(zip(SKUS, (2180, 1190, 4150)))
FEE = dict(zip(SKUS, (295, 150, 495)))
RETAIN = dict(zip(SKUS, (0.89, 0.91, 0.86)))
RATE = {'feed': 0.0030, 'intent': 0.0105, 'opt_in': 0.054}
ACTIVITY = {'quiet': -1, 'active': 0, 'heavy': 1}
STAGE = {'exploring': 0, 'developing': 1, 'established': 2}
OPENINGS = {}


def clip(value, low, high):
    return min(high, max(low, value))


def fraction(count, total, prior, strength):
    return (count + strength * prior) / (max(0, total) + strength)


def sale_price(price, discount):
    return price - (price * discount + 5000) // 10000


def opening(observation):
    entry = observation.get('entry_interviews') or {}
    partners = observation.get('partner_board') or {}
    activity = observation.get('rival_activity') or {}
    cycle = observation.get('category_cycle') or {}
    signals = {}
    for sku in SKUS:
        scene = SCENE[sku]
        interview = entry.get(scene) or {}
        partner = partners.get(sku) or {}
        sample = interview.get('sample', 0)
        respondents = partner.get('respondents', 0)
        signals[sku] = {
            'shortlist': fraction(interview.get('brand_shortlisted', 0), sample, 0.27, 35),
            'need': fraction(partner.get('need_fit', 0), respondents, 0.58, 30),
            'consider': fraction(partner.get('already_consider_brand', 0), respondents, 0.27, 30),
            'quote': partner.get('contact_price_fen', 0),
            'capacity': partner.get('capacity_estimate', 0),
            'activity': ACTIVITY.get(activity.get(scene), 0),
        }
    age = max(0, observation['round'] - cycle.get('window_end', observation['round']))
    return {
        'day': observation['round'],
        'interest': clip((observation.get('category_interest_index') or 100) / 100, 0.25, 3.0),
        'cycle': clip((cycle.get('index', 100) - 100) / 100, -0.7, 0.7) * exp(-age / 14),
        'rival': max(0, observation.get('rival_price_fen', 0)),
        'signals': signals,
    }


def economics(observation, matured):
    catalog = observation.get('catalog') or {}
    terms = {}
    for sku in SKUS:
        info = catalog.get(sku, {})
        price = info.get('price_fen', PRICE[sku])
        cost = info.get('unit_cost_fen', COST[sku])
        fee = info.get('retained_fee_fen', FEE[sku])
        signed = kept = all_signed = 0.0
        for day, batch in matured.items():
            pair = batch.get('by_sku', {}).get(sku, {})
            ledger = pair.get('new', {})
            weight = 0.967 ** max(0, observation['round'] - day - 5)
            signed += weight * ledger.get('signed_orders', 0)
            kept += weight * ledger.get('kept_orders', 0)
            all_signed += weight * (ledger.get('signed_orders', 0) + pair.get('existing', {}).get('signed_orders', 0))
        retain = clip(fraction(kept, signed, RETAIN[sku], 65), 0.30, 0.995)
        terms[sku] = {
            'price': price, 'fee': fee, 'cost': cost, 'retain': retain,
            'new_share': clip(fraction(signed, all_signed, 0.72, 100), 0.05, 0.99),
        }
    return terms


def new_order_counts(report, prices, terms):
    totals = report.get('signed_by_sku') or {}
    caps = {sku: max(0, totals.get(sku, 0)) for sku in SKUS}
    total = max(0, report.get('new_orders', 0))
    if total == 0:
        return dict.fromkeys(SKUS, 0)
    if sum(caps.values()) == total:
        return caps
    if sum(caps.values()) < total:
        assumed = {sku: max(1, caps[sku]) for sku in SKUS}
        return {sku: total * assumed[sku] / sum(assumed.values()) for sku in SKUS}

    upper = 1.0 / min(terms[sku]['new_share'] for sku in SKUS)
    lower = 0.0
    for _ in range(22):
        middle = (upper + lower) / 2
        expected = sum(min(caps[sku], middle * caps[sku] * terms[sku]['new_share']) for sku in SKUS)
        if expected < total:
            lower = middle
        else:
            upper = middle
    estimate = {sku: min(caps[sku], upper * caps[sku] * terms[sku]['new_share']) for sku in SKUS}

    low, middle, high = sorted(SKUS, key=prices.get)
    dx = prices[middle] - prices[low]
    dz = prices[high] - prices[low]
    excess = report.get('new_gross_gmv_fen', 0) - total * prices[low]
    if dx == 0 or dz == dx:
        if dz and 0 <= excess <= total * dz and excess % dz == 0:
            singleton, count = (high, excess // dz) if dx == 0 else (low, total - excess // dz)
            others = [sku for sku in SKUS if sku != singleton]
            first, second = others
            left = total - count
            if 0 <= count <= caps[singleton] and 0 <= left <= caps[first] + caps[second]:
                chosen = round(left * estimate[first] / max(1, estimate[first] + estimate[second]))
                chosen = clip(chosen, max(0, left - caps[second]), min(caps[first], left))
                return {singleton: count, first: chosen, second: left - chosen}
        return estimate
    divisor = gcd(dx, dz)
    if excess < 0 or excess % divisor:
        return estimate
    step_z = dx // divisor
    step_x = dz // divisor
    z0 = (excess // divisor * pow(step_x, -1, step_z)) % step_z
    x0 = (excess - z0 * dz) // dx
    origin = {low: total - x0 - z0, middle: x0, high: z0}
    step = {low: step_x - step_z, middle: -step_x, high: step_z}
    lo, hi = -total, total
    numerator = denominator = 0.0
    for sku in SKUS:
        value, stride, cap = origin[sku], step[sku], caps[sku]
        if stride > 0:
            lo = max(lo, -(value // stride))
            hi = min(hi, (cap - value) // stride)
        else:
            lo = max(lo, -((cap - value) // -stride))
            hi = min(hi, value // -stride)
        weight = 1 / max(25.0, estimate[sku])
        numerator += weight * stride * (estimate[sku] - value)
        denominator += weight * stride * stride
    if lo > hi:
        return estimate
    optimum = clip(round(numerator / denominator), lo, hi)
    return {sku: origin[sku] + step[sku] * optimum for sku in SKUS}


def history(observation):
    reports = sorted(observation.get('reports') or (), key=lambda report: report['day'])
    matured = {r['matured']['order_day']: r['matured'] for r in reports if r.get('matured')}
    partner_matured = {r['partner_matured']['order_day']: r['partner_matured'] for r in reports if r.get('partner_matured')}
    terms = economics(observation, matured)
    rows = {}
    for r in reports:
        day = r['day']
        action = r.get('action') or {}
        market = r.get('public_market') or {}
        discounts = market.get('promotion') or {}
        prices = {sku: (market.get('own_prices_fen') or {}).get(sku, sale_price(terms[sku]['price'], discounts.get(sku, 0))) for sku in SKUS}
        batch = matured.get(day, {}).get('by_sku') or {}
        counts = new_order_counts(r, prices, terms) if len(batch) < len(SKUS) else {}
        sold = {}
        kept = {}
        for sku in SKUS:
            ledger = batch.get(sku, {}).get('new')
            info = terms[sku]
            if ledger is None:
                sold[sku] = counts.get(sku, r.get('new_orders', 0) / 3)
                kept[sku] = sold[sku] * info['retain']
            else:
                sold[sku] = ledger.get('signed_orders', 0)
                kept[sku] = ledger.get('kept_orders', 0)
        delivery = {arm: [0, 0, 0, 0] for arm in ARMS}
        for line in r.get('campaign_delivery') or ():
            arm = line.get('sku'), line.get('channel')
            if arm in delivery:
                for i, key in enumerate(('impressions', 'spend_fen', 'engagement_sample', 'engaged')):
                    delivery[arm][i] += line.get(key, 0)
        for sku, partner in (r.get('partner_delivery') or {}).items():
            arm = sku, 'opt_in'
            if arm in delivery and partner.get('impressions', 0) >= delivery[arm][0]:
                delivery[arm][:2] = partner.get('impressions', 0), partner.get('spend_fen', 0)
        authorized = dict.fromkeys(ARMS, 0)
        for c in action.get('campaigns') or ():
            arm = c.get('sku'), c.get('channel')
            if arm in authorized:
                authorized[arm] += c.get('budget_fen', 0)
        rows[day] = {
            'day': day, 'action': action, 'sold': sold, 'kept': kept,
            'prices': prices, 'mature': bool(batch), 'partner': partner_matured.get(day, {}).get('by_sku'),
            'market': market, 'delivery': delivery,
            'authorized': authorized, 'lines': r.get('campaign_delivery') or (),
        }
    return rows, terms


INITIAL_PRICE = {'feed': 12, 'intent': 34}
INITIAL_CAPACITY = {'feed': 115000, 'intent': 51000}
STEEP_CURVE_SHARE = 0.19
ARM_INDEX = {arm: i for i, arm in enumerate(ARMS)}


def market_contexts(current, rows):
    contexts = {}
    for day, row in rows.items():
        if day in OPENINGS:
            contexts[day] = OPENINGS[day]
            continue
        context = opening({'round': day})
        for sku in SKUS:
            quantity, spend = row['delivery'][sku, 'opt_in'][:2]
            if quantity:
                context['signals'][sku]['quote'] = spend / quantity
                context['signals'][sku]['capacity'] = quantity
        contexts[day] = context
    contexts[current['day']] = current
    return contexts


def traffic_factor(context, sku):
    signal = context['signals'][sku]
    return context['interest'] ** 0.55 * exp(-0.06 * signal['activity'])


def market_limits(current, contexts, rows):
    limits = {}
    for sku, channel in ARMS:
        arm = sku, channel
        signal = current['signals'][sku]
        if channel == 'opt_in':
            filled = []
            posted = []
            for day, row in rows.items():
                board = contexts[day]['signals'][sku]
                estimate = board['capacity']
                quantity, spend = row['delivery'][arm][:2]
                quote = max(1, board['quote'])
                if estimate > 0:
                    posted.append(estimate)
                    if row['authorized'][arm] >= 1.13 * max(spend, quote * estimate * 0.38):
                        filled.append(clip(quantity / estimate, 0.15, 1.8))
            ratio = median(filled[-6:] + [0.96, 0.96])
            capacity = max(0, signal['capacity']) * ratio
            cost = max(1, signal['quote'])
            typical = median(posted[-12:] + [max(1, signal['capacity'])])
            limits[arm] = {'price': cost, 'capacity': capacity, 'curve': max(3000, 4.5 * typical)}
            continue

        paid_prices = []
        listed_prices = []
        price_ratios = []
        ceilings = []
        quantities = []
        for day, row in rows.items():
            listed = row['market'].get('channel_prices_fen', {}).get(channel, {}).get(SCENE[sku], 0)
            if listed > 0:
                listed_prices.append((day, listed))
            quantity, spend = row['delivery'][arm][:2]
            adjusted = quantity / traffic_factor(contexts[day], sku)
            authorized = row['authorized'][arm]
            if quantity > 0:
                quantities.append(adjusted)
                if spend > 0:
                    paid_prices.append((day, spend / quantity))
                    if listed > 0:
                        price_ratios.append((day, clip(spend / (quantity * listed), 0.22, 5.0)))
            if authorized > max(35000, 1.13 * spend):
                ceilings.append(adjusted)

        prices = listed_prices or paid_prices
        cost = INITIAL_PRICE[channel]
        if prices:
            reference_day, last_price = prices[-1]
            old = contexts[reference_day]
            activity_change = signal['activity'] - old['signals'][sku]['activity']
            cost = (0.65 * last_price + 0.35 * median(p for _, p in prices[-5:])) * exp(0.055 * activity_change)
            if price_ratios:
                ratio_day, last_ratio = price_ratios[-1]
                recent_ratio = median(p for _, p in price_ratios[-6:])
                confidence = clip(1 - 0.025 * (current['day'] - ratio_day - 1), 0.63, 1.0)
                cost *= (0.25 * last_ratio + 0.75 * recent_ratio) ** confidence
        seen = max(quantities[-9:], default=0)
        if ceilings:
            usable = median(ceilings[-5:])
            estimate = max(0.86 * seen, usable, 500 if len(ceilings) >= 3 else 3500)
        else:
            estimate = max(INITIAL_CAPACITY[channel], 1.27 * seen)
        capacity = estimate * traffic_factor(current, sku)
        limits[arm] = {
            'price': max(1, cost),
            'capacity': capacity,
            'curve': max(9000, (2.5 if channel == 'feed' else 3.2) * max(estimate, seen)),
        }
    return limits


def discount_fraction(sku, price, terms):
    base = max(1, terms[sku]['price'])
    return clip(1 - price / base, 0, 1)


def exposure_units(arm, impressions, limit, context, price, terms, rival_reference):
    sku, channel = arm
    signal = context['signals'][sku]
    activity = signal['activity']
    interest = context['interest']
    discount = discount_fraction(sku, price, terms)
    rival = log(context['rival'] / rival_reference) if context['rival'] and rival_reference else 0
    if channel == 'opt_in':
        modifier = (signal['need'] / 0.58) ** 0.60 * ((1 - signal['consider']) / 0.73) ** 0.28
        modifier *= interest ** 0.19 * exp(0.09 * context['cycle'] + 1.5 * discount)
    else:
        modifier = interest ** 0.40 * exp(0.17 * context['cycle'] - 0.12 * activity + 0.24 * clip(rival, -0.7, 0.7))
        modifier *= exp((0.6 if channel == 'feed' else 0.9) * (signal['shortlist'] - 0.27))
        modifier *= exp((1.7 if channel == 'feed' else 2.0) * discount)
    curve = limit['curve']
    return curve * log1p(max(0, impressions) / curve) * clip(modifier, 0.35, 3.0) / 10000


def natural_features(sku, context, price, terms, rival_reference, today, partner=False):
    signal = context['signals'][sku]
    interest = context['interest']
    rival = log(context['rival'] / rival_reference) if context['rival'] and rival_reference else 0
    discount = discount_fraction(sku, price, terms)
    scale = interest ** (0.37 if partner else 0.66) * exp(0.19 * context['cycle'] - 0.047 * signal['activity'])
    if partner:
        scale *= (signal['need'] / 0.58) ** 0.40
    features = [
        scale,
        scale * log(interest),
        scale * (signal['shortlist'] - 0.27) / 0.20,
        scale * signal['activity'],
        scale * clip(rival, -0.8, 0.8),
        scale * (context['day'] - today) / 14,
        scale * discount * 10,
    ]
    if partner:
        features.append(scale * (signal['consider'] - 0.27) / 0.20)
    return features


def dot(left, right):
    return sum(a * b for a, b in zip(left, right))


def lower_solve(matrix, right):
    answer = []
    for i, row in enumerate(matrix):
        answer.append((right[i] - dot(row[:i], answer)) / row[i])
    return answer


def ridge(samples, centers, widths):
    """Regularized regression with a diagonal prior and robust observation weights."""
    size = len(centers)
    design = []
    for features, outcome, noise in samples:
        design.append(([x * width / noise for x, width in zip(features, widths)], (outcome - dot(features, centers)) / noise))
    estimate = [0.0] * size
    for fit in range(2 if len(samples) >= 7 else 1):
        gram = [[float(i == j) for j in range(size)] for i in range(size)]
        right = [0.0] * size
        for row, y in design:
            weight = 1.0 if fit == 0 else min(1.0, 2.7 / max(0.1, abs(y - dot(row, estimate))))
            for i, x in enumerate(row):
                weighted = weight * x
                right[i] += weighted * y
                for j in range(i + 1):
                    gram[i][j] += weighted * row[j]
        lower = [[0.0] * size for _ in range(size)]
        for i in range(size):
            for j in range(i):
                lower[i][j] = (gram[i][j] - dot(lower[i][:j], lower[j][:j])) / lower[j][j]
            lower[i][i] = sqrt(max(1.0e-9, gram[i][i] - dot(lower[i][:i], lower[i][:i])))
        projected = lower_solve(lower, right)
        for i in range(size - 1, -1, -1):
            tail = sum(lower[j][i] * estimate[j] for j in range(i + 1, size))
            estimate[i] = (projected[i] - tail) / lower[i][i]
    means = [center + width * delta for center, width, delta in zip(centers, widths, estimate)]
    errors = []
    for i, width in enumerate(widths):
        inverse_column = lower_solve(lower, [float(i == j) for j in range(size)])
        errors.append(width * sqrt(dot(inverse_column, inverse_column)))
    return means, errors



def joint_sales_fit(specifications):
    """Allow same-day volume errors to share a category demand component."""
    sizes = [len(centers) for _, centers, _, _ in specifications]
    offsets = [0, sizes[0], sizes[0] + sizes[1]]
    centers = [x for _, part, _, _ in specifications for x in part]
    widths = [x for _, _, part, _ in specifications for x in part]
    combined = []
    daily_samples = zip(*(part[0] for part in specifications))
    for day_samples in daily_samples:
        # Standardize each product first. Prewhitening then gives common
        # movement less weight than differences across products.
        baseline = sum(part[3] for part in specifications) / 3
        correlation = clip(0.27 + 0.15 * log1p(baseline / 700), 0.27, 0.55)
        common = 1 / sqrt(1 + 2 * correlation)
        independent = 1 / sqrt(1 - correlation)
        overlap = (common - independent) / 3
        for i in range(3):
            features = []
            outcome = 0.0
            for j, (row, signed, noise) in enumerate(day_samples):
                multiplier = (overlap + (independent if i == j else 0.0)) / noise
                features.extend(x * multiplier for x in row)
                outcome += signed * multiplier
            combined.append((features, outcome, 1.0))
    if not combined:
        return [(part[1], part[2]) for part in specifications]
    means, errors = ridge(combined, centers, widths)
    return [(means[o:o+n], errors[o:o+n]) for o, n in zip(offsets, sizes)]

def response_models(current, contexts, rows, terms, limits):
    day = current['day']
    rival_reference = median([c['rival'] for c in contexts.values() if c['rival'] > 0] or [PRICE['basic']])
    doses = {
        date: [exposure_units(arm, row['delivery'][arm][0], limits[arm], contexts[date], row['prices'][arm[0]], terms, rival_reference) for arm in ARMS]
        for date, row in rows.items()
    }
    curvature_doses = {}
    for date, row in rows.items():
        curvature_doses[date] = []
        for index, arm in enumerate(ARMS):
            quantity = row['delivery'][arm][0]
            curve = limits[arm]['curve']
            steep = STEEP_CURVE_SHARE * curve
            if quantity:
                ratio = steep * log1p(quantity / steep) / (curve * log1p(quantity / curve))
                curvature_doses[date].append(doses[date][index] * (1 - ratio))
            else:
                curvature_doses[date].append(0.0)
    models = {}
    specifications = []
    controls_by_sku = {}
    for sku in SKUS:
        centers = []
        widths = []
        for source, channel in ARMS:
            prior = RATE[channel] * 10000
            if source == sku:
                centers.append(prior)
                widths.append(max(13, 1.05 * prior))
            else:
                centers.append(0.045 * prior if channel == 'feed' else 0.01 * prior)
                widths.append(max(6, prior * {'feed': 0.34, 'intent': 0.26, 'opt_in': 0.14}[channel]))
        natural = {date: natural_features(sku, contexts[date], row['prices'][sku], terms, rival_reference, day) for date, row in rows.items()}
        controls = [row['sold'][sku] / natural[date][0] for date, row in rows.items() if not any(row['delivery'][sku, channel][0] for channel in CHANNELS)]
        adjusted = [max(0.12 * row['sold'][sku], row['sold'][sku] - dot(doses[date], centers)) / natural[date][0] for date, row in rows.items()]
        baseline = max(5.0, median(controls[-12:] or adjusted[-12:] or [100.0]))
        natural_centers = [baseline, 0, 0, 0, 0, 0, 0.17 * baseline]
        natural_widths = [19 + 0.70 * baseline, 9 + 0.47 * baseline, 9 + 0.29 * baseline, 7 + 0.20 * baseline, 9 + 0.40 * baseline, 10 + 0.30 * baseline, 8 + 0.22 * baseline]
        samples = []
        for date, row in rows.items():
            outcome = row['sold'][sku]
            age = max(0, day - date - 1)
            noise = (10 + 0.105 * baseline + 1.35 * sqrt(abs(outcome) + 1)) * (1.026 ** age)
            if not row['mature']:
                noise *= 1.12
            curvature = [curvature_doses[date][ARM_INDEX[sku, channel]] for channel in CHANNELS]
            samples.append((natural[date] + doses[date] + curvature, outcome, noise))
        own_centers = [centers[ARM_INDEX[sku, channel]] for channel in CHANNELS]
        curve_centers = [-0.18 * coefficient for coefficient in own_centers]
        curve_widths = [0.94 * coefficient for coefficient in own_centers]
        specifications.append((samples, natural_centers + centers + curve_centers, natural_widths + widths + curve_widths, baseline))
        controls_by_sku[sku] = natural

    for sku, (means, errors), specification in zip(SKUS, joint_sales_fit(specifications), specifications):
        natural = controls_by_sku[sku]
        baseline = specification[3]
        curve_coefficients, curve_errors = means[-len(CHANNELS):], errors[-len(CHANNELS):]
        means, errors = means[:-len(CHANNELS)], errors[:-len(CHANNELS)]
        retain = terms[sku]['retain']
        refund_samples = []
        for date, row in rows.items():
            if not row['mature']:
                continue
            signed = row['sold'][sku]
            residual_kept = row['kept'][sku] - retain * signed
            age = max(0, day - date - 5)
            noise = (2.8 + 1.22 * sqrt(max(1, signed * retain * (1 - retain))) + 0.013 * signed) * 1.021 ** age
            refund_samples.append((natural[date] + doses[date], residual_kept, noise))
        refund_widths = [3 + baseline * ratio for ratio in (0.055, 0.045, 0.026, 0.018, 0.026, 0.033, 0.033)]
        for arm, qty, sd in zip(ARMS, means[7:], errors[7:]):
            scale = 0.12 if arm[0] == sku else 0.08
            refund_widths.append(1.2 + scale * (abs(qty) + 0.24 * sd))
        refund, refund_errors = ridge(refund_samples, [0.0] * len(means), refund_widths)
        models[sku] = {
            'response': means[7:], 'errors': errors[7:],
            'keep_response': refund[7:], 'keep_errors': refund_errors[7:],
            'curve_coefficients': dict(zip(CHANNELS, curve_coefficients)),
            'curve_errors': dict(zip(CHANNELS, curve_errors)),
        }

    for sku in SKUS:
        arm = sku, 'opt_in'
        index = ARM_INDEX[arm]
        recent = []
        untreated = []
        treated = 0
        info = terms[sku]
        for date, row in rows.items():
            ledger = (row['partner'] or {}).get(sku)
            if ledger is None:
                continue
            signed = ledger.get('signed_orders', 0)
            signed_new_estimate = signed * info['new_share']
            natural = natural_features(sku, contexts[date], row['prices'][sku], terms, rival_reference, day, partner=True)
            volume = doses[date][index]
            recent.append((date, natural, volume, signed_new_estimate))
            if row['delivery'][arm][0] == 0:
                untreated.append(signed_new_estimate / natural[0])
            if row['delivery'][arm][0] >= 500:
                treated += 1
        if treated < 1 or len(recent) < 3:
            continue
        prior = RATE['opt_in'] * 10000
        baseline = max(1, median(untreated or [max(0, y - volume * prior) / x[0] for _, x, volume, y in recent]))
        samples = []
        for date, natural, volume, outcome in recent:
            age = max(0, day - date - 5)
            noise = (7 + 0.12 * baseline + 1.35 * sqrt(abs(outcome) + 1)) * (1.014 ** age)
            samples.append((natural + [volume], outcome, noise))
        centers = [baseline, 0, 0, 0, 0, 0, 0.17 * baseline, 0, prior]
        widths = [9 + 0.70 * baseline, 5 + 0.39 * baseline, 4 + 0.24 * baseline, 4 + 0.16 * baseline, 5 + 0.3 * baseline, 5 + 0.26 * baseline, 4 + 0.22 * baseline, 4 + 0.40 * baseline, 1.12 * prior]
        means, errors = ridge(samples, centers, widths)
        model = models[sku]
        original = model['response'][index]
        original_sd = model['errors'][index]
        partner_sd = errors[-1] + 0.19 * abs(means[-1]) + 13
        share = original_sd ** 2 / (original_sd ** 2 + partner_sd ** 2)
        credibility = min(0.79, 0.23 + 0.12 * treated + 0.10 * min(3, len(untreated)))
        if not untreated:
            credibility *= 0.62
        if original + 1.6 * original_sd < means[-1] - partner_sd:
            credibility *= 0.50
        weight = min(share, credibility)
        model['response'][index] = (1 - weight) * original + weight * means[-1]
        disagreement = abs(original - means[-1])
        model['errors'][index] = max(0.65 * original_sd, (1 - weight) * original_sd + weight * partner_sd, 0.32 * disagreement)
    return models, rival_reference


PILOT_QUANTITY = {'feed': 52000, 'intent': 19500, 'opt_in': 4400}
SLOTS = ('p1', 'p2', 'p3', 'p4', 'p5', 'p6')


def active_prices(observation, terms):
    discounts = observation.get('active_discounts_bps') or {}
    return {sku: sale_price(terms[sku]['price'], discounts.get(sku, 0)) for sku in SKUS}


def arm_values(current, rows, terms, limits, models, rival_reference, prices):
    values = {}
    for arm in ARMS:
        sku, channel = arm
        index = ARM_INDEX[arm]
        limit = limits[arm]
        per_unit = exposure_units(arm, 1, limit, current, prices[sku], terms, rival_reference) * (1 + 0.5 / limit['curve'])
        contribution = variance = curvature = curvature_sd = 0.0
        for target in SKUS:
            info = terms[target]
            collected = prices[target] - info['fee']
            margin = info['retain'] * collected - info['cost']
            model = models[target]
            contribution += margin * model['response'][index] + collected * model['keep_response'][index]
            variance += (margin * model['errors'][index]) ** 2 + (collected * model['keep_errors'][index]) ** 2
            if target == sku:
                curvature = margin * model['curve_coefficients'][channel]
                curvature_sd = abs(margin) * model['curve_errors'][channel]
        observations = [row['delivery'][arm][0] for row in rows.values()]
        threshold = max(10, min(0.025 * PILOT_QUANTITY[channel], 0.13 * limit['capacity']))
        treated = [q for q in observations if q >= threshold]
        recent = observations[-8:]
        failed = sum(row['authorized'][arm] >= 30000 and row['delivery'][arm][0] == 0 for row in rows.values())
        values[arm] = {
            'mean': per_unit * contribution,
            'sd': per_unit * sqrt(variance),
            'curvature': per_unit * curvature,
            'curvature_sd': per_unit * curvature_sd,
            'price': limit['price'],
            'capacity': limit['capacity'],
            'curve': limit['curve'],
            'peak': max(observations, default=0),
            'recent_peak': max(recent, default=0),
            'evidence': sum(treated) / PILOT_QUANTITY[channel],
            'tested': len(treated),
            'failed': failed,
            'latest': max((date for date, row in rows.items() if row['authorized'][arm] > 0), default=0),
        }
    return values


def pilot_budget(arm, value, phase):
    channel = arm[1]
    price, cap = value['price'], value['capacity']
    if cap <= 0 or value['mean'] + 1.25 * value['sd'] < 0.40 * price:
        return 0
    ratio = value['mean'] / price
    volume = PILOT_QUANTITY[channel] * clip(0.61 + 0.34 * ratio, 0.43, 1.48)
    if channel == 'opt_in':
        capacity_share = clip(0.30 + 0.29 * ratio, 0.34, 1.16)
        volume = max(volume, cap * capacity_share)
        ceiling = 1700000 if ratio >= 1.5 else 1000000
    else:
        ceiling = 1350000
    if not phase:
        ceiling *= 0.80
    return int(min(ceiling, price * min(volume, 1.13 * cap)))


def pilot_order(values):
    first = max(SKUS, key=lambda sku: (values[sku, 'opt_in']['mean'] / values[sku, 'opt_in']['price']) * (1 if values[sku, 'opt_in']['capacity'] else 0))
    remaining = [sku for sku in SKUS if sku != first]
    second = max(remaining, key=lambda sku: values[sku, 'feed']['mean'] / values[sku, 'feed']['price'])
    return first, second, next(sku for sku in remaining if sku != second)


def initial_budgets(day, current, values, remaining):
    order = OPENINGS.get(1, current).get('pilot_order')
    if order is None:
        order = pilot_order(values)
        current['pilot_order'] = order
    schedule = (
        ('opt_in', 'feed', None),
        ('feed', None, 'intent'),
        (None, 'intent', 'opt_in'),
        ('intent', 'opt_in', 'feed'),
    )
    requests = {}
    limit = min(remaining, 3600000)
    for sku, channel in zip(order, schedule[day - 1]):
        if channel is None:
            continue
        arm = sku, channel
        amount = min(limit, pilot_budget(arm, values[arm], True))
        if amount > 0:
            requests[arm] = amount
            limit -= amount
    return requests


def daily_cash_limit(current, day, remaining, values, contexts):
    days = 29 - day
    pace = remaining / days
    if days == 1:
        return remaining
    history_interest = median([x['interest'] for date, x in contexts.items() if date < day] or [current['interest']])
    timing = clip((current['interest'] / history_interest) ** 0.35 * exp(0.15 * current['cycle']), 0.76, 1.24)
    partner_edge = []
    for sku in SKUS:
        arm = sku, 'opt_in'
        value = values[arm]
        quote = value['price']
        past = [context['signals'][sku]['quote'] for date, context in contexts.items() if date < day and context['signals'][sku]['quote'] > 0]
        if value['capacity'] > 0 and past and value['mean'] - 0.36 * value['sd'] > quote:
            partner_edge.append(clip(median(past) / quote - 1, 0, 0.75))
    timing += 0.34 * max(partner_edge, default=0)
    if day <= 7:
        multiplier = 0.76 + 0.12 * (day - 5)
    else:
        multiplier = 1.16 + (0.12 if days <= 5 else 0)
    return min(remaining, int(pace * multiplier * timing))


def exploratory_budgets(day, values, daily_limit):
    if day >= 24:
        return {}
    candidates = []
    for arm, value in values.items():
        price = value['price']
        ratio = value['mean'] / price
        uncertainty = value['sd'] / price
        if value['capacity'] <= 0 or value['failed'] >= 3 or value['latest'] >= day - 1:
            continue
        if value['tested'] >= 6 or (value['tested'] >= 4 and value['evidence'] >= 1.2) or value['evidence'] > 4.8:
            continue
        if day >= 17 and (value['tested'] >= 4 or (value['tested'] >= 2 and value['evidence'] >= 0.7)):
            continue
        potential = ratio + (0.93 if day < 12 else 0.70) * uncertainty
        if potential < (0.91 if day < 12 else 1.07):
            continue
        if ratio - 0.46 * uncertainty > 1.06 and value['evidence'] >= 0.75:
            continue
        quantity = min(value['capacity'], PILOT_QUANTITY[arm[1]])
        significance = min(1.0, (quantity / PILOT_QUANTITY[arm[1]]) ** 0.5)
        priority = min(3.7, potential - 0.72) * significance / (1 + 0.48 * value['evidence'])
        candidates.append((priority, arm))
    limit = int(min(0.24 * daily_limit, 2350000 if day <= 9 else 1250000))
    requests = {}
    for _, arm in sorted(candidates, reverse=True):
        amount = min(limit, pilot_budget(arm, values[arm], False))
        if amount < min(12000, max(300, 0.20 * values[arm]['price'] * values[arm]['capacity'])):
            continue
        requests[arm] = amount
        limit -= amount
        if len(requests) >= (2 if day <= 9 else 1):
            break
    return requests


def investment_budgets(day, daily_limit, values, requests):
    funds = daily_limit - sum(requests.values())
    if funds <= 0:
        return requests
    chunks = []
    for arm, value in values.items():
        price = value['price']
        reliability = 0.52 if day <= 8 else 0.36 if day <= 16 else 0.27
        if value['tested'] == 0:
            continue
        if value['evidence'] < 0.75:
            reliability += 0.10
        forecast = value['mean'] - reliability * value['sd']
        if forecast <= price:
            continue
        cap = value['capacity'] * 1.08
        if value['tested'] < 3 or value['evidence'] < 2.2:
            growth = 1.74 if forecast < 1.40 * price else 2.65
            cap = min(cap, max(value['peak'] * growth, PILOT_QUANTITY[arm[1]] * 0.78))
        elif arm[1] != 'opt_in':
            cap = min(cap, max(value['recent_peak'] * 1.63, PILOT_QUANTITY[arm[1]]))
        floor_spend = requests.get(arm, 0)
        end_spend = int(price * cap)
        if floor_spend >= end_spend:
            continue
        curve = value['curve']
        steep = STEEP_CURVE_SHARE * curve
        curvature = clip(value['curvature'] - 0.18 * reliability * value['curvature_sd'], -forecast, 0.18 * forecast)
        previous = floor_spend
        for i in range(1, 19):
            spend = floor_spend + (end_spend - floor_spend) * i // 18
            if spend <= previous:
                continue
            increase = spend - previous
            ordinary_delivery = curve * log1p(increase / (price * curve + previous))
            steep_delivery = steep * log1p(increase / (price * steep + previous))
            gain = forecast * ordinary_delivery + curvature * (ordinary_delivery - steep_delivery)
            ratio = gain / increase
            if ratio <= 1.0:
                break
            chunks.append((ratio, arm, increase))
            previous = spend
    ranked = sorted(chunks, reverse=True)
    kept = set(requests)
    candidates = sorted({arm for _, arm, _ in ranked} - kept)
    slots = len(SLOTS) - len(kept)

    def allocate(extra):
        eligible = kept.union(extra)
        budget = funds
        result = requests.copy()
        profit = 0.0
        for ratio, arm, increment in ranked:
            if budget <= 0:
                break
            if arm in eligible:
                cost = min(increment, budget)
                result[arm] = result.get(arm, 0) + cost
                budget -= cost
                profit += cost * (ratio - 1)
        return profit, result

    if len(candidates) <= slots:
        return allocate(candidates)[1]
    return max((allocate(extra) for extra in combinations(candidates, slots)), key=lambda option: option[0])[1]


def creative_scores(observation, rows, prices, terms):
    assets = observation.get('asset_catalog') or {}
    scores = {}
    day = observation['round']
    status = observation.get('plan_status') or {}
    for arm in ARMS:
        sku, channel = arm
        base_direction = 'routine' if sku == 'travel' else 'proof'
        if channel == 'intent' and sku != 'premium':
            base_direction = 'offer'
        if channel == 'opt_in' or prices[sku] <= terms[sku]['price'] * 0.92:
            base_direction = 'offer'
        counts = {}
        exposure = {}
        engaged_total = sample_total = 0.0
        for date, row in rows.items():
            for line in row['lines']:
                asset = line.get('asset_id')
                if asset not in assets or assets[asset].get('sku') != sku:
                    continue
                if line.get('channel') != channel:
                    continue
                age = day - date
                engaged, sample = counts.get(asset, (0, 0))
                recent_weight = 0.93 ** max(0, age - 1)
                new_engaged = recent_weight * line.get('engaged', 0)
                new_sample = recent_weight * line.get('engagement_sample', 0)
                exposure[asset] = exposure.get(asset, 0) + 0.80 ** age * line.get('impressions', 0)
                counts[asset] = engaged + new_engaged, sample + new_sample
                engaged_total += new_engaged
                sample_total += new_sample
        average = fraction(engaged_total, sample_total, {'feed': 0.18, 'intent': 0.32, 'opt_in': 0.40}[channel], 80)
        plans = {}
        for old in status.values():
            if (old.get('sku'), old.get('channel')) == arm and old.get('objective') == 'new_customer':
                age = max(1, day - old.get('last_active_day', 0))
                stage = STAGE.get(old.get('learning_stage'), 0)
                bonus = (0.031 + 0.048 * stage) * 0.83 ** (age - 1)
                asset = old.get('asset_id')
                plans[asset] = max(plans.get(asset, 0), bonus)
        arm_scores = {}
        for asset, details in assets.items():
            if details.get('sku') != sku or details.get('available_day', 0) > day:
                continue
            direction = details.get('direction')
            direction_bonus = 0.061 if direction == base_direction else 0.023 if direction == 'proof' else 0
            engaged, sample = counts.get(asset, (0, 0))
            rate = fraction(engaged, sample, average, 115)
            attention = 0.36 * clip(log(max(0.015, rate) / max(0.015, average)), -0.80, 0.63)
            wear = 0.039 * log1p(exposure.get(asset, 0) / (1.7 * PILOT_QUANTITY[channel]))
            novelty = 0.035 if details.get('parent_asset_id') else 0
            arm_scores[asset] = direction_bonus + attention + plans.get(asset, 0) - wear + novelty
        scores[arm] = arm_scores
    return scores


def make_campaigns(observation, budgets, scores):
    status = observation.get('plan_status') or {}
    day = observation['round']
    specifications = []
    for arm, amount in budgets.items():
        options = scores[arm]
        if amount <= 0 or not options:
            continue
        asset = min(options, key=lambda key: (-options[key], key))
        specifications.append((arm, asset, int(amount)))
    assignments = {}
    used = set()
    for index, (arm, asset, _) in enumerate(specifications):
        matching = []
        for slot, old in status.items():
            if slot in SLOTS and slot not in used and (old.get('sku'), old.get('channel')) == arm and old.get('asset_id') == asset and old.get('objective') == 'new_customer':
                matching.append(slot)
        if matching:
            best = max(matching, key=lambda slot: (STAGE.get(status[slot].get('learning_stage'), 0), status[slot].get('last_active_day', 0)))
            assignments[index] = best
            used.add(best)
    campaigns = []
    for index, (arm, asset, amount) in enumerate(specifications):
        slot = assignments.get(index)
        if slot is None:
            def keep_value(slot):
                old = status.get(slot)
                if not old:
                    return 0
                age = max(1, day - old.get('last_active_day', 0))
                stage = STAGE.get(old.get('learning_stage'), 0)
                return (1 + stage) * 0.83 ** (age - 1)

            slot = min((candidate for candidate in SLOTS if candidate not in used), key=keep_value)
            used.add(slot)
        campaigns.append({
            'id': slot,
            'sku': arm[0],
            'channel': arm[1],
            'asset_id': asset,
            'objective': 'new_customer',
            'budget_fen': amount,
            'target_net_roas_bps': 0,
        })
    return sorted(campaigns, key=lambda plan: plan['id'])


def decide(observation):
    """Return one day's binding action using only published opening information."""
    day = observation['round']
    if day == 1:
        OPENINGS.clear()
    current = opening(observation)
    OPENINGS[day] = current
    remaining = max(0, int(observation['budget_remaining_fen']))
    if remaining <= 0 or not observation.get('asset_catalog'):
        return {}
    rows, terms = history(observation)
    contexts = market_contexts(current, rows)
    limits = market_limits(current, contexts, rows)
    models, rival_reference = response_models(current, contexts, rows, terms, limits)
    prices = active_prices(observation, terms)
    values = arm_values(current, rows, terms, limits, models, rival_reference, prices)
    if day <= 4:
        budgets = initial_budgets(day, current, values, remaining)
    else:
        cash = daily_cash_limit(current, day, remaining, values, contexts)
        budgets = exploratory_budgets(day, values, cash)
        budgets = investment_budgets(day, cash, values, budgets)
    scores = creative_scores(observation, rows, prices, terms)
    campaigns = make_campaigns(observation, budgets, scores)
    return {'campaigns': campaigns} if campaigns else {}
