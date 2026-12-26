import math

ELAST = 1.6
PRIOR_DAYS = 15.0
EVENT_NIGHTS = (17, 18, 22, 23)

_STATE = {}

def _reset_state():
    global _STATE
    _STATE = {
        'initial_sold': {},
        'initial_rate': {},
        'd0_sum': {},
        'd0_count': {},
        'prev_rates': {},
        'last_offer': {},
        'terms_count': {},
        'last_receipt_day': 0,
        'last_round': 0,
        'posted_rates': {},
        'dead': {},
    }

_reset_state()

def _clip(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x

def _rint(x):
    return int(math.floor(float(x) + 0.5))

def _median(vals):
    if not vals:
        return 0.0
    vals = sorted(vals)
    n = len(vals)
    if n % 2 == 1:
        return float(vals[n // 2])
    return (float(vals[n // 2 - 1]) + float(vals[n // 2])) / 2.0

def _init_state(obs):
    st = _STATE
    if st['initial_sold']:
        return
    board = obs.get('board')
    if not isinstance(board, list):
        board = []
    for item in board:
        if not isinstance(item, dict):
            continue
        try:
            n = int(item.get('night'))
            sold = int(item.get('sold', 0))
            rate = int(item.get('rate', 648))
        except Exception:
            continue
        st['initial_sold'][n] = sold
        st['initial_rate'][n] = rate
        st['prev_rates'][str(n)] = rate
        st['d0_sum'][n] = 0.0
        st['d0_count'][n] = 0

def _update_receipt(obs, r):
    st = _STATE
    rc = obs.get('receipt')
    if not isinstance(rc, dict):
        return
    if 'day' not in rc:
        return
    try:
        day = int(rc.get('day'))
    except Exception:
        return
    if day <= 0 or day <= st.get('last_receipt_day', 0):
        return
    st['last_receipt_day'] = day
    pickup = rc.get('pickup')
    if not isinstance(pickup, list):
        return
    for i in range(min(10, len(pickup))):
        n = 15 + i
        if n < r:
            continue
        try:
            val = float(pickup[i])
        except Exception:
            continue
        if val <= 0.0:
            continue
        prev_rate = st['prev_rates'].get(str(n))
        if prev_rate is None:
            prev_rate = st['initial_rate'].get(n, 648)
        prev_rate = max(1.0, float(prev_rate))
        left_prev = max(1, n - day + 1)
        scale = (648.0 / prev_rate) ** ELAST
        d0_obs = val * scale / float(left_prev)
        if d0_obs < 0.0:
            d0_obs = 0.0
        st['d0_sum'][n] = st['d0_sum'].get(n, 0.0) + d0_obs
        st['d0_count'][n] = st['d0_count'].get(n, 0) + 1

def _expected_retail(n, rate, r, index):
    st = _STATE
    rate = max(1.0, float(rate))
    bfac = _clip((float(index) / 100.0) ** 0.5, 0.85, 1.15)
    init = float(st['initial_sold'].get(n, 80))
    prior_d0 = max(0.7, init / PRIOR_DAYS)
    prior_d0 = prior_d0 * ((540.0 / 648.0) ** ELAST) * bfac
    cnt = int(st['d0_count'].get(n, 0))
    obs_sum = float(st['d0_sum'].get(n, 0.0))
    d0 = (obs_sum + prior_d0 * 4.0) / (cnt + 4.0)
    left = max(1, n - r + 1)
    exp_rooms = d0 * float(left) * ((rate / 648.0) ** (-ELAST))
    if exp_rooms < 0.0:
        exp_rooms = 0.0
    return exp_rooms

def _pipeline_rooms(obs, r, board_map):
    pipe = {}
    for n in board_map:
        pipe[n] = 0.0
    inquiries = obs.get('inquiries')
    if not isinstance(inquiries, list):
        return pipe
    for inq in inquiries:
        if not isinstance(inq, dict):
            continue
        held = inq.get('held')
        if isinstance(held, dict):
            try:
                hu = int(held.get('until', 24))
            except Exception:
                hu = 24
            if hu >= r:
                continue
        try:
            first = int(inq.get('first'))
            close = int(inq.get('close', 24))
            opened = int(inq.get('opened', 1))
        except Exception:
            continue
        if r >= first or r > close or r < opened:
            continue
        req = inq.get('rooms')
        if not isinstance(req, list) or not req:
            continue
        reply = inq.get('reply')
        status = None
        if isinstance(reply, dict):
            status = reply.get('status')
        if status == 'counter':
            w = 0.75
        elif status == 'firm':
            w = 0.70
        elif status == 'terms':
            w = 0.55
        else:
            w = 0.35
        try:
            opened = int(inq.get('opened', 1))
        except Exception:
            opened = 1
        if opened > r:
            w *= 0.5
        for j, x in enumerate(req):
            n = first + j
            if n not in pipe:
                continue
            try:
                q = int(x)
            except Exception:
                continue
            if q > 0:
                pipe[n] += w * float(q)
    return pipe

def _peers_median(item):
    raw = item.get('peers')
    vals = []
    if isinstance(raw, list):
        for x in raw:
            try:
                q = int(x)
            except Exception:
                continue
            if q > 0:
                vals.append(q)
    if vals:
        return _median(vals)
    return 0.0

def _compute_rates(obs, r, board_map, group_used, index):
    rates = {}
    exp = {}
    p_opt = 95.0 * ELAST / (0.89 * (ELAST - 1.0))
    for n in sorted(board_map):
        item = board_map[n]
        if not isinstance(item, dict):
            continue
        try:
            cur = int(item.get('rate', 648))
        except Exception:
            cur = 648
        peer_med = _peers_median(item)
        try:
            free = int(item.get('free', 0))
        except Exception:
            free = 0
        if free < 0:
            free = 0
        g_used = int(group_used.get(n, 0))
        avail = free - g_used
        if avail < 0:
            avail = 0
        base648 = _expected_retail(n, 648.0, r, index)
        days_left = n - r + 1
        if days_left <= 1:
            floor_p = 115.0
        elif days_left == 2:
            floor_p = 170.0
        elif days_left == 3:
            floor_p = 220.0
        elif days_left == 4:
            floor_p = 260.0
        else:
            floor_p = p_opt
        ref = max(float(cur), peer_med, 648.0)
        if base648 <= 0.0 or avail <= 0:
            p_model = ref
        else:
            ratio = base648 / max(1.0, float(avail))
            p_fill = 648.0 * (ratio ** (1.0 / ELAST))
            p_model = max(floor_p, p_fill)
            if p_model > ref * 1.15:
                p_model = ref * 1.15
        w_cal = _clip((r - 1.0) / 9.0, 0.0, 1.0)
        urgency = _clip((12.0 - days_left) / 9.0, 0.0, 1.0)
        w = max(w_cal, urgency)
        p = float(cur) * (1.0 - w) + p_model * w
        if cur > ref * 1.12 and base648 < 20.0:
            p = min(p, ref * 1.08)
        p = _rint(_clip(p, 1.0, 1000000.0))
        rates[str(n)] = int(p)
        exp[n] = _expected_retail(n, p, r, index)
    return rates, exp

def _valid_terms(rate, first, close, r, until, release, dep, fee):
    rate = int(rate)
    if rate <= 0:
        return None
    latest = int(close)
    if int(first) - 1 < latest:
        latest = int(first) - 1
    if latest < r:
        return None
    u = int(until)
    if u < r:
        u = r
    if u > latest:
        u = latest
    rel = int(release)
    if rel < u:
        rel = u
    if rel >= int(first):
        rel = int(first) - 1
    if rel < u:
        return None
    if rel > 24:
        rel = 24
    if rel < u:
        return None
    dep = int(dep)
    fee = int(fee)
    if dep < 0:
        dep = 0
    if dep > rate:
        dep = rate
    if fee < 0:
        fee = 0
    if fee > dep:
        fee = dep
    return u, rel, dep, fee

def _default_terms(rate, first, close, r):
    latest = int(close)
    if int(first) - 1 < latest:
        latest = int(first) - 1
    if latest < r:
        return None
    until = r + 3
    if until > latest:
        until = latest
    release = int(first) - 1
    dep = _rint(float(rate) * 0.20)
    fee = _rint(float(rate) * 0.10)
    return _valid_terms(rate, first, close, r, until, release, dep, fee)

def _flex_terms(rate, first, close, r):
    latest = int(close)
    if int(first) - 1 < latest:
        latest = int(first) - 1
    if latest < r:
        return None
    dep = _rint(float(rate) * 0.05)
    fee = 0
    return _valid_terms(rate, first, close, r, latest, int(first) - 1, dep, fee)

def _counter_terms(inq, reply, rate, r):
    first = int(inq.get('first'))
    close = int(inq.get('close'))
    latest = min(close, first - 1)
    if latest < r:
        return None
    try:
        review_by = int(reply.get('review_by', r))
        list_day = int(reply.get('list_day', first - 1))
        dep = int(reply.get('deposit', 0))
    except Exception:
        return None
    u = review_by
    if u < r:
        u = r
    if u > latest:
        u = latest
    rel = list_day
    if rel < u:
        rel = u
    if rel >= first:
        rel = first - 1
    if rel < u:
        return None
    fee = 0
    return _valid_terms(rate, first, close, r, u, rel, dep, fee)

def _update_daily(obs, r, board_map):
    st = _STATE
    rc = obs.get('receipt')
    if not isinstance(rc, dict) or 'day' not in rc:
        return
    try:
        day = int(rc.get('day'))
    except Exception:
        return
    if day <= 0 or day <= st.get('last_receipt_day', 0):
        return
    st['last_receipt_day'] = day
    pickup = rc.get('pickup')
    if not isinstance(pickup, list):
        return
    for i in range(min(10, len(pickup))):
        n = 15 + i
        if n < r:
            continue
        item = board_map.get(n)
        prev_rate = 648
        if isinstance(item, dict):
            try:
                prev_rate = int(item.get('rate', 648))
            except Exception:
                prev_rate = 648
        prev_rate = max(1.0, float(prev_rate))
        try:
            val = float(pickup[i])
        except Exception:
            continue
        if val < 0.0:
            val = 0.0
        scaled = val * ((648.0 / prev_rate) ** ELAST)
        if scaled < 0.0:
            scaled = 0.0
        st['d0_sum'][n] = st['d0_sum'].get(n, 0.0) + scaled
        st['d0_count'][n] = st['d0_count'].get(n, 0) + 1

def _exp_retail(n, rate, r, index, peer_med=0.0):
    st = _STATE
    rate = max(1.0, float(rate))
    bfac = _clip((float(index) / 100.0) ** 0.5, 0.85, 1.15)
    init = float(st['initial_sold'].get(n, 80))
    prior = max(1.0, init / 18.0)
    prior = prior * ((540.0 / 648.0) ** ELAST) * bfac
    if n in EVENT_NIGHTS:
        prior = prior * 1.08
    cnt = int(st['d0_count'].get(n, 0))
    obs_sum = float(st['d0_sum'].get(n, 0.0))
    d0 = (obs_sum + prior * 3.0) / (cnt + 3.0)
    peer_factor = 1.0
    if peer_med and peer_med > 0:
        peer_factor = _clip((float(peer_med) / 648.0) ** 0.8, 0.60, 1.40)
    left = max(1, n - r + 1)
    exp_rooms = d0 * float(left) * peer_factor * ((648.0 / rate) ** ELAST)
    if exp_rooms < 0.0:
        exp_rooms = 0.0
    return exp_rooms

def _compute_rates2(obs, r, board_map, group_used, index):
    p_opt = 95.0 * ELAST / (0.89 * (ELAST - 1.0))
    rates = {}
    exp = {}
    for n in sorted(board_map):
        item = board_map[n]
        if not isinstance(item, dict):
            continue
        try:
            cur = int(item.get('rate', 648))
        except Exception:
            cur = 648
        peer_med = _peers_median(item)
        try:
            free = int(item.get('free', 0))
        except Exception:
            free = 0
        if free < 0:
            free = 0
        g_used = int(group_used.get(n, 0))
        avail = free - g_used
        if avail < 0:
            avail = 0
        if avail <= 0:
            rates[str(n)] = int(cur)
            exp[n] = 0.0
            continue
        base648 = _exp_retail(n, 648.0, r, index, peer_med)
        days_left = n - r + 1
        if days_left <= 1:
            floor_p = 110.0
        elif days_left == 2:
            floor_p = 160.0
        elif days_left == 3:
            floor_p = 210.0
        elif days_left == 4:
            floor_p = 250.0
        else:
            floor_p = p_opt
        ref = max(float(cur), float(peer_med), 648.0)
        ratio = base648 / max(1.0, float(avail))
        p_fill = 648.0 * (ratio ** (1.0 / ELAST))
        p_model = max(floor_p, p_fill)
        cap = ref * 1.12
        if p_model > cap:
            p_model = cap
        w_cal = _clip((float(r) - 1.0) / 11.0, 0.0, 1.0)
        urgency = _clip((10.0 - float(days_left)) / 7.0, 0.0, 1.0)
        w = max(w_cal, urgency)
        if base648 > avail * 1.15:
            w = max(w, 0.35)
        elif base648 < avail * 0.50:
            w = max(w, 0.30)
        if peer_med > 0.0:
            if cur > peer_med * 1.12 and base648 < avail * 0.80:
                w = max(w, 0.45)
            elif cur < peer_med * 0.88 and base648 > avail * 0.80 and days_left >= 4:
                w = max(w, 0.35)
        p = float(cur) * (1.0 - w) + p_model * w
        if days_left >= 10:
            lo, hi = 0.90, 1.08
        elif days_left >= 6:
            lo, hi = 0.82, 1.12
        elif days_left >= 3:
            lo, hi = 0.72, 1.20
        else:
            lo, hi = 0.60, 1.30
        p = _clip(p, float(cur) * lo, float(cur) * hi)
        p_int = _rint(_clip(p, 1.0, 2000.0))
        rates[str(n)] = int(p_int)
        exp[n] = _exp_retail(n, p_int, r, index, peer_med)
    return rates, exp

def _std_terms(rate, first, close, r):
    latest = int(close)
    if int(first) - 1 < latest:
        latest = int(first) - 1
    if latest < r:
        return None
    until = r + 2
    if until > latest:
        until = latest
    dep = _rint(float(rate) * 0.10)
    if dep < 0:
        dep = 0
    if dep > rate:
        dep = rate
    fee = _rint(float(rate) * 0.05)
    if fee < 0:
        fee = 0
    if fee > dep:
        fee = dep
    return _valid_terms(rate, first, close, r, until, int(first) - 1, dep, fee)

def _pack_offer2(inq, firm, rooms, rate, terms):
    until, release, dep, fee = terms
    return {
        'id': str(inq.get('id')),
        'firm': bool(firm),
        'rooms': [int(x) for x in rooms],
        'rate': int(rate),
        'until': int(until),
        'release': int(release),
        'deposit': int(dep),
        'fee': int(fee),
    }

def _make_initial(inq, rate, r):
    try:
        first = int(inq.get('first'))
        close = int(inq.get('close'))
    except Exception:
        return None
    req = inq.get('rooms')
    if not isinstance(req, list) or not req:
        return None
    req = [int(x) for x in req]
    if rate <= 0 or r >= first or r > close:
        return None
    tr = _std_terms(int(rate), first, close, r)
    if tr is None:
        return None
    return {
        'inq': inq,
        'first': int(first),
        'close': int(close),
        'rate': int(rate),
        'request_rooms': req,
        'terms': tr,
        'reply': 'initial',
    }

def _make_terms(inq, prev, r):
    try:
        first = int(inq.get('first'))
        close = int(inq.get('close'))
        target = int(inq.get('target'))
    except Exception:
        return None
    req = inq.get('rooms')
    if not isinstance(req, list) or not req:
        return None
    req = [int(x) for x in req]
    if r >= first or r > close or target <= 0:
        return None
    iid = str(inq.get('id', ''))
    cnt = int(_STATE.setdefault('terms_count', {}).get(iid, 0)) + 1
    _STATE['terms_count'][iid] = cnt
    if isinstance(prev, dict):
        try:
            pr = int(prev.get('rate', target))
        except Exception:
            pr = target
    else:
        pr = target
    if pr <= 0:
        pr = target
    rate = target if pr > target else pr
    factor = 0.98 ** min(cnt, 5)
    rate = max(1, _rint(float(rate) * factor))
    latest = close
    if first - 1 < latest:
        latest = first - 1
    if isinstance(prev, dict):
        try:
            pu = int(prev.get('until', min(latest, r + 4)))
            prel = int(prev.get('release', first - 1))
            pdep = int(prev.get('deposit', 0))
            pfee = int(prev.get('fee', 0))
        except Exception:
            pu = min(latest, r + 4)
            prel = first - 1
            pdep = _rint(float(rate) * 0.05)
            pfee = 0
        dep = max(0, pdep // 2)
        fee = max(0, pfee // 2)
        until = min(latest, max(r, pu))
        release = min(first - 1, max(until, prel))
    else:
        until = min(latest, r + 4)
        release = first - 1
        dep = max(0, _rint(float(rate) * 0.05))
        fee = 0
    tr = _valid_terms(rate, first, close, r, until, release, dep, fee)
    if tr is None:
        return None
    return {
        'inq': inq,
        'first': first,
        'close': close,
        'rate': int(rate),
        'request_rooms': req,
        'terms': tr,
        'reply': 'terms',
    }

def _make_firm(inq, prev, r):
    try:
        first = int(inq.get('first'))
        close = int(inq.get('close'))
        target = int(inq.get('target'))
    except Exception:
        return None
    req = inq.get('rooms')
    if not isinstance(req, list) or not req:
        return None
    req = [int(x) for x in req]
    if r >= first or r > close:
        return None
    if isinstance(prev, dict):
        try:
            rate = int(prev.get('rate', target))
        except Exception:
            rate = target
        if rate <= 0:
            rate = target
        tr = None
        try:
            tr = _valid_terms(rate, first, close, r, int(prev.get('until', r + 4)),
                              int(prev.get('release', first - 1)),
                              int(prev.get('deposit', 0)), int(prev.get('fee', 0)))
        except Exception:
            tr = None
        if tr is None:
            tr = _std_terms(rate, first, close, r)
    else:
        rate = target
        tr = _std_terms(rate, first, close, r)
    if tr is None or rate <= 0:
        return None
    return {
        'inq': inq,
        'first': first,
        'close': close,
        'rate': int(rate),
        'request_rooms': req,
        'terms': tr,
        'reply': 'firm',
    }

def _make_counter(inq, reply, r):
    try:
        first = int(inq.get('first'))
        close = int(inq.get('close'))
        rate = int(reply.get('rate', 0))
        dep = int(reply.get('deposit', 0))
        list_day = int(reply.get('list_day', first - 1))
        review_by = int(reply.get('review_by', r))
    except Exception:
        return None
    req = inq.get('rooms')
    if not isinstance(req, list) or not req:
        return None
    req = [int(x) for x in req]
    latest = close
    if first - 1 < latest:
        latest = first - 1
    if rate <= 0 or r >= first or r > close or latest < r:
        return None
    dep = _clip(dep, 0, rate)
    rel = min(first - 1, max(r, list_day))
    u = min(latest, max(r, review_by))
    if u > rel:
        u = rel
    if u < r or rel >= first:
        return None
    tr = _valid_terms(rate, first, close, r, u, rel, dep, 0)
    if tr is None:
        return None
    return {
        'inq': inq,
        'first': first,
        'close': close,
        'rate': int(rate),
        'request_rooms': req,
        'terms': tr,
        'reply': 'counter',
    }

def _allocate_offers2(cands, board_map, exp_map, rates, r):
    nights = sorted(board_map)
    free_rem = {}
    reserve = {}
    retail_net = {}
    for n in nights:
        item = board_map[n]
        try:
            fr = int(item.get('free', 0))
        except Exception:
            fr = 0
        if fr < 0:
            fr = 0
        free_rem[n] = fr
        try:
            posted = int(rates.get(str(n), item.get('rate', 648)))
        except Exception:
            posted = 648
        retail_net[n] = max(0.0, 0.89 * float(posted) - 95.0)
        er = max(0.0, float(exp_map.get(n, 0.0)))
        rv = int(math.ceil(er * 1.20))
        if rv < 0:
            rv = 0
        if rv > fr:
            rv = fr
        reserve[n] = rv
    alloc = []
    for c in cands:
        alloc.append([0] * len(c.get('request_rooms', [])))
    for n in nights:
        high = []
        for ci, c in enumerate(cands):
            j = n - int(c.get('first', 0))
            reqs = c.get('request_rooms', [])
            if j < 0 or j >= len(reqs):
                continue
            qty = int(reqs[j])
            if qty <= 0:
                continue
            gn = 0.98 * float(c.get('rate', 0)) - 95.0
            if gn <= 0.0:
                continue
            thr = retail_net.get(n, 0.0) * 1.02
            if gn > thr and thr > 0.0:
                high.append((gn, ci, j, qty))
        high.sort(key=lambda x: (-x[0], -x[3], x[1]))
        for gn, ci, j, qty in high:
            take = qty
            if take > free_rem[n]:
                take = free_rem[n]
            if take <= 0:
                continue
            alloc[ci][j] += take
            free_rem[n] -= take
        low_cap = free_rem[n] - reserve.get(n, 0)
        if low_cap < 0:
            low_cap = 0
        low = []
        for ci, c in enumerate(cands):
            j = n - int(c.get('first', 0))
            reqs = c.get('request_rooms', [])
            if j < 0 or j >= len(reqs):
                continue
            qty = int(reqs[j])
            if qty <= 0:
                continue
            gn = 0.98 * float(c.get('rate', 0)) - 95.0
            if gn <= 0.0:
                continue
            low.append((gn, ci, j, qty))
        low.sort(key=lambda x: (-x[0], -x[3], x[1]))
        rem_low = low_cap
        for gn, ci, j, qty in low:
            if rem_low <= 0:
                break
            take = qty
            if take > rem_low:
                take = rem_low
            if take <= 0:
                continue
            alloc[ci][j] += take
            rem_low -= take
    used = {}
    out = []
    for ci, c in enumerate(cands):
        arr = alloc[ci]
        reqs = c.get('request_rooms', [])
        for j in range(min(len(arr), len(reqs))):
            if arr[j] > int(reqs[j]):
                arr[j] = int(reqs[j])
        if max(arr) <= 0:
            continue
        out.append((c, arr))
        first = int(c.get('first', 0))
        for j, q in enumerate(arr):
            n = first + j
            used[n] = used.get(n, 0) + int(q)
    return out, used

def _make_intention2(inq, r, floor_rate):
    try:
        first = int(inq.get('first'))
        close = int(inq.get('close'))
        target = int(inq.get('target'))
    except Exception:
        return None
    req = inq.get('rooms')
    if not isinstance(req, list) or not req:
        return None
    req = [int(x) for x in req]
    try:
        opened = int(inq.get('opened', 1))
    except Exception:
        opened = 1
    if r < opened:
        return None
    if r >= first or r > close or target <= 0:
        return None
    rate = target
    if rate < floor_rate:
        rate = floor_rate
    tr = _flex_terms(rate, first, close, r)
    if tr is None:
        return None
    return _pack_offer2(inq, False, req, rate, tr)

def _choose_candidate2(inq, prev, r):
    try:
        first = int(inq.get('first'))
        close = int(inq.get('close'))
        target = int(inq.get('target'))
    except Exception:
        return None, False
    held = inq.get('held')
    held_valid = False
    if isinstance(held, dict):
        try:
            hu = int(held.get('until', 24))
        except Exception:
            hu = 24
        if hu >= r:
            held_valid = True
    if held_valid:
        return None, True
    try:
        opened = int(inq.get('opened', 1))
    except Exception:
        opened = 1
    if r < opened:
        return None, False
    if target <= 0 or r >= first or r > close:
        return None, False
    reply = inq.get('reply')
    status = None
    if isinstance(reply, dict):
        status = reply.get('status')
    if status == 'counter':
        c = _make_counter(inq, reply, r)
    elif status == 'terms':
        c = _make_terms(inq, prev, r)
    elif status == 'firm':
        c = _make_firm(inq, prev, r)
    else:
        c = _make_initial(inq, target, r)
    if c is None:
        return None, False
    if int(c.get('rate', 0)) < 105:
        return None, False
    return c, False

def decide_v2(observation):
    try:
        if not isinstance(observation, dict):
            return {}
        try:
            r = int(observation.get('round', 1))
        except Exception:
            r = 1
        r = int(_clip(r, 1, 24))
        if r == 1:
            _reset_state()
        _init_state(observation)
        board = observation.get('board')
        board_map = {}
        if isinstance(board, list):
            for item in board:
                if not isinstance(item, dict):
                    continue
                try:
                    n = int(item.get('night'))
                except Exception:
                    continue
                if n >= r and n <= 24:
                    board_map[n] = item
        _update_daily2(observation, r, board_map)
        _STATE['last_round'] = r
        index = 100
        bulletin = observation.get('bulletin')
        if isinstance(bulletin, dict):
            try:
                index = int(bulletin.get('index', 100))
            except Exception:
                index = 100
        inquiries = observation.get('inquiries')
        if not isinstance(inquiries, list):
            inquiries = []
        candidates = []
        all_inq = []
        seen = set()
        for inq in inquiries:
            if not isinstance(inq, dict):
                continue
            iid = str(inq.get('id', ''))
            if not iid or iid in seen:
                continue
            if iid in _STATE.get('dead', {}):
                continue
            seen.add(iid)
            all_inq.append(inq)
            prev = _STATE.setdefault('last_offer', {}).get(iid)
            c, held_valid = _choose_candidate2(inq, prev, r)
            if c is not None:
                candidates.append(c)
        rates, exp_map = _compute_rates4(observation, r, board_map, {}, index)
        allocations, group_used = _allocate_offers3(candidates, board_map, exp_map, rates, r)
        if group_used:
            rates2, exp_map2 = _compute_rates4(observation, r, board_map, group_used, index)
            allocations2, group_used2 = _allocate_offers3(candidates, board_map, exp_map2, rates2, r)
            final_rates = rates2
            final_exp = exp_map2
            final_allocs = allocations2
            final_used = group_used2
            if final_used:
                final_rates, final_exp = _compute_rates4(observation, r, board_map, final_used, index)
        else:
            final_rates = rates
            final_exp = exp_map
            final_allocs = allocations
            final_used = group_used
        offers = []
        last_offer = _STATE.setdefault('last_offer', {})
        formal_ids = set()
        for c, rooms in final_allocs:
            inq = c['inq']
            iid = str(inq.get('id', ''))
            tr = c['terms']
            offer = _pack_offer2(inq, True, rooms, c['rate'], tr)
            offers.append(offer)
            formal_ids.add(iid)
            last_offer[iid] = {
                'firm': True,
                'rooms': offer['rooms'][:],
                'rate': offer['rate'],
                'until': offer['until'],
                'release': offer['release'],
                'deposit': offer['deposit'],
                'fee': offer['fee'],
            }
        for inq in all_inq:
            iid = str(inq.get('id', ''))
            if iid in formal_ids:
                continue
            held = inq.get('held')
            held_valid = False
            if isinstance(held, dict):
                try:
                    hu = int(held.get('until', 24))
                except Exception:
                    hu = 24
                if hu >= r:
                    held_valid = True
            if held_valid:
                continue
            floor = 105
            intention = _make_intention2(inq, r, floor)
            if intention is not None and len(offers) < 42:
                offers.append(intention)
        if len(offers) > 42:
            offers = offers[:42]
        for k, v in final_rates.items():
            try:
                _STATE.setdefault('posted_rates', {})[int(k)] = int(v)
            except Exception:
                pass
        action = {}
        if final_rates:
            action['rates'] = final_rates
        if offers:
            action['offers'] = offers
        return action
    except Exception:
        return {}

def decide(observation):
    return decide_v2(observation)


def _update_daily2(obs, r, board_map):
    st = _STATE
    rc = obs.get('receipt')
    if not isinstance(rc, dict) or 'day' not in rc:
        return
    try:
        day = int(rc.get('day'))
    except Exception:
        return
    if day <= 0 or day <= st.get('last_receipt_day', 0):
        return
    st['last_receipt_day'] = day
    acts = rc.get('actions')
    if isinstance(acts, list):
        for ev in acts:
            if not isinstance(ev, dict):
                continue
            status = ev.get('status')
            iid = str(ev.get('id', ''))
            if not iid:
                continue
            if status in ('signed', 'elsewhere', 'expired'):
                st.setdefault('dead', {})[iid] = 1
    pickup = rc.get('pickup')
    if not isinstance(pickup, list):
        return
    posted = st.get('posted_rates', {})
    for i in range(min(10, len(pickup))):
        n = 15 + i
        if n < r:
            continue
        prev_rate = posted.get(n)
        if prev_rate is None:
            item = board_map.get(n)
            if isinstance(item, dict):
                try:
                    prev_rate = int(item.get('rate', 648))
                except Exception:
                    prev_rate = 648
            else:
                prev_rate = 648
        prev_rate = max(1.0, float(prev_rate))
        try:
            val = float(pickup[i])
        except Exception:
            continue
        if val < 0.0:
            val = 0.0
        left = max(1, n - day + 1)
        d0_obs = val * ((648.0 / prev_rate) ** ELAST) / float(left)
        if d0_obs < 0.0:
            d0_obs = 0.0
        st['d0_sum'][n] = st['d0_sum'].get(n, 0.0) + d0_obs
        st['d0_count'][n] = st['d0_count'].get(n, 0) + 1

def _compute_rates3(obs, r, board_map, group_used, index):
    p_opt = 95.0 * ELAST / (0.89 * (ELAST - 1.0))
    try:
        pipe = _pipeline_rooms(obs, r, board_map)
    except Exception:
        pipe = {}
    rates = {}
    exp = {}
    for n in sorted(board_map):
        item = board_map[n]
        if not isinstance(item, dict):
            continue
        try:
            cur = int(item.get('rate', 648))
        except Exception:
            cur = 648
        if cur < 1:
            cur = 1
        peer_med = _peers_median(item)
        try:
            free = int(item.get('free', 0))
        except Exception:
            free = 0
        if free < 0:
            free = 0
        g_used = int(group_used.get(n, 0))
        avail = free - g_used
        if avail < 0:
            avail = 0
        if avail <= 0:
            rates[str(n)] = int(cur)
            exp[n] = 0.0
            continue
        days_left = max(1, n - r + 1)
        base_total = _exp_retail(n, 648.0, r, index, peer_med)
        d0 = base_total / float(days_left)
        pipe_n = float(pipe.get(n, 0.0)) * 0.75
        projected = d0 * float(days_left) + pipe_n
        if projected < 0.0:
            projected = 0.0
        fill = projected / float(avail)
        ref = max(float(cur), float(peer_med))
        cap = ref * 1.10
        p_target = float(cur)
        if fill >= 1.05:
            p_target = min(cap, float(cur) * 1.03)
        elif fill >= 0.95:
            p_target = float(cur)
        else:
            ratio = projected / float(avail)
            if ratio < 0.01:
                ratio = 0.01
            p_need = 648.0 * (ratio ** (1.0 / ELAST))
            if days_left >= 10:
                urgency = 0.0
            else:
                urgency = (10.0 - float(days_left)) / 9.0
                urgency = _clip(urgency, 0.0, 1.0)
            if fill < 0.45 and days_left <= 5:
                urgency = max(urgency, 0.70)
            elif fill < 0.60 and days_left <= 7:
                urgency = max(urgency, 0.40)
            p_target = float(cur) * (1.0 - urgency) + p_need * urgency
        if days_left <= 1:
            floor_p = 110.0
        elif days_left == 2:
            floor_p = 165.0
        elif days_left == 3:
            floor_p = 215.0
        elif days_left == 4:
            floor_p = 250.0
        elif days_left == 5:
            floor_p = 270.0
        else:
            floor_p = p_opt
        if days_left >= 6:
            floor_p = max(floor_p, 300.0)
            if peer_med > 0.0:
                floor_p = min(floor_p, peer_med * 0.95)
        p_target = max(floor_p, p_target)
        if p_target > cap:
            p_target = cap
        p_int = _rint(_clip(p_target, 1.0, 2000.0))
        rates[str(n)] = int(p_int)
        exp[n] = _exp_retail(n, p_int, r, index, peer_med)
    return rates, exp

def _pipeline_rooms2(obs, r, board_map):
    pipe = {}
    for n in board_map:
        pipe[n] = 0.0
    inquiries = obs.get('inquiries')
    if not isinstance(inquiries, list):
        return pipe
    for inq in inquiries:
        if not isinstance(inq, dict):
            continue
        held = inq.get('held')
        if isinstance(held, dict):
            try:
                if int(held.get('until', 24)) >= r:
                    continue
            except Exception:
                pass
        try:
            first = int(inq.get('first'))
            close = int(inq.get('close', 24))
            opened = int(inq.get('opened', 1))
        except Exception:
            continue
        if r >= first or r > close or r < opened:
            continue
        req = inq.get('rooms')
        if not isinstance(req, list) or not req:
            continue
        reply = inq.get('reply')
        status = None
        if isinstance(reply, dict):
            status = reply.get('status')
        if status == 'counter':
            w = 0.35
        elif status == 'firm':
            w = 0.30
        elif status == 'terms':
            w = 0.20
        else:
            w = 0.10
        for j, x in enumerate(req):
            n = first + j
            if n not in pipe:
                continue
            try:
                q = int(x)
            except Exception:
                continue
            if q > 0:
                pipe[n] += w * float(q)
    return pipe

def _compute_rates4(obs, r, board_map, group_used, index):
    p_opt = 95.0 * ELAST / (0.89 * (ELAST - 1.0))
    try:
        pipe = _pipeline_rooms2(obs, r, board_map)
    except Exception:
        pipe = {}
    rates = {}
    exp = {}
    for n in sorted(board_map):
        item = board_map[n]
        if not isinstance(item, dict):
            continue
        try:
            cur = int(item.get('rate', 648))
        except Exception:
            cur = 648
        if cur < 1:
            cur = 1
        peer_med = _peers_median(item)
        try:
            free = int(item.get('free', 0))
        except Exception:
            free = 0
        if free < 0:
            free = 0
        g_used = int(group_used.get(n, 0))
        avail = free - g_used
        if avail < 0:
            avail = 0
        if avail <= 0:
            rates[str(n)] = int(cur)
            exp[n] = 0.0
            continue
        days_left = max(1, n - r + 1)
        base_total = _exp_retail(n, 648.0, r, index, peer_med)
        d0 = base_total / float(days_left)
        pipe_n = float(pipe.get(n, 0.0))
        pipe_cap = 0.35 * float(avail)
        if pipe_n > pipe_cap:
            pipe_n = pipe_cap
        projected = d0 * float(days_left) + pipe_n
        if projected < 0.0:
            projected = 0.0
        fill = projected / float(avail)
        if peer_med > 0.0:
            mkt = min(700.0, max(648.0, float(peer_med) * 1.03) * 1.03)
            mkt_lo = min(600.0, float(peer_med) * 0.92)
        else:
            mkt = 700.0
            mkt_lo = 600.0
        cap = mkt
        p_target = float(cur)
        if days_left >= 4 and fill >= 1.15 and cur < cap:
            p_target = min(cap, float(cur) * 1.03)
        elif days_left >= 4 and fill >= 0.95:
            p_target = float(cur)
        elif days_left >= 10:
            p_target = float(cur)
        else:
            ratio = projected / float(avail)
            if ratio < 0.01:
                ratio = 0.01
            p_need = 648.0 * (ratio ** (1.0 / ELAST))
            urgency = _clip((10.0 - float(days_left)) / 9.0, 0.0, 1.0)
            if fill < 0.45 and days_left <= 5:
                urgency = max(urgency, 0.75)
            elif fill < 0.55 and days_left <= 7:
                urgency = max(urgency, 0.50)
            elif fill < 0.65 and days_left <= 9:
                urgency = max(urgency, 0.30)
            p_target = float(cur) * (1.0 - urgency) + p_need * urgency
        if days_left <= 1:
            floor_p = 110.0
        elif days_left == 2:
            floor_p = 165.0
        elif days_left == 3:
            floor_p = 215.0
        elif days_left == 4:
            floor_p = 250.0
        elif days_left == 5:
            floor_p = 270.0
        else:
            floor_p = max(p_opt, 330.0)
        if days_left >= 6:
            floor_p = min(floor_p, mkt_lo)
        if p_target < floor_p:
            p_target = floor_p
        if p_target > cap:
            p_target = cap
        p_int = _rint(_clip(p_target, 1.0, 2000.0))
        rates[str(n)] = int(p_int)
        exp[n] = _exp_retail(n, p_int, r, index, peer_med)
    return rates, exp

def _allocate_offers3(cands, board_map, exp_map, rates, r):
    nights = sorted(board_map)
    free_rem = {}
    reserve = {}
    retail_net = {}
    total_free = {}
    for n in nights:
        item = board_map[n]
        try:
            fr = int(item.get('free', 0))
        except Exception:
            fr = 0
        if fr < 0:
            fr = 0
        free_rem[n] = fr
        total_free[n] = fr
        try:
            posted = int(rates.get(str(n), item.get('rate', 648)))
        except Exception:
            posted = 648
        retail_net[n] = max(0.0, 0.89 * float(posted) - 95.0)
        er = max(0.0, float(exp_map.get(n, 0.0)))
        rv = int(math.ceil(er * 1.20))
        if rv < 0:
            rv = 0
        if rv > fr:
            rv = fr
        reserve[n] = rv
    alloc = []
    for c in cands:
        alloc.append([0] * len(c.get('request_rooms', [])))
    # Phase 1: groups whose net room revenue beats retail net price can crowd out retail.
    for n in nights:
        prem = []
        for ci, c in enumerate(cands):
            j = n - int(c.get('first', 0))
            reqs = c.get('request_rooms', [])
            if j < 0 or j >= len(reqs):
                continue
            qty = int(reqs[j])
            if qty <= 0:
                continue
            gn = 0.98 * float(c.get('rate', 0)) - 95.0
            if gn <= 0.0:
                continue
            if gn > retail_net.get(n, 0.0) * 1.02:
                prem.append((gn, ci, j, qty))
        prem.sort(key=lambda x: (-x[0], -x[3], x[1]))
        for gn, ci, j, qty in prem:
            take = qty
            if take > free_rem[n]:
                take = free_rem[n]
            if take <= 0:
                continue
            alloc[ci][j] += take
            free_rem[n] -= take
    # Phase 2: other profitable groups fill only above the expected-retail reserve,
    # and only if they beat the probability-weighted retail opportunity cost.
    for n in nights:
        fr0 = max(1, int(total_free.get(n, 0)))
        er = max(0.0, float(exp_map.get(n, 0.0)))
        cover = er / float(fr0)
        if cover > 1.0:
            cover = 1.0
        if cover < 0.0:
            cover = 0.0
        occ = retail_net.get(n, 0.0) * cover * 0.85
        cap = free_rem[n] - reserve.get(n, 0)
        if cap < 0:
            cap = 0
        rem = cap
        med = []
        for ci, c in enumerate(cands):
            j = n - int(c.get('first', 0))
            reqs = c.get('request_rooms', [])
            if j < 0 or j >= len(reqs):
                continue
            qty = int(reqs[j])
            if qty <= 0:
                continue
            gn = 0.98 * float(c.get('rate', 0)) - 95.0
            if gn <= 0.0:
                continue
            if gn <= retail_net.get(n, 0.0) * 1.02 and gn > occ:
                med.append((gn, ci, j, qty))
        med.sort(key=lambda x: (-x[0], -x[3], x[1]))
        for gn, ci, j, qty in med:
            if rem <= 0:
                break
            take = qty
            if take > rem:
                take = rem
            if take <= 0:
                continue
            alloc[ci][j] += take
            rem -= take
            free_rem[n] -= take
    used = {}
    out = []
    for ci, c in enumerate(cands):
        arr = alloc[ci]
        reqs = c.get('request_rooms', [])
        for j in range(min(len(arr), len(reqs))):
            if arr[j] > int(reqs[j]):
                arr[j] = int(reqs[j])
        if max(arr) <= 0:
            continue
        out.append((c, arr))
        first = int(c.get('first', 0))
        for j, q in enumerate(arr):
            n = first + j
            used[n] = used.get(n, 0) + int(q)
    return out, used
