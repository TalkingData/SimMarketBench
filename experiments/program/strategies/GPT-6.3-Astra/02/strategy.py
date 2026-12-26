"""Operating policy for the four cleaning districts."""

import math


DISTRICTS = ('north', 'east', 'south', 'west')
CHANNELS = ('platform', 'voucher', 'community', 'crm')
SERVICES = ('ac', 'hood', 'home')
PRICE = {'ac': 18900, 'hood': 24900, 'home': 54900}
MATERIAL = {'ac': 1800, 'hood': 2400, 'home': 4500}
UNITS = {'ac': 3, 'hood': 4, 'home': 7}
FEE = {'platform': .10, 'voucher': .08, 'community': .04, 'crm': 0}
ELASTICITY = {'platform': 2.7, 'voucher': 3.6, 'community': 2.4, 'crm': 2.1}
ADS = ('platform', 'voucher')
CORE_WAGE = (550, 730, 910)
FLEX_WAGE = (1800, 2500, 3500)
SHARED_WAGE = (1600, 1780, 1960)
CORE_GUARANTEE = (16500, 18700, 20900)
PARTNER_GUARANTEE = (14000, 18000, 22000)
LAST_DAY = 182

_history = {district: [] for district in DISTRICTS}
_pending = None


def clamp(value, low, high):
    return min(high, max(low, value))


def product(plan, channel):
    return plan.get('products', {}).get(channel, plan['service'])


def relative_quote(quote, rival):
    return clamp(quote / (5600 + .44 * clamp(rival, 6500, 15000)), .52, 2.10)


def price_response(channel, relative):
    return math.exp(-ELASTICITY[channel] * (relative - 1)
                    - 15 * max(0, relative - 1.035) ** 2)


def roster_day(region, date, channel):
    """Count slots that fit complete visits for each individual service."""
    roster = region.get('shared_roster', {}).get(str(date), ())
    reserved = str(date) in region.get('reserved_saturdays', {})
    own_contract = region.get('property_contract', {}).get('owner') == 0
    jobs = dict.fromkeys(SERVICES, 0)
    cleaning_units = 0
    for number, tech in enumerate(roster):
        cleaning_units += tech.get('cleaning_units', 0)
        if number == 0 and reserved and (channel != 'community' or not own_contract):
            continue
        slots = tech.get('free_slots', '')
        start = 0
        for run in slots.split('0'):
            if run:
                first_travel = int(start > 0)
                for service in SERVICES:
                    if service != 'ac' and not tech.get('can_hood', False):
                        continue
                    spare = len(run) - first_travel - UNITS[service]
                    if spare >= 0:
                        next_visit = UNITS[service] + int(channel != 'community')
                        jobs[service] += 1 + spare // next_visit
            start += len(run) + 1
    return jobs, cleaning_units


def record_opening(observation):
    global _pending
    if _pending is None:
        return
    days = observation['day'] - _pending['day']
    if days <= 0:
        return
    for name, plan in _pending['action'].items():
        old = _pending['regions'][name]
        current = observation['regions'][name]
        _history[name].append({
            'end': observation['day'],
            'days': days,
            'start': _pending['day'],
            'plan': plan,
            'heat': old['heat'],
            'rival': old['rival_quote'],
            'owned': old.get('property_contract', {}).get('owner') == 0,
            'offers': old.get('ad_offers', {}),
            'addon': old.get('shared_dispatch_fen_per_halfhour', 0),
            'recruiting': old.get('property_recruiting', {}),
            'staff': current.get('staff', (0, 0)),
            'receipt': current.get('recent', {}),
        })


def funnel(row, channel):
    receipt = row['receipt']
    spend = receipt.get('spend_fen_' + channel, 0)
    qualified = receipt.get('qualified_' + channel, 0)
    booked = receipt.get('booked_' + channel, 0)
    no_slot = receipt.get('no_slot_' + channel, 0)
    if channel == 'community':
        spend -= receipt.get('property_recruiting_fee_fen', 0)
        qualified -= receipt.get('property_recruiting_qualified', 0)
        booked -= receipt.get('property_recruiting_booked', 0)
    return max(0, spend), max(0, qualified), max(0, booked), no_slot


class District:
    def __init__(self, observation, name):
        self.name = name
        self.index = DISTRICTS.index(name)
        self.day = observation['day']
        self.round = observation['round']
        self.region = observation['regions'][name]
        self.rival = clamp(self.region['rival_quote'] or 10000, 6500, 15000)
        self.reference = int(5600 + .44 * self.rival)
        self.owned = self.region.get('property_contract', {}).get('owner') == 0
        self.offers = self.region['ad_offers']
        self.vouchers = self.region.get('vouchers', 0)
        self.last = _history[name][-1] if _history[name] else None
        self.last_plan = self.last['plan'] if self.last else None
        self.local = [(row, math.exp(-(self.day - row['end']) / 19))
                      for row in reversed(_history[name][-12:])]
        self.samples = [(row, weight, True) for row, weight in self.local]
        for other in DISTRICTS:
            if other != name:
                self.samples.extend((row, .15 * math.exp(-(self.day - row['end']) / 20), False)
                                    for row in _history[other][-9:])
        latest = self.region.get('recent', {})
        self.rival_pay = clamp(latest.get('rival_pay_signal', 0 if self.last else 1), 0, 2)
        self.core, self.partner = self.region.get('staff', (0, 0))
        self.old_core, self.old_partner = (self.core, self.partner)
        if observation['monthly'] and self.last:
            for row, _ in self.local:
                if row['plan']['staff'] is None:
                    self.old_core, self.old_partner = row['staff']
                    break
        self.pay = self.last_plan['pay'] if self.last_plan else 0
        self.staff = [0, 0, 0] if observation['monthly'] else None
        self.addon = self.region.get('shared_dispatch_fen_per_halfhour', 0)
        self.open_slots = dict.fromkeys(SERVICES, 0.0)
        self.shared_booked = 0.0
        self.community_runs = {}
        self.events = {}
        weight_sum = 0.0
        for date in range(self.day, min(self.day + 9, LAST_DAY + 1)):
            jobs, used = roster_day(self.region, date, 'platform')
            weight = .66 if date == self.day else (1.0 if date < self.day + 6 else .72)
            for service in SERVICES:
                self.open_slots[service] += weight * jobs[service]
            self.shared_booked += weight * used
            weight_sum += weight
        for service in SERVICES:
            self.open_slots[service] /= max(1.0, weight_sum)
        self.shared_booked /= max(1.0, weight_sum)
        self.shared = (.64 * self.open_slots['ac'] * 3.7
                       + .30 * self.open_slots['hood'] * 4.7
                       + .06 * self.open_slots['home'] * 7.7)
        self.flow = {ch: self.channel_flow(ch) for ch in CHANNELS}
        self.acquisition = {ch: self.new_customers(ch) for ch in CHANNELS}
        self.realized = {ch: self.settled_return(ch) for ch in CHANNELS}
        self.responses = {}
        self.quote_slopes = self.fit_quote_slopes()
        self.strength = self.market_strength()
        self.economics = {}
        self.refund_rate = {}
        self.finish_rate = {}
        self.travel = {}
        for channel in CHANNELS:
            kept = refunded = completed = missed = travel = 0.0
            for row, weight in self.local:
                log = row['receipt']
                kept += weight * log.get('kept_' + channel, 0)
                refunded += weight * log.get('refund_' + channel, 0)
                completed += weight * log.get('completed_' + channel, 0)
                missed += weight * log.get('no_show_' + channel, 0)
                travel += weight * log.get('travel_units_' + channel, 0)
            self.refund_rate[channel] = clamp((1.4 + refunded) / (30 + kept + refunded), .012, .32)
            self.finish_rate[channel] = clamp((22 + completed) / (25 + completed + missed), .63, .98)
            initial_travel = .29 if channel == 'community' else .78
            self.travel[channel] = clamp((16 * initial_travel + travel) / (16 + completed), .04, 1.0)
        both = promoted = fallback_ac = fallback_total = 0.0
        for row, weight, _ in self.samples:
            receipt = row['receipt']
            advertised = {service: 0 for service in SERVICES}
            for channel in CHANNELS:
                advertised[product(row['plan'], channel)] += receipt.get('booked_' + channel, 0)
            home = advertised['home']
            if not home:
                continue
            both += weight * min(home, receipt.get('booked_home', 0))
            promoted += weight * home
            if home >= .65 * sum(advertised.values()):
                ac = max(0, receipt.get('booked_ac', 0) - advertised['ac'])
                hood = max(0, receipt.get('booked_hood', 0) - advertised['hood'])
                fallback_ac += weight * ac
                fallback_total += weight * (ac + hood)
        self.home_share = clamp((6.5 + both) / (20 + promoted), .06, .89)
        self.fallback_ac = clamp((6.5 + fallback_ac) / (12 + fallback_total), .16, .86)
        self.cost_scale, self.ticket_scale = self.calibrate_visits()
        self.flex = 0.0
        self.work = 0.0
        self.source_shares = (0.0, 1.0, 0.0, 0.0)
        self.update_capacity()

    def market_strength(self):
        # Bookings per day, demand left unserved, and acquisition efficiency.
        # Pool the signal across channels, allowing for not-yet-redeemed vouchers.
        sales = sum(self.flow[ch][2] + .31 * self.flow[ch][3] for ch in CHANNELS)
        spent = sum(values[0] for values in self.acquisition.values())
        booked = sum(values[2] for values in self.acquisition.values())
        return clamp((sales - .78) / 2.45 + .20 * clamp((9000 * booked - spent) / (50000 + spent), -.7, 1.45), 0, 1)

    def response(self, channel, relative):
        level = self.strength
        slope = ELASTICITY[channel] + .34 - .70 * level - self.quote_slopes[channel]
        shoulder = 1.04 + .085 * level
        steepness = 16.0 - 10.5 * level
        return math.exp(-slope * (relative - 1) - steepness * max(0, relative - shoulder) ** 2)

    def new_customers(self, channel):
        paid = matched = booked = effective = 0.0
        for row in _history[self.name]:
            cost, inquiry, success, lost = funnel(row, channel)
            if cost <= 0:
                continue
            if channel == 'voucher':
                success = row['receipt'].get('issued_voucher', 0) * .72
                inquiry = max(success, inquiry)
            decay = .14 + .86 * math.exp(-(self.day - row['end']) / 27)
            paid += decay * cost
            matched += decay * inquiry
            booked += decay * success
            effective += decay * max(inquiry - success, 0)
        return paid, matched, booked, effective

    def channel_flow(self, channel):
        spend = qualified = booked = lost = finished = days = 0.0
        for row, weight in self.local[:7]:
            charge, inquiries, scheduled, full = funnel(row, channel)
            spend += charge * weight
            qualified += inquiries * weight
            booked += scheduled * weight
            lost += min(full, max(0, inquiries - scheduled) + .18 * scheduled) * weight
            finished += row['receipt'].get('completed_' + channel, 0) * weight
            days += row['days'] * weight
        return tuple(value / max(days, 1) for value in (spend, qualified, booked, lost, finished))

    def settled_return(self, channel):
        """Approximate the realized return of mature acquisition cohorts."""
        delay = {'platform': 6.5, 'voucher': 10.0, 'community': 8.0, 'crm': 6.0}[channel]
        spend = receipts = costs = purchased = 0.0
        products = dict.fromkeys(SERVICES, 0.0)
        for row in _history[self.name]:
            age = self.day - (row['start'] + row['end']) / 2
            age_weight = .08 + .92 * math.exp(-age / 35)
            acquisition = age_weight * clamp((age - delay + 2) / 5, 0, 1)
            cost_weight = age_weight * math.exp(-(delay - 3) / 38) * clamp((age - 1) / 4, 0, 1)
            revenue_weight = age_weight * math.exp(-delay / 38)
            receipt = row['receipt']
            charge, _, _, _ = funnel(row, channel)
            mature_charge = acquisition * charge
            spend += mature_charge
            products[product(row['plan'], channel)] += mature_charge
            income = receipt.get('receipts_fen_' + channel, 0)
            cost = receipt.get('cost_fen_' + channel, 0)
            if channel == 'community':
                income -= receipt.get('property_receipts_fen', 0)
                cost -= receipt.get('property_cost_fen', 0)
            receipts += revenue_weight * max(0, income)
            costs += cost_weight * max(0, cost)
            if channel in ADS:
                impressions = receipt.get('impressions_' + channel, 0)
                multiplier = 1.5 if channel == 'platform' and row['plan'].get('audience') == 'intent' else 1
                purchased += acquisition * impressions * multiplier
        if spend <= 0:
            return 0, 0, None, 0
        return (receipts - costs) / spend, spend, max(products, key=products.get), 1000 * spend / max(1, purchased)

    def update_capacity(self):
        # Flex capacity depends on competing offers and is estimated from the latest dispatches.
        prior = ((11.5, 7.4, 3.2), (15.0, 12.6, 7.8), (18.0, 16.5, 13.3))
        flex = prior[self.pay][self.rival_pay]
        actual_jobs = 0.0
        exposure = 0.0
        for row, weight in self.local[:6]:
            if row['plan']['pay'] == self.pay:
                actual_jobs += weight * row['receipt'].get('jobs_flex', 0)
                exposure += weight * row['days']
        if exposure > 0:
            known = 4.8 * actual_jobs / exposure
            loss = self.flow['platform'][3] + self.flow['crm'][3]
            if loss > .65:
                flex = .52 * flex + .48 * (known + 2.0)
            flex = max(flex, known * 1.12)
        self.flex = clamp(flex, 1.6, 22.0)
        contracted = self.core * 7.15
        partner = self.partner * (7.3 / 7)
        shared = self.shared + min(2.0, self.shared_booked * .3)
        capacity = contracted + partner + shared + self.flex
        self.source_shares = tuple(value / max(capacity, 1)
                                   for value in (contracted, shared, self.flex, partner))
        weekend_expected = self.core * 32 + self.partner * 16
        weekend_shortfall = max(0, weekend_expected - self.region.get('free_weekend_units', 0))
        if self.staff is not None:
            weekend_shortfall = 0
        hold = min(.19 * capacity, .33 * self.vouchers + .105 * weekend_shortfall)
        self.work = max(2.4, .97 * capacity - hold)
        self.events.clear()
        unrestricted = self.core + self.partner / 7 + self.flex / 8
        self.jobs_per_day = {
            service: max(.32, .95 * self.open_slots[service] + unrestricted * packing)
            for service, packing in (('ac', 1.83), ('hood', .87), ('home', .83))
        }
        self.economics.clear()

    def fit_quote_slopes(self):
        """Estimate price response from comparable recent acquisition cohorts."""
        slopes = {}
        for channel in CHANNELS:
            groups = {}
            for row, decay in self.local:
                plan, receipt = row['plan'], row['receipt']
                spend, qualified, _, _ = funnel(row, channel)
                if channel in ADS:
                    exposures = receipt.get('impressions_' + channel, 0) / 1000
                else:
                    exposures = spend / 10000
                if exposures < .8:
                    continue
                if channel == 'voucher' and receipt.get('issued_voucher', 0) >= .80 * row['days'] * plan['cap']:
                    continue
                quote = plan['voucher_quote' if channel == 'voucher' else 'quote']
                relative = relative_quote(quote, row['rival'] or 10000)
                if not .74 <= relative <= 1.65:
                    continue
                group = product(plan, channel)
                if channel == 'platform':
                    group = (group, plan.get('audience', 'broad'))
                if channel == 'community':
                    group = (group, bool(row['owned'] or receipt.get('property_won')))
                expected = exposures * price_response(channel, relative)
                heat = clamp(max(1, row['heat']) / 100, .50, 2.00)
                residual = math.log((qualified + .65) / (expected * heat ** .45))
                weight = decay * min(22, qualified + 1.8, 5 * exposures)
                groups.setdefault(group, []).append((relative, residual, weight))
            covariance, variance = 0.0, .42
            for samples in groups.values():
                if len(samples) < 3:
                    continue
                total = sum(weight for _, _, weight in samples)
                average = sum(relative * weight for relative, _, weight in samples) / total
                center = sum(residual * weight for _, residual, weight in samples) / total
                covariance += sum(weight * (relative - average) * (residual - center)
                                  for relative, residual, weight in samples)
                variance += sum(weight * (relative - average) ** 2 for relative, _, weight in samples)
            slopes[channel] = clamp(covariance / variance, -1.60, 1.40)
        return slopes

    def demand(self, channel, service, quote, audience='broad'):
        key = channel, service, quote, audience
        if key in self.responses:
            return self.responses[key]
        relative = relative_quote(quote, self.rival)
        base = {'platform': (11.5, 9.9, 10.7), 'voucher': (10.1, 8.5, 8.8),
                'community': (7.2, 6.1, 7.0), 'crm': (9.8, 10.2, 9.4)}[channel][SERVICES.index(service)]
        intent_lift = 1.72 if channel == 'platform' and audience == 'intent' else 1.0
        base *= {'platform': .265, 'voucher': .33, 'community': .36, 'crm': .42}[channel]
        base *= 1 + .37 * self.strength
        prior = .86 if channel in ADS else .95
        if channel == 'community' and self.owned:
            base *= 1.10
        scale = self.response(channel, relative) * intent_lift
        successes = base * scale * prior
        samples = prior
        evidence = scheduled = addressable = issued = voucher_qualified = 0.0
        for row, weight, local in self.samples:
            receipt = row['receipt']
            past = row['plan']
            charge, qualified, booking, full = funnel(row, channel)
            if channel in ADS:
                sample = receipt.get('impressions_' + channel, 0) / 1000
            else:
                sample = charge / 10000
            if sample <= 0:
                continue
            past_service = product(past, channel)
            past_audience = past.get('audience', 'broad')
            same_service = past_service == service
            if not same_service:
                weight *= .18 if 'home' in (past_service, service) else .15
            if channel == 'platform' and past_audience != audience:
                weight *= .32
            if channel == 'community' and self.owned != (row['owned'] or bool(receipt.get('property_won'))):
                weight *= .36
            past_quote = past['voucher_quote'] if channel == 'voucher' else past['quote']
            past_relative = relative_quote(past_quote, row['rival'] or 10000)
            weight *= .24 + .76 * math.exp(-((relative - past_relative) / .15) ** 2)
            heat_factor = 1.0
            if row['heat'] > 0 and self.region['heat'] > 0:
                heat_factor = clamp((self.region['heat'] / row['heat']) ** .45, .69, 1.42)
            past_lift = 1.72 if channel == 'platform' and past_audience == 'intent' else 1.0
            past_response = self.response(channel, past_relative)
            correction = clamp(scale / (past_response * past_lift), .03, 5.8)
            if channel == 'voucher':
                sales = receipt.get('issued_voucher', 0)
                qualified = max(sales, qualified)
                if past['cap'] and sales >= past['cap'] * row['days'] * .85:
                    weight *= .58
                issued += weight * sales
                voucher_qualified += weight * qualified
            else:
                scheduled += weight * min(booking, qualified * 1.25)
                loss_credit = .16 if channel == 'community' else .51
                addressable += weight * max(booking, qualified - loss_credit * full)
            successes += weight * min(qualified, 390 * sample) * heat_factor * correction
            samples += weight * sample
            if local and same_service and (channel != 'platform' or past_audience == audience):
                evidence += weight * sample
        rate = clamp(successes / samples, .025, 290)
        if channel == 'voucher':
            sale_rate = clamp((9 + issued) / (12 + voucher_qualified), .40, .97)
            sold = sum(row['receipt'].get('issued_voucher', 0) for row, _ in self.local)
            expired = sum(row['receipt'].get('expired_voucher', 0) for row, _ in self.local)
            settled = max(0, sold - self.vouchers)
            redemption = clamp((16 + max(0, settled - expired)) / (22 + settled), .40, .91)
            pbook = sale_rate * redemption
        else:
            initial = {'platform': .77, 'community': .80, 'crm': .84}[channel]
            pbook = clamp((initial * 16 + scheduled) / (16 + addressable), .31, .98)
        self.responses[key] = rate, pbook, evidence
        return self.responses[key]

    def service_mix(self, service):
        if service != 'home':
            return ((service, 1.0),)
        singles = 1 - self.home_share
        return (('ac', self.fallback_ac * singles),
                ('hood', (1 - self.fallback_ac) * singles),
                ('home', self.home_share))

    def calibrate_visits(self):
        cost = {}
        ticket = {}
        chronological = list(reversed(self.local))
        for position, (row, weight) in enumerate(chronological):
            if position < 2:
                continue
            plan = row['plan']
            prev = chronological[position - 1][0]['plan']
            earlier = chronological[position - 2][0]['plan']
            receipt = row['receipt']
            counts = tuple(receipt.get('jobs_' + source, 0)
                           for source in ('core', 'shared', 'flex', 'partner'))
            total = sum(counts)
            pay = plan['pay']
            for channel in CHANNELS:
                service = product(plan, channel)
                if product(prev, channel) != service or product(earlier, channel) != service:
                    continue
                quote_key = 'voucher_quote' if channel == 'voucher' else 'quote'
                quotes = (plan[quote_key], prev[quote_key], earlier[quote_key])
                if max(quotes) > 1.19 * min(quotes):
                    continue
                quote = .25 * quotes[0] + .53 * quotes[1] + .22 * quotes[2]
                mix = self.service_mix(service)
                ticket_estimate = sum(PRICE[item] * weight * quote / 10000 for item, weight in mix)
                kept = receipt.get('kept_' + channel, 0)
                observed = receipt.get('receipts_fen_' + channel, 0)
                if service == 'home' and kept and observed and ticket_estimate:
                    ratio = clamp(observed / (kept * ticket_estimate), .62, 1.42)
                    ticket.setdefault(channel, []).append((weight * kept, ratio))
                completed = receipt.get('completed_' + channel, 0)
                charge = receipt.get('cost_fen_' + channel, 0)
                if not (completed and charge and total):
                    continue
                addon = row['addon'] // 3 if channel == 'community' else row['addon']
                wages = (CORE_WAGE[pay], SHARED_WAGE[pay] + addon, FLEX_WAGE[pay], 800)
                hourly = sum(work * wage for work, wage in zip(counts, wages)) / total
                units = sum(UNITS[item] * weight for item, weight in mix)
                materials = sum(MATERIAL[item] * weight for item, weight in mix)
                distance = receipt.get('travel_units_' + channel, 0) / completed
                expected_cost = materials + (units + distance) * hourly + FEE[channel] * ticket_estimate
                actual_cost = (charge - 1350 * receipt.get('no_show_' + channel, 0)) / completed
                ratio = clamp(actual_cost / expected_cost, .63, 1.43)
                cost.setdefault((channel, service), []).append((weight * completed, ratio))
        cost_scale = {key: (24 + sum(n * ratio for n, ratio in rows)) / (24 + sum(n for n, _ in rows))
                      for key, rows in cost.items()}
        ticket_scale = {key: (20 + sum(n * ratio for n, ratio in rows)) / (20 + sum(n for n, _ in rows))
                        for key, rows in ticket.items()}
        return cost_scale, ticket_scale

    def visit(self, channel, service, quote, force_core=False):
        key = channel, service, quote, force_core
        if key in self.economics:
            return self.economics[key]
        mix = self.service_mix(service)
        hours = self.travel[channel] + sum(weight * UNITS[item] for item, weight in mix)
        materials = sum(weight * MATERIAL[item] for item, weight in mix)
        gross = sum(weight * (PRICE[item] * quote // 10000) for item, weight in mix)
        if service == 'home':
            gross *= self.ticket_scale.get(channel, 1.0)
        core, shared, flex, partner = self.source_shares
        addon = self.addon // 3 if channel == 'community' else self.addon
        wage = (core * CORE_WAGE[self.pay] + shared * (SHARED_WAGE[self.pay] + addon)
                + flex * FLEX_WAGE[self.pay] + partner * 800)
        scale = self.cost_scale.get((channel, service), 1.0)
        if force_core:
            wage = CORE_WAGE[self.pay]
            scale = 1 + .35 * (scale - 1)
        cost = scale * (materials + hours * wage + FEE[channel] * gross)
        net = self.finish_rate[channel] * (gross * (1 - self.refund_rate[channel]) - cost) - 115
        self.economics[key] = net, hours, wage
        return self.economics[key]


def median(values, default):
    if not values:
        return default
    values = sorted(values)
    return values[len(values) // 2]


def property_slots(district, service, dates):
    jobs = 0.0
    for date in dates:
        if date not in district.community_runs:
            district.community_runs[date], _ = roster_day(district.region, date, 'community')
        available = district.community_runs[date]
        on_saturday = (date - 1) % 7 == 5
        contracted = district.core + district.partner * on_saturday
        flex = district.flex / 8
        if service == 'home':
            shared = (.52 * available['home'] + .26 * available['ac']
                      + .22 * available['hood'])
            packing = 1.10
        else:
            shared = available[service]
            packing = 1.85 if service == 'ac' else 1.48
        jobs += shared + packing * (.81 * contracted + .58 * flex)
    return jobs


def contract_dates(day, until):
    return [date for date in range(day, min(until, LAST_DAY) + 1) if (date - 1) % 7 == 5]


class Offer:
    def __init__(self, district, channel, service, quote, audience='broad', trial=False):
        self.channel = channel
        self.service = service
        self.quote = quote
        self.audience = audience
        self.cpm_limit = 0
        self.redemption = .75
        demand, acceptance, evidence = district.demand(channel, service, quote, audience)
        net, hours, _ = district.visit(channel, service, quote)
        if channel == 'community':
            packing = {'ac': .35, 'hood': 1.10, 'home': .40}[service]
        else:
            packing = {'ac': .24, 'hood': 1.65, 'home': .50}[service]
        self.work = hours + packing
        if channel != 'community' or not district.owned:
            use = sum(weight / district.jobs_per_day[item]
                      for item, weight in district.service_mix(service))
            self.work = max(self.work, .79 * district.work * use)
        predictability = min(.12, evidence / 30)
        self.margin = net * (.88 + predictability)
        report = district.offers.get(channel, {})
        sales = 0.0
        max_orders = float('inf')
        cpm = 0.0
        if channel in ADS:
            floor = max(1, report.get('floor_cpm_fen', 0))
            if trial and evidence < .7 and district.acquisition[channel][0] < 15000:
                # Test unfamiliar inventory without treating optimistic rates as bankable.
                demand *= 2.2 if channel == 'platform' else 2.55
            supply = report.get('daily_impressions', 0)
            bought_per_delivered = 1.5 if audience == 'intent' else 1.0
            premiums = []
            for row, _ in district.local[:7]:
                past_floor = row['offers'].get(channel, {}).get('floor_cpm_fen', 0)
                impressions = row['receipt'].get('impressions_' + channel, 0)
                past_intent = channel == 'platform' and row['plan'].get('audience') == 'intent'
                if past_floor and impressions >= 80:
                    spend = row['receipt'].get('spend_fen_' + channel, 0)
                    past_delivery = 1.5 if past_intent else 1.0
                    premiums.append(spend * 1000 / (impressions * past_floor * past_delivery))
            empty = sum(1 for row, _ in district.local[:5]
                        if row['plan']['budget'][channel] >= 1500
                        and not row['receipt'].get('impressions_' + channel, 0))
            cpm = floor * clamp(median(premiums, 1.08 + .12 * empty), 1.0, 1.86)
            delivered_cpm = cpm * bought_per_delivered
            slope = demand * acceptance / delivered_cpm
            cap = cpm * supply / 1000
            if district.round <= 2:
                cap = min(cap, 6850 + 2500 * (district.round - 1))
            bid_value = demand * acceptance * max(0, self.margin) / bought_per_delivered
            self.cpm_limit = int(max(floor, min((1.38 + .08 * empty) * cpm + 120, .90 * bid_value)))
            if channel == 'voucher':
                self.redemption = clamp(acceptance / .78, .48, .89)
                sales = slope / self.redemption
                stock_pressure = district.vouchers / max(3, 1.5 * district.work / self.work)
                max_orders = max(0, .40 * district.work / self.work - .075 * district.vouchers)
                if district.day > 168:
                    max_orders *= clamp((LAST_DAY - district.day) / 12, 0, 1)
                if stock_pressure > 2.2 or district.day >= 179:
                    max_orders = 0
        else:
            cap = report.get('daily_max_fen', 0)
            slope = demand * acceptance / 10000
            if channel == 'community':
                cap = min(cap, 7200 + 2400 * evidence + district.realized[channel][1] * .035)
                contract = district.region.get('property_contract', {})
                if district.owned:
                    dates = contract_dates(district.day, contract.get('until', district.day))
                    slots = property_slots(district, service, dates)
                    for row, _ in district.local:
                        if row['start'] >= contract.get('until', district.day) - 13:
                            receipt = row['receipt']
                            slots -= .48 * receipt.get('property_recruiting_booked', 0)
                            slots -= .30 * max(0, receipt.get('booked_community', 0)
                                               - receipt.get('property_recruiting_booked', 0))
                    max_orders = max(0, slots) / max(2, min(7, contract.get('until', district.day) - district.day + 1))
                else:
                    _, slots_per_day = event_for(district, service)
                    max_orders = .86 * slots_per_day
        if district.round == 1:
            cap = min(cap, 6500 if channel != 'community' else 4200)
        paid, matched, booked, excess = district.acquisition[channel]
        # Scale only after the campaign has found some schedulable households.
        cap = min(cap, 5600 + 710 * booked + 225 * matched)
        if paid >= 19000:
            return_per_fen = (18000 + net * (booked + .13 * excess)) / (paid + 15500)
            if return_per_fen < .96:
                cap = min(cap, 2700 if paid < 49000 else 1800)
            elif return_per_fen < 1.24:
                cap = min(cap, max(4500, .043 * paid))
        if channel == 'platform' and district.day >= 179:
            cap *= .87
        payback = slope * self.margin
        actual, sample_spend, past_service, past_cpm = district.realized[channel]
        if not trial and payback > 1 and sample_spend >= 12000:
            confidence = sample_spend / (sample_spend + (39000 if channel == 'voucher' else 24500))
            headroom = .075 if past_service == service else .18
            if channel in ADS and cpm:
                actual *= clamp(past_cpm / cpm, .56, 1.68)
            if district.staff and district.staff[0] > district.old_core:
                headroom += .09
            supported = max(.12, actual + headroom)
            adjusted = (1 - confidence) * payback + confidence * min(payback, supported)
            self.margin *= adjusted / payback
            if supported < 1.06:
                trial = 2200 + (9000 if channel in ADS else 6500) * (1 - confidence) ** 1.5
                cap = min(cap, trial)
            if supported < .95 and sample_spend >= 34500:
                # Require fresh evidence before retrying at commercial scale.
                if (district.round + district.index) % 9:
                    cap = 0
                else:
                    cap = min(cap, 4500)
        if net <= 0 or slope <= 0 or cap <= 0:
            self.segments = ()
        else:
            self.segments = self.build_segments(cap, slope, sales, max_orders)

    def build_segments(self, cap, slope, sales, max_orders):
        pieces = []
        for share, factor in ((.28, 1.04), (.34, .96), (.38, .81)):
            rate = slope * factor
            amount = min(cap * share, max_orders / rate)
            if amount < 20 or rate * self.margin <= 1.12:
                break
            pieces.append((amount, rate, sales * factor))
            max_orders -= amount * rate
        return tuple(pieces)

    def surplus(self, shadow, limit, capacity):
        value = 0.0
        for amount, rate, _ in self.segments:
            profit_per_fen = rate * (self.margin - shadow * self.work) - 1
            if profit_per_fen <= 0:
                break
            taken = min(amount, limit, capacity / (rate * self.work))
            value += taken * profit_per_fen
            limit -= taken
            capacity -= taken * rate * self.work
            if limit < 1 or capacity < .01:
                break
        return value


def quote_grid(district, voucher=False, quick=False):
    if district.round == 1 and not voucher:
        opening = (.963, 1.035, 1.113, 1.055)[district.index]
        return [int(clamp(round(district.reference * opening / 50) * 50, 8450, 11550))]
    if voucher:
        ratios = (.82, .92, 1.03, 1.17) if quick else (.78, .85, .92, .99, 1.08, 1.18, 1.30)
    elif quick:
        ratios = (.89, .99, 1.10, 1.24)
    elif district.round <= 3:
        ratios = (.88, .95, 1.01, 1.065, 1.12, 1.18)
    else:
        ratios = (.82, .89, .945, 1.00, 1.06, 1.13, 1.21, 1.32, 1.44)
    if not quick and district.last_plan and not voucher and district.round >= 4:
        losses = sum(district.flow[channel][3] for channel in ('platform', 'voucher', 'crm'))
        previous = district.last_plan['quote'] / district.reference
        if losses >= .58 and previous >= 1.13:
            ratios += (1.50, 1.59, 1.68)
    quotes = {int(clamp(round(district.reference * ratio / 50) * 50, 6500, 18500)) for ratio in ratios}
    if district.last_plan:
        previous = district.last_plan['voucher_quote' if voucher else 'quote']
        if .75 * district.reference <= previous <= 1.51 * district.reference:
            quotes.add(previous)
    return sorted(quotes)


def allocate(offers_by_region, limits, capacities, total, work_weight=1.0):
    pieces = []
    for index, offers in enumerate(offers_by_region):
        scarcity = work_weight * limits[index] / max(capacities[index], 2)
        for offer in offers.values():
            for amount, rate, sale_rate in offer.segments:
                work = rate * offer.work
                profit = rate * offer.margin - 1
                priority = profit / (1 + scarcity * work)
                pieces.append((priority, index, offer.channel, amount, work, sale_rate, profit))
    pieces.sort(key=lambda piece: piece[0], reverse=True)
    spent = [dict.fromkeys(CHANNELS, 0.0) for _ in limits]
    sold = [0.0 for _ in limits]
    gains = [0.0 for _ in limits]
    capacities = list(capacities)
    limits = list(limits)
    for _, index, channel, amount, work, sale_rate, profit in pieces:
        take = min(amount, limits[index], total, capacities[index] / work)
        if take < 1:
            continue
        spent[index][channel] += take
        sold[index] += take * sale_rate
        gains[index] += take * profit
        capacities[index] -= take * work
        limits[index] -= take
        total -= take
        if total < 1:
            break
    return spent, sold, gains


def best_menu(district, daily_limit, quick=False):
    offers = {}
    vouchers = [Offer(district, 'voucher', service, quote)
                for quote in quote_grid(district, voucher=True, quick=quick) for service in SERVICES]
    capacity = district.work
    best = None
    best_value = -float('inf')
    priority_levels = (400, 1550) if quick else (0, 650, 1400, 2300)
    for quote in quote_grid(district, quick=quick):
        offers['platform'] = [Offer(district, 'platform', service, quote, audience)
                              for service in SERVICES for audience in ('broad', 'intent')]
        for channel in ('community', 'crm'):
            offers[channel] = [Offer(district, channel, service, quote) for service in SERVICES]
        offers['voucher'] = [offer for offer in vouchers if offer.quote <= quote * 1.08]
        for shadow in priority_levels:
            selected = {}
            for channel, variants in offers.items():
                if variants:
                    selected[channel] = max(variants, key=lambda variant: variant.surplus(shadow, daily_limit, .91 * capacity))
            spend, _, gain = allocate([selected], [daily_limit], [capacity], daily_limit)
            score = gain[0]
            if district.last_plan:
                last_quote = district.last_plan['quote']
                score -= .035 * abs(quote - last_quote)
                if gain[0] < 1500:
                    score -= .10 * abs(quote - district.reference)
                previous = district.last_plan.get('audience', 'broad')
                if selected['platform'].audience != previous and spend[0]['platform'] > 50:
                    score -= 32
            if score > best_value:
                best_value = score
                best = selected, gain[0], quote
    return best


def trial_sales(district, selected, quote, old_spend, limit, can_community):
    if limit < 2100:
        return None
    best = None
    for channel in CHANNELS:
        if old_spend[channel] > .83 * limit:
            continue
        if channel == 'community' and not can_community:
            continue
        if channel == 'voucher' and (district.vouchers > 3 or district.day > 151):
            continue
        measured, spend, _, _ = district.realized[channel]
        if spend > 42000 and measured < .86:
            limit_for_channel = min(limit, 4100)
        else:
            limit_for_channel = limit
        for service in SERVICES:
            original = selected.get(channel)
            if original and original.service == service and old_spend[channel] > .35 * limit:
                continue
            price = quote
            if channel == 'voucher':
                price = min(quote, int(district.reference * .97))
            audiences = ('broad', 'intent') if channel == 'platform' else ('broad',)
            for audience in audiences:
                offer = Offer(district, channel, service, price, audience, trial=True)
                if not offer.segments:
                    continue
                _, _, evidence = district.demand(channel, service, price, audience)
                lifetime = 0.0
                for row in _history[district.name]:
                    past = row['plan']
                    if product(past, channel) != service:
                        continue
                    if channel == 'platform' and past.get('audience', 'broad') != audience:
                        continue
                    if channel in ADS:
                        amount = row['receipt'].get('impressions_' + channel, 0) / 1000
                    else:
                        amount = funnel(row, channel)[0] / 10000
                    weight = .29 + .71 * math.exp(-(district.day - row['end']) / 44)
                    lifetime += weight * amount
                if lifetime >= (4 if channel in ADS else 2.8):
                    continue
                lead_amount, order_rate, _ = offer.segments[0]
                expected_return = order_rate * offer.margin
                if expected_return < 1.39:
                    continue
                feasible = min(limit_for_channel, sum(segment[0] for segment in offer.segments))
                feasible = min(feasible, .31 * district.work / (order_rate * offer.work))
                if feasible < 2100 or feasible <= 1.12 * old_spend[channel]:
                    continue
                potential = min(3.8, expected_return) * (1.0 + .22 * max(0, measured - 1))
                penalty = 1.0 + .60 * lifetime + .25 * evidence
                priority = potential / penalty * min(1, feasible / 4500)
                if old_spend[channel] == 0 and original and service != original.service:
                    priority *= 1.11
                if measured < .75 and spend >= 50000:
                    priority *= .65
                if best is None or priority > best[0]:
                    best = (priority, offer, feasible)
    return best


def choose_pay(district, daily_limit):
    previous = district.pay
    best_pay = previous
    highest = -float('inf')
    for pay in (0, 1, 2):
        district.pay = pay
        district.update_capacity()
        _, value, _ = best_menu(district, daily_limit, quick=True)
        value -= (pay > previous) * (450 + 180 * pay)
        value -= (pay != previous) * 110
        if value > highest:
            best_pay = pay
            highest = value
    district.pay = best_pay
    district.update_capacity()


def staff_offer(district, daily_limit, available):
    district.core = district.partner = 0
    district.update_capacity()
    if available < 1100000 or daily_limit < 1800 or district.day == 1:
        return 0, 0
    core_done = outside_done = outside_pay = 0.0
    qualified = unmet = margin = hours = volume = total_days = 0.0
    property_lost = property_run = 0.0
    for row, weight in district.local[:9]:
        receipt = row['receipt']
        total_days += weight * row['days']
        core_done += weight * receipt.get('jobs_core', 0)
        flex_jobs = receipt.get('jobs_flex', 0)
        shared_jobs = receipt.get('jobs_shared', 0)
        outside_done += weight * (flex_jobs + shared_jobs + receipt.get('jobs_partner', 0))
        outside_pay += weight * (flex_jobs * FLEX_WAGE[row['plan']['pay']]
                                 + shared_jobs * (SHARED_WAGE[row['plan']['pay']] + .72 * row['addon']))
        if receipt.get('property_recruiting_fee_fen'):
            property_run += weight
            property_lost += weight * max(0, receipt.get('property_recruiting_qualified', 0)
                                          - receipt.get('property_recruiting_booked', 0))
        for channel in CHANNELS:
            charge, interested, booked, lost = funnel(row, channel)
            quote_key = 'voucher_quote' if channel == 'voucher' else 'quote'
            old_quote = row['plan'][quote_key]
            service = product(row['plan'], channel)
            net, units, _ = district.visit(channel, service, old_quote, force_core=True)
            actual, mature_charge, _, _ = district.realized[channel]
            if net <= charge / max(1, booked) * 1.04 or (mature_charge > 85000 and actual < .91):
                continue
            contract_work = channel == 'community' and (row['owned'] or receipt.get('property_won'))
            booked_weight = weight * booked * (.26 if contract_work else 1)
            qualified += booked_weight
            margin += booked_weight * max(0, net - .58 * charge / max(1, booked))
            hours += booked_weight * (units + (.85 if service == 'hood' else .42))
            volume += booked_weight * (1.0 if service == 'ac' else .65)
            lost = min(lost, max(0, interested - booked) + .18 * booked)
            factor = {'platform': .70, 'crm': .70, 'voucher': .37, 'community': .43}[channel]
            unmet += weight * factor * lost * (.08 if contract_work else 1)
    if total_days < 9 or qualified < 12:
        return 0, 0
    booking_rate = qualified / total_days
    per_visit = margin / qualified
    per_visit_units = hours / qualified
    packing = volume / qualified
    own_jobs = core_done / total_days
    outside_jobs = outside_done / total_days
    excess = unmet / total_days
    spare = max(0, district.work / max(3.5, per_visit_units) - outside_jobs)
    dependent = clamp(own_jobs - .50 * spare, 0, own_jobs)
    outside_wage = outside_pay / max(1, outside_done)
    daily_saving = max(0, (outside_wage - CORE_WAGE[district.pay]) * per_visit_units)
    tier = 0
    for row, _ in district.local:
        request = row['plan']['staff']
        if request and request[0] and row['staff'][0] == 0:
            tier = min(2, request[2] + 1)
            break
    remaining = min(28, LAST_DAY + 1 - district.day)
    best_count = 0
    best_profit = 0.0
    for count in range(1, min(3, district.old_core + 1) + 1):
        volume = min(7.15 / per_visit_units, .48 + 1.32 * packing) * count
        new_jobs = min(volume, excess + dependent)
        replaced = min(volume - new_jobs, own_jobs - dependent + .67 * outside_jobs)
        gain = .92 * (new_jobs * per_visit + replaced * daily_saving)
        cost = CORE_GUARANTEE[tier] * count * 28
        profit = remaining * gain - cost
        if gain > 1.15 * cost / remaining and profit > best_profit:
            best_count = count
            best_profit = profit
    partner_count = 0
    partner_profit = 0.0
    if property_run >= .45 and remaining >= 7:
        near_saturdays = contract_dates(district.day, district.day + remaining - 1)
        per_saturday = min(1.65, .31 * property_lost / property_run + .18 * excess)
        per_saturday *= clamp(.55 + booking_rate / 12 - .24 * best_count, .25, .95)
        gain = len(near_saturdays) * per_saturday * .86 * per_visit
        cost = 4 * PARTNER_GUARANTEE[tier]
        if gain > 1.22 * cost:
            partner_count = 1
            partner_profit = gain - cost
    district.staff = [best_count, partner_count, tier if best_count or partner_count else 0]
    district.core, district.partner = best_count, partner_count
    district.update_capacity()
    commitment = 28 * CORE_GUARANTEE[tier] * best_count + 4 * PARTNER_GUARANTEE[tier] * partner_count
    return commitment, best_profit + partner_profit


def property_estimate(recruiting, service):
    ac = recruiting.get('ac_estimate', 0)
    hood = recruiting.get('hood_estimate', 0)
    if service == 'ac':
        return ac
    if service == 'hood':
        return hood
    households = recruiting.get('households_estimate', max(ac, hood))
    return min(households, max(ac, hood) + .30 * min(ac, hood))


def property_proposal(district, quote, media, cash):
    region = district.region
    recruiting = region.get('property_recruiting', {})
    fee = recruiting.get('recruiting_fee_fen', 8500)
    if (district.day - 1) % 14 or min(media, cash) < fee + 2500:
        return 0, None, 0
    saturdays = contract_dates(district.day, district.day + 13)
    best_value = 0.0
    best_product = None
    best_jobs = 0.0
    for service in SERVICES:
        estimate = property_estimate(recruiting, service)
        if estimate <= 0:
            continue
        matching = 4.5
        intentions = 13.0
        for row, weight, local in district.samples:
            receipt = row['receipt']
            if not receipt.get('property_recruiting_fee_fen'):
                continue
            old_service = product(row['plan'], 'community')
            old_estimate = property_estimate(row['recruiting'], old_service)
            if old_estimate <= 0:
                continue
            weight *= (1.30 if local else .90) * (1 if old_service == service else .25)
            old_relative = relative_quote(row['plan']['quote'], row['rival'] or 10000)
            relative = relative_quote(quote, district.rival)
            correction = clamp(price_response('community', relative) / price_response('community', old_relative), .40, 2.2)
            matching += weight * correction * receipt.get('property_recruiting_qualified', 0)
            intentions += weight * old_estimate
        response = price_response('community', relative_quote(quote, district.rival)) ** .58
        rate = clamp(matching / intentions, .04, 2.0)
        potential = estimate * rate * response
        free_jobs = property_slots(district, service, saturdays)
        jobs = min(potential * .88, max(0, free_jobs) * .83)
        margin, _, _ = district.visit('community', service, quote)
        saturation = (district.flow['platform'][2] + district.flow['crm'][2]) / max(1, district.work / 4.6)
        opportunity_cost = clamp(saturation - .44, 0, .45) * max(0, margin)
        value = jobs * (max(0, margin) * .90 - opportunity_cost) - fee
        if value > best_value:
            best_value = value
            best_product = service
            best_jobs = jobs
    spent = gross = service_cost = 0.0
    for name, rows in _history.items():
        for row in rows:
            rc = row['receipt']
            w = (1 if name == district.name else .22) * math.exp(-(district.day - row['end']) / 72)
            if district.day - row['start'] >= 16:
                spent += w * (rc.get('property_entry_fen',0) + rc.get('property_recruiting_fee_fen',0))
            gross += w * rc.get('property_receipts_fen', 0)
            if district.day - row['end'] >= 3:
                service_cost += w * rc.get('property_cost_fen', 0)
    if spent > 24000:
        history_scale = (gross - service_cost + 41500) / (spent + 35000)
        best_value *= clamp(history_scale ** 2 if history_scale > 0 else .1, .1, 1.1)
    maximum = min(.54 * best_value, .055 * media, .09 * cash, 43500)
    if maximum < 1800 or best_jobs < .6:
        return 0, None, 0
    recent_wins = []
    recent_losses = []
    for row, _ in district.local:
        bid = row['plan'].get('property_bid_fen', 0)
        if bid:
            if row['receipt'].get('property_won'):
                recent_wins.append(bid)
            else:
                recent_losses.append(bid)
    if recent_wins:
        target = .87 * median(recent_wins, 14000)
    else:
        target = max(4700, min(19200, .35 * best_value))
    if recent_losses:
        target = max(target, min(recent_losses) * 1.16 + 900)
    bid = int(min(maximum, target) // 100) * 100
    return bid, best_product, fee


def event_for(district, service):
    if district.owned:
        return None, 0.0
    if service in district.events:
        return district.events[service]
    last_lead = min(7, LAST_DAY - district.day)
    if last_lead < 1:
        return None, 0.0
    region = district.region
    opponent_site = region.get('property_contract', {}).get('site', -1)
    site = (district.round * 17 + district.index * 13 + region.get('tender_site', 0)) % 75
    if site == opponent_site:
        site = (site + 1) % 75
    best_score = -float('inf')
    length = opening_length(district.day)
    for lead in range(1, last_lead + 1):
        first_service_day = district.day + lead
        counts = [property_slots(district, service, [day]) if day <= LAST_DAY else 0.0
                  for day in range(first_service_day, first_service_day + length)]
        average = sum(counts) / length
        score = .74 * average + .26 * min(counts) - .20 * lead
        if score > best_score:
            best_score = score
            slot_cap = max(1, min(12, math.ceil(average + .40)))
            event = {'site': site, 'lead_days': lead, 'minimum': 1, 'slots': slot_cap}
            result = (event, min(average, slot_cap))
    district.events[service] = result
    return result


def cash_and_media(observation, length):
    finance = observation['finance']
    cash = max(0, finance['available_fen'])
    media = observation['media_remaining_fen']
    day = observation['day']
    remaining = max(length, LAST_DAY + 1 - day)
    incoming = sum(max(0, amount) for date, amount in finance.get('due_by_day_fen', {}).items()
                   if day <= int(date) < day + 8)
    lag = finance.get('current_lag_days', 0)
    for notice in finance.get('notices', ()):
        if day <= notice.get('effective_day', 0) <= day + 12:
            lag = max(lag, notice.get('lag_days', 0))
    reserve = min(.46 * cash, 500000 + 21000 * lag)
    if day >= 170:
        reserve *= .52
    if day <= 14:
        spendable = max(0, cash - reserve) / max(8, .65 * min(lag, 32) + 4)
    else:
        spendable = (max(0, cash - reserve) * .095 + .50 * incoming / 8)
    pace = media / remaining
    pacing_factor = 1.04 if day < 22 else 1.13
    if day > 150:
        pacing_factor = 1.28
    daily = min(media / length, pace * pacing_factor, spendable)
    if cash < 250000:
        daily = min(daily, cash / 12)
    return cash, int(daily)


def opening_length(day):
    return min(LAST_DAY + 1 - day, 3 if (day - 1) % 7 == 0 else 4)


def plan_market(observation):
    day = observation['day']
    length = opening_length(day)
    cash, daily = cash_and_media(observation, length)
    media = observation['media_remaining_fen']
    models = [District(observation, name) for name in DISTRICTS]
    local_limits = []
    for district in models:
        flow = sum(district.flow[channel][2] for channel in CHANNELS)
        weight = clamp(.32 + .016 * (flow - 3), .265, .40)
        local_limits.append(daily * weight)
    for district, limit in zip(models, local_limits):
        choose_pay(district, limit)
    if observation['monthly']:
        options = [staff_offer(district, limit, cash) for district, limit in zip(models, local_limits)]
        commitments = 0
        maximum = cash * (.28 if day <= 29 else .36)
        for index in sorted(range(len(models)), key=lambda index: options[index][1] / max(options[index][0], 1), reverse=True):
            cost, _ = options[index]
            district = models[index]
            if commitments + cost > maximum:
                district.staff = [0, 0, 0]
                district.core = district.partner = 0
                district.update_capacity()
            else:
                commitments += cost
            if cost > 0:
                choose_pay(district, local_limits[index])
        cash -= commitments
    menus = [best_menu(district, limit) for district, limit in zip(models, local_limits)]
    bids = []
    recruitment = []
    for district, (options, _, quote) in zip(models, menus):
        bid, service, fee = property_proposal(district, quote, media, cash)
        bids.append(bid)
        recruitment.append(service)
        if bid:
            media -= bid + fee
            cash -= bid + fee
    daily = min(daily, media / length, max(0, cash) / max(length * 3, 1))
    capacity = [district.work for district in models]
    spends, sold, _ = allocate([menu[0] for menu in menus], local_limits, capacity, daily)
    round_number = observation['round']
    if cash >= 2600000 and daily >= 5300 and day <= 145 and (round_number <= 8 or round_number % 3 == 1):
        trials = []
        for index, district in enumerate(models):
            menu, _, quote = menus[index]
            limit = min(daily * .085, local_limits[index] * .28, 8300)
            candidate = trial_sales(district, menu, quote, spends[index], limit,
                                    not (district.owned or bids[index]))
            if candidate:
                trials.append((candidate[0], index, candidate[1], candidate[2]))
        if trials:
            _, index, offer, amount = max(trials, key=lambda item: item[0])
            remaining = amount
            trial_work = trial_sold = 0.0
            for part, rate, sale_rate in offer.segments:
                taken = min(remaining, part)
                trial_work += taken * rate * offer.work
                trial_sold += taken * sale_rate
                remaining -= taken
                if remaining <= 0:
                    break
            menu = menus[index][0]
            menu[offer.channel] = offer
            offer.segments = ()
            capacity[index] = max(0, capacity[index] - trial_work)
            local_limits[index] -= amount
            spends, sold, _ = allocate([menu[0] for menu in menus], local_limits, capacity, daily - amount)
            spends[index][offer.channel] = amount
            sold[index] += trial_sold
    plans = {}
    for index, district in enumerate(models):
        options, _, quote = menus[index]
        budget = {channel: int(spends[index][channel]) for channel in CHANNELS}
        platform = options['platform']
        voucher = options.get('voucher')
        community = options['community']
        main = platform.service
        voucher_service = voucher.service if voucher else main
        community_service = recruitment[index] or community.service
        products = {'voucher': voucher_service, 'community': community_service, 'crm': options['crm'].service}
        if bids[index]:
            # Recruitment reserves space before ordinary activity takes new orders.
            budget['community'] = min(budget['community'], int(district.offers.get('community', {}).get('daily_max_fen', 0)
                                                             * (.23 if community_service != community.service else .42)))
        if day >= 179 or budget['voucher'] < 35:
            cap = 0
            budget['voucher'] = 0
        else:
            cap = max(1, math.ceil(sold[index] * 1.24 + .20))
        days = 7 if day >= 169 else 14
        if district.vouchers > max(4, cap * 4):
            days = 7
            cap = min(cap, 1)
        early = 100
        days_type = 'any'
        weekend = district.region.get('free_weekend_units', 0)
        if district.owned and weekend < 12 and district.vouchers > 3:
            days_type = 'weekday'
        plan = {
            'budget': budget,
            'service': main,
            'products': {key: value for key, value in products.items() if value != main},
            'quote': quote,
            'voucher_quote': voucher.quote if voucher else quote,
            'valid_days': days,
            'cap': cap,
            'early': early,
            'pay': district.pay,
            'staff': district.staff,
            'max_cpm_fen': {'platform': platform.cpm_limit, 'voucher': voucher.cpm_limit if voucher else 0},
            'audience': platform.audience,
            'voucher_days': days_type,
            'property_recruitment': bool(bids[index]),
        }
        if bids[index]:
            plan['property_bid_fen'] = bids[index]
        if budget['community']:
            event, _ = event_for(district, community_service)
            if event:
                plan['community_event'] = event
        plans[district.name] = plan
    return plans


def limit_losses(observation, action):
    """Throttle retries in a persistently unresponsive market; preserve existing work."""
    if observation['day'] < 8:
        return action
    spent = booked = eligible = paid_back = 0
    for name in DISTRICTS:
        for row in _history[name]:
            log = row['receipt']
            spent += log.get('property_entry_fen', 0)
            for channel in CHANNELS:
                spent += log.get('spend_fen_' + channel, 0)
                booked += log.get('booked_' + channel, 0)
                eligible += log.get('qualified_' + channel, 0)
                paid_back += log.get('receipts_fen_' + channel, 0) - log.get('cost_fen_' + channel, 0)
    if spent < 235000 or paid_back >= .62 * spent:
        return action
    # Treat outstanding vouchers as potential bookings, not as lost orders.
    booked += .70 * sum(region['vouchers'] for region in observation['regions'].values())
    if 16000 * booked >= spent or 10500 * eligible >= spent:
        return action
    retry = (observation['round'] % 5 == 2) and observation['day'] < 169
    for plan in action.values():
        if plan['staff'] is not None:
            plan['staff'] = [0, 0, 0]
        plan.pop('property_bid_fen', None)
        plan['property_recruitment'] = False
        budget = plan['budget']
        best = max(CHANNELS, key=budget.get)
        for ch in CHANNELS:
            budget[ch] = min(1800, budget[ch]) if retry and ch == best else 0
        plan['cap'] = min(1, plan['cap']) if budget['voucher'] else 0
        if retry:
            plan['quote'] = min(10100, plan['quote'])
            plan['voucher_quote'] = min(9400, plan['voucher_quote'])
    return action


def decide(observation):
    """Return the action for the current opening observation."""
    global _pending
    if _pending is not None:
        if observation['day'] == _pending['day']:
            return _pending['action']
        if observation['day'] < _pending['day']:
            for rows in _history.values():
                rows.clear()
            _pending = None
    record_opening(observation)
    action = limit_losses(observation, plan_market(observation))
    _pending = {'day': observation['day'], 'regions': observation['regions'], 'action': action}
    return action
