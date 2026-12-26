# -*- coding: utf-8 -*-
"""Self-contained adaptive operating policy for the 42-day store task."""
import math
import re

COST = (390, 335, 65, 43)
COST_FEN = tuple(x * 100 for x in COST)
RUSH_FEN = tuple(x * 112 for x in COST)  # 112% of yuan cost, expressed in fen
LIST0 = (699, 599, 129, 89)
PRIOR = (14.0, 10.5, 12.25, 5.25)
LIVE_PRIOR = (40.0, 30.0, 35.0, 15.0)
MIX = (1.0, 0.75, 0.875, 0.375)
FEE_FEN = 1500000
SAFETY_BUDGET_FEN = 300000
FLOOR = (489, 419, 99, 75)
SALVAGE_FLOOR = (379, 328, 77, 57)


class State:
    def __init__(self):
        self.reset()

    def reset(self):
        self.day = 0
        self.normal = list(PRIOR)
        self.live = list(LIVE_PRIOR)
        self.normal_n = [0] * 4
        self.live_n = [0] * 4
        self.attach = 0.90
        self.actions = {}
        self.pending = {}
        self.all_sessions = set()
        self.announced = set()
        self.pipeline = {}
        self.prev_stock = [0] * 4
        self.ad_score = 0.85
        self.ad_n = 0
        self.ad_orders = 0
        self.refund_rate = [0.0] * 4
        self.last_offer = None
        self.errors = 0


S = State()


def ints(x, n=4):
    try:
        if len(x) != n:
            return [0] * n
        out = []
        for v in x:
            iv = int(v)
            out.append(max(0, iv))
        return out
    except Exception:
        return [0] * n


def safe_price(v, default):
    try:
        iv = int(v)
        if 1 <= iv <= 9007199254740991:
            return iv
    except Exception:
        pass
    return default


def as_day_set(values):
    out = set()
    try:
        for v in values:
            out.add(int(v))
    except Exception:
        pass
    return out


def finite_float(v, default=1.0):
    try:
        f = float(v)
        if math.isfinite(f):
            return f
    except Exception:
        pass
    return default


def weekend_factor(day, outlook=1.0):
    dow = (int(day) - 1) % 7
    f = 1.0
    if dow == 4:
        f = 1.05
    elif dow in (5, 6):
        f = 1.12
        try:
            f *= max(0.80, min(1.30, finite_float(outlook)))
        except Exception:
            pass
    return f


def record(obs):
    d = int(obs.get('round', S.day + 1))
    if d == 1:
        S.reset()
    r = obs.get('receipt') or {}
    if r and int(r.get('day', d - 1) or 0) == d - 1:
        pd = d - 1
        orders = ints(r.get('orders'))
        refunds = ints(r.get('refund_orders'))
        soldout = r.get('session_sellout') or [False] * 4
        info = S.actions.get(pd, {})
        was_live = bool(info.get('live', r.get('live', False)))
        outlook = info.get('outlook', 1.0)
        wf = weekend_factor(pd, outlook)
        starts = S.prev_stock
        rates = S.live if was_live else S.normal
        counts = S.live_n if was_live else S.normal_n
        alpha = 0.34 if pd <= 12 else 0.22
        for i in range(4):
            raw = orders[i]
            S.refund_rate[i] = 0.90 * S.refund_rate[i] + 0.10 * min(1.0, refunds[i] / max(1.0, raw))
            censored = bool(soldout[i]) or starts[i] <= raw + 1
            cur = rates[i]
            if censored:
                # Stockouts are right-censored: observed sales are a lower bound.
                target = max(cur * 1.10, raw * 1.12 + 0.5)
                upper = (300.0, 225.0, 260.0, 110.0)[i] if was_live else (150.0, 112.0, 130.0, 55.0)[i]
                rates[i] = min(upper, target)
            else:
                net_factor = max(0.55, 1.0 - 0.65 * S.refund_rate[i])
                target = max(0.25, raw * net_factor / wf)
                rates[i] = (1 - alpha) * cur + alpha * target
            counts[i] += 1
        # Infer the lamp attachment rate from exact paid merchandise value.
        try:
            paid_yuan = int(r.get('paid_fen') or 0) / 100.0
            actual_prices = info.get('actual_prices') or LIST0
            base_value = sum(orders[i] * actual_prices[i] for i in range(4))
            extra = paid_yuan - base_value
            if info.get('bundle', True) and orders[0] > 0 and actual_prices[3] > 0:
                b = extra / actual_prices[3]
                if -0.35 * orders[0] <= b <= 1.35 * orders[0]:
                    obs_attach = max(0.0, min(1.0, b / orders[0]))
                    S.attach = 0.85 * S.attach + 0.15 * obs_attach
            elif not info.get('bundle', True):
                S.attach *= 0.95
        except Exception:
            pass
        # Content acquisition efficiency, including organic content orders. This
        # is only a directional signal because content has lagged effects.
        ent_orders = ints(r.get('entry_orders', [0, 0, 0]), 3)
        media = int(info.get('media', 0))
        if media >= 300:
            co = ent_orders[2]
            S.ad_n += 1
            S.ad_orders = 0.9 * S.ad_orders + 0.1 * co
            cpa = media / max(1, co)
            if co >= 3 and cpa < 280:
                S.ad_score = min(2.5, S.ad_score * 1.16 + 0.02)
            elif co == 0:
                S.ad_score = max(0.25, S.ad_score * 0.82)
            elif cpa > 340:
                S.ad_score = max(0.30, S.ad_score * 0.88)
        # Reconcile requested regular/rush quantities with confirmed receipts
        # only for orders that remain outside the seven-day inbound window.
        pend = S.pending.pop(pd, None)
        if pend:
            today = d
            for kind, receipt_key in (('buy', 'regular_confirmed'), ('rush', 'rush_confirmed')):
                confirmed = ints(r.get(receipt_key))
                requested = pend.get(kind, [0] * 4)
                aday = pend.get(kind + '_day')
                if aday and aday > today + 7:
                    row = S.pipeline.setdefault(aday, [0] * 4)
                    for i in range(4):
                        row[i] += confirmed[i] - requested[i]
        # Keep all session dates, including ones that have dropped out of the
        # opening session list after becoming past dates.
        if was_live:
            S.all_sessions.add(pd)
    else:
        # Receipt missing/unexpected: do not advance demand statistics.
        pass

    S.day = d
    S.prev_stock = ints(obs.get('stock'))
    current_sessions = as_day_set(obs.get('sessions') or [])
    announced_map = obs.get('announced_prices') or {}
    S.announced |= as_day_set(announced_map.keys())
    # Reservation keys also imply an existing published session.
    reservation_days = as_day_set((obs.get('reservations') or {}).keys()) | as_day_set((obs.get('reservation_interest') or {}).keys())
    S.all_sessions |= current_sessions | S.announced | reservation_days
    for aday in list(S.pipeline.keys()):
        if aday <= d + 7 or aday > 42 + 18:
            del S.pipeline[aday]


def actual_prices_for_prev(info):
    return info.get('actual_prices') or LIST0


def budget_limit(obs):
    """Max total buy+rush+content+media spend while covering known fixed fees.

    The platform permits debt, but avoiding it keeps purchasing and promotion
    available. Known payouts for the next week are used; uncertain new sales are
    not counted.
    """
    d = S.day
    cash = max(0, int(obs.get('cash_fen') or 0))
    payouts = obs.get('payouts_fen') or []
    future_days = max(0, min(7, 42 - d))
    fee_need = FEE_FEN  # today's fixed team/warehouse contract
    cumulative_payout = 0
    for k in range(future_days):
        try:
            cumulative_payout += max(0, int(payouts[k]))
        except Exception:
            pass
        fees = FEE_FEN * (k + 2)  # today plus k+1 following days
        fee_need = max(fee_need, fees - cumulative_payout)
    return max(0, cash - fee_need - SAFETY_BUDGET_FEN)


def is_live_on(day, obs, live_today=None):
    if day == S.day and live_today is not None:
        return bool(live_today)
    return day in S.all_sessions


def daily_forecast(obs, day, live_today=None):
    """Uncensored unit demand forecast for one date (lamps exclude bundles)."""
    outlook = 1.0
    try:
        outlook = finite_float(obs.get('weekend_outlook') or 1.0)
    except Exception:
        pass
    wf = weekend_factor(day, outlook)
    use_live = is_live_on(day, obs, live_today)
    raw_rates = S.live if use_live else S.normal
    # Estimate one common batch scale from all four categories; shrinking
    # toward this mix reduces noise and prevents lamp overordering.
    scales = [raw_rates[i] / MIX[i] for i in range(4)]
    scales.sort()
    common = (scales[1] + scales[2]) / 2.0 if len(scales) == 4 else sum(scales) / max(1, len(scales))
    out = []
    for i in range(4):
        live = use_live
        if live:
            if S.live_n[i] < 2:
                rate = max(S.live[i], S.normal[i] * 1.30)
            else:
                rate = S.live[i]
        else:
            rate = S.normal[i]
        rate = 0.72 * rate + 0.28 * common * MIX[i]
        # Modest allowance for ordinary content activity and forecast error.
        out.append(max(0.2, rate * wf * 1.08))
    return out


def all_forecasts(obs, live_today):
    fc = {}
    interest = obs.get('reservation_interest') or {}
    for day in range(S.day, 43):
        vals = daily_forecast(obs, day, live_today)
        # Current booking intentions are incremental high-intent demand. Add a
        # conservative fraction directly to the event date.
        if day >= S.day:
            try:
                arr = interest.get(str(day))
                if arr is None:
                    arr = interest.get(day)
                a = ints(arr or [0, 0, 0, 0])
                for i in range(4):
                    vals[i] += 0.30 * a[i]
            except Exception:
                pass
        vals[3] += S.attach * vals[0]
        fc[day] = vals
    return fc


def arrivals_by_day(obs):
    arr = {}
    rows = obs.get('inbound') or []
    for j, row in enumerate(rows[:7]):
        q = ints(row)
        aday = S.day + j + 1
        cur = arr.setdefault(aday, [0] * 4)
        for i in range(4):
            cur[i] += q[i]
    for aday, row in S.pipeline.items():
        if aday > S.day + 7:
            cur = arr.setdefault(aday, [0] * 4)
            for i in range(4):
                cur[i] += max(0, int(row[i]))
    return arr


def inventory_paths(obs, forecasts, arrivals):
    """base[x][i] is opening-of-x projected inventory after x's arrivals."""
    d = S.day
    stock = ints(obs.get('stock'))
    paths = {}
    inv = stock[:]
    for x in range(d, 43):
        if x > d:
            a = arrivals.get(x)
            if a:
                for i in range(4):
                    inv[i] += a[i]
        f = forecasts.get(x, [0] * 4)
        paths[x] = inv[:]
        for i in range(4):
            inv[i] = max(0.0, inv[i] - f[i])
    return paths


def safety_at(x, daily):
    # Do not build stock that cannot be sold before the season ends.
    remaining = max(0.25, min(3.0, 42 - x + 0.25))
    return [max(1.5, daily[i] * remaining) for i in range(4)]


def required_rush_and_regular(obs, forecasts, arrivals, lead):
    d = S.day
    stock = ints(obs.get('stock'))
    supplier = ints(obs.get('supplier'))
    expedited = ints(obs.get('expedited'))
    rush = [0] * 4
    buy = [0] * 4
    if d >= 42:
        return buy, rush
    regular_day = d + max(0, lead)
    rush_day = d + (2 if d % 2 == 0 else 3)
    if rush_day > 42:
        rush_day = 999

    # Opening inventory each day before that day's demand. Lost sales clamp
    # inventory at zero, but requirements after a new arrival are computed on
    # cumulative net demand so one stockout cannot hide later shortages.
    def opening_paths(extra_day=None, extra=None):
        inv = stock[:]
        out = {}
        for x in range(d, 43):
            if x > d:
                a = arrivals.get(x)
                if a:
                    for i in range(4):
                        inv[i] += a[i]
            if extra_day is not None and x == extra_day and extra is not None:
                for i in range(4):
                    inv[i] += extra[i]
            out[x] = inv[:]
            f = forecasts[x]
            for i in range(4):
                inv[i] = max(0.0, inv[i] - f[i])
        return out

    # Rush covers the gap before a regular arrival. If there is no regular
    # arrival this season, it can cover the remaining season directly.
    need_rush = rush_day < regular_day or regular_day > 42
    if need_rush and rush_day <= 42:
        p = opening_paths()
        last = min(42, regular_day - 1) if regular_day <= 42 else 42
        if last >= rush_day:
            for i in range(4):
                base = p[rush_day][i]
                later_arrival = 0.0
                cum_demand = 0.0
                q = 0.0
                for x in range(rush_day, last + 1):
                    if x > rush_day:
                        a = arrivals.get(x)
                        if a:
                            later_arrival += a[i]
                    cum_demand += forecasts[x][i]
                    sf = safety_at(x, forecasts[x])[i]
                    q = max(q, sf - (base + later_arrival - cum_demand))
                need = int(math.ceil(max(0.0, q)))
                rush[i] = min(need, expedited[i], supplier[i])

    if regular_day > 42:
        return buy, rush
    p = opening_paths(rush_day if any(rush) else None, rush if any(rush) else None)
    review = 14
    for i in range(4):
        base = p[regular_day][i]
        later_arrival = 0.0
        cum_demand = 0.0
        q = 0.0
        end = min(42, regular_day + review)
        for x in range(regular_day, end + 1):
            if x > regular_day:
                a = arrivals.get(x)
                if a:
                    later_arrival += a[i]
            cum_demand += forecasts[x][i]
            sf = safety_at(x, forecasts[x])[i]
            q = max(q, sf - (base + later_arrival - cum_demand))
        need = int(math.ceil(max(0.0, q)))
        cap = max(0, supplier[i] - rush[i])
        buy[i] = min(need, cap)
    return buy, rush


def apply_budget(buy, rush, cash_to_spend):
    """Cut low-priority quantities until exact fen cost fits the budget."""
    budget = max(0, int(cash_to_spend))
    def cost():
        return sum(buy[i] * COST_FEN[i] + rush[i] * RUSH_FEN[i] for i in range(4))
    # First trim regular accessories/light tents, preserving family tents and
    # urgent orders as long as possible.
    for i in (2, 3, 1, 0):
        if cost() <= budget:
            break
        over = cost() - budget
        unit = COST_FEN[i]
        cut = min(buy[i], max(1, (over + unit - 1) // unit))
        buy[i] -= cut
    for i in (3, 2, 1, 0):
        if cost() <= budget:
            break
        over = cost() - budget
        unit = RUSH_FEN[i]
        cut = min(rush[i], max(1, (over + unit - 1) // unit))
        rush[i] -= cut
    # Numerical constants are exact integer fen, but guard anyway.
    while cost() > budget and any(buy):
        for i in (2, 3, 1, 0):
            if buy[i] > 0:
                buy[i] -= 1
                break
    while cost() > budget and any(rush):
        for i in (3, 2, 1, 0):
            if rush[i] > 0:
                rush[i] -= 1
                break
    return cost()


def choose_prices(obs, forecasts, arrivals):
    cur = [safe_price(obs['prices'][i], LIST0[i]) for i in range(4)]
    target = list(LIST0)
    peers = []
    for row in obs.get('peer_prices') or []:
        try:
            q = [int(v) for v in row]
            if len(q) == 4 and all(v > 0 for v in q):
                peers.append(q)
        except Exception:
            pass
    med = None
    if peers:
        med = [sorted(q[i] for q in peers)[len(peers) // 2] for i in range(4)]
    d = S.day
    stock = ints(obs.get('stock'))
    total_inbound = [0] * 4
    for row in arrivals.values():
        for i in range(4):
            total_inbound[i] += row[i]
    # Project unsold units at day 42 using only already confirmed inbound;
    # planned future purchases should not persuade us to mark down stock that
    # has not yet been ordered.
    end_stock = [float(v) for v in stock]
    for x in range(d, 43):
        if x > d:
            row = arrivals.get(x)
            if row:
                for i in range(4):
                    end_stock[i] += row[i]
        f = forecasts.get(x)
        if f:
            for i in range(4):
                end_stock[i] = max(0.0, end_stock[i] - f[i])
    for i in range(4):
        p = target[i]
        if med is not None:
            # Match cheaper visible peers; otherwise retain the list anchor.
            p = min(p, med[i])
        remaining = max(1, 42 - d + 1)
        total_fc = 0.0
        for x in range(d, 43):
            f = forecasts.get(x)
            if f:
                total_fc += f[i]
        rate = max(1.0, total_fc / remaining)
        cover = (stock[i] + total_inbound[i]) / rate
        pressure = cover / remaining
        mult = 1.0
        if pressure > 1.75 and cover > remaining + 18:
            mult = 0.90
        elif pressure > 1.30 and cover > remaining + 8:
            mult = 0.95
        elif cover < max(5.0, int(obs.get('lead_days') or 2) + 4):
            mult = 1.04
        remaining_days = max(1, 42 - d + 1)
        avg_daily = max(1.0, (stock[i] + total_inbound[i]) / max(1.0, cover))
        excess_days = end_stock[i] / avg_daily
        if d >= 30 and excess_days > 12:
            mult *= 0.94
        if d >= 35 and excess_days > 7:
            mult *= 0.93
        if d >= 39 and excess_days > 4:
            mult *= 0.90
        if d >= 41 and excess_days > 2:
            mult *= 0.90
        if i == 3:
            # Most lamps are sold with family tents. Cutting the lamp price
            # also cuts bundle revenue, so keep it near list.
            mult = min(mult, 1.0)
            p = max(85, p)
        p = int(round(p * mult))
        lowest = FLOOR[i]
        if d >= 35 and end_stock[i] > max(4.0, avg_daily * 3.0):
            rr = max(0.01, min(0.25, S.refund_rate[i]))
            # Indifference between a discounted sale and 90%-of-cost liquidation,
            # including outbound/return freight and expected refunds.
            denom = max(0.70, (1.0 - rr) * 0.97)
            econ = (0.90 * COST[i] + 16.0 * (1.0 + rr)) / denom
            lowest = max(SALVAGE_FLOOR[i], int(math.ceil(econ)))
        p = max(lowest, min(int(LIST0[i] * 1.18), p))
        if i == 3:
            p = min(89, max(83 if d < 39 else SALVAGE_FLOOR[3], p))
        # Keep prices practical integer yuan.
        target[i] = int(p)
    return target


def choose_schedule(obs, action):
    d = S.day
    if d >= 42:
        return
    current_week = (d - 1) // 7
    peer_dates = as_day_set(x for row in (obs.get('peer_sessions') or []) for x in (row or []))

    def week_dates(w):
        return set(range(w * 7 + 1, min(42, w * 7 + 7) + 1))

    def count_week(w):
        return len(S.all_sessions & week_dates(w))

    target_week = None
    crew_now = max(0, int(obs.get('crew_hours') or 0))
    for w in (current_week, current_week + 1):
        if w >= 6:
            continue
        if count_week(w) >= 7:
            continue
        if w == current_week:
            wd = week_dates(w)
            remaining_lives = sum(1 for x in S.all_sessions if x >= d and x in wd)
            if 5 * (remaining_lives + 1) > crew_now:
                continue
        candidates = [x for x in week_dates(w) if x > d and x not in S.all_sessions]
        if candidates:
            target_week = w
            break
    if target_week is None:
        return
    candidates = [x for x in week_dates(target_week) if x > d and x <= 42 and x not in S.all_sessions]
    if not candidates:
        # The rest of this week may already be booked; try next week's opening.
        nw = target_week + 1
        if nw >= 6 or count_week(nw) >= 7:
            return
        target_week = nw
        candidates = [x for x in week_dates(nw) if x > d and x not in S.all_sessions]
        if not candidates:
            return
    outlook = 1.0
    try:
        outlook = finite_float(obs.get('weekend_outlook') or 1.0)
    except Exception:
        pass

    def score(x):
        dow = (x - 1) % 7
        val = 0.0
        if dow == 4:
            val -= 1.2
        elif dow in (5, 6):
            val -= 2.0 * max(0.8, min(1.3, outlook))
        # Enough announcement lead time to accumulate reservations.
        lead = x - d
        if lead >= 4:
            val -= 0.8
        elif lead == 1:
            val += 0.8
        peer_count = sum(1 for row in (obs.get('peer_sessions') or []) for y in (row or []) if int(y) == x)
        if peer_count:
            val += 0.65 * min(4, peer_count)
        if any(abs(x - y) == 1 for y in S.all_sessions):
            val += 1.6
        if any(abs(x - y) == 2 for y in S.all_sessions):
            val += 0.35
        # Prefer not to put all five sessions on Friday-Sunday.
        if dow < 4 and sum(1 for y in S.all_sessions if y % 7 in (5, 6) and y // 7 == x // 7) >= 3:
            val -= 0.3
        return val + (x % 3) * 0.01

    target = min(candidates, key=score)
    action['announce'] = int(target)
    S.all_sessions.add(target)
    # A modest public price cap increases booking appeal. Deepen it when stock
    # is heavy, but keep every category above its contribution margin floor.
    base = action.get('prices') or LIST0
    stock = ints(obs.get('stock'))
    heavy = sum(stock[:2]) > 900
    factor = 0.92 if heavy else 0.955
    offer = []
    for i, p in enumerate(base):
        if i == 3:
            # Lamp cap need not be a discount; it protects bundle value.
            offer.append(int(p))
            continue
        v = int(round(p * factor / 10.0)) * 10 - 1
        offer.append(max(FLOOR[i], v))
    action['offer_prices'] = [int(x) for x in offer]
    S.announced.add(target)
    S.last_offer = (target, offer)


def choose_content(obs, action):
    d = S.day
    crew = max(0, int(obs.get('crew_hours') or 0))
    week_end = min(42, ((d - 1) // 7) * 7 + 7)
    lives = sum(1 for x in S.all_sessions if d <= x <= week_end)
    # Five hours are reserved for every committed live; content needs at most 3.
    can = crew - 5 * lives >= 2
    if can and d <= 42:
        action['content'] = True
    else:
        action['content'] = False


def desired_media(obs, action, forecasts):
    d = S.day
    if d > 42:
        return 0
    stock = ints(obs.get('stock'))
    if stock[0] + stock[1] < 8:
        return 0
    quote = max(40, int(obs.get('media_quote_index') or 100))
    qfactor = max(0.55, min(1.55, 105.0 / quote))
    dow = (d - 1) % 7
    base = 900.0 if action.get('live') else 550.0
    if dow in (4, 5, 6):
        base *= 1.25
    if d >= 38:
        base *= 0.80
    amount = base * S.ad_score * qfactor
    return int(max(0, min(6000, round(amount))))


def decide_impl(obs):
    record(obs)
    d = S.day
    # Today's session can be inferred from any committed calendar/offer key.
    today_live = (d in S.all_sessions or str(d) in S.announced)
    action = {'bundle': True, 'reserve': [0, 0, 0, 0]}
    forecasts = all_forecasts(obs, today_live)
    arrivals = arrivals_by_day(obs)
    prices = choose_prices(obs, forecasts, arrivals)
    action['prices'] = prices
    choose_schedule(obs, action)
    # Include sessions just announced today in the purchasing horizon.
    forecasts = all_forecasts(obs, today_live)
    choose_content(obs, action)
    # If there are virtually no lamps, do not let bundle attachment block tent
    # sales. Otherwise bundling is profitable and raises basket size.
    lamp_cover = ints(obs.get('stock'))[3]
    family_cover = ints(obs.get('stock'))[0]
    action['bundle'] = lamp_cover >= 4
    if 0 < lamp_cover < family_cover:
        # Compare approximate contribution when lamps are insufficient for
        # all expected family orders. Bundling earns an extra lamp margin but
        # can block a family sale; unbundling leaves lamps for standalone sales.
        f_today = forecasts.get(d, [0.0] * 4)
        fam_demand = min(float(family_cover), max(0.0, f_today[0]))
        standalone = max(0.0, f_today[3] - S.attach * f_today[0])
        bundled_profit = lamp_cover * (272.0 + 43.0)
        unbundled_profit = fam_demand * 272.0 + min(standalone, lamp_cover) * 27.0
        if unbundled_profit > bundled_profit * 1.03:
            action['bundle'] = False

    limit = budget_limit(obs)
    content_cost = 80000 if action.get('content') else 0
    if content_cost > limit:
        action['content'] = False
        content_cost = 0
    purchase_budget = max(0, limit - content_cost)

    lead = max(0, min(15, int(obs.get('lead_days') or 0)))
    buy, rush = required_rush_and_regular(obs, forecasts, arrivals, lead)
    spend = apply_budget(buy, rush, purchase_budget)
    if any(buy):
        action['buy'] = [int(x) for x in buy]
    if any(rush):
        action['rush'] = [int(x) for x in rush]

    # Media gets only cash left after stock and content, ensuring validity.
    remaining = max(0, purchase_budget - spend)
    media_wanted = desired_media(obs, action, forecasts)
    media = min(media_wanted, remaining // 100)
    if media > 0:
        action['media'] = int(media)
    else:
        action['media'] = 0
    action['live'] = bool(today_live)

    # Track orders whose arrival lies beyond the visible seven-day inbound
    # window. Confirmed quantities are reconciled on the next receipt.
    regular_day = d + lead
    rush_day = d + (2 if d % 2 == 0 else 3)
    S.pending[d] = {'buy': buy[:], 'rush': rush[:],
                    'buy_day': regular_day, 'rush_day': rush_day}
    if regular_day > d + 7 and regular_day <= 42 and any(buy):
        row = S.pipeline.setdefault(regular_day, [0] * 4)
        for i in range(4):
            row[i] += buy[i]
    if rush_day > d + 7 and rush_day <= 42 and any(rush):
        row = S.pipeline.setdefault(rush_day, [0] * 4)
        for i in range(4):
            row[i] += rush[i]

    offer_today = None
    if str(d) in S.announced:
        try:
            offer_today = [int(x) for x in (obs.get('announced_prices') or {}).get(str(d), [])]
        except Exception:
            offer_today = None
    actual_prices = prices[:]
    if offer_today and len(offer_today) == 4:
        actual_prices = [min(actual_prices[i], offer_today[i]) for i in range(4)]
    S.actions[d] = {'live': bool(today_live), 'content': bool(action.get('content')),
                    'media': int(action.get('media', 0)), 'bundle': bool(action['bundle']),
                    'prices': prices[:], 'actual_prices': actual_prices,
                    'outlook': (obs.get('weekend_outlook') or 1.0)}
    # Bound retained history for comfort (only 42 days anyway).
    if len(S.actions) > 60:
        for old in sorted(S.actions)[:-60]:
            del S.actions[old]
    return action


def decide(observation):
    try:
        return decide_impl(observation)
    except Exception:
        # A schema-valid no-op is preferable to an invalid market. All normal
        # paths are exercised by the external 42-day test harness.
        S.errors += 1
        return {}
