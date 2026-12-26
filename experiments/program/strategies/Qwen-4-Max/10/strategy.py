# -*- coding: utf-8 -*-
"""Six-week outdoor gear store strategy. Adaptive, validity-safe, stdlib-only.
Decides daily actions from the opening observation; keeps history in-process."""
import math

COST = [390, 335, 65, 43]
LIST = [699, 599, 129, 89]
RUSHM = 1.12
N = 42

# demand priors: orders/day/category on shelf days vs live-session days
_shelf = [14.0, 10.0, 8.0, 10.0]
_live = [40.0, 28.0, 20.0, 28.0]
_prices = LIST[:]
_sellouts = []
_media_factor = 1.0
_content_week = {}
_promo_window = []          # (spend, promo-entry orders) per recent day
_last_promo_spend = 0.0
_arrive_ratio = 0.7         # reservation check-in ratio
_attach = 0.6               # lamps attached per family-tent order (bundle)
_cum_d3 = 0
_cum_o3 = 0
_cum_o0 = 0
_today_reg = [0, 0, 0, 0]
_prev_orders = None


def _week(d):
    return (d - 1) // 7


def _dow(d):
    return (d - 1) % 7


def _is_session_day(d):
    return _dow(d) in (1, 3, 5, 6)


def _is_content_day(d):
    return _dow(d) in (0, 2, 4)


def decide(observation):
    try:
        return _sanitize(_decide(observation))
    except Exception:
        return {}


def _sanitize(a):
    out = {}
    for k in ('prices', 'buy', 'rush', 'reserve', 'offer_prices'):
        if k in a:
            v = [max(0, int(x)) for x in a[k]]
            if len(v) == 4:
                if k in ('prices', 'offer_prices'):
                    v = [max(1, x) for x in v]
                out[k] = v
    for k in ('live', 'content', 'bundle'):
        if k in a:
            out[k] = bool(a[k])
    for k in ('cancel', 'announce', 'media'):
        if k in a:
            out[k] = max(0, int(a[k]))
    if out.get('announce', 0) < 1:
        out.pop('announce', None)
        out.pop('offer_prices', None)
    if 'offer_prices' in out and 'announce' not in out:
        del out['offer_prices']
    if out.get('cancel', 0) == 0:
        out.pop('cancel', None)
    if out.get('media', 0) == 0:
        out.pop('media', None)
    return out


def _decide(o):
    global _prices, _media_factor, _last_promo_spend, _arrive_ratio, _attach
    global _cum_d3, _cum_o3, _cum_o0, _today_reg, _prev_orders
    t = int(o.get('round', 1))
    cash = o.get('cash_fen', 0) / 100.0
    stock = [int(x) for x in o.get('stock', [0] * 4)]
    inbound = o.get('inbound', [[0] * 4 for _ in range(7)])
    supplier = [int(x) for x in o.get('supplier', [0] * 4)]
    expedited = [int(x) for x in o.get('expedited', [0] * 4)]
    lead = max(1, int(o.get('lead_days', 3)))
    settle = max(0, int(o.get('settlement_days', 5)))
    sessions = [int(x) for x in o.get('sessions', [])]
    announced = o.get('announced_prices', {}) or {}
    interest = o.get('reservation_interest', {}) or {}
    payouts = o.get('payouts_fen', [0] * 13)
    index = max(50, int(o.get('media_quote_index', 100)))
    crew = int(o.get('crew_hours', 40))
    peers = o.get('peer_prices', []) or []
    peer_sess = o.get('peer_sessions', []) or []
    outlook = float(o.get('weekend_outlook', 1.0) or 1.0)
    rec = o.get('receipt', {}) or {}

    # ---------- learn from yesterday's receipt ----------
    if rec.get('day'):
        orders = rec.get('orders', [0] * 4)
        so = rec.get('session_sellout', [False] * 4)
        was_live = bool(rec.get('live')) and int(rec.get('live_hours', 0)) > 0
        tgt = _live if was_live else _shelf
        for i in range(4):
            if so[i]:
                # censored demand: true demand was at least this high
                tgt[i] = max(tgt[i] * 1.12, float(orders[i]) * 1.1)
            else:
                tgt[i] = 0.6 * tgt[i] + 0.4 * float(orders[i])
        eo = rec.get('entry_orders', [0, 0, 0])
        po = int(eo[2]) if len(eo) > 2 else 0
        _sellouts.append(so)
        _promo_window.append((_last_promo_spend, po))
        if len(_promo_window) > 7:
            _promo_window.pop(0)
        if t >= 8 and len(_promo_window) >= 4:
            sp = sum(x[0] for x in _promo_window)
            oo = sum(x[1] for x in _promo_window)
            if sp > 800:
                cpa = sp / max(1, oo)
                if cpa > 260:
                    f = 0.35
                elif cpa > 160:
                    f = 0.6
                elif cpa > 125:
                    f = 0.85
                elif cpa < 95:
                    f = 1.3
                else:
                    f = 1.0
                _media_factor = max(0.15, min(1.7, 0.7 * _media_factor + 0.3 * f))
        reg = _today_reg
        chk = rec.get('reservation_checkins', [0, 0, 0, 0])
        if sum(reg) > 0 and sum(chk) > 0:
            r = sum(chk) / float(sum(reg))
            _arrive_ratio = 0.7 * _arrive_ratio + 0.3 * max(0.2, min(1.0, r))
        disp = rec.get('dispatched', [0, 0, 0, 0])
        if len(disp) == 4 and _prev_orders is not None:
            _cum_d3 += int(disp[3])
            _cum_o3 += int(_prev_orders[3])
            _cum_o0 += int(_prev_orders[0])
            if _cum_o0 > 60:
                est = (_cum_d3 - _cum_o3) / float(_cum_o0)
                _attach = 0.8 * _attach + 0.2 * max(0.25, min(0.95, est))
        _prev_orders = [int(x) for x in orders]

    # future session set: known schedule + intended weekly pattern
    sess = set(sessions)
    for d in range(t, N + 1):
        if _is_session_day(d):
            sess.add(d)
    so_recent = [sum(1 for s in _sellouts[-5:] if s[i]) for i in range(4)]
    boost = [1.0 + 0.07 * so_recent[i] for i in range(4)]
    boost[3] = max(boost[3], 1.0 + 0.05 * so_recent[0])

    def day_mult(d):
        if _dow(d) in (5, 6):
            return max(0.7, min(1.4, outlook))
        return 1.0

    known = set(sessions)

    def fc(i, a, b):
        s = 0.0
        for d in range(a, b + 1):
            base = _live[i] if d in sess else _shelf[i]
            if i == 3:
                base += _attach * (_live[0] if d in sess else _shelf[0])
            if d in known:
                g = interest.get(str(d))
                if g and len(g) == 4:
                    reg = float(g[i]) * _arrive_ratio
                    if i == 3:
                        reg += float(g[0]) * _arrive_ratio * _attach
                    base = max(base, reg * 0.9)
            s += base * day_mult(d)
        return s * boost[i]

    # ---------- persistent listing prices ----------
    peer_med = LIST[:]
    if peers:
        for i in range(4):
            vals = sorted(int(p[i]) for p in peers if len(p) > i)
            if vals:
                peer_med[i] = vals[len(vals) // 2]
    np_ = []
    for i in range(4):
        p = float(_prices[i])
        if so_recent[i] >= 3 and p < LIST[i] * 1.20:
            p = p * 1.05 + 1
        elif peer_med[i] < p * 0.96:
            p = max(peer_med[i], p * 0.96)
        if t >= 39:
            p = min(p, LIST[i] * 0.93)
        if t >= 41:
            p = min(p, LIST[i] * 0.88)
        if t >= 42:
            p = min(p, LIST[i] * 0.83)
        p = max(LIST[i] * 0.78, min(LIST[i] * 1.20, p))
        np_.append(int(p))
    _prices = np_
    action = {'prices': _prices[:]}

    # ---------- announce one future session with price caps ----------
    peer_count = {}
    for pl in peer_sess:
        for d in pl:
            peer_count[int(d)] = peer_count.get(int(d), 0) + 1
    cands = []
    for d in (t + 6, t + 5, t + 4, t + 3, t + 2):
        if d > N or not _is_session_day(d) or d in sessions or str(d) in announced:
            continue
        wk = _week(d)
        cnt = sum(1 for s in sessions if _week(s) == wk)
        if cnt >= 4:
            continue
        if wk == _week(t) and crew < 5 * (cnt + 1) + 3:
            continue
        score = -peer_count.get(d, 0) * 2.0
        if _dow(d) in (5, 6):
            score += (outlook - 1.0) * 3.0 + 0.5
        cands.append((score, d))
    if cands:
        cands.sort(reverse=True)
        d = cands[0][1]
        action['announce'] = d
        action['offer_prices'] = [max(1, int(_prices[i] * 0.95)) for i in range(4)]

    # ---------- content production ----------
    content = False
    cw = _content_week.get(_week(t), 0)
    if cash > 40000 and t <= 40 and cw < 4:
        if t not in sessions and _is_content_day(t) and crew >= 3 and cw < 3:
            content = True
        elif (t in sessions and crew >= 8 and cw < 4 and _media_factor >= 1.0
              and cash > 60000 and _dow(t) == 6):
            content = True
    if content:
        _content_week[_week(t)] = cw + 1

    # ---------- paid media ----------
    media = 0
    if cash > 40000 and sum(stock) > 0:
        base = 2400.0 * 100.0 / index
        if t in sess:
            base *= 1.25
        media = int(min(6000.0, max(0.0, base * _media_factor)))
        if t > 38:
            media = int(media * 0.6)

    # ---------- purchasing ----------
    cover = lead + 3
    pos = [stock[i] + sum(inbound[k][i] for k in range(min(7, cover))) for i in range(4)]
    total_in = [stock[i] + sum(row[i] for row in inbound) for i in range(4)]
    buy = [0] * 4
    rush = [0] * 4
    for i in range(4):
        if t + lead > N:
            break
        svc = 1.35 if t <= 7 else 1.20
        want = fc(i, t, min(N, t + cover)) * svc - pos[i]
        endcap = fc(i, t, N) * 1.18 - total_in[i]
        want = max(0.0, min(want, endcap))
        buy[i] = int(min(want, supplier[i]))
    ra = t + (2 if t % 2 == 0 else 3)
    for i in range(4):
        if ra > N:
            break
        avail = stock[i] + sum(inbound[k][i] for k in range(min(7, ra - t)))
        need = fc(i, t, ra) * 1.1 - avail
        endcap = fc(i, t, N) * 1.18 - total_in[i]
        need = max(0.0, min(need, endcap))
        rush[i] = int(min(need, expedited[i], max(0, supplier[i] - buy[i])))

    # ---------- cash guard (payouts-aware) ----------
    cycle = 3 + settle
    inflow = sum(payouts[:min(13, cycle)]) / 100.0
    buffer = max(20000.0, min(160000.0, cycle * 15000.0 - inflow))
    spendable = max(0.0, cash - buffer)
    if cash <= 0:
        spendable = 0.0
        content = False
        media = 0
        buy = [0] * 4
        rush = [0] * 4

    def total_cost():
        c = sum(buy[i] * COST[i] for i in range(4))
        c += sum(rush[i] * COST[i] * RUSHM for i in range(4))
        return c + (800 if content else 0) + media

    over = total_cost() - spendable
    if over > 0 and media > 0:
        cut = min(media, int(math.ceil(over)))
        media -= cut
        over -= cut
    if over > 0 and content:
        content = False
        over -= 800
    for i in (3, 2, 1, 0):
        if over <= 0:
            break
        red = min(buy[i], int(math.ceil(over / COST[i])))
        buy[i] -= red
        over -= red * COST[i]
    for i in (3, 2, 1, 0):
        if over <= 0:
            break
        rc = COST[i] * RUSHM
        red = min(rush[i], int(math.ceil(over / rc)))
        rush[i] -= red
        over -= red * rc
    guard = 0
    while total_cost() > spendable and guard < 30000:
        guard += 1
        if media > 0:
            media = max(0, media - 500)
        elif content:
            content = False
        elif any(buy):
            for i in (3, 2, 1, 0):
                if buy[i] > 0:
                    buy[i] -= 1
                    break
        elif any(rush):
            for i in (3, 2, 1, 0):
                if rush[i] > 0:
                    rush[i] -= 1
                    break
        else:
            break

    _last_promo_spend = media + (800 if content else 0)

    if any(buy):
        action['buy'] = [int(x) for x in buy]
    if any(rush):
        action['rush'] = [int(x) for x in rush]
    if content:
        action['content'] = True
    if media > 0:
        action['media'] = int(media)
    action['live'] = t in sessions

    # ---------- same-day reserve for registered session interest ----------
    _today_reg = [int(x) for x in (interest.get(str(t)) or [0, 0, 0, 0])]
    if t in sessions:
        g = interest.get(str(t)) or [0, 0, 0, 0]
        if len(g) == 4:
            exp = [int(x * _arrive_ratio) for x in g]
            exp[3] += int(exp[0] * _attach)
            reserve = [min(stock[i], exp[i]) for i in range(4)]
            if any(reserve):
                action['reserve'] = reserve

    return action
