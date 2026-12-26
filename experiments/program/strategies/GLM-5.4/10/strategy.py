import math

COST_FEN = [39000, 33500, 6500, 4300]
RUSH_FEN = [43680, 37520, 7280, 4816]
LIST = [699, 599, 129, 89]
CAP = [839, 719, 155, 107]
PFLOOR_MID = [520, 450, 97, 67]
PFLOOR_END = [379, 328, 77, 57]
K = [406.0, 351.0, 81.0, 59.16]
INIT_RATES = [8.0, 6.0, 10.0, 12.0]
CONTENT_FEN = 80000
BUFFER_FEN = 3000000


class _State(object):
    def __init__(self):
        self.rates = list(INIT_RATES)
        self.nl_disp = {}
        self.last_price_day = [-9, -9, -9, -9]
        self.targets = None
        self.content_hist = []
        self.prev_content = False
        self.pending_media = {}
        self.media_s = []
        self.nomedia_s = []
        self.media_mode = 0
        self.eval1 = False
        self.eval2 = False


_ST = None


def _w(day):
    return (day - 1) % 7 + 1


def _avg(xs):
    return (sum(xs) / float(len(xs))) if xs else 0.0


def _rows_sum(inbound, i, n):
    s = 0
    k = 0
    for row in inbound:
        if k >= n:
            break
        try:
            s += int(row[i])
        except Exception:
            pass
        k += 1
    return s


def _media_verdict(m, n):
    if len(m) < 2 or len(n) < 2:
        return 0
    lift = _avg([v for (v, s) in m]) - _avg(n)
    spend = _avg([s for (v, s) in m])
    if lift > 0 and lift * 60.0 >= 1.1 * spend:
        return 1
    return -1


def _decide(obs):
    global _ST
    if _ST is None:
        _ST = _State()
    st = _ST
    obs = obs or {}
    day = int(obs.get('round') or 1)
    cash = int(obs.get('cash_fen') or 0)
    stock = [int(x) for x in (obs.get('stock') or [0, 0, 0, 0])]
    cur_prices = [int(x) for x in (obs.get('prices') or list(LIST))]
    inbound = obs.get('inbound') or []
    supplier = [int(x) for x in (obs.get('supplier') or [0, 0, 0, 0])]
    expedited = [int(x) for x in (obs.get('expedited') or [0, 0, 0, 0])]
    lead = int(obs.get('lead_days') or 4)
    if lead < 0:
        lead = 0
    if lead > 7:
        lead = 7
    sessions = set()
    for x in (obs.get('sessions') or []):
        try:
            sessions.add(int(x))
        except Exception:
            pass
    crew = int(obs.get('crew_hours') or 0)
    quote = int(obs.get('media_quote_index') or 100)
    if quote < 1:
        quote = 1
    r = obs.get('receipt') or {}
    while len(stock) < 4:
        stock.append(0)
    for i in range(len(cur_prices), 4):
        cur_prices.append(LIST[i])
    while len(supplier) < 4:
        supplier.append(0)
    while len(expedited) < 4:
        expedited.append(0)

    if isinstance(r, dict) and r:
        rd = int(r.get('day') or (day - 1))
        disp = r.get('dispatched') or [0, 0, 0, 0]
        sellout = r.get('session_sellout') or [False, False, False, False]
        was_live = bool(r.get('live'))
        live_hours = int(r.get('live_hours') or 0)
        visits = int(r.get('visits') or 0)
        dvals = []
        for i in range(4):
            try:
                d = float(disp[i])
            except Exception:
                d = 0.0
            dvals.append(d)
            try:
                if i < len(sellout) and sellout[i]:
                    d *= 1.15
            except Exception:
                pass
            st.rates[i] = 0.72 * st.rates[i] + 0.28 * d
        rw = _w(rd) if rd >= 1 else 1
        if (not was_live) and rw not in (6, 7):
            st.nl_disp[rd] = dvals
        if st.prev_content:
            try:
                eo = r.get('entry_orders') or [0, 0, 0]
                st.content_hist.append(int(eo[2]))
            except Exception:
                st.content_hist.append(0)
            if len(st.content_hist) > 16:
                del st.content_hist[:len(st.content_hist) - 16]
        spent = st.pending_media.pop(rd, 0)
        if was_live and live_hours > 0:
            wk = (rd - 1) // 7
            if spent > 0:
                st.media_s.append((wk, visits, spent))
            else:
                st.nomedia_s.append((wk, visits))
        if day >= 22 and not st.eval1:
            st.eval1 = True
            m = [(v, s) for (wk, v, s) in st.media_s if wk == 1]
            n = [v for (wk, v) in st.nomedia_s if wk == 2]
            st.media_mode = _media_verdict(m, n)
        if day >= 36 and not st.eval2:
            st.eval2 = True
            if st.media_mode == 1:
                m = [(v, s) for (wk, v, s) in st.media_s if wk >= 3]
                n = [v for (wk, v) in st.nomedia_s if wk == 2]
                st.media_mode = _media_verdict(m, n)

    if day >= 12 and st.targets is None:
        base_days = [1, 3, 9, 10]
        exp_days = [5, 8]
        num = 0.0
        den = 0.0
        for i in range(4):
            b = _avg([st.nl_disp[d][i] for d in base_days if d in st.nl_disp])
            ev = _avg([st.nl_disp[d][i] for d in exp_days if d in st.nl_disp])
            if b > 0.5 and ev >= 0.0:
                num += ev
                den += b
        if den > 0.0:
            ratio = max(min(num / den, 1.5), 0.05)
        else:
            ratio = 0.85
        est = -math.log(ratio) / math.log(1.08)
        if est < 1.05:
            est = 1.05
        if est > 5.0:
            est = 5.0
        e_used = 0.6 * est + 0.4 * 2.3
        mult = 1.32 - 0.13 * e_used
        if mult > 1.18:
            mult = 1.18
        if mult < 0.90:
            mult = 0.90
        targets = []
        for i in range(4):
            t = LIST[i] * mult
            if t > CAP[i]:
                t = float(CAP[i])
            targets.append(t)
        st.targets = targets

    remaining = 43 - day
    if remaining < 1:
        remaining = 1
    new_prices = []
    for i in range(4):
        rate = st.rates[i] if st.rates[i] > 0.05 else 0.05
        if day <= 4 or (9 <= day <= 11):
            p = LIST[i]
        elif day <= 8:
            p = int(round(LIST[i] * 1.08))
        else:
            base_t = st.targets[i] if st.targets else float(LIST[i])
            t = base_t
            near = stock[i] + _rows_sum(inbound, i, lead)
            cover_days = near / rate
            ratio = cover_days / float(remaining)
            if ratio > 3.0:
                t *= 0.85
            elif ratio > 2.2:
                t *= 0.90
            elif ratio > 1.6:
                t *= 0.95
            elif cover_days < 6 and ratio < 0.5:
                t *= 1.05
            floor = PFLOOR_MID[i]
            if day >= 33:
                floor = PFLOOR_END[i]
                total_cov = stock[i] + _rows_sum(inbound, i, 7)
                excess = total_cov - rate * float(43 - day)
                if excess > rate * 2 + 4:
                    cuts = min(4, int(excess / (rate * 2 + 1)))
                    t = min(t, base_t * (1 - 0.05 * cuts))
            p = int(round(t))
            if p < floor:
                p = floor
            if p > CAP[i]:
                p = CAP[i]
            if st.targets is not None:
                if (day - st.last_price_day[i]) >= 2 or day >= 36:
                    if p != cur_prices[i]:
                        st.last_price_day[i] = day
                else:
                    p = cur_prices[i]
        new_prices.append(int(p))

    is_live = day in sessions

    buy = [0, 0, 0, 0]
    rush = [0, 0, 0, 0]
    if day + lead <= 42:
        for i in range(4):
            rate = st.rates[i] if st.rates[i] > 0.05 else 0.05
            cov_all = stock[i] + _rows_sum(inbound, i, 7)
            qty = int(rate * (lead + 9) - cov_all)
            if day + lead >= 33:
                window = 42 - (day + lead) + 1
                if window <= 0:
                    qty = 0
                else:
                    proj = stock[i] - rate * lead
                    if proj < 0:
                        proj = 0.0
                    qty = min(qty, max(0, int(rate * (window + 3) - proj)))
            if qty > 0:
                buy[i] = min(qty, supplier[i])
    if day <= 37:
        for i in range(4):
            rate = st.rates[i] if st.rates[i] > 0.05 else 0.05
            near = stock[i] + _rows_sum(inbound, i, 2)
            if near < rate * 2.0:
                want = int(rate * 3.0 - near)
                margin = new_prices[i] * 0.97 - 16.0 - RUSH_FEN[i] / 100.0
                if want > 0 and margin > 15.0 and expedited[i] > 0:
                    rush[i] = min(want, expedited[i])

    content_ok = True
    if day >= 14 and len(st.content_hist) >= 8 and _avg(st.content_hist[-10:]) < 3.0:
        content_ok = False
    want_content = False
    if cash > 3500000 and content_ok and crew >= 8:
        want_content = True

    media_yuan = 0
    wk = (day - 1) // 7
    if is_live and 8 <= day <= 42 and cash > 8000000:
        allowed = False
        if wk == 1:
            allowed = True
        elif wk == 2:
            allowed = False
        elif wk >= 3:
            allowed = (st.media_mode == 1)
        if allowed:
            base = 3500 if _w(day) in (6, 7) else 2500
            media_yuan = int(base * math.sqrt(100.0 / quote))
            cap_y = int((cash // 10) // 100)
            if media_yuan > cap_y:
                media_yuan = cap_y
            if media_yuan < 0:
                media_yuan = 0
    if is_live:
        st.pending_media[day] = media_yuan

    def _cost(b, ru, cf, mf):
        c = 0
        for i in range(4):
            c += min(b[i], supplier[i]) * COST_FEN[i]
            c += min(ru[i], expedited[i]) * RUSH_FEN[i]
        if cf:
            c += CONTENT_FEN
        return c + mf

    budget = cash - BUFFER_FEN
    if budget < 0:
        buy = [0, 0, 0, 0]
        rush = [0, 0, 0, 0]
        want_content = False
        media_yuan = 0
        if is_live:
            st.pending_media[day] = 0
    else:
        for _ in range(12):
            c = _cost(buy, rush, want_content, media_yuan * 100)
            if c <= budget:
                break
            fixed_part = (CONTENT_FEN if want_content else 0) + media_yuan * 100
            buy_part = c - fixed_part
            if buy_part > 0:
                room = budget - fixed_part
                if room <= 0:
                    buy = [0, 0, 0, 0]
                    rush = [0, 0, 0, 0]
                else:
                    scale = room / float(buy_part)
                    buy = [int(x * scale) for x in buy]
                    rush = [int(x * scale) for x in rush]
            else:
                if media_yuan > 0:
                    media_yuan = 0
                    if is_live:
                        st.pending_media[day] = 0
                elif want_content:
                    want_content = False
                else:
                    break

    announce = 0
    w = _w(day)
    if day >= 8 and day <= 39 and w in (1, 3, 4, 6):
        target = day + 3
        if target <= 42 and target not in sessions:
            announce = target

    bundle = True
    if stock[3] == 0 and _rows_sum(inbound, 3, 2) == 0:
        bundle = False

    st.prev_content = want_content

    return {
        'prices': [int(x) for x in new_prices],
        'buy': [int(x) for x in buy],
        'rush': [int(x) for x in rush],
        'live': bool(is_live),
        'content': bool(want_content),
        'bundle': bool(bundle),
        'announce': int(announce),
        'media': int(media_yuan),
    }


def decide(obs):
    try:
        return _decide(obs)
    except Exception:
        return {}
