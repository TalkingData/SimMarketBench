"""Adaptive, standard-library-only policy for the six-week outdoor shop."""

BASE = (699, 599, 129, 89)
COST = (390, 335, 65, 43)
COST_FEN = (39000, 33500, 6500, 4300)
RUSH_FEN = (43680, 37520, 7280, 4816)
# Six demonstrations use the fixed team efficiently; Monday remains a content/prep day.
LIVE_WEEKDAYS = (2, 3, 4, 5, 6, 0)
_history = []
_trials = {}
_multipliers = [1.05, 1.05, 1.05, 1.05]
_last_action = {}


def _vec(value, default=0):
    if not isinstance(value, list):
        return [default] * 4
    out = []
    for i in range(4):
        try:
            out.append(int(value[i]))
        except (Exception,):
            out.append(default)
    return out


def _median(values):
    values = sorted(values)
    n = len(values)
    if not n:
        return 0
    return values[n // 2] if n & 1 else (values[n // 2 - 1] + values[n // 2]) / 2.0


def _record(observation):
    """Join yesterday's receipt with the action and price context that caused it."""
    global _last_action
    r = observation.get('receipt', {})
    if not isinstance(r, dict) or not r:
        return
    try:
        day = int(r.get('day', int(observation.get('round', 1)) - 1))
    except (Exception,):
        return
    if _history and _history[-1].get('day') == day:
        return
    orders = _vec(r.get('orders'))
    row = {
        'day': day,
        'orders': orders,
        'visits': max(0, int(r.get('visits', 0) or 0)),
        'entry_visits': _vec(r.get('entry_visits'))[:3],
        'entry_orders': _vec(r.get('entry_orders'))[:3],
        'sellout': list(r.get('session_sellout', [False] * 4)),
        'live_hours': int(r.get('live_hours', 0) or 0),
        'paid': int(r.get('paid_fen', 0) or 0),
        'action': dict(_last_action),
        'prices': _vec(_last_action.get('prices'), 1),
    }
    _history.append(row)
    if len(_history) > 45:
        del _history[:-45]
    # The opening three-day blocks test modest premium, higher premium, and value pricing.
    stage = (day - 1) // 3
    if 0 <= stage < 3:
        _trials.setdefault(stage, []).append(row)


def _demand():
    """Recent order-rate estimate, including the lamp attached to a bundle."""
    rows = _history[-7:]
    if not rows:
        return [16.0, 12.0, 15.0, 23.0]
    result = []
    total_weight = 0.0
    for i in range(4):
        total = 0.0
        total_weight = 0.0
        for age, row in enumerate(reversed(rows)):
            w = 1.0 / (1.0 + age * 0.35)
            q = row['orders'][i]
            if i == 3 and row['action'].get('bundle', True):
                q += row['orders'][0]
            # Paid orders are censored at zero stock. Retain a meaningful reorder signal.
            if i < len(row['sellout']) and row['sellout'][i]:
                q = max(q * 1.35, (16.0, 12.0, 15.0, 23.0)[i] * 0.60)
            total += w * q
            total_weight += w
        estimate = total / total_weight if total_weight else 0.0
        # A small prior avoids both zero-demand and one-day-spike overreaction.
        prior = (16.0, 12.0, 15.0, 23.0)[i]
        weight = min(1.0, len(rows) / 4.0)
        result.append(max(0.25, weight * estimate + (1.0 - weight) * prior))
    return result


def _learn_prices(day):
    """Select early test prices by contribution per visitor, then use stock feedback."""
    global _multipliers
    if day == 4:
        _multipliers = [1.12] * 4
    elif day == 7:
        _multipliers = [0.98] * 4
    elif day == 10:
        chosen = []
        for i in range(4):
            best_m = 1.05
            best_score = None
            for stage, mult in ((0, 1.05), (1, 1.12), (2, 0.98)):
                rows = _trials.get(stage, [])
                if not rows:
                    continue
                score = 0.0
                used = 0
                for row in rows:
                    visits = row['visits']
                    if visits < 5:
                        continue
                    p = row['prices'][i]
                    unit = 0.97 * p - COST[i] - 16.0
                    if i == 0 and row['action'].get('bundle', True):
                        unit += 0.97 * row['prices'][3] - COST[3]
                    # A sold-out day understates a price arm's demand.
                    sold = bool(row['sellout'][i]) if i < len(row['sellout']) else False
                    rate = row['orders'][i] / float(visits)
                    score += unit * rate * (0.65 if sold else 1.0)
                    used += 1
                if used:
                    score /= used
                    # Mild shrinkage discourages selecting an arm on one lucky day.
                    score -= 0.03 * abs(mult - 1.05) * max(1.0, score)
                    if best_score is None or score > best_score:
                        best_score = score
                        best_m = mult
            chosen.append(best_m)
        _multipliers = chosen
    elif day > 10 and day % 4 == 2:
        demand = _demand()
        for i in range(4):
            rows = _history[-4:]
            if not rows:
                continue
            avg = sum(r['orders'][i] for r in rows) / float(len(rows))
            stock = _last_stock[i] if len(_last_stock) == 4 else 0
            coverage = stock / max(0.5, demand[i])
            if coverage > 30 and day < 32:
                _multipliers[i] = max(0.86, _multipliers[i] - 0.025)
            elif coverage < 10 and avg > 0:
                _multipliers[i] = min(1.20, _multipliers[i] + 0.025)
            elif avg < (10, 8, 10, 15)[i] and day < 30:
                _multipliers[i] = max(0.88, _multipliers[i] - 0.015)


def _prices(observation, day, stock, demand):
    _learn_prices(day)
    peers = observation.get('peer_prices', [])
    peer_medians = []
    for i in range(4):
        vals = []
        if isinstance(peers, list):
            for pp in peers:
                try:
                    v = int(pp[i])
                    if 0 < v < 100000:
                        vals.append(v)
                except (Exception,):
                    pass
        peer_medians.append(_median(vals))
    try:
        outlook = float(observation.get('weekend_outlook', 1.0))
    except (Exception,):
        outlook = 1.0
    prices = []
    for i in range(4):
        m = _multipliers[i]
        # Markdown only stock that is unlikely to clear in the remaining selling days.
        remaining = max(1, 43 - day)
        surplus = stock[i] > demand[i] * remaining * 0.70
        if day >= 35 and surplus:
            if day < 38:
                m = min(m, 0.92)
            elif day == 38:
                m = min(m, 0.87)
            elif day == 39:
                m = min(m, 0.80)
            elif day == 40:
                m = min(m, 0.74)
            elif day == 41:
                m = min(m, 0.68)
            else:
                m = min(m, 0.60)
        if day % 7 in (6, 0):
            if outlook > 1.12:
                m *= 1.015
            elif outlook < 0.86:
                m *= 0.985
        value = BASE[i] * m
        pm = peer_medians[i]
        if pm:
            # Stay close to the market without entering an unprofitable price war.
            value = min(value, max(BASE[i] * 0.84, pm * 1.04))
        # A terminal sale beats 90% cost recovery when 0.97*p-16 >= 0.9*cost.
        liquidation = (0.90 * COST[i] + 16.0) / 0.97
        floor = BASE[i] * 0.83
        if day >= 39 and surplus:
            floor = max(liquidation * 1.02, BASE[i] * (0.70 if day == 39 else 0.60))
        value = max(floor, value)
        if day == 42 and surplus:
            value = max(value, liquidation * 1.08)
        prices.append(max(1, int(round(value))))
    return prices


def _cash_reserve(observation, day):
    """Fen to retain for fixed daily contracts before the next expected payout."""
    payouts = observation.get('payouts_fen', [])
    wait = 3
    if isinstance(payouts, list):
        for i, value in enumerate(payouts):
            try:
                if int(value) > 0:
                    wait = min(3, i + 1)
                    break
            except (Exception,):
                pass
    if day >= 41:
        wait = 1
    return 1500000 * max(1, wait)


def _session_action(observation, day, cash):
    sessions = set()
    for value in observation.get('sessions', []):
        try:
            sessions.add(int(value))
        except (Exception,):
            pass
    is_live = day in sessions
    crew = max(0, int(observation.get('crew_hours', 0) or 0))
    prepared = max(0, int(observation.get('prepared_hours', 0) or 0))
    week_start = ((day - 1) // 7) * 7 + 1
    week_end = week_start + 6
    remaining_sessions = sum(1 for s in sessions if day <= s <= week_end)
    hours_reserved = max(0, 5 * remaining_sessions - prepared)
    # Content is bought only if it will not consume hours promised to a future session.
    content = (day < 42 and cash - _cash_reserve(observation, day) >= 80000 and crew >= 3 and crew - hours_reserved >= 3)
    announce = 0
    # Prefer two to eight days of reservation-building lead time and less peer overlap.
    candidates = []
    peers = observation.get('peer_sessions', [])
    try:
        outlook = float(observation.get('weekend_outlook', 1.0))
    except (Exception,):
        outlook = 1.0
    for candidate in range(day + 2, min(42, day + 9) + 1):
        if candidate % 7 not in LIVE_WEEKDAYS or candidate in sessions:
            continue
        ws = ((candidate - 1) // 7) * 7 + 1
        we = ws + 6
        count = sum(1 for s in sessions if ws <= s <= we)
        if count >= 6:
            continue
        overlap = 0
        if isinstance(peers, list):
            for dates in peers:
                try:
                    overlap += int(candidate in dates)
                except (Exception,):
                    pass
        weekend_bonus = (outlook - 1.0) * 2.0 if candidate % 7 in (6, 0) else 0.0
        score = weekend_bonus - 0.30 * overlap - 0.015 * (candidate - day)
        candidates.append((score, -candidate, candidate))
    if candidates:
        announce = max(candidates)[2]
    return is_live, content, announce


def _reserves(observation, day, live, stock, demand, bundle):
    """Protect a modest share of scarce stock for registered live-session arrivals."""
    held = [0, 0, 0, 0]
    if not live:
        return held
    interests = observation.get('reservation_interest', {})
    try:
        interest = _vec(interests.get(str(day), [0, 0, 0, 0]))
    except (Exception,):
        return held
    for i in range(4):
        groups = max(0, interest[i])
        if i == 3 and bundle:
            groups += max(0, interest[0])
        # Holding stock has no benefit when ordinary shelf demand cannot exhaust it.
        if groups <= 0 or stock[i] > demand[i] * 5.0:
            continue
        qty = int(groups * 0.60 + 0.999)
        held[i] = min(stock[i], max(0, qty))
    return held


def _media(observation, day, stock, cash):
    if cash - _cash_reserve(observation, day) < 100000 or day >= 41 or sum(stock) < 20:
        return 0
    quote = max(1, int(observation.get('media_quote_index', 100) or 100))
    amount = 1800
    rows = _history[-4:]
    if rows:
        promoted = sum((r['entry_orders'][2] if len(r['entry_orders']) > 2 else 0) for r in rows)
        spend = sum(int(r['action'].get('media', 0) or 0) + (800 if r['action'].get('content') else 0) for r in rows)
        # Conservative contribution estimate: scale only after observed paid orders repay cost.
        if spend > 0 and promoted * 145 > spend * 1.30:
            amount = 3000
        elif spend > 0 and promoted * 130 < spend * 0.65:
            amount = 800
    if quote > 135:
        amount = amount * 100 // quote
    elif quote < 85:
        amount = amount * 110 // 100
    if day >= 36:
        amount = amount * 3 // 4
    return max(0, min(4500, amount))


def _purchases(observation, day, stock, demand, cash, media, content):
    buy = [0, 0, 0, 0]
    rush = [0, 0, 0, 0]
    if cash <= _cash_reserve(observation, day) or day >= 38 or len(_history) < 2:
        return buy, rush
    lead = max(1, int(observation.get('lead_days', 3) or 3))
    arrival = day + lead
    if arrival > 40:
        return buy, rush
    supplier = _vec(observation.get('supplier'))
    expedited = _vec(observation.get('expedited'))
    inbound = observation.get('inbound', [])
    incoming = [0, 0, 0, 0]
    if isinstance(inbound, list):
        for row in inbound[:max(0, min(7, lead))]:
            vv = _vec(row)
            for i in range(4):
                incoming[i] += max(0, vv[i])
    # Preserve fixed-cost liquidity and all same-day discretionary spend.
    budget_fen = max(0, cash - _cash_reserve(observation, day) - media * 100 - (80000 if content else 0))
    # Buy scarce/high-value products first; mats and lamps cannot consume the whole budget.
    order = sorted(range(4), key=lambda i: (stock[i] + incoming[i]) / max(0.5, demand[i]))
    for i in order:
        sell_days = max(1, min(lead + 7, 42 - arrival + 1))
        target = demand[i] * sell_days
        shortage = int(target - stock[i] - incoming[i] + 0.999)
        if shortage <= 0:
            continue
        # Avoid excessive small orders and cap speculative late-horizon replenishment.
        if shortage < 3 and day > 30:
            continue
        shortage = min(shortage, max(0, supplier[i]))
        if shortage <= 0:
            continue
        days_to_rush = 2 if day % 2 == 0 else 3
        urgent = (stock[i] < demand[i] * max(1, lead - 1) and day + days_to_rush < arrival
                  and day < 33 and expedited[i] > 0)
        if urgent:
            qty = min(shortage, expedited[i])
            qty = min(qty, int(budget_fen // RUSH_FEN[i]))
            if qty > 0:
                rush[i] = qty
                budget_fen -= qty * RUSH_FEN[i]
        else:
            qty = min(shortage, int(budget_fen // COST_FEN[i]))
            if qty > 0:
                buy[i] = qty
                budget_fen -= qty * COST_FEN[i]
    return buy, rush


_last_stock = []


def _decide(observation):
    global _last_action, _last_stock, _history, _trials, _multipliers
    day = int(observation.get('round', 1))
    if day == 1:
        _history = []
        _trials = {}
        _multipliers = [1.05] * 4
        _last_action = {}
    _record(observation)
    stock = [max(0, x) for x in _vec(observation.get('stock'))]
    _last_stock = stock[:]
    cash = int(observation.get('cash_fen', 0) or 0)
    demand = _demand()
    prices = _prices(observation, day, stock, demand)
    live, content, announce = _session_action(observation, day, cash)
    media = _media(observation, day, stock, cash)
    # Validation checks the sum, not each discretionary item independently.
    if media * 100 + (80000 if content else 0) > max(0, cash):
        content = False
        media = min(media, max(0, cash) // 100)
    buy, rush = _purchases(observation, day, stock, demand, cash, media, content)
    # Bundling adds a lamp sale without discounting either component.
    bundle = stock[3] > max(4, int(demand[3] * 2))
    reserve = _reserves(observation, day, live, stock, demand, bundle)
    action = {
        'prices': [int(x) for x in prices],
        'buy': [int(x) for x in buy],
        'rush': [int(x) for x in rush],
        'reserve': [int(x) for x in reserve],
        'live': bool(live),
        'content': bool(content),
        'bundle': bool(bundle),
        'cancel': 0,
        'announce': int(announce),
        'media': int(media),
    }
    _last_action = dict(action)
    return action


def decide(observation):
    """Return a JSON-safe action; malformed reports must never invalidate a market."""
    try:
        return _decide(observation)
    except Exception:
        # All defaults are valid and, importantly, do not spend unavailable cash.
        return {}
