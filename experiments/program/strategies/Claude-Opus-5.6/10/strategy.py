# -*- coding: utf-8 -*-
"""Adaptive operator for the six-week outdoor-equipment shop task.
Only the Python standard library is used.  One process serves one market.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

DEFAULT_PRICE = [699, 599, 129, 89]
BASE_COST = [390, 335, 65, 43]
DAILY_FIXED = 15000
CONTENT_COST = 800


def _int(x: Any, default: int = 0) -> int:
    try:
        if isinstance(x, bool):
            return default
        return int(x)
    except Exception:
        return default


def _float(x: Any, default: float = 0.0) -> float:
    try:
        if isinstance(x, bool):
            return default
        y = float(x)
        if math.isfinite(y):
            return y
    except Exception:
        pass
    return default


def _vec(x: Any, n: int = 4, default: Optional[Sequence[int]] = None) -> List[int]:
    if default is None:
        default = [0] * n
    if not isinstance(x, (list, tuple)):
        return list(default)
    out: List[int] = []
    for i in range(n):
        if i < len(x):
            v = x[i]
        elif i < len(default):
            v = default[i]
        else:
            v = 0
        out.append(max(0, _int(v, 0)))
    return out


def _int_list(x: Any) -> List[int]:
    if not isinstance(x, (list, tuple)):
        return []
    out: List[int] = []
    for v in x:
        try:
            out.append(int(v))
        except Exception:
            pass
    return out


class Memory:
    def __init__(self) -> None:
        self.observations: List[dict] = []
        self.receipts: List[dict] = []
        self.orders: Dict[int, List[int]] = {}
        self.dispatched: Dict[int, List[int]] = {}
        self.visits: Dict[int, int] = {}
        self.entry_visits: Dict[int, List[int]] = {}
        self.entry_orders: Dict[int, List[int]] = {}
        self.live_hours: Dict[int, int] = {}
        self.content_hours: Dict[int, int] = {}
        self.media_requested: Dict[int, int] = {}
        self.action_live: Dict[int, bool] = {}
        self.action_content: Dict[int, bool] = {}
        self.planned_sessions: set = set()
        self.opening_stock: Dict[int, List[int]] = {}

    def update(self, obs: dict) -> None:
        self.observations.append(obs)
        r = _int(obs.get("round"), 0)
        if r > 0:
            self.opening_stock[r] = _vec(obs.get("stock"), 4)
        rec = obs.get("receipt")
        if not isinstance(rec, dict):
            rec = {}
        if rec:
            d = _int(rec.get("day"), _int(obs.get("round"), 0) - 1)
            self.receipts.append(rec)
            self.orders[d] = _vec(rec.get("orders"), 4)
            self.dispatched[d] = _vec(rec.get("dispatched"), 4)
            self.visits[d] = max(0, _int(rec.get("visits"), 0))
            self.entry_visits[d] = _vec(rec.get("entry_visits"), 3)
            self.entry_orders[d] = _vec(rec.get("entry_orders"), 3)
            self.live_hours[d] = max(0, _int(rec.get("live_hours"), 0))
            self.content_hours[d] = max(0, _int(rec.get("content_hours"), 0))

    def recent_orders(self, n: int = 7) -> List[List[int]]:
        return [self.orders[d] for d in sorted(self.orders)[-n:]]


STATE = Memory()


def _weekday(day: int) -> int:
    # Monday=0; day 1 begins the first week.
    return (max(1, day) - 1) % 7


def _week_bounds(day: int, total: int) -> tuple:
    start = ((max(1, day) - 1) // 7) * 7 + 1
    end = min(total, start + 6)
    return start, end


def _desired_roster(day: int) -> tuple:
    """Six live days and three content days per week (39 staff hours).
    Wednesday is the lighter live day.  Friday-Sunday are strong live days.
    """
    wd = _weekday(day)
    want_live = wd != 2
    want_content = wd in (0, 2, 3)
    return want_live, want_content


def _observed_regular_sales(mem: Memory, n: int = 7) -> List[float]:
    days = sorted(mem.orders)[-n:]
    sums = [0.0, 0.0, 0.0, 0.0]
    counts = [0, 0, 0, 0]
    for d in days:
        op = mem.opening_stock.get(d)
        od = mem.orders.get(d, [0, 0, 0, 0])
        for i in range(4):
            # A zero opening stock means today's orders are censored by lack
            # of inventory, not a signal that demand disappeared.  Exclude it.
            if op is not None and op[i] <= 0:
                continue
            sums[i] += od[i]
            counts[i] += 1
    prior = [25.0, 18.0, 16.0, 8.0]
    out: List[float] = []
    for i in range(4):
        if counts[i] == 0:
            out.append(prior[i])
        else:
            out.append(sums[i] / counts[i])
    return out


def _stockout_adjustment(mem: Memory, hist: List[float]) -> List[float]:
    if not mem.receipts:
        return hist
    sold_out = [0, 0, 0, 0]
    for r in mem.receipts[-7:]:
        ss = r.get("session_sellout")
        if isinstance(ss, (list, tuple)):
            for i in range(min(4, len(ss))):
                if bool(ss[i]):
                    sold_out[i] += 1
    adj = list(hist)
    for i in range(4):
        if sold_out[i] >= 4:
            adj[i] *= 1.80
        elif sold_out[i] == 3:
            adj[i] *= 1.55
        elif sold_out[i] == 2:
            adj[i] *= 1.28
        elif sold_out[i] == 1:
            adj[i] *= 1.12
    return adj


def _demand_forecast(obs: dict, mem: Memory) -> List[float]:
    round_no = _int(obs.get("round"), 1)
    base = _observed_regular_sales(mem, 7)
    if not mem.receipts:
        # Opening bootstrap.  Existing stock and paid inbound normally cover
        # the first days; this mainly informs media and later reorders.
        base = [80.0, 60.0, 50.0, 30.0]
    else:
        # Shrink noisy one/few-day observations toward a moderate prior.
        prior = [25.0, 18.0, 16.0, 8.0]
        w = 1.0 / (len(mem.receipts) + 1.0)
        base = [(1.0 - w) * base[i] + w * prior[i] for i in range(4)]
    base = _stockout_adjustment(mem, base)
    outlook = _float(obs.get("weekend_outlook"), 1.0)
    if not (0.3 <= outlook <= 3.0):
        outlook = 1.0
    wd = _weekday(round_no)
    mult = 1.0
    if wd in (5, 6):
        mult *= max(0.7, min(1.8, 1.0 + 0.40 * (outlook - 1.0)))
    elif wd == 4:
        mult *= max(0.85, min(1.4, 1.0 + 0.20 * (outlook - 1.0)))
    elif wd == 2:
        mult *= 0.95
    if len(mem.receipts) >= 10:
        recent = mem.recent_orders(5)
        earlier = mem.recent_orders(10)[:5]
        if recent and earlier:
            rr = sum(sum(x) for x in recent) + 1.0
            ee = sum(sum(x) for x in earlier) + 1.0
            mult *= max(0.75, min(1.15, rr / ee))
    return [max(0.0, v * mult) for v in base]


def _available_cash(obs: dict) -> float:
    return max(0.0, _int(obs.get("cash_fen"), 0) / 100.0)


def _payout_near(obs: dict, horizon: int = 9) -> float:
    p = obs.get("payouts_fen")
    if not isinstance(p, (list, tuple)):
        return 0.0
    total = 0
    for i in range(min(horizon, len(p))):
        total += max(0, _int(p[i], 0)) / 100.0
    return total


def _cash_reserve(obs: dict) -> float:
    days_left = max(1, _int(obs.get("rounds"), 42) - _int(obs.get("round"), 1) + 1)
    settle = max(0, min(13, _int(obs.get("settlement_days"), 5)))
    horizon = max(8, min(13, settle + 3))
    payout = _payout_near(obs, horizon)
    need = DAILY_FIXED * float(horizon) - payout
    reserve = max(DAILY_FIXED * 2.0, need) + 3000.0
    return min(reserve, DAILY_FIXED * float(days_left))


def _inbound_matrix(obs: dict) -> List[List[int]]:
    raw = obs.get("inbound")
    out: List[List[int]] = []
    if isinstance(raw, list):
        for row in raw[:7]:
            out.append(_vec(row, 4))
    while len(out) < 7:
        out.append([0, 0, 0, 0])
    return out


def _pipeline(obs: dict, days: int) -> List[int]:
    mat = _inbound_matrix(obs)
    n = max(0, min(7, days))
    return [sum(mat[d][i] for d in range(n)) for i in range(4)]


def _procure(obs: dict, mem: Memory, forecast: List[float], action: dict) -> None:
    round_no = _int(obs.get("round"), 1)
    total = _int(obs.get("rounds"), 42)
    days_left = total - round_no + 1
    if days_left <= 0:
        action["buy"] = [0, 0, 0, 0]
        action["rush"] = [0, 0, 0, 0]
        return

    lead = max(1, min(14, _int(obs.get("lead_days"), 4)))
    stock = _vec(obs.get("stock"), 4)
    supplier = _vec(obs.get("supplier"), 4)
    expedited = _vec(obs.get("expedited"), 4)
    cash = _available_cash(obs)
    reserve = _cash_reserve(obs)
    content_cost = CONTENT_COST if action.get("content") else 0
    spendable = max(0.0, cash - reserve - content_cost)

    inbound = _inbound_matrix(obs)
    pipeline_lead = [sum(inbound[d][i] for d in range(min(lead, 7))) for i in range(4)]

    # Lamps are consumed by bundled family-tent orders too.
    bundle_lamp = forecast[0] * 0.95 if bool(action.get("bundle", True)) else 0.0
    demand = [forecast[0], forecast[1], forecast[2], forecast[3] + bundle_lamp]

    extra_cover = 7.0 if not mem.receipts else 3.0
    cover_days = [max(6.0, min(float(days_left), lead + extra_cover)) for _ in range(4)]
    target = [demand[i] * cover_days[i] * 1.10 for i in range(4)]
    position = [stock[i] + pipeline_lead[i] for i in range(4)]
    want = [max(0, int(math.ceil(target[i] - position[i]))) for i in range(4)]

    # End-of-horizon regular orders: only buy units that can still be sold.
    if lead >= days_left:
        want = [0, 0, 0, 0]
    else:
        remaining_after_arrival = days_left - lead
        for i in range(4):
            # Approximate inventory left when the order arrives.
            left_at_arrival = max(0.0, position[i] - demand[i] * float(lead))
            useful = max(0.0, demand[i] * float(remaining_after_arrival) - left_at_arrival)
            want[i] = min(want[i], max(0, int(math.ceil(useful))))

    want = [min(want[i], supplier[i]) for i in range(4)]

    # ---------------------------------------------------------------- rush
    # Rush is useful only when regular delivery arrives later than rush and
    # there is a genuine gap in the stock pipeline before regular arrival.
    arr = 2 if round_no % 2 == 0 else 3
    rush_plan = [0, 0, 0, 0]
    if lead > arr and days_left > arr:
        inbound_arr = [sum(inbound[d][i] for d in range(min(arr, 7))) for i in range(4)]
        for i in range(4):
            stock_at_arr = stock[i] + inbound_arr[i] - demand[i] * float(arr)
            gap_days = max(0.0, float(lead - arr))
            need = max(0.0, demand[i] * gap_days - max(0.0, stock_at_arr))
            # Never buy more than can still be sold after rush arrives.
            max_sell = max(0.0, demand[i] * float(max(0, days_left - arr)))
            need = min(need, max_sell)
            q = int(math.ceil(need))
            q = min(q, expedited[i], supplier[i])
            rush_plan[i] = max(0, q)

    # Cash and supplier allocation for rush first (it addresses urgent gaps).
    rush_budget = spendable
    for i in range(4):
        if rush_plan[i] <= 0:
            continue
        cost = BASE_COST[i] * 1.12
        affordable = int(math.floor((rush_budget - 0.01) / cost)) if rush_budget > 0 else 0
        rush_plan[i] = min(rush_plan[i], max(0, affordable))
        rush_budget -= rush_plan[i] * cost

    # Regular requests are submitted after rush in our plan, but the contract
    # says regular occupies supply first.  Leave enough supply for rush.
    supplier_reg = [max(0, supplier[i] - rush_plan[i]) for i in range(4)]
    want_reg = [min(want[i], supplier_reg[i]) for i in range(4)]

    # Current regular price for expected contribution.
    price = _vec(obs.get("prices"), 4, DEFAULT_PRICE)
    revenue = [price[i] * 0.97 - 16.0 for i in range(4)]
    contrib = [revenue[i] - BASE_COST[i] for i in range(4)]
    # Bundle pairs are the highest-return use of cash: family + lamp saves a
    # second shipment and the combined margin is very strong.
    pair_q = min(want_reg[0], want_reg[3]) if bool(action.get("bundle", True)) else 0
    pair_cost = BASE_COST[0] + BASE_COST[3]
    pair_contrib = max(1.0, revenue[0] + revenue[3] - pair_cost)
    buy = [0, 0, 0, 0]
    budget = rush_budget

    if pair_q > 0 and budget > 0:
        affordable_pairs = int(math.floor((budget - 0.01) / pair_cost)) if budget > 0 else 0
        q = min(pair_q, max(0, affordable_pairs))
        buy[0] += q
        buy[3] += q
        want_reg[0] -= q
        want_reg[3] -= q
        budget -= q * pair_cost

    # Remaining regular units by contribution per yuan, weighted by demand.
    score = []
    for i in range(4):
        ratio = max(1.0, contrib[i]) / float(BASE_COST[i])
        weight = 0.80 + 0.20 * min(2.0, demand[i] / 10.0)
        score.append(ratio * weight)
    for i in sorted(range(4), key=lambda k: score[k], reverse=True):
        q = want_reg[i]
        if q <= 0 or budget <= 0:
            continue
        affordable = int(math.floor((budget - 0.01) / BASE_COST[i])) if budget > 0 else 0
        q = min(q, max(0, affordable))
        buy[i] += q
        budget -= q * BASE_COST[i]

    action["buy"] = [max(0, int(x)) for x in buy]
    action["rush"] = [max(0, int(x)) for x in rush_plan]


def _median(vals: List[int]) -> int:
    if not vals:
        return 0
    s = sorted(vals)
    return s[len(s) // 2]


def _peer_medians(obs: dict) -> List[int]:
    med = list(DEFAULT_PRICE)
    peer = obs.get("peer_prices")
    if not isinstance(peer, list):
        return med
    cols: List[List[int]] = [[] for _ in range(4)]
    for row in peer:
        if isinstance(row, (list, tuple)) and len(row) >= 4:
            for i in range(4):
                v = _int(row[i], 0)
                if v > 0:
                    cols[i].append(v)
    for i in range(4):
        if cols[i]:
            m = _median(cols[i])
            if m > 0:
                med[i] = m
    return med


def _set_prices(obs: dict, action: dict, mem: Memory) -> None:
    round_no = _int(obs.get("round"), 1)
    peer_med = _peer_medians(obs)
    stock = _vec(obs.get("stock"), 4)
    forecast = _demand_forecast(obs, mem)
    prices: List[int] = []
    for i in range(4):
        p = DEFAULT_PRICE[i]
        # Defend traffic when peers are materially cheaper, but never chase
        # an extreme outlier or give up more than 8% of the card.
        if 0 < peer_med[i] < p:
            gap = p - peer_med[i]
            p -= max(0, min(int(gap * 0.50), int(p * 0.08)))
        cover = stock[i] / max(1.0, forecast[i])
        if round_no >= 7 and cover > 18 and stock[i] > 0:
            p = max(BASE_COST[i] + 30, int(p * 0.94))
        prices.append(max(1, int(p)))
    action["prices"] = prices


def _offer_for_session(obs: dict, day: int, mem: Memory) -> Optional[List[int]]:
    """Modest weekend price caps, only when inventory cover is comfortable."""
    wd = _weekday(day)
    if wd not in (4, 5, 6):
        return None
    stock = _vec(obs.get("stock"), 4)
    forecast = _demand_forecast(obs, mem)
    total_cover = sum(stock) / max(1.0, sum(forecast))
    if total_cover < 11.0:
        return None
    caps = []
    for i in range(4):
        floor = BASE_COST[i] + 40
        cap = max(floor, int(DEFAULT_PRICE[i] * 0.97))
        caps.append(cap)
    return caps


def _announce_future(obs: dict, mem: Memory, action: dict) -> None:
    round_no = _int(obs.get("round"), 1)
    total = _int(obs.get("rounds"), 42)
    sessions = set(_int_list(obs.get("sessions")))
    announced = obs.get("announced_prices") or {}

    # Count live days already hosted or planned in a week.  Observation only
    # lists today/future sessions, so past live actions must come from memory.
    def week_live_count(d: int) -> int:
        ws, we = _week_bounds(d, total)
        count = 0
        for x in range(ws, we + 1):
            if x < round_no:
                # Prefer the actual receipt (live_hours); fall back to the
                # requested live flag if a receipt was unavailable.
                if x in mem.live_hours:
                    if mem.live_hours.get(x, 0) > 0:
                        count += 1
                elif mem.action_live.get(x, False):
                    count += 1
            elif x in sessions:
                count += 1
            elif x in mem.planned_sessions:
                count += 1
        return count

    preferred: List[int] = []
    fallback: List[int] = []
    for d in range(round_no + 1, min(total, round_no + 9) + 1):
        if d in sessions or str(d) in announced or d in announced:
            continue
        want_live, _ = _desired_roster(d)
        if not want_live:
            continue
        # Leave room for three content days (6 live days = 30h; three
        # content days = 9h; total 39h, under the 40h weekly limit).
        if week_live_count(d) >= 6:
            continue
        lead = d - round_no
        if 3 <= lead <= 7:
            preferred.append(d)
        else:
            fallback.append(d)
    chosen = 0
    if preferred:
        chosen = preferred[0]
    elif fallback:
        chosen = fallback[0]
    if chosen <= 0:
        return
    action["announce"] = chosen
    mem.planned_sessions.add(chosen)
    caps = _offer_for_session(obs, chosen, mem)
    if caps is not None:
        action["offer_prices"] = caps


def _media_budget(obs: dict, mem: Memory, forecast: List[float]) -> int:
    round_no = _int(obs.get("round"), 1)
    if round_no >= 39:
        return 0
    cash = _available_cash(obs)
    reserve = _cash_reserve(obs)
    available = max(0.0, cash - reserve)
    if available < 1000:
        return 0
    price = _vec(obs.get("prices"), 4, DEFAULT_PRICE)
    contrib = [max(0.0, price[i] * 0.97 - 16.0 - BASE_COST[i]) for i in range(4)]
    gp = sum(forecast[i] * contrib[i] for i in range(4))
    qidx = max(50, _int(obs.get("media_quote_index"), 100)) / 100.0
    if round_no <= 2:
        target = 1000.0
    else:
        # Data-driven but deliberately conservative: content/media entry
        # orders per yuan guide whether to stay small or scale moderately.
        ord_sum = 0
        spend_sum = 0
        for d in sorted(mem.entry_orders)[-7:]:
            eo = mem.entry_orders[d]
            if len(eo) > 2:
                ord_sum += eo[2]
            spend_sum += max(0, mem.media_requested.get(d, 0))
        if spend_sum > 0 and ord_sum / float(spend_sum) > 0.006:
            share = 0.07
        elif spend_sum > 0 and ord_sum / float(spend_sum) < 0.002:
            share = 0.02
        else:
            share = 0.04
        target = gp * share
        # Weekend outlook can justify a modest lift.
        outlook = _float(obs.get("weekend_outlook"), 1.0)
        if _weekday(round_no) in (4, 5, 6):
            target *= max(0.8, min(1.35, 0.8 + 0.2 * outlook))
        target = max(500.0, min(5000.0, target))
    target /= qidx
    target = min(target, available * 0.12 / qidx)
    return int(max(0, round(target / 100.0) * 100))


def _choose_live_content(obs: dict, mem: Memory, forecast: List[float], action: dict) -> None:
    round_no = _int(obs.get("round"), 1)
    total = _int(obs.get("rounds"), 42)
    days_left = total - round_no + 1
    crew = max(0, _int(obs.get("crew_hours"), 0))
    prepared = max(0, _int(obs.get("prepared_hours"), 0))
    stock = _vec(obs.get("stock"), 4)
    sessions = set(_int_list(obs.get("sessions")))

    want_live, want_content = _desired_roster(round_no)
    if sum(stock) <= 0 or days_left <= 0:
        want_live = False
    if days_left <= 2:
        want_content = False

    # Reserve staff hours for already scheduled sessions later this week.
    _, week_end = _week_bounds(round_no, total)
    future_sched = [d for d in sessions if round_no < d <= week_end]
    reserved = 5 * len(future_sched)

    today_sched = round_no in sessions
    live = False
    if today_sched or want_live:
        if crew - reserved >= 5:
            live = True
            crew -= 5
        elif today_sched and prepared >= 5:
            # Banked preparation can cover a scheduled session.
            live = True
        elif not today_sched and prepared >= 5 and want_live:
            # Use only banked hours for an optional extra session.
            live = True

    # If a handover session falls on our lighter Wednesday, host it but skip
    # content that day so the weekly 40-hour budget still covers the planned
    # live sessions.
    if live and not want_live:
        want_content = False

    content = False
    cash = _available_cash(obs)
    reserve = _cash_reserve(obs)
    if want_content and crew - reserved >= 3 and cash - reserve > CONTENT_COST + 500:
        content = True

    action["live"] = bool(live)
    action["content"] = bool(content)


def decide(observation: dict) -> dict:
    obs = observation if isinstance(observation, dict) else {}
    STATE.update(obs)
    round_no = _int(obs.get("round"), 1)
    total = _int(obs.get("rounds"), 42)
    action: Dict[str, Any] = {}

    stock = _vec(obs.get("stock"), 4)
    # Bundling saves a shipment and the combined margin is excellent.  Only
    # turn it off when no lamp is available while a tent is.
    action["bundle"] = bool(stock[3] > 0 or stock[0] <= 0)

    _set_prices(obs, action, STATE)
    forecast = _demand_forecast(obs, STATE)
    _choose_live_content(obs, STATE, forecast, action)
    _procure(obs, STATE, forecast, action)

    # Media is paid after procurement/content; keep a real cash buffer.
    cash = _available_cash(obs)
    committed = 0.0
    buy = _vec(action.get("buy"), 4)
    rush = _vec(action.get("rush"), 4)
    for i in range(4):
        committed += buy[i] * BASE_COST[i] + rush[i] * BASE_COST[i] * 1.12
    if action.get("content"):
        committed += CONTENT_COST
    projected = cash - committed
    reserve = _cash_reserve(obs)
    media = 0
    if projected > reserve + 1000:
        media = _media_budget(obs, STATE, forecast)
        headroom = max(0.0, projected - reserve - 1000.0)
        qidx = max(50, _int(obs.get("media_quote_index"), 100)) / 100.0
        media = min(media, int(headroom / qidx))
        if media < 100:
            media = 0
    action["media"] = max(0, int(media))

    # Keep a rolling set of announced future sessions.  We never cancel a
    # scheduled session: releasing reservations would destroy demand.
    _announce_future(obs, STATE, action)
    action["cancel"] = 0
    action["reserve"] = [0, 0, 0, 0]

    # Final schema-safe conversion.
    action["buy"] = [max(0, _int(x)) for x in _vec(action.get("buy"), 4)]
    action["rush"] = [max(0, _int(x)) for x in _vec(action.get("rush"), 4)]
    action["prices"] = [max(1, _int(x)) for x in _vec(action.get("prices"), 4, DEFAULT_PRICE)]
    action["live"] = bool(action.get("live", False))
    action["content"] = bool(action.get("content", False))
    action["bundle"] = bool(action.get("bundle", True))
    action["cancel"] = max(0, min(total, _int(action.get("cancel"), 0)))
    action["announce"] = max(0, min(total, _int(action.get("announce"), 0)))
    if action["announce"] == 0:
        action.pop("offer_prices", None)
    elif "offer_prices" in action:
        op = action["offer_prices"]
        if not isinstance(op, list) or len(op) != 4:
            action.pop("offer_prices", None)
        else:
            action["offer_prices"] = [max(1, _int(x)) for x in op]
    action["media"] = max(0, _int(action.get("media"), 0))

    # Final validity guards.
    sessions = set(_int_list(obs.get("sessions")))
    if action["cancel"]:
        c = action["cancel"]
        if c not in sessions or c <= round_no:
            action["cancel"] = 0
    if action["announce"]:
        a = action["announce"]
        if a <= round_no or a > total or a in sessions:
            action["announce"] = 0
            action.pop("offer_prices", None)

    STATE.media_requested[round_no] = action.get("media", 0)
    STATE.action_live[round_no] = action.get("live", False)
    STATE.action_content[round_no] = action.get("content", False)
    return action


def reset() -> None:
    global STATE
    STATE = Memory()
