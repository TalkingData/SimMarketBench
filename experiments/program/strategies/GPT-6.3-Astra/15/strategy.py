"""Weekly team campaigns and file routing."""

from collections import defaultdict
from math import exp, sqrt
from random import Random


HANDOFF_STAGES = ('待接手', '待重新接手')
REVIEW_STAGE = '待评审'
RETURN_STAGE = '退回在途'
NO_CAMPAIGN = (None, 'join', 0, False)

# Shared predictors for participation and for collaboration after joining.
# Action effects are last so the static part can be reused across campaigns.
INVITE, JOIN_REWARD, JOINT_REWARD, WORKSHOP, GUEST_INVITE = range(18, 23)
JOIN_PRIOR = (
    -2.75, -0.55, -0.32, -0.21, 0.31, -0.44, 0.77, 0.36, 0.25,
    0.52, 0.30, -0.97, 0.0, 0.0, 0.0, 0.0, 0.10, 0.36,
    1.08, 1.25, 1.14, 0.16, 0.05,
)
JOINT_PRIOR = (
    -2.49, -0.41, -0.23, -0.13, 0.46, -0.28, 0.73, 0.83, 0.84,
    0.36, 0.24, -0.12, 0.46, 1.10, 0.11, 0.87, -0.29, 0.60,
    0.06, 0.09, 0.86, 0.77, 0.0,
)
PENALTY = (
    3, 14, 19, 22, 17, 22, 29, 27, 22, 20, 27, 20, 27, 24, 15, 24,
    19, 22, 20, 12, 12, 13, 26,
)
# Two bases let the data distinguish a small, quickly saturated incentive
# from one for which the largest amount tested still makes a difference.
JOIN_CURVE, JOINT_CURVE = 23, 24
JOIN_PRIOR += (0.0, 0.0)
JOINT_PRIOR += (0.0, 0.0)
PENALTY += (8, 8)


def probability(score):
    return 1.0 / (1.0 + exp(-score))


def trial_number(team, week, salt):
    value = (team * 0x9E3779B1 + week * 0x27D4EB2D + salt) & 0xFFFFFFFF
    value = ((value ^ (value >> 16)) * 0x7FEB352D) & 0xFFFFFFFF
    value = ((value ^ (value >> 15)) * 0x846CA68B) & 0xFFFFFFFF
    return (value ^ (value >> 16)) / 4294967296


def reward_dose(amount):
    return amount / (amount + 9.0)


def curve(dose):
    return 3.0 * dose * (dose - 0.50)


def targeted(audience, person):
    return audience == 'all' or audience == ('guest' if person >= 6 else 'staff')


def with_campaign(base, campaign, person, new=False, other_new=0, joining=False):
    audience, trigger, amount, workshop = campaign
    invited = new and targeted(audience, person)
    dose = reward_dose(amount) if invited else 0.0
    a, b = (dose, 0.0) if trigger == 'join' else (0.0, dose)
    return base[:14] + (float(new and not joining), min(other_new, 4) / 4, base[16], base[17],
                        float(invited), a, b, float(workshop), float(invited and person >= 6),
                        curve(a), curve(b))


def solve(h, g):
    # In-place elimination on a small positive-definite matrix. Only
    # the lower triangle of h has been accumulated.
    n = len(g)
    for j in range(n):
        inv = 1 / h[j][j]
        for i in range(j + 1, n):
            hi = h[i]
            if hi[j]:
                f = hi[j] * inv
                g[i] -= f * g[j]
                for k in range(j + 1, i + 1):
                    hi[k] -= f * h[k][j]
    for j in range(n - 1, -1, -1):
        g[j] = (g[j] - sum(h[k][j] * g[k] for k in range(j + 1, n))) / h[j][j]
    return g


class ResponseModel:
    def __init__(self, prior, limit):
        self.prior = prior
        self.weights = list(prior)
        self.samples = []
        self.limit = limit
        self.penalty = list(PENALTY)
        if prior is JOIN_PRIOR:
            self.penalty[JOIN_REWARD] = self.penalty[JOINT_REWARD] = 2.25
            self.penalty[JOIN_CURVE] = self.penalty[JOINT_CURVE] = 5.0
            self.penalty[INVITE] = 6.0
            self.penalty[WORKSHOP] = 13.0
        else:
            self.penalty[JOIN_REWARD] = self.penalty[JOINT_REWARD] = 7.0

    def update(self, observations):
        if not observations:
            return
        self.samples.append(observations)
        rng = Random(907)
        # Keep good coverage of the opening experiments when subsampling.
        count = self.limit // (len(self.samples) + 1)
        rows = []
        for t, group in enumerate(self.samples):
            n = count * (2 if t == 0 else 1)
            for features, y in (rng.sample(group, n) if len(group) > n else group):
                rows.append(([(j,x) for j,x in enumerate(features) if x], y))
        w = self.weights
        dim = len(w)
        for _ in range(3 if len(self.samples) == 1 else 2):
            g = [lam * (mu - v) for lam, mu, v in zip(self.penalty, self.prior, w)]
            h = [[0.0] * dim for _ in range(dim)]
            for j, lam in enumerate(self.penalty):
                h[j][j] = lam
            for row, target in rows:
                p = probability(sum(w[j] * x for j,x in row))
                err, var = target - p, p * (1 - p)
                for j,x in row:
                    g[j] += err * x
                    a, hj = var * x, h[j]
                    for k,y in row:
                        if k > j:
                            break
                        hj[k] += a * y
            change = solve(h, g)
            factor = min(1.0, 3.0 / (0.01 + max(abs(v) for v in change)))
            for j in range(dim):
                w[j] = clip(w[j] + factor * change[j], -7.0, 7.0)


def refuse_handoff(event):
    return '请求改派' in event or '拒绝接手' in event or '拒绝修订' in event


def sends_handoff(event):
    return (event in ('接手', '交接', '转交', '客户转交', 'handoff') or
            (any(word in event for word in ('接手', '交接', '转交', '待修', '修订')) and
             any(word in event for word in ('指派', '通知', '送达', '转交', '发出', '投递', '收到', '安排'))))


def successful_work(event):
    return (event in ('修订', '评审', '审核', '编辑', '批注', 'review', 'edit') or
            any(word in event for word in ('完成修订', '修订完成', '提交修订', '评审通过', '通过评审', '复核通过')))


class Project:
    def __init__(self, project, summary, week, market):
        self.id = project['id']
        self.week = week
        self.due = project['due']
        self.remaining = self.due - week
        self.version = project['version']
        self.opening_version = market.opening_versions.setdefault(self.id, self.version)
        self.handoff_delays = market.handoff_delays.get((self.id, self.version), {})
        self.stage = project['stage']
        self.complete = project['complete'] or self.stage == '已交付'
        self.initial_editor = project['editor']
        self.initial_reviewer = project['reviewer']
        self.needs_review = self.initial_reviewer is not None
        self.members = {row[0]: row for row in project['members']}
        self.staff = [row for row in self.members.values() if row[0] < 6]
        self.guests = [row for row in self.members.values() if row[0] >= 6]
        self.access = set(project['review_access'])
        self.joined_staff = sum(row[1] for row in self.staff)
        self.joined_guests = sum(row[1] for row in self.guests)
        self.active_staff = summary[4]
        self.joint_people = summary[7]
        self.streak = summary[8]
        self.refusals = defaultdict(int)
        self.work_history = defaultdict(float)
        self.handoff_history = market.handoffs.get(self.id, {})
        self.pending = {person: sent for (version, person), sent in self.handoff_history.items()
                        if version == self.version}
        self.sent = set(self.pending)
        self.refused_now = set()
        for _, person, event, target in project['history']:
            if successful_work(event):
                self.work_history[person] += 0.45
            if type(target) is int and any(word in event for word in ('指派', '转交', '接手', '评审', '交接')):
                self.work_history[target] += 0.25
        for when, person, event, version, _ in project['events']:
            if refuse_handoff(event):
                self.refusals[person] += 1
                if version == self.version:
                    self.refused_now.add(person)
                    self.sent.add(person)
            elif successful_work(event):
                self.work_history[person] += 0.8
            elif version == self.version and 1 <= person <= 5 and sends_handoff(event):
                self.sent.add(person)
                self.pending[person] = min(when, self.pending.get(person, when))
        for person in self.refused_now:
            self.pending.pop(person, None)
        self.attempts = market.attempts.get(self.id, {})
        self.competitor = market.competitor
        self.handoff = None
        self.review = None
        self.handoff_value = 0.0
        self.review_value = 0.0
        self.edit_forecast = 0.0
        self.review_slots = {}

    def base_features(self, row, planned=False):
        person, _, active, joint, experience, _, _, _ = row
        if person >= 6:
            file_contact = self.needs_review and not self.complete and (
                person == self.initial_reviewer or person in self.access)
        else:
            file_contact = not self.complete and (person == self.initial_editor or person in self.pending)
        near = 1.0 / (1.0 + 0.30 * abs(self.remaining - 1))
        return (1.0, float(person >= 6), float(self.competitor), (self.week - 1) / 7,
                near, min(max(0, -self.remaining) / 3, 1),
                max(0, self.joined_staff - 1) / 5, self.active_staff / 6,
                min(self.streak, 3) / 3, float(file_contact), min(experience, 8) / 8,
                min(self.attempts.get(person, 0), 5) / 5, float(active), float(joint > 0),
                0.0, 0.0, float(self.complete), float(planned))

    def editor_skill(self, row):
        person = row[0]
        return min(0.94, max(0.13, 0.34 + 0.064 * min(row[4], 7) +
                                0.045 * min(self.work_history[person], 3) +
                                0.115 * (person == self.initial_editor) +
                                0.060 * row[2] + 0.028 * bool(row[3]) -
                                0.14 * min(2, self.refusals[person])))

    def reviewer_skill(self, row):
        person = row[0]
        return min(0.96, 0.39 + 0.062 * min(row[4], 7) +
                   0.046 * min(self.work_history[person], 3) +
                   0.105 * (person == self.initial_reviewer) + 0.045 * row[2] +
                   0.025 * bool(row[3]))

    def batch_cost(self, campaign):
        audience, _, amount, workshop = campaign
        recipients = sum(not row[1] and targeted(audience, row[0]) for row in self.members.values())
        return 1200 * workshop + (35 + 100 * amount) * recipients

    def campaign_snapshot(self, campaign, handoff, review):
        return campaign, {row[0]: (row[1], self.base_features(row, row[0] in (handoff, review)))
                          for row in self.members.values()}


class Market:
    def __init__(self):
        self.week = 0
        self.competitor = False
        self.previous = {}
        self.handoffs = defaultdict(dict)
        self.opening_versions = {}
        self.handoff_checks = {}
        self.reward_response = 0.5
        self.handoff_delays = defaultdict(dict)
        self.attempts = defaultdict(dict)
        self.join = ResponseModel(JOIN_PRIOR, 4600)
        self.joint = ResponseModel(JOINT_PRIOR, 5200)

        # Beta priors for activity: inactive, active, in joint work, new.
        self.online = [[14, 35], [24, 35], [29, 35], [35, 40]]
        self.outcomes = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
        self.decisions = self.contracts = self.seats = 0
        self.won_complete = 0
        self.won_repeat = 0
        self.won_regular = 0
        self.regular_seats = 0
        self.regular_joined = 0
        self.regular_max = 0
        self.workshops = defaultdict(int)

    @property
    def new_active(self):
        yes, total = self.online[3]
        return yes / total

    def active_rate(self, row):
        bucket = 2 if row[3] else int(bool(row[2]))
        yes, total = self.online[bucket]
        return clip(yes / total, 0.06, 0.98)

    def update_outcomes(self, records, summaries):
        for team, project in records.items():
            if team not in self.previous:
                continue
            summary = summaries[team]
            won = bool(summary[9] or project['seats'])
            lost = not won and is_closed(project, summary)
            status = self.outcomes[clip(project['due'] - self.week, -3, 4)]
            status[0] += 1
            status[1] += won
            status[2] += lost
            status[3] += project['seats']
            status[4] += project['complete']
            status[5] += won and project['complete']
            self.decisions += won or lost
            if won:
                self.contracts += 1
                self.seats += project['seats']
                self.won_complete += project['complete']
                self.won_repeat += summary[8] >= 2
                staff = [m for m in project['members'] if m[0] < 6]
                joined = sum(m[1] for m in staff)
                if joined < len(staff):
                    self.won_regular += 1
                    self.regular_seats += project['seats']
                    self.regular_joined += joined
                    self.regular_max += len(staff)

    def learn(self, records):
        for team, (version, candidates) in self.handoff_checks.items():
            record = records[team]
            key = team, version
            if record['version'] != version or record['stage'] not in HANDOFF_STAGES:
                self.handoff_delays.pop(key, None)
                continue
            for row in record['members']:
                person, _, active = row[:3]
                if active and person in candidates:
                    counts = self.handoff_delays[key]
                    counts[person] = counts.get(person, 0) + 1
        join_data = []
        joint_data = []
        for team, (campaign, last_members) in self.previous.items():
            project = records.get(team)
            if project is None:
                continue
            members = project['members']
            new_count = sum(row[1] and row[0] in last_members and not last_members[row[0]][0]
                            for row in members)
            for row in members:
                person, joined, _, joint = row[:4]
                if person not in last_members:
                    continue
                was_joined, base = last_members[person]
                if not was_joined:
                    join_data.append((with_campaign(base, campaign, person, new=True, joining=True), joined))
                if joined:
                    bucket = 3 if not was_joined else 2 if base[13] else int(base[12])
                    self.online[bucket][0] += row[2]
                    self.online[bucket][1] += 1
                    is_new = not was_joined
                    joint_data.append((with_campaign(base, campaign, person, is_new, new_count - is_new),
                                       int(joint > 0)))
        self.join.update(join_data)
        self.joint.update(joint_data)
        # What fraction of paid-for signups would be incremental? Compare
        # to a zero-bounty message, holding role and opening state fixed.
        if join_data:
            w = self.join.weights
            dose = reward_dose(11)
            incentive = max(w[JOIN_REWARD] * dose + w[JOIN_CURVE] * curve(dose),
                            w[JOINT_REWARD] * dose + w[JOINT_CURVE] * curve(dose))
            extra, total, free = 0.0, 0.0, 0.0
            count = 0
            for row, _ in join_data:
                if row[1]:
                    continue
                score = dot(row[:18], w) + w[INVITE]
                baseline = probability(score)
                paid = probability(score + incentive)
                extra += paid - baseline
                total += paid
                free += baseline
                count += 1
            if count >= 20:
                fraction = (extra + 3) / (total + 8)
                demand = clip(0.25 + 1.70 * (fraction - 0.37) + 1.45 * (0.20 - free / count))
                self.reward_response = 0.25 * self.reward_response + 0.75 * demand

    def remember(self, project, campaign, handoff, review):
        self.previous[project.id] = project.campaign_snapshot(campaign, handoff, review)
        if project.stage in HANDOFF_STAGES and project.pending:
            eligible = {i for i in project.pending if i in project.members and project.members[i][5]}
            self.handoff_checks[project.id] = project.version, eligible
        if handoff is not None:
            self.handoffs[project.id][(project.version, handoff)] = self.week
        self.workshops[project.id] += campaign[3]
        audience = campaign[0]
        if audience:
            attempts = self.attempts[project.id]
            for row in project.members.values():
                if not row[1] and targeted(audience, row[0]):
                    attempts[row[0]] = attempts.get(row[0], 0) + 1


def dot(features, weights):
    return sum(a * b for a, b in zip(features, weights) if a)


def clip(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def is_closed(p, summary):
    return (p['seats'] > 0 or summary[9] or any('沿用原工具' in event[2] for event in p['events']))


def prepare(p, market, recruit):
    # On the opening sheet the original editor has the first revision.
    # A returned file, in contrast, needs a new notification.
    if (p.version == p.opening_version and p.stage == '待接手' and
            p.initial_editor in p.members and 1 <= p.initial_editor <= 5 and p.initial_editor not in p.sent):
        p.sent.add(p.initial_editor)
        p.pending[p.initial_editor] = 0
    p.urgency = clip((5.6 - p.remaining + 0.75 * p.needs_review) / 5.0, 0.11, 1.0)
    p.late_factor = 1.0 / (1.0 + 0.20 * max(0, -p.remaining))
    p.size_factor = 0.59 + 0.085 * len(p.staff)
    p.value_factor = p.size_factor * p.late_factor
    p.reach = {}
    p.arrival = {}
    p.presence = {}
    w = market.join.weights
    for i, row in p.members.items():
        if row[1]:
            p.reach[i] = (1.0, 1.0)
            p.arrival[i] = 1.0
            a = market.active_rate(row)
            p.presence[i] = (a, 0.63 * a + 0.37 * 0.71)
        else:
            score = dot(p.base_features(row), w)
            organic = probability(score)
            if recruit:
                score += max(0.0, w[INVITE] + (i >= 6) * w[GUEST_INVITE])
            lift = max(0.0, 0.31 * w[JOINT_REWARD] + curve(0.31) * w[JOINT_CURVE],
                       0.27 * w[JOIN_REWARD] + curve(0.27) * w[JOIN_CURVE]) if recruit else 0.0
            chance = probability(score + lift)
            # After week eight there are no further sponsored messages.
            next_chance = probability(score + 0.70 * lift) if p.week < 8 else organic
            cum = chance + (1 - chance) * next_chance
            p.reach[i] = (chance, cum)
            chances_left = min(2, max(0, 7 - p.week))
            tail = (1 - next_chance) ** chances_left * (1 - organic) ** (3 - chances_left)
            p.arrival[i] = 1 - (1 - cum) * tail
            p.presence[i] = (chance * market.new_active, 0.72 * chance + market.new_active * (cum - chance))


def plan_handoff(p, route=True):
    if p.complete or p.stage not in HANDOFF_STAGES:
        return
    miss_now = miss_next = miss_later = 1.0
    for i in p.pending:
        if i not in p.members or not 1 <= i <= 5:
            continue
        m = p.members[i]
        skill = p.editor_skill(m) / (1.0 + 0.17 * p.handoff_delays.get(i, 0))
        now, nxt = p.presence[i]
        miss_now *= 1.0 - now * skill * bool(m[5])
        miss_next *= 1.0 - nxt * skill * bool(m[6])
        miss_later *= 1.0 - skill * (0.12 + 0.80 * p.arrival[i])
    p.edit_forecast = 1.0 - miss_now
    p.fallthrough = miss_now * miss_next
    if not route:
        return
    options = []
    for m in p.staff:
        i = m[0]
        if not 1 <= i <= 5 or i in p.sent:
            continue
        # Can only act on the *next* slot on a new request. Keep a small
        # continuation value as an unprocessed request remains in the inbox.
        skill = p.editor_skill(m)
        reach = p.reach[i][1]
        now, nxt = p.presence[i]
        soon = skill * (nxt + (1.0 - reach) * min(0.12, p.arrival[i])) * bool(m[6])
        future = skill * (0.06 + 0.91 * p.arrival[i])
        score = soon + (1.0 - soon) * future * (0.26 if p.week < 8 else 0.60)
        options.append((score, soon, future, i))
    if not options:
        return
    score, soon, future, i = max(options)
    need = p.remaining - int(p.needs_review)
    # The relevant counterfactual is waiting one more week, not losing
    # the entire order. Redundancy is most useful near the deadline.
    exposure = (14.0 + 50.0 * p.urgency ** 1.45) * p.value_factor
    if p.week == 8:
        exposure = max(exposure, 76.0 * p.value_factor)
    if p.week == 1 and need >= 4:
        exposure *= 0.80
    if p.pending:
        gain = miss_now * miss_next * soon
        gain += miss_now * miss_next * (1.0 - soon) * miss_later * future * (0.21 if p.week < 8 else 0.70)
        value = exposure * gain
        if len(p.pending) >= 2 and p.week < 8:
            value *= 0.69
        original = p.members.get(p.initial_editor)
        if p.week == 1 and need >= 3 and original and original[5]:
            value *= 0.72
    else:
        value = (exposure + 29.0 * p.value_factor) * score
        if (soon > 0 or p.week == 8) and p.arrival[i] >= 0.115:
            value = max(value, 7.6)
        if not soon and p.week < 8:
            value *= 0.42
    if value > 5.05 and (soon or p.week == 8 or not p.pending):
        p.handoff = i
        p.handoff_value = value
        p.fallthrough *= 1.0 - soon


def review_demand(p):
    if p.stage == REVIEW_STAGE:
        return 1.0
    if p.stage in HANDOFF_STAGES:
        return p.edit_forecast
    return 0.0


def review_supply(slots, demand):
    if slots <= 0:
        return 0.0
    if demand <= 0.0001 or slots >= demand + 6 * sqrt(demand + 1):
        return 1.0
    # Under a Poisson approximation, average the chance of service
    # at a random position among the institution's pending applicants.
    term = total = exp(-demand)
    for k in range(1, slots):
        term *= demand / k
        total += term
    return clip(total + (slots / demand) * (1 - total - term * demand / slots))


def institution_presence(p, horizon):
    absent = defaultdict(lambda: 1.0)
    for i in p.access:
        if i in p.presence:
            absent[p.members[i][7]] *= 1.0 - p.presence[i][horizon]
    return {org: 1.0 - probability_absent for org, probability_absent in absent.items()}


def plan_review(projects, background):
    current, future = defaultdict(float), defaultdict(float)
    pool = [p for p in projects if p.needs_review and not p.complete and p.stage != RETURN_STAGE]
    all_in_progress = pool + background
    current_by_project = {}
    future_by_project = {}
    for p in all_in_progress:
        if p.stage == REVIEW_STAGE:
            demand = institution_presence(p, 0)
            current_by_project[p.id] = demand
            for org, probability in demand.items():
                current[org] += probability
    for p in all_in_progress:
        unresolved = 1.0
        if p.stage == REVIEW_STAGE:
            demand = current_by_project[p.id]
            for i in p.access:
                if i not in p.members:
                    continue
                m = p.members[i]
                supply = review_supply(m[5], current[m[7]] - demand[m[7]])
                unresolved *= 1.0 - p.reviewer_skill(m) * p.presence[i][0] * supply
        p.review_demand = unresolved * review_demand(p)
        demand = institution_presence(p, 1)
        future_by_project[p.id] = demand
        for org, probability in demand.items():
            future[org] += p.review_demand * probability

    pool.sort(key=lambda p: (p.remaining, -p.review_demand, len(p.guests), p.id))
    for p in pool:
        existing_now = current_by_project.get(p.id, {})
        existing_next = future_by_project[p.id]
        for m in p.guests:
            i, org = m[0], m[7]
            available_now = review_supply(m[5], current[org] - existing_now.get(org, 0.0))
            available_next = review_supply(m[6], future[org] - p.review_demand * existing_next.get(org, 0.0))
            p.review_slots[i] = available_now, available_next
        if len(p.access) >= len(p.guests):
            continue
        if p.stage != REVIEW_STAGE and p.week != 8 and p.review_demand < 0.04:
            continue
        uncovered = no_backup = 1.0
        for i in p.access:
            if i not in p.review_slots:
                continue
            m = p.members[i]
            skill = p.reviewer_skill(m)
            uncovered *= 1.0 - skill * p.presence[i][1] * p.review_slots[i][1]
            no_backup *= 1.0 - skill * (0.10 + 0.86 * p.arrival[i])
        best = None
        for m in p.guests:
            i, org = m[0], m[7]
            if i in p.access or not 6 <= i <= 8:
                continue
            skill = p.reviewer_skill(m)
            reach = p.reach[i][1]
            overlap = existing_next.get(org, 0.0)
            soon = skill * (p.presence[i][1] + min(0.11, p.arrival[i]) * (1 - reach)) * p.review_slots[i][1]
            soon *= 1.0 - 0.23 * overlap
            later = skill * (0.04 + 0.93 * p.arrival[i]) * (1.0 - 0.30 * overlap)
            value = soon + (0.33 if p.week < 8 else 0.77) * (1.0 - soon) * later
            candidate = value, soon, later, i
            if best is None or candidate > best:
                best = candidate
        if best is None:
            continue
        value, soon, later, i = best
        exposure = (23.0 + 52.0 * p.urgency) * p.value_factor
        if p.week == 8:
            exposure = max(exposure, 91.0 * p.value_factor)
        carry = 0.26 if p.week < 8 else 0.86
        eligible = p.review_demand
        if p.week == 8 and p.stage in HANDOFF_STAGES:
            eligible += (1.0 - eligible) * (0.72 - 0.38 * p.fallthrough)
        gain = uncovered * (soon + carry * (1.0 - soon) * no_backup * later)
        benefit = exposure * eligible * gain
        if not p.access:
            benefit += (15 + 25 * p.urgency) * eligible * value
            if soon > 0 and p.arrival[i] >= 0.11 and (p.stage == REVIEW_STAGE or p.week == 8 or p.review_demand > 0.17):
                benefit = max(benefit, 7.8)
        elif len(p.access) >= 2 and p.week != 8:
            benefit *= 0.62
        if benefit > 5.05:
            p.review = i
            p.review_value = benefit
            org = p.members[i][7]
            future[org] += eligible * p.presence[i][1] * (1.0 - existing_next.get(org, 0.0))


# Marginal values in yuan. Price acquiring a seat *now* less than its full
# proceeds: the customer may decline or invite that person later anyway.
class Values:
    def __init__(self, p, market):
        n = market.contracts
        closed = market.decisions
        conversion = clip((n + 32) / (closed + 61), 0.25, 0.79)
        per_join = clip((market.regular_max - market.regular_seats + 22) /
                        (market.regular_max - market.regular_joined + 26), 0.08, 1.0)
        completion = (market.won_complete + 23) / (n + 31)
        repeat = (market.won_repeat + 19) / (n + 31)
        observed, wins, losses, _, _, _ = market.outcomes[clip(p.remaining, -3, 4)]
        pressure = (wins + losses + 4) / (observed + 24)
        rush = clip(0.65 * p.urgency + 0.35 * min(1, pressure * 3.0) +
                    0.09 * p.competitor + 0.26 * (p.week == 8), 0.08, 1.0)
        participation = clip((p.active_staff + 0.35 * p.joined_staff - 1.3) / 4)
        strength = (0.16 * (p.complete - 0.4) + 0.12 * (p.streak > 0) +
                    0.10 * participation - 0.05 - 0.06 * (p.needs_review and not p.complete))
        prospect = clip(conversion + strength, 0.16, 0.93)
        value = p.value_factor * (0.52 + 0.91 * conversion)
        # A signup that would otherwise occur before the purchase adds
        # little seat revenue. Discount the seat part by that probability.
        self.seat = 59 * prospect * per_join
        self.staff = value * (4.1 + 3.4 * rush) * (1 - 0.50 * participation)
        self.future_rounds = max(0, 8 - p.week)
        self.lead = 1.0 + max(0, p.remaining - 0.35) + (0.38 if p.remaining < 0 else 0.0)
        self.rush = rush
        self.guest = 0.7 + 1.3 * (p.needs_review and not p.complete and not p.joined_guests)
        self.first = value * (9 + 8 * rush) if p.joined_staff == 1 else 0.0
        # Buying a repeat week is most useful if last week was the team's first.
        momentum = (1.38 if p.streak == 1 else 0.75 if p.streak >= 2 else 1.0)
        self.group = value * (6.4 + 10 * rush) * (0.39 + repeat) * momentum
        self.joint = value * (1.75 + 2.05 * rush) * (0.75 + 0.42 * repeat)
        self.workflow = value * (20 + 43 * rush) * (0.32 + 0.95 * completion)
        self.coach = (1.2 + 1.5 * rush) * value / (1 + 0.65 * market.workshops[p.id])
        if p.complete:
            self.coach *= 0.50
        if p.week == 8:
            self.staff += 3.0 * prospect


def file_leverage(p, m):
    # If an invited member accepts, how likely is that member to advance
    # this version while the advance still has value?
    if p.complete or p.stage == RETURN_STAGE:
        return 0.0
    i = m[0]
    if i < 6:
        if p.stage not in HANDOFF_STAGES or not i:
            return 0.0
        if i not in p.pending and i != p.handoff:
            return 0.0
        when = 0.85 if i in p.pending and m[5] else 0.50 if m[6] else 0.17
        return when * p.editor_skill(m)
    if not p.needs_review or (i not in p.access and i != p.review):
        return 0.0
    current, future = p.review_slots.get(i, (0.0, 0.0))
    if p.stage == REVIEW_STAGE:
        when = max(0.86 * current if i in p.access else 0.0, 0.52 * future, 0.17)
    else:
        when = (0.19 + 0.29 * p.edit_forecast) * (0.54 + 0.46 * future)
    return when * p.reviewer_skill(m)


REWARDS = (('join', 0), ('join', 2), ('join', 4), ('join', 7), ('join', 11),
           ('join', 16), ('join', 21), ('joint', 2), ('joint', 4), ('joint', 7),
           ('joint', 11), ('joint', 16), ('joint', 20), ('joint', 23))


class Campaigns:
    """Compare offers to the same team using the same opening state."""
    def __init__(self, p, market):
        self.p = p
        self.v = Values(p, market)
        prior_sessions = market.workshops.get(p.id, 0)
        # Use conservative values for untested effects. Higher rewards are
        # justified where the pilot shows meaningful incremental demand.
        elasticity = market.reward_response
        self.risk_margin = 1.65 - 0.54 * elasticity + 0.08 * (p.remaining >= 4)
        self.coach_cost = 14.5 - 1.5 * elasticity + min(11.0, 4.3 * prior_sessions) + 1.6 * (p.remaining >= 3)
        if p.complete and p.streak >= 2:
            self.coach_cost += 2.0
        self.join_w = w = market.join.weights
        self.joint_w = u = market.joint.weights
        self.people = []
        self.unjoined_staff = len(p.staff) - p.joined_staff
        self.unjoined_guests = len(p.guests) - p.joined_guests
        for i, m in p.members.items():
            feat = p.base_features(m, i in (p.handoff, p.review))
            join = dot(feat, w)
            joint = dot(feat, u) + (not m[1]) * u[14]
            leverage = file_leverage(p, m)
            seat_part = 0.0
            if i < 6 and not m[1]:
                v = self.v
                # Future useful invitations and then the organic tail.
                future = min(v.lead, v.future_rounds)
                adj = 0.09 * w[11] - 0.45 * w[2] * p.competitor
                organic = probability(join + adj)
                free = probability(join + adj + max(0.0, w[INVITE]))
                scarcity = (1 - free) ** future * (1 - organic) ** (v.lead - future)
                mix = 0.10 + 0.90 * elasticity
                seat_part = v.seat * (0.06 + 0.12 * v.rush + 0.39 * scarcity +
                                      mix * (0.05 + 0.05 * v.rush + 0.13 * scarcity))
            self.people.append((i >= 6, m[1], join, joint, leverage, seat_part))

    def evaluate(self, campaign):
        audience, trigger, amount, coach = campaign
        w, u, v = self.join_w, self.joint_w, self.v
        if amount:
            kind = JOIN_REWARD if trigger == 'join' else JOINT_REWARD
            dose = reward_dose(amount)
            slope = JOIN_CURVE if kind == JOIN_REWARD else JOINT_CURVE
            bend = curve(dose)
            offer = w[INVITE] + w[kind] * dose + w[slope] * bend
            motivation = u[INVITE] + u[kind] * dose + u[slope] * bend
        else:
            offer = w[INVITE]
            motivation = u[INVITE]
        staff_offer = audience in ('staff', 'all')
        guest_offer = audience in ('guest', 'all')
        staff = guests = seat_value = 0.0
        none_staff = no_edit = no_review = 1.0
        paid = 0.0
        costs = self.coach_cost * coach
        joint_probs = []
        for guest, joined, base, work, ability, seat_part in self.people:
            invited = not joined and (guest_offer if guest else staff_offer)
            if joined:
                q = 1.0
            else:
                shift = (offer + guest * w[GUEST_INVITE]) if invited else 0.0
                q = probability(base + shift + coach * w[WORKSHOP])
                if guest:
                    guests += q
                else:
                    staff += q
                    seat_value += seat_part * q
                    none_staff *= 1 - q
                if invited:
                    costs += 0.35
                    if trigger == 'join':
                        paid += q
                    work += motivation + guest * u[GUEST_INVITE]
            if ability:
                if guest:
                    no_review *= 1.0 - q * ability
                else:
                    no_edit *= 1.0 - q * ability
            joint_probs.append((guest, joined, q, work + coach * u[WORKSHOP], invited))
        new_count = staff + guests
        staff_joint = guest_joint = 0.0
        for guest, joined, q, work, invited in joint_probs:
            others = new_count if joined else new_count - q
            chance = q * probability(work + u[15] * min(1.0, others * 0.25))
            if guest:
                guest_joint += chance
            else:
                staff_joint += chance
            if invited and trigger == 'joint':
                paid += chance
        costs += amount * paid * (self.risk_margin + 0.05 * (trigger == 'join'))
        people = staff_joint + guest_joint
        group = 1.0 - exp(-0.44 * people - 0.043 * people * people)
        value = (seat_value + v.staff * staff + v.guest * guests + v.first * (1 - none_staff)
                 + v.joint * (staff_joint + 0.53 * guest_joint) + v.group * group
                 + v.workflow * ((1.0 - no_edit) + (1.0 - no_review)) + v.coach * coach)
        return value - costs

    def candidates(self):
        yield NO_CAMPAIGN
        audiences = []
        if self.unjoined_staff:
            audiences.append('staff')
        if self.unjoined_guests:
            audiences.append('guest')
            if self.unjoined_staff:
                audiences.append('all')
        if not self.unjoined_staff or not self.unjoined_guests:
            audience = 'guest' if self.unjoined_staff else 'staff'
            yield (audience, 'join', 0, True)
        for audience in audiences:
            for trigger, amount in REWARDS:
                if amount and audience == 'guest' and not (
                        self.p.needs_review and not self.p.complete):
                    continue
                yield (audience, trigger, amount, False)
                yield (audience, trigger, amount, True)

    def best(self):
        base = self.evaluate(NO_CAMPAIGN)
        best = NO_CAMPAIGN
        gain = 0.0
        for campaign in self.candidates():
            if campaign != NO_CAMPAIGN:
                benefit = self.evaluate(campaign) - base
                if benefit > gain + 0.015:
                    gain, best = benefit, campaign
        return best, gain


def opening_campaign(p):
    draw = trial_number(p.id, p.week, 1057)
    audience = 'all' if p.needs_review and p.guests else 'staff'
    if draw < 0.055 and p.remaining >= 4:
        return NO_CAMPAIGN
    if draw < 0.315:
        trigger, reward = 'join', 0
    elif draw < 0.445:
        trigger, reward = 'join', 5
    elif draw < 0.55:
        trigger, reward = 'join', 12
    elif draw < 0.69:
        trigger, reward = 'joint', 4
    elif draw < 0.88:
        trigger, reward = 'joint', 10
    elif draw < 0.96:
        trigger, reward = 'joint', 19
    else:
        trigger, reward = 'joint', 27
    workshop = trial_number(p.id, p.week, 41793) < 0.14
    return audience, trigger, reward, workshop


def second_week_trial(p, model):
    if model.unjoined_staff < 2 or p.remaining < 2:
        return None
    if trial_number(p.id, p.week, 83291) >= 0.22:
        return None
    audience = 'all' if p.needs_review and not p.complete and p.guests else 'staff'
    draw = trial_number(p.id, p.week, 21613)
    if draw < 0.46:
        trigger, reward = 'join', 0
    elif draw < 0.65:
        trigger, reward = 'join', 6
    elif draw < 0.84:
        trigger, reward = 'joint', 6
    elif draw < 0.96:
        trigger, reward = 'joint', 15
    else:
        trigger, reward = 'join', 14
    workshop = trial_number(p.id, p.week, 4597) < 0.14
    return audience, trigger, reward, workshop


def campaign_for(p, market):
    model = Campaigns(p, market)
    test = None
    if p.week == 1:
        test = opening_campaign(p)
    elif p.week == 2:
        test = second_week_trial(p, model)
    if test is not None:
        return test, model.evaluate(test) - model.evaluate(NO_CAMPAIGN)
    return model.best()


def pack(actions, market, cash):
    # All internal accounting is in fen. Keep the maximum commitment
    # (not the forecast or last week's payout) inside the available cash.
    choices = []
    keep = {}
    for p, campaign, gain in actions:
        keep[p.id] = [NO_CAMPAIGN, None, None]
        if campaign[0]:
            cost = p.batch_cost(campaign)
            choices.append((gain / max(cost, 1), p.id, 0, cost, campaign))
        if p.handoff is not None and 1 <= p.handoff <= 5 and p.handoff in p.members:
            choices.append((p.handoff_value / 500, p.id, 1, 500, p.handoff))
        if p.review is not None and 6 <= p.review <= 8 and p.review in p.members:
            choices.append((p.review_value / 500, p.id, 2, 500, p.review))
    for _, team, pos, cost, action in sorted(choices, reverse=True):
        if cost <= cash:
            keep[team][pos] = action
            cash -= cost
    market.previous = {}
    market.handoff_checks = {}
    groups = defaultdict(list)
    work = []
    for p, _, _ in actions:
        campaign, handoff, review = keep[p.id]
        if campaign[0]:
            groups[campaign].append(p.id)
        if handoff is not None:
            work.append([p.id, 'handoff', handoff])
        if review is not None:
            work.append([p.id, 'review', review])
        market.remember(p, campaign, handoff, review)
    batches = [dict(teams=teams, audience=audience, trigger=trigger,
                    reward_yuan=amount, workshop=workshop)
               for (audience, trigger, amount, workshop), teams in groups.items()]
    return {'batches': batches, 'work': work}


_market = None


def decide(observation):
    global _market
    week = observation['round']
    if week == 1 or _market is None or week < _market.week:
        _market = Market()
    market = _market
    if week == market.week and hasattr(market, 'last_action'):
        return market.last_action
    records = {p['id']: p for p in observation['projects']}
    summaries = {team[0]: team for team in observation['teams']}
    if week == market.week + 1 and market.previous:
        market.update_outcomes(records, summaries)
        market.learn(records)
    market.week = week
    market.competitor = observation['competitor_offer']
    projects = []
    background = []
    for team, record in records.items():
        summary = summaries.get(team)
        if summary is None:
            continue
        closed = is_closed(record, summary)
        if closed and (not record['review_access'] or record['complete'] or
                       record['stage'] not in (*HANDOFF_STAGES, REVIEW_STAGE)):
            continue
        p = Project(record, summary, week, market)
        prepare(p, market, recruit=not closed)
        plan_handoff(p, route=not closed)
        if closed:
            background.append(p)
        else:
            projects.append(p)
    plan_review(projects, background)
    actions = [(p, *campaign_for(p, market)) for p in projects]
    result = pack(actions, market, observation['cash_fen'])
    market.last_action = result
    return result
