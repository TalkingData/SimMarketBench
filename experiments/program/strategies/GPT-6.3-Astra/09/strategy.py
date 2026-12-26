"""Rolling acquisition and sales policy. All persistent data is per-run, in memory.

Cash constraints are in whole yuan. The decision model compares contributions
in thousands of yuan. Its response estimates are priors, not interface rules.
"""
from math import exp, sqrt
from copy import deepcopy
from dataclasses import dataclass

SEG = ('franchise', 'dining', 'fast')
ROLES = ('hq', 'finance', 'store')
PROOF = {'hq': 'case', 'finance': 'worksheet', 'store': 'demo'}
BASE = {'partner': 9800, 'clinic': 11500, 'trade': 7800}
FEE = {'triage': 1100, 'brief': 2800, 'reserve': 3800, 'workshop': 5200, 'pilot': 13500}
HOURS = {'triage': 1, 'brief': 1, 'reserve': 1, 'workshop': 2, 'pilot': 3}
REVENUE = {'franchise': 48.5, 'dining': 34., 'fast': 22.}
DELIVERY = {'franchise': 17.3, 'dining': 12.8, 'fast': 8.5}
POWER = {'franchise': (1.15, 1.12, .64), 'dining': (1.02, .98, .93), 'fast': (.98, .85, 1.10)}


def clip(x, lo=0., hi=1.):
    return max(lo, min(hi, x))


def index(x):
    return clip((x - 100.) / 36., -1.35, 1.6)


def sigmoid(x):
    return 1. / (1. + exp(-clip(x, -20., 20.)))


def avg(parts, default=0.):
    return sum(parts)/len(parts) if parts else default


def match(s, words):
    return any(word in s for word in words)


def gross(l):
    s = l['segment']
    return REVENUE[s] + .9 * l['stores'] - DELIVERY[s] - 4.


def used(l, key):
    return (l.get('touches') or {}).get(key, 0) > 0


def supports(l):
    return sum(v == 'support' for v in l['committee'].values())


def pending(l, week):
    due = l.get('pilot_pending_until') or 0
    return due > week or (due == week and not l.get('pilot_result'))


def stage_signal(s):
    s = str(s).lower()
    if match(s, ('dormant','inactive','idle','out_of','cold','no_plan','not_','not ','none','no_project',
                 'unqual','closed','churn','stale','expired','unknown_only','parked','搁置','休眠','暂无','无意')):
        return -2
    if match(s, ('early','nurtur','latent','watch','later','browse','brows','awareness','explor','pre_','future',
                 'research','learning','monitor','观望','了解','远期')):
        return -1
    if match(s, ('select','short','final','decid','decision','tender','negoti','closing','buy','procure',
                 'late','ready','urgent','hot','rfp','签约','选型','采购','决策')):
        return 2
    if match(s, ('eval','compar','active','qualified','warm','budget','consider','in_market','assess','评估','对比')):
        return 1
    return 0


def complexity(s):
    s = str(s).lower()
    if match(s, ('block','hard','complex','heavy','diffic','legacy','high','risk','deep','custom','red','高','复杂','重')):
        return 1.
    if match(s, ('low','light','easy','simple','clean','standard','ready','green','basic','低','轻','简单')):
        return .0
    return .5


class Record:
    """Consolidate repeated receipts and leads by identity, not by form count."""
    def __init__(self, history):
        self.w = w = max(history)
        self.o = o = history[w]
        self.prev = history.get(w-1, {})
        self.series = {}
        self.reports = {}
        self.closed = {}
        self.lost = []
        self.paid = self.failed = 0
        self.seen = {s: set() for s in SEG}
        self.natural = []
        self.changes = []
        for t in sorted(history):
            ob = history[t]
            for rep in ob['reports']:
                self.reports[rep['week']] = rep
            for d in ob['deliveries']:
                status = d['status']
                if status in ('signed','accepted','terminated','lost'):
                    self.closed[(d['id'], status)] = d
            new = 0
            for key,l in ob['leads'].items():
                if key not in self.series:
                    self.seen[l['segment']].add(key)
                    new += 1
                self.series.setdefault(key, []).append((t, l))
            if t > 1:
                self.natural.append(max(0, new - self.reports.get(t-1, {}).get('new_crm_accounts', 0)))
            old = history.get(t-1)
            if old:
                locks = {}
                for l in ob['leads'].values():
                    j = l.get('reserved_start_week')
                    if j and (l.get('touches') or {}).get('reserve') == t-1:
                        locks[j] = locks.get(j, 0) + (l.get('implementation_units') or 0)
                for k,c in ob['implementation_open'].items():
                    if k in old['implementation_open']:
                        prior = old['implementation_open'][k] - locks.get(int(k),0)
                        if prior > 0:
                            self.changes.append(clip(prior-c))
        done = set()
        for (key,status),d in self.closed.items():
            done.add(key)
            if status == 'lost':
                self.lost.append(str(d.get('reported_reason','')).lower())
            self.paid += status == 'accepted'
            self.failed += status == 'terminated'
        self.live = {k:l for k,l in o['leads'].items() if k not in done}
        self.awards = len({k for k,v in self.closed if v in ('signed','accepted','terminated')})
        self.inflow = (2.4 + sum(self.natural[-7:])) / (3 + len(self.natural[-7:]))
        self.erosion = clip((1.7 + sum(self.changes))/(10 + len(self.changes)), .06, .52)
        engs = sorted(l[0][1]['engagement'] for l in self.series.values())
        self.med = engs[len(engs)//2] if engs else 0
        self.high = engs[int(.85*len(engs))] if engs else 0
        self.cap = {int(k): v for k,v in o['implementation_open'].items() if w < int(k) <= w+4}
        self.balance = o['remaining_yuan']
        self.now = min(5, o['available_sales_hours'])
        self.then = min(5, o['next_week_sales_hours'])
        self.turns = 19 - w
        self.media_spend = sum(r['paid_yuan'] for r in self.reports.values())
        self.supply_loss = min(2, sum(match(x, ('capacity','launch','slot','implement','schedul','timing','排期','档期')) for x in self.lost))
        self.tech_loss = min(2, sum(match(x, ('migrat','technical','integration','pilot','试点','技术')) for x in self.lost))
        self.role_loss = min(2, sum(match(x, ('support','committee','veto','sponsor','内部','共识')) for x in self.lost))

    def engagement(self, v):
        if v <= 0:
            return .04
        scale = max(1, self.high - self.med, .42 * self.med)
        relative = sigmoid(1.1*(v-self.med)/scale)
        if self.high <= 8:
            absolute = clip(v / max(5., 1.25*self.high))
        elif self.high <= 32:
            absolute = clip(v / max(15., 1.35*self.high))
        else:
            absolute = clip(v/90.)
        return .57*relative + .43*absolute

    def pulse(self, s):
        o = self.o
        cycle = o['category_cycle'] or {}
        return (.72 * index(o['pipeline_pulse'][s]) + .18 * avg([index(v) for v in o['market'][s].values()])
                + .10 * index(cycle.get('index',100)))

    def pressure(self, s):
        c = self.o['competitor'][s]
        return .68 * index(c['bundle_index']) + .32 * index(c['copy_index'])


@dataclass(frozen=True, slots=True)
class Work:
    kind: str
    when: int
    role: str = ''
    evidence: str = ''
    start: int = 0

    @property
    def ready(self):
        return self.when + {'reserve': 0, 'pilot': 2}.get(self.kind, 1)

    @property
    def key(self):
        return 'brief_' + self.role if self.kind == 'brief' else self.kind

    def action(self, key):
        result = {'id': key, 'action': self.kind}
        if self.kind == 'brief':
            result.update(role=self.role, evidence=self.evidence)
        if self.kind == 'reserve':
            result['start_week'] = self.start
        return result


def purchase_dates(record, key, lead, stage):
    week = record.w
    selection = lead.get('selection_week')
    diagnostic = lead.get('diagnostic') or {}
    estimate = diagnostic.get('decision_in_weeks')
    if selection is not None:
        center = selection
        offsets = ((-1, .09), (0, .71), (1, .16), (2, .04))
    elif estimate is not None:
        received = week
        for seen, earlier in reversed(record.series[key]):
            if earlier.get('diagnostic') != diagnostic:
                break
            received = seen
        center = received + estimate
        offsets = ((-2, .08), (-1, .18), (0, .43), (1, .20), (2, .08), (3, .03))
    elif stage >= 2:
        center = week
        offsets = ((0, .19), (1, .27), (2, .24), (3, .15), (4, .10), (6, .05))
    elif stage < 0:
        center = week + 2
        offsets = ((0, .08), (1, .11), (2, .14), (3, .16), (4, .16), (6, .16), (9, .12), (13, .07))
    else:
        center = week
        offsets = ((0, .07), (1, .12), (2, .15), (3, .15), (4, .14), (5, .12), (6, .10), (8, .09), (11, .06))
    dates = {}
    for offset, weight in offsets:
        day = center + offset
        if center >= week:
            day = max(week, day)
        if week <= day <= 26:
            dates[day] = dates.get(day, 0.) + weight
    return tuple(sorted(dates.items()))


def slot_survival(spare, consumption):
    if spare < 0:
        return 0.
    if spare > consumption + 7. * sqrt(consumption + 1.):
        return 1.
    term = total = exp(-consumption)
    for i in range(1, spare + 1):
        term *= consumption / i
        total += term
    return clip(total)


class Schedule:
    def __init__(self, record, history):
        self.record = record
        recent = []
        for week, ob in history.items():
            if record.w - 8 <= week:
                recent.extend(v for k, v in ob['implementation_open'].items() if int(k) == week + 4)
        self.typical = (4. * 3.2 + sum(recent)) / (4. + len(recent))
        self.sizes = []
        for observations in record.series.values():
            lead = observations[-1][1]
            if lead.get('implementation_units') and lead['workshop_verified']:
                self.sizes.append((lead['stores'], lead['segment'], lead['implementation_units']))
        self.demand = {}
        self.demand_by_account = {}
        for key, lead in record.live.items():
            selection = lead.get('selection_week')
            if selection is None or not lead['workshop_verified'] or lead.get('reserved_start_week'):
                continue
            if lead.get('pilot_result') == 'blocked':
                continue
            units = lead.get('implementation_units') or 1
            weight = (.20 + .10 * min(3, supports(lead))) * min(3, units)
            for delay, fraction in enumerate((.65, .32, .16)):
                week = selection + delay
                load = weight * fraction
                self.demand[week] = self.demand.get(week, 0.) + load
                self.demand_by_account[key, week] = load

    def sizes_for(self, lead):
        """Before the workshop, average over plausible project sizes, not a hard gate."""
        units = lead.get('implementation_units')
        if units and units > 0:
            return ((units, 1.),)
        stores = lead['stores']
        small = sigmoid((13. - stores)/5.)
        large = .67 * sigmoid((stores - 28.)/8.)
        prior = {1: .08 + .77*small, 2: .82 - .72*small - large, 3: .09 + .9*large, 4: .01 + .10*large}
        for n, segment, size in self.sizes:
            weight = (.58 if segment == lead['segment'] else .27) * exp(-abs(stores - n) / (4. + .20 * stores))
            prior[size] = prior.get(size, 0.) + weight
        total = sum(prior.values())
        return tuple((size, weight/total) for size, weight in prior.items() if weight > 0.)

    def forecast(self, key, dates, lead):
        sizes = self.sizes_for(lead)
        table = {}
        for day, _ in dates:
            probability = delay = 0.
            for size, weight in sizes:
                chance, cost = self.regular(key, day, size, lead.get('launch_preference'))
                probability += weight * chance
                delay += weight * cost
            table[day] = (probability, delay)
        return table

    @staticmethod
    def launch_fit(preference, delay):
        if delay == 0:
            return 1.
        if preference == 'tight':
            return .91 if delay == 1 else .40
        if preference == 'flexible':
            return .99 if delay == 1 else .95
        return .96 if delay == 1 else .79

    def regular(self, key, decision, units, preference):
        record = self.record
        total = delay_cost = 0.
        open_probability = 1.
        for delay in range(3):
            start = decision + delay
            if start > 28:
                break
            demand = self.demand.get(start, 0.) - self.demand_by_account.get((key, start), 0.)
            traffic = (.10 + (1.7 * record.erosion + .04 * record.supply_loss) * (decision - record.w + .45)
                       + min(1.4, demand))
            if start in record.cap:
                probability = slot_survival(record.cap[start] - units, traffic)
            else:
                available = self.typical - .46 - min(.68, .10 * (decision - record.w)) - .45 * demand
                if start == record.w:
                    available -= .50
                probability = .91 * sigmoid(1.12 * (available - units + .45))
            chance = open_probability * probability * self.launch_fit(preference, delay)
            total += chance
            delay_cost += chance * delay
            open_probability *= 1. - probability
        return total, delay_cost


class Account:
    def __init__(self, record, schedule, key, lead, previous):
        self.r = record
        self.key = key
        self.lead = lead
        self.segment = segment = lead['segment']
        self.previous = previous
        self.workshop = lead['workshop_verified']
        self.issue = lead.get('migration_request')
        self.result = lead.get('pilot_result')
        self.held = lead.get('reserved_start_week') or 0
        self.preference = lead.get('launch_preference')
        self.engagement = record.engagement(lead['engagement'])
        self.age = max(0, record.w - lead['first_week'])
        diagnostic = lead.get('diagnostic') or {}
        self.stage = stage_signal(diagnostic.get('stage', ''))
        self.tech = complexity(diagnostic['integration']) if 'integration' in diagnostic else {
            'franchise': .56, 'dining': .40, 'fast': .28,
        }[segment]
        self.roles = dict(zip(ROLES, POWER[segment]))
        self.committee = lead['committee']
        self.support_count = supports(lead)
        self.handoffs = set()
        for touch in lead['internal_handoffs']:
            if touch['week'] >= record.w - 4:
                self.handoffs.add(touch['receiver'])
        self.dates = purchase_dates(record, key, lead, self.stage)
        self.margin = gross(lead)
        self.price = REVENUE[segment] + .9 * lead['stores']
        self.cost = DELIVERY[segment] + 1.5 + 3.8 * self.tech
        assessed = lead.get('selection_week') is not None or diagnostic.get('decision_in_weeks') is not None
        freshness = max(0, self.age - 3) * (.010 if assessed else .022)
        self.active = clip(.65 + .48 * (self.engagement - .42) + .075 * self.stage
                           + .10 * record.pulse(segment) + .067 * self.support_count
                           + .117 * assessed - min(.28, freshness), .10, .99)
        if self.stage == -2 and not lead.get('selection_week'):
            self.active *= .48
        concern = sum(self.roles.get(role, 0.) for role, v in self.committee.items() if v == 'concern')
        support = sum(self.roles.get(role, 0.) for role, v in self.committee.items() if v == 'support')
        renewal = lead.get('renewal_signal') == 'reported_offer'
        source = str(lead.get('source', '')).lower()
        campaign = match(source, ('trade', 'clinic', 'partner', 'campaign', 'content', 'media'))
        self.appeal = (-1.55 + 1.92 * (self.engagement - .43) + .23 * self.stage
                       + .56 * support - .67 * concern + .14 * max(0, self.support_count - 1)
                       + .08 * min(2, len(self.handoffs)) + .14 * campaign - .45 * renewal
                       + .23 * record.pulse(segment) - .35 * record.pressure(segment))
        if lead.get('selection_week') is not None:
            self.appeal += .12
        if not self.workshop:
            prev = record.prev.get('leads', {}).get(key)
            if prev:
                delta = record.engagement(lead['engagement']) - record.engagement(prev['engagement'])
                self.appeal += clip(1.05 * delta, -.25, .25)
        success = (8. + record.paid) / (9. + record.paid + record.failed)
        self.accept_adjustment = clip(.55 * (success - 8. / 9.), -.17, .06)
        self.regular = schedule.forecast(key, self.dates, lead)
        self.pending_until = max(0, lead.get('pilot_pending_until') or 0)
        sent_pilot = previous.get('pilot')
        if sent_pilot is not None and self.result is None:
            self.pending_until = max(self.pending_until, sent_pilot.ready)
        self.pending = pending(lead, record.w) or (self.result is None and self.pending_until >= record.w)
        self.prior_docs = any(previous[k].evidence == 'worksheet' for k in previous if k.startswith('brief_'))
        if 'brief_finance' not in previous and used(lead, 'brief_finance'):
            self.prior_docs = True
        self._terms_cache = {}
        self._value_cache = {}

    def used(self, key):
        return key in self.previous or used(self.lead, key)

    def reach(self, day):
        return sum(p for date, p in self.dates if date >= day)

    def brief(self, role, when):
        evidence = PROOF[role]
        if self.issue == 'documents' and role == 'hq' and self.used('brief_finance') and not self.prior_docs:
            evidence = 'worksheet'
        return Work('brief', when, role, evidence)

    def brief_effect(self, work):
        status = self.committee.get(work.role)
        gain = {'support': .10, 'concern': .94, 'unconfirmed': .77}.get(status, .68)
        gain *= self.roles[work.role] * (.73 + .44 * self.engagement)
        if work.role in self.handoffs or self.lead['declared_role'] == work.role:
            gain *= 1.12
        if status != 'support':
            gain += .08 * min(2, self.support_count) + .035 * self.r.role_loss
        if status == 'concern':
            gain += .17 + .13 * (work.role == 'store') + .04 * (work.evidence == 'worksheet')
        if self.issue == 'documents' and work.evidence == 'worksheet' and not self.prior_docs:
            gain += .13
        return gain

    def terms(self, effective, pilot):
        key = (effective, pilot)
        if key in self._terms_cache:
            return self._terms_cache[key]
        workshop = self.workshop or any(step.kind == 'workshop' for step in effective)
        triage = any(step.kind == 'triage' for step in effective)
        briefs = [step for step in effective if step.kind == 'brief']
        docs = self.prior_docs or any(step.evidence == 'worksheet' for step in briefs)
        appeal = self.appeal + sum(self.brief_effect(step) for step in briefs) + .14 * triage
        if workshop:
            appeal += 1.00 + .13 * self.tech
        acceptance = (.94 - .055 * self.tech if workshop else .88 - .115 * self.tech)
        fit = (.96 - .115 * self.tech if workshop else .80 - .195 * self.tech)
        if self.issue == 'documents':
            fit *= .98 if docs else .69
            acceptance -= .018 if docs else .075
        elif self.issue == 'store_trial':
            fit *= .27 if docs else .21
            acceptance -= .14
        elif docs:
            fit = min(.99, fit + .043 + .04 * self.tech)
            acceptance += .022 * self.tech
        if self.tech > .8 and self.issue is None:
            fit -= .10 + .03 * self.r.tech_loss
            acceptance -= .05
        active = clip(self.active + .027 * workshop + .012 * triage)

        def contract(support_fit, accepted, log_odds):
            won = active * support_fit * sigmoid(log_odds)
            accepted = clip(accepted + self.accept_adjustment, .35, .985)
            cost_share = .57 + .43 * accepted
            return won * (accepted * self.price - cost_share * self.cost), won * cost_share * 2.7

        if pilot is None:
            result = contract(fit, acceptance, appeal)
        else:
            cleared = contract(.98 - .03 * self.tech, .975 - .025 * self.tech, appeal + .29)
            blocked = contract(.065, .47, appeal - .40)
            if pilot == 'passed':
                result = cleared
            elif pilot == 'blocked':
                result = blocked
            else:
                pass_probability = clip(.93 - .16 * self.tech + .025 * docs - .018 * self.r.tech_loss, .62, .95)
                result = tuple(pass_probability * a + (1. - pass_probability) * b for a, b in zip(cleared, blocked))
        self._terms_cache[key] = result
        return result

    def value(self, steps=()):
        if steps in self._value_cache:
            return self._value_cache[steps]
        hold = next((step for step in steps if step.kind == 'reserve'), None)
        pilot = next((step for step in steps if step.kind == 'pilot'), None)
        work = tuple(step for step in steps if step.kind in ('brief', 'workshop', 'triage'))
        total = 0.
        for day, weight in self.dates:
            effective = tuple(step for step in work if step.ready <= day)
            trial = self.result
            if trial is None and ((self.pending_until and self.pending_until <= day) or (pilot and pilot.ready <= day)):
                trial = 'expected'
            net, delay_cost = self.terms(effective, trial)
            start = hold.start if hold and hold.ready <= day else self.held
            if start and day <= start <= day + 2:
                probability = Schedule.launch_fit(self.preference, start - day)
                delay = probability * (start - day)
            else:
                probability, delay = self.regular[day]
            total += weight * (net * probability - delay_cost * delay)
        self._value_cache[steps] = total
        return total


def remaining_work(account, week, plan=()):
    """Generate work that can become effective before a plausible decision."""
    if week > 18:
        return
    r = account.r
    reserved_keys = {step.key for step in plan}
    ordered_trial = next((step for step in plan if step.kind == 'pilot'), None)
    trial_running = account.pending and (week == r.w or week < account.pending_until)
    trial_running = trial_running or (ordered_trial is not None and week < ordered_trial.ready)
    has_workshop = account.workshop or any(step.kind == 'workshop' and step.ready <= week for step in plan)
    available = r.now if week == r.w else r.then if week == r.w + 1 else 5
    if ordered_trial is not None and week == ordered_trial.when + 1:
        available -= 2

    def unused(key):
        return key not in reserved_keys and not account.used(key)

    if available <= 0 or not account.dates:
        return
    if has_workshop and week == r.w and not account.held and unused('reserve'):
        units = account.lead.get('implementation_units')
        if units is not None and units > 0 and (account.result != 'blocked' or account.support_count >= 2):
            for start, space in sorted(r.cap.items()):
                if start <= 28 and space >= units and any(day <= start <= day + 2 for day, _ in account.dates):
                    yield Work('reserve', week, start=start)
    if trial_running or account.reach(week + 1) < .07:
        return
    if available >= 2 and not has_workshop and unused('workshop'):
        yield Work('workshop', week)
    if has_workshop and available >= 3 and unused('pilot') and account.result is None and account.reach(week + 2) >= .18:
        if (week != r.w or r.then >= 2) and (account.issue == 'store_trial' or account.tech >= .70):
            yield Work('pilot', week)
    if available >= 1:
        for role in ROLES:
            if not unused('brief_' + role):
                continue
            brief = account.brief(role, week)
            docs = account.issue == 'documents' and not account.prior_docs and brief.evidence == 'worksheet'
            if account.committee.get(role) != 'support' or docs:
                yield brief
        diagnostic = account.lead.get('diagnostic') or {}
        if (week == r.w and week <= 16 and unused('triage') and not account.workshop
                and not diagnostic and account.lead.get('selection_week') is None):
            yield Work('triage', week)


def information_value(account, action):
    """Approximate the value of better timing and technical information for later work."""
    r = account.r
    if r.turns <= 1:
        return 0.
    if action.kind == 'workshop':
        useful = .45 + .026 * account.margin + .27 * account.tech
        if account.lead.get('selection_week') is None:
            useful += .27
        return useful * account.reach(action.ready + 1) * (.52 + .48 * account.active)
    if action.kind != 'triage' or account.used('workshop'):
        return 0.
    workshop = Work('workshop', r.w + 1)
    effect = account.value((workshop,)) - account.value()
    if effect < 1.45:
        return 0.
    uncertain = clip(1. - abs(effect - 5.3) / 7., .22, 1.)
    return ((.88 + .027 * account.margin) * uncertain * account.reach(r.w + 2)
            * (.64 + .45 * account.engagement))


def followup_cost(work, price):
    return price * (FEE[work.kind] / 1000.)


def sequence_gain(account, first, price):
    """Value the optional next steps enabled or improved by the current order."""
    r = account.r
    if r.turns <= 1 or first.kind == 'triage':
        return 0.
    initial = (first,)
    first_value = account.value(initial)
    baseline = account.value()
    next_week = first.ready if first.kind == 'pilot' else first.when + 1
    next_steps = list(remaining_work(account, next_week, initial))
    next_steps.sort(key=lambda step: account.value(initial + (step,)) - first_value - followup_cost(step, price), reverse=True)
    best = 0.

    def opportunity(suffix):
        cost = sum(followup_cost(step, price) + .17 * HOURS[step.kind] for step in suffix)
        if FEE[first.kind] + sum(FEE[step.kind] for step in suffix) > r.balance:
            return 0.
        additional = account.value(initial + suffix) - first_value - cost
        independent = max(0., account.value(suffix) - baseline - cost)
        return additional - independent

    # A launch hold can be made on the second week of a trial, even though
    # other work on this buyer is suspended. Count only capacity visible now.
    holding = 0.
    lead = account.lead
    units = lead.get('implementation_units') or 0
    if (first.kind in ('pilot', 'brief') and account.workshop and units and r.then >= 1
            and not account.held and not account.used('reserve')
            and FEE['reserve'] + FEE[first.kind] <= r.balance):
        for start, free in r.cap.items():
            if start < r.w + 2 or start > 28 or free < units:
                continue
            hold = Work('reserve', r.w + 1, start=start)
            if not any(day <= start <= day + 2 for day, _ in account.dates):
                continue
            survival = slot_survival(free - units, 1.7 * r.erosion + .07)
            holding = max(holding, .88 * survival * opportunity((hold,)))
    for step in next_steps[:4]:
        suffix = (step,)
        best = max(best, opportunity(suffix))
        if step.kind == 'pilot' or r.turns <= 2:
            continue
        for later in remaining_work(account, step.when + 1, initial + suffix):
            if later.kind == 'brief':
                best = max(best, .85 * opportunity(suffix + (later,)))
    return max(.56 * best, holding)


def followup_prices(record):
    runway = record.balance / max(1, record.turns)
    shortfall = clip((12600. - runway) / 22000., 0., .48)
    return 1. + shortfall * clip((record.turns - 1.) / 5.)


def followup_options(account, price):
    baseline = account.value()
    r = account.r
    options = []
    for work in remaining_work(account, r.w):
        fee = FEE[work.kind]
        if fee > r.balance:
            continue
        incremental = account.value((work,)) - baseline
        information = information_value(account, work)
        score = incremental + information - followup_cost(work, price)
        if work.kind == 'reserve':
            units = account.lead['implementation_units']
            spare = r.cap[work.start] - units
            score -= .20 * units * sigmoid(.65 - spare)
        elif work.kind == 'pilot':
            score -= .35 if r.turns > 1 else .10
        if work.kind in ('workshop', 'brief', 'pilot', 'reserve') and incremental > .28 * fee / 1000.:
            score += sequence_gain(account, work, price)
        if score > .08:
            options.append((work, score))
    return options


def followup_plans(record, groups):
    """Keep high-value feasible combinations, including cheaper combinations for activities."""
    starts = sorted(record.cap)
    start_index = {start: i for i, start in enumerate(starts)}
    slots = tuple(record.cap[start] for start in starts)
    groups.sort(key=lambda group: max(score for _, score in group[1]), reverse=True)
    states = {(0, 0, 0, (0,) * len(starts)): (0., ())}
    for account, choices in groups:
        additions = []
        for work, score in choices:
            index = start_index.get(work.start)
            units = account.lead['implementation_units'] if index is not None else 0
            next_hours = 2 if work.kind == 'pilot' else 0
            additions.append((work, score, FEE[work.kind], HOURS[work.kind], next_hours, index, units))
        updated = dict(states)
        for (cost, hours, next_hours, used_slots), (score, orders) in states.items():
            for work, value, fee, duration, spill, slot, units in additions:
                if cost + fee > record.balance or hours + duration > record.now or next_hours + spill > record.then:
                    continue
                capacity = used_slots
                if slot is not None:
                    total = used_slots[slot] + units
                    if total > slots[slot]:
                        continue
                    capacity = used_slots[:slot] + (total,) + used_slots[slot+1:]
                key = (cost + fee, hours + duration, next_hours + spill, capacity)
                value += score
                previous = updated.get(key)
                if previous is None or value > previous[0]:
                    updated[key] = (value, orders + ((account.key, work),))
        if len(updated) > 1100:
            by_hours = [[] for _ in range(record.now + 1)]
            for key, plan in updated.items():
                by_hours[key[1]].append((key, plan))
            updated = {}
            for bucket in by_hours:
                bucket.sort(key=lambda item: item[1][0], reverse=True)
                updated.update(bucket[:120])
                if len(bucket) > 120:
                    bucket.sort(key=lambda item: item[1][0] - .00030 * item[0][0], reverse=True)
                    updated.update(bucket[:42])
        states = updated
    by_cost = {}
    for (cost, _, _, _), plan in states.items():
        if cost not in by_cost or by_cost[cost][0] < plan[0]:
            by_cost[cost] = plan
    frontier = []
    best = -1.
    for cost, (score, orders) in sorted(by_cost.items()):
        if score > best:
            best = score
            frontier.append((cost, score, orders))
    return frontier


# Yield, relative quality of a new opportunity, reach among warm accounts,
# and marginal reach of a placement upgrade. Shrink observations to these priors.
CHANNEL = {'trade': (2.65, .83, .195, .37), 'partner': (2.48, 1.09, .255, .39),
           'clinic': (2.09, 1.21, .315, .34)}
PRIOR_STORES = {'franchise': 21., 'dining': 13., 'fast': 8.}


def exposure(ob, seg, role, channel):
    heat = index(ob['market'][seg][role])
    pulse = index(ob['pipeline_pulse'][seg])
    competition = ob['competitor'][seg]
    copy = index(competition['copy_index'])
    deal = index(competition['bundle_index'])
    attention = index(ob['media'][channel]['attention_index'])
    coverage = index(ob['partner_coverage'][seg]) if channel == 'partner' else 0.
    cycle = index((ob['category_cycle'] or {}).get('index', 100))
    rating = (.165 * heat + .143 * pulse + .168 * attention + .215 * coverage
              + .05 * cycle - .095 * copy - .032 * deal)
    return exp(clip(rating, -.77, .66))


def pool_size(count):
    return clip((27 - count) / 27.) ** .77


def new_leads_prior(ob, seg, role, channel, count):
    role_fit = .65 + .35 * POWER[seg][ROLES.index(role)]
    age = max(0, ob['week'] - 7)
    return CHANNEL[channel][0] * role_fit * exposure(ob, seg, role, channel) * pool_size(count) * (1. - age * .016)


class MediaModel:
    def __init__(self, r, history):
        self.r = r
        self.stats = {}
        self.closings = {}
        self.support_lift = {}
        self.outcomes = []
        self.impressions = {}
        for week, report in sorted(r.reports.items()):
            if week not in history:
                continue
            ob = history[week]
            seg, role, channel = (report[k] for k in ('segment', 'role', 'channel'))
            if seg not in SEG or role not in ROLES or channel not in BASE:
                continue
            before = sum(r.series[k][0][0] <= week for k in r.seen[seg])
            expect = new_leads_prior(ob, seg, role, channel, before)
            if report['won_boost']:
                expect *= 1. + CHANNEL[channel][3]
            got = report['new_crm_accounts']
            # Very large events are informative but should not set the spend for an entire run.
            actual = min(got, 2. + 2.4 * max(1., expect))
            actual = max(0., actual)
            for k in ('all', seg, channel, role, (seg, channel), bool(report['won_boost'])):
                row = self.stats.setdefault(k, [0., 0., 0])
                row[0] += actual
                row[1] += expect
                row[2] += 1
            self.impressions.setdefault((seg, role), []).append(week)
            self.impressions.setdefault((seg, channel), []).append(week)
            self.impressions.setdefault(seg, []).append(week)
            quote = ob['media'][channel]['reference_yuan']
            if report['bid_yuan'] and quote > 0:
                if report['won_boost']:
                    ratio = (report['paid_yuan'] - BASE[channel]) / quote
                    self.closings.setdefault(channel, []).append(clip(ratio,.50,1.65))
                elif report['bid_yuan'] >= .9 * quote:
                    self.closings.setdefault(channel, []).append(clip(report['bid_yuan'] / quote + .12, 1., 1.65))
            following = history.get(week + 1, {}).get('leads', {})
            for key, lead in ob['leads'].items():
                if lead['segment'] != seg or key not in following:
                    continue
                next_lead = following[key]
                if lead['committee'].get(role) == 'support':
                    continue
                if any(t in (week, week+1) for t in next_lead['touches'].values() if t):
                    continue
                change = next_lead['committee'].get(role) != lead['committee'].get(role)
                improved = (next_lead['committee'].get(role) == 'support') or (change and next_lead['committee'].get(role) == 'unconfirmed')
                rise = next_lead['engagement'] > lead['engagement']
                self.support_lift.setdefault(channel, []).append(float(improved) + .25 * (rise and not improved))
            if got:
                leads = [l for k,l in following.items() if k not in ob['leads'] and l['segment'] == seg]
                for lead in leads[:got]:
                    row = self.outcomes
                    row.append((seg, channel, r.engagement(lead['engagement']), supports(lead)))
        self.margins = {}
        for s in SEG:
            stores = [r.series[k][0][1]['stores'] for k in sorted(r.seen[s])]
            store_count = (4. * PRIOR_STORES[s] + sum(stores)) / (4 + len(stores))
            self.margins[s] = REVENUE[s] + .9 * store_count - DELIVERY[s] - 4.
        global_ratio = self.response('all', 6.5)
        self.channel_lift = {}
        for c in BASE:
            observations = self.support_lift.get(c, [])
            self.channel_lift[c] = clip((1.6 + sum(observations)) / (1.6 + .154 * len(observations)), .55, 1.6)
        self.global_yield = clip(global_ratio, .38, 1.9)
        self.boost_yield = clip(self.response(True, 12.) / self.response(False, 12.), .65, 1.38)

    def response(self, key, prior):
        actual, expected, _ = self.stats.get(key, (0., 0., 0))
        return (prior + actual) / (prior + expected)

    def adjusted(self, key, strength):
        actual, expected, _ = self.stats.get(key, (0., 0., 0))
        return clip((strength + actual) / (strength + self.global_yield * expected), .55, 1.68)

    def quality(self, s, channel):
        signal = [(.58*(eng - .45) + .22*(min(2, supp) - .50)) for seg,c,eng,supp in self.outcomes if c == channel]
        return clip(1. + sum(signal)/(4. + len(signal)), .76, 1.30)

    def saturation(self, s, role, channel):
        r = self.r
        by_role = self.impressions.get((s, role), [])
        by_channel = self.impressions.get((s, channel), [])
        by_segment = self.impressions.get(s, [])
        tired = sum(.70 * exp(-.59 * (r.w - week - 1)) for week in by_role)
        tired += sum(.16 * exp(-.63 * (r.w - week - 1)) for week in by_channel)
        tired += sum(.053 * exp(-.62 * (r.w - week - 1)) for week in by_segment)
        tired += .055 * max(0, len(by_role) - 1)
        return exp(-min(1.38, tired))

    def quote(self, channel, willing, cash):
        quote = self.r.o['media'][channel]['reference_yuan']
        estimates = self.closings.get(channel, ())
        center = quote * (4. + sum(estimates)) / (4 + len(estimates))
        if center <= 0:
            center = 2200.
        bid = int(min(willing, cash, 1.30*center, 7300))
        if bid < .68 * center:
            return 0, 0., 0.
        prob = sigmoid(8.5 * (bid/center - .99))
        expected = min(.99*center, (bid - .108*center))
        return bid, prob, expected

    def reach(self, s, role, channel):
        ob = self.r.o
        count = len(self.r.seen[s])
        base = new_leads_prior(ob, s, role, channel, count)
        ratio = (self.global_yield * self.adjusted(channel, 6.4)**.85 * self.adjusted(s, 7.)**.65
                 * self.adjusted(role, 9.)**.48 * self.adjusted((s, channel), 7.)**.37)
        return min(max(0, 27-count), base * clip(ratio,.24,2.65))


def warm_pool(accounts):
    values = {(s, role): 0. for s in SEG for role in ROLES}
    for a in accounts:
        if a.result == 'blocked' or a.reach(a.r.w + 1) < .15:
            continue
        for role in ROLES:
            work = Work('brief', a.r.w, role, PROOF[role])
            direct = max(0., a.value((work,)) - a.value())
            indirect = .025 * a.margin * a.active * a.reach(a.r.w + 1)
            if a.committee.get(role) == 'support':
                indirect *= .38
            if a.used(work.key):
                direct *= .69
            values[a.segment, role] += .83 * direct + indirect
    return values


def campaign_options(model, accounts, groups, typical_cost):
    r = model.r
    if r.balance < 7800:
        return []
    warm = warm_pool(accounts)
    pace = max(0., (r.balance - typical_cost) / max(1, r.turns - 1))
    orders = len(groups)
    busy = clip((orders - 3.) / 8.)
    empty = clip((2 - orders) / 2.)
    cash_strain = clip((15100. - pace) / 8500., 0., 1.5) if r.turns > 1 else 0.
    followup_floor = (5800. + 2500. * busy - 1700. * empty) * (r.turns - 1)
    max_spend = int(r.balance - followup_floor)
    if max_spend < 7800:
        return []
    price = 1.01 + .37 * cash_strain + .10 * busy
    price += .085 * clip((r.media_spend - 7000 * (r.w - 1)) / 29000., 0., 1.7)
    if r.turns == 1:
        price = 1.04
    # Campaigns need time to translate into work, role consensus and a sale.
    time_fit = (1.03 - .021 * max(0, r.w - 6)) * {1:.45, 2:.63, 3:.78, 4:.90}.get(r.turns,1.)
    options = []
    for s in SEG:
        for role_index, role in enumerate(ROLES):
            power = POWER[s][role_index]
            for channel, (prior, quality, coverage, extra) in CHANNEL.items():
                base = BASE[channel]
                if base > max_spend:
                    continue
                reach = model.reach(s, role, channel)
                per_account = model.margins[s] * {'franchise':.148, 'dining':.155, 'fast':.146}[s]
                per_account *= quality * model.quality(s, channel) * (.51 + .49 * power)
                per_account *= exp(.081 * r.pulse(s) - .098 * r.pressure(s))
                demand = exposure(r.o, s, role, channel)
                fatigue = model.saturation(s, role, channel)
                new_value = reach * per_account * time_fit * (1. - .245 * busy)
                new_value *= 1. - .155 * cash_strain
                known_value = coverage * model.channel_lift[channel] * warm[s, role] * sqrt(demand)
                # Reach also includes contacts that do not leave an identifiable form yet.
                latent = 1.45 * (model.margins[s] / 39.) * demand**.65 * pool_size(len(r.seen[s])) * time_fit
                value = fatigue * (new_value + known_value + latent)
                upgrade = extra * model.boost_yield**.76 * fatigue * (new_value + .84*known_value + .76*latent)
                count = model.stats.get(channel, (0., 0., 0))[-1]
                exploration = (.9 + 1.20 * (count == 0)) * clip((11 - r.w) / 6.) / (1. + .38 * count)
                if not r.reports and s == 'franchise':
                    exploration += 2.0
                if not model.impressions.get(s) and role == 'hq':
                    exploration += .54
                score = value - price * base / 1000. + exploration
                if score <= 0.:
                    continue
                spec = dict(channel=channel, evidence=PROOF[role], role=role, segment=s, bid_yuan=0)
                options.append((base, score, spec))
                willing = 1000. * upgrade / (price + .08)
                bid, chance, paid = model.quote(channel, willing, max_spend - base)
                if bid:
                    extra_value = chance * (upgrade - price * paid/1000.)
                    options.append((base + bid, score + extra_value, dict(spec, bid_yuan=bid)))
    return options


def optimize(r, history, previous):
    if r.w > 18 or r.balance < min(FEE.values()):
        return None, ()
    schedule = Schedule(r, history)
    accounts = []
    groups = []
    price = followup_prices(r)
    for key, lead in sorted(r.live.items()):
        if lead['segment'] not in SEG:
            continue
        account = Account(r, schedule, key, lead, previous.get(key, {}))
        accounts.append(account)
        if r.now > 0:
            choices = followup_options(account, price)
            if choices:
                groups.append((account, choices))
    frontier = followup_plans(r, groups)
    typical = frontier[-1][0]
    campaigns = [(0, 0., None)]
    if r.balance >= min(BASE.values()):
        campaigns += campaign_options(MediaModel(r, history), accounts, groups, typical)
    best_score = 0.
    best = None, ()
    for cost, value, orders in frontier:
        for spend, benefit, campaign in campaigns:
            if spend + cost > r.balance or benefit + value <= best_score:
                continue
            score = benefit + value
            if r.turns > 1:
                liquidity = (r.balance - spend - cost) / (r.turns - 1)
                minimum = min(7500., .68 * r.balance / r.turns)
                score -= .00053 * min(spend + cost, max(0., minimum - liquidity) * (r.turns - 1))
            if score > best_score:
                best_score = score
                best = campaign, orders
    return best


def checked(observation, previous, campaign, orders):
    """Rebuild a legal order from the actual opening, charging the full bid cap."""
    o = observation
    w = o['week']
    balance = o['remaining_yuan']
    now = min(5, o['available_sales_hours'])
    then = min(5, o['next_week_sales_hours'])
    slots = dict(o['implementation_open'])
    chosen = {}
    for key, work in orders:
        if key in chosen or key not in o['leads'] or work.when != w:
            continue
        l = o['leads'][key]
        prior = previous.get(key, {})
        kind = work.kind
        if kind not in FEE or work.key in prior or used(l, work.key):
            continue
        if balance < FEE[kind] or now < HOURS[kind]:
            continue
        if kind in ('pilot', 'reserve') and not l['workshop_verified']:
            continue
        if kind != 'reserve':
            if pending(l, w) or ('pilot' in prior and prior['pilot'].ready > w):
                continue
        if kind == 'workshop' and l['workshop_verified']:
            continue
        if kind == 'brief' and (work.role not in ROLES or work.evidence not in PROOF.values()):
            continue
        if kind == 'pilot':
            if then < 2 or l['pilot_result'] is not None:
                continue
            then -= 2
        if kind == 'reserve':
            units = l['implementation_units']
            start = work.start
            if type(start) is not int or not w < start <= w + 4 or l['reserved_start_week'] is not None:
                continue
            if units is None or units < 1 or slots.get(str(start), -1) < units:
                continue
            slots[str(start)] -= units
        balance -= FEE[kind]
        now -= HOURS[kind]
        chosen[key] = work
    action = {}
    if chosen:
        action['nurture'] = [work.action(key) for key, work in chosen.items()]
    if campaign is not None:
        bid = campaign['bid_yuan']
        channel = campaign['channel']
        if (type(bid) is int and bid >= 0 and channel in BASE and BASE[channel] + bid <= balance
                and campaign['segment'] in SEG and campaign['role'] in ROLES and campaign['evidence'] in PROOF.values()):
            action['campaign'] = dict(channel=channel, segment=campaign['segment'], role=campaign['role'],
                                      evidence=campaign['evidence'], bid_yuan=bid)
    return action, chosen


_history = {}
_sent = {}


def decide(observation):
    """Run once at the opening of each operating week."""
    week = observation['week']
    if not 1 <= week <= 18:
        return {}
    if week == 1 or (_history and week < max(_history)):
        _history.clear()
        _sent.clear()
    _history[week] = deepcopy(observation)
    previous = {}
    for t, order in _sent.items():
        if t < week:
            for key, work in order.items():
                previous.setdefault(key, {})[work.key] = work
    r = Record(_history)
    campaign, orders = optimize(r, _history, previous)
    action, _sent[week] = checked(observation, previous, campaign, orders)
    return action
