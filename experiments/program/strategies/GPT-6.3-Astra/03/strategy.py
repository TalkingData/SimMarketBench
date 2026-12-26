"""Daily media procurement and storefront decisions for the headphone launch."""

from math import ceil, exp, log1p, sqrt


CHANNELS = ('review', 'video', 'search')
SEGMENTS = ('run', 'commute', 'gym')
LAG = (
    (.300, .183, .125, .095, .076, .063, .052, .043, .035, .028),
    (.510, .235, .125, .080, .050),
    (.860, .140),
)
REPEAT = (.36, .23, .37)
VISIT_RATE = (.16, .085, .25)
GROSS_RATE = (15.5, 8.3, 7.5)  # incremental gross orders per 1,000 effective touches
RATE_SD = (11.0, 6.5, 7.5)
DAYS = {}


def clamp(value, low, high):
    return max(low, min(high, value))


def opening(obs, day):
    market = obs['market']
    panel = market.get('purchase_panel', {})
    raw = {}
    for channel in CHANNELS:
        raw[channel] = {}
        for segment in SEGMENTS:
            sample = panel.get(channel, {}).get(segment, {})
            n = sample.get('sample', 0)
            raw[channel][segment] = (
                (sample.get('receptive', 0) + 3.0) / (n + 6.0),
                (sample.get('price_comparers', 0) + 3.0) / (n + 6.0),
            )

    smoothed = {}
    for channel in CHANNELS:
        smoothed[channel] = {}
        for segment in SEGMENTS:
            receptive, comparers = raw[channel][segment]
            weight = 1.0
            for lag, w in ((1, .32), (2, .16), (3, .08)):
                prior = DAYS.get(day - lag)
                if prior:
                    r, p = prior['frame']['panel'][channel][segment]
                    weight += w
                    receptive += w * r
                    comparers += w * p
            smoothed[channel][segment] = (receptive / weight, comparers / weight)

    demand = {}
    median_prices = {}
    price_pressure = 0.0
    for segment in SEGMENTS:
        sub = market.get('substitutes', {}).get(segment, {})
        heat = clamp(market.get('segment_heat', {}).get(segment, 100) / 100, .32, 2.5)
        price = sub.get('median_price_yuan', 699)
        median_prices[segment] = price
        fit = clamp(sub.get('fit_index', 100) / 100, .30, 1.90)
        supply = clamp(sub.get('availability_index', 100) / 100, .00, 2.10)
        strength = fit ** .65 * supply ** .55
        gap = clamp((699 - price) / 200, -.8, 1.6)
        price_comparers = sum(smoothed[c][segment][1] for c in CHANNELS) / 3
        if price and strength:
            competition = exp(-.22 * gap * strength - .24 * (strength - 1))
            price_pressure += (.86 + .39 * price_comparers + .24 * gap) * heat
        else:
            competition = 1.20
            price_pressure += .77 * heat
        demand[segment] = heat ** .82 * clamp(competition, .57, 1.34)
    heat_sum = sum(clamp(market.get('segment_heat', {}).get(s, 100) / 100, .32, 2.5) for s in SEGMENTS)

    category = obs.get('category_cycle') or {}
    index = clamp(category.get('index', 100) / 100, .55, 1.65)
    gap = max(0, day - category.get('window_end', day))
    cycle = index ** (.50 * exp(-gap / 15))
    festival = bool(market.get('festival'))
    deals = tuple(market.get('announced_deal_days', ()))
    natural_scale = clamp(sum(demand.values()) / 3 * cycle, .32, 2.25)
    buy_scale = clamp(natural_scale ** .44 * (1.06 if festival else 1.0), .63, 1.50)
    prices = {}
    quality = {}
    for channel in CHANNELS:
        media = market.get('media', {}).get(channel, {})
        prices[channel] = (
            max(1, media.get('quote_fen_per_touch', 1)),
            max(0, media.get('available_touches', 0)),
            media.get('industry_pressure_index', 100),
        )
        local = {}
        for segment in SEGMENTS:
            receptive, comparers = smoothed[channel][segment]
            local[segment] = (receptive / .50) ** .91 * demand[segment] ** .48 * (1.0 - .23 * (comparers - .48))
        average = sum(local.values()) / 3
        quality[channel] = {s: clamp(.72 * local[s] + .28 * average, .25, 1.95) for s in SEGMENTS}

    inbound = obs.get('inbound', ())
    stock = max(0, obs.get('stock_units', 0) + sum(a['units'] for a in inbound if a['day'] <= day))
    inbound = tuple((a['day'], a['units']) for a in inbound if a['day'] > day)
    return {
        'day': day, 'panel': raw, 'prices': prices, 'quality': quality,
        'natural_scale': natural_scale, 'buy_scale': buy_scale, 'festival': festival,
        'deals': deals, 'price_pressure': clamp(price_pressure / heat_sum, .70, 1.48),
        'segment_demand': demand, 'median_prices': median_prices,
        'stock': stock, 'inbound': inbound,
    }


def remember_receipt(entry, receipt):
    action = entry['action']
    by_channel = receipt.get('by_channel', {})
    signals = []
    for i, channel in enumerate(CHANNELS):
        row = by_channel.get(channel, {})
        focus = row.get('focus') or action.get('channel_focus', {}).get(channel) or action.get('focus', 'run')
        touches = max(0, row.get('touches', 0))
        first = clamp(row.get('first_touches', touches), 0, touches)
        effective = first + REPEAT[i] * (touches - first)
        quality = entry['frame']['quality'][channel].get(focus, 1.0)
        normal_visits = VISIT_RATE[i] * quality
        visits = row.get('detail_visits', effective * normal_visits)
        visit_ratio = (visits + 420 * normal_visits) / ((effective + 420) * normal_visits)
        visit_factor = clamp(visit_ratio ** .37, .53, 1.48)
        signals.append({
            'focus': focus, 'first': first, 'touches': touches,
            'effective': effective, 'quality': visit_factor,
            'dose': effective * quality * visit_factor / 1000,
            'spend': row.get('spend_fen', 0), 'claims': row.get('attributed_orders', 0),
            'authorized': row.get('authorized_fen', action.get('spend_fen', {}).get(channel, 0)),
            'bid': row.get('max_touch_bid_fen', action.get('max_touch_bid_fen', {}).get(channel)),
        })
    entry['receipt'] = receipt
    entry['signals'] = signals


def organic_features(frame, day=None, festival=None):
    day = frame['day'] if day is None else day
    festival = frame['festival'] if festival is None else festival
    scale = frame['natural_scale']
    return [scale, scale * (day - 1) / 27, scale * exp(-(day - 1) / 3.5), scale * festival]


def media_features(day, buy_scale):
    features = []
    for i, kernel in enumerate(LAG):
        values = []
        for lag, weight in enumerate(kernel):
            record = DAYS.get(day - lag, {})
            data = record.get('signals')
            values.append(weight * data[i]['dose'] * buy_scale if data else 0.0)
        features.extend((values[0], sum(values[1:])))
    return features


def offer_features(frame, page, coupon):
    discount = log1p(coupon / 130) / log1p(40 / 130)
    discount *= frame['price_pressure'] * (1.08 if frame['festival'] else 1.0)
    return [page == 'proof', page == 'deal', page == 'basic', discount]


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def offer_multiplier(params, features, durable=False):
    lift = dot(params[10:], features)
    lift += .016 * features[1] * features[3]
    if durable:
        lift -= .23 * max(0.0, (params[13] + .016 * features[1]) * features[3])
    return exp(clamp(lift, -.55, .80))


def study_evidence(studies):
    effects = [1.0, 1.0, 1.0]
    for study in studies:
        channel = study.get('channel')
        if channel not in CHANNELS:
            continue
        i = CHANNELS.index(channel)
        n1, n0 = study['treatment_n'], study['control_n']
        if min(n1, n0) < 30:
            continue
        r1 = (study['treatment_kept'] + 1) / (n1 + 2)
        r0 = (study['control_kept'] + 1) / (n0 + 2)
        se = sqrt(r1 * (1 - r1) / (n1 + 2) + r0 * (1 - r0) / (n0 + 2))
        dose = 0.0
        for day in range(study['start_day'], study['end_day'] + 1):
            signals = DAYS.get(day, {}).get('signals')
            if signals:
                signal = signals[i]
                affinity = 1.0 if signal['focus'] == study.get('focus') else .33
                fraction = sum(LAG[i][:study['end_day'] - day + 1])
                dose += signal['effective'] * affinity * fraction
        strength = min(1.0, dose / 5200) * min(1.0, sqrt((n1 + n0) / 2400))
        z = (r1 - r0) / max(.0001, se)
        effects[i] *= clamp(1 + strength * (.17 * z - .065), .53, 1.43)
    return [clamp(e, .48, 1.53) for e in effects]


def fit_inputs(day, trials):
    rows = []
    claim_count = [0.0, 0.0, 0.0]
    claim_dose = [0.0, 0.0, 0.0]
    for d, entry in DAYS.items():
        receipt = entry.get('receipt')
        if receipt is None or d >= day:
            continue
        frame = entry['frame']
        action = entry['action']
        media = media_features(d, frame['buy_scale'])
        age = day - d - 1
        weight = .969 ** age
        for i in range(3):
            claim_count[i] += weight * entry['signals'][i]['claims']
            claim_dose[i] += weight * sum(media[2 * i:2 * i + 2])
        count = receipt.get('orders')
        if count is None or frame['stock'] < 5 or count >= .985 * frame['stock']:
            continue
        offer = offer_features(frame, action.get('landing', 'basic'), receipt.get('coupon_yuan', action.get('coupon_yuan', 0)))
        sd = 6.5 + .83 * sqrt(count + 12) + .024 * min(850, count)
        rows.append((organic_features(frame) + media, offer, count, weight, sd))

    mean = [180., -29., 15., 25.]
    deviations = [170., 74., 39., 62.]
    for i, rate in enumerate(GROSS_RATE):
        share = (.43, .37, .17)[i]
        inferred = (claim_count[i] * share + 9 * rate) / (claim_dose[i] + 9)
        soft = clamp(inferred, rate * .39, rate * 1.35)
        blended = (.63 * rate + .37 * soft) * trials[i]
        mean.extend((blended, blended))
        deviations.extend((RATE_SD[i], RATE_SD[i]))
    mean.extend((.027, -.035, -.026, .123))
    deviations.extend((.10, .105, .085, .157))
    return rows, mean, deviations, claim_dose


def cholesky(matrix):
    size = len(matrix)
    factor = [[0.0] * size for _ in range(size)]
    for i in range(size):
        for j in range(i + 1):
            value = matrix[i][j] - sum(factor[i][k] * factor[j][k] for k in range(j))
            factor[i][j] = sqrt(max(value, 1e-14)) if i == j else value / factor[j][j]
    return factor


def solve(factor, rhs):
    size = len(rhs)
    intermediate = [0.0] * size
    out = [0.0] * size
    for i in range(size):
        intermediate[i] = (rhs[i] - dot(factor[i], intermediate)) / factor[i][i]
    for i in range(size - 1, -1, -1):
        out[i] = (intermediate[i] - sum(factor[j][i] * out[j] for j in range(i + 1, size))) / factor[i][i]
    return out


def fit_demand(day, trial_factors):
    rows, mean, deviations, support = fit_inputs(day, trial_factors)
    size = len(mean)
    lower = [0., -450., -100., -240.] + [0.] * 6 + [-.35, -.40, -.30, -.13]
    upper = [3000., 600., 300., 450.] + [95.] * 6 + [.35, .36, .29, .48]
    params = mean[:]
    for _ in range(3):
        matrix = [[0.0] * size for _ in range(size)]
        rhs = []
        for i in range(size):
            precision = deviations[i] ** -2
            matrix[i][i] = precision
            rhs.append(precision * mean[i])
        for i in range(3):
            a = 4 + 2 * i
            precision = (.48 * GROSS_RATE[i] + 2.5) ** -2
            matrix[a][a] += precision
            matrix[a + 1][a + 1] += precision
            matrix[a][a + 1] -= precision
            matrix[a + 1][a] -= precision
        for features, offer, count, weight, sd in rows:
            raw = max(3.0, dot(params, features))
            mult = offer_multiplier(params, offer)
            predicted = raw * mult
            slope = [x * mult for x in features] + [x * predicted for x in offer]
            residual = count - predicted
            weight *= min(1.0, 2.5 * sd / max(1.0, abs(residual))) / (sd * sd)
            response = residual + dot(slope, params)
            for i, x in enumerate(slope):
                if not x:
                    continue
                wx = weight * x
                rhs[i] += wx * response
                for j in range(i + 1):
                    matrix[i][j] += wx * slope[j]
        for i in range(size):
            for j in range(i):
                matrix[j][i] = matrix[i][j]
        factor = cholesky(matrix)
        unconstrained = solve(factor, rhs)
        params = [clamp(x, a, b) for x, a, b in zip(unconstrained, lower, upper)]
        if params != unconstrained:
            for _ in range(13):
                for i in range(size):
                    residual = rhs[i] - dot(matrix[i], params)
                    params[i] = clamp(params[i] + residual / matrix[i][i], lower[i], upper[i])

    uncertainty = []
    for i, kernel in enumerate(LAG):
        blend = [0.0] * size
        blend[4 + 2 * i] = kernel[0]
        blend[5 + 2 * i] = 1 - kernel[0]
        uncertainty.append(sqrt(max(0.0, dot(blend, solve(factor, blend)))))
    price_direction = [0.0] * (size - 1) + [1.0]
    price_uncertainty = sqrt(max(0.0, solve(factor, price_direction)[-1]))
    return params, uncertainty, support, price_uncertainty


def retention_features(page, coupon):
    return [1.0, page == 'proof', page == 'deal', page == 'basic', coupon / 65]


def fit_retention(day):
    prior = [.866, -.009, -.021, -.012, -.006]
    deviation = [.077, .030, .038, .035, .026]
    precision = [x ** -2 for x in deviation]
    system = [[0.0] * len(prior) for _ in prior]
    rhs = [p * x for p, x in zip(precision, prior)]
    for i, p in enumerate(precision):
        system[i][i] = p
    for settled, entry in DAYS.items():
        receipt = entry.get('receipt')
        cohort = DAYS.get(settled - 5)
        if not receipt or not cohort or settled >= day:
            continue
        kept = receipt.get('kept_new', 0)
        n = kept + receipt.get('returns', 0)
        if n <= 0:
            continue
        action = cohort['action']
        page = action.get('landing', 'basic')
        coupon = cohort.get('receipt', {}).get('coupon_yuan', action.get('coupon_yuan', 0))
        f = retention_features(page, coupon)
        weight = n / (1 + n / 420) * .977 ** (day - settled - 1) / .115
        for i, x in enumerate(f):
            rhs[i] += weight * x * kept / n
            for j, y in enumerate(f):
                system[i][j] += weight * x * y
    return solve(cholesky(system), rhs)


def order_margin(retention, page, coupon):
    kept_fraction = clamp(dot(retention, retention_features(page, coupon)), .40, .989)
    return kept_fraction * (.95 * (699 - coupon) + 18) - 330


def offer_value(frame, params, retention, page, coupon, shadow, reference_margin):
    features = offer_features(frame, page, coupon)
    gross = offer_multiplier(params, features)
    durable = offer_multiplier(params, features, durable=True)
    margin = order_margin(retention, page, coupon)
    contribution = gross * margin - (gross - durable) * reference_margin - durable * shadow
    return gross, durable, margin, contribution


def sales_outlook(frame, params, retention):
    day = frame['day']
    nearby = [e['frame']['natural_scale'] for d, e in DAYS.items() if day - 7 <= d < day]
    anchor = .28 + .72 * (sum(nearby) / len(nearby) if nearby else frame['natural_scale'])
    normal_page = max(('fit', 'proof', 'deal'), key=lambda p: order_margin(retention, p, 0) * offer_multiplier(params, offer_features(frame, p, 0)))
    normal_margin = max(0.0, order_margin(retention, normal_page, 0))
    forecasts = []
    for d in range(day, 36):
        offset = d - day
        scale = anchor + (frame['natural_scale'] - anchor) * exp(-offset / 6)
        buy_scale = 1 + (frame['buy_scale'] - 1) * exp(-offset / 6)
        festival = frame['festival'] if not offset else any(t <= d < t + 3 for t in frame['deals'])
        if offset and festival:
            buy_scale = min(1.52, buy_scale * 1.05)
        f = organic_features(frame, d, festival)
        organic = clamp(dot(params, f) * scale / frame['natural_scale'], 2.0, 3500.0)
        pending = dot(params[4:10], media_features(d, buy_scale))
        page = normal_page if d <= 28 else 'basic'
        mult = offer_multiplier(params, offer_features(frame, page, 0))
        forecasts.append({'day': d, 'raw': organic + pending, 'buy_scale': buy_scale,
                          'base': (organic + pending) * mult, 'mult': mult,
                          'margin': order_margin(retention, page, 0)})

    arrivals = {}
    for d, units in frame['inbound']:
        if d <= 35:
            arrivals[d] = arrivals.get(d, 0) + units
    supply = frame['stock'] + sum(arrivals.values())
    available = frame['stock']
    expected_sales = 0.0
    for row in forecasts:
        available += arrivals.get(row['day'], 0)
        row['available'] = available
        row['fulfill'] = clamp(available / max(1., row['base']), 0.0, 1.0)
        sold = min(available, row['base'])
        available -= sold
        expected_sales += sold
    total_base = sum(row['base'] for row in forecasts)
    expected_use = expected_sales + .27 * (total_base - expected_sales)
    global_pressure = clamp((expected_use / max(1, supply) - .75) / .29, 0.0, 1.06) ** 1.20

    start = 0
    for end in range(1, len(forecasts) + 1):
        if end < len(forecasts) and forecasts[end]['day'] not in arrivals:
            continue
        period = forecasts[start:end]
        period_use = sum(row['base'] for row in period)
        period_supply = period[0]['available']
        local_pressure = clamp((period_use / max(1, period_supply) - .81) / .235, 0.0, 1.07)
        for row in period:
            row['shadow'] = normal_margin * max(global_pressure, local_pressure)
        start = end
    return forecasts, normal_margin


def procurement_history(frame, index):
    channel = CHANNELS[index]
    day = frame['day']
    quote, supply, pressure = frame['prices'][channel]
    auction = clamp((pressure - 100) * .00145, -.16, .21)
    price_sum, price_weight = 0.0, 1.05
    supply_sum, supply_weight = 1.04, 1.15
    prices = []
    audience = []
    recent_misses = []
    for d, entry in DAYS.items():
        signals = entry.get('signals')
        if not signals or d >= day:
            continue
        signal = signals[index]
        touches = signal['touches']
        old_quote, old_supply, old_pressure = entry['frame']['prices'][channel]
        old_auction = clamp((old_pressure - 100) * .00145, -.16, .21)
        age = day - d - 1
        if touches > 0 and signal['spend'] > 0:
            value = clamp(log1p(signal['spend'] / (touches * old_quote) - 1) - old_auction, -.66, .77)
            weight = .84 ** age * touches / (touches + 200)
            price_sum += weight * value
            price_weight += weight
            prices.append((value, weight))
            if old_supply > 0 and signal['spend'] < .94 * signal['authorized']:
                w = .87 ** age * min(1., old_supply / 500)
                supply_sum += w * clamp(touches / old_supply, .48, 1.42)
                supply_weight += w
        elif old_supply >= 60 and signal['bid'] and signal['authorized'] >= old_quote * 22 and entry['balance'] >= signal['authorized']:
            bound = clamp(log1p(signal['bid'] / old_quote - 1) - old_auction, -.66, .60)
            recent_misses.append((bound, .67 ** age))
        if touches:
            audience.append((age, signal, old_supply))

    level = price_sum / price_weight
    dispersion = sqrt((.017 + sum(w * (x - level) ** 2 for x, w in prices)) / price_weight)
    missed = sum(w * max(0., b + .042 - level) for b, w in recent_misses) / (1.15 + sum(w for _, w in recent_misses))
    price = max(1., quote * exp(auction + level + missed))
    risk_buffer = clamp(.077 + 1.23 * dispersion + .74 * missed, .105, .36)
    limit = max(0, int(supply * clamp(supply_sum / supply_weight, .62, 1.25)))
    return price, risk_buffer, limit, audience


def audience_response(frame, index, focus, audience):
    channel = CHANNELS[index]
    cumulative = sum(r['touches'] * (1.0 if r['focus'] == focus else .45) for _, r, _ in audience)
    fresh_prior = clamp(1.014 - .53 * cumulative / (cumulative + 39000), .48, 1.02)
    fresh_sum, fresh_weight = 1.30 * fresh_prior, 1.30
    visits_sum, visits_weight = 1.50, 1.50
    for age, signal, supply in audience:
        n = signal['touches']
        affinity = 1.0 if signal['focus'] == focus else .36
        w = .84 ** age * affinity * n / (n + 470)
        saturation = max(760., .83 * supply)
        normal = clamp(signal['first'] / n * (1 + n / saturation) ** .245, .02, 1.19)
        fresh_sum += w * normal
        fresh_weight += w
        visits_sum += w * signal['quality']
        visits_weight += w
    quality = frame['quality'][channel][focus] * visits_sum / visits_weight
    saturation = max(760., .83 * frame['prices'][channel][1])
    return quality, fresh_sum / fresh_weight, saturation


def effective_touches(touches, index, response):
    quality, fresh, scale = response
    first_fraction = clamp(fresh / (1 + touches / scale) ** .245, .015, 1.0)
    return touches * quality * (REPEAT[index] + (1 - REPEAT[index]) * first_fraction)


def media_values(frame, params, uncertainty, retention, outlook, reference_margin, page, coupon):
    values = []
    for i, kernel in enumerate(LAG):
        gain, model_scale = 0.0, 0.0
        for offset, weight in enumerate(kernel):
            if offset >= len(outlook):
                break
            future = outlook[offset]
            if offset == 0:
                unit = offer_value(frame, params, retention, page, coupon, future['shadow'], reference_margin)[-1]
            else:
                unit = future['mult'] * (future['margin'] - future['shadow'])
            opportunity = max(0., unit) * weight * future['buy_scale'] * future['fulfill'] / 10
            rate = params[4 + 2 * i + (offset > 0)]
            gain += rate * opportunity
            model_scale += opportunity
        values.append((gain, uncertainty[i] * model_scale))
    return values


def media_options(frame, study_busy):
    options = []
    day = frame['day']
    active = {}
    if study_busy:
        for d in range(max(1, day - 5), day):
            action = DAYS.get(d, {}).get('action', {})
            channel = action.get('study')
            if channel in CHANNELS:
                active[channel] = action['channel_focus'][channel]

    for i, channel in enumerate(CHANNELS):
        price, buffer, limit, audience = procurement_history(frame, i)
        exposure = clamp(.46 * limit, 1., 4700.)
        responses = {s: audience_response(frame, i, s, audience) for s in SEGMENTS}
        focus = max(SEGMENTS, key=lambda s: effective_touches(exposure, i, responses[s]) * (1.075 if s == active.get(channel) else 1.0))
        options.append({
            'price': price, 'cost': price * (1 + .30 * buffer), 'buffer': buffer,
            'limit': limit, 'focus': focus, 'response': responses[focus],
        })
    return options


def adjusted_gains(values, day):
    caution = .105 if day <= 4 else .205 if day <= 11 else .245
    return [max(0.0, gain - caution * uncertainty) for gain, uncertainty in values]


def spending_hurdle(frame, options, gains, pace, days_left):
    floor = 1.018 + .029 * min(1., (days_left - 1) / 10)
    day = frame['day']
    if days_left == 1 or day <= 2:
        return floor
    opportunities = []
    total_weight = 0.0
    for age in range(min(day, 9)):
        old = DAYS.get(day - age, {}).get('frame') if age else frame
        if not old:
            continue
        weight = .82 ** age
        total_weight += weight
        for i, channel in enumerate(CHANNELS):
            option = options[i]
            if gains[i] == 0:
                continue
            quote, capacity, pressure = old['prices'][channel]
            market_quote, market_capacity, market_pressure = frame['prices'][channel]
            if capacity <= 0:
                continue
            fit = max(old['quality'][channel].values()) / max(frame['quality'][channel].values())
            tendency = (old['buy_scale'] / frame['buy_scale']) ** .40
            adjusted_price = option['cost'] * quote / market_quote * exp(clamp((pressure - market_pressure) * .00135, -.35, .35))
            capacity = int(capacity * option['limit'] / market_capacity) if market_capacity else capacity
            if not capacity:
                continue
            quality, fresh, _ = option['response']
            response = (quality * fit, fresh, max(760., .83 * capacity))
            previous = 0.0
            for block in range(1, 7):
                volume = capacity * block / 6
                value = effective_touches(volume, i, response) * gains[i] * tendency
                expense = adjusted_price * capacity / 6
                ratio = (value - previous) / expense
                if ratio > floor:
                    opportunities.append((ratio, expense * weight))
                previous = value
    target = pace * total_weight * (1.09 if day <= 10 else 1.04)
    spent = 0.0
    for ratio, expense in sorted(opportunities, reverse=True):
        spent += expense
        if spent >= target:
            confidence = min(.85, (day - 1) / 7) * min(1., (days_left - 1) / 5)
            return floor + confidence * max(0., .975 * ratio - floor)
    return floor


def exploration(frame, options, values, support, pace, budget):
    day = frame['day']
    limits = [item['limit'] for item in options]
    floors = [0, 0, 0]
    surcharge = [0.0, 0.0, 0.0]
    if day == 1:
        ratios = [values[i][0] * effective_touches(150, i, item['response']) / (150 * item['cost']) if item['limit'] else 0.0 for i, item in enumerate(options)]
        best = max(range(3), key=ratios.__getitem__)
        limits = [min(n, int(.48 * pace / options[i]['cost'])) if i == best and ratios[i] > 2.72 else 0 for i, n in enumerate(limits)]
        return limits, floors, surcharge

    priority = {2: 0, 3: 1, 4: 2, 8: 0, 10: 1, 11: 2}.get(day)
    if priority is None or frame['stock'] < 60:
        return limits, floors, surcharge
    item = options[priority]
    gain, uncertainty = values[priority]
    plausible = (gain + .85 * uncertainty) * effective_touches(280, priority, item['response']) / (280 * item['cost'])
    early = day <= 4
    if plausible < (.87 if early else 1.12) or item['limit'] < 100:
        return limits, floors, surcharge
    if early:
        ceiling = min(pace * (.93, .89, .85)[priority], budget)
        limits = [min(n, int(ceiling / item['cost'])) if i == priority else 0 for i, n in enumerate(limits)]
    elif support[priority] > (7 if priority != 2 else 4):
        return limits, floors, surcharge
    fraction = (.62, .59, .53)[priority] if early else (.22, .22, .17)[priority]
    cap = min(pace * fraction, budget)
    floors[priority] = min(int(cap / item['cost']), int(limits[priority] * .83))
    return limits, floors, surcharge


def allocate(options, gains, limits, floors, surcharge, budget, hurdle):
    quantities = [0, 0, 0]
    spends = [0, 0, 0]
    effective = [0.0, 0.0, 0.0]
    costs = [item['cost'] for item in options]
    steps = [max(25, ceil(limit / 13)) for limit in limits]
    left = budget
    for i, n in enumerate(floors):
        n = min(n, int(left / costs[i]))
        quantities[i] = n
        spends[i] = ceil(n * costs[i])
        left -= spends[i]
        effective[i] = effective_touches(n, i, options[i]['response'])

    while left > 0:
        best = None
        best_ratio = hurdle
        for i, n in enumerate(quantities):
            stop = min(limits[i], n + steps[i], int((left + spends[i]) / costs[i]))
            if stop <= n:
                continue
            charge = ceil(stop * costs[i])
            exposure = effective_touches(stop, i, options[i]['response'])
            ratio = gains[i] * (exposure - effective[i]) / (charge - spends[i]) - surcharge[i]
            if ratio > best_ratio:
                best = (i, stop, charge, exposure)
                best_ratio = ratio
        if best is None:
            break
        i, n, charge, exposure = best
        left -= charge - spends[i]
        quantities[i], spends[i], effective[i] = n, charge, exposure
    benefit = dot(gains, effective) - hurdle * sum(spends)
    return benefit, quantities, spends


def offer_candidates(frame, params, price_uncertainty, outlook, reference_margin):
    day = frame['day']
    if day <= 4:
        return [('fit', 0)], None
    coupons = {0, 12, 24, 38, 53, 70, 88, 108}
    for price in frame['median_prices'].values():
        if 595 <= price < 695:
            coupons.add(699 - price)
    if params[13] > .24 and frame['price_pressure'] > .95:
        coupons.update((132, 158))
    probe = None
    enough_stock = outlook[0]['available'] > max(130, outlook[0]['base'] * 1.25)
    slack = outlook[0]['shadow'] < .55 * reference_margin
    if enough_stock:
        price_days = sum(1 for d, item in DAYS.items() if d < day and item['action'].get('coupon_yuan', 0))
        if day == 5:
            probe = ('proof', 0)
        if day in (6, 7, 8) and slack and not price_days and reference_margin > 95:
            prior = DAYS.get(day - 1, {}).get('action', {}).get('landing', 'fit')
            probe = (prior if prior in ('fit', 'proof') else 'fit', 40 if frame['price_pressure'] < 1.17 else 48)
        if day in (9, 10) and slack and price_days == 1 and price_uncertainty > .069 and params[13] > .119:
            prior = DAYS.get(day - 1, {}).get('action', {}).get('landing', 'fit')
            probe = (prior if prior in ('fit', 'proof') else 'fit', 52)
        if day == 11 and slack and price_days and params[13] > .175:
            prior_coupon = DAYS.get(day - 1, {}).get('action', {}).get('coupon_yuan', 0)
            probe = ('deal', clamp(prior_coupon, 35, 75))
        if day == 12 and not price_days and slack and price_uncertainty > .087 and frame['price_pressure'] > 1.08:
            probe = ('fit', 39)
    cases = {(page, coupon) for page in ('fit', 'proof', 'deal') for coupon in coupons}
    if probe:
        cases.add(probe)
    return sorted(cases, key=lambda pair: (pair[1], pair[0] != 'fit', pair[0] == 'deal')), probe


def choose_plan(frame, params, uncertainty, retention, support, price_uncertainty, outlook, reference_margin, remaining, rounds, study_busy):
    day = frame['day']
    today = outlook[0]
    days_left = rounds - day + 1
    pace = remaining / days_left
    options = media_options(frame, study_busy)
    budget_factor = .74 if day == 1 else 1.49 if day <= 8 else 1.73
    if days_left <= 4:
        budget_factor = 1.95
    budget = min(remaining, int(pace * budget_factor))
    anchor = media_values(frame, params, uncertainty, retention, outlook, reference_margin, 'fit', 0)
    hurdle = spending_hurdle(frame, options, adjusted_gains(anchor, day), pace, days_left)
    limits, floors, surcharge = exploration(frame, options, anchor, support, pace, budget)
    cases, probe = offer_candidates(frame, params, price_uncertainty, outlook, reference_margin)
    best, test = None, None
    page_exposures = {p: 0 for p in ('fit', 'proof', 'deal')}
    for entry in DAYS.values():
        old_page = entry['action'].get('landing')
        if old_page in page_exposures and entry.get('receipt', {}).get('orders', 0) > 15:
            page_exposures[old_page] += 1
    for page, coupon in cases:
        gross, _, _, value = offer_value(frame, params, retention, page, coupon, today['shadow'], reference_margin)
        base = min(today['available'], today['raw'] * gross)
        store_gain = 100 * base * value / gross
        if page != 'fit':
            page_penalty = (.020 if page == 'proof' else .027) / sqrt(1.0 + page_exposures[page] / 3)
            store_gain -= 100 * page_penalty * base * max(0., reference_margin - today['shadow'])
        if coupon:
            discount = offer_features(frame, page, coupon)[-1]
            store_gain -= .097 * price_uncertainty * discount * base * max(0., reference_margin - today['shadow']) * 100
        values = media_values(frame, params, uncertainty, retention, outlook, reference_margin, page, coupon)
        gains = adjusted_gains(values, day)
        benefit, quantities, spends = allocate(options, gains, limits, floors, surcharge, budget, hurdle)
        candidate = (store_gain + benefit, page, coupon, quantities, spends, gains)
        if best is None or candidate[0] > best[0]:
            best = candidate
        if (page, coupon) == probe:
            test = candidate
    if test is not None:
        learning_rate = .102 if probe[1] else .037
        learning_budget = clamp(today['raw'] * max(0., reference_margin - today['shadow']) * learning_rate * 100, 26000., 800000. if probe[1] else 300000.)
        if best[0] - test[0] <= learning_budget:
            best = test
    _, page, coupon, quantities, spends, gains = best
    bids = {}
    for i, channel in enumerate(CHANNELS):
        n = quantities[i]
        if n == 0:
            bids[channel] = 0
            continue
        item = options[i]
        last = min(n, max(20, n // 8))
        marginal = (effective_touches(n, i, item['response']) - effective_touches(n - last, i, item['response'])) / last
        economy = 1.045 * gains[i] * marginal / (1 + .56 * (hurdle - 1))
        buffer = item['price'] * exp(item['buffer'])
        if floors[i] >= .40 * n:
            economy = max(economy, item['price'] * exp(.92 * item['buffer']))
        bids[channel] = max(1, ceil(min(buffer, max(item['cost'], economy))))
    return page, coupon, quantities, spends, bids, options


def choose_study(observation, frame, quantities, spends, options, uncertainty):
    day = frame['day']
    studies = observation.get('studies', ())
    if observation.get('study_busy') or observation['remaining_fen'] - sum(spends) < 60000:
        return None
    if day < 4 or day > min(observation.get('rounds', 28) - 11, 16):
        return None
    if len(studies) >= 2 or (not studies and day > 7) or (studies and day < 12):
        return None
    tested = {entry['channel'] for entry in studies}
    best = None
    best_score = 0.0
    for i, channel in enumerate(CHANNELS):
        n = quantities[i]
        item = options[i]
        if channel in tested or n < max(460, .23 * item['limit']) or spends[i] < 120000:
            continue
        confirmed = sum(1 for d in range(max(1, day - 4), day)
                        if DAYS.get(d, {}).get('signals') and DAYS[d]['signals'][i]['touches'] >= .40 * n)
        if studies and confirmed < 2:
            continue
        score = min(1.35, n / 1800) * uncertainty[i] * (1 + .10 * confirmed) * (.88 if i == 0 else 1.0)
        if score > best_score:
            best, best_score = channel, score
    return best


def decide(observation):
    """Return the action for one opening observation."""
    day = observation.get('day', observation.get('round', 1))
    rounds = observation.get('rounds', 28)
    if not 1 <= day <= rounds:
        return {}
    entry = DAYS.get(day)
    if entry is not None:
        return entry['action']
    previous = DAYS.get(day - 1)
    if previous is not None and 'receipt' not in previous and observation.get('recent'):
        remember_receipt(previous, observation['recent'])
    frame = opening(observation, day)
    remaining = max(0, observation['remaining_fen'])
    action = {}
    if frame['stock'] > 0 or frame['inbound']:
        trial_factors = study_evidence(observation.get('studies', ()))
        params, uncertainty, support, price_uncertainty = fit_demand(day, trial_factors)
        retention = fit_retention(day)
        outlook, reference_margin = sales_outlook(frame, params, retention)
        page, coupon, quantities, spends, bids, options = choose_plan(
            frame, params, uncertainty, retention, support, price_uncertainty,
            outlook, reference_margin, remaining, rounds, observation.get('study_busy', False),
        )
        focus = {channel: options[i]['focus'] for i, channel in enumerate(CHANNELS)}
        primary = max(range(3), key=lambda i: spends[i])
        action = {'spend_fen': dict(zip(CHANNELS, spends)), 'focus': focus[CHANNELS[primary]],
                  'channel_focus': focus, 'landing': page, 'coupon_yuan': coupon,
                  'max_touch_bid_fen': bids}
        study = choose_study(observation, frame, quantities, spends, options, uncertainty)
        if study:
            action['study'] = study
    DAYS[day] = {'frame': frame, 'action': action, 'balance': remaining}
    return action
