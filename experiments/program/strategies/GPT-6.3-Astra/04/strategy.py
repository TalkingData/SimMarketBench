from collections import defaultdict, deque
from math import exp, log, sqrt
from random import Random
from statistics import median


REGULAR = 29900
ONLINE, CHAIN, COUNTY, PREMIUM = range(4)
POOL_TYPE = {'电商': ONLINE, '连锁': CHAIN, '县域': COUNTY}
QUIET_PRIOR = (0.52, 0.57, 0.43, 0.57)
PRICE_SLOPE = (1.20, 1.04, 1.37, 0.99)
FEE_PRIOR = (2200, 2400, 2000, 2400)
RETURN_PRIOR = (0.075, 0.039, 0.032, 0.044)
WARM_EFFECT = (1.23, 1.15, 1.28, 1.18)
STORE_EXPONENT = {CHAIN: 0.77, COUNTY: 0.85}
TRIAL = ('江苏', '安徽', '浙江', '广东', '湖北', '四川')
VISITS = (
    ('综合商城旗舰店', '家电商城品牌店', '品牌内容店'),
    ('家电连锁', '同城到家'),
    ('县域合作店',),
    ('核心连锁专区',),
)


def clamp(value, low, high):
    return min(high, max(low, value))


def change_price(price, slope):
    return exp(clamp(-slope * (price - REGULAR) / 10000, -10.0, 5.0))


def short_name(province):
    return province[:3] if province.startswith('内蒙古') else province[:2]


def population(value):
    if isinstance(value, dict):
        value = value.get('population', value.get('people', 0))
    return max(0, float(value or 0))


def climate(province, week):
    if province in ('海南', '广东', '广西'):
        start, end, floor = 12, 43, 0.15
    elif province in ('福建', '云南', '江西', '湖南', '重庆', '浙江'):
        start, end, floor = 17, 40, 0.07
    elif province in ('江苏', '上海', '安徽', '湖北', '四川', '贵州', '河南', '陕西'):
        start, end, floor = 20, 37, 0.05
    elif province in ('辽宁', '吉林', '黑龙', '内蒙古', '新疆', '甘肃', '宁夏', '青海', '西藏'):
        start, end, floor = 24, 34, 0.035
    else:
        start, end, floor = 21, 36, 0.045
    rising = 1 / (1 + exp((start - week) / 2.8))
    falling = 1 / (1 + exp((week - end) / 2.8))
    return floor + (0.94 - floor) * rising * falling


class SalesFit:
    def __init__(self):
        self.level = 0.0
        self.count = 0.0
        self.stockouts = 0
        self.last_week = 0
        self.error = 0.32

    def update(self, sales, baseline, prediction, censored, week):
        if baseline <= 0:
            return
        self.last_week = week
        if censored:
            self.stockouts += 1
            headroom = 1.28 + min(0.32, 0.095 * self.stockouts)
            lower = log(max(0.4, sales * headroom) / baseline)
            adjustment = clamp(lower - self.level, 0, 1.30)
            self.level += 0.72 * adjustment
            self.count += min(0.40, sales / 65)
        else:
            self.stockouts = 0
            offset = max(1.0, min(12.0, 0.05 * prediction))
            target = log((sales + offset) / (baseline + offset))
            rate = 0.73 if self.count < 0.75 else 0.54 if self.count < 2.5 else 0.37
            self.level += rate * clamp(target - self.level, -1.65, 1.55)
            self.count += 0.9
            error = abs(log((sales + offset) / (prediction + offset)))
            self.error = 0.79 * self.error + 0.21 * min(1.3, error)
        self.level = clamp(self.level, -5.0, 5.5)
        self.count = min(24.0, self.count)


class History:
    def __init__(self):
        self.previous = None
        self.action = None
        self.orders = defaultdict(dict)
        self.fit = defaultdict(SalesFit)
        self.warm = defaultdict(dict)
        self.awareness = {}
        self.quiet = {}
        self.visits = {}
        self.research_week = 0
        self.rival = {}
        self.dealer_flow = {}
        self.credit_book = defaultdict(deque)
        self.credit_mature = defaultdict(float)
        self.credit_losses = defaultdict(float)
        self.global_mature = 0.0
        self.global_losses = 0.0
        self.return_units = [0.0] * 4
        self.return_exposure = [0.0] * 4
        self.signed_history = deque(maxlen=5)
        self.refunds = 0.0
        self.price_trials = None
        self.price_info = defaultdict(lambda: [0.0, 0.0])
        self.local_price_info = defaultdict(lambda: [0.0, 0.0])
        self.media_info = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.media_recent = defaultdict(deque)
        self.media_experiments = deque(maxlen=8)
        self.media_trials = {}
        self.auction_history = []
        self.event_wins = set()
        self.event_indices = {}
        self.macro_base = None
        self.snapshots = deque(maxlen=4)
        self.capacity = {}
        self.lag_votes = [[0.0, 0.0, 0.0] for _ in range(4)]
        self.guessed_media = {}


class Opening:
    def __init__(self, history, obs):
        self.h = history
        self.o = obs
        self.week = obs['week']
        self.last = obs.get('weeks', 53)
        self.cash = max(0, obs['cash_fen'])
        self.remaining = self.cash
        self.stocks = obs['stocks']
        self.outlets = obs.get('outlets', {})
        self.terms = obs.get('retail_terms', {})
        self.receipt = obs.get('last_receipt', {})
        self.provinces = sorted(obs['provinces'])
        self.short = {p: short_name(p) for p in self.provinces}
        self.keys = defaultdict(dict)
        self.pool = {}
        self.province = {}
        for key in self.stocks:
            p, _, tag = key.rpartition('/')
            if tag in POOL_TYPE:
                kind = POOL_TYPE[tag]
                self.keys[p][kind] = key
                self.pool[key] = kind
                self.province[key] = p
        self.store_key = {}
        for key, data in self.outlets.items():
            stock = data.get('stock', key)
            if stock in self.pool:
                self.store_key[stock] = key
        self.channels = defaultdict(list)
        self.channel_kind = {}
        for name, term in self.terms.items():
            stock = term.get('stock')
            if stock in self.pool:
                kind = PREMIUM if name.endswith('/核心连锁专区') else self.pool[stock]
                self.channels[stock, kind].append(name)
                self.channel_kind[name] = kind
        raw_pop = {p: population(obs['provinces'][p]) for p in self.provinces}
        center = median([v for v in raw_pop.values() if v > 0] or [1.0])
        self.pop_ratio = {p: clamp(raw_pop[p] / center if raw_pop[p] else 1, 0.065, 4.2)
                          for p in self.provinces}
        multiplier = 10000 if 0 < sum(raw_pop.values()) < 1000000 else 1
        self.people = {p: max(2000000, raw_pop[p] * multiplier) if raw_pop[p] else 38000000
                       for p in self.provinces}
        public = obs.get('public_competitor_prices', {})
        self.our_prices = public.get('南窗', {})
        self.rival_prices = public.get('远岚', {})
        self.awards = defaultdict(list)
        for award in obs.get('premium_awards', []):
            p = award.get('province')
            opens = award.get('opens_week', 0)
            last = award.get('last_week', 0)
            winner = str(award.get('winner', ''))
            if winner.startswith('南窗') or (p, opens) in history.event_wins:
                self.awards[p].append((opens, last))
        self.arrivals = defaultdict(dict)
        self.kept = {key: data['listed'] for key, data in self.outlets.items()}
        self.action = {name: {} for name in ('buy', 'outlets', 'media', 'dealer_limits',
                                            'credit_units', 'premium_bids', 'promotion')}
        self.warm_cache = {}
        self.dealer_cache = {}
        self.pool_prior_cache = {}
        self.price_cache = {}
        self.fee_cache = {}
        self.capacity_cache = {}
        self.pooled_level = [0.0] * 4
        self.macro_factor = 1.0
        self.reserve = 0
        self.reconcile_arrivals()
        now = obs.get('warm_outlook', {})
        for p, value in now.items():
            history.warm[p][self.week + 2] = clamp(float(value), 0, 1)
        self.read_macro()

    def reconcile_arrivals(self):
        for key, stock in self.stocks.items():
            known = self.h.orders[key]
            future = {day: qty for day, qty in known.items() if day > self.week and qty > 0}
            reported = max(0, stock['in_transit_units'])
            if sum(future.values()) > reported:
                excess = sum(future.values()) - reported
                for day in sorted(future):
                    cut = min(excess, future[day])
                    future[day] -= cut
                    excess -= cut
                    if not excess:
                        break
            elif sum(future.values()) < reported:
                guessed_day = self.week + max(1, stock['lead_weeks'] - 1)
                future[guessed_day] = future.get(guessed_day, 0) + reported - sum(future.values())
            self.arrivals[key] = future

    def read_macro(self):
        stats = [x for x in self.o.get('macro_indicators', [])
                 if x.get('readable_at', 0) <= self.week - 1 and x.get('value', 0) > 0]
        if not stats:
            return
        latest = max(stats, key=lambda x: (x.get('window_end', 0), x.get('published_at', 0)))
        value = latest['value']
        if self.h.macro_base is None:
            self.h.macro_base = value
        self.macro_factor = clamp(value / self.h.macro_base, 0.58, 1.27)

    def warm_at(self, p, week):
        cache_key = p, week
        if cache_key in self.warm_cache:
            return self.warm_cache[cache_key]
        readings = self.h.warm[p]
        prior = climate(self.short[p], week)
        if week in readings:
            central = readings[week]
            adjacent = [readings[t] for t in (week - 1, week + 1) if t in readings]
            value = 0.84 * central + 0.11 * (sum(adjacent) / len(adjacent) if adjacent else central) + 0.05 * prior
        elif readings:
            nearest = min(readings, key=lambda t: abs(t - week))
            distance = abs(week - nearest)
            expected_shift = prior - climate(self.short[p], nearest)
            projected = clamp(readings[nearest] + 0.77 * expected_shift, 0, 1)
            if week > nearest and nearest - 2 in readings:
                trend = clamp((readings[nearest] - readings[nearest - 2]) / 2, -0.09, 0.09)
                local = clamp(readings[nearest] + trend * min(distance, 4), 0, 1)
                projected = 0.74 * projected + 0.26 * local
            confidence = exp(-0.17 * distance)
            value = confidence * projected + (1 - confidence) * prior
        else:
            value = prior
        self.warm_cache[cache_key] = value
        return value

    def shelf(self, stock, week):
        key = self.store_key.get(stock)
        if key is None:
            return 0
        data = self.outlets[key]
        already = self.kept[key]
        if week > self.week:
            already += sum(qty for due, qty in data.get('listing_due', []) if due <= week)
            if self.week + max(1, data['listing_lag']) <= week:
                already += self.action['outlets'].get(key, {}).get('list', 0)
        return already

    def event(self, p, week):
        return next((start for start, last in self.awards[p] if start <= week <= last), None)

    def price_now(self, p):
        if p in self.our_prices:
            return self.our_prices[p]
        key = self.keys[p].get(ONLINE)
        names = self.channels[key, ONLINE]
        return self.terms[names[0]]['price_fen'] if names else REGULAR

    def spend(self, amount):
        self.remaining -= amount

    def available(self):
        return max(0, self.remaining - self.reserve)

    def read_research(self):
        report = self.o.get('market_research') or {}
        measured = report.get('measured_week', 0)
        if measured <= self.h.research_week or report.get('published_week', self.week) > self.week:
            return
        self.h.research_week = measured
        for p, data in report.get('by_province', {}).items():
            awareness = data.get('brand_awareness') or {}
            n = awareness.get('sample_n', 0)
            trial = self.short.get(p) in TRIAL
            prior = 0.16 if trial else 0.065
            old = self.h.awareness.get(p, prior)
            if n > 0:
                self.h.awareness[p] = (32 * (0.65 * old + 0.35 * prior) + awareness.get('recognized_n', 0)) / (32 + n)
            quiet, total = 29.0, 60.0
            visits = [0] * 4
            for layer in data.get('layers', {}).values():
                total += layer.get('sample_size', 0)
                quiet += layer.get('quiet_premium_chosen', 0)
                counts = layer.get('channel_visits') or {}
                for kind, names in enumerate(VISITS):
                    visits[kind] += sum(counts.get(name, 0) for name in names)
            self.h.quiet[p] = quiet / total
            if sum(visits) > 0:
                prior_visits = (0.40, 0.20, 0.10, 0.12)
                full = max(total - 60, sum(visits))
                self.h.visits[p] = [(visits[k] + 100 * prior_visits[k]) / (full + 100) for k in range(4)]

    def read_capacities(self):
        for (stock, kind), names in self.channels.items():
            if not names:
                continue
            limit = sum(max(0, self.terms[name]['weekly_limit']) for name in names)
            count = 1 if kind == ONLINE else self.shelf(stock, self.week)
            if limit <= 0 or count <= 0:
                continue
            if kind != ONLINE:
                store = self.outlets[self.store_key[stock]]
                stocked = store.get('stocked', count)
                if stocked > 0:
                    count = min(count, stocked)
            per = limit / max(1, count)
            old = self.h.capacity.get((stock, kind), per)
            self.h.capacity[stock, kind] = 0.78 * old + 0.22 * per

    def capacity(self, stock, kind, week, shelf=None, event_index=None):
        if shelf is None:
            shelf = self.shelf(stock, week) if kind != ONLINE else 0
        cache_key = stock, kind, week, shelf, event_index
        cached = self.capacity_cache.get(cache_key)
        if cached is not None:
            return cached
        names = self.channels[stock, kind]
        stated = sum(max(0, self.terms[name]['weekly_limit']) for name in names)
        if kind == ONLINE:
            cap = stated if names else 0
            if not cap and week > self.week:
                cap = self.h.capacity.get((stock, kind), 0)
        elif shelf <= 0:
            cap = 0
        elif kind == PREMIUM and event_index is None and self.event(self.province[stock], week) is None and not (week == self.week and stated):
            cap = 0
        else:
            store = self.outlets[self.store_key[stock]]
            unit_cap = max(5.0, store.get('units_per_outlet', 12) * (1.6 if kind == PREMIUM else 1.16))
            estimate = self.h.capacity.get((stock, kind), unit_cap)
            if event_index is not None and kind == PREMIUM:
                estimate *= clamp((event_index / 100) ** 0.45, 0.61, 1.65)
            if week == self.week and names and stated > 0:
                cap = min(stated, estimate * shelf * 1.28)
            elif week == self.week and names and kind != PREMIUM:
                cap = 0
            elif week == self.week and kind == PREMIUM and event_index is None and not stated:
                cap = 0
            elif names or kind == PREMIUM or self.terms:
                cap = max(1.0, estimate * shelf)
            else:
                cap = 0
        self.capacity_cache[cache_key] = cap
        return cap

    def rival_at(self, p, week):
        now = self.rival_prices.get(p, REGULAR)
        _, base = self.h.rival.get(p, (now, REGULAR))
        if week <= self.week:
            return now
        discount = (now - base) * (0.67 ** (week - self.week))
        return clamp(base + discount, 19000, 41000)

    def slope(self, p, kind):
        key = p, kind
        if key not in self.price_cache:
            cross, info = self.h.price_info[kind]
            online_cross, online_info = self.h.price_info[ONLINE]
            transfer = 0.24 if kind != ONLINE else 0
            prior = PRICE_SLOPE[kind]
            beta = (0.78 * prior + cross + transfer * online_cross) / (0.78 + info + transfer * online_info)
            local_cross, local_info = self.h.local_price_info[key]
            beta = (1.10 * beta + local_cross) / (1.10 + local_info)
            self.price_cache[key] = clamp(beta, 0.40, 3.45)
        return self.price_cache[key]

    def own_price(self, p, week):
        if week == self.week:
            return self.price_now(p)
        return self.action["promotion"].get(p, REGULAR) if week == self.week + 1 else self.target.get(p, REGULAR)

    def return_rate(self, kind):
        prior_units = (1300, 800, 750, 850)[kind]
        return clamp((prior_units * RETURN_PRIOR[kind] + self.h.return_units[kind]) /
                     (prior_units + self.h.return_exposure[kind]), 0.009, 0.29)

    def fee(self, stock, kind):
        key = stock, kind
        if key not in self.fee_cache:
            names = self.channels[key]
            if not names and kind == PREMIUM:
                names = self.channels[stock, CHAIN]
            if names:
                weights = [max(1, self.receipt.get('signed_by_channel', {}).get(n, 0)) for n in names]
                if sum(weights) <= len(names):
                    weights = [sqrt(max(1, self.terms[n]['weekly_limit'])) for n in names]
                fee = sum(self.terms[n]['fee_fen'] * w for n, w in zip(names, weights)) / sum(weights)
            else:
                fee = FEE_PRIOR[kind]
            self.fee_cache[key] = fee
        return self.fee_cache[key]

    def net(self, stock, kind, price):
        return max(0, price - self.fee(stock, kind)) * (1 - self.return_rate(kind))

    def payout_lag(self, stock, kind):
        names = self.channels[stock, kind] or self.channels[stock, self.pool[stock]]
        return sum(self.terms[n]['payout_lag'] for n in names) / len(names) if names else 2

    def baseline(self, stock, kind, week, shelf=None, event_index=None):
        if shelf is None:
            shelf = self.shelf(stock, week) if kind != ONLINE else 0
        p = self.province[stock]
        if kind == PREMIUM and event_index is None:
            start = self.event(p, week)
            if start is None:
                if week != self.week or not self.channels[stock, PREMIUM]:
                    return 0.0
                start = week
            event_index = self.h.event_indices.get((p, start), 100)
        key = stock, kind, week, shelf, event_index
        cached = self.pool_prior_cache.get(key)
        if cached is not None:
            return cached
        ratio = self.pop_ratio[p]
        trial = self.short[p] in TRIAL
        if kind == ONLINE:
            base = 102 * ratio ** 0.84 * (1.55 if trial else 1.0)
        elif kind == CHAIN:
            base = 6.4 * shelf ** STORE_EXPONENT[CHAIN] * ratio ** 0.34
        elif kind == COUNTY:
            base = 4.8 * shelf ** STORE_EXPONENT[COUNTY] * ratio ** 0.27
        else:
            base = 6.0 * shelf ** 0.82 * ratio ** 0.42 * clamp(event_index / 100, 0.22, 3.1) ** 0.83
        awareness_prior = 0.16 if trial else 0.065
        awareness = self.h.awareness.get(p, awareness_prior)
        base *= clamp((0.055 + awareness) / (0.055 + awareness_prior), 0.55, 5.0) ** 0.56
        quiet = self.h.quiet.get(p, QUIET_PRIOR[kind])
        visits = self.h.visits.get(p)
        reference = (0.40, 0.20, 0.10, 0.12)[kind]
        if visits:
            base *= clamp(visits[kind] / reference, 0.36, 2.5) ** 0.47
        base *= exp(0.92 * (quiet - QUIET_PRIOR[kind]))
        base *= exp(WARM_EFFECT[kind] * (self.warm_at(p, week) - 0.19))
        base *= exp(clamp((self.rival_at(p, week) - REGULAR) * 0.000047, -0.65, 0.38))
        base *= self.macro_factor ** 0.78
        self.pool_prior_cache[key] = base
        return base

    def sales_level(self, stock, kind):
        p = self.province[stock]
        fit = self.h.fit[stock, kind]
        pooled = self.pooled_level[kind]
        if kind == PREMIUM:
            chain = self.h.fit[stock, CHAIN]
            pooled = 0.67 * pooled + 0.33 * (chain.level if chain.count else self.pooled_level[CHAIN])
        elif kind != ONLINE and ONLINE in self.keys[p]:
            online = self.h.fit[self.keys[p][ONLINE], ONLINE]
            if online.count:
                pooled += 0.20 * clamp(online.level - self.pooled_level[ONLINE], -1.9, 1.9)
        confidence = fit.count / (fit.count + 0.66)
        age = max(0, self.week - fit.last_week - 4)
        confidence *= exp(-0.026 * age)
        if fit.stockouts:
            confidence = max(confidence, min(0.92, 0.66 + 0.075 * fit.stockouts))
        return confidence * fit.level + (1 - confidence) * pooled

    def demand(self, stock, kind, week, price=None, shelf=None, event_index=None):
        p = self.province[stock]
        if price is None:
            price = self.own_price(p, week)
        base = self.baseline(stock, kind, week, shelf, event_index)
        return base * exp(self.sales_level(stock, kind)) * change_price(price, self.slope(p, kind))

    def quantity(self, stock, kind, week, price=None, shelf=None, event_index=None):
        return min(self.capacity(stock, kind, week, shelf, event_index),
                   self.demand(stock, kind, week, price, shelf, event_index))

    def pool_quantity(self, stock, week, price=None, shelf=None):
        kind = self.pool[stock]
        normal = self.quantity(stock, kind, week, price, shelf)
        if kind == CHAIN:
            premium = self.quantity(stock, PREMIUM, week, price, shelf)
            return normal + premium * 0.94
        return normal

    def read_dealer_offers(self):
        for p in self.provinces:
            req = max(0, self.o.get('dealer_requests', {}).get(p, 0))
            cash = self.o.get('dealer_offers', {}).get(p, {})
            credit = self.o.get('credit_offers', {}).get(p, {})
            cash_n = min(req, cash.get('max_units', req))
            credit_n = min(req, credit.get('max_units', 0))
            cash_p = cash.get('unit_price_fen', 0)
            credit_p = credit.get('unit_price_fen', 0)
            warm = exp(0.57 * self.warm_at(p, self.week))
            row = req / warm, cash_n / warm, credit_n / warm, cash_p, credit_p
            old = self.h.dealer_flow.get(p, row)
            weight = 0.48 if self.week <= 4 else 0.34
            self.h.dealer_flow[p] = tuple(weight * a + (1 - weight) * b for a, b in zip(row, old))

    def credit_loss(self, p):
        pooled = (0.065 * 9500000 + self.h.global_losses) / (9500000 + self.h.global_mature)
        local = (pooled * 4700000 + self.h.credit_losses[p]) / (4700000 + self.h.credit_mature[p])
        past_due = sum(i['unpaid_fen'] for i in self.o.get('dealer_invoices', [])
                       if i.get('province') == p and i['due_week'] < self.week)
        past_due_ratio = past_due / (past_due + 2200000 + 0.27 * self.h.credit_mature[p])
        return clamp(local + 0.22 * past_due_ratio, 0.005, 0.86)

    def dealer(self, p, week):
        key = p, week
        if key in self.dealer_cache:
            return self.dealer_cache[key]
        req = max(0, self.o.get('dealer_requests', {}).get(p, 0))
        cash = self.o.get('dealer_offers', {}).get(p, {})
        credit = self.o.get('credit_offers', {}).get(p, {})
        cash_n, cash_p = min(req, cash.get('max_units', req)), cash.get('unit_price_fen', 0)
        credit_n, credit_p = min(req, credit.get('max_units', 0)), credit.get('unit_price_fen', 0)
        lag = max(1, credit.get('due_week', self.week + 3) - self.week)
        if week > self.week:
            warm_now = exp(0.57 * self.warm_at(p, self.week))
            warm_next = exp(0.57 * self.warm_at(p, week))
            r, c, d, cp, dp = self.h.dealer_flow.get(p, (0, 0, 0, 0, 0))
            mix = 0.66 ** (week - self.week)
            req = int((mix * req / warm_now + (1 - mix) * r) * warm_next)
            cash_n = min(req, int((mix * cash_n / warm_now + (1 - mix) * c) * warm_next))
            credit_n = min(req, int((mix * credit_n / warm_now + (1 - mix) * d) * warm_next))
            cash_p = max(0, mix * cash_p + (1 - mix) * cp - 90)
            credit_p = max(0, mix * credit_p + (1 - mix) * dp - 130)
        rate = 0.0042 if self.cash >= 1000000000 else 0.0085
        net_credit = credit_p * (1 - self.credit_loss(p)) / (1 + lag * rate)
        if week + lag > self.last + 8:
            net_credit = 0
        elif week + lag + 2 > self.last + 8:
            net_credit *= 0.90
        row = req, cash_n, cash_p, credit_n, net_credit, lag
        self.dealer_cache[key] = row
        return row

    def dealer_segments(self, p, week, minimum):
        req, cash_n, cash_p, credit_n, credit_p, lag = self.dealer(p, week)
        segments = [(cash_p, cash_n, 0), (credit_p, credit_n, lag)]
        result = []
        for price, qty, delay in sorted(segments, reverse=True):
            use = min(req, qty)
            if use > 0 and price > minimum:
                result.append((price, use, delay))
                req -= use
        return result


def read_receipt(m):
    h = m.h
    receipt = m.receipt
    week = receipt.get('week', 0)
    if not week or not h.snapshots or h.snapshots[-1]['week'] != week:
        return
    prev = h.snapshots[-1]
    for p, result in receipt.get('premium_bids', {}).items():
        if p not in prev['bids']:
            continue
        ratio, index, start = prev['bids'][p]
        won = bool(result.get('won'))
        h.auction_history.append((p, ratio, index, won))
        if won:
            h.event_wins.add((p, start))
            h.event_indices[p, start] = index
    for p, sold in receipt.get('wholesale_sold_units', {}).items():
        qty, face, due = prev['credit'].get(p, (0, 0, 0))
        qty = min(qty, sold)
        if qty > 0:
            h.credit_book[p].append((due, face * qty))
    for p in m.provinces:
        book = h.credit_book[p]
        keep = deque()
        for due, face in book:
            if due + 3 <= week:
                h.credit_mature[p] += face
                h.global_mature += face
            else:
                keep.append((due, face))
        h.credit_book[p] = keep
    for p, settlement in receipt.get('credit_settlement', {}).items():
        loss = settlement.get('written_off_fen', 0)
        h.credit_losses[p] += loss
        h.global_losses += loss
    h.refunds = 0.74 * h.refunds + 0.26 * sum(receipt.get('refund_fen', {}).values())
    signed = receipt.get('signed_by_channel', {})
    gross = receipt.get('signed_gross_fen', {})
    sold_by_pool = receipt.get('sold_units', {})
    wholesale = receipt.get('wholesale_sold_units', {})
    total_signed = [0] * 4
    exposures = defaultdict(lambda: [0, 0, 0])
    for name, row in prev['channels'].items():
        stock, kind = row
        qty = signed.get(name, 0)
        exposures[row][0] += qty
        exposures[row][1] += gross.get(name, 0)
        exposures[row][2] += receipt.get('returns_requested', {}).get(name, 0)
        total_signed[kind] += qty
    for name, qty in receipt.get('returns_requested', {}).items():
        kind = prev['channels'].get(name, (None, m.channel_kind.get(name)))[1]
        if kind is not None:
            h.return_units[kind] += qty
    h.signed_history.append(total_signed)
    if len(h.signed_history) >= 3:
        for kind, qty in enumerate(h.signed_history[-3]):
            h.return_exposure[kind] += qty
    for kind in range(4):
        h.price_info[kind][0] *= 0.985
        h.price_info[kind][1] *= 0.985
    actuals = {}
    for (stock, kind), latest in prev['sales'].items():
        p = m.province[stock]
        sales, amount, _ = exposures[stock, kind]
        if kind != CHAIN and kind != PREMIUM and not sales:
            sales = sold_by_pool.get(stock, 0)
        pool_sales = sold_by_pool.get(stock, sales)
        used = pool_sales + (wholesale.get(p, 0) if kind == ONLINE else 0)
        stock_limit = prev['stock'][stock]
        base, prediction, cap, quote, slope, trial = latest
        actual_price = (amount / sales) if sales and amount > 0 else quote
        match = 0
        if sales >= 5 and amount > 0:
            # The booked price identifies backlogged orders when fulfillment is delayed.
            distances = []
            for lag, candidate in enumerate(reversed(h.snapshots)):
                if lag > 2:
                    break
                past = candidate['sales'].get((stock, kind))
                if past is not None:
                    distances.append((abs(past[3] - actual_price), lag))
            if distances:
                error, possible_lag = min(distances)
                if error < 170 and abs(quote - actual_price) > 350:
                    match = possible_lag
                    h.lag_votes[kind][match] += min(2.0, sales / 60)
                elif error < 170 and any(d > 650 for d, _ in distances):
                    h.lag_votes[kind][0] += min(2.0, sales / 60)
        if match and match < len(h.snapshots):
            prior = h.snapshots[-1 - match]['sales'].get((stock, kind))
            if prior:
                base, prediction, _, _, slope, trial = prior
        if stock_limit <= 1 and not sales:
            continue
        if cap <= 0 and not sales:
            continue
        close_to_stock = used >= max(1, 0.93 * stock_limit - 1) or stock_limit <= 2
        close_to_cap = cap > 0 and sales >= max(1, cap * 0.935 - 1)
        if kind != ONLINE and (stock_limit <= 0 or cap <= 0) and sales:
            close_to_stock = True
        censored = close_to_stock or close_to_cap
        normal_base = base * change_price(actual_price, slope)
        adjusted_pred = prediction * change_price(actual_price, slope) / max(0.000045, change_price(quote, slope))
        if sales > 0 or not censored:
            h.fit[stock, kind].update(sales, normal_base, adjusted_pred, censored, week)
        if not censored and base > 0:
            actuals[stock, kind] = (sales, max(1.0, adjusted_pred), actual_price)
        if trial and not censored and base > 0:
            anchor, delta = trial
            if abs(actual_price - (anchor + delta)) < 250 and adjusted_pred >= 9:
                x = delta / 10000
                at_anchor = adjusted_pred * change_price(anchor, slope) / max(0.000045, change_price(actual_price, slope))
                smooth = max(1.0, min(5.0, at_anchor * 0.05))
                residual = log((sales + smooth) / (at_anchor + smooth))
                weight = clamp(at_anchor / 50, 0.26, 1.36)
                for row in (h.price_info[kind], h.local_price_info[p, kind]):
                    row[0] -= weight * x * clamp(residual, -1.30, 1.30)
                    row[1] += weight * x * x * at_anchor / (at_anchor + smooth)
    learn_media(m, prev, actuals)


def pool_learning(m):
    by_kind = [[] for _ in range(4)]
    for (stock, kind), fit in m.h.fit.items():
        if fit.count >= 0.42 and fit.last_week >= m.week - 16 and stock in m.pool:
            by_kind[kind].append(fit.level)
    for kind, levels in enumerate(by_kind):
        if levels:
            m.pooled_level[kind] = clamp(median(levels) * len(levels) / (len(levels) + 4), -2.85, 3.1)
    for p in m.provinces:
        now = m.rival_prices.get(p, REGULAR)
        _, previous = m.h.rival.get(p, (REGULAR, REGULAR))
        m.h.rival[p] = (now, 0.87 * previous + 0.13 * now)


def delivered_cost(m, stock, kind, week):
    # Returns that pass inspection can displace a future purchase.
    usable = clamp((m.last - week - 1) / 4, 0, 1)
    return m.stocks[stock]['unit_price_fen'] * (1 - usable * 0.69 * m.return_rate(kind))


def retail_pools(m, p):
    for kind, stock in m.keys[p].items():
        yield stock, kind
        if kind == CHAIN:
            yield stock, PREMIUM


def choose_reference(m):
    m.target = {}
    m.liquidity_need = 0
    m.test_prices = {}
    m.local_value = {}
    future = min(m.last, m.week + 2)
    for p in m.provinces:
        rows = []
        for stock, kind in retail_pools(m, p):
            cap = m.capacity(stock, kind, future)
            if cap <= 0:
                continue
            normal = m.demand(stock, kind, future, REGULAR)
            if normal <= 0:
                continue
            cost = delivered_cost(m, stock, kind, future)
            fee = m.fee(stock, kind)
            paid = 1 - m.return_rate(kind)
            slope = m.slope(p, kind)
            rows.append((stock, cap, normal, cost, fee, paid, slope, kind))
        best, target = -1e30, REGULAR
        knowledge = m.h.price_info[ONLINE][1]
        min_price = 22500 if knowledge < 0.52 else 20200
        max_price = 34400 if knowledge < 0.42 else (41100 if knowledge < 1.42 else 51500)
        for quote in range(min_price, max_price + 1, 400):
            objective = 0
            for stock, cap, normal, cost, fee, paid, slope, kind in rows:
                q = normal * change_price(quote, slope)
                units = min(q, cap) * (1 - 0.055 * min(q / cap, cap / max(q, 0.01)) ** 4)
                objective += units * (paid * (quote - fee) - cost)
            if objective > best:
                best, target = objective, quote
        if not rows:
            target = REGULAR
        confidence = clamp(knowledge / 2.5, 0, 1)
        weight = 0.36 + 0.60 * confidence
        target = round(REGULAR + weight * (target - REGULAR))
        m.target[p] = target
        m.local_value[p] = max(0, best)
        for stock, cap, normal, cost, fee, paid, slope, kind in rows:
            q = min(cap, normal * change_price(target, slope))
            turn = clamp(m.stocks[stock]['lead_weeks'] + m.payout_lag(stock, kind), 1, 8)
            m.liquidity_need += cost * q * (1.35 + 0.22 * turn)
        for value, units, delay in m.dealer_segments(p, future, 16000):
            m.liquidity_need += 15400 * units * (1.05 + 0.20 * delay)
    income = 0
    for key in ('receivables_fen', 'premium_refunds_fen'):
        for t, v in m.o.get(key, {}).items():
            if int(t) <= m.week + 2:
                income += max(0, v) * (0.80 if int(t) == m.week + 1 else 0.43)
    m.income = income
    m.tightness = clamp(m.liquidity_need / max(1, m.cash + income) - 0.43, 0, 1)


def allocate_dealers(m):
    m.dealer_delivery = defaultdict(int)
    credit_used = 0
    credit_cap = (0.10 if m.h.global_mature < 30000000 else 0.32) * (m.cash + 0.60 * m.income)
    credit_cap += 12000000
    priorities = []
    for p in m.provinces:
        m.action['dealer_limits'][p] = 0
        stock = m.keys[p].get(ONLINE)
        if not stock:
            continue
        req, cn, cp, dn, dp, lag = m.dealer(p, m.week)
        if req <= 0 or m.stocks[stock]['free_units'] <= 0:
            continue
        priorities.append((dp - max(cp, 15000), p))
    for _, p in sorted(priorities, reverse=True):
        stock = m.keys[p][ONLINE]
        info = m.stocks[stock]
        cost = info['unit_price_fen']
        available = info['free_units']
        price = m.price_now(p)
        net_direct = m.net(stock, ONLINE, price)
        direct = m.quantity(stock, ONLINE, m.week)
        req, cn, cp, dn, dp, lag = m.dealer(p, m.week)
        max_week = min(m.last, m.week + max(0, info['lead_weeks'] - 1))
        lead_demand, on_route = direct, 0
        for week in range(m.week + 1, max_week + 1):
            lead_demand += m.quantity(stock, ONLINE, week, m.target[p])
            on_route += m.arrivals[stock].get(week, 0)
        wanted = max(direct, lead_demand - on_route)
        future_sales = 0
        if m.week >= m.last - 5:
            future_sales = sum(m.quantity(stock, ONLINE, week, m.target[p])
                               for week in range(m.week + 1, m.last + 1))
        # Give priority to good credit offers only after allowing for bad debt and time to collection.
        unknown = 1 / (1 + m.h.global_mature / 28000000 + m.h.credit_mature[p] / 3600000)
        dp -= (220 + 600 * unknown + 470 * m.tightness) * min(1.0, lag / 2.0)
        segments = [(cp, cn, False), (dp, dn, True)]
        for value, limit, credit in sorted(segments, reverse=True):
            if limit <= 0 or req <= 0 or available <= 0 or value <= 0:
                continue
            if credit:
                if dp < cost + 250 and m.week < m.last - 1:
                    continue
                if m.week < m.last - 2:
                    limit = min(limit, max(0, int((credit_cap - credit_used) / max(1, cost))))
            if value < cost + (140 if credit else 30):
                if m.week < m.last - 5:
                    continue
                # Clearance is justified only for inventory not needed by later direct orders.
                safe = (1.25 * future_sales + 1.08 * direct - info['in_transit_units'])
                if value < cost * 0.72 and m.week < m.last - 1:
                    safe += 0.9 * direct
                limit = min(limit, max(0, int(available - safe)))
            if net_direct > value:
                ratio = clamp((net_direct - value) / max(1300, net_direct - cost), 0, 1)
                protect = (0.59 + 0.64 * ratio) * wanted
                if m.week == m.last:
                    protect = direct * (0.54 + 0.52 * ratio)
                protect *= 1 - (0.18 * m.tightness if not credit else 0)
                limit = min(limit, max(0, int(available - protect)))
            use = max(0, int(min(available, req, limit)))
            if not use:
                continue
            if credit:
                m.action['credit_units'][p] = use
                credit_used += use * cost
            else:
                m.action['dealer_limits'][p] = use
            req -= use
            available -= use
            m.dealer_delivery[stock] += use


def expected_open(m, stock, week):
    remain = max(0, m.stocks[stock]['free_units'] - m.dealer_delivery.get(stock, 0))
    for t in range(m.week, week):
        sales = m.pool_quantity(stock, t)
        remain = max(0.0, remain - sales) + m.arrivals[stock].get(t + 1, 0)
    return remain


def choose_prices(m):
    if m.week >= m.last:
        return
    next_week = m.week + 1
    left = m.last - next_week
    terms = m.o.get('promotion_terms', {})
    low = max(1, terms.get('min_price_fen', 0))
    high = max(low, terms.get('max_price_fen', 9007199254740991))
    by_size = sorted(m.provinces, key=lambda p: (m.short[p] in TRIAL, m.pop_ratio[p]))
    rng = Random(72143 + m.week * 71)
    jitter = {}
    for i in range(0, len(by_size), 2):
        direction = 1 if rng.random() < 0.5 else -1
        activate = rng.random()
        for j, p in enumerate(by_size[i:i + 2]):
            jitter[p] = (direction * (1 - 2 * j), activate)
    for p in m.provinces:
        center = m.target[p]
        rows = []
        ready = 0
        for stock, kind in retail_pools(m, p):
            cap = m.capacity(stock, kind, next_week)
            if cap <= 0:
                continue
            base = m.demand(stock, kind, next_week, center)
            if base <= 0:
                continue
            info = m.stocks[stock]
            carry = expected_open(m, stock, next_week)
            can_buy = info['max_buy_units'] if info['lead_weeks'] <= 1 else 0
            if carry + can_buy < 1 and not info['in_transit_units']:
                continue
            fee = m.fee(stock, kind)
            pay = 1 - m.return_rate(kind)
            unit = delivered_cost(m, stock, kind, next_week)
            avail = carry + can_buy
            if kind == PREMIUM or (kind == CHAIN and m.event(p, next_week) is not None):
                joint = max(1, m.pool_quantity(stock, next_week, center))
                share = min(1.0, min(base, cap) / joint)
                avail *= share
                carry *= share
            surplus = 0
            if left < 6:
                later = 0
                for t in range(next_week + 1, m.last + 1):
                    later += m.quantity(stock, kind, t, center)
                surplus = max(0, carry - 1.03 * later)
            alternative = 0
            if kind == ONLINE and surplus > 0:
                deals = m.dealer_segments(p, next_week, 0)
                if deals:
                    alt_price = max(r[0] for r in deals)
                    alt_qty = sum(r[1] for r in deals)
                    alternative = min(unit, alt_price * 0.85) * clamp(alt_qty / max(1, surplus), 0, 1)
            available = min(cap, max(0, avail))
            slope = m.slope(p, kind)
            readiness = min(1, available / max(0.1, base))
            ready += min(cap, base) * readiness
            rows.append((base, available, fee, pay, unit, slope, surplus, alternative))
        anchor = center
        if rows and ready > 0:
            # A scarce allocation is more valuable than its replacement cost. In the final
            # weeks only the portion that cannot be sold later has a lower opportunity cost.
            best = -1e100
            for offset in range(-11500 if left < 4 else -3000, 9501, 500):
                quote = center + offset
                if quote < (13900 if left < 2 else 19600):
                    continue
                value = 0
                for base, limit, fee, pay, cost, slope, surplus, alt in rows:
                    demand = base * exp(-slope * offset / 10000)
                    qty = min(limit, demand)
                    if qty <= 0:
                        continue
                    qty *= 1 - 0.06 * min(demand / max(0.01, limit), limit / max(0.01, demand)) ** 4
                    value += qty * (pay * (quote - fee) - cost * (1 + m.tightness * 0.06))
                    value += min(qty, surplus) * (cost - alt)
                if value > best:
                    best, anchor = value, quote
            weight = 0.45 + 0.45 * clamp(m.h.price_info[ONLINE][1] / 1.35, 0, 1)
            if left <= 2:
                weight = 0.94
            anchor = round(center + weight * (anchor - center))
        direction, draw = jitter[p]
        measured = m.h.price_info[ONLINE][1]
        if measured < 0.95 and m.week < 13:
            amplitude, chance = 3650, 0.86
        elif measured < 3.1 and m.week < 24:
            amplitude, chance = 2700, 0.44
        else:
            amplitude, chance = 1820, 0.21
        if draw < chance and left >= 4 and anchor <= center + 3300:
            delta = amplitude * direction
            if 21400 <= anchor + delta <= 52200:
                m.test_prices[p] = (anchor, delta)
                anchor += delta
        quote = int(clamp(anchor, low, high))
        if quote != REGULAR:
            m.action['promotion'][p] = quote


def contribution(m, stock, kind, week, price, shelf=None, event_index=None):
    lag = projected_lag(m, stock, kind, week)
    if week + lag > m.last + 8:
        return 0.0, 0.0
    margin = m.net(stock, kind, price) - delivered_cost(m, stock, kind, week)
    return m.quantity(stock, kind, week, price, shelf, event_index), max(0.0, margin)


def projected_lag(m, stock, kind, week):
    key = stock, kind, week
    if key in m.lags:
        return m.lags[key]
    names = m.channels[stock, kind] or m.channels[stock, m.pool[stock]]
    total = 0
    for name in names:
        notice = m.notices.get(name, ()) + m.notices.get(name.rpartition('/')[2], ())
        lag = m.terms[name]['payout_lag']
        latest = max((row for row in notice if m.week < row[0] <= week), default=None)
        if latest:
            lag = latest[2]
        total += lag
    value = total / len(names) if names else 2
    m.lags[key] = value
    return value


def liquidity_reserve(m):
    display = sum(m.kept[key] * row['display_fee_fen'] for key, row in m.outlets.items())
    income_next = m.o.get('receivables_fen', {}).get(str(m.week + 1), 0)
    buffer = 1800000 + 1.65 * m.h.refunds + 1.2 * display - 0.55 * max(0, income_next)
    if m.week < 40:
        buffer += min(0.0075 * m.cash, 15000000)
    m.reserve = int(clamp(buffer, 0, max(0, m.remaining) * 0.17))


def keep_shops(m):
    for key, row in m.outlets.items():
        n, weekly = row['listed'], row['display_fee_fen']
        stock = row.get('stock', key)
        if n <= 0 or weekly <= 0 or stock not in m.pool:
            continue
        kind, p = m.pool[stock], m.province[stock]
        fit = m.h.fit[stock, kind]
        runway = m.last - m.week
        if fit.count < 1.3 and m.week <= 5 and weekly < 60000:
            continue
        backlog = m.stocks[stock]['free_units'] + m.stocks[stock]['in_transit_units']
        future = min(m.last, m.week + 7)
        assess = list(range(m.week, future + 1))
        fees = 1.0
        weights = [1.0]
        for t in assess[1:]:
            discount = 0.86 ** (t - m.week)
            weights.append(discount)
            fees += discount
        if runway >= 11 and weekly * 8 < row['listing_fee_fen']:
            seasonal = range(m.week + 10, min(m.last, m.week + 24) + 1, 3)
            later = max(seasonal, key=lambda t: m.warm_at(p, t), default=future)
            if later > future:
                assess.append(later)
                weights.append(0.83 if fit.count > 1 else 0.48)
        values = []
        step = max(1, (n + 15) // 16)
        counts = [0, *range(step, n, step), n]
        for k in counts:
            value = -k * weekly * fees
            for t, weight in zip(assess, weights):
                quote = m.price_now(p) if t == m.week else m.target[p]
                base_q, base_profit = contribution(m, stock, kind, t, quote, k)
                premium_q, premium_profit = (0, 0)
                if kind == CHAIN:
                    premium_q, premium_profit = contribution(m, stock, PREMIUM, t, quote, k)
                if t == m.week:
                    on_hand = m.stocks[stock]['free_units']
                    if m.stocks[stock]['lead_weeks'] == 0:
                        on_hand += m.stocks[stock]['max_buy_units']
                    scale = min(1, on_hand / max(1, base_q + premium_q))
                elif runway < 5:
                    supply = backlog + max(0, t - m.week - m.stocks[stock]['lead_weeks'] + 1) * m.stocks[stock]['max_buy_units']
                    scale = min(1, supply / max(1, (base_q + premium_q) * (t - m.week + 1)))
                else:
                    scale = 1
                if t <= m.week + 2 and backlog > 0:
                    # Unsold offline stock has limited alternative outlets.
                    base_profit += min(delivered_cost(m, stock, kind, t) * 0.24,
                                       backlog * 440 / max(1, base_q))
                value += weight * scale * (base_q * base_profit + 0.94 * premium_q * premium_profit)
            if runway >= 8:
                value += k * weekly * min(1.15, row['listing_fee_fen'] / max(1, weekly * 13))
            values.append((value, k))
        best, keep = max(values)
        original = values[-1][0]
        if keep < n and best - original > max(1500, (n - keep) * weekly * (0.10 if runway < 7 else 0.22)):
            m.kept[key] = keep
            m.action['outlets'][key] = {'withdraw': n - keep}
    display = sum(m.kept[key] * row['display_fee_fen'] for key, row in m.outlets.items())
    if display > m.cash:
        by_cost = sorted(m.outlets, key=lambda key: m.outlets[key]['display_fee_fen'], reverse=True)
        for key in by_cost:
            weekly = m.outlets[key]['display_fee_fen']
            if weekly <= 0 or not m.kept[key]:
                continue
            cut = min(m.kept[key], (display - m.cash + weekly - 1) // weekly)
            m.kept[key] -= cut
            m.action['outlets'].setdefault(key, {})['withdraw'] = m.outlets[key]['listed'] - m.kept[key]
            display -= cut * weekly
            if display <= m.cash:
                break
    m.spend(display)
    liquidity_reserve(m)


def expansion_value(m, stock, kind, due, extra):
    p = m.province[stock]
    row = m.outlets[m.store_key[stock]]
    fit = m.h.fit[stock, kind]
    weekly = row['display_fee_fen']
    store_fee = row['listing_fee_fen']
    confidence = min(1.0, 0.72 + 0.082 * fit.count)
    price = m.target[p]
    terminal = m.last
    cumulative, peak, recent = 0.0, 0.0, 0.0
    for t in range(due, terminal + 1):
        current = m.shelf(stock, t)
        without, margin = contribution(m, stock, kind, t, price, current)
        with_extra, _ = contribution(m, stock, kind, t, price, current + extra)
        supplier_cap = m.stocks[stock]['max_buy_units']
        reachable = max(without, supplier_cap * 0.97)
        extra_q = max(0, min(reachable, with_extra) - without)
        sale_profit = extra_q * margin * confidence * (0.94 if current <= 3 else 0.87)
        weekly_net = sale_profit - extra * weekly
        cumulative += weekly_net * (0.986 ** (t - m.week))
        peak = max(peak, cumulative)
        if t < due + 3:
            recent += weekly_net
    if recent < -0.32 * max(1.0, extra * store_fee):
        peak += 0.32 * recent
    return peak


def expand_shops(m):
    projects = []
    for key, row in m.outlets.items():
        stock = row.get('stock', key)
        if stock not in m.pool:
            continue
        kind, p = m.pool[stock], m.province[stock]
        due = m.week + max(1, row['listing_lag'])
        open_window = m.last - due + 1
        if open_window < 5:
            continue
        candidates = row['remaining_candidates']
        if candidates > 0 and open_window >= max(10, row['sign_lag'] + 5):
            m.action['outlets'].setdefault(key, {})['sign'] = candidates
        available = row['signed'] - row['listed'] + m.action['outlets'].get(key, {}).get('withdraw', 0) - row['pending_listing']
        if available <= 0 or m.action['outlets'].get(key, {}).get('withdraw', 0):
            continue
        fit = m.h.fit[stock, kind]
        installed = m.shelf(stock, due)
        if row['pending_listing'] > 0 and fit.count < 1.6:
            continue
        cap = 6 if installed == 0 else max(4, min(42, 5 + installed // 2))
        if fit.count >= 4:
            cap = max(11, min(95, installed + 7))
        cap = min(cap, available)
        fee = row['listing_fee_fen']
        if fee < 0 or cap <= 0:
            continue
        best = None
        sizes = set(min(cap, n) for n in (1, 3, 6, 11, 22, 40, 65, cap))
        for batch in sorted(sizes):
            worth = expansion_value(m, stock, kind, due, batch)
            bill = fee * batch
            hurdle = 1.09 + 0.22 * m.tightness if fit.count >= 2 else 1.17 + 0.19 * m.tightness
            surplus = worth - hurdle * bill
            if installed <= 2 and fit.count < 1 and open_window >= 27 and batch <= 3:
                # A small launch measures store demand before committing the wider network.
                surplus += min(0.48 * bill, m.local_value[p] * 0.36)
            if surplus > 0 and (best is None or surplus > best[0]):
                best = surplus, key, batch, bill
        if best:
            projects.append(best)
    excess = max(0, m.available() + 0.32 * m.income - m.liquidity_need * (0.54 + 0.32 * m.tightness))
    budget = min(m.available(), int(excess * 0.21 + m.cash * (0.018 - 0.013 * m.tightness)))
    ranks = sorted(projects, key=lambda row: row[0] / max(100, row[3]) ** 0.80, reverse=True)
    for _, key, qty, bill in ranks:
        fee = m.outlets[key]['listing_fee_fen']
        count = min(qty, budget // fee) if fee else qty
        if count <= 0:
            continue
        bill = count * fee
        m.action['outlets'].setdefault(key, {})['list'] = count
        m.spend(bill)
        budget -= bill


def purchase_profile(m, stock, week):
    p, kind = m.province[stock], m.pool[stock]
    cost = m.stocks[stock]['unit_price_fen']
    lead = m.stocks[stock]['lead_weeks']
    quote = m.own_price(p, week)
    remaining_weeks = m.last - week
    plan = []
    kinds = (CHAIN, PREMIUM) if kind == CHAIN else (kind,)
    for entry in kinds:
        cap = m.capacity(stock, entry, week)
        qty, margin = contribution(m, stock, entry, week, quote)
        if cap <= 0 or margin <= 0:
            continue
        if entry == PREMIUM:
            qty *= 0.92
        fit = m.h.fit[stock, entry]
        exposure = fit.count
        lead_cost = min(10.0, lead + projected_lag(m, stock, entry, week))
        margin -= cost * m.tightness * (0.006 + 0.003 * lead_cost)
        if margin <= 0:
            continue
        if remaining_weeks <= 1:
            core = qty * (0.95 if remaining_weeks == 0 else 1.02)
            buffer = 0.0 if remaining_weeks == 0 else 0.08 * qty
        else:
            core = qty
            uncertainty = 0.15 + 0.47 * fit.error + 0.16 / (1 + exposure)
            uncertainty += 0.11 * min(3, fit.stockouts)
            if exposure < 1.25 and m.week <= 12 and qty > 1:
                room = 2.0 + 0.38 * min(3, lead) if entry == ONLINE else 1.72 + 0.22 * min(3, lead)
                trial = min(cap, qty * room, max(qty * 1.38, sqrt(qty * cap) * 0.68))
                uncertainty = max(uncertainty, (trial / qty - 1) if qty else 0)
                if entry != ONLINE:
                    key = m.store_key.get(stock)
                    outlet = m.outlets.get(key, {})
                    run_size = m.shelf(stock, week) * min(14, max(2, outlet.get('units_per_outlet', 8) * 0.46))
                    uncertainty = max(uncertainty, min(1.55, max(0, run_size / qty - 1)))
            buffer = min(max(0.0, cap - core) + 0.12 * core, max(0.0, uncertainty * core))
            if remaining_weeks <= 4:
                buffer *= 0.48 + 0.10 * remaining_weeks
        plan.append((core, buffer, margin, lead_cost))
    if kind == ONLINE:
        req, cash_n, cash_p, credit_n, credit_p, lag = m.dealer(p, week)
        unknown = 1 / (1 + m.h.global_mature / 28000000 + m.h.credit_mature[p] / 3600000)
        credit_p -= (240 + 620 * unknown + 490 * m.tightness) * min(1, lag / 2)
        minimum = cost + 110 + 180 * m.tightness
        if m.week == 1:
            minimum += 250
        for price, qty, delay in sorted(((cash_p, cash_n, 0), (credit_p, credit_n, lag)), reverse=True):
            qty = min(qty, req)
            if qty <= 0 or price <= minimum:
                continue
            req -= qty
            confidence = (0.86 if delay == 0 else 0.59 + 0.23 * (1 - unknown))
            confidence *= clamp(0.62 + (price - minimum) / 3300, 0.66, 1.13)
            if remaining_weeks <= 3:
                confidence *= 0.72 + 0.065 * remaining_weeks
            plan.append((confidence * qty, 0.10 * qty if not delay and remaining_weeks > 3 else 0,
                         price - cost, lead + delay))
    return plan


def buy_inventory(m):
    tranches = []
    for stock, row in m.stocks.items():
        if stock not in m.pool:
            continue
        limit, cost = row['max_buy_units'], row['unit_price_fen']
        lead = max(0, row['lead_weeks'])
        arrival = m.week + lead
        if limit <= 0 or cost < 0 or arrival > m.last:
            continue
        kind, p = m.pool[stock], m.province[stock]
        available = max(0, row['free_units'] - m.dealer_delivery.get(stock, 0))
        for t in range(m.week, arrival):
            direct = m.pool_quantity(stock, t)
            if t == m.week:
                forecast = direct
            else:
                forecast = sum(x[0] for x in purchase_profile(m, stock, t))
            available = max(0.0, available - forecast) + m.arrivals[stock].get(t + 1, 0)
        profile = purchase_profile(m, stock, arrival)
        if not profile:
            continue
        received_next = m.arrivals[stock].get(arrival + 1, 0)
        received_soon = received_next + m.arrivals[stock].get(arrival + 2, 0)
        normal = sum(x[0] for x in profile)
        if normal <= 0:
            continue
        extra = sum(x[1] for x in profile)
        # Hold a small reserve around replenishment, with more coverage if supply will bind.
        tomorrow = purchase_profile(m, stock, arrival + 1) if arrival < m.last else []
        next_need = max(0.0, sum(x[0] for x in tomorrow) - received_next)
        cap_slack = max(0.0, next_need - limit * 0.88)
        optional = max(0, extra - max(0, received_soon - next_need) * 0.72)
        optional += min(0.46 * normal, cap_slack) if arrival < m.last - 1 else 0
        if arrival < m.last - 2 and (m.week <= lead + 3 or m.h.fit[stock, kind].stockouts):
            optional += min(0.40 * next_need, 0.42 * normal)
        max_use = normal + next_need + (0.35 * next_need if arrival < m.last - 2 else 0)
        target = min(normal + optional, max_use) if arrival < m.last else normal
        if arrival == m.last and m.week < m.last:
            target *= 0.92
        core_qty = max(0, min(limit, int(normal - available + 0.48)))
        total_qty = max(0, min(limit, int(target - available + 0.48)))
        core_qty = min(core_qty, total_qty)
        if total_qty <= 0:
            continue
        turn_cost = sum(q * delay for q, _, _, delay in profile) / normal
        unit_value = sum(q * margin for q, _, margin, _ in profile) / normal
        rank = (unit_value / max(cost, 100)) / (1 + (0.19 + 0.32 * m.tightness) * turn_cost)
        if kind != ONLINE and m.shelf(stock, arrival) > 0 and m.week <= 6:
            rank *= 1.18
        if core_qty:
            tranches.append((rank, stock, core_qty, cost))
        if total_qty > core_qty:
            sample = m.h.fit[stock, kind]
            option = 0.43 + 0.12 * (m.week <= 6 or sample.stockouts > 0)
            tranches.append((rank * option, stock, total_qty - core_qty, cost))
    for _, stock, target, cost in sorted(tranches, reverse=True):
        count = min(target, m.available() // cost) if cost else target
        if count > 0:
            m.action['buy'][stock] = m.action['buy'].get(stock, 0) + count
            m.spend(count * cost)


def opponent_cdf(ratio, index, strength):
    center = strength * clamp((index / 100) ** 0.32, 0.73, 1.52)
    z = clamp(log(max(0.01, ratio) / center) / 0.25, -15, 15)
    return 0.06 + 0.925 / (1 + exp(-z))


def opponent_weights(m, p, index):
    modes = ((0.93, 0.15), (1.20, 0.37), (1.53, 0.34), (2.02, 0.14))
    weights = []
    for strength, prior in modes:
        evidence = log(prior)
        for province, tested, other_index, won in m.h.auction_history:
            similarity = exp(-0.64 * abs(log(index / other_index)))
            weight = 1.45 if province == p else 0.15 * similarity
            chance = opponent_cdf(tested, other_index, strength)
            evidence += weight * log(chance if won else 1 - chance)
        weights.append((strength, evidence))
    scale = max(v for _, v in weights)
    mass = sum(exp(v - scale) for _, v in weights)
    return [(s, exp(v - scale) / mass) for s, v in weights]


def event_value(m, p, row):
    stock = m.keys[p].get(CHAIN)
    if not stock or stock not in m.store_key:
        return 0.0
    plant = m.stocks[stock]
    index = row['last_event_index']
    q_fit = m.h.fit[stock, PREMIUM]
    store_fit = m.h.fit[stock, CHAIN]
    start = row['opens_week']
    end = min(m.last, row['last_week'])
    base_stock = max(0, plant['free_units'] + plant['in_transit_units'] - 2 * m.pool_quantity(stock, m.week))
    supply = 0.93 * plant['max_buy_units'] + min(plant['max_buy_units'], base_stock) / max(1, end - start + 1)
    value = 0.0
    for t in range(start, end + 1):
        n = m.shelf(stock, t)
        if not n:
            continue
        price = m.target[p]
        base, base_margin = contribution(m, stock, CHAIN, t, price, n)
        event, event_margin = contribution(m, stock, PREMIUM, t, price, n, index)
        event = min(event, max(0.0, supply - 0.82 * base))
        displaced = 0.16 * min(base, event)
        value += (event * event_margin - displaced * base_margin) * (0.993 ** (t - m.week))
    evidence = clamp(0.72 + 0.046 * q_fit.count + 0.013 * store_fit.count, 0.69, 0.97)
    return max(0.0, value * evidence)


def choose_auctions(m):
    projects = []
    for p, row in m.o.get('premium_auctions', {}).items():
        if p not in m.keys or row['last_week'] > m.last:
            continue
        value = event_value(m, p, row)
        floor = row['floor_fen']
        deposit = row['deposit_fen']
        if value < max(30000, 1.11 * floor):
            continue
        index = row['last_event_index']
        scale = max(1, floor)
        max_bid = min(int(0.88 * value), m.available() - deposit)
        if max_bid < floor:
            continue
        options = {floor, floor + 1, max_bid}
        options.update(int(scale * ratio) + 1 for ratio in
                       (1.05, 1.10, 1.17, 1.24, 1.32, 1.43, 1.55, 1.70, 1.88, 2.10, 2.35, 2.70, 3.10))
        if floor < value * 0.04:
            options.update((int(0.061 * value), int(0.12 * value)))
        weights = opponent_weights(m, p, index)
        best = (0.0, 0)
        for bid in sorted(options):
            if not floor <= bid <= max_bid:
                continue
            probability = sum(w * opponent_cdf(bid / scale, index, strength) for strength, w in weights)
            freeze = (0.004 + 0.016 * m.tightness) * (bid + deposit + 5 * probability * deposit)
            expected = probability * (value - bid) - freeze
            best = max(best, (expected, bid))
        if best[0] > max(12000, 0.025 * (best[1] + deposit)):
            projects.append((best[0], p, best[1], deposit))
    ceiling = min(m.available(), int(0.28 * m.cash + 0.10 * m.income))
    if m.tightness > 0.35:
        ceiling = int(ceiling * (1 - 0.60 * m.tightness))
    for value, p, bid, deposit in sorted(projects, key=lambda row: row[0] / max(1, row[2] + row[3]) ** 0.56, reverse=True):
        cost = bid + deposit
        if cost <= ceiling:
            m.action['premium_bids'][p] = bid
            m.spend(cost)
            ceiling -= cost


def collect_notices(m):
    m.notices = defaultdict(tuple)
    m.lags = {}
    for notice in m.o.get('macro_notices', []):
        effective = notice.get('effective_week', 0)
        if effective > m.week and notice.get('published_week', 0) <= m.week:
            channel = notice.get('channel', '')
            version = str(notice.get('version', ''))
            lag = notice.get('settlement_lag', 2)
            m.notices[channel] += ((effective, version, lag),)


def checked_action(m):
    action = m.action
    cash = m.cash
    for key, row in m.outlets.items():
        choice = action['outlets'].get(key, {})
        withdraw = min(row['listed'], max(0, int(choice.get('withdraw', 0))))
        weekly = row['display_fee_fen']
        if weekly and (row['listed'] - withdraw) * weekly > cash:
            withdraw = row['listed'] - cash // weekly
        cash -= (row['listed'] - withdraw) * weekly
        if withdraw:
            action['outlets'].setdefault(key, {})['withdraw'] = withdraw
    for key, count in list(action['buy'].items()):
        row = m.stocks[key]
        price = row['unit_price_fen']
        count = min(max(0, int(count)), row['max_buy_units'])
        if price:
            count = min(count, cash // price)
        cash -= count * price
        if count:
            action['buy'][key] = count
        else:
            del action['buy'][key]
    for key, choice in list(action['outlets'].items()):
        row = m.outlets[key]
        withdraw = choice.get('withdraw', 0)
        sign = min(row['remaining_candidates'], max(0, int(choice.get('sign', 0))))
        room = max(0, row['signed'] - row['listed'] + withdraw - row['pending_listing'])
        count = min(room, max(0, int(choice.get('list', 0))))
        fee = row['listing_fee_fen']
        if fee:
            count = min(count, cash // fee)
        cash -= count * fee
        result = {field: qty for field, qty in (('withdraw', withdraw), ('sign', sign), ('list', count)) if qty > 0}
        if result:
            action['outlets'][key] = result
        else:
            del action['outlets'][key]
    for p, bid in list(action['premium_bids'].items()):
        row = m.o['premium_auctions'][p]
        if row['floor_fen'] <= bid and bid + row['deposit_fen'] <= cash:
            cash -= bid + row['deposit_fen']
        else:
            del action['premium_bids'][p]
    authorization = max(0, m.o.get('media_budget_fen', 0))
    for key, qty in list(action['media'].items()):
        row = m.o['media'][key]
        price = row['price_fen']
        qty = min(row['max_contacts'], max(0, int(qty)))
        if price:
            qty = min(qty, cash // price, authorization // price)
        cash -= qty * price
        authorization -= qty * price
        if qty:
            action['media'][key] = qty
        else:
            del action['media'][key]
    return {name: values for name, values in action.items() if values}


def remember_opening(m, action):
    h = m.h
    snap = {'week': m.week, 'sales': {}, 'stock': {}, 'bids': {}, 'credit': {}, 'media': {},
            'channels': {}, 'margin': {}}
    for name, kind in m.channel_kind.items():
        snap['channels'][name] = m.terms[name]['stock'], kind
    for key, row in m.stocks.items():
        size = action.get('buy', {}).get(key, 0)
        lead = max(0, row['lead_weeks'])
        future = {t: qty for t, qty in m.arrivals[key].items() if qty > 0}
        if size and lead > 0:
            due = m.week + lead
            future[due] = future.get(due, 0) + size
        h.orders[key] = future
        snap['stock'][key] = row['free_units'] + (size if lead == 0 else 0)
    for p in m.provinces:
        price = m.price_now(p)
        for stock, kind in retail_pools(m, p):
            store = m.store_key.get(stock)
            step = action.get('outlets', {}).get(store, {})
            shelf = m.outlets[store]['listed'] - step.get('withdraw', 0) if store else 0
            base = m.baseline(stock, kind, m.week, shelf)
            if base <= 0:
                continue
            slope = m.slope(p, kind)
            prediction = base * exp(m.sales_level(stock, kind)) * change_price(price, slope)
            cap = m.capacity(stock, kind, m.week, shelf)
            snap['sales'][stock, kind] = (base, prediction, cap, price, slope, (h.price_trials or {}).get(p))
            snap['margin'][stock, kind] = contribution(m, stock, kind, m.week, price, shelf)[1]
    for p, bid in action.get('premium_bids', {}).items():
        row = m.o['premium_auctions'][p]
        snap['bids'][p] = bid / max(1, row['floor_fen']), row['last_event_index'], row['opens_week']
    for p, count in action.get('credit_units', {}).items():
        row = m.o['credit_offers'][p]
        snap['credit'][p] = count, row['unit_price_fen'], row['due_week']
    for key, count in action.get('media', {}).items():
        p, _, tag = key.partition('/')
        row = m.o['media'][key]
        snap['media'][p] = key, tag, count, row['price_fen']
    h.snapshots.append(snap)
    h.price_trials = m.test_prices
    h.previous = m.week
    h.action = action


def learn_media(m, prev, actuals):
    pass


def choose_media(m):
    pass


_HISTORY = History()


def decide(observation):
    global _HISTORY
    week = observation['week']
    if _HISTORY.previous is not None and week <= _HISTORY.previous:
        _HISTORY = History()
    m = Opening(_HISTORY, observation)
    read_receipt(m)
    for p, start in m.h.event_wins:
        if start + 7 >= week and not any(opens == start for opens, _ in m.awards[p]):
            m.awards[p].append((start, start + 7))
    collect_notices(m)
    m.read_research()
    m.read_capacities()
    pool_learning(m)
    m.read_dealer_offers()
    choose_reference(m)
    keep_shops(m)
    expand_shops(m)
    allocate_dealers(m)
    choose_prices(m)
    buy_inventory(m)
    choose_auctions(m)
    choose_media(m)
    action = checked_action(m)
    remember_opening(m, action)
    return action
