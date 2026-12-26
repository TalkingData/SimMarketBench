"""Weekly cooperation policy for the county merchant program."""

from bisect import bisect_right
from math import ceil, exp, log, log1p, sqrt
from statistics import median


MARKET_SIZE = 300
HELP_CAPACITY = 14
LAST_TRADING_WEEK = 14
EMPTY_TERMS = (0, 0, 0)


def clip(value, low, high):
    return min(high, max(low, value))


def dot(coefficients, features):
    return sum(coef * value for coef, value in zip(coefficients, features) if value)


def probability(value):
    return 1.0 / (1.0 + exp(-clip(value, -28.0, 28.0)))


def regularized_fit(rows, prior, penalty):
    """Fit a small weighted least-squares model with a coefficient prior."""
    size = len(prior)
    gram = [[0.0] * size for _ in prior]
    rhs = [weight * mean for weight, mean in zip(penalty, prior)]
    for index, weight in enumerate(penalty):
        gram[index][index] = weight
    for features, target, weight in rows:
        if weight <= 0.0:
            continue
        terms = [(index, value) for index, value in enumerate(features) if value]
        for offset, (index, value) in enumerate(terms):
            weighted = value * weight
            rhs[index] += weighted * target
            line = gram[index]
            for other, other_value in terms[:offset + 1]:
                line[other] += weighted * other_value
    for index, line in enumerate(gram):
        for other in range(index + 1):
            product = sum(line[k] * gram[other][k] for k in range(other))
            if other == index:
                line[index] = sqrt(max(1e-12, line[index] - product))
            else:
                line[other] = (line[other] - product) / gram[other][other]
        rhs[index] = (rhs[index] - sum(line[k] * rhs[k] for k in range(index))) / line[index]
    for index in range(size - 1, -1, -1):
        rhs[index] = (rhs[index] - sum(gram[k][index] * rhs[k] for k in range(index + 1, size))) / gram[index][index]
    return rhs


def cell_key(row):
    return row['partner_id'], row['sector']


def cell_features(index):
    return tuple(1.0 if position == index else 0.0 for position in range(16))


class CountySector:
    def __init__(self, row, fallback_rate):
        active = row['recent_active']
        per_active = row['recent_orders'] / max(1, active)
        confidence = active / (active + 19.0) if row['recent_orders'] else 0.0
        self.key = row['county_id'], row['sector']
        self.rate = clip(confidence * per_active + (1.0 - confidence) * fallback_rate, 0.8, 50000.0)
        self.active_fraction = clip(0.88 + 0.108 * self.rate / (self.rate + 6.0), 0.88, 0.988)
        self.pool = {0: (row['recent_orders'], active, 0)}
        self.search = {}
        self.listed = 0
        self.existing = 0
        self.remaining = MARKET_SIZE
        self.existing_stock = 0.0
        self.stock_share = 0.0
        self.signal = 1.0
        self.scale = self.rate
        self.typical_orders = self.rate
        self.baseline = self.rate

    def update(self, row, receipts, cells, last, week):
        self.listed = sum(cell.listed for cell in cells)
        self.existing = sum(cell.existing for cell in cells)
        self.remaining = max(0, MARKET_SIZE - self.listed)
        self.search[week] = max(1, row['search_index'])
        if last:
            active = max(0, row['recent_active'] - sum(item.get('managed_active', 0) for item in receipts))
            orders = max(0, row['recent_orders'] - sum(item.get('managed_orders', 0) for item in receipts))
            self.pool[week - 1] = (orders, active, self.existing)
        lower = max(active + existing for _, active, existing in self.pool.values())
        stock = median(existing + active / self.active_fraction for _, active, existing in self.pool.values())
        self.existing_stock = min(MARKET_SIZE, max(lower, stock))
        self.stock_share = clip((self.existing_stock - self.existing) / max(1, self.remaining), 0.01, 0.99)


class Baseline:
    """Estimate organic demand and the incumbent volume transferred into service cases."""

    def __init__(self, groups, week):
        self.groups = {group.key: group for group in groups}
        self.indices = {group.key: index for index, group in enumerate(groups)}
        self.week = week
        number = len(groups)
        opening_search = median(next(iter(group.search.values())) for group in groups)
        self.references = {}
        rows = []
        for group in groups:
            key = group.key
            first_search = next(iter(group.search.values()))
            typical = median(group.search.values())
            weight = min(0.93, 0.45 + 0.065 * len(group.search))
            reference = (opening_search ** (1.0 - weight) * first_search ** (weight * 0.42)
                         * typical ** (weight * 0.58))
            self.references[key] = reference
            group.reference_orders, group.reference_rate = self.organic_reference(group, reference)
            initial = group.reference_orders
            initial_active = group.pool[0][1]
            if initial <= 0:
                continue
            for past, (orders, active, existing) in group.pool.items():
                if past == 0 or past not in group.search or active < 3 or orders <= 0:
                    continue
                fraction = clip(existing / max(1.0, group.existing_stock), 0.0, 0.985)
                remaining = 1.0 - fraction
                features = [clip(log(group.search[past] / reference), -1.35, 1.35), -fraction] + [0.0] * (2 * number + week - 1)
                index = self.indices[key]
                features[2 + index] = 1.0
                features[2 + number + index] = -fraction
                features[2 + 2 * number + past - 1] = 1.0
                target = log(orders / initial) - log(remaining)
                weight = (1.35 * min(1.0, (initial_active + 4.0) / 90.0) ** 0.5
                          * (0.29 + 0.71 * sqrt(remaining)) * min(1.0, active / 16.0))
                rows.append((features, target, weight))
        prior = (0.72, 0.60) + (0.0,) * (2 * number + week - 1)
        penalties = (4.8, 4.1) + (5.5,) * number + (4.6,) * number + (5.4,) * (week - 1)
        coefficients = prior
        for _ in range(3 if rows else 0):
            adjusted = []
            for features, target, weight in rows:
                error = abs(target - dot(coefficients, features))
                adjusted.append((features, target, weight * min(1.0, 0.18 / max(0.001, error))))
            coefficients = regularized_fit(adjusted, prior, penalties)
        self.search_slope = clip(coefficients[0], 0.12, 1.40)
        self.selection = {key: clip(coefficients[1] + coefficients[2 + number + index], -0.30, 1.75)
                          for key, index in self.indices.items()}
        self.level = {key: clip(coefficients[2 + index], -0.28, 0.28) for key, index in self.indices.items()}
        self.shocks = [0.0] + [clip(value, -0.25, 0.25) for value in coefficients[2 + 2 * number:]]
        self.load = {}
        for group in groups:
            self.set_group(group)

    @staticmethod
    def organic_reference(group, search_reference):
        initial = group.pool[0][0]
        volume_levels = []
        rate_levels = []
        for week, (orders, active, existing) in group.pool.items():
            if not week or active < 10 or not orders:
                continue
            fraction = existing / max(1.0, group.existing_stock)
            if fraction > 0.29:
                continue
            demand = clip(group.search[week] / search_reference, 0.45, 2.35) ** 0.72
            selection = exp(-0.60 * fraction)
            volume_levels.append(log(orders / ((1.0 - fraction) * selection * demand)))
            rate_levels.append(log(orders / (active * selection * demand)))
        if not volume_levels:
            return initial, group.rate
        volume = exp(median(volume_levels))
        rate = exp(median(rate_levels))
        if not initial:
            return volume, clip(rate, 0.8, 50000.0)
        discrepancy = log(volume / initial)
        threshold = log(2.30 if len(volume_levels) == 1 else 1.75)
        if abs(discrepancy) < threshold:
            return initial, group.rate
        confidence = 0.80 if len(volume_levels) == 1 else 0.94
        adjusted_orders = initial * exp(confidence * clip(discrepancy, -2.3, 3.0))
        rate_change = clip(log(rate / group.rate), -2.0, 2.7)
        adjusted_rate = group.rate * exp(confidence * rate_change)
        return adjusted_orders, clip(adjusted_rate, 0.8, 50000.0)

    def demand(self, key, week):
        group = self.groups[key]
        if not week:
            initial = group.pool[0][0]
            return initial / group.reference_orders if initial and group.reference_orders else 1.0
        relative = clip(log(group.search[week] / self.references[key]), -1.35, 1.35)
        shock = self.shocks[week] if week < self.week else 0.35 * self.shocks[-1]
        return exp(self.level[key] + self.search_slope * relative + shock)

    def remaining_load(self, group, existing):
        fraction = clip(existing / max(1.0, group.existing_stock), 0.0, 1.0)
        return group.reference_orders * (1.0 - fraction) * exp(-self.selection[group.key] * fraction)

    def set_group(self, group):
        key = group.key
        initial = group.reference_orders
        for past in sorted(group.pool):
            if past == 0 or past - 1 not in group.pool:
                continue
            before, _, used_before = group.pool[past - 1]
            after, _, used_after = group.pool[past]
            if used_after <= used_before:
                continue
            estimated = self.remaining_load(group, used_before) - self.remaining_load(group, used_after)
            measured = before / self.demand(key, past - 1) - after / self.demand(key, past)
            if past == 1 and not before:
                measured = estimated
            uncertainty = max(3.5 * group.reference_rate, 0.083 * initial)
            weight = 0.74 * estimated / (estimated + uncertainty)
            measured = clip(measured, 0.18 * estimated, 2.45 * estimated)
            self.load[key, past] = (1.0 - weight) * estimated + weight * measured
        group.scale = group.reference_rate * self.demand(key, self.week)
        normal_search = median(group.search.values())
        typical_demand = exp(self.level[key] + self.search_slope * clip(log(normal_search / self.references[key]), -1.35, 1.35))
        group.typical_orders = group.reference_rate * typical_demand
        group.signal = group.scale / group.typical_orders
        middle = group.existing + min(max(0.0, group.existing_stock - group.existing) * 0.24, 11.0)
        fraction = clip(middle / max(1.0, group.existing_stock), 0.0, 1.0)
        slope = self.selection[key]
        marginal = initial / max(1.0, group.existing_stock) * exp(-slope * fraction) * (1.0 + slope * (1.0 - fraction))
        group.baseline = marginal * self.demand(key, self.week)

    def assign_cohorts(self, cells):
        cohorts = {key: {} for key in self.groups}
        for cell in cells:
            for item in cell.history:
                counts = cohorts[cell.county].setdefault(item.week, [0, 0, 0])
                counts[0] += item.listed
                counts[1] += item.existing
                counts[2] += item.first_orders
        scales = {}
        for key, group in self.groups.items():
            weight_sum = 0.0
            ratio_sum = 0.0
            for past, (listed, existing, orders) in cohorts[key].items():
                fresh = listed - existing
                if fresh < max(5, 0.24 * listed):
                    continue
                exposure = fresh + 0.36 * existing
                surplus = orders / self.demand(key, past) - self.load.get((key, past), 0.0)
                ratio = clip(surplus / (exposure * group.reference_rate), 0.0, 10.0)
                weight = min(exposure, 37.0) * 0.76 ** (self.week - past - 1)
                ratio_sum += ratio * weight
                weight_sum += weight
            evidence = (ratio_sum + 13.0 * 1.2) / (weight_sum + 13.0)
            multiplier = 1.0 + max(0.0, evidence - 1.85) / 1.65
            scales[key] = clip(multiplier, 1.0, 5.0), weight_sum
        observed = [multiplier for multiplier, weight in scales.values() if weight >= 12.0]
        common = median(observed) if len(observed) >= 2 else 1.0
        for key, group in self.groups.items():
            multiplier, weight = scales[key]
            multiplier = max(multiplier, 1.0 + 0.38 * (common - 1.0) / (1.0 + weight / 17.0))
            group.case_rate = group.reference_rate * multiplier
            group.scale *= multiplier
            group.typical_orders *= multiplier
        for cell in cells:
            group = self.groups[cell.county]
            older_load = 0.0
            for item in cell.history:
                population = group.pool[item.week][2] - group.pool[item.week - 1][2]
                load = self.load.get((cell.county, item.week), 0.0) * item.existing / max(1, population)
                item.observed_scale = group.case_rate * self.demand(cell.county, item.week)
                item.older_baseline = older_load / group.case_rate
                item.first_increment = item.first_orders / item.observed_scale - load / group.case_rate
                item.potential = 0.0
                if item.listed:
                    mix = item.existing / item.listed
                    prior = orders_prior(item.opening, item.strength, item.days, mix)
                    evidence = item.listed / (item.listed + 9.0 + 8.0 * mix)
                    observed = clip(item.first_increment / item.listed, -0.65, 4.0)
                    estimate = (1.0 - evidence) * prior + evidence * observed
                    item.potential = item.listed * clip(estimate, 0.025 + 0.065 * (1.0 - mix), 4.0)
                older_load += load
            cell.managed_baseline = older_load / group.case_rate / max(1, cell.existing)


class Cell:
    def __init__(self, row):
        self.key = cell_key(row)
        self.county = row['county_id'], row['sector']
        self.index = (row['partner_id'] - 1) * 2 + int(row['sector'] == 'leisure')
        self.indicators = cell_features(self.index)
        self.history = []
        self.listed = 0
        self.existing = 0
        self.training = 0.0
        self.last = {}


class Opening:
    def __init__(self, row, cell, group, week, rival_reference):
        self.key = cell.key
        self.county = cell.county
        self.index = cell.index
        self.indicators = cell.indicators
        self.week = week
        self.cell = cell
        self.reported_capacity = min(MARKET_SIZE, row['declared_capacity'])
        self.places = min(self.reported_capacity, group.remaining)
        self.remaining = group.remaining
        self.existing_share = group.stock_share
        self.organic_activity = group.active_fraction
        fresh_stock = max(1.0, MARKET_SIZE - group.existing_stock)
        fresh_remaining = group.remaining - max(0.0, group.existing_stock - group.existing)
        self.fresh_fraction = clip(fresh_remaining / fresh_stock, 0.0, 1.0)
        self.scale = group.scale
        self.normal_scale = group.typical_orders
        self.baseline = group.baseline
        self.search = log(group.signal)
        self.rival = row['rival_offer_fen']
        self.price_scale = max(1200, self.rival)
        self.rival_relative = clip(log(self.price_scale / rival_reference), -2.5, 2.5)
        self.pressure = min(1.5, row['rival_listed'] / 32.0)
        self.training = cell.training
        self.pending = cell.last
        self.managed_baseline = cell.managed_baseline
        self.listed_before = cell.listed
        self.existing_before = cell.existing
        cases = row['historical_cases']
        self.quality = clip((row['historical_retained'] + 8.0) / (cases + 18.0), 0.05, 0.98)
        self.newness = 1.0 - sqrt(group.remaining / MARKET_SIZE)
        reference_strength = (0.12, 0.22, 0.24)
        mix = selection_prior(self, reference_strength)
        first = first_prior(self, reference_strength, 0, mix)
        retained = retention_prior(self, reference_strength, 0, mix)
        activation_residual = retention_residual = 0.0
        first_weight = retain_weight = 0.0
        for offset, item in enumerate(reversed(cell.history)):
            weight = 0.78 ** offset
            if item.listed:
                old_mix = item.existing / item.listed
                prior = first_prior(item.opening, item.strength, item.days, old_mix)
                first_weight += weight * item.listed
                activation_residual += weight * (item.first - item.listed * prior)
            due = item.receipt.get('due', 0)
            if due and offset + 2 < len(cell.history):
                cohort = cell.history[-3 - offset]
                old_mix = cohort.existing / max(1, cohort.listed)
                prior = retention_prior(cohort.opening, cohort.strength, cohort.days, old_mix)
                retain_weight += weight * due
                retention_residual += weight * (item.receipt.get('retained', 0) - due * prior)
        self.contract_first = clip(first + activation_residual / (first_weight + 54.0), 0.36, 0.985)
        conditional = clip(retained + retention_residual / (retain_weight + 47.0), 0.20, 0.985)
        self.contract_retain = clip(self.contract_first * conditional, 0.14, 0.95)

    def mentor_signal(self, days):
        return 1.0 - exp(-0.64 * (self.training + min(4, days)))

    def forecast_scale(self, age):
        return self.normal_scale + (self.scale - self.normal_scale) * (0.64 ** age)


class CaseWeek:
    def __init__(self, opening, offer, receipt):
        self.opening = opening
        self.week = opening.week
        self.terms = tuple(offer.get(field, 0) for field in ('listing_fen', 'first_fen', 'retain_fen'))
        self.slots = offer.get('places', 0)
        self.days = offer.get('coach_days', 0)
        self.receipt = receipt
        self.listed = receipt.get('listed', 0)
        self.existing = receipt.get('existing', 0)
        self.new_share = 1.0 - self.existing / max(1, self.listed)
        self.first = receipt.get('first', 0)
        self.first_orders = receipt.get('first_orders', 0)
        self.helped = receipt.get('helped', 0)
        self.restored = receipt.get('restored', 0)
        self.strength = reward_strength(opening, self.terms)


def reward_strength(opening, terms):
    base, first, retain = terms
    denominator = max(1200, 0.50 * opening.price_scale, 1100.0 * sqrt(opening.scale))
    base /= denominator
    first *= opening.contract_first / denominator
    retain *= opening.contract_retain / denominator
    return (base / (1.0 + base), first / (1.0 + first), retain / (1.0 + retain))


def performance_features(opening, strength, days, existing_share):
    return (
        1.0, opening.quality - 0.47, opening.newness, opening.search,
        opening.pressure - 0.40, float(opening.key[1] == 'leisure'),
        *strength, opening.mentor_signal(days), existing_share - 0.50,
        *opening.indicators,
    )


def first_prior(opening, strength, days, existing_share):
    base, first, retain = strength
    quality = opening.quality
    fresh = 0.52 + 0.30 * quality + 0.14 * first + 0.06 * retain + 0.05 * opening.mentor_signal(days)
    current = incumbent_activation(opening, first, retain)
    decline = 0.11 * opening.newness * (1.0 - existing_share)
    return clip((1.0 - existing_share) * fresh + existing_share * current + 0.015 * base - decline, 0.12, 0.995)


def incumbent_activation(opening, first, retain):
    return clip(opening.organic_activity + 0.028 * first + 0.018 * retain, 0.65, 0.994)


def merchant_weights(opening, mix):
    fresh = (1.0 - mix) * (1.0 - 0.49 * (1.0 - opening.fresh_fraction) ** 0.59)
    existing = mix * clip(opening.baseline / opening.scale, 0.12, 2.5) ** 0.85
    return fresh, existing


def orders_prior(opening, strength, days, existing_share):
    _, first, retain = strength
    training = opening.mentor_signal(days)
    fresh, existing = merchant_weights(opening, existing_share)
    new_lift = (0.69 + 0.73 * opening.quality) * (1.0 + 0.24 * first + 0.14 * retain + 0.11 * training)
    existing_lift = (0.105 + 0.16 * opening.quality) * (1.0 + 0.35 * first + 0.42 * retain + 0.13 * training)
    return fresh * new_lift + existing * existing_lift


def order_features(opening, strength, days, mix):
    fresh, existing = merchant_weights(opening, mix)
    scale = fresh + existing
    quality = opening.quality - 0.47
    training = opening.mentor_signal(days)
    return (
        fresh, existing, fresh * quality, existing * quality,
        fresh * (opening.fresh_fraction - 0.60), fresh * opening.search, existing * opening.search,
        scale * (opening.pressure - 0.40), scale * (opening.key[1] == 'leisure'),
        *(fresh * value for value in strength), *(existing * value for value in strength),
        fresh * training, existing * training,
        *((fresh + 0.53 * existing) * indicator for indicator in opening.indicators),
    )

def selection_prior(opening, strength):
    base, first, retain = strength
    stock = opening.existing_share
    return clip(stock + (0.21 + 0.16 * base + 0.14 * first - 0.32 * retain) * stock * (1.0 - stock), 0.01, 0.99)


def retention_prior(opening, strength, days, existing_share):
    _, first, retain = strength
    fresh = 0.19 + 0.63 * opening.quality + 0.30 * retain + 0.025 * first + 0.09 * opening.mentor_signal(days)
    incumbent_first = incumbent_activation(opening, first, retain)
    incumbent = clip(incumbent_first ** 1.55 + 0.032 * retain, 0.50, 0.995)
    all_first = first_prior(opening, strength, days, existing_share)
    incumbent_weight = clip(existing_share * incumbent_first / all_first, 0.0, 1.0)
    return clip((1.0 - incumbent_weight) * fresh + incumbent_weight * incumbent, 0.10, 0.995)


# Fit residuals around the initial operating assumptions as receipts arrive.
PERFORMANCE_PENALTY = (15, 42, 54, 55, 70, 40, 90, 90, 90, 76, 34) + (32,) * 16
ORDER_PENALTY = (13, 26, 42, 66, 65, 70, 80, 85, 50, 75, 75, 75, 85, 85, 85, 80, 90) + (28,) * 16
QUOTING_PRIOR = (-0.10, 3.10, -0.08, -0.16, 0.27, -0.12, -0.14, 0.22, -0.70, 0.0, 0.08,
                 -0.8, -0.45, 0.0, 0.0) + (0.0,) * 16
QUOTING_PENALTY = (12, 9, 23, 23, 41, 30, 27, 36, 47, 36, 45, 14, 26, 31, 31) + (21,) * 16


def quoting_features(opening, terms, days):
    listing, first, retain = terms
    first *= 0.96 * opening.contract_first
    retain *= 0.87 * opening.contract_retain
    total = listing + first + retain
    shares = max(opening.price_scale * 0.35, total)
    relative = total / opening.price_scale
    amount = log((0.20 + relative) / 1.20)
    first_share = first / shares - 0.32
    retain_share = retain / shares - 0.24
    return (
        1.0, amount, first_share, retain_share, opening.quality - 0.47, opening.rival_relative,
        opening.pressure - 0.40, opening.mentor_signal(days), opening.newness,
        float(opening.key[1] == 'leisure'), log1p(opening.reported_capacity / 20.0) - 0.60,
        min(0.0, amount + 0.34), max(0.0, amount - 0.19),
        clip(amount, -0.75, 0.55) * first_share, clip(amount, -0.75, 0.55) * retain_share,
        *opening.indicators,
    )


class TakeUp:
    def __init__(self, rows, week):
        samples = []
        for item in rows:
            old = item.opening
            trials = max(item.listed, old.places)
            if not item.slots or not trials:
                continue
            weight = (0.89 ** (week - 1 - item.week)) * clip(old.remaining / max(22, 2 * trials), 0.15, 1.0)
            features = quoting_features(old, item.terms, item.days)
            samples.append((features, trials, item.slots, item.listed, weight))
        self.supply = self.fit(samples, True)
        self.quota = self.fit(samples, False)
        # The full-capacity observations dominate early in the project. Smaller
        # offers show whether the service provider uses the announced quota.
        evidence_supply, evidence_quota, mass = 0.0, 0.0, 0.0
        for features, trials, slots, listed, weight in samples:
            if slots >= 0.86 * trials:
                continue
            mass += weight
            evidence_supply += weight * (min(slots, trials * probability(dot(self.supply, features))) - listed) ** 2 / (slots + 4.0)
            evidence_quota += weight * (slots * probability(dot(self.quota, features)) - listed) ** 2 / (slots + 4.0)
        self.supply_weight = clip(0.72 + 0.32 * (evidence_quota - evidence_supply) / (4.0 + mass), 0.20, 0.94)

    @staticmethod
    def fit(samples, use_supply):
        coefficients = QUOTING_PRIOR
        for _ in range(5 if samples else 0):
            rows = []
            for features, capacity, slots, listed, weight in samples:
                trials = capacity if use_supply else min(capacity, slots)
                if not trials:
                    continue
                linear = dot(coefficients, features)
                estimate = probability(linear)
                observed = min(1.0, listed / trials)
                if use_supply and slots < trials and listed >= slots:
                    observed = min(0.985, (slots + 0.36 * sqrt(slots)) / trials)
                    if estimate >= observed:
                        continue
                    weight *= 0.60
                curvature = max(0.018, estimate * (1.0 - estimate))
                residual = clip((observed - estimate) / curvature, -4.5, 4.5)
                rows.append((features, linear + residual, min(trials, 46) * weight * curvature))
            update = regularized_fit(rows, QUOTING_PRIOR, QUOTING_PENALTY)
            update[1] = clip(update[1], 1.25, 8.4)
            update[11] = clip(update[11], 0.48 - update[1], 3.4)
            update[12] = clip(update[12], 0.48 - update[1], 2.6)
            update[13] = clip(update[13], -0.8, 0.8)
            update[14] = clip(update[14], -0.8, 0.8)
            coefficients = [old + clip(new - old, -1.35, 1.35) for old, new in zip(coefficients, update)]
        return coefficients

    def rates(self, opening, terms, days):
        features = quoting_features(opening, terms, days)
        return probability(dot(self.supply, features)), probability(dot(self.quota, features))

    def quantity(self, opening, places, rates):
        supply, quota = rates
        cases = opening.places * supply
        if places < opening.places:
            # Smooth the capacity cutoff to account for imperfect take-up estimates.
            variance = opening.places * supply * (1.0 - supply) + 0.012 * cases * cases
            overlap = 0.5 * (places + cases - sqrt((places - cases) ** 2 + 1.26 * variance))
            cases = clip(overlap, 0.0, min(cases, places))
        return self.supply_weight * cases + (1.0 - self.supply_weight) * places * quota


class Outcomes:
    def __init__(self, cells, week):
        selection = []
        activated = []
        orders = []
        retained = []
        for cell in cells:
            by_week = {item.week: item for item in cell.history}
            for item in cell.history:
                opening = item.opening
                decay = 0.89 ** (week - item.week - 1)
                if item.listed:
                    mix = item.existing / item.listed
                    strength = item.strength
                    weight = min(item.listed, 60) * decay
                    features = performance_features(opening, strength, item.days, opening.existing_share)
                    selection.append((features, mix - selection_prior(opening, strength), weight))
                    features = performance_features(opening, strength, item.days, mix)
                    activated.append((features, item.first / item.listed - first_prior(opening, strength, item.days, mix), weight))
                    prior = orders_prior(opening, strength, item.days, mix)
                    actual = item.first_increment / item.listed
                    target = clip(actual - prior, -1.35, 2.25)
                    order_input = order_features(opening, strength, item.days, mix)
                    orders.append((order_input, target, weight * (1.0 - 0.44 * mix)))
                cohort = by_week.get(item.week - 2)
                due = item.receipt.get('due', 0)
                if due and cohort and cohort.listed:
                    mix = cohort.existing / cohort.listed
                    features = performance_features(cohort.opening, cohort.strength, cohort.days, mix)
                    target = item.receipt.get('retained', 0) / due - retention_prior(cohort.opening, cohort.strength, cohort.days, mix)
                    retained.append((features, target, min(due, 64) * decay))
        zero = (0.0,) * len(PERFORMANCE_PENALTY)
        self.selection = regularized_fit(selection, zero, PERFORMANCE_PENALTY)
        self.activated = regularized_fit(activated, zero, PERFORMANCE_PENALTY)
        self.orders = regularized_fit(orders, (0.0,) * len(ORDER_PENALTY), ORDER_PENALTY)
        self.retained = regularized_fit(retained, zero, PERFORMANCE_PENALTY)

    @staticmethod
    def variation(coefficients, opening):
        return (
            coefficients[0] + coefficients[1] * (opening.quality - 0.47)
            + coefficients[2] * opening.newness + coefficients[3] * opening.search
            + coefficients[4] * (opening.pressure - 0.40)
            + coefficients[5] * (opening.key[1] == 'leisure') + coefficients[11 + opening.index]
        )

    def for_cell(self, opening):
        return CellOutcomes(self, opening)


class CellOutcomes:
    def __init__(self, model, opening):
        self.opening = opening
        self.models = (model.selection, model.activated, model.retained)
        self.order_weights = model.orders
        self.offsets = tuple(model.variation(coefficients, opening) for coefficients in self.models)

    def adjustment(self, index, strength, training, mix):
        coefficients = self.models[index]
        return (self.offsets[index] + coefficients[6] * strength[0] + coefficients[7] * strength[1]
                + coefficients[8] * strength[2] + coefficients[9] * training + coefficients[10] * (mix - 0.50))

    def predict(self, terms, days):
        opening = self.opening
        strength = reward_strength(opening, terms)
        training = opening.mentor_signal(days)
        stock = opening.existing_share
        mix = clip(selection_prior(opening, strength) + self.adjustment(0, strength, training, stock), 0.01, 0.99)
        # A single batch can draw only from the remaining merchant population.
        if opening.remaining <= 2 * max(1, opening.places):
            mix = 0.75 * mix + 0.25 * stock
        first = first_prior(opening, strength, days, mix) + self.adjustment(1, strength, training, mix)
        first = clip(first, 0.03, 0.997)
        conditional = retention_prior(opening, strength, days, mix) + self.adjustment(2, strength, training, mix)
        conditional = clip(conditional, 0.04, 0.995)
        orders = orders_prior(opening, strength, days, mix)
        correction = dot(self.order_weights, order_features(opening, strength, days, mix))
        orders = clip(orders + correction, -0.45, 4.0)
        return mix, first, conditional, orders


AGE_ANCHORS = (1, 2, 3, 5, 8, 12)
AGE_PRIOR = (0.91, 0.78, 0.65, 0.52, 0.41, 0.32)
COACH_PERSISTENCE = 0.72


def age_features(age):
    result = [0.0] * len(AGE_ANCHORS)
    for index, upper in enumerate(AGE_ANCHORS[1:], 1):
        if age <= upper:
            lower = AGE_ANCHORS[index - 1]
            fraction = (age - lower) / (upper - lower)
            result[index - 1] = 1.0 - fraction
            result[index] = fraction
            return result
    result[-1] = 1.0
    return result


AGE_FEATURES = tuple(age_features(age) for age in range(1, LAST_TRADING_WEEK))
AGE_PRIORS = tuple(dot(AGE_PRIOR, features) for features in AGE_FEATURES)


def assistance_context(opening):
    pending = opening.pending
    total = pending.get('pending', 0)
    if total <= 0:
        return 0, 0.0, 0.0
    paused = clip(pending.get('pending_paused', 0) / total, 0.0, 1.0)
    fresh = 1.0 - clip(pending.get('pending_existing', 0) / total, 0.0, 1.0)
    active = clip(pending.get('pending_active', 0) / total, 0.0, 1.0)
    last_scale = opening.cell.history[-1].observed_scale if opening.cell.history else opening.scale
    rate = pending.get('pending_orders', 0) / last_scale / total
    extra = max(0.0, rate - (1.0 - fresh) * opening.managed_baseline)
    # Pending activity combines organic demand and orders from the managed offer.
    potential = ((0.17 + 0.58 * fresh) * (0.72 + 0.16 * opening.quality + 0.10 * active)
                 + 0.38 * clip(extra, 0.0, 2.0))
    return total, paused, potential


def helped_while_paused(assisted, pending, paused):
    # Estimate priority from the reported number of paused merchants and the
    # number assisted. Providers may deliberately select paused merchants.
    return 0.58 * assisted * paused + 0.42 * min(assisted, pending * paused)


class Lifecycle:
    def __init__(self, cells, week):
        rows = []
        for cell in cells:
            old = []
            coaching = 0.0
            for item in cell.history:
                opening = item.opening
                older = opening.listed_before
                coaching *= COACH_PERSISTENCE
                total, paused, potential = item.assistance
                if item.helped and total:
                    paused_helped = max(item.restored, helped_while_paused(item.helped, total, paused))
                    continuing = max(0.0, item.helped - paused_helped)
                    coaching += potential * (0.31 * continuing + item.restored)
                if older:
                    age_load = [0.0] * len(AGE_ANCHORS)
                    fresh_load = 0.0
                    for cohort in old:
                        age = min(len(AGE_FEATURES), item.week - cohort.week)
                        for index, weight in enumerate(AGE_FEATURES[age - 1]):
                            age_load[index] += weight * cohort.potential
                        fresh_load += AGE_PRIORS[age - 1] * cohort.potential * (cohort.new_share - 0.55)
                    base = dot(AGE_PRIOR, age_load)
                    features = (
                        *(load / older for load in age_load),
                        coaching / older,
                        fresh_load / older,
                        base / older * (opening.quality - 0.47),
                        *(base / older * indicator for indicator in cell.indicators),
                    )
                    managed = item.receipt.get('managed_orders', 0) - item.first_orders
                    target = (managed / item.observed_scale - item.older_baseline) / older
                    target = clip(target, -0.85, 4.0)
                    rows.append((features, target, min(older, 125) * 0.58 * 0.91 ** (week - item.week - 1)))
                if item.listed:
                    old.append(item)
        prior = AGE_PRIOR + (1.0, 0.10, 0.30) + (0.0,) * 16
        penalty = (20, 18, 11, 10, 10, 10, 30, 62, 80) + (33,) * 16
        # Link adjacent ages so early evidence informs the part of the cohort
        # lifetime that has yet to be observed.
        for age_index, weight in enumerate((5.0, 8.0, 12.0, 15.0, 18.0), 1):
            adjacent = [0.0] * len(prior)
            adjacent[age_index - 1] = -1.0 / AGE_PRIOR[age_index - 1]
            adjacent[age_index] = 1.0 / AGE_PRIOR[age_index]
            rows.append((adjacent, 0.0, weight))
        self.coefficients = regularized_fit(rows, prior, penalty)

    def profile(self, opening):
        coefficients = self.coefficients
        support = clip(coefficients[6], 0.07, 2.35)
        mix_slope = clip(coefficients[7], -0.55, 0.75)
        quality = coefficients[8] * (opening.quality - 0.47) + coefficients[9 + opening.index]
        persistence = [1.0]
        for features, prior in zip(AGE_FEATURES, AGE_PRIORS):
            estimate = dot(coefficients[:6], features) + prior * quality
            persistence.append(clip(estimate, 0.03, 2.40))
        return persistence, support, mix_slope


PRICE_RATIOS = (0.0, 0.08, 0.16, 0.25, 0.35, 0.46, 0.58, 0.71, 0.85, 1.00,
                1.16, 1.33, 1.52, 1.74, 1.99, 2.28, 2.62, 3.04)
REWARD_MIXES = (
    (1.00, 0.00, 0.00), (0.65, 0.35, 0.00), (0.64, 0.00, 0.36),
    (0.47, 0.27, 0.26), (0.28, 0.42, 0.30), (0.26, 0.15, 0.59),
    (0.09, 0.60, 0.31), (0.08, 0.24, 0.68), (0.00, 0.47, 0.53),
    (0.00, 1.00, 0.00), (0.00, 0.00, 1.00),
)
MAX_ACTION_INTEGER = 9007199254740991


def quote_terms(opening, expected, weights):
    listing, first, retain = weights
    return (
        min(MAX_ACTION_INTEGER, round(expected * listing / 50) * 50),
        min(MAX_ACTION_INTEGER, round(expected * first / (48 * opening.contract_first)) * 50),
        min(MAX_ACTION_INTEGER, round(expected * retain / (43.5 * opening.contract_retain)) * 50),
    )


class Quote:
    __slots__ = ('terms', 'reserve', 'rates', 'mix', 'payout', 'first_value', 'later_value', 'experiment')

    def __init__(self, terms, rates, mix, payout, first_value, later_value, experiment):
        self.terms = terms
        self.reserve = sum(terms)
        self.rates = rates
        self.mix = mix
        self.payout = payout
        self.first_value = first_value
        self.later_value = later_value
        self.experiment = experiment

    def value(self, later_orders):
        return self.first_value + self.later_value * later_orders - self.payout


def mentor_rates(cells):
    counts = {}
    for cell in cells:
        eligible, helped, paused_helped, restored = 0, 0, 0.0, 0
        for item in cell.history:
            total, paused, _ = item.assistance
            eligible += min(total, HELP_CAPACITY * item.days)
            helped += item.helped
            paused_helped += max(item.restored, helped_while_paused(item.helped, total, paused))
            restored += item.restored
        counts[cell.key] = (eligible, helped, paused_helped, restored)
    totals = [sum(count[index] for count in counts.values()) for index in range(4)]
    coverage = clip((totals[1] + 45.0) / (totals[0] + 50.0), 0.10, 1.0)
    recovery = clip((totals[3] + 13.0) / (totals[2] + 24.0), 0.07, 0.94)
    return {
        key: (clip((helped + 32.0 * coverage) / (eligible + 32.0), 0.10, 1.0),
              clip((restored + 25.0 * recovery) / (paused_helped + 25.0), 0.07, 0.96))
        for key, (eligible, helped, paused_helped, restored) in counts.items()
    }


class Forecast:
    def __init__(self, opening, take_up, outcomes, lifecycle, mentoring, final_decision, margin, coach_limit):
        self.opening = opening
        self.take_up = take_up
        self.outcomes = outcomes.for_cell(opening)
        self.weeks = LAST_TRADING_WEEK - opening.week + 1
        self.future_decisions = final_decision - opening.week
        self.margin = max(0, margin)
        persistence, support, self.mix_slope = lifecycle.profile(opening)
        self.later_orders = [0.0, 0.0]
        for age in range(1, self.weeks):
            evidence = sum(min(35, item.listed) for item in opening.cell.history if opening.week - item.week > age)
            uncertainty = 0.26 * (1.0 - 0.79 ** age) / sqrt(1.0 + evidence / 27.0)
            value = (1.0 - uncertainty) * persistence[age] * opening.forecast_scale(age)
            self.later_orders.append(self.later_orders[-1] + value)
        self.reference_retention = self.outcomes.predict(EMPTY_TERMS, 0)[2]
        self.baseline_bias = 0.035 + 0.065 * opening.existing_share
        self.caution = 0.45 * (0.34 + 0.66 / sqrt(1.0 + opening.listed_before / 19.0))
        self.trial_weight = (0.18, 0.13, 0.075, 0.035)[opening.week - 1] if opening.week <= 4 else 0.0
        self.trial_weight *= min(opening.price_scale, max(2200.0, 2.1 * self.margin * opening.scale))
        index = (opening.index * 7 + opening.week * 3) % len(REWARD_MIXES)
        self.trial_mix = REWARD_MIXES[index]
        self.trial_ratio = (0.66, 0.88, 1.10, 1.32)[(opening.index // 2 + opening.week) % 4]
        pending, paused, potential = assistance_context(opening)
        coverage, recovery = mentoring
        coaching_orders = sum(opening.forecast_scale(age) * COACH_PERSISTENCE ** age for age in range(self.weeks))
        self.pending = pending
        self.pending_paused = paused
        self.coach_coverage = coverage
        self.coach_recovery = recovery
        self.coach_order_value = potential * support * coaching_orders * self.margin
        previous = opening.cell.history[-1] if opening.cell.history else None
        already_followed = 0.0
        if previous:
            managed = opening.listed_before - previous.receipt.get('paused', 0)
            already_followed = clip(previous.receipt.get('followed', 0) / max(1, managed), 0.0, 1.0)
        self.coach_prevention = 0.36 - 0.16 * already_followed
        # A restored merchant can complete a bonus streak still in progress.
        # Only cohorts from the two previous weeks can incur an extra payment.
        exposure = 0.0
        for item in opening.cell.history[-2:]:
            age = opening.week - item.week
            if age <= 2:
                exposure += item.first * item.terms[2] * (0.52 if age == 2 else 0.33)
        active = opening.pending.get('pending_active', 0) / max(1, pending)
        self.coach_bonus_exposure = (0.70 - 0.36 * clip(active, 0.0, 1.0)) * exposure / max(1, opening.listed_before)
        training_days = 3 if opening.places else 0
        self.max_days = min(coach_limit, max(training_days, ceil(pending / HELP_CAPACITY)))
        self.quotes = [self.generate_quotes(days) for days in range(min(4, self.max_days) + 1)]
        remaining_scale = clip(opening.remaining / max(1, 2 * opening.places), 0.0, 1.0)
        best_without_training = max((max(0.0, quote.value(self.later_orders[self.weeks])) * opening.places
                                     * (0.72 * quote.rates[0] + 0.28 * quote.rates[1]) for quote in self.quotes[0]), default=0.0)
        training_horizon = sum(0.69 ** age for age in range(1, min(4, self.future_decisions) + 1))
        self.training_value = best_without_training * 0.115 * training_horizon * remaining_scale

    def generate_quotes(self, days):
        opening = self.opening
        if not opening.places or self.margin <= 0:
            return []
        quotes = []
        used = set()
        for relative in PRICE_RATIOS:
            expected = opening.price_scale * relative
            for weights in REWARD_MIXES if relative else REWARD_MIXES[:1]:
                terms = quote_terms(opening, expected, weights)
                if terms in used:
                    continue
                used.add(terms)
                rates = self.take_up.rates(opening, terms, days)
                mix, first, retained, orders = self.outcomes.predict(terms, days)
                baseline = mix * opening.baseline / opening.scale
                bias = baseline * self.baseline_bias + self.caution * mix ** 1.8
                first_value = (orders - bias) * opening.scale * self.margin
                continuation = clip(1.0 + self.mix_slope * (0.45 - mix) + 0.58 * (retained - self.reference_retention), 0.55, 1.55)
                later_value = (orders * continuation - 0.72 * bias) * self.margin
                payout = terms[0] + terms[1] * first + terms[2] * first * retained
                experiment = 0.0
                if self.trial_weight:
                    distance = sum(abs(actual - target) for actual, target in zip(weights, self.trial_mix))
                    experiment = self.trial_weight * exp(-1.35 * distance - 1.6 * abs(relative - self.trial_ratio))
                quotes.append(Quote(terms, rates, mix, payout, first_value, later_value, experiment))
        return quotes

    def mentor_value(self, days):
        covered = min(self.pending, HELP_CAPACITY * days) * self.coach_coverage
        paused = helped_while_paused(covered, self.pending, self.pending_paused)
        effective = paused * self.coach_recovery + (covered - paused) * self.coach_prevention
        marginal = 1.0 - 0.16 * max(0, covered - HELP_CAPACITY) / max(HELP_CAPACITY, self.pending)
        renewal = effective * (marginal * self.coach_order_value - self.coach_bonus_exposure)
        skill = self.opening.mentor_signal(days) - self.opening.mentor_signal(0)
        return renewal + skill * self.training_value


def merchant_shadow(forecasts, remaining, existing_share):
    first = forecasts[0]
    capacity = sum(forecast.opening.places for forecast in forecasts)
    if first.future_decisions <= 0 or capacity * (1 + first.future_decisions) <= remaining:
        return 0.0
    periods = []
    limit = 0.0
    for forecast in forecasts:
        opening = forecast.opening
        if not forecast.quotes[0]:
            continue
        size = max(0.75, opening.places / 16.0)
        samples = []
        for quote in forecast.quotes[0]:
            count = forecast.take_up.quantity(opening, opening.places, quote.rates)
            if count > 0.04:
                samples.append((count, count * (1.0 - 0.32 * quote.mix), quote))
        for delay in range(forecast.future_decisions + 1):
            expected_orders = forecast.later_orders[forecast.weeks - delay]
            reverting_demand = opening.forecast_scale(delay) / opening.scale
            value_scale = (0.60 + 0.40 * reverting_demand) * 0.967 ** delay
            expected_volume = 0.90 if delay else 1.0
            best = {}
            for count, consumption, quote in samples:
                value = ((quote.first_value + quote.later_value * expected_orders) * value_scale - quote.payout) * count
                if value <= 0:
                    continue
                spent = consumption * expected_volume
                value *= expected_volume
                bucket = round(spent / size)
                if bucket not in best or value > best[bucket][1]:
                    best[bucket] = spent, value
                limit = max(limit, value / spent)
            if best:
                periods.append(tuple(best.values()))
    inventory = remaining * (1.0 - 0.32 * existing_share)

    def demand(price):
        total = 0.0
        for options in periods:
            best_value, consumption = 0.0, 0.0
            for used, value in options:
                net = value - used * price
                if net > best_value:
                    best_value, consumption = net, used
            total += consumption
        return total

    if demand(0.0) <= inventory:
        return 0.0
    low, high = 0.0, limit
    for _ in range(11):
        mid = (low + high) / 2.0
        if demand(mid) > inventory:
            low = mid
        else:
            high = mid
    return 0.84 * high


class Proposal:
    __slots__ = ('places', 'terms', 'days', 'reserve', 'score')

    def __init__(self, places, terms, days, reserve, score):
        self.places = places
        self.terms = terms
        self.days = days
        self.reserve = reserve
        self.score = score


def quota_choices(forecasts, remaining):
    capacities = [forecast.opening.places for forecast in forecasts]
    if sum(capacities) <= remaining:
        return [(capacity,) if capacity else () for capacity in capacities]
    if remaining <= 18:
        return [tuple(range(1, capacity + 1)) for capacity in capacities]
    quotas = [set(range(1, min(2, capacity) + 1)) | {round(capacity * fraction / 8) for fraction in range(1, 9)}
              for capacity in capacities]
    first, second = quotas
    return [tuple(sorted((first | {remaining - other for other in second}) & set(range(1, capacities[0] + 1)))),
            tuple(sorted((second | {remaining - other for other in first}) & set(range(1, capacities[1] + 1))))]


def row_options(forecast, quotas, shadow, coach_fee, cash, cash_price):
    opening = forecast.opening
    options = []
    for days in range(forecast.max_days + 1):
        coach_cost = days * coach_fee
        if coach_cost > cash:
            break
        coach_value = forecast.mentor_value(days) - coach_cost - coach_cost * cash_price
        best = {0: Proposal(0, EMPTY_TERMS, days, coach_cost, coach_value)}
        after_coaching = cash - coach_cost
        for quote in forecast.quotes[min(4, days)]:
            if not quotas:
                break
            allowed = min(opening.places, after_coaching // quote.reserve) if quote.reserve else opening.places
            if not allowed:
                continue
            value = quote.value(forecast.later_orders[forecast.weeks]) - shadow * (1.0 - 0.32 * quote.mix)
            value += quote.experiment
            if value <= 0.0 and not quote.experiment:
                continue
            research = 0.65 * quote.experiment
            for maximum in quotas:
                places = min(allowed, maximum)
                quantity = forecast.take_up.quantity(opening, places, quote.rates)
                reserve = coach_cost + places * quote.reserve
                score = coach_value + quantity * value + research * places / (places + 5.0) - (reserve - coach_cost) * cash_price
                previous = best.get(places)
                if previous is None or score > previous.score or (score == previous.score and reserve < previous.reserve):
                    best[places] = Proposal(places, quote.terms, days, reserve, score)
                if places == allowed:
                    break
        # When more places consume at least as much stock for a lower score, the
        # proposal cannot help the two partners share the remaining merchants.
        previous_score = float('-inf')
        for places in sorted(best):
            proposal = best[places]
            if proposal.score > previous_score:
                options.append(proposal)
                previous_score = proposal.score
    return options


def allocate(counties, coach_limit, coach_fee, cash, cash_price):
    combined = {0: (0.0, ())}
    for forecasts, quotas, group, shadow in counties:
        left, right = [row_options(forecast, bounds, shadow, coach_fee, cash, cash_price)
                       for forecast, bounds in zip(forecasts, quotas)]
        by_days = {}
        for proposal in right:
            places, proposals = by_days.setdefault(proposal.days, ([], []))
            places.append(proposal.places)
            proposals.append(proposal)
        county = {}
        for first in left:
            remaining = group.remaining - first.places
            for right_days, (places, candidates) in by_days.items():
                days = first.days + right_days
                if days > coach_limit:
                    break
                position = bisect_right(places, remaining) - 1
                if position < 0:
                    continue
                second = candidates[position]
                value = first.score + second.score
                old = county.get(days)
                if old is None or value > old[0]:
                    county[days] = value, (first, second)
        updated = {}
        for used, (score, proposals) in combined.items():
            for days, (county_score, pair) in county.items():
                total = used + days
                if total <= coach_limit:
                    candidate = score + county_score
                    old = updated.get(total)
                    if old is None or candidate > old[0]:
                        updated[total] = candidate, proposals + pair
        combined = updated
    return max(combined.values(), key=lambda entry: entry[0])[1]


def action_offers(forecasts, proposals, cash, coach_fee):
    # The allocator ranks full proposals. Retain a legal partial proposal if the
    # remaining working capital will only cover part of it.
    candidates = [(forecast, proposal) for forecast, proposal in zip(forecasts, proposals) if proposal.places or proposal.days]
    if sum(proposal.reserve for _, proposal in candidates) > cash:
        candidates.sort(key=lambda item: item[1].score / max(1, item[1].reserve), reverse=True)
    offers = []
    for forecast, proposal in candidates:
        days = min(proposal.days, cash // coach_fee) if coach_fee else proposal.days
        cash -= days * coach_fee
        rate = sum(proposal.terms)
        places = min(proposal.places, cash // rate) if rate else proposal.places
        cash -= places * rate
        if not places and not days:
            continue
        key = forecast.opening.key
        offer = {'partner_id': key[0], 'sector': key[1]}
        if places:
            offer['places'] = places
            for name, amount in zip(('listing_fen', 'first_fen', 'retain_fen'), proposal.terms):
                if amount:
                    offer[name] = amount
        if days:
            offer['coach_days'] = days
        offers.append(offer)
    offers.sort(key=lambda offer: (offer['partner_id'], offer['sector']))
    return offers


class Market:
    def __init__(self, board):
        self.cells = {cell_key(row): Cell(row) for row in board}
        representatives = {(row['county_id'], row['sector']): row for row in board}
        rates = [row['recent_orders'] / row['recent_active'] for row in representatives.values() if row['recent_active'] and row['recent_orders']]
        fallback = median(rates) if rates else 8.0
        self.groups = {key: CountySector(row, fallback) for key, row in representatives.items()}
        self.previous_openings = {}
        self.previous_offers = {}
        self.trial_reserve = 0
        self.week = 0

    def observe(self, observation):
        board = observation['board']
        last = observation.get('last_receipt')
        receipts = {cell_key(item): item for item in last['cells']} if last else {}
        for key, receipt in receipts.items():
            cell = self.cells[key]
            opening = self.previous_openings.get(key)
            if opening and opening.week == last['week']:
                item = CaseWeek(opening, self.previous_offers.get(key, {}), receipt)
                item.assistance = assistance_context(opening)
                cell.history.append(item)
                cell.training = 0.69 * cell.training + min(4, item.days)
            cell.listed += receipt['listed']
            cell.existing += receipt['existing']
            cell.last = receipt
        rows_by_group = {}
        for row in sorted(board, key=cell_key):
            key = row['county_id'], row['sector']
            rows_by_group.setdefault(key, []).append(row)
        rivals = [row['rival_offer_fen'] for row in board if row['rival_offer_fen']]
        reference = max(1200, median(rivals)) if rivals else 1200
        grouped = []
        for key, rows in rows_by_group.items():
            group = self.groups[key]
            keys = [cell_key(row) for row in rows]
            cells = [self.cells[cell_id] for cell_id in keys]
            group.update(rows[0], [receipts.get(cell_id, {}) for cell_id in keys], cells, bool(last), observation['round'])
            grouped.append((group, rows, cells))
        baseline = Baseline([group for group, _, _ in grouped], observation['round'])
        baseline.assign_cohorts(self.cells.values())
        return [(group, [Opening(row, cell, group, observation['round'], reference) for row, cell in zip(rows, cells)])
                for group, rows, cells in grouped]

    def trial_offers(self, forecasts, offers, cash, coach_fee, week):
        # Test willingness to accept a competitive quote where feedback from
        # the profit-maximizing offer is likely to contain very few cases.
        trial_budget = min(850_000, cash // 50, 1_440_000 - self.trial_reserve)
        observations = sum(cell.listed for cell in self.cells.values())
        if week > 3 or trial_budget <= 0 or observations >= 90:
            return offers
        price_fields = ('listing_fen', 'first_fen', 'retain_fen')
        by_cell = {cell_key(offer): offer for offer in offers}
        used_places = dict.fromkeys(self.groups, 0)
        candidates = []
        free_cash = cash
        for forecast in forecasts:
            opening = forecast.opening
            offer = by_cell.get(opening.key, {})
            places = offer.get('places', 0)
            days = offer.get('coach_days', 0)
            terms = tuple(offer.get(name, 0) for name in price_fields)
            reserve = places * sum(terms)
            free_cash -= reserve + days * coach_fee
            used_places[opening.county] += places
            if opening.places < 4 or opening.listed_before >= 4 or forecast.margin <= 0:
                continue
            if self.groups[opening.county].listed >= 14:
                continue
            if opening.existing_share > 0.62 and (week > 1 or opening.normal_scale > 11.0):
                continue
            if places and quoting_features(opening, terms, days)[1] >= log(0.97 / 1.20):
                continue
            if places:
                rates = forecast.take_up.rates(opening, terms, days)
                if forecast.take_up.quantity(opening, places, rates) >= max(3, 0.24 * opening.places):
                    continue
            prior_test = any(item.slots >= 4 and quoting_features(item.opening, item.terms, item.days)[1] >= log(1.08 / 1.20)
                             for item in opening.cell.history)
            if prior_test:
                continue
            upside = (forecast.margin * opening.scale * (1.0 + 0.54 * (14 - week))
                      * (1.0 - 0.60 * opening.existing_share) / opening.price_scale)
            if upside >= 0.18:
                priority = log1p(upside) * (0.72 + 0.50 * opening.quality) * (1.0 + 0.12 * bool(places))
                candidates.append((priority, opening, places, days, reserve))
        tested_counties = set()
        contrasts = ((0.84, 0.16, 0.00), (0.47, 0.27, 0.26), (0.28, 0.42, 0.30), (0.08, 0.24, 0.68))
        for _, opening, previous_places, days, previous_reserve in sorted(candidates, key=lambda item: -item[0]):
            county, sector = opening.county
            if county in tested_counties or (opening.existing_share > 0.58 and len(tested_counties) >= 2):
                continue
            mix = (county + int(sector == 'leisure') + week) % len(contrasts)
            relative = (1.05, 1.10, 1.13, 1.20)[mix]
            terms = quote_terms(opening, opening.price_scale * relative, contrasts[mix])
            rate = sum(terms)
            budget = min(trial_budget, free_cash + previous_reserve)
            stock = opening.remaining - used_places[opening.county] + previous_places
            sample = 4 if opening.existing_share > 0.58 else 7
            places = min(sample, opening.places, stock, budget // max(1, rate))
            if places < 4:
                continue
            cost = places * rate
            offer = {'partner_id': opening.key[0], 'sector': sector, 'places': places}
            offer.update({name: value for name, value in zip(price_fields, terms) if value})
            if days:
                offer['coach_days'] = days
            by_cell[opening.key] = offer
            used_places[opening.county] += places - previous_places
            free_cash += previous_reserve - cost
            trial_budget -= cost
            self.trial_reserve += cost
            tested_counties.add(county)
        return sorted(by_cell.values(), key=cell_key)

    def decide(self, observation):
        week = observation['round']
        if week == self.week:
            return {'offers': [offer.copy() for offer in self.previous_offers.values()]}
        opening_groups = self.observe(observation)
        rows = [item for cell in self.cells.values() for item in cell.history]
        take_up = TakeUp(rows, week)
        outcomes = Outcomes(self.cells.values(), week)
        lifecycle = Lifecycle(self.cells.values(), week)
        mentoring = mentor_rates(self.cells.values())
        cash = max(0, observation['available_fen'])
        coach_limit = min(20, observation['coach_days'])
        coach_fee = observation['coach_day_fen']
        margin = observation['service_fee_fen'] - observation['order_cost_fen']
        counties = []
        all_forecasts = []
        for group, openings in opening_groups:
            forecasts = [Forecast(opening, take_up, outcomes, lifecycle, mentoring[opening.key],
                                  observation['rounds'], margin, coach_limit) for opening in openings]
            quotas = quota_choices(forecasts, group.remaining)
            shadow = merchant_shadow(forecasts, group.remaining, group.stock_share)
            counties.append((forecasts, quotas, group, shadow))
            all_forecasts.extend(forecasts)
        proposals = allocate(counties, coach_limit, coach_fee, cash, 0.0)
        reserve = sum(proposal.reserve for proposal in proposals)
        if reserve > cash:
            starting_price = max(0.12, 0.56 * sum(proposal.score for proposal in proposals) / reserve)
            for increase in (1.0, 3.5):
                candidate = allocate(counties, coach_limit, coach_fee, cash, starting_price * increase)
                if sum(proposal.reserve for proposal in candidate) <= cash:
                    proposals = candidate
                    break
        offers = action_offers(all_forecasts, proposals, cash, coach_fee)
        offers = self.trial_offers(all_forecasts, offers, cash, coach_fee, week)
        self.previous_openings = {forecast.opening.key: forecast.opening for forecast in all_forecasts}
        self.previous_offers = {cell_key(offer): offer.copy() for offer in offers}
        self.week = week
        return {'offers': offers}


_market = None


def decide(observation):
    """Return this week's offer and mentor allocation."""
    global _market
    if _market is None or observation['round'] == 1:
        _market = Market(observation['board'])
    return _market.decide(observation)
