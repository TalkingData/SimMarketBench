"""Opening decisions for the outdoor equipment store."""

from functools import lru_cache
from math import exp, log, log1p
from statistics import median


COST = (390, 335, 65, 43)
REFERENCE = (699, 599, 129, 89)
BASE_ORDERS = (39, 31, 32, 43)
REFUND_PRIOR = (0.065, 0.060, 0.045, 0.040)
PRICE_SCALE = 0.14
MEDIA_SCALE = 3000
CONTENT_COST = 800
FIXED = 15000

(
    LEVEL, PRICE, PEER_PRICE, LIVE, PREP, CONTENT, CONTENT_TAIL, MEDIA,
    WEEKEND, WEATHER, RIVAL, BOOKINGS, BUNDLE, TREND,
) = range(14)
PENALTY = (1.5, 2.15, 3.5, 2.9, 3.8, 3.0, 4.0, 2.4, 3.1, 3.0, 3.0, 4.2, 0.82, 3.8)
_history = []
_pending = None


def clip(value, low, high):
    return min(high, max(low, value))


def at(table, day, default):
    return table.get(str(day), table.get(day, default))


def peer_levels(observation):
    columns = [[], [], [], []]
    for row in observation['peer_prices']:
        for i, price in enumerate(row):
            if price > 0:
                columns[i].append(price)
    return [median(column) if column else REFERENCE[i] for i, column in enumerate(columns)]


def content_tail(day):
    return sum(record['content_hours'] / 3 * 0.54 ** (day - record['day'] - 1)
               for record in _history[-7:] if record['day'] < day)


def day_context(observation, date, peers):
    today = observation['round']
    weekend = date % 7 in (6, 0)
    weather = clip(observation['weekend_outlook'], 0.45, 2.2)
    if (date - 1) // 7 != (today - 1) // 7:
        weather = 1 + 0.45 * (weather - 1)
    return {
        'day': date,
        'weekend': weekend,
        'weather': log(weather) if weekend else 0.0,
        'rivals': sum(date in dates for dates in observation['peer_sessions']),
        'peers': peers,
        'bookings': at(observation['reservation_interest'], date, (0, 0, 0, 0)),
        'offer': at(observation['announced_prices'], date, None),
    }


def price_curve(ratio_log):
    return -1.65 * max(-0.55, ratio_log) ** 2


def features(i, context, now, live, prepared, content, tail, media, bundled, amount):
    live_fraction = live / 5
    ratio = log(max(1.0, amount) / REFERENCE[i])
    values = (
        1.0,
        ratio / PRICE_SCALE,
        clip(log(context['peers'][i] / REFERENCE[i]), -0.48, 0.48) / PRICE_SCALE,
        live_fraction,
        live_fraction * prepared / 10,
        content / 3,
        tail,
        log1p(media / MEDIA_SCALE),
        float(context['weekend']),
        context['weather'],
        min(4, context['rivals']) / 2,
        live_fraction * log1p(context['bookings'][i] / (BASE_ORDERS[i] + 8)),
        float(i == 0 and bundled),
        clip((context['day'] - now) / 16, -2.3, 0.45),
    )
    return values, price_curve(ratio)


def observe_previous(observation):
    global _pending
    day = observation['round']
    if day == 1:
        _history.clear()
        _pending = None
        return
    receipt = observation.get('receipt', {})
    if _pending is None or _pending['day'] != receipt.get('day'):
        return
    record = _pending
    record['orders'] = receipt['orders']
    record['refunds'] = receipt['refund_orders']
    record['sellout'] = receipt['session_sellout']
    record['live_hours'] = receipt['live_hours']
    record['content_hours'] = receipt['content_hours']
    record['next_crew'] = observation['crew_hours']
    record['next_prep'] = observation['prepared_hours']
    record['entry_orders'] = receipt['entry_orders']
    record['entry_visits'] = receipt['entry_visits']
    record['reservation_orders'] = receipt['reservation_orders_estimate']
    record['reservation_arrivals'] = receipt['reservation_arrivals']
    record['new_reservations'] = receipt['new_reservations']
    record['confirmed'] = receipt['regular_confirmed']
    record['attachments'] = 0.0
    if record['bundle'] and record['orders'][0]:
        paid = receipt['paid_fen'] / 100
        individual = sum(p * q for p, q in zip(record['prices'], record['orders']))
        implied = (paid - individual) / record['prices'][3]
        if -0.05 <= implied <= record['orders'][0] + 0.05:
            record['attachments'] = clip(implied, 0, record['orders'][0])
        else:
            record['attachments'] = record['orders'][0]
    _history.append(record)
    _pending = None


def priors(i):
    return (
        log1p(BASE_ORDERS[i]), -PRICE_SCALE * (2.46, 2.49, 2.62, 2.56)[i],
        0.93 * PRICE_SCALE, (0.60, 0.58, 0.47, 0.43)[i],
        0.25, 0.14, 0.070, 0.17, 0.19, 0.78, -0.105, 0.33, 0.105, 0.0,
    )


def regression(rows, prior, penalties=PENALTY):
    size = len(prior)
    matrix = [[0.0] * size for _ in prior]
    rhs = [prior[j] * penalties[j] for j in range(size)]
    for j, penalty in enumerate(penalties):
        matrix[j][j] = penalty
    for values, target, weight in rows:
        for j, value in enumerate(values):
            if value == 0:
                continue
            scale = weight * value
            rhs[j] += scale * target
            for k in range(j + 1):
                matrix[j][k] += scale * values[k]
    for j in range(size):
        for k in range(j):
            matrix[k][j] = matrix[j][k]
    for j in range(size):
        pivot = matrix[j][j]
        for k in range(j + 1, size):
            scale = matrix[k][j] / pivot
            if scale:
                rhs[k] -= scale * rhs[j]
                for column in range(j + 1, size):
                    matrix[k][column] -= scale * matrix[j][column]
    result = [0.0] * size
    for j in range(size - 1, -1, -1):
        result[j] = (rhs[j] - sum(matrix[j][k] * result[k] for k in range(j + 1, size))) / matrix[j][j]
    return result


def attributed_media(day):
    rows = []
    dose_information = 0.0
    for record in _history:
        entries = record['entry_orders']
        count = sum(entries)
        if count < 8 or sum(record['sellout']) >= 2:
            continue
        age = day - record['day'] - 1
        weight = exp(-age / 22) * clip(count / 62, 0.25, 2.0)
        if any(record['sellout']):
            weight *= 0.55
        dose = log1p(record['effective_media'] / MEDIA_SCALE)
        weight *= clip(sum(record['entry_visits']) / max(1, count), 0.42, 1.0)
        share = min(0.91, entries[2] / count)
        signal = (1.0, dose, record['live_hours'] / 5, record['content_hours'] / 3, record['tail'])
        rows.append((signal, -log1p(-share), weight))
        dose_information += weight * dose * dose
    if dose_information == 0:
        return 0.17, 0.0
    prior = (0.035, 0.17, 0.0, 0.055, 0.045)
    coefficients = regression(rows, prior, (1.4, 0.64, 2.2, 1.65, 2.2))
    confidence = dose_information / (dose_information + 0.95)
    return clip(coefficients[1], 0.0, 0.85), confidence


def comparable_price_slope(exact, provisional):
    prior_slope = -2.53 * PRICE_SCALE
    numerator, denominator = 1.85 * prior_slope, 1.85
    for i in range(4):
        for j in range(i):
            pairs = []
            for date, (xi, yi, wi) in exact[i].items():
                if date not in exact[j]:
                    continue
                xj, yj, wj = exact[j][date]
                other_i = sum(xi[k] * provisional[i][k] for k in range(2, len(xi)))
                other_j = sum(xj[k] * provisional[j][k] for k in range(2, len(xj)))
                pairs.append((xi[PRICE] - xj[PRICE], yi - yj - other_i + other_j, min(wi, wj)))
            if len(pairs) < 3:
                continue
            total = sum(w for _, _, w in pairs)
            mean_x = sum(w * x for x, _, w in pairs) / total
            mean_y = sum(w * y for _, y, w in pairs) / total
            for x, y, weight in pairs:
                dx, dy = x - mean_x, y - mean_y
                weight *= min(1.0, 0.50 / max(0.02, abs(dy - dx * prior_slope))) / 2
                numerator += weight * dx * dy
                denominator += weight * dx * dx
    return clip(numerator / denominator, -1.0, -0.075)


def media_response(exact, guesses):
    """Estimate the relationship with total orders after accounting for other observed factors."""
    numerator, information, variation = 0.0, 0.0, 0.0
    penalties = (0.22, 0.85, 1.35, 0.85, 1.7, 0.85, 1.45, 1.0,
                 1.5, 1.35, 1.3, 1.7, 1.75, 1.15)
    for rows, prior in zip(exact, guesses):
        if len(rows) < 6:
            continue
        items = []
        for x, target, weight in rows.values():
            z = x[:MEDIA] + (0.0,) + x[MEDIA + 1:]
            items.append((z, target, weight, x[MEDIA]))
        dose_fit = regression(((z, dose, w) for z, _, w, dose in items), (0.0,) * len(prior), penalties)
        sales_fit = regression(((z, y, w) for z, y, w, _ in items), prior, penalties)
        for z, y, weight, dose in items:
            residual_dose = dose - sum(value * beta for value, beta in zip(z, dose_fit))
            residual_sales = y - sum(value * beta for value, beta in zip(z, sales_fit))
            numerator += weight * residual_dose * clip(residual_sales, -0.66, 0.66) / 4
            information += weight * residual_dose * dose / 4
            variation += weight * residual_dose ** 2 / 4
    estimate = (numerator + 0.29 * 0.13) / max(0.29, information + 0.29)
    return clip(estimate, 0, 0.81), variation / (variation + 0.86)


def recent_level_shift(day, exact, censored, coefficients):
    signals = []
    for date, (values, target, weight) in exact.items():
        if day - date <= 8:
            residual = target - sum(value * beta for value, beta in zip(values, coefficients))
            signals.append((date, residual, weight))
    for date, values, lower_bound, weight in censored:
        if day - date <= 8:
            residual = lower_bound - sum(value * beta for value, beta in zip(values, coefficients))
            if residual > 0.12:
                signals.append((date, residual, 0.55 * weight))
    numerator, denominator = 0.0, 0.76
    for date, residual, weight in signals:
        weight *= 0.64 ** (day - date - 1)
        numerator += weight * clip(residual, -0.84, 0.84)
        denominator += weight
    shift = numerator / denominator
    agreeing = sum(day - date <= 4 and residual * (1 if shift > 0 else -1) >= 0.12
                   for date, residual, _ in signals)
    return clip(shift * (1.13 if agreeing >= 2 else 0.53), -0.47, 0.55)



def level_penalty(observed, limited, prior):
    if not observed:
        return PENALTY[LEVEL]
    unexpected = [target - sum(value * beta for value, beta in zip(values, prior))
                  for values, target, _ in observed.values()]
    confidence = len(observed) / (len(observed) + 0.65 + 2 * len(limited))
    decline = clip((-median(unexpected) - 0.28) / 0.36, 0, 1)
    return PENALTY[LEVEL] * (1 - 0.92 * confidence * decline)


def fit_demand(day):
    bounds = {
        PRICE: (-1.15, -0.065), PEER_PRICE: (-0.16, 0.56), LIVE: (-0.07, 1.8),
        PREP: (-0.12, 0.85), CONTENT: (-0.20, 0.65), CONTENT_TAIL: (-0.18, 0.45),
        MEDIA: (-0.11, 0.85), WEEKEND: (-0.55, 0.85), WEATHER: (-0.30, 1.65),
        RIVAL: (-0.65, 0.27), BOOKINGS: (-0.05, 0.90), BUNDLE: (-0.58, 0.73),
        TREND: (-0.48, 0.43),
    }
    media_effect, confidence = attributed_media(day)
    regularization = list(PENALTY)
    regularization[MEDIA] += 2.9 * confidence
    exact, censored, guesses, provisional, level_penalties = [], [], [], [], []
    for i in range(4):
        prior = list(priors(i))
        prior[MEDIA] += confidence * (0.91 * media_effect - prior[MEDIA])
        observed, limited = {}, []
        for record in _history:
            quantity = record['orders'][i]
            if record['stock'][i] <= 0 and not quantity:
                continue
            amount = record['prices'][i]
            if i == 0 and quantity:
                amount += record['prices'][3] * record['attachments'] / quantity
            values, curvature = features(
                i, record, day, record['live_hours'], record['prep'], record['content_hours'],
                record['tail'], record['effective_media'], record['bundle'], amount,
            )
            age = day - record['day']
            weight = exp(-(age - 1) / 23) * clip((quantity + 4) / 25, 0.31, 1.0)
            target = log1p(quantity) - curvature
            if record['sellout'][i]:
                if quantity:
                    limited.append((record['day'], values, target, weight))
            else:
                observed[record['day']] = (values, target, weight)
        exact.append(observed)
        censored.append(limited)
        guesses.append(prior)
        penalties = list(regularization)
        penalties[LEVEL] = level_penalty(observed, limited, prior)
        level_penalties.append(penalties[LEVEL])
        provisional.append(regression(observed.values(), prior, penalties))

    common_price = comparable_price_slope(exact, provisional)
    for prior in guesses:
        prior[PRICE] += 0.88 * (common_price + 2.53 * PRICE_SCALE)
        prior[PEER_PRICE] += max(0, -common_price - 2.53 * PRICE_SCALE) * 0.33
    market_media, market_confidence = media_response(exact, guesses)
    regularization[MEDIA] += 3.2 * market_confidence
    models = []
    for i, prior in enumerate(guesses):
        prior[MEDIA] += 0.88 * market_confidence * (market_media - prior[MEDIA])
        estimate = provisional[i]
        penalties = list(regularization)
        penalties[LEVEL] = level_penalties[i]
        combined = []
        for values, target, weight in exact[i].values():
            residual = target - sum(value * beta for value, beta in zip(values, estimate))
            if len(exact[i]) > 6:
                weight *= min(1.0, 0.82 / max(0.02, abs(residual)))
            combined.append((values, target, weight))
        estimate = regression(combined, prior, penalties)
        for _, values, target, weight in censored[i]:
            expected = sum(value * beta for value, beta in zip(values, estimate))
            if target + 0.09 > expected:
                combined.append((values, target + 0.09, weight * 0.63))
        result = regression(combined, prior, penalties)
        for j, (low, high) in bounds.items():
            result[j] = clip(result[j], low, high)
        if confidence:
            limit = 0.055 + 1.34 * media_effect
            result[MEDIA] -= confidence * max(0, result[MEDIA] - limit)
        ceiling = 0.062 + 1.29 * market_media
        result[MEDIA] -= market_confidence * max(0, result[MEDIA] - ceiling)
        total_weight = penalties[LEVEL]
        adjustment = total_weight * (prior[LEVEL] - result[LEVEL])
        for values, target, weight in combined:
            adjustment += weight * (target - sum(value * beta for value, beta in zip(values, result)))
            total_weight += weight
        result[LEVEL] += adjustment / total_weight
        result[LEVEL] += recent_level_shift(day, exact[i], censored[i], result)
        models.append(result)
    return models


def demand_levels(models, context, now, live, prepared, content, tail, effective_media, bundle):
    levels = []
    for i, model in enumerate(models):
        values, _ = features(i, context, now, live, prepared, content, tail,
                             effective_media, bundle, REFERENCE[i])
        levels.append(sum(value * beta for value, beta in zip(values, model)))
    return levels


def predicted_orders(model, level, i, amount):
    ratio = log(max(1.0, amount) / REFERENCE[i])
    return max(0.0, exp(clip(level + model[PRICE] * ratio / PRICE_SCALE + price_curve(ratio), -1.0, 9.4)) - 1)


def return_rates(day):
    rates = []
    for i, prior in enumerate(REFUND_PRIOR):
        numerator, denominator = 130 * prior, 130.0
        for record in _history:
            weight = exp(-(day - record['day'] - 1) / 37)
            numerator += weight * record['refunds'][i]
            denominator += weight * record['orders'][i] * clip((day - record['day'] - 2) / 5, 0, 1)
        rates.append(clip(numerator / denominator, 0.01, 0.26))
    return rates


def attachment_rate():
    actual = 24.0
    possible = 24.0
    for record in _history:
        if record['bundle']:
            actual += record['attachments']
            possible += record['orders'][0]
    return clip(actual / possible, 0.03, 1.0)


def order_margin(total, unit_cost, refund):
    return (1 - refund) * 0.97 * total - 16 * (1 + refund) - (1 - 0.82 * refund) * unit_cost


def offer_availability(context, stock, refunds, attach):
    caps = context['offer']
    if caps is None:
        return stock
    salvage = [0.90 * cost for cost in COST]
    allowed = [order_margin(cap, cost, rate) >= 0
               for cap, cost, rate in zip(caps, salvage, refunds)]
    if attach:
        total = caps[0] + attach * caps[3]
        cost = salvage[0] + attach * salvage[3]
        allowed[0] = allowed[3] and order_margin(total, cost, refunds[0]) >= 0
    return [quantity if can_sell else 0 for quantity, can_sell in zip(stock, allowed)]


def expected_sales(demand, available):
    return (0.19 * min(available, 0.68 * demand) + 0.62 * min(available, demand)
            + 0.19 * min(available, 1.32 * demand))


PRICE_GRID = (0.60, 0.67, 0.73, 0.78, 0.83, 0.87, 0.91, 0.95, 0.98,
              1.00, 1.03, 1.06, 1.09, 1.12, 1.16, 1.20, 1.25, 1.31,
              1.38, 1.46, 1.56, 1.68, 1.82, 2.00, 2.20, 2.45, 2.73, 3.05)
DEMAND_SCENARIOS = ((0.68, 0.19), (1.0, 0.62), (1.32, 0.19))


def price_grids(context, models, costs):
    grids = []
    for i, reference in enumerate(REFERENCE):
        elasticity = -models[i][PRICE] / PRICE_SCALE
        high = max(reference * 1.27, context['peers'][i] * 1.43)
        high += max(0, costs[i] - COST[i]) * 1.6
        high += reference * clip((2.25 - elasticity) * 0.31, 0, 0.64)
        high = min(round(high), round(reference * 3.05))
        if context['offer'] is not None:
            high = min(high, context['offer'][i])
        grid = {min(high, round(reference * ratio)) for ratio in PRICE_GRID}
        grid.update((high, min(high, round(context['peers'][i]))))
        grids.append(sorted(grid))
    return grids


def order_forecast(models, levels, prices, attach):
    return [predicted_orders(models[i], levels[i], i, price + (attach * prices[3] if i == 0 else 0))
            for i, price in enumerate(prices)]


def fulfill(demand, stock, attach):
    if attach <= 0:
        return [expected_sales(q, s) for q, s in zip(demand, stock)]
    family, lantern = paired_sales(demand[0], demand[3], stock[0], stock[3], attach)
    return [family, expected_sales(demand[1], stock[1]), expected_sales(demand[2], stock[2]), lantern]


def paired_sales(family_demand, lamp_demand, family_stock, lamp_stock, attach):
    family_cap = min(family_stock, lamp_stock / attach)
    family, lamp = 0.0, 0.0
    for scale, probability in DEMAND_SCENARIOS:
        f = min(family_cap, family_demand * scale)
        l = min(lamp_stock - f * attach, lamp_demand * scale)
        family += probability * f
        lamp += probability * l
    return family, lamp


def quote_value(models, levels, prices, stock, costs, refunds, attach):
    orders = fulfill(order_forecast(models, levels, prices, attach), stock, attach)
    margins = [order_margin(prices[i], costs[i], refunds[i]) for i in range(4)]
    if attach:
        margins[0] = order_margin(prices[0] + attach * prices[3], costs[0] + attach * costs[3], refunds[0])
    return sum(q * margin for q, margin in zip(orders, margins)), orders


def select_prices(models, levels, grids, stock, costs, refunds, attach):
    prices = [0] * 4
    orders = [0.0] * 4
    total = 0.0
    for i in (range(4) if not attach else (1, 2)):
        best = -float('inf')
        for p in grids[i]:
            demand = predicted_orders(models[i], levels[i], i, p)
            sold = expected_sales(demand, stock[i])
            value = sold * order_margin(p, costs[i], refunds[i])
            if value >= best:
                best, prices[i], orders[i] = value, p, sold
        total += best
    if attach:
        best = -float('inf')
        family_cost = costs[0] + attach * costs[3]
        for lamp_price in grids[3]:
            lamp_demand = predicted_orders(models[3], levels[3], 3, lamp_price)
            lamp_margin = order_margin(lamp_price, costs[3], refunds[3])
            attached_price = attach * lamp_price
            for family_price in grids[0]:
                full_price = family_price + attached_price
                family_demand = predicted_orders(models[0], levels[0], 0, full_price)
                family, lamp = paired_sales(family_demand, lamp_demand, stock[0], stock[3], attach)
                value = family * order_margin(full_price, family_cost, refunds[0]) + lamp * lamp_margin
                if value >= best:
                    best = value
                    prices[0], prices[3] = family_price, lamp_price
                    orders[0], orders[3] = family, lamp
        total += best
    return total, prices, orders


def reference_offer(models, context, refunds, attach, now):
    context = dict(context, offer=None)
    grids = price_grids(context, models, COST)
    best = None
    for bundle in (False, True):
        levels = demand_levels(models, context, now, 5, 3, 0, 0.3, 0, bundle)
        use_attach = attach if bundle else 0.0
        value, prices, _ = select_prices(models, levels, grids, (100000,) * 4, COST, refunds, use_attach)
        if best is None or value > best[0]:
            best = (value, prices, use_attach, bundle)
    return best[1:]


def staff_step(crew, prep, live, content, rule):
    shift, prep_limit, prepare_on_live = rule
    live_hours = min(5, crew) if live else 0
    content_hours = min(3, crew - live_hours) if content else 0
    work = live_hours + content_hours
    stored = 0 if live_hours else prep
    prepare = min(crew - work, 10 - stored, prep_limit, max(0, shift - work))
    if live_hours and not prepare_on_live:
        prepare = 0
    return live_hours, content_hours, crew - work - prepare, stored + prepare


def staff_rules(day):
    records = [r for r in _history if r['day'] % 7 and 'crew' in r][-15:]
    candidates = ((8, 10, True), (8, 10, False), (8, 3, True), (8, 3, False),
                  (8, 5, True), (8, 5, False), (10, 10, True), (12, 10, True),
                  (7, 10, True), (6, 10, True), (6, 10, False), (5, 10, True),
                  (8, 2, True), (8, 1, True), (8, 0, False))
    best_error = float('inf')
    best = candidates[0]
    for j, candidate in enumerate(candidates):
        error = 0.11 * j
        for r in records:
            _, _, left, stored = staff_step(r['crew'], r['prep'], r['live_hours'] > 0,
                                            r['content_hours'] > 0, candidate)
            error += (abs(left - r['next_crew']) + 0.75 * abs(stored - r['next_prep'])) * 0.87 ** (day - r['day'] - 1)
        if error < best_error:
            best, best_error = candidate, error
    return best


def effective_prices(context, prices):
    offer = context['offer']
    return prices if offer is None else [min(p, limit) for p, limit in zip(prices, offer)]


def item_units(orders, attach):
    return [orders[0], orders[1], orders[2], orders[3] + attach * orders[0]]


def forecast_units(models, context, now, prices, use_attach, bundle, live, prep, content, tail,
                   media=0, refunds=None):
    levels = demand_levels(models, context, now, live, prep, content, tail, media, bundle)
    demand = order_forecast(models, levels, effective_prices(context, prices), use_attach)
    if refunds is not None:
        demand = offer_availability(context, demand, refunds, use_attach)
    return item_units(demand, use_attach)


def committed_sessions(observation):
    return set(observation['sessions']).union(int(d) for d in observation['announced_prices'])


def projected_arrivals(observation):
    """Extend the published delivery window using earlier purchase confirmations."""
    day = observation['round']
    published = observation['inbound']
    horizon = observation['rounds'] - day
    if horizon <= len(published):
        return published
    extended = [list(row) for row in published]
    extended.extend([0, 0, 0, 0] for _ in range(horizon - len(published)))
    for record in _history:
        offset = record['day'] + max(1, record['lead']) - day - 1
        if len(published) <= offset < horizon:
            for i, quantity in enumerate(record['confirmed']):
                extended[offset][i] += quantity
    return extended


def scheduled_capacity(observation, contexts, models, prices, use_attach, bundle, tail, sessions):
    day = observation['round']
    stock = [float(v) for v in observation['stock']]
    capacities = {day: list(stock)}
    replenishment = max(1, observation['lead_days'])
    can_fund = observation['cash_fen'] > 4000000 or sum(observation['payouts_fen'][:5]) > 7000000
    for date in range(day, max(contexts)):
        context = contexts[date]
        prior_live = 5 if date in sessions else (3.7 if context['weekend'] else 2.8)
        demand = forecast_units(models, context, day, prices, use_attach, bundle, prior_live,
                                3, 1.25, tail * 0.54 ** (date - day))
        offset = date - day
        incoming = observation['inbound'][offset] if offset < len(observation['inbound']) else (0, 0, 0, 0)
        for i in range(4):
            stock[i] = max(0.0, stock[i] - demand[i] * 0.88) + incoming[i]
            if can_fund and offset + 1 >= replenishment and observation['supplier'][i] > 0:
                stock[i] = max(stock[i], min(1.72 * demand[i] + 2, 1.7 * observation['supplier'][i]))
        capacities[date + 1] = list(stock)
    return capacities


def weekly_schedule(start, end, now, market_end, crew, prep, rule, contexts, sessions, capacities,
                    models, prices, attach, bundle, refunds, tail, opening_scores=None,
                    can_make_content=True):
    @lru_cache(maxsize=None)
    def contribution(date, live_hours, prepared, content_hours):
        context = contexts[date]
        effective = effective_prices(context, prices)
        levels = demand_levels(models, context, now, live_hours, prepared, content_hours,
                               tail * 0.54 ** (date - now), 0, bundle)
        available = offer_availability(context, capacities[date], refunds, attach)
        value, orders = quote_value(models, levels, effective, available, COST, refunds, attach)
        if content_hours and date < market_end:
            remaining = min(5, market_end - date)
            carry = (1 - 0.54 ** remaining) / (1 - 0.54)
            lift = sum(max(0, model[CONTENT_TAIL]) * q for model, q in zip(models, orders)) / max(1, sum(orders))
            value += max(0, value) * lift * carry * (content_hours / 3) * 0.72
        return value - (CONTENT_COST if content_hours else 0)

    @lru_cache(maxsize=None)
    def best(date, left, prepared):
        if date > end:
            terminal = min(160.0, max(25.0, 4.8 * sum(models[i][PREP] * BASE_ORDERS[i] for i in range(4))))
            return 0, (terminal * prepared if date <= market_end else 0.0), False, False
        is_scheduled = date in sessions
        reservations = sum(contexts[date]['bookings'])
        best_choice = None
        for live in (True, False) if left else (False,):
            for content in (False, True):
                if content and (left <= (5 if live else 0) or (date == now and not can_make_content)):
                    continue
                h, c, next_left, next_prep = staff_step(left, prepared, live, content, rule)
                score = contribution(date, h, prepared if h else 0, c)
                if date == now and opening_scores is not None:
                    score = opening_scores[live, content]
                missed, future_score, _, _ = best(date + 1, next_left, next_prep)
                if is_scheduled:
                    missed += int(h == 0)
                    score -= (5 - h) / 5 * (1400 + min(5800, 24 * reservations))
                choice = (missed, score + future_score, live, content)
                if best_choice is None or (missed, -choice[1]) < (best_choice[0], -best_choice[1]):
                    best_choice = choice
        return best_choice

    choices = {}
    for date in range(start, end + 1):
        _, _, live, content = best(date, crew, prep)
        hours, content_hours, crew, next_prep = staff_step(crew, prep, live, content, rule)
        choices[date] = (hours, prep, content_hours)
        prep = next_prep
    return choices, prep


def future_needs(observation, contexts, models, schedule, prices, attach, bundle,
                 todays_units, tail, todays_content, media, refunds):
    day = observation['round']
    sessions = committed_sessions(observation)
    typical_media = sum(r['effective_media'] for r in _history[-5:]) / max(1, len(_history[-5:]))
    typical_media = min(6500, 0.52 * typical_media + 0.30 * media)
    needs = {day: todays_units}
    tail = tail * 0.54 + todays_content / 3
    for date in range(day + 1, max(contexts) + 1):
        context = contexts[date]
        if date in schedule:
            live, prepared, content = schedule[date]
        elif date in sessions:
            live, prepared, content = 5, 4, 1.2
        else:
            live = 3.55 if context['weekend'] else 2.85
            prepared, content = 3, 1.25
        needs[date] = forecast_units(models, context, day, prices, attach, bundle, live,
                                     prepared, content, tail, typical_media, refunds)
        tail = tail * 0.54 + content / 3
    return needs


def inventory_gap(item, day, needs, inbound, opening, first, last, scale=1.0,
                  extra_date=0, extra_quantity=0):
    if first > last:
        return 0.0, float(opening)
    stock = float(opening)
    missed = 0.0
    for date in range(day, last + 1):
        offset = date - day - 1
        if 0 <= offset < len(inbound):
            stock += inbound[offset][item]
        if date == extra_date:
            stock += extra_quantity
        stock -= needs[date][item] * (1 if date == day else scale)
        if stock < 0:
            if date >= first:
                missed -= stock
            stock = 0.0
    return missed, stock


def inventory_costs(observation, models, reference, attach, refunds, daily_units):
    day, end = observation['round'], observation['rounds']
    remaining = end - day + 1
    lead = max(1, observation['lead_days'])
    rush_lead = 2 if day % 2 == 0 else 3
    inbound = observation['inbound']
    recent = _history[-8:]
    typical_lead = max(1, round(median([lead] + [r['lead'] for r in recent])))
    horizons = {min(remaining, h) for h in (2, 4, 7, 10, 14, 21, 28, 42, lead, lead + 2)}
    daily_cogs = sum(q * c for q, c in zip(daily_units, COST))
    funding = max(0, observation['cash_fen'] / 100 - FIXED)
    todays_capacity = clip(funding / max(1, daily_cogs), 0, 1)
    costs = []
    for i, cost in enumerate(COST):
        stock = observation['stock'][i]
        regular = observation['supplier'][i]
        rush = min(regular, observation['expedited'][i])
        daily = max(0.5, daily_units[i])
        recent_limits = [r['supplier'][i] for r in recent]
        typical = 0.23 * regular + 0.77 * median([regular] + recent_limits)
        asked = sum(r['buy'][i] for r in recent)
        confirmed = sum(r['confirmed'][i] for r in recent)
        fill = clip((confirmed + 38) / (asked + 40), 0.30, 1.0)
        rate = typical * fill * 0.96
        if not any(recent_limits) and not regular:
            # A gap in the first few supplier quotes can be temporary.
            rate += daily * max(0, 0.42 - 0.075 * len(recent))
        typical_rush = min(rate, median([rush] + [r['expedited'][i] for r in recent]))
        tightness = 1.0
        for span in horizons:
            if span < 2:
                continue
            accessible = stock + sum(row[i] for row in inbound[:span - 1])
            if lead < span:
                accessible += todays_capacity * regular * fill
            elif rush_lead < span:
                accessible += todays_capacity * rush
            later_regular = max(0, span - 1 - typical_lead)
            later_rush = max(0, span - 1 - 3 - later_regular)
            accessible += later_regular * rate + later_rush * typical_rush * 0.80
            # Forecast returns add some units before longer windows end.
            need = span * daily * (1 - 0.68 * refunds[i] * max(0, span - 6) / span)
            ratio = (accessible + 0.25 * daily) / max(1, need)
            tightness = min(tightness, 1 - (1 - min(1, ratio)) * (0.67 if span < 4 else 0.94))
        excess = (stock + sum(row[i] for row in inbound[:remaining - 1])) / (remaining * daily)
        salvage = 0.10 * clip((excess - 0.88) / 0.42, 0.0, 1.0)
        if remaining > 12:
            salvage *= 0.42
        amount = reference[i] + (attach * reference[3] if i == 0 else 0)
        slope = max(1.08, -models[i][PRICE] / PRICE_SCALE + 3.3 * log(amount / REFERENCE[i]))
        log_ratio = log(max(0.12, tightness))
        increase = -2 * log_ratio / (slope + (slope * slope - 6.6 * log_ratio) ** 0.5)
        higher_slope = slope + 3.3 * increase
        marginal = 0.97 * (1 - refunds[i]) * amount * (
            exp(increase) * (1 - 1 / higher_slope) - (1 - 1 / slope)
        )
        shadow = max(0, marginal) * clip((remaining - 1) / 3, 0.0, 1.0)
        if not stock:
            shadow = 0
        costs.append(cost * (1 - salvage) + min(1.65 * cost, shadow))
    return costs


def liquidity_reserve(observation, daily_orders):
    day = observation['round']
    days = observation['rounds'] - day + 1
    cash = max(0, observation['cash_fen'])
    cash_after = 0.0
    peak = 0.0
    daily_fees = FIXED + 16 * (1.10 * daily_orders)
    window = min(days - 1, max(4, min(9, observation['settlement_days'] + 1)))
    for payout in observation['payouts_fen'][:window]:
        cash_after += 0.90 * max(0, payout) + min(0, payout) - 100 * daily_fees
        peak = max(peak, -cash_after)
    today_fees = 100 * daily_fees
    headroom = min(peak * 0.72, 0.43 * max(0, cash - today_fees))
    return min(cash, int(today_fees + headroom))


def purchase_priorities(prices, attach, refunds):
    totals = list(prices)
    totals[0] += attach * prices[3]
    costs = list(COST)
    costs[0] += attach * COST[3]
    result = [order_margin(p, c, r) / c for p, c, r in zip(totals, costs, refunds)]
    if attach:
        result[3] = max(result[3], 0.78 * result[0])
    return result


def procure(observation, needs, prices, refunds, attach, budget):
    day, end = observation['round'], max(needs)
    buy, rush = [0] * 4, [0] * 4
    if budget <= 0 or day >= end:
        return buy, rush
    lead = max(1, observation['lead_days'])
    regular_date = day + lead
    rush_date = day + (2 if day % 2 == 0 else 3)
    stock, inbound = observation['stock'], observation['inbound']
    limits = observation['supplier']
    priorities = purchase_priorities(prices, attach, refunds)
    if rush_date < regular_date and rush_date <= end:
        through = min(regular_date - 1, end)
        rush_limit = max(0, int(0.72 * budget))
        if regular_date > end:
            rush_limit = budget
        for i in sorted(range(4), key=lambda j: priorities[j], reverse=True):
            if priorities[i] < 0.14:
                continue
            gap, _ = inventory_gap(i, day, needs, inbound, stock[i], rush_date, through)
            high_gap, _ = inventory_gap(i, day, needs, inbound, stock[i], rush_date, through, 1.23)
            urgent = int(0.84 * gap + 0.16 * high_gap + 0.35)
            unit_fen = 112 * COST[i]
            rush[i] = min(urgent, limits[i], observation['expedited'][i], rush_limit // unit_fen)
            expense = unit_fen * rush[i]
            rush_limit -= expense
            budget -= expense
    if regular_date > end or budget <= 0:
        return buy, rush
    recent = _history[-9:]
    lead_spread = max([lead] + [r['lead'] for r in recent]) - lead
    tranches = []
    for i in range(4):
        available = max(0, limits[i] - rush[i])
        if available == 0 or priorities[i] < 0.035:
            continue
        near_end = min(end, regular_date + 2)
        daily = sum(needs[d][i] for d in range(regular_date, near_end + 1)) / (near_end - regular_date + 1)
        asked = sum(r['buy'][i] for r in recent)
        confirmed = sum(r['confirmed'][i] for r in recent)
        reliability = clip((confirmed + 25) / (asked + 25), 0.40, 1.0)
        review = 2 if limits[i] >= 2.8 * daily else 3
        review += min(2, lead_spread)
        if reliability < 0.79 or limits[i] < 1.15 * daily:
            review += 1
        last_day = min(end, regular_date + review)
        core, _ = inventory_gap(i, day, needs, inbound, stock[i], regular_date,
                                min(last_day, regular_date + 1), 0.98, rush_date, rush[i])
        expected, balance = inventory_gap(i, day, needs, inbound, stock[i], regular_date,
                                          last_day, 1.0, rush_date, rush[i])
        upper, _ = inventory_gap(i, day, needs, inbound, stock[i], regular_date,
                                 last_day, 1.26, rush_date, rush[i])
        safety = (0.53 + 0.14 * min(6, lead) + 0.62 * (1 - reliability)) * daily
        if last_day == end:
            safety = 0.0
        target = expected + 0.32 * (upper - expected) + max(0.0, safety - balance)
        target = min(available, int(target / (0.84 + 0.16 * reliability) + 0.85))
        quick = min(target, int(core + 0.85))
        standard = min(target, max(quick, int(expected + 0.80)))
        for quantity, priority in ((quick, 2.7), (standard - quick, 1.53), (target - standard, 0.76)):
            if quantity > 0:
                tranches.append((priority * (0.28 + priorities[i]), i, quantity))
    for _, i, quantity in sorted(tranches, reverse=True):
        unit_fen = 100 * COST[i]
        taken = min(quantity, budget // unit_fen)
        buy[i] += taken
        budget -= taken * unit_fen

    # A rush unit can replace a heavily rationed regular request even when
    # both would arrive at roughly the same time.
    if regular_date <= rush_date <= min(end, regular_date + 2):
        for i in sorted(range(4), key=lambda j: priorities[j], reverse=True):
            premium_fen = 12 * COST[i]
            room = min(buy[i], observation['expedited'][i], budget // premium_fen)
            if room == 0 or buy[i] < 0.84 * limits[i]:
                continue
            requested = sum(r['buy'][i] for r in recent)
            confirmed = sum(r['confirmed'][i] for r in recent)
            fill = clip((confirmed + 35) / (requested + 35), 0.35, 1.0)
            unit_gain = 1 - fill
            if unit_gain * priorities[i] <= 0.156:
                continue
            if regular_date < rush_date:
                _, before_rush = inventory_gap(i, day, needs, inbound, stock[i], regular_date,
                                               rush_date - 1, 1.0, regular_date, buy[i] * fill)
                room = min(room, int(before_rush / fill))
            gap, _ = inventory_gap(i, day, needs, inbound, stock[i], rush_date,
                                   min(end, rush_date + 1), 1.0, regular_date, buy[i] * fill)
            quantity = min(room, int(gap / unit_gain + 0.35))
            buy[i] -= quantity
            rush[i] += quantity
            budget -= quantity * premium_fen
    return buy, rush


def carry_value(models, orders, prices, costs, refunds, attach, hours, remaining):
    if not hours or not remaining:
        return 0.0
    future_days = min(5, remaining)
    growth = (1 - 0.54 ** future_days) / (1 - 0.54)
    total = 0.0
    for i, quantity in enumerate(orders):
        price = prices[i] + (attach * prices[3] if i == 0 else 0)
        cost = costs[i] + (attach * costs[3] if i == 0 else 0)
        margin = max(0, order_margin(price, cost, refunds[i]))
        total += quantity * margin * (exp(max(0, models[i][CONTENT_TAIL]) * hours / 3) - 1)
    return min(total * growth * 0.66, 6500.0)


def media_options(observation, budget):
    quote = max(0.15, observation['media_quote_index'] / 100)
    budget = max(0, budget // 100)
    recent = _history[-18:]
    paid = sum(record['media'] >= 500 for record in recent)
    budget = min(budget, (8500 if paid < 4 else 21000))
    candidates = {0}
    if budget >= 250:
        for exposure in (550, 1000, 1700, 2550, 3750, 5250, 7400, 10500, 14700, 20000):
            candidates.add(min(budget, max(100, 50 * round(exposure * quote / 50))))
    return sorted(candidates), quote, paid


def opening_choices(observation, context, models, costs, refunds, attach, tail, budget):
    day, end = observation['round'], observation['rounds']
    crew, prep = observation['crew_hours'], observation['prepared_hours']
    stock = observation['stock']
    grids = price_grids(context, models, costs)
    options = {}
    media_budget = min(budget, max(0, int(0.32 * budget + 250000)))
    media_grid, quote, paid_days = media_options(observation, media_budget)
    exposure_grid = [(spend, log1p(spend / (quote * MEDIA_SCALE))) for spend in media_grid]
    paid_risk = 1.04 + 0.20 * exp(-paid_days / 4)
    for live in ((False, True) if crew else (False,)):
        hours = min(5, crew) if live else 0
        content_choices = (False, True) if crew > hours and budget >= 100 * CONTENT_COST else (False,)
        for content in content_choices:
            c_hours = min(3, crew - hours) if content else 0
            maker_cost = CONTENT_COST if content else 0
            variants = []
            for bundle in (False, True) if stock[0] and stock[3] else (False,):
                amount = attach if bundle else 0.0
                offered = offer_availability(context, stock, refunds, amount)
                if bundle and (not offered[0] or not offered[3]):
                    continue
                baseline = demand_levels(models, context, day, hours, prep, c_hours, tail, 0, bundle)
                raw, prices, orders = select_prices(models, baseline, grids, offered, costs, refunds, amount)
                carry = carry_value(models, orders, prices, costs, refunds, amount, c_hours, end - day)
                contenders = [(raw + carry - maker_cost, 0, baseline)]
                for spend, signal in exposure_grid[1:]:
                    if spend + maker_cost > budget // 100:
                        continue
                    levels = [level + signal * model[MEDIA] for level, model in zip(baseline, models)]
                    value, units = quote_value(models, levels, prices, offered, costs, refunds, amount)
                    value += carry_value(models, units, prices, costs, refunds, amount, c_hours, end - day)
                    bonus = 0.0
                    if day in (3, 9) and paid_days < 3 and 850 <= spend <= 2000:
                        bonus = min(0.34 * spend, 470)
                    contenders.append((value - maker_cost - paid_risk * spend + bonus, spend, levels))
                score, media, levels = max(contenders, key=lambda option: option[0])
                if media:
                    value, prices, orders = select_prices(models, levels, grids, offered, costs, refunds, amount)
                    score = value - maker_cost - paid_risk * media
                    score += carry_value(models, orders, prices, costs, refunds, amount, c_hours, end - day)
                variants.append((score, prices, media, bundle, amount, levels))
            best = max(variants, key=lambda option: option[0])
            if day in (3, 5, 9, 13, 18) and len(variants) == 2:
                counts = [sum(record['bundle'] == variant[3] for record in _history) for variant in variants]
                alternate = variants[0 if counts[0] <= counts[1] else 1]
                experiment = (0.155, 0.102, 0.062, 0.035)[min(3, min(counts))]
                if (min(counts) < 4 and stock[3] >= max(30, 0.45 * stock[0]) and
                        alternate[0] >= best[0] - max(320, experiment * max(0, best[0]))):
                    best = alternate
            options[live, content] = best
    return options, quote


PRICE_EXPERIMENTS = {
    2: (1, -1, -1, 1), 4: (-1, 1, 1, -1), 6: (1, 1, -1, -1),
    8: (-1, -1, 1, 1), 10: (1, -1, 1, -1), 12: (-1, 1, -1, 1),
    15: (1, 1, 1, -1), 17: (-1, -1, -1, 1),
}


def sample_prices(day, prices, context, models, levels, stock, costs, refunds, attach):
    direction = PRICE_EXPERIMENTS.get(day)
    if direction is None:
        return prices
    base_value, _ = quote_value(models, levels, prices, stock, costs, refunds, attach)
    if base_value < 3000:
        return prices
    demand = item_units(order_forecast(models, levels, prices, attach), attach)
    sample = list(prices)
    for i, price in enumerate(prices):
        if stock[i] < 1.5 * demand[i] + 4:
            continue
        rate = 0.092 if i < 2 else 0.10
        proposal = max(1, round(price * (1 + rate * direction[i])))
        if context['offer']:
            proposal = min(proposal, context['offer'][i])
        sample[i] = proposal
    value, _ = quote_value(models, levels, sample, stock, costs, refunds, attach)
    if value >= 0.951 * base_value:
        return sample
    return prices


def choose_announcement(observation, sessions, contexts, schedule, capacities, models,
                        prices, refunds, attach, bundle, tail):
    day, end = observation['round'], observation['rounds']
    nearby = sorted(date for date in sessions if day < date <= day + 7)
    if day >= end or len(nearby) >= 4:
        return 0
    if nearby and _history and _history[-1].get('announced', 0) > day and len(nearby) >= 2:
        return 0
    candidates = []
    for date in range(day + 1, min(end, day + 6) + 1):
        if date in sessions or date not in schedule:
            continue
        live, prepared, content = schedule[date]
        if live < 4:
            continue
        week = (date - 1) // 7
        earlier = sum(record['scheduled'] for record in _history[-6:] if (record['day'] - 1) // 7 == week)
        previous = sum((other - 1) // 7 == week for other in sessions if other >= day)
        if earlier + previous >= 5:
            continue
        context = contexts[date]
        prices_now = effective_prices(context, prices)
        levels = demand_levels(models, context, day, live, prepared, content, 0.40, 0, bundle)
        value, orders = quote_value(models, levels, prices_now, capacities[date], COST, refunds, attach)
        raw = order_forecast(models, levels, prices_now, attach)
        availability = sum(orders) / max(1, sum(raw))
        if value < 1800 or availability < 0.46:
            continue
        lag = date - day
        gap = min((abs(date - queued) for queued in nearby), default=4)
        timing = (0.0, 0.70, 0.95, 1.04, 1.04, 0.98, 0.86)[lag]
        pressure = 1 - 0.074 * context['rivals']
        spacing = 0.67 if gap == 1 else 1.0
        score = value * availability ** 0.45 * timing * pressure * spacing
        candidates.append((score, -abs(lag - 3), date))
    return max(candidates)[2] if candidates else 0


def announce_cap(observation, date, contexts, capacities, models, prices, refunds, attach,
                 bundle, costs, needs, buy, rush):
    day = observation['round']
    lag = date - day
    if day < 2:
        return None
    context = contexts[date]
    levels = demand_levels(models, context, day, 5, 4, 1.5, 0.60, 950, bundle)
    demand = item_units(order_forecast(models, levels, prices, attach), attach)
    recent = _history[-8:]
    regular_date = day + max(1, observation['lead_days'])
    rush_date = day + (2 if day % 2 == 0 else 3)
    inbound = observation['inbound']
    caps = [round(reference * 3.36) for reference in REFERENCE]
    eligible = 0
    for i, price in enumerate(prices):
        units = max(1.0, demand[i], needs[date][i])
        requested = sum(record['buy'][i] for record in recent)
        confirmed = sum(record['confirmed'][i] for record in recent)
        fill = clip((confirmed + 32) / (requested + 35), 0.32, 0.93)
        capacity = observation['stock'][i]
        for date_before in range(day, date):
            offset = date_before - day
            capacity = max(0.0, capacity - 0.98 * needs[date_before][i])
            capacity += inbound[offset][i]
            if date_before + 1 == regular_date:
                capacity += buy[i] * fill * 0.82
            if date_before + 1 == rush_date:
                capacity += rush[i] * 0.90
        tight = costs[i] > 1.085 * COST[i]
        supply_available = observation['supplier'][i] * fill >= 0.72 * units
        recently_sold_out = sum(record['sellout'][i] for record in recent[-4:]) >= 2
        if tight or recently_sold_out:
            continue
        if supply_available:
            capacity = max(capacity, min(capacities[date][i], max(1.14 * units, capacity + 0.40 * units)))
        else:
            after = sum(needs[d][i] for d in range(date, min(date + 3, observation['rounds']) + 1))
            later = sum(row[i] for row in inbound[lag:lag + 3])
            if capacity + later < 1.10 * after:
                continue
        if capacity < 1.14 * units + 2:
            continue
        adjustment = 0.018 + 0.012 * max(0, lag - 3)
        if capacity >= 1.85 * units and lag <= 4:
            adjustment = -0.013
        ceiling = max(1, round(price * (1 + adjustment)))
        if ceiling > 1.14 * context['peers'][i]:
            continue
        caps[i] = ceiling
        eligible += 1
    return caps if eligible >= 4 else None


def decide(observation):
    global _pending
    day, end = observation['round'], observation['rounds']
    observe_previous(observation)
    observation = dict(observation, inbound=projected_arrivals(observation))
    models, refunds, attach = fit_demand(day), return_rates(day), attachment_rate()
    tail = content_tail(day)
    stock = observation['stock']
    sessions = committed_sessions(observation)
    peers = peer_levels(observation)
    contexts = {date: day_context(observation, date, peers) for date in range(day, end + 1)}
    context = contexts[day]
    reference, usual_attach, usual_bundle = reference_offer(models, context, refunds, attach, day)
    preliminary = forecast_units(models, context, day, reference, usual_attach, usual_bundle,
                                 4.0, min(5, observation['prepared_hours']), 1.4, tail)
    normal = dict(context, weekend=False, weather=0.0, bookings=(0, 0, 0, 0), offer=None)
    past_media = [r['effective_media'] for r in _history[-7:]]
    usual_media = 0.70 * sum(past_media) / max(1, len(past_media))
    usual_units = forecast_units(models, normal, day, reference, usual_attach, usual_bundle,
                                 3.7, 2.8, 1.45, 0.80, usual_media)
    costs = inventory_costs(observation, models, reference, usual_attach, refunds, usual_units)
    reserve = liquidity_reserve(observation, sum(preliminary))
    budget = max(0, observation['cash_fen'] - reserve)
    options, quote = opening_choices(observation, context, models, costs, refunds, attach, tail, budget)
    week_end = min(end, day + (7 - day % 7) % 7)
    plan_end = min(end, max(week_end, day + 6))
    short_contexts = {date: contexts[date] for date in range(day, plan_end + 1)}
    capacities = scheduled_capacity(observation, short_contexts, models, reference, usual_attach,
                                    usual_bundle, tail, sessions)
    rule = staff_rules(day)
    can_make_content = budget >= 100 * CONTENT_COST
    schedule, remainder_prep = weekly_schedule(
        day, week_end, day, end, observation['crew_hours'], observation['prepared_hours'], rule,
        contexts, sessions, capacities, models, reference, usual_attach, usual_bundle, refunds, tail,
        {key: value[0] for key, value in options.items()}, can_make_content,
    )
    if week_end < plan_end:
        following, _ = weekly_schedule(week_end + 1, min(end, week_end + 7), day, end, 40, remainder_prep,
                                      rule, contexts, sessions,
                                      scheduled_capacity(observation,
                                                         {d: contexts[d] for d in range(day, min(end, week_end + 7) + 1)},
                                                         models, reference, usual_attach, usual_bundle, tail, sessions),
                                      models, reference, usual_attach, usual_bundle, refunds, tail)
        schedule.update(following)
    hours, _, content_hours = schedule[day]
    live, content = hours > 0, content_hours > 0
    _, prices, media, bundle, current_attach, levels = options[live, content]
    available = offer_availability(context, stock, refunds, current_attach)
    prices = sample_prices(day, prices, context, models, levels, available, costs, refunds, current_attach)
    today_demand = order_forecast(models, levels, prices, current_attach)
    today_units = item_units(fulfill(today_demand, available, current_attach), current_attach)
    needs = future_needs(observation, contexts, models, schedule, reference, usual_attach, usual_bundle,
                         today_units, tail, content_hours, media / quote, refunds)
    spending = 100 * (media + (CONTENT_COST if content else 0))
    buy, rush = procure(observation, needs, reference, refunds, usual_attach, max(0, budget - spending))
    action = {'prices': prices, 'live': live, 'content': content, 'bundle': bundle}
    hold = [total - offered for total, offered in zip(stock, available)]
    if any(hold):
        action['reserve'] = hold
    if any(buy):
        action['buy'] = buy
    if any(rush):
        action['rush'] = rush
    if media:
        action['media'] = media
    date = choose_announcement(observation, sessions, contexts, schedule, capacities, models,
                               reference, refunds, usual_attach, usual_bundle, tail)
    if date:
        action['announce'] = date
        caps = announce_cap(observation, date, contexts, capacities, models, reference,
                            refunds, usual_attach, usual_bundle, costs, needs, buy, rush)
        if caps:
            action['offer_prices'] = caps
    _pending = dict(context, prices=prices, bundle=bundle, tail=tail, media=media,
                    effective_media=media / quote, stock=list(available), lead=observation['lead_days'],
                    crew=observation['crew_hours'], prep=observation['prepared_hours'],
                    buy=buy, announced=date, scheduled=day in sessions,
                    supplier=list(observation['supplier']), expedited=list(observation['expedited']))
    return action
