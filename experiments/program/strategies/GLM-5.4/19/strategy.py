"""Hotel room sales strategy v3: transient pricing + group negotiation."""
import json

PEAK_NIGHTS = frozenset((17, 18, 22, 23))
CAPACITY = 500

_state = {
    'mem': {}, 'signed': set(), 'dead': set(),
    'pickup': {}, 'idx': 100, 'seen_days': set(),
}


def _clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _process_receipt(rec):
    if not isinstance(rec, dict):
        return
    day = rec.get('day')
    if not _is_int(day):
        day = 0
    dup = day in _state['seen_days']
    if not dup:
        _state['seen_days'].add(day)
    for ev in rec.get('actions') or []:
        if not isinstance(ev, dict):
            continue
        i = ev.get('id')
        st = ev.get('status')
        if not i or not st:
            continue
        m = _state['mem'].setdefault(i, {})
        try:
            if st == 'signed':
                _state['signed'].add(i)
                m['phase'] = 'signed'
            elif st == 'confirmed':
                m['confirmed'] = ev.get('rooms')
            elif st in ('elsewhere', 'expired'):
                _state['dead'].add(i)
                m['phase'] = 'dead'
            elif st == 'revise':
                m['phase'] = 'negotiate'
                m['had_reply'] = True
                m['last_rel'] = day
            elif st == 'released':
                m['phase'] = 'negotiate'
                m['firm_failures'] = int(m.get('firm_failures', 0)) + 1
                m['last_rel'] = day
            elif st in ('unavailable', 'closed'):
                m['phase'] = 'retry'
                m['last_rel'] = day
            elif st == 'reply':
                m['had_reply'] = True
        except Exception:
            pass
    if not dup:
        pu = rec.get('pickup')
        if isinstance(pu, list):
            for k, v in enumerate(pu):
                n = 15 + k
                if 15 <= n <= 24 and _is_int(v):
                    _state['pickup'].setdefault(n, []).append((day, v))


def _transient_price(d, night, free_adj):
    n = int(night.get('night'))
    cur = night.get('rate') or 648
    peers = [p for p in (night.get('peers') or []) if _is_int(p) and p > 0]
    signed = int(night.get('signed') or 0)
    sold = int(night.get('sold') or 0)
    free = free_adj if free_adj is not None else int(night.get('free') or 0)
    if free <= 0:
        return max(int(cur), 1200)
    dl = n - d + 1
    peer_avg = (sum(peers) / float(len(peers))) if peers else 648.0
    ref = (648.0 + peer_avg) / 2.0
    ref = _clamp(ref, 540.0, 820.0)
    ref *= _clamp(_state['idx'] / 100.0, 0.85, 1.2) ** 0.5
    price = ref
    firm_occ = (signed + sold) / float(CAPACITY)
    if free <= 80:
        price = max(price, ref * 1.25)
    elif firm_occ >= 0.85:
        price = max(price, ref * 1.18)
    elif firm_occ >= 0.65:
        price = max(price, ref * 1.08)
    hist = _state['pickup'].get(n) or []
    recent = [p for (_, p) in hist[-2:]]
    need = free / float(max(1, dl))
    if recent:
        avg_pu = sum(recent) / float(len(recent))
        if avg_pu > need * 1.5 and dl >= 3:
            price = max(price, ref * 1.08)
        elif avg_pu < need * 0.5 and dl <= 8:
            price = min(price, ref * 0.90)
        elif avg_pu < need * 0.8 and dl <= 6:
            price = min(price, ref * 0.95)
    if dl == 1 and free > 20:
        price = min(price, ref * 0.45)
    elif dl == 2 and free > 60:
        price = min(price, ref * 0.65)
    elif dl <= 3 and free > 140:
        price = min(price, ref * 0.75)
    elif dl <= 5 and free > 260:
        price = min(price, ref * 0.90)
    price = _clamp(price, 110.0, 1600.0)
    return int(round(price))


def _floor(q, free_map):
    first = int(q['first'])
    req = q.get('rooms') or []
    tot = 0
    acc = 0.0
    for k, r in enumerate(req):
        if not _is_int(r) or r <= 0:
            continue
        n = first + k
        free = float(free_map.get(n, 0))
        base = 390.0 + 90.0 * (1.0 - _clamp(free / 500.0, 0.0, 1.0))
        if n in PEAK_NIGHTS:
            base += 30.0
        acc += base * r
        tot += r
    return (acc / tot) if tot else 450.0


def _terms(q, d, rate, deposit=None, fee=None, until=None, release=None):
    try:
        first = int(q['first'])
        close = int(q.get('close') or 24)
        opened = int(q.get('opened') or 1)
    except Exception:
        return None
    rate = max(1, int(rate))
    hi_u = min(close, 24, first - 1)
    lo_u = max(d, opened, 1)
    if hi_u < lo_u:
        return None
    if until is None:
        until = min(hi_u, max(lo_u, d + 2))
    until = _clamp(int(until), lo_u, hi_u)
    if deposit is None:
        deposit = int(round(rate * 0.25))
    deposit = _clamp(int(deposit), 0, rate)
    if fee is None:
        fee = int(round(rate * 0.10))
    fee = _clamp(int(fee), 0, deposit)
    if release is None:
        release = min(first - 1, until + 2)
        if fee == 0:
            release = until
    release = _clamp(int(release), until, min(first - 1, 24))
    if not (until <= release < first):
        return None
    return rate, deposit, fee, until, release


def _mk(q, d, firm, req, rate, deposit, fee, until, release, free_map):
    first = int(q['first'])
    rooms = [int(x) for x in req]
    if len(rooms) < 2:
        return None
    if firm:
        out = []
        pos = False
        for k, r in enumerate(rooms):
            n = first + k
            avail = int(free_map.get(n, 0))
            keep = 0
            dl = n - d + 1
            if dl > 2 and rate < 480:
                keep = 30 if n in PEAK_NIGHTS else 5
            v = max(0, min(r, max(0, avail - keep)))
            if v > 0:
                pos = True
            out.append(int(v))
        if not pos:
            return None
        rooms = out
    if not any(x > 0 for x in rooms):
        return None
    offer = {'id': q['id'], 'firm': bool(firm), 'rooms': rooms, 'rate': int(rate),
             'until': int(until), 'release': int(release),
             'deposit': int(deposit), 'fee': int(fee)}
    return {'offer': offer, 'firm': bool(firm)}


def _negotiate(d, q, m, reply, new_reply, free_map):
    try:
        first = int(q['first'])
        req = [int(x) for x in (q.get('rooms') or [])]
        close = int(q.get('close') or 24)
        opened = int(q.get('opened') or 1)
        target = int(q.get('target') or 500)
    except Exception:
        return None
    if len(req) < 2 or first - 1 < d or opened > d:
        return None
    floor = _floor(q, free_map)
    last = m.get('last') if isinstance(m.get('last'), dict) else None
    st = reply.get('status') if isinstance(reply, dict) else None
    rounds = int(m.get('rounds', 0))
    late = (d >= close - 1) or (first - d <= 3)

    if new_reply and st:
        if st == 'firm':
            base = int(last.get('rate')) if last and last.get('rate') else int(round(target * 1.02))
            dep = int(last.get('deposit')) if last and last.get('deposit') is not None else None
            fe = int(last.get('fee')) if last and last.get('fee') is not None else None
            t = _terms(q, d, base, dep, fe)
            if t:
                return _mk(q, d, True, req, t[0], t[1], t[2], t[3], t[4], free_map)
            return None
        if st == 'counter':
            R = reply.get('rate')
            D = reply.get('deposit')
            L = reply.get('list_day')
            V = reply.get('review_by')
            R = int(R) if _is_int(R) and R > 0 else None
            ok = False
            if R is not None:
                if R >= floor * 0.98:
                    ok = True
                elif R >= floor * 0.88 and (late or rounds >= 2):
                    ok = True
            if ok:
                dep = int(D) if _is_int(D) and 0 <= D <= R else None
                un = int(V) if _is_int(V) else None
                rl = None
                if _is_int(L) and max(d, opened) <= L < first:
                    rl = int(L)
                    if un is None or int(L) < un:
                        un = int(L)
                t = _terms(q, d, R, dep, None, un, rl)
                if not t:
                    t = _terms(q, d, R, dep)
                if t:
                    return _mk(q, d, True, req, t[0], t[1], t[2], t[3], t[4], free_map)
                return None
            my = int(last.get('rate')) if last and last.get('rate') else int(round(target * 1.05))
            if R is None:
                R = int(round(target * 0.95))
            low = max(R, int(floor * 0.97))
            new_rate = max(int(round((low + my) / 2.0)), low)
            if new_rate >= my:
                new_rate = my - 4
            if new_rate <= R:
                new_rate = R + 3
            if new_rate < 1:
                return None
            t = _terms(q, d, new_rate, int(round(new_rate * 0.20)), int(round(new_rate * 0.08)))
            if t:
                firm_now = new_rate <= target * 1.02 or rounds >= 2 or late
                return _mk(q, d, firm_now, req, t[0], t[1], t[2], t[3], t[4], free_map)
            return None
        if st == 'terms':
            base = int(last.get('rate')) if last and last.get('rate') else int(round(target * 1.05))
            new_rate = max(int(round(base * 0.94)), int(floor))
            if new_rate >= base:
                new_rate = base - 5
            if new_rate < 1:
                return None
            dep = int(round(new_rate * 0.22))
            fe = max(1, int(round(new_rate * 0.10)))
            t = _terms(q, d, new_rate, dep, fe)
            if t:
                firm_now = new_rate <= target * 1.02 or rounds >= 2 or late
                return _mk(q, d, firm_now, req, t[0], t[1], t[2], t[3], t[4], free_map)
            return None
        return None

    if last is None:
        urgent = (close - d <= 1) or (first - d <= 3) or (target >= 570)
        mult = 1.01 if urgent else 1.05
        rate0 = max(1, int(round(target * mult)))
        dep0 = int(round(rate0 * (0.20 if urgent else 0.25)))
        fe0 = max(1, int(round(rate0 * (0.06 if urgent else 0.10))))
        t = _terms(q, d, rate0, dep0, fe0)
        if not t:
            return None
        return _mk(q, d, urgent, req, t[0], t[1], t[2], t[3], t[4], free_map)

    if int(m.get('firm_failures', 0)) >= 3:
        return None
    waited = d - int(m.get('send_day', -99))
    if waited < 1:
        return None
    lr = int(last.get('rate') or 500)
    fails = int(m.get('firm_failures', 0))
    rate = int(round(lr * (0.97 ** fails)))
    rate = max(rate, int(floor * (0.93 ** rounds)))
    urgent = late or rounds >= 3 or (bool(m.get('had_reply')) and rounds >= 2)
    t = _terms(q, d, rate, last.get('deposit'), last.get('fee'))
    if not t:
        return None
    return _mk(q, d, urgent, req, t[0], t[1], t[2], t[3], t[4], free_map)


def _build_offers(d, obs, free_map):
    offers = []
    inqs = [q for q in (obs.get('inquiries') or []) if isinstance(q, dict) and q.get('id')]
    inqs.sort(key=lambda q: -(q.get('target') or 0))
    for q in inqs:
        qid = q['id']
        if qid in _state['signed'] or qid in _state['dead']:
            continue
        m = _state['mem'].setdefault(qid, {})
        if m.get('phase') == 'signed':
            continue
        held = q.get('held')
        if isinstance(held, dict):
            m['phase'] = 'firm_pending'
            m.setdefault('send_day', d - 1)
            m['last'] = held
            continue
        reply = q.get('reply')
        rkey = json.dumps(reply, sort_keys=True, default=str) if reply is not None else None
        new_reply = rkey is not None and rkey != m.get('reply_seen')
        if new_reply:
            m['reply_seen'] = rkey
            m['had_reply'] = True
        if m.get('phase') == 'firm_pending' and not new_reply:
            if int(m.get('last_rel', -99)) < int(m.get('send_day', -99)):
                continue
        res = _negotiate(d, q, m, reply if isinstance(reply, dict) else None, new_reply, free_map)
        if res:
            offers.append(res['offer'])
            m['last'] = res['offer']
            m['send_day'] = d
            m['rounds'] = int(m.get('rounds', 0)) + 1
            m['phase'] = 'firm_pending' if res['firm'] else 'intent_sent'
            if res['firm']:
                first = int(q['first'])
                for k, r in enumerate(res['offer']['rooms']):
                    free_map[first + k] = free_map.get(first + k, 0) - int(r)
    return offers


def decide(obs):
    try:
        if isinstance(obs, (str, bytes)):
            obs = json.loads(obs)
        if not isinstance(obs, dict):
            return {}
        try:
            d = int(obs.get('round') or 1)
        except Exception:
            d = 1
        b = obs.get('bulletin')
        if isinstance(b, dict) and _is_int(b.get('index')):
            _state['idx'] = b['index']
        _process_receipt(obs.get('receipt') or {})
        board = [x for x in (obs.get('board') or []) if isinstance(x, dict)]
        free_map = {}
        for night in board:
            n = night.get('night')
            if _is_int(n) and n >= d:
                free_map[n] = int(night.get('free') or 0)
        offers = _build_offers(d, obs, free_map)
        rates = {}
        for night in board:
            n = night.get('night')
            if not _is_int(n) or n < d or not (15 <= n <= 24):
                continue
            try:
                rates[str(n)] = _transient_price(d, night, free_map.get(n))
            except Exception:
                continue
        action = {}
        if rates:
            action['rates'] = rates
        if offers:
            action['offers'] = offers[:42]
        return action
    except Exception:
        return {}


if __name__ == '__main__':
    obs = {'round': 1, 'rounds': 24,
           'board': [{'night': n, 'free': 500 - 80, 'quoted': 0, 'signed': 0, 'sold': 80,
                      'rate': 648, 'peers': [640, 660]} for n in range(15, 25)],
           'inquiries': [{'id': 'G01', 'kind': 'exhibitor', 'opened': 1, 'first': 17,
                          'rooms': [150, 150], 'target': 520, 'close': 12,
                          'held': None, 'reply': None}],
           'bulletin': {'issued': 1, 'index': 100}, 'receipt': {}}
    print(json.dumps(decide(obs)))
