"""Convention-hotel revenue management: transient pricing + group negotiation.
Standard library only.  decide(observation) -> action dict."""
import math

_BASE = {15: 80, 16: 80, 17: 120, 18: 100, 19: 60,
         20: 50, 21: 80, 22: 110, 23: 70, 24: 50}
_NIGHTS = tuple(range(15, 25))
_COST = 95.0          # hosting cost per occupied room-night
_CH = 0.89            # transient net factor (11% channel)
_GN = 0.98            # group net factor (2% service)
_U = 0.86             # expected confirmed share of contracted group rooms
_E0 = 2.0
_state = None
_inq_by_id = {}
_SQ2 = math.sqrt(2.0)
_INV_SQ2PI = 1.0 / math.sqrt(2.0 * math.pi)


# ---------- demand model helpers ----------
def _m(dta):
    if dta < 0:
        dta = 0
    return 1.0 + 2.0 / (dta + 1.0)


def _sum_m(dta):
    t = 0.0
    for k in range(0, max(0, dta) + 1):
        t += _m(k)
    return t


def _bucket(dta):
    if dta <= 3:
        return max(0, dta)
    if dta <= 5:
        return 4
    if dta <= 8:
        return 5
    if dta <= 12:
        return 6
    return 7


def _mm(st, dta):
    if dta < 0:
        dta = 0
    return _m(dta) * st['curve'][_bucket(dta)]


def _sm(st, dta):
    t = 0.0
    for k in range(0, max(0, dta) + 1):
        t += _m(k) * st['curve'][_bucket(k)]
    return t


def _phi(z):
    return _INV_SQ2PI * math.exp(-0.5 * z * z)


def _Phi(z):
    if z < -8.0:
        return 0.0
    if z > 8.0:
        return 1.0
    return 0.5 * (1.0 + math.erf(z / _SQ2))


def _emin(Q, sd, cap):
    """E[min(D,cap)] for D ~ N(Q, sd)."""
    if cap <= 0:
        return 0.0
    if sd <= 1e-6:
        return min(Q, cap)
    z = (cap - Q) / sd
    return Q * _Phi(z) + cap * (1.0 - _Phi(z)) - sd * _phi(z)


def _ref(b):
    pr = b.get('peers') or []
    v = [float(x) for x in pr if isinstance(x, (int, float)) and x > 0]
    if not v:
        return float(b.get('rate') or 648)
    return max(150.0, sum(v) / len(v))


def _gnet(rate, fee, u):
    return u * (_GN * rate - _COST) + (1.0 - u) * fee


# ---------- state ----------
def _pmem():
    return {'contacted': False, 'review': False, 'review_by': None,
            'ask': None, 'counter': None, 'revise': 0, 'lapses': 0,
            'signed': False, 'dead': False, 'unavail': 0, 'last_firm': 0}


def _fresh():
    return {'A': {n: 16.0 * _BASE[n] / 80.0 for n in _BASE},
            'e': _E0, 'samples': [], 'prices': {}, 'proj': {},
            'pending': None, 'day': 0, 'nsamp': {n: 0 for n in _BASE},
            'plan': {n: 0.0 for n in _BASE}, 'fee_frac': 0.18,
            'curve': [1.0] * 8, 'u': _U, 'contract': {}}


def _learn(st, rec):
    pend = st.get('pending')
    if not pend or rec.get('day') != pend['day']:
        return
    pk = rec.get('pickup') or []
    e = st['e']
    ratios = {}
    for i, n in enumerate(_NIGHTS):
        if n not in pend['prices']:
            continue
        qq = pk[i] if i < len(pk) else 0
        if not isinstance(qq, (int, float)):
            qq = 0
        fr = pend['free'].get(n, 0)
        dt = n - pend['day']
        if fr <= 0 or dt < 0 or qq >= fr:
            continue
        pp = float(pend['prices'][n])
        rr = float(pend['refs'].get(n, 648))
        lam = st['A'][n] * (pend.get('idx', 100.0) / 100.0) * \
            ((pp / rr) ** (-e)) * _mm(st, dt)
        ratios.setdefault(_bucket(dt), []).append((qq + 0.5) / (lam + 0.5))
    for b, lst in ratios.items():
        lst.sort()
        med = lst[len(lst) // 2]
        med = min(2.0, max(0.5, med))
        st['curve'][b] = min(3.0, max(0.30, st['curve'][b] * (med ** 0.35)))
    for i, n in enumerate(_NIGHTS):
        if n not in pend['prices']:
            continue
        q = pk[i] if i < len(pk) else 0
        if not isinstance(q, (int, float)):
            q = 0
        free = pend['free'].get(n, 0)
        if free <= 0:
            continue
        dta = n - pend['day']
        if dta < 0:
            continue
        p = float(pend['prices'][n])
        ref = float(pend['refs'].get(n, 648))
        idx = pend.get('idx', 100.0)
        denom = ((p / ref) ** (-e)) * _mm(st, dta) * (idx / 100.0)
        a = (q + 0.4) / max(1e-6, denom)
        old = st['A'][n]
        if q >= free:
            a = max(a, old)
        st['A'][n] = max(0.5, 0.55 * old + 0.45 * a)
        st['nsamp'][n] = st['nsamp'].get(n, 0) + 1
        st['samples'].append((n, pend['day'], p, ref, float(q), dta, idx))
    _fit_e(st)


def _fit_e(st):
    s = st['samples'][-180:]
    by = {}
    for (n, d, p, ref, q, dta, idx) in s:
        adj = (q + 0.6) / (_mm(st, dta) * (idx / 100.0) * ref)
        by.setdefault(n, []).append((d, p / ref, adj, q))
    est = []
    for n, lst in by.items():
        lst.sort()
        for i in range(len(lst)):
            for j in range(i + 1, len(lst)):
                d1, x1, a1, q1 = lst[i]
                d2, x2, a2, q2 = lst[j]
                if d2 - d1 > 4 or min(q1, q2) < 2:
                    continue
                dl = math.log(x2 / x1)
                if abs(dl) < 0.07:
                    continue
                ee = -(math.log(a2) - math.log(a1)) / dl
                if 0.4 < ee < 6.0:
                    est.append(ee)
    if len(est) >= 4:
        est.sort()
        med = est[len(est) // 2]
        st['e'] = min(3.2, max(1.25, 0.75 * st['e'] + 0.25 * med))


def _events(st, rec):
    for ev in rec.get('actions') or []:
        if not isinstance(ev, dict):
            continue
        pid = ev.get('id')
        s = ev.get('status')
        if not pid:
            continue
        mem = st['proj'].setdefault(pid, _pmem())
        if s == 'reviewed':
            mem['review'] = True
        elif s == 'signed':
            mem['signed'] = True
            of = ev.get('offer')
            if isinstance(of, dict) and isinstance(of.get('rooms'), list):
                tot = sum(x for x in of['rooms'] if isinstance(x, int))
                if tot > 0:
                    st['contract'][pid] = tot
        elif s == 'confirmed':
            rs = ev.get('rooms')
            tot = st['contract'].get(pid, 0)
            if isinstance(rs, list) and tot > 0:
                got = sum(x for x in rs if isinstance(x, int))
                r = min(1.0, max(0.35, float(got) / tot))
                st['u'] = min(1.0, max(0.55, 0.7 * st['u'] + 0.3 * r))
        elif s in ('elsewhere', 'expired'):
            mem['dead'] = True
        elif s == 'revise':
            mem['revise'] += 1
        elif s == 'released':
            mem['lapses'] += 1
        elif s == 'unavailable':
            mem['unavail'] += 1
        elif s == 'reply':
            r = ev.get('reply')
            if isinstance(r, dict) and r.get('status') == 'counter':
                mem['counter'] = r
                if isinstance(r.get('review_by'), int):
                    mem['review_by'] = r['review_by']


# ---------- transient pricing ----------
def _price(st, board, day, idx, take, hard=None):
    out = {}
    e = st['e']
    for n, b in board.items():
        ref = _ref(b)
        free = int(b.get('free', 0))
        prev = int(st['prices'].get(n, b.get('rate', 648)))
        dta = n - day
        if free <= 0:
            out[n] = prev
            continue
        hd = (hard or {}).get(n, 0.0)
        sf = min(0.0 * free, max(0.0, take.get(n, 0.0)))
        cap = max(1.0, free - hd - sf)
        A = st['A'][n]
        S = _sm(st, dta)
        f = 0.86 + 0.14 * (1.0 - min(9, dta) / 9.0)
        ns = st['nsamp'].get(n, 0)
        f *= 1.0 + 0.10 * math.exp(-ns / 3.0)
        tgt = ref * ((A * (idx / 100.0) * S) / (cap * f)) ** (1.0 / e)
        p_opt = _COST * e / (_CH * (e - 1.0))
        lo = max(min(p_opt, 1.05 * ref), 0.60 * ref, 200.0)
        if st['nsamp'].get(n, 0) < 2:
            lo = max(lo, 0.86 * ref)
        if day <= 2:
            lo = max(lo, 0.92 * ref)
        if dta == 0:
            lo = max(110.0, min(p_opt, 0.75 * ref))
        hi = 2.6 * ref
        tgt = min(max(tgt, lo), hi)
        up = 1.20 if dta > 0 else 1.10
        dn = 0.76 if dta > 0 else 0.50
        p = min(max(tgt, prev * dn), prev * up)
        out[n] = int(round(min(max(p, 180.0), 5000.0)))
    return out


class _NightModel:
    def __init__(self, st, board, prices, day, idx):
        self.e = st['e']
        self.d = {}
        for n, b in board.items():
            p = float(prices.get(n, b.get('rate', 648)))
            ref = _ref(b)
            free = int(b.get('free', 0))
            dta = max(0, n - day)
            Q = st['A'][n] * (idx / 100.0) * _sm(st, dta) * ((p / ref) ** (-self.e))
            Q = max(0.0, Q)
            sd = max(3.0, 0.9 * math.sqrt(Q) + 0.20 * Q)
            marg = max(0.0, _CH * p - _COST)
            self.d[n] = (Q, sd, free, marg, p, ref)

    def V(self, n, cap):
        if n not in self.d:
            return 0.0
        Q, sd, free, marg, p, ref = self.d[n]
        return marg * _emin(Q, sd, cap)

    def marg(self, n, cap):
        if n not in self.d:
            return 0.0
        Q, sd, free, marg, p, ref = self.d[n]
        if sd <= 1e-6:
            return marg if Q > cap else 0.0
        return marg * (1.0 - _Phi((cap - Q) / sd))

    def alloc(self, n, g, req, avail, disp=1.0):
        """Best contracted room count on night n at group net g."""
        if n not in self.d or g <= 0:
            return 0
        Q, sd, free, marg, p, ref = self.d[n]
        hi = int(min(req, max(0, avail)))
        if hi <= 0:
            return 0
        base = marg * _emin(Q, sd, free)
        best, bx = base, 0
        for x in range(1, hi + 1):
            cap = max(0.0, free - disp * x)
            val = g * x + marg * _emin(Q, sd, cap)
            if val > best + 1e-9:
                best, bx = val, x
            elif val < best - 1e-9 and x > bx + 3:
                break
        return bx


# ---------- group negotiation ----------
def _pending_take(st, inqs, day, prices):
    res = {n: 0.0 for n in _BASE}
    for q in inqs:
        try:
            if q.get('held'):
                continue
            mem = st['proj'].get(q['id']) or {}
            if mem.get('signed') or mem.get('dead'):
                continue
            first = int(q['first'])
            close = int(q['close'])
            if close < day or first <= day:
                continue
            tgt = float(q['target'])
            for i, r in enumerate(q['rooms']):
                n = first + i
                if n in res:
                    res[n] += 0.35 * float(r)
        except Exception:
            continue
    return res


def _min_rate(model, nights, req, avail, u, ff, lo):
    """Smallest rate at which some rooms beat transient displacement."""
    def tot(rate):
        fee = min(int(round(0.22 * rate)), int(round(ff * rate)))
        g = _gnet(rate, fee, u)
        if g <= 0:
            return 0
        t = 0
        for i, n in enumerate(nights):
            t += model.alloc(n, g, req[i], avail.get(n, 0))
        return t
    hi = int(max(lo * 2.2, lo + 260))
    if tot(hi) <= 0:
        return None
    a, b = int(max(1, lo)), hi
    for _ in range(16):
        if b - a <= 1:
            break
        mid = (a + b) // 2
        if tot(mid) > 0:
            b = mid
        else:
            a = mid
    return b


def _offer_terms(st, q, mem, day, model, avail):
    """Return (offer dict, rooms) or None."""
    pid = q['id']
    first = int(q['first'])
    req = [int(x) for x in q['rooms']]
    nights = [first + i for i in range(len(req))]
    target = int(q['target'])
    close = int(q['close'])
    opened = int(q.get('opened', 1))
    rep = q.get('reply')
    status = rep.get('status') if isinstance(rep, dict) else None
    cnt = mem.get('counter')
    if isinstance(rep, dict) and status == 'counter':
        cnt = rep
        mem['counter'] = rep
        if isinstance(rep.get('review_by'), int):
            mem['review_by'] = rep['review_by']
    ff = st['fee_frac']
    fails = mem['revise'] + mem['lapses']
    if fails:
        ff = max(0.02, ff * (0.6 ** fails))
    # candidate rate
    if isinstance(cnt, dict) and isinstance(cnt.get('rate'), int):
        rate = int(cnt['rate'])
    elif status == 'firm':
        rate = int(target)
        if mem['lapses']:
            rate = int(max(target, rate * (0.97 ** mem['lapses'])))
    elif status == 'terms':
        base = mem.get('ask') or int(target * 1.07)
        k = mem['revise'] + mem['lapses']
        rate = int(max(target, round(base * (0.94 ** max(1, k)))))
        if close <= day + 2:
            rate = target
    elif mem['contacted']:
        rate = target
    else:
        rate = int(math.ceil(max(target * 1.07, 1)))
    rate = max(1, rate)
    dep = int(round(0.22 * rate))
    if isinstance(cnt, dict) and isinstance(cnt.get('deposit'), int):
        dep = min(rate, max(0, int(cnt['deposit'])))
    if fails:
        dep = int(dep * (0.8 ** fails))
    fee = int(min(dep, round(ff * rate)))
    u = st['u']
    g = _gnet(rate, fee, u)
    if g <= 0:
        return None
    # first contact: cheap intent probe (no rooms held)
    firm = True
    if not mem['contacted'] and close > day + 2:
        firm = False
    if not mem['contacted'] and close <= day + 1:
        rate = min(rate, target)
        g = _gnet(rate, fee, u)
        if g <= 0:
            return None
    tight = False
    for n in nights:
        if n in model.d:
            Q, sd, fr, mg, pp, rf = model.d[n]
            if fr > 0 and Q > 0.55 * fr:
                tight = True
    if firm and not mem['review'] and tight and close > day + 2:
        firm = False
    rooms = []
    if firm:
        for i, n in enumerate(nights):
            dsp = 0.7 if fails >= 2 else 1.0
            rooms.append(model.alloc(n, g, req[i], avail.get(n, 0), dsp))
        if sum(rooms) <= 0:
            r2 = _min_rate(model, nights, req, avail, u, ff, rate)
            if r2 is None or r2 > max(2.0 * target, target + 400):
                return None
            firm = False
            rate = int(r2)
            dep = int(round(0.22 * rate))
            if isinstance(cnt, dict) and isinstance(cnt.get('deposit'), int):
                dep = min(rate, max(0, int(cnt['deposit'])))
            if fails:
                dep = int(dep * (0.8 ** fails))
            fee = int(min(dep, round(ff * rate)))
            g = _gnet(rate, fee, u)
            rooms = list(req)
    else:
        rooms = list(req)
    if sum(rooms) <= 0:
        return None
    until = day + (1 if tight else 2)
    rb = mem.get('review_by')
    if isinstance(rb, int):
        until = max(until, rb)
    if mem['lapses']:
        until = max(until, day + 3)
    until = min(until, close, first - 1)
    until = max(until, day, opened)
    if until > close or until < day or until >= first:
        return None
    release = until
    if isinstance(cnt, dict) and isinstance(cnt.get('list_day'), int):
        release = max(until, int(cnt['list_day']))
    release = min(release, first - 1)
    if release < until:
        release = until
    if release >= first:
        return None
    off = {'id': pid, 'firm': bool(firm), 'rooms': [int(x) for x in rooms],
           'rate': int(rate), 'until': int(until), 'release': int(release),
           'deposit': int(dep), 'fee': int(fee)}
    return off, g, nights


def _make_offers(st, inqs, board, prices, day, idx):
    global _inq_by_id
    _inq_by_id = {q['id']: q for q in inqs if isinstance(q, dict) and 'id' in q}
    model = _NightModel(st, board, prices, day, idx)
    avail = {n: int(b.get('free', 0)) for n, b in board.items()}
    cands = []
    for q in inqs:
        try:
            pid = q['id']
            first = int(q['first'])
            close = int(q['close'])
            req = q['rooms']
        except Exception:
            continue
        mem = st['proj'].setdefault(pid, _pmem())
        if mem['signed'] or mem['dead'] or q.get('held'):
            continue
        if close < day or first <= day or int(q.get('opened', 1)) > day:
            continue
        if any(first + i not in board for i in range(len(req))):
            continue
        got = _offer_terms(st, q, mem, day, model, avail)
        if not got:
            continue
        off, g, nights = got
        gain = 0.0
        for i, n in enumerate(nights):
            x = off['rooms'][i]
            if x:
                gain += g * x + model.V(n, avail.get(n, 0) - _U * x) - model.V(n, avail.get(n, 0))
        cands.append((off, gain, mem, nights))
    cands.sort(key=lambda c: (0 if c[0]['firm'] else 1, -c[1]))
    offers = []
    for off, gain, mem, nights in cands:
        if off['firm']:
            q = _inq_by_id.get(off['id'])
            req = q['rooms'] if q else off['rooms']
            g = _gnet(off['rate'], off['fee'], st['u'])
            rooms = []
            for i, n in enumerate(nights):
                rq = int(req[i]) if i < len(req) else 0
                rooms.append(model.alloc(n, g, rq, avail.get(n, 0)))
            if sum(rooms) <= 0:
                off['firm'] = False
                off['rooms'] = [int(x) for x in req]
            else:
                off['rooms'] = rooms
                for i, n in enumerate(nights):
                    avail[n] = avail.get(n, 0) - rooms[i]
        offers.append(off)
        mem['contacted'] = True
        mem['ask'] = off['rate']
        if off['firm']:
            mem['last_firm'] = day
        if len(offers) >= 42:
            break
    return offers


def _run(obs):
    global _state
    day = int(obs.get('round') or 1)
    if _state is None or day == 1 or day < _state['day']:
        _state = _fresh()
    st = _state
    board = {}
    for b in obs.get('board') or []:
        try:
            board[int(b['night'])] = b
        except Exception:
            pass
    bul = obs.get('bulletin') or {}
    ix = bul.get('index')
    idx = float(ix) if isinstance(ix, (int, float)) and 20 <= ix <= 400 else 100.0
    rec = obs.get('receipt') or {}
    _learn(st, rec)
    _events(st, rec)
    inqs = obs.get('inquiries') or []
    take = _pending_take(st, inqs, day, st['prices'])
    prices = _price(st, board, day, idx, take)
    offers = _make_offers(st, inqs, board, prices, day, idx)
    # second pass: repricing with the group rooms actually taken
    taken = {n: 0.0 for n in _BASE}
    inqmap = {q['id']: q for q in inqs if isinstance(q, dict) and 'id' in q}
    for off in offers:
        if not off['firm']:
            continue
        q = inqmap.get(off['id'])
        if not q:
            continue
        for i, x in enumerate(off['rooms']):
            n = int(q['first']) + i
            if n in taken:
                taken[n] += _U * x
    if any(v > 0 for v in taken.values()):
        prices = _price(st, board, day, idx, {}, taken)
    action = {}
    rates = {}
    for n, p in prices.items():
        if 15 <= n <= 24:
            rates[str(n)] = int(p)
    if rates:
        action['rates'] = rates
    if offers:
        action['offers'] = offers
    freeopen = {n: int(b.get('free', 0)) for n, b in board.items()}
    freepost = dict(freeopen)
    for off in offers:
        if not off.get('firm'):
            continue
        q = inqmap.get(off['id'])
        if not q:
            continue
        for i, x in enumerate(off['rooms']):
            nn = int(q['first']) + i
            if nn in freepost:
                freepost[nn] = max(0, freepost[nn] - int(x))
    st['pending'] = {'day': day, 'prices': dict(prices),
                     'refs': {n: _ref(b) for n, b in board.items()},
                     'free': freepost, 'idx': idx}
    st['prices'].update(prices)
    st['day'] = day
    try:
        clean = _sanitize(action, obs, board, inqs, day)
    except Exception:
        clean = {'rates': rates} if rates else {}
    # keep learning consistent with what was actually submitted
    submitted = clean.get('rates') or {}
    st['pending']['prices'] = {int(k): int(v) for k, v in submitted.items()}
    for n in prices:
        if str(n) not in submitted:
            st['pending']['prices'][n] = int(st['prices'].get(n, 648))
    return clean


def _sanitize(action, obs, board, inqs, day):
    """Guarantee the action obeys every documented rule."""
    out = {}
    rates = {}
    for k, v in (action.get('rates') or {}).items():
        try:
            n = int(k)
        except Exception:
            continue
        if n not in board or n < day:
            continue
        try:
            p = int(v)
        except Exception:
            continue
        rates[str(n)] = max(1, min(p, 1000000))
    if rates:
        out['rates'] = rates
    inqmap = {}
    for q in inqs:
        if isinstance(q, dict) and isinstance(q.get('id'), str):
            inqmap[q['id']] = q
    avail = {n: max(0, int(b.get('free', 0))) for n, b in board.items()}
    offers = []
    seen = set()
    for o in (action.get('offers') or []):
        if not isinstance(o, dict):
            continue
        pid = o.get('id')
        if not isinstance(pid, str) or pid in seen or pid not in inqmap:
            continue
        q = inqmap[pid]
        try:
            req = [int(x) for x in q['rooms']]
            first = int(q['first'])
            close = int(q['close'])
            opened = int(q.get('opened', 1))
        except Exception:
            continue
        if q.get('held') or close < day or first <= day or opened > day:
            continue
        if len(req) < 2 or len(req) > 4:
            continue
        nights = [first + i for i in range(len(req))]
        if any(n not in board for n in nights):
            continue
        try:
            rate = int(o['rate'])
            until = int(o['until'])
            release = int(o['release'])
            dep = int(o['deposit'])
            fee = int(o['fee'])
            firm = bool(o['firm'])
            rooms = [max(0, int(x)) for x in o['rooms']]
        except Exception:
            continue
        if len(rooms) != len(req):
            continue
        rate = max(1, min(rate, 1000000))
        rooms = [min(rooms[i], req[i]) for i in range(len(req))]
        if sum(rooms) <= 0:
            continue
        if firm:
            rooms = [min(rooms[i], avail.get(nights[i], 0))
                     for i in range(len(req))]
            if sum(rooms) <= 0:
                continue
            for i, n in enumerate(nights):
                avail[n] = avail.get(n, 0) - rooms[i]
        hi_until = min(close, first - 1, 24)
        lo_until = max(day, opened, 1)
        if hi_until < lo_until:
            continue
        until = min(max(until, lo_until), hi_until)
        release = min(max(release, until), first - 1, 24)
        if release < until or release >= first:
            continue
        dep = max(0, min(dep, rate))
        fee = max(0, min(fee, dep))
        offers.append({'id': pid, 'firm': firm, 'rooms': rooms, 'rate': rate,
                       'until': until, 'release': release, 'deposit': dep,
                       'fee': fee})
        seen.add(pid)
        if len(offers) >= 42:
            break
    if offers:
        out['offers'] = offers
    return out


def decide(observation):
    try:
        if not isinstance(observation, dict):
            return {}
        return _run(observation)
    except Exception:
        return {}
